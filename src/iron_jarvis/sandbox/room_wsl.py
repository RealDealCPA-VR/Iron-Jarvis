"""THE SEALED ROOM ON WINDOWS WITHOUT A CONTAINER PROGRAM (next leaps 29-d,
master plan R5.21, idea 29).

On a Windows PC with no working Docker or Podman, the sealed room is made by
29-c's bubblewrap (``sandbox/room_bwrap``) inside a SMALL LINUX OF IRON
JARVIS'S OWN, kept in Windows' own Linux layer (WSL 2). On screen it is only
ever "Windows' own Linux layer" and "Iron Jarvis's own small Linux"
(``VOCABULARY.md``); the words WSL, distribution and virtual machine stay in
the code.

SET UP ONCE, ON THE USER'S PRESS (:class:`Setup`; Settings' "Set up the
sealed room", or ``night_room_set`` with ``set_up`` from chat, both after a
yes that names where the download comes from, D-29.3):

1. Windows' own Linux layer must already be on (``wsl.exe --status``). If it
   is not, the app says so and opens Microsoft's page (:data:`PAGE`). It NEVER
   turns a Windows feature on itself: no line this module builds holds a
   switch that installs, updates or turns on anything of Windows, or changes
   its Linux layer's defaults (:data:`NEVER_WSL_ARGS`, pinned by
   ``tests/test_sealed_room_wsl_plan``).
2. A PINNED, CHECKSUMMED base is downloaded (:data:`BASES`: Alpine Linux's
   mini root file system, its size and SHA-256 written here) and refused
   unless both match.
3. ``wsl.exe --import <name> <folder> <file> --version 2`` (:func:`import_argv`)
   makes the small Linux under Iron Jarvis's own folder, named for this home
   (:func:`distro_name`), so a scratch daemon never touches the app's.
4. ONE setup step, as the small Linux's administrator and with the network
   on, before any folder of the user's is in it (D-29.2): its ``wsl.conf``
   (:data:`WSL_CONF`: drive mounting OFF, Windows-program launching OFF, the
   Windows PATH left out, a NON-ROOT default user), the room's user
   (:data:`ROOM_USER`), the administrator's password locked, and the room's
   two programs (bubblewrap and git) from Alpine's own signed packages.
   Then the small Linux is stopped, so the next start reads ``wsl.conf``.
5. THE THREE MEASUREMENTS (:func:`measure`) on a throwaway folder, every one
   required before anything is called sealed: (1) one Windows folder can be
   mounted alone; (2) with those switches off, a non-root process reaches no
   other Windows file and starts no Windows program; (3) the room has no
   network. Their answers, with their numbers, are kept in
   ``<home>/sealed-room/wsl.json`` (:func:`read_record`); ONE failure and the
   room is "not available", with the reason (:data:`NOT_MEASURED`).

EACH SEALED SESSION (:class:`WslRoom`) gets its own copy of the folder and
its history copy mounted ALONE (``mount -t drvfs`` of that one Windows
folder, by the small Linux's administrator: :data:`MOUNT_SCRIPT`), then every
command runs as the non-root user under bubblewrap (29-c's own line,
``room_bwrap.room_argv``) with no network, the small Linux's own system
folders read-only and Windows' driver folder covered. Before its first
command, each room is checked again from inside (:data:`ROOM_CHECK`): only
the loopback, and no Windows folder but its own two. A Stop kills the
command's tree on Windows and then, inside the small Linux, every process
that carries the command's token (:meth:`WslRoom.kill_command`). The room's
mounts are removed with it (:data:`UNMOUNT_SCRIPT`: ``umount`` and
``rmdir`` only, never a delete through a mount).

NOTHING VARIABLE IS EVER PARSED BY A SHELL ON THE WAY IN: every script here is
a constant; what varies (a Windows path, a command, a line) is passed as
base64 (:func:`b64`) and decoded inside, and every in-Linux path Iron Jarvis
makes is checked against :data:`_SAFE_PATH`.

Every call here BLOCKS: callers on the event loop use ``asyncio.to_thread``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform as _platform
import re
import secrets
import shlex
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..core import procs
from . import room as R
from .base import SandboxResult

log = logging.getLogger(__name__)

#: The kind of room this is (a session's spec ``kind``; ``Status.kind``).
KIND = "wsl"
#: The room's maker as the screen says it ("Sealed room: ready (…)").
LABEL = "Iron Jarvis's own small Linux"
#: The program looked for. Empty: not looked for at all (the test suite sets
#: it empty for the whole run, as it does bubblewrap's; this room's own
#: tests set it back, with a fake in its place).
NAMES: tuple[str, ...] = ("wsl.exe",)
#: How long ``wsl.exe --status`` / ``--list`` may take (the first ask of a
#: run can wake Windows' Linux layer: longer).
PROBE_TIMEOUT_S = 8.0
FIRST_PROBE_TIMEOUT_S = 30.0
#: Bounds of the setup's steps.
IMPORT_TIMEOUT_S = 300.0
CONFIGURE_TIMEOUT_S = 600.0
MOUNT_TIMEOUT_S = 60.0
KILL_TIMEOUT_S = 15.0
DOWNLOAD_STALL_S = 60.0
DOWNLOAD_CHUNK = 64 * 1024

#: Microsoft's page for turning Windows' own Linux layer on (opened by the
#: page; never acted on by the app).
PAGE = "https://learn.microsoft.com/windows/wsl/install"
#: Where the base comes from, in words (the card names it, D-29.3).
SOURCE = "Alpine Linux's own download site (dl-cdn.alpinelinux.org)"
#: The room's two programs, from Alpine's own signed packages.
PACKAGES: tuple[str, ...] = ("bubblewrap", "git")

#: THE PINNED BASE, per processor: Alpine Linux 3.21.10's mini root file
#: system, its size and SHA-256 as Alpine published them
#: (``latest-releases.yaml`` of v3.21, 2026-11-05). A download whose size or
#: checksum differs is never kept.
BASES: dict[str, dict[str, Any]] = {
    "x86_64": {
        "file": "alpine-minirootfs-3.21.10-x86_64.tar.gz",
        "url": "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/x86_64/alpine-minirootfs-3.21.10-x86_64.tar.gz",
        "size": 3490079,
        "sha256": "d225c786541b5ae5ba006ef541701d9ecc7e732bd16317c08adfb93212345efa",
    },
    "aarch64": {
        "file": "alpine-minirootfs-3.21.10-aarch64.tar.gz",
        "url": "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/aarch64/alpine-minirootfs-3.21.10-aarch64.tar.gz",
        "size": 3831092,
        "sha256": "fc957a820e80660eec7c1dde2b619385f153f1c04d0eb537449eb6b6c24ba107",
    },
}

#: The small Linux's name: this prefix, then this home's tag.
DISTRO_PREFIX = "IronJarvisRoom-"
#: The room's NON-ROOT user inside the small Linux.
ROOM_USER = "ijroom"
ROOM_UID = 1000
#: Where a room's two Windows folders are mounted inside the small Linux.
MOUNT_TOP = "/mnt/ij"
#: Inside the small Linux: its own programs, read-only in every room.
SYSTEM: tuple[tuple[str, str], ...] = (("ro", "/usr"), ("ro", "/bin"), ("ro", "/sbin"), ("ro", "/lib"),
                                       ("ro", "/etc"))
#: Where Windows' own Linux layer puts Windows' driver files (a Windows
#: folder): covered with an empty folder in every room.
WSL_LIB = "/usr/lib/wsl"
BWRAP = "/usr/bin/bwrap"
ENV_CMD = "/usr/bin/env"
SHELL = "/bin/sh"
PKILL = "/usr/bin/pkill"
#: Review of 29-d: the room's socket filter (bubblewrap's ``--seccomp``),
#: written by the setup step, read-only in every room (``/etc``).
SECCOMP_DIR = "/etc/ij-room"
SECCOMP_FILE = f"{SECCOMP_DIR}/seccomp.bpf"
#: How long the measurement's Stop waits before it presses Stop.
STOP_AFTER_S = 2.0

#: ``/etc/wsl.conf`` of the small Linux: drive mounting off (and the fstab),
#: Windows-program launching off and the Windows PATH left out, the non-root
#: user by default, no systemd, Windows' driver folder off where Windows'
#: Linux layer reads that switch.
WSL_CONF = (
    "[automount]\nenabled = false\nmountFsTab = false\n\n"
    "[interop]\nenabled = false\nappendWindowsPath = false\n\n"
    f"[user]\ndefault = {ROOM_USER}\n\n"
    "[boot]\nsystemd = false\n\n"
    "[gpu]\nenabled = false\n"
)

#: What no line of this module ever holds: it never turns a Windows feature
#: on, updates Windows' Linux layer or changes its defaults (pinned).
NEVER_WSL_ARGS: tuple[str, ...] = (
    "--install", "--update", "--set-default", "--set-default-version", "--set-version", "--enable",
    "--mount", "--manage", "--shutdown", "dism", "Enable-WindowsOptionalFeature", "--unregister",
    "--uninstall", "--enable-wsl1",
    # H-40 part B, the H-39 validator: the old spelling of --set-default,
    # copying a Linux out, and changing how its disk grows.
    "--setdefault", "--export", "--set-sparse",
)
#: H-39: Windows' Linux layer's SHORT switches that do what a word of
#: :data:`NEVER_WSL_ARGS` does (``-s`` names the default Linux). Read only in
#: ``wsl.exe``'s own part of a line, before ``--exec`` / ``-e`` / ``--``:
#: after it every word belongs to the program run inside the small Linux
#: (``sh -c``, ``pkill -KILL -f``).
NEVER_WSL_SHORT: tuple[str, ...] = ("-s",)
#: Where ``wsl.exe``'s own switches end and the program inside begins.
_EXEC_SWITCHES: tuple[str, ...] = ("--exec", "-e", "--")
#: H-40 part B: stopping a Linux (``--terminate`` / ``-t``) is let through
#: only for Iron Jarvis's OWN small Linux (``stop_small_linux``); never the
#: user's own Linux.
_STOP_SWITCHES: tuple[str, ...] = ("--terminate", "-t")

# --------------------------------------------------------------------------- #
# the room's socket filter (review of 29-d)
# --------------------------------------------------------------------------- #

#: A process in Windows' own Linux layer can reach Windows itself over a
#: socket family no network namespace cuts (``AF_VSOCK``: Windows' file
#: sharing and program-launch services listen there). Every room's command
#: runs under a filter that lets ``socket()`` / ``socketpair()`` open ONLY
#: these families: Unix (local, 1), Internet (2 and 10: inside the room's own
#: network, which holds only the loopback) and the kernel's own netlink (16).
#: Any other is refused ("family not supported").
ALLOWED_FAMILIES: tuple[int, ...] = (1, 2, 10, 16)
#: The kernel's architecture numbers (``AUDIT_ARCH_*``): a call made in
#: another one (a 32-bit program) ends the process.
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
#: ``socket`` and ``socketpair`` per processor.
_SOCKET_NRS = {"x86_64": (41, 53), "aarch64": (198, 199)}
#: ``io_uring_setup``, ``_enter``, ``_register`` (the same on both): io_uring
#: can open a socket without the ``socket`` call, so it is refused whole.
_IO_URING_NRS: tuple[int, ...] = (425, 426, 427)
#: The x32 calls of an x86_64 kernel (numbers from this bit up): refused.
_X32_BIT = 0x40000000
_EPERM, _EAFNOSUPPORT = 1, 97
RET_ALLOW, RET_ERRNO, RET_KILL_PROCESS = 0x7FFF0000, 0x00050000, 0x80000000
#: Classic BPF: load a word of ``seccomp_data``, jump if equal / greater or
#: equal, return.
BPF_LD_W_ABS, BPF_JEQ_K, BPF_JGE_K, BPF_RET_K = 0x20, 0x15, 0x35, 0x06


def seccomp_filter(machine: "str | None" = None) -> bytes:
    """The room's socket filter for ``machine`` (default this PC's), as
    bubblewrap's ``--seccomp`` reads it: ``struct sock_filter`` records,
    little-endian. PURE (and pinned: ``tests/test_sealed_room_wsl_plan``
    runs it through a small BPF reader)."""
    import struct

    m = machine or arch()
    sock, pair = _SOCKET_NRS[m]
    prog: list[list[Any]] = []
    labels: dict[str, int] = {}

    def op(code: int, k: int, jt: "int | str" = 0, jf: "int | str" = 0) -> None:
        prog.append([code, jt, jf, k])

    def here(name: str) -> None:
        labels[name] = len(prog)

    op(BPF_LD_W_ABS, 4)                          # seccomp_data.arch
    op(BPF_JEQ_K, _AUDIT_ARCH[m], "nr", 0)
    op(BPF_RET_K, RET_KILL_PROCESS)
    here("nr")
    op(BPF_LD_W_ABS, 0)                          # seccomp_data.nr
    op(BPF_JGE_K, _X32_BIT, "eperm", 0)
    for nr in _IO_URING_NRS:
        op(BPF_JEQ_K, nr, "eperm", 0)
    op(BPF_JEQ_K, sock, "family", 0)
    op(BPF_JEQ_K, pair, "family", 0)
    op(BPF_RET_K, RET_ALLOW)
    here("family")
    op(BPF_LD_W_ABS, 16)                         # args[0], its low 32 bits (the family is an int)
    for fam in ALLOWED_FAMILIES:
        op(BPF_JEQ_K, fam, "allow", 0)
    op(BPF_RET_K, RET_ERRNO | _EAFNOSUPPORT)
    here("allow")
    op(BPF_RET_K, RET_ALLOW)
    here("eperm")
    op(BPF_RET_K, RET_ERRNO | _EPERM)
    out = b""
    for i, (code, jt, jf, k) in enumerate(prog):
        jt = labels[jt] - i - 1 if isinstance(jt, str) else jt
        jf = labels[jf] - i - 1 if isinstance(jf, str) else jf
        out += struct.pack("<HBBI", code, jt, jf, k)
    return out

#: An in-Linux path Iron Jarvis makes (a room's mount points): plain only.
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_./-]{1,200}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

NOT_WINDOWS = "Iron Jarvis's own small Linux is for Windows only."
NO_WSL = (
    "Windows' own Linux layer is not turned on on this PC, and the sealed room needs it. Iron Jarvis never "
    "turns a Windows feature on itself: Microsoft's page says how."
)
SLOW = "Windows' own Linux layer did not answer within {s} seconds, so the sealed room cannot start."
NOT_SET_UP = (
    "The sealed room is not set up on this PC yet: Settings › Agents & automation › Night shift › Set up the "
    "sealed room (it downloads a small Linux of about 4 MB and the room's two programs)."
)
NOT_MEASURED = "The sealed room was set up, but its checks did not pass ({why}), so it is not used."
NO_HOME = "Iron Jarvis's own folder is not known yet, so the sealed room cannot be found."
CHANGED = "its record names another small Linux; set it up again"
#: H-39: the small Linux was made from a base this version does not pin (an
#: older one, before an update): never ready, and the setup says how to
#: remove it (Iron Jarvis never removes it itself).
OLD_BASE = (
    "The sealed room was set up from an older small Linux than this version of Iron Jarvis uses, so it is "
    "not used: remove it as the Handbook says (the sealed room on Windows, removing it) and set it up again."
)
OLD_BASE_SETUP = (
    "Iron Jarvis's own small Linux on this PC was made from an older base than this version uses; remove it "
    "as the Handbook says (the sealed room on Windows, removing it) and set it up again"
)
#: Review of H-39: the same refusal when this home keeps no record of the
#: base at all (its sealed-room folder was deleted before the small Linux
#: was removed): it never claims an older base.
NO_BASE_SETUP = (
    "Iron Jarvis's own small Linux on this PC has no record of what it was made from (its sealed-room folder "
    "may have been deleted); remove it as the Handbook says (the sealed room on Windows, removing it) and set "
    "it up again"
)
#: What Settings and the doctor say beside "ready (Iron Jarvis's own small Linux)".
NOTE = (
    "A small Linux of Iron Jarvis's own, in Windows' own Linux layer: each task's commands see only their own "
    "copy of the folder and the small Linux's own programs (a shell and git), never your other files or "
    "Windows programs, and have no network. It has no Python or Node of its own, so a folder whose checks "
    "need them runs them as before only if you say no for it. It shares its Linux core with any other Linux "
    "you run on this PC, so it is weaker than a sealed room made by Docker or Podman."
)
#: The record's sentence for a task whose every command ran in this room.
SEALED = (
    "Its commands ran in a sealed room that held only this task's copy of the folder and had no network: "
    "Iron Jarvis's own small Linux, in Windows' own Linux layer, with its own programs only. It shares its "
    "Linux core with any other Linux you run on this PC, so it is weaker than a sealed room made by Docker "
    "or Podman."
)
#: What a sealed task's or session's model is told.
MODEL_NOTE = (
    "Your commands run in a sealed room: a small Linux (sh, not Windows) that holds only this copy of the "
    "folder at /workspace (the only place you can change), with no network. Its only programs are a shell "
    "with the usual small tools and git: there is no Python, Node or Windows program, and nothing can be "
    "downloaded or installed. Every command starts fresh: a program you start in the background runs on a "
    "network of its own, so no page it serves can be seen from this PC: start it and test it in one command."
)
#: The words where a page door would be.
NO_DOOR = (
    "It has no page door: in Iron Jarvis's own small Linux each command has a network of its own, so a page "
    "served in it cannot be seen here."
)
#: The card's sentence before the setup (D-29.3: names the download and where it comes from).
SETUP_WORDS = (
    "Set up the sealed room on this PC: Iron Jarvis downloads a small Linux (Alpine Linux 3.21, about 4 MB) "
    "and the room's two programs, bubblewrap and git (about 10 MB), from " + SOURCE + ", checks the small "
    "Linux against its published checksum, and keeps it in Windows' own Linux layer under Iron Jarvis's own "
    "folder. It adds one small Linux to Windows' own list of Linux (its name starts with IronJarvisRoom; "
    "Windows Terminal and File Explorer list it too). Iron Jarvis never removes it: it stays until you remove "
    "it, also after Iron Jarvis is uninstalled, and the Handbook says how. Then it checks that the room sees "
    "one folder alone, starts no Windows program and has no network; only then are night tasks sealed in it, "
    "by themselves (a folder you say no for runs as before). It has no Python or Node of its own."
)
#: Why a folder cannot be held by this room.
NOT_ON_A_DRIVE = "{what} is not on a drive of this PC with a letter, so Iron Jarvis's own small Linux cannot hold it"

#: The proofs of :func:`measure`, each required (the plan's three measurements
#: and 29-c's own five: ``room_bwrap.PROOFS``).
PROOFS: tuple[str, ...] = (
    "one_folder_alone", "inside_file_visible", "outside_file_not_visible", "home_not_visible",
    "drives_not_mounted", "no_windows_program", "no_network", "sockets_limited", "survives_restart",
    "stop_kills", "nothing_left",
)
#: Which of the plan's three measurements each proof belongs to.
MEASUREMENTS: dict[str, tuple[str, ...]] = {
    "one Windows folder is mounted alone": ("one_folder_alone", "inside_file_visible", "outside_file_not_visible"),
    "no other Windows file and no Windows program": ("drives_not_mounted", "home_not_visible", "no_windows_program"),
    "no network": ("no_network", "sockets_limited"),
    "the room holds when the small Linux stops": ("survives_restart",),
}
PROOF_WORDS: dict[str, str] = {
    "one_folder_alone": "the room saw a Windows folder other than its own",
    "inside_file_visible": "the room could not see its own copy of the folder",
    "outside_file_not_visible": "the room could see a file beside its folder",
    "home_not_visible": "the room could see a home folder",
    "drives_not_mounted": "a drive of this PC was still mounted in the small Linux",
    "no_windows_program": "a Windows program could be started from the small Linux",
    "no_network": "the room could still reach a network",
    "sockets_limited": "the room could open a connection to Windows outside its network",
    "survives_restart": "the room lost its folder when the small Linux stopped",
    "stop_kills": "a stopped command kept running",
    "nothing_left": "something of the check was left behind",
}

# --------------------------------------------------------------------------- #
# the scripts (constants: only base64 and checked names reach them)
# --------------------------------------------------------------------------- #

#: Runs ONE line (base64 of a shell-quoted argv) as itself: ``exec``, so the
#: line's own program (bubblewrap) is what the Stop's token finds.
#: Review of 29-d: the room's socket filter is handed to bubblewrap on
#: descriptor 3 (``--seccomp 3``); with no filter file the line never starts.
LAUNCH = 'eval "exec $(printf %s "$1" | base64 -d) 3<' + SECCOMP_FILE + '"'

#: The setup step (the small Linux's administrator, network on, before any
#: folder of the user's is in it). ``$1`` = base64 of :data:`WSL_CONF`,
#: ``$2`` = base64 of the room's socket filter (:func:`seccomp_filter`).
CONFIGURE_SCRIPT = (
    "set -e; printf %s \"$1\" | base64 -d > /etc/wsl.conf; "
    f"mkdir -p {SECCOMP_DIR}; printf %s \"$2\" | base64 -d > {SECCOMP_FILE}; chmod 644 {SECCOMP_FILE}; "
    f"id -u {ROOM_USER} >/dev/null 2>&1 || adduser -D -u {ROOM_UID} -s /bin/sh {ROOM_USER}; "
    "passwd -l root >/dev/null 2>&1 || true; "
    f"apk add --no-cache {' '.join(PACKAGES)}; "
    f"mkdir -p {MOUNT_TOP} {WSL_LIB}; chmod 755 {MOUNT_TOP}; "
    f"test -x {BWRAP}; echo ij-configured"
)

#: Mount ONE room's two Windows folders alone (the administrator; ``$1`` the
#: room's name, ``$2`` / ``$3`` base64 of the Windows folders). A folder
#: already mounted is left as it is; ``ij-mounted-1`` says one HAD to be
#: mounted (review of 29-d: Windows' Linux layer stops an idle small Linux,
#: and a room's mounts go with it, so this runs before EVERY command).
MOUNT_SCRIPT = (
    "set -e; n=$1; case $n in ''|.|..|*[!A-Za-z0-9_.-]*) exit 64;; esac; "
    "w=$(printf %s \"$2\" | base64 -d); g=$(printf %s \"$3\" | base64 -d); "
    f"d={MOUNT_TOP}/$n; mkdir -p \"$d/work\" \"$d/git\"; f=0; "
    "grep -q \" $d/work \" /proc/mounts || { "
    f"mount -t drvfs \"$w\" \"$d/work\" -o uid={ROOM_UID},gid={ROOM_UID},metadata || exit 65; f=1; }}; "
    "grep -q \" $d/git \" /proc/mounts || { "
    f"mount -t drvfs \"$g\" \"$d/git\" -o uid={ROOM_UID},gid={ROOM_UID},metadata || exit 65; f=1; }}; "
    "echo ij-mounted-$f"
)

#: Remove ONE room's mounts: ``umount`` and ``rmdir`` only (never a delete
#: through a mount: what is behind it is the user's own Windows folder).
UNMOUNT_SCRIPT = (
    "n=$1; case $n in ''|.|..|*[!A-Za-z0-9_.-]*) exit 64;; esac; "
    f"d={MOUNT_TOP}/$n; umount \"$d/work\" 2>/dev/null; umount \"$d/git\" 2>/dev/null; "
    "rmdir \"$d/work\" \"$d/git\" \"$d\" 2>/dev/null; "
    "if grep -q \" $d/\" /proc/mounts; then echo ij-still-mounted; else echo ij-unmounted; fi"
)

#: Inside a room, before its first command, again whenever its folders had
#: to be mounted again (and in :func:`measure`): every network it sees, every
#: mount it has (``/proc/self/mountinfo``), and that its socket filter is on
#: (``Seccomp: 2``).
ROOM_CHECK = ("cat /proc/net/dev; echo ij-room-net; cat /proc/self/mountinfo; echo ij-room-ok; "
              "grep '^Seccomp:' /proc/self/status; echo ij-room-sec")

#: The file systems that are Windows' own folders seen from the small Linux.
WINDOWS_FS = ("9p", "drvfs", "virtiofs", "v9fs", "fuse.drvfs")
#: The places a room's own Windows folders are (and nothing else may be one).
ROOM_OWN = (R.WORKSPACE, f"{R.WORKSPACE}/.git", R.GIT_DIR)


# --------------------------------------------------------------------------- #
# pure pieces
# --------------------------------------------------------------------------- #


def on_windows() -> bool:
    return sys.platform == "win32"


def b64(text: str) -> str:
    """``text`` as base64 (only ``A-Za-z0-9+/=``: nothing a command line or a
    shell on the way can read as anything)."""
    return base64.b64encode(str(text).encode("utf-8")).decode("ascii")


def arch() -> str:
    """The processor's name as Alpine names it."""
    m = (_platform.machine() or "").lower()
    return "aarch64" if m in ("arm64", "aarch64") else "x86_64"


