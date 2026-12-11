"""H-12 (a fix of 23-c's rules entry, review 5): WHICH writers of a folder
take the folder's lock (``hosted/checkpoints.folder_locked``), and which do
not.

23-c's entry said "Every writer of the folder takes that lock". Not so: a
reply (Chat › Code's or Build › Code's, a tool working by itself, its
helpers), a terminal and Chat › Code's own doors take no folder lock; the
council's Start sees them by one look inside it (review 4). What takes it:

* the list itself, read from the code (every call of ``folder_locked``, the
  file and the function it is in), so a new taker or a lost one is a red
  test, and the rules entry is changed with it;
* each taker through its own code: a Build › Code session's rewind and its
  git actions (the real routes: review 5's own tests for these two stayed
  green with the lock cut, as H-12 ran them), its council's Keep (the real
  route), the check fix's save (``ci_fix_app.AppSeat.git_locked``) and a
  deleted branch session's own-copy move (``HostedService._move_own_copy``).
  Each waits while another holds the folder's lock, and is refused in words,
  nothing written, once the lock's own wait (``build_git.GIT_LOCK_WAIT_S``)
  is over; then the control: the folder free, it writes. The Changes-pane
  revert is review 5's own test, which goes red with its lock cut.

The lock is held by a worker thread through the real ``folder_locked``; the
wait is the lock's own bound, never a sleep.
"""

from __future__ import annotations

import ast
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.routes import build_git as BG
from iron_jarvis.harness import branches as B
from iron_jarvis.hosted import checkpoints as CK
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_v1 import codex_session, host_tools
from tests.test_council_tools_v1 import _isolated, app, repo  # noqa: F401 — the shared fixtures

GIT = shutil.which("git")
SRC = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"

#: Every place that takes a folder's lock: (file under src/iron_jarvis, the
#: function the call is in).
TAKERS = {
    # A Build › Code session's rewind, its files-only rewind, its undo and
    # its preview: one helper (below: the files-only rewind).
    ("daemon/routes/build_app_branch.py", "register._lock.run"),
    # Its git actions (read, diff, pull request, commit, push, merge,
    # discard): one helper (below: the commit).
    ("daemon/routes/build_app_git.py", "register.locked"),
    # Its Changes-pane revert (review 5 test).
    ("daemon/routes/build_app_panes.py", "register.app_changes_revert.locked_act"),
    # Its council's Keep (below).
    ("daemon/routes/build_app_council.py", "register.code_council_keep"),
    # Its pull request's check fix, saved (below).
    ("hosted/ci_fix_app.py", "AppSeat.git_locked"),
    # Its own copy moved when a branch session is deleted (below).
    ("hosted/service.py", "HostedService._move_own_copy"),
    # The council's Start making its copies: the one that waits for the rest.
    ("harness/council_hosts.py", "copy_locked"),
    # 23-d: its council's Undo Keep of plain copies, and Chat › Code's Keep
    # and Undo Keep of a council on plain copies (both pinned in
    # tests/test_council_plain_folder_v1.py).
    ("daemon/routes/build_app_council.py", "register.code_council_undo_keep"),
    ("daemon/routes/build_attempts.py", "_folder_lock"),
}


def _takers() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in sorted(SRC.rglob("*.py")):
        # CI's Windows runners check out with CRLF: normalised at the reader.
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if "folder_locked" not in text:
            continue

        def walk(node: ast.AST, stack: list[str]) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(child, stack + [child.name])
                    continue
                if isinstance(child, ast.Call):
                    f = child.func
                    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                    if name == "folder_locked":
                        found.add((path.relative_to(SRC).as_posix(), ".".join(stack)))
                walk(child, stack)

        walk(ast.parse(text), [])
    return found


def test_the_folder_lock_is_taken_by_exactly_these_writers():
    assert _takers() == TAKERS


