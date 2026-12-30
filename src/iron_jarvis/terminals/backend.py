"""PTY backends — the low-level "real shell" abstraction (§ terminal sessions).

A :class:`PtyBackend` owns a single child process attached to a pseudo-terminal
(or a plain pipe fallback). It exposes a *non-blocking* read so a single async
loop in the daemon can fan many sessions out over WebSockets. A backend that
sets ``pushes_output`` (v1.248.0) instead delivers every chunk from its own
reader thread to the handler the session installs, and is never polled.

Implementations:

* :class:`ConPtyBackend`  — Windows ConPTY straight from kernel32 (ctypes),
  bytes in and out, pushing (v1.248.0; the Windows default).
* :class:`WinPtyBackend`  — Windows ConPTY via ``pywinpty`` (import ``winpty``),
  the fallback (``IRONJARVIS_PTY_BACKEND=pywinpty`` forces it).
* :class:`PosixPtyBackend` — stdlib ``pty`` fork + ``select`` non-blocking reads.
* :class:`PipeBackend`     — ``subprocess`` pipes (no real TTY) universal fallback.
* :class:`FakeBackend`     — deterministic, offline, no real process (tests).

All heavy / platform-specific imports are done lazily inside ``start`` (or the
relevant method) so this module imports cleanly on every platform.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from typing import Protocol, runtime_checkable


@runtime_checkable
class PtyBackend(Protocol):
    """Protocol every terminal backend implements."""

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        """Spawn the child process attached to a (pseudo) terminal."""
        ...

    def write(self, data: str | bytes) -> None:
        """Send input to the child's stdin."""
        ...

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        """Return up to ``max_bytes`` of output, or ``b""`` if nothing is ready.

        MUST NOT block.
        """
        ...

    def resize(self, cols: int, rows: int) -> None:
        """Resize the terminal window (no-op for backends without a TTY)."""
        ...

    def is_alive(self) -> bool:
        """True while the child process is running."""
        ...

    def kill(self) -> None:
        """Forcibly terminate the child process."""
        ...

    @property
    def exit_code(self) -> int | None:
        """Exit status once the process has finished, else ``None``."""
        ...


# --------------------------------------------------------------------------- #
# Fake backend (offline, deterministic — used by the test-suite)              #
# --------------------------------------------------------------------------- #
class FakeBackend:
    """A no-real-process backend that line-buffers and echoes its input.

    Whatever is written is echoed back once a newline completes the line, so a
    ``write("hello\\n")`` followed by ``read_nonblocking()`` yields ``b"hello\\n"``.
    Partial lines stay buffered until their newline arrives.
    """

    def __init__(self) -> None:
        self._alive = False
        self._killed = False
        self._out = bytearray()
        self._line = bytearray()
        self._exit_code: int | None = None
        self.cols = 80
        self.rows = 24

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        self._alive = True
        self.cols = cols
        self.rows = rows

    def write(self, data: str | bytes) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        for byte in data:
            self._line.append(byte)
            if byte == 0x0A:  # "\n" — flush the completed line
                self._out += self._line
                self._line.clear()

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        if not self._out:
            return b""
        chunk = bytes(self._out[:max_bytes])
        # Delete exactly what was taken: the background drain reads from its
        # own thread, and a write landing between the two lines would
        # otherwise be deleted unread.
        del self._out[: len(chunk)]
        return chunk

    def resize(self, cols: int, rows: int) -> None:
        self.cols = cols
        self.rows = rows

    def is_alive(self) -> bool:
        return self._alive

    def kill(self) -> None:
        self._alive = False
        self._killed = True
        if self._exit_code is None:
            self._exit_code = -9  # SIGKILL-ish sentinel

    @property
    def exit_code(self) -> int | None:
        return self._exit_code


# --------------------------------------------------------------------------- #
# Windows ConPTY backend (pywinpty)                                           #
# --------------------------------------------------------------------------- #
class WinPtyBackend:
    """Windows ConPTY backend built on ``pywinpty`` (``import winpty``).

    ``PtyProcess`` runs a daemon reader thread that forwards the PTY output to a
    loopback socket; we read that socket in non-blocking mode so this stays
    cooperative with a single async poll loop.
    """

    #: v1.333.0: pywinpty cannot pass creation flags, so a below-normal pane
    #: lowers its shell's class right after the spawn (later children inherit it).
    below_normal = False

    def __init__(self) -> None:
        self._proc = None  # winpty.PtyProcess
        #: Third plan TM10: the Windows Job owning the shell + every process it
        #: starts (as the pipe shell's); None = none could be made.
        self._job: int | None = None

    @property
    def pid(self) -> int | None:
        try:
            return int(self._proc.pid) if self._proc is not None else None
        except Exception:  # noqa: BLE001
            return None

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        check_start_folder(cwd)  # third plan TM7: before any process exists
        import winpty  # lazy: only importable / needed on Windows

        # pywinpty dimensions are (rows, cols).
        from .app_alias import direct_argv  # v1.407.1: never a Store alias

        self._proc = winpty.PtyProcess.spawn(
            direct_argv(list(argv)),
            cwd=cwd or None,
            env=env,
            dimensions=(rows, cols),
        )
        # Make the forwarding socket non-blocking so reads never stall.
        try:
            self._proc.fileobj.setblocking(False)
        except Exception:  # pragma: no cover - defensive
            pass
        if _WINDOWS:
            # Third plan TM10: pywinpty cannot start the shell inside a job, so
            # it joins one right after the spawn (the pipe shell's way: a shell
            # takes far longer to reach its prompt than this takes). Closing
            # the terminal then ends everything it started (`kill`).
            pid = self.pid
            if pid:
                self._job = _win_job_for_pid(pid)
        if self.below_normal and sys.platform == "win32":
            try:
                import psutil

                psutil.Process(self._proc.pid).nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            except Exception:  # noqa: BLE001 — a pane never fails over its priority
                pass

    def write(self, data: str | bytes) -> None:
        if self._proc is None:
            raise RuntimeError("backend not started")
        if isinstance(data, bytes):
            data = data.decode("utf-8", "replace")
        try:
            self._proc.write(data)
        except (EOFError, OSError):
            # Writing to a DEAD PTY (shell exited/crashed) must not explode —
            # an uncaught EOFError here crashed the whole WS handler, putting
            # the pane into a crash->reconnect loop (live-hit 2026-07-01).
            pass

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        if self._proc is None:
            return b""
        try:
            data = self._proc.fileobj.recv(max_bytes)
        except (BlockingIOError, InterruptedError):
            return b""
        except OSError:  # pragma: no cover - socket torn down
            return b""
        if data == b"0011Ignore":  # pywinpty keep-alive sentinel
            return b""
        return data

    def resize(self, cols: int, rows: int) -> None:
        if self._proc is None:
            return
        try:
            self._proc.setwinsize(rows, cols)  # (rows, cols)
        except Exception:  # pragma: no cover - defensive
            pass

    def is_alive(self) -> bool:
        if self._proc is None:
            return False
        try:
            return bool(self._proc.isalive())
        except Exception:  # pragma: no cover - defensive
            return False

    def kill(self) -> None:
        if self._proc is None:
            return
        # Third plan TM10: the TREE first, exactly as the pipe shell does
        # (`_tree_kill`: the job, else `taskkill /T` while the shell still
        # runs). `terminate` alone ends one process — the shell — and left
        # every program it started running with no terminal to stop it from.
        alive = self.is_alive()
        try:
            _tree_kill(self._proc, self._job, alive)
        except Exception:  # pragma: no cover - defensive
            pass
        self._job = None  # handle closed by _win_terminate_job
        try:
            self._proc.terminate(force=True)
        except Exception:  # pragma: no cover - defensive
            pass

    @property
    def exit_code(self) -> int | None:
        if self._proc is None:
            return None
        try:
            return self._proc.exitstatus
        except Exception:  # pragma: no cover - defensive
            return None


# --------------------------------------------------------------------------- #
# POSIX PTY backend (stdlib pty + blocking reader thread)                     #
# --------------------------------------------------------------------------- #
#: Bound on waiting for a non-blocking POSIX PTY master fd to accept a large
#: write (e.g. a multi-KB paste) before giving up on a wedged terminal.
_POSIX_WRITE_WAIT_S = 5.0


