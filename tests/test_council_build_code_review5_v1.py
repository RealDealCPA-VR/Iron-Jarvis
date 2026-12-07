"""Next leaps 23-c review 5 — THE COUNCIL'S COPIES AND THE FOLDER'S OTHER
WRITERS, AND A BUILD › CODE SESSION DELETED WITH ITS COUNCIL
(``harness/council_hosts``: ``copy_locked``, ``chat_code_busy_words``,
``hold_for_delete``, ``clear_for_delete``, ``drop_hosts``).

Two Build › Code sessions work in ONE folder. The council asked from the
second makes its copies of that folder. Every writer of a Build › Code
session's folder writes under the folder's lock
(``hosted/checkpoints.folder_locked``): the first session's rewind, its
Changes-pane revert, its git actions and its council's Keep. So:

* the council's Start makes its copies INSIDE that lock, and reads the
  folder's busy rule again there: a rewind or a revert of the other session
  that is writing is waited for, and the copies are made from the folder as
  it left it; a reply that started while Start waited is seen inside the
  lock and Start refuses, nothing copied, the card kept; a lock still held
  after its whole wait is said in the folder's words;
* the other session's council host counts while it is HELD (its Keep
  landing): Start refuses at once in words; its council that only runs does
  not count, and a session's own host never counts for it;
* deleting a Build › Code session (the REAL ``HostedService.delete`` through
  the REAL route) takes every attempt folder of its councils to the trash,
  their branches kept, and its hidden host with it; it is refused while the
  council works, keeps or discards, and an attempt folder that cannot move
  refuses it with nothing deleted. Archive keeps the card: unarchive brings
  it back and Keep still lands.

The writes are held INSIDE their routes' locks by wrapping the innermost
write (``checkpoints.restore``, ``panes.revert_file``,
``session_git.folder_commit``, ``attempts.keep``); everything around them —
the routes, their locks, the claims, the council's start — is the real one.
Real git in a scratch repository; the coding tools are the 23-a stand-ins.
"""

from __future__ import annotations

import asyncio
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.routes import build as RB
from iron_jarvis.daemon.routes import build_git as BG
from iron_jarvis.daemon.routes.build_app_branch import FOLDER_BUSY
from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import sessions as S
from iron_jarvis.hosted import branching as BR
from iron_jarvis.hosted import checkpoints as CK
from iron_jarvis.hosted import panes as PN
from iron_jarvis.hosted import session_git as SG
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import make
from iron_jarvis.hosted.service import HostedService
from tests.test_build_attempts_v1397 import World, failing_script, wire_models
from tests.test_build_git_v1375 import git
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_v1 import (
    TASK,
    StandInHost,
    card_when_done,
    codex_session,
    council_lines,
    head_of,
    hold_reply,
    host_tools,
    let_go,
    until,
)
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    SEATS,
    _isolated,
    app,
    enable,
    fake,
    repo,
    say_yes_to_the_check,
)

pytestmark = [pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed"),
              pytest.mark.timeout(600)]

#: One Jarvis seat (the scripted model): the second session's council.
GLM = [{"provider": "ollama", "model": "glm-local"}]
#: A FAILURE bound for an answer, never a speed claim.
ANSWER_S = 60.0


class StandInWriters(StandInHost):
    """The stand-in Build › Code service, plus the two calls a rewind's
    route makes on it: the tool's own transcript (none) and the session's
    notice line."""

    async def _with_transcript(self, row: Any, live: Any, events: list, cut: bool = False) -> list:
        return events

    def _emit(self, live: Any, event: dict) -> None:
        live.log.append(event)


def writers(app) -> StandInWriters:
    svc = StandInWriters(app, SCRIPTS)
    app.state.platform.hosted = svc
    return svc


class HeldWrite:
    """``module.name`` — a writer's own write, run INSIDE its route's locks —
    held on its next call once :meth:`arm` ed, until :meth:`let_go`.
    ``writing`` is set from that call's start until it has written. ``do``
    replaces the write (else the real one runs)."""

    def __init__(self, monkeypatch, module: Any, name: str, do: Any = None) -> None:
        self.inside, self.go, self.writing = threading.Event(), threading.Event(), threading.Event()
        self.armed = False
        real = getattr(module, name)

        def held(*a: Any, **k: Any) -> Any:
            mine = self.armed
            self.armed = False
            if mine:
                self.writing.set()
                self.inside.set()
                self.go.wait(ANSWER_S * 2)
            try:
                return (do or real)(*a, **k)
            finally:
                if mine:
                    self.writing.clear()

        monkeypatch.setattr(module, name, held)

    def arm(self) -> None:
        self.inside.clear()
        self.go.clear()
        self.armed = True

    def let_go(self) -> None:
        self.go.set()


