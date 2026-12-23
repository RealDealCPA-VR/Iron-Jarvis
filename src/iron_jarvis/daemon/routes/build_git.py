"""A Build session's own git BRANCH (v1.375.0, IJ harness part 2 Phase 4).

A session made in a folder inside a git repository works on its own branch
``ij/<name>`` in a worktree beside the repository (``harness/branches`` —
the user's decisions 1–3). These routes are the person's buttons; each one
runs git through ``core.procs`` OFF the event loop, bounded, and answers a
refusal in ONE plain sentence (``detail``) with git's own output, masked,
under ``details``:

* ``GET /build/git/folder?path=`` — New session's question: is this folder
  in a repository, and can a session branch from it (``harness/branches.
  inspect_folder`` — git installed, the repository's top folder, its
  current branch, a note when no branch can be made);
* ``GET /build/sessions/{id}/git`` — the branch: commits ahead of its base,
  files not committed, the remote and whether it has the branch, where the
  base is checked out, the commits, a pull request's prefill, the compare
  link, and whether the GitHub CLI is installed and signed in;
* ``GET /build/sessions/{id}/git/diff`` — the BRANCH VIEW: every file the
  branch changed against its base (where they meet), committed and not, in
  the Changes pane's own shape;
* ``POST …/git/draft`` — the session's OWN model drafts a commit message
  (one pinned call under the session's hold, account pin and Local only
  scope, billed to the session; the demo model drafts nothing and says so);
* ``POST …/git/commit {message}`` — commit everything in the worktree;
* ``POST …/git/push`` — ``git push -u <remote> ij/<name>`` (never a force);
* ``POST …/git/pr {title, body}`` and ``GET …/git/pr`` — a pull request
  through the GitHub CLI (signed in) and its checks; otherwise the compare
  link is what the screen offers;
* ``POST …/git/merge`` — a normal merge into the base, refused in words with
  nothing changed when it cannot go through cleanly;
* ``POST …/git/discard {confirm: true}`` — the worktree folder to the trash,
  git forgets that worktree (only it), the branch kept, the session archived.

A session that works in its folder directly answers 409 to each of these.
Every action that changes something holds the session (no turn, rewind or
Compact starts meanwhile) and is refused while a turn runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.ids import utcnow
from ...harness import branches as B
from ...phone import presses as P
from ...harness import sessions as S

log = logging.getLogger(__name__)

GIT_RUNNING = (
    "This session is still answering. Wait for the reply, or stop it, before you change its branch."
)
CONFIRM_DISCARD = "Press Discard twice to confirm."
DEMO_DRAFT = (
    "The demo model does not draft commit messages. Write the message yourself, or choose a "
    "real model for this session."
)
NO_DRAFT = "The model wrote no message. Write one yourself."
DRAFT_FAILED = "The message could not be drafted. Write one yourself."
#: How long the draft may take.
DRAFT_TIMEOUT_S = 120.0

DRAFT_SYSTEM = (
    "You write git commit messages. Given the changes below, write ONE commit message: a "
    "summary line of at most 72 characters in the imperative mood (\"Add …\", \"Fix …\"), then, "
    "only when it helps, a blank line and a few short lines saying what changed and why. "
    "Plain text only: no code fences, no quotes around it, no sign-off."
)


class InitBody(BaseModel):
    """v1.449.0 (Wave D item 36): the folder to make a repository of."""

    path: str = Field(default="", max_length=4096)


class NightlyTestBody(BaseModel):
    """28-c: the nightly test's switch for one folder."""

    folder: str = Field(default="", max_length=4096)
    on: bool = False


class CommitBody(BaseModel):
    message: str = Field(default="", max_length=B.MAX_MESSAGE_CHARS + 100)


class PrBody(BaseModel):
    title: str = Field(default="", max_length=B.MAX_TITLE_CHARS + 100)
    body: str = Field(default="", max_length=B.MAX_BODY_CHARS + 100)


class DiscardBody(BaseModel):
    confirm: bool = False
    #: The words only: "remove the worktree" after a merge, or "discard".
    after_merge: bool = False


class UndoHunkBody(BaseModel):
    """Phase 3 (v1.791.0): reverse one hunk in a coding session's file."""

    path: str = Field(default="", max_length=4096)
    old_start: int = Field(default=1, ge=0, le=1_000_000)
    new_start: int = Field(default=1, ge=0, le=1_000_000)
    old_lines: list[str] = Field(default_factory=list, max_length=2000)
    new_lines: list[str] = Field(default_factory=list, max_length=2000)


class ReplyCommitBody(BaseModel):
    """Phase 3 (v1.791.0): inline ReplyGit commit for branch or folder sessions."""

    message: str = Field(default="", max_length=B.MAX_MESSAGE_CHARS + 100)
    paths: list[str] = Field(default_factory=list, max_length=500)


#: Largest file size (bytes) eligible for per-hunk undo.
MAX_UNDO_HUNK_BYTES = 5 * 1024 * 1024
HUNK_MISMATCH = "This file has changed since that diff, so this hunk was left as it is."
HUNK_OUTSIDE = "That file is outside this coding session's folder, so nothing was changed."
HUNK_BINARY = "That file is not plain UTF-8 text, so this hunk could not be undone."
HUNK_NO_FOLDER = "This session has no folder of its own, so nothing was changed."


#: v1.379.0: the git buttons' refusal for a session started with no folder.
NO_FOLDER_GIT = "This session has no folder of its own, so it is not in a repository and has no branch."


def no_branch_words(row: Any) -> str:
    """Why a session has no branch: it works in its folder directly, or
    (v1.379.0) it was started with no folder at all."""
    return NO_FOLDER_GIT if S.is_folderless(row) else B.NO_BRANCH


