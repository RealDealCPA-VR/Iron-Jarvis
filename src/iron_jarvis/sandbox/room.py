"""THE SEALED ROOM (next leaps 29-a, master plan R3.9, idea 29).

A night task's commands run inside a SEALED ROOM: a small Linux machine run
by the container program already on this PC (Docker or Podman), holding ONLY
that task's own copy of the folder, with no network, no home folder, no keys
and no way to the container program itself. On screen it is only ever "the
sealed room" (``VOCABULARY.md``); the words "sandbox" and "container" stay in
the code.

THE ENGINE IS A CHILD PROCESS. :func:`status` finds ``docker`` or ``podman``
on PATH and asks it ``info --format {{.OSType}}`` through ``core/procs``
(bounded :data:`PROBE_TIMEOUT_S`, remembered :data:`PROBE_TTL_S`). Every
other step (start, ``exec``, remove) is the same CLI through ``procs.run``,
bounded and killed as a tree, so the Python ``docker`` library (left out of
the packaged app by ``packaging/ironjarvis.spec``) is never needed. Every
call here BLOCKS: callers on the event loop use ``asyncio.to_thread``.

ONE ROOM PER SEALED SESSION, started once (:class:`Room`), with exactly
these mounts (:func:`room_argv`, pinned by ``tests/test_sealed_room_argv``):

* the session's own copy of the folder (its worktree) at ``/workspace``,
  read-write - and its ``.git`` file (git's link from the copy to the
  folder's history) bound READ-ONLY over ``/workspace/.git``, so nothing in
  the room can point the PC's own git at a history of the room's making
  (review: a forged link with ``core.fsmonitor`` in its config ran a command
  on the PC at the night's ``git add``). :func:`guard_host_git` checks the
  same link again before Iron Jarvis's own git runs in a sealed folder;
* a copy of the history at ``/room/git`` (``git clone --bare --no-local
  --single-branch``, used through ``GIT_DIR``; the PC never runs git on it
  again, it is kept across a restart of the room, and a removed room's copy
  MOVES to ``<home>/trash/<stamp>/`` like a removed copy of the folder);
* the folder's dependency volumes, READ-ONLY, at their paths in
  ``/workspace`` (filled by the folder's setup step, ``harness/night_room``);
* a tmpfs for ``/tmp`` and the room's home.

Never the home folder, never the engine's socket, never ``--privileged`` or
an added capability, never the real ``.git``, never a network
(``--network none``), never the PC's environment (only the variables named
here are set inside).

EACH COMMAND (:meth:`Room.run`) is ``exec`` through ``procs.run`` with the
shell tool's own stop seams. The command runs under a small wrapper that
writes its process id to ``/tmp/.ij-cmd-<token>``; a time-out, a Stop or a
cancelled call kills that process and everything under it inside the room
(:data:`KILL_SCRIPT`), then the client. The room is removed when the
session's programs end (``procs.add_end_hook``) and rooms of THIS home left
by a crash are removed at start-up (:func:`sweep`) — never another home's
(a scratch daemon on the same PC never touches the installed app's rooms),
never anything not named ``ij-room-<this home's tag>-…``.

WHICH SESSION IS SEALED is decided here, keyed on the session (never on a
model argument): :func:`sealed_spec` answers for a ``build:<id>`` session or
a helper registered for one (``harness/command_env.build_session_of``), from
memory first and the session's stored setup (``sealed_room``) after a
restart. In a sealed session a room that cannot start REFUSES in words; it
never falls back to the PC (``sandbox/shell_tool``).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..core import procs
from .base import SandboxResult

log = logging.getLogger(__name__)

#: The container programs looked for, in order.
ENGINES: tuple[str, ...] = ("docker", "podman")
#: How long the engine may take to answer ``info``.
PROBE_TIMEOUT_S = 8.0
#: ...the FIRST time this run of the app asks it (H-4): an engine that is
#: still starting (Docker started by its socket, Podman's first run, Docker
#: Desktop waking) can take longer than PROBE_TIMEOUT_S to answer its first
#: ``info``. Once an ask of an engine has ended, PROBE_TIMEOUT_S again.
FIRST_PROBE_TIMEOUT_S = 30.0
#: How long an answer is remembered.
PROBE_TTL_S = 60.0
#: Every room this app makes is named with this prefix (then this home's tag).
ROOM_PREFIX = "ij-room-"
#: Where things sit inside a room.
WORKSPACE = "/workspace"
GIT_DIR = "/room/git"
ROOM_HOME = "/room/home"
SRC_DIR = "/room/src"
#: The room's limits.
MEMORY_MB = 4096
CPUS = 2
PIDS_LIMIT = 512
#: Bounds of the engine calls.
START_TIMEOUT_S = 90.0
REMOVE_TIMEOUT_S = 30.0
KILL_TIMEOUT_S = 15.0
CLONE_TIMEOUT_S = 180.0
#: How long the room keeps running with nothing to do (it is removed with
#: its session long before; this only bounds a room whose daemon died).
IDLE_LOOP = "trap 'exit 0' TERM INT; while :; do sleep 3600 & wait $!; done"

#: The package folder where the setup step keeps a package manager the image
#: does not hold (pnpm, yarn: ``harness/night_room.guess``); its ``bin`` is
#: first on the PATH of every command in the room.
TOOLS_DIR = ".ij-tools"
#: The wrapper every command runs under: its own pid kept for a Stop, the
#: package folder's tools on the PATH, the command in a shell of its own, the
#: pid file removed after.
WRAPPER = (
    'echo $$ > "/tmp/.ij-cmd-$1"; [ -d "/workspace/.ij-tools/bin" ] && PATH="/workspace/.ij-tools/bin:$PATH"; '
    'export PATH; sh -c "$2"; s=$?; rm -f "/tmp/.ij-cmd-$1"; exit $s'
)
#: What a Stop or a time-out runs inside the room: every process under the
#: command is frozen top-down (so none starts another), then all are killed.
KILL_SCRIPT = (
    'f="/tmp/.ij-cmd-$1"; [ -f "$f" ] || exit 0; p=$(cat "$f"); all=""; '
    'walk(){ all="$all $1"; kill -STOP "$1" 2>/dev/null; '
    'for c in $(grep -l "^PPid:[[:space:]]*$1\\$" /proc/[0-9]*/status 2>/dev/null | cut -d/ -f3); '
    'do walk "$c"; done; }; walk "$p"; kill -KILL $all 2>/dev/null; rm -f "$f"; exit 0'
)

#: The words of a refusal. Each is the start of a sentence that says why.
NO_ENGINE = "This PC has no Docker or Podman, so there is no sealed room here."
ENGINE_DOWN = "{name} is installed but is not running, so the sealed room cannot start."
ENGINE_SLOW = "{name} did not answer within {s} seconds, so the sealed room cannot start."
ENGINE_WINDOWS = (
    "{name} is set up for Windows programs only, and the sealed room needs it set up for Linux "
    "(in {name}'s own menu, choose \"Switch to Linux containers\")."
)
#: Said in a sealed session when its room cannot start. The command did NOT run.
REFUSED = (
    "Nothing was run: this session's commands run only in its sealed room, and the sealed room "
    "could not start ({why}). Iron Jarvis never runs them on your PC instead."
)


class RoomRefused(RuntimeError):
    """The room cannot be made or used; ``str()`` is plain words."""


@dataclass(frozen=True)
class Engine:
    name: str
    path: str

    @property
    def label(self) -> str:
        if self.name == "bwrap":
            return "bubblewrap"  # 29-c: the room on Linux with no container program
        if self.name == "wsl":
            from .room_wsl import LABEL

            return LABEL  # 29-d: the room on Windows with no container program
        return "Podman" if self.name == "podman" else "Docker"

    @property
    def cmd(self) -> tuple[str, ...]:
        return _cmd_of(self.path)


def _cmd_of(engine: Any) -> tuple[str, ...]:
    """How the engine's program is started: its path; or, for a list given by
    a caller, that list. From source only, a ``docker.py`` found on PATH is
    run by this Python (the tests' fake engine on Windows, where a ``.cmd``
    shim would hand the command line to cmd.exe's own parser); never in the
    packaged app."""
    import sys

    if isinstance(engine, (list, tuple)):
        return tuple(str(x) for x in engine)
    path = str(engine)
    if path.lower().endswith(".py") and not getattr(sys, "frozen", False):
        return (sys.executable, path)
    return (path,)


@dataclass(frozen=True)
class Status:
    ready: bool
    engine: "Engine | None" = None
    reason: str = ""

    @property
    def kind(self) -> str:
        """29-c: the kind of room a ready answer makes: ``"bwrap"`` (made by
        bubblewrap: ``sandbox/room_bwrap``), ``"container"`` (Docker's or
        Podman's), or "" when there is none."""
        if not self.ready or self.engine is None:
            return ""
        if self.engine.name in IMAGELESS:
            return self.engine.name  # 29-c "bwrap"; 29-d "wsl"
        return "container"

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ready": self.ready, "engine": self.engine.label if self.engine else "",
                               "reason": self.reason, "kind": self.kind}
        if imageless(self.kind):
            # 29-c / 29-d: what this room is, and that it is weaker.
            out["note"] = note_for(self.kind)
        return out


#: 29-c: a spec's ``kind`` when bubblewrap makes the room on Linux.
KIND_BWRAP = "bwrap"
#: 29-d: a spec's ``kind`` when the room is in Iron Jarvis's own small Linux
#: on Windows (``sandbox/room_wsl``: bubblewrap inside it).
KIND_WSL = "wsl"
#: The kinds of room with NO image, NO setup step per folder and NO page door
#: (each command its own bubblewrap room). The ONE list every door reads
#: (:func:`imageless`).
IMAGELESS: tuple[str, ...] = (KIND_BWRAP, KIND_WSL)


def imageless(kind: Any) -> bool:
    """29-d: is ``kind`` a room with no image, no setup step per folder and no
    page door (bubblewrap's, on Linux or in Iron Jarvis's own small Linux)?"""
    return str(kind or "") in IMAGELESS


def note_for(kind: Any) -> str:
    """What Settings and the doctor say beside a ready room of ``kind`` ("" for
    a room with an image)."""
    if kind == KIND_BWRAP:
        from .room_bwrap import WEAKER

        return WEAKER
    if kind == KIND_WSL:
        from .room_wsl import NOTE

        return NOTE
    return ""


def misfit_for(kind: Any, *places: "tuple[str, Any]") -> str:
    """29-d: why a room of ``kind`` cannot hold these folders (``(what,
    path)`` pairs), or "": bubblewrap's on Linux (a folder inside a system
    folder, ``room_bwrap.misfit``), Iron Jarvis's own small Linux on Windows
    (a folder not on a drive with a letter, ``room_wsl.misfit``). Never
    raises."""
    try:
        if kind == KIND_BWRAP:
            from .room_bwrap import misfit

            return misfit(*places)
        if kind == KIND_WSL:
            from .room_wsl import misfit as wsl_misfit

            return wsl_misfit(*places)
    except Exception:  # noqa: BLE001 — unknown is the room's own refusal at start
        log.warning("whether the sealed room can hold a folder could not be read", exc_info=True)
    return ""


#: How the doors name Iron Jarvis's own folder among a task's places.
OWN_FOLDER = "Iron Jarvis's own folder"


def sign_in_misfit(*places: "tuple[str, Any]") -> str:
    """Review of 29-e: why a room of ANY kind cannot be made for these
    folders (``(what, path)`` pairs: the session's or task's folder, its
    repository, its copy): one is or holds a sign-in
    (``sandbox/room_signin``), and a room's copy carries its folder's files.
    "" when none does. The early check of the night's choice
    (``night_room.decide``) and a session's switch
    (``sealed_session.folder_ready``); every room's start checks again
    (:func:`check_workspace`). Iron Jarvis's own folder (:data:`OWN_FOLDER`,
    named beside them for bubblewrap's system-folder check) is never put in a
    room, so it is not one of them here. Never raises."""
    try:
        from .room_signin import misfit

        return misfit(*(p for p in places if p[0] != OWN_FOLDER))
    except Exception:  # noqa: BLE001 — unknown is the room's own refusal at start
        log.warning("whether a folder holds a sign-in could not be read", exc_info=True)
        return ""


def imageless_engine(kind: Any) -> "Engine":
    """The engine of an imageless room of ``kind`` when it makes a room here.
    Raises ``RoomRefused`` in words."""
    if kind == KIND_WSL:
        from .room_wsl import engine as wsl_engine

        return wsl_engine()
    from .room_bwrap import engine as bwrap_engine

    return bwrap_engine()


_STATUS_LOCK = threading.Lock()
_STATUS: dict[str, Any] = {"at": -1e9, "value": None}
#: 29-c: bubblewrap's answer, remembered as long (``bwrap_status``).
_BWRAP_STATUS: dict[str, Any] = {"at": -1e9, "value": None}
#: 29-d: Iron Jarvis's own small Linux's answer, remembered as long (``wsl_status``).
_WSL_STATUS: dict[str, Any] = {"at": -1e9, "value": None}
#: The engines (by path) an ask of which has ended in this run of the app:
#: they have had their first, longer limit.
_ASK_ENDED: set[str] = set()
#: Review of 29-c: Iron Jarvis's own folder in this run of the app, noted by
#: ``platform.build_platform`` (:func:`note_app_home`). bubblewrap's room
#: shows every system folder whole, so an own folder inside one (``--root
#: /opt/ij``) means NO room of that kind here (:func:`bwrap_status`).
_APP_HOME: dict[str, str] = {"path": ""}


def note_app_home(home: Any) -> None:
    """Note Iron Jarvis's own folder for this run (``build_platform``)."""
    with _STATUS_LOCK:
        _APP_HOME["path"] = str(home or "")


def engine_env() -> dict[str, str]:
    """The environment the engine's CLI runs with: the daemon's, secrets
    removed (``native.build_env``) — the CLI needs PATH and the user's own
    container settings; NOTHING of it reaches inside a room (only ``-e``
    names set by :func:`room_argv` do)."""
    from .native import build_env

    try:
        return build_env()
    except Exception:  # noqa: BLE001 — the plain environment still finds the CLI
        return dict(os.environ)


def _first_line(data: bytes | str, cap: int = 200) -> str:
    from ..detections.redact import mask

    text = procs.text(data) if isinstance(data, (bytes, bytearray)) else str(data or "")
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = str(mask(line))
    return line if len(line) <= cap else line[: cap - 1] + "…"


def _probe() -> Status:
    found = [(n, shutil.which(n)) for n in ENGINES]
    found = [(n, p) for n, p in found if p]
    if not found:
        return Status(False, None, NO_ENGINE)
    last: "Status | None" = None
    for name, path in found:
        eng = Engine(name, str(path))
        with _STATUS_LOCK:
            limit = PROBE_TIMEOUT_S if eng.path in _ASK_ENDED else FIRST_PROBE_TIMEOUT_S
        try:
            r = procs.run([*eng.cmd, "info", "--format", "{{.OSType}}"], timeout=limit,
                          env=engine_env())
        except OSError:
            last = Status(False, eng, ENGINE_DOWN.format(name=eng.label))
            continue
        finally:
            with _STATUS_LOCK:
                _ASK_ENDED.add(eng.path)
        if r.timed_out:
            last = Status(False, eng, ENGINE_SLOW.format(name=eng.label, s=int(limit)))
            continue
        if r.returncode != 0:
            last = Status(False, eng, ENGINE_DOWN.format(name=eng.label))
            continue
        os_type = procs.text(r.stdout).strip().lower()
        if os_type == "linux":
            return Status(True, eng, "")
        last = Status(False, eng, ENGINE_WINDOWS.format(name=eng.label))
    return last or Status(False, None, NO_ENGINE)


def status(*, refresh: bool = False) -> Status:
    """Is a sealed room possible on this PC, and with what? Docker or Podman
    first (:func:`container_status`); 29-c: on Linux with neither working,
    bubblewrap (:func:`bwrap_status`: nothing to download or set up). When
    neither makes a room, the answer says why for both. BLOCKING; never
    raises."""
    first = container_status(refresh=refresh)
    if first.ready:
        return first
    from . import room_bwrap as RB
    from . import room_wsl as RW

    if RW.on_windows() and RW.NAMES:
        # 29-d: on Windows with neither working, Iron Jarvis's own small Linux
        # (set up once, after a yes that names the download).
        third = wsl_status(refresh=refresh)
        if third.ready:
            return third
        if first.engine is None:
            return third
        return Status(False, first.engine, f"{first.reason} {third.reason}".strip())
    if not RB.on_linux() or not RB.NAMES:
        return first
    second = bwrap_status(refresh=refresh)
    if second.ready:
        return second
    if first.engine is None and second.engine is None:
        return Status(False, None, RB.NO_ROOM)
    return Status(False, first.engine or second.engine, f"{first.reason} {second.reason}".strip())


def bwrap_status(*, refresh: bool = False) -> Status:
    """29-c: can bubblewrap make a room on this PC (``room_bwrap.probe``)?
    Remembered :data:`PROBE_TTL_S`. Review of 29-c: a ready answer is NOT
    ready while Iron Jarvis's own folder (:func:`note_app_home`) is inside a
    system folder (``room_bwrap.HOME_IN_SYSTEM``) — read on every ask, after
    the remembered answer, so every door, Settings and the doctor say the
    same. BLOCKING (one bounded run); never raises."""
    from . import room_bwrap as RB

    now = time.monotonic()
    with _STATUS_LOCK:
        cached = _BWRAP_STATUS["value"]
        fresh = cached is not None and not refresh and now - _BWRAP_STATUS["at"] < PROBE_TTL_S
    if fresh:
        return _home_holds(cached)  # outside the lock: it takes the lock itself
    try:
        value = RB.probe() or Status(False, None, RB.NOT_FOUND if RB.on_linux() else RB.NOT_LINUX)
    except Exception:  # noqa: BLE001 — unknown is "not available", never a claim
        log.warning("bubblewrap could not be asked", exc_info=True)
        value = Status(False, None, RB.NOT_FOUND)
    with _STATUS_LOCK:
        _BWRAP_STATUS.update(at=time.monotonic(), value=value)
    return _home_holds(value)


def wsl_status(*, refresh: bool = False) -> Status:
    """29-d: is Iron Jarvis's own small Linux a sealed room on this PC
    (``room_wsl.probe``: Windows' Linux layer on, this home's small Linux in
    it, every measurement passed)? Remembered :data:`PROBE_TTL_S`. BLOCKING
    (two bounded asks of ``wsl.exe``); never raises."""
    from . import room_wsl as RW

    now = time.monotonic()
    with _STATUS_LOCK:
        cached = _WSL_STATUS["value"]
        if cached is not None and not refresh and now - _WSL_STATUS["at"] < PROBE_TTL_S:
            return cached
    try:
        value = RW.probe() or Status(False, None, RW.NO_WSL if RW.on_windows() else RW.NOT_WINDOWS)
    except Exception:  # noqa: BLE001 — unknown is "not available", never a claim
        log.warning("Iron Jarvis's own small Linux could not be asked", exc_info=True)
        value = Status(False, None, RW.NO_WSL)
    with _STATUS_LOCK:
        _WSL_STATUS.update(at=time.monotonic(), value=value)
    return value


def _home_holds(st: Status) -> Status:
    """``st`` — or, when it is ready and Iron Jarvis's own folder is inside a
    system folder, not ready and why. Never raises."""
    if not st.ready:
        return st
    from . import room_bwrap as RB

    with _STATUS_LOCK:
        home = _APP_HOME["path"]
    why = RB.home_misfit(home) if home else ""  # never raises
    if not why:
        # 29-e (D-29.4): a sign-in inside a system folder this room shows
        # whole means no room of this kind here (``sandbox/room_signin``).
        from .room_signin import in_system

        why = in_system(RB.SYSTEM_DIRS, home)
        why = why + "." if why else ""
    return Status(False, st.engine, why) if why else st


def container_status(*, refresh: bool = False) -> Status:
    """Is a room of Docker's or Podman's possible on this PC? (A room with an
    image: the try room, a folder's own room.) Remembered
    :data:`PROBE_TTL_S`. BLOCKING (up to :data:`PROBE_TIMEOUT_S` per engine
    found; :data:`FIRST_PROBE_TIMEOUT_S` the first time an engine is asked);
    never raises."""
    now = time.monotonic()
    with _STATUS_LOCK:
        cached = _STATUS["value"]
        if cached is not None and not refresh and now - _STATUS["at"] < PROBE_TTL_S:
            return cached
    try:
        value = _probe()
    except Exception:  # noqa: BLE001 — unknown is "not available", never a claim
        log.warning("the sealed room's engine could not be asked", exc_info=True)
        value = Status(False, None, NO_ENGINE)
    with _STATUS_LOCK:
        _STATUS.update(at=time.monotonic(), value=value)
    return value


def forget_status() -> None:
    """Drop the remembered answer (tests; a press of "check again"): the
    next ask of each engine is a first ask again."""
    with _STATUS_LOCK:
        _STATUS.update(at=-1e9, value=None)
        _BWRAP_STATUS.update(at=-1e9, value=None)
        _WSL_STATUS.update(at=-1e9, value=None)
        _ASK_ENDED.clear()


# --------------------------------------------------------------------------- #
# names and the command lines (pure)
# --------------------------------------------------------------------------- #

_SAFE = re.compile(r"[^a-zA-Z0-9_.-]")
#: An image name as the card shows it: registry/name:tag or @digest.
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,199}$")
#: A dependency folder inside the project (relative, plain).
_DEP_PATH = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]*(/[A-Za-z0-9_.][A-Za-z0-9_.-]*){0,3}$")
#: At most this many dependency folders per folder.
MAX_DEPS = 6
#: Where the engine's own socket can be reached. A room never mounts one.
ENGINE_SOCKETS: tuple[str, ...] = (
    "docker.sock", "podman.sock", "/run/podman", "//./pipe/docker_engine", "\\\\.\\pipe\\docker_engine",
    "containerd.sock",
)


