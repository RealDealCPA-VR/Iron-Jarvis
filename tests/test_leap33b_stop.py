"""Idea 33-b: a long meeting runs in pieces, with Stop.

Stop is pressed on the recording's card (``POST
/documents/recording/{id}/stop``) or asked for in chat (``transcribe_recording``
with ``stop: true``); both reach ``recording_jobs.stop_by_user``.

* While it is HEARD, the hearing ends: the worker's process tree is killed
  through the real ``core/procs`` door, and every line it heard before the
  Stop (it keeps them a line at a time, ``partial``) becomes the transcript
  of that part, saying so; its notes follow by the usual rules. Nothing heard
  yet: it ends in words, nothing saved.
* A speech server is sent no further piece; the pieces already turned into
  text are kept.
* Waiting for a free place, it starts nothing.
* While its NOTES are written, nothing more is sent, the transcript stays,
  and the card says the notes were stopped.
* A Stop pressed before Iron Jarvis restarted is never started again.
* Handed again: a recording the user stopped is the same one (the words say
  how to hear all of it); one that stalled or failed part way is heard again.

The worker is a stand-in child that keeps lines as the real one does and
then waits to be killed (CI has no Vosk model); the process door, the kill,
the job, the transcript and the routes are the real code.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.documents import recording as R
from iron_jarvis.documents import recording_jobs as J
from tests._fakes.recordings import LOCAL_CHOICE, NotesModel, wav

pytestmark = pytest.mark.timeout(120)

#: A worker that keeps the lines the request names as it "hears" them (as
#: the real one does), reports 1:30 of 10 minutes heard, says it is ready,
#: and then waits a minute: only a kill ends it sooner. With
#: ``IJ_TEST_END`` it FAILS part way instead, once the test lets it
#: (``IJ_TEST_GO``, so the job has read its progress first): ``error``
#: answers an error in words, ``die`` ends with no answer at all.
HEARING_THEN_WAITING = r"""
import json, os, sys, time
req = json.loads(sys.stdin.read())
lines = json.loads(os.environ.get("IJ_TEST_LINES", "[]"))
with open(req["partial"], "w", encoding="ascii") as fh:
    for line in lines:
        fh.write(json.dumps(line) + "\n")
    fh.write('{"start": 80.0, "text": "a line cut in')  # half-written by the kill
with open(req["progress"] + ".t", "w") as fh:
    fh.write(json.dumps({"heard_s": 90.0, "total_s": 600.0}))
os.replace(req["progress"] + ".t", req["progress"])
open(os.environ["IJ_TEST_READY"], "w").close()
end, go = os.environ.get("IJ_TEST_END", ""), os.environ.get("IJ_TEST_GO", "")
if end and go:
    for _ in range(3000):
        if os.path.exists(go):
            break
        time.sleep(0.02)
    if end == "error":
        print(json.dumps({"error": "the decoder broke part way"}))
        sys.exit(0)
    sys.exit(3)