class Copies:
    """Each time the council's copies are made (``attempts.make_worktrees``):
    whether the held write was still writing then, and the start point they
    were made from; and whether a start came to the folder's lock while the
    held write held it."""

    def __init__(self, monkeypatch, held: HeldWrite) -> None:
        self.seen: list[bool] = []
        self.starts: list[Any] = []
        self.waited = threading.Event()
        real_make = A.make_worktrees
        real_lock = CK.folder_locked

        def make_worktrees(start: Any, *a: Any, **k: Any) -> Any:
            self.seen.append(held.writing.is_set())
            self.starts.append(start)
            return real_make(start, *a, **k)

        def folder_locked(folder: str, fn: Any) -> Any:
            if held.writing.is_set():
                self.waited.set()
            return real_lock(folder, fn)

        monkeypatch.setattr(A, "make_worktrees", make_worktrees)
        monkeypatch.setattr(CK, "folder_locked", folder_locked)


async def two_sessions(app, monkeypatch, repo: Path) -> tuple[StandInWriters, Any, Any, dict]:
    """ONE (the writer) and TWO (asks the council: its start card read) on
    Codex in ``repo``."""
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = writers(app)
    one = codex_session(app, svc, repo)
    two = codex_session(app, svc, repo)
    status, card = await asgi(app, "POST", f"/build/app/sessions/{two.id}/council/plan", {"task": TASK, "seats": GLM})
    assert status == 200, card
    return svc, one, two, card


def start(app, sid: str, plan_id: str):
    return asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": plan_id})


async def while_held(app, held: HeldWrite, copies: Copies, write: Any, sid: str, plan_id: str,
                     meanwhile: Any = None) -> tuple[tuple[int, Any], tuple[int, Any]]:
    """ONE's write (``write``, a route call) is held inside its locks; TWO's
    Start is pressed; once TWO has come to the folder's lock (or has made
    copies, or answered), ``meanwhile`` runs; then ONE's write is let go.
    ``(ONE's answer, TWO's answer)``."""
    held.arm()
    first = asyncio.ensure_future(write)
    second: "asyncio.Future | None" = None
    try:
        await until(held.inside.is_set, ANSWER_S)
        second = asyncio.ensure_future(start(app, sid, plan_id))
        await until(lambda: copies.waited.is_set() or bool(copies.seen) or second.done(), ANSWER_S)
        if meanwhile is not None:
            await meanwhile()
    finally:
        held.let_go()
    one = await asyncio.wait_for(first, ANSWER_S)
    assert second is not None
    two = await asyncio.wait_for(second, ANSWER_S)
    return one, two


def shown_in(sha: str, rel: str, repo: Path) -> str:
    """``rel`` as the commit ``sha`` holds it (the git helper strips the end)."""
    return git("show", f"{sha}:{rel}", cwd=repo).replace("\r\n", "\n").strip()


# --------------------------------------------------------------------------- #
# the folder's other writers: the copies wait for them, under the folder's lock
# --------------------------------------------------------------------------- #


async def test_a_rewind_of_another_session_writing_is_waited_for_and_the_copies_are_made_after_it(
    app, fake, repo, monkeypatch,
):
    svc, one, two, card = await two_sessions(app, monkeypatch, repo)
    [at] = [e["at"] for e in svc.live[one.id].log.mine if e.get("type") == "user"]

    def restore(home: Any, sid: str, row: Any, turn: str, expect: str = "") -> dict[str, Any]:
        (repo / "rewound.txt").write_text("the folder as the rewind left it\n", encoding="utf-8", newline="\n")
        return {"words": "Put back 1 file.", "back": 1, "before": ""}

    held = HeldWrite(monkeypatch, CK, "restore", do=restore)
    copies = Copies(monkeypatch, held)
    rewind = asgi(app, "POST", f"/build/app/sessions/{one.id}/rewind/files", {"to": at, "expect": "seen"})
    (s1, b1), (s2, b2) = await while_held(app, held, copies, rewind, two.id, card["plan_id"])
    assert s1 == 200, b1
    # TWO's Start waited at the folder's lock while ONE's rewind wrote, and
    # made its copies once the rewind had written: from the folder as it left it.
    assert copies.waited.is_set()
    assert copies.seen == [False], "the copies were made while the rewind was writing"
    assert s2 == 200, b2
    assert shown_in(copies.starts[0].sha, "rewound.txt", repo) == "the folder as the rewind left it"
    assert len(council_lines(svc, two.id)) == 1
    await card_when_done(app, two.id, b2["thread"], b2["turn"])


