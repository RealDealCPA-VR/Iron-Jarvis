"""The natural voice in its OWN process (next leaps 37-a, build-out plan R4.8,
idea 37): text in, the sound of it out.

:mod:`iron_jarvis.voice_speak` starts this as a child through
``core/procs.spawn`` (``ironjarvis.exe tts-worker`` when frozen, served by
``packaging/ironjarvis_entry._fast_path`` without the CLI import;
``python -m iron_jarvis.tts_worker`` from source), killed as a tree. It loads
the voice once and then answers one JSON request per line on stdin with one
JSON line on stdout:

* ``{"op": "ping"}`` -> ``{"ok": true}``
* ``{"op": "speak", "folder", "text", "voice", "speed"}`` ->
  ``{"ok": true, "wav": <base64 24 kHz mono 16-bit WAV>, "seconds": n}`` or
  ``{"ok": false, "kind": <one of KINDS>, "error": <the raw reason>}``: the
  daemon shows only the plain words for ``kind`` (``voice_speak.REASONS``)
  and keeps ``error`` for its log, never the screen (G8).

It exits by itself after :data:`IDLE_S` (5 minutes) with no request, and on
end of input (the daemon went away). The files are checked against
``voice_model.SOURCE`` (size and hash) before the model is loaded.

Imports: the standard library at the top; numpy and onnxruntime (already in
the build) only when the voice is loaded.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Iterable

from . import voice_g2p as G
from . import voice_model as M

SAMPLE_RATE = 24000
#: The worker exits after this long with no request (the plan's 5 minutes).
IDLE_S = 300.0
THREADS = 2
SPEED_MIN, SPEED_MAX = 0.5, 2.0
#: Why a sentence could not be read, as a kind the daemon words plainly:
#: the files are missing or damaged; a part it needs (onnxruntime, numpy, a
#: DLL) is missing from this install; the voice would not load from files
#: that are fine; it stopped while reading.
KINDS = ("files", "part", "load", "read")
#: Silence put between two pieces of one sentence.
GAP_S = 0.12


def wav_bytes(samples: Any, rate: int = SAMPLE_RATE) -> bytes:
    """Float samples (-1..1) as a 16-bit mono WAV file."""
    from .core._numpy import np  # noqa: PLC0415 (the one door numpy comes in through)

    pcm = (np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1.0, 1.0) * 32767.0).astype("<i2")
    if pcm.size == 0:
        # A WAV with no frames is one the page cannot decode (it would treat
        # it as a failure and hand the reading to the other voice): a sentence
        # with nothing to say is a moment of silence instead.
        pcm = np.zeros(max(1, int(rate * GAP_S)), dtype="<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class FilesDamaged(RuntimeError):
    """The files are not the ones their publisher released."""


def kind_of(exc: BaseException, *, loading: bool) -> str:
    """Which of :data:`KINDS` a failure is."""
    if isinstance(exc, ImportError):  # ModuleNotFoundError, a DLL that will not load
        return "part"
    if isinstance(exc, (FilesDamaged, OSError)):
        return "files"
    return "load" if loading else "read"


class KokoroEngine:
    """Kokoro-82M on onnxruntime. ``session`` and ``lexicons`` are for tests
    (a stand-in model and word list); otherwise both are read from the
    checked folder."""

    def __init__(
        self,
        folder: "str | Path",
        *,
        session: Any = None,
        lexicons: "dict[str, G.Lexicon] | None" = None,
        check: bool = True,
    ) -> None:
        self.folder = Path(folder)
        if check and not M.verify(self.folder):
            raise FilesDamaged("the natural voice's files are missing or damaged")
        if session is None:
            import onnxruntime as ort  # noqa: PLC0415

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = THREADS
            opts.inter_op_num_threads = 1
            opts.enable_cpu_mem_arena = False
            session = ort.InferenceSession(
                str(self.folder / M.MODEL_FILE), sess_options=opts, providers=["CPUExecutionProvider"]
            )
        self.session = session
        names = [i.name for i in session.get_inputs()]
        self.ids_name = "input_ids" if "input_ids" in names else names[0]
        self._lex: dict[str, G.Lexicon] = dict(lexicons or {})
        self._voices: dict[str, Any] = {}

    def _lexicon(self, accent: str) -> G.Lexicon:
        lex = self._lex.get(accent)
        if lex is None:
            lex = self._lex[accent] = G.Lexicon.load(self.folder, british=accent == "gb")
        return lex

    def _voice(self, voice: str) -> Any:
        from .core._numpy import np  # noqa: PLC0415 (the one door numpy comes in through)

        v = self._voices.get(voice)
        if v is None:
            v = np.fromfile(self.folder / f"{voice}.bin", dtype=np.float32).reshape(-1, 1, 256)
            self._voices[voice] = v
        return v

    def samples(self, text: str, voice: str, speed: float = 1.0) -> Any:
        from .core._numpy import np  # noqa: PLC0415 (the one door numpy comes in through)

        if voice not in M.VOICES:
            voice = M.DEFAULT_VOICE
        speed = min(SPEED_MAX, max(SPEED_MIN, float(speed or 1.0)))
        ph = G.phonemes(text, self._lexicon(M.VOICES[voice][1]))
        style_table = self._voice(voice)
        parts: list[Any] = []
        gap = np.zeros(int(SAMPLE_RATE * GAP_S), dtype=np.float32)
        for piece in G.pieces(ph):
            tokens = G.ids(piece)
            if not tokens:
                continue
            style = style_table[min(len(tokens), len(style_table) - 1)]
            out = self.session.run(None, {
                self.ids_name: np.array([[0, *tokens, 0]], dtype=np.int64),
                "style": np.asarray(style, dtype=np.float32).reshape(1, -1),
                "speed": np.array([speed], dtype=np.float32),
            })[0]
            if parts:
                parts.append(gap)
            parts.append(np.asarray(out, dtype=np.float32).reshape(-1))
        if not parts:
            # Nothing to say ('|---|---|', a lone emoji, a script the word
            # lists do not hold): a moment of silence, never zero frames.
            return np.zeros(int(SAMPLE_RATE * GAP_S), dtype=np.float32)
        return np.concatenate(parts)

    def speak(self, text: str, voice: str, speed: float = 1.0) -> tuple[bytes, float]:
        s = self.samples(text, voice, speed)
        return wav_bytes(s), round(len(s) / SAMPLE_RATE, 3)


def _answer(req: dict[str, Any], engines: dict[str, Any], make: Callable[[str], Any]) -> dict[str, Any]:
    op = req.get("op")
    if op == "ping":
        return {"ok": True}
    if op != "speak":
        return {"ok": False, "kind": "read", "error": f"unknown request {str(op)[:40]!r}"}
    folder = str(req.get("folder") or "")
    loading = False
    try:
        engine = engines.get(folder)
        if engine is None:
            loading = True
            engine = engines[folder] = make(folder)
            loading = False
        wav, seconds = engine.speak(str(req.get("text") or ""), str(req.get("voice") or ""), req.get("speed") or 1.0)
    except Exception as exc:  # noqa: BLE001 — answered as a kind, the worker lives on
        return {
            "ok": False,
            "kind": kind_of(exc, loading=loading),
            "error": f"{exc.__class__.__name__}: {str(exc)[:200]}",
        }
    return {"ok": True, "wav": base64.b64encode(wav).decode("ascii"), "seconds": seconds}


def serve(
    lines: Iterable[str],
    write: Callable[[str], None],
    *,
    make: Callable[[str], Any] = KokoroEngine,
    idle_s: float = IDLE_S,
    on_idle: "Callable[[], None] | None" = None,
) -> str:
    """The worker's loop: one answer line per request line, read and answered
    on THIS thread. Returns why it ended: ``"eof"``, or ``"idle"`` once
    ``on_idle`` was called (no request for ``idle_s``; :func:`main` ends the
    process there).

    NO THREAD READS STDIN WHILE A SENTENCE IS MADE. On Windows a DLL that
    loads (numpy's, onnxruntime's) asks the process's standard handles for
    their type, and that call waits for as long as another thread is blocked
    reading the stdin pipe: the first sentence then never came back (the
    release probe's first run, 2026-12-05; reproduced from source). The
    watchdog that ends an idle worker only reads the clock."""
    lock = threading.Lock()
    state = {"busy": False, "last": time.monotonic(), "idle": False}
    done = threading.Event()

    def _watch() -> None:
        while not done.is_set():
            with lock:
                left = idle_s - (time.monotonic() - state["last"])
                fire = not state["busy"] and left <= 0 and not state["idle"]
                if fire:
                    state["idle"] = True
            if fire:
                if on_idle is not None:
                    on_idle()
                return
            done.wait(min(max(left, 0.05), 1.0))

    threading.Thread(target=_watch, name="tts-idle", daemon=True).start()
    engines: dict[str, Any] = {}
    try:
        for line in lines:
            with lock:
                if state["idle"]:
                    break
                state["busy"] = True
            try:
                line = line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict):
                        raise ValueError("not an object")
                except ValueError:
                    write(json.dumps({"ok": False, "kind": "read", "error": "the request was not understood"}))
                    continue
                write(json.dumps(_answer(req, engines, make)))
            finally:
                with lock:
                    state["busy"] = False
                    state["last"] = time.monotonic()
    finally:
        done.set()
    with lock:
        return "idle" if state["idle"] else "eof"


def main() -> int:
    out = sys.stdout

    def _write(text: str) -> None:
        out.write(text + "\n")
        out.flush()

    def _idle() -> None:
        # The main thread is blocked reading stdin: end the process here.
        try:
            out.flush()
        finally:
            os._exit(0)

    serve(sys.stdin, _write, on_idle=_idle)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
