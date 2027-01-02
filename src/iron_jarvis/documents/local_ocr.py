"""OCR ON THIS PC — Windows' built-in text recognizer (C-05).

A scanned W-2 or a phone photo of a 1099 used to be readable only by sending
its pages to a VISION MODEL (:mod:`.ocr`). With no vision model among the
user's local models the job stopped there, and with a cloud one connected the
scan left the machine. This module reads the page ON THIS PC, offline, with
the OCR engine Windows 10/11 ships (``Windows.Media.Ocr``), and :mod:`.ocr`
tries it BEFORE the vision call: text layer → this → vision model only when
this came back empty or doubtful.

WHY THIS ENGINE (measured 2026-09-11 on fictional W-2 / 1099 forms — clean,
noisy, rotated, half-resolution): Windows OCR and RapidOCR (ONNX) found the
SAME values (W-2 10/10 on every variant, 1099 7/8 — both missed a masked
``***-**-4321``), but Windows OCR took 0.02–0.10 s a page against 0.6–1.7 s
(+1.9 s warm-up), adds 2.8 MB of bindings against ~130 MB (OpenCV alone is
112 MB), and needs no model files. Its one weakness is that it reports no
confidence scores, so :func:`_judge` decides "doubtful" from the text itself.

PRIVACY IS THE POINT: nothing here touches the network. The engine is part of
Windows; the page bytes go from this process to the OS and back.

NEVER RAISES. Every entry point returns ``None`` (engine missing, no OCR
language installed, a decode failure, the per-page deadline) and the caller
falls back to exactly the pre-C-05 behaviour — the same asymmetry rule as
:mod:`.pdf_classify`: an engine that is absent or broken may never make the
app read LESS of a document than before.

BLOCKING: every call waits on a short-lived worker PROCESS
(:mod:`iron_jarvis.ocr_worker`, v1.410.2 — a WinRT call holds the GIL while it
waits, and a stalled one froze the whole daemon), so these functions are only
ever called through ``asyncio.to_thread`` (the v1.153.1 rule); calling one on a
thread whose loop is running returns ``None`` instead of freezing it.
"""

from __future__ import annotations

import asyncio
import atexit
import io
import json
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: What every note that carries locally-read text says. Parsed by
#: ``attachment_rag.ocr_pages_spent`` (local pages cost no vision call) and by
#: ``ocr.ocr_document`` (which cache record a result belongs in) — a CONTRACT.
LOCAL_NOTE = "read on this PC by machine OCR"
#: Added for pages whose text is mostly figures: machine OCR can misread a
#: digit, and on a tax form one digit is the whole point.
CHECK_FIGURES = "check the figures"
#: A local result that :func:`_judge` doubts and no vision model could improve
#: on. Kept (never read less) but NEVER cached, so a later run with a vision
#: model connected can do better.
LOW_CONFIDENCE = "low confidence"

#: Seconds one page may take before we give up on it and let the vision path
#: (or the honest note) take over. Measured 0.02–0.10 s on this machine.
PAGE_DEADLINE_S = 20.0
#: C16-B13 (P1): Hard bounds on batched local OCR worker calls so a 50-page
#: scan + 3-way rotation retry never holds ``_POOL._lock`` for 50 minutes.
BATCH_DEADLINE_S = 120.0
WORKER_CHUNK_DEADLINE_S = 60.0
MAX_WORKER_BATCH = 16
MAX_ROTATION_RETRY_PAGES = 16

#: Tests switch the engine off for the whole offline suite (``conftest``) so the
#: existing vision-path tests stay deterministic on every runner; the tests for
#: this module switch it back on or inject a fake recognizer.
_FORCED_OFF = False

_AVAILABLE: "bool | None" = None
_AVAIL_LOCK = threading.Lock()
_SELF_TEST: "dict[str, Any] | None" = None


@dataclass
class OcrResult:
    """One locally recognized page."""

    text: str
    #: ``False`` when :func:`_judge` doubts the text (too little, or mostly
    #: symbols) — the caller then prefers a vision model if one is connected.
    confident: bool
    #: Mostly figures: the note adds :data:`CHECK_FIGURES`.
    number_heavy: bool
    seconds: float
    engine: str = "Windows OCR"


