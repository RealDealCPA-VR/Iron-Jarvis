"""Child processes the daemon starts: which LANE they run in (v1.333.0).

THE PROBLEM THIS MODULE EXISTS FOR: Iron Jarvis is a daily driver that also
runs unattended work — schedules at 3am, goals, workflows, queued
assignments — for days at a time. Every child that work started (an agent
CLI, ffmpeg encoding on every core, a REPL cell, a build in a shell) ran at
Normal priority, exactly like the window the user is typing in, so a long
background job made the whole PC feel slow.

THE LANE: a run whose origin nobody is watching is BACKGROUND work. The
orchestrator marks it once, around the whole run, with
:func:`background_lane`, and every spawn site below it reads
:func:`in_background_lane` to decide the child's priority. A ContextVar is
the right carrier: asyncio copies the context into every task the run
creates and ``asyncio.to_thread`` copies it into the worker thread, so the
mark reaches a subprocess started three awaits and one thread hop away
without threading a flag through every signature. Work the user started and
is waiting on (chat, a job they pressed Run on, a Build pane they opened) is
never in the background lane and keeps Normal priority.

Below-normal, never idle: an idle-priority child starves outright while the
user works, and EcoQoS moves it onto efficiency cores, which turns a build
from minutes into much longer. Below-normal only yields when something the
user is doing needs the CPU.

THE DOOR (second half of this module): :func:`run`, :func:`run_async`,
:func:`spawn` and :func:`kill_tree` are how the daemon starts a child. Two
defects lived at every hand-rolled spawn site before this:

* ``subprocess.run(timeout=)`` on Windows kills only the DIRECT child, then
  drains the pipes with NO timeout. A grandchild still holding the pipe (an
  npm ``.cmd`` shim's node, a helper the command started) parked that worker
  thread for the grandchild's whole life, and the default executor has 28.
  Here a timeout kills the TREE and the drain after it is bounded.
* Nothing outlived nothing on purpose: after an abrupt daemon death every
  child (an agent CLI, ffmpeg, git) kept running with nobody to stop it.
  On Windows each child now sits in its own Job object created with
  KILL_ON_JOB_CLOSE, whose only handle the daemon holds — when the daemon
  dies, for any reason, the kernel closes that handle and the whole tree
  goes with it. The child is created SUSPENDED, assigned, then resumed, so a
  shell or ``.cmd`` shim cannot start a grandchild in the gap before the
  assignment.

Two kinds of child are deliberately different. Iron-Proxy's process must
survive a daemon crash (the next daemon re-adopts it), so it comes through
here with ``outlives_daemon=True`` (H-23): its job has no kill-on-close, but
stopping it still ends its whole tree at once. And a child that can open WINDOWS for the user (the shell
tool's ``start notepad``, a script that opens a browser) gets a job WITHOUT
kill-on-close (``keep_windows=True``): the user's newly opened app is never
killed with the command that opened it. Such a call that TIMES OUT or is
CANCELLED stops, at once, every member that owns no visible window and is
not a window program. One that ENDS NORMALLY keeps what it left running (an
agent may start a dev server or a watcher on purpose and use it on its next
step): its job is handed to a small keeper, keyed by the session that ran the
command (:func:`owned_by`), and :func:`end_session` stops those windowless
members when that session's run ends (:func:`end_all` at shutdown; past
``KEPT_JOBS_MAX`` jobs the oldest is stopped first).

``BREAKAWAY_OK`` is set on every job on purpose. Without it a program that
asks to leave its job (``CREATE_BREAKAWAY_FROM_JOB`` — some launchers and
updaters do) fails to START with "Access is denied" (measured); with it, only
a process that asks in so many words leaves. Children that merely nest a job
of their own (Node/libuv puts its children in one with silent breakaway) stay
inside ours and still die with it (measured). ONE EXCEPTION (v1.386.0): Git
for Windows' bash (the IJ harness's Claude dialect) asks for every Windows
program it starts, so its Job is made WITHOUT ``BREAKAWAY_OK``
(``breakaway_ok=False``) — the MSYS2 runtime then asks nothing and every
member stays inside (measured).
"""

from __future__ import annotations

import asyncio
import contextlib
import locale
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Sequence

from . import progress as _progress

_log = logging.getLogger(__name__)

#: True while the current task is running unattended background work.
_BACKGROUND: ContextVar[bool] = ContextVar("ij_background_lane", default=False)

#: Windows priority class for background children (BELOW_NORMAL_PRIORITY_CLASS).
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


@contextlib.contextmanager
def background_lane(on: bool = True) -> Iterator[None]:
    """Mark everything run inside this block (tasks and worker threads it
    creates included) as background work when *on* is true. ``on=False``
    leaves the current lane unchanged, so a caller can pass its own verdict
    without branching."""
    if not on:
        yield
        return
    token = _BACKGROUND.set(True)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


def in_background_lane() -> bool:
    """Whether the current task is running unattended background work."""
    return _BACKGROUND.get()


def priority_flags(background: bool | None = None) -> int:
    """The ``creationflags`` bits a child gets for its lane: below-normal
    priority on Windows for background work, nothing otherwise. *background*
    defaults to the current lane. Children inherit their parent's priority
    class, so marking the direct child covers the tree it starts."""
    if sys.platform != "win32":
        return 0
    if background is None:
        background = in_background_lane()
    return BELOW_NORMAL_PRIORITY_CLASS if background else 0


# --------------------------------------------------------------------------- #
# The door: run / run_async / spawn / kill_tree                               #
# --------------------------------------------------------------------------- #

#: ``CREATE_NO_WINDOW``: a console child gets no console window of its own.
CREATE_NO_WINDOW = 0x08000000
#: ``CREATE_SUSPENDED``: the child's first thread waits until resumed.
CREATE_SUSPENDED = 0x00000004

#: How long the drain after a tree kill may take. Bounded on purpose: a
#: holder the kill could not reach must cost seconds, never the thread.
DRAIN_TIMEOUT_S = 15.0

_JOB_OBJECT_LIMIT_PRIORITY_CLASS = 0x00000020
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3  # JOBOBJECTINFOCLASS
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # JOBOBJECTINFOCLASS
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_STILL_ACTIVE = 259
_WAIT_OBJECT_0 = 0x00000000
_IMAGE_SUBSYSTEM_WINDOWS_GUI = 2

#: Bounded retry count and per-attempt wait when verifying process termination.
CLEANUP_TERMINATE_RETRIES = 3
CLEANUP_WAIT_STEP_MS = 100


@dataclass
class Result:
    """What :func:`run` hands back. Output is BYTES: each caller decodes it
    the way it always has (``sandbox.native._as_text`` for anything that
    reaches a model, :func:`text` for a text-mode pipe)."""

    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    #: True when :func:`run_async`'s await was cancelled before or while the child ran.
    cancelled: bool = False
    args: Any = None
    timeout: float | None = None
    #: True when detached child/headless browser work did not finish cleanly
    #: and had to be forcibly terminated (incomplete execution).
    terminated: bool = False
    #: Target child PIDs that survived all bounded termination retries.
    surviving_pids: tuple[int, ...] = ()

    def check_timeout(self) -> "Result":
        """Raise ``subprocess.TimeoutExpired`` when the run timed out, so a
        caller that used to catch it from ``subprocess.run`` keeps its words."""
        if self.timed_out:
            raise subprocess.TimeoutExpired(
                self.args, self.timeout or 0, output=self.stdout, stderr=self.stderr
            )
        return self


def text(data: bytes | None, encoding: str | None = None, errors: str = "replace") -> str:
    """Decode captured bytes the way a text-mode pipe would have: the locale
    encoding unless one is named, and universal newlines (``\\r\\n`` and a
    lone ``\\r`` become ``\\n``). ``errors`` defaults to "replace": a strict
    decode in ``communicate()``'s reader thread used to return ``''`` for the
    whole stream on one bad byte."""
    if not data:
        return ""
    enc = encoding or locale.getpreferredencoding(False)
    return data.decode(enc, errors).replace("\r\n", "\n").replace("\r", "\n")


