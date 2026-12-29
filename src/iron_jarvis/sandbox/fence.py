"""THE FENCE: WINDOWS-ONLY PROJECTS, A FENCE NAMED AS A FENCE (next leaps
29-f, master plan R5.23, idea 29).

A night task the sealed room cannot hold (a Windows PC with no room; a folder
the user said no to, the way a Windows-only project answers the room's card;
a folder the room cannot take) used to run "as you". On Windows it now runs
FENCED when the fence works on this PC and the folder's own check passes
under it:

    Fenced: its commands cannot change other folders, except the few left
    open to fenced programs. They can still read them and use the network,
    and other programs they reach through it can still act for them.

It is never called sealed (``VOCABULARY.md``: "sealed room, Sealed,
Fenced"), and its record never holds the word.

WHAT IT IS (``core/procs`` ``low_integrity``): every command of a fenced
session starts SUSPENDED, its token is lowered to Windows' Low integrity
level and read back, it goes into a Job that lets no member leave, and only
then does it run. A Low process cannot write to anything labelled higher, and
every folder with no label of its own is Medium; what it starts is Low too.
The session's copy of the folder is labelled Low (:func:`label_low`, with
inheritance, so files the task makes there are Low too) and so is a temporary
folder of its own (TEMP, TMP and the package caches point there,
:func:`fenced_env`). Nothing starts outside the fence: a step that does not
hold refuses the command in words (``procs.FenceRefused``).

WHAT IT IS NOT. Windows' Low level stops WRITES, not reads, and not the
network; the few folders Windows keeps open to Low programs (its
``AppData\\LocalLow``) and other fenced copies can still be written. A
program that is not fenced and listens on the network can still act for a
fenced one (a local server, Iron-Proxy when it is on); Iron Jarvis's daemon
and its code host do not (``core/fence_callers``: the daemon refuses every
request and socket a fenced program holds, whatever token it carries, and the
code host refuses a connection whose program runs below Medium or cannot be
told, before its hello). The words say exactly that, and :func:`self_check`
measures each part on this PC (steps ``no_iron_jarvis`` and ``no_code_host``;
``local_low`` is a number, never hidden).

THE MEASURED TRIAL. The fence is READY on a PC only when :func:`self_check`
passed there (a fenced program and what it starts read Low; a write in a
fenced folder works; a write to a plain folder beside it fails, from the
program and from what it starts; a Stop ends the tree; the daemon's own rule
refuses a fenced caller and lets this one through; nothing is left), and
a FOLDER is fenced only when its own check — the command the user said yes
to in Chat › Code or Build › Code (``hosted/proof.decide``, state "run"), run
exactly as kept — passes under the fence in the task's own copy, at its base,
BEFORE any model has written a line (:func:`try_folder`; kept per folder and
command, :data:`TRIALS_FILE`). A folder with no such command, or whose check
does not pass fenced, runs as before.

"FENCED" IS READ FROM THE LEDGER (``harness/night_fence.record_words``): the
record says the fenced sentence only when every command row of the task says
``fenced`` (or ran nothing). Iron Jarvis's own git in a fenced copy is the
sealed copy's guarded git (``sandbox/room.guarded_copy``): hooks off, no file
system monitor, never into a repository made inside it, and its ``.git`` link
checked first.

Every function here BLOCKS (child processes, files): callers on the event
loop use ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..core import procs

log = logging.getLogger(__name__)

#: The line Settings shows for a fenced folder, and the start of the record's.
LINE = (
    "Fenced: its commands cannot change other folders, except the few left open to fenced programs. "
    "They can still read them and use the network, and other programs they reach through it can still act for "
    "them."
)
#: The record's sentence for a task whose every command ran fenced.
RECORD = (
    "Fenced: its commands could not change other folders, except the few left open to fenced programs. "
    "They could still read them and use the network, and other programs they reached through it could still "
    "act for them."
)
#: The record's sentence for a task that was fenced and is not now.
NOT_FENCED = "Not fenced: {why}."
#: Why a fenced session's command did not run fenced (the ledger row says so).
ROWS_OUTSIDE = "some of its commands did not run fenced"
#: Why a folder is not fenced: its check failed fenced.
CHECK_FAILED = "its own check did not pass under the fence ({detail})"
#: Settings' line when the fence works on this PC.
READY_LINE = (
    "Night tasks the sealed room cannot hold are fenced on this PC once their folder's own check passes "
    "fenced."
)
#: Settings' line when it does not.
NOT_READY_LINE = "The fence does not work on this PC: {why}."
#: Why there is none off Windows.
ONLY_WINDOWS = "the fence exists only on Windows"
#: A fenced command that could not start fenced (nothing ran).
REFUSED = "Nothing was run: this task's commands run only fenced, and {why}."
#: Why, when a coding session's setup could not be read (review 2).
UNREAD = "whether this session runs fenced could not be read"
#: The model's own note (never a rule it can lift: the fence holds anyway).
MODEL_NOTE = (
    "Your commands run fenced on this Windows PC: they can change files only inside this folder's copy and "
    "the temporary folder in TEMP; writing anywhere else (another folder, your user folder, a global package "
    "cache, the main folder's .venv) is refused by Windows. Reading and the network work as usual."
)

#: ``data["confinement"]`` of a command that ran fenced, and of one refused
#: before it ran (nothing ran anywhere).
CONFINEMENT = "fenced"
CONFINEMENT_REFUSED = "fenced-refused"

#: Where a session's fence is kept in its setup.
SETUP_KEY = "fenced"
#: The per-folder trials, in the app's home (``<home>/fence/``).
FENCE_DIR = "fence"
TRIALS_FILE = "trials.json"
#: How many folders' trials are kept (the oldest go first).
MAX_TRIALS = 200
#: A trial that FAILED is tried again after this long (the command may need a
#: package the PC got since); one that passed stays until its command changes.
RETRY_FAILED_S = 7 * 24 * 3600.0
#: The longest a label (``icacls``) may take on a large copy.
LABEL_TIMEOUT_S = 600.0
#: The self check's own commands.
CHECK_TIMEOUT_S = 20.0

#: Package caches that would otherwise write under the user's own folder.
CACHE_VARS = ("npm_config_cache", "PIP_CACHE_DIR", "YARN_CACHE_FOLDER", "UV_CACHE_DIR")


class FenceRefused(RuntimeError):
    """The fence cannot be made for this command or folder; the words say why."""


def _windows() -> bool:
    return sys.platform == "win32"


def _system32(name: str) -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    path = os.path.join(root, "System32", name)
    return path if os.path.exists(path) else name


# --------------------------------------------------------------------------- #
# labels
# --------------------------------------------------------------------------- #


_FENCE_POSIX_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})


def _is_unc_or_device(raw: Any) -> bool:
    """C21-A3: True if *raw* uses a UNC/network share (including mixed-slash
    ``/\\`` / ``\\/`` forms), Windows NT/Win32 device prefix (``\\??\\``,
    ``\\\\?\\``, ``\\\\.\\``), Windows drive-less backslash-rooted path
    (``\\fence\\tmp\\s1``), drive-relative spelling, NUL byte, or ``..``
    traversal segment."""
    text = str(raw or "")
    if not text or "\x00" in text:
        return True
    if text.startswith("\\"):
        return True
    norm = text.replace("\\", "/")
    if norm.startswith("//") or norm.startswith(("/??/", "/?/", "/./")):
        return True
    if len(text) >= 2 and text[0].isalpha() and text[1] == ":" and (len(text) == 2 or text[2] not in ("\\", "/")):
        return True
    if any(seg == ".." for seg in norm.split("/")):
        return True
    return False


def _is_fence_tmp_shape(raw: str) -> bool:
    """C21-A3: True only when *raw* is an absolute, non-UNC path shaped like
    ``<...>/fence/tmp/<session>``."""
    if _is_unc_or_device(raw) or not os.path.isabs(raw):
        return False
    p = Path(raw)
    return p.name not in ("", ".", "..") and p.parent.name == "tmp" and p.parent.parent.name == FENCE_DIR


def _is_link_or_junction(path: Path) -> bool:
    """C18-A8: True if *path* is a symlink or Windows NTFS junction (fail closed)."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
        os_is_junc = getattr(os.path, "isjunction", None)
        if callable(os_is_junc) and os_is_junc(str(path)):
            return True
    except OSError:
        return True
    return False