#: H-14: the two helpers above that a Build › Code session's doors share
#: (the file, the helper's name) are taken by READERS too, not writers alone
#: (H-12's rules entry said "Nothing else takes it"): a look at the folder
#: waits while a writer holds it. Each door that goes through one, by what it
#: does: a GET route reads, a POST route writes.
HELPERS = {
    "daemon/routes/build_app_branch.py": "_lock",
    "daemon/routes/build_app_git.py": "locked",
}
_APP = "/build/app/sessions/{sid}"
READERS = {
    # The rewind's preview ("what Rewind would put back").
    ("GET", f"{_APP}/rewind/preview"),
    # The git panel's reads: its status, its diff and its pull request.
    ("GET", f"{_APP}/git"),
    ("GET", f"{_APP}/git/diff"),
    ("GET", f"{_APP}/git/pr"),
}
WRITERS = {
    ("POST", f"{_APP}/rewind"),
    ("POST", f"{_APP}/rewind/files"),
    ("POST", f"{_APP}/rewind/undo"),
    ("POST", f"{_APP}/git/commit"),
    ("POST", f"{_APP}/git/push"),
    ("POST", f"{_APP}/git/pr"),
    ("POST", f"{_APP}/git/merge"),
    ("POST", f"{_APP}/git/discard"),
}


