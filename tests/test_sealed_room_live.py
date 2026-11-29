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

from iron_jarvis.sandbox import room as R


def _engine_ready() -> "R.Status":
    R.forget_status()
    return R.status(refresh=True)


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