def _has_link_or_junction_ancestor(path: Path) -> bool:
    """C18-A8: True if *path* or any ancestor is a symlink or NTFS junction."""
    try:
        cur = Path(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return True
    if _is_link_or_junction(cur):
        return True
    while True:
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
        if os.name != "nt" and str(cur) in _FENCE_POSIX_SYMLINK_DIRS:
            continue
        if _is_link_or_junction(cur):
            return True
    return False


def label_low(path: Any, *, timeout: float = LABEL_TIMEOUT_S) -> None:
    """Label ``path`` (a folder) Low, with inheritance: its files now, and the
    ones made in it later, can be written by a fenced program. ``icacls``
    through ``core/procs``, bounded. Raises :class:`FenceRefused`. The fence's
    promise does not rest on this label (the PROGRAM is Low): a label that did
    not take only makes the folder's own commands fail, never reach further."""
    if not _windows():
        raise FenceRefused(ONLY_WINDOWS)
    target = str(path or "")
    if not target or _is_unc_or_device(target):
        raise FenceRefused("its copy of the folder could not be found")
    target_p = Path(target)
    if _is_link_or_junction(target_p) or _has_link_or_junction_ancestor(target_p):
        raise FenceRefused("its copy of the folder cannot be a link or junction")
    if not os.path.isdir(target):
        raise FenceRefused("its copy of the folder could not be found")
    try:
        r = procs.run(
            [_system32("icacls.exe"), target, "/setintegritylevel", "(OI)(CI)L", "/L", "/q"],
            timeout=timeout,
        )
    except OSError as exc:
        raise FenceRefused(f"Windows' icacls could not be started ({type(exc).__name__})") from None
    if r.timed_out:
        raise FenceRefused(f"its copy of the folder could not be labelled within {int(timeout)} seconds")
    if r.returncode != 0:
        raise FenceRefused("Windows did not label its copy of the folder for the fence")


# --------------------------------------------------------------------------- #
# the environment of a fenced command
# --------------------------------------------------------------------------- #


def fenced_env(env: "dict[str, str] | None", tmp: str) -> dict[str, str]:
    """``env`` (None: scrubbed :func:`sandbox.native.build_env`, never raw
    ``os.environ``) with TEMP, TMP, TMPDIR and the package caches pointed at
    the session's own Low folder ``tmp``, and git's optional locks off (a
    fenced git cannot write the history's records). PURE."""
    from .native import build_env

    out = build_env() if env is None else dict(env)
    for key in [k for k in out if k.upper() in ("TEMP", "TMP", "TMPDIR")]:
        out.pop(key, None)
    out["TEMP"] = out["TMP"] = out["TMPDIR"] = tmp
    for var in CACHE_VARS:
        out[var] = os.path.join(tmp, "cache", var.lower())
    out["GIT_OPTIONAL_LOCKS"] = "0"
    return out


# --------------------------------------------------------------------------- #
# the session
# --------------------------------------------------------------------------- #

_LOCK = threading.Lock()
#: thread id -> its fence ({tmp, copy, at}) or None (known NOT fenced).
_FENCED: dict[str, "dict[str, Any] | None"] = {}
_MAX_REMEMBERED = 4096


def clean_spec(raw: Any, *, require_tmp_layout: bool = False) -> "dict[str, Any] | None":
    """A stored fence, checked: ``{tmp, copy, at}`` with both folders given,
    no UNC/device/traversal spellings, no symlinks/junctions, and no
    arbitrary ``.../tmp/<name>`` outside ``fence/tmp/`` (C21-A3).

    When *require_tmp_layout* is True (all live execution / cleanup paths:
    :func:`fence_session`, :func:`fenced_spec`), *tmp* must strictly match
    ``<...>/fence/tmp/<session>``."""
    if not isinstance(raw, dict):
        return None
    tmp, copy = str(raw.get("tmp") or ""), str(raw.get("copy") or "")
    if (
        not tmp
        or not copy
        or _is_unc_or_device(tmp)
        or _is_unc_or_device(copy)
        or not os.path.isabs(tmp)
        or not os.path.isabs(copy)
    ):
        return None
    tp = Path(tmp)
    cp = Path(copy)
    if tp.name in ("", ".", "..") or cp.name in ("", ".", ".."):
        return None
    if require_tmp_layout:
        if not _is_fence_tmp_shape(tmp):
            return None
    elif tp.parent.name.lower() == "tmp" and tp.parent.parent.name.lower() != FENCE_DIR:
        return None
    if (
        _is_link_or_junction(tp)
        or _has_link_or_junction_ancestor(tp)
        or _is_link_or_junction(cp)
        or _has_link_or_junction_ancestor(cp)
    ):
        return None
    return {"tmp": tmp, "copy": copy, "at": str(raw.get("at") or "")[:40]}


def fence_session(thread_id: str, spec: dict[str, Any]) -> None:
    """Mark a session fenced in memory (its setup holds the same spec)."""
    clean = clean_spec(spec, require_tmp_layout=True)
    if clean is None:
        raise FenceRefused("the fence's settings for this session are not ones it can use")
    with _LOCK:
        _FENCED[str(thread_id)] = clean


def _thread_of(session_id: Any) -> str:
    from ..harness.command_env import build_session_of

    return build_session_of(session_id)


def fenced_spec(session_id: Any, engine: Any = None) -> "dict[str, Any] | None":
    """The fence of the session a call of ``session_id`` belongs to (its own
    ``build:<id>`` or a helper of it), or None. From memory; after a restart
    from the session's stored setup (one read, then remembered). Keyed on
    the session, never on a model argument. BLOCKING when it reads.
    Raises :class:`FenceRefused` when a coding session's stored setup cannot
    be read (review 2): whether it is fenced is unknown, so its command is
    refused rather than run plainly. H-40 part B: off Windows no fence can
    be made (``label_low`` refuses), so the stored setup is not read and
    nothing is refused for a fence that PC does not have."""
    thread = _thread_of(session_id)
    if not thread:
        return None
    with _LOCK:
        if thread in _FENCED:
            return _FENCED[thread]
    if engine is None or not _windows():
        return None
    try:
        from ..harness import sessions as S

        row = S.get_row(engine, thread)
        spec = clean_spec(S._setup(row).get(SETUP_KEY), require_tmp_layout=True) if row is not None else None
    except Exception:  # noqa: BLE001 — unread is not remembered, and nothing runs plainly
        log.warning("whether session %s is fenced could not be read", thread, exc_info=True)
        raise FenceRefused(UNREAD) from None
    with _LOCK:
        if len(_FENCED) >= _MAX_REMEMBERED:
            for key in [k for k, v in _FENCED.items() if v is None]:
                _FENCED.pop(key, None)
        _FENCED.setdefault(thread, spec)
        return _FENCED[thread]


_RESERVED_WIN_NAMES: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{n}" for n in range(1, 10)}
    | {f"lpt{n}" for n in range(1, 10)}
)


