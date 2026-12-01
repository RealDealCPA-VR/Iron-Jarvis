"""THE SEARCH MODEL THAT COMES WITH IRON JARVIS, as search by meaning's
embedder (next leaps 16-b, build-out plan R3.21, idea 16).

The model, its tokenizer, its source and its probe are ``iron_jarvis/
meaning_model.py`` (light on purpose: the probe child imports only it). This
module makes it one of the bases ``memory/meaning`` can switch to, and
measures what it costs here:

* :class:`BuiltinEmbedder` loads the model on FIRST USE (never at start, never
  before the owner's Yes or the negligible rule), on at most two threads, and
  UNLOADS it after :data:`IDLE_UNLOAD_S` without a text to read (a small
  watcher thread, gone once it has unloaded). It sends nothing anywhere:
  under a Local only chat it still runs, because the text never leaves this
  PC. Any failure is a clean ``EmbedderError`` in plain words.
* :func:`measure` runs the probe in a CHILD (``core/procs.run``, so
  ``procs.spawn``: its own job, killed as a tree; the background lane: below
  normal priority) bounded at :data:`PROBE_S`. The answer is kept per model
  file and app version (:func:`cost_key`), in this process and, through
  ``memory/meaning``, in ``meaning-search.json``.
* :func:`doctor_row` is the doctor's check: it loads the model and embeds the
  probe's passages, in that same child, so a frozen build that lost the
  model or its runtime says so.

Its name on screen is "the search model that comes with Iron Jarvis", never
"the built-in model" (the demo model's old names).
"""

from __future__ import annotations

import gc
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import meaning_model as mm
from .embeddings import EmbedderError

log = logging.getLogger("iron_jarvis.memory.builtin_embedder")

#: Its name on screen (VOCABULARY.md).
WORDS = "the search model that comes with Iron Jarvis"
#: The address a choice of it names: nothing is sent anywhere.
WHERE = "this-pc"
#: Unloaded after this long without a text to read.
IDLE_UNLOAD_S = 600.0
#: The watcher looks this often whether the model has been idle long enough.
WATCH_STEP_S = 60.0
#: The probe child's bound: it loads the model and reads 16 passages.
PROBE_S = 60.0
#: A probe that did not finish is asked again after this long (a busy PC).
PROBE_RETRY_S = 300.0

WHY_MISSING = "its files are missing from this copy"
WHY_DAMAGED = "its files are not the ones Iron Jarvis shipped"
WHY_SLOW = "the check did not finish within a minute"
WHY_NO_ANSWER = "it did not answer"
#: Failures that hold for this copy's files until it is reinstalled: kept for
#: the process like an answer that worked. Any other failure is asked again.
KEPT_FAILURES = frozenset({WHY_MISSING, WHY_DAMAGED, "the program that runs it is missing from this copy"})


def app_version() -> str:
    try:
        from .. import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return ""


def find() -> "Path | None":
    """The bundled folder, when it is there (cheap). Never raises."""
    return mm.find()


def cost_key(folder: "Path | str | None" = None) -> str:
    """What a measure is kept by: the model file (its published hash) and the
    app version. A new model or a new version measures again."""
    return f"{mm.SOURCE[mm.MODEL_FILE]['sha256'][:16]}@{app_version()}"