class _Kernel:
    """kernel32 / user32 / ntdll with the signatures this module calls.

    Private ``WinDLL`` instances, so setting ``argtypes`` here never changes a
    function another module calls through ``ctypes.windll``. HANDLE is
    pointer-sized: every handle is ``c_void_p`` (a default ``c_int`` return
    would truncate it)."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes as w

        self.ctypes = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        H = ctypes.c_void_p
        k32.CreateJobObjectW.restype = H
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        k32.SetInformationJobObject.restype = w.BOOL
        k32.SetInformationJobObject.argtypes = [H, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        k32.QueryInformationJobObject.restype = w.BOOL
        k32.QueryInformationJobObject.argtypes = [
            H, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
        ]
        k32.AssignProcessToJobObject.restype = w.BOOL
        k32.AssignProcessToJobObject.argtypes = [H, H]
        k32.TerminateJobObject.restype = w.BOOL
        k32.TerminateJobObject.argtypes = [H, w.UINT]
        k32.CloseHandle.restype = w.BOOL
        k32.CloseHandle.argtypes = [H]
        k32.OpenProcess.restype = H
        k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k32.TerminateProcess.restype = w.BOOL
        k32.TerminateProcess.argtypes = [H, w.UINT]
        k32.QueryFullProcessImageNameW.restype = w.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            H, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD),
        ]
        nt.NtResumeProcess.restype = ctypes.c_long
        nt.NtResumeProcess.argtypes = [H]
        # 29-f (the fence): a suspended child's token is lowered to Low
        # integrity before its first instruction (:func:`_lower_integrity`),
        # and read back (:func:`integrity_of`).
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.restype = w.BOOL
        adv.OpenProcessToken.argtypes = [H, w.DWORD, ctypes.POINTER(H)]
        adv.SetTokenInformation.restype = w.BOOL
        adv.SetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        adv.GetTokenInformation.restype = w.BOOL
        adv.GetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        adv.ConvertStringSidToSidW.restype = w.BOOL
        adv.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        adv.GetLengthSid.restype = w.DWORD
        adv.GetLengthSid.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthority.restype = ctypes.POINTER(w.DWORD)
        adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, w.DWORD]
        k32.LocalFree.restype = H
        k32.LocalFree.argtypes = [H]
        k32.GetExitCodeProcess.restype = w.BOOL
        k32.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(w.DWORD)]
        k32.WaitForSingleObject.restype = w.DWORD
        k32.WaitForSingleObject.argtypes = [H, w.DWORD]

        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", w.DWORD), ("dwHighDateTime", w.DWORD)]

        k32.GetProcessTimes.restype = w.BOOL
        k32.GetProcessTimes.argtypes = [
            H,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        self.FILETIME = _FILETIME
        self.adv = adv
        self.enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        u32.EnumWindows.restype = w.BOOL
        u32.EnumWindows.argtypes = [self.enum_proc, w.LPARAM]
        u32.IsWindowVisible.restype = w.BOOL
        u32.IsWindowVisible.argtypes = [w.HWND]
        u32.GetWindowThreadProcessId.restype = w.DWORD
        u32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        self.k32, self.u32, self.nt, self.w = k32, u32, nt, w

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class _PIDS(ctypes.Structure):
            _fields_ = [
                ("NumberOfAssignedProcesses", ctypes.c_uint32),
                ("NumberOfProcessIdsInList", ctypes.c_uint32),
                ("ProcessIdList", ctypes.c_size_t * 1024),
            ]

        self.EXTENDED, self.PIDS = _EXTENDED, _PIDS


_KERNEL: _Kernel | None = None
_KERNEL_LOCK = threading.Lock()


def _kernel() -> _Kernel | None:
    """The Windows API, loaded once; ``None`` off Windows or when it cannot
    load (every caller then falls back to the plain tree kill)."""
    global _KERNEL
    if sys.platform != "win32":
        return None
    with _KERNEL_LOCK:
        if _KERNEL is None:
            try:
                _KERNEL = _Kernel()
            except Exception:  # noqa: BLE001 — degraded: no jobs, plain kills
                return None
        return _KERNEL


class _Job:
    """One child's Windows Job object. Thread-safe: a cancel on the loop's
    thread may terminate it while the worker thread is closing it."""

    def __init__(self, handle: int, kill_on_close: bool) -> None:
        self.handle = handle
        self.kill_on_close = kill_on_close
        self._lock = threading.Lock()
        self.closed = False
        #: Handed to the keeper (:func:`release`): the keeper alone closes it.
        self.kept = False
        #: H-23: a child that must outlive a daemon crash (Iron-Proxy): no
        #: kill-on-close, yet :func:`kill_tree` ends the WHOLE job and
        #: :func:`release` only lets go of the handle (no keeper, no sweep).
        self.outlives = False

    @classmethod
    def create(cls, *, kill_on_close: bool, below_normal: bool, breakaway_ok: bool = True) -> "_Job | None":
        k = _kernel()
        if k is None:
            return None
        try:
            handle = k.k32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = k.EXTENDED()
            flags = _JOB_OBJECT_LIMIT_BREAKAWAY_OK if breakaway_ok else 0
            if kill_on_close:
                flags |= _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if below_normal:
                # The whole tree stays below normal: a member cannot raise
                # its own class while the job sets one.
                flags |= _JOB_OBJECT_LIMIT_PRIORITY_CLASS
                info.BasicLimitInformation.PriorityClass = BELOW_NORMAL_PRIORITY_CLASS
            info.BasicLimitInformation.LimitFlags = flags
            ok = k.k32.SetInformationJobObject(
                handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                k.ctypes.byref(info), k.ctypes.sizeof(info),
            )
            if not ok:
                k.k32.CloseHandle(handle)
                return None
            return cls(int(handle), kill_on_close)
        except Exception:  # noqa: BLE001 — no job: the caller still runs the child
            return None

    def assign(self, process_handle: int) -> bool:
        k = _kernel()
        with self._lock:
            if k is None or self.closed:
                return False
            try:
                return bool(k.k32.AssignProcessToJobObject(self.handle, process_handle))
            except Exception:  # noqa: BLE001
                return False

    def terminate(self) -> bool:
        """Kill every member at once. True when the kernel did it."""
        k = _kernel()
        with self._lock:
            if k is None or self.closed:
                return False
            try:
                return bool(k.k32.TerminateJobObject(self.handle, 1))
            except Exception:  # noqa: BLE001
                return False

    def limit_flags(self) -> "int | None":
        """29-f: the Job's limit flags as Windows holds them (None when they
        cannot be read): the fence's trial reads that no member may leave."""
        k = _kernel()
        with self._lock:
            if k is None or self.closed:
                return None
            try:
                info = k.EXTENDED()
                ok = k.k32.QueryInformationJobObject(
                    self.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    k.ctypes.byref(info), k.ctypes.sizeof(info), None,
                )
                return int(info.BasicLimitInformation.LimitFlags) if ok else None
            except Exception:  # noqa: BLE001
                return None

    def member_pids(self) -> list[int]:
        k = _kernel()
        with self._lock:
            if k is None or self.closed:
                return []
            try:
                buf = k.PIDS()
                ok = k.k32.QueryInformationJobObject(
                    self.handle, _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                    k.ctypes.byref(buf), k.ctypes.sizeof(buf), None,
                )
                if not ok:
                    return []
                n = min(int(buf.NumberOfProcessIdsInList), len(buf.ProcessIdList))
                return [int(buf.ProcessIdList[i]) for i in range(n)]
            except Exception:  # noqa: BLE001
                return []

    def close(self) -> None:
        """Release the handle. With kill-on-close this IS the end of every
        member still running; without it the members are left alone."""
        k = _kernel()
        with self._lock:
            if self.closed:
                return
            self.closed = True
            if k is not None:
                try:
                    k.k32.CloseHandle(self.handle)
                except Exception:  # noqa: BLE001
                    pass


def _resume(process_handle: int) -> bool:
    """Resume a child created with CREATE_SUSPENDED (all its threads).

    True for every NTSTATUS in the SUCCESS class (``NT_SUCCESS``: >= 0), not
    only ``STATUS_SUCCESS``: a False here makes :func:`spawn` kill the child
    and start the command AGAIN, so an informational success read as failure
    would run a command with side effects twice."""
    k = _kernel()
    if k is None:
        return False
    try:
        return int(k.nt.NtResumeProcess(process_handle)) >= 0
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# 29-f: the fence (Low integrity)                                             #
# --------------------------------------------------------------------------- #

#: Windows' Low mandatory level (``S-1-16-4096``): a process at it cannot
#: write to anything labelled higher (every folder that has no label of its
#: own is Medium), and what it starts is Low too.
LOW_INTEGRITY_SID = "S-1-16-4096"
#: The level's number (``SECURITY_MANDATORY_LOW_RID``); Medium is 0x2000.
LOW_INTEGRITY_RID = 0x1000
#: Windows' Medium level: the user's own programs (the daemon, the desktop).
MEDIUM_INTEGRITY_RID = 0x2000
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_INTEGRITY_LEVEL = 25  # TOKEN_INFORMATION_CLASS.TokenIntegrityLevel
_SE_GROUP_INTEGRITY = 0x00000020


class FenceRefused(OSError):
    """29-f: a FENCED start (``low_integrity``) could not be made exactly as
    asked — off Windows, no Job, the token could not be lowered or read back,
    the child could not be put in its Job or resumed. Nothing ran: the child
    (made suspended) was killed before its first instruction. A fenced start
    is NEVER retried plainly (:func:`spawn`'s ordinary fallback)."""


def _lower_integrity(process_handle: int) -> bool:
    """Lower a SUSPENDED child's own token to Low integrity, then read it back.
    True only when the token now reads Low. Measured on Windows 11 (29-f):
    lowering is allowed on one's own child's token; what the child starts
    inherits it. Never raises."""
    k = _kernel()
    if k is None:
        return False
    ctypes = k.ctypes
    token = ctypes.c_void_p()
    sid = ctypes.c_void_p()
    try:
        if not k.adv.OpenProcessToken(process_handle, _TOKEN_QUERY | _TOKEN_ADJUST_DEFAULT, ctypes.byref(token)):
            return False
        if not k.adv.ConvertStringSidToSidW(LOW_INTEGRITY_SID, ctypes.byref(sid)):
            return False

        class _SA(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]

        label = _SA(sid, _SE_GROUP_INTEGRITY)
        size = ctypes.sizeof(label) + int(k.adv.GetLengthSid(sid))
        if not k.adv.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), size):
            return False
        return _token_rid(k, token) == LOW_INTEGRITY_RID
    except Exception:  # noqa: BLE001 — not lowered is a refusal, never a raise
        return False
    finally:
        if sid:
            try:
                k.k32.LocalFree(sid)
            except Exception:  # noqa: BLE001
                pass
        if token:
            try:
                k.k32.CloseHandle(token)
            except Exception:  # noqa: BLE001
                pass


def _token_rid(k: _Kernel, token: Any) -> "int | None":
    """The integrity level's number of an open token, or None."""
    ctypes = k.ctypes
    need = k.w.DWORD(0)
    k.adv.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(need))
    if not need.value:
        return None
    buf = ctypes.create_string_buffer(int(need.value))
    if not k.adv.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buf, need, ctypes.byref(need)):
        return None
    sid = ctypes.c_void_p.from_buffer(buf).value
    if not sid:
        return None
    count = int(k.adv.GetSidSubAuthorityCount(sid)[0])
    if count < 1:
        return None
    return int(k.adv.GetSidSubAuthority(sid, count - 1)[0])


def integrity_of(pid: int) -> "int | None":
    """29-f: the integrity level's number of a running process (0x1000 Low,
    0x2000 Medium), or None off Windows or when it cannot be read. For the
    fence's own check and its tests. Never raises."""
    k = _kernel()
    if k is None or not pid:
        return None
    ctypes = k.ctypes
    handle = None
    token = ctypes.c_void_p()
    try:
        handle = k.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        if not k.adv.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        return _token_rid(k, token)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if token:
            try:
                k.k32.CloseHandle(token)
            except Exception:  # noqa: BLE001
                pass
        if handle:
            try:
                k.k32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass


def _pids_with_visible_windows() -> set[int]:
    """Every process that owns a visible top-level window right now."""
    k = _kernel()
    if k is None:
        return set()
    owners: set[int] = set()
    pid = k.w.DWORD()

    def _each(hwnd: Any, _lparam: Any) -> bool:
        try:
            if k.u32.IsWindowVisible(hwnd):
                k.u32.GetWindowThreadProcessId(hwnd, k.ctypes.byref(pid))
                owners.add(int(pid.value))
        except Exception:  # noqa: BLE001 — one odd window never ends the walk
            pass
        return True

    try:
        k.u32.EnumWindows(k.enum_proc(_each), 0)
    except Exception:  # noqa: BLE001
        pass
    return owners


_GUI_IMAGE_CACHE: dict[str, bool] = {}

#: Maximum settle window after a keep-windows command exits for detached
#: headless browser children (e.g. Edge 157's stub returning 0 before its
#: background ``--headless=new --screenshot`` child writes the PNG) to finish
#: at Below-Normal priority before any wedged headless workers are terminated.
HEADLESS_DRAIN_S = 15.0


def _pe_is_gui(pid: int) -> "bool | None":
    """Whether *pid*'s executable carries ``IMAGE_SUBSYSTEM_WINDOWS_GUI`` in
    its PE header, or ``None`` when the image cannot be opened or parsed."""
    if os.name != "nt":
        return False
    k = _kernel()
    if k is None:
        return None
    try:
        h = k.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            size = k.w.DWORD(32768)
            buf = k.ctypes.create_unicode_buffer(size.value)
            if not k.k32.QueryFullProcessImageNameW(h, 0, buf, k.ctypes.byref(size)):
                return None
            path = buf.value
        finally:
            k.k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None
    cached = _GUI_IMAGE_CACHE.get(path)
    if cached is not None:
        return cached
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
        pe = int.from_bytes(head[0x3C:0x40], "little")
        if head[pe:pe + 4] != b"PE\0\0":
            return None
        # Optional header starts 24 bytes after "PE\0\0"; Subsystem is at +68
        # in both the PE32 and PE32+ layouts.
        at = pe + 24 + 68
        gui = int.from_bytes(head[at:at + 2], "little") == _IMAGE_SUBSYSTEM_WINDOWS_GUI
    except Exception:  # noqa: BLE001
        return None
    if len(_GUI_IMAGE_CACHE) > 256:
        _GUI_IMAGE_CACHE.clear()
    _GUI_IMAGE_CACHE[path] = gui
    return gui