class PosixPtyBackend:
    """POSIX pseudo-terminal backend using ``pty.fork`` + pushing reader thread.

    Mirrors :class:`ConPtyBackend`: sets ``pushes_output = True`` so a
    :class:`TerminalSession` installs ``set_output_handler`` before ``start``
    and receives raw bytes directly from a blocking ``select``/``os.read``
    thread with zero 10 ms polling. Direct callers that omit
    ``set_output_handler`` keep working via ``read_nonblocking()``.
    """

    pushes_output = True

    def __init__(self) -> None:
        self._pid: int | None = None
        self._fd: int | None = None
        self._fd_lock = threading.Lock()
        self._fd_cond = threading.Condition(self._fd_lock)
        self._fd_users = 0
        self._fd_closing = False
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._woken = False
        self._exit_code: int | None = None
        self._closed = False
        self._on_output = None
        self._on_eof = None
        self._eof = threading.Event()
        self._stop_read = threading.Event()
        self._queue: "queue.Queue[bytes]" = queue.Queue()
        self._reader_thread: threading.Thread | None = None

    def _ensure_wake_pipe_locked(self) -> None:
        """Lazily create a non-inheritable self-pipe to wake ``select`` promptly
        on shutdown while holding ``self._fd_cond`` (C6-C2)."""
        if self._wake_r is not None or self._fd_closing or self._closed:
            return
        try:
            r_fd, w_fd = os.pipe()
        except OSError:
            return
        for handle in (r_fd, w_fd):
            try:
                os.set_blocking(handle, False)
            except Exception:  # pragma: no cover - Windows pipes reject set_blocking
                pass
        self._wake_r = r_fd
        self._wake_w = w_fd
        self._woken = False

    def _acquire_fd(self, *, want_wake: bool = False) -> tuple[int | None, int | None]:
        """Borrow the master PTY FD while preventing concurrent ``os.close``.

        Callers MUST pair every non-None return with :meth:`_release_fd` in a
        ``finally`` block so ``_close_fd()`` never closes and recycles the FD
        under an in-flight ``select`` / ``read`` / ``write`` / ``ioctl`` (C6-C2).
        """
        with self._fd_cond:
            if self._fd_closing or self._closed or self._fd is None:
                return None, None
            if want_wake:
                self._ensure_wake_pipe_locked()
            self._fd_users += 1
            return self._fd, (self._wake_r if want_wake else None)

    def _release_fd(self) -> None:
        """Release a prior :meth:`_acquire_fd` borrow and wake any closer."""
        with self._fd_cond:
            self._fd_users = max(0, self._fd_users - 1)
            if self._fd_users == 0:
                self._fd_cond.notify_all()

    def _close_fd(self, *, _from_reader: bool = False) -> None:
        """Idempotently close the master PTY file descriptor once (C5-C3 / C6-C2),
        only after ``_reader_thread`` has exited and all in-flight syscalls
        (``_read_loop``, ``write``, ``read_nonblocking``, ``resize``) finish."""
        self._stop_read.set()
        with self._fd_cond:
            self._fd_closing = True
            self._closed = True
            if not self._woken and self._wake_w is not None:
                self._woken = True
                try:
                    os.write(self._wake_w, b"\x00")
                except OSError:
                    pass
            reader = self._reader_thread
        if (
            not _from_reader
            and reader is not None
            and reader is not threading.current_thread()
            and reader.is_alive()
        ):
            reader.join(timeout=_READER_JOIN_WAIT_S)
        with self._fd_cond:
            while self._fd_users > 0:
                self._fd_cond.wait()
            fd = self._fd
            self._fd = None
            wake_r = self._wake_r
            wake_w = self._wake_w
            self._wake_r = None
            self._wake_w = None
        for handle in (fd, wake_r, wake_w):
            if handle is not None:
                try:
                    os.close(handle)
                except OSError:
                    pass

    @property
    def pid(self) -> int | None:
        return self._pid

    def set_output_handler(self, on_output, on_eof=None) -> None:
        """Install callbacks invoked from the reader thread on each chunk/EOF."""
        self._on_output = on_output
        self._on_eof = on_eof

    @property
    def output_finished(self) -> bool:
        """True once the reader thread has drained to EOF (or no reader ran)."""
        if self._reader_thread is None:
            return True
        return self._eof.is_set()

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        # Third plan TM7: before the fork — the child's own `chdir` failure
        # was an exit 127 with no word on screen.
        check_start_folder(cwd)
        import pty as _pty  # lazy: POSIX-only

        argv = list(argv)
        child_env = dict(env) if env is not None else os.environ.copy()
        # Fourth plan TM2: a shell that cannot START must raise here, as a
        # Windows start does — exit code 127 alone reads as "ended by itself",
        # and a reopened terminal on an uninstalled shell then came back dead
        # and lost its history. `os.pipe` is close-on-exec: a successful exec
        # closes the child's end unread; a failed one writes its errno first.
        report_r, report_w = os.pipe()
        try:
            pid, fd = _pty.fork()
        except BaseException:
            os.close(report_r)
            os.close(report_w)
            raise
        if pid == 0:  # pragma: no cover - child process, never measured
            try:
                os.close(report_r)
                if cwd:
                    os.chdir(cwd)
                os.execvpe(argv[0], argv, child_env)
            except BaseException as exc:
                try:
                    code = getattr(exc, "errno", None)
                    code = code if isinstance(code, int) and code > 0 else 0
                    os.write(report_w, str(code).encode("ascii"))
                except BaseException:
                    pass
            os._exit(127)
        # parent
        os.close(report_w)
        try:
            report = _read_exec_report(report_r, PACKAGED_SPAWN_WAIT_S)
        finally:
            os.close(report_r)
        failure = _exec_error(report, argv[0])
        if failure is not None:
            # Nothing started: close the terminal and reap the child (it has
            # already called `_exit`), so no pid or zombie is kept for it.
            try:
                os.close(fd)
            except OSError:
                pass
            if not self._reap(pid, _REAP_WAIT_S):  # pragma: no cover - defensive
                import signal

                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
                self._reap(pid, _REAP_WAIT_S)
            raise failure
        self._pid = pid
        with self._fd_cond:
            self._fd = fd
            self._closed = False
            self._fd_closing = False
            self._woken = False
            self._ensure_wake_pipe_locked()
        try:
            os.set_blocking(fd, False)
        except Exception:  # pragma: no cover - defensive
            pass
        self.resize(cols, rows)
        if self._on_output is not None:
            self._eof.clear()
            self._stop_read.clear()
            self._reader_thread = threading.Thread(
                target=self._read_loop, name="posix-pty-read", daemon=True
            )
            self._reader_thread.start()

    def _read_loop(self) -> None:
        import select

        try:
            while not self._stop_read.is_set() and not self._fd_closing and not self._closed:
                fd, wake_r = self._acquire_fd(want_wake=True)
                if fd is None:
                    break
                data = b""
                done = False
                try:
                    rlist = [fd, wake_r] if wake_r is not None else [fd]
                    try:
                        ready, _, _ = select.select(rlist, [], [], 0.25)
                    except InterruptedError:
                        continue
                    except (OSError, ValueError):
                        break
                    if self._stop_read.is_set() or self._fd_closing or self._closed:
                        break
                    if fd not in ready:
                        continue
                    try:
                        data = os.read(fd, 65536)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        done = True  # Linux raises EIO on master PTY when slave closes
                finally:
                    self._release_fd()
                if done or not data:
                    break
                handler = self._on_output
                if handler is None:
                    self._queue.put(data)
                    continue
                try:
                    handler(data)
                except Exception:  # noqa: BLE001 — consumer error must not end stream
                    _log().debug("posix pty output handler raised", exc_info=True)
        finally:
            self._close_fd(_from_reader=True)
            self._eof.set()
            eof = self._on_eof
            if eof is not None:
                try:
                    eof()
                except Exception:  # noqa: BLE001
                    _log().debug("posix pty eof handler raised", exc_info=True)

    def write(self, data: str | bytes) -> None:
        with self._fd_cond:
            if self._fd is None:
                if self._closed or self._fd_closing:
                    return  # killed and closed: nothing to type into
                raise RuntimeError("backend not started")
            if self._closed or self._fd_closing:
                return
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not data:
            return
        import select
        import time as _time

        view = memoryview(data)
        deadline = _time.monotonic() + _POSIX_WRITE_WAIT_S
        while view:
            fd, wake_r = self._acquire_fd(want_wake=True)
            if fd is None:
                return
            written = 0
            try:
                try:
                    written = os.write(fd, view)
                except BlockingIOError:
                    left = deadline - _time.monotonic()
                    if left <= 0:
                        return
                    rlist = [wake_r] if wake_r is not None else []
                    try:
                        select.select(rlist, [fd], [], min(0.1, left))
                    except InterruptedError:
                        continue
                    except (OSError, ValueError):
                        return
                    continue
                except InterruptedError:
                    continue
                except OSError:  # pragma: no cover - pipe closed
                    return
            finally:
                self._release_fd()
            if written <= 0:
                return
            view = view[written:]

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        if self._reader_thread is not None:
            buf = bytearray()
            while len(buf) < max_bytes:
                try:
                    buf += self._queue.get_nowait()
                except queue.Empty:
                    break
            return bytes(buf)
        fd, _ = self._acquire_fd()
        if fd is None:
            return b""
        import select

        try:
            try:
                ready, _, _ = select.select([fd], [], [], 0)
            except (OSError, ValueError):  # pragma: no cover - fd closed
                return b""
            if not ready:
                return b""
            try:
                return os.read(fd, max_bytes)
            except (BlockingIOError, InterruptedError):
                return b""
            except OSError:  # pragma: no cover - EOF / closed
                return b""
        finally:
            self._release_fd()

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = clamp_terminal_size(cols, rows)
        fd, _ = self._acquire_fd()
        if fd is None:
            return
        try:  # pragma: no cover - exercised only on POSIX with a real TTY
            import fcntl
            import struct
            import termios

            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
        except Exception:
            pass
        finally:
            self._release_fd()

    def is_alive(self) -> bool:
        if self._pid is None:
            return False
        try:
            pid, status = os.waitpid(self._pid, os.WNOHANG)
        except (ChildProcessError, OSError):
            # Not our child any more (already reaped, or never was) — the pid is
            # not ours to signal, so forget it for the same reason as below.
            self._pid = None
            return False
        if pid == 0:
            return True  # still running: KEEP the pid, it is still valid
        if os.WIFEXITED(status):
            self._exit_code = os.WEXITSTATUS(status)
        elif os.WIFSIGNALED(status):  # pragma: no cover
            self._exit_code = -os.WTERMSIG(status)
        # THIS reap frees the pid, exactly like the one in `kill()`, and it is
        # the COMMON path: a shell that exits by itself is reaped here by the
        # session's background drain thread, `purge_dead` RETAINS the dead
        # session, and `kill_all()` at daemon shutdown calls `kill()` on it with
        # no aliveness check. Forget the pid so that call signals nothing — the
        # OS may have handed it to an unrelated process by then, and the group
        # guard (`pgid == self._pid`) accepts exactly the process-group LEADERS,
        # so a stray killpg would SIGKILL a whole unrelated group the user owns.
        # `exit_code` reads `_exit_code`, which is already recorded above.
        self._pid = None
        return False

    def kill(self) -> None:
        if self._pid is None:
            self._stop_read.set()
            self._close_fd()
            return
        import signal

        # Snapshot the pid ONCE. `is_alive()` runs on the session's background
        # drain thread and now clears `_pid` too, so re-reading `self._pid` on
        # each line below could hand `os.getpgid` a None mid-call — a TypeError,
        # which the `except OSError` handlers do NOT catch and which would
        # escape `kill()` and abort `kill_all()`'s loop over the other sessions.
        pid = self._pid
        # `pty.fork` calls setsid, so the child LEADS its own session/group and
        # everything it launched is in that group — signal the group so a shell's
        # children die with it instead of orphaning. Only ever when the child is
        # confirmed the group leader: otherwise the group is the DAEMON's own and
        # killpg would take the daemon down with it.
        killed_group = False
        try:
            pgid = os.getpgid(pid)
            if pgid == pid and pgid != os.getpgid(0):
                os.killpg(pgid, signal.SIGKILL)
                killed_group = True
        except OSError:
            pass
        try:
            if not killed_group:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        # Reap so we don't leak a zombie — but NEVER wait without a bound.
        # On macOS a killed shell cannot finish exiting while output it wrote
        # is still unread on this side of the terminal, so a plain
        # ``waitpid(pid, 0)`` waited for ever (both Creative Studio tests hung
        # there in the 2026-11-11 Mac trial, and closing a terminal would have
        # hung the app the same way). Read and drop what is waiting while we
        # wait; if the shell is still not gone, close our side of the
        # terminal, which lets it go, and wait a little more.
        if not self._reap(pid, _REAP_WAIT_S):
            self._stop_read.set()
            self._close_fd()
            self._reap(pid, _REAP_WAIT_S)
        else:
            self._stop_read.set()
            self._close_fd()
        # The pid is FREED by that reap and the OS may hand it to an unrelated
        # process — and `kill()` is called twice for real on every session (the
        # manager kills a closed pane, `purge_dead` RETAINS the dead session and
        # `kill_all` kills it again at shutdown, possibly hours later). Forget it
        # so the second call returns at the guard above and signals nothing:
        # `os.getpgid` on a recycled pid would otherwise pass the
        # `pgid == self._pid` test for exactly the process-group LEADERS and
        # SIGKILL a whole unrelated group the user owns. `is_alive()` already
        # reports False on None and `exit_code` reads `_exit_code`, which this
        # method never set.
        self._pid = None

    def _reap(self, pid: int, wait_s: float) -> bool:
        """Wait up to ``wait_s`` for ``pid`` to be gone, dropping any output
        waiting on the terminal meanwhile. True once it is reaped (or is not
        ours to reap)."""
        import time as _time

        end = _time.monotonic() + wait_s
        while True:
            try:
                got, _status = os.waitpid(pid, os.WNOHANG)
            except OSError:
                return True
            if got:
                return True
            if _time.monotonic() >= end:
                return False
            for _ in range(64):
                if not self.read_nonblocking():
                    break
            _time.sleep(0.02)

    @property
    def exit_code(self) -> int | None:
        return self._exit_code