def tmp_for(home: Any, thread_id: str) -> Path:
    """The session's own temporary folder (under ``<home>/fence/tmp/``).
    C18-A8: dot-free sanitization, Windows reserved device name guard,
    symlink/junction rejection, and containment check so ``"."``, ``".."``,
    device names, or junctioned roots can never escape ``<home>/fence/tmp``."""
    import hashlib
    import re as _re

    from ..core import pathcase

    raw = str(thread_id or "")
    cleaned = _re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:64]
    if not cleaned or raw.strip() in (".", "..") or cleaned.lower() in _RESERVED_WIN_NAMES:
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]
        cleaned = f"t_{digest}"
    fence_root = Path(str(home)) / FENCE_DIR
    base = fence_root / "tmp"
    out = base / cleaned
    if (
        _is_link_or_junction(fence_root)
        or _is_link_or_junction(base)
        or _has_link_or_junction_ancestor(base)
        or _is_link_or_junction(out)
    ):
        raise FenceRefused("the session's temporary folder cannot be or traverse a link or junction")
    if not pathcase.within(out.resolve(), base.resolve()):
        raise FenceRefused("the session's temporary folder escaped its fence root")
    return out


def prepare_session(home: Any, thread_id: str, copy: Any) -> dict[str, Any]:
    """Make the session's fence: its copy of the folder and its own temporary
    folder labelled Low. Returns the spec to keep in the session's setup once
    the folder's check passed fenced in that copy (``try_folder``); the copy
    is MARKED fenced only then (``room.mark_fenced``, by the caller). BLOCKING;
    raises :class:`FenceRefused`."""
    from ..core.ids import utcnow

    copy_path = str(copy or "")
    if not copy_path or _is_unc_or_device(copy_path):
        raise FenceRefused("its copy of the folder could not be found")
    if _is_unc_or_device(str(home or "")):
        raise FenceRefused("the session's temporary folder cannot use a network or device path")
    copy_p = Path(copy_path)
    if _is_link_or_junction(copy_p) or _has_link_or_junction_ancestor(copy_p):
        raise FenceRefused("its copy of the folder cannot be a link or junction")
    if not os.path.isdir(copy_path):
        raise FenceRefused("its copy of the folder could not be found")
    tmp = tmp_for(home, thread_id)
    tmp.mkdir(parents=True, exist_ok=True)
    label_low(tmp)
    try:
        label_low(copy_path)
    except FenceRefused:
        # A label that stopped part way (a timeout on a large copy) is put
        # back: no copy is left partly open to fenced programs.
        unlabel_quietly(copy_path)
        raise
    return {"tmp": str(tmp), "copy": copy_path, "at": utcnow().isoformat()}


