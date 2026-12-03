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
    out = R.self_check(image=R.CHECK_IMAGE, allow_pull=True)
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