def _refused(exc: B.GitRefused) -> JSONResponse:
    content: dict[str, Any] = {"detail": str(exc)}
    if exc.details:
        content["details"] = exc.details
    return JSONResponse(status_code=exc.status, content=content)


#: ONE git action at a time per session (the e2e's finding, v1.375.0): the
#: Branch view re-reads the branch the moment Merge answers — a dozen git
#: calls whose working folder is the worktree — while the user presses
#: "Remove the worktree"; a folder some process is IN cannot be renamed on
#: Windows. Reads and actions of one session take its lock (in the worker
#: thread, never on the loop), so a discard waits for a read in flight.
_GIT_LOCKS: dict[str, threading.Lock] = {}
_GIT_LOCKS_GUARD = threading.Lock()
#: The sessions a git ACTION (Commit, Push, Create PR, Merge, Discard) is
#: running for right now — on the loop thread only. Review (v1.375.0): a
#: second press while one ran was refused as "still answering" (the turn's
#: words), because both share ``_STARTING``; it says what is busy now.
_GIT_ACTING: set[str] = set()
#: How long an action waits for the session's lock before it says so.
GIT_LOCK_WAIT_S = 120.0
GIT_BUSY = "This session's branch is busy with another git action. Try again in a moment."


def _locked(thread_id: str, fn: Any) -> Any:
    """``fn()`` under the session's git lock. BLOCKING (a worker thread)."""
    with _GIT_LOCKS_GUARD:
        lock = _GIT_LOCKS.setdefault(thread_id, threading.Lock())
    if not lock.acquire(timeout=GIT_LOCK_WAIT_S):
        raise B.GitRefused(GIT_BUSY, 409)
    try:
        return fn()
    finally:
        lock.release()