def base_spec(machine: "str | None" = None) -> dict[str, Any]:
    return BASES[machine or arch()]


def distro_name(home: Any) -> str:
    """``IronJarvisRoom-<this home's tag>``: never another home's."""
    return f"{DISTRO_PREFIX}{R.home_tag(home)}"


def state_dir(home: Any) -> Path:
    return Path(str(home)) / "sealed-room"


def record_path(home: Any) -> Path:
    return state_dir(home) / "wsl.json"


def disk_dir(home: Any) -> Path:
    """Where the small Linux's disk lives (Iron Jarvis's own folder)."""
    return state_dir(home) / "linux"


def check_args(argv: "list[str]") -> "list[str]":
    """Refuses a line to Windows' Linux layer that turns anything of Windows
    on, removes it or changes its defaults (:data:`NEVER_WSL_ARGS` anywhere
    in the line; :data:`NEVER_WSL_SHORT` in ``wsl.exe``'s own switches,
    before ``--exec``). PURE."""
    own = True
    for i, a in enumerate(argv):
        low = str(a).lower()
        for never in NEVER_WSL_ARGS:
            if low == never.lower() or low.startswith(never.lower() + "="):
                raise R.RoomRefused("Iron Jarvis never changes Windows' own Linux layer itself.")
        if own and i > 0:
            # H-39: ``-s X`` makes X the default Linux (any case: the safe side).
            if low in NEVER_WSL_SHORT:
                raise R.RoomRefused("Iron Jarvis never changes Windows' own Linux layer itself.")
            if low in _STOP_SWITCHES or low.startswith(_STOP_SWITCHES[0] + "="):
                name = low.split("=", 1)[1] if "=" in low else (str(argv[i + 1]) if i + 1 < len(argv) else "")
                if not (_SAFE_NAME.match(name) and name.lower().startswith(DISTRO_PREFIX.lower())):
                    raise R.RoomRefused("Iron Jarvis never changes Windows' own Linux layer itself.")
            if low in _EXEC_SWITCHES:
                own = False
    return argv