time.sleep(60)
"""

HEARD = [
    {"start": 0.5, "end": 1.9, "text": "good morning everyone"},
    {"start": 70.2, "end": 73.7, "text": "we decided to move the launch to march"},
]


async def _until(cond, what: str, limit: float = 30.0) -> None:
    """Yield to the loop until ``cond()`` (never a sleep the test measures)."""
    end = time.monotonic() + limit
    while not cond():
        assert time.monotonic() < end, f"never: {what}"
        await asyncio.sleep(0.01)


def _rig(tmp_path: Path, monkeypatch, *, lines: list, name: str = "call.wav", router=None) -> J.Job:
    monkeypatch.setattr(J, "_worker_argv", lambda: [sys.executable, "-c", HEARING_THEN_WAITING])
    monkeypatch.setattr(J, "POLL_S", 0.05)
    monkeypatch.setenv("IJ_TEST_LINES", json.dumps(lines))
    monkeypatch.setenv("IJ_TEST_READY", str(tmp_path / "ready"))
    monkeypatch.setattr(J, "_report", _no_report)
    ws = tmp_path / "work"
    ws.mkdir(exist_ok=True)
    clip = wav(ws / name, 2.0)
    t, n = R.target_paths(ws, clip.name)
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    state = J.new_state(source=clip, sha256="x", workspace=ws, thread_id="thr_rec", turn_id="turn1",
                        local_only=False, transcriber=tr, transcript=t, notes=n)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=tmp_path / "home"),
                router_resolver=(lambda: router) if router is not None else None)
    J.save_state(env.home, state)
    return J.Job(state=state, env=env, transcriber=tr)


async def _no_report(job: J.Job) -> None:
    return None


def _stop_while_heard(tmp_path: Path, monkeypatch, lines: list) -> "tuple[J.Job, dict, float]":
    job = _rig(tmp_path, monkeypatch, lines=lines)

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await _until(lambda: (tmp_path / "ready").exists() and live.state.get("heard_s") == 90.0,
                     "the worker heard 1:30 and is waiting")
        started = time.monotonic()
        out = await J.stop_by_user(live.env, live.id)
        await asyncio.wait_for(live.done.wait(), 30)
        return live, out, time.monotonic() - started

    return asyncio.run(_go())


def test_stop_while_it_is_heard_keeps_the_part_heard_and_its_notes_follow(tmp_path, monkeypatch):
    live, out, took = _stop_while_heard(tmp_path, monkeypatch, HEARD)
    assert out["ok"] is True and out["card"]["stopping"] is True and out["card"]["stoppable"] is False
    assert took < 20, "the worker was not killed: it waits a minute"
    assert live.proc is None
    st = live.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert st["ended_by"] == R.ENDED_YOU and st["stop_asked"] is False
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "[00:00] good morning everyone" in text and "[01:10] we decided to move the launch to march" in text
    assert "a line cut in" not in text, "a line the kill cut in half is not kept"
    said = "You stopped it after 1 min 30 s of 10 min: only that part was turned into text."
    assert said in text
    card = J.card_of(st)
    assert card["cut_words"] == said and card["stoppable"] is False and card["stopping"] is False
    assert st["words"] == 11 and J.load_lines(live.env.home, live.id)[1].start == 70.2
    # The worker's files are gone; the record says it ended (a restart does
    # not hear it again).
    assert not J.partial_path(live.env.home, live.id).exists()
    assert J.load_state(live.env.home, live.id)["status"] == J.STATUS_DONE


def test_stop_before_any_words_were_heard_ends_in_words_and_saves_nothing(tmp_path, monkeypatch):
    live, out, took = _stop_while_heard(tmp_path, monkeypatch, [])
    assert out["ok"] is True and took < 20
    st = live.state
    assert st["status"] == J.STATUS_FAILED
    assert st["error"] == "You stopped turning call.wav into text before any words were heard in it. Nothing was saved."
    assert not Path(st["transcript"]).exists()


def test_a_second_press_changes_nothing_and_a_finished_one_has_nothing_to_stop(tmp_path, monkeypatch):
    job = _rig(tmp_path, monkeypatch, lines=HEARD)

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await _until(lambda: (tmp_path / "ready").exists(), "the worker is waiting")
        first = await J.stop_by_user(live.env, live.id)
        again = await J.stop_by_user(live.env, live.id)
        await asyncio.wait_for(live.done.wait(), 30)
        after = await J.stop_by_user(live.env, live.id)
        gone = await J.stop_by_user(live.env, "rec_00000000000000ff")
        return live, first, again, after, gone

    live, first, again, after, gone = asyncio.run(_go())
    assert first["ok"] and again["ok"] and again["card"]["stopping"] is True
    assert live.state["ended_by"] == R.ENDED_YOU
    assert after == {"ok": False, "why": "It is not being worked on now, so there is nothing to stop.",
                     "card": J.card_of(live.state)}
    assert gone == {"ok": False, "why": "That recording is no longer kept."}


def test_stop_while_it_waits_for_a_free_place_starts_no_worker(tmp_path, monkeypatch):
    from iron_jarvis.core import procs

    job = _rig(tmp_path, monkeypatch, lines=HEARD)
    monkeypatch.setattr(J, "MAX_WORKERS", 0)  # every place is taken
    monkeypatch.setattr(J, "WAIT_POLL_S", 0.01)
    started: list = []
    monkeypatch.setattr(procs, "run", lambda *a, **k: started.append(a) or pytest.fail("a worker was started"))

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await _until(lambda: live.waiting, "it waits for a place")
        out = await J.stop_by_user(live.env, live.id)
        await asyncio.wait_for(live.done.wait(), 30)
        return live, out

    live, out = asyncio.run(_go())
    assert out["ok"] is True and started == []
    assert live.state["status"] == J.STATUS_FAILED and "before any words were heard" in live.state["error"]


def _service_job(tmp_path: Path, monkeypatch) -> J.Job:
    from tests._fakes.recordings import Deps

    lan = ("stt", "http://192.168.1.20:9000/v1/audio/transcriptions", None)
    monkeypatch.setattr(J, "_DEPS", Deps(None, model=None, backend=lan))
    monkeypatch.setattr(J, "_report", _no_report)
    clip = wav(tmp_path / "call.wav", 150.0, rate=16000)
    ws = tmp_path / "work"
    ws.mkdir(exist_ok=True)
    t, n = R.target_paths(ws, clip.name)
    tr = R.choose_transcriber("voice_service", lan, None, local_only=False)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=tmp_path / "home"))
    state = J.new_state(source=clip, sha256="x", workspace=ws, thread_id="thr_rec", turn_id="turn1",
                        local_only=False, transcriber=tr, transcript=t, notes=n)
    return J.Job(state=state, env=env, transcriber=tr)


def test_stop_between_speech_server_pieces_sends_no_more_and_keeps_the_pieces_heard(tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import voice as voice_routes

    job = _service_job(tmp_path, monkeypatch)
    sent: list[int] = []

    async def fake_clip(d, *, data=None, **kw):
        sent.append(len(data or b""))
        # The user presses Stop while the first piece is with the server.
        out = await J.stop_by_user(job.env, job.id)
        assert out["ok"] is True
        return {"text": "first piece words"}

    monkeypatch.setattr(voice_routes, "transcribe_clip", fake_clip)

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await asyncio.wait_for(live.done.wait(), 60)
        return live

    live = asyncio.run(_go())
    assert len(sent) == 1, "no piece was sent after the Stop"
    st = live.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "[00:00] first piece words" in text
    assert "You stopped it after 1 min of 2 min 30 s: only that part was turned into text." in text
    assert not any((J.jobs_dir(tmp_path / "home") / "pieces").iterdir()), "the pieces are removed"


LINES = [
    R.Line(0.5, "good morning everyone"),
    R.Line(70.2, "we decided to move the launch to march"),
    R.Line(95.0, "i will send the revised plan on friday"),
    R.Line(700.0, "and we agreed to cut the budget in half"),
]


class _GatedModel(NotesModel):
    """Answers only when the test lets it: the Stop lands while it writes."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: "asyncio.Event | None" = None
        self.answer_now: "asyncio.Event | None" = None

    async def complete(self, **kw):
        self.asked.set()
        await self.answer_now.wait()
        return await super().complete(**kw)


