"""29-a (R3.9): the sealed room with a REAL engine — only where one exists.

Runs only where Docker or Podman answers with Linux containers (GitHub's
Linux runner, in its own step of ``linux-release.yml``; the suite's own run
there points Docker at a dead port, so it skips there). It is
``ironjarvis room-check``'s own code (``sandbox/room.self_check``): ONE room
named ``ij-room-<tag>-check-…`` from a small public image, on a throwaway
folder, proving from inside it that a file beside the folder cannot be read,
the home folder is not there, there is no network (no address can be
reached: the only interface is the loopback one), a Stop kills a running
command, and nothing is left behind. It removes the room, its folders and
the image when it downloaded it; it never touches anything else on the
engine. It runs only when asked for: ``IJ_ROOM_LIVE_REQUIRED=1`` (the release
step sets it, and a missing engine is then a failure, so a skipped run is
never read as a pass) or ``IJ_ROOM_LIVE=1`` by hand; an engine that merely
happens to be running (Docker Desktop on the owner's PC) never starts it.

H-39: the image comes from a copy already on the computer first, then Docker
Hub, then Google's cache of Docker Hub (``IMAGE_SOURCES``). When every source
refuses, the two live tests are SKIPPED and say each source's answer (also on
the run's summary page), never passed: a missing engine is still a failure
where one is required.
"""

from __future__ import annotations

import os

import pytest

from iron_jarvis.core import procs
from iron_jarvis.sandbox import room as R


def _engine_ready() -> "R.Status":
    R.forget_status()
    return R.status(refresh=True)


# --------------------------------------------------------------------------- #
# An engine that is still starting (runs everywhere: a stand-in, no real time)
# --------------------------------------------------------------------------- #
class _StartingEngine:
    """The engine's CLI as ``_probe`` runs it: ``info`` answers only when the
    ask's limit reaches ``start_s`` (an engine that is still starting: Docker
    started by its socket, Podman's first run, Docker Desktop waking); once it
    has answered it is up and answers at once. ``None`` never answers. Every
    limit it was given is kept; nothing waits for real."""

    def __init__(self, start_s: "float | None") -> None:
        self.start_s = start_s
        self.limits: list[float] = []

    def run(self, argv, *, timeout=None, **_kw):
        assert timeout is not None and timeout > 0, "the engine's answer must be bounded"
        self.limits.append(float(timeout))
        if self.start_s is None or timeout < self.start_s:
            return procs.Result(returncode=-9, stdout=b"", stderr=b"", timed_out=True, timeout=timeout)
        self.start_s = 0.0
        return procs.Result(returncode=0, stdout=b"linux\n", stderr=b"")


@pytest.fixture
def starting(monkeypatch):
    """Docker alone is found, through the stand-in; the remembered answer is
    dropped before and after."""

    def make(start_s: "float | None") -> _StartingEngine:
        eng = _StartingEngine(start_s)
        monkeypatch.setattr(R.shutil, "which", lambda n: "/opt/engine/docker" if n == "docker" else None)
        monkeypatch.setattr(R.procs, "run", eng.run)
        return eng

    R.forget_status()
    yield make
    R.forget_status()


def test_an_engine_that_is_still_starting_gets_time_to_answer_the_first_time_it_is_asked(starting):
    """The Linux release's own runner: its Docker and its Podman were each
    still starting when the sealed room's check first asked them, and each
    "did not answer within 8 seconds" (Linux release 46416518454, v1.623.0;
    the rerun of the job, on a fresh runner, answered in time). A PC that has
    just started is the same. The FIRST ask of an engine in this run of the
    app gets ``FIRST_PROBE_TIMEOUT_S``; once an ask of it has ended, it gets
    ``PROBE_TIMEOUT_S`` as before. Nothing waits without a limit."""
    eng = starting(start_s=12.0)
    st = R.status(refresh=True)
    assert st.ready and st.engine is not None and st.engine.label == "Docker", st
    assert eng.limits == [R.FIRST_PROBE_TIMEOUT_S] == [30.0]
    # Up now: every later ask has the usual limit (and is answered at once).
    assert R.status(refresh=True).ready
    assert eng.limits == [30.0, R.PROBE_TIMEOUT_S] == [30.0, 8.0]