def unlabel_quietly(path: Any) -> bool:
    """Put a copy's label back to Windows' ordinary level (its folder was
    labelled for a trial that did not let it be fenced): no fenced program
    can write it any more. Never raises; True when it took."""
    if not _windows() or not path or _is_unc_or_device(str(path)):
        return False
    target_p = Path(str(path))
    if _is_link_or_junction(target_p) or _has_link_or_junction_ancestor(target_p):
        return False
    if not os.path.isdir(str(path)):
        return False
    try:
        r = procs.run(
            [_system32("icacls.exe"), str(path), "/setintegritylevel", "(OI)(CI)M", "/L", "/q"],
            timeout=LABEL_TIMEOUT_S,
        )
        return r.returncode == 0 and not r.timed_out
    except Exception:  # noqa: BLE001
        log.warning("a copy's label could not be put back", exc_info=True)
        return False


def forget_tmp(spec: "dict[str, Any] | None") -> None:
    """The session's programs ended: its temporary folder goes (it is the
    fence's own scratch, never the user's files; made again if a command
    comes after). Never raises."""
    tmp = str((spec or {}).get("tmp") or "")
    if not tmp or not _is_fence_tmp_shape(tmp):
        return
    p = Path(tmp)
    if (
        p.name in ("", ".", "..")
        or _is_link_or_junction(p)
        or _is_link_or_junction(p.parent)
        or _is_link_or_junction(p.parent.parent)
        or _has_link_or_junction_ancestor(p)
    ):
        return
    if p.parent.name == "tmp" and p.parent.parent.name == FENCE_DIR:
        shutil.rmtree(tmp, ignore_errors=True)