async def test_a_changes_pane_revert_of_another_session_is_waited_for_and_a_lock_held_too_long_is_said(
    app, fake, repo, monkeypatch,
):
    svc, one, two, card = await two_sessions(app, monkeypatch, repo)
    first = head_of(repo)

    def revert_file(*_a: Any, **_k: Any) -> dict[str, Any]:
        (repo / "reverted.txt").write_text("put back by the Changes pane\n", encoding="utf-8", newline="\n")
        return {"rel": "reverted.txt", "moved_to": ""}

    held = HeldWrite(monkeypatch, PN, "revert_file", do=revert_file)
    copies = Copies(monkeypatch, held)

    def revert():
        return asgi(app, "POST", f"/build/app/sessions/{one.id}/changes/revert", {"path": "reverted.txt"})

    # The folder's lock held past its whole wait: said in the folder's words
    # (never "this session's branch"), nothing copied, the card kept.
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    held.arm()
    pending = asyncio.ensure_future(revert())
    try:
        await until(held.inside.is_set, ANSWER_S)
        status, body = await asyncio.wait_for(start(app, two.id, card["plan_id"]), ANSWER_S)
        assert (status, body.get("detail")) == (409, f"{FOLDER_BUSY} {H.NOTHING_STARTED}"), body
        assert copies.seen == [] and card["plan_id"] in C._PLANS
        assert council_lines(svc, two.id) == [] and svc.live[two.id].claim == ""
        assert git("status", "--porcelain", cwd=repo) == "" and head_of(repo) == first
    finally:
        held.let_go()
    status, body = await asyncio.wait_for(pending, ANSWER_S)
    assert status == 200, body
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 120.0)
    (repo / "reverted.txt").unlink()

    # Within the wait: TWO's Start waits for the revert, then copies after it.
    (s1, b1), (s2, b2) = await while_held(app, held, copies, revert(), two.id, card["plan_id"])
    assert s1 == 200, b1
    assert copies.waited.is_set() and copies.seen == [False]
    assert s2 == 200, b2
    assert shown_in(copies.starts[0].sha, "reverted.txt", repo) == "put back by the Changes pane"
    await card_when_done(app, two.id, b2["thread"], b2["turn"])


async def test_a_git_action_of_another_session_is_waited_for_and_a_reply_started_meanwhile_is_seen_inside_the_lock(
    app, fake, repo, monkeypatch,
):
    svc, one, two, card = await two_sessions(app, monkeypatch, repo)
    engine = app.state.platform.engine
    (repo / "notes.txt").write_text("ONE's notes\n", encoding="utf-8", newline="\n")
    held = HeldWrite(monkeypatch, SG, "folder_commit")
    copies = Copies(monkeypatch, held)
    jarvis = await asyncio.to_thread(S.create, engine, str(repo), "Jarvis in the shop", {})
    gates: list[asyncio.Event] = []

    async def a_reply_starts() -> None:
        # While TWO waits at the folder's lock, a Chat › Code reply starts there.
        _lg, gate = hold_reply(app, jarvis.id, "t-jarvis-meanwhile")
        gates.append(gate)

    commit = asgi(app, "POST", f"/build/app/sessions/{one.id}/git/commit",
                  {"message": "ONE's notes", "paths": ["notes.txt"]})
    try:
        (s1, b1), (s2, b2) = await while_held(app, held, copies, commit, two.id, card["plan_id"],
                                              meanwhile=a_reply_starts)
    finally:
        await let_go(*gates)
    assert s1 == 200, b1
    committed = head_of(repo)
    assert git("log", "-1", "--format=%s", cwd=repo) == "ONE's notes"
    assert copies.waited.is_set()
    # Inside the lock TWO read the folder's rule again: the reply is seen,
    # nothing was copied, the card stays good, nothing written.
    assert (s2, b2.get("detail")) == (409, f"{BR.OTHER_SESSION} {H.NOTHING_STARTED}"), b2
    assert copies.seen == []
    assert card["plan_id"] in C._PLANS, "the card stays good"
    assert council_lines(svc, two.id) == [] and svc.live[two.id].claim == ""
    host = H._find(engine, two.id)[0]
    assert not S._messages(S.get_row(engine, host.id)), "nothing was sent to the host"
    assert git("status", "--porcelain", cwd=repo) == "" and head_of(repo) == committed
    await until(lambda: jarvis.id not in {lg.thread_id for lg in app.state.platform.turn_logs.running()})
    # Nothing works there any more: the same card starts now.
    status, body = await start(app, two.id, card["plan_id"])
    assert status == 200, body
    await card_when_done(app, two.id, body["thread"], body["turn"])