def home_tag(home: Any) -> str:
    """Six hex characters naming THIS Iron Jarvis home, so two apps on one PC
    (the installed one and a scratch daemon) never touch each other's rooms."""
    return hashlib.sha256(str(Path(str(home)).resolve()).lower().encode("utf-8")).hexdigest()[:6]


def room_name(home: Any, thread_id: str) -> str:
    """``ij-room-<home tag>-<session>`` (a container name's own characters)."""
    tail = _SAFE.sub("", str(thread_id or ""))[:40] or "x"
    return f"{ROOM_PREFIX}{home_tag(home)}-{tail}"


def prepare_name(home: Any, folder_key: str) -> str:
    return f"{ROOM_PREFIX}{home_tag(home)}-prep-{hashlib.sha256(folder_key.encode()).hexdigest()[:10]}"


def volume_name(home: Any, folder_key: str, dep_path: str) -> str:
    """The dependency volume of one folder's ``dep_path`` (kept between
    nights; removed when the folder's setup is forgotten)."""
    digest = hashlib.sha256(f"{folder_key}\0{dep_path}".encode()).hexdigest()[:12]
    return f"{ROOM_PREFIX}{home_tag(home)}-dep-{digest}"


def check_image(image: Any) -> str:
    text = str(image or "").strip()
    if not _IMAGE.match(text) or ".." in text:
        raise RoomRefused("That image name is not one the sealed room can use.")
    return text


