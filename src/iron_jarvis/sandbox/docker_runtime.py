"""Docker container sandbox (§16) — strong isolation, degrades gracefully.

29-a (R3.9, idea 29) REWROTE IT ON THE ENGINE'S OWN PROGRAM. It used the
Python ``docker`` library, which the packaged app leaves out
(``packaging/ironjarvis.spec``), so in the installed app ``available()`` was
always False: the advanced "Sandbox runtime: Docker" setting did nothing and
a low-trust ``shell`` was always refused. It now drives ``docker`` or
``podman`` as a child process through ``core/procs``, the way the sealed room
does (``sandbox/room``):

* :meth:`DockerSandbox.available` is the room's own answer
  (``room.status()``: a Linux-container engine answered ``info``, bounded and
  remembered a minute). Never raises.
* :meth:`DockerSandbox.run` is ONE ``run --rm`` through ``procs.run``,
  bounded, with the shell tool's stop seams (``on_spawn`` / ``cancelled``): a
  time-out or a Stop removes the box (``rm -f``, which kills what runs in
  it), then the client. Its line (:func:`sandbox_argv`, PURE) keeps the
  room's rules: every capability dropped, privileges cannot grow, a process
  limit, memory and CPU caps, no engine socket, no home folder, nothing of
  the PC's environment, the folder's ``.git`` read-only, and the network
  NONE unless the policy says ``allow`` (F13: ``ask`` is fail-closed). The
  image is never downloaded here (``--pull never``): one that is not on this
  PC is said in words (D-29.3: a download needs a yes that names it).

How a result reads when NO program was started is unchanged (:data:`NOT_STARTED`,
read by ``harness/finish``).
"""

from __future__ import annotations

import os
import secrets
import time
from pathlib import Path
from typing import Any

from .base import Sandbox, SandboxResult
from .policy import SandboxPolicy

#: How this runtime's result reads when NO program was started: Docker could
#: not be reached, or the container could not be made. The words are the
#: whole of the result's output and stand first in it; a reader that must
#: tell "the command failed" from "nothing ran" looks for them
#: (``harness/finish``), since the return code alone cannot say (127 and 1
#: are also a program's own).
UNAVAILABLE = "docker unavailable: "
RUN_FAILED = "docker run failed: "
NOT_STARTED = (UNAVAILABLE, RUN_FAILED)

#: The image a command runs in (kept from before; never downloaded here).
DEFAULT_IMAGE = "python:3.12-slim"
#: The engine's own exit code for "the box could not be made" (``docker run``
#: answers 125 when the engine itself failed; 126/127 are the command's).
ENGINE_FAILED = 125
#: Every box this runtime makes is named with this prefix (the sealed room's
#: ``ij-room-`` prefix, so only the app's own boxes are ever removed).
NAME_PREFIX = "ij-room-sb-"
#: How long the removal of a box after a time-out or a Stop may take.
REMOVE_TIMEOUT_S = 30.0


def _cpus(policy: SandboxPolicy) -> str:
    """F13: the CPU-seconds budget over the wall-clock timeout, as ``--cpus``
    (at least 0.01)."""
    basis = max(float(policy.timeout_s), 1.0)
    value = max(0.01, float(policy.cpu_seconds) / basis)
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0.01"


def _is_git_link_or_outside(folder: Path, git: Path) -> bool:
    """True when ``<folder>/.git`` is a symlink, Windows NTFS junction/mount
    point, or resolves outside ``folder`` (C10-C4). Fails closed on OSError."""
    try:
        if git.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction) and isjunction(git):
            return True
        if os.name == "nt":
            st = os.lstat(git)
            reparse_tag = getattr(st, "st_reparse_tag", 0)
            # IO_REPARSE_TAG_MOUNT_POINT (0xA0000003) / IO_REPARSE_TAG_SYMLINK (0xA000000C)
            if reparse_tag in (0xA0000003, 0xA000000C):
                return True
        folder_real = folder.resolve()
        git_real = git.resolve()
        try:
            git_real.relative_to(folder_real)
        except ValueError:
            return True
        if git_real == folder_real:
            return True
    except OSError:
        return True
    return False


def sandbox_argv(
    engine_cmd: Any, *, name: str, image: str, folder: str, policy: SandboxPolicy, command: str,
    token: str, user: str = "",
) -> list[str]:
    """The ONE command line of a sandboxed command. PURE (and pinned by
    ``tests/test_docker_sandbox_cli.py``): ``folder`` is the only folder of
    the PC in it (at ``/workspace``; its ``.git``, when it has one, bound
    read-only over itself), the network is none unless the policy allows it,
    every capability is dropped and privileges cannot grow."""
    from . import room as R

    image = R.check_image(image)
    argv = [
        *R._cmd_of(engine_cmd), "run", "--rm", "--name", name, "--label", "ironjarvis.room=sandbox",
        "--pull", "never",
    ]
    if policy.internet != "allow":
        argv += ["--network", "none"]
    argv += [
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(R.PIDS_LIMIT), "--memory", f"{int(policy.memory_mb)}m", "--cpus", _cpus(policy),
        "--user", user or R._host_user(), "-w", R.WORKSPACE, "-e", f"HOME={R.ROOM_HOME}",
        "--mount", f"type=bind,src={R._mount_src(folder)},dst={R.WORKSPACE}",
    ]
    folder_path = Path(folder)
    git = folder_path / ".git"
    if os.path.lexists(git):
        if _is_git_link_or_outside(folder_path, git):
            raise R.RoomRefused(
                "the workspace's .git entry is a link or points outside the workspace, "
                "so Iron Jarvis will not mount it into the sandbox"
            )
        argv += ["--mount", f"type=bind,src={R._mount_src(str(git))},dst={R.WORKSPACE}/.git,readonly"]
    argv += [
        "--tmpfs", "/tmp:rw,exec,size=1024m,mode=1777",
        "--tmpfs", f"{R.ROOM_HOME}:rw,exec,size=512m,mode=1777",
        "--entrypoint", "sh", image, "-c", R.WRAPPER, "ij", token, str(command),
    ]
    return argv


