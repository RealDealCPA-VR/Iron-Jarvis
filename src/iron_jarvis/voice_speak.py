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
* ``POST /voice/speak/stop`` drops the queue: every sentence in hand when it
  is pressed answers 409 and is never played;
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
SENTENCE_S = 10.0
START_S = 20.0
WORKER_SUBCOMMAND = "tts-worker"

BACKENDS = ("this_pc", "system")
DEFAULT_BACKEND = "this_pc"

#: What the page says when this PC's voice could not read a reply (D-37.4).
FELL_BACK = "The natural voice could not start ({why}), so this computer's own voice read it."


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
        self._gen = 0  # raised by stop(); read and written on the event loop only
        self._in_hand = 0  # sentences in hand; event loop only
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

    async def speak(self, text: str, voice: str = "", speed: float = 1.0) -> bytes:
        """One sentence as WAV bytes. Raises :class:`SpeakRefused`."""
        text = str(text or "").strip()
        if len(text) > MAX_CHARS:
            raise SpeakRefused(413, f"A sentence to read aloud may be at most {MAX_CHARS} characters.")
        if not text:
            raise SpeakRefused(422, "There is nothing to read aloud.")
        # Checked and counted with no await between: the loop runs one
        # request at a time up to here.
        if self._in_hand >= QUEUE_MAX:
            raise SpeakRefused(429, "The natural voice already has four sentences in hand.")
        gen = self._gen
        self._in_hand += 1
        try:
            async with self._turn():
                if gen != self._gen:
                    raise SpeakRefused(409, "Stopped.")
                wav = await asyncio.to_thread(self._speak_blocking, text, voice, speed)
            if gen != self._gen:
                raise SpeakRefused(409, "Stopped.")
            return wav
        finally:
            self._in_hand -= 1

    def stop(self) -> dict[str, Any]:
        """Drop every sentence in hand (Esc, the stop button, talking over
        it). The worker is kept: it is ready for the next reply."""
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
                    self.last_problem = str(out.get("error") or "no reason was given")[:200]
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
