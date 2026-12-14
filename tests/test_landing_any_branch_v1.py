"""25-c (R5.17): MERGE FROM ANYWHERE — real git, a scratch repository,
coding sessions on their own branches made by the real routes, the real
app's routes.

Pinned:
* DONE WHEN: a Build › Code session on its own branch, a Chat › Code
  session's branch and a night's passing task are merged TOGETHER from ONE
  preview (``GET /build/merge``): one landing, the night's task first, then
  the sessions in the order they were named; the press with that preview's
  id merges exactly those heads in a copy, runs the tests after each, moves
  the base once; every session records the merge, the Build › Code session
  is held while it runs and given back after;
* a head that moved after the preview is refused ("changed since you
  looked") with nothing merged and no record;
* what cannot be merged says why: a night task's card (merged with its
  night), a session in its folder directly, a session that is not there; a
  fix to Iron Jarvis itself is "not merged with the others" (left out with
  why when named with anything else), and merged alone from its own view;
* a night task's own session named again is the night's step, once.

A scratch home; never the running app, a model or a coding tool.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import board_act as BA
from iron_jarvis.daemon.routes import merge_any as MA
from iron_jarvis.daemon.routes import night_land as NL
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.harness import landing as L
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.harness import sessions as S
from iron_jarvis.hosted import session_git as SG
from iron_jarvis.hosted import store as HSTORE
from tests.test_build_git_v1375 import git, make_repo, new_branch_session, no_real_gh
from tests.test_build_sessions_v1367 import asgi

pytestmark = pytest.mark.usefixtures("no_network")

NIGHT = "2026-11-21"
PY = sys.executable
PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_{n}(self):\n        self.assertTrue(True)\n"


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    no_real_gh(monkeypatch)


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


@pytest.fixture()
def repo(tmp_path) -> Path:
    r = make_repo(tmp_path / "shop")
    (r / ".gitignore").write_bytes(b"__pycache__/\n")
    git("add", "-A", cwd=r)
    git("commit", "-q", "-m", "ignore caches", cwd=r)
    return r


def keep_command(app, repo: Path) -> None:
    FD.save_checks(app.state.platform.engine, str(repo), {
        "command": f'"{PY}" -m unittest discover -q', "confirmed_at": "2026-11-21T07:00:00Z", "source": "chat"})


async def code_branch(app, repo: Path, files: dict[str, str], title: str) -> dict:
    """A Chat › Code session on its own branch (the real route) with
    ``files`` committed on it."""
    view = await new_branch_session(app, repo)
    sid = view["id"]
    wt = Path(view["git"]["worktree"])
    for rel, text in files.items():
        (wt / rel).write_bytes(text.encode("utf-8"))
    git("add", "-A", cwd=wt)
    git("commit", "-q", "-m", title, cwd=wt)
    with session_scope(app.state.platform.engine) as db:
        r = db.get(ChatThreadRecord, sid)
        r.title = title
        db.add(r)
        db.commit()
    return {"sid": sid, "wt": wt, "branch": view["git"]["branch"], "card": f"code:{sid}"}


def night_task(app, repo: Path, s: dict, title: str, *, position: int) -> str:
    """The night task record of a session that passed, and its morning facts."""
    engine = app.state.platform.engine
    begun = datetime(2026, 11, 21, 23, 0) + timedelta(minutes=position)
    with session_scope(engine) as db:
        rec = N.NightTaskRecord(
            folder=str(repo), words=title, position=position, state="done", thread_id=s["sid"],
            branch=s["branch"], night=NIGHT,
            morning_json=json.dumps({"tests": "passed", "tests_trusted": True, "files": 1,
                                     "commit": {"sha": "abc1234", "subject": title}}),
            started_at=begun, ended_at=begun + timedelta(minutes=5),
        )
        db.add(rec)
        db.commit()
        return rec.id


def summary(app, task_ids: list[str]) -> None:
    engine = app.state.platform.engine
    rows = [M.summary_row(N.get_task(engine, t)) for t in task_ids]
    assert M.make_summary(engine, NIGHT, rows)


def url(cards: list[str], night: str = "") -> str:
    q = "&".join(f"card={quote(c)}" for c in cards)
    if night:
        q = (q + "&" if q else "") + f"night={quote(night)}"
    return f"/build/merge?{q}"


async def finished(app, rid: str) -> dict:
    end = time.monotonic() + 240
    rec: dict = {}
    while time.monotonic() < end:
        status, rec = await asgi(app, "GET", f"/build/night/land/{rid}")
        assert status == 200, rec
        if rec["state"] not in (L.RUNNING, L.MOVING):
            return rec
        await asyncio.sleep(0.2)
    raise AssertionError(f"the merge did not end: {rec}")


def land_count(app) -> int:
    from sqlmodel import select

    with session_scope(app.state.platform.engine) as db:
        return len(db.exec(select(L.LandRecord.id)).all())


# --------------------------------------------------------------------------- #
# done when: a Build › Code branch and a night branch merge from one preview
# --------------------------------------------------------------------------- #


async def test_a_build_code_branch_a_chat_code_branch_and_a_night_task_merge_together_from_one_preview(
        app, repo, monkeypatch):
    from iron_jarvis.hosted import service as HS

    from ._build_app_helpers_v1409 import stop_all
    from .test_build_app_history_v1418 import fake_tool

    keep_command(app, repo)
    engine = app.state.platform.engine
    svc = HS.service_for(app.state.platform)
    fake_tool(svc, monkeypatch)
    try:
        night = await code_branch(app, repo, {"n.py": "N = 1\n", "test_n.py": PASSING.format(n="n")}, "Add n")
        tid = night_task(app, repo, night, "Add n", position=1)
        summary(app, [tid])

        status, made = await asgi(app, "POST", "/build/app/sessions",
                                  {"harness": "codex", "folder": str(repo), "branch": True})
        assert status == 201, made
        tool_sid = made["id"]
        twt = Path(made["git"]["worktree"])
        (twt / "t.py").write_bytes(b"T = 1\nT2 = 2\n")
        (twt / "test_t.py").write_bytes(PASSING.format(n="t").encode("utf-8"))
        git("add", "-A", cwd=twt)
        git("commit", "-q", "-m", "Add t", cwd=twt)
        tool_head = git("rev-parse", "HEAD", cwd=twt)

        code = await code_branch(app, repo, {"c.py": "C = 1\n", "test_c.py": PASSING.format(n="c")}, "Add c")
        code_head = git("rev-parse", "HEAD", cwd=code["wt"])
        night_head = git("rev-parse", "HEAD", cwd=night["wt"])

        before = git("rev-parse", "main", cwd=repo)
        # The night's own session named again is the night's step, once.
        cards = [f"tool:{tool_sid}", code["card"], night["card"]]
        status, look = await asgi(app, "GET", url(cards, "last"))
        assert status == 200, look
        assert look["night"] == NIGHT and look["refused"] == [], look
        [land] = look["landings"]
        assert land["blocked"] == "" and land["into"].startswith("main"), land
        steps = land["steps"]
        assert [s["task_id"] for s in steps] == [tid, f"tool:{tool_sid}", code["card"]], steps
        assert [s["head"] for s in steps] == [night_head, tool_head, code_head], steps
        assert all(s["ready"] for s in steps), steps
        assert [s["thread_id"] for s in steps] == [night["sid"], NL.HOSTED_PREFIX + tool_sid, code["sid"]]
        assert {f["path"] for f in steps[1]["files"]} == {"t.py", "test_t.py"}, steps[1]
        assert land["button"] == "Merge all 3" and land["id"], land
        # Reads only: nothing merged, no record.
        assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0

        seen: list[str] = []
        real_run = NL._run  # noqa: SLF001

        async def watched(d, rid, target, thread_ids, stop, on_end=None):
            seen.append(svc.live[tool_sid].claim)
            return await real_run(d, rid, target, thread_ids, stop, on_end)

        monkeypatch.setattr(NL, "_run", watched)
        status, started = await asgi(app, "POST", "/build/merge",
                                     {"cards": cards, "night": "last", "preview_id": land["id"]})
        assert status == 202, started
        rec = await finished(app, started["merge"]["id"])
        assert rec["state"] == L.MERGED and rec["merged"] == 3, rec
        assert rec["night"] == NIGHT
        assert [s["task_id"] for s in rec["steps"]] == [tid, f"tool:{tool_sid}", code["card"]]
        assert seen == [BA.CLAIM_MERGE], "the Build › Code session is held while it merges"
        assert svc.live[tool_sid].claim == "", "and given back when it ends"
        for name in ("n.py", "t.py", "c.py"):
            assert (repo / name).is_file(), name
        # The base moved once: three merges on its first-parent line, no more.
        assert len(git("rev-list", "--first-parent", f"{before}..main", cwd=repo).split()) == 3
        # Every session records its merge.
        assert SG.facts_of(HSTORE.get(engine, tool_sid))["merged_into"] == "main"
        for sid in (night["sid"], code["sid"]):
            facts = B.facts_of(S._setup(S.get_row(engine, sid)))  # noqa: SLF001
            assert facts["merged_into"] == "main" and facts["merged_at"], facts
        # Nothing is pushed (D-25.3): no remote was ever named.
        assert git("remote", cwd=repo) == ""
    finally:
        await stop_all(app)


async def test_a_session_merged_from_its_branch_view_is_never_pushed(app, repo, tmp_path):
    """D-25.3: with a real remote that holds main, merging a session's
    branch moves main on this PC only; the remote's main is unchanged."""
    keep_command(app, repo)
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    remote_before = git("rev-parse", "main", cwd=bare)
    code = await code_branch(app, repo, {"p.py": "P = 1\n", "test_p.py": PASSING.format(n="p")}, "Add p")
    status, look = await asgi(app, "GET", url([code["card"]]))
    assert status == 200, look
    [land] = look["landings"]
    assert land["button"] == "Merge it" and land["id"], land
    status, started = await asgi(app, "POST", "/build/merge", {"cards": [code["card"]], "preview_id": land["id"]})
    assert status == 202, started
    rec = await finished(app, started["merge"]["id"])
    assert rec["state"] == L.MERGED and rec["merged"] == 1, rec
    assert rec["night"] == L.BOARD_NIGHT
    assert (repo / "p.py").is_file()
    assert git("rev-parse", "main", cwd=repo) != remote_before
    assert git("rev-parse", "main", cwd=bare) == remote_before
    assert git("rev-parse", "origin/main", cwd=repo) == remote_before