#: How long ``PosixPtyBackend.kill`` waits for a killed shell, twice at most.
_REAP_WAIT_S = 3.0

#: Bounded wait in ``PosixPtyBackend._close_fd`` to join ``_reader_thread``
#: after signalling the self-pipe (C6-C2); ``_fd_cond`` still waits for any
#: in-flight syscall refcount to reach 0 before calling ``os.close``.
_READER_JOIN_WAIT_S = 2.0

#: The most bytes a child's exec report can hold (an errno in ASCII digits).
_EXEC_REPORT_MAX = 64


def _read_exec_report(fd: int, wait_s: float, *, _select=None, _read=None, _clock=None) -> bytes:
    """Fourth plan TM2: what the POSIX child wrote to its close-on-exec
    report pipe, read until the pipe closes or ``wait_s`` passes. ``b""``
    means the exec succeeded (the pipe closed unread) or nothing came in
    time; either way the shell is treated as started, as before. Never
    raises. ``_select``/``_read``/``_clock`` are stand-ins for tests."""
    import select as _select_mod
    import time as _time

    sel = _select or _select_mod.select
    read = _read or os.read
    clock = _clock or _time.monotonic
    end = clock() + wait_s
    data = bytearray()
    while len(data) < _EXEC_REPORT_MAX:
        left = end - clock()
        if left <= 0:
            break
        try:
            ready, _, _ = sel([fd], [], [], left)
        except InterruptedError:
            continue
        except (OSError, ValueError):
            break
        if not ready:
            continue
        try:
            chunk = read(fd, _EXEC_REPORT_MAX)
        except InterruptedError:
            continue
        except OSError:
            break
        if not chunk:
            break  # EOF: the child's end is closed
        data += chunk
    return bytes(data)


def _exec_error(data: bytes, argv0) -> OSError | None:
    """Fourth plan TM2: the error a POSIX child's exec report stands for, or
    None when there is no report (the exec succeeded). An errno becomes the
    ``OSError`` a Windows start raises for the same case (``FileNotFoundError``
    for ENOENT, ``PermissionError`` for EACCES), naming ``argv0``; anything
    else is still a start failure, in plain words."""
    if not data:
        return None
    text = bytes(data).decode("ascii", "replace").strip()
    code = int(text) if text.isdigit() and len(text) <= 5 else 0
    if 0 < code < 4096:
        try:
            return OSError(code, os.strerror(code), str(argv0))
        except (ValueError, OverflowError):  # pragma: no cover - defensive
            pass
    name = os.path.basename(str(argv0 or "")) or "The shell"
    return OSError(f"{name} could not be started.")


# --------------------------------------------------------------------------- #
# Windows process-TREE teardown (the pipe and pywinpty fallbacks)             #
# --------------------------------------------------------------------------- #
# ``Popen.kill`` is ``TerminateProcess`` on Windows: it kills exactly ONE
# process. A pipe shell's children — an AI CLI launched by Creative Studio,
# ffmpeg, a build — survive as orphans with no pane, no tail and no way to stop
# them from the app; a daemon restart-to-update in degraded mode leaves them
# running unattended. ConPTY has no such hole (closing the pseudoconsole tears
# down the whole attached console tree), so the pipe fallback is the one path
# that must tear the tree down itself.
#
# Preferred mechanism: put the shell in a Job object created with
# KILL_ON_JOB_CLOSE — every descendant it spawns joins the job automatically,
# ``TerminateJobObject`` kills them all at once, and if the daemon dies without
# calling ``kill`` at all the handle closes with the process and the tree still
# goes down. Fallback (a job could not be created): ``taskkill /T /F /PID``.