def _is_headless_cmdline(argv: Sequence[str]) -> bool:
    """True when *argv* invokes a GUI/browser binary in headless or one-shot
    capture mode (``--headless``, ``--headless=new``, ``--dump-dom``,
    ``--screenshot=...``) — never an interactive window for the user.

    Requires a leading ``-`` switch prefix (and stops at ``--``) so positional
    filenames such as ``notepad.exe headless`` or ``notepad.exe screenshot``
    are never misclassified as headless browser flags."""
    for raw in argv[1:]:
        token = str(raw or "").strip()
        if not token:
            continue
        if token == "--":
            break
        if not token.startswith("-"):
            continue
        arg = token.lstrip("-").lower()
        if (
            arg == "headless"
            or arg.startswith("headless=")
            or arg == "dump-dom"
            or arg == "screenshot"
            or arg.startswith("screenshot=")
        ):
            return True
    return False


def _is_browser_worker_cmdline(argv: Sequence[str]) -> bool:
    """True for Chromium / Electron multi-process helper children
    (``--type=gpu-process``, ``--type=renderer``, ``--type=utility``,
    ``--type=crashpad-handler``, ``crashpad_handler.exe``). They share the
    browser's GUI PE header even under a ``--headless`` parent and never open
    a user window of their own."""
    if argv:
        exe = os.path.basename(str(argv[0] or "")).lower()
        if exe in ("crashpad_handler.exe", "crashpad_handler"):
            return True
    for raw in argv[1:]:
        arg = str(raw or "").strip().lower()
        if arg.startswith("--type="):
            return True
    return False


def _cmdline_or_state(pid: int) -> tuple[str, list[str]]:
    """``("ok", argv)``, ``("gone", [])`` when the process already exited, or
    ``("unknown", [])`` when its command line cannot be inspected."""
    try:
        import psutil

        return ("ok", list(psutil.Process(int(pid)).cmdline()))
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        if name in ("NoSuchProcess", "ZombieProcess"):
            return ("gone", [])
        return ("unknown", [])


def _parent_pid_of(pid: int) -> int:
    """Parent PID of *pid*, or ``0`` when unavailable."""
    try:
        import psutil

        return int(psutil.Process(int(pid)).ppid() or 0)
    except Exception:  # noqa: BLE001
        return 0


def _is_window_program(pid: int) -> bool:
    """Whether *pid* runs a Windows-GUI-subsystem program (notepad, a
    browser) rather than a console one (cmd, python, node, ping) — excluding
    explicitly headless GUI invocations (``msedge --headless=new``,
    ``--dump-dom``, ``--screenshot=...``) and their ``--type=...`` worker
    subprocesses, which show the user nothing.

    This is what makes the sweep safe in the first moments after ``start
    notepad``: the program exists before its window does, and a sweep that
    judged by the window alone would kill it in that gap. Read from the
    image's PE header; unknown reads as a window program, because sparing a
    console helper costs less than killing a user's app.

    Off Windows there is no such header to read and no window list either, so
    nothing is spared: "unknown" used to answer True there, and a stop on
    Linux or macOS then ended no program at all."""
    if os.name != "nt":
        return False
    gui = _pe_is_gui(pid)
    if gui is None:
        return True
    if not gui:
        return False
    state, argv = _cmdline_or_state(pid)
    if state == "unknown":
        return True
    if state == "gone":
        return False
    if _is_headless_cmdline(argv):
        return False
    if _is_browser_worker_cmdline(argv):
        seen = {int(pid)}
        curr = int(pid)
        for _ in range(6):
            ppid = _parent_pid_of(curr)
            if ppid <= 0 or ppid in seen:
                break
            seen.add(ppid)
            p_state, p_argv = _cmdline_or_state(ppid)
            if p_state == "unknown":
                return True
            if p_state == "gone":
                break
            if _is_headless_cmdline(p_argv):
                return False
            if _is_browser_worker_cmdline(p_argv):
                curr = ppid
                continue
            if _pe_is_gui(ppid) is not False:
                return True
            break
        return False
    return True


def _spared_interactive_browser_workers(job: Any, members: Sequence[int]) -> set[int]:
    """Orphaned ``--type=...`` browser helper PIDs inside *job* that belong to
    an active interactive (non-headless, non-worker) browser session in *job*
    when zero ``--headless`` roots exist in *job*."""
    if os.name != "nt" or not members or not isinstance(job, _Job):
        return set()
    has_interactive_browser_root = False
    has_explicit_headless_root = False
    worker_candidates: list[int] = []
    for mpid in members:
        if _pe_is_gui(mpid) is not True:
            continue
        st, av = _cmdline_or_state(mpid)
        if st != "ok":
            continue
        if _is_headless_cmdline(av):
            has_explicit_headless_root = True
        elif _is_browser_worker_cmdline(av):
            worker_candidates.append(mpid)
        elif any(
            b in os.path.basename(str(av[0] or "")).lower()
            for b in ("msedge", "chrome", "chromium", "brave", "firefox")
        ):
            has_interactive_browser_root = True
    if has_interactive_browser_root and not has_explicit_headless_root:
        return set(worker_candidates)
    return set()


def _headless_browser_members(job: _Job) -> list[int]:
    """Live members of *job* that are GUI-subsystem processes running headless
    (or orphaned/headless ``--type=...`` browser workers) with no visible
    window — detached headless browsers, never console dev servers or real
    user windows."""
    if os.name != "nt":
        return []
    members = job.member_pids()
    if not members:
        return []
    windowed = _pids_with_visible_windows()
    spared_workers = _spared_interactive_browser_workers(job, members)
    return [
        pid
        for pid in members
        if pid not in windowed
        and pid not in spared_workers
        and _pe_is_gui(pid) is True
        and not _is_window_program(pid)
    ]


def _lower_pids_below_normal(pids: Sequence[int]) -> None:
    """Best-effort: lower detached headless browser workers to Below-Normal
    priority so CPU-bound software WebGL (SwiftShader) never starves the
    daemon loop or Electron shell."""
    if os.name != "nt" or not pids:
        return
    try:
        import psutil

        for pid in pids:
            with contextlib.suppress(Exception):
                proc = psutil.Process(int(pid))
                if proc.nice() == psutil.NORMAL_PRIORITY_CLASS:
                    proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:  # noqa: BLE001
        pass


def _process_ctime_from_handle(handle: int, k: _Kernel | None = None) -> "int | None":
    """64-bit Windows ``FILETIME`` creation timestamp for an open process
    *handle*, or ``None`` when unavailable."""
    kern = k if k is not None else _kernel()
    if kern is None or not handle or not hasattr(kern, "FILETIME"):
        return None
    try:
        c_t = kern.FILETIME()
        e_t = kern.FILETIME()
        k_t = kern.FILETIME()
        u_t = kern.FILETIME()
        ok = kern.k32.GetProcessTimes(
            handle,
            kern.ctypes.byref(c_t),
            kern.ctypes.byref(e_t),
            kern.ctypes.byref(k_t),
            kern.ctypes.byref(u_t),
        )
        if not ok:
            return None
        return (int(c_t.dwHighDateTime) << 32) | int(c_t.dwLowDateTime)
    except Exception:  # noqa: BLE001
        return None


def _process_ctime(pid: int) -> "int | None":
    """Creation-time identity token of *pid* (64-bit ``FILETIME`` on Windows,
    microsecond epoch on POSIX), or ``None`` when the process is gone or
    unreadable."""
    if not pid or int(pid) <= 0:
        return None
    k = _kernel()
    if k is not None:
        h = None
        try:
            h = k.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return None
            return _process_ctime_from_handle(h, k)
        except Exception:  # noqa: BLE001
            return None
        finally:
            if h:
                with contextlib.suppress(Exception):
                    k.k32.CloseHandle(h)
    try:
        import psutil

        return int(round(psutil.Process(int(pid)).create_time() * 1_000_000))
    except Exception:  # noqa: BLE001
        return None


def _process_image_name(pid: int, handle: int | None = None) -> str:
    """Best-effort executable basename for diagnostic survivor logging."""
    k = _kernel()
    if k is not None and handle and hasattr(k.k32, "QueryFullProcessImageNameW"):
        try:
            size = k.w.DWORD(32768)
            buf = k.ctypes.create_unicode_buffer(size.value)
            if k.k32.QueryFullProcessImageNameW(handle, 0, buf, k.ctypes.byref(size)) and buf.value:
                return os.path.basename(buf.value)
        except Exception:  # noqa: BLE001
            pass
    try:
        import psutil

        return os.path.basename(psutil.Process(int(pid)).name() or "") or "<unknown>"
    except Exception:  # noqa: BLE001
        return "<unknown>"


