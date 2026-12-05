"""Speaking replies in the natural voice (next leaps 37-a, build-out plan R4.8,
idea 37 "A real voice"): the ONE owner of the voice worker.

:class:`SpeakService` keeps at most one :mod:`iron_jarvis.tts_worker` child
(started through ``core/procs.spawn``, its own kill-on-close job, killed as a
tree). ``POST /voice/speak`` hands it one sentence at a time:

* at most :data:`QUEUE_MAX` sentences are in hand at once (the one being
  spoken plus those waiting); one more is refused (429);
* each sentence has :data:`SENTENCE_S` (10 s) to come back (:data:`START_S`
  more when the worker has to start and load the voice first); a worker that
  misses it is killed as a tree and the NEXT sentence starts a new one;
* ``POST /voice/speak/stop`` drops the queue: every sentence of the page's
  reading it names (or, naming none, every sentence) in hand when it is
  pressed answers 409 and is never played; a new reading sent at the same
  moment carries another name and is read;
* the pipe is read on a worker thread (``asyncio.to_thread``) with a reader
  thread per child, so nothing waits on the event loop;
* the child exits by itself after five idle minutes (``tts_worker.IDLE_S``);
  the next sentence starts a new one.

WHICH VOICE (:func:`speak_capability`): ``voice_speak_backend`` is
``"this_pc"`` (the default) or ``"system"`` (the Windows voice, read by the
page). This PC's voice is used only when its files are downloaded
(``voice_model``); until then the page reads with the Windows voice, as it
always has, and Settings offers the download. When this PC's voice cannot
start, the page reads that reply with the Windows voice and says why in one
line (D-37.4); a cloud voice is never used here.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from . import voice_model as M

#: The longest sentence one request may carry (the page splits replies into
#: sentences; a longer one is refused, never cut).
MAX_CHARS = 400
QUEUE_MAX = 4
#: How many stopped readings are remembered (a late sentence of one is
#: still refused).
STOPPED_KEPT = 64
SENTENCE_S = 10.0
START_S = 20.0
#: How long an ended worker is waited for once it is killed, so it is reaped:
#: on Linux and macOS a killed child stays a zombie (its pid still answers)
#: until its parent waits for it. After a kill this takes milliseconds.
REAP_S = 2.0
WORKER_SUBCOMMAND = "tts-worker"

BACKENDS = ("this_pc", "system")
DEFAULT_BACKEND = "this_pc"

#: What the page says when this PC's voice could not read a reply (D-37.4).
FELL_BACK = "The natural voice could not start ({why}), so this computer's own voice read it."

#: The worker's reason (``tts_worker.KINDS``) in plain words: the ONLY words
#: of a worker's refusal that reach the screen (the chat's one line, Settings'
#: "The last time it could not start", the doctor). Its raw text (an
#: exception's name, a runtime's message) goes to the log (G8, north star 7).
REASONS = {
    "files": "its files are missing or damaged",
    "part": "a part it needs is missing from this install",
    "load": "it could not load the voice",
    "read": "it stopped while reading",
}

log = logging.getLogger(__name__)


def reason_kind(raw: str) -> str:
    """The kind of a raw reason that came with none (an older worker): the
    words in it decide, else "it stopped while reading"."""
    low = str(raw or "").lower()
    if any(w in low for w in ("modulenotfounderror", "importerror", "no module named", "dll load failed")):
        return "part"
    if any(w in low for w in ("missing or damaged", "no_suchfile", "invalid_protobuf", "filenotfounderror",
                              "no such file")):
        return "files"
    return "read"


def plain_reason(answer: "dict[str, Any]") -> str:
    """A worker's ``{"ok": false}`` answer as plain words; its raw text is
    logged (masked), never returned."""
    raw = str(answer.get("error") or "")
    kind = str(answer.get("kind") or "")
    if kind not in REASONS:
        kind = reason_kind(raw)
    try:
        from .providers.failure_words import mask_failure_text  # noqa: PLC0415

        shown = mask_failure_text(raw)
    except Exception:  # noqa: BLE001
        shown = kind
    try:
        log.warning("the natural voice could not read a sentence (%s): %s", kind, shown[:500])
    except Exception:  # noqa: BLE001 — logging never breaks the answer
        pass
    return REASONS[kind]


class SpeakRefused(Exception):
    """A request answered in words with an HTTP status."""

    def __init__(self, status: int, words: str) -> None:
        super().__init__(words)
        self.status = status
        self.words = words


def worker_argv() -> list[str]:
    """The frozen exe's hidden subcommand, or the module from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.tts_worker"]


class _Worker:
    def __init__(self, proc: Any) -> None:
        self.proc = proc
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.fresh = True
        threading.Thread(target=self._read, name="tts-worker-out", daemon=True).start()

    def _read(self) -> None:
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.lines.put(raw)
        except Exception:  # noqa: BLE001 — a closed pipe ends the reader
            pass
        finally:
            self.lines.put(None)

    def alive(self) -> bool:
        try:
            return self.proc.poll() is None
        except Exception:  # noqa: BLE001
            return False


