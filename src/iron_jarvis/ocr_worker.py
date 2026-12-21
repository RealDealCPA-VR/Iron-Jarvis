"""Windows OCR in its OWN process (v1.410.2) — the ONLY module that touches WinRT.

WHY A SEPARATE PROCESS (a user bug, 2026-10-30): after an update the daemon
stopped answering on every start, and the freeze trace (logs/daemon-freeze.txt)
showed the same two threads each time: a Build terminal being restored was
parked inside Windows' ``CreateProcessW`` starting the Store PowerShell, and
the OCR self-test (``GET /onboarding`` → the doctor's ``check_local_ocr``) was
parked at the first WinRT object it creates (``InMemoryRandomAccessStream()``).
A WinRT call made through the ``winrt`` bindings HOLDS PYTHON'S GIL while it
waits, so when Windows stalled that activation every thread in the daemon —
the event loop, the freeze watcher's re-arm, ``/health`` — stopped, and the
desktop's watchdog killed and restarted it, over and over.

So no WinRT code runs in the daemon at all. :mod:`.documents.local_ocr` starts
this module as a short-lived child (``ironjarvis.exe ocr-worker`` when frozen,
served by ``packaging/ironjarvis_entry._fast_path`` without the CLI import;
``python -m iron_jarvis.ocr_worker`` from source), hands it ONE JSON request on
stdin, and kills it when its deadline passes. A stalled Windows call can then
cost one OCR answer, never the app. ``tests/test_ocr_isolation_v14102.py``
fails if any other module imports ``winrt`` or this one.

Protocol: newline-delimited JSON on stdin/stdout (one JSON object per line,
ASCII). Works both as a warm persistent worker (idle auto-exit after
:data:`IDLE_S`) and in one-shot EOF mode (legacy callers).
* ``{"op": "ping"}`` → ``{"ok": true, "pid": int}``
* ``{"op": "languages"}`` → ``{"languages": [tag, ...]}``
* ``{"op": "recognize", "image_paths": [path, ...], "deadline_s": n}`` or
  ``{"op": "recognize", "pngs": [base64, ...], "deadline_s": n}`` or
  ``{"op": "recognize", "image_path": path, "deadline_s": n}`` or
  ``{"op": "recognize", "image_b64": base64, "deadline_s": n}`` →
  ``{"texts": [str | null, ...]}`` (null = that page failed or ran past n;
  single-item requests also carry ``"text"``).
Imports stay stdlib + winrt: this runs from the frozen exe's fast path.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

#: Exit after this long with no request (warm worker idle timeout).
IDLE_S = 120.0

_LOOP: "asyncio.AbstractEventLoop | None" = None
_OCR_ENGINE: Any = None
_OCR_ENGINE_CHECKED = False


def _engine() -> Any:
    from winrt.windows.media.ocr import OcrEngine  # noqa: PLC0415

    return OcrEngine


def _event_loop() -> asyncio.AbstractEventLoop:
    """Single reused event loop across pages and warm requests."""
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP


def _get_ocr_engine() -> Any:
    """Lazily create and cache the OcrEngine instance across pages/requests."""
    global _OCR_ENGINE, _OCR_ENGINE_CHECKED
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_ENGINE_CHECKED:
        return None
    engine_cls = _engine()
    engine = engine_cls.try_create_from_user_profile_languages()
    if engine is None:
        # The user's display language has no OCR pack; use one that does.
        from winrt.windows.globalization import Language  # noqa: PLC0415

        for tag in languages_here():
            engine = engine_cls.try_create_from_language(Language(tag))
            if engine is not None:
                break
    _OCR_ENGINE = engine
    _OCR_ENGINE_CHECKED = True
    return engine


def _reset_ocr_engine() -> None:
    global _OCR_ENGINE, _OCR_ENGINE_CHECKED
    _OCR_ENGINE = None
    _OCR_ENGINE_CHECKED = False


def languages_here() -> "list[str]":
    try:
        return [str(lang.language_tag) for lang in _engine().available_recognizer_languages]
    except Exception:  # noqa: BLE001
        return []


async def _recognize_async(png: bytes) -> str:
    from winrt.windows.graphics.imaging import BitmapDecoder  # noqa: PLC0415
    from winrt.windows.storage.streams import (  # noqa: PLC0415
        DataWriter,
        InMemoryRandomAccessStream,
    )

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    engine = _get_ocr_engine()
    if engine is None:
        return ""
    try:
        result = await engine.recognize_async(bitmap)
    except Exception:
        _reset_ocr_engine()
        raise
    return "\n".join(str(line.text) for line in result.lines)


def recognize_here(png: bytes, deadline_s: float) -> "str | None":
    try:
        return _event_loop().run_until_complete(asyncio.wait_for(_recognize_async(png), timeout=deadline_s))
    except Exception:  # noqa: BLE001 — TimeoutError included
        return None


def _bytes_from_path(raw: Any) -> "bytes | None":
    try:
        path = str(raw or "")
        if not path:
            return None
        return Path(path).read_bytes()
    except OSError:
        return None


def _bytes_from_b64(raw: Any) -> "bytes | None":
    try:
        if not isinstance(raw, (str, bytes)):
            return None
        return base64.b64decode(raw)
    except Exception:  # noqa: BLE001
        return None


def answer(request: Any) -> dict:
    op = request.get("op") if isinstance(request, dict) else None
    if op == "ping":
        return {"ok": True, "pid": os.getpid()}
    if op == "languages":
        return {"languages": languages_here()}
    if op == "recognize":
        try:
            deadline = float(request.get("deadline_s") or 20.0)
        except (TypeError, ValueError):
            deadline = 20.0
        if "image_path" in request:
            png = _bytes_from_path(request.get("image_path"))
            text = recognize_here(png, deadline) if png is not None else None
            return {"texts": [text], "text": text}
        if "image_b64" in request:
            png = _bytes_from_b64(request.get("image_b64"))
            text = recognize_here(png, deadline) if png is not None else None
            return {"texts": [text], "text": text}
        texts: list[str | None] = []
        if "image_paths" in request:
            for item in request.get("image_paths") or []:
                png = _bytes_from_path(item)
                texts.append(recognize_here(png, deadline) if png is not None else None)
            return {"texts": texts}
        for item in request.get("pngs") or []:
            if isinstance(item, dict):
                if "image_path" in item:
                    png = _bytes_from_path(item.get("image_path"))
                else:
                    png = _bytes_from_b64(item.get("image_b64"))
            else:
                png = _bytes_from_b64(item)
            texts.append(recognize_here(png, deadline) if png is not None else None)
        return {"texts": texts}
    return {"error": "unknown request"}


def serve(
    lines: Iterable[str],
    write: Callable[[str], None],
    *,
    idle_s: float = IDLE_S,
    on_idle: "Callable[[], None] | None" = None,
) -> str:
    """Line-by-line JSON loop (same no-stdin-thread watchdog pattern as
    ``tts_worker.serve``). Works for both persistent warm sessions and
    one-shot EOF callers. Returns ``"eof"`` or ``"idle"``."""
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

    threading.Thread(target=_watch, name="ocr-idle", daemon=True).start()
    try:
        for line in lines:
            with lock:
                if state["idle"]:
                    break
                state["busy"] = True
            try:
                text = line.strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except Exception:  # noqa: BLE001
                    req = {}
                write(json.dumps(answer(req)))
            finally:
                with lock:
                    state["busy"] = False
                    state["last"] = time.monotonic()
    finally:
        done.set()
    with lock:
        return "idle" if state["idle"] else "eof"


def _idle_limit() -> float:
    raw = os.environ.get("IRONJARVIS_WORKER_IDLE_S")
    if raw:
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            pass
    return IDLE_S


def main(argv: "list[str] | None" = None) -> int:
    del argv
    in_buf = getattr(sys.stdin, "buffer", None)
    out_buf = getattr(sys.stdout, "buffer", None)
    lines: Iterable[str] = (
        (raw.decode("utf-8", errors="replace") for raw in iter(in_buf.readline, b""))
        if in_buf is not None
        else sys.stdin
    )

    def _write(text: str) -> None:
        if out_buf is not None:
            out_buf.write((text + "\n").encode("ascii"))
            out_buf.flush()
        else:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()

    def _idle() -> None:
        try:
            if out_buf is not None:
                out_buf.flush()
            else:
                sys.stdout.flush()
        finally:
            os._exit(0)

    try:
        serve(lines, _write, idle_s=_idle_limit(), on_idle=_idle)
    finally:
        if _LOOP is not None and not _LOOP.is_closed():
            try:
                _LOOP.close()
            except Exception:  # noqa: BLE001
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