def _terminate_verified_pid(
    pid: int,
    *,
    expected_ctime: int | None = None,
    job: "_Job | None" = None,
    max_retries: int = CLEANUP_TERMINATE_RETRIES,
    wait_ms: int = CLEANUP_WAIT_STEP_MS,
) -> bool:
    """Terminate *pid* safely and verify actual exit with bounded retries.

    Protects against PID reuse by verifying ``expected_ctime`` (and *job*
    membership when given) on an open kernel process handle before signalling.
    Returns ``True`` when the original target process is confirmed gone (exited
    or its numeric PID was already recycled to a different process), and
    ``False`` if the target process survived all bounded termination retries."""
    target = int(pid or 0)
    if target <= 0 or target == os.getpid():
        return True
    if job is not None and isinstance(job, _Job):
        if job.closed:
            return True
        if target not in job.member_pids():
            return True
    attempts = max(1, int(max_retries))
    step_ms = max(1, int(wait_ms))
    k = _kernel()
    if k is not None:
        h = None
        try:
            h = k.k32.OpenProcess(
                _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE,
                False,
                target,
            )
            if not h:
                h = k.k32.OpenProcess(
                    _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION,
                    False,
                    target,
                )
            if not h:
                # Check whether the target is already gone vs alive with access denied.
                qh = None
                try:
                    qh = k.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, target)
                    if not qh:
                        return True
                    code = k.w.DWORD(0)
                    if not k.k32.GetExitCodeProcess(qh, k.ctypes.byref(code)) or int(code.value) != _STILL_ACTIVE:
                        return True
                    ctime = _process_ctime_from_handle(qh, k)
                    if expected_ctime is not None and ctime is not None and ctime != expected_ctime:
                        return True
                    if job is not None and isinstance(job, _Job) and target not in job.member_pids():
                        return True
                    img = _process_image_name(target, qh)
                    _log.warning(
                        "process pid=%d (%s) could not be opened for termination and remains active",
                        target,
                        img,
                    )
                    return False
                finally:
                    if qh:
                        with contextlib.suppress(Exception):
                            k.k32.CloseHandle(qh)

            # Open handle pins the kernel EPROCESS object: verify exit state,
            # CreationTime, and job membership before calling TerminateProcess.
            code = k.w.DWORD(0)
            if k.k32.GetExitCodeProcess(h, k.ctypes.byref(code)) and int(code.value) != _STILL_ACTIVE:
                return True
            ctime = _process_ctime_from_handle(h, k)
            if expected_ctime is not None and ctime is not None and ctime != expected_ctime:
                return True
            if job is not None and isinstance(job, _Job) and not job.closed and target not in job.member_pids():
                return True

            for _ in range(attempts):
                k.k32.TerminateProcess(h, 1)
                if hasattr(k.k32, "WaitForSingleObject"):
                    wres = k.k32.WaitForSingleObject(h, step_ms)
                    if int(wres) == _WAIT_OBJECT_0:
                        code = k.w.DWORD(0)
                        if not k.k32.GetExitCodeProcess(h, k.ctypes.byref(code)) or int(code.value) != _STILL_ACTIVE:
                            return True
                code = k.w.DWORD(0)
                if not k.k32.GetExitCodeProcess(h, k.ctypes.byref(code)) or int(code.value) != _STILL_ACTIVE:
                    return True

            code = k.w.DWORD(0)
            if not k.k32.GetExitCodeProcess(h, k.ctypes.byref(code)) or int(code.value) != _STILL_ACTIVE:
                return True
            img = _process_image_name(target, h)
            _log.warning(
                "process pid=%d (%s) survived %d termination attempts",
                target,
                img,
                attempts,
            )
            return False
        except Exception:  # noqa: BLE001
            return not pid_running(target)
        finally:
            if h:
                with contextlib.suppress(Exception):
                    k.k32.CloseHandle(h)

    # POSIX fallback: verify creation time via psutil, send SIGKILL with bounded
    # poll verification, and report if the process survives.
    try:
        import psutil

        for _ in range(attempts):
            cur_ct = _process_ctime(target)
            if cur_ct is None:
                return True
            if expected_ctime is not None and cur_ct != expected_ctime:
                return True
            try:
                proc_obj = psutil.Process(target)
                if proc_obj.status() == psutil.STATUS_ZOMBIE:
                    return True
            except psutil.NoSuchProcess:
                return True
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(target, signal.SIGKILL)
            deadline = time.monotonic() + (step_ms / 1000.0)
            while time.monotonic() < deadline:
                try:
                    proc_obj = psutil.Process(target)
                    if proc_obj.status() == psutil.STATUS_ZOMBIE:
                        return True
                    cur_ct = _process_ctime(target)
                    if cur_ct is None or (expected_ctime is not None and cur_ct != expected_ctime):
                        return True
                except psutil.NoSuchProcess:
                    return True
                time.sleep(0.01)
        try:
            proc_obj = psutil.Process(target)
            if proc_obj.status() == psutil.STATUS_ZOMBIE:
                return True
            cur_ct = _process_ctime(target)
            if cur_ct is not None and (expected_ctime is None or cur_ct == expected_ctime):
                _log.warning(
                    "process pid=%d (%s) survived %d SIGKILL attempts",
                    target,
                    _process_image_name(target),
                    attempts,
                )
                return False
        except psutil.NoSuchProcess:
            return True
    except Exception:  # noqa: BLE001
        pass
    return True


def _terminate_pid(pid: int) -> bool:
    return _terminate_verified_pid(pid, expected_ctime=_process_ctime(pid))


_DEFAULT_TERMINATE_PID = _terminate_pid


@dataclass(frozen=True)
class _HeadlessDrainOutcome:
    had_headless: bool = False
    timed_out: bool = False
    cancelled: bool = False
    terminated: bool = False
    terminated_pids: tuple[int, ...] = ()
    surviving_pids: tuple[int, ...] = ()
    reason: str = ""


def _drain_headless_browsers(
    proc: Any,
    started: float,
    timeout: float | None,
    cancelled: Callable[[], bool] | None,
) -> _HeadlessDrainOutcome:
    """Settle or stop detached headless browser trees left inside a finished
    command's job, returning an accurate execution/termination outcome.

    On Windows, ``msedge --headless=new --screenshot=...`` can exit 0 in the
    launcher stub before its background browser process writes the image — or,
    under SwiftShader software WebGL, leave multiple heavy browser trees
    burning CPU for minutes after the script returned. Give detached headless
    browser members up to :data:`HEADLESS_DRAIN_S` (clamped by *timeout*) at
    Below-Normal priority to finish cleanly, then forcibly terminate any still
    stuck with verified retries and propagate a non-zero / timeout / cancelled
    status so callers never mistake forced termination for clean completion.
    Non-browser background servers (``python``, ``node``) and real GUI windows
    are untouched."""
    job = _job_of(proc)
    if job is None or job.closed:
        return _HeadlessDrainOutcome()
    pending = _headless_browser_members(job)
    if not pending:
        return _HeadlessDrainOutcome()
    ctimes: dict[int, int] = {}
    for pid in pending:
        ct = _process_ctime(pid)
        if ct is not None:
            ctimes[pid] = ct
    _lower_pids_below_normal(pending)
    budget = float(HEADLESS_DRAIN_S)
    if timeout is not None:
        budget = min(budget, max(0.0, float(timeout) - (time.monotonic() - started)))
    deadline = time.monotonic() + budget
    was_cancelled = False
    while pending and time.monotonic() < deadline:
        if cancelled is not None and cancelled():
            was_cancelled = True
            break
        time.sleep(TREE_LOOK_S)
        pending = _headless_browser_members(job)
        for pid in pending:
            if pid not in ctimes:
                ct = _process_ctime(pid)
                if ct is not None:
                    ctimes[pid] = ct
        if pending:
            _lower_pids_below_normal(pending)
    was_cancelled = was_cancelled or bool(cancelled is not None and cancelled())
    remaining = _headless_browser_members(job)
    if not remaining:
        if was_cancelled:
            return _HeadlessDrainOutcome(
                had_headless=True,
                cancelled=True,
                reason="command cancelled while waiting for headless browser",
            )
        return _HeadlessDrainOutcome(had_headless=True)

    hit_call_timeout = bool(
        not was_cancelled
        and timeout is not None
        and (time.monotonic() - started) >= float(timeout)
    )
    killed_set: set[int] = set()
    survivor_set: set[int] = set()
    for _ in range(CLEANUP_TERMINATE_RETRIES):
        current = _headless_browser_members(job)
        if not current:
            survivor_set.clear()
            break
        next_survivors: set[int] = set()
        for pid in current:
            ct = ctimes.get(pid)
            if ct is None:
                ct = _process_ctime(pid)
                if ct is not None:
                    ctimes[pid] = ct
            killed_set.add(pid)
            if _terminate_pid is not _DEFAULT_TERMINATE_PID:
                ok = _terminate_pid(pid) is not False
            else:
                ok = _terminate_verified_pid(pid, expected_ctime=ct, job=job)
            if not ok:
                next_survivors.add(pid)
        survivor_set = next_survivors
        if not _headless_browser_members(job):
            survivor_set.clear()
            break
    for pid in _headless_browser_members(job):
        ct = ctimes.get(pid)
        cur_ct = _process_ctime(pid)
        if ct is None or cur_ct is None or cur_ct == ct:
            survivor_set.add(pid)
    if survivor_set:
        _log.warning(
            "headless browser cleanup finished with surviving processes: %s",
            sorted(survivor_set),
        )
    if was_cancelled:
        reason = "command cancelled before detached headless browser finished; browser forcibly terminated"
    elif hit_call_timeout:
        reason = (
            f"command timed out after {timeout}s while detached headless browser was still running; "
            "browser forcibly terminated"
        )
    else:
        reason = (
            f"detached headless browser did not finish within {HEADLESS_DRAIN_S:g}s after launcher "
            "exited and was forcibly terminated (incomplete execution)"
        )
    if survivor_set:
        reason += f"; surviving pids: {', '.join(str(p) for p in sorted(survivor_set))}"
    return _HeadlessDrainOutcome(
        had_headless=True,
        timed_out=hit_call_timeout,
        cancelled=was_cancelled,
        terminated=True,
        terminated_pids=tuple(sorted(killed_set)),
        surviving_pids=tuple(sorted(survivor_set)),
        reason=reason,
    )


def _windowless_members(job: _Job) -> list[int]:
    """The members of a keep-windows job that show the user nothing: no
    visible top-level window AND not a window program (sparing orphaned
    ``--type=...`` helpers of an active interactive browser session)."""
    members = job.member_pids()
    if not members:
        return []
    windowed = _pids_with_visible_windows()
    spared_workers = _spared_interactive_browser_workers(job, members)
    return [
        pid
        for pid in members
        if not (pid in windowed or pid in spared_workers or _is_window_program(pid))
    ]


def _sweep_windowless(job: _Job) -> list[int]:
    """Stop the members of a keep-windows job that show the user nothing.
    Verifies termination with bounded retries, protects against PID reuse, and
    reports surviving PIDs. Returns the pids stopped (the pins count them)."""
    initial = _windowless_members(job)
    if not initial:
        return []
    if _terminate_pid is not _DEFAULT_TERMINATE_PID or not isinstance(job, _Job):
        for pid in initial:
            _terminate_pid(pid)
        return initial
    stopped: list[int] = []
    seen: set[int] = set()
    ctimes: dict[int, int] = {}
    survivors: set[int] = set()
    for _ in range(CLEANUP_TERMINATE_RETRIES):
        current = _windowless_members(job)
        if not current:
            survivors.clear()
            break
        next_survivors: set[int] = set()
        for pid in current:
            if pid not in seen:
                seen.add(pid)
                stopped.append(pid)
            ct = ctimes.get(pid)
            if ct is None:
                ct = _process_ctime(pid)
                if ct is not None:
                    ctimes[pid] = ct
            if not _terminate_verified_pid(pid, expected_ctime=ct, job=job):
                next_survivors.add(pid)
        survivors = next_survivors
        if not _windowless_members(job):
            survivors.clear()
            break
    for pid in _windowless_members(job):
        ct = ctimes.get(pid)
        cur_ct = _process_ctime(pid)
        if ct is None or cur_ct is None or cur_ct == ct:
            survivors.add(pid)
    job.surviving_pids = tuple(sorted(survivors))  # type: ignore[attr-defined]
    if survivors:
        _log.warning("windowless process sweep left surviving processes: %s", sorted(survivors))
    return stopped


# --------------------------------------------------------------------------- #
# The keeper: what a keep-windows call that ENDED NORMALLY left running        #
# --------------------------------------------------------------------------- #

#: The session whose tool call is starting children right now (v1.333.0):
#: the agent session id, "chat" for chat, "" when the caller named none.
#: Set by the tool around the call (:func:`owned_by`); a spawn records it.
_OWNER: ContextVar[str] = ContextVar("ij_proc_owner", default="")

