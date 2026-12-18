"""29-b (R4.33): a sealed session's BACKGROUND PROGRAMS run in its room, and
its PAGE DOOR shows their page on this PC.

A fake engine on PATH (``tests/_sealed_room_fake``) stands in for Docker: an
``exec`` runs its command in the folder bound to ``/workspace``; the page
door's relay connects to the port on THIS PC (standing in for the room's own
loopback). The tests prove:

* ``process_start`` in a sealed session starts the program IN ITS ROOM (the
  engine's ``exec -i`` under the room's wrapper), it is read and typed into
  like any program, its Stop kills its tree INSIDE the room, and it ends with
  the session; a room that cannot start starts NOTHING on the PC;
* turning the room off ends its programs;
* the page door: one 127.0.0.1 socket per port of the recipe, each
  connection carried in by the engine's ``exec`` (never a published port, and
  the room's network stays none); the Session tab lists it, with whether a
  program in the room listens; a page there is the session's own page.
"""

from __future__ import annotations

import asyncio
import http.server
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from iron_jarvis.core import procs
from iron_jarvis.harness import process as P
from iron_jarvis.harness import sealed_session as SS
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox import room_door as D
from iron_jarvis.sandbox.manager import SandboxManager
from iron_jarvis.sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
from iron_jarvis.tools.base import ToolContext
from tests import _sealed_room_fake as F


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    main = tmp_path / "main-proj"
    main.mkdir()
    _git("init", "-q", "-b", "main", cwd=main)
    (main / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "-A", cwd=main)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "one", cwd=main)
    repo = tmp_path / "proj"
    _git("worktree", "add", "-q", "-b", "ij/t", str(repo), cwd=main)
    return repo


@pytest.fixture
def fake(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch)
    yield eng
    for mp in list(P.TABLE.sessions(None)):
        P._stop(mp)
        P.TABLE.remove(mp)
    for thread in list(R._ROOMS):
        R.end_room(thread)
    R.reset_for_tests()


def _seal(platform, thread: str, repo: Path, ports=()) -> R.Room:
    spec = {"image": "alpine:3.20", "deps": [], "at": "2026-12-05T00:00:00"}
    if ports:
        spec["ports"] = list(ports)
    R.seal(thread, spec)
    room = R.Room(thread, home=platform.config.home, worktree=str(repo), branch="main", image="alpine:3.20",
                  deps=[], ports=list(ports))
    with R._LOCK:
        R._ROOMS[thread] = room
    return room


def _ctx(platform, workspace: Path, thread: str) -> ToolContext:
    return ToolContext(workspace=workspace, session_id=f"build:{thread}", agent_run_id="room-p1",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine)


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def _read_until(platform, ctx, pid: str, want: str, limit_s: float = 20.0, seen: str = "") -> str:
    """Read until ``want`` came; ``seen`` is what process_start already
    answered (a fast program's first line is there, and a read never gives it
    again: the cause of tests.yml's red on Windows, run 47594255371)."""
    if want in seen:
        return seen
    end = asyncio.get_running_loop().time() + limit_s
    while asyncio.get_running_loop().time() < end:
        res = await platform.registry.get("process_read").execute({"id": pid, "wait_ms": 500}, ctx)
        seen += res.output or ""
        if want in seen:
            return seen
    raise AssertionError(f"{want!r} never came: {seen!r}")


