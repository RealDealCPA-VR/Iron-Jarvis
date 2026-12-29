"""The model library's SPEECH MODEL: the larger offline speech model for
recordings (idea 33, phase 33-c, decision D-33.2: "Offer to download one the
first time a long recording is handed in, through idea 43").

The app ships a small offline speech model (about 40 MB) that hears a
recording on this PC. Its publisher (Alpha Cephei, the makers of Vosk) also
releases a large English model that hears far better: on the publisher's own
measure, 5.69 words wrong in a hundred against the small model's 9.85. This
module is the one place that model is known, offered, downloaded, checked,
used and removed.

WHAT IT IS (:data:`SOURCE`): ONE file, pinned to the publisher's own list
(``https://alphacephei.com/vosk/models/model-list.json``): its address, its
exact size in bytes and the MD5 checksum the publisher lists for it. The zip's
own table of contents was read (its last few kilobytes only) to pin what it
unpacks to: :data:`UNPACKED_BYTES` in :data:`FILE_COUNT` files, every one
under the one folder :data:`NAME`. A file whose size or checksum differs, or
whose contents differ from that table, is never kept and never used
(:class:`Download`, :func:`check_zip`).

WHAT IT COSTS, said before anything is fetched (G10, :func:`cost_words`): the
download's size, the disk it takes once unpacked (the zip is removed after),
and the memory its publisher says models of this size can take while they
work ("up to 16 GB"), beside this PC's own memory.

THE OFFER (:func:`take_offer`): once, the first time a recording longer than
:data:`LONG_S` was heard by the small model in a chat a person is in. The
mark is a file made only if it is not there yet (``O_EXCL``), under one lock,
so two recordings finishing at once still offer it once.

WHERE: ``<home>/models/speech/<NAME>`` (:func:`model_dir`), with the check's
mark beside its files (:data:`MARK`). Only a press (the Models tab's "Get
it") or chat's ``model_download`` with a yes on its card starts the download;
it refuses in words when the drive would keep less than a tenth free (the
library's D-43.2), can be cancelled, and Remove deletes the folder (it can be
downloaded again; nothing of the user's is in it). Remove is refused while a
recording is being heard with it (:func:`hold`), under the same lock.

USED (:func:`installed`): once it is here and checked, a recording that is
turned into text on this PC is heard with it (``recording_jobs.choose_now``),
one such recording at a time, with longer bounds (:data:`START_S`,
:data:`RTF_CAP`). Voice typing and phone voice notes keep the small model.

Standard library only. Everything that touches the network or the disk is
BLOCKING: the routes and tools run it off the event loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import threading
import urllib.request
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable

#: The publisher's name for it (the folder inside the zip and on disk).
NAME = "vosk-model-en-us-0.22"
#: What the user reads (no engine words on screen).
LABEL = "the large English speech model"
TITLE = "Large English speech model"
PUBLISHER = "alphacephei.com, the publisher of the small speech model that comes with the app"
#: The publisher's list the pins below were read from.
PUBLISHER_LIST = "https://alphacephei.com/vosk/models/model-list.json"

SOURCE: dict[str, Any] = {
    "url": "https://alphacephei.com/vosk/models/vosk-model-en-us-0.22.zip",
    # From the publisher's list (``size``, ``md5``), read 2026-12-16.
    "size": 1913365522,
    "md5": "228741ed058893e403dce60bdd659f42",
}
#: From the zip's own table of contents (read 2026-12-16): what it unpacks to.
UNPACKED_BYTES = 2865977882
FILE_COUNT = 34  # files; the zip also holds 8 folder entries (42 in all)
#: The publisher's own words for models of this size: "Big models require up
#: to 16Gb in memory".
MEMORY_BYTES = 16 * 1024 ** 3

#: A recording longer than this (seconds) is a long one: the offer is made
#: the first time one is heard by the small model (D-33.2). The same ten
#: minutes that make a phone voice note a recording.
LONG_SECONDS = 600.0

#: Its bounds when it hears a recording: it takes longer to load and to hear
#: than the small model (``recording_jobs``).
START_S = 180.0
RTF_CAP = 4.0

#: ``<home>/models/speech``.
SUBFOLDER = ("models", "speech")
#: The check's mark, written in the model's folder once every file is in.
MARK = "iron-jarvis-checked.json"
#: The offer's mark (made once).
OFFERED = "offered"

FREE_FLOOR = 0.10
READ_STALL_S = 30.0
CHUNK = 1 << 20
PART_SUFFIX = ".part"

NOT_STARTED, DOWNLOADING, UNPACKING, READY, FAILED, CANCELLED = (
    "none", "downloading", "unpacking", "ready", "failed", "cancelled",
)

#: The words chat's ``model_download`` and ``model_library`` know it by.
NAMES = frozenset({
    NAME, "large speech model", "the large speech model", "large english speech model",
    "the large english speech model", "speech model", "the speech model", "larger speech model",
    "the larger speech model", "bigger speech model", "the bigger speech model", "better speech model",
    "the better speech model", "speech model for recordings", "large-speech-model",
})


def is_name(raw: Any) -> bool:
    """Does chat's ``model`` name this model? (Its own name, or plain words
    for it: "the large speech model".)"""
    t = " ".join(str(raw or "").strip().lower().replace("_", " ").split())
    return t in NAMES


def gb(n: float) -> str:
    """Decimal GB, as the publisher and the library print a download."""
    return f"{n / 1e9:.1f} GB"


def folder(home: "str | os.PathLike[str]") -> Path:
    return Path(home).joinpath(*SUBFOLDER)


def model_dir(home: "str | os.PathLike[str]") -> Path:
    return folder(home) / NAME


# --------------------------------------------------------------------------- #
# what it costs (G10)
# --------------------------------------------------------------------------- #
def memory_words(total_ram: "int | None") -> str:
    said = "its publisher says models of its size can use up to 16 GB of memory while a recording is heard"
    if total_ram:
        here = f"{total_ram / 1024 ** 3:.0f} GB"
        if total_ram < MEMORY_BYTES:
            return f"{said}, and this PC has {here}, so it may not fit"
        return f"{said}, and this PC has {here}"
    return said


def cost_words(total_ram: "int | None" = None) -> str:
    """The download's size, the disk it takes, and the memory it can use."""
    return (f"{gb(SOURCE['size'])} to download from {PUBLISHER}; {gb(UNPACKED_BYTES)} of disk once unpacked "
            f"(the download itself is removed after); {memory_words(total_ram)}")