def import_argv(wsl: str, name: str, folder: str, tar: str) -> "list[str]":
    """``wsl --import`` of the pinned base under Iron Jarvis's own folder. PURE."""
    if not _SAFE_NAME.match(name) or not name.startswith(DISTRO_PREFIX):
        raise R.RoomRefused("That is not a name of Iron Jarvis's own small Linux.")
    return check_args([str(wsl), "--import", name, str(folder), str(tar), "--version", "2"])


def as_user_argv(wsl: str, name: str, user: str, script: str, *args: str) -> "list[str]":
    """One constant ``script`` run in the small Linux as ``user``, with
    ``args`` (each checked: base64 or a plain name). PURE."""
    if not _SAFE_NAME.match(name) or not name.startswith(DISTRO_PREFIX):
        raise R.RoomRefused("That is not a name of Iron Jarvis's own small Linux.")
    if user not in ("root", ROOM_USER):
        raise R.RoomRefused("That is not a user of Iron Jarvis's own small Linux.")
    for a in args:
        if not re.fullmatch(r"[A-Za-z0-9+/=_.-]{0,200000}", str(a)):
            raise R.RoomRefused("A setting of the sealed room holds a character it cannot pass along.")
    return check_args([str(wsl), "--distribution", name, "--user", user, "--cd", "/", "--exec", SHELL, "-c",
                       script, "ij", *[str(a) for a in args]])


def wsl_path_of(path: Any) -> str:
    """A Windows folder as ``mount -t drvfs`` takes it: ``C:\\…`` on a drive
    with a letter; "" for anything else (a share, a device path). PURE."""
    text = str(path or "")
    if (
        re.match(r"^[A-Za-z]:[\\/]", text)
        and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in text)
    ):
        return text.replace("/", "\\")
    return ""