#: How many kept jobs may wait for their session to end. Past it the OLDEST
#: is stopped (its windowless members) and closed, so a session that never
#: ends ("chat", a run whose end nobody reports) cannot grow this forever.
KEPT_JOBS_MAX = 64

_KEPT: list[tuple[str, _Job]] = []
_KEPT_LOCK = threading.Lock()


@contextlib.contextmanager
def owned_by(session_id: str | None) -> Iterator[None]:
    """Children started inside this block belong to ``session_id``: what a
    keep-windows call leaves running is stopped when :func:`end_session`
    is called for it. Reaches worker threads (``asyncio.to_thread`` copies
    the context)."""
    token = _OWNER.set(str(session_id or ""))
    try:
        yield
    finally:
        _OWNER.reset(token)


def _keep(owner: str, job: _Job) -> None:
    evicted: list[_Job] = []
    with _KEPT_LOCK:
        job.kept = True
        _KEPT.append((owner, job))
        while len(_KEPT) > KEPT_JOBS_MAX:
            evicted.append(_KEPT.pop(0)[1])
    for old in evicted:
        _end_kept(old)


def _end_kept(job: _Job) -> list[int]:
    try:
        return _sweep_windowless(job)
    finally:
        job.close()


def kept_jobs(session_id: str | None = None) -> int:
    """How many kept jobs wait (for one session, or in all)."""
    with _KEPT_LOCK:
        return sum(1 for owner, _ in _KEPT if session_id is None or owner == session_id)


def kept_running(session_id: str) -> int:
    """How many of ``session_id``'s kept jobs still have a WINDOWLESS member
    running (v1.404.0, the Session tab: a command that left a program running,
    such as ``npm run dev &``) — exactly what :func:`end_session` will stop.
    A window the user now has (an editor, a browser) is spared there and is
    not counted here. Never raises."""
    with _KEPT_LOCK:
        mine = [job for owner, job in _KEPT if owner == session_id]
    count = 0
    for job in mine:
        try:
            if _windowless_members(job):
                count += 1
        except Exception:  # noqa: BLE001 — a status read never fails
            pass
    return count


#: Callbacks run by :func:`end_session` (with the session id) and
#: :func:`end_all` (with ``None`` = every session), v1.364.0. A module that
#: keeps its OWN long-lived children per session (the IJ harness's
#: ``process_start``, ``harness/process.py``) registers one, so the run's end
#: stops them through the one door the runtime already calls — never a second
#: "run ended" hook in the runtime. Each returns the pids it stopped.
_END_HOOKS: list[Callable[[str | None], list[int]]] = []
_END_HOOKS_LOCK = threading.Lock()


def add_end_hook(hook: Callable[[str | None], list[int]]) -> None:
    """Run ``hook(session_id)`` from :func:`end_session` and ``hook(None)``
    from :func:`end_all`. Registering the same callable twice is a no-op."""
    with _END_HOOKS_LOCK:
        if hook not in _END_HOOKS:
            _END_HOOKS.append(hook)


def _run_end_hooks(session_id: str | None) -> list[int]:
    with _END_HOOKS_LOCK:
        hooks = list(_END_HOOKS)
    stopped: list[int] = []
    for hook in hooks:
        try:
            stopped += list(hook(session_id) or [])
        except Exception:  # noqa: BLE001 — one hook never stops the rest
            pass
    return stopped


def end_session(session_id: str) -> list[int]:
    """The session's run is over: stop the windowless members of every job
    its keep-windows calls left running (a window the user now has is
    spared), and close those jobs. Returns the pids stopped. Cheap when the
    session kept nothing; never raises."""
    with _KEPT_LOCK:
        mine = [job for owner, job in _KEPT if owner == session_id]
        _KEPT[:] = [(owner, job) for owner, job in _KEPT if owner != session_id]
    stopped: list[int] = []
    for job in mine:
        try:
            stopped += _end_kept(job)
        except Exception:  # noqa: BLE001 — one job never stops the rest
            pass
    stopped += _run_end_hooks(session_id)
    return stopped


def end_kept_where(owner_matches: Callable[[str], bool]) -> list[int]:
    """29-b: stop the windowless members of the kept jobs whose owner
    ``owner_matches`` (what a finished command left running on this PC), and
    close those jobs — :func:`end_session`'s first half, without its end
    hooks (a session sealed mid-way keeps its room). Never raises."""
    with _KEPT_LOCK:
        mine = [job for owner, job in _KEPT if _matches(owner_matches, owner)]
        _KEPT[:] = [(owner, job) for owner, job in _KEPT if not any(job is m for m in mine)]
    stopped: list[int] = []
    for job in mine:
        try:
            stopped += _end_kept(job)
        except Exception:  # noqa: BLE001 — one job never stops the rest
            pass
    return stopped


def _matches(test: Callable[[str], bool], owner: str) -> bool:
    try:
        return bool(test(owner))
    except Exception:  # noqa: BLE001
        return False


def end_all() -> list[int]:
    """Daemon shutdown: :func:`end_session` for every session at once."""
    with _KEPT_LOCK:
        jobs = [job for _, job in _KEPT]
        _KEPT.clear()
    stopped: list[int] = []
    for job in jobs:
        try:
            stopped += _end_kept(job)
        except Exception:  # noqa: BLE001
            pass
    stopped += _run_end_hooks(None)
    return stopped


def _job_of(proc: Any) -> "_Job | None":
    return getattr(proc, "_ij_job", None)


#: OpenProcess rights :func:`adopt` needs to put a process in a job.
_PROCESS_SET_QUOTA = 0x0100


def adopt(pid: int, *, background: bool | None = None) -> "_Job | None":
    """Put a child that a LIBRARY started (not this door) in its own
    kill-on-close Job, and hand the job back (v1.376.0, the IJ harness's
    agent browser). ``None`` off Windows or when the job cannot be made or
    the process cannot be assigned — the caller then keeps its own kill path.

    Only safe for a child that has not started anything yet: a process
    assigned AFTER it ran keeps outside the job whatever it had already
    started (assignment never adopts existing children — the v1.346.1
    lesson). Playwright's driver is such a child: it starts nothing until it
    is asked to launch the browser, and the caller adopts it before asking.
    What it starts afterwards is born inside the job (measured with Edge:
    the driver, the browser and its gpu, network, storage, renderer and
    crash-reporter processes all members), so ``terminate()`` — or the
    daemon dying for any reason, which closes the job's only handle — ends
    them. A process that something ELSE starts on a member's behalf is not
    (Edge's ``identity_helper.exe``, measured in the v1.376.0 review): the
    caller keeps its own list for those. The caller owns the job:
    ``terminate()`` then ``close()``."""
    k = _kernel()
    if k is None or not pid:
        return None
    bg = in_background_lane() if background is None else bool(background)
    job = _Job.create(kill_on_close=True, below_normal=bg)
    if job is None:
        return None
    try:
        handle = k.k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
    except Exception:  # noqa: BLE001
        handle = None
    if not handle:
        job.close()
        return None
    try:
        assigned = job.assign(int(handle))
    finally:
        try:
            k.k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass
    if not assigned:
        job.close()
        return None
    return job


_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4  # JOBOBJECTINFOCLASS
#: Every JOB_OBJECT_UILIMIT_* bit: no clipboard (read or write), no handles
#: to windows outside the job, no desktop switch, no display or system
#: settings, no global atoms, no log-off or shutdown.
_JOB_OBJECT_UILIMIT_ALL = 0x000000FF


def restrict(
    proc: Any,
    *,
    no_new_processes: bool = True,
    memory_bytes: int = 0,
    no_desktop: bool = True,
) -> dict[str, bool]:
    """Tighten the Job of a child :func:`spawn` started, AFTER it is up
    (v1.470.0, the isolated tool-script worker). Windows enforces these, not
    the child: they hold even against code that defeats the child's own
    checks.

    * ``no_new_processes`` — the job may hold no more processes than it holds
      now, so nothing inside can start another program. Set once the child
      has answered: a launcher (a virtual environment's ``python.exe``) has by
      then started the interpreter it stands in for, and both are counted.
    * ``memory_bytes`` — a ceiling on each member's committed memory (0 =
      none); past it an allocation fails inside the child.
    * ``no_desktop`` — no clipboard, no windows of other programs, no display
      or system settings.

    Returns which of the three took. All False off Windows, for a child with
    no job (a test double, a job that could not be made) or when the kernel
    refuses: the caller says so and relies on the child's own checks."""
    done = {"no_new_processes": False, "memory": False, "no_desktop": False}
    k = _kernel()
    job = _job_of(proc)
    if k is None or job is None or job.closed:
        return done
    try:
        with job._lock:
            if job.closed:
                return done
            info = k.EXTENDED()
            ok = k.k32.QueryInformationJobObject(
                job.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                k.ctypes.byref(info), k.ctypes.sizeof(info), None,
            )
            if ok:
                flags = int(info.BasicLimitInformation.LimitFlags)
                want_procs = want_mem = False
                if no_new_processes:
                    buf = k.PIDS()
                    counted = k.k32.QueryInformationJobObject(
                        job.handle, _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                        k.ctypes.byref(buf), k.ctypes.sizeof(buf), None,
                    )
                    members = int(buf.NumberOfAssignedProcesses) if counted else 0
                    if members > 0:
                        flags |= _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                        info.BasicLimitInformation.ActiveProcessLimit = members
                        want_procs = True
                if memory_bytes > 0:
                    flags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                    info.ProcessMemoryLimit = int(memory_bytes)
                    want_mem = True
                info.BasicLimitInformation.LimitFlags = flags
                if (want_procs or want_mem) and k.k32.SetInformationJobObject(
                    job.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    k.ctypes.byref(info), k.ctypes.sizeof(info),
                ):
                    done["no_new_processes"] = want_procs
                    done["memory"] = want_mem
            if no_desktop:
                ui = k.w.DWORD(_JOB_OBJECT_UILIMIT_ALL)
                done["no_desktop"] = bool(k.k32.SetInformationJobObject(
                    job.handle, _JOB_OBJECT_BASIC_UI_RESTRICTIONS,
                    k.ctypes.byref(ui), k.ctypes.sizeof(ui),
                ))
    except Exception:  # noqa: BLE001 — never raises into the spawn path
        return done
    return done


def _stamp_proc_ctime(proc: Any) -> Any:
    """Record creation-time identity on *proc* so fallback PID kills never hit a
    recycled PID."""
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        with contextlib.suppress(Exception):
            ct = _process_ctime(pid)
            if ct is not None:
                proc._ij_ctime = ct  # type: ignore[attr-defined]
    return proc


