"""A FAKE container engine for the sealed room's tests (29-a).

``install(tmp_path, monkeypatch)`` puts a program named ``docker`` first on
PATH (``docker.py`` on Windows, run by this Python — ``sandbox/room._cmd_of``;
a shebang script elsewhere). It answers the few engine commands the room
uses, keeps a log of every call (``FakeEngine.calls()``), and runs an
``exec``'s command ON THIS PC in the folder the room's ``/workspace`` was
bound to — so a test can see that the command really went through the
engine, and a refusal can be proven by a marker file that is NOT written.

Nothing here reaches a real Docker or Podman.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

FAKE = r'''
import json, os, signal, subprocess, sys, threading, time
from pathlib import Path

STATE = Path(__STATE__)
LOG = STATE / "log.jsonl"


def log(entry):
    """One line per call, under a lock file: the door's relays are separate
    processes that write at the same moment, and an append on Windows seeks
    to the end and then writes, so two lines could land on one place and
    one be lost (a door test then counted one relay for two pages)."""
    line = (json.dumps(entry) + "\n").encode("utf-8")
    with open(STATE / "log.lock", "a+b") as lk:
        lk.seek(0)
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    msvcrt.locking(lk.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue
        else:
            import fcntl
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
        try:
            with open(LOG, "ab") as fh:
                fh.write(line)
        finally:
            lk.seek(0)
            if os.name == "nt":
                msvcrt.locking(lk.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)


def flag(name):
    return (STATE / name).exists()


def rooms():
    p = STATE / "rooms.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_rooms(r):
    (STATE / "rooms.json").write_text(json.dumps(r), encoding="utf-8")


def images():
    p = STATE / "images.txt"
    return set(p.read_text(encoding="utf-8").split()) if p.exists() else set()


def kill_tree(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


def spawn(command, cwd):
    """Start a box's command ON THIS PC. Elsewhere than Windows it runs in a
    session of its own (what a container is to the engine's client) and its
    output is RELAYED through this client, never inherited: a real client
    holds the only ends of its pipes, so killing the client ends the caller's
    read at once while the box's command goes on until the box is removed or
    killed inside. An inherited pipe would keep the caller reading until the
    command ended by itself (29-a, the Linux release of v1.611.0)."""
    if os.name == "nt":
        return subprocess.Popen(command, shell=True, cwd=cwd), []
    child = subprocess.Popen(command, shell=True, cwd=cwd, start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def relay(src, dst):
        try:
            for chunk in iter(lambda: src.read1(65536), b""):
                dst.write(chunk)
                dst.flush()
        except (OSError, ValueError):
            pass

    threads = [threading.Thread(target=relay, args=(child.stdout, sys.stdout.buffer), daemon=True),
               threading.Thread(target=relay, args=(child.stderr, sys.stderr.buffer), daemon=True)]
    for th in threads:
        th.start()
    return child, threads


def finish(child, threads):
    code = child.wait()
    for th in threads:
        th.join(5)
    return code


def relay(port):
    """The page door's relay: this PC's 127.0.0.1:port stands in for the
    room's own loopback."""
    import socket

    log({"relay": port})
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        return 1
    s.settimeout(None)

    def down():
        try:
            while True:
                d = s.recv(65536)
                if not d:
                    break
                sys.stdout.buffer.write(d)
                sys.stdout.buffer.flush()
        except OSError:
            pass
        os._exit(0)

    threading.Thread(target=down, daemon=True).start()
    try:
        while True:
            d = sys.stdin.buffer.read1(65536)
            if not d:
                break
            s.sendall(d)
    except OSError:
        pass
    if flag("relay_keeps_reading"):
        # Like busybox nc: its input closed, it keeps reading the server.
        threading.Event().wait()
    os._exit(0)


def main(argv):
    log({"argv": argv})
    if not argv:
        return 2
    cmd = argv[0]
    if cmd == "info":
        if flag("down"):
            sys.stderr.write("Cannot connect to the Docker daemon\n")
            return 1
        sys.stdout.write((STATE / "ostype").read_text().strip() if flag("ostype") else "linux")
        sys.stdout.write("\n")
        return 0
    if cmd == "image" and argv[1:2] == ["inspect"]:
        return 0 if argv[-1] in images() else 1
    if cmd == "image" and argv[1:2] == ["rm"]:
        return 0
    if cmd == "pull":
        with open(STATE / "images.txt", "a", encoding="utf-8") as fh:
            fh.write(argv[-1] + "\n")
        return 0
    if cmd == "volume":
        return 0
    if cmd == "inspect":
        if argv[-1] in rooms():
            print("true")
            return 0
        sys.stderr.write("Error: No such object: %s\n" % argv[-1])
        return 1
    if cmd == "rm":
        r = rooms()
        gone = r.pop(argv[-1], None)
        save_rooms(r)
        if gone and gone.get("pid"):  # a one-shot box: removing it ends its command
            kill_tree(int(gone["pid"]))
        return 0
    if cmd == "ps":
        prefix = ""
        for i, a in enumerate(argv):
            if a == "--filter":
                prefix = argv[i + 1].split("=", 1)[1]
        for name in rooms():
            if name.startswith(prefix):
                print(name)
        return 0
    if cmd == "run":
        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount" and argv[i + 1].endswith(",dst=/workspace")]
        if "--rm" in argv and binds:  # the Docker runtime's one-shot box
            if flag("fail_run"):
                sys.stderr.write("Error response from daemon: no space left\n")
                return 125
            if "never" in argv and argv[argv.index("--entrypoint") + 2] not in images():
                sys.stderr.write("Error: image not known\n")
                return 125
            name = argv[argv.index("--name") + 1]
            host = binds[0].split("src=", 1)[1].rsplit(",dst=", 1)[0]
            child, relays = spawn(argv[-1], host)
            r = rooms()
            r[name] = {"workspace": host, "pid": child.pid}
            save_rooms(r)
            code = finish(child, relays)
            r = rooms()
            r.pop(name, None)
            save_rooms(r)
            return code
        if "--rm" in argv:  # the setup step
            if flag("fail_prepare"):
                sys.stderr.write("npm ERR! could not install\n")
                return 2
            return 0
        if flag("fail_run"):
            sys.stderr.write("Error response from daemon: no space left\n")
            return 125
        name = argv[argv.index("--name") + 1]
        ws = ""
        for i, a in enumerate(argv):
            if a == "--mount" and argv[i + 1].endswith(",dst=/workspace"):
                ws = argv[i + 1].split("src=", 1)[1].rsplit(",dst=", 1)[0]
        r = rooms()
        r[name] = {"workspace": ws}
        save_rooms(r)
        print("f" * 12)
        return 0
    if cmd == "exec":
        rest = argv[1:]
        workdir = "/workspace"
        if rest[:1] == ["-i"]:  # 29-b: a background program / the page door keep the input open
            rest = rest[1:]
        if rest[:1] == ["-w"]:
            workdir, rest = rest[1], rest[2:]
        name, rest = rest[0], rest[1:]
        room = rooms().get(name)
        if room is None:
            sys.stderr.write("Error: No such container: %s\n" % name)
            return 1
        if rest[:1] == ["cat"]:  # 29-b: the room's /proc/net/tcp (ports in listening.txt)
            p = STATE / "listening.txt"
            ports = [int(x) for x in p.read_text().split()] if p.exists() else []
            print("  sl  local_address rem_address   st")
            for i, port in enumerate(ports):
                print("   %d: 00000000:%04X 00000000:0000 0A 00000000:00000000" % (i, port))
            return 0
        script, token = rest[2], rest[4]
        if script.startswith('p="$1"'):  # 29-b: the page door's relay, to that port ON THIS PC
            return relay(int(token))
        if "kill -KILL" in script:
            pid_file = STATE / ("pid-" + token)
            if pid_file.exists():
                kill_tree(int(pid_file.read_text()))
                pid_file.unlink()
            return 0
        command = rest[5]
        host = room["workspace"] + workdir[len("/workspace"):]
        child, relays = spawn(command, host)
        (STATE / ("pid-" + token)).write_text(str(child.pid))
        code = finish(child, relays)
        try:
            (STATE / ("pid-" + token)).unlink()
        except OSError:
            pass
        return code
    sys.stderr.write("fake engine: unknown command %r\n" % (argv,))
    return 2


sys.exit(main(sys.argv[1:]))
'''


class FakeEngine:
    def __init__(self, state: Path) -> None:
        self.state = state

    def calls(self) -> list[list[str]]:
        log = self.state / "log.jsonl"
        if not log.exists():
            return []
        rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [r["argv"] for r in rows if "argv" in r]

    def relays(self) -> list[int]:
        """29-b: the ports the page door's relay connected to."""
        log = self.state / "log.jsonl"
        if not log.exists():
            return []
        rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [int(r["relay"]) for r in rows if "relay" in r]

    def listen(self, *ports: int) -> None:
        """29-b: the ports a program "in the room" listens on."""
        (self.state / "listening.txt").write_text(" ".join(str(p) for p in ports), encoding="utf-8")

    def set(self, name: str, on: bool = True, text: str = "") -> None:
        path = self.state / name
        if on:
            path.write_text(text or "1", encoding="utf-8")
        elif path.exists():
            path.unlink()

    def add_image(self, image: str) -> None:
        with open(self.state / "images.txt", "a", encoding="utf-8") as fh:
            fh.write(image + "\n")

    def pid_files(self) -> list[Path]:
        return sorted(self.state.glob("pid-*"))


def install(tmp_path: Path, monkeypatch, *, images: tuple[str, ...] = ("alpine:3.20",)) -> FakeEngine:
    state = tmp_path / "fake-engine-state"
    state.mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "fake-engine-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    body = FAKE.replace("__STATE__", repr(str(state)))
    if os.name == "nt":
        (bin_dir / "docker.py").write_text(body, encoding="utf-8")
        exts = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        if ".PY" not in exts.upper().split(";"):
            monkeypatch.setenv("PATHEXT", exts + ";.PY")
    else:
        script = bin_dir / "docker"
        script.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    # The fake is THIS test's only engine: a real ``podman`` further on PATH
    # (GitHub's Linux runner has one) is never asked, so its answer never
    # replaces the fake's (v1.611.0's Linux release: "Podman is installed but
    # is not running" where the fake said Windows containers).
    from iron_jarvis.sandbox import room as R

    monkeypatch.setattr(R, "ENGINES", ("docker",))
    _isolate(monkeypatch)
    eng = FakeEngine(state)
    for image in images:
        eng.add_image(image)
    return eng


def _isolate(monkeypatch) -> None:
    """The room's remembered answers (the engine's status, the sealed
    sessions, their rooms) as fresh ones for THIS test only: the test's end
    puts the process's own back, so a fake engine's "ready" never leaks into
    another test in the same worker."""
    from iron_jarvis.sandbox import room as R
    from iron_jarvis.sandbox import room_bwrap as RB

    monkeypatch.setattr(R, "_STATUS", {"at": -1e9, "value": None})
    monkeypatch.setattr(R, "_BWRAP_STATUS", {"at": -1e9, "value": None})
    # 29-d: Iron Jarvis's own small Linux is never this test's room either.
    from iron_jarvis.sandbox import room_wsl as RW

    monkeypatch.setattr(R, "_WSL_STATUS", {"at": -1e9, "value": None})
    monkeypatch.setattr(RW, "NAMES", ())
    monkeypatch.setattr(R, "_SEALED", {})
    monkeypatch.setattr(R, "_ROOMS", {})
    # 29-c: the fake engine is THIS test's only room: a real bubblewrap on a
    # Linux runner never stands in when the fake says "not running".
    monkeypatch.setattr(RB, "NAMES", ())
    # H-39: the resource group's remembered answer as a fresh one, and never
    # the PC's own systemd-run.
    monkeypatch.setattr(RB, "SCOPE_PROGRAMS", ())
    monkeypatch.setattr(RB, "_SCOPE", {"at": None, "prefix": None})
    # Review of 29-c: Iron Jarvis's own folder as THIS test's app notes it
    # (``build_platform`` after this line), put back at the test's end.
    monkeypatch.setattr(R, "_APP_HOME", {"path": ""})


def no_engine(monkeypatch, probe=None) -> None:
    """This PC has no usable engine for THIS test (``probe``, if given, runs
    first in the thread that asks — to see where and how long it runs)."""
    from iron_jarvis.sandbox import room as R

    _isolate(monkeypatch)

    def _probe() -> "R.Status":
        if probe is not None:
            probe()
        return R.Status(False, None, R.NO_ENGINE)

    monkeypatch.setattr(R, "_probe", _probe)