async def test_a_background_program_starts_in_the_room_is_read_and_stopped_there(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-prog-1"
    room = _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    code = ("import sys, time; open('bg.txt','w').write('x'); print('re' + 'ady', flush=True); "
            "line = sys.stdin.readline(); print('got ' + line.strip(), flush=True); time.sleep(120)")
    res = await platform.registry.get("process_start").execute({"command": _py(code), "wait_ms": 200}, ctx)
    assert res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert res.data["pid"] is None  # the engine's client is never shown as the program
    assert "in the sealed room" in res.output
    pid = res.data["id"]
    if "ready" not in res.output:
        await _read_until(platform, ctx, pid, "ready")
    # It went through the engine: exec -i in the room, under the room's wrapper.
    starts = [c for c in fake.calls() if c[:2] == ["exec", "-i"] and room.name in c]
    assert starts, fake.calls()
    start = starts[-1]
    assert start[start.index("-w") + 1] == "/workspace" and start[start.index("-c") + 1] == R.WRAPPER
    assert (repo / "bg.txt").exists()
    # Typed into like any program.
    wrote = await platform.registry.get("process_write").execute({"id": pid, "input": "hello\n"}, ctx)
    assert wrote.ok, wrote
    if "got hello" not in (wrote.output or ""):  # the write returns what it printed since
        await _read_until(platform, ctx, pid, "got hello")
    # The Session tab marks it as the room's.
    assert [r["room"] for r in P.program_rows(f"build:{thread}")] == [True]
    # Its Stop kills its tree INSIDE the room first (the kill script, by its token).
    mp = P.TABLE.get(f"build:{thread}", pid)
    token = mp.token
    stopped = await platform.registry.get("process_stop").execute({"id": pid}, ctx)
    assert stopped.ok and stopped.data["was_running"] is True
    kills = [c for c in fake.calls() if c[:1] == ["exec"] and "kill -KILL" in " ".join(c)]
    assert kills and kills[-1][-1] == token
    assert not fake.pid_files()  # the program the kill script found is gone


async def test_a_sealed_sessions_programs_end_with_the_session(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-prog-end"
    room = _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("import time; print('up', flush=True); time.sleep(120)"), "wait_ms": 200}, ctx)
    assert res.ok, res
    await _read_until(platform, ctx, res.data["id"], "up", seen=res.output or "")
    await asyncio.to_thread(procs.end_session, f"build:{thread}")
    assert P.TABLE.sessions(f"build:{thread}") == []
    assert ["rm", "-f", room.name] in fake.calls()  # its room went with it


async def test_turning_the_room_off_ends_its_programs(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-prog-off"
    room = _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("import time; print('up', flush=True); time.sleep(120)"), "wait_ms": 200}, ctx)
    assert res.ok, res
    await _read_until(platform, ctx, res.data["id"], "up", seen=res.output or "")
    assert P.end_room_programs(room.name)
    assert P.TABLE.sessions(f"build:{thread}") == []
    assert [c for c in fake.calls() if c[:1] == ["exec"] and "kill -KILL" in " ".join(c)]


async def test_a_program_whose_room_cannot_start_starts_nothing_on_the_pc(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-prog-broken"
    _seal(platform, thread, repo)
    fake.set("fail_run")
    res = await platform.registry.get("process_start").execute(
        {"command": _py("open('never.txt','w').write('x')")}, _ctx(platform, repo, thread))
    assert not res.ok
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert "Nothing was run" in (res.error or "")
    assert not (repo / "never.txt").exists()
    assert P.TABLE.sessions(f"build:{thread}") == []
    assert not [c for c in fake.calls() if c[:2] == ["exec", "-i"]]


async def test_a_program_of_a_session_that_is_not_sealed_runs_on_the_pc_as_before(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    ctx = _ctx(platform, repo, "not-sealed-prog")
    res = await platform.registry.get("process_start").execute(
        {"command": _py("print('plain', flush=True)"), "wait_ms": 2000}, ctx)
    assert res.ok, res
    assert res.data["confinement"] in ("native", "native-unconfined")
    assert not fake.calls()


async def test_a_program_on_the_pc_is_never_read_or_typed_into_once_the_session_is_sealed(
        platform, tmp_path, fake):
    """Review 1 of 29-b: a program that started on the PC and is still in the
    table when the session is sealed (the switch's sweep has not reached it)
    cannot be typed into or read through the session's tools; it can be
    stopped."""
    repo = _repo(tmp_path)
    thread = "sealed-prog-pc-left"
    ctx = _ctx(platform, repo, thread)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("import sys; print(sys.stdin.readline(), flush=True)"), "wait_ms": 100}, ctx)
    assert res.ok and res.data["confinement"] in ("native", "native-unconfined"), res
    pid = res.data["id"]
    _seal(platform, thread, repo)  # sealed, with no sweep: the program is still in the table
    wrote = await platform.registry.get("process_write").execute({"id": pid, "input": "x\n"}, ctx)
    assert not wrote.ok and wrote.error == P.OUTSIDE_ROOM.format(handle=pid)
    read = await platform.registry.get("process_read").execute({"id": pid}, ctx)
    assert not read.ok and read.error == P.OUTSIDE_ROOM.format(handle=pid)
    stopped = await platform.registry.get("process_stop").execute({"id": pid}, ctx)
    assert stopped.ok and stopped.data["was_running"] is True