def check_dep_paths(paths: Any) -> list[str]:
    out: list[str] = []
    for raw in list(paths or [])[:MAX_DEPS + 1]:
        p = str(raw or "").strip()
        if not p:
            continue
        if p.startswith(("/", "\\")) or "\\" in p or ":" in p:
            raise RoomRefused(f"'{raw}' is not a folder the sealed room can keep packages in.")
        p = p.rstrip("/")
        parts = p.split("/")
        if not _DEP_PATH.match(p) or any(part in ("..", ".", ".git") for part in parts):
            raise RoomRefused(f"'{raw}' is not a folder the sealed room can keep packages in.")
        if p not in out:
            out.append(p)
    if len(out) > MAX_DEPS:
        raise RoomRefused(f"The sealed room keeps packages in at most {MAX_DEPS} folders.")
    return out


#: 29-b: the page door listens on THIS address of the PC only.
DOOR_HOST = "127.0.0.1"
#: At most this many ports per room.
MAX_PORTS = 4


def check_ports(ports: Any) -> list[int]:
    """The ports in a room its page door may lead to: whole numbers 1-65535,
    at most :data:`MAX_PORTS`, no repeats. Raises :class:`RoomRefused`."""
    out: list[int] = []
    for raw in list(ports or [])[: MAX_PORTS + 1]:
        if isinstance(raw, bool):
            raise RoomRefused(f"'{raw}' is not a port the sealed room can open.")
        try:
            port = int(str(raw).strip())
        except (TypeError, ValueError):
            raise RoomRefused(f"'{raw}' is not a port the sealed room can open.") from None
        if not 1 <= port <= 65535 or str(port) != str(raw).strip():
            raise RoomRefused(f"'{raw}' is not a port the sealed room can open.")
        if port not in out:
            out.append(port)
    if len(out) > MAX_PORTS:
        raise RoomRefused(f"The sealed room opens at most {MAX_PORTS} ports.")
    return out


def image_source(image: str) -> str:
    """Where an image is downloaded from, in words: its registry's name, or
    Docker Hub for a plain name (``python:3.12-slim``)."""
    first = str(image or "").split("/", 1)[0]
    if "/" in str(image or "") and ("." in first or ":" in first or first == "localhost"):
        return first
    return "Docker Hub"


def _host_user() -> str:
    """The room's user: this PC's own user id where the files are shared with
    Linux (so files the room writes stay the user's), else 1000."""
    getuid = getattr(os, "getuid", None)
    if getuid is not None:
        try:
            uid, gid = int(getuid()), int(os.getgid())  # type: ignore[attr-defined]
            if uid > 0:
                return f"{uid}:{gid}"
        except Exception:  # noqa: BLE001
            pass
    return "1000:1000"


def _mount_src(path: str) -> str:
    text = str(path)
    if not text or any(c in text for c in (",", '"', "\n", "\r", "\x00", "=")):
        raise RoomRefused("The folder's path holds a character the sealed room cannot pass along.")
    return text


#: C20-A6: Bare Windows raw volume device paths (``\\?\C:``, ``\\.\C:``, ``\??\C:``)
#: without a trailing separator refer to the raw volume device, not a folder.
_BARE_DRIVE_DEVICE_RX = re.compile(r"^(?:[\\/]{2}[?.]|[\\/]\?\?)[\\/][A-Za-z]:$")
#: C20-A6: Windows drive-relative paths (``C:``, ``C:foo``) resolve against a
#: hidden per-drive CWD instead of an explicit folder.
_DRIVE_RELATIVE_RX = re.compile(r"^[A-Za-z]:(?:$|[^\\/])")


def _plain_path(p: Any) -> str:
    """Strip Windows device/long-path prefixes and local admin-share spellings
    (``\\\\?\\C:\\…``, ``\\\\localhost\\C$\\…``) via :func:`room_signin._plain`
    so every spelling of the same folder normalizes identically (C20-A6)."""
    from .room_signin import _plain

    return _plain(str(p))


def _is_remote_or_device_path(raw: str) -> bool:
    """True for remote UNC shares or non-drive / bare-volume device paths
    (checked from TEXT before any ``realpath`` / ``is_absolute`` / stat call so
    Windows never initiates an SMB/NTLM probe) (C20-A6). Local-PC admin shares
    (``\\\\localhost\\C$\\…`` / ``\\\\?\\UNC\\localhost\\C$\\…``) return False on
    Windows so ``_plain_path`` normalizes them to ``C:\\…`` for drive/home/
    system/sign-in checks."""
    from ..core.safe_paths import is_network_spelling as _network_spelling
    from .room_signin import _ADMIN_SHARE, _DEVICE_PREFIX, _this_pc

    s = str(raw or "").strip()
    if not s:
        return False
    if _BARE_DRIVE_DEVICE_RX.match(s):
        return True
    if not _network_spelling(s):
        return False
    if os.name == "nt":
        m = _DEVICE_PREFIX.match(s)
        cand = ("\\\\" + s[m.end():]) if (m and m.group(1)) else s
        share = _ADMIN_SHARE.match(cand)
        if share and _this_pc(share.group(1)):
            return False
    return True


def _norm(p: Any) -> str:
    return os.path.normcase(os.path.normpath(os.path.realpath(_plain_path(p))))


def check_workspace(workspace: Any, user_home: Any = None) -> str:
    """The folder a room may hold: never the home folder or a folder above
    it, never the root of a drive, never a remote share, raw volume,
    drive-relative path, or Windows system folder."""
    raw = str(workspace or "").strip()
    if not raw:
        raise RoomRefused("A whole drive cannot be put in a sealed room.")
    if _is_remote_or_device_path(raw):
        raise RoomRefused("A network share or device path cannot be put in a sealed room.")
    plain = _plain_path(raw)
    if _DRIVE_RELATIVE_RX.match(raw) or _DRIVE_RELATIVE_RX.match(plain):
        raise RoomRefused("A drive-relative or raw volume path cannot be put in a sealed room.")
    ws = _norm(plain)
    home = _norm(user_home if user_home is not None else Path.home())
    if not ws or os.path.dirname(ws) == ws:
        raise RoomRefused("A whole drive cannot be put in a sealed room.")
    if ws == home or home.startswith(ws.rstrip(os.sep) + os.sep):
        raise RoomRefused("The sealed room never holds your home folder.")
    if os.name == "nt":
        sys_root = _norm(os.environ.get("SystemRoot") or r"C:\Windows")
        if ws == sys_root or ws.startswith(sys_root.rstrip(os.sep) + os.sep):
            raise RoomRefused("A Windows system folder cannot be put in a sealed room.")
    # 29-e (D-29.4): never a folder that is or holds a sign-in (a coding
    # tool's, your accounts', Iron Jarvis's own keys) — the start of EVERY
    # room calls this (``sandbox/room_signin``). Review of 29-e: nor a copy
    # MADE FROM one — the copy carries the repository's tracked files, so the
    # repository it was made from (read from the copy's own git link,
    # :func:`source_of`) is checked too; it holds the session's folder.
    from .room_signin import misfit as sign_in_misfit

    why = sign_in_misfit(("its copy of the folder", plain), ("its folder", source_of(plain)))
    if why:
        raise RoomRefused(why[:1].upper() + why[1:] + ".")
    return str(Path(plain))


def source_of(worktree: Any) -> str:
    """Review of 29-e: the repository folder a copy (``git worktree``) was
    made from, read from the copy's own git link while it is git's own
    (``<repo>/.git/worktrees/<name>``: the folder above that ``.git``; a bare
    repository's own folder), else "". Reads two small files; never raises."""
    try:
        records = _records_of(worktree)
        if records is None:
            return ""
        common = Path(os.path.realpath(str(records))).parent.parent
        return str(common.parent if common.name.lower() == ".git" else common)
    except (OSError, ValueError):
        return ""


def room_argv(
    engine_cmd: Any, *, name: str, image: str, workspace: str, git_dir: str, git_link: str,
    deps: "list[tuple[str, str]]", label: str, user: str = "",
    memory_mb: int = MEMORY_MB, cpus: int = CPUS,
) -> list[str]:
    """The ONE command line that starts a room. PURE (and pinned): the
    network is none, every capability is dropped, privileges cannot grow,
    the session's copy and the history copy are the only folders of the PC
    in it, the copy's ``.git`` link is bound READ-ONLY over its own place
    (``git_link``, required), and each dependency volume is read-only.

    29-b: a room with a PAGE DOOR is started exactly the same way — still
    ``--network none``. The door is not a published port (measured: Docker
    29.4 publishes nothing for a container on a network with no way out,
    ``docs/rules/build.md``); it is ``sandbox/room_door``, which carries each
    connection from 127.0.0.1 on this PC through the engine's own ``exec``."""
    image = check_image(image)
    if not str(git_link or "").strip():
        raise RoomRefused(LINK_CHANGED)
    argv = [
        *_cmd_of(engine_cmd), "run", "-d", "--name", name, "--label", f"ironjarvis.room={label}",
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(PIDS_LIMIT), "--memory", f"{int(memory_mb)}m", "--cpus", str(int(cpus)),
        "--user", user or _host_user(), "-w", WORKSPACE,
        "-e", f"HOME={ROOM_HOME}", "-e", f"GIT_DIR={GIT_DIR}", "-e", f"GIT_WORK_TREE={WORKSPACE}",
        "--mount", f"type=bind,src={_mount_src(workspace)},dst={WORKSPACE}",
        "--mount", f"type=bind,src={_mount_src(git_link)},dst={WORKSPACE}/.git,readonly",
        "--mount", f"type=bind,src={_mount_src(git_dir)},dst={GIT_DIR}",
    ]
    for volume, dep in deps:
        dep = check_dep_paths([dep])[0]
        argv += ["--mount", f"type=volume,src={_SAFE.sub('', volume)},dst={WORKSPACE}/{dep},readonly"]
    argv += [
        "--tmpfs", "/tmp:rw,exec,size=1024m,mode=1777",
        "--tmpfs", f"{ROOM_HOME}:rw,exec,size=512m,mode=1777",
        "--entrypoint", "sh", image, "-c", IDLE_LOOP,
    ]
    return argv


#: The setup step's script: the folder's BASE commit (a tar made by ``git
#: archive``, mounted read-only) is unpacked, then the folder's own install
#: command runs and fills the dependency volumes.
PREPARE_SCRIPT = f'mkdir -p {WORKSPACE} && tar -xf {SRC_DIR}/base.tar -C {WORKSPACE} && cd {WORKSPACE} && sh -c "$1"'