def offer_words(total_ram: "int | None" = None) -> str:
    """The once-only offer, said after a long recording was heard by the
    small model (D-33.2)."""
    return (f"A larger speech model would hear long recordings like this one better than the small one that "
            f"comes with the app: {cost_words(total_ram)}. To get it, say \"download the large speech model\", "
            "or press Get it on Model servers › Models. It is heard on this PC like the small one; nothing "
            "you record is sent anywhere. This is offered once.")


def total_ram() -> "int | None":
    try:
        from . import hardware as HW

        return HW.read_memory()[0]
    except Exception:  # noqa: BLE001 — memory not known: said without it
        return None


# --------------------------------------------------------------------------- #
# the lock every check and change of this home's model is made under
# --------------------------------------------------------------------------- #
_LOCK = threading.RLock()
#: Recordings being heard with it now, by home (Remove waits for none).
_HOLDS: dict[str, int] = {}


def _key(home: "str | os.PathLike[str]") -> str:
    return str(Path(home).resolve())


def _installed_unlocked(home: "str | os.PathLike[str]") -> "str | None":
    where = model_dir(home)
    try:
        if not (where / "am").is_dir():
            return None
        mark = json.loads((where / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(mark, dict):
        return None
    if mark.get("md5") != SOURCE["md5"] or mark.get("files") != FILE_COUNT or mark.get("bytes") != UNPACKED_BYTES:
        return None
    return str(where)


def installed(home: "str | os.PathLike[str] | None") -> "str | None":
    """The model's folder when it is here and was checked whole (its mark
    names the pinned checksum and contents), else None. Never raises."""
    if not home:
        return None
    with _LOCK:
        return _installed_unlocked(home)


def is_this(home: Any, model: Any) -> bool:
    """Is ``model`` (a folder) this home's large model?"""
    if not home or not model:
        return False
    try:
        return Path(str(model)).resolve() == model_dir(home).resolve()
    except OSError:
        return False


def hold(home: "str | os.PathLike[str]") -> bool:
    """A recording is about to be heard with it: True (and Remove is refused
    until :func:`let_go`) when it is still here; False when it was removed
    meanwhile. Checked and counted under one lock."""
    with _LOCK:
        if _installed_unlocked(home) is None:
            return False
        k = _key(home)
        _HOLDS[k] = _HOLDS.get(k, 0) + 1
        return True


def let_go(home: "str | os.PathLike[str]") -> None:
    with _LOCK:
        k = _key(home)
        left = _HOLDS.get(k, 0) - 1
        if left > 0:
            _HOLDS[k] = left
        else:
            _HOLDS.pop(k, None)


def held(home: "str | os.PathLike[str]") -> int:
    with _LOCK:
        return _HOLDS.get(_key(home), 0)


# --------------------------------------------------------------------------- #
# the offer, once
# --------------------------------------------------------------------------- #
def offered(home: "str | os.PathLike[str]") -> bool:
    return (folder(home) / OFFERED).exists()


def take_offer(home: "str | os.PathLike[str]", seconds: Any) -> bool:
    """True exactly once per home: the first time a recording longer than
    :data:`LONG_SECONDS` was heard by the small model while this model is not
    here. The mark is made under the lock and only if it is not there yet.
    Never raises (an unwritable home offers nothing)."""
    try:
        long_enough = float(seconds or 0.0) > LONG_SECONDS
    except (TypeError, ValueError):
        return False
    if not long_enough:
        return False
    with _LOCK:
        if _installed_unlocked(home) is not None:
            return False
        try:
            folder(home).mkdir(parents=True, exist_ok=True)
            fd = os.open(str(folder(home) / OFFERED), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        except OSError:
            return False
        os.close(fd)
        return True


def give_back_offer(home: "str | os.PathLike[str]") -> None:
    """The offer taken by :func:`take_offer` never reached anyone (the chat
    its report was written to is gone): the mark is removed, under the same
    lock, so the next long recording offers it. Never raises."""
    with _LOCK:
        try:
            (folder(home) / OFFERED).unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# checking the download
# --------------------------------------------------------------------------- #
class Mismatch(Exception):
    """The file is not the one its publisher released; ``str`` says how."""


def check_zip(path: Path) -> list[zipfile.ZipInfo]:
    """The zip's table of contents, checked against the pins: every entry
    under :data:`NAME`, none leaving it, no symlinks/special files/control
    bytes/duplicates, :data:`FILE_COUNT` files and :data:`UNPACKED_BYTES` in
    all. Raises :class:`Mismatch`."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise Mismatch("it is not a readable zip") from exc
    files: list[zipfile.ZipInfo] = []
    seen_files: set[str] = set()
    seen_dirs: set[str] = set()
    file_parents: set[str] = set()
    for info in infos:
        raw_name = info.filename
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_name):
            raise Mismatch("it holds a file outside the model's folder")
        name = raw_name.replace("\\", "/")
        is_dir_entry = info.is_dir() or name.endswith("/")
        trimmed = name.rstrip("/")
        parts = trimmed.split("/") if trimmed else []
        if (
            not name.startswith(NAME + "/")
            or name.startswith("/")
            or not parts
            or "" in parts
            or ".." in parts
            or "." in parts
            or ":" in name
            or any(seg.endswith((" ", ".")) for seg in parts)
        ):
            raise Mismatch("it holds a file outside the model's folder")
        unix_mode = info.external_attr >> 16
        ftype = stat.S_IFMT(unix_mode)
        if ftype and ftype not in (stat.S_IFREG, stat.S_IFDIR):
            raise Mismatch("it holds a link or special file")
        norm_key = trimmed.casefold()
        if is_dir_entry:
            if ftype == stat.S_IFREG:
                raise Mismatch("it holds a link or special file")
            if norm_key in seen_files:
                raise Mismatch("its contents differ from the publisher's")
            seen_dirs.add(norm_key)
            continue
        if ftype == stat.S_IFDIR:
            raise Mismatch("it holds a link or special file")
        if norm_key in seen_files or norm_key in seen_dirs or norm_key in file_parents:
            raise Mismatch("its contents differ from the publisher's")
        prefix = ""
        for seg in parts[:-1]:
            prefix = f"{prefix}/{seg}" if prefix else seg
            p_key = prefix.casefold()
            if p_key in seen_files:
                raise Mismatch("its contents differ from the publisher's")
            file_parents.add(p_key)
        seen_files.add(norm_key)
        files.append(info)
    if len(files) != FILE_COUNT or sum(i.file_size for i in files) != UNPACKED_BYTES:
        raise Mismatch("its contents differ from the publisher's")
    return infos


def room_problem(where: Path, need: int, disk_usage: Callable[[str], Any] = shutil.disk_usage) -> str:
    """D-43.2: the sentence refusing a download that would leave less than a
    tenth of the drive free, or ``""``."""
    probe = where
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        du = disk_usage(str(probe))
    except OSError:
        return ""
    if du.free - need < du.total * FREE_FLOOR:
        return (f"Not downloaded: {LABEL} needs {gb(need)} of disk while it is unpacked and the drive has "
                f"{du.free / 1024 ** 3:.1f} GB free; it would leave less than a tenth of the drive free. Make "
                "room on that drive first.")
    return ""


class DownloadRefused(Exception):
    """Refused before anything was fetched; ``str`` is the sentence."""


class _Cancelled(Exception):
    pass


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
    """Open an HTTPS model download using ``core.http.client(trust_env=False)``
    with validated HTTPS-only redirects (C8-B10)."""
    from urllib.parse import urljoin

    from ..core import http as _http  # noqa: PLC0415
    from ..webhooks.validate import assert_safe_webhook_url  # noqa: PLC0415

    def _check_https(target: str) -> None:
        if not str(target or "").lower().startswith("https://"):
            raise ValueError("model download URL must use https://")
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
                        raise ValueError("too many redirects while downloading model")
                    current = urljoin(current, loc)
                    continue
                if status >= 400:
                    resp.raise_for_status()
                return _HttpxStreamReader(client, resp_cm, resp)
            except BaseException:
                if not resp_exited:
                    resp_cm.__exit__(None, None, None)
                raise
        raise ValueError("too many redirects while downloading model")
    except BaseException:
        client.close()
        raise


class Download:
    """The ONE download of the large speech model for one home. Every check
    and every state change is made under the module's lock."""

    def __init__(
        self,
        home: "str | os.PathLike[str]",
        *,
        opener: Callable[..., Any] | None = None,
        disk_usage: Callable[[str], Any] = shutil.disk_usage,
    ) -> None:
        self.home = Path(home)
        self.where = model_dir(home)
        self._open = opener or _default_open
        self._disk_usage = disk_usage
        self._state = NOT_STARTED
        self._done = 0
        self._words = ""
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    # -- reading ------------------------------------------------------------
    def view(self, total_ram: "int | None" = None) -> dict[str, Any]:
        total = int(SOURCE["size"])
        with _LOCK:
            state, done, words = self._state, self._done, self._words
            here = _installed_unlocked(self.home) is not None
        if state not in (DOWNLOADING, UNPACKING):
            state = READY if here else (state if state in (FAILED, CANCELLED) else NOT_STARTED)
        percent = 100 if state in (READY, UNPACKING) else int(done * 100 / total) if total else 0
        return {
            "name": NAME,
            "title": TITLE,
            "state": state,
            "percent": percent,
            "size": gb(total),
            "cost": cost_words(total_ram),
            "words": words if state in (FAILED, CANCELLED) else "",
            "offered": offered(self.home),
        }

    def running(self) -> bool:
        with _LOCK:
            return self._state in (DOWNLOADING, UNPACKING)

    # -- presses ------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        """Start the download. Refuses in words when the drive is too full; a
        second press while one runs answers with that one; when it is here
        already, says so. Returns :meth:`view`."""
        with _LOCK:
            if self._state in (DOWNLOADING, UNPACKING):
                pass
            elif _installed_unlocked(self.home) is not None:
                self._state = READY
            else:
                need = int(SOURCE["size"]) + int(UNPACKED_BYTES)
                problem = room_problem(self.where, need, self._disk_usage)
                if problem:
                    raise DownloadRefused(problem)
                self._state, self._done, self._words = DOWNLOADING, 0, ""
                self._cancel = threading.Event()
                self._thread = threading.Thread(
                    target=self._run, args=(self._cancel,), name="speech-model-download", daemon=True
                )
                self._thread.start()
        return self.view()

    def cancel(self) -> dict[str, Any]:
        with _LOCK:
            if self._state == DOWNLOADING:
                self._cancel.set()
        return self.view()

    def remove(self) -> dict[str, Any]:
        """Delete the model's folder (it can be downloaded again). Refused
        while it downloads or while a recording is heard with it."""
        with _LOCK:
            if self._state in (DOWNLOADING, UNPACKING):
                raise DownloadRefused(f"{LABEL[:1].upper() + LABEL[1:]} is downloading. Cancel the download first.")
            if _HOLDS.get(_key(self.home), 0) > 0:
                raise DownloadRefused(
                    f"A recording is being heard with {LABEL} now. Remove it when that recording is done.")
            gone = folder(self.home) / (NAME + ".removing")
            try:
                (self.where / MARK).unlink(missing_ok=True)  # never used half-removed
                if self.where.exists():
                    if gone.exists():
                        shutil.rmtree(gone, ignore_errors=True)
                    os.replace(self.where, gone)
            except OSError:
                pass
            self._state, self._done, self._words = NOT_STARTED, 0, ""
        # Deleted outside the lock: nothing waits on a 3 GB folder's removal.
        shutil.rmtree(gone, ignore_errors=True)
        return self.view()

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    # -- the worker thread --------------------------------------------------
    def _set(self, **fields: Any) -> None:
        with _LOCK:
            for k, v in fields.items():
                setattr(self, "_" + k, v)

    def _run(self, cancel: threading.Event) -> None:
        part = folder(self.home) / (NAME + ".zip" + PART_SUFFIX)
        unpack = folder(self.home) / (NAME + ".unpacking")
        try:
            folder(self.home).mkdir(parents=True, exist_ok=True)
            self._fetch(part, cancel)
            self._set(state=UNPACKING)
            self._unpack(part, unpack)
            self._set(state=READY, words="")
        except _Cancelled:
            self._set(state=CANCELLED, words="The download was cancelled. Nothing was kept from the unfinished file.")
        except Mismatch as exc:
            self._set(state=FAILED, words=(
                f"The download stopped: the file did not match the one its publisher released ({exc}), so it "
                "was not kept and nothing of it is used. Try again later."))
        except Exception as exc:  # noqa: BLE001 — the press is answered in words
            self._set(state=FAILED, words=f"The download stopped ({_reason(exc)}). Nothing unfinished was kept. Try again.")
        finally:
            for leftover in (part,):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            if unpack.exists():
                shutil.rmtree(unpack, ignore_errors=True)

    def _fetch(self, part: Path, cancel: threading.Event) -> None:
        size = int(SOURCE["size"])
        md5 = hashlib.md5()  # noqa: S324 — the checksum the publisher lists, not a secret
        got = 0
        with self._open(SOURCE["url"], timeout=READ_STALL_S) as resp, open(part, "wb") as out:
            while True:
                if cancel.is_set():
                    raise _Cancelled()
                block = resp.read(CHUNK)
                if not block:
                    break
                got += len(block)
                if got > size:
                    raise Mismatch("it is larger than the publisher's")
                md5.update(block)
                out.write(block)
                self._set(done=got)
        if got != size:
            raise Mismatch("its size differs from the publisher's")
        if md5.hexdigest() != SOURCE["md5"]:
            raise Mismatch("its contents differ from the publisher's")

    def _unpack(self, part: Path, unpack: Path) -> None:
        infos = check_zip(part)
        if unpack.exists():
            shutil.rmtree(unpack, ignore_errors=True)
        unpack.mkdir(parents=True)
        # Each file is checked against its own checksum and actual decompressed
        # byte count as it is unpacked (stopping spoofed central-directory sizes).
        unpack_real = unpack.resolve()
        actual_bytes = 0
        try:
            with zipfile.ZipFile(part) as zf:
                for info in infos:
                    rel = info.filename.replace("\\", "/")
                    dest = (unpack / rel).resolve()
                    try:
                        dest.relative_to(unpack_real)
                    except ValueError as exc:
                        raise Mismatch("it holds a file outside the model's folder") from exc
                    if info.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(dest, "wb") as dst:
                        while True:
                            chunk = src.read(CHUNK)
                            if not chunk:
                                break
                            actual_bytes += len(chunk)
                            if actual_bytes > UNPACKED_BYTES:
                                raise Mismatch("its contents differ from the publisher's")
                            dst.write(chunk)
        except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError) as exc:
            raise Mismatch("a file in it is damaged") from exc
        if actual_bytes != UNPACKED_BYTES:
            raise Mismatch("its contents differ from the publisher's")
        inner = unpack / NAME
        if not (inner / "am").is_dir():
            raise Mismatch("it has no speech model in it")
        (inner / MARK).write_text(json.dumps({
            "md5": SOURCE["md5"], "files": FILE_COUNT, "bytes": UNPACKED_BYTES, "from": SOURCE["url"],
        }), encoding="utf-8")
        stale = folder(self.home) / (NAME + ".removing")
        with _LOCK:
            if self.where.exists():
                if stale.exists():
                    shutil.rmtree(stale, ignore_errors=True)
                os.replace(self.where, stale)
            os.replace(inner, self.where)
        shutil.rmtree(stale, ignore_errors=True)


def _reason(exc: BaseException) -> str:
    """Why the download stopped, in plain words (never a system's message;
    that goes to the log)."""
    import logging  # noqa: PLC0415
    import socket  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    try:
        logging.getLogger(__name__).warning(
            "the large speech model's download stopped: %s", f"{exc.__class__.__name__}: {exc}"[:500])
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


def download_for(home: "str | os.PathLike[str]") -> Download:
    """The one :class:`Download` of this home."""
    key = _key(home)
    with _LOCK:
        d = _DOWNLOADS.get(key)
        if d is None:
            d = _DOWNLOADS[key] = Download(home)
        return d


def view(home: "str | os.PathLike[str]") -> dict[str, Any]:
    """The Models tab's line and chat's reader: BLOCKING (reads memory)."""
    return download_for(home).view(total_ram())


__all__ = [
    "CANCELLED", "DOWNLOADING", "Download", "DownloadRefused", "FAILED", "FILE_COUNT", "LABEL", "LONG_SECONDS",
    "MARK", "MEMORY_BYTES", "Mismatch", "NAME", "NOT_STARTED", "READY", "RTF_CAP", "SOURCE", "START_S", "TITLE",
    "UNPACKED_BYTES", "UNPACKING", "check_zip", "cost_words", "download_for", "give_back_offer", "held", "hold",
    "installed", "is_name", "is_this", "let_go", "model_dir", "offer_words", "offered", "take_offer", "total_ram",
    "view",
]
