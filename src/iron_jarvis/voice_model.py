"""THE NATURAL VOICE'S FILES: what they are, where they come from, and the one
download that brings them to this PC (next leaps 37-a, build-out plan R4.8,
idea 37 "A real voice"; D-37.1: downloaded the first time it is turned on,
the installer stays the same size).

THE VOICE is Kokoro-82M (Apache-2.0 weights) in the ONNX form its publisher's
community release ships (``onnx-community/Kokoro-82M-v1.0-ONNX`` on Hugging
Face), run by the onnxruntime the build already carries
(:mod:`iron_jarvis.tts_worker`). Its words are turned into sounds by
:mod:`iron_jarvis.voice_g2p` from the misaki pronunciation lists
(``hexgrad/misaki``, Apache-2.0): NO espeak-ng (GPL) is used or downloaded,
so the plan's licence risk does not arise. ``docs/DEPENDENCIES.md`` records
both licences.

THE SOURCE (:data:`SOURCE`): every file pinned to ONE revision of its
publisher's repository, with its size and a checksum the download checks
before the file is kept and :func:`verify` checks again before anything is
run: SHA-256 for the files Hugging Face stores (it publishes that hash), the
git blob SHA-1 for the files GitHub stores (the hash the pinned commit names;
GitHub publishes no SHA-256 for them). A file whose size or hash differs is
never kept and never run.

WHERE: ``<home>/models/voice/`` (:func:`folder`). Only a press starts the
download (Settings, Voice: "Download the natural voice"); it refuses in words
when the drive would keep less than a tenth free (the model library's rule,
D-43.2), shows its progress, can be cancelled, and Remove deletes the folder
(the files can be downloaded again; nothing of the user's is in it).

This module imports only the standard library, so the worker child and the
doctor stay light.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable

#: ``<home>/models/voice``.
SUBFOLDER = ("models", "voice")

KOKORO_REPOSITORY = "https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX"
KOKORO_REVISION = "1939ad2a8e416c0acfeecc08a694d14ef25f2231"
MISAKI_REPOSITORY = "https://github.com/hexgrad/misaki"
MISAKI_REVISION = "fba1236595f2d2bf21d414ba6e57d25256afada3"
LICENSE_NAME = "Apache-2.0"
_HF = f"{KOKORO_REPOSITORY}/resolve/{KOKORO_REVISION}/"
_GH = f"https://raw.githubusercontent.com/hexgrad/misaki/{MISAKI_REVISION}/"

MODEL_FILE = "model_quantized.onnx"

#: The voices offered, in the order Settings lists them: ``{id: (name on
#: screen, accent)}``. ``af_heart`` is the publisher's best-rated voice.
VOICES: dict[str, tuple[str, str]] = {
    "af_heart": ("Heart", "us"),
    "af_bella": ("Bella", "us"),
    "am_michael": ("Michael", "us"),
    "am_fenrir": ("Fenrir", "us"),
    "bf_emma": ("Emma", "gb"),
    "bm_george": ("George", "gb"),
}
DEFAULT_VOICE = "af_heart"

#: ``{file in the folder: {url, size, sha256 | git_sha1}}``.
SOURCE: dict[str, dict[str, Any]] = {
    MODEL_FILE: {
        "url": _HF + "onnx/model_quantized.onnx",
        "size": 92361116,
        "sha256": "fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478",
    },
    "af_heart.bin": {
        "url": _HF + "voices/af_heart.bin",
        "size": 522240,
        "sha256": "d583ccff3cdca2f7fae535cb998ac07e9fcb90f09737b9a41fa2734ec44a8f0b",
    },
    "af_bella.bin": {
        "url": _HF + "voices/af_bella.bin",
        "size": 522240,
        "sha256": "f69d836209b78eb8c66e75e3cda491e26ea838a3674257e9d4e5703cbaf55c8b",
    },
    "am_michael.bin": {
        "url": _HF + "voices/am_michael.bin",
        "size": 522240,
        "sha256": "1d1f21dd8da39c30705cd4c75d039d265e9bc4a2a93ed09bc9e1b1225eb95ba1",
    },
    "am_fenrir.bin": {
        "url": _HF + "voices/am_fenrir.bin",
        "size": 522240,
        "sha256": "c27989f741f7ee34d273a39d8a595cc0837d35f5ced9a29b7cc162614616df43",
    },
    "bf_emma.bin": {
        "url": _HF + "voices/bf_emma.bin",
        "size": 522240,
        "sha256": "669fe0647f9dd04fcab92f1439a40eeb4c8b4ab1f82e4996fe3d918ce4a63b73",
    },
    "bm_george.bin": {
        "url": _HF + "voices/bm_george.bin",
        "size": 522240,
        "sha256": "c4b235a4c1f2cd3b939fed08b899ce9385638b763f7b73a59616c4fc9bd6c9bc",
    },
    # The model card, where the voice's licence is stated.
    "README.md": {
        "url": _HF + "README.md",
        "size": 10627,
        "git_sha1": "5d63f29192b225a12302c16c31913cbf02fc687e",
    },
    "us_gold.json": {
        "url": _GH + "misaki/data/us_gold.json",
        "size": 3000469,
        "git_sha1": "8ef4bdc43cf8e29a8d259e674f3c3d60e1b0376b",
    },
    "us_silver.json": {
        "url": _GH + "misaki/data/us_silver.json",
        "size": 3099517,
        "git_sha1": "121ba0c4a4ed40d284a58f9fd1fcaa2003613df0",
    },
    "gb_gold.json": {
        "url": _GH + "misaki/data/gb_gold.json",
        "size": 2838552,
        "git_sha1": "8c7de92c8bf311dcd145fdde163a9d43ffa7d08a",
    },
    "gb_silver.json": {
        "url": _GH + "misaki/data/gb_silver.json",
        "size": 3663898,
        "git_sha1": "9c9d24390be5cda8a6c102d845ab012fe3d2ae4b",
    },
    # The pronunciation lists' licence text.
    "MISAKI-LICENSE": {
        "url": _GH + "LICENSE",
        "size": 11357,
        "git_sha1": "261eeb9e9f8b2b4b0d119366dda99c6fd7d35c64",
    },
}


def total_bytes(source: "dict[str, dict[str, Any]] | None" = None) -> int:
    return sum(int(f["size"]) for f in (source or SOURCE).values())


def size_words(source: "dict[str, dict[str, Any]] | None" = None) -> str:
    """"about 108 MB": the download's size, from :data:`SOURCE` (decimal MB,
    as the publisher prints it)."""
    return f"about {round(total_bytes(source) / 1_000_000)} MB"


def folder(home: "str | os.PathLike[str]") -> Path:
    return Path(home).joinpath(*SUBFOLDER)


# --------------------------------------------------------------------------- #
# checking what is there
# --------------------------------------------------------------------------- #
def _hash_file(path: Path, spec: dict[str, Any]) -> bool:
    if "sha256" in spec:
        h = hashlib.sha256()
    else:
        h = hashlib.sha1()  # noqa: S324 — git's own blob hash, not a secret
        h.update(f"blob {int(spec['size'])}\0".encode())
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    want = spec.get("sha256") or spec.get("git_sha1")
    return h.hexdigest() == want


def present(where: "str | os.PathLike[str] | None", source: "dict[str, dict[str, Any]] | None" = None) -> bool:
    """Is every file there at its published size? Cheap (no hashing). Never
    raises."""
    if not where:
        return False
    try:
        base = Path(where)
        return all(
            (base / name).is_file() and (base / name).stat().st_size == int(spec["size"])
            for name, spec in (source or SOURCE).items()
        )
    except OSError:
        return False


_VERIFIED: dict[tuple[str, int, int], bool] = {}
_VERIFY_LOCK = threading.Lock()


def verify(where: "str | os.PathLike[str] | None", source: "dict[str, dict[str, Any]] | None" = None) -> bool:
    """Is every file the one its publisher released (size and hash)? Kept per
    path, size and change time, so a folder is hashed once a process. Never
    raises."""
    src = source or SOURCE
    if not present(where, src):
        return False
    base = Path(where)  # type: ignore[arg-type]
    try:
        for name, spec in src.items():
            path = base / name
            st = path.stat()
            key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
            with _VERIFY_LOCK:
                known = _VERIFIED.get(key)
            if known is None:
                known = _hash_file(path, spec)
                with _VERIFY_LOCK:
                    _VERIFIED[key] = known
            if not known:
                return False
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# the download
# --------------------------------------------------------------------------- #
#: A download that would leave less than this share of the drive free is
#: refused (the model library's D-43.2).
FREE_FLOOR = 0.10
#: Every network read is bounded: a server that stops sending for this long
#: ends the download in words.
READ_STALL_S = 30.0
CHUNK = 1 << 16
PART_SUFFIX = ".part"

NOT_STARTED, DOWNLOADING, READY, FAILED, CANCELLED = "none", "downloading", "ready", "failed", "cancelled"


class DownloadRefused(Exception):
    """Refused before anything was fetched; ``str`` is the sentence."""


def room_problem(where: Path, need: int, disk_usage: Callable[[str], Any] = shutil.disk_usage) -> str:
    """The sentence refusing a download that would leave less than
    :data:`FREE_FLOOR` of the drive free, or ``""``."""
    probe = where
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        du = disk_usage(str(probe))
    except OSError:
        return ""
    if du.free - need < du.total * FREE_FLOOR:
        free_gb = du.free / (1024 ** 3)
        return (
            f"Not downloaded: the natural voice needs {size_words()} and the drive has {free_gb:.1f} GB free; "
            "downloading it would leave less than a tenth of the drive free."
        )
    return ""


_MAX_DOWNLOAD_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


class _HttpxStreamReader:
    """Thin context-manager adapter matching ``urlopen(...).read(CHUNK)`` over
    a pooled-TLS ``httpx.Client`` stream (C8-B10)."""

    def __init__(self, client: Any, resp_cm: Any, resp: Any) -> None:
        self._client = client
        self._resp_cm = resp_cm
        self._resp = resp
        self._iter = resp.iter_bytes(chunk_size=CHUNK)
        self._buf = bytearray()

    def __enter__(self) -> "_HttpxStreamReader":
        return self

    def __exit__(self, *exc: Any) -> bool:
        try:
            self._resp_cm.__exit__(*exc)
        finally:
            self._client.close()
        return False

    def read(self, n: int = CHUNK) -> bytes:
        if n <= 0:
            return b""
        while len(self._buf) < n:
            try:
                chunk = next(self._iter)
            except StopIteration:
                break
            if chunk:
                self._buf.extend(chunk)
        if not self._buf:
            return b""
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


def _default_open(url: str, timeout: float) -> _HttpxStreamReader:
    """Open an HTTPS voice model download using ``core.http.client(trust_env=False)``
    with validated HTTPS-only redirects (C8-B10)."""
    from urllib.parse import urljoin

    from .core import http as _http  # noqa: PLC0415
    from .webhooks.validate import assert_safe_webhook_url  # noqa: PLC0415

    def _check_https(target: str) -> None:
        if not str(target or "").lower().startswith("https://"):
            raise ValueError("voice model download URL must use https://")
        assert_safe_webhook_url(target, allow_internal=False)

    current = str(url or "").strip()
    client = _http.client(timeout=timeout, trust_env=False, follow_redirects=False)
    try:
        for hop in range(_MAX_DOWNLOAD_REDIRECTS + 1):
            _check_https(current)
            resp_cm = client.stream("GET", current)
            resp = resp_cm.__enter__()
            resp_exited = False
            try:
                status = int(resp.status_code)
                if status in _REDIRECT_STATUSES:
                    loc = str(resp.headers.get("location") or "").strip()
                    resp_cm.__exit__(None, None, None)
                    resp_exited = True
                    if not loc:
                        raise ValueError(f"download redirect ({status}) had no location")
                    if hop >= _MAX_DOWNLOAD_REDIRECTS:
                        raise ValueError("too many redirects while downloading voice model")
                    current = urljoin(current, loc)
                    continue
                if status >= 400:
                    resp.raise_for_status()
                return _HttpxStreamReader(client, resp_cm, resp)
            except BaseException:
                if not resp_exited:
                    resp_cm.__exit__(None, None, None)
                raise
        raise ValueError("too many redirects while downloading voice model")
    except BaseException:
        client.close()
        raise


class Download:
    """The ONE download of the natural voice for one home. Every check and
    every state change is made under :attr:`_lock` (a second press while one
    runs is told so; Remove while one runs is refused)."""

    def __init__(
        self,
        home: "str | os.PathLike[str]",
        *,
        source: "dict[str, dict[str, Any]] | None" = None,
        opener: Callable[..., Any] | None = None,
        disk_usage: Callable[[str], Any] = shutil.disk_usage,
    ) -> None:
        self.where = folder(home)
        self.source = source or SOURCE
        self._open = opener or _default_open
        self._disk_usage = disk_usage
        self._lock = threading.Lock()
        self._state = NOT_STARTED
        self._done = 0
        self._words = ""
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    # -- reading ------------------------------------------------------------
    def view(self) -> dict[str, Any]:
        total = total_bytes(self.source)
        with self._lock:
            state, done, words = self._state, self._done, self._words
        if state not in (DOWNLOADING,):
            state = READY if present(self.where, self.source) else (state if state in (FAILED, CANCELLED) else NOT_STARTED)
        percent = 100 if state == READY else int(done * 100 / total) if total else 0
        return {
            "state": state,
            "percent": percent,
            "done_bytes": done if state == DOWNLOADING else (total if state == READY else 0),
            "total_bytes": total,
            "size": size_words(self.source),
            "words": words if state in (FAILED, CANCELLED) else "",
            "folder": str(self.where),
        }

    def running(self) -> bool:
        with self._lock:
            return self._state == DOWNLOADING

    # -- presses ------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        """Start the download (Settings' press). Refuses in words when it is
        already here or the drive is too full; a second press while one runs
        answers with that one. Returns :meth:`view`."""
        with self._lock:
            if self._state == DOWNLOADING:
                pass
            elif present(self.where, self.source):
                self._state = READY
            else:
                problem = room_problem(self.where, total_bytes(self.source), self._disk_usage)
                if problem:
                    raise DownloadRefused(problem)
                self._state, self._done, self._words = DOWNLOADING, 0, ""
                self._cancel = threading.Event()
                self._thread = threading.Thread(
                    target=self._run, args=(self._cancel,), name="natural-voice-download", daemon=True
                )
                self._thread.start()
        return self.view()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._state == DOWNLOADING:
                self._cancel.set()
        return self.view()

    def remove(self) -> dict[str, Any]:
        """Delete the folder (the files can be downloaded again). Refused
        while a download runs. The caller stops the voice worker first (a
        running worker holds the model file open)."""
        with self._lock:
            if self._state == DOWNLOADING:
                raise DownloadRefused("The natural voice is downloading. Cancel the download first.")
            if self.where.exists():
                shutil.rmtree(self.where)
            self._state, self._done, self._words = NOT_STARTED, 0, ""
        return self.view()

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    # -- the worker thread --------------------------------------------------
    def _set(self, **fields: Any) -> None:
        with self._lock:
            for k, v in fields.items():
                setattr(self, "_" + k, v)

    def _run(self, cancel: threading.Event) -> None:
        try:
            self.where.mkdir(parents=True, exist_ok=True)
            done_before = 0
            for name, spec in self.source.items():
                target = self.where / name
                size = int(spec["size"])
                if target.is_file() and target.stat().st_size == size and _hash_file(target, spec):
                    done_before += size
                    self._set(done=done_before)
                    continue
                self._fetch(name, spec, target, done_before, cancel)
                done_before += size
            self._set(state=READY, done=done_before, words="")
        except _Cancelled:
            self._set(state=CANCELLED, words="The download was cancelled. Nothing was kept from the unfinished file.")
        except Exception as exc:  # noqa: BLE001 — the press is answered in words
            self._set(state=FAILED, words=_failure_words(exc))

    def _fetch(self, name: str, spec: dict[str, Any], target: Path, before: int, cancel: threading.Event) -> None:
        part = target.with_name(target.name + PART_SUFFIX)
        size = int(spec["size"])
        try:
            with self._open(spec["url"], timeout=READ_STALL_S) as resp, open(part, "wb") as out:
                got = 0
                while True:
                    if cancel.is_set():
                        raise _Cancelled()
                    block = resp.read(CHUNK)
                    if not block:
                        break
                    got += len(block)
                    if got > size:
                        raise _Mismatch(name)
                    out.write(block)
                    self._set(done=before + got)
            if got != size or not _hash_file(part, spec):
                raise _Mismatch(name)
            os.replace(part, target)
        finally:
            try:
                part.unlink()
            except OSError:
                pass


class _Cancelled(Exception):
    pass


class _Mismatch(Exception):
    pass


def _failure_words(exc: Exception) -> str:
    if isinstance(exc, _Mismatch):
        return (
            f"The download stopped: {exc} did not match the file its publisher released, so it was not kept. "
            "Try again later."
        )
    return f"The download stopped ({failure_reason(exc)}). Nothing unfinished was kept. Try again."


def failure_reason(exc: BaseException) -> str:
    """Why a download stopped, in plain words. Never an exception's name or
    a system's message (``[Errno …]``, ``getaddrinfo failed``): those are
    engine words (G8); the raw text goes to the log."""
    import logging  # noqa: PLC0415
    import socket  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    try:
        logging.getLogger(__name__).warning(
            "the natural voice's download stopped: %s", f"{exc.__class__.__name__}: {exc}"[:500]
        )
    except Exception:  # noqa: BLE001
        pass
    if isinstance(exc, urllib.error.HTTPError):
        return "its publisher's server did not send the file"
    try:
        import httpx  # noqa: PLC0415

        if isinstance(exc, httpx.HTTPStatusError):
            return "its publisher's server did not send the file"
        if isinstance(exc, httpx.TimeoutException):
            return "the connection stopped sending"
        if isinstance(exc, httpx.HTTPError):
            return "the internet could not be reached"
    except ImportError:
        pass
    if isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(getattr(exc, "reason", None), TimeoutError):
        return "the connection stopped sending"
    if isinstance(exc, (urllib.error.URLError, ConnectionError, socket.gaierror)):
        return "the internet could not be reached"
    if isinstance(exc, OSError):
        return "a file could not be saved on this PC"
    return "something went wrong while downloading"


_DOWNLOADS: dict[str, Download] = {}
_DOWNLOADS_LOCK = threading.Lock()


def download_for(home: "str | os.PathLike[str]") -> Download:
    """The one :class:`Download` of this home."""
    key = str(Path(home).resolve())
    with _DOWNLOADS_LOCK:
        d = _DOWNLOADS.get(key)
        if d is None:
            d = _DOWNLOADS[key] = Download(home)
        return d