class SpeakService:
    """One per home (:func:`service_for`)."""

    def __init__(
        self,
        home: "str | os.PathLike[str]",
        *,
        argv: "Callable[[], Sequence[str]] | None" = None,
        sentence_s: float = SENTENCE_S,
        start_s: float = START_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.home = Path(home)
        self.where = M.folder(home)
        self._argv = argv or worker_argv
        self.sentence_s = sentence_s
        self.start_s = start_s
        self._clock = clock
        self._lock = threading.Lock()  # the worker and its pipe: one sentence at a time
        self._worker: _Worker | None = None
        # What is in hand and what was stopped: read and written only under
        # this lock, never held across an await.
        self._state = threading.Lock()
        self._gen = 0  # raised by a Stop of everything
        self._in_hand = 0
        self._by_reply: dict[str, int] = {}
        self._stopped: "dict[str, None]" = {}  # readings stopped, newest last
        self._turns: "dict[int, asyncio.Lock]" = {}
        self.last_problem = ""
        self.started = 0  # workers started (the tests read it)

    # -- the event loop side -----------------------------------------------
    def _turn(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._turns.get(id(loop))
        if lock is None:
            lock = self._turns[id(loop)] = asyncio.Lock()
        return lock

    async def speak(self, text: str, voice: str = "", speed: float = 1.0, reply: str = "") -> bytes:
        """One sentence as WAV bytes. ``reply`` names the page's reading it
        belongs to (a Stop of that reading drops it; a new reading is not
        touched). Raises :class:`SpeakRefused`."""
        text = str(text or "").strip()
        if len(text) > MAX_CHARS:
            raise SpeakRefused(413, f"A sentence to read aloud may be at most {MAX_CHARS} characters.")
        if not text:
            raise SpeakRefused(422, "There is nothing to read aloud.")
        reply = str(reply or "")[:80]
        with self._state:  # checked and counted under one lock
            if self._in_hand >= QUEUE_MAX:
                raise SpeakRefused(429, "The natural voice already has four sentences in hand.")
            if reply and reply in self._stopped:
                raise SpeakRefused(409, "Stopped.")
            gen = self._gen
            self._in_hand += 1
            self._by_reply[reply] = self._by_reply.get(reply, 0) + 1

        def dropped() -> bool:
            with self._state:
                return gen != self._gen or (bool(reply) and reply in self._stopped)

        try:
            async with self._turn():
                if dropped():
                    raise SpeakRefused(409, "Stopped.")
                wav = await asyncio.to_thread(self._speak_blocking, text, voice, speed)
            if dropped():
                raise SpeakRefused(409, "Stopped.")
            return wav
        finally:
            with self._state:
                self._in_hand -= 1
                left = self._by_reply.get(reply, 1) - 1
                if left > 0:
                    self._by_reply[reply] = left
                else:
                    self._by_reply.pop(reply, None)

    def stop(self, reply: str = "") -> dict[str, Any]:
        """Drop the sentences in hand (Esc, the stop button, talking over
        it): those of the reading ``reply`` names, or every one when it names
        none. The worker is kept: it is ready for the next reply."""
        reply = str(reply or "")[:80]
        with self._state:
            if reply:
                dropped = self._by_reply.get(reply, 0)
                self._stopped[reply] = None
                while len(self._stopped) > STOPPED_KEPT:
                    self._stopped.pop(next(iter(self._stopped)))
            else:
                dropped = self._in_hand
                self._gen += 1
        return {"stopped": True, "dropped": dropped}

    # -- the worker thread side --------------------------------------------
    def _spawn(self) -> _Worker:
        from .core import procs  # noqa: PLC0415

        proc = procs.spawn(
            list(self._argv()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.started += 1
        return _Worker(proc)

    def _end(self, worker: "_Worker | None") -> None:
        if worker is None:
            return
        from .core import procs  # noqa: PLC0415

        try:
            procs.kill_tree(worker.proc)
            try:
                worker.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001 — bounded; a kill that failed is not waited on longer
                pass
        finally:
            try:
                procs.release(worker.proc)
            except Exception:  # noqa: BLE001
                pass
            for pipe in (getattr(worker.proc, "stdin", None), getattr(worker.proc, "stdout", None)):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass

    def _ask(self, worker: _Worker, req: dict[str, Any], budget: float) -> dict[str, Any]:
        """Write one request and wait for its line, at most ``budget`` s."""
        worker.proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
        worker.proc.stdin.flush()
        end = self._clock() + budget
        while True:
            left = end - self._clock()
            if left <= 0:
                raise TimeoutError
            try:
                raw = worker.lines.get(timeout=min(left, 0.5))
            except queue.Empty:
                continue
            if raw is None:
                raise EOFError
            try:
                out = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue  # not an answer line
            if isinstance(out, dict):
                return out

    def _speak_blocking(self, text: str, voice: str, speed: float) -> bytes:
        req = {"op": "speak", "folder": str(self.where), "text": text, "voice": voice or M.DEFAULT_VOICE,
               "speed": float(speed or 1.0)}
        with self._lock:
            for attempt in (1, 2):
                worker = self._worker
                if worker is None or not worker.alive():
                    self._end(worker)
                    worker = self._worker = self._spawn()
                budget = self.sentence_s + (self.start_s if worker.fresh else 0.0)
                was_fresh = worker.fresh
                try:
                    out = self._ask(worker, req, budget)
                except TimeoutError:
                    self._end(worker)
                    self._worker = None
                    self.last_problem = f"it did not answer within {int(budget)} seconds"
                    raise SpeakRefused(503, FELL_BACK.format(why=self.last_problem)) from None
                except (EOFError, OSError, ValueError):
                    # It ended (its idle exit just as we wrote, or a crash).
                    self._end(worker)
                    self._worker = None
                    if attempt == 1 and not was_fresh:
                        continue  # an old worker that left: one fresh try
                    self.last_problem = "the voice program stopped"
                    raise SpeakRefused(503, FELL_BACK.format(why=self.last_problem)) from None
                worker.fresh = False
                if not out.get("ok"):
                    self.last_problem = plain_reason(out)
                    raise SpeakRefused(503, FELL_BACK.format(why=self.last_problem))
                try:
                    wav = base64.b64decode(str(out.get("wav") or ""), validate=True)
                except ValueError:
                    wav = b""
                if not wav:
                    self.last_problem = "it sent no sound back"
                    raise SpeakRefused(503, FELL_BACK.format(why=self.last_problem))
                self.last_problem = ""
                return wav
        raise SpeakRefused(503, FELL_BACK.format(why="the voice program stopped"))  # pragma: no cover

    def check_blocking(self, word: str = "Ready.") -> "tuple[bool, str]":
        """The doctor's check: the worker starts and speaks one word.
        BLOCKING, bounded by the sentence and start budgets."""
        try:
            wav = self._speak_blocking(word, M.DEFAULT_VOICE, 1.0)
        except SpeakRefused as exc:
            return False, self.last_problem or exc.words
        return wav[:4] == b"RIFF", ""

    def shutdown(self) -> None:
        with self._lock:
            self._end(self._worker)
            self._worker = None

    def with_worker_stopped(self, fn: Callable[[], Any]) -> Any:
        """Run ``fn`` (Remove) with the worker ended and none able to start
        until it returns: the same lock every sentence takes."""
        with self._lock:
            self._end(self._worker)
            self._worker = None
            return fn()

    def running(self) -> bool:
        w = self._worker
        return w is not None and w.alive()


_SERVICES: dict[str, SpeakService] = {}
_SERVICES_LOCK = threading.Lock()


def service_for(home: "str | os.PathLike[str]") -> SpeakService:
    key = str(Path(home).resolve())
    with _SERVICES_LOCK:
        s = _SERVICES.get(key)
        if s is None:
            s = _SERVICES[key] = SpeakService(home)
        return s


def backend_of(config: Any) -> str:
    raw = str(getattr(config, "voice_speak_backend", "") or "").strip().lower()
    return raw if raw in BACKENDS else DEFAULT_BACKEND


def voice_of(config: Any) -> str:
    raw = str(getattr(config, "voice_speak_voice", "") or "").strip()
    return raw if raw in M.VOICES else M.DEFAULT_VOICE


def speak_capability(platform: Any) -> dict[str, Any]:
    """``{available, engine, backend, voice, voices, why, words, download}``:
    ONE answer for the page, Settings and the doctor. ``engine`` is what
    reads replies now: ``this_pc`` only when it is chosen AND its files are
    here; else ``system``. Never raises."""
    cfg = platform.config
    home = cfg.home
    backend = backend_of(cfg)
    dl = M.download_for(home).view()
    ready = dl["state"] == M.READY
    if backend == "system":
        why, words = "system_chosen", "Replies are read by this computer's own voice (chosen in Settings, Voice)."
    elif not ready:
        why = "not_downloaded"
        words = (
            f"Replies are read by this computer's own voice until the natural voice is downloaded "
            f"({dl['size']}): Settings, Voice."
        )
    else:
        why, words = "", "Replies are read by the natural voice on this PC."
    available = backend == "this_pc" and ready
    return {
        "available": available,
        "engine": "this_pc" if available else "system",
        "backend": backend,
        "voice": voice_of(cfg),
        "voices": [{"id": vid, "name": name, "accent": accent} for vid, (name, accent) in M.VOICES.items()],
        "why": why,
        "words": words,
        "last_problem": service_for(home).last_problem,
        "max_chars": MAX_CHARS,
        "download": dl,
    }