async def test_a_program_starting_on_the_pc_as_the_room_goes_on_is_stopped(platform, tmp_path, fake, monkeypatch):
    """Review 1 of 29-b: process_start found the session not sealed and
    started on the PC; the switch went on before the program was in the table
    (so the switch's sweep could not see it). The start sees the seal, stops
    the program and says so: it never keeps running as the user."""
    repo = _repo(tmp_path)
    thread = "sealed-prog-race"
    ctx = _ctx(platform, repo, thread)
    real_spawn = procs.spawn
    started: list = []

    def spawn_then_seal(*a, **kw):
        proc = real_spawn(*a, **kw)
        started.append(proc)
        _seal(platform, thread, repo)  # the user pressed Sealed room meanwhile
        return proc

    monkeypatch.setattr(procs, "spawn", spawn_then_seal)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("import time; time.sleep(120)"), "wait_ms": 100}, ctx)
    monkeypatch.setattr(procs, "spawn", real_spawn)
    assert not res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert res.error == P.SEALED_MEANWHILE.format(handle=res.error.split(" ", 1)[0])
    assert P.TABLE.sessions(f"build:{thread}") == []
    assert started and started[0].poll() is not None  # its tree was killed


async def test_a_command_running_on_the_pc_as_the_room_goes_on_ends_what_it_left(
        platform, tmp_path, fake, monkeypatch):
    """Review 1 of 29-b: a shell command found the session not sealed and ran
    on the PC; the switch went on while it ran. When it returns, what it left
    running on the PC is ended (``sealed_session.end_pc_work``)."""
    repo = _repo(tmp_path)
    thread = "sealed-shell-race"
    ctx = _ctx(platform, repo, thread)
    real = R.sealed_spec
    asked: list = []

    def sealed_on_the_second_ask(session_id, engine=None):
        asked.append(session_id)
        if len(asked) == 1:
            return None  # not sealed when the command started
        return {"image": "alpine:3.20", "deps": [], "at": "x"}

    ended: list = []
    monkeypatch.setattr(R, "sealed_spec", sealed_on_the_second_ask)
    monkeypatch.setattr(SS, "end_pc_work", lambda t: ended.append(t) or [])
    res = await platform.registry.get("shell").execute({"command": _py("print(1)")}, ctx)
    assert res.ok and res.data["confinement"] in ("native", "native-unconfined"), res
    assert ended == [thread]


# --------------------------------------------------------------------------- #
# the page door
# --------------------------------------------------------------------------- #


def test_the_door_line_is_the_engines_exec_never_a_published_port():
    argv = D.relay_argv("docker", "ij-room-abc123-t1", 5173)
    assert argv[:4] == ["docker", "exec", "-i", "ij-room-abc123-t1"]
    assert argv[4:7] == ["sh", "-c", D.RELAY] and argv[8] == "5173"
    for flag in ("-p", "--publish", "--network", "--net", "-P", "--privileged"):
        assert flag not in argv
    assert "127.0.0.1" in D.RELAY and "0.0.0.0" not in D.RELAY
    with pytest.raises(R.RoomRefused):
        D.relay_argv("docker", "ij-room-abc123-t1", 0)
    with pytest.raises(R.RoomRefused):
        D.relay_argv("docker", "ij-room-abc123-t1", "80; rm -rf /")


def test_a_room_with_a_door_still_has_no_network(tmp_path):
    ws = tmp_path / "w"
    argv = R.room_argv("docker", name="ij-room-abc123-t1", image="alpine:3.20", workspace=str(ws),
                       git_dir=str(tmp_path / "g"), git_link=str(ws / ".git"), deps=[], label="abc123")
    assert argv[argv.index("--network") + 1] == "none"
    assert "-p" not in argv and "--publish" not in argv


def _serve(body: bytes) -> "tuple[http.server.ThreadingHTTPServer, int]":
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