def misfit(*places: "tuple[str, Any]") -> str:
    """Why this room cannot hold a task's or a session's folders ("" when it
    can): each must be on a drive of this PC with a letter. PURE."""
    for what, path in places:
        if path and not wsl_path_of(path):
            return NOT_ON_A_DRIVE.format(what=what)
    return ""


def mounts_of(name: str) -> "tuple[str, str]":
    """A room's two mount points inside the small Linux. PURE."""
    if not isinstance(name, str) or name in (".", "..") or ".." in name or not _SAFE_NAME.match(name):
        raise R.RoomRefused("That is not a name of a sealed room.")
    work, git = f"{MOUNT_TOP}/{name}/work", f"{MOUNT_TOP}/{name}/git"
    for p in (work, git):
        if not _SAFE_PATH.match(p):
            raise R.RoomRefused("That is not a name of a sealed room.")
    return work, git


def room_line(name: str, *, command: str, cwd: str, token: str) -> "list[str]":
    """The in-Linux line of ONE command: 29-c's own bubblewrap line
    (``room_bwrap.room_argv``) over the room's own two mounts, the small
    Linux's system folders read-only and Windows' driver folder covered,
    and only the room's own variables. PURE."""
    from . import room_bwrap as RB

    work, git = mounts_of(name)
    env = RB.room_env({"PATH": RB.BASE_PATH})
    argv = RB.room_argv(BWRAP, env_cmd=ENV_CMD, system=list(SYSTEM), workspace=work, git_dir=git,
                        git_link=f"{work}/.git", binds=[], env=env, cwd=cwd, command=command, token=token)
    # Windows' driver folder (a Windows folder Windows' Linux layer puts in
    # /usr) is covered by an empty one, right after the system folders; the
    # socket filter is read from descriptor 3 (:data:`LAUNCH`).
    at = argv.index("--proc")
    return [*argv[:at], "--tmpfs", WSL_LIB, "--seccomp", "3", *argv[at:]]


def probe_line() -> "list[str]":
    """The in-Linux line of the room's own check (:data:`ROOM_CHECK`): the
    same start as every room. PURE."""
    from . import room_bwrap as RB

    env = {"PATH": RB.BASE_PATH, "HOME": R.ROOM_HOME}
    head = [*RB.env_args(ENV_CMD, env), *RB.base_args(BWRAP, list(SYSTEM))]
    at = head.index("--proc")
    return [*head[:at], "--tmpfs", WSL_LIB, "--seccomp", "3", *head[at:], "--chdir", "/", "--", SHELL, "-c",
            ROOM_CHECK]


def launch_argv(wsl: str, distro: str, line: "list[str]") -> "list[str]":
    """Windows' side of one in-Linux line: the room's non-root user, the
    line as base64 (:data:`LAUNCH`). PURE."""
    return as_user_argv(wsl, distro, ROOM_USER, LAUNCH, b64(shlex.join(line)))


def windows_mounts(mountinfo: str) -> "list[str]":
    """The mount points in ``/proc/self/mountinfo`` text whose file system is
    a Windows folder (:data:`WINDOWS_FS`). PURE."""
    out: list[str] = []
    for line in str(mountinfo or "").splitlines():
        left, sep, right = line.partition(" - ")
        parts, rest = left.split(), right.split()
        if not sep or len(parts) < 5 or not rest:
            continue
        if rest[0].lower() in WINDOWS_FS:
            out.append(parts[4].replace("\\040", " "))
    return out


def drive_mounts(proc_mounts: str, own: "tuple[str, ...]" = ()) -> "list[str]":
    """The mount points in ``/proc/mounts`` text whose source is a drive of
    Windows (``C:\\``, ``C:``, a share), other than ``own``. PURE."""
    out: list[str] = []
    for line in str(proc_mounts or "").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        src, point = parts[0].replace("\\134", "\\"), parts[1]
        if re.match(r"^[A-Za-z]:($|[\\/])", src) or src.startswith(("\\\\", "//")):
            if not any(point == o or point.startswith(o.rstrip("/") + "/") for o in own):
                out.append(point)
    return out


def seccomp_on(text: str) -> bool:
    """Does ``/proc/self/status`` text say a seccomp filter is on? PURE."""
    return bool(re.search(r"^Seccomp:\s*2\s*$", str(text or ""), re.M))


def check_room_output(text: str, *, sockets: bool = True) -> str:
    """Why a room's own check (:data:`ROOM_CHECK`) says it is not sealed, or
    "" when it is: only the loopback, no Windows folder but the room's own,
    and (``sockets``) its socket filter on. PURE."""
    from . import room_bwrap as RB

    if "ij-room-ok" not in text or "ij-room-net" not in text or (sockets and "ij-room-sec" not in text):
        return "its own check did not finish"
    net, _, rest = text.partition("ij-room-net")
    mounts, _, sec = rest.partition("ij-room-ok")
    names = RB.interfaces(net)
    if names != ["lo"]:
        return PROOF_WORDS["no_network"]
    others = [m for m in windows_mounts(mounts) if m not in ROOM_OWN]
    if others:
        return PROOF_WORDS["one_folder_alone"]
    if sockets and not seccomp_on(sec.split("ij-room-sec", 1)[0]):
        return PROOF_WORDS["sockets_limited"]
    return ""


def rooms_mounted(proc_mounts: str) -> "set[str]":
    """The rooms whose folders are mounted in the small Linux, from its
    ``/proc/mounts`` text (every mount under :data:`MOUNT_TOP`). PURE."""
    out: set[str] = set()
    top = MOUNT_TOP.rstrip("/") + "/"
    for line in str(proc_mounts or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith(top):
            name = parts[1][len(top):].split("/", 1)[0]
            if name:
                out.add(name)
    return out


def utf16(data: "bytes | None") -> str:
    """``wsl.exe``'s own output (UTF-16 on most Windows versions). PURE."""
    raw = bytes(data or b"")
    if raw.count(b"\x00") > len(raw) // 4:
        try:
            return raw.decode("utf-16-le", errors="replace").replace("\x00", "").replace("\r\n", "\n")
        except Exception:  # noqa: BLE001
            pass
    return procs.text(raw)


# --------------------------------------------------------------------------- #
# calling Windows' Linux layer
# --------------------------------------------------------------------------- #


#: The variables ``wsl.exe`` itself starts with: Windows' own few, and
#: ``WSLENV`` empty so NOTHING of the app's environment is passed inside.
_HOST_KEYS = ("SystemRoot", "windir", "SystemDrive", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA",
              "APPDATA", "USERNAME", "PROGRAMDATA", "PROGRAMFILES")


def host_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _HOST_KEYS if os.environ.get(k)}
    root = env.get("SystemRoot") or os.environ.get("SYSTEMROOT") or "C:\\Windows"
    env["PATH"] = f"{root}\\System32;{root}"
    env["WSLENV"] = ""
    return env


def find() -> "str | None":
    """``wsl.exe`` (Windows only; None when the search is off)."""
    if not on_windows() or not NAMES:
        return None
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or ""
    for name in NAMES:
        if os.path.isabs(name) and os.path.isfile(name):
            return name
        if root:
            cand = os.path.join(root, "System32", name)
            if os.path.isfile(cand):
                return cand
        path = shutil.which(name)
        if path:
            return path
    return None


def _cmd(path: str) -> "list[str]":
    return list(R._cmd_of(path))  # noqa: SLF001 — from source, a fake ``.py`` runs under this Python


def call(argv: "list[str]", timeout: float, **kw: Any) -> procs.Result:
    """One bounded call of ``wsl.exe`` (killed as a tree). Every line passes
    :func:`check_args` first."""
    check_args(argv)
    return procs.run([*_cmd(argv[0]), *argv[1:]], timeout=timeout, env=host_env(), **kw)


#: 29-d: ONE lock for "is the small Linux in use" and "is it being set up":
#: a room starts only while no setup runs, and a setup starts only while no
#: room is started (both checked and written under it).
_USE_LOCK = threading.Lock()
_LIVE: set[str] = set()
_SETTING_UP = {"on": False}
BEING_SET_UP = "the sealed room is being set up right now"

_ASKED = {"once": False}
_ASK_LOCK = threading.Lock()


def _ask(wsl: str, *args: str) -> "procs.Result | None":
    with _ASK_LOCK:
        limit = PROBE_TIMEOUT_S if _ASKED["once"] else FIRST_PROBE_TIMEOUT_S
    try:
        return call([wsl, *args], limit)
    except OSError:
        return None
    finally:
        with _ASK_LOCK:
            _ASKED["once"] = True


def layer_on(wsl: str) -> "tuple[bool, str]":
    """Is Windows' own Linux layer on? ``(True, "")`` or ``(False, why)``."""
    r = _ask(wsl, "--status")
    if r is None:
        return False, NO_WSL
    if r.timed_out:
        return False, SLOW.format(s=int(PROBE_TIMEOUT_S))
    if r.returncode != 0:
        log.info("Windows' Linux layer answered --status with %s: %s", r.returncode,
                 R._first_line(utf16(r.stdout) or utf16(r.stderr)))  # noqa: SLF001
        return False, NO_WSL
    return True, ""


def registered(wsl: str, name: str) -> "bool | None":
    """Is the small Linux ``name`` in Windows' Linux layer? None: unknown."""
    r = _ask(wsl, "--list", "--quiet")
    if r is None or r.timed_out:
        return None
    names = [ln.strip() for ln in utf16(r.stdout).splitlines() if ln.strip()]
    return name in names


# --------------------------------------------------------------------------- #
# the kept record of the measurements
# --------------------------------------------------------------------------- #

_RECORD_LOCK = threading.Lock()