def prepare_argv(
    engine_cmd: Any, *, name: str, image: str, src_dir: str, deps: "list[tuple[str, str]]",
    command: str, label: str, memory_mb: int = MEMORY_MB, cpus: int = CPUS,
) -> list[str]:
    """The setup step's command line (D-29.2): the ONE run that has the
    network, on a copy of the folder's base commit (never anything a model
    wrote), its dependency volumes read-write. PURE. No PC folder but the
    read-only one holding the base copy; no socket; no privilege flag."""
    image = check_image(image)
    argv = [
        *_cmd_of(engine_cmd), "run", "--rm", "--name", name, "--label", f"ironjarvis.room={label}",
        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
        "--cap-add", "SETUID", "--cap-add", "SETGID", "--security-opt", "no-new-privileges",
        "--pids-limit", str(PIDS_LIMIT * 2), "--memory", f"{int(memory_mb)}m", "--cpus", str(int(cpus)),
        "--user", "0:0", "-w", WORKSPACE, "-e", "HOME=/tmp/home",
        "--mount", f"type=bind,src={_mount_src(src_dir)},dst={SRC_DIR},readonly",
    ]
    for volume, dep in deps:
        dep = check_dep_paths([dep])[0]
        argv += ["--mount", f"type=volume,src={_SAFE.sub('', volume)},dst={WORKSPACE}/{dep}"]
    argv += ["--tmpfs", "/tmp:rw,exec,size=2048m,mode=1777", "--entrypoint", "sh", image,
             "-c", PREPARE_SCRIPT, "ij", str(command)]
    return argv


# --------------------------------------------------------------------------- #
# the engine calls
# --------------------------------------------------------------------------- #


def _engine() -> Engine:
    """Docker or Podman (a room with an image; 29-c: never bubblewrap)."""
    st = container_status()
    if not st.ready or st.engine is None:
        raise RoomRefused(st.reason or NO_ENGINE)
    return st.engine


def _call(argv: list[str], timeout: float, **kw: Any) -> procs.Result:
    return procs.run(argv, timeout=timeout, env=engine_env(), **kw)


def image_present(image: str) -> bool:
    eng = _engine()
    try:
        r = _call([*eng.cmd, "image", "inspect", "--format", "{{.Id}}", check_image(image)], 30.0)
    except OSError:
        return False
    return r.returncode == 0 and not r.timed_out


def pull(image: str, *, timeout: float = 900.0, on_spawn: Any = None) -> None:
    """Download ``image`` (only after the user's yes that named it, D-29.3)."""
    eng = _engine()
    r = _call([*eng.cmd, "pull", check_image(image)], timeout, **({"on_spawn": on_spawn} if on_spawn else {}))
    if r.timed_out:
        raise RoomRefused(f"Downloading {image} did not finish within {int(timeout // 60)} minutes.")
    if r.returncode != 0:
        raise RoomRefused(f"{image} could not be downloaded ({_first_line(r.stderr or r.stdout)}).")


def remove_container(name: str) -> bool:
    """``rm -f`` ONE room of this app (the name must carry the prefix)."""
    if not str(name).startswith(ROOM_PREFIX):
        return False
    try:
        eng = _engine()
        r = _call([*eng.cmd, "rm", "-f", name], REMOVE_TIMEOUT_S)
        return r.returncode == 0
    except (RoomRefused, OSError):
        return False


def remove_volumes(names: "list[str]") -> int:
    gone = 0
    try:
        eng = _engine()
    except RoomRefused:
        return 0
    for name in names:
        if not str(name).startswith(ROOM_PREFIX):
            continue
        try:
            if _call([*eng.cmd, "volume", "rm", "-f", name], REMOVE_TIMEOUT_S).returncode == 0:
                gone += 1
        except OSError:
            pass
    return gone


def parse_listening(text: str) -> "set[int]":
    """The LISTEN ports in ``/proc/net/tcp`` / ``tcp6`` text (state ``0A``).
    PURE."""
    out: set[int] = set()
    for line in str(text or "").splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[3] != "0A" or ":" not in parts[1]:
            continue
        try:
            out.add(int(parts[1].rsplit(":", 1)[1], 16))
        except ValueError:
            continue
    return out


def _rmtree(path: Path) -> None:
    def _writable(fn: Callable[..., Any], p: str, _exc: Any) -> None:
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            fn(p)
        except OSError:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_writable)  # noqa: PTH — our own copy, never the user's


def rooms_dir(home: Any) -> Path:
    return Path(str(home)) / "rooms"


def _run_git(args: list[str], cwd: Path, timeout: float = CLONE_TIMEOUT_S, input: "bytes | None" = None) -> Any:
    from ..git.integration import run_git
    from ..harness.branches import git_env

    return run_git([*host_git_args(), "-c", "core.quotepath=off", *args], cwd,
                   timeout=timeout, env=git_env(), identity=False, encoding="utf-8", input=input)


#: Git never goes INTO a repository inside the copy (review of 29-a: a
#: repository the room made at ``N/.git``, once ``N`` was a submodule entry,
#: had the PC's ``git status`` / ``diff`` run git inside it, with ITS config:
#: a ``filter.<x>.clean`` or a ``core.fsmonitor`` ran on the PC). Measured on
#: real git: these stop ``diff`` and ``status``; ``add`` still goes in, so
#: :func:`add_all_args` leaves every such path out of it.
_NOT_INTO_REPOS = [
    "-c", "diff.ignoreSubmodules=all", "-c", "submodule.recurse=false", "-c", "status.submoduleSummary=false",
    "-c", "diff.submodule=short", "-c", "push.recurseSubmodules=no", "-c", "fetch.recurseSubmodules=false",
]


def host_git_args() -> list[str]:
    """What Iron Jarvis's OWN git puts first in a sealed session's folder:
    hooks pointed at an empty folder (:func:`no_hooks_dir`), no file system
    monitor (``core.fsmonitor`` names a command git runs), and never into a
    repository inside the copy (:data:`_NOT_INTO_REPOS`)."""
    return ["-c", f"core.hooksPath={no_hooks_dir()}", "-c", "core.fsmonitor=false", *_NOT_INTO_REPOS]


#: The mark, in a sealed copy's own folder of git's records (``<repo>/.git/
#: worktrees/<name>/``: outside the copy, where the room cannot write), that
#: makes EVERY git of Iron Jarvis's in the copy a guarded one
#: (``harness/branches._g``), the Build page's included.
SEALED_MARK = "ironjarvis-sealed"
#: How many entries :func:`nested_git` looks at before it stops.
NESTED_WALK_CAP = 200_000


def _records_of(worktree: Any) -> "Path | None":
    """The copy's folder of git's records, read from its ``.git`` link —
    only while that link is git's own (:func:`git_link_problem`)."""
    if git_link_problem(worktree):
        return None
    try:
        text = (Path(str(worktree)) / ".git").read_text(encoding="utf-8", errors="replace").strip()
        target = Path(text[len("gitdir:"):].strip())
        if not target.is_absolute():
            target = Path(str(worktree)) / target
        return target
    except OSError:
        return None


def mark_sealed(worktree: Any) -> None:
    """Mark ``worktree`` as a sealed copy (:data:`SEALED_MARK`). Raises
    :class:`RoomRefused` in words when it cannot be: an unmarked copy would
    get the Build page's plain git."""
    records = _records_of(worktree)
    if records is None:
        raise RoomRefused(LINK_CHANGED)
    try:
        mark = records / SEALED_MARK
        if not mark.is_file():
            mark.write_text("This copy of the folder is a sealed room's.\n", encoding="utf-8")
    except OSError:
        raise RoomRefused("Iron Jarvis could not mark its copy of the folder as sealed") from None


def sealed_copy(cwd: Any) -> bool:
    """Is ``cwd`` a sealed copy (:func:`mark_sealed`)? Reads two small files;
    never raises."""
    try:
        if not (Path(str(cwd)) / ".git").is_file():
            return False
        records = _records_of(cwd)
        return records is not None and (records / SEALED_MARK).is_file()
    except (OSError, ValueError):
        return False


#: 29-f: the mark of a FENCED copy (``sandbox/fence``), beside the sealed one,
#: in the same folder of git's records the fenced commands cannot write.
FENCED_MARK = "ironjarvis-fenced"
#: 29-f: every fenced copy this home made, kept OUTSIDE the copies
#: (``<home>/fence/copies.json``): a fenced command can delete and rewrite its
#: copy's ``.git`` link (its folder is Low), and a forged link would hide the
#: records' mark — the list still knows the copy, so Iron Jarvis's own git
#: there checks the link and refuses (:func:`guard_host_git`).
FENCED_COPIES_FILE = "copies.json"
FENCED_COPIES_MAX = 2000
_FENCED_LOCK = threading.Lock()
_FENCED_COPIES: dict[str, Any] = {"home": None, "paths": set()}


def _fenced_file(home: str) -> Path:
    return Path(home) / "fence" / FENCED_COPIES_FILE


def _fenced_paths() -> "set[str]":
    """The fenced copies known to this run (loaded once per noted home).
    Call under ``_FENCED_LOCK``."""
    home = _APP_HOME.get("path") or ""
    if home and _FENCED_COPIES["home"] != home:
        _FENCED_COPIES["home"] = home
        try:
            import json as _json

            data = _json.loads(_fenced_file(home).read_text(encoding="utf-8"))
            if isinstance(data, list):
                _FENCED_COPIES["paths"].update(str(x) for x in data if isinstance(x, str))
        except (OSError, ValueError):
            pass
    return _FENCED_COPIES["paths"]


def mark_fenced(worktree: Any, home: Any = None) -> None:
    """29-f: mark ``worktree`` as a fenced copy: the mark in its folder of
    git's records (:data:`FENCED_MARK`) and the copy in this home's list
    (:data:`FENCED_COPIES_FILE`). Raises :class:`RoomRefused` in words when
    it cannot be."""
    import json as _json

    records = _records_of(worktree)
    if records is None:
        raise RoomRefused(LINK_CHANGED)
    try:
        mark = records / FENCED_MARK
        if not mark.is_file():
            mark.write_text("This copy of the folder is a fenced night task's.\n", encoding="utf-8")
    except OSError:
        raise RoomRefused("Iron Jarvis could not mark its copy of the folder as fenced") from None
    where = str(home or _APP_HOME.get("path") or "")
    with _FENCED_LOCK:
        paths = _fenced_paths()
        paths.add(_norm(worktree))
        if where:
            try:
                f = _fenced_file(where)
                f.parent.mkdir(parents=True, exist_ok=True)
                try:
                    kept = _json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    kept = []
                kept = [x for x in (kept if isinstance(kept, list) else []) if isinstance(x, str)]
                if _norm(worktree) not in kept:
                    kept.append(_norm(worktree))
                tmp = f.with_suffix(".tmp")
                tmp.write_text(_json.dumps(kept[-FENCED_COPIES_MAX:]), encoding="utf-8")
                os.replace(tmp, f)
            except OSError:
                raise RoomRefused("Iron Jarvis could not note its copy of the folder as fenced") from None


