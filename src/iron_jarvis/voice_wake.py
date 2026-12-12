"""Listen for "Hey Jarvis" (next leaps 37-c, R5.30, D-37.3).

OFF UNTIL THE USER TURNS IT ON (``Config.wake_word``). While it is on, the
desktop shell keeps one hidden window that holds the microphone, and its
main process streams that microphone's 16 kHz mono PCM16 to the
``/voice/wake`` socket (daemon/routes/voice.py). There the
bundled offline speech model listens with a TWO-PHRASE grammar,
``["hey jarvis", "[unk]"]``: it can only ever say "hey jarvis" or "I don't
know", so nothing else that is said is turned into words at all, and nothing
it hears is kept, logged or sent anywhere. Hearing the phrase answers
``{"wake": true}``; the shell then opens Quick Ask listening, as the talk key
does.

Paused under Emergency stop (``paused_why``, read for every frame), while the
PC is locked and on battery below 20% (both decided by the shell, which
closes the microphone; on a system whose lock it cannot hear, Linux, the shell
never opens this socket at all). The decoding is CPU work: it runs off the event loop
(``feed`` goes through ``asyncio.to_thread``), and ``METER`` measures the
processor time it really takes so Settings can show it (the master plan:
"CPU use measured ... the Settings row shows it").
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from typing import Any, Callable

#: The phrase, as the recognizer spells it.
WAKE_PHRASE = "hey jarvis"
#: The recognizer's whole vocabulary: the phrase, or "not the phrase".
WAKE_GRAMMAR: tuple[str, ...] = ("hey jarvis", "[unk]")
SAMPLE_RATE = 16000
#: One frame is at most one second of audio; anything bigger is dropped
#: unread (the page sends a quarter of a second at a time).
MAX_FRAME_BYTES = SAMPLE_RATE * 2
#: After the phrase is heard, the same stream says so again only after this.
COOLDOWN_S = 3.0
#: The processor share is measured over this much of the latest listening.
CPU_WINDOW_S = 60.0

#: Why the socket will not listen right now ("" = it listens).
PAUSED_OFF = "off"
PAUSED_EMERGENCY = "emergency_stop"


def now() -> float:
    """The clock the socket's cooldown reads (tests put their own in)."""
    return time.monotonic()


def grammar_json() -> str:
    """The grammar as the recognizer takes it (a JSON list)."""
    return json.dumps(list(WAKE_GRAMMAR))


def paused_why(config: Any) -> str:
    """Why ``/voice/wake`` must not listen now: ``"off"`` (the setting is
    not on), ``"emergency_stop"`` (Emergency stop is engaged), or ``""``.
    Read live for every frame: a settings write flips the attribute in
    place. Pure."""
    from .agents.orchestrator import emergency_stop_on

    if getattr(config, "wake_word", False) is not True:
        return PAUSED_OFF
    if emergency_stop_on(config):
        return PAUSED_EMERGENCY
    return ""


def heard_wake(text: Any) -> bool:
    """Does the recognizer's text hold the phrase ("hey" then "jarvis")?
    The grammar's other word is ``[unk]``, so ``"[unk] hey jarvis"`` counts
    and ``"hey [unk]"`` does not. Pure."""
    words = str(text or "").lower().split()
    return any(words[i] == "hey" and words[i + 1] == "jarvis" for i in range(len(words) - 1))


def recognizer(model: Any) -> Any:
    """A 16 kHz recognizer for *model* that knows the two phrases only.
    BLOCKING (the first call imports the native library): run it in a worker
    thread."""
    import vosk

    return vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar_json())


def feed(rec: Any, pcm: bytes) -> tuple[bool, float]:
    """Decode one frame: ``(heard, cpu_seconds)``. BLOCKING (Kaldi decode is
    CPU-bound): run it in a worker thread. On the phrase the recognizer is
    reset, so the same words are never heard twice. The words themselves go
    nowhere: only the yes/no leaves this function."""
    t0 = time.thread_time()
    done = rec.AcceptWaveform(pcm)
    try:
        raw = json.loads(rec.Result() if done else rec.PartialResult())
    except (TypeError, ValueError):
        raw = {}
    text = raw.get("text" if done else "partial", "") if isinstance(raw, dict) else ""
    hit = heard_wake(text)
    if hit:
        try:
            rec.Reset()
        except Exception:  # noqa: BLE001 — an older binding: the cooldown still holds
            pass
    return hit, max(0.0, time.thread_time() - t0)


class WakeMeter:
    """What listening costs, measured: the processor seconds the decoding
    took over the last ``CPU_WINDOW_S`` of listening, as a share of this
    PC's whole processor (all its cores, as Task Manager counts). Thread-safe
    (one lock for every read and write). ``clock`` is injectable."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, cores: int | None = None) -> None:
        self._clock = clock
        self._cores = max(1, int(cores or os.cpu_count() or 1))
        self._lock = threading.Lock()
        self._samples: deque[tuple[float, float]] = deque()
        self._streams = 0
        self._since: float | None = None

    def started(self) -> None:
        with self._lock:
            if self._streams == 0:
                # A fresh listen: measured from now, never against an old one.
                self._since = self._clock()
                self._samples.clear()
            self._streams += 1

    def ended(self) -> None:
        with self._lock:
            self._streams = max(0, self._streams - 1)

    def add(self, cpu_seconds: float) -> None:
        with self._lock:
            now = self._clock()
            self._samples.append((now, max(0.0, float(cpu_seconds))))
            self._trim(now)

    def _trim(self, now: float) -> None:
        while self._samples and now - self._samples[0][0] > CPU_WINDOW_S:
            self._samples.popleft()

    def snapshot(self) -> dict[str, Any]:
        """``{listening, cpu_percent, measured_seconds}``: ``cpu_percent`` is
        None until something was measured in the window."""
        with self._lock:
            now = self._clock()
            self._trim(now)
            listening = self._streams > 0
            if not self._samples or self._since is None:
                return {"listening": listening, "cpu_percent": None, "measured_seconds": 0.0}
            span = min(CPU_WINDOW_S, max(now - self._since, 1.0))
            used = sum(c for _, c in self._samples)
            share = used / span / self._cores * 100.0
            return {"listening": listening, "cpu_percent": round(share, 2), "measured_seconds": round(span, 1)}


#: The one meter the route and the status share.
METER = WakeMeter()


def status(config: Any, meter: WakeMeter | None = None) -> dict[str, Any]:
    """``GET /voice/wake/status``: whether it is on, why it is paused (by
    Iron Jarvis; the PC being locked or on battery is the desktop app's),
    whether a microphone is streaming, and what that costs."""
    snap = (meter or METER).snapshot()
    return {
        "on": getattr(config, "wake_word", False) is True,
        "paused": paused_why(config) if getattr(config, "wake_word", False) is True else "",
        **snap,
    }