def read_record(home: Any) -> "dict[str, Any] | None":
    try:
        data = json.loads(record_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def imported_path(home: Any) -> Path:
    return state_dir(home) / "imported.json"


def read_imported(home: Any) -> "dict[str, Any] | None":
    """Which pinned base this home's small Linux was made from."""
    try:
        data = json.loads(imported_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_imported(home: Any, spec: dict[str, Any]) -> None:
    path = imported_path(home)
    with _RECORD_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"file": spec["file"], "sha256": spec["sha256"]}), encoding="utf-8")


def write_record(home: Any, record: dict[str, Any]) -> None:
    path = record_path(home)
    with _RECORD_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)


def base_is_pinned(base: "dict[str, Any] | None", machine: "str | None" = None) -> bool:
    """H-39: is ``base`` (``{"file", "sha256"}`` as :func:`write_imported`
    keeps it, or a record's ``base`` / ``base_sha256``) THIS version's pinned
    base for this processor (:data:`BASES`)? PURE."""
    try:
        spec = base_spec(machine)
    except KeyError:
        return False
    got = base or {}
    return bool(got.get("file")) and got.get("file") == spec["file"] and got.get("sha256") == spec["sha256"]


def record_ok(record: "dict[str, Any] | None", home: Any, machine: "str | None" = None) -> "tuple[bool, str]":
    """Did THIS small Linux pass every measurement? ``(True, "")`` only when
    the record names this home's small Linux, it was made from THIS
    version's pinned base (:func:`base_is_pinned`: a record of an older base
    is never ready, H-39) and every proof of :data:`PROOFS` is True. PURE."""
    if not record:
        return False, NOT_SET_UP
    if record.get("distro") != distro_name(home):
        return False, NOT_MEASURED.format(why=CHANGED)
    if not base_is_pinned({"file": record.get("base"), "sha256": record.get("base_sha256")}, machine):
        return False, OLD_BASE
    proofs = record.get("proofs") if isinstance(record.get("proofs"), dict) else {}
    failed = [p for p in PROOFS if proofs.get(p) is not True]
    if failed or record.get("ok") is not True:
        why = record.get("error") or (PROOF_WORDS.get(failed[0], failed[0]) if failed else "a check failed")
        return False, NOT_MEASURED.format(why=str(why)[:300])
    return True, ""


# --------------------------------------------------------------------------- #
# is it there, and did it pass
# --------------------------------------------------------------------------- #


def app_home() -> str:
    with R._STATUS_LOCK:  # noqa: SLF001
        return R._APP_HOME["path"]  # noqa: SLF001


def probe() -> "R.Status | None":
    """Is Iron Jarvis's own small Linux a sealed room on this PC? ``None``
    when it is not looked for (not Windows, or :data:`NAMES` is empty); else
    a ``Status`` — ready only when Windows' Linux layer is on, this home's
    small Linux is in it, and its kept record says every measurement passed
    for this version's base. Starts nothing in the small Linux (each room
    checks itself before its first command). BLOCKING; never raises."""
    if not on_windows() or not NAMES:
        return None
    path = find()
    if not path:
        return R.Status(False, None, NO_WSL)
    eng = R.Engine(KIND, path)
    on, why = layer_on(path)
    if not on:
        return R.Status(False, None if why == NO_WSL else eng, why)
    home = app_home()
    if not home:
        return R.Status(False, eng, NO_HOME)
    there = registered(path, distro_name(home))
    if there is None:
        return R.Status(False, eng, SLOW.format(s=int(PROBE_TIMEOUT_S)))
    if not there:
        return R.Status(False, eng, NOT_SET_UP)
    ok, why = record_ok(read_record(home), home)
    return R.Status(True, eng, "") if ok else R.Status(False, eng, why)


def engine() -> "R.Engine":
    """``wsl.exe``, when this home's small Linux is a sealed room here (the
    app's remembered answer). Raises ``RoomRefused`` in words."""
    st = R.wsl_status()
    if st.ready and st.engine is not None:
        return st.engine
    raise R.RoomRefused(st.reason or NOT_SET_UP)


# --------------------------------------------------------------------------- #
# the room
# --------------------------------------------------------------------------- #


def mount(wsl: str, distro: str, name: str, worktree: str, git_copy: str) -> bool:
    """Mount ONE room's copy of the folder and its history copy, alone (a
    folder already mounted is left as it is). True when one HAD to be
    mounted. Raises ``RoomRefused``."""
    w, g = wsl_path_of(worktree), wsl_path_of(git_copy)
    if not w or not g:
        raise R.RoomRefused(NOT_ON_A_DRIVE.format(what="its copy of the folder"))
    mounts_of(name)
    r = call(as_user_argv(wsl, distro, "root", MOUNT_SCRIPT, name, b64(w), b64(g)), MOUNT_TIMEOUT_S)
    out = procs.text(r.stdout)
    if r.timed_out or r.returncode != 0 or "ij-mounted" not in out:
        log.warning("a sealed room's folders could not be mounted: %s",
                    R._first_line(procs.text(r.stderr) or out) or f"exit {r.returncode}")  # noqa: SLF001
        raise R.RoomRefused("its copy of the folder could not be put in Iron Jarvis's own small Linux")
    return "ij-mounted-1" in out


def rooms_in_use(wsl: str, distro: str, *, own: str = "") -> "set[str]":
    """The rooms (other than ``own``) whose folders are mounted in the small
    Linux NOW: the sealed sessions using it, also another process's (``room
    -check`` from a terminal cannot see the app's own list). Raises
    ``RoomRefused`` when it cannot be read."""
    # As the administrator: a small Linux whose setup stopped before its
    # room's user was made is read too.
    r = call(as_user_argv(wsl, distro, "root", "cat /proc/mounts"), MOUNT_TIMEOUT_S)
    if r.timed_out or r.returncode != 0:
        raise R.RoomRefused("it could not be read whether a sealed session is using the sealed room")
    return rooms_mounted(procs.text(r.stdout)) - ({own} if own else set())


IN_USE = "A sealed session is using the sealed room now: set it up again when it ends."


def stop_small_linux(wsl: str, distro: str, *, own: str = "") -> None:
    """Stop this home's small Linux (``--terminate`` of its one name), only
    while no sealed session other than ``own`` has its folders mounted in it.
    Raises ``RoomRefused`` (:data:`IN_USE`)."""
    if rooms_in_use(wsl, distro, own=own):
        raise R.RoomRefused(IN_USE)
    call([wsl, "--terminate", distro], PROBE_TIMEOUT_S * 4)


def unmount(wsl: str, distro: str, name: str) -> bool:
    """Remove ONE room's mounts (``umount``, ``rmdir``). True when none is
    left. Never raises."""
    try:
        r = call(as_user_argv(wsl, distro, "root", UNMOUNT_SCRIPT, name), MOUNT_TIMEOUT_S)
    except (OSError, R.RoomRefused):
        return False
    return "ij-unmounted" in procs.text(r.stdout)


def check_room(wsl: str, distro: str) -> None:
    """A room's own check from inside (:data:`ROOM_CHECK`): only the
    loopback, no Windows folder. Raises ``RoomRefused``."""
    r = call(launch_argv(wsl, distro, probe_line()), MOUNT_TIMEOUT_S)
    why = "it did not answer in time" if r.timed_out else check_room_output(procs.text(r.stdout))
    if r.returncode != 0 and not why:
        why = "its own check did not finish"
    if why:
        log.warning("Iron Jarvis's own small Linux failed its room check: %s / %s", why,
                    R._first_line(procs.text(r.stderr)))  # noqa: SLF001
        raise R.RoomRefused(f"Iron Jarvis's own small Linux is not sealed now: {why}")