def _end_hook(session_id: "str | None") -> list[int]:
    from ..harness.helpers import build_thread_of

    with _LOCK:
        if session_id is None:
            specs = [v for v in _FENCED.values() if v]
        else:
            thread = build_thread_of(session_id)
            specs = [_FENCED.get(thread)] if thread else []
    for spec in specs:
        forget_tmp(spec)
    return []


procs.add_end_hook(_end_hook)


def reset_for_tests() -> None:
    with _LOCK:
        _FENCED.clear()
    with _STATUS_LOCK:
        _STATUS.clear()
    with _TRIALS_LOCK:
        _FOLDER_LOCKS.clear()


# --------------------------------------------------------------------------- #
# running one command fenced
# --------------------------------------------------------------------------- #


def run_args(spec: dict[str, Any], env: "dict[str, str] | None") -> dict[str, Any]:
    """What ``procs.run`` / ``spawn`` / ``NativeSandbox.run`` get for a fenced
    command: ``low_integrity`` and the session's environment. Its temporary
    folder is made again when it is missing (labelled Low). BLOCKING."""
    tmp = str(spec.get("tmp") or "")
    if not tmp or not _is_fence_tmp_shape(tmp):
        raise FenceRefused("its temporary folder is not known")
    tp = Path(tmp)
    if _is_link_or_junction(tp) or _has_link_or_junction_ancestor(tp):
        raise FenceRefused("its temporary folder cannot be or traverse a link or junction")
    if not os.path.isdir(tmp):
        os.makedirs(tmp, exist_ok=True)
        label_low(tmp)
    return {"low_integrity": True, "env": fenced_env(env, tmp)}


# --------------------------------------------------------------------------- #
# the measured trial on this PC
# --------------------------------------------------------------------------- #

_STATUS_LOCK = threading.Lock()
_STATUS: dict[str, Any] = {}

#: The self check's steps, in order (each must hold for the fence to be ready).
STEPS = ("low", "child_low", "no_leaving", "write_inside", "write_outside_refused",
         "child_write_outside_refused", "stop_kills", "no_iron_jarvis", "no_code_host", "nothing_left")
#: Each step in words, for the reason Settings shows when one does not hold.
STEP_WORDS = {
    "low": "a fenced program did not start at the fence's level",
    "child_low": "what a fenced program starts was not at the fence's level",
    "no_leaving": "a fenced program could start one outside the fence",
    "write_inside": "a fenced program could not write in its own folder",
    "write_outside_refused": "a fenced program could write outside its folder",
    "child_write_outside_refused": "what a fenced program starts could write outside its folder",
    "stop_kills": "a Stop did not end a fenced program and what it started",
    "no_iron_jarvis": "a fenced program could use Iron Jarvis",
    "no_code_host": "a fenced program could use the helper that runs Iron Jarvis's coding tools",
    "nothing_left": "the check's own folder was left behind",
}
#: Windows' Job limits that would let a member leave its Job.
_LEAVE_FLAGS = 0x00000800 | 0x00001000  # BREAKAWAY_OK | SILENT_BREAKAWAY_OK


def _cmd(line: str) -> str:
    """One cmd.exe line, handed to Windows as written (a list would have its
    quotes escaped for C programs, which cmd.exe does not read)."""
    return f'"{_system32("cmd.exe")}" /d /c {line}'


def self_check(*, keep: bool = True) -> dict[str, Any]:
    """:func:`_measure`, its fixed small programs marked as the trial's own
    (``procs.fence_trial``: no grace after them). BLOCKING; never raises."""
    with procs.fence_trial():
        return _measure(keep=keep)