# ------------------------------------------------------------- switches ---


def local_enabled(config: Any = None) -> bool:
    """Is local OCR switched on? ``config.ocr_local`` (default on), the
    ``IRONJARVIS_OCR_LOCAL=0`` override, and the test-suite switch."""
    if _FORCED_OFF:
        return False
    env = str(os.environ.get("IRONJARVIS_OCR_LOCAL", "")).strip().lower()
    if env in ("0", "false", "off", "no"):
        return False
    value = getattr(config, "ocr_local", True)
    return True if value is None else bool(value)


#: v1.410.2 — THE ENGINE RUNS IN ITS OWN PROCESS (:mod:`iron_jarvis.ocr_worker`).
#: A WinRT call holds Python's GIL while it waits, and on 2026-10-30 a stalled
#: WinRT activation in the OCR self-test froze the whole daemon on every start
#: (the desktop's watchdog restarted it, and it froze again). Here nothing
#: touches WinRT: each request starts a short-lived child, hands it one JSON
#: request on stdin, and kills it when its deadline passes.
WORKER_SUBCOMMAND = "ocr-worker"
#: How long the child may take to start (import the bindings) on top of the
#: work itself. A frozen fast-path start is ~0.3 s; a cold source start ~2 s.
WORKER_START_S = 15.0
#: The whole "which OCR languages are installed" question.
LANGUAGES_TIMEOUT_S = 20.0


#: Bound on reaping a killed warm worker child.
REAP_S = 2.0


def _worker_argv() -> "list[str]":
    """How to start the worker: the frozen exe's hidden subcommand (served by
    ``packaging/ironjarvis_entry._fast_path``), else this interpreter."""
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.ocr_worker"]


class _WorkerChild:
    def __init__(self, proc: Any, argv: "list[str]", on_eof: Any = None) -> None:
        self.proc = proc
        self.argv = argv
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.fresh = True
        self._on_eof = on_eof
        threading.Thread(target=self._read, name="ocr-worker-out", daemon=True).start()

    def _read(self) -> None:
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.lines.put(raw)
        except Exception:  # noqa: BLE001 — closed pipe ends reader
            pass
        finally:
            self.lines.put(None)
            try:
                self.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
            if self._on_eof is not None:
                try:
                    self._on_eof(self)
                except Exception:  # noqa: BLE001
                    pass

    def alive(self) -> bool:
        try:
            return self.proc.poll() is None
        except Exception:  # noqa: BLE001
            return False