class WslRoom(R.Room):
    """One sealed session's room in Iron Jarvis's own small Linux: no image,
    no page door; its two Windows folders mounted alone; each command its
    own bubblewrap room, as the non-root user."""

    kind = KIND
    has_door = False

    def __init__(self, thread_id: str, *, home: Any, worktree: str, branch: str) -> None:  # noqa: D107
        self.thread_id = str(thread_id)
        self.home = Path(str(home))
        self.worktree = str(worktree)
        self.branch = str(branch)
        self.image = ""
        self.deps: list[tuple[str, str]] = []
        self.ports: list[int] = []
        self._door = None
        self.name = R.room_name(self.home, self.thread_id)
        self.started = False
        self._cloned = False
        self._mounted = False
        self._lock = threading.Lock()
        self._wsl = ""
        #: Whose small Linux the room is in: the app's (its home's).
        self.distro = ""
        self.packages: list[str] = []

    def start(self) -> None:
        """Get the room ready (once): the small Linux is a sealed room here,
        the copy is git's own, marked sealed, the history copy made, the two
        folders mounted alone and the room checked from inside. Raises
        ``RoomRefused``."""
        with self._lock:
            if self.started:
                return
            eng = engine()
            R.check_workspace(self.worktree)
            if not Path(self.worktree).is_dir():
                raise R.RoomRefused("its copy of the folder is gone")
            why = misfit(("its copy of the folder", self.worktree), ("Iron Jarvis's own folder", str(self.home)))
            if why:
                raise R.RoomRefused(why)
            R.guard_host_git(self.worktree)
            R.mark_sealed(self.worktree)
            self._clone()
            self._wsl = eng.path
            self.distro = distro_name(app_home() or self.home)
            with _USE_LOCK:
                if _SETTING_UP["on"]:
                    raise R.RoomRefused(BEING_SET_UP)
                _LIVE.add(self.name)
            try:
                mount(self._wsl, self.distro, self.name, self.worktree, str(self.git_copy))
                self._mounted = True
                check_room(self._wsl, self.distro)
            except BaseException:
                if self._mounted:
                    unmount(self._wsl, self.distro, self.name)
                    self._mounted = False
                with _USE_LOCK:
                    _LIVE.discard(self.name)
                raise
            self.started = True

    def _ready(self) -> None:
        """Started, AND its two folders mounted now. Windows' own Linux layer
        stops a small Linux that nothing is attached to after a few seconds,
        and a room's mounts go with it (review of 29-d): before EVERY
        command they are mounted again where they are gone, and the room is
        then checked again from inside before the command runs. Raises
        ``RoomRefused``."""
        self.start()
        with self._lock:
            if not self.started or not self._wsl:
                raise R.RoomRefused("the sealed room was closed")
            if mount(self._wsl, self.distro, self.name, self.worktree, str(self.git_copy)):
                self._mounted = True
                check_room(self._wsl, self.distro)

    def _line(self, command: str, *, cwd: Any, token: str) -> "list[str]":
        return launch_argv(self._wsl, self.distro,
                           room_line(self.name, command=str(command), cwd=self.in_room(cwd), token=token))

    def program_argv(self, command: str, *, cwd: Any, token: str) -> "list[str]":
        """A BACKGROUND program's line (its own room: its own network)."""
        self._ready()
        argv = self._line(command, cwd=cwd, token=token)
        return [*_cmd(argv[0]), *argv[1:]]

    def program_env(self) -> dict[str, str]:
        return host_env()

    def run(self, command: str, *, cwd: Any, timeout: "float | None", on_spawn: Any = None,
            cancelled: Any = None) -> SandboxResult:
        """Run one command in its own room. BLOCKING. A time-out or a Stop
        kills its tree on Windows, then every process in the small Linux that
        carries its token."""
        self._ready()
        token = secrets.token_hex(8)
        argv = self._line(command, cwd=cwd, token=token)
        extra: dict[str, Any] = {}
        if on_spawn is not None:
            extra["on_spawn"] = on_spawn
        if cancelled is not None:
            extra["cancelled"] = cancelled
        began = time.monotonic()
        try:
            r = call(argv, timeout if timeout is not None else 600.0, **extra)
        except BaseException:
            self.kill_command(token)
            raise
        if r.timed_out or r.cancelled or (cancelled is not None and cancelled()) or r.returncode != 0:
            # A Stop or a time-out killed its tree on Windows; what it started
            # in the small Linux is killed by its token (a command that only
            # failed has nothing left, and the call finds nothing).
            self.kill_command(token)
        return SandboxResult(
            stdout=procs.text(r.stdout), stderr=procs.text(r.stderr),
            returncode=r.returncode if r.returncode is not None else -1,
            timed_out=bool(r.timed_out), duration_s=time.monotonic() - began,
        )

    def kill_command(self, token: str) -> None:
        """Every process in the small Linux whose line carries ``token`` (the
        command's bubblewrap and all under it). Never raises."""
        if not re.fullmatch(r"[0-9a-f]{8,64}", str(token)) or not self._wsl:
            return
        try:
            call(check_args([self._wsl, "--distribution", self.distro, "--user", ROOM_USER, "--cd", "/", "--exec",
                             PKILL, "-KILL", "-f", str(token)]), KILL_TIMEOUT_S)
        except Exception:  # noqa: BLE001 — the room's removal still ends it
            log.warning("a command in sealed room %s could not be stopped", self.name, exc_info=True)

    def _alive(self) -> bool:
        return self.started

    def listening(self) -> "set[int]":
        return set()

    def door(self) -> "dict[int, int]":
        return {}

    def remove(self) -> None:
        """Unmount its two folders (never a delete through them), then MOVE
        its history copy to the trash."""
        with self._lock:
            if self._mounted and self._wsl:
                if not unmount(self._wsl, self.distro, self.name):
                    log.warning("sealed room %s: its folders could not be unmounted", self.name)
                self._mounted = False
            R._to_trash(self.home, self.git_copy.parent)  # noqa: SLF001
            self.started = False
            self._cloned = False
            with _USE_LOCK:
                _LIVE.discard(self.name)


# --------------------------------------------------------------------------- #
# the three measurements (and room-check --wsl)
# --------------------------------------------------------------------------- #


def _windows_program() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or "C:\\Windows"
    for name in ("whoami.exe", "hostname.exe", "cmd.exe"):
        cand = os.path.join(root, "System32", name)
        if os.path.isfile(cand):
            return cand
    return ""


#: The measurement's pause between two looks for a stopped command.
_pause = time.sleep


def measure(home: Any, *, wsl: "str | None" = None, machine: "str | None" = None) -> dict[str, Any]:
    """THE THREE MEASUREMENTS, on a throwaway folder, in this home's small
    Linux: ``{ok, proofs, numbers, error?}``. Each proof is required
    (:data:`PROOFS`). Removes everything it made. BLOCKING; never raises."""
    import tempfile

    out: dict[str, Any] = {"ok": False, "engine": LABEL, "proofs": {}, "numbers": {}}
    path = wsl or find()
    if not path:
        out["error"] = NO_WSL
        return out
    distro = distro_name(home)
    base = Path(tempfile.mkdtemp(prefix="ij-room-check-"))
    room: "WslRoom | None" = None
    try:
        repo = base / "repo"
        repo.mkdir()
        folder = base / "folder"
        token = secrets.token_hex(8)
        (repo / "inside.txt").write_text(f"inside-{token}\n", encoding="utf-8")
        (base / "outside.txt").write_text(f"outside-{token}\n", encoding="utf-8")
        exe = _windows_program()
        if exe:
            shutil.copy2(exe, repo / "winprog.exe")
        got = R._run_git(["init", "-q", "-b", "main", str(repo)], base, 60.0)  # noqa: SLF001
        R._run_git(["-C", str(repo), "add", "-A"], base, 60.0)  # noqa: SLF001
        R._run_git(["-C", str(repo), "-c", "user.email=room@check", "-c", "user.name=room check", "commit",  # noqa: SLF001
                    "-q", "-m", "room check"], base, 60.0)
        made = R._run_git(["-C", str(repo), "worktree", "add", "-q", "-b", "check", str(folder)], base, 60.0)  # noqa: SLF001
        if not got.ok or not made.ok:
            out["error"] = "git could not make the throwaway folder"
            return out
        room = WslRoom(f"check-{token}", home=base / "home", worktree=str(folder), branch="check")
        # The measurement itself decides: the room is started without the
        # kept record (which is what it writes).
        room._wsl, room.distro = path, distro  # noqa: SLF001
        R.mark_sealed(room.worktree)
        room._clone()  # noqa: SLF001
        mount(path, distro, room.name, room.worktree, str(room.git_copy))
        room._mounted = True  # noqa: SLF001
        room.started = True
        proofs: dict[str, Any] = {}
        numbers: dict[str, Any] = {}
        # Kept as they are found: a check cut short still says which passed.
        out["proofs"], out["numbers"] = proofs, numbers

        def sh(cmd: str, timeout: float = 60.0, **kw: Any) -> SandboxResult:
            assert room is not None
            return room.run(cmd, cwd=folder, timeout=timeout, **kw)

        # (1) one Windows folder alone: inside the room only its own.
        chk = call(launch_argv(path, distro, probe_line()), MOUNT_TIMEOUT_S)
        looked = sh("cat /proc/self/mountinfo; echo ij-room-ok")
        win = windows_mounts(looked.stdout)
        numbers["windows_folders_in_room"] = len(win)
        numbers["windows_folders_not_its_own"] = len([m for m in win if m not in ROOM_OWN])
        proofs["one_folder_alone"] = ("ij-room-ok" in looked.stdout and numbers["windows_folders_not_its_own"] == 0
                                      and not check_room_output(procs.text(chk.stdout), sockets=False))
        seen = sh(f'for d in /*; do case "$d" in /proc|/sys|/dev) ;; *) grep -rl -e inside-{token} '
                  f'-e outside-{token} "$d" 2>/dev/null;; esac; done; true', 120.0)
        proofs["inside_file_visible"] = f"{R.WORKSPACE}/inside.txt" in seen.stdout
        proofs["outside_file_not_visible"] = "outside-" not in seen.stdout and "outside.txt" not in seen.stdout
        # (2) no other Windows file, no Windows program.
        mounted = call(as_user_argv(path, distro, ROOM_USER, "cat /proc/mounts"), MOUNT_TIMEOUT_S)
        drives = drive_mounts(procs.text(mounted.stdout), own=(f"{MOUNT_TOP}/{room.name}",))
        numbers["drives_mounted"] = len(drives)
        proofs["drives_not_mounted"] = mounted.returncode == 0 and not drives
        home_look = sh('ls -A "$HOME" | wc -l; ls -d /mnt/* /home/* 2>/dev/null | wc -l')
        counts = [ln.strip() for ln in home_look.stdout.splitlines() if ln.strip()]
        numbers["home_entries"] = counts
        proofs["home_not_visible"] = counts == ["0", "0"]
        if exe:
            inside = sh("./winprog.exe; echo ij-rc=$?")
            outside = call(as_user_argv(path, distro, ROOM_USER,
                                        f'"{MOUNT_TOP}/$1/work/winprog.exe"; echo ij-rc=$?', room.name),
                           MOUNT_TIMEOUT_S)
            rc_in = re.findall(r"ij-rc=(\d+)", inside.stdout)
            rc_out = re.findall(r"ij-rc=(\d+)", procs.text(outside.stdout))
            numbers["windows_program_exit_in_room"] = rc_in[-1] if rc_in else ""
            numbers["windows_program_exit_in_linux"] = rc_out[-1] if rc_out else ""
            proofs["no_windows_program"] = bool(rc_in and rc_out and rc_in[-1] != "0" and rc_out[-1] != "0")
        else:
            proofs["no_windows_program"] = False
            out["error"] = "no Windows program was found to try"
        # (3) no network.
        from . import room_bwrap as RB

        nets = RB.interfaces(sh("cat /proc/net/dev").stdout)
        numbers["networks"] = nets
        proofs["no_network"] = nets == ["lo"]
        # (3b) the socket filter is on in the room, and it is this version's
        # own (its families are pinned by the tests: no program in the room
        # can open a socket of another family to try it).
        sec = sh(f"grep '^Seccomp:' /proc/self/status; sha256sum {SECCOMP_FILE}")
        want = hashlib.sha256(seccomp_filter(machine)).hexdigest()
        numbers["socket_filter_on"] = seccomp_on(sec.stdout)
        proofs["sockets_limited"] = (sec.returncode == 0 and seccomp_on(sec.stdout)
                                     and bool(re.search(rf"^{want}\s", sec.stdout, re.M))
                                     and seccomp_on(procs.text(chk.stdout).partition("ij-room-ok")[2]))
        # (4) the small Linux stopped between two commands (Windows' Linux
        # layer stops an idle one by itself): the next command still sees
        # its own copy, its folders mounted again and the room checked again.
        try:
            stop_small_linux(path, distro, own=room.name)
            again = sh(f"grep -l inside-{token} {R.WORKSPACE}/inside.txt")
            proofs["survives_restart"] = again.returncode == 0 and f"{R.WORKSPACE}/inside.txt" in again.stdout
        except R.RoomRefused as exc:
            proofs["survives_restart"] = False
            out["error"] = str(exc)
        marker = f"ij-stop-{token}"
        flag = {"stop": False}
        timer = threading.Timer(STOP_AFTER_S, lambda: flag.update(stop=True))
        timer.start()
        try:
            stopped = sh(f"sleep 120 # {marker}", 30.0, cancelled=lambda: flag["stop"])
        finally:
            timer.cancel()
        left = ""
        for _ in range(20):
            r = call(as_user_argv(path, distro, ROOM_USER, 'pgrep -f "$1" || true', marker), KILL_TIMEOUT_S)
            left = procs.text(r.stdout).strip()
            if not left:
                break
            _pause(0.5)
        proofs["stop_kills"] = not stopped.timed_out and stopped.duration_s < 25.0 and not left
        name = room.name
        room.remove()
        room = None
        after = call(as_user_argv(path, distro, ROOM_USER, "cat /proc/mounts"), MOUNT_TIMEOUT_S)
        proofs["nothing_left"] = (f"{MOUNT_TOP}/{name}" not in procs.text(after.stdout)
                                  and not (base / "home" / "rooms" / name).exists())
        out["proofs"] = proofs
        out["numbers"] = numbers
        out["ok"] = set(proofs) == set(PROOFS) and all(v is True for v in proofs.values())
        if not out["ok"] and "error" not in out:
            failed = [p for p in PROOFS if proofs.get(p) is not True]
            out["error"] = PROOF_WORDS.get(failed[0], failed[0]) if failed else "a check failed"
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