async def test_another_sessions_council_keep_landing_refuses_the_start_at_once(app, fake, repo, monkeypatch):
    svc, one, two, card = await two_sessions(app, monkeypatch, repo)
    say_yes_to_the_check(app, repo)
    engine = app.state.platform.engine
    first = head_of(repo)
    # ONE's own council ends with its card.
    status, mine = await asgi(app, "POST", f"/build/app/sessions/{one.id}/council/plan",
                              {"task": TASK, "seats": [{"tool": "codex"}]})
    assert status == 200, mine
    status, started = await start(app, one.id, mine["plan_id"])
    assert status == 200, started
    got = await card_when_done(app, one.id, started["thread"], started["turn"])
    assert got["card"]["items"][0]["proof"]["tests"] == "passed"

    held = HeldWrite(monkeypatch, A, "keep")
    copies = Copies(monkeypatch, held)
    held.arm()
    keep = asyncio.ensure_future(asgi(app, "POST", f"/build/app/sessions/{one.id}/council/keep",
                                      {"thread": started["thread"], "turn_id": started["turn"], "attempt": "try1"}))
    try:
        await until(held.inside.is_set, ANSWER_S)
        # ONE's Keep is landing (its host held): TWO's Start says so AT ONCE,
        # before the card is used and before anything is copied.
        status, body = await asyncio.wait_for(start(app, two.id, card["plan_id"]), ANSWER_S)
        assert (status, body.get("detail")) == (409, f"{H.OTHER_SESSION_BUSY} {H.NOTHING_STARTED}"), body
        assert copies.seen == [] and not copies.waited.is_set()
        assert card["plan_id"] in C._PLANS
        assert council_lines(svc, two.id) == [] and svc.live[two.id].claim == ""
        assert not S._messages(S.get_row(engine, H._find(engine, two.id)[0].id))
        assert git("status", "--porcelain", cwd=repo) == "" and head_of(repo) == first
    finally:
        held.let_go()
    status, kept = await asyncio.wait_for(keep, ANSWER_S)
    assert status == 200, kept
    assert (repo / "codex_notes.txt").exists()


async def test_another_sessions_council_counts_only_while_held_and_a_sessions_own_never(app, repo):
    """``chat_code_busy_words``: another Build › Code session's council host
    counts while it is HELD (Keep, its Start, Discard all, a delete), never
    while its council only runs (copies only); a session's OWN host never
    counts for that session."""
    svc = host_tools(app)
    engine = app.state.platform.engine
    one = codex_session(app, svc, repo)
    two = codex_session(app, svc, repo)
    host_one = await asyncio.to_thread(H.host_for, engine, one)
    host_two = await asyncio.to_thread(H.host_for, engine, two)
    council, gate = hold_reply(app, host_one.id, "t-council-one")
    try:
        assert await asyncio.to_thread(H.folder_busy, svc, two) == "", "a council that only runs works in copies"
        RB._STARTING.add(host_one.id)
        try:
            assert await asyncio.to_thread(H.folder_busy, svc, two) == H.OTHER_SESSION_BUSY
            assert await asyncio.to_thread(H.folder_busy, svc, one) == "", "its own host is never counted"
        finally:
            RB._STARTING.discard(host_one.id)
        RB._STARTING.add(host_two.id)
        try:
            assert await asyncio.to_thread(H.folder_busy, svc, two) == ""
            assert await asyncio.to_thread(H.folder_busy, svc, one) == H.OTHER_SESSION_BUSY
        finally:
            RB._STARTING.discard(host_two.id)
    finally:
        await let_go(gate)
    await until(lambda: council.status != "running")


# --------------------------------------------------------------------------- #
# a Build › Code session deleted with its council
# --------------------------------------------------------------------------- #


