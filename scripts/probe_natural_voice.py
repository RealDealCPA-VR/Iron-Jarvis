"""Prove the natural voice speaks with the REAL model (next leaps 37-a).

    python scripts/probe_natural_voice.py HOME [--exe PATH] [--no-fetch]

1. The pinned files (``iron_jarvis.voice_model.SOURCE``) are brought into
   ``HOME/models/voice`` by the app's OWN downloader (``voice_model.Download``:
   each file checked by size and hash before it is kept). A folder whose
   files already match downloads nothing. ``--no-fetch`` only checks them.
2. One sentence per accent (American ``af_heart``, British ``bm_george``) is
   read through ``voice_speak.SpeakService``, the daemon's own path: the
   worker child started through ``core/procs``, bounded by
   ``START_S + SENTENCE_S`` for the first sentence (it loads the model) and
   ``SENTENCE_S`` after. From source the worker is
   ``python -m iron_jarvis.tts_worker``; with ``--exe`` it is the frozen
   build's own ``ironjarvis.exe tts-worker``, exactly as the packaged daemon
   starts it.

Prints one JSON line and exits 0 only when every sentence came back as a
24 kHz mono WAV with at least half a second of sound that is not silence.

``.github/workflows/release.yml`` runs it twice before anything is
published: from source, and on the frozen exe. It is never run on a test
machine's own home: give it a scratch folder.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import io
import json
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from iron_jarvis import voice_model as M  # noqa: E402
from iron_jarvis import voice_speak as S  # noqa: E402

SENTENCES = (
    ("af_heart", "Hello. This is the natural voice, reading one sentence on this computer in 5 seconds."),
    ("bm_george", "Good afternoon. The natural voice reads this reply with a British accent."),
    # The longest piece the page asks for at once (naturalVoice.PIECE_CHARS,
    # 80 characters): made within the daemon's 10 seconds after the load.
    ("af_heart", "When the report is ready, I will put it in the shared folder and send the link."),
)
#: A sentence must hold at least this much sound, and be louder than this
#: (of 32767), to count as spoken.
MIN_AUDIO_S = 0.5
MIN_PEAK = 1000


def fetch(home: Path) -> dict:
    dl = M.Download(home)
    started = time.monotonic()
    view = dl.start()
    while dl.running():
        dl.wait(10.0)
        v = dl.view()
        print(f"downloading the natural voice: {v['percent']}%", file=sys.stderr, flush=True)
    view = dl.view()
    return {"state": view["state"], "words": view["words"], "seconds": round(time.monotonic() - started, 1)}


def measure(wav: bytes) -> dict:
    with wave.open(io.BytesIO(wav), "rb") as w:
        rate, channels, width, frames = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        pcm = w.readframes(frames)
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    peak = max((abs(x) for x in samples), default=0)
    return {"rate": rate, "channels": channels, "width": width, "audio_s": round(frames / rate, 2) if rate else 0,
            "peak": peak, "wav_bytes": len(wav)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("home")
    ap.add_argument("--exe", default="")
    ap.add_argument("--no-fetch", action="store_true")
    args = ap.parse_args()
    home = Path(args.home).resolve()
    out: dict = {"ok": False, "folder": str(M.folder(home))}
    if not args.no_fetch:
        out["download"] = fetch(home)
    if not M.verify(M.folder(home)):
        out["problem"] = "the natural voice's files are missing or do not match their pins"
        print(json.dumps(out))
        return 1
    if args.exe:
        argv = [str(Path(args.exe).resolve()), S.WORKER_SUBCOMMAND]
    else:
        argv = [sys.executable, "-m", "iron_jarvis.tts_worker"]
    out["argv"] = argv
    svc = S.SpeakService(home, argv=lambda: argv)
    said = []
    ok = True
    try:
        for voice, text in SENTENCES:
            t0 = time.monotonic()
            try:
                wav = asyncio.run(svc.speak(text, voice))
            except S.SpeakRefused as exc:
                said.append({"voice": voice, "ok": False, "words": exc.words,
                             "wall_s": round(time.monotonic() - t0, 2)})
                ok = False
                continue
            row = {"voice": voice, "accent": M.VOICES[voice][1], **measure(wav),
                   "wall_s": round(time.monotonic() - t0, 2)}
            row["ok"] = (
                row["rate"] == 24000 and row["channels"] == 1 and row["width"] == 2
                and row["audio_s"] >= MIN_AUDIO_S and row["peak"] >= MIN_PEAK
            )
            ok = ok and row["ok"]
            said.append(row)
    finally:
        svc.shutdown()
    out["sentences"] = said
    out["workers_started"] = svc.started
    out["budget_first_s"] = S.START_S + S.SENTENCE_S
    out["ok"] = ok and svc.started == 1
    if not out["ok"]:
        out["in_process"] = in_process(M.folder(home))
    print(json.dumps(out))
    return 0 if out["ok"] else 1


def in_process(where: Path) -> dict:
    """After a failure: the same engine run in THIS process, stage by stage,
    so the log says which stage is slow or which one raised."""
    import traceback

    from iron_jarvis import tts_worker as W

    stages: dict = {}
    t = time.monotonic()
    try:
        engine = W.KokoroEngine(where)
        stages["load_s"] = round(time.monotonic() - t, 2)
        for voice, text in SENTENCES:
            t = time.monotonic()
            wav, seconds = engine.speak(text, voice)
            stages[voice] = {"speak_s": round(time.monotonic() - t, 2), "audio_s": seconds, **measure(wav)}
    except Exception:  # noqa: BLE001 — reported, this is a diagnosis
        stages["error"] = traceback.format_exc()[-1500:]
    return stages


if __name__ == "__main__":
    raise SystemExit(main())