def spawn(
    argv: Sequence[str] | str,
    *,
    background: bool | None = None,
    no_window: bool = True,
    keep_windows: bool = False,
    breakaway_ok: bool = True,
    outlives_daemon: bool = False,
    low_integrity: bool = False,
    **popen_kw: Any,
) -> subprocess.Popen:
    """Start a child for a caller that streams its pipes itself.

    ``low_integrity`` (29-f, THE FENCE): the child's token is lowered to Low
    integrity while it is still suspended (:func:`_lower_integrity`, read
    back), it goes into a Job that lets NO member leave (``breakaway_ok``
    forced False), and only then does it run; everything it starts is Low and
    in that Job too. Every step must hold: anything that does not raises
    :class:`FenceRefused` with the child killed before its first instruction
    — never the plain retry below, never a start outside the fence. Off
    Windows it always refuses.

    ``outlives_daemon`` (H-23, Iron-Proxy's child): a job WITHOUT
    kill-on-close, so a daemon that dies leaves it running for the next
    daemon to re-adopt, while :func:`kill_tree` still ends every member at
    once and :func:`release` only closes the handle.

    Same contract as ``subprocess.Popen(argv, **popen_kw)`` plus, on Windows:
    ``CREATE_NO_WINDOW`` (unless ``no_window=False`` — the shell and script
    tools keep the console behaviour they always had), below-normal priority
    in the background lane, and its own Job (see the module docstring). POSIX:
    its own session, so :func:`kill_tree`'s ``killpg`` reaches the tree. The
    caller owns the handle and ends it with :func:`kill_tree` and
    :func:`release` (an unreleased job is released when the Popen object is
    collected).

    ``breakaway_ok`` (v1.386.0): False makes a Job that lets NO member leave.
    Git for Windows' bash needs it: the MSYS2 runtime starts every Windows
    program (``python``, ``node``) with ``CREATE_BREAKAWAY_FROM_JOB`` whenever
    the job allows it — measured: in a ``BREAKAWAY_OK`` job a bash command's
    ``python`` was not a member and outlived the tree kill; without it MSYS
    adds no such flag and every member dies with the job. The cost: a program
    a bash command starts that ASKS to leave its job fails to start."""
    bg = in_background_lane() if background is None else bool(background)
    windows = sys.platform == "win32"
    if low_integrity:
        return _spawn_fenced(argv, bg=bg, no_window=no_window, keep_windows=keep_windows, popen_kw=popen_kw)
    if not windows:
        own_session = bool(popen_kw.setdefault("start_new_session", True))
        proc = subprocess.Popen(argv, **popen_kw)  # noqa: S603 — callers own argv
        if own_session:
            pid = getattr(proc, "pid", None)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                with contextlib.suppress(AttributeError, TypeError):
                    proc._ij_pgid = pid  # type: ignore[attr-defined]
                    proc._ij_pgid_from_spawn = True  # type: ignore[attr-defined]
        return proc
    flags = int(popen_kw.pop("creationflags", 0) or 0) | priority_flags(bg)
    if no_window:
        flags |= CREATE_NO_WINDOW
    job = _Job.create(kill_on_close=not (keep_windows or outlives_daemon), below_normal=bg, breakaway_ok=breakaway_ok)
    if job is not None and outlives_daemon:
        job.outlives = True
    try:
        proc = subprocess.Popen(  # noqa: S603 — callers own argv
            argv, creationflags=flags | (CREATE_SUSPENDED if job else 0), **popen_kw
        )
    except BaseException:
        if job is not None:
            job.close()
        raise
    _stamp_proc_ctime(proc)
    if job is None:
        return proc
    handle = getattr(proc, "_handle", None)
    if handle is None:  # a test double: nothing was created suspended
        job.close()
        return proc
    assigned = job.assign(int(handle))
    if not _resume(int(handle)):
        # It never ran an instruction, so stopping it is free; start it plainly
        # (no job) rather than leave a suspended child behind.
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        job.close()
        return _stamp_proc_ctime(subprocess.Popen(argv, creationflags=flags, **popen_kw))  # noqa: S603
    if not assigned:
        job.close()
        return proc
    proc._ij_job = job  # type: ignore[attr-defined]
    proc._ij_owner = _OWNER.get()  # type: ignore[attr-defined]
    proc._ij_job_release = weakref.finalize(proc, job.close)  # type: ignore[attr-defined]
    return proc


def _spawn_fenced(argv: Sequence[str] | str, *, bg: bool, no_window: bool, keep_windows: bool,
                  popen_kw: dict[str, Any]) -> subprocess.Popen:
    """:func:`spawn` with ``low_integrity`` (29-f). Raises
    :class:`FenceRefused`; never starts anything outside the fence."""
    if sys.platform != "win32":
        raise FenceRefused("the fence exists only on Windows")
    flags = int(popen_kw.pop("creationflags", 0) or 0) | priority_flags(bg)
    if no_window:
        flags |= CREATE_NO_WINDOW
    # A job that lets no member leave: a program that asks to leave fails to
    # start instead of running outside the fence's Job (it is still Low).
    # ALWAYS kill-on-close, whatever ``keep_windows`` says: a fenced program
    # never outlives its Job, so every fenced program alive is a member of a
    # Job this daemon holds (:func:`fenced_pids`; the daemon refuses their
    # calls, ``core/fence_callers``), and a daemon that dies ends them all.
    del keep_windows
    job = _Job.create(kill_on_close=True, below_normal=bg, breakaway_ok=False)
    if job is None:
        raise FenceRefused("Windows did not set up the fence for the program")
    try:
        proc = subprocess.Popen(  # noqa: S603 — callers own argv
            argv, creationflags=flags | CREATE_SUSPENDED, **popen_kw
        )
    except BaseException:
        job.close()
        raise
    handle = getattr(proc, "_handle", None)

    def _refuse(why: str) -> FenceRefused:
        # It never ran an instruction: killing it is free and loses nothing.
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        job.close()
        return FenceRefused(why)

    if handle is None:
        raise _refuse("the program was not started suspended, so it could not be fenced")
    if not _lower_integrity(int(handle)):
        raise _refuse("Windows did not lower the program to the fence's level")
    if not job.assign(int(handle)):
        raise _refuse("Windows did not put the program inside the fence")
    # Counted as fenced BEFORE it runs one instruction (review 2): from here
    # on ``fence_active`` and ``fenced_pids`` include it, so a request it
    # sends the moment it resumes is already refused. A refusal after this
    # closes the Job, which then only starts the grace.
    _note_fence_job(job)
    if not _resume(int(handle)):
        raise _refuse("the fenced program could not be started")
    _stamp_proc_ctime(proc)
    proc._ij_job = job  # type: ignore[attr-defined]
    proc._ij_owner = _OWNER.get()  # type: ignore[attr-defined]
    proc._ij_job_release = weakref.finalize(proc, job.close)  # type: ignore[attr-defined]
    proc._ij_fenced = True  # type: ignore[attr-defined]
    return proc


# --------------------------------------------------------------------------- #
# 29-f: which programs are fenced right now (the daemon refuses their calls)   #
# --------------------------------------------------------------------------- #

_FENCE_JOBS_LOCK = threading.Lock()
_FENCE_JOBS: "list[_Job]" = []
#: When the last fence Job was seen closed (``time.monotonic``), or None.
_FENCE_LAST_CLOSED: "list[float | None]" = [None]
#: How long after the last fenced program ended the daemon still checks its
#: callers: a request a fenced program sent just before its Job closed can
#: arrive after (its connection then has no owner, and is refused).
FENCE_GRACE_S = 30.0


_TRIAL = threading.local()


@contextlib.contextmanager
def fence_trial() -> Iterator[None]:
    """29-f: the fence's own measured trial (``sandbox/fence.self_check``)
    runs its FIXED small programs inside this: they count as fenced while
    they run (its step that asks the daemon's rule needs that), but their
    end starts no grace — no model chose what they do."""
    before = getattr(_TRIAL, "on", False)
    _TRIAL.on = True
    try:
        yield
    finally:
        _TRIAL.on = before


def _note_fence_job(job: _Job) -> None:
    job.trial = bool(getattr(_TRIAL, "on", False))  # type: ignore[attr-defined]
    with _FENCE_JOBS_LOCK:
        _FENCE_JOBS.append(job)


def _open_fence_jobs(now: float) -> "list[_Job]":
    """The fence Jobs still open (closed ones are dropped; one that was not
    the trial's stamps the grace)."""
    with _FENCE_JOBS_LOCK:
        alive = [j for j in _FENCE_JOBS if not j.closed]
        if any(j.closed and not getattr(j, "trial", False) for j in _FENCE_JOBS):
            _FENCE_LAST_CLOSED[0] = now
        if len(alive) != len(_FENCE_JOBS):
            _FENCE_JOBS[:] = alive
        return list(alive)


def reset_fence_for_tests() -> None:
    """Forget every fence Job (they are closed by then) and the grace."""
    with _FENCE_JOBS_LOCK:
        _FENCE_JOBS.clear()
        _FENCE_LAST_CLOSED[0] = None


def fence_active(*, now: "float | None" = None) -> bool:
    """29-f: is a fenced program running, or did the last one end less than
    :data:`FENCE_GRACE_S` ago? While it is not, no caller can be fenced (a
    fenced program never outlives its Job, and its Job never outlives this
    daemon). Never raises."""
    t = time.monotonic() if now is None else now
    if _open_fence_jobs(t):
        return True
    with _FENCE_JOBS_LOCK:
        last = _FENCE_LAST_CLOSED[0]
    return last is not None and t - last < FENCE_GRACE_S


def fenced_pids() -> set[int]:
    """29-f: every process inside a fence Job this daemon holds (what a
    fenced program started included: no member may leave). Never raises."""
    out: set[int] = set()
    for job in _open_fence_jobs(time.monotonic()):
        try:
            out.update(int(p) for p in job.member_pids())
        except Exception:  # noqa: BLE001
            continue
    return out


def pid_running(pid: int) -> bool:
    """29-f: is a process with this id running right now? Off Windows, or
    when it cannot be told, False. Never raises."""
    k = _kernel()
    if k is None or not pid:
        return False
    handle = None
    try:
        handle = k.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        code = k.w.DWORD(0)
        if not k.k32.GetExitCodeProcess(handle, k.ctypes.byref(code)):
            return False
        return int(code.value) == 259  # STILL_ACTIVE
    except Exception:  # noqa: BLE001
        return False
    finally:
        if handle:
            try:
                k.k32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass


def release(proc: Any, *, stop_windowless: bool = False) -> None:
    """The child's call is over. Kill-on-close job: closing it ends every
    member still running (nothing the call started outlives the call).

    Keep-windows job: with ``stop_windowless`` (the call timed out, was
    cancelled or raised) the members that show nothing are stopped now and
    the job closed. A call that ENDED NORMALLY keeps what it left running:
    when a windowless member is still alive the job goes to the keeper
    under the session that ran it (:func:`end_session`); else it closes."""
    job = _job_of(proc)
    if job is None or job.closed or getattr(job, "kept", False):
        return  # a second release of a kept job must not keep it twice
    fin = getattr(proc, "_ij_job_release", None)
    if not job.kill_on_close and not getattr(job, "outlives", False):
        if stop_windowless:
            _sweep_windowless(job)
        elif _windowless_members(job):
            # The keeper owns the handle now: the Popen object is collected
            # long before the session ends, and its finalizer must not close
            # the job under the keeper.
            if fin is not None:
                fin.detach()
            _keep(getattr(proc, "_ij_owner", ""), job)
            return
    if fin is not None:
        fin()
    else:
        job.close()