def real_service(app) -> HostedService:
    """The REAL Build › Code service from here on (its delete and archive)."""
    svc = HostedService(app.state.platform)
    app.state.platform.hosted = svc
    return svc


def attempt_folders(card: dict) -> list[tuple[str, Path, str]]:
    """``(label, folder, branch)`` of each attempt on the card."""
    out = []
    for it in card["items"]:
        facts = it.get("git") or {}
        out.append((str(it.get("label") or ""), Path(str(it.get("folder") or facts.get("worktree") or "")),
                    str(facts.get("branch") or "")))
    return out


async def a_council_with_its_card(app, monkeypatch, repo: Path, seats: list) -> tuple[StandInHost, Any, dict, dict]:
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    row = codex_session(app, svc, repo)
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, card
    status, started = await start(app, row.id, card["plan_id"])
    assert status == 200, started
    got = await card_when_done(app, row.id, started["thread"], started["turn"])
    return svc, row, started, got["card"]


async def test_deleting_a_build_code_session_takes_its_councils_copies_to_the_trash_and_its_host_with_it(
    app, fake, repo, monkeypatch,
):
    _svc, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, SEATS)
    engine = app.state.platform.engine
    sid, host_id = row.id, started["thread"]
    folders = attempt_folders(card)
    assert len(folders) == 3 and all(f.is_dir() and b for _l, f, b in folders)

    # While the delete holds the council's session, Keep and Discard all say
    # so in the council's words (and change nothing).
    hold = await H.hold_for_delete(app.state.platform, sid)
    try:
        for path, payload in (("keep", {"attempt": "try2"}), ("discard", {})):
            status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/{path}",
                                      {"thread": host_id, "turn_id": started["turn"], **payload})
            assert (status, body.get("detail")) == (
                409, H.HELD.format(what="being deleted", nothing=H.NOTHING_CHANGED_TAIL)), body
    finally:
        hold.release()
    assert all(f.is_dir() for _l, f, _b in folders)

    real_service(app)
    status, out = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
    assert status == 200 and out["deleted"] == sid, out
    assert store.get(engine, sid) is None
    # Every attempt's folder is in the trash, its branch kept; the hidden
    # session is gone with the session it served.
    trash = Path(app.state.platform.config.home) / "trash"
    for label, folder, branch in folders:
        assert not folder.exists(), f"the attempt on {label} was left beside the repository"
        assert list(trash.glob(f"*/worktree-{folder.name}")), f"the attempt on {label} is not in the trash"
        assert git("branch", "--list", branch, cwd=repo).strip(), f"the branch of {label} was not kept"
        assert str(folder) not in git("worktree", "list", cwd=repo)
    assert S.get_row(engine, host_id) is None
    assert H._find(engine, sid, archived=True) == []
    assert host_id not in RB._STARTING and host_id not in RB._DELETING
    # A card read after the delete makes no host for the session that is gone.
    with pytest.raises(H.HostRefused) as gone:
        await asyncio.to_thread(H.host_for, engine, row)
    assert str(gone.value) == H.GONE
    assert H._find(engine, sid, archived=True) == []