class _Router:
    def __init__(self, model: NotesModel) -> None:
        self.default_provider = "ollama"
        self.manager = None
        self.model = model

    def _candidate_order(self):
        return ["ollama"]

    def _safe_available(self, p):
        return p == "ollama"

    async def complete(self, **kw):
        return await self.model.complete(**kw)


def _transcribed(tmp_path: Path, router: _Router, **extra) -> J.Job:
    home = tmp_path / "home"
    ws = tmp_path / "work"
    ws.mkdir(parents=True, exist_ok=True)
    t, n = R.target_paths(ws, "meeting.m4a")
    (ws / "meeting.m4a").write_bytes(b"RIFF")
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    state = J.new_state(source=ws / "meeting.m4a", sha256="x", workspace=ws, thread_id="thr_a", turn_id="t1",
                        local_only=False, transcriber=tr, transcript=t, notes=n)
    t.write_text("[00:00] good morning everyone\n", encoding="utf-8")
    state.update({"status": J.STATUS_NOTES, "duration": 720.0, "heard_s": 720.0, "transcript_written": True,
                  **extra})
    J.save_lines(home, state["id"], LINES)
    J.save_state(home, state)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=home), router_resolver=lambda: router)
    return J.Job(state=state, env=env, transcriber=tr)


def test_stop_while_the_notes_are_written_sends_no_more_and_keeps_the_transcript(tmp_path, monkeypatch):
    sent: list = []

    async def _report(job: J.Job) -> None:
        sent.append(J.report_words(job.state))

    monkeypatch.setattr(J, "_report", _report)
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(LOCAL_CHOICE))
    model = _GatedModel()
    job = _transcribed(tmp_path, _Router(model))
    assert len(R.notes_parts(LINES)) == 2, "two parts: a Stop lands between them"

    async def _go():
        model.asked, model.answer_now = asyncio.Event(), asyncio.Event()
        assert await J.reconcile_at_boot(job.env) == 1
        live = J.live(job.id)
        await model.asked.wait()
        out = await J.stop_by_user(live.env, live.id)
        model.answer_now.set()
        await asyncio.wait_for(live.task, 30)
        await _until(lambda: sent, "its one report")
        return live, out

    live, out = asyncio.run(_go())
    assert out["ok"] is True and out["card"]["stopping"] is True
    assert len(model.calls) == 1, "the second part of the transcript was sent after the Stop"
    st = live.state
    assert st["status"] == J.STATUS_DONE and st["notes_written"] is False
    assert st["notes_why"] == "The notes were not written: you stopped them. The transcript is saved."
    assert not Path(st["notes"]).exists() and Path(st["transcript"]).exists()
    assert sent == [J.report_words(st)] and "you stopped them" in sent[0]
    assert J.load_state(live.env.home, live.id)["status"] == J.STATUS_DONE


