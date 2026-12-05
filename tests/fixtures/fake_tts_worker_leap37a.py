"""A stand-in for ``iron_jarvis.tts_worker`` (next leaps 37-a tests): the same
wire (one JSON request per line in, one JSON line out), no model.

The sentence decides what it does:
* contains "sleep": never answers (a hung worker);
* contains "die": exits without answering (a worker that ended);
* contains "fail": answers ``{"ok": false}`` with a raw reason and no kind
  (as an older worker would);
* contains "nomodule": answers as the real worker does when its runtime is
  missing from the install (kind "part", the raw ModuleNotFoundError);
* contains "onnxbad": a raw runtime error with no kind (a damaged model);
* anything else: a tiny WAV file whose only sample count is the text's length.

It writes its own pid on start into the file named by the first argument
(when given), so a test can see that a killed worker is gone.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import time
import wave


def _wav(n: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * max(1, n))
    return buf.getvalue()


def main() -> int:
    if len(sys.argv) > 1:
        with open(sys.argv[1], "a", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("op") == "ping":
            out = {"ok": True}
        else:
            text = str(req.get("text") or "")
            if "sleep" in text:
                time.sleep(600)
                continue
            if "die" in text:
                return 0
            if "nomodule" in text:
                out = {"ok": False, "kind": "part", "error": "ModuleNotFoundError: No module named 'onnxruntime'"}
            elif "onnxbad" in text:
                out = {"ok": False, "error": "[ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Load model failed"}
            elif "fail" in text:
                out = {"ok": False, "error": "RuntimeError: the stand-in was told to fail"}
            else:
                out = {"ok": True, "wav": base64.b64encode(_wav(len(text))).decode("ascii"), "seconds": 0.01}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