class _WorkerPool:
    """Lazy warm persistent OCR worker (mirrors ``voice_speak.SpeakService``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._child: "_WorkerChild | None" = None
        self._shutdown_registered = False
        self.started = 0

    def _end(self, child: "_WorkerChild | None") -> "list[int]":
        if child is None:
            return []
        from ..core import procs  # noqa: PLC0415

        pid = getattr(child.proc, "pid", None)
        try:
            if sys.platform == "win32" or child.alive():
                procs.kill_tree(child.proc)
            try:
                child.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                procs.release(child.proc)
            except Exception:  # noqa: BLE001
                pass
            for pipe in (getattr(child.proc, "stdin", None), getattr(child.proc, "stdout", None)):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass
        return [int(pid)] if pid else []

    def _reap_if_current(self, child: _WorkerChild) -> None:
        with self._lock:
            if self._child is child:
                self._child = None
                self._end(child)

    def _on_end_all(self, session_id: "str | None") -> "list[int]":
        return self.close() if session_id is None else []

    def _spawn(self, cmd: "list[str]") -> _WorkerChild:
        from ..core import procs  # noqa: PLC0415

        if not self._shutdown_registered:
            self._shutdown_registered = True
            atexit.register(self.close)
            procs.add_end_hook(self._on_end_all)
        proc = procs.spawn(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.started += 1
        return _WorkerChild(proc, cmd, on_eof=self._reap_if_current)

    def _read_answer(self, child: _WorkerChild, budget: float) -> dict:
        end = time.monotonic() + budget
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                raw = child.lines.get(timeout=min(left, 0.25))
            except queue.Empty:
                continue
            if raw is None:
                raise EOFError
            try:
                out = json.loads(raw.decode("ascii", errors="replace"))
            except ValueError:
                continue
            if isinstance(out, dict):
                return out

    def ask(self, request: dict, timeout: float) -> "dict | None":
        cmd = list(_worker_argv())
        with self._lock:
            for attempt in (1, 2):
                child = self._child
                if child is not None and (not child.alive() or child.argv != cmd):
                    self._end(child)
                    child = self._child = None
                if child is None:
                    try:
                        child = self._child = self._spawn(cmd)
                    except Exception:  # noqa: BLE001 — missing program, refused spawn
                        return None
                was_fresh = child.fresh
                budget = float(timeout) + (WORKER_START_S if was_fresh else 0.0)
                try:
                    child.proc.stdin.write((json.dumps(request) + "\n").encode("ascii"))
                    child.proc.stdin.flush()
                    out = self._read_answer(child, budget)
                except TimeoutError:
                    self._end(child)
                    self._child = None
                    return None
                except (EOFError, OSError, ValueError):
                    self._end(child)
                    self._child = None
                    if attempt == 1 and not was_fresh:
                        continue  # warm worker exited on idle or crashed: retry once
                    return None
                child.fresh = False
                return out
        return None

    def running(self) -> bool:
        child = self._child
        return child is not None and child.alive()

    def close(self) -> "list[int]":
        with self._lock:
            child = self._child
            self._child = None
            return self._end(child)


_POOL = _WorkerPool()


def close_worker() -> "list[int]":
    """Stop the warm OCR worker child if running."""
    return _POOL.close()


def _ask_worker(request: dict, timeout: float) -> "dict | None":
    """One request to the warm OCR worker (spawned lazily, auto-exits when
    idle); ``None`` on any failure or when the child runs past ``timeout``
    (+ ``WORKER_START_S`` on cold start; its whole process tree is killed then).
    BLOCKING — never on the event loop. Never raises."""
    return _POOL.ask(request, timeout)


def languages() -> "list[str]":
    """OCR recognizer languages installed on this PC (``[]`` when none, no
    engine, or the worker did not answer). BLOCKING. Never raises."""
    if sys.platform != "win32":
        return []
    out = _ask_worker({"op": "languages"}, max(5.0, LANGUAGES_TIMEOUT_S - WORKER_START_S))
    langs = (out or {}).get("languages")
    return [str(x) for x in langs] if isinstance(langs, list) else []


def available() -> bool:
    """The engine imports AND at least one OCR language is installed.
    Cached for the process; never raises."""
    global _AVAILABLE
    if _AVAILABLE is not None:
        return _AVAILABLE
    with _AVAIL_LOCK:
        if _AVAILABLE is None:
            _AVAILABLE = bool(languages())
    return _AVAILABLE


# ------------------------------------------------------------ recognition ---


def recognize_many(
    pngs: "list[bytes]",
    *,
    deadline_s: float = PAGE_DEADLINE_S,
    batch_deadline_s: float = BATCH_DEADLINE_S,
) -> "list[str | None]":
    """Text Windows OCR reads off each PNG — reuses the warm OCR worker across
    batches, passing temporary PNG file paths so multi-MB scans avoid base64
    JSON serialization bloat. ``None`` for a page that failed or ran past
    ``deadline_s`` or ``batch_deadline_s``. BLOCKING — call through
    ``asyncio.to_thread``; inside a running loop it refuses."""
    if sys.platform != "win32" or not pngs:
        return [None] * len(pngs)
    try:
        asyncio.get_running_loop()
        return [None] * len(pngs)  # never block a running event loop
    except RuntimeError:
        pass
    try:
        raw_per_page = float(deadline_s)
    except (TypeError, ValueError):
        raw_per_page = PAGE_DEADLINE_S
    if not math.isfinite(raw_per_page) or raw_per_page <= 0:
        raw_per_page = PAGE_DEADLINE_S
    per_page = max(0.1, min(raw_per_page, WORKER_CHUNK_DEADLINE_S))
    try:
        raw_batch_cap = float(batch_deadline_s)
    except (TypeError, ValueError):
        raw_batch_cap = BATCH_DEADLINE_S
    if not math.isfinite(raw_batch_cap):
        raw_batch_cap = BATCH_DEADLINE_S
    batch_cap = max(0.0, min(raw_batch_cap, BATCH_DEADLINE_S))
    overall_budget = min(batch_cap, per_page * len(pngs))
    if overall_budget <= 0:
        return [None] * len(pngs)
    overall_end = time.monotonic() + overall_budget
    results: list[str | None] = []
    for start in range(0, len(pngs), MAX_WORKER_BATCH):
        chunk = pngs[start : start + MAX_WORKER_BATCH]
        remaining = overall_end - time.monotonic()
        if remaining <= 0:
            results.extend([None] * (len(pngs) - start))
            break
        chunk_timeout = min(per_page * len(chunk), remaining, WORKER_CHUNK_DEADLINE_S)
        out: "dict | None"
        try:
            with tempfile.TemporaryDirectory(prefix="ij-ocr-") as tmpdir:
                paths: list[str] = []
                for idx, png in enumerate(chunk):
                    p = Path(tmpdir) / f"page-{idx:04d}.png"
                    p.write_bytes(png)
                    paths.append(str(p))
                request: dict[str, Any] = {
                    "op": "recognize",
                    "image_paths": paths,
                    "deadline_s": per_page,
                }
                out = _ask_worker(request, chunk_timeout)
        except OSError:
            import base64  # noqa: PLC0415

            request = {
                "op": "recognize",
                "pngs": [base64.b64encode(p).decode("ascii") for p in chunk],
                "deadline_s": per_page,
            }
            out = _ask_worker(request, chunk_timeout)
        texts = (out or {}).get("texts")
        if not isinstance(texts, list) or len(texts) != len(chunk):
            results.extend([None] * (len(pngs) - start))
            break
        results.extend(t if isinstance(t, str) else None for t in texts)
    return results


_ORIG_RECOGNIZE_MANY = recognize_many


def recognize_png(png: bytes, *, deadline_s: float = PAGE_DEADLINE_S) -> "str | None":
    """Text Windows OCR reads off one PNG, ``None`` on any failure or when the
    deadline passes. BLOCKING — call through ``asyncio.to_thread``."""
    return recognize_many([png], deadline_s=deadline_s)[0]


def _to_png(data: bytes) -> "bytes | None":
    """Any image Pillow can open → an upright RGB PNG the engine accepts,
    within its size limit. ``None`` = undecodable."""
    from PIL import Image, ImageOps  # noqa: PLC0415

    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            rgb = im.convert("RGB")
            limit = 10000  # OcrEngine.MaxImageDimension on Windows 10/11
            if max(rgb.size) > limit:
                scale = limit / max(rgb.size)
                rgb = rgb.resize((int(rgb.width * scale), int(rgb.height * scale)))
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


_TOKEN = re.compile(r"\S+")
_NUMERIC = re.compile(r"^[\$\(]?[-+]?\d[\d,.\-/]*%?\)?$")


def _judge(text: str) -> "tuple[bool, bool]":
    """``(confident, number_heavy)`` for text the engine returned.

    Windows OCR reports no confidence, so doubt is read off the text itself:
    too little of it for a page, or mostly symbols (the signature of a photo
    of something that is not text, or a page read sideways)."""
    tokens = _TOKEN.findall(text or "")
    alnum = sum(ch.isalnum() for ch in text or "")
    if alnum < 20 or not tokens:
        return False, False
    junk = sum(
        1 for t in tokens if sum(ch.isalnum() for ch in t) < max(1, len(t) // 2)
    )
    confident = junk / len(tokens) <= 0.4
    digits = sum(ch.isdigit() for ch in text)
    numeric = sum(1 for t in tokens if _NUMERIC.match(t))
    number_heavy = digits >= 0.15 * alnum or numeric >= 8
    return confident, number_heavy


def _rotated_pngs(png: bytes) -> "list[bytes]":
    """Generate 90° CW, 180°, and 270° CW rotated RGB PNGs from a normalized
    PNG for orientation fallback when 0° returns empty or low-confidence text."""
    from PIL import Image  # noqa: PLC0415

    out: list[bytes] = []
    try:
        with Image.open(io.BytesIO(png)) as im:
            rgb = im.convert("RGB")
            for op in (
                Image.Transpose.ROTATE_270,  # 90° clockwise
                Image.Transpose.ROTATE_180,  # 180°
                Image.Transpose.ROTATE_90,   # 270° clockwise
            ):
                buf = io.BytesIO()
                rgb.transpose(op).save(buf, format="PNG")
                out.append(buf.getvalue())
    except Exception:  # noqa: BLE001
        return []
    return out


def _ocr_quality(result: "OcrResult | None") -> "tuple[int, int, int]":
    """Ranking key for choosing the best page orientation: confident reads beat
    doubtful reads, then more non-junk tokens, then more alphanumeric chars."""
    if result is None:
        return (0, 0, 0)
    tokens = _TOKEN.findall(result.text or "")
    good = sum(
        1 for t in tokens if sum(ch.isalnum() for ch in t) >= max(1, len(t) // 2)
    )
    alnum = sum(ch.isalnum() for ch in result.text or "")
    return (1 if result.confident else 0, good, alnum)


def local_ocr_many(
    blobs: "list[bytes]", *, deadline_s: float = PAGE_DEADLINE_S
) -> "list[OcrResult | None]":
    """Read page images (PNG/JPEG/…) on this PC — ONE worker process for all
    of them (v1.410.2). Each entry is ``None`` when the engine is unavailable,
    the image cannot be decoded, its deadline passes, or it came back with no
    text.

    Pages whose upright (0°) read came back empty or doubtful while the worker
    succeeded are retried at 90°, 180°, and 270° in ONE batched worker pass so
    sideways and upside-down scans (e.g. a 1099-S scanned landscape) recover
    locally without vision calls or manual rotation scripts. BLOCKING. Never
    raises."""
    out: "list[OcrResult | None]" = [None] * len(blobs)
    try:
        if not blobs or not available():
            return out
        pngs = [_to_png(b) for b in blobs]
        live = [i for i, png in enumerate(pngs) if png is not None]
        if not live:
            return out
        t0 = time.perf_counter()
        batch_end = time.monotonic() + BATCH_DEADLINE_S
        if recognize_many is _ORIG_RECOGNIZE_MANY:
            texts = recognize_many(
                [pngs[i] for i in live],  # type: ignore[misc]
                deadline_s=deadline_s,
                batch_deadline_s=BATCH_DEADLINE_S,
            )
        else:
            texts = recognize_many([pngs[i] for i in live], deadline_s=deadline_s)  # type: ignore[misc]
        each = (time.perf_counter() - t0) / len(live)
        retry_indices: list[int] = []
        for i, text in zip(live, texts):
            if text is None:
                # Worker failed or timed out on this page — do not multiply
                # timeouts by sending three rotated copies.
                continue
            cleaned = text.strip()
            if cleaned:
                confident, number_heavy = _judge(cleaned)
                out[i] = OcrResult(
                    text=cleaned,
                    confident=confident,
                    number_heavy=number_heavy,
                    seconds=each,
                )
            if out[i] is None or not out[i].confident:
                retry_indices.append(i)
        rem_batch = batch_end - time.monotonic()
        if retry_indices and rem_batch > 0:
            bounded_retries = retry_indices[:MAX_ROTATION_RETRY_PAGES]
            rot_pngs: list[bytes] = []
            rot_owners: list[int] = []
            for i in bounded_retries:
                for cand in _rotated_pngs(pngs[i]):  # type: ignore[arg-type]
                    rot_pngs.append(cand)
                    rot_owners.append(i)
            if rot_pngs:
                t1 = time.perf_counter()
                if recognize_many is _ORIG_RECOGNIZE_MANY:
                    rot_texts = recognize_many(
                        rot_pngs,
                        deadline_s=deadline_s,
                        batch_deadline_s=max(0.0, batch_end - time.monotonic()),
                    )
                else:
                    rot_texts = recognize_many(rot_pngs, deadline_s=deadline_s)
                rot_each = (time.perf_counter() - t1) / max(1, len(bounded_retries))
                for i, rtext in zip(rot_owners, rot_texts):
                    if not rtext or not rtext.strip():
                        continue
                    cleaned = rtext.strip()
                    confident, number_heavy = _judge(cleaned)
                    cand_res = OcrResult(
                        text=cleaned,
                        confident=confident,
                        number_heavy=number_heavy,
                        seconds=each + rot_each,
                    )
                    if _ocr_quality(cand_res) > _ocr_quality(out[i]):
                        out[i] = cand_res
    except Exception:  # noqa: BLE001
        return [None] * len(blobs)
    return out


def local_ocr_bytes(
    data: bytes, *, deadline_s: float = PAGE_DEADLINE_S
) -> "OcrResult | None":
    """Read one page image (PNG/JPEG/…) on this PC. ``None`` when the engine
    is unavailable, the image cannot be decoded, the deadline passes, or the
    page came back with no text at all. BLOCKING. Never raises."""
    return local_ocr_many([data], deadline_s=deadline_s)[0]


def local_ocr_image(path: "str | Path") -> "OcrResult | None":
    """THE CHAT HOOK: read an image FILE on this PC — for an attached photo the
    answering model cannot see. ``None`` = nothing read (engine missing, not an
    image, unreadable). BLOCKING (``asyncio.to_thread``). Never raises."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return local_ocr_bytes(data)