# --------------------------------------------------------------------------- #
# the embedder
# --------------------------------------------------------------------------- #
class BuiltinEmbedder:
    """Search by meaning's base for the search model that comes with Iron
    Jarvis. ``model`` is the published name (stored vectors and the cache are
    keyed by it); ``base_url`` is :data:`WHERE` (this PC: nothing is sent)."""

    model = mm.MODEL_NAME
    base_url = WHERE
    builtin = True

    def __init__(
        self,
        folder: "Path | str",
        *,
        clock: Callable[[], float] = time.monotonic,
        idle_s: float = IDLE_UNLOAD_S,
        loader: "Callable[[Path], Any] | None" = None,
        watch: bool = True,
    ) -> None:
        self.folder = Path(folder)
        self._clock = clock
        self.idle_s = float(idle_s)
        self._loader = loader or (lambda p: mm.Model(p))
        self._watch = watch
        self._lock = threading.Lock()
        self._model: Any = None
        self._last = 0.0
        self._stop = threading.Event()
        self._watcher: "threading.Thread | None" = None
        self.loads = 0
        self.unloads = 0
        self._logged = False

    @property
    def loaded(self) -> bool:
        with self._lock:
            return self._model is not None

    def _load(self) -> Any:
        """The model, loaded if it is not (under the lock)."""
        if self._model is None:
            before = _rss()
            try:
                self._model = self._loader(self.folder)
            except mm.ModelError as exc:
                raise EmbedderError(f"the search model that comes with Iron Jarvis: {exc}") from None
            except Exception as exc:  # noqa: BLE001
                log.warning("the search model that comes with Iron Jarvis could not be loaded", exc_info=True)
                raise EmbedderError("the search model that comes with Iron Jarvis could not be loaded") from exc
            self.loads += 1
            if not self._logged:
                # The plan's risk: the probe's figure beside what this process
                # really took, logged once.
                self._logged = True
                log.info("search model that comes with Iron Jarvis loaded: this process %s -> %s bytes",
                         before, _rss())
            if self._watch:
                self._start_watcher()
        return self._model

    def embed(self, text: str) -> list[float]:
        with self._lock:
            model = self._load()
            self._last = self._clock()
        try:
            return model.embed(text)
        except mm.ModelError as exc:
            raise EmbedderError(f"the search model that comes with Iron Jarvis: {exc}") from None
        except Exception as exc:  # noqa: BLE001
            raise EmbedderError("the search model that comes with Iron Jarvis could not read that text") from exc
        finally:
            with self._lock:
                self._last = self._clock()

    def unload_if_idle(self) -> bool:
        """Unload when it has not read a text for :attr:`idle_s`. True when
        it unloaded. The watcher calls it; a test calls it with its clock."""
        with self._lock:
            if self._model is None or self._clock() - self._last < self.idle_s:
                return False
            self._model = None
            self.unloads += 1
        gc.collect()
        log.info("search model that comes with Iron Jarvis unloaded after %.0f idle seconds", self.idle_s)
        return True

    def close(self) -> None:
        """Unload now and stop the watcher (a switch to another model)."""
        self._stop.set()
        with self._lock:
            dropped = self._model is not None
            self._model = None
        if dropped:
            gc.collect()

    def _start_watcher(self) -> None:
        if self._watcher is not None and self._watcher.is_alive():
            return
        self._stop.clear()

        def run() -> None:
            while not self._stop.wait(WATCH_STEP_S):
                if self.unload_if_idle() or not self.loaded:
                    return

        try:
            self._watcher = threading.Thread(target=run, name="meaning-model-idle", daemon=True)
            self._watcher.start()
        except Exception:  # noqa: BLE001 — no thread: it stays loaded until the next switch
            self._watcher = None


def build(folder: "Path | str | None" = None) -> "BuiltinEmbedder | None":
    """A :class:`BuiltinEmbedder` over the bundled folder, or None when it is
    not there. Nothing is loaded."""
    base = Path(folder) if folder else find()
    return BuiltinEmbedder(base) if base is not None else None


def _rss() -> int:
    try:
        import psutil

        return int(psutil.Process().memory_info().rss)
    except Exception:  # noqa: BLE001
        return 0


# --------------------------------------------------------------------------- #
# measuring: the probe child (BLOCKING, bounded)
# --------------------------------------------------------------------------- #
def probe_argv(folder: "Path | str") -> list[str]:
    """The daemon's own program with the probe command: the frozen exe's
    hidden subcommand (``packaging/ironjarvis_entry._fast_path``), else this
    interpreter."""
    if getattr(sys, "frozen", False):
        return [sys.executable, mm.PROBE_SUBCOMMAND, str(folder)]
    return [sys.executable, "-m", "iron_jarvis.meaning_model", mm.PROBE_SUBCOMMAND, str(folder)]


def _run_child(argv: list[str], timeout: float) -> Any:
    from ..core import procs

    with procs.background_lane():
        return procs.run(argv, timeout=timeout, background=True)


#: The seam a test replaces (no child in most tests).
RUN: Callable[[list[str], float], Any] = _run_child

_KEPT: dict[str, dict[str, Any]] = {}
_MISSED: dict[str, float] = {}
#: Why the last missed probe failed (said again until it is asked again).
_MISSED_WHY: dict[str, str] = {}
_PROBE_LOCK = threading.Lock()