_WINDOWS = sys.platform == "win32"

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # JOBOBJECTINFOCLASS


def _win_job_for(process_handle: int) -> int | None:
    """Create a kill-on-close Job and assign ``process_handle`` to it.

    Returns the job handle, or ``None`` when jobs are unavailable (old Windows
    refusing a nested job, a locked-down container) — callers fall back to
    ``taskkill``.
    """
    try:  # pragma: no cover - exercised only on a real Windows spawn
        import ctypes

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_void_p),
                ("MaximumWorkingSetSize", ctypes.c_void_p),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_void_p),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO),
                ("ProcessMemoryLimit", ctypes.c_void_p),
                ("JobMemoryLimit", ctypes.c_void_p),
                ("PeakProcessMemoryUsed", ctypes.c_void_p),
                ("PeakJobMemoryUsed", ctypes.c_void_p),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # HANDLE is pointer-sized: the default c_int restype would truncate it.
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            ctypes.c_void_p(job),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if ok:
            ok = k32.AssignProcessToJobObject(
                ctypes.c_void_p(job), ctypes.c_void_p(process_handle)
            )
        if not ok:
            k32.CloseHandle(ctypes.c_void_p(job))
            return None
        return int(job)
    except Exception:  # pragma: no cover - defensive
        return None


def _win_job_for_pid(pid: int) -> int | None:
    """:func:`_win_job_for` for a process this daemon has only the pid of
    (pywinpty starts the shell itself; third plan TM10). Opens the process
    with just the rights a job assignment needs and closes that handle again
    (the job keeps the process). None when it cannot."""
    try:  # pragma: no cover - exercised only on a real Windows spawn
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE: what AssignProcessToJobObject asks.
        handle = k32.OpenProcess(0x0100 | 0x0001, 0, int(pid))
        if not handle:
            return None
        try:
            return _win_job_for(int(handle))
        finally:
            k32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:  # pragma: no cover - defensive
        return None


def _win_terminate_job(job: int) -> bool:
    """``TerminateJobObject`` + close the handle. True when the job was killed."""
    try:  # pragma: no cover - exercised only on a real Windows spawn
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ok = bool(k32.TerminateJobObject(ctypes.c_void_p(job), 1))
        k32.CloseHandle(ctypes.c_void_p(job))
        return ok
    except Exception:  # pragma: no cover - defensive
        return False


def _win_taskkill_tree(pid: int) -> bool:
    """Fallback tree kill: ``taskkill /T /F /PID <pid>`` (bounded, never raises)."""
    try:
        proc = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:  # pragma: no cover - taskkill missing / timed out
        return False


def _tree_kill(proc, job: int | None, alive: bool = True) -> bool:
    """Kill ``proc`` (anything with a ``pid``: a ``Popen``, pywinpty's
    ``PtyProcess``) AND everything it launched. No-op off Windows.

    POSIX callers tear the tree down with ``killpg`` instead (see
    :meth:`PosixPtyBackend.kill`).

    ``alive`` must be False once the shell has exited. The job is handle-based
    and so immune to pid reuse, but the ``taskkill /T /F /PID`` fallback is NOT:
    Windows RECYCLES pids, and ``kill()`` is routinely called twice on the same
    session (a pane closed via ``DELETE /terminals/{id}`` is retained by
    ``purge_dead`` and killed again by ``kill_all`` at shutdown), so taskkilling
    a pid freed hours ago would force-kill an unrelated process TREE the user
    owns. Nothing is lost by skipping it: ``/T`` walks LIVE parent-pid links, so
    once the shell is gone its orphaned grandchildren are unreachable that way
    anyway — only the job can still reach them.
    """
    if not _WINDOWS:
        return False
    if job is not None and _win_terminate_job(job):
        return True
    if not alive:
        return False
    return _win_taskkill_tree(proc.pid)


# --------------------------------------------------------------------------- #
# Pipe backend (subprocess; no real TTY) — universal fallback                 #
# --------------------------------------------------------------------------- #
#: Maximum queued chunks held in :class:`PipeBackend` when no consumer is
#: draining output (C11-C9: 512 x 4 KiB <= ~2 MiB per unread pipe terminal).
_PIPE_QUEUE_MAX_CHUNKS = 512


class PipeBackend:
    """Universal fallback: a ``subprocess.Popen`` with merged stdout/stderr.

    There is no real PTY, so ``resize`` is a no-op. A reader thread drains the
    child's output into a bounded queue so ``read_nonblocking`` never blocks
    and unread output never balloons daemon RSS.
    """

    #: v1.333.0: start the shell below normal priority (see ConPtyBackend).
    below_normal = False

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=_PIPE_QUEUE_MAX_CHUNKS)
        self._thread: threading.Thread | None = None
        #: Windows Job handle owning the shell + every process it spawns.
        self._job: int | None = None
        #: POSIX process-group leader PID stamped when spawned with
        #: ``start_new_session=True`` (C11-C9); cleared on first kill so a
        #: recycled PID is never signalled twice.
        self._pgid: int | None = None

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        check_start_folder(cwd)  # third plan TM7: before any process exists
        extra: dict = {}
        if _WINDOWS:
            if self.below_normal:  # v1.333.0: a pane an agent opened
                from ..core.procs import priority_flags

                extra["creationflags"] = priority_flags(background=True)
        else:
            # C11-C9: isolate POSIX pipe terminals in their own session/process
            # group so closing a pane tears down all grandchildren too.
            extra["start_new_session"] = True
        from .app_alias import direct_argv  # v1.407.1: never a Store alias

        self._proc = subprocess.Popen(
            direct_argv(list(argv)),
            cwd=cwd or None,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            **extra,
        )
        if _WINDOWS:
            # Assign immediately: a shell takes far longer to reach its prompt
            # than this takes, so nothing it launches escapes the job. The
            # taskkill fallback in `kill` covers a job we could not create.
            handle = getattr(self._proc, "_handle", None)
            if handle is not None:
                self._job = _win_job_for(int(handle))
        else:
            pid = getattr(self._proc, "pid", None)
            self._pgid = pid if isinstance(pid, int) and pid > 0 else None
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _enqueue_chunk(self, chunk: bytes) -> None:
        """Append ``chunk`` to the bounded queue, dropping the oldest chunk on
        overflow so the reader thread never deadlocks the child's stdout pipe
        while keeping daemon RAM strictly bounded (C11-C9)."""
        try:
            self._queue.put_nowait(chunk)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(chunk)
            except queue.Full:
                pass

    def _reader(self) -> None:
        out = self._proc.stdout if self._proc else None
        if out is None:
            return
        try:
            while True:
                chunk = out.read(4096)
                if not chunk:
                    break
                self._enqueue_chunk(chunk)
        except Exception:  # pragma: no cover - pipe torn down
            pass

    def write(self, data: str | bytes) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("backend not started")
        if isinstance(data, str):
            data = data.encode("utf-8")
        try:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError):  # pragma: no cover - child gone
            pass

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        buf = bytearray()
        while len(buf) < max_bytes:
            try:
                buf += self._queue.get_nowait()
            except queue.Empty:
                break
        return bytes(buf)

    def resize(self, cols: int, rows: int) -> None:
        # No TTY behind a pipe — nothing to resize.
        return None

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _kill_posix_group(self, pgid: int, alive: bool) -> None:
        """Tear down the POSIX process group created by ``start_new_session=True``
        without ever signalling the daemon's own process or group (C11-C9)."""
        import signal as _signal

        killpg = getattr(os, "killpg", None)
        if not callable(killpg):
            return
        try:
            own_pid = os.getpid()
        except OSError:
            own_pid = None
        own_pgrp: int | None = None
        getpgrp = getattr(os, "getpgrp", None)
        getpgid = getattr(os, "getpgid", None)
        try:
            if callable(getpgrp):
                own_pgrp = getpgrp()
            elif callable(getpgid):
                own_pgrp = getpgid(0)
        except OSError:
            own_pgrp = None
        # Fail closed: never signal our own PID or process group, and refuse
        # killpg when our own process group cannot be determined.
        if own_pgrp is None or pgid == own_pgrp or (own_pid is not None and pgid == own_pid):
            return
        if alive and callable(getpgid):
            try:
                if getpgid(pgid) != pgid:
                    return
            except OSError:
                # Direct child may already have exited while grandchildren live.
                pass
        sigterm = getattr(_signal, "SIGTERM", 15)
        sigkill = getattr(_signal, "SIGKILL", 9)
        try:
            killpg(pgid, sigterm)
        except ProcessLookupError:
            return
        except OSError:
            pass
        try:
            killpg(pgid, sigkill)
        except OSError:
            pass

    def kill(self) -> None:
        if self._proc is None:
            return
        # Tear down the TREE first — `Popen.kill` alone leaves every process the
        # shell launched running with no pane and no way to stop it. The
        # pid-based fallback only ever fires while the shell is STILL RUNNING:
        # this method is called again at shutdown on sessions killed long ago
        # and Windows recycles pids (see `_tree_kill`).
        try:
            alive = self._proc.poll() is None
        except Exception:  # pragma: no cover - defensive
            alive = False
        if _WINDOWS:
            try:
                _tree_kill(self._proc, self._job, alive)
            except Exception:  # pragma: no cover - defensive
                pass
            self._job = None  # handle closed by _win_terminate_job
        else:
            pgid, self._pgid = self._pgid, None
            if isinstance(pgid, int) and pgid > 0:
                try:
                    self._kill_posix_group(pgid, alive)
                except Exception:  # pragma: no cover - defensive
                    pass
        try:
            self._proc.kill()
        except Exception:  # pragma: no cover - defensive
            pass

    @property
    def exit_code(self) -> int | None:
        if self._proc is None:
            return None
        return self._proc.poll()


