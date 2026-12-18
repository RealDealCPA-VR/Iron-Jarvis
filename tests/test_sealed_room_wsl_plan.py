"""29-d (R5.21): the sealed room on Windows WITHOUT a container program.

On a Windows PC with no working Docker or Podman, the sealed room is 29-c's
bubblewrap room inside a small Linux of Iron Jarvis's own, kept in Windows'
own Linux layer (``sandbox/room_wsl``). Nothing here ever asks this PC's
real Linux layer: ``wsl.exe`` is a fake (:class:`FakeWsl`) that answers each
of the module's constant scripts as the real one would, and records every
line it was handed. These pin:

* the PLAN (pure): the import line, the setup step's ``wsl.conf`` (drive
  mounting and Windows-program launching off, a non-root default user), the
  mount of ONE Windows folder alone, an unmount that never deletes, and that
  NO line ever turns a Windows feature on (``NEVER_WSL_ARGS``);
* the room's own line is 29-c's bubblewrap line over the room's two mounts,
  with Windows' driver folder covered;
* the base is pinned and checksummed, and a download that does not match is
  never kept;
* the THREE MEASUREMENTS decide: "ready" only when every proof passed, and
  one failure is "not available" with the reason; a room checks itself again
  before its first command and refuses (never runs on the PC) when it fails;
* Windows' Linux layer off: the app says so, offers Microsoft's page and
  never a setup;
* the setup and the rooms never overlap (one lock);
* night tasks use it with nothing asked of a folder, and the record, the
  model and the doctor say what this room is.

Each test names the break it was seen red against in the rules entry
(``docs/rules/build.md``, the 29-d entry).
"""

from __future__ import annotations

import asyncio
import base64
import configparser
import hashlib
import io
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core import procs
from iron_jarvis.harness import night_room as NR
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox import room_bwrap as RB
from iron_jarvis.sandbox import room_wsl as RW
from tests import _sealed_room_fake as F

WSL = "C:/Windows/System32/wsl.exe"
DOCKER = R.Engine("docker", "C:/Program Files/Docker/docker.exe")
HOME_TAG_NAME = re.compile(r"^IronJarvisRoom-[0-9a-f]{6}$")


def _res(out: str = "", rc: int = 0, err: str = "", timed_out: bool = False, cancelled: bool = False,
         utf16: bool = False) -> procs.Result:
    data = out.encode("utf-16-le") if utf16 else out.encode("utf-8")
    return procs.Result(returncode=rc, stdout=data, stderr=err.encode("utf-8"), timed_out=timed_out,
                        cancelled=cancelled)


def _decode_line(argv: list[str]) -> list[str]:
    """The in-Linux line a LAUNCH call carries."""
    return shlex.split(base64.b64decode(argv[-1]).decode("utf-8"))


OWN_MOUNTINFO = (
    "20 1 0:5 / / ro,relatime - tmpfs tmpfs rw\n"
    "21 20 0:30 / /usr ro,relatime - ext4 /dev/sdc rw\n"
    "22 21 0:31 / /usr/lib/wsl rw,relatime - tmpfs tmpfs rw\n"
    "23 20 0:40 / /workspace rw,relatime - 9p drvfs rw,aname=drvfs;path=C:\\x\n"
    "24 23 0:40 /.git /workspace/.git ro,relatime - 9p drvfs rw,aname=drvfs;path=C:\\x\n"
    "25 20 0:41 / /room/git rw,relatime - 9p drvfs rw,aname=drvfs;path=C:\\g\n"
)
NET_LO = "Inter-|   Receive\n face |bytes\n    lo: 0 0 0\n"
SEC_ON = "Seccomp:\t2\n"


def _room_of(line: list[str]) -> str:
    """The room a command's line runs in (its ``--bind`` of the work mount)."""
    for i, a in enumerate(line):
        if a == "--bind" and line[i + 1].startswith(RW.MOUNT_TOP + "/") and line[i + 1].endswith("/work"):
            return line[i + 1].split("/")[3]
    return ""


class FakeWsl:
    """Windows' own Linux layer, as the room's scripts meet it."""

    def __init__(self, *, layer: bool = True, registered: bool = False) -> None:
        self.layer = layer
        self.names: list[str] = ["Ubuntu"] + ([] if not registered else [RW.distro_name(F_HOME["home"])])
        self.calls: list[list[str]] = []
        self.room_mountinfo = OWN_MOUNTINFO
        self.room_net = NET_LO
        self.distro_mounts = "proc /proc proc rw 0 0\nnone /mnt/wsl tmpfs rw 0 0\n"
        self.winprog_rc = "126"
        self.configure_ok = True
        self.left: list[str] = []
        #: The rooms whose folders are mounted now (Windows' Linux layer
        #: stopping the small Linux empties it).
        self.mounted: set[str] = set()
        self.grep_out = "/workspace/inside.txt\n"
        self.ls_out = "0\n0\n"
        self.seccomp = SEC_ON
        self.filter_sha = ""
        self.pkill_works = True
        self.unmount_works = True
        self.remount_fails = False
        #: After a stop, the mount step says the folders are still there, but
        #: they are not (the room then finds its folder gone).
        self.remount_lies = False
        self.stopped = 0

    def stop(self) -> None:
        """Windows' Linux layer stops the idle small Linux: every mount goes."""
        self.mounted.clear()
        self.stopped += 1

    def proc_mounts(self) -> str:
        own = "".join(f"C:\\134fake {RW.MOUNT_TOP}/{n}/{w} 9p rw 0 0\n" for n in sorted(self.mounted)
                      for w in ("work", "git"))
        return self.distro_mounts + own

    def __call__(self, argv: list[str], timeout: float, **kw) -> procs.Result:
        RW.check_args(argv)  # the real ``call`` refuses first
        self.calls.append(list(argv))
        if argv[1] == "--status":
            return _res("Default Version: 2", rc=0 if self.layer else 1, utf16=True)
        if argv[1] == "--list":
            return _res("\n".join(self.names) + "\n", rc=0, utf16=True)
        if argv[1] == "--import":
            self.names.append(argv[2])
            return _res("The operation completed successfully.", utf16=True)
        if argv[1] == "--terminate":
            self.stop()
            return _res()
        assert argv[1] == "--distribution" and argv[7] == "--exec", argv
        user, prog = argv[4], argv[8]
        if prog == RW.PKILL:
            if self.pkill_works:
                self.left = [p for p in self.left if argv[-1] not in p]
            return _res()
        script = argv[10]
        if script == RW.CONFIGURE_SCRIPT:
            assert user == "root"
            return _res("ij-configured\n" if self.configure_ok else "", rc=0 if self.configure_ok else 1)
        if script == RW.MOUNT_SCRIPT:
            assert user == "root"
            name = argv[12]
            if self.remount_fails and self.stopped:
                return _res(rc=65)
            if self.remount_lies and self.stopped:
                return _res("ij-mounted-0\n")
            fresh = name not in self.mounted
            self.mounted.add(name)
            return _res(f"ij-mounted-{1 if fresh else 0}\n")
        if script == RW.UNMOUNT_SCRIPT:
            assert user == "root"
            if not self.unmount_works:
                return _res("ij-still-mounted\n")
            self.mounted.discard(argv[12])
            return _res("ij-unmounted\n")
        if script == "cat /proc/mounts":
            return _res(self.proc_mounts())
        if "winprog.exe" in script:
            return _res(f"ij-rc={self.winprog_rc}\n")
        if script.startswith("pgrep"):
            return _res("\n".join(p for p in self.left if argv[-1] in p))
        assert script == RW.LAUNCH and user == RW.ROOM_USER, (script, user)
        line = _decode_line(argv)
        if line[-1] == RW.ROOM_CHECK:
            return _res(f"{self.room_net}ij-room-net\n{self.room_mountinfo}ij-room-ok\n{self.seccomp}ij-room-sec\n")
        assert line[line.index("--seccomp") + 1] == "3"  # every command under the socket filter
        room = _room_of(line)
        if room and room not in self.mounted:
            # bubblewrap's own answer when a room's folders are gone
            return _res(rc=1, err=f"bwrap: Can't find source path {RW.MOUNT_TOP}/{room}/work/.git")
        cmd = line[-1]
        if cmd.startswith("cat /proc/self/mountinfo"):
            return _res(self.room_mountinfo + "ij-room-ok\n")
        if cmd.startswith("for d in /*"):
            return _res(self.grep_out)
        if cmd.startswith("grep -l inside-"):
            return _res("/workspace/inside.txt\n")
        if cmd.startswith("ls -A"):
            return _res(self.ls_out)
        if cmd.startswith("grep '^Seccomp:'"):
            sha = self.filter_sha or hashlib.sha256(RW.seccomp_filter()).hexdigest()
            return _res(f"{self.seccomp}{sha}  {RW.SECCOMP_FILE}\n")
        if "winprog.exe" in cmd:
            return _res(f"ij-rc={self.winprog_rc}\n")
        if cmd == "cat /proc/net/dev":
            return _res(self.room_net)
        if cmd.startswith("sleep 120"):
            self.left.append(" ".join(line))
            cancelled = kw.get("cancelled")
            assert cancelled is not None
            for _ in range(200):
                if cancelled():
                    return _res(rc=1, cancelled=True)
                import time

                time.sleep(0.02)
            return _res(rc=1, timed_out=True)
        return _res(f"ran: {cmd}\n")