def fenced_copy(cwd: Any) -> bool:
    """29-f: is ``cwd`` a fenced copy or a folder inside one? By the home's
    list first (a forged ``.git`` link cannot hide it), then by the records'
    mark. Never raises."""
    try:
        raw = str(cwd or "").strip()
        if not raw or _is_remote_or_device_path(raw):
            return False
        plain = _plain_path(raw)
        here = _norm(plain)
        with _FENCED_LOCK:
            paths = set(_fenced_paths())
        p = Path(here)
        if any(str(q) in paths for q in (p, *p.parents)):
            return True
        if not (Path(plain) / ".git").is_file():
            return False
        records = _records_of(plain)
        return records is not None and (records / FENCED_MARK).is_file()
    except (OSError, ValueError):
        return False


def guarded_copy(cwd: Any) -> bool:
    """29-f: is ``cwd`` a copy whose files something unattended wrote — a
    SEALED copy (:func:`sealed_copy`) or a FENCED one (:func:`fenced_copy`)?
    Iron Jarvis's own git in either is the guarded one (:func:`host_git_args`,
    :func:`guard_host_git`, :func:`add_all_plan`): a fenced command can
    rewrite the copy's ``.git`` link and plant a repository in it as a room
    can. The ONE reading every host-git door uses. Never raises."""
    return sealed_copy(cwd) or fenced_copy(cwd)


def in_sealed_copy(path: Any) -> bool:
    """29-e: is ``path`` a sealed copy (:func:`sealed_copy`) or a folder
    inside one? Walks up from ``path`` (two small reads per folder that has
    a ``.git`` file); never raises."""
    try:
        raw = str(path or "").strip()
        if not raw or _is_remote_or_device_path(raw):
            return False
        here = Path(os.path.realpath(_plain_path(raw)))
    except (OSError, ValueError):
        return False
    for folder in (here, *here.parents):
        if sealed_copy(folder):
            return True
    return False


#: Said when :func:`scan_nested_git` hits :data:`NESTED_WALK_CAP` before the
#: walk finishes, so :func:`add_all_plan` fails closed instead of staging
#: unverified subtrees.
NESTED_WALK_TRUNCATED = (
    "the folder has too many entries to verify there are no nested git "
    "repositories, so Iron Jarvis refused to stage it"
)


def scan_nested_git(worktree: Any, cap: int | None = None) -> "tuple[list[str], bool]":
    """Breadth-first scan for every entry named ``.git`` (any case) below the
    copy, returning ``(paths, truncated)``. Never follows symlinks or junctions.
    BLOCKING; never raises. ``truncated`` is True when ``cap`` is reached before
    all entries/subtrees could be inspected."""
    limit = NESTED_WALK_CAP if cap is None else cap
    root = str(worktree)
    out: list[str] = []
    seen = 0
    truncated = False
    queue: deque[tuple[str, str]] = deque([("", root)])
    while queue:
        if seen >= limit:
            truncated = True
            break
        rel_dir, path = queue.popleft()
        try:
            with os.scandir(path) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if seen >= limit:
                truncated = True
                break
            seen += 1
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            if entry.name.lower() == ".git":
                if rel_dir:
                    out.append(rel)
                continue
            try:
                junction = bool(getattr(entry, "is_junction", lambda: False)())
                if entry.is_dir(follow_symlinks=False) and not entry.is_symlink() and not junction:
                    queue.append((rel, entry.path))
            except OSError:
                continue
        if truncated:
            break
    return sorted(out), truncated


def nested_git(worktree: Any, cap: int | None = None) -> "list[str]":
    """Every entry named ``.git`` (any case: Windows opens ``.GIT`` as
    ``.git``) BELOW the copy (a folder, a file or a link) other than the
    copy's own link, "/" separated and relative to the copy: a repository
    something wrote inside it. Never through a link or a junction. BLOCKING;
    never raises; stops after ``cap`` entries."""
    return scan_nested_git(worktree, cap=cap)[0]


def _ignored(wt: Path, paths: "list[str]") -> "set[str]":
    """Which of ``paths`` git ignores (``check-ignore``: reads the copy's
    ignore files, goes into no repository). Empty when git cannot say."""
    got = _run_git(["check-ignore", "-z", "--stdin"], wt, 60.0,
                   input="".join(f"{p}\0" for p in paths).encode("utf-8"))
    if got.code != 0:  # 1: none ignored; 128: git could not say
        return set()
    return {p for p in str(got.out or "").split("\0") if p}


def add_all_plan(worktree: Any, *, cap: int | None = None) -> "tuple[list[str], list[str]]":
    """``git add`` of everything in a sealed copy EXCEPT a repository inside
    it, and the folders it leaves out for that. ``add`` goes into a
    repository whatever the config says (measured: a ``filter.<x>.clean`` in
    the inner repository's config ran), so every submodule entry of the
    copy's index and every folder holding a ``.git`` (:func:`scan_nested_git`)
    is left out by name. Fails closed with :class:`RoomRefused` if the walk
    hits ``cap`` before verifying the entire tree. The second list is the
    walk's folders (outermost only, never one already a submodule entry, never
    one git ignores: ``add`` would not take it, and naming an ignored path
    makes ``add`` fail): the night's commit says each one as left out (29-a
    review), never drops it silently. The index lives in the copy's records,
    where the room cannot write; a repository the room makes after the walk is
    only RECORDED by ``add`` (its HEAD is read, nothing in it runs; the night's
    screen then leaves it out). BLOCKING."""
    wt = Path(str(worktree))
    found_git, truncated = scan_nested_git(wt, cap=cap)
    if truncated:
        raise RoomRefused(NESTED_WALK_TRUNCATED)
    entries: set[str] = set()
    got = _run_git(["ls-files", "-s", "-z"], wt, 120.0)
    if got.ok:
        for item in str(got.out or "").split("\0"):
            meta, _tab, rel = item.partition("\t")
            if rel and meta.startswith("160000 "):
                entries.add(rel)
    repos: list[str] = []
    # sorted: a folder comes before every folder inside it
    for folder in sorted({rel.rsplit("/", 1)[0] for rel in found_git if "/" in rel}):
        if any(folder == p or folder.startswith(p + "/") for p in (*entries, *repos)):
            continue
        repos.append(folder)
    if repos:
        ignored = _ignored(wt, repos)
        repos = [r for r in repos if r not in ignored]
    skip = sorted({*entries, *repos})
    return ["add", "-A", "--", ".", *[f":(exclude,literal){p}" for p in skip]], repos


#: Turns off ``add``'s hint lines when an exclusion names an ignored path.
ADD_QUIET = ["-c", "advice.addIgnoredFile=false"]