async def test_the_page_door_carries_a_page_from_the_room_to_this_pc(platform, tmp_path, fake, caplog):
    repo = _repo(tmp_path)
    thread = "sealed-door-1"
    srv, inside = _serve(b"PAGE-FROM-THE-ROOM")
    try:
        room = _seal(platform, thread, repo, ports=[inside])
        await asyncio.to_thread(room.start)
        door = await asyncio.to_thread(room.door)
        assert set(door) == {inside}
        outside = door[inside]
        assert outside != inside
        # Its socket is on 127.0.0.1 ONLY.
        assert room._door._socks[inside].getsockname()[0] == "127.0.0.1"
        try:
            got = await asyncio.to_thread(
                lambda: urllib.request.urlopen(f"http://127.0.0.1:{outside}/", timeout=20).read())
        except OSError as exc:
            pytest.fail(f"the page did not come through the door ({exc!r}): {_door_said(fake, caplog)}")
        assert got == b"PAGE-FROM-THE-ROOM", _door_said(fake, caplog)
        assert fake.relays() == [inside]  # carried by the engine's exec, to the room's own port
        # The Session tab lists the door, and whether a program listens.
        setup = {R.SWITCH_KEY: True, R.SETUP_KEY: {"image": "alpine:3.20", "deps": [], "at": "x",
                                                   "ports": [inside]}}
        seen = await asyncio.to_thread(SS.room_view, platform, thread, setup)
        assert seen["door"] == [{"port": inside, "address": f"http://127.0.0.1:{outside}", "listening": False}]
        fake.listen(inside)
        seen = await asyncio.to_thread(SS.room_view, platform, thread, setup)
        assert seen["door"][0]["listening"] is True and seen["running"] is True
        # The door's page is the session's OWN page once a program of it runs
        # there (the Browser pane and its pictures open it unasked).
        res = await platform.registry.get("process_start").execute(
            {"command": _py("import time; time.sleep(60)"), "wait_ms": 100}, _ctx(platform, repo, thread))
        assert res.ok, res
        assert f"http://127.0.0.1:{outside}" in res.output
        assert await asyncio.to_thread(P.serves_address, [f"build:{thread}"], f"http://127.0.0.1:{outside}/")
        # Removing the room closes the door.
        await asyncio.to_thread(R.end_room, thread)
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", outside), timeout=2).recv(1)
    finally:
        srv.shutdown()


def _ask(sock: socket.socket) -> bytes:
    """Send a page request on ``sock`` and read the whole answer: b"" when
    the door had closed it (over its cap)."""
    try:
        sock.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
        got = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                return got
            got += chunk
    except OSError:
        return b""
    finally:
        sock.close()


async def test_the_door_carries_at_most_its_cap_of_connections(platform, tmp_path, fake, monkeypatch, caplog):
    """A BURST of connections (opened back to back, no wait between them)
    starts at most MAX_CONNECTIONS engine clients: the place is taken under
    the door's lock BEFORE a client starts (review 1 of 29-b: the check read
    the clients already counted, and ten quick connections started ten)."""
    repo = _repo(tmp_path)
    thread = "sealed-door-cap"
    srv, inside = _serve(b"PAGE")
    try:
        room = _seal(platform, thread, repo, ports=[inside])
        await asyncio.to_thread(room.start)
        outside = (await asyncio.to_thread(room.door))[inside]  # its socket's queue holds 8
        monkeypatch.setattr(D, "MAX_CONNECTIONS", 2)
        conns = [socket.create_connection(("127.0.0.1", outside), timeout=30) for _ in range(6)]
        answers = await asyncio.gather(*[asyncio.to_thread(_ask, c) for c in conns])
        carried = [a for a in answers if a]
        assert len(carried) == 2, ([a[:20] for a in answers], _door_said(fake, caplog))
        assert all(a.endswith(b"PAGE") for a in carried)
        assert len(fake.relays()) == 2  # two engine clients, never one per connection
    finally:
        srv.shutdown()


def _door_said(fake, caplog=None) -> str:
    """H-39: what a door test's failure shows, so a red run on one Linux
    runner says WHY (v1.744.0's run 49691418876 failed three door tests on
    both attempts and the log could not tell): the threads this worker runs,
    the fake engine's last calls and relays, and the door's own warnings."""
    tail = [r for r in fake.calls()][-8:]
    said = caplog.text[-3000:] if caplog is not None else ""
    return f"threads={threading.active_count()} relays={fake.relays()} calls={tail} door_said={said!r}"


async def test_a_connection_the_door_cannot_carry_is_closed_and_its_client_ended(platform, tmp_path, fake,
                                                                                  monkeypatch, caplog):
    """H-39: when the door cannot start the thread that carries this PC's
    side of a connection, the connection closes and its engine client ends
    (before, nothing ever ended either: each waited on the other), its place
    is given back, and the log says why. One cause seen: a worker that has
    run out of threads."""
    repo = _repo(tmp_path)
    thread = "sealed-door-nothread"
    srv, inside = _serve(b"PAGE")
    real_thread = D.threading.Thread

    class NoUpThread(real_thread):
        def start(self):
            if str(self.name).endswith("-up"):
                raise RuntimeError("can't start new thread")
            return super().start()

    try:
        room = _seal(platform, thread, repo, ports=[inside])
        await asyncio.to_thread(room.start)
        outside = (await asyncio.to_thread(room.door))[inside]
        monkeypatch.setattr(D.threading, "Thread", NoUpThread)
        conn = socket.create_connection(("127.0.0.1", outside), timeout=15)
        try:
            got = await asyncio.to_thread(conn.recv, 1)
        except ConnectionResetError:
            got = b""
        finally:
            conn.close()
        assert got == b"", _door_said(fake, caplog)
        end = asyncio.get_running_loop().time() + 20
        while room._door._live.get(inside) or room._door._taken.get(inside):
            assert asyncio.get_running_loop().time() < end, ("its client still runs", _door_said(fake, caplog))
            await asyncio.sleep(0.05)
        assert "could not carry a connection to port" in caplog.text
    finally:
        monkeypatch.setattr(D.threading, "Thread", real_thread)
        srv.shutdown()