async def test_a_head_that_moved_after_the_preview_is_refused_with_nothing_merged(app, repo):
    keep_command(app, repo)
    code = await code_branch(app, repo, {"a.py": "A = 1\n", "test_a.py": PASSING.format(n="a")}, "Add a")
    status, look = await asgi(app, "GET", url([code["card"]]))
    assert status == 200, look
    [land] = look["landings"]
    assert land["ready"] == 1 and land["id"], land
    (code["wt"] / "a.py").write_bytes(b"A = 2\n")
    git("commit", "-q", "-am", "more", cwd=code["wt"])
    before = git("rev-parse", "main", cwd=repo)
    status, out = await asgi(app, "POST", "/build/merge", {"cards": [code["card"]], "preview_id": land["id"]})
    assert status == 409, out
    assert out["detail"] == L.CHANGED_SINCE.format(base="main"), out
    assert out["preview"]["landings"][0]["id"] != land["id"]
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0
    # No id at all: read the preview first.
    status, out = await asgi(app, "POST", "/build/merge", {"cards": [code["card"]]})
    assert status == 400 and out["detail"] == MA.LOOK_FIRST, out
    assert land_count(app) == 0


async def test_what_cannot_be_merged_says_why_and_a_fix_is_not_merged_with_the_others(app, repo):
    from iron_jarvis.improve.models import SelfFixRecord

    keep_command(app, repo)
    engine = app.state.platform.engine
    fix = await code_branch(app, repo, {"f.py": "F = 1\n", "test_f.py": PASSING.format(n="f")}, "Fix Jarvis")
    other = await code_branch(app, repo, {"o.py": "O = 1\n", "test_o.py": PASSING.format(n="o")}, "Add o")
    with session_scope(engine) as db:
        db.add(SelfFixRecord(id="fix-1", title="Fix Jarvis", thread_id=fix["sid"], status="ready"))
        db.commit()

    # Named with another: the fix is listed with why, never a step.
    status, look = await asgi(app, "GET", url([fix["card"], other["card"]]))
    assert status == 200, look
    [land] = look["landings"]
    assert [s["task_id"] for s in land["steps"]] == [other["card"]], land
    assert {x["task_id"]: x["why"] for x in land["left"]} == {fix["card"]: L.SELF_FIX_WHY}, land
    # Alone, in its own Branch view: the person who read it merges it.
    status, alone = await asgi(app, "GET", url([fix["card"]]))
    assert status == 200, alone
    assert [s["task_id"] for s in alone["landings"][0]["steps"]] == [fix["card"]]

    # A night task's card, a session that is not there, a pull request.
    status, look = await asgi(app, "GET", url(["night:abc", "code:nope", "pr:x"]))
    assert status == 200, look
    why = {x["card"]: x["why"] for x in look["refused"]}
    assert why["night:abc"] == MA.NIGHT_CARD
    assert why["code:nope"] == MA.NO_SESSION
    assert "not one" in why["pr:x"]
    assert look["landings"] == []

    # Nothing asked at all, and a night with no summary.
    status, out = await asgi(app, "GET", "/build/merge")
    assert status == 400 and out["detail"] == MA.NO_WORK, out
    status, out = await asgi(app, "GET", url([], "last"))
    assert status == 404 and out["detail"] == MA.NO_NIGHT_YET, out
    status, out = await asgi(app, "GET", url([], "2026-01-01"))
    assert status == 404 and out["detail"] == MA.NO_SUMMARY, out
    assert land_count(app) == 0