def register(app: FastAPI, d: Any) -> None:
    from .build import _COMPACTING, _STARTING, COMPACTING_SENTENCE, _running_turn, _setup_of

    engine_of = lambda: d.platform.engine  # noqa: E731 — read live (tests swap the platform)

    def _row_facts(thread_id: str) -> "tuple[Any, dict[str, str]]":
        row = S.get_row(engine_of(), thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        facts = B.facts_of(_setup_of(row))
        if facts is None:
            raise HTTPException(status_code=409, detail=no_branch_words(row))
        return row, facts

    def _record(thread_id: str, facts: dict[str, str], **changes: Any) -> None:
        """Write what happened onto the session's facts (the /build routes'
        own writer). BLOCKING. Review (v1.375.0): onto the facts AS STORED
        NOW, not the copy this request read before it waited its turn — a
        Merge recorded over a Create PR that landed meanwhile dropped its
        ``pr_url`` (and a Discard a merge's ``merged_at``)."""
        row = S.get_row(engine_of(), thread_id)
        fresh = (B.facts_of(_setup_of(row)) if row is not None else None) or facts
        merged = {**fresh, **{k: v for k, v in changes.items() if v is not None}}
        S.update(engine_of(), thread_id, setup={B.SETUP_KEY: merged})

    def _settle(thread_id: str, verdict: str, how: str) -> None:
        """Next leaps 28-a: the user's press settles every undecided reply of
        the session in the folder's coding record. BLOCKING (the press's own
        worker thread); never fails the press."""
        from ...harness import scoreboard as SB

        SB.settle_session(engine_of(), thread_id, verdict, how)

    def _busy(thread_id: str) -> "JSONResponse | None":
        if thread_id in _GIT_ACTING:
            return JSONResponse(status_code=409, content={"detail": GIT_BUSY})
        if thread_id in _COMPACTING:
            return JSONResponse(status_code=409, content={"detail": COMPACTING_SENTENCE})
        if thread_id in _STARTING or _running_turn(d, thread_id):
            return JSONResponse(status_code=409, content={"detail": GIT_RUNNING})
        return None

    async def _pressed(action: str, thread_id: str, facts: dict[str, str], done: Any) -> Any:
        """Next leaps 11-b: a press made on a paired phone that went through
        gets its activity row (``phone.pressed``); ``done`` is answered as it
        is. A refusal (a JSONResponse) and a press made on the PC add none."""
        if isinstance(done, dict):
            from ...phone.presses import note

            await note(d.platform, action, thread_id=thread_id, branch=facts.get("branch", ""),
                       url=str(done.get("url") or "") if action == "pull_request" else "")
        return done

    async def _held(thread_id: str, fn: Any) -> Any:
        """Run ``fn`` (blocking) off the loop while the session is HELD — no
        turn, rewind or Compact starts meanwhile — and answer a refusal in
        words."""
        busy = _busy(thread_id)
        if busy is not None:
            return busy
        _STARTING.add(thread_id)
        _GIT_ACTING.add(thread_id)
        try:
            return await asyncio.to_thread(_locked, thread_id, fn)
        except B.GitRefused as exc:
            return _refused(exc)
        finally:
            _GIT_ACTING.discard(thread_id)
            _STARTING.discard(thread_id)

    # ------------------------------------------------------------------ #
    # reading
    # ------------------------------------------------------------------ #

    @app.get("/build/git/folder")
    def git_folder(path: str = "") -> dict[str, Any]:
        """New session's question about a folder (``branches.inspect_folder``).
        A folder Iron Jarvis may not read answers "not in a repository"."""
        from ...core.fs_policy import fs_read_ok

        folder = S.resolved_folder(path) if path.strip() else ""
        if folder:
            ok, _why = fs_read_ok(folder)
            if not ok:
                return {**B.inspect_folder(""), "git": bool(B.git_path())}
        return B.inspect_folder(folder)

    @app.get("/build/scoreboard")
    def coding_record(folder: str = "") -> dict[str, Any]:
        """Next leaps 28-a: the folder's coding record — per tool and model,
        what became of its work here ``{kept, thrown, undecided, passed,
        failed, samples, words}`` (``harness/scoreboard.summary``), read by
        the model menus once per opening. A plain def: FastAPI's thread pool
        (SQLite, and the git reads of ``keep_own_commits``: a Chat › Code
        session in the folder directly is decided by the user's own commit).
        A folder with nothing on record answers no rows."""
        from ...harness import scoreboard as SB

        where = str(folder or "")[:4096]
        SB.keep_own_commits(engine_of(), where)
        return SB.summary(engine_of(), where)

    @app.get("/build/scoreboard/panel")
    def coding_record_panel(folder: str = "") -> dict[str, Any]:
        """Next leaps 28-b: "This folder's record", opened from either model
        menu: each tool and model split by the kind of work, the usual time
        and cost of a kept piece (pay per use, your plan and free kept apart,
        never added), the one comparison sentence when the counts allow it,
        and the model team's members beside it
        (``harness/scoreboard_panel.panel``). Read once per opening; a plain
        def (SQLite, and the git reads of ``keep_own_commits``)."""
        from ...harness import scoreboard as SB
        from ...harness import scoreboard_panel as SP

        where = str(folder or "")[:4096]
        SB.keep_own_commits(engine_of(), where)
        return SP.panel(engine_of(), where, platform=d.platform)

    @app.post("/build/scoreboard/nightly")
    def coding_record_nightly(body: NightlyTestBody) -> dict[str, Any]:
        """Next leaps 28-c: the panel's switch "Test models on this folder's
        past changes at night" for ONE folder. It changes the settings row
        ``nightly_test_folders`` through the settings writer (journaled: the
        answer's ``action_id`` is its Undo, ``POST /undo/{action_id}``); the
        list is read and written under the writer's own lock, so a change
        made meanwhile (Settings, chat, another press) is never lost. A plain
        def (the writer's file write)."""
        from ...core.failures import plain_failure
        from ...harness_bench import replay as R
        from ...harness_bench import replay_folders as RF
        from .settings import config_writer

        where = str(body.folder or "").strip()[:4096]
        if not where or not os.path.isabs(where):
            raise HTTPException(status_code=400, detail="Name the folder's full location.")
        writer = config_writer(d)
        with writer._lock:  # noqa: SLF001 — read and write as one
            try:
                now = RF.with_folder(writer.current("nightly_test_folders"), where, bool(body.on))
                change = writer.apply({"nightly_test_folders": now}, actor="user")
            except ValueError as exc:  # the writer's own sentence, or a plain line
                raise HTTPException(status_code=400, detail=plain_failure(
                    "The nightly test could not be switched for that folder.", exc)) from exc
            on = RF.is_on(d.platform.config, where)
        return {"on": on, "label": R.SWITCH_LABEL, "action_id": change.action_id or ""}

    @app.post("/build/git/init")
    async def git_init(body: InitBody) -> Any:
        """v1.449.0 (Wave D item 36): "Make this folder a repository" — one
        press on Tonight for a folder that is not in one (a night task works
        on its own branch). ``branches.init_repo``: a network spelling is
        refused by its text, the folder must pass the folder rules, git must
        be installed, a folder already in a repository is left alone; else
        ``git init`` + a first commit of its files through the night
        commit's own screen (secrets and dependency folders left out, named
        in ``left_out``). Off the loop; refusals in one sentence."""
        try:
            return await asyncio.to_thread(B.init_repo, body.path)
        except B.GitRefused as exc:
            return _refused(exc)

    @app.get("/build/sessions/{thread_id}/git")
    async def git_status(thread_id: str) -> Any:
        """The session's branch as the Branch view shows it."""
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)
        # 26-c (D-26.4): a night task made from a GitHub issue opens its pull
        # request with "Closes #12" filled in (the Branch view and the morning
        # row's Open a pull request both read this prefill).
        from ...harness.github_issues import closes_ref

        closes = await asyncio.to_thread(closes_ref, engine_of(), thread_id)
        try:
            return await asyncio.to_thread(
                _locked, thread_id, lambda: B.status(facts, closes=closes) if closes else B.status(facts),
            )
        except B.GitRefused as exc:
            return _refused(exc)

    @app.get("/build/sessions/{thread_id}/git/diff")
    async def git_diff(thread_id: str) -> Any:
        """The Branch view's files: the branch against its base, committed and
        not (the Changes pane's shape)."""
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)
        try:
            return await asyncio.to_thread(_locked, thread_id, lambda: B.branch_changes(facts))
        except B.GitRefused as exc:
            return _refused(exc)

    # ------------------------------------------------------------------ #
    # commit
    # ------------------------------------------------------------------ #

    @app.post("/build/sessions/{thread_id}/git/draft")
    async def git_draft(thread_id: str) -> Any:
        """The session's own model drafts a commit message for the changes
        not committed yet — ONE pinned call on the session's pair, under its
        hold, account pin and Local only scope, billed to the session. The
        demo model drafts nothing (``drafted`` False and a note in words)."""
        busy = _busy(thread_id)
        if busy is not None:
            return busy
        return await draft_message(d, thread_id)

    @app.post("/build/sessions/{thread_id}/git/commit")
    async def git_commit(thread_id: str, body: CommitBody) -> Any:
        """Commit everything in the worktree on the session's branch with the
        user's (edited) message."""
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)

        def run() -> dict[str, Any]:
            done = B.commit(facts, body.message)
            _settle(thread_id, "kept", "committed")
            return {**done, "status": B.status(facts)}

        return await _pressed("commit", thread_id, facts, await _held(thread_id, run))

    # ------------------------------------------------------------------ #
    # push and pull request
    # ------------------------------------------------------------------ #

    @app.post("/build/sessions/{thread_id}/git/push")
    async def git_push(thread_id: str) -> Any:
        """``git push -u <remote> ij/<name>`` — never a force."""
        if (no := P.refusal("push")) is not None:
            return no  # 11-b review: a phone signed in over a day ago
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)

        def run() -> dict[str, Any]:
            done = B.push(facts)
            # 11-b: the session's record names the paired phone it was
            # pressed on (``phone/presses``; emptied when pressed on the PC).
            _record(thread_id, facts, remote=done["remote"], pushed_at=utcnow().isoformat(),
                    **P.facts_for("push"))
            return {**done, "status": B.status(facts)}

        return await _pressed("push", thread_id, facts, await _held(thread_id, run))

    @app.post("/build/sessions/{thread_id}/git/pr")
    async def git_pr_create(thread_id: str, body: PrBody) -> Any:
        """A pull request of the branch against its base through the GitHub
        CLI (the branch is pushed first when the remote lacks its newest
        commit). Refused in words when the CLI is missing or signed out — the
        screen then offers the compare link."""
        if (no := P.refusal("pull_request")) is not None:
            return no  # 11-b review: a phone signed in over a day ago
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)

        def run() -> dict[str, Any]:
            done = B.create_pr(facts, body.title, body.body)
            _record(thread_id, facts, pr_url=done["url"], pr_number=str(done["number"]),
                    pushed_at=utcnow().isoformat() if done.get("pushed") else None,
                    **P.facts_for("pull_request"))
            _settle(thread_id, "kept", "pull_request")
            return done

        return await _pressed("pull_request", thread_id, facts, await _held(thread_id, run))

    @app.get("/build/sessions/{thread_id}/git/pr")
    async def git_pr_status(thread_id: str) -> Any:
        """The branch's pull request and its checks — read when asked (the
        screen's slow poll at most), never in a loop here."""
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)
        try:
            return await asyncio.to_thread(_locked, thread_id, lambda: B.pr_status(facts))
        except B.GitRefused as exc:
            return _refused(exc)

    # ------------------------------------------------------------------ #
    # merge and discard
    # ------------------------------------------------------------------ #

    @app.post("/build/sessions/{thread_id}/git/merge")
    async def git_merge(thread_id: str) -> Any:
        """MERGE INTO <base> (``branches.merge``): a normal merge, or a refusal
        in words with nothing changed. Answers ``offer_remove`` — the screen
        then offers to remove the worktree (the Discard path; the branch
        stays)."""
        if (no := P.refusal("merge")) is not None:
            return no  # 11-b review: a phone signed in over a day ago
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)

        def run() -> dict[str, Any]:
            done = B.merge(facts)
            _record(thread_id, facts, merged_at=utcnow().isoformat(), merged_into=done["into"],
                    merge_commit=done["commit"], **P.facts_for("merge"))
            _settle(thread_id, "kept", "merged")
            return {**done, "offer_remove": True}

        return await _pressed("merge", thread_id, facts, await _held(thread_id, run))

    @app.post("/build/sessions/{thread_id}/git/discard")
    async def git_discard(thread_id: str, body: DiscardBody) -> Any:
        """DISCARD (or "remove the worktree" after a merge): the session's
        programs are stopped, the worktree folder MOVES to the trash and git
        forgets that worktree (only it); the BRANCH STAYS. The session is
        then archived. ``confirm`` must be true (the screen's two presses)."""
        if not body.confirm:
            return JSONResponse(status_code=400, content={"detail": CONFIRM_DISCARD})
        _row, facts = await asyncio.to_thread(_row_facts, thread_id)
        home = d.platform.config.home

        def run() -> dict[str, Any]:
            S.end_session_programs(thread_id)
            done = B.remove_worktree(home, facts)
            _record(thread_id, facts, removed_at=utcnow().isoformat(), trash=done["trash"] or None)
            # 28-a: what was not merged (or committed) before is thrown away.
            _settle(thread_id, "thrown", "discarded")
            from .chat import set_thread_archived

            set_thread_archived(engine_of(), thread_id, True)
            branch = facts.get("branch", "")
            done["branch"] = branch
            done["archived"] = True
            done["note"] = (
                f"The worktree is in Iron Jarvis's trash and the branch {branch} is kept."
                if done["moved"] else f"The worktree was already gone; the branch {branch} is kept."
            )
            if done.get("leftover"):
                done["note"] += (
                    f" Some of its files were in use and stayed at {done['leftover']}; the full copy "
                    "is in the trash, so that folder can be deleted once nothing uses it."
                )
            return done

        return await _pressed("discard", thread_id, facts, await _held(thread_id, run))

    # ------------------------------------------------------------------ #
    # Phase 3 (v1.791.0): inline ReplyGit + per-hunk undo
    # ------------------------------------------------------------------ #

    def _reply_git_events(row: Any, thread_id: str, folder: str) -> list[dict[str, Any]]:
        """Build synthetic hosted-compatible events from a Chat › Code thread's
        messages + UndoJournal so ``hosted/session_git`` drafts from the first
        user prompt and ticks ONLY files this session modified. BLOCKING."""
        from sqlmodel import select

        from ...core.db import session_scope
        from ...core.models import UndoJournal
        from ...tools.undo import PATCH_UNDO_KIND, patch_entries, read_envelope

        events: list[dict[str, Any]] = []
        for m in S._messages(row):
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role == "user" and not m.get("steer") and not m.get("continuation") and not m.get("hidden"):
                text = str(m.get("content") or "").strip()
                if text:
                    events.append({"type": "user", "text": text})
            elif role == "assistant":
                for st in m.get("steps") or []:
                    if not isinstance(st, dict):
                        continue
                    tname = str(st.get("tool") or st.get("name") or "").lower()
                    if any(k in tname for k in ("edit", "write", "create", "patch")):
                        p = str(st.get("path") or "").strip()
                        if p:
                            events.append({"type": "tool", "kind": "edit", "status": "done", "path": p})
        sid = S.session_id_for(thread_id)
        try:
            with session_scope(engine_of()) as db:
                rows = db.exec(select(UndoJournal).where(UndoJournal.session_id == sid)).all()
            for j in rows:
                env = read_envelope({"pre_inline": j.pre_inline})
                if j.kind == PATCH_UNDO_KIND:
                    for entry in patch_entries(env):
                        p = str(entry.get("path") or "").strip()
                        if p:
                            events.append({"type": "tool", "kind": "edit", "status": "done", "path": p})
                else:
                    p = str(env.get("path") or "").strip()
                    if p:
                        events.append({"type": "tool", "kind": "edit", "status": "done", "path": p})
        except Exception:  # noqa: BLE001 — fallback to steps alone
            pass
        return events

    @app.get("/build/sessions/{thread_id}/git/reply")
    async def git_reply_status(thread_id: str) -> Any:
        """Inline ReplyGit status for a Chat › Code session (both branch and
        folder sessions), reusing ``hosted/session_git`` rules."""
        from ...hosted import session_git as SG

        row = await asyncio.to_thread(S.get_row, engine_of(), thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        facts = B.facts_of(_setup_of(row))
        home = d.platform.config.home

        def read() -> dict[str, Any]:
            if facts is not None:
                st = B.status(facts)
                files: list[dict[str, Any]] = []
                if st.get("exists"):
                    files = [
                        {"rel": f["rel"], "status": f["status"], "ticked": True}
                        for f in SG.changed_files(facts["worktree"])[: SG.MAX_LISTED]
                    ]
                events = _reply_git_events(row, thread_id, facts["worktree"])
                return {
                    **st,
                    "kind": "branch",
                    "files": files,
                    "draft": SG.draft_message(events, [f["rel"] for f in files]),
                }
            if S.is_folderless(row):
                return {"kind": "none", "note": SG.NO_FOLDER_YET}
            folder = S.folder_of(row)
            if not folder:
                return {"kind": "none", "note": SG.NO_FOLDER_YET}
            events = _reply_git_events(row, thread_id, folder)
            standin = SimpleNamespace(folder=folder, git_json="")
            res = SG.folder_status(home, thread_id, standin, events)
            if res.get("kind") == "folder":
                # Chat › Code PR/push routes require a branch session; keep
                # commit direct and guide the user to branch for PRs.
                res["can_pr"] = False
                if not res.get("pr_note"):
                    res["pr_note"] = SG.ON_MAIN_PR
            return res

        try:
            return await asyncio.to_thread(_locked, thread_id, read)
        except B.GitRefused as exc:
            return _refused(exc)

    @app.post("/build/sessions/{thread_id}/git/reply-commit")
    async def git_reply_commit(thread_id: str, body: ReplyCommitBody) -> Any:
        """Inline ReplyGit commit for a Chat › Code session (both branch and
        folder sessions)."""
        from ...hosted import session_git as SG

        row = await asyncio.to_thread(S.get_row, engine_of(), thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if getattr(row, "archived_at", None) is not None:
            return JSONResponse(status_code=409, content={"detail": "This coding session is archived."})
        facts = B.facts_of(_setup_of(row))

        def run() -> dict[str, Any]:
            if facts is not None:
                done = B.commit(facts, body.message)
                _settle(thread_id, "kept", "committed")
                return {**done, "kind": "branch"}
            if S.is_folderless(row) or not S.folder_of(row):
                raise B.GitRefused(SG.NO_FOLDER_YET, 409)
            done = SG.folder_commit(S.folder_of(row), body.message, list(body.paths))
            _settle(thread_id, "kept", "committed")
            return {**done, "kind": "folder"}

        done = await _held(thread_id, run)
        if facts is not None:
            return await _pressed("commit", thread_id, facts, done)
        return done

    @app.post("/build/sessions/{thread_id}/undo-hunk")
    async def undo_hunk(thread_id: str, body: UndoHunkBody) -> Any:
        """Reverse one unified-diff hunk in a coding session's file: strictly
        confined to the session's working folder (no symlink or traversal
        escape), verifies current lines match the hunk before writing
        atomically, and records a real ``UndoJournal`` + ``ToolInvocation``
        entry."""
        import json as _json
        import tempfile
        from pathlib import Path

        from ...core.db import session_scope
        from ...core.ids import new_id
        from ...core.models import PermissionMode, Session, ToolInvocation, UndoJournal
        from ...core.pathcase import within
        from ...tools.base import safe_path
        from ...tools.registry import _stamp_workspace
        from ...tools.undo import make_file_descriptor, sha256_bytes

        row = await asyncio.to_thread(S.get_row, engine_of(), thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if getattr(row, "archived_at", None) is not None:
            return JSONResponse(status_code=409, content={"detail": "This coding session is archived."})
        if not body.old_lines and not body.new_lines:
            return JSONResponse(status_code=400, content={"detail": "Nothing in this hunk to undo."})
        rel_in = str(body.path or "").strip()
        if (
            not rel_in
            or "\x00" in rel_in
            or os.path.isabs(rel_in)
            or rel_in.startswith(("/", "\\"))
            or Path(rel_in).drive
        ):
            return JSONResponse(status_code=403, content={"detail": HUNK_OUTSIDE})
        home = d.platform.config.home

        def run() -> dict[str, Any]:
            if S.is_folderless(row):
                raise B.GitRefused(HUNK_NO_FOLDER, 409)
            root_str = S.folder_of(row)
            if not root_str or not os.path.isdir(root_str):
                raise B.GitRefused(HUNK_NO_FOLDER, 409)
            root = Path(root_str).resolve(strict=True)
            try:
                target = safe_path(root, rel_in)
            except (PermissionError, ValueError, OSError) as exc:
                raise B.GitRefused(HUNK_OUTSIDE, 403) from exc
            if not within(target, root) or target == root:
                raise B.GitRefused(HUNK_OUTSIDE, 403)
            try:
                rel_parts = target.relative_to(root).parts
            except ValueError as exc:
                raise B.GitRefused(HUNK_OUTSIDE, 403) from exc
            if any(part.lower() == ".git" for part in rel_parts):
                raise B.GitRefused(HUNK_OUTSIDE, 403)
            if not target.exists() or not target.is_file():
                raise B.GitRefused("That file could not be found in this session's folder.", 404)
            try:
                size = target.stat().st_size
            except OSError as exc:
                raise B.GitRefused("That file could not be read.", 409) from exc
            if size > MAX_UNDO_HUNK_BYTES:
                raise B.GitRefused("That file is too large to undo a single hunk safely.", 409)
            try:
                raw_bytes = target.read_bytes()
            except OSError as exc:
                raise B.GitRefused("That file could not be read.", 409) from exc
            had_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
            body_bytes = raw_bytes[3:] if had_bom else raw_bytes
            if b"\x00" in body_bytes:
                raise B.GitRefused(HUNK_BINARY, 409)
            try:
                text_raw = body_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise B.GitRefused(HUNK_BINARY, 409) from exc
            eol = "\r\n" if "\r\n" in text_raw else "\n"
            norm = text_raw.replace("\r\n", "\n")
            had_trailing_nl = norm.endswith("\n")
            cur_lines = norm[:-1].split("\n") if had_trailing_nl else (norm.split("\n") if norm else [])

            if body.new_lines:
                if int(body.new_start) < 1:
                    raise B.GitRefused(HUNK_MISMATCH, 409)
                idx = int(body.new_start) - 1
                end = idx + len(body.new_lines)
                if end > len(cur_lines) or cur_lines[idx:end] != list(body.new_lines):
                    raise B.GitRefused(HUNK_MISMATCH, 409)
                updated = cur_lines[:idx] + list(body.old_lines) + cur_lines[end:]
            else:
                idx = int(body.new_start)
                if idx < 0 or idx > len(cur_lines):
                    raise B.GitRefused(HUNK_MISMATCH, 409)
                updated = cur_lines[:idx] + list(body.old_lines) + cur_lines[idx:]

            if not updated:
                new_norm = ""
            else:
                new_norm = "\n".join(updated) + ("\n" if had_trailing_nl else "")
            out_bytes = (b"\xef\xbb\xbf" if had_bom else b"") + new_norm.replace("\n", eol).encode("utf-8")

            # Atomic replace inside target's directory.
            tmp_path: str | None = None
            try:
                fd, tmp_path = tempfile.mkstemp(prefix=".ij-hunk-", dir=str(target.parent))
                with os.fdopen(fd, "wb") as fh:
                    fh.write(out_bytes)
                os.replace(tmp_path, target)
                tmp_path = None
            except OSError as exc:
                raise B.GitRefused("That file could not be updated right now.", 409) from exc
            finally:
                if tmp_path:
                    with contextlib.suppress(OSError):
                        os.unlink(tmp_path)

            rel_path = str(target.relative_to(root)).replace("\\", "/")
            action_id = new_id("tool")
            sid = S.session_id_for(thread_id)
            desc = _stamp_workspace(
                make_file_descriptor(
                    home,
                    kind="file_restore",
                    path=rel_path,
                    mode="raw",
                    prior_bytes=raw_bytes,
                    pre_sha256=sha256_bytes(raw_bytes),
                    post_sha256=sha256_bytes(out_bytes),
                    exact=True,
                ),
                root,
            )
            with session_scope(engine_of()) as db:
                if db.get(Session, sid) is None:
                    db.add(Session(id=sid, workspace_path=str(root), task=f"Coding session {thread_id}"))
                db.add(
                    ToolInvocation(
                        id=action_id,
                        session_id=sid,
                        agent_run_id="",
                        tool="edit_file",
                        args_json=_json.dumps({"path": rel_path, "undo_hunk": True}),
                        verdict=PermissionMode.ALLOW,
                        ok=True,
                        output=f"Undid hunk in {rel_path}",
                        reversibility="reversible",
                        thread_id=thread_id,
                    )
                )
                db.add(
                    UndoJournal(
                        action_id=action_id,
                        session_id=sid,
                        agent_run_id="",
                        tool="edit_file",
                        kind=desc["kind"],
                        reversible=True,
                        pre_ref=desc["pre_ref"],
                        pre_inline=desc["pre_inline"],
                        pre_sha256=desc["pre_sha256"],
                        post_sha256=desc["post_sha256"],
                    )
                )
                db.commit()
            return {"ok": True, "undone": True, "path": rel_path, "action_id": action_id}

        return await _held(thread_id, run)


#: v1.399.0 (night shift N2): a night task's own commit could not run because
#: its session was busy (a turn, a rewind, Compact or another git action).
NIGHT_COMMIT_BUSY = "Its session was busy, so Iron Jarvis did not commit its work; it is still in its branch folder."


async def commit_for_night(d: Any, thread_id: str, message: str) -> dict[str, Any]:
    """IRON JARVIS'S OWN COMMIT of a night task's work when the task ends
    (v1.399.0, night shift N2 — the user's decision 2): everything in the
    session's worktree, on its OWN branch, with the task's words as the
    message — the Commit button's own machinery (:func:`branches.commit`,
    the user's git identity, hooks run as they always do) under the
    session's git lock and HELD like every git action here (no turn, rewind
    or Compact starts meanwhile). It NEVER pushes and never merges, and it
    never runs on the user's main checkout (the worktree's HEAD must be on
    the session's branch — ``branches._require_on_branch``).

    Answers ``{committed, sha, subject, files, nothing, note, left_out,
    stopped}``: ``nothing`` True when nothing changed (no commit is made);
    ``note`` the plain words when the commit did not go through (a hook
    refused it, a file was held); ``left_out`` what the screen kept out of it.
    NEVER raises — the task's settle carries on whatever git says.

    v1.399.0 review — three things the first cut missed:

    * WHAT IT TAKES: ``git add -A`` takes everything, and a night task can
      leave a ``.env``, a key it pasted into a config file, a 200 MB artefact
      or a ``node_modules`` it installed. The night's commit is SCREENED
      (``harness/night_commit.screen``): those are unstaged, stay in the
      branch folder, and are named on the record (``left_out``).
    * ITS HOOKS: they run the repository's own code unattended, so the
      commit is bounded by :data:`NIGHT_COMMIT_S` (not the Commit button's
      five minutes — the night loop waits for it) and EMERGENCY STOP ends it:
      a watcher kills the commit's process tree the moment the switch is on,
      and a cancelled settle (Iron Jarvis stopping) kills it too (measured:
      git leaves no index lock behind a commit killed in its hook, so the
      morning's Commit button works — pinned, never "cleaned up" here).
    * A CRASH between git making the commit and the record saying so: the
      settle runs again and finds nothing to commit — the branch's newest
      commit carrying Iron Jarvis's own night trailer is still the task's
      (``recovered``)."""
    from ...harness import night_commit as NC
    from .build import _COMPACTING, _STARTING, _running_turn, _setup_of

    out: dict[str, Any] = {"committed": False, "sha": "", "subject": "", "files": 0, "nothing": False, "note": "",
                           "left_out": [], "stopped": False}
    facts: "dict[str, str] | None" = None
    try:
        row = await asyncio.to_thread(S.get_row, d.platform.engine, thread_id)
        facts = B.facts_of(_setup_of(row)) if row is not None else None
        if facts is None:
            out["note"] = "Its session has no branch of its own, so there was nothing to commit to."
            return out
        if (thread_id in _GIT_ACTING or thread_id in _COMPACTING or thread_id in _STARTING
                or _running_turn(d, thread_id)):
            out["note"] = NIGHT_COMMIT_BUSY
            return out
        if _emergency_on(d):
            out.update(stopped=True, note=NIGHT_COMMIT_EMERGENCY)
            return out
        box: dict[str, Any] = {"proc": None, "stop": False}
        box_lock = threading.Lock()

        def on_spawn(proc: Any) -> bool:
            with box_lock:
                box["proc"] = proc
                return bool(box["stop"])

        def kill() -> None:
            from ...core import procs

            with box_lock:
                box["stop"] = True
                proc = box["proc"]
            if proc is not None:
                with contextlib.suppress(Exception):
                    procs.kill_tree(proc)

        # 29-a (R3.9): a SEALED session's folder holds files its room wrote —
        # the night's commit runs with git's hooks pointed at an empty folder,
        # so none of them runs on the PC (``branches.commit(hooks_off=)``).
        from ...sandbox.room import SETUP_KEY as _ROOM_KEY
        from ...sandbox.room import clean_spec as _room_spec

        sealed = _room_spec(_setup_of(row).get(_ROOM_KEY)) is not None
        _STARTING.add(thread_id)
        _GIT_ACTING.add(thread_id)
        try:
            job = asyncio.ensure_future(asyncio.to_thread(
                _locked, thread_id,
                lambda: B.commit(facts, message, screen=NC.screen, timeout=NIGHT_COMMIT_S, on_spawn=on_spawn,
                                 recheck=NC.check_commit, hooks_off=sealed),
            ))
            try:
                while True:
                    finished, _ = await asyncio.wait({job}, timeout=NIGHT_STOP_POLL_S)
                    if finished:
                        break
                    if _emergency_on(d) and not box["stop"]:
                        await asyncio.to_thread(kill)
            except asyncio.CancelledError:
                # Iron Jarvis is stopping: the commit (and its hooks) end with it.
                await asyncio.shield(asyncio.to_thread(kill))
                with contextlib.suppress(BaseException):
                    await asyncio.shield(job)
                raise
            try:
                done = job.result()
            except B.GitRefused:
                if box["stop"]:
                    out.update(stopped=True, note=NIGHT_COMMIT_EMERGENCY)
                    return out
                raise
            if box["stop"] and not done.get("sha"):
                out.update(stopped=True, note=NIGHT_COMMIT_EMERGENCY)
                return out
        finally:
            _GIT_ACTING.discard(thread_id)
            _STARTING.discard(thread_id)
        out.update(committed=True, sha=str(done.get("sha") or ""), subject=str(done.get("subject") or ""),
                   files=int(done.get("files") or 0), left_out=list(done.get("left_out") or []))
        if done.get("note"):
            out["note"] = str(done["note"])
        return out
    except B.GitRefused as exc:
        if str(exc) == B.NOTHING_TO_COMMIT:
            out["nothing"] = True
            out["left_out"] = list(getattr(exc, "left_out", None) or [])
            if not out["left_out"]:
                recovered = await asyncio.to_thread(_night_commit_on_branch, facts)
                if recovered:
                    out.update(recovered=recovered)
            return out
        detail = next((ln.strip() for ln in str(exc.details or "").splitlines() if ln.strip()), "")
        words = f"Iron Jarvis could not commit its work: {exc}"
        if detail:
            words += f" ({detail[:200]})"
        out["note"] = words + " Its changes are still in its branch folder."
        out["left_out"] = list(getattr(exc, "left_out", None) or [])
        return out
    except Exception as exc:  # noqa: BLE001 — a commit never breaks the settle
        log.warning("a night task's commit failed (%s)", thread_id, exc_info=True)
        out["note"] = (f"Iron Jarvis could not commit its work ({type(exc).__name__}); its changes are still in "
                       "its branch folder.")
        return out


#: v1.399.0 review: how long the night's own commit (its hooks) may run. The
#: night loop waits for it, so it is shorter than the Commit button's five
#: minutes; a hook that needs longer is said in words and the work stays in
#: the branch folder for the morning's Commit.
NIGHT_COMMIT_S = 120.0
#: How often the night's commit looks at Emergency stop while it runs.
NIGHT_STOP_POLL_S = 0.25
#: The note when Emergency stop ended (or came before) the night's commit.
NIGHT_COMMIT_EMERGENCY = (
    "Emergency stop was on, so Iron Jarvis did not commit its work (a commit already running, and its "
    "hooks, were stopped); it is still in its branch folder."
)


def _emergency_on(d: Any) -> bool:
    from ...agents.orchestrator import emergency_stop_on

    try:
        return bool(emergency_stop_on(getattr(d.platform, "config", None)))
    except Exception:  # noqa: BLE001 — unreadable: carry on as off
        return False


def _night_commit_on_branch(facts: "dict[str, str] | None") -> "dict[str, Any] | None":
    """The branch's newest commit when it is Iron Jarvis's own night commit
    (its message carries ``night_morning.TRAILER``) — the settle's record of a
    commit a crash kept it from writing down. BLOCKING; never raises."""
    if not facts:
        return None
    try:
        wt = B._live(facts)
        mb = B.merge_base(facts, wt)
        got = B._g(["log", "-1", "--format=%H%x00%s%x00%B", f"{mb}..HEAD"], wt, reads=True)
        if not got.ok or not got.out.strip():
            return None
        sha, subject, body = (got.out.split("\0", 2) + ["", ""])[:3]
        from ...harness.night_morning import TRAILER

        if TRAILER not in body:
            return None
        files = B._g(["diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"], wt, reads=True)
        return {"sha": sha.strip()[:12], "subject": subject.strip()[:300],
                "files": len([f for f in files.out.splitlines() if f.strip()]) if files.ok else 0}
    except Exception:  # noqa: BLE001
        return None


async def draft_message(d: Any, thread_id: str) -> Any:
    """The commit-message draft (``POST …/git/draft``) — the same kind of
    one-shot as Compact (``harness/compact``): the session's OWN pair
    (``routes/build._turn_pair``), its account pin and hold armed, its Local
    only scope, ``router.complete(pin=True)``, billed to the session
    (``library._bill``). HONEST MOCK: the demo model drafts nothing."""
    from ...daemon.routes.build import _turn_pair, turn_account
    from ...harness.library import _bill
    from ...iron_proxy.pin import reset_pin, set_pin
    from ...projects.locate import project_for_path
    from ...providers import egress as _egress
    from ...providers.adapters.base import LLMMessage
    from ...providers.hold import reset_hold, set_hold

    platform = d.platform
    engine = platform.engine
    row = await asyncio.to_thread(S.get_row, engine, thread_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no such coding session")
    setup = S._setup(row)
    facts = B.facts_of(setup)
    if facts is None:
        raise HTTPException(status_code=409, detail=no_branch_words(row))
    try:
        material = await asyncio.to_thread(_locked, thread_id, lambda: B.draft_material(facts))
    except B.GitRefused as exc:
        return _refused(exc)
    if not material:
        return JSONResponse(status_code=409, content={"detail": B.NOTHING_TO_COMMIT})
    pin, account_provider = await asyncio.to_thread(turn_account, platform, thread_id, setup)
    project = await asyncio.to_thread(project_for_path, engine, S.checkout_of(row))
    asked = SimpleNamespace(
        provider=account_provider or str(setup.get("provider") or ""), model=str(setup.get("model") or ""),
    )
    provider, model = _turn_pair(platform, asked, project)
    if not provider or provider.strip().lower() == "mock":
        return {"drafted": False, "message": "", "note": DEMO_DRAFT}
    asks = [str(m.get("content") or "")[:400] for m in S._messages(row)
            if m.get("role") == "user" and not m.get("steer") and not m.get("continuation")]
    asked_text = "\n".join(f"- {a}" for a in asks[-3:] if a.strip()) or "- (no question recorded)"
    user = f"What the session was asked:\n{asked_text}\n\n{material}"
    route = None
    pin_token = set_pin(pin) if pin is not None else None
    hold_token = set_hold(provider, model)
    try:
        with _egress.local_only_scope(setup.get("local_only") is True):
            async with asyncio.timeout(DRAFT_TIMEOUT_S):
                route = await platform.router.complete(
                    provider=provider, model=model or None, system=DRAFT_SYSTEM,
                    messages=[LLMMessage(role="user", content=user)], tools=[],
                    session_id=None, pin=True,
                )
    except _egress.LocalOnlyRefused:
        raise
    except TimeoutError:
        return JSONResponse(status_code=504, content={"detail": DRAFT_FAILED})
    except Exception as exc:  # noqa: BLE001 — the model's failure, in words
        from ...providers.failure_words import friendly_error

        words = friendly_error(exc, provider=provider)
        said = " ".join(p for p in (words.get("title", ""), words.get("fix", "")) if p).strip()
        return JSONResponse(status_code=502, content={"detail": said or DRAFT_FAILED})
    finally:
        reset_hold(hold_token)
        if pin_token is not None:
            reset_pin(pin_token)
    served = str(getattr(route, "provider", "") or "")
    if served.lower() == "mock" or str(getattr(route, "reason", "") or "").lower() == "mock":
        return {"drafted": False, "message": "", "note": DEMO_DRAFT}
    with contextlib.suppress(Exception):
        await asyncio.to_thread(_bill, platform, route, thread_id)
    text = str(getattr(getattr(route, "response", None), "text", "") or "")
    message = B.clean_message(text)
    if not message:
        return {"drafted": False, "message": "", "note": NO_DRAFT}
    return {"drafted": True, "message": message, "provider": served, "model": str(getattr(route, "model", "") or "")}


__all__ = ["commit_for_night", "draft_message", "register"]