def _plain_tree_kill(proc: Any) -> None:
    """The pre-job tree kill (v1.228.0, RT3): ``taskkill /T /F`` walks the
    PID tree on Windows; POSIX children were started in their own session,
    so the whole group is one ``killpg`` away. Then ``proc.kill()`` so the
    drain after it can never hang on a live direct child."""
    try:
        if os.name == "nt":
            proc_pid = getattr(proc, "pid", None)
            expected_ct = getattr(proc, "_ij_ctime", None)
            already_done = False
            try:
                if hasattr(proc, "poll"):
                    already_done = proc.poll() is not None
            except Exception:  # noqa: BLE001
                already_done = False
            reused = False
            if expected_ct is not None and isinstance(proc_pid, int) and proc_pid > 0:
                cur_ct = _process_ctime(proc_pid)
                if cur_ct is not None and cur_ct != expected_ct:
                    reused = True
            if not reused and not (already_done and getattr(proc, "_handle", None) is None):
                windir = os.environ.get("SystemRoot", r"C:\Windows")
                taskkill = os.path.join(windir, "System32", "taskkill.exe")
                if not os.path.exists(taskkill):
                    taskkill = "taskkill"
                subprocess.run(
                    [taskkill, "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=15,
                    creationflags=CREATE_NO_WINDOW,
                )
        else:
            def _own_pgid(*, allow_getpgid: bool) -> int | None:
                if hasattr(os, "getpgrp"):
                    try:
                        return os.getpgrp()
                    except OSError:
                        pass
                if allow_getpgid and hasattr(os, "getpgid"):
                    try:
                        return os.getpgid(0)
                    except OSError:
                        return None
                return None

            raw_pgid = getattr(proc, "_ij_pgid", None)
            stamped = isinstance(raw_pgid, int) and not isinstance(raw_pgid, bool)
            pgid: int | None = raw_pgid if stamped else None
            if pgid == 0:
                pass  # C7-C1: process group already confirmed empty (ESRCH)
            else:
                if pgid is None:
                    pgid = os.getpgid(proc.pid)
                    own_pgid = _own_pgid(allow_getpgid=True)
                    # C8-C8: never SIGKILL our own process group or a group the
                    # child does not lead when `_ij_pgid` was not stamped by spawn().
                    proc_pid = getattr(proc, "pid", None)
                    safe_to_killpg = (
                        isinstance(pgid, int)
                        and not isinstance(pgid, bool)
                        and pgid > 0
                        and pgid == proc_pid
                        and own_pgid is not None
                        and pgid != own_pgid
                    )
                else:
                    # On real POSIX, os.getpgrp() is always present (and never
                    # invokes os.getpgid, preserving C7-C1's reaped-PID pin).
                    # For non-spawn-stamped handles (e.g. manual/synthetic tests
                    # where only os.getpgid is provided), also fall back to
                    # os.getpgid(0) so own-pgid self-SIGKILL is still blocked.
                    from_spawn = getattr(proc, "_ij_pgid_from_spawn", False) is True
                    own_pgid = _own_pgid(allow_getpgid=not from_spawn)
                    safe_to_killpg = (
                        pgid > 0
                        and pgid != os.getpid()
                        and (own_pgid is None or pgid != own_pgid)
                    )
                if safe_to_killpg:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        if stamped:
                            with contextlib.suppress(AttributeError, TypeError):
                                proc._ij_pgid = 0  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — fall through to the plain kill
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001 — already gone
        pass


def kill_tree(proc: Any) -> None:
    """Kill ``proc`` AND everything it started. Never raises.

    A child from :func:`spawn` with a kill-on-close job: ``TerminateJobObject``
    — every member at once, including one that re-parented itself away from
    the PID tree; so does an ``outlives_daemon`` job (H-23, Iron-Proxy's
    child). A keep-windows job: only the members that show the user nothing
    (see :func:`_sweep_windowless`). Anything else (no job, a job that could
    not be made): the plain tree kill."""
    job = _job_of(proc)
    if job is not None and not job.closed:
        if not job.kill_on_close and not getattr(job, "outlives", False):
            _sweep_windowless(job)
            return
        if job.terminate():
            try:
                proc.kill()
            except Exception:  # noqa: BLE001 — the job already ended it
                pass
            if isinstance(job, _Job):
                for _ in range(CLEANUP_TERMINATE_RETRIES):
                    rem = job.member_pids()
                    if not rem:
                        break
                    time.sleep(0.02)
                    if job.member_pids():
                        job.terminate()
                survivors = job.member_pids()
                if survivors:
                    _log.warning("job.terminate left surviving member pids: %s", survivors)
            return
    if job is not None and job.closed:
        try:
            if proc.poll() is not None:
                return  # finished and released: its pid may be someone else's
        except Exception:  # noqa: BLE001
            pass
    _plain_tree_kill(proc)


def run(
    argv: Sequence[str] | str,
    *,
    timeout: float | None,
    input: bytes | None = None,
    cwd: Any = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
    background: bool | None = None,
    no_window: bool = True,
    keep_windows: bool = False,
    drain_timeout: float = DRAIN_TIMEOUT_S,
    on_spawn: Callable[[Any], bool] | None = None,
    cancelled: Callable[[], bool] | None = None,
    startupinfo: Any = None,
    breakaway_ok: bool = True,
    wait_tree: bool = False,
    low_integrity: bool = False,
) -> Result:
    """Blocking: run a child to completion with a REAL bound, output as bytes.

    ``wait_tree`` (v1.463.0): the call is over when everything the child
    STARTED has ended too, not when the child itself has. Measured on this PC
    with Edge 157: ``msedge --headless=new --screenshot=...`` returns in
    0.05 s with exit 0 and the browser it started writes the picture half a
    second later - but closing the job on return ended that browser first, so
    no picture was ever written. The wait shares the call's one ``timeout``;
    past it the tree is killed and the result says ``timed_out``. Without a
    job (not Windows, or the job could not be made) there is nothing to wait
    on and the call returns as before.

    ``stdin`` is ``input`` when given, else DEVNULL (the packaged daemon's
    own stdin is a pipe nobody writes; an inherited one parked every
    prompting child for its whole timeout). On a timeout the TREE is killed
    and the pipes drained for at most ``drain_timeout``; the result says
    ``timed_out`` (``Result.check_timeout`` re-raises it as
    ``TimeoutExpired`` for callers that caught that). ``OSError`` from the
    spawn itself (a missing program) propagates. ``on_spawn(proc)`` and
    ``cancelled()`` are the :func:`run_async` seams: the first publishes the
    handle and answers whether the caller was already cancelled, the second
    tells a call the await gave up on (its child ended by that kill, not on
    its own) from one that finished, so a keep-windows job is swept rather
    than kept. ``startupinfo`` (v1.386.0): handed to ``Popen`` only when
    given (Git's bash gets the hidden console ``shell=True`` gives cmd.exe).
    ``breakaway_ok``: :func:`spawn`'s (False for Git's bash)."""
    proc = spawn(
        argv,
        background=background,
        no_window=no_window,
        keep_windows=keep_windows,
        **({} if breakaway_ok else {"breakaway_ok": False}),
        # 29-f: the fence (raises FenceRefused; nothing runs outside it).
        **({"low_integrity": True} if low_integrity else {}),
        shell=shell,
        cwd=None if cwd is None else str(cwd),
        env=env,
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **({"startupinfo": startupinfo} if startupinfo is not None else {}),
    )
    ended_early = True  # a timeout, a cancel or an error: stop what it left
    started = time.monotonic()
    try:
        if on_spawn is not None and on_spawn(proc):
            kill_tree(proc)
            _bounded_drain(proc, drain_timeout)
            return Result(-1, b"", b"", cancelled=True, args=argv, timeout=timeout)
        # v1.392.0: inside a coding session's turn the output is read piece
        # by piece, each piece a progress mark (core/progress — a command that
        # keeps printing is never a stall). Nothing listens anywhere else, and
        # there the call is exactly what it was.
        moving = _progress.current() if input is None else None
        try:
            if moving is not None:
                out, err, timed_out = _communicate_moving(proc, timeout, drain_timeout, moving)
                if timed_out:
                    code = proc.returncode if proc.returncode not in (None, 0) else -1
                    return Result(
                        code, out, err, timed_out=True, args=argv, timeout=timeout, terminated=True
                    )
            else:
                out, err = proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            out, err = _bounded_drain(proc, drain_timeout)
            code = proc.returncode if proc.returncode not in (None, 0) else -1
            return Result(code, out, err, timed_out=True, args=argv, timeout=timeout, terminated=True)
        except BaseException:
            kill_tree(proc)
            raise
        if wait_tree and not _tree_ended(proc, started, timeout, cancelled):
            kill_tree(proc)
            code = proc.returncode if proc.returncode not in (None, 0) else -1
            return Result(
                code, out or b"", err or b"", timed_out=True, args=argv, timeout=timeout, terminated=True
            )
        ended_early = bool(cancelled is not None and cancelled())
        if not ended_early and not wait_tree:
            drain = _drain_headless_browsers(proc, started, timeout, cancelled)
            if drain.cancelled or drain.timed_out:
                ended_early = True
            if drain.timed_out or drain.cancelled or drain.terminated:
                err_bytes = err or b""
                note = drain.reason.encode("utf-8", "replace")
                if note and note not in err_bytes:
                    sep = b"" if (not err_bytes or err_bytes.endswith(b"\n")) else b"\n"
                    err_bytes = err_bytes + sep + note + b"\n"
                rc = proc.returncode if proc.returncode not in (None, 0) else -1
                return Result(
                    rc,
                    out or b"",
                    err_bytes,
                    timed_out=drain.timed_out,
                    cancelled=drain.cancelled,
                    args=argv,
                    timeout=timeout,
                    terminated=drain.terminated,
                    surviving_pids=drain.surviving_pids,
                )
            ended_early = bool(cancelled is not None and cancelled())
        if ended_early:
            rc = proc.returncode if proc.returncode not in (None, 0) else -1
            return Result(rc, out or b"", err or b"", cancelled=True, args=argv, timeout=timeout)
        return Result(proc.returncode, out or b"", err or b"", args=argv, timeout=timeout)
    finally:
        release(proc, stop_windowless=ended_early)


#: How often :func:`_tree_ended` looks at the job's members.
TREE_LOOK_S = 0.05


def _tree_ended(proc: Any, started: float, timeout: float | None,
                cancelled: Callable[[], bool] | None) -> bool:
    """Wait until nothing ``proc`` started is still running. False when the
    call's ``timeout`` ran out first. A cancelled call stops waiting at once
    (its tree is killed by whoever cancelled it)."""
    job = _job_of(proc)
    if job is None or job.closed:
        return True
    while job.member_pids():
        if cancelled is not None and cancelled():
            return True
        if timeout is not None and time.monotonic() - started >= timeout:
            return False
        time.sleep(TREE_LOOK_S)
    return True


#: v1.392.0: how often a command writing to FILES is looked at for new output
#: (``run_to_files`` inside a watched turn).
MOVING_LOOK_S = 1.0


def _communicate_moving(
    proc: Any, timeout: float | None, drain_timeout: float, fn: Callable[[], None],
) -> tuple[bytes, bytes, bool]:
    """``proc.communicate(timeout=timeout)`` for a child with no stdin to
    feed, reading each pipe PIECE BY PIECE on a thread of its own so every
    piece calls ``fn`` (v1.392.0, ``core/progress``). The same bound as
    ``communicate``: the child AND its pipes must be done within ``timeout``
    (a background job still holding a pipe counts, as it always did), else
    the tree is killed and the pipes drained for at most ``drain_timeout``.
    ``(out, err, timed_out)``."""
    mark = _progress.safe(fn)
    sinks: dict[str, list[bytes]] = {"out": [], "err": []}

    def _read(fh: Any, sink: list[bytes]) -> None:
        if fh is None:
            return
        read1 = getattr(fh, "read1", None)
        try:
            while True:
                data = read1(65536) if read1 is not None else fh.read(4096)
                if not data:
                    return
                sink.append(data)
                mark()
        except (OSError, ValueError):
            return

    readers = [
        threading.Thread(target=_read, args=(proc.stdout, sinks["out"]), name="ij-proc-out", daemon=True),
        threading.Thread(target=_read, args=(proc.stderr, sinks["err"]), name="ij-proc-err", daemon=True),
    ]
    for t in readers:
        t.start()
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    timed_out = False
    try:
        proc.wait(timeout=timeout)
        for t in readers:
            t.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                raise subprocess.TimeoutExpired(getattr(proc, "args", ""), timeout or 0)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)
        _bounded_wait(proc, drain_timeout)
        end = time.monotonic() + drain_timeout
        for t in readers:
            t.join(max(0.0, end - time.monotonic()))
    if not any(t.is_alive() for t in readers):
        for fh in (proc.stdout, proc.stderr):
            with contextlib.suppress(Exception):
                if fh is not None:
                    fh.close()
    return b"".join(sinks["out"]), b"".join(sinks["err"]), timed_out


