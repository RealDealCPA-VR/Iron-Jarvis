"""The REAL worker loop (``tts_worker.serve`` over this process's stdin, as
``tts_worker.main`` runs it) with an engine that loads native DLLs (numpy and
onnxruntime) only when the first sentence comes, as KokoroEngine does
(next leaps 37-a). On Windows a DLL load waits while another thread is
blocked reading the stdin pipe, so a loop that read stdin on a thread never
answered the first sentence."""

from __future__ import annotations

import sys

from iron_jarvis import tts_worker as W


class _Engine:
    def __init__(self, folder: str) -> None:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401

    def speak(self, text, voice, speed):
        return W.wav_bytes([0.0] * 10), 0.0


def main() -> int:
    def write(text: str) -> None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    W.serve(sys.stdin, write, make=_Engine)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