# --------------------------------------------------------------------------- #
# Windows ConPTY, raw — kernel32 through ctypes (v1.248.0)                    #
# --------------------------------------------------------------------------- #
# WHY NOT pywinpty ANY MORE (it stays as the fallback). Measured on 2026-09-11:
# (1) it hands output over as TEXT and re-encodes it, so a multi-byte
# character split between two reads became U+FFFD (121 per 8.46 MB of mixed
# box-drawing/CJK output in the audit, 3 per 10 MB in the v1.248 bench) — raw
# ConPTY output is UTF-8 bytes and this backend never decodes a byte; (2) it
# can only be POLLED (a loopback socket), which cost every attached pane 100
# wakeups a second — 8 idle panes measured a whole CPU core. Here a blocking
# reader thread per pane hands each chunk to the session the moment it exists
# (``pushes_output``), and an idle pane costs nothing.
#
# WHICH CONSOLE HOST. The three pseudoconsole calls exist twice on this
# machine: in kernel32 (the INBOX conhost, Windows 10 1809+) and in the
# ``conpty.dll`` pywinpty ships beside Windows Terminal's ``OpenConsole.exe``
# (both already in the .spec for the pywinpty backend). Measured 2026-09-11,
# keystroke echo in pwsh (PSReadLine), in-process: inbox conhost 14.8 ms
# median, bundled OpenConsole 0.5 ms (pywinpty 2.0 ms) — the inbox host paints
# on a frame timer. So the bundled host is used when BOTH files are present
# and the inbox one otherwise; ``IRONJARVIS_CONPTY_HOST=inbox`` forces
# kernel32. Either way it is ctypes only: no native dependency, nothing new
# for the .spec.

#: ``IRONJARVIS_PTY_BACKEND``: ``pywinpty`` forces the pywinpty backend,
#: ``pipe`` the pipe shell; anything else (or unset) picks the best available.
PTY_BACKEND_ENV = "IRONJARVIS_PTY_BACKEND"

#: ``IRONJARVIS_CONPTY_HOST=inbox`` makes the raw backend use kernel32's
#: ConPTY (the inbox conhost) even when the bundled OpenConsole is present.
CONPTY_HOST_ENV = "IRONJARVIS_CONPTY_HOST"

#: Set when a ConPTY could not be CREATED in this process (not a bad command
#: or folder — the pseudoconsole itself). Every later pane then skips straight
#: to pywinpty instead of failing the same way; see ``mark_conpty_broken``.
_CONPTY_BROKEN = False

_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_INFINITE = 0xFFFFFFFF
_CONPTY_PIPE_BYTES = 64 * 1024
_CONPTY_READ_BYTES = 64 * 1024

_CONPTY_API = None
#: v1.418.1: ONE thread loads the ConPTY DLLs (kernel32's surface and the
#: bundled conpty.dll). A frozen daemon (2026-10-31, daemon-freeze.txt) had
#: two pane-restore threads inside ``ctypes.WinDLL`` at once while the boot
#: thread waited in ``Thread.start`` — nothing answered until the desktop
#: restarted it. The boot now also loads it before its restore threads start
#: (``warm_conpty``).
_CONPTY_API_LOCK = threading.Lock()


class ConPtyUnavailable(OSError):
    """The pseudoconsole itself could not be made — as opposed to a command
    or folder that could not be started, which is the caller's problem and
    must not disable ConPTY for every later pane."""


class ShellStartStuck(RuntimeError):
    """v1.418.1: a Store shell (WindowsApps pwsh) could not be ASKED to start
    because another one has been starting for ``PACKAGED_SPAWN_WAIT_S`` and
    has not finished — Windows can leave that call hanging for hours. Not a
    broken ConPTY (it must not disable ConPTY for later panes) and not a cap:
    its message is the plain sentence the user sees."""


class StartFolderGone(ShellStartStuck):
    """Third plan TM7: the folder a terminal was asked to open in is gone,
    is not a folder, or does not answer — found BEFORE any process started,
    so nothing was opened. Its message is the plain sentence the user sees
    (it names the folder; never the system's error text).

    A :class:`ShellStartStuck` only so that the routes that already answer
    that class with its own words (``routes/terminals.py``: 503 + ``str``)
    pass this one on unchanged, and the boot restore keeps the pane to try
    again (a drive that is not connected yet) rather than dropping it. Like
    its parent it is never a broken ConPTY."""


#: Third plan TM7: the longest opening a terminal waits for its folder to
#: answer. A folder on a drive or another computer that is not connected
#: can leave a ``stat`` waiting for a long time; past this the terminal is
#: refused in words and the stat is left to finish on its own thread.
FOLDER_CHECK_WAIT_S = 10.0


def is_unc_or_device_path(raw: Any) -> bool:
    r"""C22-C12: pure lexical check rejecting NUL bytes, UNC shares
    (``\\``, ``//``, ``\/``, ``/\``), and Windows device/NT Object Manager
    prefixes (``\\?\``, ``\\.\``, ``\??\``, ``/??/``) cross-platform BEFORE
    any ``os.stat`` / ``Path.is_dir`` call so SMB/NTLM credentials never leak."""
    try:
        text = os.fspath(raw)
    except TypeError:
        text = str(raw or "")
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="surrogateescape")
    if not isinstance(text, str):
        text = str(text)
    if "\x00" in text:
        return True
    norm = text.lstrip().replace("/", "\\")
    return norm.startswith(("\\\\", "\\??\\")) or norm == "\\??"


def check_start_folder(cwd, *, wait_s: float | None = None, _stat=None) -> None:
    """Refuse (:class:`StartFolderGone`) a terminal whose folder is gone, is
    a file, cannot be opened, is a UNC/device path, or does not answer within
    ``wait_s`` (default :data:`FOLDER_CHECK_WAIT_S`). No folder (``""``/None)
    is the backend's default and passes. Called at the top of every real
    backend's ``start``, before any pipe, console or process exists. BLOCKING
    for at most the bound: the stat runs on its own daemon thread."""
    if not cwd:
        return
    folder = os.fspath(cwd)
    if is_unc_or_device_path(folder):
        named = f"'{str(folder)[:200]}'"
        raise StartFolderGone(
            f"Network share or device folders cannot be opened in a terminal ({named}). "
            "Choose a local folder on this PC and try again."
        )
    stat_fn = _stat or os.stat
    box: dict = {}
    done = threading.Event()

    def _probe() -> None:
        try:
            box["st"] = stat_fn(folder)
        except BaseException as exc:  # noqa: BLE001 — judged below
            box["exc"] = exc
        finally:
            done.set()

    threading.Thread(target=_probe, name="terminal-folder-check", daemon=True).start()
    named = f"'{folder[:200]}'"
    if not done.wait(FOLDER_CHECK_WAIT_S if wait_s is None else wait_s):
        raise StartFolderGone(
            f"The folder {named} is not answering (the drive or computer it is on "
            "may not be connected), so no terminal was opened. Try again once it "
            "is back, or choose another folder."
        )
    exc = box.get("exc")
    if exc is None:
        import stat as _stat_mod

        if _stat_mod.S_ISDIR(getattr(box.get("st"), "st_mode", 0)):
            return
        raise StartFolderGone(
            f"{named} is a file, not a folder, so no terminal was opened. "
            "Choose a folder and try again."
        )
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        raise StartFolderGone(
            f"The folder {named} no longer exists, so no terminal was opened. "
            "Choose a folder that exists and try again."
        ) from None
    if isinstance(exc, PermissionError):
        raise StartFolderGone(
            f"This PC does not let Iron Jarvis open the folder {named}, so no "
            "terminal was opened. Choose another folder."
        ) from None
    raise StartFolderGone(
        f"The folder {named} cannot be reached, so no terminal was opened. "
        "Choose another folder and try again."
    ) from None


