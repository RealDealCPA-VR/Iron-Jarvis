"""THE PAGE DOOR OF A SEALED ROOM (next leaps 29-b, master plan R4.33).

A dev server a sealed session starts runs INSIDE its room, and the room has
no network (``--network none``). The plan asked first whether a port
published to 127.0.0.1 works on a network with no way out. MEASURED on
GitHub's Linux runner (``docs/rules/build.md``): Docker 29.4.2 publishes
nothing for a container on an ``--internal`` network (its ``port`` answer is
empty; the same container on an ordinary network answered), and with
``--network none`` both Docker and Podman drop the ports. So the door is not a
published port. It is this: one socket per port the folder's recipe names,
listening on 127.0.0.1 ONLY, on a port this PC picks; each connection to it is
carried into the room by the engine's own ``exec`` (a child process through
``core/procs``), where a small relay connects to that port on the room's OWN
loopback — the room still has no network, and nothing in it can reach out
through the door (a connection only ever starts on this PC's side).

It works with whatever the image holds: python3, node, busybox ``nc`` or bash
(:data:`RELAY`). A server listening only on 127.0.0.1 inside the room is seen
too (``vite`` as it starts by default), and so is one listening only on ``::1``
(a "localhost" that resolved to IPv6): every relay tries 127.0.0.1, then ::1
(review 2 of 29-b), so a port ``Room.listening`` counts is one the door can
carry.

BOUNDED: at most :data:`MAX_CONNECTIONS` connections per port at once (each
is one engine client), a connection quiet for :data:`IDLE_S` is closed, and
the door closes with its room (``Room.remove``), killing every client as a
tree. Everything here runs in its own threads, never on the event loop.
"""

from __future__ import annotations

import logging
import select
import socket
import subprocess
import threading
import time
from typing import Any

from ..core import procs

log = logging.getLogger(__name__)

#: Connections carried at once, per port.
MAX_CONNECTIONS = 8
#: A connection with no bytes either way for this long is closed.
IDLE_S = 120.0
#: How often the accept loop and a quiet read look again.
POLL_S = 0.5

#: The relay inside the room, in Python (``$1`` is the port).
RELAY_PY = (
    "import os,socket,sys,threading\n"
    "try: s=socket.create_connection(('127.0.0.1',int(sys.argv[1])))\n"
    "except OSError: s=socket.create_connection(('::1',int(sys.argv[1])))\n"
    "def down():\n"
    "    try:\n"
    "        while True:\n"
    "            d=s.recv(65536)\n"
    "            if not d: break\n"
    "            mv=memoryview(d)\n"
    "            while mv:\n"
    "                n=os.write(1,mv)\n"
    "                if n<=0: raise OSError\n"
    "                mv=mv[n:]\n"
    "    except OSError: pass\n"
    "    os._exit(0)\n"
    "t=threading.Thread(target=down,daemon=True)\n"
    "t.start()\n"
    "try:\n"
    "    while True:\n"
    "        d=os.read(0,65536)\n"
    "        if not d: break\n"
    "        s.sendall(d)\n"
    "except OSError: pass\n"
    "try: s.shutdown(socket.SHUT_WR)\n"
    "except OSError: pass\n"
    "t.join()\n"
    "os._exit(0)\n"
)
#: ...in Node.
RELAY_JS = (
    "const net=require('net'),p=+process.argv[1];"
    "process.stdout.on('error',()=>process.exit(0));"
    "function go(h,next){const c=net.connect(p,h);"
    "c.once('error',()=>next?go(next,''):process.exit(1));"
    "c.once('connect',()=>{c.removeAllListeners('error');c.on('error',()=>process.exit(1));"
    "let exiting=false;const fin=()=>{if(exiting)return;exiting=true;process.stdout.write('',()=>process.exit(0));};"
    "process.stdin.pipe(c);c.pipe(process.stdout,{end:false});"
    "c.on('end',fin);c.on('close',fin);"
    "process.stdin.on('end',()=>c.end());});}"
    "go('127.0.0.1','::1');"
)
#: ...in bash (its own /dev/tcp).
RELAY_BASH = (
    '{ exec 3<>"/dev/tcp/127.0.0.1/$1"; } 2>/dev/null || { exec 3<>"/dev/tcp/::1/$1"; } 2>/dev/null || exit 1; '
    'cat <&3 & cat >&3; wait $! 2>/dev/null'
)
#: The relay: the first of python3, node, nc and bash the image holds.
RELAY = (
    'p="$1"; '
    'if command -v python3 >/dev/null 2>&1; then exec python3 -c "$2" "$p"; fi; '
    'if command -v node >/dev/null 2>&1; then exec node -e "$3" "$p"; fi; '
    'if command -v nc >/dev/null 2>&1; then nc 127.0.0.1 "$p" 2>/dev/null || exec nc ::1 "$p"; exit 0; fi; '
    'if command -v bash >/dev/null 2>&1; then exec bash -c "$4" ij "$p"; fi; '
    'echo "nothing in this room can carry its page" >&2; exit 127'
)


def relay_argv(engine_cmd: Any, room: str, port: int) -> list[str]:
    """The ONE line that carries a connection into ``room`` to ``port`` on
    its own loopback. PURE (pinned): the engine's ``exec -i``, never a
    published port, never an address but 127.0.0.1 inside."""
    from .room import _cmd_of, check_ports

    inside = check_ports([port])[0]
    return [*_cmd_of(engine_cmd), "exec", "-i", str(room), "sh", "-c", RELAY, "ij", str(inside),
            RELAY_PY, RELAY_JS, RELAY_BASH]