def run_probe(folder: "Path | str", *, timeout: float = PROBE_S, fresh: bool = False,
              clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """The probe child's answer for *folder*: ``{ok, why, memory_bytes,
    disk_bytes, dim, ...}``. One child at a time; an answer is kept per
    :func:`cost_key` for this process; a child that did not finish is not
    kept, and is asked again only after :data:`PROBE_RETRY_S`. Never raises."""
    key = cost_key(folder)
    with _PROBE_LOCK:
        if not fresh and key in _KEPT:
            return dict(_KEPT[key])
        missed = _MISSED.get(key)
        if missed is not None and not fresh and clock() - missed < PROBE_RETRY_S:
            return {"ok": False, "why": _MISSED_WHY.get(key) or WHY_SLOW, "kept_miss": True}
        try:
            res = RUN(probe_argv(folder), timeout)
        except Exception as exc:  # noqa: BLE001 — the program could not start
            log.info("the search model's check could not start: %s", type(exc).__name__)
            return {"ok": False, "why": WHY_NO_ANSWER}
        if getattr(res, "timed_out", False):
            _MISSED[key] = clock()
            _MISSED_WHY[key] = WHY_SLOW
            return {"ok": False, "why": WHY_SLOW}
        out: dict[str, Any] = {}
        raw = getattr(res, "stdout", b"") or b""
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    got = json.loads(line)
                except ValueError:
                    continue
                if isinstance(got, dict):
                    out = got
                    break
        if not out:
            log.info("the search model's check gave no answer (exit %s)", getattr(res, "returncode", None))
            _MISSED[key] = clock()
            _MISSED_WHY[key] = WHY_NO_ANSWER
            return {"ok": False, "why": WHY_NO_ANSWER}
        out["ok"] = bool(out.get("ok"))
        out["why"] = str(out.get("why") or "")[:200]
        if not out["ok"] and out["why"] not in KEPT_FAILURES:
            # A failure that may pass (memory was short, a load failed): asked
            # again after PROBE_RETRY_S, never kept until a restart.
            _MISSED[key] = clock()
            _MISSED_WHY[key] = out["why"] or WHY_NO_ANSWER
            return out
        _MISSED.pop(key, None)
        _KEPT[key] = dict(out)
        return out


def measure(folder: "Path | str | None" = None, *, timeout: float = PROBE_S) -> dict[str, Any]:
    """What the search model that comes with Iron Jarvis costs on this PC,
    in ``memory/meaning.measure``'s shape: ``{works, why, memory_bytes,
    memory_measured, disk_bytes, disk_added_bytes, unloads, measured_at,
    key}``. Memory is the probe child's measured figure (what the model adds
    to a running process at its peak), never a published one; disk is the
    folder's size. Never raises."""
    from datetime import datetime, timezone

    base = Path(folder) if folder else find()
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    shell: dict[str, Any] = {
        "works": False, "why": WHY_MISSING, "measured_s": time.time(), "memory_bytes": None,
        "memory_measured": False, "disk_bytes": None, "disk_added_bytes": None, "unloads": True,
        "measured_at": now, "key": cost_key(base), "builtin": True,
    }
    if base is None or not mm.present(base):
        return shell
    disk = mm.folder_bytes(base)
    shell.update(disk_bytes=disk, disk_added_bytes=disk)
    got = run_probe(base, timeout=timeout)
    if not got.get("ok"):
        shell["why"] = str(got.get("why") or WHY_NO_ANSWER)
        return shell
    mem = got.get("memory_bytes")
    measured = isinstance(mem, int) and not isinstance(mem, bool) and mem > 0
    shell.update(works=True, why="", memory_bytes=mem if measured else None, memory_measured=measured)
    return shell


# --------------------------------------------------------------------------- #
# the doctor's check
# --------------------------------------------------------------------------- #
def doctor_row() -> dict[str, Any]:
    """``{ok, detail, fix}`` for ``onboarding/doctor.check_search_model``:
    the model loads and embeds the probe's passages in the probe child. A
    source run without the folder is not a fault. Never raises."""
    folder = find()
    frozen = bool(getattr(sys, "frozen", False))
    if folder is None:
        if frozen:
            return {"ok": False, "detail": f"The search model that comes with Iron Jarvis is missing: {WHY_MISSING}.",
                    "fix": "Reinstall Iron Jarvis from the Updates page or the installer."}
        return {"ok": True, "detail": "A source run has no search model that comes with Iron Jarvis "
                f"(the desktop app sets {mm.ENV}); search by meaning can use a model you run.", "fix": ""}
    got = run_probe(folder)
    if got.get("ok"):
        mem = got.get("memory_bytes")
        size = f" It uses about {_mb(mem)} of memory while it works." if isinstance(mem, int) and mem > 0 else ""
        return {"ok": True, "detail": f"The search model that comes with Iron Jarvis works on this PC.{size}",
                "fix": ""}
    why = str(got.get("why") or WHY_NO_ANSWER)
    if why == WHY_SLOW:
        return {"ok": False, "detail": "The check of the search model that comes with Iron Jarvis did not "
                "finish within a minute (the PC may be busy). It runs again in a few minutes.", "fix": ""}
    return {"ok": False, "detail": f"The search model that comes with Iron Jarvis can't be used here: {why}.",
            "fix": "Reinstall Iron Jarvis from the Updates page or the installer." if frozen
            else f"Fetch it again: uv run python scripts/fetch_meaning_model.py, then set {mm.ENV}."}


def _mb(n: Any) -> str:
    try:
        from ..fleet.hardware import fmt_room

        return fmt_room(n)
    except Exception:  # noqa: BLE001
        return f"{int(n) // (1024 * 1024)} MB"