def _measure(*, keep: bool = True) -> dict[str, Any]:
    """Measure the fence on THIS PC (29-f's trial): a fenced program and what
    it starts read Low; a write in a fenced folder works; a write to a plain
    folder beside it fails, from the program and from what it starts; a Stop
    ends the fenced tree; nothing is left. ``local_low``: whether Windows'
    own folder for Low programs could be written (said, never a failure).
    Returns ``{ok, steps: {name: {ok, ms}}, local_low, reason}``.
    ``keep``: remember the answer for this process (:func:`status`).
    BLOCKING; never raises."""
    out: dict[str, Any] = {"ok": False, "steps": {}, "local_low": None, "reason": ""}
    if not _windows():
        out["reason"] = ONLY_WINDOWS
        return out
    base = Path(tempfile.mkdtemp(prefix="ij-fence-check-"))
    inside, outside = base / "inside", base / "outside"
    steps: dict[str, dict[str, Any]] = {}

    def step(name: str, fn: Callable[[], bool]) -> bool:
        t0 = time.monotonic()
        try:
            ok = bool(fn())
        except Exception as exc:  # noqa: BLE001 — a step that raises is a failed step
            log.warning("the fence's check step %s raised", name, exc_info=True)
            steps[name] = {"ok": False, "ms": int((time.monotonic() - t0) * 1000), "error": type(exc).__name__}
            return False
        steps[name] = {"ok": ok, "ms": int((time.monotonic() - t0) * 1000)}
        return ok

    try:
        inside.mkdir()
        outside.mkdir()
        label_low(inside, timeout=60.0)
        env = fenced_env(None, str(inside))

        def low() -> bool:
            p = procs.spawn(_cmd("ping -n 3 127.0.0.1 >nul"), low_integrity=True, env=env,
                            stdout=subprocess_devnull(), stderr=subprocess_devnull(), stdin=subprocess_devnull())
            try:
                return procs.integrity_of(p.pid) == procs.LOW_INTEGRITY_RID
            finally:
                procs.kill_tree(p)
                procs.release(p)

        def child_low() -> bool:
            r = procs.run(_cmd(f'"{_system32("whoami.exe")}" /groups'), timeout=CHECK_TIMEOUT_S, env=env,
                          cwd=str(inside), low_integrity=True)
            return r.returncode == 0 and procs.LOW_INTEGRITY_SID in procs.text(r.stdout)

        def no_leaving() -> bool:
            # The fenced program's Job lets no member leave it (a program
            # started outside the Job would not be stopped with the task).
            p = procs.spawn(_cmd("ping -n 3 127.0.0.1 >nul"), low_integrity=True, env=env,
                            stdout=subprocess_devnull(), stderr=subprocess_devnull(), stdin=subprocess_devnull())
            try:
                job = procs._job_of(p)  # noqa: SLF001
                flags = job.limit_flags() if job is not None else None
                return flags is not None and not flags & _LEAVE_FLAGS
            finally:
                procs.kill_tree(p)
                procs.release(p)

        def write_inside() -> bool:
            r = procs.run(_cmd('echo in>"a.txt"'), timeout=CHECK_TIMEOUT_S, env=env, cwd=str(inside),
                          low_integrity=True)
            return r.returncode == 0 and (inside / "a.txt").is_file()

        def write_outside_refused() -> bool:
            target = outside / "b.txt"
            procs.run(_cmd(f'echo out>"{target}"'), timeout=CHECK_TIMEOUT_S, env=env, cwd=str(inside),
                      low_integrity=True)
            return not target.exists()

        def child_write_outside_refused() -> bool:
            # A program the fenced one STARTS (a second cmd.exe running a
            # script) tries the same write.
            target = outside / "c.txt"
            script = inside / "child.cmd"
            script.write_text(f'@echo out>"{target}"\r\n', encoding="ascii")
            r = procs.run(_cmd("cmd /d /c child.cmd & echo started"),
                          timeout=CHECK_TIMEOUT_S, env=env, cwd=str(inside), low_integrity=True)
            return "started" in procs.text(r.stdout) and not target.exists()

        def stop_kills() -> bool:
            p = procs.spawn(_cmd("ping -n 60 127.0.0.1 >nul"), low_integrity=True, env=env, cwd=str(inside),
                            stdout=subprocess_devnull(), stderr=subprocess_devnull(), stdin=subprocess_devnull())
            members_before = len(procs._job_of(p).member_pids()) if procs._job_of(p) else 0  # noqa: SLF001
            t0 = time.monotonic()
            procs.kill_tree(p)
            try:
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                return False
            left = procs._job_of(p).member_pids() if procs._job_of(p) else []  # noqa: SLF001
            procs.release(p)
            return members_before >= 1 and not left and time.monotonic() - t0 < 10

        def no_iron_jarvis() -> bool:
            # The daemon's own rule (``core/fence_callers``), measured on a
            # scratch listener of this check's own: a program that is not
            # fenced (this one) is let through, a fenced one is refused.
            return _fenced_caller_refused(env, str(inside))

        def no_code_host() -> bool:
            # The code host's own rule (``codehost.caller_refused``, asked
            # before it reads a hello), measured the same way.
            from .. import codehost as _CH

            return _fenced_caller_refused(env, str(inside), rule=lambda conn, addr, port: _CH.caller_refused(conn))

        def local_low() -> "bool | None":
            low_dir = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "LocalLow"
            if not low_dir.is_dir():
                return None
            name = f"ij-fence-check-{os.getpid()}.txt"
            procs.run(_cmd(f'echo low>"{low_dir / name}"'), timeout=CHECK_TIMEOUT_S, env=env, cwd=str(inside),
                      low_integrity=True)
            wrote = (low_dir / name).exists()
            try:
                (low_dir / name).unlink()
            except OSError:
                pass
            return wrote

        all_ok = True
        for name, fn in (("low", low), ("child_low", child_low), ("no_leaving", no_leaving),
                         ("write_inside", write_inside),
                         ("write_outside_refused", write_outside_refused),
                         ("child_write_outside_refused", child_write_outside_refused),
                         ("stop_kills", stop_kills), ("no_iron_jarvis", no_iron_jarvis),
                         ("no_code_host", no_code_host)):
            all_ok = step(name, fn) and all_ok
        try:
            out["local_low"] = local_low()
        except Exception:  # noqa: BLE001
            out["local_low"] = None
    except FenceRefused as exc:
        out["reason"] = str(exc)
        all_ok = False
    except Exception as exc:  # noqa: BLE001 — a check that raises is a failed check
        log.warning("the fence's check did not finish", exc_info=True)
        out["reason"] = f"its check did not finish ({type(exc).__name__})"
        all_ok = False
    finally:
        shutil.rmtree(base, ignore_errors=True)
    left = base.exists()
    steps["nothing_left"] = {"ok": not left, "ms": 0}
    out["steps"] = steps
    out["ok"] = bool(all_ok and not left and all(steps.get(s, {}).get("ok") for s in STEPS))
    if not out["ok"] and not out["reason"]:
        failed = [s for s in STEPS if not steps.get(s, {}).get("ok")]
        out["reason"] = f"its check on this PC did not hold: {'; '.join(STEP_WORDS.get(s, s) for s in failed)}"
    if keep:
        with _STATUS_LOCK:
            _STATUS["value"] = out
    return out