class Door:
    """A sealed room's page door: one 127.0.0.1 socket per port of its
    recipe, each connection carried in by :func:`relay_argv`."""

    def __init__(self, room: Any) -> None:
        from .room import DOOR_HOST

        self.room = room
        self._lock = threading.Lock()
        self._closed = False
        self._socks: dict[int, socket.socket] = {}
        #: port -> the engine clients carrying its connections now.
        self._live: dict[int, set[Any]] = {}
        #: port -> the places taken: a connection takes its place in
        #: ``_accept`` (checked and counted under the lock, BEFORE its engine
        #: client starts) and gives it back when it ends, so a burst of
        #: connections can never start more than MAX_CONNECTIONS clients.
        self._taken: dict[int, int] = {}
        try:
            for port in list(room.ports):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.bind((DOOR_HOST, 0))
                sock.listen(MAX_CONNECTIONS)
                sock.settimeout(POLL_S)
                self._socks[port] = sock
                self._live[port] = set()
        except OSError:
            self.close()
            raise
        for port, sock in self._socks.items():
            threading.Thread(target=self._accept, args=(port, sock), daemon=True,
                             name=f"ij-room-door-{port}").start()

    def ports(self) -> "dict[int, int]":
        """``{port in the room: port on this PC}`` (empty once closed)."""
        with self._lock:
            if self._closed:
                return {}
            return {p: int(s.getsockname()[1]) for p, s in self._socks.items()}

    def _accept(self, port: int, sock: socket.socket) -> None:
        while True:
            with self._lock:
                if self._closed:
                    return
            try:
                conn, _addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                full = self._closed or self._taken.get(port, 0) >= MAX_CONNECTIONS
                if not full:
                    self._taken[port] = self._taken.get(port, 0) + 1
            if full:
                _close(conn)
                continue
            try:
                threading.Thread(target=self._carry, args=(port, conn), daemon=True,
                                 name=f"ij-room-door-{port}-conn").start()
            except Exception:  # noqa: BLE001 — no thread: the place is given back
                log.warning("the page door could not carry a connection to port %s (no thread)", port,
                            exc_info=True)
                self._give_back(port)
                _close(conn)

    def _give_back(self, port: int) -> None:
        with self._lock:
            self._taken[port] = max(0, self._taken.get(port, 0) - 1)

    def _carry(self, port: int, conn: socket.socket) -> None:
        """One connection, in the place ``_accept`` took for it: the place is
        given back however it ends (the spawn failed, the door closed, either
        side hung up)."""
        try:
            self._carry_in_place(port, conn)
        finally:
            self._give_back(port)

    def _carry_in_place(self, port: int, conn: socket.socket) -> None:
        from .room import _engine, engine_env

        proc = None
        try:
            eng = _engine()
            proc = procs.spawn(relay_argv(eng.cmd, self.room.name, port), shell=False, env=engine_env(),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001 — no engine, no room: the connection just closes
            log.warning("the page door could not start its engine client for port %s", port, exc_info=True)
            _close(conn)
            return
        with self._lock:
            if self._closed:
                _close(conn)
                _end(proc)
                return
            self._live.setdefault(port, set()).add(proc)
        last = [time.monotonic()]
        done = threading.Event()

        def up() -> None:
            """This PC to the room: until the browser closes (or quiet). The
            socket stays blocking (the other thread's ``sendall`` must not
            time out on a slow reader); a quiet read is found with select."""
            try:
                while not done.is_set():
                    ready, _w, _x = select.select([conn], [], [], POLL_S)
                    if not ready:
                        if time.monotonic() - last[0] > IDLE_S:
                            # Quiet too long: the client ends too (busybox
                            # nc may keep reading after its input closes).
                            _close(conn)
                            _end(proc)
                            break
                        continue
                    data = conn.recv(65536)
                    if not data:
                        break
                    last[0] = time.monotonic()
                    proc.stdin.write(data)
                    proc.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                done.set()
                try:
                    proc.stdin.close()
                except (OSError, ValueError):
                    pass

        writer = threading.Thread(target=up, daemon=True, name=f"ij-room-door-{port}-up")
        try:
            writer.start()
        except Exception:  # noqa: BLE001 — H-39: no thread for this PC's side
            # Without it nothing would ever end this connection or its engine
            # client (each waits on the other): both end now, and say why.
            log.warning("the page door could not carry a connection to port %s (no thread)", port,
                        exc_info=True)
            _close(conn)
            _end(proc)
            with self._lock:
                self._live.get(port, set()).discard(proc)
            return
        try:
            out = proc.stdout
            while True:
                data = out.read1(65536) if hasattr(out, "read1") else out.read(4096)
                if not data:
                    break
                last[0] = time.monotonic()
                conn.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            done.set()
            _close(conn)
            _end(proc)
            writer.join(2.0)
            with self._lock:
                self._live.get(port, set()).discard(proc)

    def close(self) -> None:
        """Close the door: its sockets, and every connection it carries (each
        engine client killed as a tree). Never raises."""
        with self._lock:
            self._closed = True
            socks = list(self._socks.values())
            live = [p for group in self._live.values() for p in group]
            self._live = {}
        for sock in socks:
            _close(sock)
        for proc in live:
            _end(proc)


def _close(sock: Any) -> None:
    try:
        sock.close()
    except OSError:
        pass


def _end(proc: Any) -> None:
    try:
        procs.kill_tree(proc)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=2.0)
    except Exception:  # noqa: BLE001
        pass
    try:
        procs.release(proc)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["Door", "IDLE_S", "MAX_CONNECTIONS", "RELAY", "relay_argv"]
