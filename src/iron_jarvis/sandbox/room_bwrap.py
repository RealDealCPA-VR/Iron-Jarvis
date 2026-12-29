"""THE SEALED ROOM ON LINUX WITHOUT A CONTAINER PROGRAM (next leaps 29-c,
master plan R5.20, idea 29).

On a Linux PC with no working Docker or Podman, the sealed room is made by
BUBBLEWRAP (the ``bwrap`` program; the package is named ``bubblewrap``, and
the Linux app's ``.deb`` recommends it). Nothing is downloaded and nothing is
set up: there is no image and no setup step. Each command of a sealed
session runs under its own ``bwrap`` through ``core/procs`` (bounded, killed
as a tree) with exactly this (:func:`room_argv`, pinned by
``tests/test_sealed_room_bwrap``):

* ``--unshare-all --die-with-parent --new-session``: its own network (only
  the loopback: no way out), its own processes, users and host name; it dies
  with the app; it cannot reach the terminal it came from; and no capability
  (never a ``--cap-add``). That last holds only for an ordinary user:
  bubblewrap started by the PC's administrator (root) keeps every power the
  administrator has, so Iron Jarvis running as root never uses this room at
  all (:func:`probe` answers :data:`AS_ADMIN` before bubblewrap is started;
  review of 29-c);
* the PC's own system folders READ-ONLY (``/usr``, ``/etc``, ``/opt``, ... —
  :data:`SYSTEM_DIRS`; a folder that is a link stays a link), a fresh
  ``/proc``, a minimal ``/dev`` and an empty ``/tmp`` and home;
* the session's own copy of the folder at ``/workspace`` (read-write), its
  ``.git`` link READ-ONLY over ``/workspace/.git``, and the room's own copy
  of the history at ``/room/git`` (``GIT_DIR``) — the same three as the
  Docker room's (``sandbox/room``);
* the MAIN folder's ``.venv`` and ``node_modules`` READ-ONLY at their place in
  ``/workspace`` (the ``.venv`` also at its own path, which its programs name
  inside them), in place of ``harness/main_env``'s PATH trick on the PC; and
  the Python that ``.venv`` was made from and the Node on the PC's PATH when
  they live in the home folder (``~/.pyenv/...``, uv's own Pythons, nvm's
  Node), each read-only, only that program's own folder (:func:`tool_prefix`);
* NO environment of the PC's: the line starts ``env -i`` and names every
  variable the room gets (:func:`room_env`).

Never the home folder, the main folder itself, ``/run`` or ``/var`` (where
the sockets of the PC's services are), ``--share-net``, a ``--dev-bind`` or an
added capability (:data:`NEVER_FLAGS`).

WEAKER THAN A CONTAINER, AND SAID SO: it hides the network and every folder
of the PC it does not show (review 4 of 29-c: it SHOWS the system folders,
the main folder's packages and a borrowed program's folder read-only, so no
sentence of it says "only the copy" or "none of your other files"), but
every command shares the PC's own system core (the kernel) with the user's
other programs, so a fault in that core could reach out where a Docker or
Podman room's small Linux machine could not. The record and
Settings say it in those words (``harness/night_room.SEALED_BWRAP``,
:data:`WEAKER`).

EACH COMMAND IS ITS OWN ROOM. A command's processes end with it (``bwrap``
with ``--die-with-parent`` stops its process space when the command ends, and
a Stop kills its whole tree on the PC), so nothing it leaves running outlives
it, and a program started in the background has a network of its own: no
other command, and no page on this PC, can reach a port it serves. So this
room has NO page door (``has_door`` False).

Every call here BLOCKS: callers on the event loop use ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..core import procs
from . import room as R
from .base import SandboxResult

log = logging.getLogger(__name__)

#: The kind of room this is (a session's spec ``kind``; ``Status.kind``).
KIND = "bwrap"
#: Its program's name as the screen says it.
LABEL = "bubblewrap"
#: The program looked for on PATH. Empty: not looked for at all (the test
#: suite sets it empty for the whole run, as it points Docker at a dead port,
#: so the same code is judged everywhere; a test of this room sets it back).
NAMES: tuple[str, ...] = ("bwrap",)
#: How long the probe may take.
PROBE_TIMEOUT_S = 8.0
#: The PC's system folders the room holds read-only, when they exist.
SYSTEM_DIRS: tuple[str, ...] = (
    "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt", "/nix",
)
#: What this room's line never holds (``tests/test_sealed_room_bwrap``).
NEVER_FLAGS: tuple[str, ...] = (
    "--share-net", "--dev-bind", "--dev-bind-try", "--cap-add", "--bind-try", "--userns", "--as-pid-1",
)
#: Where a program's own folder is never borrowed from (a service's socket
#: lives under /run; the kernel's own files).
NEVER_TOOLS: tuple[str, ...] = ("/run", "/proc", "/sys", "/dev")
#: The PATH every command starts with (the borrowed folders go first).
BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
#: The environment the ``env`` and ``bwrap`` programs themselves start with
#: (the app's own, a frozen build's library path above all, never reaches them).
HOST_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
#: The programs the line starts with.
ENV_PROGRAMS: tuple[str, ...] = ("/usr/bin/env", "/bin/env")
SHELL = "/bin/sh"
#: A home-folder top folder a program's own folder is never taken from.
PRIVATE_TOPS = frozenset({
    ".ssh", ".gnupg", ".aws", ".azure", ".config", ".kube", ".docker", ".password-store", ".mozilla",
    ".netrc", ".git-credentials", ".ironjarvis", "Documents", "Desktop", "Downloads", "Pictures", "Music",
    "Videos", "snap",
})
#: C18-A9 (P1): Explicit allowlist of known runtime-manager roots under a
#: user's home folder from which a borrowed tool prefix may be read-only bound
#: into bubblewrap's sealed room. Arbitrary user directories (Clients, Work,
#: other repos) are never bind-mounted.
ALLOWED_HOME_TOOL_ROOTS: tuple[tuple[str, ...], ...] = (
    (".pyenv",),
    (".local", "share", "uv"),
    (".local", "share", "mise"),
    (".local", "share", "fnm"),
    (".local", "share", "rtx"),
    (".nvm",),
    (".fnm",),
    (".volta",),
    (".asdf",),
    (".mise",),
    (".conda",),
    ("miniconda3",),
    ("anaconda3",),
    ("miniforge3",),
    ("mambaforge",),
    (".rye",),
    (".cargo",),
    (".rustup",),
    (".sdkman",),
    (".rbenv",),
    (".nodenv",),
)
#: Known non-home runtime roots outside ``SYSTEM_DIRS`` allowed for borrowed tools.
ALLOWED_SYSTEM_TOOL_ROOTS: tuple[str, ...] = (
    "/usr/local",
    "/opt/homebrew",
    "/home/linuxbrew",
)

#: Why there is no room (each the start of a sentence that says why).
NOT_LINUX = "bubblewrap's sealed room is for Linux only."
NOT_FOUND = "bubblewrap is not installed on this PC."
SLOW = "bubblewrap did not answer within {s} seconds, so the sealed room cannot start."
#: Review of 29-c: bubblewrap's own words name the PC's insides (namespaces,
#: the kernel), so the screen says what they mean and the log keeps them.
BLOCKED = "bubblewrap is installed, but this PC's settings do not let it make a sealed room."
OPEN_NETWORK = "bubblewrap is installed, but the room it made could still reach a network, so it is not used."
#: Review of 29-c: the room listed no network at all (on a PC whose own
#: programs live where the room does not show them, the probe's ``cat`` is
#: not found): it could not be checked, which is never "a network".
UNCHECKED = (
    "bubblewrap is installed, but Iron Jarvis could not check that the room it made has no network, so it is "
    "not used."
)
#: Review of 29-c: bubblewrap started by the PC's administrator (root) keeps
#: every power the administrator has, so its room is not sealed.
AS_ADMIN = (
    "bubblewrap is installed, but Iron Jarvis is running as this PC's administrator (root), and a room bubblewrap "
    "makes for the administrator keeps the administrator's powers, so it is not used."
)
#: Review of 29-c: Iron Jarvis's own folder inside a system folder: every
#: command would see it (its keys and records), so no room is made at all
#: (``room.bwrap_status``, for every door, Settings and the doctor alike).
HOME_IN_SYSTEM = (
    "bubblewrap is installed, but Iron Jarvis's own folder is inside {top}, which a sealed room made by bubblewrap "
    "shows whole to every command, so it is not used."
)
#: What the doctor says to do for each of the answers above that is not
#: "install it" or "this PC's settings" (:func:`fix_words`).
FIX_AS_ADMIN = (
    "Start Iron Jarvis as an ordinary user, not as the administrator (root), or install Docker or Podman "
    "(optional: only night tasks use it)."
)
FIX_HOME_IN_SYSTEM = (
    "Start Iron Jarvis with its own folder outside this PC's system folders (/usr, /etc, /opt and the like), or "
    "install Docker or Podman (optional: only night tasks use it)."
)
#: Review of 29-c: a folder this room cannot hold (it shows every system
#: folder whole, read-only, to every command), said where a night task or a
#: session would use it (:func:`misfit`).
IN_SYSTEM_FOLDER = "{what} is inside {top}, which a sealed room made by bubblewrap shows whole to every command"
#: Review of 29-c: a place in the copy where a borrowed folder goes that is a
#: link (or a file): the PC never makes a folder through it.
LINK_IN_COPY = "its copy of the folder has a link or a file where your main folder's {name} goes ({place})"
#: Said when this Linux PC has no room of any kind.
NO_ROOM = (
    "This PC has no Docker, Podman or bubblewrap, so there is no sealed room here. Installing the package "
    "bubblewrap gives one, with nothing else to set up."
)
#: What Settings and the doctor say beside "ready (bubblewrap)".
WEAKER = (
    "Nothing to download or set up: it holds each task's copy of the folder and shows this PC's own programs "
    "and your main folder's packages, read-only. It has no network, but it shares this PC's system core with "
    "your other programs, so it is weaker than a sealed room made by Docker or Podman."
)
#: The probe's own line inside the room.
PROBE_SCRIPT = "cat /proc/net/dev; echo ij-room-ok"

# --------------------------------------------------------------------------- #
# H-39 (29-c's gap): the room's limits — the Docker room's own numbers
# (``room.MEMORY_MB``, ``room.CPUS``, ``room.PIDS_LIMIT``)
# --------------------------------------------------------------------------- #

#: Each program in the room may use at most this much memory (KB, as the
#: shell's ``ulimit -d`` reads it): the Docker room's 4 GB.
MEMORY_KB = R.MEMORY_MB * 1024
#: How many programs (and their threads) the room may run at once: the
#: Docker room's ``--pids-limit``.
PROGRAMS = R.PIDS_LIMIT
#: The shell's own user-namespace map, read inside the room.
UID_MAP = "/proc/self/uid_map"
#: That map in the PC's own user namespace (every id to itself): a room
#: bubblewrap gave no namespace of its own.
PC_UID_MAP = "0 0 4294967295"
#: Inside every room of this kind (bubblewrap's on Linux and the small
#: Linux's on Windows, which builds its line with :func:`room_argv`), before
#: the command: each program is held to :data:`MEMORY_KB`, and — only where
#: the Linux core counts the room's programs apart from the PC's — the room
#: to :data:`PROGRAMS` programs. That needs BOTH a core of 5.14 or later (the
#: count is per user namespace from then on) AND a user namespace of the
#: room's own (review of H-39: ``--unshare-all`` only TRIES one, and a
#: setuid bubblewrap on a PC that refuses unprivileged ones goes on without,
#: leaving the room in the PC's). Anywhere else the count is ALL the user's
#: programs on the PC, so a busy desktop could stop the room's: the PC's own
#: limit stays. Lowering a limit is always allowed; a failure leaves the
#: PC's own (never a refused command). ``dash`` (Debian's and Ubuntu's
#: ``sh``) names the process limit ``-p``. Then the same wrapper as every
#: room (``room.WRAPPER``).
LIMITS_SCRIPT = (
    f"ulimit -d {MEMORY_KB} 2>/dev/null; "
    f"ij_a=; ij_b=; ij_c=; read -r ij_a ij_b ij_c ij_x 2>/dev/null < {UID_MAP}; "
    'case "$(uname -r 2>/dev/null)" in [0-4].*|5.[0-9].*|5.1[0-3].*|"") ;; '
    f'*) case "$ij_a $ij_b $ij_c" in "{PC_UID_MAP}"|"  ") ;; '
    f"*) ulimit -u {PROGRAMS} 2>/dev/null || ulimit -p {PROGRAMS} 2>/dev/null;; esac;; esac; "
    "unset ij_a ij_b ij_c ij_x; "
)
#: The same two limits read back (``dash``, Debian's and Ubuntu's ``sh``,
#: names the process limit ``-p``; bash and busybox ``-u``).
LIMITS_READ = "ulimit -d; ulimit -u 2>/dev/null || ulimit -p"
ROOM_WRAPPER = LIMITS_SCRIPT + R.WRAPPER
#: The WHOLE room in one of Linux's own resource groups, where this PC lets
#: Iron Jarvis make one (systemd's manager of the user's own programs, with
#: memory, processor and process limits handed to it): the Docker room's
#: three numbers for the command and everything it starts, together.
SCOPE_PROGRAMS: tuple[str, ...] = ("/usr/bin/systemd-run", "/bin/systemd-run")
SCOPE_PROPERTIES: tuple[str, ...] = (
    f"MemoryMax={R.MEMORY_MB}M", f"CPUQuota={R.CPUS * 100}%", f"TasksMax={R.PIDS_LIMIT}",
)
#: What a room's resource group must read back for the limits to count as
#: held (memory in bytes, processes, processor quota and period).
SCOPE_WANT = (str(R.MEMORY_MB * 1024 * 1024), str(R.PIDS_LIMIT), f"{R.CPUS * 100000} 100000")
#: Read inside the test scope: the group's own three limits.
SCOPE_CHECK_SCRIPT = (
    'c=$(sed -n "s/^0:://p" /proc/self/cgroup); '
    'cat "/sys/fs/cgroup$c/memory.max" "/sys/fs/cgroup$c/pids.max" "/sys/fs/cgroup$c/cpu.max"'
)
SCOPE_TIMEOUT_S = 10.0
#: The only variables the resource-group program gets (to reach the user's
#: own manager); ``env -i`` drops them before bubblewrap starts.
SCOPE_ENV_NAMES: tuple[str, ...] = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
#: How long an answer about the resource group is remembered.
SCOPE_TTL_S = 600.0
#: What ``room-check --bubblewrap`` proves (:func:`self_check`; the frozen
#: build's check, ``scripts/linux_room_check.sh``, requires every one).
PROOFS: tuple[str, ...] = (
    "inside_file_visible", "outside_file_not_visible", "home_not_visible", "no_network", "stop_kills",
    "nothing_left",
)


def on_linux() -> bool:
    return sys.platform.startswith("linux")


def find() -> "str | None":
    """``bwrap`` on PATH (Linux only; None when the search is off)."""
    if not on_linux():
        return None
    for name in NAMES:
        path = shutil.which(name)
        if path:
            return path
    return None


def as_admin() -> bool:
    """Is Iron Jarvis running as the PC's administrator (root: its real or
    effective user is 0)? bubblewrap keeps every capability for such a
    caller (review of 29-c). Never raises; False where the PC has no such
    users (Windows)."""
    for name in ("geteuid", "getuid"):
        fn = getattr(os, name, None)
        if fn is None:
            continue
        try:
            if fn() == 0:
                return True
        except OSError:
            continue
    return False


def env_program() -> str:
    for path in ENV_PROGRAMS:
        if os.path.isfile(path):
            return path
    return shutil.which("env") or ENV_PROGRAMS[0]


def interfaces(proc_net_dev: str) -> list[str]:
    """The network interfaces named in ``/proc/net/dev`` text. PURE."""
    out: list[str] = []
    for line in str(proc_net_dev or "").splitlines()[2:]:
        name, sep, _rest = line.partition(":")
        if sep and name.strip():
            out.append(name.strip())
    return out


# --------------------------------------------------------------------------- #
# the command line (pure)
# --------------------------------------------------------------------------- #


def system_mounts(dirs: "tuple[str, ...]" = SYSTEM_DIRS) -> "list[tuple[str, str]]":
    """``[(kind, path)]`` for the system folders this PC has: ``("ro", d)``
    for a folder, ``("link:<target>", d)`` for a folder that is a link
    (``/bin`` -> ``usr/bin`` on most systems). Reads the PC; never raises."""
    out: list[tuple[str, str]] = []
    for d in dirs:
        try:
            if os.path.islink(d):
                out.append((f"link:{os.readlink(d)}", d))
            elif os.path.isdir(d):
                out.append(("ro", d))
        except OSError:
            continue
    return out


def _system_args(system: "list[tuple[str, str]]") -> list[str]:
    args: list[str] = []
    for kind, path in system:
        if path not in SYSTEM_DIRS:
            raise R.RoomRefused(f"{path} is not one of the system folders the sealed room holds.")
        if kind == "ro":
            args += ["--ro-bind", path, path]
        elif kind.startswith("link:") and kind[5:]:
            args += ["--symlink", kind[5:], path]
    return args


def base_args(bwrap: str, system: "list[tuple[str, str]]") -> list[str]:
    """What every room of this kind starts with (the probe's too). PURE."""
    return [
        str(bwrap), "--unshare-all", "--die-with-parent", "--new-session",
        *_system_args(system),
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp",
        "--tmpfs", R.ROOM_HOME,
    ]


def env_args(env_cmd: str, env: "dict[str, str]") -> list[str]:
    """``env -i NAME=value ...``: the room's environment is ONLY these. PURE."""
    out = [str(env_cmd), "-i"]
    for key, value in env.items():
        if not key or "=" in key or "\x00" in str(value) or "\x00" in key:
            raise R.RoomRefused("A setting of the sealed room holds a character it cannot pass along.")
        out.append(f"{key}={value}")
    return out


def _check_bind(src: str, dst: str) -> None:
    """Both places are whole Linux paths (bubblewrap runs only there)."""
    for p in (src, dst):
        if not p or not p.startswith("/") or "\x00" in p or "\n" in p:
            raise R.RoomRefused("The folder's path holds a character the sealed room cannot pass along.")


def room_argv(
    bwrap: str, *, env_cmd: str, system: "list[tuple[str, str]]", workspace: str, git_dir: str, git_link: str,
    binds: "list[tuple[str, str]]", env: "dict[str, str]", cwd: str, command: str, token: str,
) -> list[str]:
    """The ONE command line of a command in this room. PURE (and pinned): no
    network of the PC's, no capability (an ordinary user's room: it is never
    made for the administrator, :data:`AS_ADMIN`), the PC's system folders
    read-only, the session's copy (read-write) and the room's history copy
    the only writable folders of the PC in it, its ``.git`` link READ-ONLY
    over its own place (``git_link``, required), every borrowed folder
    (``binds``: ``(on this PC, in the room)``) READ-ONLY, only ``env``'s
    variables, and the room's own limits before the command
    (:data:`ROOM_WRAPPER`, H-39)."""
    if not str(git_link or "").strip():
        raise R.RoomRefused(R.LINK_CHANGED)
    for src, dst in [(workspace, R.WORKSPACE), (git_link, f"{R.WORKSPACE}/.git"), (git_dir, R.GIT_DIR), *binds]:
        _check_bind(str(src), str(dst))
    argv = [*env_args(env_cmd, env), *base_args(bwrap, system)]
    argv += [
        "--bind", str(workspace), R.WORKSPACE,
        "--ro-bind", str(git_link), f"{R.WORKSPACE}/.git",
        "--bind", str(git_dir), R.GIT_DIR,
    ]
    for src, dst in binds:
        argv += ["--ro-bind", str(src), str(dst)]
    argv += ["--chdir", str(cwd or R.WORKSPACE), "--", SHELL, "-c", ROOM_WRAPPER, "ij", str(token), str(command)]
    return argv


def probe_argv(bwrap: str, *, env_cmd: str, system: "list[tuple[str, str]]") -> list[str]:
    """The probe's line: the same start as every room, then one look at its
    own network. PURE."""
    return [*env_args(env_cmd, {"PATH": BASE_PATH, "HOME": R.ROOM_HOME}), *base_args(bwrap, system),
            "--chdir", "/", "--", SHELL, "-c", PROBE_SCRIPT]


# --------------------------------------------------------------------------- #
# is it there, and does it work
# --------------------------------------------------------------------------- #


def probe() -> "R.Status | None":
    """Can bubblewrap make a room here? ``None`` when it is not looked for
    (not Linux, or :data:`NAMES` is empty); else a ``Status`` — ready only
    when a real room started and its network held only the loopback.
    BLOCKING (one bounded run); never raises."""
    if not on_linux() or not NAMES:
        return None
    path = find()
    if not path:
        return R.Status(False, None, NOT_FOUND)
    eng = R.Engine(KIND, path)
    if as_admin():
        # Review of 29-c: never started for the administrator (its room would
        # keep every power: it could make its read-only folders writable).
        log.warning("bubblewrap's room is not used: Iron Jarvis is running as root")
        return R.Status(False, eng, AS_ADMIN)
    try:
        r = procs.run(probe_argv(path, env_cmd=env_program(), system=system_mounts()), timeout=PROBE_TIMEOUT_S,
                      env=dict(HOST_ENV))
    except (OSError, R.RoomRefused) as exc:
        log.warning("bubblewrap could not be started to make a room: %s", type(exc).__name__)
        return R.Status(False, eng, BLOCKED)
    if r.timed_out:
        return R.Status(False, eng, SLOW.format(s=int(PROBE_TIMEOUT_S)))
    out = procs.text(r.stdout)
    if r.returncode != 0 or "ij-room-ok" not in out:
        # Review of 29-c: never bubblewrap's own line on screen (it names
        # namespaces and the kernel); the log keeps it for whoever looks.
        said = R._first_line(procs.text(r.stderr) or out) or f"exit code {r.returncode}"  # noqa: SLF001
        log.warning("bubblewrap could not make a room: %s", said)
        return R.Status(False, eng, BLOCKED)
    names = interfaces(out.split("ij-room-ok", 1)[0])
    if not names:
        # Review of 29-c: nothing listed is "could not be checked", never "a
        # network" (a PC whose programs the room does not show: no ``cat``).
        log.warning("bubblewrap's room listed no network at all: %s", R._first_line(procs.text(r.stderr)) or "-")  # noqa: SLF001
        return R.Status(False, eng, UNCHECKED)
    if names != ["lo"]:
        log.warning("bubblewrap's room could still see these networks: %s", ", ".join(names))
        return R.Status(False, eng, OPEN_NETWORK)
    return R.Status(True, eng, "")


_SCOPE: dict[str, Any] = {"at": None, "prefix": None}
_SCOPE_LOCK = threading.Lock()


def scope_env() -> dict[str, str]:
    """The resource-group program's environment: the room's PATH and only
    :data:`SCOPE_ENV_NAMES` from the app's own."""
    env = dict(HOST_ENV)
    for name in SCOPE_ENV_NAMES:
        value = os.environ.get(name, "")
        if value and "\x00" not in value:
            env[name] = value
    return env


def scope_program() -> str:
    """systemd-run at a system place (never one found on a PATH), or ""."""
    return next((p for p in SCOPE_PROGRAMS if os.path.isfile(p)), "")


def scope_argv(program: str) -> list[str]:
    """The start of a room's line that puts the whole room in its own
    resource group with the Docker room's limits. PURE."""
    out = [str(program), "--user", "--scope", "--quiet", "--collect"]
    for prop in SCOPE_PROPERTIES:
        out += ["-p", prop]
    return [*out, "--"]


def _measure_scope() -> "list[str]":
    """Can this PC put a room in a resource group that HOLDS the limits?
    Starts one throwaway group (a shell that reads the group's own limits
    and ends) and keeps the prefix only when all three read back as asked. []
    otherwise (no systemd, no manager of the user's own programs, limits not
    handed to it). BLOCKING, bounded; never raises."""
    program = scope_program()
    if not program or as_admin():
        return []
    prefix = scope_argv(program)
    try:
        r = procs.run([*prefix, SHELL, "-c", SCOPE_CHECK_SCRIPT], timeout=SCOPE_TIMEOUT_S, env=scope_env())
    except (OSError, ValueError) as exc:
        log.info("the sealed room's resource group could not be tried: %s", type(exc).__name__)
        return []
    got = tuple(ln.strip() for ln in procs.text(r.stdout).splitlines() if ln.strip())
    if r.timed_out or r.returncode != 0 or got != SCOPE_WANT:
        log.info("the sealed room's limits are per program only (resource group: %s)",
                 "slow" if r.timed_out else (R._first_line(procs.text(r.stderr)) or ", ".join(got) or "-"))  # noqa: SLF001
        return []
    return prefix


def limits_prefix() -> "list[str]":
    """H-39: the start of every room's line on this PC — the resource group
    (:func:`scope_argv`) when :func:`_measure_scope` found it holds the
    limits, else [] (each program still has its own limits inside the room,
    :data:`LIMITS_SCRIPT`). Remembered :data:`SCOPE_TTL_S`. BLOCKING."""
    with _SCOPE_LOCK:
        at, prefix = _SCOPE["at"], _SCOPE["prefix"]
        if at is not None and prefix is not None and time.monotonic() - at < SCOPE_TTL_S:
            return list(prefix)
    prefix = _measure_scope() if on_linux() else []
    with _SCOPE_LOCK:
        _SCOPE["at"], _SCOPE["prefix"] = time.monotonic(), list(prefix)
    return list(prefix)


def forget_limits() -> None:
    with _SCOPE_LOCK:
        _SCOPE["at"], _SCOPE["prefix"] = None, None


def limits_words(prefix: "list[str] | None" = None) -> str:
    """What holds in this PC's bubblewrap rooms, in plain words."""
    whole = limits_prefix() if prefix is None else prefix
    if whole:
        return (f"Each command and everything it starts may use at most {R.MEMORY_MB // 1024} GB of memory, "
                f"{R.CPUS} processors and {R.PIDS_LIMIT} programs, like a room made by Docker or Podman.")
    return (f"Each program in the room may use at most {R.MEMORY_MB // 1024} GB of memory, and the room at most "
            f"{R.PIDS_LIMIT} programs at once where the PC's Linux core is 5.14 or later and bubblewrap keeps the "
            "room's users apart from the PC's (most PCs); this PC does not let Iron "
            "Jarvis limit the room as a whole, so the memory of all its programs together and the processors it "
            "uses are not limited.")


def engine() -> "R.Engine":
    """bubblewrap, when it makes a room here (the app's remembered answer;
    asked again when the app's room is Docker's or Podman's). Raises
    ``RoomRefused`` in words."""
    st = R.bwrap_status()
    if st.ready and st.engine is not None:
        return st.engine
    raise R.RoomRefused(st.reason or NOT_FOUND)


# --------------------------------------------------------------------------- #
# what a room borrows from the PC
# --------------------------------------------------------------------------- #


def _norm(p: Any) -> str:
    return os.path.normpath(os.path.realpath(str(p)))


def _under(path: str, top: str) -> bool:
    path, top = _norm(path), _norm(top)
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def in_system_folder(path: Any) -> str:
    """The system folder (:data:`SYSTEM_DIRS`) ``path`` lies in — the room
    shows it read-only to every command — or ""."""
    try:
        for d in SYSTEM_DIRS:
            if _under(str(path), d):
                return d
    except (OSError, ValueError):
        return ""
    return ""


def misfit(*places: "tuple[str, Any]") -> str:
    """Why this room cannot hold a task's or a session's folders, or "" when
    it can: ``places`` are ``(what, path)`` pairs ("its folder", the main
    folder; "its copy of the folder"; "Iron Jarvis's own folder"), and one
    inside a system folder (:func:`in_system_folder`) would be shown whole,
    with everything beside it, to every command. The ONE check of the night's
    choice (``harness/night_room.decide``: the task then runs as before, "Not
    sealed", D-29.1), a session's switch (``sealed_session.folder_ready``),
    the chat's words for a folder (``settings/records_build``) and
    :meth:`BwrapRoom.start` (review of 29-c). Never raises."""
    for what, path in places:
        top = in_system_folder(path) if path else ""
        if top:
            return IN_SYSTEM_FOLDER.format(what=what, top=top)
    return ""


def home_misfit(home: Any) -> str:
    """Review of 29-c: Iron Jarvis's own folder (``home``) inside a system
    folder means NO room of this kind on this PC at all — said once, in
    ``room.bwrap_status`` (:data:`HOME_IN_SYSTEM`), so every door, Settings
    and the doctor agree; "" when it is not. Never raises."""
    top = in_system_folder(home) if str(home or "").strip() else ""
    return HOME_IN_SYSTEM.format(top=top) if top else ""


def fix_words(reason: str) -> str:
    """The doctor's fix for an answer of this room that is neither "install
    it" nor "this PC's settings": running as the administrator, or Iron
    Jarvis's own folder inside a system folder; "" for any other. PURE."""
    said = str(reason or "")
    if said == AS_ADMIN:
        return FIX_AS_ADMIN
    if said.startswith(HOME_IN_SYSTEM.split("{top}", 1)[0]):
        return FIX_HOME_IN_SYSTEM
    return ""


def _is_link_or_junction(path: Path) -> bool:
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


def _make_place(worktree: str, rel: str, name: str) -> None:
    """Make the empty folder ``rel`` ("/" separated) inside the session's copy,
    where a borrowed folder is shown, ONE part at a time and NEVER through a
    link: a part that is a link, a junction or a file refuses the room
    (:data:`LINK_IN_COPY`), so the PC never writes where a command in an
    earlier room pointed (review of 29-c). On Linux each part is opened from
    the one before it with ``O_NOFOLLOW``, so nothing can be swapped in
    between; elsewhere (the test suite on Windows) each part is looked at
    with ``lstat`` first. A part that cannot be made is left to bubblewrap,
    as before. Raises ``RoomRefused``."""
    from ..core import pathcase

    rel_str = str(rel or "")
    if (
        not rel_str
        or "\x00" in rel_str
        or "\\" in rel_str
        or ":" in rel_str
        or rel_str.startswith("/")
        or os.path.isabs(rel_str)
    ):
        raise R.RoomRefused(LINK_IN_COPY.format(name=name, place=rel))
    parts = [p for p in rel_str.split("/") if p]
    if not parts or any(p in (".", "..") or "\\" in p or ":" in p or os.path.isabs(p) for p in parts):
        raise R.RoomRefused(LINK_IN_COPY.format(name=name, place=rel))
    wt_path = Path(str(worktree))
    if _is_link_or_junction(wt_path):
        raise R.RoomRefused("its copy of the folder cannot be a link or junction")
    refused = R.RoomRefused(LINK_IN_COPY.format(name=name, place="/".join(parts)))
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if nofollow and directory and os.open in os.supports_dir_fd and os.mkdir in os.supports_dir_fd:
        flags = os.O_RDONLY | directory | nofollow
        try:
            fd = os.open(str(worktree), flags)
        except OSError:
            raise R.RoomRefused("its copy of the folder could not be opened") from None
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
    from ..harness.main_env import _real_dir

    if not _real_dir(wt_path):
        raise R.RoomRefused("its copy of the folder could not be opened")
    wt_resolved = wt_path.resolve()
    cur = wt_path
    for part in parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            raise refused
        try:
            cur_res = cur.resolve()
        except OSError:
            raise refused from None
        if not pathcase.within(cur_res, wt_resolved):
            raise refused
        if not os.path.lexists(cur):
            try:
                os.mkdir(cur)  # one part: never ``parents=True``, which follows links
            except OSError:
                return
        if not _real_dir(cur) or not pathcase.within(cur.resolve(), wt_resolved):
            raise refused


def tool_prefix(program: Any, *, home: Any, keep_out: "list[str]") -> str:
    """The folder of ONE program of the PC's that lives outside the system
    folders (``<prefix>/bin/<program>``: a Python of pyenv's or uv's, nvm's
    Node) and may be put in the room READ-ONLY; "" when it may not or need
    not. C18-A9: Enforces an explicit allowlist of known runtime-manager roots
    (:data:`ALLOWED_HOME_TOOL_ROOTS` / :data:`ALLOWED_SYSTEM_TOOL_ROOTS`)
    rather than a denylist alone, so arbitrary user/client directories can
    never be bind-mounted via untrusted ``pyvenv.cfg``. PURE but for resolving
    links."""
    try:
        real = _norm(program)
    except (OSError, ValueError):
        return ""
    bin_dir = os.path.dirname(real)
    if os.path.basename(bin_dir) != "bin":
        return ""
    prefix = os.path.dirname(bin_dir)
    if not prefix or len(Path(prefix).parts) < 3:
        return ""  # never a top folder of the PC (``/var`` holds service sockets)
    if any(_under(prefix, d) for d in SYSTEM_DIRS):
        return ""  # already in the room
    if any(_under(prefix, n) for n in NEVER_TOOLS):
        return ""
    for other in keep_out:
        if other and (_under(other, prefix) or _under(prefix, other)):
            return ""
    home_s = _norm(home) if home else ""
    if home_s:
        if _under(home_s, prefix):
            return ""
        if _under(prefix, home_s):
            rel = os.path.relpath(prefix, home_s).split(os.sep)
            if len(rel) < 2 or rel[0] in PRIVATE_TOPS:
                return ""
            matched_home_root = any(
                len(rel) > len(root_parts) and tuple(rel[: len(root_parts)]) == root_parts
                for root_parts in ALLOWED_HOME_TOOL_ROOTS
            )
            if not matched_home_root:
                return ""
            return prefix
    if any(_under(prefix, root) for root in ALLOWED_SYSTEM_TOOL_ROOTS):
        return prefix
    return ""


def _venv_base(venv: str) -> str:
    """The Python a ``.venv`` was made from (its ``pyvenv.cfg`` ``home``).
    C18-A9: Must point to a real non-empty executable file (never an arbitrary
    empty placeholder or directory)."""
    try:
        text = (Path(venv) / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return ""
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "home":
            base = value.strip()
            if not base or base.startswith(("\\\\", "//")) or "\x00" in base:
                return ""
            if not os.path.isabs(base):
                return ""
            for name in ("python3", "python"):
                cand = os.path.join(base, name)
                try:
                    if not os.path.isfile(cand):
                        continue
                    if os.path.getsize(cand) <= 0:
                        continue
                    if os.name != "nt" and not os.access(cand, os.X_OK):
                        continue
                    return cand
                except OSError:
                    continue
    return ""


def _in_room(host: str, top: str) -> str:
    """``host`` (inside ``top``, the main folder's top) at its place in
    ``/workspace``; "" when it is not inside ``top``."""
    try:
        rel = os.path.relpath(_norm(host), _norm(top))
    except ValueError:
        return ""
    if rel.startswith("..") or os.path.isabs(rel):
        return ""
    return R.WORKSPACE if rel in ("", ".") else R.WORKSPACE + "/" + rel.replace(os.sep, "/")


def borrowed(worktree: str, *, checkout: str, repo: str, folder: str = "", user_home: Any = None,
             app_home: Any = None) -> "tuple[list[tuple[str, str]], dict[str, str], list[str]]":
    """What the room borrows from the PC, READ-ONLY: ``(binds, env, words)``
    — the main folder's ``.venv`` and ``node_modules`` (``harness/main_env``'s
    own search: only when the session's copy has none of its own), the
    Python that ``.venv`` was made from and the PC's Node when they live in
    the home folder, the variables that point at them, and the package
    folders' names as the Session tab says them. BLOCKING (stats); never
    raises."""
    from ..harness import main_env

    binds: list[tuple[str, str]] = []
    env: dict[str, str] = {}
    words: list[str] = []
    path_front: list[str] = []
    home = user_home if user_home is not None else Path.home()
    top = repo or checkout
    try:
        work = folder or worktree
        found = main_env.find(checkout, work, repo, worktree) if checkout else None
    except Exception:  # noqa: BLE001 — nothing borrowed is said as nothing
        found = None
    keep_out = [str(worktree), str(checkout), str(repo), str(app_home or "")]
    # 29-e (D-29.4): a program's own folder is never one that is, holds or
    # lies in a sign-in folder (``sandbox/room_signin``).
    from .room_signin import held as sign_in_held
    from .room_signin import places as sign_in_places

    sign_ins = sign_in_places(app_home)
    keep_out += [place for _name, place in sign_ins]
    if found is not None and found.venv:
        venv = _norm(found.venv)
        place = _in_room(venv, top)
        if place:
            binds.append((venv, place))
        if place != venv:
            binds.append((venv, venv))  # its programs name this path inside them
        env["VIRTUAL_ENV"] = place or venv
        path_front.append((place or venv) + "/bin")
        words.append(os.path.basename(venv))
        if found.pythonpath:
            mapped = [_in_room(p, worktree) for p in found.pythonpath]
            mapped = [m for m in mapped if m]
            if mapped:
                env["PYTHONPATH"] = ":".join(mapped)
        base = _venv_base(venv)
        prefix = tool_prefix(base, home=home, keep_out=keep_out) if base else ""
        if prefix:
            binds.append((prefix, prefix))
    if found is not None and found.node_bin:
        modules = _norm(os.path.dirname(found.node_bin))
        place = _in_room(modules, top) or modules
        binds.append((modules, place))
        path_front.append(place + "/.bin")
        words.append("node_modules")
    node = shutil.which("node")
    if node:
        prefix = tool_prefix(node, home=home, keep_out=keep_out)
        if prefix and (prefix, prefix) not in binds:
            binds.append((prefix, prefix))
            path_front.append(prefix + "/bin")
    env["PATH"] = ":".join([*path_front, BASE_PATH])
    # never the same place twice (the last bind would hide the first); 29-e:
    # never a folder that is or holds a sign-in, whatever found it
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for src, dst in binds:
        if sign_in_held(src, known=sign_ins):
            continue
        if dst not in seen:
            seen.add(dst)
            unique.append((src, dst))
    return unique, env, words


def room_env(extra: "dict[str, str]") -> dict[str, str]:
    """Every variable a command in the room gets."""
    env = {
        "PATH": BASE_PATH, "HOME": R.ROOM_HOME, "TMPDIR": "/tmp", "LANG": "C.UTF-8", "TERM": "dumb",
        "GIT_DIR": R.GIT_DIR, "GIT_WORK_TREE": R.WORKSPACE,
    }
    env.update({k: v for k, v in extra.items() if v})
    return env


# --------------------------------------------------------------------------- #
# the room
# --------------------------------------------------------------------------- #


class BwrapRoom(R.Room):
    """One sealed session's room, made by bubblewrap: no image, no engine
    container, no page door. Its history copy is made once (``Room._clone``)
    and moves to the trash with the room, like the Docker room's."""

    kind = KIND
    has_door = False

    def __init__(self, thread_id: str, *, home: Any, worktree: str, branch: str, checkout: str = "",
                 repo: str = "", folder: str = "") -> None:  # noqa: D107 — no image, no ports
        self.thread_id = str(thread_id)
        self.home = Path(str(home))
        self.worktree = str(worktree)
        self.branch = str(branch)
        self.checkout = str(checkout or "")
        self.repo = str(repo or "")
        self.folder = str(folder or "")
        self.image = ""
        self.deps: list[tuple[str, str]] = []
        self.ports: list[int] = []
        self._door = None
        self.name = R.room_name(self.home, self.thread_id)
        self.started = False
        self._cloned = False
        self._lock = threading.Lock()
        self._bwrap = ""
        self._system: list[tuple[str, str]] = []
        self._binds: list[tuple[str, str]] = []
        self._env: dict[str, str] = {}
        #: The package folders it borrows, as the Session tab says them.
        self.packages: list[str] = []

    def start(self) -> None:
        """Get the room ready (once): bubblewrap answers, the copy's git link
        is git's own, the copy is marked sealed, the history copy is made and
        what it borrows is read. Nothing runs yet. Raises ``RoomRefused``."""
        with self._lock:
            if self.started:
                return
            eng = engine()
            R.check_workspace(self.worktree)
            if not Path(self.worktree).is_dir():
                raise R.RoomRefused("its copy of the folder is gone")
            # Every command would see such a folder there, read-only: not sealed.
            why = misfit(("its copy of the folder", self.worktree), ("its folder", self.checkout),
                         ("its folder", self.repo), ("Iron Jarvis's own folder", str(self.home)))
            if not why:
                # 29-e (D-29.4): a sign-in inside a system folder it would show.
                from .room_signin import in_system

                why = in_system(SYSTEM_DIRS, self.home)
            if why:
                raise R.RoomRefused(why)
            R.guard_host_git(self.worktree)
            R.mark_sealed(self.worktree)
            self._clone()
            binds, extra, words = borrowed(self.worktree, checkout=self.checkout, repo=self.repo,
                                           folder=self.folder, app_home=self.home)
            for src, dst in binds:
                if dst.startswith(R.WORKSPACE + "/"):
                    # Its place in the copy, made by the user (never by bwrap),
                    # never through a link (review of 29-c).
                    _make_place(self.worktree, dst[len(R.WORKSPACE) + 1:], os.path.basename(src))
            self._bwrap = eng.path
            self._system = system_mounts()
            self._binds = binds
            self._env = room_env(extra)
            self.packages = words
            self.started = True

    def _line(self, command: str, *, cwd: Any, token: str) -> list[str]:
        # H-39: the whole room in its own resource group where this PC lets
        # Iron Jarvis make one (``limits_prefix``); each program's own limits
        # inside it either way (``room_argv``'s ``ROOM_WRAPPER``).
        return [*limits_prefix(), *room_argv(
            self._bwrap, env_cmd=env_program(), system=self._system, workspace=self.worktree,
            git_dir=str(self.git_copy), git_link=str(Path(self.worktree) / ".git"), binds=self._binds,
            env=self._env, cwd=self.in_room(cwd), command=str(command), token=token,
        )]

    def program_argv(self, command: str, *, cwd: Any, token: str) -> list[str]:
        """A BACKGROUND program's line: its own room of this kind (its own
        network: nothing else reaches a port it serves). Its tree on the PC
        is what a Stop kills."""
        self.start()
        return self._line(command, cwd=cwd, token=token)

    def run(self, command: str, *, cwd: Any, timeout: "float | None", on_spawn: Any = None,
            cancelled: Any = None) -> SandboxResult:
        """Run one command in its own room. BLOCKING. A time-out or a Stop
        kills its whole tree on the PC (``procs``), which ends every process
        in the room with it."""
        self.start()
        token = secrets.token_hex(8)
        argv = self._line(command, cwd=cwd, token=token)
        extra: dict[str, Any] = {}
        if on_spawn is not None:
            extra["on_spawn"] = on_spawn
        if cancelled is not None:
            extra["cancelled"] = cancelled
        began = time.monotonic()
        r = procs.run(argv, timeout=timeout if timeout is not None else 600.0, env=self.program_env(), **extra)
        return SandboxResult(
            stdout=procs.text(r.stdout), stderr=procs.text(r.stderr),
            returncode=r.returncode if r.returncode is not None else -1,
            timed_out=bool(r.timed_out), duration_s=time.monotonic() - began,
        )

    def program_env(self) -> dict[str, str]:
        """What a command's (and a background program's) line starts with:
        the room's PATH, plus only what the resource-group program needs to
        reach the user's own manager when the line starts with it
        (:func:`scope_env`; ``env -i`` drops it before bubblewrap)."""
        return scope_env() if limits_prefix() else dict(HOST_ENV)

    def _alive(self) -> bool:
        return self.started

    def listening(self) -> "set[int]":
        return set()  # each program has a network of its own: nothing to look at

    def door(self) -> "dict[int, int]":
        return {}

    def kill_command(self, token: str) -> None:
        """Nothing to do inside: the command's tree on the PC is killed, and
        its room ends with it."""

    def remove(self) -> None:
        with self._lock:
            R._to_trash(self.home, self.git_copy.parent)  # noqa: SLF001
            self.started = False
            self._cloned = False


# --------------------------------------------------------------------------- #
# room-check --bubblewrap
# --------------------------------------------------------------------------- #


def host_processes_with(marker: str) -> list[int]:
    """The PC's processes whose command line holds ``marker`` (read from
    ``/proc``). Never raises."""
    out: list[int] = []
    me = os.getpid()
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit() or int(name) == me:
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                line = fh.read(65536).replace(b"\x00", b" ").decode("utf-8", errors="replace")
        except OSError:
            continue
        if marker in line:
            out.append(int(name))
    return out


def _gone(marker: str, limit_s: float = 10.0) -> bool:
    end = time.monotonic() + limit_s
    while True:
        if not host_processes_with(marker):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


def self_check() -> dict[str, Any]:
    """``ironjarvis room-check --bubblewrap``: the five proofs of the Docker
    room's check (``room.self_check``), for this room: on a throwaway folder
    the home folder is not there, a file beside the folder is not there,
    there is no network (only the loopback), a Stop kills a running command,
    and nothing is left behind (no process, no folder). BLOCKING; never
    raises."""
    import tempfile

    out: dict[str, Any] = {"ok": False, "engine": LABEL, "image": "", "proofs": {}}
    R.forget_status()
    st = R.bwrap_status()
    if not st.ready:
        out["error"] = st.reason or NOT_FOUND
        return out
    base = Path(tempfile.mkdtemp(prefix="ij-room-check-"))
    room: "BwrapRoom | None" = None
    try:
        repo = base / "repo"
        repo.mkdir()
        folder = base / "folder"
        token = secrets.token_hex(8)
        (repo / "inside.txt").write_text(f"inside-{token}\n", encoding="utf-8")
        (base / "outside.txt").write_text(f"outside-{token}\n", encoding="utf-8")
        got = R._run_git(["init", "-q", "-b", "main", str(repo)], base, 60.0)  # noqa: SLF001
        R._run_git(["-C", str(repo), "add", "-A"], base, 60.0)  # noqa: SLF001
        R._run_git(["-C", str(repo), "-c", "user.email=room@check", "-c", "user.name=room check", "commit",  # noqa: SLF001
                    "-q", "-m", "room check"], base, 60.0)
        made = R._run_git(["-C", str(repo), "worktree", "add", "-q", "-b", "check", str(folder)], base, 60.0)  # noqa: SLF001
        if not got.ok or not made.ok:
            out["error"] = "git could not make the throwaway folder"
            return out
        room = BwrapRoom(f"check-{token}", home=base / "home", worktree=str(folder), branch="check",
                         checkout=str(repo), repo=str(repo))
        room.start()
        proofs: dict[str, Any] = {}

        def sh(cmd: str, timeout: float = 60.0, **kw: Any) -> SandboxResult:
            assert room is not None
            return room.run(cmd, cwd=folder, timeout=timeout, **kw)

        skip = "|".join(["/proc", "/sys", "/dev", *SYSTEM_DIRS])
        seen = sh(f'for d in /*; do case "$d" in {skip}) ;; *) grep -rl -e inside-{token} -e outside-{token} '
                  f'"$d" 2>/dev/null;; esac; done; test -e "{base}/outside.txt" && echo OUTSIDE-SEEN; true', 120.0)
        found = seen.stdout
        proofs["inside_file_visible"] = f"{R.WORKSPACE}/inside.txt" in found
        proofs["outside_file_not_visible"] = ("outside-" not in found and "outside.txt" not in found
                                              and "OUTSIDE-SEEN" not in found)
        user_home = str(Path.home())
        allowed = sorted({os.path.relpath(src, user_home).split(os.sep)[0] for src, _d in room._binds  # noqa: SLF001
                          if _under(src, user_home) and _norm(src) != _norm(user_home)})
        looked = sh(f'ls -A "$HOME" | wc -l; ls -A "{user_home}" 2>/dev/null').stdout.splitlines()
        own_home_empty = [ln.strip() for ln in looked[:1]] == ["0"]
        in_real_home = sorted(ln.strip() for ln in looked[1:] if ln.strip())
        proofs["home_not_visible"] = own_home_empty and all(n in allowed for n in in_real_home)
        proofs["no_network"] = interfaces(sh("cat /proc/net/dev").stdout) == ["lo"]
        # H-39: what the room's own limits read inside it (not a proof: a PC
        # whose Linux core is older than 5.14, or a room with no user
        # namespace of its own, keeps the PC's process limit).
        lim = [ln.strip() for ln in sh(LIMITS_READ).stdout.splitlines() if ln.strip()]
        own_map = " ".join(sh(f"cat {UID_MAP} 2>/dev/null").stdout.split()[:3])
        out["limits"] = {"memory_kb": lim[0] if lim else "", "programs": lim[1] if len(lim) > 1 else "",
                         "own_namespace": bool(own_map) and own_map != PC_UID_MAP,
                         "whole_room": bool(limits_prefix()), "words": limits_words()}
        marker = f"ij-stop-{token}"
        stopped = sh(f"sleep 120 # {marker}", 30.0,
                     on_spawn=lambda p: (threading.Timer(2.0, lambda: procs.kill_tree(p)).start(), False)[1])
        # The Stop ended it, never its own time-out (that kill would prove nothing).
        proofs["stop_kills"] = not stopped.timed_out and stopped.duration_s < 25.0 and _gone(marker)
        name = room.name
        room.remove()
        room = None
        proofs["nothing_left"] = _gone(token) and not (base / "home" / "rooms" / name).exists()
        out["proofs"] = proofs
        out["ok"] = set(proofs) == set(PROOFS) and all(proofs.values())
        return out
    except R.RoomRefused as exc:
        out["error"] = str(exc)
        return out
    except Exception as exc:  # noqa: BLE001 — a check says what broke, never raises
        out["error"] = f"{type(exc).__name__}: {R._first_line(str(exc))}"  # noqa: SLF001
        return out
    finally:
        if room is not None:
            room.remove()
        R._rmtree(base)  # noqa: SLF001


__all__ = [
    "AS_ADMIN", "BLOCKED", "BwrapRoom", "FIX_AS_ADMIN", "FIX_HOME_IN_SYSTEM", "HOME_IN_SYSTEM", "IN_SYSTEM_FOLDER",
    "KIND", "LABEL", "LIMITS_SCRIPT", "LINK_IN_COPY", "MEMORY_KB", "NAMES", "NEVER_FLAGS", "NOT_FOUND", "NO_ROOM",
    "OPEN_NETWORK", "PC_UID_MAP", "PROGRAMS", "PROOFS", "ROOM_WRAPPER", "SCOPE_PROPERTIES", "SLOW", "SYSTEM_DIRS",
    "UID_MAP", "UNCHECKED",
    "WEAKER", "forget_limits", "limits_prefix", "limits_words", "scope_argv", "scope_env",
    "as_admin", "base_args", "borrowed", "engine", "env_args", "find", "fix_words", "home_misfit",
    "in_system_folder", "interfaces", "misfit", "on_linux", "probe", "probe_argv", "room_argv", "room_env",
    "self_check", "system_mounts", "tool_prefix",
]