def test_an_engine_that_never_answers_says_the_limit_it_had_and_is_not_given_the_long_one_again(starting):
    eng = starting(start_s=None)
    st = R.status(refresh=True)
    assert not st.ready
    assert st.reason == "Docker did not answer within 30 seconds, so the sealed room cannot start."
    st = R.status(refresh=True)
    assert st.reason == "Docker did not answer within 8 seconds, so the sealed room cannot start."
    assert eng.limits == [30.0, 8.0]
    # "Check again" (the remembered answer dropped) asks it as for the first time.
    R.forget_status()
    assert R.status(refresh=True).reason.startswith("Docker did not answer within 30 seconds")
    assert eng.limits == [30.0, 8.0, 30.0]


#: H-39: where the live tests get their small public images, in order. A
#: copy already on this computer is used first (nothing downloaded); then
#: Docker Hub; then Google's cache of Docker Hub's official images
#: (``mirror.gcr.io``), which serves the same images when Docker Hub refuses
#: (Linux run 49895630807: "failed to fetch oauth token" from Docker Hub).
IMAGE_SOURCES = ("", "mirror.gcr.io/library/")


def _ready_image(name: str, *, present=None, pull=None, skip=None) -> "tuple[str, bool]":
    """``(image, downloaded here)`` for ``name`` (``alpine:3.20``): a copy
    on this computer from any source first, else the first source that
    downloads it. When EVERY source refuses, the test is SKIPPED and says
    each source's answer (in the log, and on the run's summary page where
    there is one), never passed: the room's own proofs were not run."""
    present = present or R.image_present
    pull = pull or R.pull
    images = [prefix + name for prefix in IMAGE_SOURCES]
    for image in images:
        if present(image):
            return image, False
    refused: list[str] = []
    for image in images:
        try:
            pull(image)
        except R.RoomRefused as exc:
            refused.append(str(exc))
            continue
        return image, True
    reason = (f"NOT RUN: no copy of {name} on this computer and no source gave one, so the sealed room's "
              f"live proofs were not run: " + " | ".join(refused))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"**{reason}**\n")
    (skip or pytest.skip)(reason)
    raise AssertionError("unreachable: the skip did not stop the test")


def _remove_image(image: str) -> None:
    import subprocess

    subprocess.run([*R._engine().cmd, "image", "rm", image], capture_output=True, timeout=120)  # noqa: SLF001


def test_a_live_image_comes_from_this_computer_first_then_each_source_and_otherwise_says_why(
        tmp_path, monkeypatch):
    """Runs everywhere (no engine: stand-ins for "on this computer" and
    "download")."""
    pulled: list[str] = []

    class NotRun(Exception):
        pass

    def not_run(reason):  # a skip HERE would hide a broken helper: it fails instead
        raise NotRun(reason)

    def refuse(image):
        pulled.append(image)
        raise R.RoomRefused(f"{image} could not be downloaded (the registry said no).")

    # A copy here, from the second source: used, nothing downloaded.
    got = _ready_image("alpine:3.20", present=lambda i: i == "mirror.gcr.io/library/alpine:3.20", pull=refuse,
                       skip=not_run)
    assert got == ("mirror.gcr.io/library/alpine:3.20", False) and pulled == []
    # Docker Hub refuses, the cache gives it.
    pulled.clear()
    got = _ready_image("alpine:3.20", present=lambda i: False,
                       pull=lambda i: refuse(i) if i == "alpine:3.20" else pulled.append(i), skip=not_run)
    assert got == ("mirror.gcr.io/library/alpine:3.20", True)
    assert pulled == ["alpine:3.20", "mirror.gcr.io/library/alpine:3.20"]
    # Every source refuses: skipped, saying each answer, also on the summary page.
    pulled.clear()
    page = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    with pytest.raises(NotRun) as said:
        _ready_image("alpine:3.20", present=lambda i: False, pull=refuse, skip=not_run)
    assert pulled == ["alpine:3.20", "mirror.gcr.io/library/alpine:3.20"]
    words = str(said.value)
    assert words.startswith("NOT RUN: no copy of alpine:3.20") and words.count("could not be downloaded") == 2
    assert "NOT RUN: no copy of alpine:3.20" in page.read_text(encoding="utf-8")