async def test_a_command_that_starts_as_the_room_goes_on_runs_in_the_room(platform, tmp_path, fake, monkeypatch):
    """Review 2 of 29-b: the shell found the session not sealed, and the
    switch's memory was written before the command was noted as running on
    the PC (so the switch's sweep could not reach it): the command sees the
    room under the switch's own lock and runs IN THE ROOM, never on the PC."""
    repo = _repo(tmp_path)
    thread = "sealed-shell-late"
    _seal(platform, thread, repo)  # the switch's memory is written
    ctx = _ctx(platform, repo, thread)
    real = R.sealed_spec
    asked: list = []

    def not_sealed_on_the_first_ask(session_id, engine=None):
        asked.append(session_id)
        return None if len(asked) == 1 else real(session_id, engine)

    monkeypatch.setattr(R, "sealed_spec", not_sealed_on_the_first_ask)
    res = await platform.registry.get("shell").execute({"command": _py("open('late.txt','w').write('x')")}, ctx)
    assert res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert R._PC_RUNNING == {}


async def test_a_command_that_raises_still_ends_what_it_left_on_the_pc(platform, tmp_path, fake, monkeypatch):
    """Review 2 of 29-b: the shell's sweep runs however the command ended: a
    runtime that raises never skips it, and the command is no longer noted
    as running on the PC."""
    repo = _repo(tmp_path)
    thread = "sealed-shell-raises"
    ctx = _ctx(platform, repo, thread)
    asked: list = []

    def sealed_on_the_second_ask(session_id, engine=None):
        asked.append(session_id)
        return None if len(asked) == 1 else {"image": "alpine:3.20", "deps": [], "at": "x"}

    def broken_runtime(self):
        raise RuntimeError("the runtime broke")

    ended: list = []
    monkeypatch.setattr(R, "sealed_spec", sealed_on_the_second_ask)
    monkeypatch.setattr(SS, "end_pc_work", lambda t: ended.append(t) or [])
    monkeypatch.setattr(SandboxManager, "get", broken_runtime)
    try:
        res = await platform.registry.get("shell").execute({"command": _py("print(1)")}, ctx)
    except RuntimeError:
        res = None
    assert res is None or not res.ok, res
    assert ended == [thread]
    assert R._PC_RUNNING == {}


async def test_a_quiet_connection_ends_its_engine_client_too(platform, tmp_path, fake, monkeypatch, caplog):
    """Review 2 of 29-b (note 6): a connection quiet for IDLE_S is closed AND
    its engine client is ended, even a relay that keeps reading after its
    input closes (busybox nc), so neither the client nor its thread stays."""
    repo = _repo(tmp_path)
    thread = "sealed-door-idle"
    held: list = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    inside = srv.getsockname()[1]

    def hold() -> None:  # a server that answers nothing and never hangs up
        try:
            held.append(srv.accept()[0])
        except OSError:
            pass

    threading.Thread(target=hold, daemon=True).start()
    fake.set("relay_keeps_reading")
    monkeypatch.setattr(D, "IDLE_S", 1.0)
    try:
        room = _seal(platform, thread, repo, ports=[inside])
        await asyncio.to_thread(room.start)
        outside = (await asyncio.to_thread(room.door))[inside]
        conn = socket.create_connection(("127.0.0.1", outside), timeout=30)
        try:
            got = await asyncio.to_thread(conn.recv, 1)  # b"": the door closed it
        except OSError as exc:
            pytest.fail(f"the quiet connection was not closed ({exc!r}): {_door_said(fake, caplog)}")
        finally:
            conn.close()
        assert got == b"", _door_said(fake, caplog)
        end = asyncio.get_running_loop().time() + 20
        while room._door._live.get(inside):
            assert asyncio.get_running_loop().time() < end, "the quiet connection's client still runs"
            await asyncio.sleep(0.05)
        assert fake.relays() == [inside]
    finally:
        for c in held:
            c.close()
        srv.close()