def _wait_moving(proc: Any, timeout: float | None, fds: Sequence[int], fn: Callable[[], None]) -> None:
    """``proc.wait(timeout=timeout)`` for a child writing to FILES, looking
    at their sizes every :data:`MOVING_LOOK_S`: a file that grew calls ``fn``
    (v1.392.0, ``core/progress``). Raises ``TimeoutExpired`` at the deadline
    like ``wait``."""
    mark = _progress.safe(fn)

    def _sizes() -> list[int]:
        out = []
        for fd in fds:
            try:
                out.append(os.fstat(fd).st_size)
            except OSError:
                out.append(-1)
        return out

    seen = _sizes()
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    while True:
        step = MOVING_LOOK_S
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(getattr(proc, "args", ""), timeout or 0)
            step = min(step, left)
        try:
            proc.wait(timeout=step)
            return
        except subprocess.TimeoutExpired:
            now = _sizes()
            if now != seen:
                seen = now
                mark()


def _capture_file(kind: str) -> tuple[int, int]:
    """``(write fd, read fd)`` of a new PRIVATE temporary file in the system
    temp folder (never the user's project, never the app's home, which a
    backup walks). On Windows it is opened delete-on-close
    (``O_TEMPORARY``): the file is gone the moment the last handle to it
    closes — ours after the read, a background job's when that job ends — so
    nothing is ever left behind, whoever closes last. The two fds are
    separate opens (separate positions): reading never moves where a child
    still writing writes. Elsewhere the file is unlinked at once (open fds
    keep it)."""
    import secrets
    import tempfile

    name = os.path.join(
        tempfile.gettempdir(), f"ij-out-{os.getpid()}-{secrets.token_hex(8)}.{kind}"
    )
    flags = getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0) | getattr(os, "O_TEMPORARY", 0)
    w = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600)
    try:
        r = os.open(name, os.O_RDONLY | flags)
    except BaseException:
        os.close(w)
        raise
    if not getattr(os, "O_TEMPORARY", 0):
        try:
            os.unlink(name)
        except OSError:
            pass
    return w, r


def _read_fd(fd: int) -> bytes:
    """Everything written to the file so far (from the read fd's own start)."""
    chunks: list[bytes] = []
    while True:
        try:
            data = os.read(fd, 1 << 20)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def run_to_files(
    argv: Sequence[str],
    *,
    timeout: float | None,
    cwd: Any = None,
    env: dict[str, str] | None = None,
    background: bool | None = None,
    no_window: bool = True,
    keep_windows: bool = False,
    drain_timeout: float = DRAIN_TIMEOUT_S,
    on_spawn: Callable[[Any], bool] | None = None,
    cancelled: Callable[[], bool] | None = None,
    startupinfo: Any = None,
    breakaway_ok: bool = True,
    low_integrity: bool = False,
) -> Result:
    """:func:`run`, with the child's output written to private temporary
    FILES and the call waiting for the CHILD to exit — not for its output to
    close (v1.386.0 review, Git for Windows' bash for the IJ harness's Claude
    dialect: Claude Code itself runs its Bash tool so).

    Why: a shell command that leaves a job running in the background with
    its output not redirected (``python server.py &`` — what a model trained
    on Claude Code writes, where it returns at once) keeps a PIPE open, so
    :func:`run`'s ``communicate`` waited until the timeout and then the tree
    kill ended the server the model meant to keep (measured). With files the
    call returns when the shell exits, the job keeps running — owned by the
    session like any job a keep-windows call leaves (``keep_windows``:
    :func:`release` hands it to the keeper, :func:`end_session` /
    :func:`end_all` stop it) — and whatever it prints later goes to a file
    nobody reads, deleted when it ends.

    The same contract as :func:`run` otherwise: stdin is DEVNULL, a timeout
    kills the TREE (the child is then waited for at most ``drain_timeout``)
    and returns what was written with ``timed_out``, ``on_spawn`` /
    ``cancelled`` are :func:`run_async`'s seams, output is BYTES. Every other
    caller keeps :func:`run`."""
    out_w, out_r = _capture_file("out")
    try:
        err_w, err_r = _capture_file("err")
    except BaseException:
        os.close(out_w)
        os.close(out_r)
        raise
    try:
        try:
            proc = spawn(
                argv,
                background=background,
                no_window=no_window,
                keep_windows=keep_windows,
                **({} if breakaway_ok else {"breakaway_ok": False}),
                **({"low_integrity": True} if low_integrity else {}),
                cwd=None if cwd is None else str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_w,
                stderr=err_w,
                **({"startupinfo": startupinfo} if startupinfo is not None else {}),
            )
        finally:
            # The child holds its own copies; ours would only keep the files
            # alive past the last writer.
            os.close(out_w)
            os.close(err_w)
        ended_early = True  # a timeout, a cancel or an error: stop what it left
        started = time.monotonic()
        try:
            if on_spawn is not None and on_spawn(proc):
                kill_tree(proc)
                _bounded_wait(proc, drain_timeout)
                return Result(-1, b"", b"", cancelled=True, args=argv, timeout=timeout)
            try:
                # v1.392.0: a watched turn's command is looked at as it runs
                # (its output files growing are progress — core/progress).
                moving = _progress.current()
                if moving is not None:
                    _wait_moving(proc, timeout, (out_r, err_r), moving)
                else:
                    proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                _bounded_wait(proc, drain_timeout)
                code = proc.returncode if proc.returncode not in (None, 0) else -1
                return Result(
                    code,
                    _read_fd(out_r),
                    _read_fd(err_r),
                    timed_out=True,
                    args=argv,
                    timeout=timeout,
                    terminated=True,
                )
            except BaseException:
                kill_tree(proc)
                raise
            ended_early = bool(cancelled is not None and cancelled())
            if not ended_early:
                drain = _drain_headless_browsers(proc, started, timeout, cancelled)
                if drain.cancelled or drain.timed_out:
                    ended_early = True
                if drain.timed_out or drain.cancelled or drain.terminated:
                    err_bytes = _read_fd(err_r)
                    note = drain.reason.encode("utf-8", "replace")
                    if note and note not in err_bytes:
                        sep = b"" if (not err_bytes or err_bytes.endswith(b"\n")) else b"\n"
                        err_bytes = err_bytes + sep + note + b"\n"
                    rc = proc.returncode if proc.returncode not in (None, 0) else -1
                    return Result(
                        rc,
                        _read_fd(out_r),
                        err_bytes,
                        timed_out=drain.timed_out,
                        cancelled=drain.cancelled,
                        args=argv,
                        timeout=timeout,
                        terminated=drain.terminated,
                        surviving_pids=drain.surviving_pids,
                    )
                ended_early = bool(cancelled is not None and cancelled())
            if ended_early:
                rc = proc.returncode if proc.returncode not in (None, 0) else -1
                return Result(
                    rc,
                    _read_fd(out_r),
                    _read_fd(err_r),
                    cancelled=True,
                    args=argv,
                    timeout=timeout,
                )
            return Result(proc.returncode, _read_fd(out_r), _read_fd(err_r), args=argv, timeout=timeout)
        finally:
            release(proc, stop_windowless=ended_early)
    finally:
        os.close(out_r)
        os.close(err_r)


def _bounded_wait(proc: Any, drain_timeout: float) -> None:
    """Wait for a killed child, never unbounded."""
    try:
        proc.wait(timeout=drain_timeout)
    except Exception:  # noqa: BLE001 — a wedged child still returns
        pass


def _bounded_drain(proc: Any, drain_timeout: float) -> tuple[bytes, bytes]:
    """The second ``communicate`` after a kill — never an unbounded wait."""
    try:
        out, err = proc.communicate(timeout=drain_timeout)
        return out or b"", err or b""
    except Exception:  # noqa: BLE001 — a wedged drain still returns
        return b"", b""


async def run_async(argv: Sequence[str] | str, **kw: Any) -> Result:
    """:func:`run` off the loop — and the child dies with the await.

    A cancelled await does not cancel a thread (the v1.228.0 trap): Stop, a
    closed tab or a deadline used to leave the child running to its own
    timeout. The spawn happens in the worker thread; the handle is published
    under a lock, so a cancel that lands before the spawn finishes is
    honoured by the thread itself, and one that lands after kills the tree
    from here (shielded, so a second cancel cannot abandon it half-way). The
    CancelledError is always re-raised."""
    lock = threading.Lock()
    box: dict[str, Any] = {"proc": None, "cancelled": False}

    def _published(proc: Any) -> bool:
        with lock:
            box["proc"] = proc
            return bool(box["cancelled"])

    def _cancelled() -> bool:
        with lock:
            return bool(box["cancelled"])

    try:
        return await asyncio.to_thread(
            run, argv, on_spawn=_published, cancelled=_cancelled, **kw
        )
    except asyncio.CancelledError:
        with lock:
            box["cancelled"] = True
            proc = box["proc"]
        if proc is not None:
            try:
                await asyncio.shield(asyncio.to_thread(kill_tree, proc))
            except asyncio.CancelledError:
                pass
        raise