def exit_says_pty_failed(code) -> bool:
    """Third plan TM11: could this exit code mean the TERMINAL failed (as
    opposed to the program in it ending by itself)? True for no code at all
    (nothing is known) and for a Windows start failure (an NTSTATUS error,
    0xC0000000 and up — e.g. 0xC0000142, "the program could not start in its
    console", what a shell with no console host ends with). False for an
    ordinary exit code (0, 1, 127 …) and for a POSIX signal (negative)."""
    if code is None:
        return True
    try:
        value = int(code)
    except (TypeError, ValueError):
        return True
    if value < 0:
        return False
    return (value & 0xFFFFFFFF) >= 0xC0000000


def _shell_words(argv0: str) -> str:
    """The shell's name as a person knows it, for :class:`ShellStartStuck`."""
    base = os.path.basename(str(argv0 or "")).lower()
    return {
        "pwsh.exe": "PowerShell",
        "powershell.exe": "Windows PowerShell",
        "cmd.exe": "Command Prompt",
        "wsl.exe": "WSL",
        "bash.exe": "Bash",
    }.get(base, os.path.basename(str(argv0 or "")) or "The shell")


def warm_conpty() -> bool:
    """Load the ConPTY DLLs now, on the calling thread (v1.418.1: the boot
    calls it before starting its restore threads). Never raises; True when
    ConPTY is available."""
    try:
        return conpty_available()
    except Exception:  # noqa: BLE001 — warming is an optimisation only
        return False


def _conpty_api():
    """kernel32's ConPTY surface, typed, on a PRIVATE ``WinDLL`` — argtypes set
    here never leak into another ctypes user in the process (``_win_job_for``
    has its own). Built once and lazily, so this module imports on every OS.
    v1.418.1: built under ``_CONPTY_API_LOCK`` (double-checked), so the DLLs
    are loaded by ONE thread, once."""
    if _CONPTY_API is not None:
        return _CONPTY_API
    with _CONPTY_API_LOCK:
        if _CONPTY_API is not None:
            return _CONPTY_API
        return _build_conpty_api()


def _build_conpty_api():
    global _CONPTY_API
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    class COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H, D, B = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    vp = ctypes.c_void_p
    k.CreatePipe.argtypes = [ctypes.POINTER(H), ctypes.POINTER(H), vp, D]
    k.CreatePipe.restype = B
    k.CreatePseudoConsole.argtypes = [COORD, H, H, D, ctypes.POINTER(vp)]
    k.CreatePseudoConsole.restype = ctypes.c_long  # HRESULT
    k.ResizePseudoConsole.argtypes = [vp, COORD]
    k.ResizePseudoConsole.restype = ctypes.c_long
    k.ClosePseudoConsole.argtypes = [vp]
    k.ClosePseudoConsole.restype = None
    k.InitializeProcThreadAttributeList.argtypes = [vp, D, D, ctypes.POINTER(ctypes.c_size_t)]
    k.InitializeProcThreadAttributeList.restype = B
    k.UpdateProcThreadAttribute.argtypes = [vp, D, ctypes.c_size_t, vp, ctypes.c_size_t, vp, vp]
    k.UpdateProcThreadAttribute.restype = B
    k.DeleteProcThreadAttributeList.argtypes = [vp]
    k.DeleteProcThreadAttributeList.restype = None
    k.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, vp, vp, vp, B, D, vp, wintypes.LPCWSTR, vp, vp,
    ]
    k.CreateProcessW.restype = B
    k.ReadFile.argtypes = [H, vp, D, ctypes.POINTER(D), vp]
    k.ReadFile.restype = B
    k.WriteFile.argtypes = [H, vp, D, ctypes.POINTER(D), vp]
    k.WriteFile.restype = B
    k.CloseHandle.argtypes = [H]
    k.CloseHandle.restype = B
    k.WaitForSingleObject.argtypes = [H, D]
    k.WaitForSingleObject.restype = D
    k.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(D)]
    k.GetExitCodeProcess.restype = B
    k.TerminateProcess.argtypes = [H, wintypes.UINT]
    k.TerminateProcess.restype = B
    calls, host, host_dir = k, "inbox", None
    host_pref = os.environ.get(CONPTY_HOST_ENV, "").strip().lower()
    if host_pref != "inbox":
        host_dir = _bundled_conpty_dir()
        if host_dir is not None:
            try:
                calls = _BundledConpty(k, ctypes.WinDLL(os.path.join(host_dir, "conpty.dll")))
                host = "bundled"
            except Exception:  # a DLL that will not load: the inbox host still works
                _log().warning("bundled conpty.dll unusable; using the inbox conhost", exc_info=True)
                calls, host_dir = k, None
    _CONPTY_API = SimpleNamespace(
        ctypes=ctypes,
        wintypes=wintypes,
        k32=calls,
        host=host,  # "bundled" (OpenConsole.exe) or "inbox" (kernel32's conhost)
        host_dir=host_dir,
        COORD=COORD,
        STARTUPINFOEXW=STARTUPINFOEXW,
        PROCESS_INFORMATION=PROCESS_INFORMATION,
    )
    return _CONPTY_API


def _bundled_conpty_dir() -> str | None:
    """The folder holding pywinpty's ``conpty.dll`` AND ``OpenConsole.exe``
    (``_internal/winpty`` in the frozen build — the .spec bundles both), or
    None. Half a bundle is no bundle: the DLL without its host exe fails every
    spawn. Found by import SPEC, so nothing is loaded just to look."""
    try:
        import importlib.util

        spec = importlib.util.find_spec("winpty")
        origin = getattr(spec, "origin", None) if spec is not None else None
        if not origin:
            return None
        folder = os.path.dirname(origin)
        if all(
            os.path.isfile(os.path.join(folder, name))
            for name in ("conpty.dll", "OpenConsole.exe")
        ):
            return folder
    except Exception:  # pragma: no cover - defensive
        pass
    return None


class _BundledConpty:
    """kernel32, except that the three pseudoconsole calls are answered by the
    bundled ``conpty.dll`` (which hosts each console in OpenConsole.exe). Same
    signatures; pipes, processes and ReadFile stay kernel32's."""

    def __init__(self, k32, dll) -> None:
        self._k32 = k32
        for mine, theirs in (
            ("CreatePseudoConsole", "ConptyCreatePseudoConsole"),
            ("ResizePseudoConsole", "ConptyResizePseudoConsole"),
            ("ClosePseudoConsole", "ConptyClosePseudoConsole"),
        ):
            fn = getattr(dll, theirs)
            ref = getattr(k32, mine)
            fn.argtypes, fn.restype = ref.argtypes, ref.restype
            setattr(self, mine, fn)

    def __getattr__(self, name):
        return getattr(self._k32, name)


def conpty_available() -> bool:
    """Does this OS offer ConPTY (Windows 10 1809+)? Probes; never spawns."""
    if sys.platform != "win32":
        return False
    try:
        _conpty_api()
        return True
    except Exception:  # AttributeError: kernel32 has no CreatePseudoConsole
        return False


def mark_conpty_broken() -> None:
    """Stop offering ConPTY for the rest of this process (see ``_CONPTY_BROKEN``)."""
    global _CONPTY_BROKEN
    _CONPTY_BROKEN = True


def _env_block(api, env: dict):
    """``env`` as a CreateProcessW UNICODE environment block (sorted, NUL-separated,
    double-NUL-terminated). Built from bytes so embedded NULs survive."""
    items = sorted(((str(k), str(v)) for k, v in env.items()), key=lambda kv: kv[0].upper())
    text = "".join(f"{k}={v}\0" for k, v in items if k and "=" not in k[1:]) + "\0"
    raw = text.encode("utf-16-le")
    return api.ctypes.create_string_buffer(raw, len(raw) + 2)


#: v1.407.1: Store (packaged) programs start one at a time in this process
#: (two AppX activations into one container were in every caught hang).
_PACKAGED_SPAWN = threading.Lock()

#: v1.418.1 (a USER BUG): the longest a Store shell waits for another one
#: that is still starting. Windows has left that start hanging for hours
#: (2026-10-31: three restores never returned), and a plain ``with`` made
#: every later PowerShell terminal — a New terminal press included — wait
#: behind it forever. Past this, the new one is refused in plain words
#: (:class:`ShellStartStuck`). A normal start takes well under a second.
PACKAGED_SPAWN_WAIT_S = 15.0


