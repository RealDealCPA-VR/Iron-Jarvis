"""24-b (R4.12): ACT FROM THE BOARD — real git, a scratch repository, coding
sessions on their own branches made by the real route, the real app's routes.

Pinned:
* the drop rule (``harness/board.acts_of``): which card may go on Tonight's
  list, which may be merged, what Stop ends;
* a drop on Queued queues ONCE: the look before the press writes nothing, the
  press makes one task that CARRIES ON a Needs you session (no new session),
  a second press is refused, and so is a race of presses under the record
  lock; the board then shows ONE card for that work, in Queued;
* the task starts in THAT session under the night posture (its turn is
  started by night and ``running_task_for`` names the task), never a new
  session;
* a drop on Merged without the merge card's id is refused, and so is an id
  the card never showed, with nothing merged; the card's own id merges the
  one branch (25-a's merge: in a copy, the tests after it, the base moved
  once) and the card moves to Merged;
* a drop between other lanes changes nothing on the daemon: a Needs you
  card is not merged, a pull request and one attempt are not queued, the
  look writes no task;
* a task that carries on a session keeps its folder and model;
* 25-a's one writer of a merge's facts reaches a Build › Code session too
  (``app:<id>``), and its Undo removes the merge.

A scratch home; never the running app, a model or a coding tool.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import board_act as BA
from iron_jarvis.daemon.routes import night_land as NL
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.harness import landing as L
from iron_jarvis.harness import night as N
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.hosted import session_git as SG
from iron_jarvis.hosted import store as HSTORE
from tests.test_build_git_v1375 import git, make_repo, new_branch_session, no_real_gh
from tests.test_build_sessions_v1367 import asgi, setup_of

pytestmark = pytest.mark.usefixtures("no_network")

PY = sys.executable
PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_{n}(self):\n        self.assertTrue(True)\n"


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    no_real_gh(monkeypatch)
    BD.forget_cache()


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


async def branch_work(app, repo: Path, files: dict[str, str], title: str, *, check: str) -> dict:
    """A Chat › Code session on its own branch (the real route) with
    ``files`` committed on it and one reply on record whose check
    ``check`` (passed: Ready to review; failed: Needs you)."""
    view = await new_branch_session(app, repo)
    sid = view["id"]
    wt = Path(view["git"]["worktree"])
    for rel, text in files.items():
        (wt / rel).write_bytes(text.encode("utf-8"))
    git("add", "-A", cwd=wt)
    git("commit", "-q", "-m", title, cwd=wt)
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, sid)
        r.title = title
        db.add(r)
        db.commit()
    assert SB.note(engine, session_id=sid, ref=f"{sid}:t1", folder=str(repo), surface=SB.SURFACE_CODE,
                   tool=SB.TOOL_JARVIS, checked=check)
    BD.forget_cache()
    return {"sid": sid, "wt": wt, "branch": view["git"]["branch"], "card": f"code:{sid}"}


async def board(app) -> list[dict]:
    BD.forget_cache()
    status, out = await asgi(app, "GET", "/board/coding")
    assert status == 200, out
    return out["cards"]


def card_of(cards: list[dict], cid: str) -> dict:
    return next(c for c in cards if c["id"] == cid)


def night_rows(app) -> list[dict]:
    return N.list_tasks(app.state.platform.engine)


def thread_count(app) -> int:
    with session_scope(app.state.platform.engine) as db:
        return len(db.exec(__import__("sqlmodel").select(ChatThreadRecord.id)).all())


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


# --------------------------------------------------------------------------- #
# the drop rule, pure
# --------------------------------------------------------------------------- #


def test_the_drop_rule_says_what_each_card_allows():
    acts = BD.acts_of
    # Tonight: a session not already on the list, not in Queued, with a folder.
    assert acts("code", BD.NEEDS_YOU)["tonight"] is True
    assert acts("code", BD.READY)["tonight"] is True
    assert acts("code", BD.QUEUED)["tonight"] is False
    assert acts("code", BD.NEEDS_YOU, on_list=True)["tonight"] is False
    assert acts("code", BD.NEEDS_YOU, folderless=True)["tonight"] is False
    assert acts("tool", BD.READY)["tonight"] is True
    assert acts("tool", BD.QUEUED)["tonight"] is False
    assert acts("tool", BD.READY, on_list=True)["tonight"] is False
    assert acts("night", BD.NEEDS_YOU)["tonight"] is True
    assert acts("night", BD.NEEDS_YOU, from_issue=True)["tonight"] is False
    assert acts("night", BD.QUEUED, on_list=True)["tonight"] is False
    assert acts("pr", BD.READY)["tonight"] is False
    assert acts("attempt", BD.NEEDS_YOU)["tonight"] is False
    # Merge: a session in Ready to review on its own unmerged branch with a base.
    ok = {"own_branch": True, "base": "main"}
    assert acts("code", BD.READY, **ok)["merge"] is True
    assert acts("tool", BD.READY, **ok)["merge"] is True
    assert acts("code", BD.NEEDS_YOU, **ok)["merge"] is False
    assert acts("code", BD.WORKING, **ok)["merge"] is False
    assert acts("code", BD.READY, own_branch=False, base="main")["merge"] is False
    assert acts("code", BD.READY, own_branch=True, base="")["merge"] is False
    assert acts("code", BD.READY, merged=True, **ok)["merge"] is False
    assert acts("pr", BD.READY, **ok)["merge"] is False
    assert acts("night", BD.READY, **ok)["merge"] is False
    # Stop: only while it works.
    assert acts("code", BD.WORKING, stop="turn")["stop"] == "turn"
    assert acts("code", BD.NEEDS_YOU, stop="turn")["stop"] == ""
    assert acts("code", BD.WORKING, stop="bogus")["stop"] == ""


def test_a_card_id_is_read_strictly():
    assert BA.parse_card("code:abc") == ("code", "abc")
    assert BA.parse_card("attempt:t1:i2") == ("attempt", "t1:i2")
    assert BA.parse_card("lane:queued") == ("", "")
    assert BA.parse_card("code:") == ("", "")
    assert BA.parse_card("code:" + "x" * 301) == ("", "")


# --------------------------------------------------------------------------- #
# a drop on Queued
# --------------------------------------------------------------------------- #


async def test_a_needs_you_session_dropped_on_queued_becomes_one_task_that_carries_it_on(
        app, repo, monkeypatch):
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Fix the cart", check="failed")
    cards = await board(app)
    card = card_of(cards, s["card"])
    assert card["lane"] == BD.NEEDS_YOU and card["tonight"] is True and card["merge"] is False

    # The look before the press: its words, and nothing written.
    status, look = await asgi(app, "GET", f"/board/coding/tonight?card={s['card']}")
    assert status == 200, look
    assert look["refused"] == "" and look["continues"] is True and look["kind"] == "continue"
    assert look["words"] == "Carry on with: Fix the cart"
    assert look["sentence"] == BA.S_CONTINUE.format(branch=s["branch"])
    assert look["from"] == {"kind": "code", "id": s["sid"]}
    assert night_rows(app) == []

    threads = thread_count(app)
    status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 201, task
    assert task["continue_thread"] == s["sid"] and task["from_card"] == s["card"]
    assert task["words"] == "Carry on with: Fix the cart"
    assert Path(task["folder"]) == repo
    # Once: a second press is refused in words, and nothing more is queued.
    status, again = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 409 and again["detail"] == N.CARD_ON_LIST
    status, look = await asgi(app, "GET", f"/board/coding/tonight?card={s['card']}")
    assert look["refused"] == N.CARD_ON_LIST
    assert [t["id"] for t in night_rows(app)] == [task["id"]]

    # ONE card for that work, in Queued.
    cards = await board(app)
    mine = [c for c in cards if c.get("thread_id") == s["sid"]]
    assert len(mine) == 1 and mine[0]["id"] == s["card"] and mine[0]["lane"] == BD.QUEUED
    assert mine[0]["tonight"] is False

    # It starts IN that session, under the night posture.
    from iron_jarvis.daemon.routes import build as build_routes
    from iron_jarvis.daemon.routes import night as night_routes

    seen: list[dict] = []

    async def fake_turn(d, thread, text, turn_id, *, started_by="", model_note="", **kw):
        seen.append({"thread": thread, "text": text, "by": started_by,
                     "running": N.running_task_for(d.platform.engine, thread)})

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)
    # (Its session's model is pay-per-use; this test's limit allows it.)
    monkeypatch.setattr(night_routes, "pay_problem", lambda platform, provider, model: "")
    started = await night_routes.start_task(app.state.d, N.get_task(app.state.platform.engine, task["id"]))
    got = N.get_task(app.state.platform.engine, task["id"])
    assert started is True, (got["state"], got.get("notes"))
    assert len(seen) == 1 and seen[0]["thread"] == s["sid"] and seen[0]["by"] == N.BY_NIGHT
    assert seen[0]["text"] == "Carry on with: Fix the cart"
    assert seen[0]["running"] is not None and seen[0]["running"]["id"] == task["id"]
    assert thread_count(app) == threads, "no new session"
    now = N.get_task(app.state.platform.engine, task["id"])
    assert now["thread_id"] == s["sid"] and now["branch"] == s["branch"] and now["state"] == N.RUNNING


async def test_a_carry_on_is_held_to_its_sessions_own_model_pay_limit(app, repo, monkeypatch):
    """The session's model is pay-per-use and the limit is nothing: refused
    in words at the start, and no turn starts."""
    from iron_jarvis.daemon.routes import build as build_routes
    from iron_jarvis.daemon.routes import night as night_routes

    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Paid", check="failed")
    status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 201, task
    seen: list[str] = []

    async def fake_turn(d, thread, *a, **kw):
        seen.append(thread)

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)
    started = await night_routes.start_task(app.state.d, N.get_task(app.state.platform.engine, task["id"]))
    got = N.get_task(app.state.platform.engine, task["id"])
    assert started is False and seen == []
    assert got["state"] == N.FAILED and "billed per use" in got["notes"][-1]["text"]


@pytest.mark.parametrize("carries_on", [True, False], ids=["carry-on", "new-task"])
async def test_a_race_of_presses_queues_one_task(app, repo, carries_on):
    """Six presses at once on one card: one task. A card that makes a NEW
    task (a Build › Code card) is held by its card id alone."""
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Race", check="failed")
    engine = app.state.platform.engine
    got: list[str] = []
    refused: list[str] = []
    gate = threading.Barrier(6)
    card = s["card"] if carries_on else "tool:app_race"

    def press():
        gate.wait()
        try:
            t = N.add_task(engine, folder=str(repo), words="Carry on with: Race", from_card=card,
                           continue_thread=s["sid"] if carries_on else "")
            got.append(t["id"])
        except N.NightRefused as exc:
            refused.append(str(exc))

    threads = [threading.Thread(target=press) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(got) == 1 and refused == [N.CARD_ON_LIST] * 5
    assert len(night_rows(app)) == 1


@pytest.mark.parametrize("carries_on", [True, False], ids=["carry-on", "new-task"])
async def test_a_second_press_waits_for_the_record_lock_between_the_first_ones_check_and_its_write(
        app, repo, monkeypatch, carries_on):
    """The race made certain (no timing): the first press is held INSIDE its
    transaction, after its duplicate check and before its write, until the
    second press has either asked for the record lock or reached the write
    itself. Under the lock the second waits, then sees the first's row and is
    refused: one task. Without the lock both write."""
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Held", check="failed")
    engine = app.state.platform.engine
    card = s["card"] if carries_on else "tool:app_held"
    inside = threading.Event()
    go = threading.Event()
    calls: list[str] = []
    second: dict[str, threading.Thread] = {}
    real_insert = N._insert_task  # noqa: SLF001
    real_lock = N._RECORD_LOCK  # noqa: SLF001

    class SpyLock:
        def __enter__(self):
            if threading.current_thread() is second.get("t"):
                go.set()  # the second press asked for the lock
            return real_lock.__enter__()

        def __exit__(self, *exc):
            return real_lock.__exit__(*exc)

    def held_insert(db, **kw):
        calls.append(threading.current_thread().name)
        if len(calls) == 1:
            inside.set()
            assert go.wait(60), "the second press neither asked for the lock nor reached the write"
        else:
            go.set()  # the second press reached the write: no lock held it
        return real_insert(db, **kw)

    monkeypatch.setattr(N, "_RECORD_LOCK", SpyLock())
    monkeypatch.setattr(N, "_insert_task", held_insert)
    got: list[str] = []
    refused: list[str] = []
    errors: list[BaseException] = []

    def press():
        try:
            t = N.add_task(engine, folder=str(repo), words="Carry on with: Held", from_card=card,
                           continue_thread=s["sid"] if carries_on else "")
            got.append(t["id"])
        except N.NightRefused as exc:
            refused.append(str(exc))
        except BaseException as exc:  # noqa: BLE001 — a write that collided
            errors.append(exc)

    first = threading.Thread(target=press, name="first")
    first.start()
    assert inside.wait(60)
    second["t"] = threading.Thread(target=press, name="second")
    second["t"].start()
    first.join(60)
    second["t"].join(60)
    assert (len(got), refused, errors) == (1, [N.CARD_ON_LIST], []), (got, refused, errors)
    assert calls == ["first"]
    assert len(night_rows(app)) == 1


async def test_a_session_whose_night_task_already_runs_is_not_queued_again(app, repo):
    """The same work by another door: a night task whose session it is."""
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Busy", check="failed")
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        db.add(N.NightTaskRecord(folder=str(repo), words="w", position=1, state=N.RUNNING, thread_id=s["sid"]))
        db.commit()
    status, out = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 409 and out["detail"] == N.CARD_ON_LIST
    assert len(night_rows(app)) == 1


async def test_a_carry_on_task_keeps_its_session_folder_and_model(app, repo):
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Keep", check="failed")
    status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]},
                                                            "provider": "anthropic", "model": "x"})
    assert status == 409 and task["detail"] == N.CONTINUE_MODEL
    status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 201, task
    engine = app.state.platform.engine
    for change in ({"folder": str(repo.parent)}, {"provider": "anthropic"}, {"model": "y"}, {"account": "z"}):
        with pytest.raises(N.NightRefused):
            N.edit_task(engine, task["id"], change)
    # Its own words may change.
    assert N.edit_task(engine, task["id"], {"words": "Carry on, and add a test"})["words"] == (
        "Carry on, and add a test")


async def test_a_session_whose_folder_runs_night_work_sealed_is_carried_on_only_when_it_is_sealed(
        app, repo, monkeypatch):
    """A night task never runs unsealed in a folder whose night work is
    sealed: an unsealed session is refused (at the press and again at the
    start); a session the user sealed (29-b) carries on in its own room."""
    from iron_jarvis.daemon.routes import build as build_routes
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night_room as NR
    from iron_jarvis.sandbox import room as R

    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Sealed", check="failed")
    monkeypatch.setattr(NR, "decide", lambda config, engine, task, places=(): (object(), ""))
    status, out = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 409 and out["detail"] == BA.CONTINUE_SEALED
    assert night_rows(app) == []

    engine = app.state.platform.engine
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, s["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup[R.SWITCH_KEY] = True
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    status, look = await asgi(app, "GET", f"/board/coding/tonight?card={s['card']}")
    assert look["refused"] == "" and look["sentence"].endswith(BA.S_SEALED)
    status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": s["sid"]}})
    assert status == 201, task

    seen: list[str] = []

    async def fake_turn(d, thread, *a, **kw):
        seen.append(thread)

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)
    monkeypatch.setattr(night_routes, "pay_problem", lambda platform, provider, model: "")
    started = await night_routes.start_task(app.state.d, N.get_task(engine, task["id"]))
    assert started is True and seen == [s["sid"]]
    assert task["id"] not in night_routes._NOT_SEALED_WHY

    # The session's room was turned off before the night: the start refuses.
    with session_scope(engine) as db:
        db.add(N.NightTaskRecord(folder=str(repo), words="w", position=9, state=N.QUEUED,
                                 continue_thread=s["sid"], from_card="code:other", id="night_again"))
        db.commit()
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, s["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup.pop(R.SWITCH_KEY, None)
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    started = await night_routes.start_task(app.state.d, N.get_task(engine, "night_again"))
    assert started is False and seen == [s["sid"]]
    assert BA.CONTINUE_SEALED in N.get_task(engine, "night_again")["notes"][-1]["text"]


# --------------------------------------------------------------------------- #
# a drop on Merged
# --------------------------------------------------------------------------- #


async def test_a_drop_on_merged_needs_the_cards_own_id_and_then_merges_that_one_branch(app, repo):
    FD.save_checks(app.state.platform.engine, str(repo), {
        "command": f'"{PY}" -m unittest discover -q', "confirmed_at": "2026-12-06T07:00:00Z", "source": "chat"})
    s = await branch_work(app, repo, {"a.py": "A = 1\n", "test_a.py": PASSING.format(n="a")}, "Add a",
                          check="passed")
    card = card_of(await board(app), s["card"])
    assert card["lane"] == BD.READY and card["merge"] is True
    before = git("rev-parse", "main", cwd=repo)

    # No id: refused, nothing merged.
    status, out = await asgi(app, "POST", "/board/coding/merge", {"card": s["card"]})
    assert status == 400 and out["detail"] == BA.LOOK_FIRST
    # An id the card never showed: refused, nothing merged.
    status, out = await asgi(app, "POST", "/board/coding/merge", {"card": s["card"], "preview_id": "lp_made_up"})
    assert status == 409 and "changed since you looked" in out["detail"]
    assert git("rev-parse", "main", cwd=repo) == before
    assert L.records_for_night(app.state.platform.engine, L.BOARD_NIGHT) == []

    # The merge card: what will be merged, with its id.
    status, look = await asgi(app, "GET", f"/board/coding/merge?card={s['card']}")
    assert status == 200, look
    land = look["landing"]
    assert land["button"] == "Merge it" and land["id"].startswith("lp_") and land["blocked"] == ""
    [step] = land["steps"]
    assert step["commits"][0]["subject"] == "Add a" and step["ready"] is True
    assert {f["path"] for f in step["files"]} == {"a.py", "test_a.py"}
    assert git("rev-parse", "main", cwd=repo) == before, "a look merges nothing"

    status, started = await asgi(app, "POST", "/board/coding/merge", {"card": s["card"], "preview_id": land["id"]})
    assert status == 202, started
    rec = await finished(app, started["merge"]["id"])
    assert rec["state"] == L.MERGED and rec["merged"] == 1, rec
    assert (repo / "a.py").read_bytes() == b"A = 1\n"
    assert git("rev-parse", "main", cwd=repo) != before
    facts = setup_of(app, s["sid"])["git"]
    assert facts["merged_into"] == "main" and facts["merged_at"]
    assert card_of(await board(app), s["card"])["lane"] == BD.MERGED
    # A second merge of it is refused: it is not ready to review any more.
    status, out = await asgi(app, "GET", f"/board/coding/merge?card={s['card']}")
    assert status == 409 and out["detail"] == BA.MERGE_ONLY_READY


async def test_a_build_code_card_merges_from_the_board_and_its_own_hold_is_not_busy(app, repo, monkeypatch):
    """24-b review: a Build › Code session on its own branch (the real route,
    a stand-in tool) is merged from the board. The board HOLDS the session
    before it starts the merge; that hold is the press's own, never "busy".
    While the merge runs, the session is held (another press is refused) and
    the hold is given back when it ends. Its new night task makes its card
    offer Queued no more."""
    from iron_jarvis.hosted import service as HS
    from iron_jarvis.hosted import words as HW

    from ._build_app_helpers_v1409 import stop_all
    from .test_build_app_history_v1418 import fake_tool

    FD.save_checks(app.state.platform.engine, str(repo), {
        "command": f'"{PY}" -m unittest discover -q', "confirmed_at": "2026-12-06T07:00:00Z", "source": "chat"})
    svc = HS.service_for(app.state.platform)
    fake_tool(svc, monkeypatch)
    try:
        status, made = await asgi(app, "POST", "/build/app/sessions",
                                  {"harness": "codex", "folder": str(repo), "branch": True})
        assert status == 201, made
        sid = made["id"]
        wt = Path(made["git"]["worktree"])
        (wt / "b.py").write_bytes(b"B = 2\n")
        (wt / "test_b.py").write_bytes(PASSING.format(n="b").encode("utf-8"))
        git("add", "-A", cwd=wt)
        git("commit", "-q", "-m", "Add b", cwd=wt)
        engine = app.state.platform.engine
        assert SB.note(engine, session_id=sid, ref=f"{sid}:t1", folder=str(repo), surface=SB.SURFACE_CODE,
                       tool=SB.TOOL_JARVIS, checked="passed")
        card_id = f"tool:{sid}"
        card = card_of(await board(app), card_id)
        assert card["lane"] == BD.READY and card["merge"] is True and card["tonight"] is True, card

        # Queued once: its card offers Queued no more while the task is on the list.
        status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "tool", "id": sid}})
        assert status == 201, task
        assert card_of(await board(app), card_id)["tonight"] is False
        status, _ = await asgi(app, "DELETE", f"/build/night/{task['id']}")
        assert status in (200, 204)
        assert card_of(await board(app), card_id)["tonight"] is True

        before = git("rev-parse", "main", cwd=repo)
        status, look = await asgi(app, "GET", f"/board/coding/merge?card={card_id}")
        assert status == 200, look
        land = look["landing"]
        assert land["button"] == "Merge it" and land["blocked"] == "", land

        seen_claims: list[str] = []
        real_end = NL._run  # noqa: SLF001

        async def watched(d, rid, target, thread_ids, stop, on_end=None):
            seen_claims.append(svc.live[sid].claim)
            # Held while the merge runs: another press on the session is refused.
            with pytest.raises(HS.Refused) as no:
                svc._claim(svc.live[sid], "another press")  # noqa: SLF001
            assert no.value.sentence == HW.CLAIMED.format(what=BA.CLAIM_MERGE)
            return await real_end(d, rid, target, thread_ids, stop, on_end)

        monkeypatch.setattr(NL, "_run", watched)
        status, started = await asgi(app, "POST", "/board/coding/merge", {"card": card_id, "preview_id": land["id"]})
        assert status == 202, started
        rec = await finished(app, started["merge"]["id"])
        assert rec["state"] == L.MERGED and rec["merged"] == 1, rec
        assert seen_claims == [BA.CLAIM_MERGE]
        assert svc.live[sid].claim == "", "the hold is given back when the merge ends"
        assert (repo / "b.py").read_bytes() == b"B = 2\n"
        assert git("rev-parse", "main", cwd=repo) != before
        got = SG.facts_of(HSTORE.get(engine, sid))
        assert got["merged_into"] == "main" and got["merged_at"]
        assert card_of(await board(app), card_id)["lane"] == BD.MERGED

        # Only the press's OWN hold is not busy: another press's hold is
        # (an Undo of this merge reads it), and so is a hold of another name.
        d = app.state.d
        assert NL.hosted_busy(d, sid) is False
        svc.live[sid].claim = "committing its changes"
        try:
            assert NL.hosted_busy(d, sid) is True
            assert NL.hosted_busy(d, sid, own_claim=BA.CLAIM_MERGE) is True
            assert NL.hosted_busy(d, sid, own_claim="committing its changes") is False
        finally:
            svc.live[sid].claim = ""
    finally:
        await stop_all(app)


async def test_a_drop_between_other_lanes_changes_nothing_on_the_daemon(app, repo):
    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Not ready", check="failed")
    before = git("rev-parse", "main", cwd=repo)
    # Needs you -> Merged: refused, by the board's own rule.
    status, out = await asgi(app, "GET", f"/board/coding/merge?card={s['card']}")
    assert status == 409 and out["detail"] == BA.MERGE_ONLY_READY
    status, out = await asgi(app, "POST", "/board/coding/merge", {"card": s["card"], "preview_id": "lp_x"})
    assert status == 409 and out["detail"] == BA.MERGE_ONLY_READY
    # A pull request, one attempt, or a made-up card: nothing queued.
    for card, words in ((f"pr:{s['sid']}", BA.PR_CARD), (f"attempt:{s['sid']}:i1", BA.ATTEMPT_CARD),
                        ("lane:queued", BA.UNKNOWN_CARD)):
        status, look = await asgi(app, "GET", f"/board/coding/tonight?card={card}")
        assert status == 200 and look["refused"] == words, (card, look)
    for kind in ("pr", "attempt"):
        status, out = await asgi(app, "POST", "/build/night", {"from": {"kind": kind, "id": s["sid"]}})
        assert status == 409, (kind, out)
    # A night task's card is not merged from the board.
    status, out = await asgi(app, "GET", "/board/coding/merge?card=night:abc")
    assert status == 409 and out["detail"] == BA.MERGE_SESSIONS_ONLY
    assert night_rows(app) == []
    assert git("rev-parse", "main", cwd=repo) == before
    assert L.records_for_night(app.state.platform.engine, L.BOARD_NIGHT) == []


# --------------------------------------------------------------------------- #
# one writer of a merge's facts, for both kinds of session
# --------------------------------------------------------------------------- #


def test_a_build_code_sessions_merge_is_written_on_its_own_row_and_its_undo_removes_it(app, tmp_path):
    engine = app.state.platform.engine
    facts = {"worktree": str(tmp_path / "wt"), "repo": str(tmp_path / "r"), "branch": "ij/fix-1", "base": "main",
             "checkout": str(tmp_path / "r")}
    row = HSTORE.create(engine, harness="claude-code", folder=str(tmp_path / "wt"), title="Fix",
                        git_json=json.dumps(facts))
    SB.note(engine, session_id=row.id, ref=f"{row.id}:t1", folder=str(tmp_path / "r"), surface=SB.SURFACE_CODE,
            tool=SB.TOOL_JARVIS, checked="passed")

    NL.record_session(engine, NL.HOSTED_PREFIX + row.id, {"merged_at": "2026-12-06T08:00:00Z",
                                                         "merged_into": "main"})
    got = SG.facts_of(HSTORE.get(engine, row.id))
    assert got["merged_at"] == "2026-12-06T08:00:00Z" and got["merged_into"] == "main"
    with session_scope(engine) as db:
        rows = db.exec(__import__("sqlmodel").select(SB.CodingOutcome).where(
            SB.CodingOutcome.session_id == row.id)).all()
        assert [r.verdict for r in rows] == [SB.KEPT]

    # Undo: the merge's facts are removed, and the reply is undecided again.
    NL.record_session(engine, NL.HOSTED_PREFIX + row.id, {"merged_at": None, "merged_into": None,
                                                         "merge_reversed": "x"})
    got = SG.facts_of(HSTORE.get(engine, row.id))
    assert "merged_at" not in got and "merged_into" not in got
    with session_scope(engine) as db:
        rows = db.exec(__import__("sqlmodel").select(SB.CodingOutcome).where(
            SB.CodingOutcome.session_id == row.id)).all()
        assert [r.verdict for r in rows] == [""]


# --------------------------------------------------------------------------- #
# reachable from chat
# --------------------------------------------------------------------------- #


async def test_chat_queues_a_board_card_tonight_by_its_id_through_the_same_checks(app, repo):
    from iron_jarvis.harness import board as board_mod
    from iron_jarvis.providers import egress
    from iron_jarvis.settings import records_build as RB

    s = await branch_work(app, repo, {"a.py": "A = 1\n"}, "Fix the cart", check="failed")
    p = app.state.platform
    # coding_board names the card's id, so a chat can name it.
    board_tool = next(t for t in RB.build_record_tools(p) if t.name == "coding_board")
    got = await board_tool.execute({}, None)
    assert got.ok and f'"Fix the cart" is card {s["card"]}' in got.output
    board_mod.forget_cache()

    tool = next(t for t in RB.build_record_tools(p) if t.name == "night_task_add")
    check = await tool.spend_check({"card": s["card"]}, None)
    assert check is not None and check.ask and check.attended_only
    assert BA.S_CONTINUE.format(branch=s["branch"]) in check.words
    assert night_rows(app) == [], "the card that asks writes nothing"

    # Inside Local only work a board card is refused (its session's model may be a cloud one).
    with egress.local_only_scope(True):
        res = await tool.execute({"card": s["card"]}, None)
    assert not res.ok and res.error == RB.LOCAL_ONLY_NIGHT_CARD
    res = await tool.execute({"card": "lane:queued"}, None)
    assert not res.ok and res.error == BA.UNKNOWN_CARD
    assert night_rows(app) == []

    res = await tool.execute({"card": s["card"]}, None)
    assert res.ok, res.error
    [task] = night_rows(app)
    assert task["continue_thread"] == s["sid"] and task["from_card"] == s["card"]
    again = await tool.execute({"card": s["card"]}, None)
    assert not again.ok and N.CARD_ON_LIST in again.error
    assert len(night_rows(app)) == 1
