"""Next leaps 23-c review 7 — EVERY LOOK AT THE COUNCIL'S STATE IS UNDER THE
LOCK OR CLAIM ITS WRITE IS UNDER.

A Build › Code session's council writes its ``council`` line (the only place
its card is drawn from) as Start's LAST step, under the session's claim
(``CLAIM_START``), and then lets the claim go. Each place that reads the
council's state and then acts on it now reads it under the same claim or lock
that the writer of that state holds:

* **Rewind to here** (``hosted/branching.rewind``) takes the session's claim
  BEFORE it reads the history it cuts. A Start that ends right before that
  claim has its line in the read: refused while the council works
  (``COUNCIL_WORKING``) and while its attempt is in its folder
  (``REWIND_ATTEMPTS``), the line, the hidden session and the folder kept;
  while the council's Start holds the session the rewind is refused in its
  claim's words;
* **Branch from here** (``branching.fork``): the same, and the branch holds
  the council's notice;
* **Discard all and Keep while the rewind reads the card**: both refused,
  "This session is being rewound right now", and the rewind then sees the
  attempt still in its folder; Discard all from Chat › Code's own door on the
  hidden session is refused (only the Build › Code route reads the claim);
* **Start** reads the session AGAIN once it holds it: an archive that ended
  between its first read and its claim refuses it, nothing started, the card
  still good;
* **the start-up tidy** (``council_hosts.sweep_orphans``) looks at a hidden
  session's card and drops it inside that session's git lock (the lock Keep,
  Discard all and the delete move its folders under): it waits while that
  lock is held, and tidies it once the lock is free.

Each "Start that ends right before the claim" is Start's own last step, the
REAL ``council_hosts.write_event``, run at the moment the claim is taken.
Every route, claim, rewind, branch and service is the real one; the coding
tools are the 23-a stand-ins (``hang`` keeps one replying until it is
stopped). No real coding tool or model is started; every wait is bounded.
"""

from __future__ import annotations

import asyncio
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.routes import build as RB
from iron_jarvis.daemon.routes import build_git as BG
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import sessions as S
from iron_jarvis.hosted import branching as BR
from iron_jarvis.hosted import store
from iron_jarvis.hosted import words as W
from iron_jarvis.hosted.service import HostedService
from tests.test_build_attempts_v1397 import World, failing_script, wire_models
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_review5_v1 import a_council_with_its_card, attempt_folders, real_service, start
from tests.test_council_build_code_review6_v1 import (  # noqa: F401 — claude_home is a fixture
    CODEX,
    as_claude,
    claude_home,
    lines_of,
    rewound_copies,
)
from tests.test_council_build_code_v1 import TASK, card_when_done, codex_session, council_lines, host_tools, until
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    _isolated,
    app,
    enable,
    fake,
    repo,
    say_yes_to_the_check,
)

pytestmark = [pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed"),
              pytest.mark.timeout(600)]

#: A FAILURE bound for a press made from inside a worker thread.
PRESS_S = 60.0