def test_the_five_proofs_with_a_real_engine():
    # Review (29-a): only on an explicit opt-in — the release step's
    # IJ_ROOM_LIVE_REQUIRED=1, or IJ_ROOM_LIVE=1 by hand — never because an
    # engine happens to be running (on the owner's PC, Docker Desktop).
    required = os.environ.get("IJ_ROOM_LIVE_REQUIRED") == "1"
    if not required and os.environ.get("IJ_ROOM_LIVE") != "1":
        pytest.skip("the real-engine room check runs only when asked for (IJ_ROOM_LIVE=1)")
    st = _engine_ready()
    if not st.ready:
        if required:
            pytest.fail(f"no engine where one is required: {st.reason}")
        pytest.skip(f"no Linux-container engine here: {st.reason}")
    image, pulled = _ready_image(R.CHECK_IMAGE)
    try:
        out = R.self_check(image=image, allow_pull=False)
    finally:
        if pulled:
            _remove_image(image)
    assert out.get("ok") is True, out
    proofs = out["proofs"]
    assert proofs == {
        "inside_file_visible": True,
        "outside_file_not_visible": True,
        "home_not_visible": True,
        "no_network": True,
        "stop_kills": True,
        "nothing_left": True,
    }, out


#: A small public image with python3 in it: the page's server, and the relay
#: the door uses first (``room_door.RELAY_PY``).
DOOR_IMAGE = "python:3.12-alpine"


def _wait_for(check, what: str, limit_s: float = 60.0):
    import time

    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.2)
    pytest.fail(f"{what} never happened within {limit_s:.0f} s")


def test_the_page_door_carries_a_page_with_a_real_engine(tmp_path):
    """29-b (review 2): a page served IN a real sealed room reaches this PC
    through its page door (the engine's ``exec`` relay), from a server bound
    to 127.0.0.1 and from one bound to ::1 only; the room still reaches
    nothing outside. Same opt-in as the five proofs above."""
    import secrets
    import subprocess
    import urllib.request

    required = os.environ.get("IJ_ROOM_LIVE_REQUIRED") == "1"
    if not required and os.environ.get("IJ_ROOM_LIVE") != "1":
        pytest.skip("the real-engine room check runs only when asked for (IJ_ROOM_LIVE=1)")
    st = _engine_ready()
    if not st.ready:
        if required:
            pytest.fail(f"no engine where one is required: {st.reason}")
        pytest.skip(f"no Linux-container engine here: {st.reason}")
    image, pulled = _ready_image(DOOR_IMAGE)
    token = secrets.token_hex(6)
    repo, folder = tmp_path / "repo", tmp_path / "folder"
    repo.mkdir()
    (repo / "index.html").write_text(f"page-{token}\n", encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=str(tmp_path), check=True, capture_output=True)

    git("init", "-q", "-b", "main", str(repo))
    git("-C", str(repo), "add", "-A")
    git("-C", str(repo), "-c", "user.email=door@check", "-c", "user.name=door check", "commit", "-q", "-m", "door")
    git("-C", str(repo), "worktree", "add", "-q", "-b", "door", str(folder))
    room = R.Room(f"door-{token}", home=tmp_path / "home", worktree=str(folder), branch="door",
                  image=image, deps=[], ports=[8000, 8001])
    servers: list = []
    try:
        room.start()
        has_v6 = bool(room.run("cat /proc/net/if_inet6", cwd=folder, timeout=30).stdout.strip())
        binds = {8000: "127.0.0.1", **({8001: "::1"} if has_v6 else {})}
        for port, host in binds.items():
            argv = room.program_argv(f"exec python3 -m http.server {port} --bind {host}", cwd=folder,
                                     token=f"door-{port}-{token}")
            servers.append(procs.spawn(argv, shell=False, env=R.engine_env(), stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        _wait_for(lambda: set(binds) <= room.listening(), "the servers in the room listening")
        door = room.door()
        assert set(door) == {8000, 8001}, door
        for port, host in binds.items():
            got = urllib.request.urlopen(f"http://127.0.0.1:{door[port]}/index.html", timeout=30).read()
            assert got == f"page-{token}\n".encode(), (port, host, got)
        if not has_v6:
            print("this engine's rooms have no ::1: the ::1 case cannot arise here")
        # The room still has no way out: only the loopback, and no address answers.
        assert room.run("ls /sys/class/net", cwd=folder, timeout=30).stdout.split() == ["lo"]
        out = room.run("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 80), timeout=5)\"",
                       cwd=folder, timeout=60)
        assert out.returncode != 0, out
    finally:
        for proc in servers:
            try:
                procs.kill_tree(proc)
            except Exception:  # noqa: BLE001
                pass
        room.remove()
        if pulled:
            _remove_image(image)