F_HOME: dict[str, object] = {"home": ""}


@pytest.fixture
def windows(monkeypatch, tmp_path):
    """This test's PC is Windows with Windows' Linux layer (a FakeWsl)."""
    F._isolate(monkeypatch)  # noqa: SLF001
    RW.reset_for_tests()
    home = tmp_path / "ijhome"
    home.mkdir()
    F_HOME["home"] = home
    R.note_app_home(home)
    fake = FakeWsl()
    monkeypatch.setattr(RW, "NAMES", ("wsl.exe",))
    monkeypatch.setattr(RW, "on_windows", lambda: True)
    monkeypatch.setattr(RW, "find", lambda: WSL)
    monkeypatch.setattr(RW, "call", fake)
    monkeypatch.setattr(R, "_probe", lambda: R.Status(False, None, R.NO_ENGINE))
    monkeypatch.setattr(RB, "on_linux", lambda: False)
    monkeypatch.setattr(RW, "STOP_AFTER_S", 0.1)
    monkeypatch.setattr(RW, "_pause", lambda s: None)
    yield SimpleNamespace(fake=fake, home=home)
    R.reset_for_tests()


def _measured(home, ok: bool = True, **over) -> None:
    """A record of this home's small Linux, made from THIS version's pinned
    base (H-39: a record of another base is never ready)."""
    proofs = {p: True for p in RW.PROOFS}
    proofs.update(over)
    spec = RW.base_spec()
    RW.write_imported(home, spec)
    RW.write_record(home, {"distro": RW.distro_name(home), "ok": ok and all(proofs.values()), "proofs": proofs,
                           "base": spec["file"], "base_sha256": spec["sha256"]})


def _ready(w) -> None:
    w.fake.names.append(RW.distro_name(w.home))
    _measured(w.home)
    R.forget_status()


# --------------------------------------------------------------------------- #
# the plan (pure)
# --------------------------------------------------------------------------- #


def test_the_import_and_mount_lines_are_pinned(tmp_path):
    name = RW.distro_name(tmp_path)
    assert HOME_TAG_NAME.match(name) and name != RW.distro_name(tmp_path / "other")
    assert RW.import_argv(WSL, name, "C:\\ij\\sealed-room\\linux", "C:\\ij\\base.tar.gz") == [
        WSL, "--import", name, "C:\\ij\\sealed-room\\linux", "C:\\ij\\base.tar.gz", "--version", "2"]
    with pytest.raises(R.RoomRefused):
        RW.import_argv(WSL, "Ubuntu", "C:\\x", "C:\\y")  # never another Linux's name
    mount = RW.as_user_argv(WSL, name, "root", RW.MOUNT_SCRIPT, "ij-room-x", RW.b64("C:\\a b"), RW.b64("C:\\g"))
    assert mount[:10] == [WSL, "--distribution", name, "--user", "root", "--cd", "/", "--exec", "/bin/sh", "-c"]
    assert mount[10] == RW.MOUNT_SCRIPT and mount[11:] == ["ij", "ij-room-x", RW.b64("C:\\a b"), RW.b64("C:\\g")]
    # what varies never reaches a shell as text: base64 or a plain name only
    with pytest.raises(R.RoomRefused):
        RW.as_user_argv(WSL, name, "root", RW.MOUNT_SCRIPT, "x; rm -rf /")
    with pytest.raises(R.RoomRefused):
        RW.as_user_argv(WSL, name, "admin", RW.MOUNT_SCRIPT)  # only root (setup, mounts) and the room's user
    launch = RW.launch_argv(WSL, name, ["/bin/true", "a b"])
    assert launch[4] == RW.ROOM_USER and launch[10] == RW.LAUNCH and _decode_line(launch) == ["/bin/true", "a b"]