def only_ignored_exclusions(add_args: "list[str]", code: int, err: str) -> bool:
    """Did the sealed ``add`` of :func:`add_all_plan` exit only because an
    exclusion names a path ``.gitignore`` covers? ``add`` then prints "The
    following paths are ignored…", one path a line (the exclusion, or the
    ignored folder above it), and exits 1 AFTER staging everything else
    (measured, git 2.50: a submodule entry under an ignored folder, and an
    ignored folder that holds tracked files). ``.`` alone never draws it, so
    every path named must be one of the exclusions or a folder above one;
    anything else (an ``error:``/``fatal:`` line, a path not excluded, another
    exit code) is a real failure; a ``warning:`` line (line endings) is not. Never raises (29-a review)."""
    if code != 1:
        return False
    skip = [a[len(":(exclude,literal)"):] for a in add_args if a.startswith(":(exclude,literal)")]
    lines = [ln.strip() for ln in str(err or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    if any(ln.lower().startswith(("fatal:", "error:")) for ln in lines):
        return False
    # a warning (line endings, …) never fails an add; hints are advice
    rest = [ln for ln in lines if not ln.lower().startswith(("warning:", "hint:"))]
    named = [ln.rstrip("/") for ln in rest[1:]]  # rest[0]: "The following paths are ignored…"
    return bool(skip) and bool(named) and all(any(s == p or s.startswith(p + "/") for s in skip) for p in named)


def add_all_args(worktree: Any) -> "list[str]":
    """The ``git add`` arguments of :func:`add_all_plan`. BLOCKING."""
    return add_all_plan(worktree)[0]


#: Said when a sealed folder's link to its history is not git's own.
LINK_CHANGED = (
    "the link from its copy of the folder to the folder's history (its .git file) is missing or was "
    "changed, so Iron Jarvis ran no git in it"
)


def git_link_problem(worktree: Any) -> str:
    """Empty when ``<worktree>/.git`` is git's OWN link of a linked copy: a
    FILE saying ``gitdir: <path>``, where ``<path>`` lies outside the copy,
    sits in a ``worktrees`` folder, and its ``gitdir`` file names this very
    copy's ``.git`` back. Else :data:`LINK_CHANGED`. Reads two small files;
    never raises. Nothing the room can write passes: it can write only inside
    the copy, and a link pointing inside it, or at another copy's history,
    fails one of the three checks."""
    try:
        wt = Path(str(worktree))
        link = wt / ".git"
        if link.is_symlink() or not link.is_file():
            return LINK_CHANGED
        text = link.read_text(encoding="utf-8", errors="replace").strip()
        if not text.startswith("gitdir:") or "\n" in text:
            return LINK_CHANGED
        target = Path(text[len("gitdir:"):].strip())
        if not target.is_absolute():
            target = wt / target
        real_target = _norm(target)
        real_wt = _norm(wt)
        if real_target == real_wt or real_target.startswith(real_wt.rstrip(os.sep) + os.sep):
            return LINK_CHANGED
        if os.path.basename(os.path.dirname(real_target)) != "worktrees":
            return LINK_CHANGED
        back = Path(real_target) / "gitdir"
        if not back.is_file():
            return LINK_CHANGED
        named = back.read_text(encoding="utf-8", errors="replace").strip()
        if not named or _norm(named) != _norm(link):
            return LINK_CHANGED
    except (OSError, ValueError):
        return LINK_CHANGED
    return ""


def guard_host_git(worktree: Any) -> None:
    """Raise :class:`RoomRefused` (in words) unless ``worktree``'s ``.git`` is
    git's own link (:func:`git_link_problem`). Called before Iron Jarvis's own
    git runs in a sealed session's folder."""
    problem = git_link_problem(worktree)
    if problem:
        raise RoomRefused(problem)


def _to_trash(home: Any, path: Path, prefix: str = "room-") -> str:
    """MOVE ``path`` (a room's history copy) to ``<home>/trash/<stamp>/`` -
    never deleted, the way a removed copy of the folder goes. Returns where it
    went ("" when there was nothing, or it could not be moved: then it stays
    where it was)."""
    from datetime import datetime, timezone

    if not path.exists():
        return ""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    trash = Path(str(home)) / "trash" / stamp
    target = trash / f"{prefix}{path.name}"
    n = 2
    while target.exists():
        target = trash / f"{prefix}{path.name}-{n}"
        n += 1
    try:
        trash.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
    except OSError:
        log.warning("a sealed room's history copy could not be moved to the trash: %s", path, exc_info=True)
        return ""
    return str(target)


_NO_HOOKS: dict[str, str] = {}
_NO_HOOKS_LOCK = threading.Lock()


def no_hooks_dir() -> str:
    """An EMPTY folder of this process's own that git is pointed at for hooks
    (``core.hooksPath``) in a sealed session's folder: a hook file the room
    wrote (``.husky/pre-commit``) never runs on the PC. A folder that is no
    longer empty is never used again (a fresh one is made); nothing in it is
    ever deleted."""
    import tempfile

    with _NO_HOOKS_LOCK:
        path = _NO_HOOKS.get("path", "")
        try:
            if path and Path(path).is_dir() and not any(Path(path).iterdir()):
                return path
        except OSError:
            pass
        path = tempfile.mkdtemp(prefix="ironjarvis-no-hooks-")
        _NO_HOOKS["path"] = path
        return path


class Room:
    """One sealed session's room (Docker's or Podman's; 29-c: bubblewrap's is
    ``room_bwrap.BwrapRoom``)."""

    #: 29-c: the kind of room (``Status.kind``), and whether it has a page door.
    kind = "container"
    has_door = True

    def __init__(self, thread_id: str, *, home: Any, worktree: str, branch: str, image: str,
                 deps: "list[tuple[str, str]]", ports: "list[int] | tuple[int, ...]" = ()) -> None:
        self.thread_id = str(thread_id)
        self.home = Path(str(home))
        self.worktree = str(worktree)
        self.branch = str(branch)
        self.image = check_image(image)
        self.deps = [(str(v), check_dep_paths([p])[0]) for v, p in deps]
        #: 29-b: the ports in the room its page door leads to (the room's
        #: network stays none either way), and the door once opened.
        self.ports = check_ports(ports)
        self._door: Any = None
        self.name = room_name(self.home, self.thread_id)
        self.started = False
        self._cloned = False
        self._lock = threading.Lock()

    @property
    def git_copy(self) -> Path:
        return rooms_dir(self.home) / self.name / "git"

    def _clone(self) -> None:
        """The room's history copy, made ONCE per room: a copy already made
        (the room restarted mid-session) is kept as it is, with every commit
        made in the room; a leftover from before is moved to the trash."""
        target = self.git_copy
        if self._cloned and target.is_dir():
            return
        _to_trash(self.home, target.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        args = ["clone", "--bare", "--no-local", "--quiet"]
        if self.branch:
            args += ["--single-branch", "--branch", self.branch]
        got = _run_git([*args, "--", self.worktree, str(target)], target.parent)
        if not got.ok:
            raise RoomRefused(f"the copy of the folder's history could not be made ({_first_line(got.err)})")
        _run_git(["--git-dir", str(target), "config", "core.bare", "false"], target.parent, 30.0)
        # The index of the room's history copy, from the session's files (a
        # read of them; hooks off, so nothing of the folder runs).
        _run_git(["--git-dir", str(target), "--work-tree", self.worktree, "reset", "-q"], target.parent, 120.0)
        self._cloned = True

    def start(self) -> None:
        """Start the room (once). Raises :class:`RoomRefused` in words."""
        with self._lock:
            if self.started:
                return
            eng = _engine()
            check_workspace(self.worktree)
            if not Path(self.worktree).is_dir():
                raise RoomRefused("its copy of the folder is gone")
            if not image_present(self.image):
                raise RoomRefused(f"its image {self.image} is not on this PC")
            guard_host_git(self.worktree)
            # Before the room writes a line: every git of Iron Jarvis's in
            # this copy from now on is a guarded one (``branches._g``).
            mark_sealed(self.worktree)
            self._clone()
            for _vol, dep in self.deps:
                _make_dep_mount(self.worktree, dep)
            _call([*eng.cmd, "rm", "-f", self.name], REMOVE_TIMEOUT_S)
            argv = room_argv(eng.cmd, name=self.name, image=self.image, workspace=self.worktree,
                             git_dir=str(self.git_copy), git_link=str(Path(self.worktree) / ".git"),
                             deps=self.deps, label=home_tag(self.home))
            r = _call(argv, START_TIMEOUT_S)
            if r.timed_out or r.returncode != 0:
                _call([*eng.cmd, "rm", "-f", self.name], REMOVE_TIMEOUT_S)
                why = "it did not start in time" if r.timed_out else _first_line(r.stderr or r.stdout)
                raise RoomRefused(f"{eng.label} could not start it: {why}")
            self.started = True

    def door(self) -> "dict[int, int]":
        """29-b: ``{port in the room: port on this PC}`` — the room's PAGE
        DOOR (``sandbox/room_door.Door``), opened with the room's first ask
        and closed when the room is removed; {} when its recipe names no port
        or it is not running. BLOCKING (it opens sockets); never raises."""
        if not self.ports or not self.started:
            return {}
        try:
            with self._lock:
                if self._door is None:
                    from .room_door import Door

                    self._door = Door(self)
                return self._door.ports()
        except Exception:  # noqa: BLE001 — no door is said as no door
            log.warning("sealed room %s: its page door could not open", self.name, exc_info=True)
            return {}

    def listening(self) -> "set[int]":
        """29-b: the TCP ports a program in the room listens on, read from
        the room's own ``/proc/net/tcp`` (never from what a program printed).
        BLOCKING; never raises (empty when it cannot be read)."""
        if not self.started:
            return set()
        try:
            eng = _engine()
            r = _call([*eng.cmd, "exec", self.name, "cat", "/proc/net/tcp", "/proc/net/tcp6"], 30.0)
        except (RoomRefused, OSError):
            return set()
        return parse_listening(procs.text(r.stdout))

    def program_argv(self, command: str, *, cwd: Any, token: str) -> list[str]:
        """29-b: the line that runs a BACKGROUND program in the room: the
        engine's ``exec`` kept open (``-i``: its input stays the program's)
        under the same :data:`WRAPPER` as every command, so a Stop finds its
        tree by ``token`` (:meth:`kill_command`)."""
        eng = _engine()
        return [*eng.cmd, "exec", "-i", "-w", self.in_room(cwd), self.name, "sh", "-c", WRAPPER, "ij",
                str(token), str(command)]

    def in_room(self, host_cwd: Any) -> str:
        """``host_cwd`` (inside the session's copy) as the room sees it."""
        try:
            rel = os.path.relpath(os.path.realpath(str(host_cwd)), os.path.realpath(self.worktree))
        except ValueError:
            rel = "."
        if rel in ("", ".") or rel.startswith(".."):
            return WORKSPACE
        return WORKSPACE + "/" + rel.replace("\\", "/")

    def run(self, command: str, *, cwd: Any, timeout: "float | None", on_spawn: Any = None,
            cancelled: Any = None) -> SandboxResult:
        """Run one command in the room. BLOCKING. A time-out or a Stop kills
        the command's whole tree INSIDE the room, then the client."""
        self.start()
        if not self._alive():
            # The room went away (the engine restarted, someone removed it):
            # started again once, in the same words if it cannot be.
            with self._lock:
                self.started = False
            self.start()
        eng = _engine()
        token = secrets.token_hex(8)
        argv = [*eng.cmd, "exec", "-w", self.in_room(cwd), self.name, "sh", "-c", WRAPPER, "ij", token,
                str(command)]
        began = time.monotonic()
        extra: dict[str, Any] = {}
        if on_spawn is not None:
            extra["on_spawn"] = on_spawn
        if cancelled is not None:
            extra["cancelled"] = cancelled
        try:
            r = _call(argv, timeout if timeout is not None else 600.0, **extra)
        except BaseException:
            self.kill_command(token)
            raise
        stopped = bool(r.timed_out or r.cancelled or (cancelled is not None and cancelled()))
        if stopped:
            self.kill_command(token)
        return SandboxResult(
            stdout=procs.text(r.stdout), stderr=procs.text(r.stderr),
            returncode=r.returncode if r.returncode is not None else -1,
            timed_out=bool(r.timed_out), duration_s=time.monotonic() - began,
        )

    def _alive(self) -> bool:
        """Is the room still running? One bounded ``inspect``; an engine that
        cannot answer reads as "not running" (the start then says why)."""
        try:
            eng = _engine()
            r = _call([*eng.cmd, "inspect", "--format", "{{.State.Running}}", self.name], 30.0)
        except (RoomRefused, OSError):
            return False
        return r.returncode == 0 and procs.text(r.stdout).strip().lower() == "true"

    def program_env(self) -> dict[str, str]:
        """29-c: the environment a background program's line starts with."""
        return engine_env()

    def kill_command(self, token: str) -> None:
        try:
            eng = _engine()
            _call([*eng.cmd, "exec", self.name, "sh", "-c", KILL_SCRIPT, "ij", str(token)], KILL_TIMEOUT_S)
        except Exception:  # noqa: BLE001 — the room's removal still ends it
            log.warning("a command in sealed room %s could not be stopped", self.name, exc_info=True)

    def remove(self) -> None:
        """Remove the room; its history copy MOVES to the trash (never
        deleted, like a removed copy of the folder)."""
        with self._lock:
            if self._door is not None:
                self._door.close()
                self._door = None
            remove_container(self.name)
            _to_trash(self.home, self.git_copy.parent)
            self.started = False
            self._cloned = False


# --------------------------------------------------------------------------- #
# which session is sealed, and its room
# --------------------------------------------------------------------------- #

#: The key of a sealed session's spec on its setup (``routes/chat._clean_setup``).
SETUP_KEY = "sealed_room"
#: 29-b: the session's OWN "Sealed room" switch (Chat › Code's menu and start
#: box): True = the user chose it. Its room's spec (SETUP_KEY) is written once
#: the room is set up; until then every command REFUSES (:data:`PENDING`).
SWITCH_KEY = "sealed"
#: 29-b: what holds a session sealed so its switch cannot be turned off
#: ("night": the night shift sealed its task, whose record reads every row).
HOLDS_KEY = "sealed_holds"
HOLDS = ("night",)
#: 29-b: a spec that is not a room yet (the switch is on, the room is still
#: getting ready or could not be set up): its value is the reason in words,
#: and every command of the session refuses with it (:func:`run_sealed`).
PENDING = "pending"
#: Why, when a session's switch is on but its room was never finished (Iron
#: Jarvis restarted while it was being set up).
NOT_FINISHED = (
    "its setup did not finish (press Try again in the session's menu, or turn the sealed room off)"
)

_LOCK = threading.Lock()
#: thread id -> its spec ({image, deps}) or None (known NOT sealed).
_SEALED: dict[str, "dict[str, Any] | None"] = {}
_ROOMS: dict[str, Room] = {}
#: How many sessions' answers are remembered before the "not sealed" ones go.
_MAX_REMEMBERED = 4096


def clean_spec(raw: Any) -> "dict[str, Any] | None":
    """A stored spec, checked: ``{image, deps: [[volume, path], ...], at}``;
    29-c: or ``{kind: "bwrap", image: "", deps: [], at}`` (no image, no
    package volume, no page door: bubblewrap's room)."""
    if not isinstance(raw, dict):
        return None
    if imageless(raw.get("kind")):
        # 29-c bubblewrap's room; 29-d Iron Jarvis's own small Linux.
        return {"kind": str(raw.get("kind")), "image": "", "deps": [], "at": str(raw.get("at") or "")[:40]}
    try:
        image = check_image(raw.get("image"))
        deps: list[list[str]] = []
        for pair in list(raw.get("deps") or [])[:MAX_DEPS]:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            vol = str(pair[0] or "")
            if not vol.startswith(ROOM_PREFIX) or _SAFE.search(vol):
                continue
            deps.append([vol, check_dep_paths([pair[1]])[0]])
        ports = check_ports(raw.get("ports") or [])
    except RoomRefused:
        return None
    out: dict[str, Any] = {"image": image, "deps": deps, "at": str(raw.get("at") or "")[:40]}
    if ports:
        out["ports"] = ports  # 29-b: a session's page door (a night task's spec has none)
    return out


def clean_holds(raw: Any) -> list[str]:
    """What holds a session sealed (29-b): known names only, sorted."""
    if not isinstance(raw, list):
        return []
    return sorted({str(x) for x in raw if isinstance(x, str) and x in HOLDS})


def spec_of_setup(setup: Any) -> "dict[str, Any] | None":
    """A session's sealed answer from its stored setup: its room's spec; a
    :data:`PENDING` spec when its switch is on and its room was never set up
    (every command refuses); None when it is not sealed. PURE."""
    if not isinstance(setup, dict):
        return None
    spec = clean_spec(setup.get(SETUP_KEY))
    if spec is not None:
        return spec
    if setup.get(SWITCH_KEY) is True:
        return {PENDING: NOT_FINISHED}
    return None


#: 29-b: sessions whose room is being set up NOW: a command waits on the
#: event (bounded) instead of refusing at once; set when the setup ends.
_GETTING_READY: dict[str, threading.Event] = {}
#: The longest a command waits for its room to be set up (the setup step's
#: own 15 minutes, a download before it).
READY_WAIT_S = 20 * 60.0


def seal_pending(thread_id: str, why: str, *, getting_ready: bool = False) -> None:
    """29-b: the session's switch is on and its room is not ready: every
    command refuses with ``why`` until :func:`seal` (or :func:`unseal`).
    ``getting_ready``: its setup step runs now, so a command WAITS for it
    (:data:`READY_WAIT_S`, its Stop still heard) before it refuses."""
    thread = str(thread_id)
    with _LOCK:
        _SEALED[thread] = {PENDING: str(why or NOT_FINISHED)}
        if getting_ready:
            _GETTING_READY.setdefault(thread, threading.Event())
        else:
            ev = _GETTING_READY.pop(thread, None)
            if ev is not None:
                ev.set()


def _ready_after_wait(thread: str, cancelled: Any = None,
                      wait_s: "float | None" = None) -> "dict[str, Any] | None":
    """Wait while the session's room is being set up; then its spec as the
    memory holds it now (None: turned off meanwhile)."""
    with _LOCK:
        ev = _GETTING_READY.get(thread)
    if ev is not None:
        deadline = time.monotonic() + (READY_WAIT_S if wait_s is None else wait_s)
        while not ev.wait(1.0):
            if (cancelled is not None and cancelled()) or time.monotonic() >= deadline:
                break
    with _LOCK:
        return _SEALED.get(thread)


def unseal(thread_id: str) -> None:
    """29-b: the user turned the session's switch OFF (after the ask): known
    NOT sealed from now on. Its room is removed by :func:`end_room`."""
    with _LOCK:
        _SEALED[str(thread_id)] = None
        ev = _GETTING_READY.pop(str(thread_id), None)
    if ev is not None:
        ev.set()


def seal(thread_id: str, spec: dict[str, Any]) -> None:
    """Mark a session sealed in memory (its setup holds the same spec)."""
    clean = clean_spec(spec)
    if clean is None:
        raise RoomRefused("The sealed room's settings for this session are not ones it can use.")
    with _LOCK:
        _SEALED[str(thread_id)] = clean
        ev = _GETTING_READY.pop(str(thread_id), None)
    if ev is not None:
        ev.set()


#: 29-b (review 2): the shell commands of a coding session running ON THE PC
#: right now: thread id -> {token: stop}. Written and read under ``_LOCK``,
#: the lock ``seal_pending`` writes the switch's memory under, so a command
#: either starts before the switch's memory is written (and the switch's sweep
#: stops it, :func:`stop_pc_commands`) or sees the room on and never starts.
_PC_RUNNING: dict[str, dict[int, Callable[[], None]]] = {}
_PC_TOKENS = iter(range(1, 1 << 62))


def pc_command_begin(session_id: Any, stop: Callable[[], None]) -> "int | None":
    """Note a command of ``session_id`` that is about to run on the PC, with
    the call that stops it. None when the session's room is on (or getting
    ready) by now: the command must not start on the PC. Memory only."""
    thread = _thread_of(session_id)
    if not thread:
        return 0
    with _LOCK:
        if _SEALED.get(thread) is not None:
            return None
        token = next(_PC_TOKENS)
        _PC_RUNNING.setdefault(thread, {})[token] = stop
        return token


def pc_command_end(session_id: Any, token: "int | None") -> None:
    """The command noted by :func:`pc_command_begin` has ended."""
    if not token:
        return
    thread = _thread_of(session_id)
    with _LOCK:
        running = _PC_RUNNING.get(thread)
        if running is not None:
            running.pop(token, None)
            if not running:
                _PC_RUNNING.pop(thread, None)


def stop_pc_commands(thread_id: str) -> int:
    """Stop every command of the session still running on the PC (its tree is
    killed). Returns how many it stopped. BLOCKING; never raises."""
    with _LOCK:
        stops = list((_PC_RUNNING.pop(str(thread_id or ""), None) or {}).values())
    for stop in stops:
        try:
            stop()
        except Exception:  # noqa: BLE001 — one command never keeps the rest running
            log.warning("a command of session %s could not be stopped", thread_id, exc_info=True)
    return len(stops)


def _thread_of(session_id: Any) -> str:
    from ..harness.command_env import build_session_of

    return build_session_of(session_id)


#: Why a command refuses when whether its session runs in a sealed room cannot be read (C17-A1).
UNREAD = "whether this session runs in a sealed room could not be read"


def _make_dep_mount(worktree: str, dep: str) -> None:
    """Create the empty dependency mount folder ``dep`` inside ``worktree`` one
    component at a time and NEVER through a symlink or Windows NTFS junction
    (C17-A7, parity with ``room_bwrap._make_place``). Raises :class:`RoomRefused`
    if ``worktree`` is a link/junction, or if any segment is absolute, contains
    a drive/colon, traverses, or is a link, junction, or non-directory file."""
    raw_dep = str(dep or "")
    if raw_dep.startswith(("/", "\\")):
        raise RoomRefused(f"its copy of the folder has an unsafe dependency path ({dep})")
    parts = [p for p in raw_dep.replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        raise RoomRefused(f"its copy of the folder has an unsafe dependency path ({dep})")
    refused = RoomRefused(
        f"its copy of the folder has a link or a file where a dependency folder goes ({'/'.join(parts)})"
    )
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if nofollow and directory and os.open in os.supports_dir_fd and os.mkdir in os.supports_dir_fd:
        flags = os.O_RDONLY | directory | nofollow
        try:
            fd = os.open(str(worktree), flags)
        except OSError:
            raise RoomRefused("its copy of the folder could not be opened") from None
        try:
            for part in parts:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
                except OSError:
                    return
                try:
                    nxt = os.open(part, flags, dir_fd=fd)
                except OSError:
                    raise refused from None
                os.close(fd)
                fd = nxt
        finally:
            os.close(fd)
        return
    from ..core import pathcase
    from ..core.safe_paths import is_link_or_junction
    from ..harness.main_env import _real_dir

    wt_path = Path(str(worktree))
    if (
        not os.path.lexists(wt_path)
        or is_link_or_junction(wt_path, allow_cloud_placeholders=True)
        or not _real_dir(wt_path)
    ):
        raise RoomRefused("its copy of the folder could not be opened")
    wt_abs = Path(os.path.abspath(str(wt_path)))
    wt_resolved = wt_path.resolve()
    cur = wt_path
    for part in parts:
        cur = cur / part
        if not pathcase.within(Path(os.path.abspath(str(cur))), wt_abs):
            raise refused
        if os.path.lexists(cur):
            if is_link_or_junction(cur, allow_cloud_placeholders=True) or not _real_dir(cur):
                raise refused
        else:
            try:
                os.mkdir(cur)  # one part at a time, never parents=True
            except FileExistsError:
                pass
            except OSError:
                return
            if is_link_or_junction(cur, allow_cloud_placeholders=True) or not _real_dir(cur):
                raise refused
        try:
            cur_resolved = cur.resolve()
        except OSError:
            raise refused from None
        if not pathcase.within(cur_resolved, wt_resolved):
            raise refused


def sealed_spec(
    session_id: Any, engine: Any = None, *, fail_closed: bool = False
) -> "dict[str, Any] | None":
    """The spec of the sealed session a call of ``session_id`` belongs to, or
    None. From memory; after a restart from the session's stored setup (one
    read, then remembered). BLOCKING when it reads; raises :class:`RoomRefused`
    when ``fail_closed=True`` and the session's stored setup cannot be read
    (C17-A1)."""
    thread = _thread_of(session_id)
    if not thread:
        return None
    with _LOCK:
        if thread in _SEALED:
            return _SEALED[thread]
    if engine is None:
        return None
    try:
        from ..harness import sessions as S

        row = S.get_row(engine, thread)
        spec = spec_of_setup(S._setup(row)) if row is not None else None
    except Exception:  # noqa: BLE001 — unread is not remembered
        log.warning("whether session %s is sealed could not be read", thread, exc_info=True)
        if fail_closed:
            raise RoomRefused(UNREAD) from None
        return None
    with _LOCK:
        if len(_SEALED) >= _MAX_REMEMBERED:
            # Bounded: the answers "not sealed" are dropped (read again when
            # asked); a sealed session's answer is always kept.
            for key in [k for k, v in _SEALED.items() if v is None]:
                _SEALED.pop(key, None)
        _SEALED.setdefault(thread, spec)
        return _SEALED[thread]


_REAL_SEALED_SPEC = sealed_spec


def sealed_spec_or_refuse(session_id: Any, engine: Any = None) -> "dict[str, Any] | None":
    """Read whether ``session_id`` runs in a sealed room, failing closed with
    :class:`RoomRefused` on DB read errors while remaining compatible with
    2-arg stubs monkeypatched onto :func:`sealed_spec` (C17-A1)."""
    if sealed_spec is _REAL_SEALED_SPEC:
        return sealed_spec(session_id, engine, fail_closed=True)
    return sealed_spec(session_id, engine)


def room_for(thread_id: str, spec: dict[str, Any], *, home: Any, engine: Any = None) -> Room:
    """The session's room (made once; started by its first command)."""
    thread = str(thread_id)
    with _LOCK:
        room = _ROOMS.get(thread)
        if room is not None:
            return room
    from ..harness import branches as B
    from ..harness import sessions as S

    worktree, branch = "", ""
    facts: Any = None
    if engine is not None:
        row = S.get_row(engine, thread)
        facts = B.facts_of(S._setup(row)) if row is not None else None
        if facts:
            worktree, branch = facts.get("worktree", ""), facts.get("branch", "")
    if not worktree:
        raise RoomRefused("its copy of the folder could not be found")
    if spec.get("kind") == KIND_WSL:
        # 29-d: a room in Iron Jarvis's own small Linux (Windows): it borrows
        # nothing of the PC's (its programs are the small Linux's own).
        from .room_wsl import WslRoom

        room: Room = WslRoom(thread, home=home, worktree=worktree, branch=branch)
    elif spec.get("kind") == KIND_BWRAP:
        # 29-c: bubblewrap's room, which borrows the MAIN folder's .venv and
        # node_modules read-only (``room_bwrap.borrowed``).
        from .room_bwrap import BwrapRoom

        checkout, repo = str(facts.get("checkout") or ""), str(facts.get("repo") or "")
        folder = worktree
        try:
            rel = os.path.relpath(checkout, repo) if checkout and repo else "."
            if not rel.startswith("..") and rel not in ("", "."):
                folder = os.path.join(worktree, rel)
        except ValueError:
            pass
        room = BwrapRoom(thread, home=home, worktree=worktree, branch=branch, checkout=checkout,
                               repo=repo, folder=folder)
    else:
        room = Room(thread, home=home, worktree=worktree, branch=branch, image=spec["image"],
                    deps=[(v, p) for v, p in spec.get("deps") or []], ports=spec.get("ports") or [])
    with _LOCK:
        return _ROOMS.setdefault(thread, room)


def run_sealed(session_id: Any, spec: dict[str, Any], command: str, *, cwd: Any, timeout: "float | None",
               home: Any, engine: Any, on_spawn: Any = None, cancelled: Any = None) -> SandboxResult:
    """Run one command of a sealed session in its room. BLOCKING. Raises
    :class:`RoomRefused` (in words) when the room cannot start — the caller
    refuses; nothing runs on the PC."""
    thread = _thread_of(session_id)
    if not thread:
        raise RoomRefused("the session it belongs to could not be found")
    if spec.get(PENDING):
        # 29-b: its room is being set up now: wait for it (bounded, Stop
        # heard); turned off meanwhile, or not ready after the wait: refused.
        now = _ready_after_wait(thread, cancelled)
        if now is None:
            raise RoomRefused("the sealed room was turned off while this command waited for it")
        if now.get(PENDING):
            raise RoomRefused(str(now[PENDING]))
        spec = now
    room = room_for(thread, spec, home=home, engine=engine)
    try:
        return room.run(command, cwd=cwd, timeout=timeout, on_spawn=on_spawn, cancelled=cancelled)
    except OSError as exc:  # the engine's program itself could not be started
        raise RoomRefused(f"its engine could not be started ({type(exc).__name__})") from None


def end_room(thread_id: str) -> bool:
    """Remove the session's room (its programs ended). BLOCKING; never raises."""
    with _LOCK:
        room = _ROOMS.pop(str(thread_id), None)
    if room is None:
        return False
    try:
        room.remove()
    except Exception:  # noqa: BLE001
        log.warning("sealed room %s could not be removed", room.name, exc_info=True)
    return True


def _end_hook(session_id: "str | None") -> list[int]:
    from ..harness.helpers import build_thread_of

    if session_id is None:
        with _LOCK:
            threads = list(_ROOMS)
        for t in threads:
            end_room(t)
        return []
    thread = build_thread_of(session_id)
    if thread:
        end_room(thread)
    return []


procs.add_end_hook(_end_hook)


def sweep(home: Any) -> int:
    """At start-up: remove the rooms THIS home left behind (a crash, a power
    cut) — named ``ij-room-<this home's tag>-…`` only — and move their
    history copies to the trash. Skipped (no engine call at all) when this home never made a room.
    BLOCKING; never raises. Returns how many rooms were removed."""
    base = rooms_dir(home)
    if not base.exists():
        return 0
    gone = 0
    try:
        st = container_status()  # 29-c: bubblewrap's rooms leave nothing running
        if st.ready and st.engine is not None:
            prefix = f"{ROOM_PREFIX}{home_tag(home)}-"
            r = _call([*st.engine.cmd, "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"], 30.0)
            if r.returncode == 0:
                for name in procs.text(r.stdout).split():
                    name = name.strip()
                    if name.startswith(prefix) and "-dep-" not in name and remove_container(name):
                        gone += 1
        for child in list(base.iterdir()):
            with _LOCK:
                live = any(room.name == child.name for room in _ROOMS.values())
            if not live:
                _to_trash(home, child)
    except Exception:  # noqa: BLE001 — a tidy-up never stops the daemon
        log.warning("the sealed rooms' start-up tidy did not finish", exc_info=True)
    return gone


#: The image ``room-check`` uses (small; never downloaded without ``--pull``).
CHECK_IMAGE = "alpine:3.20"


def self_check(*, image: str = CHECK_IMAGE, allow_pull: bool = False, bubblewrap: bool = False,
               wsl: bool = False) -> dict[str, Any]:
    """``ironjarvis room-check``: the release check for the frozen build on a
    PC with Docker or Podman. Starts ONE room (``ij-room-<tag>-check-…``) on
    a throwaway folder and proves five things from inside it: the home
    folder is not there, a file beside the folder is not there, there is no
    network, a Stop kills a running command, and nothing is left behind.
    Removes everything it made (the room, its folders, and the image when it
    downloaded it). 29-c: the same five for bubblewrap's room when it is the
    room this PC has, or when ``bubblewrap`` asks for it
    (``room_bwrap.self_check``). BLOCKING; never raises."""
    import tempfile

    first = status(refresh=True)
    if wsl or first.kind == KIND_WSL:
        # 29-d: the three measurements in Iron Jarvis's own small Linux.
        from .room_wsl import self_check as wsl_check

        return wsl_check()
    if bubblewrap or first.kind == KIND_BWRAP:
        from .room_bwrap import self_check as bwrap_check

        return bwrap_check()
    out: dict[str, Any] = {"ok": False, "image": image, "proofs": {}}
    st = container_status()
    out["engine"] = st.engine.label if st.engine else ""
    if not st.ready:
        out["error"] = st.reason
        return out
    pulled = False
    base = Path(tempfile.mkdtemp(prefix="ij-room-check-"))
    room: "Room | None" = None
    try:
        if not image_present(image):
            if not allow_pull:
                out["error"] = (f"{image} is not on this PC; run again with --pull to download it from "
                                f"{image_source(image)} (it is removed again afterwards).")
                return out
            pull(image)
            pulled = True
        # A throwaway repository and a linked copy of it (a night task's own
        # copy is one: its .git is git's link file, bound read-only in the
        # room). Only the copy goes in the room.
        repo = base / "repo"
        repo.mkdir()
        folder = base / "folder"
        token = secrets.token_hex(8)
        (repo / "inside.txt").write_text(f"inside-{token}\n", encoding="utf-8")
        (base / "outside.txt").write_text(f"outside-{token}\n", encoding="utf-8")
        got = _run_git(["init", "-q", "-b", "main", str(repo)], base, 60.0)
        _run_git(["-C", str(repo), "add", "-A"], base, 60.0)
        _run_git(["-C", str(repo), "-c", "user.email=room@check", "-c", "user.name=room check", "commit", "-q",
                  "-m", "room check"], base, 60.0)
        made = _run_git(["-C", str(repo), "worktree", "add", "-q", "-b", "check", str(folder)], base, 60.0)
        if not got.ok or not made.ok:
            out["error"] = "git could not make the throwaway folder"
            return out
        room = Room(f"check-{token}", home=base / "home", worktree=str(folder), branch="check", image=image, deps=[])
        room.start()
        proofs: dict[str, Any] = {}

        def sh(cmd: str, timeout: float = 60.0, **kw: Any) -> SandboxResult:
            assert room is not None
            return room.run(cmd, cwd=folder, timeout=timeout, **kw)

        seen = sh(f'for d in /*; do case "$d" in /proc|/sys|/dev) ;; *) grep -rl -e inside-{token} '
                  f'-e outside-{token} "$d" 2>/dev/null;; esac; done; true', 120.0)
        found = seen.stdout
        proofs["inside_file_visible"] = f"{WORKSPACE}/inside.txt" in found
        proofs["outside_file_not_visible"] = "outside-" not in found and "outside.txt" not in found
        home_words = sh('ls -A "$HOME" | wc -l; cat /proc/self/mountinfo').stdout
        user_home = str(Path.home()).replace("\\", "/").rstrip("/").lower()
        tail = "/" + "/".join(user_home.split("/")[-2:]) if user_home.count("/") >= 1 else user_home
        mounts = [ln.split()[3].lower() for ln in home_words.splitlines()[1:] if len(ln.split()) > 4]
        proofs["home_not_visible"] = ([ln.strip() for ln in home_words.splitlines()[:1]] == ["0"]
                                      and not any(m.rstrip("/").endswith(tail) for m in mounts))
        net = sh("ls /sys/class/net").stdout.split()
        proofs["no_network"] = net == ["lo"]
        flag = {"stop": False}
        timer = threading.Timer(2.0, lambda: flag.update(stop=True))
        timer.start()
        try:
            sh(f"sleep 120 # ij-stop-{token}", 30.0, cancelled=lambda: flag["stop"],
               on_spawn=lambda p: (threading.Timer(2.0, lambda: procs.kill_tree(p)).start(), False)[1])
        finally:
            timer.cancel()
        left = sh("for f in /proc/[0-9]*/cmdline; do tr '\\000' ' ' < \"$f\"; echo; done 2>/dev/null").stdout
        proofs["stop_kills"] = f"ij-stop-{token}" not in left
        room.remove()
        name = room.name
        room = None
        eng = _engine()
        r = _call([*eng.cmd, "ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}"], 30.0)
        proofs["nothing_left"] = (r.returncode == 0 and not procs.text(r.stdout).strip()
                                  and not (base / "home" / "rooms" / name).exists())
        out["proofs"] = proofs
        out["ok"] = all(proofs.values())
        return out
    except RoomRefused as exc:
        out["error"] = str(exc)
        return out
    except Exception as exc:  # noqa: BLE001 — a check says what broke, never raises
        out["error"] = f"{type(exc).__name__}: {_first_line(str(exc))}"
        return out
    finally:
        if room is not None:
            room.remove()
        if pulled:
            try:
                _call([*_engine().cmd, "image", "rm", image], 60.0)
                out["image_removed"] = True
            except Exception:  # noqa: BLE001
                out["image_removed"] = False
        _rmtree(base)


def reset_for_tests() -> None:
    with _LOCK:
        _SEALED.clear()
        _ROOMS.clear()
        _GETTING_READY.clear()
        _PC_RUNNING.clear()
    with _FENCED_LOCK:
        _FENCED_COPIES["home"] = None
        _FENCED_COPIES["paths"] = set()
    forget_status()
    from . import room_wsl

    room_wsl.reset_for_tests()


__all__ = [
    "ENGINES", "Engine", "KILL_SCRIPT", "NO_ENGINE", "REFUSED", "ROOM_PREFIX", "Room", "RoomRefused",
    "ADD_QUIET", "SEALED_MARK", "SETUP_KEY", "Status", "WRAPPER", "add_all_args", "add_all_plan", "check_dep_paths",
    "check_image", "only_ignored_exclusions", "pc_command_begin", "pc_command_end", "stop_pc_commands",
    "check_workspace", "source_of", "sign_in_misfit", "clean_spec", "check_ports", "clean_holds",
    "parse_listening", "seal_pending", "spec_of_setup", "unseal", "HOLDS_KEY", "PENDING",
    "SWITCH_KEY",
    "end_room", "git_link_problem", "guard_host_git", "home_tag", "host_git_args", "image_present",
    "image_source", "mark_sealed", "nested_git", "prepare_argv", "prepare_name", "pull", "sealed_copy",
    "remove_container", "remove_volumes", "room_argv", "room_for", "room_name", "run_sealed", "seal",
    "sealed_spec", "status", "sweep", "volume_name", "KIND_BWRAP", "bwrap_status", "container_status",
    "note_app_home", "KIND_WSL", "IMAGELESS", "imageless", "imageless_engine", "misfit_for", "note_for",
    "wsl_status", "FENCED_MARK", "fenced_copy", "guarded_copy", "mark_fenced",
]