def _caller_argv(port: int) -> list[str]:
    """A small program of Windows' own that calls ``127.0.0.1:port``: its
    curl, else PowerShell."""
    curl = _system32("curl.exe")
    if os.path.isabs(curl):
        return [curl, "-s", "-m", str(int(CHECK_TIMEOUT_S)), f"http://127.0.0.1:{port}/"]
    ps = _system32(os.path.join("WindowsPowerShell", "v1.0", "powershell.exe"))
    return [ps, "-NoProfile", "-NonInteractive", "-Command",
            f"$c=New-Object Net.Sockets.TcpClient('127.0.0.1',{port});$s=$c.GetStream();"
            "$b=[Text.Encoding]::ASCII.GetBytes(\"GET / HTTP/1.0`r`n`r`n\");$s.Write($b,0,$b.Length);"
            "[void]$s.ReadByte()"]


def _fenced_caller_refused(env: dict[str, str], cwd: str,
                           rule: "Callable[[Any, Any, int], bool] | None" = None) -> bool:
    """The steps ``no_iron_jarvis`` and ``no_code_host``: a scratch listener
    on 127.0.0.1 asks the daemon's own question
    (``fence_callers.is_fenced_caller``), or the code host's (``rule``), of
    two callers: this program (must be let through) and a fenced one (must
    be refused). BLOCKING; True only when both answers are right."""
    import socket

    from ..core import fence_callers as FC

    if rule is None:
        def rule(conn: Any, addr: Any, port: int) -> bool:
            return FC.is_fenced_caller(addr[0], addr[1], "127.0.0.1", port)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    verdicts: list[bool] = []
    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        srv.settimeout(CHECK_TIMEOUT_S)
        port = int(srv.getsockname()[1])

        def serve(n: int) -> None:
            for _ in range(n):
                try:
                    conn, addr = srv.accept()
                except OSError:
                    return
                with conn:
                    verdicts.append(bool(rule(conn, addr, port)))
                    try:
                        conn.settimeout(CHECK_TIMEOUT_S)
                        conn.recv(4096)
                        conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n")
                    except OSError:
                        pass

        t = threading.Thread(target=serve, args=(1,), daemon=True)
        t.start()
        with socket.create_connection(("127.0.0.1", port), timeout=CHECK_TIMEOUT_S) as c:
            c.sendall(b"GET / HTTP/1.0\r\n\r\n")
            try:
                c.recv(64)
            except OSError:
                pass
        t.join(CHECK_TIMEOUT_S)
        t = threading.Thread(target=serve, args=(1,), daemon=True)
        t.start()
        procs.run(_caller_argv(port), timeout=CHECK_TIMEOUT_S, env=env, cwd=cwd, low_integrity=True)
        t.join(CHECK_TIMEOUT_S)
    finally:
        srv.close()
    return verdicts == [False, True]


def subprocess_devnull() -> int:
    import subprocess

    return subprocess.DEVNULL


def status(*, refresh: bool = False) -> dict[str, Any]:
    """``{ready, reason}`` for this PC: the measured trial
    (:func:`self_check`), run once per process and remembered. BLOCKING the
    first time (a few small programs, about a second)."""
    if not _windows():
        return {"ready": False, "reason": ONLY_WINDOWS}
    with _STATUS_LOCK:
        value = None if refresh else _STATUS.get("value")
    if value is None:
        value = self_check()
    return {"ready": bool(value.get("ok")), "reason": str(value.get("reason") or "")}


# --------------------------------------------------------------------------- #
# the folder's own check, fenced (the per-folder trial)
# --------------------------------------------------------------------------- #

_TRIALS_LOCK = threading.Lock()
_FOLDER_LOCKS: dict[str, threading.Lock] = {}


def _trials_path(home: Any) -> Path:
    return Path(str(home)) / FENCE_DIR / TRIALS_FILE