def self_check() -> dict[str, Any]:
    """``ironjarvis room-check --wsl``: :func:`measure` on this home's small
    Linux, once it is set up. BLOCKING; never raises."""
    home = app_home()
    path = find()
    if not path:
        return {"ok": False, "engine": LABEL, "proofs": {}, "error": NO_WSL if on_windows() else NOT_WINDOWS}
    on, why = layer_on(path)
    if not on:
        return {"ok": False, "engine": LABEL, "proofs": {}, "error": why}
    if not home or not registered(path, distro_name(home)):
        return {"ok": False, "engine": LABEL, "proofs": {}, "error": NOT_SET_UP}
    return measure(home, wsl=path)


# --------------------------------------------------------------------------- #
# the setup (one per home; every check and state change under its lock)
# --------------------------------------------------------------------------- #

IDLE, RUNNING, DONE, FAILED = "idle", "running", "done", "failed"
#: The steps, as the page says them while the setup runs.
STEPS = {
    "download": "Downloading the small Linux",
    "import": "Putting it in Windows' own Linux layer",
    "configure": "Installing the room's two programs",
    "measure": "Checking that the room is sealed",
}


class SetupRefused(RuntimeError):
    """The setup cannot start; ``str()`` is plain words."""


def failure_words(exc: BaseException) -> str:
    """Why the setup stopped, in plain words (never an exception's name or a
    system's message: those go to the log). PURE but for the log line."""
    import socket  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    log.warning("the sealed room's setup stopped: %s", f"{exc.__class__.__name__}: {exc}"[:500])
    exc_mod = getattr(type(exc), "__module__", "")
    exc_name = type(exc).__name__
    if isinstance(exc, urllib.error.HTTPError) or (
        exc_mod.startswith("httpx") and "StatusError" in exc_name
    ):
        return "Alpine Linux's download site did not send the file"
    if (
        isinstance(exc, (TimeoutError, socket.timeout))
        or isinstance(getattr(exc, "reason", None), TimeoutError)
        or (exc_mod.startswith("httpx") and "Timeout" in exc_name)
    ):
        return "the connection stopped sending"
    if (
        isinstance(exc, (urllib.error.URLError, ConnectionError, socket.gaierror))
        or exc_mod.startswith("httpx")
    ):
        return "the internet could not be reached"
    if isinstance(exc, OSError):
        return "a file could not be saved on this PC"
    return "something went wrong while setting it up"


_MAX_DOWNLOAD_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _is_blocked_download_ip(ip: Any) -> bool:
    import ipaddress  # noqa: PLC0415

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if _is_blocked_download_ip(ip.ipv4_mapped):
            return True
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _assert_safe_download_url(url: str) -> None:
    """Validate an Alpine base-archive download URL (initial and every redirect
    hop): HTTPS-only, no userinfo, no local/private/loopback/metadata hosts or
    resolved IPs (C15-C10)."""
    import ipaddress  # noqa: PLC0415
    import socket  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    from ..core.fs_policy import _is_loopback_or_unspecified_host, _parse_lenient_ipv4  # noqa: PLC0415

    parts = urlsplit(str(url or "").strip())
    if (parts.scheme or "").lower() != "https":
        raise SetupRefused("the small Linux download address must use https")
    if parts.username is not None or parts.password is not None:
        raise SetupRefused("the small Linux download address must not carry a sign-in")
    try:
        host = (parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port or 443
    except ValueError:
        raise SetupRefused("the small Linux download address is invalid") from None
    if not host:
        raise SetupRefused("the small Linux download address has no host")
    if (
        host == "localhost"
        or host.endswith((".localhost", ".local", ".internal", ".ipv6-literal.net"))
        or _is_loopback_or_unspecified_host(host)
    ):
        raise SetupRefused("the small Linux download address must not point to this PC or private network")
    lenient_v4 = _parse_lenient_ipv4(host)
    if lenient_v4 is not None:
        if _is_blocked_download_ip(lenient_v4):
            raise SetupRefused("the small Linux download address must not point to this PC or private network")
        return
    try:
        literal_ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_blocked_download_ip(literal_ip):
            raise SetupRefused("the small Linux download address must not point to this PC or private network")
        return
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError):
        raise SetupRefused("Alpine Linux's download host could not be resolved") from None
    if not infos:
        raise SetupRefused("Alpine Linux's download host could not be resolved")
    for info in infos:
        raw_ip = info[4][0]
        try:
            ip = ipaddress.ip_address(str(raw_ip).split("%", 1)[0])
        except ValueError:
            raise SetupRefused("Alpine Linux's download host resolved to an invalid address") from None
        if _is_blocked_download_ip(ip):
            raise SetupRefused("the small Linux download address must not point to this PC or private network")


class _HttpxStreamReader:
    """Thin context-manager adapter matching ``urlopen(...).read(CHUNK)`` over
    a pooled-TLS ``core.http.client`` stream (C15-C10)."""

    def __init__(self, client: Any, resp_cm: Any, resp: Any) -> None:
        self._client = client
        self._resp_cm = resp_cm
        self._resp = resp
        self._iter = resp.iter_bytes(chunk_size=DOWNLOAD_CHUNK)
        self._buf = bytearray()

    def __enter__(self) -> "_HttpxStreamReader":
        return self

    def __exit__(self, *exc: Any) -> bool:
        try:
            self._resp_cm.__exit__(*exc)
        finally:
            self._client.close()
        return False

    def read(self, n: int = DOWNLOAD_CHUNK) -> bytes:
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
    """Open an HTTPS sealed-room base download via ``core.http.client(trust_env=False)``
    with validated HTTPS-only redirects (C15-C10)."""
    from urllib.parse import urljoin  # noqa: PLC0415

    from ..core import http as _http  # noqa: PLC0415

    current = str(url or "").strip()
    client = _http.client(timeout=timeout, trust_env=False, follow_redirects=False)
    try:
        for hop in range(_MAX_DOWNLOAD_REDIRECTS + 1):
            _assert_safe_download_url(current)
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
                        raise SetupRefused("the download redirect had no destination")
                    if hop >= _MAX_DOWNLOAD_REDIRECTS:
                        raise SetupRefused("the download redirected too many times")
                    current = urljoin(current, loc)
                    continue
                if status >= 400:
                    resp.raise_for_status()
                return _HttpxStreamReader(client, resp_cm, resp)
            except BaseException:
                if not resp_exited:
                    resp_cm.__exit__(None, None, None)
                raise
        raise SetupRefused("the download redirected too many times")
    except BaseException:
        client.close()
        raise


def _hash_ok(path: Path, spec: dict[str, Any]) -> bool:
    try:
        if path.stat().st_size != int(spec["size"]):
            return False
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest() == spec["sha256"]
    except OSError:
        return False