class ConPtyBackend:
    """Windows ConPTY straight from kernel32 (v1.248.0): BYTES in and out, and
    a reader thread that PUSHES each chunk to the session.

    ``pushes_output`` tells :class:`~iron_jarvis.terminals.session.TerminalSession`
    to hand over its ingest callback (``set_output_handler``) before ``start``;
    nothing polls ``read_nonblocking`` (it serves only a handler-less caller).

    Lifecycle. A WAITER thread blocks on the shell's process handle; when the
    shell exits (on its own, or through :meth:`kill`) it records the exit code
    and closes the pseudoconsole. That closes the console for every process
    still attached to it — a CLI the shell started, a build — which is the
    tree kill ConPTY gives for free (the pipe backend needs a Job for it), and
    it ends the READER: ConPTY holds the output pipe open until it is closed,
    so the reader drains the last output and then sees EOF
    (``output_finished``). A GUI app launched from the pane (``code .``) has
    its own window and no console, and is deliberately left running.
    """

    pushes_output = True

    #: v1.333.0: start the shell below normal priority (a pane an AGENT
    #: opened); everything it starts inherits that class. Set before start.
    below_normal = False

    def __init__(self) -> None:
        # v1.333.0: the pane's Job (terminals/pane_jobs.py) — everything the
        # shell starts, including what leaves its console, so a close can stop
        # the hidden ones. None = no job (switched off or unavailable).
        self._job: int | None = None
        self._own_host = 0
        self._hpc = None  # HPCON (ctypes.c_void_p), made in start()
        self._in_write: int | None = None
        self._out_read: int | None = None
        self._hproc: int | None = None
        self.pid: int | None = None
        self._exit_code: int | None = None
        self._started = False
        self._exited = threading.Event()
        self._eof = threading.Event()
        # `_lock`: the process handle, the pty's one close, resize.
        # `_in_lock`: the input handle — a write that blocks (a hung console)
        # must never block kill(), which is how the user gets out of it.
        self._lock = threading.Lock()
        self._in_lock = threading.Lock()
        self._pty_closed = False
        self._on_output = None
        self._on_eof = None
        self._queue: "queue.Queue[bytes]" = queue.Queue()

    def set_output_handler(self, on_output, on_eof=None) -> None:
        """``on_output(bytes)`` is called from the reader thread for every
        chunk; ``on_eof()`` once, when the output has ended. Set before start."""
        self._on_output = on_output
        self._on_eof = on_eof

    @property
    def output_finished(self) -> bool:
        """The reader has seen EOF: every byte the PTY produced was delivered."""
        return self._eof.is_set()

    def start(
        self,
        argv: list[str],
        cwd: str,
        env: dict | None,
        cols: int,
        rows: int,
    ) -> None:
        # Third plan TM7: a folder that is gone is refused in words BEFORE a
        # pipe or a pseudoconsole exists (CreateProcessW answered WinError 267).
        check_start_folder(cwd)
        if sys.platform != "win32":
            raise ConPtyUnavailable("ConPTY is Windows-only")
        try:
            api = _conpty_api()
        except Exception as exc:  # no CreatePseudoConsole on this Windows
            raise ConPtyUnavailable(f"ConPTY is unavailable: {exc}") from exc
        ctypes, wintypes, k = api.ctypes, api.wintypes, api.k32
        in_read, in_write = wintypes.HANDLE(), wintypes.HANDLE()
        out_read, out_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not k.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), None, _CONPTY_PIPE_BYTES):
            raise ConPtyUnavailable(f"CreatePipe failed ({ctypes.get_last_error()})")
        if not k.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), None, _CONPTY_PIPE_BYTES):
            err = ctypes.get_last_error()
            k.CloseHandle(in_read)
            k.CloseHandle(in_write)
            raise ConPtyUnavailable(f"CreatePipe failed ({err})")
        self._hpc = ctypes.c_void_p()
        hr = k.CreatePseudoConsole(
            api.COORD(_clamp_dim(cols), _clamp_dim(rows)), in_read, out_write, 0,
            ctypes.byref(self._hpc),
        )
        # The pseudoconsole holds its own duplicates of these two ends.
        k.CloseHandle(in_read)
        k.CloseHandle(out_write)
        if hr != 0:
            k.CloseHandle(in_write)
            k.CloseHandle(out_read)
            raise ConPtyUnavailable(
                f"CreatePseudoConsole failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
            )
        self._in_write = in_write.value
        self._out_read = out_read.value
        from . import pane_jobs
        from .app_alias import direct_argv, is_packaged

        # v1.407.1 (a USER BUG: Build stuck, then "isn't responding"). A Store
        # (packaged) program, e.g. WindowsApps\pwsh.exe, is NEVER asked to be
        # born in the pane's job: Windows refuses to add it to its Desktop
        # AppX container (0x80070005, measured — alias or direct) and the old
        # code then retried without the job, so these panes never had a job
        # anyway, and every hung start the boot watch caught was inside that
        # refused first attempt (backend:start > _spawn with the job). Two
        # such activations at once into one container were in every catch,
        # so a packaged spawn also runs one at a time (`_PACKAGED_SPAWN`).
        argv = direct_argv(list(argv))
        packaged = is_packaged(argv[0]) if argv else False
        self._job = None if packaged else pane_jobs.create_job()
        try:
            try:
                if packaged:
                    if not _PACKAGED_SPAWN.acquire(timeout=PACKAGED_SPAWN_WAIT_S):
                        raise ShellStartStuck(
                            f"{_shell_words(argv[0])} is still starting another "
                            f"terminal and has not finished after "
                            f"{PACKAGED_SPAWN_WAIT_S:g} s, so Windows may be stuck "
                            "starting it. This terminal did not open. Try again in "
                            "a moment, pick another shell, or restart Iron Jarvis."
                        )
                    try:
                        self._spawn(api, argv, cwd, env, None)
                    finally:
                        _PACKAGED_SPAWN.release()
                else:
                    self._spawn(api, argv, cwd, env, self._job)
            except ConPtyUnavailable:
                raise
            except OSError:
                if self._job is None:
                    raise
                # A Windows that refuses the job attribute (or a program
                # that cannot start inside a job): the pane matters more
                # than its job — start it exactly as before v1.333.0. A bad
                # command or folder fails here the same way again.
                pane_jobs.close_job(self._job)
                self._job = None
                self._spawn(api, argv, cwd, env, None)
        except BaseException:
            pane_jobs.close_job(self._job)
            self._job = None
            k.ClosePseudoConsole(self._hpc)
            self._pty_closed = True
            k.CloseHandle(self._in_write)
            k.CloseHandle(self._out_read)
            self._in_write = self._out_read = None
            raise
        self._started = True
        threading.Thread(target=self._read_loop, name="conpty-read", daemon=True).start()
        threading.Thread(target=self._wait_loop, name="conpty-wait", daemon=True).start()

    def _spawn(self, api, argv, cwd, env, job: int | None = None) -> None:
        ctypes, k = api.ctypes, api.k32
        count = 2 if job else 1
        size = ctypes.c_size_t(0)
        k.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
        attrs = ctypes.create_string_buffer(size.value)
        if not k.InitializeProcThreadAttributeList(attrs, count, 0, ctypes.byref(size)):
            raise ConPtyUnavailable(
                f"InitializeProcThreadAttributeList failed ({ctypes.get_last_error()})"
            )
        # The job list's VALUE is a pointer to an array of handles; it must
        # stay alive until CreateProcessW has read it.
        job_list = (ctypes.c_void_p * 1)(job) if job else None
        try:
            # The VALUE is the HPCON itself, not a pointer to it.
            if not k.UpdateProcThreadAttribute(
                attrs, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, self._hpc,
                ctypes.sizeof(ctypes.c_void_p), None, None,
            ):
                raise ConPtyUnavailable(
                    f"UpdateProcThreadAttribute failed ({ctypes.get_last_error()})"
                )
            # v1.333.0: the shell is BORN in the pane's job (no assignment
            # race): everything it starts joins it, even what leaves the
            # console (terminals/pane_jobs.py). A plain OSError, never
            # ConPtyUnavailable — a refused job must not switch ConPTY off.
            if job_list is not None and not k.UpdateProcThreadAttribute(
                attrs, 0, _PROC_THREAD_ATTRIBUTE_JOB_LIST, job_list,
                ctypes.sizeof(job_list), None, None,
            ):
                raise OSError(
                    f"UpdateProcThreadAttribute(JOB_LIST) failed ({ctypes.get_last_error()})"
                )
            si = api.STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(api.STARTUPINFOEXW)
            # NULL std handles + STARTF_USESTDHANDLES: the child gets the
            # pseudoconsole's handles — never the daemon's own stdout/stderr,
            # which the desktop app redirects to a log and a child would
            # otherwise inherit, printing into the log instead of the pane.
            si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
            pi = api.PROCESS_INFORMATION()
            cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
            block = _env_block(api, env) if env is not None else None
            flags = _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
            if self.below_normal:
                from ..core.procs import priority_flags

                flags |= priority_flags(background=True)
            if not k.CreateProcessW(
                None, cmdline, None, None, False, flags, block, cwd or None,
                ctypes.byref(si), ctypes.byref(pi),
            ):
                # The command or the folder — NOT a ConPTY failure.
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k.DeleteProcThreadAttributeList(attrs)
        k.CloseHandle(pi.hThread)
        self._hproc = pi.hProcess
        self.pid = int(pi.dwProcessId)

    def _read_loop(self) -> None:
        api = _conpty_api()
        ctypes, k = api.ctypes, api.k32
        buf = ctypes.create_string_buffer(_CONPTY_READ_BYTES)
        n = api.wintypes.DWORD(0)
        handle = self._out_read
        try:
            while True:
                # Blocks without the GIL (ctypes releases it) until ConPTY
                # writes — no poll, no sleep.
                if not k.ReadFile(handle, buf, _CONPTY_READ_BYTES, ctypes.byref(n), None):
                    break  # ERROR_BROKEN_PIPE: the pseudoconsole was closed
                if not n.value:
                    continue
                data = ctypes.string_at(buf, n.value)
                handler = self._on_output
                if handler is None:
                    self._queue.put(data)
                    continue
                try:
                    handler(data)
                except Exception:  # noqa: BLE001 — a consumer bug must not end the stream
                    _log().debug("conpty output handler raised", exc_info=True)
        finally:
            self._out_read = None
            k.CloseHandle(handle)
            self._eof.set()
            eof = self._on_eof
            if eof is not None:
                try:
                    eof()
                except Exception:  # noqa: BLE001
                    _log().debug("conpty eof handler raised", exc_info=True)

    def _wait_loop(self) -> None:
        api = _conpty_api()
        k = api.k32
        k.WaitForSingleObject(self._hproc, _INFINITE)
        code = api.wintypes.DWORD(0)
        if k.GetExitCodeProcess(self._hproc, api.ctypes.byref(code)):
            self._exit_code = int(code.value)
        self._exited.set()
        self._close_pty()
        with self._lock:
            handle, self._hproc = self._hproc, None
        if handle:
            k.CloseHandle(handle)

    def _close_pty(self) -> None:
        """Close the pseudoconsole exactly once: every console process still
        attached goes down, and the reader drains to EOF."""
        with self._lock:
            if self._pty_closed or self._hpc is None:
                return
            self._pty_closed = True
        api = _conpty_api()
        # Older Windows blocks here until the output pipe is drained — the
        # reader thread is doing exactly that, so it returns.
        api.k32.ClosePseudoConsole(self._hpc)
        with self._in_lock:  # a write blocked on the dead console has returned now
            handle, self._in_write = self._in_write, None
        if handle:
            api.k32.CloseHandle(handle)

    def write(self, data: str | bytes) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not data:
            return
        api = _conpty_api() if sys.platform == "win32" else None
        if api is None:
            return
        ctypes, k = api.ctypes, api.k32
        written = api.wintypes.DWORD(0)
        with self._in_lock:
            handle = self._in_write
            if not handle:
                return  # closed or never started: a dead PTY swallows input
            view = memoryview(data)
            while view:
                chunk = bytes(view[:_CONPTY_PIPE_BYTES])
                if not k.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None):
                    return  # the console is going away — same as pywinpty's EOFError path
                view = view[written.value:]

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        """Only for a caller that installed no handler — the session never polls."""
        buf = bytearray()
        while len(buf) < max_bytes:
            try:
                buf += self._queue.get_nowait()
            except queue.Empty:
                break
        return bytes(buf)

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = clamp_terminal_size(cols, rows)
        with self._lock:
            if self._pty_closed or self._hpc is None:
                return
            api = _conpty_api()
            api.k32.ResizePseudoConsole(self._hpc, api.COORD(_clamp_dim(cols), _clamp_dim(rows)))

    def is_alive(self) -> bool:
        return self._started and not self._exited.is_set()

    def kill(self) -> None:
        """Terminate the shell; the waiter then closes the pseudoconsole, which
        takes every console process attached to it. Idempotent — the manager
        kills a closed pane and ``kill_all`` kills it again at shutdown."""
        if not self._started:
            return
        if self._job is not None and not self._own_host and self.is_alive():
            # The pane's own console, read while the shell can still name it:
            # the close-time sweep must not mistake it for a window (review).
            from . import pane_jobs

            self._own_host = pane_jobs.console_host_pid(self.pid or 0)
        with self._lock:
            handle = self._hproc
            alive = handle is not None and not self._exited.is_set()
            if alive:
                _conpty_api().k32.TerminateProcess(handle, 1)
        if not alive:
            self._close_pty()
        self.stop_background()

    #: How long a close waits for the shell to be gone before it sweeps the
    #: job (TerminateProcess is asynchronous; this is a bound, not a pace).
    _KILL_SETTLE_S = 2.0

    def stop_background(self) -> None:
        """v1.333.0, the user's decision: closing a pane stops the HIDDEN
        background processes it started (``Start-Process``, a detached dev
        server) and never one with a visible window — see
        terminals/pane_jobs.py. Once per pane: the second ``kill`` (the
        manager's close, then ``kill_all`` at shutdown) finds no job. Also
        called by the manager for a pane whose shell ended ON ITS OWN and is
        dropped from the retained list without anyone closing it."""
        from . import pane_jobs

        with self._lock:
            job, self._job = self._job, None
        if job is None:
            return
        try:
            self._exited.wait(self._KILL_SETTLE_S)
            # Every process still ATTACHED to the console goes with it first.
            self._close_pty()
            pane_jobs.stop_hidden(job, own_host=self._own_host)
        finally:
            pane_jobs.close_job(job)

    def background_members(self) -> list[list]:
        """``[pid, start time]`` of what a daemon CRASH would leave running
        from this pane: its job's members outside the pane's own console
        (pane_jobs.background_members). Empty without a job."""
        from . import pane_jobs

        job = self._job
        if job is None or not self.is_alive():
            return []
        if not self._own_host and self.pid:
            self._own_host = pane_jobs.console_host_pid(self.pid)
        return pane_jobs.background_members(job, own_host=self._own_host, shell_pid=self.pid)

    @property
    def exit_code(self) -> int | None:
        return self._exit_code