def read_pages(
    blobs: "list[bytes]", numbers: "list[int]", config: Any = None
) -> "dict[int, OcrResult]":
    """Read each harvested page image on this PC — ``{page number: result}``
    for the pages that produced text (C-05).

    BLOCKING (one worker process for all the pages), so :mod:`.ocr` calls it through a
    single ``asyncio.to_thread`` hop rather than one per page. Switched off,
    or with no engine here, it returns ``{}`` and every page takes the vision
    path exactly as before."""
    out: dict[int, OcrResult] = {}
    if not local_enabled(config) or not available():
        return out
    # v1.410.2: one worker process for every page of the document.
    for number, result in zip(numbers, local_ocr_many(list(blobs))):
        if result is not None:
            out[number] = result
    return out


def note_for(result: "OcrResult | None") -> str:
    """The words a caller shows beside locally read text."""
    if result is None:
        return ""
    bits = [LOCAL_NOTE]
    if not result.confident:
        bits.append(LOW_CONFIDENCE)
    if result.number_heavy or not result.confident:
        bits.append(CHECK_FIGURES)
    return " — ".join(bits)


# ------------------------------------------------------------ self-test ---

#: Pre-rendered 900x160 1-bit PNG reading "IRON JARVIS 4821" (1,075 bytes).
#: Keeping this static image avoids importing Pillow (PIL / _imaging.pyd) into
#: the daemon on GET /onboarding or /doctor when no image is being processed.
_SELF_TEST_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAA4QAAACgAQAAAAB84J8rAAAD+klEQVR42u2aP24jNxSHP44n"
    "NgtjTSCNq2SOsGUqZ3ITHSEHcBb0QkXKHEEXCXbsE/gEwQhwoSIFlYoyRsMUnL8r7SIZGls9"
    "FgJEvpkP7/G9Hx8hqcC3HfuMbz2EKEQhClGIQhSiEIUoRCEKUYhCFKIQhShEIQpRiG9APKqv"
    "G+/1WxG3PCoFvFBwNAQTJzmUBKU0T8DT3vLH4U19LGDD7ozJgQBUECwlwLHkoDuPf08g7sDS"
    "gB8XfQ1AWUTDFmqABnYHeH5N3scALTRftG3AAXjYYCmDBZtAbGhVO/8twjkAamNhDVx5D+DA"
    "UgWoCIt9VKFtad4pa2nHRQXchI4L/qfLMQB1C/XU+H/7qCzesKpOTa4HZ8pYPTXhwjuunPvK"
    "FvyHqP6MW2HqaaBqD5B5DegumjFt85xGX8/SbJECWDTTZMg+y4su5JZWZ573mec5rR5ryB1m"
    "XKyauJt5TRuny27FqOheleajil/Ht+TluUf6sJeK8JBGrACPrsconqTiHdCO6tpmacQs1sMZ"
    "I0dTDDvcmD6Fu4+lxN613A1TuphGcaYNgQsLvE8hqpOZ0MG08vgSzCYKQUHm0SRnTsUauJ/W"
    "mDHARFdeon8lqnk1EPRFipIf+9pTg460cedehiBHm9rCbzr1fAwqz8Y6n537qjDc4yzk42lY"
    "sqKv0cVRzSeu9aKg+7O6sz0APAIFliWiOiPqUWDH87CKDt2xjWJfAh+BDSX4Io345RANYf6V"
    "Zwg5YKnBlWnEQWqKnuDLvAauBpN3fR6HC+8mTyw7kS/OOPuQw42/hR95AlB1E0Wuvb70UNkk"
    "H/+c6+s4Lif93Q9tJ3IG4CEtc4ZYjlLuwMX6NHY96JIvoEHB8TKNaGK2rydlcqY+PwGP+omC"
    "exqdWB3V8Go35pKP9ak583Zv0ojjsZj1wqpC6OvzE9H/aQW6Io2YO9rJybQHnuB+tsPzsVlU"
    "jrNNK6PyqAZwN3MrM5O/uL8hzcfMd7eAk87eVPDX+PUm+LuoAol3KwWFjcXW+7KOfY2GjGLS"
    "yAE1ts1Tb3MNVFHFys8creHvrv3YDnuRo1OJHzB1zL+Yg9vQ9ThD41PYQY5c6BusBGKJ3lEP"
    "LXBVoSM8AxX93vCxe+qfV73srJr3UflrKG0vmvUYVt/1PmY33MqDhkelU2/lWciGflVvs9aA"
    "sVFMrQX0QedDmi2M6axDtt0t4CQlmrF29aC1hUsmmgobBSEHcvKmP7k+jLa9Z6slneqZPmfF"
    "7Th/S9H5VMIv3aV21S3fXi3uHtVUqo7fjUL2EE7ldP99Q+rYK/nfoxCFKEQhClGIQhSiEIUo"
    "RCEKUYhCFKIQhShEIQpRiEIUohCFKEQhCnEy/gVw5EN6JKpGjwAAAABJRU5ErkJggg=="
)