def test_a_stop_pressed_before_a_restart_is_never_started_again(tmp_path, monkeypatch):
    from iron_jarvis.core import procs

    monkeypatch.setattr(procs, "run", lambda *a, **k: pytest.fail("a worker was started at boot"))
    monkeypatch.setattr(J, "_report", _no_report)
    # Being heard when Iron Jarvis closed: the lines it kept become the
    # transcript of that part.
    (tmp_path / "a").mkdir()
    heard = _rig(tmp_path / "a", monkeypatch, lines=HEARD)
    heard.state.update({"stop_asked": True, "heard_s": 90.0, "total_s": 600.0})
    J.save_state(heard.env.home, heard.state)
    J.partial_path(heard.env.home, heard.id).write_text(
        "".join(json.dumps(x) + "\n" for x in HEARD), encoding="ascii")
    # Its notes being written: they end, the transcript stays.
    notes = _transcribed(tmp_path / "b", _Router(NotesModel()), stop_asked=True)

    async def _go():
        a = await J.reconcile_at_boot(heard.env)
        b = await J.reconcile_at_boot(notes.env)
        live = J.live(heard.id)
        await asyncio.wait_for(live.task, 30)
        return a, b, live

    a, b, live = asyncio.run(_go())
    assert (a, b) == (1, 0)
    st = live.state
    assert st["status"] == J.STATUS_DONE and st["ended_by"] == R.ENDED_YOU
    assert "[01:10] we decided to move the launch to march" in Path(st["transcript"]).read_text(encoding="utf-8")
    assert not J.partial_path(heard.env.home, heard.id).exists()
    nst = J.load_state(notes.env.home, notes.id)
    assert nst["status"] == J.STATUS_DONE and nst["stop_asked"] is False
    assert nst["notes_why"] == J.STOPPED_NOTES_WORDS
    assert len(notes.env.router().model.calls) == 0, "the notes were sent again after the Stop"