MIN_TERMINAL_COLS = 1
MAX_TERMINAL_COLS = 1000
MIN_TERMINAL_ROWS = 1
MAX_TERMINAL_ROWS = 500


def clamp_terminal_size(cols: Any, rows: Any) -> tuple[int, int]:
    """Clamp terminal dimensions to safe bounds (C11-C10: ``1..1000`` cols by
    ``1..500`` rows) so POSIX ``struct.pack('HHHH')`` never raises, ConPTY
    signed ``c_short`` COORD never wraps, and ``terminals.json`` never persists
    corrupted geometry. Rejects booleans and non-numeric values."""
    if isinstance(cols, bool) or isinstance(rows, bool):
        raise ValueError("terminal dimensions must be integers")
    c = int(cols)
    r = int(rows)
    return (
        max(MIN_TERMINAL_COLS, min(c, MAX_TERMINAL_COLS)),
        max(MIN_TERMINAL_ROWS, min(r, MAX_TERMINAL_ROWS)),
    )


def _clamp_dim(n) -> int:
    """A COORD field is a SHORT; a nonsense size must not wrap negative."""
    try:
        return max(1, min(int(n), 32767))
    except (TypeError, ValueError):
        return 80


def _log():
    import logging

    return logging.getLogger(__name__)


def _winpty_importable() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("winpty") is not None
    except Exception:  # pragma: no cover - defensive
        return False


def default_backend() -> PtyBackend:
    """Pick the best backend for this OS *without* spawning anything.

    Windows → :class:`ConPtyBackend` (v1.248.0: kernel32's ConPTY, bytes,
    event-driven) when the OS has it and it has not failed to START in this
    process; else :class:`WinPtyBackend` (pywinpty) if importable; else
    :class:`PipeBackend`. ``IRONJARVIS_PTY_BACKEND=pywinpty`` forces pywinpty
    — the escape hatch if the raw backend misbehaves on some machine — and
    ``=pipe`` forces the pipe shell. POSIX → :class:`PosixPtyBackend`;
    otherwise :class:`PipeBackend`.
    """
    if sys.platform == "win32":
        forced = os.environ.get(PTY_BACKEND_ENV, "").strip().lower()
        if forced == "pipe":
            return PipeBackend()
        winpty_ok = _winpty_importable()
        if forced in ("pywinpty", "winpty") and winpty_ok:
            return WinPtyBackend()
        if not _CONPTY_BROKEN and conpty_available():
            return ConPtyBackend()
        if winpty_ok:
            return WinPtyBackend()
        return PipeBackend()
    if os.name == "posix":
        return PosixPtyBackend()
    return PipeBackend()  # pragma: no cover - exotic platforms