def self_test() -> "dict[str, Any]":
    """Read a known pre-rendered line back — proof the engine WORKS here, not
    just that it imports (the frozen-build rule) without importing Pillow at
    idle. Cached; never raises."""
    global _SELF_TEST
    if _SELF_TEST is not None:
        return _SELF_TEST
    out: dict[str, Any] = {"ok": False, "languages": languages(), "detail": ""}
    if sys.platform != "win32":
        out["detail"] = "Windows OCR exists only on Windows"
    elif not out["languages"]:
        out["detail"] = "no OCR language is installed (or the OCR bindings are missing)"
    else:
        try:
            import base64

            png_bytes = base64.b64decode(_SELF_TEST_PNG_B64)
            holder: dict[str, Any] = {}
            # When languages() just spawned the pool worker it cleared child.fresh,
            # so the very first WinRT OcrEngine/BitmapDecoder activation still gets
            # WORKER_START_S + 10 s inside the join(WORKER_START_S + 12) window.
            first_deadline = 10.0 if _POOL._child is None else (WORKER_START_S + 10.0)
            # A worker thread: this may be asked from inside the event loop.
            worker = threading.Thread(
                target=lambda: holder.update(text=recognize_png(png_bytes, deadline_s=first_deadline)),
                daemon=True,
            )
            worker.start()
            worker.join(WORKER_START_S + 12)
            if worker.is_alive() or "text" not in holder or holder.get("text") is None:
                # The OCR worker did not answer in time: say so, and ask
                # again next time (a stalled Windows call is not "no OCR").
                out["detail"] = "Windows OCR did not answer"
                return out
            text = holder.get("text") or ""
            out["ok"] = "4821" in text
            out["detail"] = "read the test line" if out["ok"] else f"read {text!r} instead of the test line"
        except Exception as exc:  # noqa: BLE001
            out["detail"] = f"{type(exc).__name__}: {exc}"
    _SELF_TEST = out
    return out
