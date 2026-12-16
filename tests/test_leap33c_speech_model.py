"""Idea 33-c, decision D-33.2: a better speech model for recordings, offered
once the first time a long recording is handed in, through the model library
(idea 43).

* THE OFFER: after a recording longer than ``speech_model.LONG_SECONDS`` was
  heard by the small model that comes with the app, in a chat a person is in,
  the recording's CARD carries the offer once (from the job's record, kept on
  disk), with its cost in words (G10): the download's size, the disk it takes
  and the memory it can use. A recording whose length was not known when the
  call answered is offered in the report that brings it home. A shorter
  recording, a second long one, a phone's answer and a run nobody watches
  carry none.
* THE DOWNLOAD is pinned to the publisher's own list (size and MD5) and to the
  zip's own table of contents (file count and unpacked bytes, every file
  under the model's folder). A file that differs in any of these is refused
  by name and nothing of it is kept or used.
* ONCE IT IS HERE AND CHECKED, a recording turned into text on this PC is
  heard with it (the worker is handed its folder) and the transcript says the
  large model made it. Remove is refused while a recording is heard with it.
* CHAT reaches it: ``model_download`` with "large speech model" asks on a
  card that says its cost, then starts it; ``model_library`` lists it.

The worker child is the real one with the stand-in recognizer (CI has no Vosk
model); the network is a stand-in opener (``no_network`` is on).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import zipfile
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.documents import recording as R
from iron_jarvis.documents import recording_jobs as J
from iron_jarvis.fleet import speech_model as SM
from iron_jarvis.tools.base import ToolContext
from tests._fakes.recordings import LOCAL_CHOICE, MEETING, Deps, NotesModel, use_fake_vosk, wav

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

Usage = namedtuple("Usage", "total used free")
ROOMY = lambda path: Usage(10 ** 13, 0, 10 ** 13)  # noqa: E731


def test_the_pins_are_the_publisher_s_own():
    """Read 2026-12-16 from the publisher's model-list.json and the zip's own
    table of contents; a change here is a change of what is downloaded."""
    assert SM.SOURCE == {
        "url": "https://alphacephei.com/vosk/models/vosk-model-en-us-0.22.zip",
        "size": 1913365522,
        "md5": "228741ed058893e403dce60bdd659f42",
    }
    assert (SM.UNPACKED_BYTES, SM.FILE_COUNT) == (2865977882, 34)
    words = SM.cost_words(8 * 1024 ** 3)
    assert "1.9 GB to download" in words and "2.9 GB of disk once unpacked" in words
    assert "up to 16 GB of memory" in words and "this PC has 8 GB, so it may not fit" in words


# --------------------------------------------------------------------------- #
# a small stand-in for the publisher's zip
# --------------------------------------------------------------------------- #
def _zip(files: "dict[str, bytes] | None" = None) -> bytes:
    files = files if files is not None else {
        f"{SM.NAME}/am/final.mdl": b"acoustic" * 50,
        f"{SM.NAME}/graph/HCLG.fst": b"graph" * 40,
        f"{SM.NAME}/conf/model.conf": b"--sample-frequency=16000\n",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        # The publisher's zip holds folder entries too (8 of its 42): they
        # are not files and are not counted.
        for folder in sorted({n.rsplit("/", 1)[0] + "/" for n in files if "/" in n}):
            zf.writestr(folder, b"")
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _pin(monkeypatch, blob: bytes, *, md5: "str | None" = None, size: "int | None" = None,
         files: "int | None" = None, unpacked: "int | None" = None) -> None:
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
    monkeypatch.setattr(SM, "SOURCE", {
        "url": "https://publisher.invalid/vosk-model-en-us-0.22.zip",
        "size": len(blob) if size is None else size,
        "md5": hashlib.md5(blob).hexdigest() if md5 is None else md5,  # noqa: S324
    })
    monkeypatch.setattr(SM, "FILE_COUNT", len(infos) if files is None else files)
    monkeypatch.setattr(SM, "UNPACKED_BYTES", sum(i.file_size for i in infos) if unpacked is None else unpacked)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.close()
        return False


def _opener(blob: bytes, asked: "list | None" = None):
    def opener(url: str, timeout: float):
        if asked is not None:
            asked.append(url)
        return _Resp(blob)

    return opener


def _download(home: Path, blob: bytes, asked: "list | None" = None) -> SM.Download:
    dl = SM.Download(home, opener=_opener(blob, asked), disk_usage=ROOMY)
    SM._DOWNLOADS[SM._key(home)] = dl  # noqa: SLF001 — the one download of this home
    return dl


def _finish(dl: SM.Download) -> dict:
    dl.start()
    dl.wait(60)
    return dl.view()


@pytest.fixture(autouse=True)
def _fresh_downloads():
    SM._DOWNLOADS.clear()  # noqa: SLF001
    yield
    SM._DOWNLOADS.clear()  # noqa: SLF001
    SM._HOLDS.clear()  # noqa: SLF001


# --------------------------------------------------------------------------- #
# the download is pinned
# --------------------------------------------------------------------------- #
def test_a_download_that_matches_its_pins_is_unpacked_checked_and_installed(tmp_path, monkeypatch):
    blob = _zip()
    _pin(monkeypatch, blob)
    asked: list = []
    v = _finish(_download(tmp_path, blob, asked))
    assert v["state"] == SM.READY, v
    assert asked == [SM.SOURCE["url"]]
    assert SM.installed(tmp_path) == str(SM.model_dir(tmp_path))
    assert (SM.model_dir(tmp_path) / "am" / "final.mdl").is_file()
    left = sorted(p.name for p in SM.folder(tmp_path).iterdir())
    assert left == [SM.NAME], "the download itself and the unpacking folder are removed"


@pytest.mark.parametrize("why, pins, said", [
    ("checksum", {"md5": "0" * 32}, "its contents differ from the publisher's"),
    ("size", {"size": 10}, "larger than the publisher's"),
    ("short", {"size": 10 ** 9}, "its size differs from the publisher's"),
    ("file count", {"files": 99}, "its contents differ from the publisher's"),
    ("unpacked bytes", {"unpacked": 1}, "its contents differ from the publisher's"),
])
def test_a_download_that_differs_from_its_pins_is_refused_and_nothing_is_kept(tmp_path, monkeypatch, why, pins, said):
    blob = _zip()
    _pin(monkeypatch, blob, **pins)
    v = _finish(_download(tmp_path, blob))
    assert v["state"] == SM.FAILED, why
    assert "did not match the one its publisher released" in v["words"] and said in v["words"], v["words"]
    assert SM.installed(tmp_path) is None
    assert not SM.model_dir(tmp_path).exists()
    assert sorted(p.name for p in SM.folder(tmp_path).iterdir()) == [], "nothing of it is kept"


def test_a_zip_with_a_file_outside_the_model_s_folder_is_refused(tmp_path, monkeypatch):
    blob = _zip({f"{SM.NAME}/am/final.mdl": b"x" * 10, "elsewhere/run.bat": b"echo"})
    _pin(monkeypatch, blob)
    v = _finish(_download(tmp_path, blob))
    assert v["state"] == SM.FAILED and "outside the model's folder" in v["words"]
    assert not (tmp_path / "elsewhere").exists() and SM.installed(tmp_path) is None


def test_a_download_that_would_leave_the_drive_too_full_never_starts(tmp_path, monkeypatch):
    blob = _zip()
    _pin(monkeypatch, blob)
    asked: list = []
    dl = SM.Download(tmp_path, opener=_opener(blob, asked), disk_usage=lambda p: Usage(1000, 950, 50))
    with pytest.raises(SM.DownloadRefused, match="less than a tenth of the drive free"):
        dl.start()
    assert asked == []


def test_remove_is_refused_while_a_recording_is_heard_with_it(tmp_path, monkeypatch):
    blob = _zip()
    _pin(monkeypatch, blob)
    dl = _download(tmp_path, blob)
    assert _finish(dl)["state"] == SM.READY
    assert SM.hold(tmp_path) is True
    with pytest.raises(SM.DownloadRefused, match="being heard with the large English speech model"):
        dl.remove()
    assert SM.installed(tmp_path)
    SM.let_go(tmp_path)
    assert dl.remove()["state"] == SM.NOT_STARTED
    assert not SM.model_dir(tmp_path).exists()
    assert SM.hold(tmp_path) is False, "a model removed is never held"


# --------------------------------------------------------------------------- #
# the offer, once, and the model used once it is here
# --------------------------------------------------------------------------- #
def _rig(tmp_path: Path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    use_fake_vosk(monkeypatch, tmp_path, MEETING)
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    monkeypatch.setattr(J, "_DEPS", Deps(p, model="C:/fake/vosk-model"))
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(LOCAL_CHOICE))
    monkeypatch.setattr(J, "INLINE_WAIT_S", 200.0)
    monkeypatch.setattr(SM, "total_ram", lambda: 32 * 1024 ** 3)
    p.router.complete = NotesModel().complete
    asked: list = []
    real = J._run_worker  # noqa: SLF001

    def worker(job, request, timeout):
        asked.append(dict(request))
        return real(job, request, timeout)

    monkeypatch.setattr(J, "_run_worker", worker)
    # Which place each worker was asked for, through the REAL ``_hear_here``
    # (the large model takes the ONE large place: ``_work(large=True)``).
    real_work = J._work  # noqa: SLF001

    async def work(job, request, timeout, *, large=False):
        asked.append({"large": large})
        return await real_work(job, request, timeout, large=large)

    monkeypatch.setattr(J, "_work", work)
    ws = tmp_path / "Calls"
    ws.mkdir()
    return app, p, ws, asked


def _models(asked: list) -> list:
    return [a["model"] for a in asked if "model" in a]


def _larges(asked: list) -> list:
    return [a["large"] for a in asked if "large" in a]


def _ctx(p, ws: Path, *, session_id: str = "chat", thread_id: str = "") -> ToolContext:
    return ToolContext(workspace=ws, session_id=session_id, agent_run_id="run_1", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id=thread_id)


def _hand_in(p, ws: Path, clip: Path, *, session_id: str = "chat"):
    ctx = _ctx(p, ws, session_id=session_id)
    return asyncio.run(p.registry.invoke("transcribe_recording", {"path": str(clip)}, ctx, p.permissions, None,
                                         allowed_names={"transcribe_recording"}))


def test_the_offer_is_made_once_after_a_long_recording_and_never_after_a_short_one(tmp_path, monkeypatch):
    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    short = _hand_in(p, ws, wav(ws / "short.wav", 130.0))
    assert short.ok, short.error
    assert "larger speech model" not in short.output and "speech_model_offer" not in short.data
    assert not SM.offered(home), "a short recording leaves the offer for a long one"

    first = _hand_in(p, ws, wav(ws / "long call.wav", SM.LONG_SECONDS + 30))
    assert first.ok, first.error
    offer = first.data["speech_model_offer"]
    assert offer in first.output and "The card under the reply shows this offer" in first.output
    assert "1.9 GB to download" in offer and "2.9 GB of disk" in offer and "up to 16 GB of memory" in offer
    assert "this PC has 32 GB" in offer and "download the large speech model" in offer
    assert SM.offered(home)
    # Review: the CARD draws it, from the job's record, so it never rests on
    # the reply's wording; the card read again (GET) keeps it.
    rid = first.data["recording_id"]
    assert first.data["recording"]["speech_model_offer"] == offer
    with TestClient(app) as c:
        again = c.get(f"/documents/recording/{rid}").json()
    assert again["speech_model_offer"] == offer, "the card read again keeps the offer"
    saved = J.load_state(home, rid)
    assert J.card_of(saved)["speech_model_offer"] == offer, "kept on disk: a reopened chat's card still shows it"
    assert short.data["recording"]["speech_model_offer"] == ""

    second = _hand_in(p, ws, wav(ws / "another call.wav", SM.LONG_SECONDS + 60))
    assert second.ok, second.error
    assert "speech_model_offer" not in second.data and "larger speech model" not in second.output
    assert second.data["recording"]["speech_model_offer"] == ""
    assert _larges(_asked) == [False, False, False], "the small model takes a regular place"


def test_a_phone_answer_draws_no_card_so_it_takes_no_offer(tmp_path, monkeypatch):
    from iron_jarvis.documents import recording_tools as RT

    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    monkeypatch.setattr(RT, "_answers_the_phone", lambda: True)
    monkeypatch.setattr(RT, "_wait_s", lambda phone: 200.0)
    out = _hand_in(p, ws, wav(ws / "long call.wav", SM.LONG_SECONDS + 30))
    assert out.ok, out.error
    assert "speech_model_offer" not in out.data and "larger speech model" not in out.output
    assert not SM.offered(Path(p.config.home)), "left for a chat whose card shows it"


@pytest.mark.parametrize("reached", [True, False])
def test_a_long_recording_whose_length_was_not_known_at_the_answer_is_offered_in_its_report(
        tmp_path, monkeypatch, reached):
    """Review: the call answers within ``INLINE_WAIT_S``; a recording still
    waiting for its worker then has no length yet, so its card has no offer.
    The report that brings it home makes it, once (second, so the report's
    cut never reaches it); a report nobody read gives the mark back."""
    import threading

    from iron_jarvis.agents import chat_delivery

    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    monkeypatch.setattr(J, "INLINE_WAIT_S", 0.2)
    from iron_jarvis.documents import recording_tools as RT

    monkeypatch.setattr(RT, "_wait_s", lambda phone: 0.2)
    go = threading.Event()
    real = J._run_worker  # noqa: SLF001

    def held_worker(job, request, timeout):
        go.wait(60)
        return real(job, request, timeout)

    monkeypatch.setattr(J, "_run_worker", held_worker)
    reports: list = []

    def report_to_chat(platform, tid, report, **_kw):
        reports.append((tid, dict(report)))
        return {"ok": reached}

    monkeypatch.setattr(chat_delivery, "report_to_chat", report_to_chat)

    async def main():
        ctx = _ctx(p, ws, thread_id="thr_offer")
        out = await p.registry.invoke("transcribe_recording", {"path": str(wav(ws / "long call.wav",
                                                                                SM.LONG_SECONDS + 30))},
                                      ctx, p.permissions, None, allowed_names={"transcribe_recording"})
        assert out.ok, out.error
        assert "speech_model_offer" not in out.data and out.data["recording"]["speech_model_offer"] == ""
        assert not SM.offered(home), "no length yet: nothing taken"
        job = J.live(out.data["recording_id"])
        go.set()
        await asyncio.wait_for(job.task, 60)
        return job

    job = asyncio.run(main())
    assert reports, "the job came home as a report"
    body = reports[0][1]["words"].split("\n")
    assert body[0].startswith("The transcript is ready")
    assert "A larger speech model would hear long recordings" in body[1] and "1.9 GB to download" in body[1]
    assert sum("larger speech model" in r[1]["words"] for r in reports) == 1, "said once"
    assert J.card_of(job.state)["speech_model_offer"] == "", "the report said it; the card does not again"
    if reached:
        assert SM.offered(home) and job.state["speech_model_offer_at"] == J.OFFER_IN_REPORT
    else:
        assert not SM.offered(home), "nobody read it: the next long recording offers it"
        assert "speech_model_offer" not in job.state


def test_a_run_nobody_watches_takes_no_offer(tmp_path, monkeypatch):
    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    out = _hand_in(p, ws, wav(ws / "long call.wav", SM.LONG_SECONDS + 30), session_id="sess_rule_run")
    assert out.ok, out.error
    assert "speech_model_offer" not in out.data and not SM.offered(Path(p.config.home))


def test_once_it_is_here_recordings_are_heard_with_it_and_no_offer_is_made(tmp_path, monkeypatch):
    app, p, ws, asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    blob = _zip()
    _pin(monkeypatch, blob)
    assert _finish(_download(home, blob))["state"] == SM.READY
    out = _hand_in(p, ws, wav(ws / "long call.wav", SM.LONG_SECONDS + 30))
    assert out.ok, out.error
    assert _models(asked) == [str(SM.model_dir(home))], "the worker is handed the large model"
    assert _larges(asked) == [True], "through the real _hear_here: the ONE large place"
    assert "speech_model_offer" not in out.data
    assert out.data["recording"]["made_words"] == R.LARGE_MODEL_WORDS
    transcript = (ws / "long call transcript.md").read_text(encoding="utf-8")
    assert R.LARGE_MODEL_WORDS in transcript and R.SMALL_MODEL_WORDS not in transcript
    assert SM.held(home) == 0, "let go once the recording was heard"


def test_a_large_model_removed_before_its_recording_is_heard_is_said_never_swapped(tmp_path, monkeypatch):
    app, p, ws, asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    blob = _zip()
    _pin(monkeypatch, blob)
    dl = _download(home, blob)
    assert _finish(dl)["state"] == SM.READY
    real_choose = J.choose_now

    async def choose_then_remove(env, *, local_only):
        tr = await real_choose(env, local_only=local_only)
        await asyncio.to_thread(dl.remove)
        return tr

    monkeypatch.setattr(J, "choose_now", choose_then_remove)
    out = _hand_in(p, ws, wav(ws / "call.wav", 130.0))
    assert not out.ok
    assert "was removed before call.wav was heard" in out.error
    assert _models(asked) == [] and _larges(asked) == [], "no worker was started with the small model in its place"


# --------------------------------------------------------------------------- #
# chat and the Models tab reach it
# --------------------------------------------------------------------------- #
def test_chat_downloads_it_after_a_card_that_says_its_cost(tmp_path, monkeypatch):
    from iron_jarvis.settings.records_library import ModelDownloadTool

    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    blob = _zip()
    _pin(monkeypatch, blob)
    dl = _download(home, blob)
    tool = ModelDownloadTool(p)
    ctx = ToolContext(workspace=ws, session_id="chat", agent_run_id="run_1", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    card = asyncio.run(tool.spend_check({"model": "the large speech model"}, ctx))
    assert card.ask is True and card.once_only and card.attended_only and card.dont_ask_skips is False
    assert card.words.startswith("Downloads the large English speech model for recordings:")
    assert "of disk once unpacked" in card.words and "memory" in card.words
    out = asyncio.run(tool.execute({"model": "large speech model"}, ctx))
    assert out.ok, out.error
    assert "not finished" in out.output and "Model servers › Models" in out.output
    dl.wait(60)
    assert SM.installed(home)
    again = asyncio.run(tool.spend_check({"model": "large speech model"}, ctx))
    assert again.ask is False


def test_the_models_tab_reads_it_and_refuses_in_words(tmp_path, monkeypatch):
    app, p, ws, _asked = _rig(tmp_path, monkeypatch)
    home = Path(p.config.home)
    blob = _zip()
    _pin(monkeypatch, blob)
    SM._DOWNLOADS[SM._key(home)] = SM.Download(  # noqa: SLF001
        home, opener=_opener(blob), disk_usage=lambda path: Usage(1000, 950, 50))
    with TestClient(app) as c:
        v = c.get("/fleet/speech-model").json()
        assert v["state"] == SM.NOT_STARTED and v["title"] == SM.TITLE
        assert "of disk once unpacked" in v["cost"] and "this PC has 32 GB" in v["cost"]
        r = c.post("/fleet/speech-model/download")
        assert r.status_code == 409 and "less than a tenth of the drive free" in r.json()["detail"]


# --------------------------------------------------------------------------- #
# light on the PC: one worker with the large model at a time
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("large", [True, False])
async def test_only_one_worker_hears_with_the_large_model_at_a_time(monkeypatch, large):
    import threading

    loop = asyncio.get_running_loop()
    started: list[str] = []
    go = {"a": threading.Event(), "b": threading.Event()}
    seen = asyncio.Event()

    def worker(job, request, timeout):
        started.append(job.state["id"])
        loop.call_soon_threadsafe(seen.set)
        go[job.state["id"]].wait(30)
        return {"ok": job.state["id"]}

    monkeypatch.setattr(J, "_run_worker", worker)
    a, b = J.Job(state={"id": "a"}, env=None), J.Job(state={"id": "b"}, env=None)
    first = asyncio.ensure_future(J._work(a, {}, 10.0, large=large))  # noqa: SLF001
    await asyncio.wait_for(seen.wait(), 10)
    seen.clear()
    second = asyncio.ensure_future(J._work(b, {}, 10.0, large=large))  # noqa: SLF001
    if large:
        # A free place is taken within a turn or two of the loop; after fifty
        # the second is still waiting, and one of the two places is free.
        for _ in range(50):
            await asyncio.sleep(0)
        assert b.waiting, "the second waits for the one large place"
        assert J._places()._value == 1, "a small model's place is still free"  # noqa: SLF001
        assert started == ["a"]
        go["a"].set()
        assert await first == {"ok": "a"}
        await asyncio.wait_for(seen.wait(), 10)
        assert started == ["a", "b"]
        go["b"].set()
    else:
        await asyncio.wait_for(seen.wait(), 10)
        assert started == ["a", "b"], "the small model's two places"
        go["a"].set()
        go["b"].set()
        await first
    assert await second == {"ok": "b"}


def test_voice_typing_and_phone_notes_keep_the_small_model(tmp_path, monkeypatch):
    """The large model hears recordings only: the locator voice typing and
    phone voice notes use (``voice.vosk_model_path``) never names it."""
    from types import SimpleNamespace

    from iron_jarvis.voice import vosk_model_path

    monkeypatch.delenv("IRONJARVIS_VOSK_MODEL", raising=False)
    blob = _zip()
    _pin(monkeypatch, blob)
    assert _finish(_download(tmp_path, blob))["state"] == SM.READY
    cfg = SimpleNamespace(home=str(tmp_path), voice_vosk_model_path="")
    assert vosk_model_path(cfg) is None, "no small model here, and the large one is not offered in its place"
    (tmp_path / "vosk-model" / "am").mkdir(parents=True)
    assert vosk_model_path(cfg) == str(tmp_path / "vosk-model")