# --------------------------------------------------------------------------- #
# nothing heard is lost: every other way the hearing ends part way
# --------------------------------------------------------------------------- #
class _HeldClock:
    """The job's clock (``J._clock``): it moves only when the test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _kept_part_and_notes(live: J.Job, model: NotesModel, said: str, ended_by: str) -> None:
    """The part heard is the transcript, saying why it ended and how much it
    covers; its notes follow; handed again, it is heard again."""
    from iron_jarvis.documents.recording_tools import find_earlier

    st = live.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert st["ended_by"] == ended_by and st["ended_early"] is True
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "[00:00] good morning everyone" in text and "[01:10] we decided to move the launch to march" in text
    assert "a line cut in" not in text
    assert said in text and J.card_of(st)["cut_words"] == said
    # The status moved on to the notes, and they say what part they cover.
    assert st["notes_written"] is True and len(model.calls) == 1, st.get("notes_why")
    assert said in Path(st["notes"]).read_text(encoding="utf-8")
    assert J.load_state(live.env.home, live.id)["status"] == J.STATUS_DONE
    assert not J.partial_path(live.env.home, live.id).exists()
    home, ws = live.env.home, Path(st["workspace"])
    assert find_earlier(home, "x", ws) is None, "one that ended early by itself is heard again"
    J.save_state(home, {**st, "ended_by": R.ENDED_YOU})
    assert find_earlier(home, "x", ws)["id"] == live.id, "(the same record, stopped by the user, is reused)"


@pytest.mark.parametrize("why", [R.ENDED_STALL, R.ENDED_DEADLINE])
def test_a_stall_or_the_deadline_part_way_keeps_the_part_heard_and_its_notes_follow(tmp_path, monkeypatch, why):
    clock = _HeldClock()
    monkeypatch.setattr(J, "_clock", clock)
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(LOCAL_CHOICE))
    model = NotesModel()
    job = _rig(tmp_path, monkeypatch, lines=HEARD, router=_Router(model))

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await _until(lambda: (tmp_path / "ready").exists() and live.state.get("heard_s") == 90.0,
                     "the worker heard 1:30 and is waiting")
        # Its progress has not moved for STALL_S, or it has worked past its
        # deadline (10 min x RTF_CAP, plus the start and the slack).
        deadline = J.WORKER_START_S + 600.0 * J.RTF_CAP + J.DEADLINE_SLACK_S
        clock.now += (J.STALL_S + 1.0) if why == R.ENDED_STALL else (deadline + 1.0)
        started = time.monotonic()
        await asyncio.wait_for(live.done.wait(), 30)
        return live, time.monotonic() - started

    live, took = asyncio.run(_go())
    assert took < 20, "the worker was not killed: it waits a minute"
    said = {
        R.ENDED_STALL: ("The offline speech model stopped making progress after 1 min 30 s of 10 min: only that "
                        "part was turned into text."),
        R.ENDED_DEADLINE: ("The offline speech model took too long and was stopped after 1 min 30 s of 10 min: "
                           "only that part was turned into text."),
    }[why]
    _kept_part_and_notes(live, model, said, why)


@pytest.mark.parametrize("end", ["error", "die"])
def test_a_worker_that_fails_part_way_keeps_the_part_heard_and_its_notes_follow(tmp_path, monkeypatch, end):
    monkeypatch.setenv("IJ_TEST_END", end)
    monkeypatch.setenv("IJ_TEST_GO", str(tmp_path / "go"))
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(LOCAL_CHOICE))
    model = NotesModel()
    job = _rig(tmp_path, monkeypatch, lines=HEARD, router=_Router(model))

    async def _go():
        live = J.start(job.env, job.state, job.transcriber)
        await _until(lambda: (tmp_path / "ready").exists() and live.state.get("heard_s") == 90.0,
                     "the worker heard 1:30 and is waiting")
        (tmp_path / "go").write_text("", encoding="ascii")  # now it fails
        await asyncio.wait_for(live.done.wait(), 30)
        return live

    live = asyncio.run(_go())
    said = {
        "error": ("call.wav could not be read to its end (the decoder broke part way). Only the first 1 min 30 s "
                  "of 10 min was turned into text."),
        "die": ("The offline speech model's process ended without an answer while reading call.wav. Only the "
                "first 1 min 30 s of 10 min was turned into text."),
    }[end]
    _kept_part_and_notes(live, model, said, R.ENDED_FAILED)


@pytest.mark.parametrize("fails", ["refused", "no_answer"])
def test_a_speech_server_that_fails_part_way_keeps_the_pieces_heard(tmp_path, monkeypatch, fails):
    """(A change of the voice service and Local only coming on part way are
    pinned in test_leap33a_transcriber_choice.py.)"""
    from fastapi import HTTPException

    from iron_jarvis.daemon.routes import voice as voice_routes
    from iron_jarvis.documents.recording_tools import find_earlier

    job = _service_job(tmp_path, monkeypatch)
    sent: list[int] = []

    async def fake_clip(d, *, data=None, **kw):
        sent.append(len(data or b""))
        if len(sent) == 1:
            return {"text": "first piece words"}
        if fails == "refused":
            raise HTTPException(status_code=502, detail="It answered 500.")
        raise RuntimeError("the connection was reset")

    monkeypatch.setattr(voice_routes, "transcribe_clip", fake_clip)
    asyncio.run(J._run(job))
    assert len(sent) == 2, "nothing else was tried after the failure"
    st = job.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert st["ended_by"] == R.ENDED_FAILED
    said = J.card_of(st)["cut_words"]
    why = {"refused": ("The speech server at 192.168.1.20:9000 could not turn the piece at 01:00 into text: "
                       "It answered 500. Nothing else was tried."),
           "no_answer": "The speech server at 192.168.1.20:9000 did not answer (RuntimeError). Nothing else was tried."}
    assert said == f"{why[fails]} Only the first 1 min of 2 min 30 s was turned into text."
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "[00:00] first piece words" in text and said in text
    assert find_earlier(job.env.home, "x", Path(st["workspace"])) is None, "handed again, it is heard again"


def test_two_saves_never_land_out_of_order(tmp_path, monkeypatch):
    """The card's Stop saves the record while the job saves it too: the
    older record is never written last (it would bring back a step the job
    had left, and a restart would act on it)."""
    import threading

    home = tmp_path / "home"
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=home))
    job = J.Job(state={"id": R.new_recording_id(), "status": J.STATUS_HEARING}, env=env)
    real = J.save_state
    first_in = threading.Event()
    let_first_go = threading.Event()
    second_written = threading.Event()
    calls: list[str] = []

    def slow_first(home_, state):
        calls.append(state["status"])
        n = len(calls)
        if n == 1:
            first_in.set()
            let_first_go.wait(10)
        real(home_, state)
        if n == 2:
            second_written.set()

    monkeypatch.setattr(J, "save_state", slow_first)

    async def _go():
        one = asyncio.ensure_future(J._save(job))
        await asyncio.to_thread(first_in.wait, 10)
        job.state["status"] = J.STATUS_NOTES
        two = asyncio.ensure_future(J._save(job))
        # The second save has its chance to WRITE first (with the lock it
        # waits, so this bound passes; without it, it has written by now and
        # the first save's older record then lands last).
        await asyncio.to_thread(second_written.wait, 0.5)
        let_first_go.set()
        await asyncio.gather(one, two)

    asyncio.run(_go())
    assert calls == [J.STATUS_HEARING, J.STATUS_NOTES]
    assert J.load_state(home, job.id)["status"] == J.STATUS_NOTES


def test_handed_again_a_stopped_one_is_the_same_and_a_stalled_one_is_heard_again(tmp_path):
    from iron_jarvis.documents.recording_tools import find_earlier

    home = tmp_path / "home"
    ws = tmp_path / "work"
    ws.mkdir()
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")

    def _kept(ended_by: str) -> dict:
        t, n = R.target_paths(ws, f"{ended_by}.m4a")
        t.write_text("x", encoding="utf-8")
        st = J.new_state(source=ws / f"{ended_by}.m4a", sha256=ended_by, workspace=ws, thread_id="", turn_id="",
                         local_only=False, transcriber=tr, transcript=t, notes=n)
        st.update({"status": J.STATUS_DONE, "transcript_written": True, "ended_early": True, "ended_by": ended_by})
        J.save_state(home, st)
        return st

    stopped = _kept(R.ENDED_YOU)
    _kept(R.ENDED_STALL)
    _kept(R.ENDED_FAILED)
    assert find_earlier(home, R.ENDED_YOU, ws)["id"] == stopped["id"]
    assert find_earlier(home, R.ENDED_STALL, ws) is None
    assert find_earlier(home, R.ENDED_FAILED, ws) is None


# --------------------------------------------------------------------------- #
# the two doors: the card's Stop and "stop it" in chat
# --------------------------------------------------------------------------- #
class _Running:
    """A task that has not ended (the route runs on another loop)."""

    def done(self) -> bool:
        return False


def _live_job(tmp_path: Path, home: Path, ws: Path, clip: Path) -> J.Job:
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    t, n = R.target_paths(ws, clip.name)
    state = J.new_state(source=clip.resolve(), sha256=J.file_sha256(clip), workspace=ws.resolve(), thread_id="",
                        turn_id="", local_only=False, transcriber=tr, transcript=t, notes=n)
    J.save_state(home, state)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=home))
    job = J.Job(state=state, env=env, transcriber=tr)
    job.task = _Running()  # type: ignore[assignment]
    J._LIVE[job.id] = job
    return job


def test_the_cards_stop_route_answers_at_once_and_keeps_the_press(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.routes import recording as routes

    home = tmp_path / "home"
    ws = tmp_path / "work"
    ws.mkdir()
    job = _live_job(tmp_path, home, ws, wav(ws / "call.wav", 1.0))
    app = FastAPI()
    routes.register(app, SimpleNamespace(platform=SimpleNamespace(config=SimpleNamespace(home=home), engine=None)))
    try:
        with TestClient(app) as client:
            got = client.post(f"/documents/recording/{job.id}/stop").json()
            assert got["ok"] is True
            assert got["card"]["stopping"] is True and got["card"]["stoppable"] is False
            assert job.cut_short == R.ENDED_YOU, "the hearing was told to end"
            # The press is kept: a restart now does not start it again.
            assert J.load_state(home, job.id)["stop_asked"] is True
            assert client.post("/documents/recording/rec_00000000000000ff/stop").json() == {
                "ok": False, "why": "That recording is no longer kept."}
            assert client.post("/documents/recording/not-an-id/stop").status_code == 404
    finally:
        J._LIVE.pop(job.id, None)


def test_stop_it_in_chat_stops_the_recording_named_and_makes_no_undo(tmp_path, monkeypatch):
    import shutil

    from iron_jarvis.documents.recording_tools import TranscribeRecordingTool
    from iron_jarvis.tools.base import ToolContext

    home = tmp_path / "home"
    ws = tmp_path / "work"
    ws.mkdir()
    clip = wav(ws / "call.wav", 1.0)
    other = wav(ws / "other.wav", 2.0)
    job = _live_job(tmp_path, home, ws, clip)
    copy = Path(shutil.copyfile(clip, ws / "call copy.wav"))
    hashed: list[str] = []
    real_sha = J.file_sha256
    monkeypatch.setattr(J, "file_sha256", lambda p: hashed.append(Path(p).name) or real_sha(p))
    tool = TranscribeRecordingTool()
    ctx = ToolContext(workspace=ws, session_id="chat", agent_run_id="chat",
                      config=SimpleNamespace(home=home), event_bus=None, engine=None)
    args = {"path": str(clip), "stop": True}
    try:
        assert asyncio.run(tool.capture_undo(args, ctx)) is None, "a stop makes no file: no Undo"
        res = asyncio.run(tool.execute(args, ctx))
        assert res.ok, res.error
        assert job.cut_short == R.ENDED_YOU and job.state["stop_asked"] is True
        # The words say what the record says now: the Stop is pressed and it
        # is ending (the card's "Stopping"); nothing has ended yet.
        assert res.output.startswith("Stopping call.wav. Turning it into text is being stopped: the part heard so "
                                     "far is kept as its transcript (if no words were heard yet, nothing is saved)"), \
            res.output
        assert "It has not ended yet" in res.output and "Stopped" not in res.output
        assert J.card_of(job.state)["stopping"] is True and job.state["status"] == J.STATUS_HEARING
        assert res.data["recording_id"] == job.id
        # The path named the job: the recording was not read for its hash.
        assert hashed == []
        # A copy of the same bytes elsewhere in the folder is the same job.
        again = asyncio.run(tool.execute({"path": str(copy), "stop": True}, ctx))
        assert again.ok and again.data["recording_id"] == job.id and hashed == ["call copy.wav"]
        none = asyncio.run(tool.execute({"path": str(other), "stop": True}, ctx))
        assert not none.ok and "nothing to stop" in none.error
    finally:
        J._LIVE.pop(job.id, None)
    assert tool.input_schema["properties"]["stop"]["type"] == "boolean"