class DockerSandbox(Sandbox):
    """Execute commands in a one-shot container with ``cwd`` mounted at /workspace."""

    def __init__(
        self, policy: SandboxPolicy | None = None, image: str = DEFAULT_IMAGE
    ) -> None:
        self.policy = policy or SandboxPolicy()
        self.image = image

    def available(self) -> bool:
        """True iff a LINUX-container engine (Docker or Podman) answers; a
        Windows-containers engine cannot run the Linux image and reads as
        unavailable. The sealed room's own probe (bounded, remembered a
        minute). Never raises."""
        try:
            from . import room as R

            return bool(R.container_status().ready)  # 29-c: an image needs Docker or Podman
        except Exception:  # noqa: BLE001 — unknown is "not available"
            return False

    def run(
        self, command: str, *, cwd: Path, timeout: float | None = None, on_spawn: Any = None,
        cancelled: Any = None,
    ) -> SandboxResult:
        """Run ``command`` in a one-shot box holding ``cwd``. BLOCKING; never
        raises. A time-out or a Stop removes the box, then the client."""
        from ..core import procs
        from . import room as R

        start = time.monotonic()

        def _nothing(prefix: str, why: str, code: int) -> SandboxResult:
            return SandboxResult(stderr=f"{prefix}{why}", returncode=code, duration_s=time.monotonic() - start)

        try:
            st = R.container_status()  # 29-c: never bubblewrap (this room runs an image)
            if not st.ready or st.engine is None:
                return _nothing(UNAVAILABLE, st.reason or R.NO_ENGINE, 127)
            eng = st.engine
            folder = R.check_workspace(Path(cwd).resolve())
            if not R.image_present(self.image):
                # On a real engine that died mid-TTL, `docker image inspect`
                # exits non-zero and `image_present` returns False before
                # `procs.run` ever runs. Re-probe immediately so a dead daemon
                # invalidates the cache and reports UNAVAILABLE (allowing
                # non-isolated fallback while keeping low-trust fail-closed).
                st_now = R.container_status(refresh=True)
                if not st_now.ready or st_now.engine is None:
                    return _nothing(UNAVAILABLE, st_now.reason or R.NO_ENGINE, 127)
                return _nothing(RUN_FAILED, (
                    f"the image {self.image} is not on this PC, and Iron Jarvis does not download one without "
                    "your yes"), 1)
            token = secrets.token_hex(8)
            name = f"{NAME_PREFIX}{token}"
            argv = sandbox_argv(eng.cmd, name=name, image=self.image, folder=folder, policy=self.policy,
                                command=command, token=token)
        except R.RoomRefused as exc:
            return _nothing(RUN_FAILED, str(exc), 1)
        except Exception as exc:  # noqa: BLE001 — never raise out of run()
            return _nothing(UNAVAILABLE, f"{type(exc).__name__}: {exc}", 127)

        limit = timeout if timeout is not None else self.policy.timeout_s
        extra: dict[str, Any] = {}
        if on_spawn is not None:
            extra["on_spawn"] = on_spawn
        if cancelled is not None:
            extra["cancelled"] = cancelled

        def _remove() -> None:
            try:
                procs.run([*eng.cmd, "rm", "-f", name], timeout=REMOVE_TIMEOUT_S, env=R.engine_env())
            except Exception:  # noqa: BLE001 — the engine's own --rm still ends it
                pass

        try:
            r = procs.run(argv, timeout=limit, env=R.engine_env(), **extra)
        except OSError as exc:
            # Engine vanished or failed to spawn mid-TTL: drop cached status so
            # subsequent calls re-probe instead of repeating stale hits.
            R.forget_status()
            return _nothing(UNAVAILABLE, f"{eng.label} could not be started ({type(exc).__name__})", 127)
        except BaseException:
            _remove()
            raise
        stopped = bool(r.timed_out or r.cancelled or (cancelled is not None and cancelled()))
        if stopped:
            _remove()
        if r.returncode == ENGINE_FAILED and not stopped:
            # The engine could not make the box: nothing ran. Re-probe if the
            # daemon itself went down mid-TTL so callers learn it is unavailable.
            if not R.container_status(refresh=True).ready:
                return _nothing(UNAVAILABLE, R._first_line(r.stderr or r.stdout) or R.NO_ENGINE, 127)
            return _nothing(RUN_FAILED, R._first_line(r.stderr or r.stdout) or "the box could not be made", 1)
        return SandboxResult(
            stdout=procs.text(r.stdout), stderr=procs.text(r.stderr),
            returncode=r.returncode if r.returncode is not None else -1,
            timed_out=bool(r.timed_out), duration_s=time.monotonic() - start,
        )


__all__ = ["DEFAULT_IMAGE", "DockerSandbox", "NOT_STARTED", "RUN_FAILED", "UNAVAILABLE", "sandbox_argv"]
