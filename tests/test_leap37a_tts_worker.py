"""Next leaps 37-a (build-out plan R4.8, idea 37): the natural voice runs in
its OWN process, through ``core/procs`` only, and never on the event loop.

* ``voice_speak.SpeakService`` starts the worker with ``core.procs.spawn``
  and ends it with ``core.procs.kill_tree`` (never ``subprocess`` itself);
* a worker that does not answer a sentence in time is killed as a tree and
  the NEXT sentence starts a new one;
* the event loop keeps running while a sentence is in hand (a worker that
  sleeps);
* at most four sentences are in hand; Stop drops them;
* the worker's own loop (``tts_worker.serve``) answers line by line and exits
  after its idle time; the Kokoro engine pads the ids, picks the style row by
  their count and writes a 24 kHz WAV;
* the words-to-sounds step (``voice_g2p``) reads the pronunciation lists,
  forms of listed words and numbers, and spells only what no list holds;
* the files are pinned (size and hash) and a download keeps only a file that
  matches.

The worker in these tests is a stand-in (``tests/fixtures/
fake_tts_worker_leap37a.py``) with the same wire; the real model is not
downloaded here.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis import tts_worker as W
from iron_jarvis import voice_g2p as G
from iron_jarvis import voice_model as M
from iron_jarvis import voice_speak as S
from iron_jarvis.core import procs

FAKE = Path(__file__).parent / "fixtures" / "fake_tts_worker_leap37a.py"


class _Clock:
    """Real time, or five seconds a look once ``fast`` is set (a deadline
    passes without the test waiting for it)."""

    def __init__(self) -> None:
        self.fast = False
        self.extra = 0.0

    def __call__(self) -> float:
        if self.fast:
            self.extra += 5.0
        return time.monotonic() + self.extra


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@pytest.fixture()
def spawned(monkeypatch):
    """Every start through core.procs.spawn, recorded; subprocess.Popen
    called from anywhere else in voice_speak fails the test."""
    calls: list[list[str]] = []
    real = procs.spawn

    def spawn(argv, **kw):
        calls.append(list(argv))
        return real(argv, **kw)

    monkeypatch.setattr(procs, "spawn", spawn)

    # voice_speak keeps only the pipe constants of subprocess: a Popen, run
    # or call of its own would fail here.
    import subprocess as _sp

    monkeypatch.setattr(S, "subprocess", SimpleNamespace(PIPE=_sp.PIPE, DEVNULL=_sp.DEVNULL))
    return calls


def _service(tmp_path, clock=None, pids=None):
    argv = [sys.executable, str(FAKE)] + ([str(pids)] if pids else [])
    return S.SpeakService(tmp_path, argv=lambda: argv, clock=clock or time.monotonic)


def _is_wav(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WAVE"


# --------------------------------------------------------------------------- #
# the worker, through core/procs
# --------------------------------------------------------------------------- #
def test_the_worker_starts_through_core_procs_and_speaks(tmp_path, spawned):
    svc = _service(tmp_path)
    try:
        wav = asyncio.run(svc.speak("Hello there.", "af_heart"))
        assert _is_wav(wav)
        assert spawned == [[sys.executable, str(FAKE)]]
        # The same worker reads the next sentence (it loads the voice once).
        asyncio.run(svc.speak("And again.", "af_heart"))
        assert svc.started == 1 and len(spawned) == 1
    finally:
        svc.shutdown()


def test_a_hung_worker_is_killed_at_its_deadline_and_the_next_sentence_starts_a_new_one(tmp_path, spawned):
    clock = _Clock()
    pids = tmp_path / "pids.txt"
    svc = _service(tmp_path, clock=clock, pids=pids)
    try:
        asyncio.run(svc.speak("Warm up.", "af_heart"))  # a started worker: 10 s budget
        first = int(pids.read_text().split()[0])
        first_proc = svc._worker.proc
        waits: list[object] = []
        real_wait = first_proc.wait

        def wait(timeout=None):
            waits.append(timeout)
            return real_wait(timeout=timeout)

        first_proc.wait = wait
        clock.fast = True
        with pytest.raises(S.SpeakRefused) as hung:
            asyncio.run(svc.speak("Now sleep forever.", "af_heart"))
        clock.fast = False
        assert hung.value.status == 503
        assert "did not answer within 10 seconds" in hung.value.words
        assert "this computer's own voice read it" in hung.value.words  # D-37.4's words
        # Reaped when it is ended (v1.668.1): on Linux a killed child that
        # nobody waits for stays a zombie, and its pid still answers.
        assert waits and all(t is not None and t <= S.REAP_S for t in waits)  # waited for, bounded
        assert first_proc.returncode is not None
        # Killed as a tree: the process is gone.
        for _ in range(50):
            if not _pid_alive(first):
                break
            time.sleep(0.1)
        assert not _pid_alive(first)
        # The next sentence starts a NEW worker and is read.
        wav = asyncio.run(svc.speak("Back again.", "af_heart"))
        assert _is_wav(wav)
        assert svc.started == 2 and len(spawned) == 2
        second = int(pids.read_text().split()[1])
        assert second != first
    finally:
        svc.shutdown()


def test_nothing_blocks_the_loop_while_a_worker_sleeps(tmp_path, spawned):
    # A real two-second deadline: the sentence must still be in hand when the
    # loop is looked at, and end by itself.
    svc = S.SpeakService(tmp_path, argv=lambda: [sys.executable, str(FAKE)], sentence_s=2.0)

    async def run() -> tuple[int, int]:
        await svc.speak("Warm up.", "af_heart")
        ticks = 0
        stop = asyncio.Event()

        async def ticker() -> None:
            nonlocal ticks
            while not stop.is_set():
                ticks += 1
                await asyncio.sleep(0.02)

        t = asyncio.create_task(ticker())
        hung = asyncio.create_task(svc.speak("sleep now", "af_heart"))
        done, _ = await asyncio.wait({hung}, timeout=0.6)
        during = ticks
        try:
            await hung
        except S.SpeakRefused:
            pass
        stop.set()
        await t
        return during, len(done)

    try:
        during, finished_early = asyncio.run(run())
        # The sentence was still in hand after 0.6 s, and the loop ticked all
        # the while (a blocked loop ticks at most once).
        assert finished_early == 0
        assert during >= 5
    finally:
        svc.shutdown()


def test_a_worker_that_left_while_idle_is_started_again_for_the_same_sentence(tmp_path, spawned):
    svc = _service(tmp_path)
    try:
        asyncio.run(svc.speak("Warm up.", "af_heart"))
        # It ends without answering (as its idle exit would, just as a
        # sentence is written): one fresh worker reads the sentence... which
        # here says "die" again, so the fresh one ends too and it is refused
        # in words, never retried a third time.
        with pytest.raises(S.SpeakRefused) as gone:
            asyncio.run(svc.speak("please die", "af_heart"))
        assert gone.value.status == 503 and "the voice program stopped" in gone.value.words
        assert svc.started == 2
        # A worker that exited on its own is replaced on the next sentence.
        assert _is_wav(asyncio.run(svc.speak("Fine now.", "af_heart")))
        assert svc.started == 3
    finally:
        svc.shutdown()


#: Engine words that must never reach the screen (G8): an exception's
#: name, a runtime's own text, an errno.
ENGINE_WORDS = re.compile(r"[A-Za-z]*(?:Error|Exception)\b|ONNX|INVALID_PROTOBUF|No module named|\[Errno|stand-in")


@pytest.mark.parametrize(
    "sentence, plain",
    [
        # the real worker's answer when the runtime is missing from the install
        ("nomodule here", "a part it needs is missing from this install"),
        # a raw runtime error with no kind (a damaged model)
        ("onnxbad here", "its files are missing or damaged"),
        # any other raw reason with no kind
        ("please fail", "it stopped while reading"),
    ],
)
def test_a_failed_sentence_is_said_in_plain_words_never_the_workers_raw_text(tmp_path, spawned, sentence, plain):
    svc = _service(tmp_path)
    try:
        with pytest.raises(S.SpeakRefused) as bad:
            asyncio.run(svc.speak(sentence, "af_heart"))
        assert bad.value.status == 503
        assert bad.value.words == S.FELL_BACK.format(why=plain)
        assert svc.last_problem == plain
        assert not ENGINE_WORDS.search(bad.value.words), bad.value.words
        assert not ENGINE_WORDS.search(svc.last_problem)
    finally:
        svc.shutdown()


def test_every_kind_the_worker_sends_has_plain_words():
    assert set(W.KINDS) == set(S.REASONS)
    for words in S.REASONS.values():
        assert not ENGINE_WORDS.search(words)


# --------------------------------------------------------------------------- #
# the queue and Stop
# --------------------------------------------------------------------------- #
def test_at_most_four_sentences_are_in_hand_and_stop_drops_them_all(tmp_path, spawned):
    clock = _Clock()
    svc = _service(tmp_path, clock=clock)

    async def run():
        await svc.speak("Warm up.", "af_heart")
        clock.extra = 0.0
        # The first sentence hangs (in hand); three wait behind it.
        tasks = [asyncio.create_task(svc.speak(t, "af_heart")) for t in ("sleep one", "two.", "three.", "four.")]
        await asyncio.sleep(0.2)
        with pytest.raises(S.SpeakRefused) as fifth:
            await svc.speak("five.", "af_heart")
        assert fifth.value.status == 429
        out = svc.stop()
        assert out == {"stopped": True, "dropped": 4}
        clock.fast = True  # let the hung one reach its deadline
        results = await asyncio.gather(*tasks, return_exceptions=True)
        clock.fast = False
        return results

    try:
        results = asyncio.run(run())
        # Every sentence in hand when Stop came is never played: 409 for the
        # three waiting; the hung one is refused too (stopped or killed).
        assert all(isinstance(r, S.SpeakRefused) for r in results), results
        assert [r.status for r in results[1:]] == [409, 409, 409]
        # After Stop the next reply is read again.
        assert _is_wav(asyncio.run(svc.speak("Next reply.", "af_heart")))
    finally:
        svc.shutdown()


def test_a_sentence_answered_after_stop_is_not_played(tmp_path, spawned):
    svc = _service(tmp_path)

    async def run():
        await svc.speak("Warm up.", "af_heart")
        task = asyncio.create_task(svc.speak("In flight.", "af_heart"))
        await asyncio.sleep(0)  # it is in hand
        svc.stop()
        return await asyncio.gather(task, return_exceptions=True)

    try:
        (res,) = asyncio.run(run())
        assert isinstance(res, S.SpeakRefused) and res.status == 409
    finally:
        svc.shutdown()


def test_a_stop_that_names_a_reading_never_stops_a_new_one_sent_at_the_same_moment(tmp_path, spawned):
    """Esc or a new reply cancels the old reading and starts a new one at
    once: the old one's Stop may reach the daemon AFTER the new reading's
    first sentence. Only the named reading is dropped."""
    svc = _service(tmp_path)

    async def run():
        await svc.speak("Warm up.", "af_heart")
        old = asyncio.create_task(svc.speak("Old reply.", "af_heart", reply="old"))
        new = asyncio.create_task(svc.speak("New reply.", "af_heart", reply="new"))
        await asyncio.sleep(0)  # both are in hand
        out = svc.stop("old")
        res = await asyncio.gather(old, new, return_exceptions=True)
        late = await asyncio.gather(svc.speak("Late old.", "af_heart", reply="old"), return_exceptions=True)
        return out, res, late

    try:
        out, (old, new), (late,) = asyncio.run(run())
        assert out == {"stopped": True, "dropped": 1}
        assert isinstance(old, S.SpeakRefused) and old.status == 409
        assert _is_wav(new)
        # A sentence of the stopped reading that arrives later is refused too.
        assert isinstance(late, S.SpeakRefused) and late.status == 409
    finally:
        svc.shutdown()


def test_a_sentence_over_the_limit_is_refused_before_any_worker_starts(tmp_path, spawned):
    svc = _service(tmp_path)
    with pytest.raises(S.SpeakRefused) as long:
        asyncio.run(svc.speak("a" * (S.MAX_CHARS + 1), "af_heart"))
    assert long.value.status == 413
    assert spawned == [] and svc.started == 0


# --------------------------------------------------------------------------- #
# the worker's own loop and the engine
# --------------------------------------------------------------------------- #
class _FakeEngine:
    def __init__(self, folder: str) -> None:
        self.folder = folder

    def speak(self, text, voice, speed):
        if text == "boom":
            raise RuntimeError("bad sentence")
        return W.wav_bytes([0.0] * 10), 0.0


def test_the_worker_loop_answers_each_line_and_lives_on_after_a_failure():
    out: list[dict] = []
    lines = [
        json.dumps({"op": "ping"}),
        "not json",
        json.dumps({"op": "speak", "folder": "f", "text": "boom"}),
        json.dumps({"op": "speak", "folder": "f", "text": "hi", "voice": "af_heart"}),
    ]
    why = W.serve(iter(lines), lambda s: out.append(json.loads(s)), make=_FakeEngine, idle_s=5)
    assert why == "eof"
    assert out[0] == {"ok": True}
    assert out[1]["ok"] is False and "not understood" in out[1]["error"]
    assert out[2] == {"ok": False, "kind": "read", "error": "RuntimeError: bad sentence"}
    assert out[3]["ok"] is True and _is_wav(base64.b64decode(out[3]["wav"]))


def test_the_worker_names_the_kind_of_each_failure():
    """Loading: a missing runtime is "part", damaged files "files", any
    other load failure "load"; reading: "read" (an OSError "files")."""

    def make_with(exc):
        def make(folder):
            raise exc

        return make

    def ask(make):
        out: list[dict] = []
        W.serve(iter([json.dumps({"op": "speak", "folder": "f", "text": "hi"})]),
                lambda s: out.append(json.loads(s)), make=make, idle_s=5)
        return out[0]

    assert ask(make_with(ModuleNotFoundError("No module named 'onnxruntime'")))["kind"] == "part"
    assert ask(make_with(ImportError("DLL load failed while importing onnxruntime_pybind11_state")))["kind"] == "part"
    assert ask(make_with(W.FilesDamaged("the natural voice's files are missing or damaged")))["kind"] == "files"
    assert ask(make_with(FileNotFoundError(2, "No such file")))["kind"] == "files"
    assert ask(make_with(RuntimeError("[ONNXRuntimeError] : 1 : FAIL")))["kind"] == "load"
    said = ask(_FakeEngine)
    assert said["ok"] is True

    class _Breaks(_FakeEngine):
        def speak(self, text, voice, speed):
            raise ValueError("shape mismatch")

    assert ask(_Breaks)["kind"] == "read"


def test_the_worker_exits_after_its_idle_time():
    never = threading.Event()

    def lines():
        never.wait(30)
        yield from ()

    start = time.monotonic()
    # main() ends the process in on_idle; here it lets the input end.
    assert W.serve(lines(), lambda s: None, make=_FakeEngine, idle_s=0.2, on_idle=never.set) == "idle"
    assert time.monotonic() - start < 5
    assert W.IDLE_S == 300.0  # the plan's five minutes


def test_the_first_sentence_comes_back_when_the_engine_loads_native_dlls(tmp_path):
    """The real loop over a real stdin pipe, with an engine that imports
    numpy and onnxruntime on the first sentence (as KokoroEngine does). Read
    on a thread, the stdin pipe made that import wait forever on Windows."""
    import subprocess

    child = Path(__file__).parent / "fixtures" / "dll_loading_tts_worker_leap37a.py"
    proc = procs.spawn([sys.executable, str(child)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL)
    got: list[bytes] = []
    reader = threading.Thread(target=lambda: got.append(proc.stdout.readline()), daemon=True)
    try:
        proc.stdin.write((json.dumps({"op": "speak", "folder": str(tmp_path), "text": "hi"}) + "\n").encode())
        proc.stdin.flush()
        reader.start()
        reader.join(90)
        assert got and json.loads(got[0])["ok"] is True, "the first sentence never came back"
    finally:
        procs.kill_tree(proc)
        procs.release(proc)


class _FakeInput:
    def __init__(self, name):
        self.name = name


class _FakeSession:
    def __init__(self):
        self.calls: list[dict] = []

    def get_inputs(self):
        return [_FakeInput("input_ids"), _FakeInput("style"), _FakeInput("speed")]

    def run(self, _outputs, feed):
        import numpy as np

        self.calls.append(feed)
        return [np.full((1, 2400), 0.5, dtype=np.float32)]


def test_the_engine_pads_the_ids_picks_the_style_row_by_their_count_and_writes_24khz(tmp_path):
    import numpy as np

    table = np.arange(510 * 256, dtype=np.float32).reshape(510, 1, 256)
    table.tofile(tmp_path / "af_heart.bin")
    lex = G.Lexicon({"hello": "həlˈO", "world": "wˈɜɹld"})
    sess = _FakeSession()
    eng = W.KokoroEngine(tmp_path, session=sess, lexicons={"us": lex}, check=False)
    wav, seconds = eng.speak("Hello world.", "af_heart", 1.25)
    ids = sess.calls[0]["input_ids"]
    expect = [G.VOCAB[c] for c in "həlˈO wˈɜɹld."]
    assert ids.tolist() == [[0, *expect, 0]]
    assert ids.dtype == np.int64
    # The style row is the one for this many symbols (the publisher's rule).
    assert sess.calls[0]["style"].tolist() == [table[len(expect)][0].tolist()]
    assert sess.calls[0]["speed"].tolist() == [1.25]
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
        assert w.getnframes() == 2400
    assert seconds == 0.1


@pytest.mark.parametrize("sentence", ["|---|---|", "---", "```", "\U0001F600", "こんにちは。"])
def test_a_sentence_with_nothing_to_say_is_a_moment_of_silence_never_a_wav_of_no_frames(tmp_path, sentence):
    """A WAV of 0 frames cannot be decoded by the page, which then treats it as
    a failure and hands the reading to the other voice: every sentence the
    worker answers has frames, even one the model is never run for."""
    import numpy as np

    table = np.zeros((510, 1, 256), dtype=np.float32)
    table.tofile(tmp_path / "af_heart.bin")
    sess = _FakeSession()
    eng = W.KokoroEngine(tmp_path, session=sess, lexicons={"us": G.Lexicon({})}, check=False)
    wav, seconds = eng.speak(sentence, "af_heart", 1.0)
    assert sess.calls == []  # the model had nothing to read
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getnframes() > 0
    assert seconds > 0


def test_the_one_door_every_wav_goes_out_through_never_writes_one_of_no_frames():
    import numpy as np

    with wave.open(io.BytesIO(W.wav_bytes(np.zeros(0, dtype=np.float32)))) as w:
        assert w.getnframes() > 0


def test_the_engine_refuses_files_that_do_not_match_before_loading_anything(tmp_path):
    with pytest.raises(W.FilesDamaged, match="missing or damaged"):
        W.KokoroEngine(tmp_path)


# --------------------------------------------------------------------------- #
# words to sounds
# --------------------------------------------------------------------------- #
LEX = G.Lexicon(
    {
        "hello": "həlˈO", "cat": "kˈæt", "walk": "wˈɔk", "box": "bˈɑks", "dog": "dˈɔɡ", "want": "wˈɑnt",
        "one": "wˈʌn", "two": "tˈu", "five": "fˈIv", "thousand": "θˈWzᵊnd", "hundred": "hˈʌndɹᵊd",
        "fifty": "fˈɪfti", "point": "pˈYnt", "percent": "pəɹsˈɛnt", "dollars": "dˈɑləɹz",
        "read": {"DEFAULT": "ɹˈid", "VBD": "ɹˈɛd"}, "sun": "sˈʌn", "flower": "flˈWəɹ", "jump": "ʤˈʌmp",
    },
    {"Paris": "pˈɛɹɪs"},
)


def test_listed_words_forms_of_listed_words_and_numbers():
    assert G.phonemes("Hello, cat!", LEX) == "həlˈO, kˈæt!"
    assert G.phonemes("cats dogs boxes", LEX) == "kˈæts dˈɔɡz bˈɑksᵻz"
    assert G.phonemes("walked wanted jumping", LEX) == "wˈɔkt wˈɑntᵻd ʤˈʌmpɪŋ"
    assert G.phonemes("the cat's", LEX).endswith("kˈæts")
    assert G.phonemes("Read paris", LEX) == "ɹˈid pˈɛɹɪs"  # a tagged entry, the silver list
    assert G.phonemes("sunflower", LEX) == "sˈʌnflˈWəɹ"  # joined listed parts
    assert G.phonemes("1,250", LEX) == "wˈʌn θˈWzᵊnd tˈu hˈʌndɹᵊd fˈɪfti"
    assert G.phonemes("5%", LEX) == "fˈIv pəɹsˈɛnt"
    assert G.phonemes("$5", LEX) == "fˈIv dˈɑləɹz"
    assert G.phonemes("2.5", LEX) == "tˈu pˈYnt fˈIv"
    assert G.number_words(1_000_005) == "one million five"


def test_a_word_no_list_holds_is_spelled_never_sent_anywhere():
    assert G.phonemes("Xq", LEX) == "ˈɛks kjˈu"
    assert G.phonemes("NASA", LEX) == "ˈɛn ˈA ˈɛs ˈA"
    assert G.Lexicon({}, british=True).spell("z") == "zˈɛd"


def test_every_symbol_sent_to_the_model_is_one_it_knows_and_long_text_is_cut_in_pieces():
    ph = G.phonemes("hello " * 200, LEX)
    parts = G.pieces(ph)
    assert len(parts) > 1 and all(len(p) <= G.PIECE_IDS for p in parts)
    assert all(len(G.ids(p)) <= G.MAX_IDS for p in parts)
    assert set("".join(parts)) <= set(G.VOCAB)
    assert G.VOCAB["$"] == 0 and len(G.VOCAB) == 115


# --------------------------------------------------------------------------- #
# the files
# --------------------------------------------------------------------------- #
def test_every_file_is_pinned_to_one_revision_with_its_size_and_hash():
    for name, spec in M.SOURCE.items():
        url = spec["url"]
        assert (M.KOKORO_REVISION in url) or (M.MISAKI_REVISION in url), name
        assert int(spec["size"]) > 0
        if "huggingface.co" in url and name.endswith((".onnx", ".bin")):
            assert len(spec["sha256"]) == 64, name
        else:
            assert len(spec.get("sha256") or spec.get("git_sha1")) in (40, 64), name
    assert set(f"{v}.bin" for v in M.VOICES) <= set(M.SOURCE)
    assert {"us_gold.json", "us_silver.json", "gb_gold.json", "gb_silver.json"} <= set(M.SOURCE)
    assert M.size_words() == "about 108 MB"


def _source_for(tmp_path, payloads: dict[str, bytes], git: bool = False) -> dict:
    out = {}
    for name, data in payloads.items():
        spec = {"url": f"http://stand-in/{name}", "size": len(data)}
        if git:
            spec["git_sha1"] = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        else:
            spec["sha256"] = hashlib.sha256(data).hexdigest()
        out[name] = spec
    return out


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _opener(payloads: dict[str, bytes], gate: "threading.Event | None" = None):
    def open_(url, timeout):
        if gate is not None:
            gate.wait(10)
        return _Resp(payloads[url.rsplit("/", 1)[1]])

    return open_


def _roomy(_path):
    return SimpleNamespace(total=1000 * 10**9, free=900 * 10**9)


def test_a_download_keeps_only_files_that_match_and_verify_checks_both_kinds_of_hash(tmp_path):
    data = {"a.bin": b"x" * 1000, "b.json": b'{"k": "v"}'}
    src = {**_source_for(tmp_path, {"a.bin": data["a.bin"]}), **_source_for(tmp_path, {"b.json": data["b.json"]}, git=True)}
    dl = M.Download(tmp_path, source=src, opener=_opener(data), disk_usage=_roomy)
    assert dl.start()["state"] == M.DOWNLOADING
    dl.wait()
    view = dl.view()
    assert view["state"] == M.READY and view["percent"] == 100
    assert M.verify(dl.where, src)
    # A file that differs from its pin is never kept.
    src2 = _source_for(tmp_path, {"c.bin": b"z" * 10})
    dl2 = M.Download(tmp_path / "other", source=src2, opener=_opener({"c.bin": b"w" * 10}), disk_usage=_roomy)
    dl2.start()
    dl2.wait()
    v2 = dl2.view()
    assert v2["state"] == M.FAILED and "did not match" in v2["words"]
    assert not any(p.name.startswith("c.bin") for p in dl2.where.iterdir())


def test_a_download_refuses_a_full_drive_cancels_and_remove_waits_for_it(tmp_path):
    data = {"a.bin": b"x" * 1000}
    src = _source_for(tmp_path, data)
    full = M.Download(tmp_path, source=src, opener=_opener(data),
                      disk_usage=lambda _p: SimpleNamespace(total=1000, free=100))
    with pytest.raises(M.DownloadRefused, match="less than a tenth of the drive free"):
        full.start()
    gate = threading.Event()
    dl = M.Download(tmp_path / "h", source=src, opener=_opener(data, gate), disk_usage=_roomy)
    dl.start()
    # One download at a time: a second press answers with the running one.
    assert dl.start()["state"] == M.DOWNLOADING
    with pytest.raises(M.DownloadRefused, match="Cancel the download first"):
        dl.remove()
    dl.cancel()
    gate.set()
    dl.wait()
    assert dl.view()["state"] == M.CANCELLED
    assert not M.present(dl.where, src)
    dl.remove()
    assert not dl.where.exists()


@pytest.mark.parametrize(
    "exc, plain",
    [
        (lambda: __import__("urllib.error").error.URLError(__import__("socket").gaierror(11001, "getaddrinfo failed")),
         "the internet could not be reached"),
        (lambda: __import__("urllib.error").error.HTTPError("http://x", 404, "Not Found", {}, None),
         "its publisher's server did not send the file"),
        (lambda: TimeoutError("timed out"), "the connection stopped sending"),
        (lambda: __import__("urllib.error").error.URLError(TimeoutError("timed out")), "the connection stopped sending"),
        (lambda: ConnectionResetError(10054, "An existing connection was forcibly closed"),
         "the internet could not be reached"),
        (lambda: PermissionError(13, "Permission denied"), "a file could not be saved on this PC"),
        (lambda: ValueError("odd"), "something went wrong while downloading"),
    ],
)
def test_a_download_that_stops_says_why_in_plain_words(tmp_path, exc, plain):
    def open_(url, timeout):
        raise exc()

    src = _source_for(tmp_path, {"a.bin": b"x" * 10})
    dl = M.Download(tmp_path, source=src, opener=open_, disk_usage=_roomy)
    dl.start()
    dl.wait()
    view = dl.view()
    assert view["state"] == M.FAILED
    assert f"({plain})" in view["words"]
    assert not ENGINE_WORDS.search(view["words"]), view["words"]
    assert "getaddrinfo" not in view["words"] and "Errno" not in view["words"]


# --------------------------------------------------------------------------- #
# the frozen build
# --------------------------------------------------------------------------- #
def test_the_frozen_exe_serves_the_worker_without_the_cli(monkeypatch):
    monkeypatch.setattr(S.sys, "frozen", True, raising=False)
    assert S.worker_argv() == [sys.executable, "tts-worker"]
    monkeypatch.delattr(S.sys, "frozen")
    assert S.worker_argv() == [sys.executable, "-m", "iron_jarvis.tts_worker"]
    entry = (Path(__file__).parents[1] / "packaging" / "ironjarvis_entry.py").read_text(encoding="utf-8")
    entry = entry.replace("\r\n", "\n")
    assert 'TTS_WORKER_SUBCOMMAND = "tts-worker"' in entry
    assert "if argv == [TTS_WORKER_SUBCOMMAND]:\n" in entry
    assert "from iron_jarvis.tts_worker import main as tts_main" in entry


def test_every_release_reads_a_sentence_with_the_real_model_from_source_and_the_frozen_exe():
    """The real model is proven where a user would get it: release.yml fetches
    the pinned files with the app's own downloader and reads one sentence per
    accent from source, then through the frozen exe's own ``tts-worker``,
    before anything is published."""
    root = Path(__file__).parents[1]
    wf = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    job = wf.split("\n  windows-installer:\n", 1)[1].split("\n  publish:\n", 1)[0]
    assert 'run: uv run python scripts/probe_natural_voice.py "${{ runner.temp }}/ij-voice-home"\n' in job
    assert "scripts/probe_natural_voice.py $voiceHome --no-fetch --exe $exe" in job
    assert 'if ($LASTEXITCODE -ne 0) { throw "the frozen natural voice probe failed' in job
    # The source probe runs before the freeze, the frozen one after it.
    assert job.index("probe_natural_voice.py \"${{") < job.index("build_daemon.ps1") < job.index("--exe $exe")


def test_the_probe_counts_only_real_sound_as_spoken():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "probe_natural_voice_l37a", Path(__file__).parents[1] / "scripts" / "probe_natural_voice.py"
    )
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    silent = probe.measure(W.wav_bytes([0.0] * 24000))
    assert silent["audio_s"] == 1.0 and silent["peak"] < probe.MIN_PEAK
    import math

    tone = probe.measure(W.wav_bytes([0.5 * math.sin(i / 10) for i in range(24000)]))
    assert tone["rate"] == 24000 and tone["channels"] == 1 and tone["peak"] >= probe.MIN_PEAK
    # One sentence per accent, through the daemon's own SpeakService.
    assert {M.VOICES[v][1] for v, _ in probe.SENTENCES} == {"us", "gb"}
    assert "SpeakService(home, argv=lambda: argv)" in (
        Path(__file__).parents[1] / "scripts" / "probe_natural_voice.py"
    ).read_text(encoding="utf-8")