async def test_an_attempt_a_council_host_and_an_archived_session_are_refused_with_why(app, repo):
    """Named by its card, each is refused in words and nothing is read
    further: an attempt (its kept attempt is on its session's branch), a
    Build › Code council's attempt row, a council's hidden host, and an
    archived session."""
    from datetime import timezone

    from iron_jarvis.harness import council_hosts as CH

    keep_command(app, repo)
    engine = app.state.platform.engine
    host = await code_branch(app, repo, {"h.py": "H = 1\n"}, "Council host")
    gone = await code_branch(app, repo, {"g.py": "G = 1\n"}, "Archived work")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, host["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup[CH.HOST_KEY] = {"kind": CH.KIND_BUILD_CODE, "of": "hs-1"}
        r.setup_json = json.dumps(setup)
        db.add(r)
        g = db.get(ChatThreadRecord, gone["sid"])
        g.archived_at = datetime.now(timezone.utc)
        db.add(g)
        db.commit()
    # A Build › Code council's attempt row (review 4): one attempt of several,
    # never merged on its own.
    attempt = HSTORE.create(engine, harness="codex", folder=str(repo), council_of="t1:cn-1", title="Attempt 1")
    cards = ["attempt:a1", host["card"], gone["card"], f"tool:{attempt.id}"]
    status, look = await asgi(app, "GET", url(cards))
    assert status == 200, look
    why = {x["card"]: x["why"] for x in look["refused"]}
    assert why == {"attempt:a1": MA.ATTEMPT_MERGE, host["card"]: MA.COUNCIL_HOST,
                   gone["card"]: BA.ARCHIVED_WORK, f"tool:{attempt.id}": MA.ATTEMPT_MERGE}, why
    assert look["landings"] == [] and land_count(app) == 0


async def test_a_session_in_its_folder_directly_has_no_branch_to_merge(app, repo):
    status, view = await asgi(app, "POST", "/build/sessions", {"folder": str(repo), "branch": False})
    assert status == 201, view
    status, look = await asgi(app, "GET", url([f"code:{view['id']}"]))
    assert status == 200, look
    assert look["refused"] == [{"card": f"code:{view['id']}", "why": BA.MERGE_NO_BRANCH}], look


async def test_a_sessions_merge_records_are_read_without_git_in_every_state_its_branch_view_shows(
        app, repo, monkeypatch):
    """Review 6 of 25-c: chat sends the person to the session's Branch view
    for a merge of sessions' own branches (its result, its Undo, why an Undo
    is refused). ``GET /build/merge?card=…&records=1`` answers that card's
    records under the board's key, newest first, with no git call — also
    once the session is merged and once it is archived (its copy of the
    folder removed). A night's record and another session's are not its."""
    from datetime import timezone

    engine = app.state.platform.engine
    code = await code_branch(app, repo, {"r.py": "R = 1\n"}, "Add r")
    other = await code_branch(app, repo, {"q.py": "Q = 1\n"}, "Add q")
    step = {"task_id": code["card"], "thread_id": code["sid"], "title": "Add r", "state": L.STEP_MERGED}
    older = L.create_record(engine, night=L.BOARD_NIGHT, folder=str(repo), repo=str(repo), base="main",
                            state=L.STOPPED, steps_json=json.dumps([step]), words="Stopped.")
    newer = L.create_record(engine, night=L.BOARD_NIGHT, folder=str(repo), repo=str(repo), base="main",
                            state=L.MERGED, steps_json=json.dumps([step]), words="Merged 1 branch into main.")
    with session_scope(engine) as db:
        rec = db.get(L.LandRecord, older["id"])
        rec.created_at = rec.created_at - timedelta(minutes=5)
        db.add(rec)
        db.commit()
    L.create_record(engine, night=NIGHT, folder=str(repo), repo=str(repo), base="main", state=L.MERGED,
                    steps_json=json.dumps([step]), words="A night's merge.")
    L.create_record(engine, night=L.BOARD_NIGHT, folder=str(repo), repo=str(repo), base="main", state=L.MERGED,
                    steps_json=json.dumps([{**step, "task_id": other["card"]}]), words="Another session's.")

    def no_git(*_a, **_k):
        raise AssertionError("the records are read with no git call")

    monkeypatch.setattr(B, "_g", no_git)
    status, out = await asgi(app, "GET", url([code["card"]]) + "&records=1")
    assert status == 200, out
    assert [m["id"] for m in out["merges"]] == [newer["id"], older["id"]], out
    assert out["merges"][0]["words"] == "Merged 1 branch into main." and "landings" not in out, out
    # Archived (its copy of the folder removed): still its records.
    with session_scope(engine) as db:
        g = db.get(ChatThreadRecord, code["sid"])
        g.archived_at = datetime.now(timezone.utc)
        db.add(g)
        db.commit()
    status, out = await asgi(app, "GET", url([code["card"]]) + "&records=1")
    assert status == 200 and [m["id"] for m in out["merges"]] == [newer["id"], older["id"]], out
    # A card that is not a session's matches nothing.
    status, out = await asgi(app, "GET", url(["night:abc", "pr:x"]) + "&records=1")
    assert status == 200 and out == {"merges": []}, out


def test_the_board_and_merge_all_read_the_same_preview():
    """One reader of a folder's landing (``landing._preview_group``): Merge
    all's ``preview`` and the board's ``preview_branch`` are this preview
    with the night's rows only, and with one session."""
    import inspect

    assert "_landings(" in inspect.getsource(L.preview)
    assert "_preview_group(" in inspect.getsource(L.preview_branch)
    assert "_landings(" in inspect.getsource(L.preview_for)