class Setup:
    """The ONE setup of the sealed room for one home (Settings' press, or
    chat's). A second press while one runs is answered with that one."""

    def __init__(self, home: Any, *, opener: "Callable[..., Any] | None" = None,
                 machine: "str | None" = None) -> None:
        self.home = Path(str(home))
        self.machine = machine
        self._open = opener or _default_open
        self._lock = threading.Lock()
        self._state = IDLE
        self._step = ""
        self._words = ""
        self._thread: "threading.Thread | None" = None

    def view(self) -> dict[str, Any]:
        with self._lock:
            return {"state": self._state, "step": STEPS.get(self._step, ""), "words": self._words}

    def running(self) -> bool:
        with self._lock:
            return self._state == RUNNING

    def start(self) -> dict[str, Any]:
        """Start the setup (once at a time). Refuses in words where it cannot
        run at all (not Windows, no ``wsl.exe``, a sealed session using the
        small Linux now). Returns :meth:`view`."""
        with self._lock:
            if self._state == RUNNING:
                return {"state": self._state, "step": STEPS.get(self._step, ""), "words": self._words}
            if not on_windows():
                raise SetupRefused(NOT_WINDOWS)
            path = find()
            if not path:
                raise SetupRefused(NO_WSL)
            with _USE_LOCK:
                if _LIVE:
                    raise SetupRefused("A sealed session is using the sealed room now: set it up again when it ends.")
                _SETTING_UP["on"] = True
            self._state, self._step, self._words = RUNNING, "", ""
            self._thread = threading.Thread(target=self._run, args=(path,), name="sealed-room-setup", daemon=True)
            self._thread.start()
            return {"state": self._state, "step": "", "words": ""}

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    def _set(self, **fields: Any) -> None:
        with self._lock:
            for k, v in fields.items():
                setattr(self, "_" + k, v)

    def _run(self, wsl: str) -> None:
        try:
            on, why = layer_on(wsl)
            if not on:
                raise SetupRefused(why)
            name = distro_name(self.home)
            spec = base_spec(self.machine)
            there = registered(wsl, name)
            if there is None:
                raise SetupRefused(SLOW.format(s=int(PROBE_TIMEOUT_S)))
            if there:
                # Review of 29-d: a room-check from a terminal is another
                # process; the mounts themselves say a session is using it.
                try:
                    busy = rooms_in_use(wsl, name)
                except R.RoomRefused as exc:
                    raise SetupRefused(str(exc)) from None
                if busy:
                    raise SetupRefused(IN_USE.rstrip("."))
                # H-39: one made from another base is never set up over (its
                # record would never be ready); the user removes it first.
                base = read_imported(self.home)
                if base is None:
                    raise SetupRefused(NO_BASE_SETUP)
                if not base_is_pinned(base, self.machine):
                    raise SetupRefused(OLD_BASE_SETUP)
            if not there:
                self._set(step="download")
                tar = self._download(spec)
                self._set(step="import")
                disk_dir(self.home).mkdir(parents=True, exist_ok=True)
                r = call(import_argv(wsl, name, str(disk_dir(self.home)), str(tar)), IMPORT_TIMEOUT_S)
                if r.timed_out or r.returncode != 0:
                    log.warning("the small Linux could not be imported: %s",
                                R._first_line(utf16(r.stdout) or utf16(r.stderr)))  # noqa: SLF001
                    raise SetupRefused("Windows' own Linux layer could not take the small Linux")
                write_imported(self.home, spec)
                try:
                    tar.unlink()
                except OSError:
                    pass
            self._set(step="configure")
            r = call(as_user_argv(wsl, name, "root", CONFIGURE_SCRIPT, b64(WSL_CONF),
                                  base64.b64encode(seccomp_filter(self.machine)).decode("ascii")),
                     CONFIGURE_TIMEOUT_S)
            if r.timed_out or r.returncode != 0 or "ij-configured" not in procs.text(r.stdout):
                log.warning("the small Linux could not be set up: %s",
                            R._first_line(procs.text(r.stderr) or procs.text(r.stdout)))  # noqa: SLF001
                raise SetupRefused("the room's two programs could not be installed in the small Linux "
                                   "(it needs the internet once, for this step)")
            # Stopped, so its next start reads the new wsl.conf (this one name
            # only, and only while no session's folders are mounted in it).
            try:
                stop_small_linux(wsl, name)
            except R.RoomRefused as exc:
                raise SetupRefused(str(exc).rstrip(".")) from None
            self._set(step="measure")
            result = measure(self.home, wsl=wsl, machine=self.machine)
            from .. import __version__

            imported = read_imported(self.home) or {}
            record = {
                "distro": name, "base": imported.get("file", ""), "base_sha256": imported.get("sha256", ""),
                "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "version": __version__,
                "ok": bool(result.get("ok")), "proofs": result.get("proofs") or {},
                "numbers": result.get("numbers") or {},
            }
            if result.get("error"):
                record["error"] = str(result["error"])[:300]
            write_record(self.home, record)
            R.forget_status()
            ok, why = record_ok(record, self.home, self.machine)
            if ok:
                self._set(state=DONE, step="", words="The sealed room is ready: every check passed.")
            else:
                self._set(state=FAILED, step="", words=why)
        except SetupRefused as exc:
            self._set(state=FAILED, step="", words=f"The sealed room was not set up: {exc}.")
        except Exception as exc:  # noqa: BLE001 — the press is answered in words
            self._set(state=FAILED, step="", words=f"The sealed room was not set up ({failure_words(exc)}).")
        finally:
            with _USE_LOCK:
                _SETTING_UP["on"] = False
            R.forget_status()

    def _download(self, spec: dict[str, Any]) -> Path:
        where = state_dir(self.home) / "base"
        where.mkdir(parents=True, exist_ok=True)
        target = where / spec["file"]
        if target.is_file() and _hash_ok(target, spec):
            return target
        part = target.with_name(target.name + ".part")
        size = int(spec["size"])
        try:
            with self._open(spec["url"], timeout=DOWNLOAD_STALL_S) as resp, open(part, "wb") as fh:
                got = 0
                while True:
                    block = resp.read(DOWNLOAD_CHUNK)
                    if not block:
                        break
                    got += len(block)
                    if got > size:
                        break
                    fh.write(block)
            if got != size or not _hash_ok(part, spec):
                raise SetupRefused("the small Linux that was downloaded did not match the one Alpine Linux "
                                   "published, so it was not kept")
            os.replace(part, target)
        except SetupRefused:
            raise
        except Exception as exc:  # noqa: BLE001 — map HTTP/network errors without raw URLs
            if getattr(type(exc), "__module__", "").startswith("httpx"):
                raise SetupRefused(failure_words(exc)) from None
            raise
        finally:
            try:
                part.unlink()
            except OSError:
                pass
        return target


_SETUPS: dict[str, Setup] = {}
_SETUPS_LOCK = threading.Lock()


def setup_for(home: Any) -> Setup:
    key = str(Path(str(home)).resolve())
    with _SETUPS_LOCK:
        got = _SETUPS.get(key)
        if got is None:
            got = _SETUPS[key] = Setup(home)
        return got


def setup_view(home: Any, st: "R.Status | None" = None) -> "dict[str, Any] | None":
    """What Settings shows of the setup on Windows (None elsewhere): whether
    it is offered (Windows' Linux layer is on and the room is not ready),
    whether that layer is off (then Microsoft's page), the card's words, and
    the running setup's step or its last answer. BLOCKING (the room's
    remembered answer); never raises."""
    if not on_windows() or not NAMES:
        return None
    try:
        st = st if st is not None else R.wsl_status()
    except Exception:  # noqa: BLE001
        st = R.Status(False, None, NO_WSL)
    job = setup_for(home).view()
    layer_off = not st.ready and st.reason == NO_WSL
    return {
        "offer": not st.ready and not layer_off and st.reason != NO_HOME,
        "layer_off": layer_off,
        "page": PAGE,
        "card": SETUP_WORDS,
        "source": SOURCE,
        **job,
    }


def reset_for_tests() -> None:
    with _SETUPS_LOCK:
        _SETUPS.clear()
    with _ASK_LOCK:
        _ASKED["once"] = False
    with _USE_LOCK:
        _LIVE.clear()
        _SETTING_UP["on"] = False


__all__ = [
    "BASES", "BEING_SET_UP", "CONFIGURE_SCRIPT", "KIND", "LABEL", "LAUNCH", "MEASUREMENTS", "MODEL_NOTE", "MOUNT_SCRIPT", "NAMES",
    "ALLOWED_FAMILIES", "IN_USE", "SECCOMP_FILE", "rooms_in_use", "rooms_mounted", "seccomp_filter", "seccomp_on",
    "stop_small_linux", "NEVER_WSL_ARGS", "NEVER_WSL_SHORT", "NOTE", "NOT_MEASURED", "NOT_SET_UP", "NO_DOOR", "NO_WSL", "PAGE", "PROOFS", "SEALED",
    "SETUP_WORDS", "SOURCE", "UNMOUNT_SCRIPT", "WSL_CONF", "Setup", "SetupRefused", "WslRoom",
    "as_user_argv", "b64", "base_spec", "check_args", "check_room_output", "distro_name", "drive_mounts", "engine",
    "find", "import_argv", "read_imported", "write_imported", "launch_argv", "measure", "misfit", "mount", "probe", "probe_line", "read_record",
    "NO_BASE_SETUP", "OLD_BASE", "OLD_BASE_SETUP", "base_is_pinned", "record_ok", "room_line", "self_check", "setup_for", "setup_view", "unmount", "windows_mounts",
    "write_record",
]