def _helper_doors() -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Every route that uses one of :data:`HELPERS`, read from the code:
    (readers, writers). A use outside any route is a door of its own kind,
    listed as ``("?", the function it is in)`` among the writers, so a new
    one is a red test."""
    readers: set[tuple[str, str]] = set()
    writers: set[tuple[str, str]] = set()
    for rel, helper in HELPERS.items():
        text = (SRC / rel).read_text(encoding="utf-8").replace("\r\n", "\n")

        def route_of(fn: ast.AST) -> "tuple[str, str] | None":
            for dec in getattr(fn, "decorator_list", []):
                f = getattr(dec, "func", None)
                if isinstance(f, ast.Attribute) and f.attr in ("get", "post", "put", "patch", "delete") and dec.args:
                    return f.attr.upper(), str(getattr(dec.args[0], "value", ""))
            return None

        def walk(node: ast.AST, route: "tuple[str, str] | None", where: str) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if child.name == helper:
                        continue  # its own definition
                    walk(child, route or route_of(child), where if route else child.name)
                    continue
                if isinstance(child, ast.Name) and child.id == helper:
                    door = route or ("?", where)
                    (readers if door[0] == "GET" else writers).add(door)
                walk(child, route, where)

        walk(ast.parse(text), None, "")
    return readers, writers


def test_the_shared_helpers_are_taken_by_exactly_these_readers_and_these_writers():
    readers, writers = _helper_doors()
    assert readers == READERS
    assert writers == WRITERS


def test_start_waits_two_minutes_for_the_folder_as_the_handbook_says():
    # "after two minutes of waiting it says the folder is busy" (23-c's
    # Handbook section): the lock's own bound.
    assert BG.GIT_LOCK_WAIT_S == 120.0


class Held:
    """The folder's lock held by another writer (a worker thread, through the
    real ``folder_locked``) until the block ends."""

    def __init__(self, folder: str) -> None:
        self.inside = threading.Event()
        self.gate = threading.Event()
        self.thread = threading.Thread(target=CK.folder_locked, args=(folder, self._hold), daemon=True)

    def _hold(self) -> None:
        self.inside.set()
        self.gate.wait(120)

    def __enter__(self) -> "Held":
        self.thread.start()
        assert self.inside.wait(120), "the other writer never held the lock"
        return self

    def __exit__(self, *_exc: object) -> None:
        self.gate.set()
        self.thread.join(120)


def test_the_check_fix_save_waits_for_the_folders_lock(tmp_path, monkeypatch):
    from iron_jarvis.hosted.ci_fix_app import AppSeat

    folder = tmp_path / "shop"
    folder.mkdir()
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    seat = AppSeat(None, SimpleNamespace(sid="app_h12", facts={"worktree": str(folder)}, harness="codex"))
    saved: list[str] = []
    with Held(str(folder)):
        with pytest.raises(B.GitRefused) as refused:
            seat.git_locked(lambda: saved.append("saved"))
    assert str(refused.value) == BG.GIT_BUSY
    assert saved == [], "the fix was saved while another wrote the folder"
    # The control: the folder free, it saves.
    assert seat.git_locked(lambda: "saved") == "saved"


def test_a_deleted_branch_sessions_own_copy_move_waits_for_the_folders_lock(tmp_path, monkeypatch):
    from iron_jarvis.harness import scoreboard as SB
    from iron_jarvis.hosted import service as SV
    from iron_jarvis.hosted import session_git as SG

    folder = tmp_path / "shop"
    folder.mkdir()
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    monkeypatch.setattr(SG, "facts_of", lambda row: {"branch": "ij/h12", "worktree": str(tmp_path / "copy")})
    monkeypatch.setattr(SG, "others_in_copy", lambda engine, row: False)
    moved: list[dict] = []
    monkeypatch.setattr(B, "remove_worktree",
                        lambda home, facts: moved.append(dict(facts)) or {"moved": True, "trash": "", "kept": ""})
    monkeypatch.setattr(SB, "settle_session", lambda *a, **k: 0)
    me = SimpleNamespace(engine=None, home=tmp_path)
    row = SimpleNamespace(id="app_h12", folder=str(folder))
    with Held(str(folder)):
        with pytest.raises(B.GitRefused):
            SV.HostedService._move_own_copy(me, row)
    assert moved == [], "the copy was moved while another wrote the folder"
    # The control: the folder free, it moves.
    assert SV.HostedService._move_own_copy(me, row)["branch"] == "ij/h12" and len(moved) == 1


@pytest.mark.skipif(GIT is None, reason="git is not installed")
async def test_a_rewind_waits_for_the_folders_lock_and_puts_nothing_back_meanwhile(app, repo, monkeypatch):
    """Review 5's own rewind test stayed green with this lock cut (H-12 ran
    it): the council's Start there was refused for another reason. Here the
    lock is held and the rewind itself is pressed."""
    from iron_jarvis.daemon.routes.build_app_branch import FOLDER_BUSY
    from tests.test_council_build_code_review5_v1 import writers

    svc = writers(app)
    row = codex_session(app, svc, repo)
    [at] = [e["at"] for e in svc.live[row.id].log.mine if e.get("type") == "user"]
    put_back: list[tuple] = []
    monkeypatch.setattr(CK, "restore", lambda *a, **k: put_back.append(a) or {
        "words": "Put back 1 file.", "back": 1, "before": ""})
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    body = {"to": at, "expect": "seen"}
    with Held(str(repo)):
        status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/rewind/files", body)
    assert (status, said.get("detail")) == (409, FOLDER_BUSY), said
    assert put_back == [], "the rewind wrote while another wrote the folder"
    # The control: the folder free, the rewind puts the files back.
    status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/rewind/files", body)
    assert status == 200 and len(put_back) == 1, said


@pytest.mark.skipif(GIT is None, reason="git is not installed")
async def test_a_git_action_waits_for_the_folders_lock_and_commits_nothing_meanwhile(app, repo, monkeypatch):
    """Review 5's own git action test stayed green with this lock cut (H-12
    ran it): its reply, started meanwhile, refused the Start either way."""
    from iron_jarvis.hosted import session_git as SG
    from tests.test_build_git_v1375 import git
    from tests.test_council_build_code_review5_v1 import writers

    svc = writers(app)
    row = codex_session(app, svc, repo)
    (repo / "notes.txt").write_text("my notes\n", encoding="utf-8", newline="\n")
    first = git("rev-parse", "HEAD", cwd=repo)
    committed: list[tuple] = []
    real = SG.folder_commit
    monkeypatch.setattr(SG, "folder_commit", lambda *a, **k: committed.append(a) or real(*a, **k))
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    body = {"message": "my notes", "paths": ["notes.txt"]}
    with Held(str(repo)):
        status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/git/commit", body)
    assert (status, said.get("detail")) == (409, BG.GIT_BUSY), said
    assert committed == [] and git("rev-parse", "HEAD", cwd=repo) == first
    # The control: the folder free, it commits.
    status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/git/commit", body)
    assert status == 200 and len(committed) == 1, said
    assert git("log", "-1", "--format=%s", cwd=repo) == "my notes"


@pytest.mark.skipif(GIT is None, reason="git is not installed")
async def test_a_council_keep_waits_for_the_folders_lock_and_lands_nothing_meanwhile(app, repo, monkeypatch):
    from iron_jarvis.harness import attempts as A
    from iron_jarvis.harness import council_hosts as H

    svc = host_tools(app)
    row = codex_session(app, svc, repo)
    host = H.host_for(app.state.platform.engine, row)
    kept: list[tuple] = []
    monkeypatch.setattr(A, "keep", lambda *a, **k: kept.append(a) or {"ok": True, "kept": "try1"})
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    body = {"thread": host.id, "turn_id": "bt_h12", "attempt": "try1"}
    with Held(str(repo)):
        status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/keep", body)
    assert status == 409, said
    assert kept == [], "Keep landed while another wrote the folder"
    assert svc.live[row.id].claim == "", "a refused Keep lets the session go"
    # The control: the folder free, Keep lands.
    status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/keep", body)
    assert status == 200 and len(kept) == 1, said