def run_now(coro: Any) -> Any:
    """A coroutine that awaits nothing, run to its end here: Start's own last
    step (``council_hosts.write_event``) on a session whose live record is
    already there, where it only appends the line."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    coro.close()
    raise AssertionError("Start's last step waited")


def take_the_line_out(app, svc: Any, sid: str) -> dict:
    """The log as it was BEFORE Start's last step: its ``council`` line out
    (returned). The service's live record of the session goes first, so the
    next press reads the file afresh."""
    home = app.state.platform.config.home
    old = svc.live.pop(sid, None)
    if old is not None:
        old.log.close()
    [line] = lines_of(app, sid)
    BR._write_events(home, sid, [e for e in BR._log_events(home, sid) if e.get("type") != H.EVENT], 0)
    assert lines_of(app, sid) == []
    return line


def the_start_ends_right_before(real: HostedService, monkeypatch, sid: str, claim: str, line: dict) -> dict:
    """The council's Start ends (writes its line and lets its claim go) at
    the moment ``claim`` is taken on the session: the line goes through the
    REAL ``write_event`` right before the REAL ``_claim``."""
    seen: dict[str, Any] = {}

    def claim_after_the_start(live: Any, what: str) -> None:
        if what == claim and "written" not in seen:
            record = {"thread": line["thread"], "turn": line["turn"], "task": line.get("task") or TASK}
            seen["written"] = run_now(H.write_event(real, sid, record))
        return HostedService._claim(real, live, what)

    monkeypatch.setattr(real, "_claim", claim_after_the_start)
    return seen


# --------------------------------------------------------------------------- #
# Rewind to here, and Branch from here
# --------------------------------------------------------------------------- #


async def test_a_start_that_ends_right_before_the_rewinds_claim_is_seen_and_nothing_changes(
    app, fake, repo, monkeypatch, claude_home,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    stand_in = host_tools(app, SCRIPTS, hang=("codex",))
    row = codex_session(app, stand_in, repo)
    engine = app.state.platform.engine
    sid = row.id
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": CODEX})
    assert status == 200, card
    status, started = await start(app, sid, card["plan_id"])
    assert status == 200, started
    host_id, turn = started["thread"], started["turn"]
    await until(lambda: len(stand_in.turns) == 1)
    [folder] = [Path(c["folder"]) for c in stand_in.created]
    at = as_claude(app, stand_in, sid, claude_home)
    real = HostedService(app.state.platform)

    async def rewind_refused(words: str) -> None:
        # The REAL route, rewind and service (the council keeps running on
        # the stand-in tools meanwhile).
        app.state.platform.hosted = real
        try:
            status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
        finally:
            app.state.platform.hosted = stand_in
        assert (status, body.get("detail")) == (409, words), body
        # The line (written once), the hidden session and the copy are kept;
        # not even the log's copy was taken, and the claim is let go.
        assert len(lines_of(app, sid)) == 1 and rewound_copies(app, sid) == []
        assert S.get_row(engine, host_id) is not None and folder.is_dir()
        assert real.live[sid].claim == ""

    # The council works: its Start ends right before the rewind's claim.
    line = take_the_line_out(app, stand_in, sid)
    seen = the_start_ends_right_before(real, monkeypatch, sid, BR.CLAIM_REWIND, line)
    await rewind_refused(H.COUNCIL_WORKING.format(nothing=H.NOTHING_CHANGED_TAIL))
    assert seen == {"written": True}
    assert RB._running_turn(stand_in, host_id) == turn, "the council still works"
    status, _ = await asgi(app, "POST", f"/chat/turns/{turn}/stop", {})
    assert status == 200
    await card_when_done(app, sid, host_id, turn)

    # Ended, its attempt still in its folder: the same Start, the same moment.
    line = take_the_line_out(app, real, sid)
    seen = the_start_ends_right_before(real, monkeypatch, sid, BR.CLAIM_REWIND, line)
    await rewind_refused(H.REWIND_ATTEMPTS.format(names="Codex"))
    assert seen == {"written": True}

    # While the council's Start holds the session, the rewind says so.
    real.live[sid].claim = H.CLAIM_START
    app.state.platform.hosted = real
    try:
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
    finally:
        app.state.platform.hosted = stand_in
    assert (status, body.get("detail")) == (409, W.CLAIMED.format(what=H.CLAIM_START)), body
    assert real.live[sid].claim == H.CLAIM_START and len(lines_of(app, sid)) == 1
    real.live[sid].claim = ""


async def test_a_branch_made_as_a_start_ends_holds_the_councils_notice(app, fake, repo, monkeypatch, claude_home):
    stand_in, row, started, _card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    sid = row.id
    as_claude(app, stand_in, sid, claude_home)
    line = take_the_line_out(app, stand_in, sid)
    real = real_service(app)
    seen = the_start_ends_right_before(real, monkeypatch, sid, "being branched", line)
    status, out = await asgi(app, "POST", f"/build/app/sessions/{sid}/fork", {})
    assert status == 201, out
    assert seen == {"written": True}
    events = BR._log_events(app.state.platform.config.home, out["session"]["id"])
    assert [e for e in events if e.get("type") == H.EVENT] == []
    assert [e["text"] for e in events if e.get("type") == "notice" and e.get("text") == H.BRANCHED] == [
        H.BRANCHED]
    # The original holds the line, and its card is read there.
    [kept] = lines_of(app, sid)
    assert (kept["thread"], kept["turn"]) == (started["thread"], started["turn"])
    assert real.live[sid].claim == ""


# --------------------------------------------------------------------------- #
# Discard all and Keep while the rewind reads the card
# --------------------------------------------------------------------------- #


async def test_discard_all_and_keep_pressed_while_the_rewind_reads_the_card_are_refused_and_nothing_changes(
    app, fake, repo, monkeypatch, claude_home,
):
    stand_in, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    engine = app.state.platform.engine
    sid, host_id, turn = row.id, started["thread"], started["turn"]
    [(_label, folder, _branch)] = attempt_folders(card)
    at = as_claude(app, stand_in, sid, claude_home)
    real = real_service(app)
    loop = asyncio.get_running_loop()
    pressed: dict[str, tuple[int, Any]] = {}
    real_left = H._attempts_left

    def presses_in_the_gap(engine_: Any, sid_: str, councils: Any) -> str:
        # The rewind has looked at the council's busy state and now reads
        # its card (a worker thread): Discard all and Keep are pressed here.
        for path, payload in (("discard", {}), ("keep", {"attempt": "try1"})):
            fut = asyncio.run_coroutine_threadsafe(
                asgi(app, "POST", f"/build/app/sessions/{sid}/council/{path}",
                     {"thread": host_id, "turn_id": turn, **payload}), loop)
            pressed[path] = fut.result(timeout=PRESS_S)
        return real_left(engine_, sid_, councils)

    monkeypatch.setattr(H, "_attempts_left", presses_in_the_gap)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
    rewound = H.HELD.format(what=BR.CLAIM_REWIND, nothing=H.NOTHING_CHANGED_TAIL)
    assert pressed["discard"] == (409, {"detail": rewound}), pressed
    assert pressed["keep"] == (409, {"detail": rewound}), pressed
    assert (status, body.get("detail")) == (409, H.REWIND_ATTEMPTS.format(names="Codex")), body
    assert folder.is_dir() and len(lines_of(app, sid)) == 1 and S.get_row(engine, host_id) is not None
    assert real.live[sid].claim == "" and host_id not in RB._STARTING and host_id not in BG._GIT_ACTING

    # Chat › Code's own door on the hidden session never discards its card.
    status, body = await asgi(app, "POST", f"/build/sessions/{host_id}/attempts/discard", {"turn_id": turn})
    assert (status, body.get("detail")) == (409, H.DISCARD_FROM_ITS_SESSION), body
    assert folder.is_dir()

    # Nothing holds the session now: Discard all goes, and then the rewind.
    monkeypatch.setattr(H, "_attempts_left", real_left)
    status, out = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/discard",
                             {"thread": host_id, "turn_id": turn})
    assert status == 200 and out["discarded"] == ["try1"], out
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
    assert status == 200, body
    assert lines_of(app, sid) == []


# --------------------------------------------------------------------------- #
# Start reads the session again once it holds it
# --------------------------------------------------------------------------- #


async def test_a_start_after_an_archive_that_ended_before_its_claim_is_refused_and_nothing_starts(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    row = codex_session(app, svc, repo)
    engine = app.state.platform.engine
    sid = row.id
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": CODEX})
    assert status == 200, card
    first_read = svc._row
    reads: list[str] = []

    async def read_then_archived(sid_: str) -> Any:
        got = await first_read(sid_)
        reads.append(sid_)
        if len(reads) == 1:
            # The archive ends (its claim let go) right after Start's first
            # read and before Start's claim.
            await asyncio.to_thread(store.update, engine, sid_, archived_at=utcnow())
        return got

    monkeypatch.setattr(svc, "_row", read_then_archived)
    status, body = await start(app, sid, card["plan_id"])
    assert (status, body.get("detail")) == (409, H.ARCHIVED), body
    assert len(reads) == 2, "Start did not read the session again once it held it"
    # Nothing started: no line, no copy, no tool seat; the claim is let go
    # and the card is still good.
    assert council_lines(svc, sid) == [] and not svc.created and not svc.turns
    assert svc.live[sid].claim == "" and card["plan_id"] in C._PLANS
    assert not [h for h in H._find(engine, sid, archived=True) if h.id in RB._STARTING]


# --------------------------------------------------------------------------- #
# the start-up tidy and the hidden session's git lock
# --------------------------------------------------------------------------- #


async def test_the_start_up_tidy_waits_for_the_hidden_sessions_git_lock(app, repo, monkeypatch):
    platform = app.state.platform
    engine = platform.engine
    svc = host_tools(app)
    row = codex_session(app, svc, repo)
    host_id = (await asyncio.to_thread(H.host_for, engine, row)).id
    store.delete(engine, row.id)  # the daemon stopped right after the delete took the row
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.2)
    with BG._GIT_LOCKS_GUARD:
        lock = BG._GIT_LOCKS.setdefault(host_id, threading.Lock())
    assert lock.acquire(timeout=5)  # Keep, Discard all or the delete moving its folders
    try:
        assert await asyncio.to_thread(H.sweep_orphans, platform) == 0
        assert S.get_row(engine, host_id) is not None
    finally:
        lock.release()
    assert await asyncio.to_thread(H.sweep_orphans, platform) == 1
    assert S.get_row(engine, host_id) is None