async def test_a_delete_while_the_council_works_or_lands_is_refused_and_nothing_is_deleted(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    stand_in = host_tools(app, SCRIPTS, hang=("codex",))
    row = codex_session(app, stand_in, repo)
    engine = app.state.platform.engine
    sid = row.id
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan",
                              {"task": TASK, "seats": [{"tool": "codex"}]})
    assert status == 200, card
    status, started = await start(app, sid, card["plan_id"])
    assert status == 200, started
    host_id, turn = started["thread"], started["turn"]
    await until(lambda: len(stand_in.turns) == 1)
    [folder] = [Path(c["folder"]) for c in stand_in.created]
    assert folder.is_dir()
    real = HostedService(app.state.platform)

    async def delete_refused(words: str) -> None:
        # The REAL route and the REAL delete (the council keeps running on
        # the stand-in tools meanwhile).
        app.state.platform.hosted = real
        try:
            status, body = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
        finally:
            app.state.platform.hosted = stand_in
        assert (status, body.get("detail")) == (409, words), body
        assert store.get(engine, sid) is not None and S.get_row(engine, host_id) is not None
        assert folder.is_dir()
        assert host_id not in RB._DELETING and real.live[sid].claim == ""

    # The council works (its tool seat is still replying).
    await delete_refused(H.COUNCIL_WORKING.format(nothing=H.NOT_DELETED_TAIL))
    assert RB._running_turn(stand_in, host_id) == turn, "the council still works"
    status, _ = await asgi(app, "POST", f"/chat/turns/{turn}/stop", {})
    assert status == 200
    await card_when_done(app, sid, host_id, turn)
    # Keep or Discard all lands on the council's session.
    BG._GIT_ACTING.add(host_id)
    try:
        await delete_refused(H.COUNCIL_ACTING.format(nothing=H.NOT_DELETED_TAIL))
    finally:
        BG._GIT_ACTING.discard(host_id)
    assert host_id not in RB._STARTING
    # The council's Start (or Keep) holds the session: its own claim says so.
    for claim in (H.CLAIM_START, H.CLAIM_KEEP):
        real._live(store.get(engine, sid)).claim = claim
        app.state.platform.hosted = real
        try:
            status, body = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
        finally:
            app.state.platform.hosted = stand_in
        assert (status, body.get("detail")) == (409, f"This session is {claim} — try again in a moment."), body
        assert store.get(engine, sid) is not None and folder.is_dir() and real.live[sid].claim == claim
        real.live[sid].claim = ""

    # Nothing holds it now: the delete goes, the copy with it.
    app.state.platform.hosted = real
    status, out = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
    assert status == 200, out
    assert store.get(engine, sid) is None and S.get_row(engine, host_id) is None
    assert not folder.exists()


async def test_an_attempt_folder_that_cannot_move_refuses_the_delete_with_nothing_deleted(
    app, fake, repo, monkeypatch,
):
    _svc, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, SEATS)
    engine = app.state.platform.engine
    sid, host_id = row.id, started["thread"]
    folders = attempt_folders(card)
    [(label, stuck, _b)] = [f for f in folders if f[0] == "Codex"]
    real_remove = B.remove_worktree

    def in_use(home: Any, facts: dict) -> dict:
        if Path(facts.get("worktree", "")).name == stuck.name:
            raise B.GitRefused(B.IN_USE, 409)
        return real_remove(home, facts)

    monkeypatch.setattr(B, "remove_worktree", in_use)
    real_service(app)
    status, body = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
    assert status == 409, body
    assert body["detail"].startswith(f"The folder of the attempt on {label} stayed at {stuck}")
    assert body["detail"].endswith(H.NOT_DELETED)
    # Nothing deleted: the session, its hidden session and the card are there.
    assert store.get(engine, sid) is not None and S.get_row(engine, host_id) is not None
    assert stuck.is_dir()
    status, got = await asgi(app, "GET", f"/build/app/sessions/{sid}/council?thread={host_id}&turn={started['turn']}")
    assert status == 200 and got["card"] is not None
    assert host_id not in RB._STARTING and host_id not in RB._DELETING
    # Once the folder is free, the delete goes and takes it too.
    monkeypatch.setattr(B, "remove_worktree", real_remove)
    status, out = await asgi(app, "DELETE", f"/build/app/sessions/{sid}")
    assert status == 200, out
    assert not stuck.exists() and S.get_row(engine, host_id) is None


async def test_an_archived_session_keeps_its_councils_card_and_unarchive_brings_it_back(
    app, fake, repo, monkeypatch,
):
    _svc, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, [{"tool": "codex"}])
    engine = app.state.platform.engine
    sid, host_id, turn = row.id, started["thread"], started["turn"]
    [(_label, folder, _branch)] = attempt_folders(card)
    read = f"/build/app/sessions/{sid}/council?thread={host_id}&turn={turn}"
    real_service(app)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/archive", {})
    assert status == 200, body
    # Archived: its council's session, card and copy stay as they are.
    assert S.get_row(engine, host_id) is not None and folder.is_dir()
    status, got = await asgi(app, "GET", read)
    assert status == 200 and got["card"] is not None
    # The switch to another coding tool keeps the session's id: the card stays.
    await asyncio.to_thread(store.update, engine, sid, harness="claude-code")
    assert [h.id for h in H._find(engine, sid)] == [host_id]
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/unarchive", {})
    assert status == 200, body
    status, got = await asgi(app, "GET", read)
    assert status == 200 and got["card"] is not None
    status, kept = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                              {"thread": host_id, "turn_id": turn, "attempt": "try1"})
    assert status == 200, kept
    assert (repo / "codex_notes.txt").exists()