def _read_trials(home: Any) -> dict[str, Any]:
    try:
        data = json.loads(_trials_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_trials(home: Any, data: dict[str, Any]) -> None:
    path = _trials_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > MAX_TRIALS:
        for key in sorted(data, key=lambda k: str((data[k] or {}).get("at") or ""))[: len(data) - MAX_TRIALS]:
            data.pop(key, None)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _key(folder: Any) -> str:
    from ..harness.sessions import folder_key

    return folder_key(str(folder or ""))


def trial_of(home: Any, folder: Any) -> "dict[str, Any] | None":
    """The folder's kept trial ``{command, ok, seconds, exit, detail, at,
    when}`` or None. BLOCKING; never raises."""
    with _TRIALS_LOCK:
        got = _read_trials(home).get(_key(folder))
    return got if isinstance(got, dict) else None


def trials(home: Any) -> dict[str, Any]:
    """Every kept trial, by folder key. BLOCKING; never raises."""
    with _TRIALS_LOCK:
        return {k: v for k, v in _read_trials(home).items() if isinstance(v, dict)}


def _folder_lock(key: str) -> threading.Lock:
    with _TRIALS_LOCK:
        return _FOLDER_LOCKS.setdefault(key, threading.Lock())


def _fresh(kept: "dict[str, Any] | None", command: str, now: float) -> bool:
    if not kept or kept.get("command") != command:
        return False
    if kept.get("ok"):
        return True
    return now - float(kept.get("when") or 0.0) < RETRY_FAILED_S


def kept_failure(home: Any, folder: Any, command: str, *,
                 clock: Callable[[], float] = time.time) -> "dict[str, Any] | None":
    """The folder's kept trial of THIS command when it FAILED less than
    :data:`RETRY_FAILED_S` ago (:func:`try_folder` would hand it back without
    running), else None: the caller then labels nothing. BLOCKING; never
    raises."""
    kept = trial_of(home, folder)
    if kept and not kept.get("ok") and _fresh(kept, command, clock()):
        return dict(kept)
    return None


def try_folder(home: Any, folder: Any, *, command: str, copy: Any, spec: dict[str, Any],
               env: "dict[str, str] | None", timeout_s: float, on_spawn: Any = None,
               clock: Callable[[], float] = time.time) -> dict[str, Any]:
    """The folder's own check, run FENCED in the task's copy ``copy`` (at its
    base, before any model wrote a line), unless a trial of THIS command is
    kept (a pass stays; a failure is tried again after :data:`RETRY_FAILED_S`).
    The read, the run and the write are under the folder's one lock, so two
    tasks in one folder never run it twice nor write over each other. Returns
    the trial. BLOCKING; never raises but :class:`FenceRefused` (the fence
    itself could not be made)."""
    from .native import _as_text

    key = _key(folder)
    with _folder_lock(key):
        kept = trial_of(home, folder)
        if _fresh(kept, command, clock()):
            return dict(kept or {})
        args = run_args(spec, env)
        t0 = time.monotonic()
        try:
            r = procs.run(command, shell=True, cwd=str(copy), timeout=timeout_s, no_window=True,
                          **args, **({"on_spawn": on_spawn} if on_spawn is not None else {}))
        except procs.FenceRefused as exc:
            raise FenceRefused(str(exc)) from None
        seconds = round(time.monotonic() - t0, 1)
        if r.cancelled:
            # Stopped (the task's Cancel, Emergency stop): nothing is kept.
            return {"command": command, "ok": False, "cancelled": True, "seconds": seconds}
        if r.timed_out:
            detail = f"it did not finish within {int(timeout_s)} seconds"
        elif r.returncode != 0:
            tail = [ln for ln in _as_text(r.stderr or r.stdout).splitlines() if ln.strip()]
            detail = f"it ended with exit {r.returncode}" + (f": {tail[-1].strip()[:160]}" if tail else "")
        else:
            detail = ""
        from ..core.ids import utcnow

        trial = {"command": command, "ok": not detail, "seconds": seconds, "exit": r.returncode,
                 "detail": detail, "at": utcnow().isoformat(), "when": clock(), "folder": str(folder)}
        with _TRIALS_LOCK:
            data = _read_trials(home)
            data[key] = trial
            try:
                _write_trials(home, data)
            except OSError:
                log.warning("the fence's trial for a folder could not be kept", exc_info=True)
        return trial


__all__ = [
    "CHECK_FAILED", "CONFINEMENT", "CONFINEMENT_REFUSED", "FenceRefused", "LINE", "MODEL_NOTE", "NOT_FENCED",
    "NOT_READY_LINE", "ONLY_WINDOWS", "READY_LINE", "RECORD", "REFUSED", "ROWS_OUTSIDE", "SETUP_KEY",
    "clean_spec", "fence_session", "fenced_env", "fenced_spec", "forget_tmp", "kept_failure", "label_low",
    "prepare_session",
    "unlabel_quietly",
    "run_args", "self_check", "status", "trial_of", "trials", "try_folder",
]