def test_no_line_ever_turns_a_windows_feature_on():
    for never in RW.NEVER_WSL_ARGS:
        with pytest.raises(R.RoomRefused):
            RW.check_args([WSL, never])
    with pytest.raises(R.RoomRefused):
        RW.check_args([WSL, "--set-default-version=2"])
    # and the module's own source holds none of them outside that list
    src = Path(RW.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
    listed = src.split("NEVER_WSL_ARGS: tuple[str, ...] = (", 1)[1].split(")", 1)[0]
    rest = src.replace(listed, "")
    for never in ("--install", "--update", "--set-default", "--set-version", "--enable", "--shutdown",
                  "--unregister", "--uninstall", "dism", "Enable-WindowsOptionalFeature"):
        assert never not in rest, never


#: H-39 (validator V1 on 29-d): lines that change Windows' own Linux layer,
#: each as wsl.exe reads it. Before the fix ``-s X`` and ``--uninstall`` got
#: through ``check_args``.
CHANGES_WINDOWS = [
    [WSL, "-s", "Ubuntu"],
    [WSL, "-S", "Ubuntu"],
    [WSL, "--set-default", "Ubuntu"],
    [WSL, "--uninstall"],
    [WSL, "--UNINSTALL"],
    [WSL, "--install", "--enable-wsl1"],
    [WSL, "--enable-wsl1"],
    [WSL, "--distribution", "IronJarvisRoom-abcdef", "-s", "Ubuntu"],
    [WSL, "--set-default-version", "1"],
    [WSL, "--SET-VERSION", "Ubuntu", "1"],
    # H-40 part B (the H-39 validator): these got through before.
    [WSL, "--setdefault", "Ubuntu"],
    [WSL, "--export", "Ubuntu", "x.tar"],
    [WSL, "--set-sparse", "Ubuntu", "true"],
    [WSL, "--terminate", "Ubuntu"],
    [WSL, "-t", "Ubuntu"],
    [WSL, "--terminate"],
]


@pytest.mark.parametrize("argv", CHANGES_WINDOWS, ids=lambda a: " ".join(a[1:]))
def test_no_switch_that_changes_windows_or_its_default_linux_gets_through(argv):
    with pytest.raises(R.RoomRefused) as got:
        RW.check_args(list(argv))
    assert str(got.value) == "Iron Jarvis never changes Windows' own Linux layer itself."


def test_a_short_switch_inside_the_small_linux_is_the_programs_own():
    """After ``--exec`` every word is the program's inside the small Linux:
    ``sh -s`` reads its script from its input there and changes nothing of
    Windows, so the module's own lines still pass."""
    name = RW.distro_name(Path("x"))
    for argv in ([WSL, "--distribution", name, "--user", RW.ROOM_USER, "--cd", "/", "--exec", "/bin/sh", "-s"],
                 [WSL, "-e", "/bin/sh", "-s"], [WSL, "--", "/bin/sh", "-s"], [WSL, "--terminate", name],
                 [WSL, "--list", "--quiet"], [WSL, "--status"]):
        assert RW.check_args(list(argv)) == argv
    assert RW.as_user_argv(WSL, name, "root", RW.MOUNT_SCRIPT)[1] == "--distribution"


def test_the_small_linux_has_drives_and_windows_programs_off_and_a_non_root_user():
    conf = configparser.ConfigParser()
    conf.read_string(RW.WSL_CONF)
    assert conf.get("automount", "enabled") == "false" and conf.get("automount", "mountFsTab") == "false"
    assert conf.get("interop", "enabled") == "false" and conf.get("interop", "appendWindowsPath") == "false"
    assert conf.get("user", "default") == RW.ROOM_USER != "root" and RW.ROOM_UID != 0
    s = RW.CONFIGURE_SCRIPT
    assert 'base64 -d > /etc/wsl.conf' in s
    assert f"adduser -D -u {RW.ROOM_UID} -s /bin/sh {RW.ROOM_USER}" in s and "passwd -l root" in s
    assert "apk add --no-cache bubblewrap git" in s and f"test -x {RW.BWRAP}" in s
    assert f"mkdir -p {RW.MOUNT_TOP} {RW.WSL_LIB}" in s


def _pairs(argv: list[str], flag: str) -> list[tuple[str, str]]:
    return [(argv[i + 1], argv[i + 2]) for i, a in enumerate(argv) if a == flag]


def test_the_room_line_is_29cs_bubblewrap_with_only_its_own_two_folders():
    line = RW.room_line("ij-room-abc-t1", command="ls -la", cwd="/workspace/src", token="0123456789abcdef")
    at = line.index(RW.BWRAP)
    assert line[:2] == [RW.ENV_CMD, "-i"] and line[at + 1:at + 4] == ["--unshare-all", "--die-with-parent",
                                                                       "--new-session"]
    for flag in RB.NEVER_FLAGS:
        assert flag not in line, flag
    # the only writable folders are the room's own two mounts
    assert _pairs(line, "--bind") == [("/mnt/ij/ij-room-abc-t1/work", "/workspace"),
                                      ("/mnt/ij/ij-room-abc-t1/git", "/room/git")]
    ro = _pairs(line, "--ro-bind")
    assert ("/mnt/ij/ij-room-abc-t1/work/.git", "/workspace/.git") in ro
    assert {d for _s, d in ro} == {"/usr", "/bin", "/sbin", "/lib", "/etc", "/workspace/.git"}
    # Windows' driver folder covered, right after the system folders
    assert line[line.index("--tmpfs"):line.index("--tmpfs") + 4] == ["--tmpfs", RW.WSL_LIB, "--seccomp", "3"]
    assert line.index("--seccomp") < line.index("--")  # a bubblewrap option, never the command's
    assert not any(a.startswith(("/mnt/c", "/home", "/root", "/run")) for a in line)
    assert line[-6:] == ["/bin/sh", "-c", RB.ROOM_WRAPPER, "ij", "0123456789abcdef", "ls -la"]
    assert line[line.index("--chdir") + 1] == "/workspace/src"
    with pytest.raises(R.RoomRefused):
        RW.room_line("../x", command="ls", cwd="/workspace", token="0123456789abcdef")
    probe = RW.probe_line()
    assert probe[probe.index(RW.BWRAP):probe.index(RW.BWRAP) + 2] == [RW.BWRAP, "--unshare-all"]
    assert ["--tmpfs", RW.WSL_LIB, "--seccomp", "3"] == probe[probe.index(RW.WSL_LIB) - 1:
                                                              probe.index(RW.WSL_LIB) + 3]
    assert probe[-1] == RW.ROOM_CHECK


def _sh() -> str:
    for cand in ("C:/Program Files/Git/usr/bin/sh.exe", shutil.which("sh") or "", "/bin/sh"):
        if cand and Path(cand).exists():
            return cand
    pytest.skip("no POSIX sh on this PC")


def _run_sh(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([_sh(), "-c", script, "ij", *args], capture_output=True, text=True, timeout=30)


def test_the_mount_script_mounts_one_folder_alone_and_never_deletes():
    # The real script with ``mount``, ``mkdir`` and ``grep`` replaced by echoes
    # (nothing is mounted): what it would run, with which folder.
    script = (RW.MOUNT_SCRIPT.replace("mount -t drvfs", "printf 'MOUNT drvfs %s %s %s %s\\n'")
              .replace("mkdir -p", "true").replace("grep -q", "false"))
    got = _run_sh(script, "ij-room-abc-t1", RW.b64("C:\\Users\\me\\work tree"), RW.b64("C:\\ij\\rooms\\g"))
    mounts = [ln for ln in got.stdout.splitlines() if ln.startswith("MOUNT")]
    assert mounts == [
        "MOUNT drvfs C:\\Users\\me\\work tree /mnt/ij/ij-room-abc-t1/work -o uid=1000,gid=1000,metadata",
        "MOUNT drvfs C:\\ij\\rooms\\g /mnt/ij/ij-room-abc-t1/git -o uid=1000,gid=1000,metadata",
    ], got.stdout + got.stderr
    assert got.stdout.strip().endswith("ij-mounted-1")
    # both already mounted (after a stop they are not): nothing mounted, and it says so
    again = _run_sh(script.replace("false", "true"), "ij-room-abc-t1", RW.b64("C:\\x"), RW.b64("C:\\y"))
    assert "MOUNT" not in again.stdout and again.stdout.strip() == "ij-mounted-0", again.stdout + again.stderr
    for bad in ("", "..", "a/b", "a b", "x;y"):
        assert _run_sh(script, bad, RW.b64("C:\\x"), RW.b64("C:\\y")).returncode == 64, bad
    # the unmount: umount and rmdir only, never a delete through a mount
    assert "rm " not in RW.UNMOUNT_SCRIPT and "rm -" not in RW.UNMOUNT_SCRIPT
    assert "umount" in RW.UNMOUNT_SCRIPT and "rmdir" in RW.UNMOUNT_SCRIPT


def test_launch_hands_the_line_over_whole(tmp_path):
    line = ["printf", "[%s]\\n", "a  b", "it's \"q\" $HOME", "x\ny"]
    bpf = tmp_path / "seccomp.bpf"
    bpf.write_bytes(RW.seccomp_filter("x86_64"))
    got = _run_sh(RW.LAUNCH.replace(RW.SECCOMP_FILE, bpf.as_posix()), RW.b64(shlex.join(line)))
    assert got.returncode == 0 and got.stdout == "[a  b]\n[it's \"q\" $HOME]\n[x\ny]\n", got.stderr
    # descriptor 3 is the filter file; with no filter file the line never starts
    fd = _run_sh(RW.LAUNCH.replace(RW.SECCOMP_FILE, bpf.as_posix()), RW.b64(shlex.join(["sh", "-c", "wc -c <&3"])))
    assert RW.LAUNCH.endswith(f' 3<{RW.SECCOMP_FILE}"') and fd.stdout.split() == [str(bpf.stat().st_size)], fd
    missing = _run_sh(RW.LAUNCH.replace(RW.SECCOMP_FILE, (tmp_path / "gone.bpf").as_posix()),
                      RW.b64(shlex.join(["printf", "ran"])))
    assert missing.returncode != 0 and "ran" not in missing.stdout


def test_the_rooms_own_check_reads_its_networks_and_windows_folders():
    ok = f"{NET_LO}ij-room-net\n{OWN_MOUNTINFO}ij-room-ok\n{SEC_ON}ij-room-sec\n"
    assert RW.check_room_output(ok) == ""
    # the socket filter off (or the check cut before it): not sealed
    off = ok.replace(SEC_ON, "Seccomp:\t0\n")
    assert RW.check_room_output(off) == RW.PROOF_WORDS["sockets_limited"]
    assert RW.check_room_output(off, sockets=False) == ""
    assert RW.check_room_output(ok.replace("ij-room-sec\n", "")) != ""
    assert RW.rooms_mounted("C:\\134x /mnt/ij/ij-room-a/work 9p rw 0 0\nC:\\134y /mnt/ij/ij-room-a/git 9p rw 0 0\n"
                            "C:\\134z /mnt/ij/ij-room-b/work 9p rw 0 0\nproc /proc proc rw 0 0\n") == {"ij-room-a",
                                                                                        "ij-room-b"}
    assert RW.windows_mounts(OWN_MOUNTINFO) == ["/workspace", "/workspace/.git", "/room/git"]
    eth = ok.replace("    lo: 0 0 0\n", "    lo: 0 0 0\n  eth0: 1 2 3\n")
    assert RW.check_room_output(eth) == RW.PROOF_WORDS["no_network"]
    driver = ok.replace("ij-room-ok", "30 21 0:50 / /usr/lib/wsl/drivers ro - 9p drivers ro\nij-room-ok")
    assert RW.check_room_output(driver) == RW.PROOF_WORDS["one_folder_alone"]
    assert RW.check_room_output("cut short") != ""
    assert RW.drive_mounts("C:\\134 /mnt/c 9p rw 0 0\nnone /proc proc rw 0 0\n") == ["/mnt/c"]
    assert RW.drive_mounts("C:\\134x /mnt/ij/r/work 9p rw 0 0\n", own=("/mnt/ij/r",)) == []
    assert RW.drive_mounts("\\\\server\\share /mnt/s 9p rw 0 0\n") == ["/mnt/s"]


def test_a_folder_not_on_a_drive_with_a_letter_cannot_be_held():
    assert RW.misfit(("its folder", "C:\\Users\\me\\shop")) == ""
    assert RW.misfit(("its folder", "D:/work/shop")) == ""
    assert RW.misfit(("its folder", "\\\\server\\share\\shop")) == RW.NOT_ON_A_DRIVE.format(what="its folder")
    assert RW.misfit(("its folder", "/home/me/shop")) != ""
    assert R.misfit_for("wsl", ("its folder", "\\\\server\\s")) != ""
    assert R.misfit_for("container", ("its folder", "\\\\server\\s")) == ""


def test_the_base_is_pinned_and_checksummed():
    for machine, spec in RW.BASES.items():
        assert re.fullmatch(r"[0-9a-f]{64}", spec["sha256"]) and int(spec["size"]) > 1_000_000
        assert spec["url"].startswith("https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/")
        assert spec["url"].endswith("/" + spec["file"]) and machine in spec["file"]
    assert "dl-cdn.alpinelinux.org" in RW.SOURCE and RW.SOURCE in RW.SETUP_WORDS
    # review of 29-d: the card says what it adds to Windows and that it stays
    assert "Nothing of Windows is changed" not in RW.SETUP_WORDS
    assert "Windows' own list of Linux" in RW.SETUP_WORDS and "IronJarvisRoom" in RW.SETUP_WORDS
    assert RW.DISTRO_PREFIX.startswith("IronJarvisRoom")
    assert "never removes it" in RW.SETUP_WORDS and "after Iron Jarvis is uninstalled" in RW.SETUP_WORDS
    handbook = (Path(__file__).resolve().parents[1] / "docs" / "HANDBOOK.md").read_text(encoding="utf-8")
    assert "wsl --unregister IronJarvisRoom-" in handbook.replace("\r\n", "\n")


# --------------------------------------------------------------------------- #
# is it there, and did it pass
# --------------------------------------------------------------------------- #


def test_ready_only_when_every_measurement_passed(windows, monkeypatch):
    st = R.status()
    assert not st.ready and st.reason == RW.NOT_SET_UP and st.engine.name == "wsl"
    windows.fake.names.append(RW.distro_name(windows.home))
    R.forget_status()
    assert R.status().reason == RW.NOT_SET_UP  # set up, never measured: not a room
    for proof in RW.PROOFS:
        _measured(windows.home, **{proof: False})
        R.forget_status()
        st = R.status()
        assert not st.ready and st.reason == RW.NOT_MEASURED.format(why=RW.PROOF_WORDS[proof]), proof
    RW.write_record(windows.home, {"distro": "IronJarvisRoom-000000", "ok": True,
                                   "proofs": {p: True for p in RW.PROOFS}})
    R.forget_status()
    assert not R.status().ready  # another home's record is never this one's
    _measured(windows.home)
    R.forget_status()
    st = R.status()
    assert st.ready and st.kind == "wsl" and st.engine.label == RW.LABEL
    assert st.public()["note"] == RW.NOTE and st.public()["kind"] == "wsl"
    # Docker or Podman first
    monkeypatch.setattr(R, "_probe", lambda: R.Status(True, DOCKER, ""))
    R.forget_status()
    assert R.status().kind == "container"


def test_a_record_of_an_older_base_is_never_ready(windows, monkeypatch):
    """H-39 (validator V1 on 29-d): ``record_ok`` compares the record's base
    and its checksum with THIS version's pins; a small Linux measured before
    an update that pins another base stops being ready, and says how to put
    it right."""
    _ready(windows)
    assert R.status().ready  # the control: this version's base
    rec = RW.read_record(windows.home)
    for change in ({"base_sha256": "0" * 64}, {"base": "alpine-minirootfs-3.20.3-x86_64.tar.gz"},
                   {"base": "", "base_sha256": ""}):
        RW.write_record(windows.home, {**rec, **change})
        R.forget_status()
        st = R.status()
        assert not st.ready and st.reason == RW.OLD_BASE, change
        assert RW.record_ok({**rec, **change}, windows.home) == (False, RW.OLD_BASE)
    old = {k: v for k, v in rec.items() if k not in ("base", "base_sha256")}
    assert RW.record_ok(old, windows.home) == (False, RW.OLD_BASE)  # a record that names no base
    # a new pin (this version updated): the same record stops being ready
    RW.write_record(windows.home, rec)
    R.forget_status()
    assert R.status().ready
    monkeypatch.setitem(RW.BASES, RW.arch(), {**RW.base_spec(), "file": "alpine-minirootfs-3.21.11-x86_64.tar.gz",
                                              "sha256": "1" * 64})
    R.forget_status()
    assert R.status().reason == RW.OLD_BASE
    assert "Handbook" in RW.OLD_BASE and "set it up again" in RW.OLD_BASE


def test_a_setup_over_a_small_linux_of_an_older_base_says_how_to_remove_it(windows, monkeypatch):
    """The setup never configures or measures a small Linux made from
    another base (its record would never be ready) and never removes it
    (``--unregister`` stays refused): it says how the user removes it."""
    _ready(windows)
    RW.write_imported(windows.home, {"file": "alpine-minirootfs-3.20.3-x86_64.tar.gz", "sha256": "2" * 64})
    monkeypatch.setattr(RW, "measure", lambda home, wsl=None, machine=None: pytest.fail("never measured"))
    job = RW.Setup(windows.home, opener=_opener(b""))
    job.start()
    job.wait(30)
    assert job.view()["state"] == RW.FAILED
    assert job.view()["words"] == f"The sealed room was not set up: {RW.OLD_BASE_SETUP}.", job.view()
    assert not any(len(c) > 10 and c[10] == RW.CONFIGURE_SCRIPT for c in windows.fake.calls)
    assert not any(c[1] in ("--import", "--terminate", "--unregister") for c in windows.fake.calls)


def test_a_setup_over_a_small_linux_with_no_record_of_its_base_says_so(windows, monkeypatch):
    """Review of H-39: a registered small Linux whose ``imported.json`` is
    gone (its sealed-room folder deleted before it was removed) is refused
    the same way, but in words that do not claim an older base."""
    _ready(windows)
    RW.imported_path(windows.home).unlink(missing_ok=True)
    monkeypatch.setattr(RW, "measure", lambda home, wsl=None, machine=None: pytest.fail("never measured"))
    job = RW.Setup(windows.home, opener=_opener(b""))
    job.start()
    job.wait(30)
    assert job.view()["state"] == RW.FAILED
    assert job.view()["words"] == f"The sealed room was not set up: {RW.NO_BASE_SETUP}.", job.view()
    assert "older base" not in RW.NO_BASE_SETUP and "remove it as the Handbook says" in RW.NO_BASE_SETUP
    assert not any(c[1] in ("--import", "--terminate", "--unregister") for c in windows.fake.calls)


def test_the_linux_layer_off_is_said_with_microsofts_page_and_never_set_up(windows):
    windows.fake.layer = False
    st = R.status()
    assert not st.ready and st.reason == RW.NO_WSL and st.engine is None
    view = RW.setup_view(windows.home)
    assert view["layer_off"] is True and view["offer"] is False and view["page"] == RW.PAGE
    assert RW.PAGE.startswith("https://learn.microsoft.com/")
    job = RW.Setup(windows.home)
    job.start()
    job.wait(10)
    assert job.view()["state"] == RW.FAILED and RW.NO_WSL in job.view()["words"]
    assert not any(c[1] in ("--import", "--exec", "--distribution") for c in windows.fake.calls)
    windows.fake.layer = True
    R.forget_status()
    view = RW.setup_view(windows.home)
    assert view["offer"] is True and view["layer_off"] is False and view["card"] == RW.SETUP_WORDS


# --------------------------------------------------------------------------- #
# the setup
# --------------------------------------------------------------------------- #


def _opener(data: bytes):
    def open_(url, timeout):
        assert url.startswith("https://dl-cdn.alpinelinux.org/")
        return io.BytesIO(data)

    return open_


def _base(monkeypatch, data: bytes) -> None:
    spec = {"file": "alpine-minirootfs-test.tar.gz", "url": "https://dl-cdn.alpinelinux.org/alpine/test.tar.gz",
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    monkeypatch.setitem(RW.BASES, "x86_64", spec)
    monkeypatch.setattr(RW, "arch", lambda: "x86_64")


def test_the_setup_downloads_the_pinned_base_imports_configures_and_measures(windows, monkeypatch):
    data = b"base" * 1000
    _base(monkeypatch, data)
    measured = {}

    def measure(home, *, wsl=None, machine=None):
        measured["home"] = home
        return {"ok": True, "proofs": {p: True for p in RW.PROOFS}, "numbers": {"networks": ["lo"]}}

    monkeypatch.setattr(RW, "measure", measure)
    job = RW.Setup(windows.home, opener=_opener(data))
    assert job.start()["state"] == RW.RUNNING
    job.wait(30)
    assert job.view()["state"] == RW.DONE, job.view()
    name = RW.distro_name(windows.home)
    steps = [c[1] if c[1] != "--distribution" else c[10][:20] for c in windows.fake.calls]
    imp = next(c for c in windows.fake.calls if c[1] == "--import")
    assert imp[2] == name and imp[-2:] == ["--version", "2"] and imp[3] == str(RW.disk_dir(windows.home))
    conf = next(c for c in windows.fake.calls if len(c) > 10 and c[10] == RW.CONFIGURE_SCRIPT)
    assert conf[4] == "root" and base64.b64decode(conf[12]).decode() == RW.WSL_CONF
    assert base64.b64decode(conf[13]) == RW.seccomp_filter("x86_64")  # the room's socket filter, written once
    assert f"base64 -d > {RW.SECCOMP_FILE}" in RW.CONFIGURE_SCRIPT
    term = next(c for c in windows.fake.calls if c[1] == "--terminate")
    assert term == [WSL, "--terminate", name]
    assert steps.index("--import") < steps.index(RW.CONFIGURE_SCRIPT[:20]) < steps.index("--terminate")
    assert measured["home"] == windows.home
    rec = RW.read_record(windows.home)
    assert rec["ok"] is True and rec["distro"] == name and rec["base_sha256"] == hashlib.sha256(data).hexdigest()
    assert not list((RW.state_dir(windows.home) / "base").glob("*.tar.gz"))  # the download is not kept after
    R.forget_status()
    assert R.status().kind == "wsl"
    # a second setup imports nothing again (it is there) and measures again
    windows.fake.calls.clear()
    job2 = RW.Setup(windows.home, opener=_opener(b""))
    job2.start()
    job2.wait(30)
    assert job2.view()["state"] == RW.DONE and not any(c[1] == "--import" for c in windows.fake.calls)


def test_a_setup_never_stops_the_small_linux_under_a_session(windows, monkeypatch):
    """Review of 29-d: ``room-check --wsl --set-up`` from a terminal is
    another process; the setup reads the small Linux's own mounts, and a
    session's folders mounted there refuse it before anything is stopped."""
    _ready(windows)
    monkeypatch.setattr(RW, "measure", lambda home, wsl=None, machine=None: pytest.fail("never measured"))
    windows.fake.mounted.add("ij-room-other-t9")  # the app's session, seen from the terminal's process
    job = RW.Setup(windows.home, opener=_opener(b""))
    job.start()
    job.wait(30)
    assert job.view()["state"] == RW.FAILED and "A sealed session is using the sealed room now" in job.view()["words"]
    assert not any(c[1] == "--terminate" for c in windows.fake.calls)
    assert not any(len(c) > 10 and c[10] == RW.CONFIGURE_SCRIPT for c in windows.fake.calls)
    assert windows.fake.mounted == {"ij-room-other-t9"}
    # and the measurement's own stop, the same way
    with pytest.raises(R.RoomRefused):
        RW.stop_small_linux(WSL, RW.distro_name(windows.home), own="ij-room-mine")
    assert not any(c[1] == "--terminate" for c in windows.fake.calls)


def test_a_download_that_does_not_match_is_never_kept(windows, monkeypatch):
    _base(monkeypatch, b"good" * 100)
    monkeypatch.setattr(RW, "measure", lambda home, wsl=None, machine=None: pytest.fail("never measured"))
    job = RW.Setup(windows.home, opener=_opener(b"evil" * 100))
    job.start()
    job.wait(30)
    view = job.view()
    assert view["state"] == RW.FAILED and "did not match" in view["words"]
    assert not any(c[1] == "--import" for c in windows.fake.calls)
    assert not list((RW.state_dir(windows.home) / "base").iterdir())
    assert not R.status().ready


def test_a_failed_measurement_ships_the_room_as_not_available_with_the_reason(windows, monkeypatch):
    data = b"base" * 10
    _base(monkeypatch, data)
    monkeypatch.setattr(RW, "measure", lambda home, wsl=None, machine=None: {
        "ok": False, "proofs": {**{p: True for p in RW.PROOFS}, "no_windows_program": False},
        "error": RW.PROOF_WORDS["no_windows_program"]})
    job = RW.Setup(windows.home, opener=_opener(data))
    job.start()
    job.wait(30)
    assert job.view()["state"] == RW.FAILED
    assert RW.PROOF_WORDS["no_windows_program"] in job.view()["words"]
    st = R.status()
    assert not st.ready and st.reason == RW.NOT_MEASURED.format(why=RW.PROOF_WORDS["no_windows_program"])


def test_the_setup_and_the_rooms_never_overlap(windows, tmp_path, drive_paths):
    _ready(windows)
    RW._LIVE.add("ij-room-busy")  # noqa: SLF001 — a sealed session's room is started
    with pytest.raises(RW.SetupRefused):
        RW.Setup(windows.home).start()
    RW._LIVE.clear()  # noqa: SLF001
    RW._SETTING_UP["on"] = True  # noqa: SLF001 — a setup runs
    room = RW.WslRoom("t1", home=windows.home, worktree=str(_copy(tmp_path)), branch="main")
    with pytest.raises(R.RoomRefused) as got:
        room.start()
    assert RW.BEING_SET_UP in str(got.value)
    assert not any(len(c) > 10 and c[10] == RW.MOUNT_SCRIPT for c in windows.fake.calls)
    RW._SETTING_UP["on"] = False  # noqa: SLF001


# --------------------------------------------------------------------------- #
# a session's room
# --------------------------------------------------------------------------- #


def _copy(tmp_path: Path) -> Path:
    """A real repository and a linked copy of it (a session's own copy)."""
    from iron_jarvis.sandbox.room import _run_git

    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _run_git(["init", "-q", "-b", "main", str(repo)], tmp_path, 60.0)
    _run_git(["-C", str(repo), "add", "-A"], tmp_path, 60.0)
    _run_git(["-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a"], tmp_path)
    copy = tmp_path / "copy"
    _run_git(["-C", str(repo), "worktree", "add", "-q", "-b", "s1", str(copy)], tmp_path, 60.0)
    return copy


@pytest.fixture
def drive_paths(monkeypatch):
    """The test's temporary folders count as on a drive with a letter (on a
    Linux runner they are /tmp/...)."""
    real = RW.wsl_path_of
    monkeypatch.setattr(RW, "wsl_path_of", lambda p: real(p) or ("C:\\fake" + str(p).replace("/", "\\")))


def test_a_sessions_room_mounts_alone_checks_itself_and_a_stop_kills_by_token(windows, tmp_path, drive_paths):
    _ready(windows)
    copy = _copy(tmp_path)
    room = RW.WslRoom("t1", home=windows.home, worktree=str(copy), branch="s1")
    got = room.run("echo hi", cwd=copy, timeout=30)
    assert got.returncode == 0 and got.stdout == "ran: echo hi\n"
    kinds = [c[10] if len(c) > 10 else c[1] for c in windows.fake.calls if c[1] == "--distribution"]
    # mount, its own check, mounted still (before every command), the command
    assert kinds[:4] == [RW.MOUNT_SCRIPT, RW.LAUNCH, RW.MOUNT_SCRIPT, RW.LAUNCH]
    assert _decode_line(windows.fake.calls[-1])[-1] == "echo hi"
    assert room.name in RW._LIVE  # noqa: SLF001
    # the check from inside failing: refused, its mounts removed, nothing ran
    room.remove()
    assert room.name not in RW._LIVE  # noqa: SLF001
    assert windows.fake.calls[-1][10] == RW.UNMOUNT_SCRIPT
    windows.fake.calls.clear()
    windows.fake.room_net = NET_LO + "  eth0: 1 2 3\n"
    room2 = RW.WslRoom("t2", home=windows.home, worktree=str(copy), branch="s1")
    with pytest.raises(R.RoomRefused) as refused:
        room2.run("echo never", cwd=copy, timeout=30)
    assert RW.PROOF_WORDS["no_network"] in str(refused.value)
    assert [c[10] for c in windows.fake.calls if c[1] == "--distribution"][-1] == RW.UNMOUNT_SCRIPT
    assert not any("echo never" in " ".join(_decode_line(c)) for c in windows.fake.calls
                   if len(c) > 10 and c[10] == RW.LAUNCH)
    windows.fake.room_net = NET_LO
    # a Stop: every process carrying the command's token is killed in the small Linux
    windows.fake.calls.clear()
    room3 = RW.WslRoom("t3", home=windows.home, worktree=str(copy), branch="s1")
    flag = {"n": 0}

    def cancelled():
        flag["n"] += 1
        return flag["n"] > 3

    got = room3.run("sleep 120 # x", cwd=copy, timeout=30, cancelled=cancelled)
    kill = [c for c in windows.fake.calls if len(c) > 8 and c[8] == RW.PKILL]
    token = _decode_line(next(c for c in windows.fake.calls if len(c) > 10 and c[10] == RW.LAUNCH
                              and "sleep 120" in _decode_line(c)[-1]))[-2]
    assert kill and kill[-1][-3:] == ["-KILL", "-f", token] and kill[-1][4] == RW.ROOM_USER
    assert windows.fake.left == []
    room3.remove()


def test_a_room_survives_the_small_linux_stopping_between_commands(windows, tmp_path, drive_paths):
    """Review of 29-d: Windows' own Linux layer stops a small Linux nothing is
    attached to after a few seconds, and a room's mounts go with it. The next
    command mounts them again, checks the room again, then runs."""
    _ready(windows)
    copy = _copy(tmp_path)
    room = RW.WslRoom("t1", home=windows.home, worktree=str(copy), branch="s1")
    assert room.run("echo one", cwd=copy, timeout=30).stdout == "ran: echo one\n"
    windows.fake.stop()  # the model thought for a minute: the small Linux stopped
    windows.fake.calls.clear()
    got = room.run("echo two", cwd=copy, timeout=30)
    assert got.returncode == 0 and got.stdout == "ran: echo two\n", got
    kinds = [c[10] for c in windows.fake.calls if c[1] == "--distribution"]
    checks = [c for c in windows.fake.calls if len(c) > 10 and c[10] == RW.LAUNCH
              and _decode_line(c)[-1] == RW.ROOM_CHECK]
    assert kinds == [RW.MOUNT_SCRIPT, RW.LAUNCH, RW.LAUNCH] and len(checks) == 1  # mounted, checked again, ran
    # still mounted: one look, no second check
    windows.fake.calls.clear()
    room.run("echo three", cwd=copy, timeout=30)
    assert [c[10] for c in windows.fake.calls if c[1] == "--distribution"] == [RW.MOUNT_SCRIPT, RW.LAUNCH]
    # mounted again, but the room's check fails now: refused, the command never runs
    windows.fake.stop()
    windows.fake.room_net = NET_LO + "  eth0: 1 2 3\n"
    with pytest.raises(R.RoomRefused) as refused:
        room.run("echo never", cwd=copy, timeout=30)
    assert RW.PROOF_WORDS["no_network"] in str(refused.value)
    assert not any("echo never" in " ".join(_decode_line(c)) for c in windows.fake.calls
                   if len(c) > 10 and c[10] == RW.LAUNCH)
    windows.fake.room_net = NET_LO
    # a background program's line mounts again too
    windows.fake.stop()
    room.program_argv("sleep 5", cwd=copy, token="0123456789abcdef")
    assert room.name in windows.fake.mounted
    room.remove()
    assert room.name not in windows.fake.mounted


def _bpf_run(prog: bytes, *, nr: int, arch: int, arg0: int = 0) -> int:
    """A small reader of classic BPF (the four instructions the room's filter
    uses), over one ``seccomp_data``."""
    import struct

    data = struct.pack("<iIQ6Q", nr, arch, 0, arg0, 0, 0, 0, 0, 0)
    ins = [struct.unpack("<HBBI", prog[i:i + 8]) for i in range(0, len(prog), 8)]
    pc, acc = 0, 0
    for _ in range(len(ins) + 1):
        code, jt, jf, k = ins[pc]
        if code == RW.BPF_LD_W_ABS:
            acc = struct.unpack("<I", data[k:k + 4])[0]
            pc += 1
        elif code == RW.BPF_JEQ_K:
            pc += 1 + (jt if acc == k else jf)
        elif code == RW.BPF_JGE_K:
            pc += 1 + (jt if acc >= k else jf)
        elif code == RW.BPF_RET_K:
            return k
        else:
            raise AssertionError(f"an instruction the reader does not know: {code:#x}")
    raise AssertionError("the filter never returned")


def test_the_socket_filter_lets_only_local_and_internet_sockets_open():
    """Review of 29-d: a room's process cannot open a socket to Windows
    outside its network (AF_VSOCK, 40), nor any family but Unix, Internet and
    netlink; io_uring (which opens sockets without ``socket``) and another
    processor's calls are refused."""
    deny = RW.RET_ERRNO | 97
    for machine, audit, sock, pair in (("x86_64", 0xC000003E, 41, 53), ("aarch64", 0xC00000B7, 198, 199)):
        prog = RW.seccomp_filter(machine)
        assert len(prog) % 8 == 0
        for fam in (1, 2, 10, 16):
            assert _bpf_run(prog, nr=sock, arch=audit, arg0=fam) == RW.RET_ALLOW, (machine, fam)
        for fam in (40, 17, 31, 3, 0, 44):  # vsock, packet, bluetooth, ax25, unspec, xdp
            assert _bpf_run(prog, nr=sock, arch=audit, arg0=fam) == deny, (machine, fam)
            assert _bpf_run(prog, nr=pair, arch=audit, arg0=fam) == deny, (machine, fam)
        assert _bpf_run(prog, nr=sock, arch=audit, arg0=(1 << 32) | 40) == deny  # the family is an int
        for nr in (425, 426, 427):
            assert _bpf_run(prog, nr=nr, arch=audit) == RW.RET_ERRNO | 1, (machine, nr)
        assert _bpf_run(prog, nr=0, arch=audit) == RW.RET_ALLOW  # every other call
        assert _bpf_run(prog, nr=sock, arch=0x40000003, arg0=2) == RW.RET_KILL_PROCESS  # a 32-bit program
    x86 = RW.seccomp_filter("x86_64")
    assert _bpf_run(x86, nr=0x40000000 | 41, arch=0xC000003E, arg0=40) == RW.RET_ERRNO | 1  # x32
    assert RW.seccomp_filter("x86_64") != RW.seccomp_filter("aarch64")


def test_a_wsl_spec_makes_a_room_in_the_small_linux(windows, tmp_path, monkeypatch):
    from iron_jarvis.harness import branches as B
    from iron_jarvis.harness import sessions as S

    monkeypatch.setattr(S, "get_row", lambda engine, thread: object())
    monkeypatch.setattr(S, "_setup", lambda row: {})
    monkeypatch.setattr(B, "facts_of", lambda setup: {"worktree": str(tmp_path / "wt"), "branch": "b"})
    room = R.room_for("t-wsl", {"kind": "wsl"}, home=windows.home, engine=object())
    assert type(room) is RW.WslRoom and room.has_door is False and room.kind == "wsl"
    assert R.clean_spec({"kind": "wsl", "image": "x", "ports": [80]}) == {"kind": "wsl", "image": "", "deps": [],
                                                                          "at": ""}


def test_the_three_measurements_need_every_proof(windows, monkeypatch, drive_paths):
    _ready(windows)
    exe = Path(windows.home) / "fake.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(RW, "_windows_program", lambda: str(exe))
    out = RW.measure(windows.home, wsl=WSL)
    assert out["ok"] is True, out
    assert set(out["proofs"]) == set(RW.PROOFS) and all(out["proofs"].values())
    assert out["numbers"]["windows_folders_not_its_own"] == 0 and out["numbers"]["networks"] == ["lo"]
    assert out["numbers"]["drives_mounted"] == 0
    assert out["numbers"]["windows_program_exit_in_room"] == "126"
    assert out["numbers"]["socket_filter_on"] is True and windows.fake.stopped == 1  # stopped once, between
    # each proof, broken alone: not ok, and it says which (review of 29-d: EVERY proof)
    broken = set()
    for attr, value, proof in (
        ("room_mountinfo", OWN_MOUNTINFO + "30 20 0:50 / /mnt/c rw - 9p drvfs rw\n", "one_folder_alone"),
        ("grep_out", "", "inside_file_visible"),
        ("grep_out", "/workspace/inside.txt\n/mnt/x/outside.txt\n", "outside_file_not_visible"),
        ("ls_out", "3\n0\n", "home_not_visible"),
        ("ls_out", "0\n1\n", "home_not_visible"),
        ("distro_mounts", "C:\\134 /mnt/c 9p rw 0 0\n", "drives_not_mounted"),
        ("winprog_rc", "0", "no_windows_program"),
        ("room_net", NET_LO + "  eth0: 1 2 3\n", "no_network"),
        ("seccomp", "Seccomp:\t0\n", "sockets_limited"),
        ("filter_sha", "0" * 64, "sockets_limited"),
        ("remount_fails", True, "survives_restart"),
        ("remount_lies", True, "survives_restart"),
        ("pkill_works", False, "stop_kills"),
        ("unmount_works", False, "nothing_left"),
    ):
        before = getattr(windows.fake, attr)
        setattr(windows.fake, attr, value)
        try:
            got = RW.measure(windows.home, wsl=WSL)
        finally:
            setattr(windows.fake, attr, before)
            windows.fake.mounted.clear()
            windows.fake.left.clear()
            windows.fake.stopped = 0
        assert got["ok"] is False and got["proofs"][proof] is False, (proof, got)
        assert got["error"], proof
        broken.add(proof)
    assert broken == set(RW.PROOFS)
    # a session's folders mounted in it: the stop is refused, so not ready
    windows.fake.mounted.add("ij-room-other-t9")
    got = RW.measure(windows.home, wsl=WSL)
    assert got["ok"] is False and got["proofs"]["survives_restart"] is False and got["error"] == RW.IN_USE
    assert windows.fake.mounted == {"ij-room-other-t9"} and windows.fake.stopped == 0
    windows.fake.mounted.clear()
    # nothing of the checks is left: every room mounted was unmounted
    mounted = {c[12] for c in windows.fake.calls if len(c) > 12 and c[10] == RW.MOUNT_SCRIPT}
    unmounted = {c[12] for c in windows.fake.calls if len(c) > 12 and c[10] == RW.UNMOUNT_SCRIPT}
    assert len(mounted) == 16 and mounted == unmounted


# --------------------------------------------------------------------------- #
# night tasks, the record, the model, the doctor
# --------------------------------------------------------------------------- #


def test_night_tasks_use_it_with_nothing_asked_and_a_no_still_holds(windows, platform, tmp_path):
    from iron_jarvis.daemon.routes.night_room import list_part
    from iron_jarvis.harness import folder_defaults as FD
    from iron_jarvis.harness import night as N

    R.note_app_home(windows.home)  # the platform noted its own; this test's small Linux is the fixture's
    _ready(windows)
    folder = "C:\\work\\shop"
    task = {"folder": folder, "try_on": []}
    assert NR.decide(platform.config, platform.engine, task) == ({"kind": "wsl"}, "")
    FD.save_room(platform.engine, folder, {"answer": "no", "at": "2026-12-16T00:00:00"})
    assert NR.decide(platform.config, platform.engine, task) == (None, NR.DECLINED)
    share = {"folder": "\\\\server\\share\\shop", "try_on": []}
    spec, why = NR.decide(platform.config, platform.engine, share)
    assert spec is None and why == RW.NOT_ON_A_DRIVE.format(what="its folder")
    d = SimpleNamespace(platform=platform)
    part = list_part(d, [{"state": N.QUEUED, "folder": "C:\\work\\other"}])
    assert part["kind"] == "wsl" and part["asks"] == []
    # its setup step downloads nothing per folder, and refuses when the room is not one now
    got = NR.prepare({"kind": "wsl", "image": "node:20"}, folder=folder, git={}, home=windows.home)
    assert got["kind"] == "wsl" and got["image"] == "" and got["deps"] == []
    _measured(windows.home, no_network=False)
    R.forget_status()
    with pytest.raises(R.RoomRefused):
        NR.prepare({"kind": "wsl"}, folder=folder, git={}, home=windows.home)


def test_the_record_and_the_model_say_what_this_room_is(platform):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation
    from iron_jarvis.daemon.routes.night import sealed_model_note
    from iron_jarvis.harness import sealed_session as SS

    with session_scope(platform.engine) as db:
        db.add(ToolInvocation(session_id="build:t-w", agent_run_id="r", tool="shell", ok=True, confinement="room"))
        db.commit()
    assert NR.record_words(platform.engine, "t-w", [], {R.SETUP_KEY: {"kind": "wsl"}}) == (True, RW.SEALED)
    assert NR.sealed_words("wsl") == RW.SEALED and NR.sealed_words("bwrap") == NR.SEALED_BWRAP
    assert sealed_model_note("wsl") == RW.MODEL_NOTE
    assert SS.model_note("t1", {R.SETUP_KEY: {"kind": "wsl"}}) == RW.MODEL_NOTE
    for note in (RW.MODEL_NOTE, RW.SEALED, RW.NOTE):
        assert "no network" in note.lower() or "had no network" in note
    assert "no Python, Node" in RW.MODEL_NOTE and "/workspace" in RW.MODEL_NOTE


def test_a_page_picture_never_starts_in_this_room():
    from iron_jarvis.harness import evidence_tools as E

    got = asyncio.run(E._sealed_shot(None, "t", {"kind": "wsl"}, {"address": "http://localhost:5173"}, "",
                                     False))
    assert got == E.WSL_NO_DOOR_WORDS


def test_the_doctor_says_what_this_room_is_and_how_to_get_one(windows, monkeypatch):
    import importlib

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
    row = doctor.check_sealed_room()
    assert row["ok"] is False and row["fix"] == doctor.WSL_FIX and RW.NOT_SET_UP in row["detail"]
    windows.fake.layer = False
    R.forget_status()
    row = doctor.check_sealed_room()
    assert row["fix"] == doctor.WSL_FIX_OFF and RW.PAGE in row["fix"]
    windows.fake.layer = True
    _ready(windows)
    row = doctor.check_sealed_room()
    assert row["ok"] is True and f"ready ({RW.LABEL})" in row["detail"] and RW.NOTE in row["detail"]


#: Engine words never on screen for this room (VOCABULARY.md, 29-d row).
_NEVER_ON_SCREEN = ("wsl", "distro", "distribution", "virtual machine", "container", "sandbox", "kernel",
                    "bwrap", "drvfs", "vhd")


def test_its_words_never_name_the_engine():
    for text in (RW.NOT_WINDOWS, RW.NO_WSL, RW.SLOW, RW.NOT_SET_UP, RW.NOT_MEASURED, RW.NO_HOME, RW.CHANGED,
                 RW.NOTE, RW.SEALED, RW.MODEL_NOTE, RW.NO_DOOR, RW.SETUP_WORDS, RW.NOT_ON_A_DRIVE, RW.LABEL,
                 RW.BEING_SET_UP, *RW.PROOF_WORDS.values(), *RW.STEPS.values()):
        low = text.lower()
        for word in _NEVER_ON_SCREEN:
            assert word not in low, (word, text)


# --------------------------------------------------------------------------- #
# the doors: Settings' press and chat
# --------------------------------------------------------------------------- #


def test_settings_press_needs_the_cards_yes(windows, platform, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.routes import night_room as routes

    started = []
    monkeypatch.setattr(RW.Setup, "start", lambda self: started.append(self.home) or self.view())
    app = FastAPI()
    routes.register(app, SimpleNamespace(platform=platform))
    client = TestClient(app)
    got = client.post("/build/night/room/setup", json={})
    assert got.status_code == 400 and got.json()["detail"] == RW.SETUP_WORDS and started == []
    got = client.post("/build/night/room/setup", json={"confirm": True})
    assert got.status_code == 200 and started == [Path(str(platform.config.home))]
    assert got.json()["setup"]["card"] == RW.SETUP_WORDS
    view = client.get("/build/night/room").json()
    assert view["setup"]["offer"] is True and view["setup"]["page"] == RW.PAGE


async def test_from_chat_set_up_names_the_download_on_its_card_and_starts_the_setup(windows, platform,
                                                                                      monkeypatch):
    from iron_jarvis.settings import records_build as RBT

    tool = {t.name: t for t in RBT.build_record_tools(platform)}["night_room_set"]
    args = {"answer": "set_up"}
    check = await tool.spend_check(args, None)
    assert check.ask is True and check.words == RW.SETUP_WORDS and check.attended_only is True
    assert check.dont_ask_skips is False  # D-29.3: asked once per download, in every posture
    assert tool.missing_details(args) == {}
    started = []
    monkeypatch.setattr(RW.Setup, "start", lambda self: started.append(self.home) or self.view())
    res = await tool.execute(args, None)
    assert res.ok and "setting up the sealed room" in res.output and started
    assert "set_up" in tool.input_schema["properties"]["answer"]["enum"]
    assert "Iron Jarvis never turns a Windows feature on itself" in tool.description
    windows.fake.layer = False
    monkeypatch.setattr(RW.Setup, "start", lambda self: (_ for _ in ()).throw(RW.SetupRefused(RW.NO_WSL)))
    R.forget_status()
    res = await tool.execute(args, None)
    assert not res.ok and RW.NO_WSL in res.error and RW.PAGE in res.error
    # a folder's answer where this room is the PC's: nothing is asked of it
    assert RBT.room_answer_words(None, bwrap="wsl") == f"sealed: {RBT.ROOM_WSL_WORDS}"


SET_UP_ASK = "set up the sealed room on this PC"


@pytest.mark.timeout(300)
async def test_under_auto_and_dont_ask_the_setup_still_asks_through_the_chat_lanes(windows, tmp_path,
                                                                                    monkeypatch):
    """H-39 (validator V1 on 29-d): the setup's card is proven through the
    layer that would have dropped it, not by calling the tool. The REAL
    stream lane under Auto and under Don't ask (``tools/base.spend_checks_for``
    drops a card marked ``auto_skips`` under Auto and ``dont_ask_skips``
    under Don't ask) shows the card naming the download; a Deny sets nothing
    up. The POST lane, which cannot show a card, refuses it under Auto. The
    model is the only double; the setup's start is recorded, never run."""
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.chat_turn import run_chat_turn
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
    from iron_jarvis.providers.router import RouteResult
    from tests.test_chat_turn_stop_v1241 import _asgi_post, _drive_stream

    started: list = []
    monkeypatch.setattr(RW.Setup, "start", lambda self: started.append(self.home) or self.view())
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    call = {"answer": "set_up"}

    def model() -> dict:
        seen: dict = {"tools": []}

        async def stream(**kw):
            names = [getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else "")
                     for t in kw.get("tools") or []]
            seen["tools"].append(names)
            if len(seen["tools"]) == 1 and "night_room_set" in names:
                resp = LLMResponse(text="", tool_calls=[ToolCall(id="s0", name="night_room_set", arguments=call)])
            else:
                resp = LLMResponse(text="Done.")
            yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

        monkeypatch.setattr(platform.router, "stream", stream)
        return seen

    for mode in ("auto", "yolo"):
        seen = model()
        cards: list[dict] = []

        async def on_frame(ev, data):
            if ev == "approval":
                cards.append(data)
                status, said = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"})
                assert status == 200, (mode, status, said)

        body = {"messages": [{"role": "user", "content": SET_UP_ASK}], "auto_tools": True, "approval_mode": mode,
                "turn_id": f"h39-setup-{mode}"}
        await _drive_stream(app, body, on_frame)
        assert seen["tools"] and "night_room_set" in seen["tools"][0], mode
        assert len(cards) == 1, (mode, cards)
        assert cards[0]["tool"] == "night_room_set" and cards[0]["cost_note"] == RW.SETUP_WORDS, (mode, cards[0])
        assert started == [], mode  # a Deny set nothing up

    # The POST lane cannot show a card: under Auto it is refused in words.
    real_router = platform.router

    class _PostModel:
        default_provider = "mock"

        def __init__(self) -> None:
            self.rounds: list[dict] = []

        async def complete(self, **kw):
            names = [getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else "")
                     for t in kw.get("tools") or []]
            self.rounds.append({"tools": names, "messages": list(kw.get("messages") or [])})
            if len(self.rounds) == 1 and "night_room_set" in names:
                return RouteResult(LLMResponse(text="", tool_calls=[ToolCall(id="p0", name="night_room_set",
                                                                             arguments=call)], usage={}),
                                   "mock", "mock")
            return RouteResult(LLMResponse(text="Done.", usage={}), "mock", "mock")

    post = _PostModel()
    platform.router = post
    try:
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": SET_UP_ASK}],
                                                   tools=["night_room_set"], approval_mode="auto",
                                                   thread_id="chat_h39_post"))
    finally:
        platform.router = real_router
    assert post.rounds and "night_room_set" in post.rounds[0]["tools"]
    told = [m for m in post.rounds[1]["messages"] if getattr(m, "role", "") == "tool"]
    assert len(told) == 1 and str(told[0].content).startswith("NOT RUN: "), told
    assert started == []


def test_a_download_that_stops_is_said_in_plain_words(windows, monkeypatch):
    import urllib.error

    _base(monkeypatch, b"base")

    def offline(url, timeout):
        raise urllib.error.URLError("getaddrinfo failed")

    job = RW.Setup(windows.home, opener=offline)
    job.start()
    job.wait(30)
    view = job.view()
    assert view["state"] == RW.FAILED
    assert view["words"] == "The sealed room was not set up (the internet could not be reached)."
    assert "getaddrinfo" not in view["words"] and not R.status().ready


def test_a_paired_phone_never_starts_the_setup():
    from iron_jarvis.phone import allowed as A

    got = A.refusal_for("POST", "/build/night/room/setup")
    assert got is not None and got.words == A.SEALED_ROOM_SETUP_ON_PC
    assert "on your PC" in got.words and got.href == "/settings?focus=night_sealed"
    assert A.refusal_for("GET", "/build/night/room") is None  # reading it stays open
