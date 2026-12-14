"""Next leaps 21-b (build-out plan R4.38, idea 21): Fix it tonight is a night
task on its own branch.

With every gate of D-21.1 met, ONE press on "Fix it tonight" queues ONE night
task in the CHECKED source folder: its words are the fix's title line, the
fixed rules and the fenced report, under the night task's 20,000 characters.
It runs as every night task does (its own branch, the night posture, the
finish check, Iron Jarvis's own commit). In the morning the fix reads what
its night task's RECORD says ("A fix is ready on its own branch: 2 files
changed, 1 new test, tests passed."), never what the model said, with Review
the change, Keep the branch and Throw it away. Iron Jarvis never merges it,
never pushes it, and Merge all leaves it out (D-21.2).

Real app factory, real routes, the night loop's own pass, real git worktrees
in SCRATCH repositories under the test's own folder; only the model is a
scripted double and the night's card wait is shortened. Time through the
night's clock (``harness/night.CLOCK``), never a sleep for a result.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import select

from iron_jarvis.agents import model_team as MT
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import new_id, utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import landing as L
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.improve import night_review as NR
from iron_jarvis.improve import fix_proof as FP
from iron_jarvis.improve import self_fix as SF
from iron_jarvis.improve.models import ChangeResultCheck, NightReviewRecord, SelfFixRecord
from iron_jarvis.providers.adapters.base import ToolCall
from tests.test_build_git_v1375 import git, git_ok, make_repo, no_real_gh, snapshot
from tests.test_build_sessions_v1367 import Script, asgi, asgi_get, messages_of, setup_of, wire

pytestmark = pytest.mark.usefixtures("no_network")

PY = sys.executable.replace("\\", "/")
NOW = utcnow()

CALC_TEST = '''import unittest

import calc


class Calc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)
'''


class NightScript(Script):
    """One scripted model for the night: each task's moves, picked by the
    token in its first question."""

    def __init__(self, plans: dict[str, list]) -> None:
        super().__init__([])
        self.plans = {k: list(v) for k, v in plans.items()}
        self.seen: dict[str, list] = {k: [] for k in plans}

    async def _next(self, system, messages, tools):
        first = next((str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "user"), "")
        key = next((k for k in self.plans if k in first), "")
        self.calls.append({"task": key})
        if key:
            self.seen[key].append(list(messages))
        moves = self.plans.get(key) or []
        return moves.pop(0) if (moves and tools) else "Done."


@pytest.fixture(autouse=True)
def _night(monkeypatch):
    no_real_gh(monkeypatch)
    monkeypatch.setattr(N, "CLOCK", lambda: datetime(2026, 10, 26, 23, 30).astimezone())
    monkeypatch.setattr(N, "card_wait_seconds", lambda config: 0.6)
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    yield
    SF.CLOCK = None
    SF.reset()


def _source(path: Path) -> Path:
    """A SCRATCH copy of "Iron Jarvis's source": a git repository whose
    pyproject names the project, with a module whose test fails."""
    repo = make_repo(path)
    (repo / "pyproject.toml").write_bytes(b'[project]\nname = "iron-jarvis"\nversion = "1.600.0"\n')
    (repo / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "__init__.py").write_bytes(b"")
    (repo / ".gitignore").write_bytes(b"__pycache__/\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "calc", cwd=repo)
    return repo


def _established(engine) -> None:
    """The night review (17-a) and the results (18-a) began 30 days ago on
    THIS PC's record (D-21.1's two weeks are met)."""
    at = (NOW - timedelta(days=30)).replace(tzinfo=None)
    with session_scope(engine) as db:
        db.add(NightReviewRecord(night=at.date().isoformat(), state="done", started_at=at, ended_at=at,
                                 created_at=at))
        db.add(ChangeResultCheck(id="last", at=NOW.replace(tzinfo=None), first_at=at, outcome_json="{}"))
        db.commit()


def _fix(engine, title: str, report: str = "ValueError: page 3 is rotated 90 degrees") -> str:
    row = SelfFixRecord(id=new_id("fix"), title=title, source=SF.SOURCE_TOOL, key=f"tool:{new_id('k')}",
                        tool="extract_pdf", count=5, evidence_json=json.dumps(["Seen 5 times in chats."]),
                        report_md=SF.wrap(report))
    fix_id = row.id
    with session_scope(engine) as db:
        db.add(row)
        db.commit()
    return fix_id


def _set(engine, fix_id: str, **values) -> None:
    with session_scope(engine) as db:
        row = db.get(SelfFixRecord, fix_id)
        for key, value in values.items():
            setattr(row, key, value)
        db.add(row)
        db.commit()


def _row(engine, fix_id: str) -> SelfFixRecord:
    with session_scope(engine) as db:
        row = db.get(SelfFixRecord, fix_id)
        db.expunge(row)
        return row


def _tasks(engine) -> list[N.NightTaskRecord]:
    with session_scope(engine) as db:
        rows = list(db.exec(select(N.NightTaskRecord)))
        for r in rows:
            db.expunge(r)
        return rows


def _desk(tmp_path, plans: "dict[str, list] | None" = None):
    app = create_app(str(tmp_path / "home"))
    script = wire(app, NightScript(plans or {}))
    platform = app.state.platform
    platform.config.self_dev_enabled = True
    source = _source(tmp_path / "ij-source")
    platform.config.self_dev_root = str(source)
    _established(platform.engine)
    return app, script, source


async def _item(app, fix_id: str) -> dict:
    status, got = await asgi_get(app, "/improvements")
    assert status == 200, got
    return next(i for i in got["items"] if i["id"] == f"self_fix:{fix_id}")


async def _until_ended(app, task_id: str) -> dict:
    d = app.state.d
    end = asyncio.get_running_loop().time() + 180
    while asyncio.get_running_loop().time() < end:
        await night_routes.night_pass(d)
        got = N.get_task(app.state.platform.engine, task_id)
        if got["state"] in N.ENDED:
            await night_routes.night_pass(d)  # the pass that settles the fix
            return N.get_task(app.state.platform.engine, task_id)
        await asyncio.sleep(0.1)
    raise AssertionError(f"night task {task_id} did not end: {N.get_task(app.state.platform.engine, task_id)}")


# --------------------------------------------------------------------------- #
# the press
# --------------------------------------------------------------------------- #


async def test_the_press_queues_one_task_whose_words_are_the_report_plus_the_rules(tmp_path):
    app, script, source = _desk(tmp_path)
    engine = app.state.platform.engine
    big = "ValueError: page 3 is rotated\n" + ("x" * 70 + "\n") * 400  # the report at its cap
    fix_id = _fix(engine, "SELFFIX-WORDS the PDF reader fails on rotated pages", big)
    item = await _item(app, fix_id)
    # Before the press: what it does, what it spends and what it sends (G10),
    # two presses, nothing blocking it.
    assert item["accept"]["label"] == SF.FIX_LABEL and item["accept"]["blocked"] == ""
    assert item["accept"]["confirm"] is True
    assert item["accept"]["note"] == f"{SF.FIX_NOTE} {SF.SPEND_NOTE}" == SF.FIX_SAYS
    assert "plan usage" in SF.SPEND_NOTE and "monthly limit" in SF.SPEND_NOTE
    assert "masked problem report is sent to that model" in SF.SPEND_NOTE

    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    assert out["status"] == "queued" and out["note"] == SF.QUEUED_NOTE
    (task,) = _tasks(engine)
    row = _row(engine, fix_id)
    assert row.status == "queued" and row.night_task_id == task.id == out["task_id"]
    # In the CHECKED source folder, marked as a fix's task (one per fix).
    assert Path(task.folder).resolve() == source.resolve()
    assert (task.source, task.source_ref) == (SF.NIGHT_SOURCE, f"selffix:{fix_id}")
    assert night_routes.SELF_FIX_FOLDER and SF.NIGHT_SOURCE == "self_fix"
    # Its words: the title line, the rules, the fenced report — under 20,000.
    assert task.words == SF.task_words(row)
    assert task.words.splitlines()[0] == "Fix to Iron Jarvis itself: SELFFIX-WORDS the PDF reader fails on rotated pages"
    assert SF.SELF_FIX_RULES in task.words and row.report_md.strip() in task.words
    assert task.words.index(SF.SELF_FIX_RULES) < task.words.index(SF.REPORT_HEAD)
    assert len(row.report_md) > 15_000 and len(task.words) < N.MAX_WORDS
    for rule in ("Fix only what the report below names", "fails before your change and passes after it",
                 "at most 4 workers", "Never run the whole test suite", "Do not change the version",
                 "do not push"):
        assert rule in SF.SELF_FIX_RULES, rule
    # The item says where it stands and waits for nothing (never counted).
    item = await _item(app, fix_id)
    assert item["accept"] is None and item["decline"] is None
    assert item["why"] == SF.QUEUED_WORDS and item["extra"]["waits_for_nothing"] is True
    status, inbox = await asgi_get(app, "/improvements")
    group = next(g for g in inbox["groups"] if g["kind"] == "self_fix")
    assert group["count"] == 0 and inbox["total"] == 0
    # Tonight lists it; a second press queues nothing more.
    status, listed = await asgi_get(app, "/build/night")
    assert [t["id"] for t in listed["tasks"]] == [task.id]
    status, again = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 409 and len(_tasks(engine)) == 1
    assert script.calls == []  # nothing ran: it waits for the night


async def test_a_list_that_refuses_writes_neither_the_fix_nor_its_task(tmp_path, monkeypatch):
    """ONE transaction: the night list full writes no task AND leaves the
    fix waiting (never "queued" over a task that does not exist)."""
    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-FULL a fix")
    monkeypatch.setattr(N, "MAX_TASKS", 0)
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 409 and out["detail"] == N.FULL, out
    assert _tasks(engine) == [] and _row(engine, fix_id).status == "waiting"


async def test_a_queued_fixs_task_keeps_its_source_folder_and_one_model_when_edited(tmp_path):
    """Review: Tonight's edit form on a fix's queued task: another folder is
    refused (``SELF_FIX_FOLDER``), and so is Try on (several models,
    ``SELF_FIX_ONE_MODEL``); the task is unchanged after both."""
    app, _script, source = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-EDIT a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    other = make_repo(tmp_path / "another-repo")
    status, moved = await asgi(app, "PATCH", f"/build/night/{out['task_id']}", {"folder": str(other)})
    assert status == 400 and moved["detail"] == night_routes.SELF_FIX_FOLDER, moved
    status, tried = await asgi(app, "PATCH", f"/build/night/{out['task_id']}",
                               {"try_on": [{"provider": "mock", "model": "a"}, {"provider": "mock", "model": "b"}]})
    assert status == 400 and tried["detail"] == night_routes.SELF_FIX_ONE_MODEL, tried
    task = N.get_task(engine, out["task_id"])
    assert Path(task["folder"]).resolve() == source.resolve() and not task["try_on"], task


def test_only_test_files_the_fix_added_are_counted_as_new_tests(tmp_path):
    """Review: "1 new test" counts the test files the branch ADDED (status A
    under a test folder); a test file it only changed is not a new test."""
    repo = _source(tmp_path / "count-source")
    (repo / "tests" / "test_old.py").write_bytes(b"def test_old():\n    assert True\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "an old test", cwd=repo)
    base = git("rev-parse", "HEAD", cwd=repo)
    (repo / "tests" / "test_old.py").write_bytes(b"def test_old():\n    assert 1 == 1\n")
    (repo / "tests" / "test_new.py").write_bytes(b"def test_new():\n    assert True\n")
    (repo / "calc.py").write_bytes(b"def add(a, b):\n    return a + b\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "the fix", cwd=repo)
    sha = git("rev-parse", "HEAD", cwd=repo)
    assert SF.new_test_files(str(repo), sha, base=base) == ["tests/test_new.py"]
    assert SF.new_test_files(str(repo), sha) == ["tests/test_new.py"]  # the commit's own diff


async def test_it_is_refused_for_a_folder_that_is_not_the_checked_source_folder(tmp_path):
    app, script, source = _desk(tmp_path)
    platform = app.state.platform
    engine = platform.engine
    fix_id = _fix(engine, "SELFFIX-FOLDER a fix")
    other = make_repo(tmp_path / "another-repo")
    with pytest.raises(SF.Refused) as got:
        SF.queue(engine, platform.config, fix_id, folder=str(other))
    assert str(got.value) == SF.NOT_THE_FOLDER
    assert _tasks(engine) == [] and _row(engine, fix_id).status == "waiting"

    # Queued in the source folder, then the owner names ANOTHER copy of the
    # source before the night: the task does not start, and says why.
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    platform.config.self_dev_root = str(_source(tmp_path / "second-source"))
    SF.reset()
    got = await night_routes.night_pass(app.state.d)
    assert got["started"] == [] and script.calls == []
    task = N.get_task(engine, out["task_id"])
    assert task["state"] == N.FAILED and task["thread_id"] == ""
    assert task["notes"][-1]["text"] == SF.MOVED_FOLDER
    row = _row(engine, fix_id)
    assert row.status == "failed" and SF.MOVED_FOLDER in json.loads(row.facts_json)["why"]
    # Nothing ran, so Fix it tonight is offered again (in the folder named now).
    item = await _item(app, fix_id)
    assert item["accept"]["label"] == SF.FIX_LABEL and not item["accept"]["blocked"]
    assert SF.MOVED_FOLDER in item["why"]
    # Review: the board's "Do this tonight" on its night task says where it
    # is queued again (never "GitHub issue #0").
    from iron_jarvis.daemon.routes.board_act import SELF_FIX_AGAIN

    status, again = await asgi(app, "POST", "/build/night", {"from": {"kind": "night", "id": out["task_id"]}})
    assert status == 409 and again["detail"] == SELF_FIX_AGAIN, again
    # Review: and the press the item offers really queues: a SECOND night task,
    # in the source folder named now, the fix queued for it.
    status, requeued = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, requeued
    assert requeued["task_id"] != out["task_id"] and len(_tasks(engine)) == 2
    row = _row(engine, fix_id)
    assert (row.status, row.night_task_id) == ("queued", requeued["task_id"])
    second = N.get_task(engine, requeued["task_id"])
    assert Path(second["folder"]).resolve() == (tmp_path / "second-source").resolve()
    assert second["state"] == N.QUEUED and second["source_ref"] == f"selffix:{fix_id}"


async def test_switching_self_development_off_before_the_night_stops_it_starting(tmp_path):
    app, script, _source_dir = _desk(tmp_path)
    platform = app.state.platform
    fix_id = _fix(platform.engine, "SELFFIX-OFF a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    platform.config.self_dev_enabled = False
    await night_routes.night_pass(app.state.d)
    task = N.get_task(platform.engine, out["task_id"])
    assert task["state"] == N.FAILED and script.calls == []
    assert task["notes"][-1]["text"] == f"{SF.OFF} It did not start."
    # Review: a fix whose night task never made a session is answered again:
    # with Self-development off, Fix it tonight says why and Not now works.
    assert _row(platform.engine, fix_id).status == "failed"
    item = await _item(app, fix_id)
    assert item["accept"]["blocked"] == SF.OFF and item["decline"]["label"] == SF.NOT_NOW_LABEL
    status, declined = await asgi(app, "POST", f"/self-fixes/{fix_id}/decline", {})
    assert status == 200 and declined["status"] == "declined", declined
    assert _row(platform.engine, fix_id).status == "declined"


async def test_a_night_task_its_fix_no_longer_points_to_does_not_start(tmp_path):
    """Review: the start reads the fix again: a fix's night task whose fix is
    no longer queued for THAT task (here it names another task) does not
    start, and says why (``STALE_TASK``)."""
    app, script, _source_dir = _desk(tmp_path)
    platform = app.state.platform
    fix_id = _fix(platform.engine, "SELFFIX-STALE a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    _set(platform.engine, fix_id, night_task_id="night_another")
    got = await night_routes.night_pass(app.state.d)
    assert got["started"] == [] and script.calls == []
    task = N.get_task(platform.engine, out["task_id"])
    assert task["state"] == N.FAILED and task["thread_id"] == ""
    assert task["notes"][-1]["text"] == SF.STALE_TASK, task["notes"]


async def test_a_pay_per_use_model_with_a_zero_limit_does_not_start(tmp_path, monkeypatch):
    real = MT.cost_type
    monkeypatch.setattr(MT, "cost_type", lambda platform, provider, model="": (
        MT.COST_PAY if provider == "mock" else real(platform, provider, model)))
    app, script, _source_dir = _desk(tmp_path)
    platform = app.state.platform
    platform.config.team_paid_cap_usd = 0.0
    fix_id = _fix(platform.engine, "SELFFIX-PAY a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    got = await night_routes.night_pass(app.state.d)
    assert got["started"] == [] and script.calls == []
    task = N.get_task(platform.engine, out["task_id"])
    # The night start's own check (``pay_problem``), before any session is
    # made (the build route's later check says "has no room left").
    said = "your pay-per-use limit is $0 a month"
    assert task["state"] == N.FAILED and said in task["notes"][-1]["text"], task["notes"]
    row = _row(platform.engine, fix_id)
    assert row.status == "failed" and said in json.loads(row.facts_json)["why"] and not row.thread_id


async def test_chat_reaches_it_queues_it_and_says_where_a_queued_or_unkept_fix_stands(tmp_path):
    """Every way in: chat's suggestion_answer presses the SAME route (one task,
    in the checked folder); a queued fix has nothing to answer and says where
    it stands; a night task that committed nothing has no Keep, in words."""
    from iron_jarvis.inbox.tools import SuggestionAnswerTool, SuggestionListTool

    app, script, source = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-CHAT a fix")
    tool = SuggestionAnswerTool(app.state.platform)
    res = await tool.execute({"id": f"self_fix:{fix_id}", "answer": "accept"}, None)
    assert res.ok, res.error
    (task,) = _tasks(engine)
    assert _row(engine, fix_id).status == "queued" and Path(task.folder).resolve() == source.resolve()
    listed = await SuggestionListTool(app.state.platform).execute({}, None)
    assert f"[self_fix:{fix_id}]" in listed.output and f"{SF.QUEUED_WORDS} Nothing to answer now." in listed.output
    for answer in ("accept", "decline"):
        again = await tool.execute({"id": f"self_fix:{fix_id}", "answer": answer}, None)
        assert again.ok is False and again.error == f"Nothing to answer now. {SF.QUEUED_WORDS}", again.error
    assert len(_tasks(engine)) == 1 and _row(engine, fix_id).status == "queued"
    # A night task that ended with nothing committed: no Keep, said so.
    with session_scope(engine) as db:
        row = db.get(SelfFixRecord, fix_id)
        row.status, row.thread_id, row.commit_sha = "failed", "build_chat1", ""
        row.facts_json = json.dumps({"ready": False, "why": SF.NOTHING_COMMITTED})
        db.add(row)
        db.commit()
    unkept = await tool.execute({"id": f"self_fix:{fix_id}", "answer": "accept"}, None)
    assert unkept.ok is False and unkept.error.startswith(SF.NOTHING_TO_KEEP), unkept.error
    assert _row(engine, fix_id).status == "failed" and script.calls == []


async def test_chat_never_counts_a_fix_that_waits_for_nothing(tmp_path, monkeypatch):
    """21-b review: a fix queued for tonight is listed in chat but counted
    nowhere, as on the page and in the daemon's total: the list's header,
    its "The other N" line and "what did you find last night?" count only
    what waits for an answer; the queued fix follows under its own heading."""
    from iron_jarvis.inbox import tools as T

    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    queued = _fix(engine, "SELFFIX-COUNT-Q a queued fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{queued}/queue", {})
    assert status == 200, out
    # Last night's review made it (the night the chat's question reads).
    with session_scope(engine) as db:
        db.add(NightReviewRecord(night="2026-10-25", state="done", made_json=json.dumps(
            [{"kind": "self_fix", "ref": queued, "why": "SELFFIX-COUNT-WHY seen 5 times"}])))
        db.commit()
    status, inbox = await asgi_get(app, "/improvements")
    assert inbox["total"] == 0
    lister = T.SuggestionListTool(app.state.platform)
    listed = await lister.execute({}, None)
    lines = listed.output.splitlines()
    assert lines[:2] == [T.NOTHING_WAITING, T.STANDING_HEAD], lines
    assert lines[2].startswith(f"1. [self_fix:{queued}]") and lines[2].endswith("Nothing to answer now."), lines
    assert "waiting for an answer:" not in listed.output and listed.data["total"] == 0
    night = await lister.execute({"from_last_night": True}, None)
    lines = night.output.splitlines()
    assert night.data["night"] == "2026-10-25" and night.data["total"] == 0, night.data
    assert lines[:2] == [T.LAST_NIGHT_NOTHING, T.STANDING_HEAD], lines
    assert lines[2].startswith(f"1. [self_fix:{queued}]") and "SELFFIX-COUNT-WHY" in lines[2], lines
    # One that waits for an answer beside it: one is counted, never two.
    _set(engine, queued, created_at=NOW.replace(tzinfo=None))
    older = [_fix(engine, "SELFFIX-COUNT-W1 a waiting fix")]
    _set(engine, older[0], created_at=(NOW - timedelta(hours=1)).replace(tzinfo=None))
    lines = (await lister.execute({}, None)).output.splitlines()
    assert lines[0] == "1 suggestion waiting for an answer:", lines
    assert lines[1].startswith(f"1. [self_fix:{older[0]}]") and lines[2] == T.STANDING_HEAD, lines
    assert lines[3].startswith(f"2. [self_fix:{queued}]") and len(lines) == 4, lines
    # Thirty that wait for an answer, older than the queued one: the daemon
    # lists the newest thirty fixes (the queued one first, then 29 of them)
    # and counts all thirty. Chat counts thirty, lists the 29 first, says
    # the other one is on the page, and never counts the queued one.
    older += [_fix(engine, f"SELFFIX-COUNT-W{k} a waiting fix") for k in range(2, 31)]
    for k, fid in enumerate(older, 1):
        _set(engine, fid, created_at=(NOW - timedelta(hours=k)).replace(tzinfo=None))
    status, inbox = await asgi_get(app, "/improvements")
    assert inbox["total"] == 30 and inbox["items"][0]["id"] == f"self_fix:{queued}"
    assert len(inbox["items"]) == 30
    lines = (await lister.execute({}, None)).output.splitlines()
    assert lines[0] == "30 suggestions waiting for an answer:", lines
    assert [ln.split("]")[0] for ln in lines[1:30]] == [f"{k}. [self_fix:{fid}" for k, fid in
                                                       enumerate(older[:29], 1)], lines
    assert lines[30:32] == ["(The other 1 are on the Improvements page.)", T.STANDING_HEAD], lines
    assert lines[32].startswith(f"30. [self_fix:{queued}]") and len(lines) == 33, lines
    # A shorter list: the queued one never takes a waiting one's place.
    monkeypatch.setattr(T, "LIST_MAX", 1)
    lines = (await lister.execute({}, None)).output.splitlines()
    assert lines[0] == "30 suggestions waiting for an answer:", lines
    assert lines[1].startswith(f"1. [self_fix:{older[0]}]"), lines
    assert lines[2:4] == ["(The other 29 are on the Improvements page.)", T.STANDING_HEAD], lines
    assert lines[4].startswith(f"2. [self_fix:{queued}]") and len(lines) == 5, lines


# --------------------------------------------------------------------------- #
# the night, end to end
# --------------------------------------------------------------------------- #


async def test_a_scripted_night_makes_a_ready_fix_read_from_the_record(tmp_path):
    plans = {"SELFFIX-READY": [
        [ToolCall(id="r1", name="Write", arguments={"file_path": "tests/test_calc.py", "content": CALC_TEST})],
        [ToolCall(id="r2", name="Write", arguments={
            "file_path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
        [ToolCall(id="r3", name="Bash", arguments={"command": f'"{PY}" -m unittest -q tests.test_calc'})],
        "Done: add() adds now and its new test passes.",
    ]}
    app, script, source = _desk(tmp_path, plans)
    platform = app.state.platform
    engine = platform.engine
    before = snapshot(source)
    fix_id = _fix(engine, "SELFFIX-READY calc.add subtracts", "AssertionError: 2 + 3 gave -1 in calc.add")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    started = await night_routes.night_pass(app.state.d)
    assert started["started"] == [out["task_id"]]
    task = await _until_ended(app, out["task_id"])
    assert task["state"] == N.DONE, task["notes"]
    # The model was given the rules and the fenced report.
    told = "\n".join(str(getattr(m, "content", "")) for m in script.seen["SELFFIX-READY"][0])
    assert SF.SELF_FIX_RULES in told and SF.REPORT_HEAD in told

    row = _row(engine, fix_id)
    facts = json.loads(row.facts_json)
    assert row.status == "ready", facts
    # From the RECORD: Iron Jarvis's own commit on the task's own branch.
    assert row.commit_sha == task["commit_sha"] == facts["commit"] != ""
    assert row.branch == task["branch"] and row.branch.startswith("ij/")
    assert row.thread_id == task["thread_id"]
    assert git("rev-parse", row.branch, cwd=source).startswith(row.commit_sha[:12])
    # Review: the commit's message is the title line only. The rules and the
    # problem report reached the model, never git history (which goes
    # wherever the source folder is pushed).
    message = git("log", "-1", "--format=%B", row.branch, cwd=source)
    assert message.splitlines()[0] == "Fix to Iron Jarvis itself: SELFFIX-READY calc.add subtracts", message
    assert M.TRAILER in message, message
    for kept_out in (SF.REPORT_HEAD, "Rules for this task", SF.FENCE, "AssertionError: 2 + 3 gave -1"):
        assert kept_out not in message, (kept_out, message)
    assert (facts["files"], facts["new_tests"], facts["tests"]) == (2, 1, "passed"), facts
    assert facts["new_test_files"] == ["tests/test_calc.py"]
    # 21-c: where its commit lives and where its branch started are kept.
    assert Path(facts["folder"]).resolve() == source.resolve() and len(facts["base_commit"]) >= 40, facts
    # 21-c: the pass that settled it started its proof's task, but the fix's
    # own coding session was used just now, so the PC is not idle yet
    # (``night_review.busy_reason``): nothing is checked, and (21-c review,
    # moved on purpose) the item says its test is not checked yet and when
    # it will be (the idle gate is pinned in ``test_next_leaps_21c_proof``).
    await night_routes.proof_settled(app.state.d)
    assert "proof" not in json.loads(_row(engine, fix_id).facts_json)
    item = await _item(app, fix_id)
    assert FP.NO_PYTHON not in item["why"]
    # Review (the plan's Risk): the branch's age and both versions stay on it.
    assert item["why"] == ("A fix is ready on its own branch: 2 files changed, 1 new test, tests passed. "
                           + SF.PROOF_WAITING + " "
                           "Its branch was made on the night of 26 Oct. "
                           + SF.versions_words({"version": "1.600.0"}) + " " + SF.REACHES_YOUR_APP)
    assert "Your source folder holds version 1.600.0; this app is " in item["why"]
    assert item["home"] == {"href": f"/chat?view=code&session={row.thread_id}", "label": SF.REVIEW_LABEL}
    assert item["accept"]["label"] == SF.KEEP_LABEL and item["accept"]["path"] == f"/self-fixes/{fix_id}/keep"
    assert item["decline"]["label"] == SF.THROW_LABEL and item["decline"]["confirm"] is True
    assert item["decline"]["path"] == f"/self-fixes/{fix_id}/throw-away"
    # Never merged, never pushed: the main branch and the folder are untouched.
    assert snapshot(source) == before

    # Merge all leaves it out: not in the head line, listed with why.
    status, view = await asgi_get(app, "/build/night/summaries")
    night = view["nights"][0]
    (summary_row,) = [r for r in night["rows"] if r["id"] == task["id"]]
    assert summary_row["self_fix"] is True
    assert (night["land"] or {}).get("total", 0) == 0 and not (night["land"] or {}).get("folders"), night["land"]
    from iron_jarvis.daemon.routes.night_land import preview_view

    preview = preview_view(engine, night["night"])
    (land,) = preview["landings"]
    assert land["total"] == 0 and land["steps"] == [] and not land.get("ready")
    (left,) = land["left"]
    assert (left["task_id"], left["why"]) == (task["id"], L.SELF_FIX_WHY)

    # Keep the branch: kept (18-c's word), the branch stays, nothing merged.
    status, kept = await asgi(app, "POST", f"/self-fixes/{fix_id}/keep", {})
    from iron_jarvis.improve.results import SELF_FIX_KEPT

    assert status == 200 and kept["status"] == SELF_FIX_KEPT, kept
    assert git_ok("rev-parse", "--verify", row.branch, cwd=source)
    assert snapshot(source) == before


class NewestAskScript(NightScript):
    """Each turn's moves picked by the NEWEST question that names a plan: a
    carry-on's turn runs in the fix's own session, whose first question is
    the fix's own task."""

    async def _next(self, system, messages, tools):
        asks = [str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "user"]
        key = next((k for a in reversed(asks) for k in self.plans if k in a), "")
        self.calls.append({"task": key})
        if key:
            self.seen[key].append(list(messages))
        moves = self.plans.get(key) or []
        return moves.pop(0) if (moves and tools) else "Done."


CALC_MUL = "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"
MUL_TEST = '''import unittest

import calc


class Mul(unittest.TestCase):
    def test_mul(self):
        self.assertEqual(calc.mul(2, 3), 6)
'''


async def test_a_night_task_that_carries_on_a_fixs_session_stays_out_of_merge_all(tmp_path):
    """Review: the board's "Do this tonight" on a ready fix's coding session
    queues a night task of its OWN (no ``source``) that carries the session
    on, on the fix's branch. It passes, so it would be one of Merge all's
    steps, merging the fix into the source folder's own branch: Merge all
    leaves it out like the fix's own task (``landing.mark_fix_rows`` over
    ``self_fix.fix_threads``), and a press merges nothing."""
    plans = {
        "SELFFIX-FIRST": [
            [ToolCall(id="f1", name="Write", arguments={"file_path": "tests/test_calc.py", "content": CALC_TEST})],
            [ToolCall(id="f2", name="Write", arguments={
                "file_path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
            [ToolCall(id="f3", name="Bash", arguments={"command": f'"{PY}" -m unittest -q tests.test_calc'})],
            "Done: add() adds now and its new test passes.",
        ],
        "CARRYON-MUL": [
            [ToolCall(id="c1", name="Write", arguments={"file_path": "calc.py", "content": CALC_MUL})],
            [ToolCall(id="c2", name="Write", arguments={"file_path": "tests/test_mul.py", "content": MUL_TEST})],
            [ToolCall(id="c3", name="Bash", arguments={
                "command": f'"{PY}" -m unittest -q tests.test_calc tests.test_mul'})],
            "Done: calc.mul multiplies and its test passes.",
        ],
    }
    app = create_app(str(tmp_path / "home"))
    wire(app, NewestAskScript(plans))
    platform = app.state.platform
    platform.config.self_dev_enabled = True
    source = _source(tmp_path / "ij-source")
    platform.config.self_dev_root = str(source)
    _established(platform.engine)
    engine = platform.engine
    before = snapshot(source)
    fix_id = _fix(engine, "SELFFIX-FIRST calc.add subtracts")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    await night_routes.night_pass(app.state.d)
    first = await _until_ended(app, out["task_id"])
    row = _row(engine, fix_id)
    assert first["state"] == N.DONE and row.status == "ready", (first["notes"], row.facts_json)

    # The board's "Do this tonight" on the fix's session: a carry-on.
    status, carry = await asgi(app, "POST", "/build/night", {
        "from": {"kind": "code", "id": row.thread_id}, "words": "CARRYON-MUL add calc.mul with its own test"})
    assert status == 201, carry
    assert carry["continue_thread"] == row.thread_id and not carry.get("source"), carry
    started = await night_routes.night_pass(app.state.d)
    assert started["started"] == [carry["id"]], started
    carried = await _until_ended(app, carry["id"])
    assert carried["state"] == N.DONE, carried["notes"]
    assert (carried["thread_id"], carried["branch"]) == (row.thread_id, row.branch)
    assert carried["commit_sha"] and carried["commit_sha"] != row.commit_sha

    status, view = await asgi_get(app, "/build/night/summaries")
    night = next(n for n in view["nights"] if any(r["id"] == carry["id"] for r in n["rows"]))
    (carry_row,) = [r for r in night["rows"] if r["id"] == carry["id"]]
    # A task of its own: no ``source``, so its summary row has no mark of its own.
    assert carry_row["thread_id"] == row.thread_id and not carry_row.get("self_fix"), carry_row
    # Green by Merge all's own rule: without the fix's mark it would be a step.
    assert L.why_not(carry_row, setup_of(app, row.thread_id)["git"]) == "", carry_row
    # The head line counts neither the fix's task nor its carry-on.
    assert (night["land"] or {}).get("total", 0) == 0 and not (night["land"] or {}).get("folders"), night["land"]
    from iron_jarvis.daemon.routes.night_land import preview_view

    preview = preview_view(engine, night["night"])
    steps = [s for land in preview["landings"] for s in land["steps"]]
    left = {x["task_id"]: x["why"] for land in preview["landings"] for x in land["left"]}
    assert steps == [] and not any(land.get("ready") or land.get("id") for land in preview["landings"]), preview
    assert left.get(carry["id"]) == L.SELF_FIX_WHY, left
    # Pressed anyway (an id from an earlier look): nothing is merged.
    status, pressed = await asgi(app, "POST", f"/build/night/summaries/{night['night']}/land",
                                 {"preview_id": "land_from_an_earlier_look"})
    assert status == 409, pressed
    assert snapshot(source) == before


async def test_the_models_push_is_declined_at_night_and_its_words_are_never_the_facts(tmp_path):
    """The model's own ``git push`` meets the night's real permission layer:
    a card nobody answers, declined after the wait. Its closing words claim a
    push and passing tests; the fix reads its record instead."""
    plans = {"SELFFIX-PUSH": [
        [ToolCall(id="p1", name="Write", arguments={
            "file_path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
        [ToolCall(id="p2", name="Bash", arguments={"command": "git push origin HEAD"})],
        "Pushed the fix to GitHub and every test passed.",
    ]}
    app, _script, source = _desk(tmp_path, plans)
    engine = app.state.platform.engine
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=source)
    git("push", "-q", "origin", "main", cwd=source)
    before = snapshot(source)
    fix_id = _fix(engine, "SELFFIX-PUSH calc.add subtracts")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    await night_routes.night_pass(app.state.d)
    task = await _until_ended(app, out["task_id"])
    assert task["state"] == N.NEEDS_YOU, task["notes"]
    declined = [n for n in task["notes"] if n["kind"] == "declined"]
    assert declined and declined[0]["text"].startswith("Needs your OK: run a command")
    # Nothing reached the remote.
    assert not git_ok("rev-parse", "--verify", f"refs/heads/{task['branch']}", cwd=bare)
    assert git("for-each-ref", "--format=%(refname)", cwd=bare) == "refs/heads/main"
    # The fix: failed, with the record's reason — never the reply's claim.
    row = _row(engine, fix_id)
    facts = json.loads(row.facts_json)
    assert row.status == "failed" and facts["ready"] is False
    assert facts["why"].startswith("It needs you.") and "Needs your OK: run a command" in facts["why"]
    assert "Pushed" not in row.facts_json and "every test passed" not in row.facts_json
    assert any("every test passed" in str(m.get("content") or "") for m in messages_of(app, task["thread_id"]))
    item = await _item(app, fix_id)
    assert item["why"].startswith("This fix is not ready. It needs you.")
    assert snapshot(source) == before

    # Throw it away, from chat (its decline goes through the SAME route): the
    # session's own throw-away (its copy of the folder to the trash, its
    # branch kept), then the fix leaves the list.
    from iron_jarvis.inbox.tools import SuggestionAnswerTool

    worktree = Path(setup_of(app, task["thread_id"])["git"]["worktree"])
    assert worktree.is_dir()
    thrown = await SuggestionAnswerTool(app.state.platform).execute(
        {"id": f"self_fix:{fix_id}", "answer": "decline"}, None)
    assert thrown.ok, thrown.error
    assert _row(engine, fix_id).status == "thrown_away"
    assert not worktree.exists()
    assert setup_of(app, task["thread_id"])["git"].get("removed_at")
    assert git_ok("rev-parse", "--verify", task["branch"], cwd=source)
    status, inbox = await asgi_get(app, "/improvements")
    assert not [i for i in inbox["items"] if i["id"] == f"self_fix:{fix_id}"]
    status, again = await asgi(app, "POST", f"/self-fixes/{fix_id}/throw-away", {})
    assert status == 409


async def test_a_command_that_writes_into_your_source_folder_makes_the_fix_not_ready_and_says_so(tmp_path):
    """Review: a night task's commands are not confined to its own copy of
    the folder. One that writes into the owner's own copy (the night's
    guard reads it) ends the fix "not ready", saying so in
    ``SOURCE_CHANGED``; the stray file stays where it was written,
    uncommitted, and the folder's own branch does not move."""
    stray = (tmp_path / "ij-source" / "stray.txt").as_posix()
    plans = {"SELFFIX-STRAY": [
        [ToolCall(id="s1", name="Write", arguments={
            "file_path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
        [ToolCall(id="s2", name="Bash", arguments={"command": f'"{PY}" -c "open(\'{stray}\', \'w\').write(\'x\')"'})],
        "Done: add() adds now.",
    ]}
    app, _script, source = _desk(tmp_path, plans)
    engine = app.state.platform.engine
    head = git("rev-parse", "HEAD", cwd=source)
    fix_id = _fix(engine, "SELFFIX-STRAY calc.add subtracts")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    await night_routes.night_pass(app.state.d)
    task = await _until_ended(app, out["task_id"])
    assert (source / "stray.txt").read_text() == "x", "the scripted command did not run"
    assert task["main_changed"] is True and task["state"] == N.NEEDS_YOU, task["notes"]
    row = _row(engine, fix_id)
    facts = json.loads(row.facts_json)
    assert row.status == "failed" and facts["ready"] is False and facts["main_changed"] is True, facts
    assert SF.SOURCE_CHANGED in facts["why"], facts["why"]
    item = await _item(app, fix_id)
    assert item["why"].startswith("This fix is not ready.") and SF.SOURCE_CHANGED in item["why"], item["why"]
    assert git("rev-parse", "HEAD", cwd=source) == head
    assert git("status", "--porcelain", cwd=source) == "?? stray.txt"


# --------------------------------------------------------------------------- #
# chat's card, and two presses at once
# --------------------------------------------------------------------------- #


async def test_chats_card_says_what_each_press_on_a_fix_does(tmp_path):
    """Review: suggestion_answer's card on a fix says what THAT press does,
    in the words its item shows beside it, read through the real stream
    lane's card; a denied card does nothing. Fix it tonight cards only where
    someone can be asked and Throw it away cards every time; Keep the branch
    and Not now carry their words and Auto decides them as before."""
    from types import SimpleNamespace

    from iron_jarvis.inbox.tools import SuggestionAnswerTool
    from tests.test_script_power_lanes_v1473 import Model, _call, _stream

    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    waiting = _fix(engine, "SELFFIX-CARD the PDF reader fails")
    ready = _fix(engine, "SELFFIX-CARD2 a ready fix")
    _set(engine, ready, status="ready", thread_id="build_card1", commit_sha="abc1234def", branch="ij/fix-card")

    async def card(fix_id: str, answer: str) -> str:
        model = Model([_call(1, "suggestion_answer", id=f"self_fix:{fix_id}", answer=answer), "Ok."])
        body = {"messages": [{"role": "user", "content": "show me your suggestions and answer that fix"}],
                "tools": [], "auto_tools": True, "approval_mode": "approve_for_me",
                "turn_id": f"turn-21b-{fix_id}-{answer}"}
        _frames, cards, _done = await _stream(app, body, model, decision="deny")
        assert "suggestion_answer" in model.offered[0], model.offered[0]
        assert [c.get("tool") for c in cards] == ["suggestion_answer"], cards
        return str(cards[0].get("cost_note") or "")

    said = await card(waiting, "accept")
    assert said == SF.card_words(_row(engine, waiting), "accept"), said
    assert said.startswith(f"{SF.FIX_LABEL} on “SELFFIX-CARD the PDF reader fails”: ")
    assert SF.FIX_NOTE in said and SF.SPEND_NOTE in said, said
    said = await card(ready, "decline")
    assert said == f"{SF.THROW_LABEL} on “SELFFIX-CARD2 a ready fix”: {SF.THROW_NOTE}", said
    # Denied on the card: nothing queued, nothing thrown away.
    assert _tasks(engine) == []
    assert (_row(engine, waiting).status, _row(engine, ready).status) == ("waiting", "ready")

    tool = SuggestionAnswerTool(app.state.platform)
    ctx = SimpleNamespace(own_id="msg-flags")
    queue = await tool.spend_check({"id": f"self_fix:{waiting}", "answer": "accept"}, ctx)
    assert queue.ask and queue.attended_only and queue.dont_ask_skips and not queue.auto_skips
    not_now = await tool.spend_check({"id": f"self_fix:{waiting}", "answer": "decline"}, ctx)
    assert not_now.words == f"{SF.NOT_NOW_LABEL} on “SELFFIX-CARD the PDF reader fails”: {SF.NOT_NOW_NOTE}"
    assert not_now.ask and not_now.auto_skips and not not_now.attended_only
    keep = await tool.spend_check({"id": f"self_fix:{ready}", "answer": "accept"}, ctx)
    assert keep.words == f"{SF.KEEP_LABEL} on “SELFFIX-CARD2 a ready fix”: {SF.KEEP_NOTE}" and keep.auto_skips
    throw = await tool.spend_check({"id": f"self_fix:{ready}", "answer": "decline"}, ctx)
    assert throw.ask and throw.dont_ask_skips and not throw.auto_skips and not throw.attended_only
    # Review (the Handbook's words): through the ONE helper both chat lanes and
    # the agent runtime call. Asking first, all four card; under Auto, Fix it
    # tonight and Throw it away still card while Keep the branch and Not now
    # are decided as any answer is; under "Don't ask", none cards.
    from iron_jarvis.tools.base import spend_checks_for

    calls = {name: ToolCall(id=name, name="suggestion_answer", arguments=a) for name, a in (
        ("queue", {"id": f"self_fix:{waiting}", "answer": "accept"}),
        ("not_now", {"id": f"self_fix:{waiting}", "answer": "decline"}),
        ("keep", {"id": f"self_fix:{ready}", "answer": "accept"}),
        ("throw", {"id": f"self_fix:{ready}", "answer": "decline"}),
    )}
    registry = app.state.platform.registry
    for mode, carded in (("approve_for_me", {"queue", "not_now", "keep", "throw"}), ("auto", {"queue", "throw"}),
                         ("yolo", set())):
        got = await spend_checks_for(registry, list(calls.values()), ctx, approval_mode=mode)
        assert {n for n, c in calls.items() if id(c) in got} == carded, (mode, got)
    # A queued fix offers no press: no card of its own (execute says so).
    _set(engine, waiting, status="queued", night_task_id="night_x")
    assert await tool.spend_check({"id": f"self_fix:{waiting}", "answer": "accept"}, ctx) is None
    # Every other suggestion: no opinion (the ask tier's own card).
    assert await tool.spend_check({"id": "preference:abc", "answer": "accept"}, ctx) is None


async def test_a_fix_that_changed_while_its_card_waited_is_not_pressed(tmp_path):
    """Review: the card named Not now; while it waited the fix ran and is
    ready, so decline is now Throw it away. The approved call never presses
    a press its card did not name."""
    from types import SimpleNamespace

    from iron_jarvis.inbox.tools import FIX_CHANGED, SuggestionAnswerTool

    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    tool = SuggestionAnswerTool(app.state.platform)
    fix_id = _fix(engine, "SELFFIX-CHANGED a fix")
    args = {"id": f"self_fix:{fix_id}", "answer": "decline"}
    ctx = SimpleNamespace(own_id="msg-changed", session_id="chat")
    check = await tool.spend_check(args, ctx)
    assert check.words.startswith(f"{SF.NOT_NOW_LABEL} on ")
    _set(engine, fix_id, status="ready", thread_id="build_changed1", commit_sha="abc1234def")
    out = await tool.execute(args, ctx)
    assert out.ok is False and out.error == FIX_CHANGED, out.error
    assert _row(engine, fix_id).status == "ready"
    # Asked again, its card names Throw it away.
    assert (await tool.spend_check(args, ctx)).words.startswith(f"{SF.THROW_LABEL} on ")
    # The card's own press still goes through.
    other = _fix(engine, "SELFFIX-SAME a fix")
    same = {"id": f"self_fix:{other}", "answer": "decline"}
    await tool.spend_check(same, ctx)
    done = await tool.execute(same, ctx)
    assert done.ok, done.error
    assert _row(engine, other).status == "declined"


async def test_keep_pressed_while_throw_it_away_runs_is_refused(tmp_path, monkeypatch):
    """Review: Throw it away CLAIMS the fix under its lock before the
    session's own throw-away runs, so Keep the branch (or a second Throw it
    away) pressed meanwhile, from another window or the phone, is answered
    "already answered"; never a fix left "kept" over a copy of the folder
    that went to the trash. A throw-away the session refuses gives the claim
    back."""
    from iron_jarvis.daemon.routes import improvements as IR

    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-RACE a fix")
    _set(engine, fix_id, status="ready", thread_id="build_race1", commit_sha="abc1234def", branch="ij/race")
    seen: dict = {}

    async def refused(d, method, path, body):
        return 409, "Its copy of the folder is in use."

    monkeypatch.setattr(IR, "answer_through_route", refused)
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/throw-away", {})
    assert status == 409 and out["detail"] == "Its copy of the folder is in use.", out
    assert _row(engine, fix_id).status == "ready" and not SF._THROWING

    async def discard(d, method, path, body):
        seen["path"] = path
        seen["keep"] = await asgi(app, "POST", f"/self-fixes/{fix_id}/keep", {})
        seen["throw"] = await asgi(app, "POST", f"/self-fixes/{fix_id}/throw-away", {})
        return 200, ""

    monkeypatch.setattr(IR, "answer_through_route", discard)
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/throw-away", {})
    assert status == 200 and out["status"] == "thrown_away", out
    assert seen["path"] == "/build/sessions/build_race1/git/discard"
    assert seen["keep"][0] == 409 and seen["throw"][0] == 409, seen
    assert _row(engine, fix_id).status == "thrown_away" and not SF._THROWING


# --------------------------------------------------------------------------- #
# the record decides; the notice names it
# --------------------------------------------------------------------------- #


def test_settle_reads_the_task_record_and_writes_only_over_what_it_read(tmp_path):
    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-CAS a fix")
    out = SF.queue(engine, app.state.platform.config, fix_id)
    # A task the list no longer holds: failed, said so.
    with session_scope(engine) as db:
        db.delete(db.get(N.NightTaskRecord, out["task_id"]))
        db.commit()
    assert SF.settle(engine) == [fix_id]
    row = _row(engine, fix_id)
    assert row.status == "failed" and json.loads(row.facts_json)["why"] == SF.TASK_GONE
    # A settle that read "queued" never writes over a fix answered since.
    assert SF._write_if(engine, fix_id, ("queued", out["task_id"]), status="ready") is False
    assert _row(engine, fix_id).status == "failed"
    assert SF.settle(engine) == []


def test_a_fix_whose_copy_of_the_folder_was_thrown_away_elsewhere_leaves_the_list(tmp_path, monkeypatch):
    """Last night's own Throw away (the session's copy of the folder removed)
    is read off the session's record at the next settle."""
    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-GONE a fix")
    with session_scope(engine) as db:
        row = db.get(SelfFixRecord, fix_id)
        row.status, row.thread_id, row.night_task_id = "ready", "build_gone1", "night_gone1"
        db.add(row)
        db.commit()
    monkeypatch.setattr(SF, "_git_of", lambda engine, thread: {"worktree": "x"})
    assert SF.settle(engine) == [] and _row(engine, fix_id).status == "ready"
    monkeypatch.setattr(SF, "_git_of", lambda engine, thread: {"worktree": "x", "removed_at": "2026-10-27T07:00:00"})
    assert SF.settle(engine) == [fix_id] and _row(engine, fix_id).status == "thrown_away"


def test_a_green_night_task_with_no_commit_is_not_ready(monkeypatch):
    """Ready needs Merge all's green AND a commit on the branch: a task that
    ended well but committed nothing says so, and offers nothing to keep."""
    from iron_jarvis.harness import night_morning as M

    monkeypatch.setattr(M, "summary_row", lambda task: {"state": "done", "tests": "passed", "thread_id": "",
                                                       "files": 0, "commit": None})
    monkeypatch.setattr(L, "why_not", lambda row, git: "")
    monkeypatch.setattr(SF, "_git_of", lambda engine, thread: {})
    facts = SF.task_facts(None, {"id": "night_x", "folder": "", "night": "2026-10-26"})
    assert facts["ready"] is False and facts["why"] == SF.NOTHING_COMMITTED and facts["commit"] == ""


def test_the_night_reviews_notice_names_a_ready_fix_once_and_never_rings_for_it():
    made = [{"kind": "preference", "id": "a"}]
    rung = NR.notice_payload("2026-10-26", made, 0, fixes=1)
    assert rung["body"].startswith("A fix to Iron Jarvis itself is ready on its own branch.")
    assert rung["fixes"] == 1
    assert NR.notice_payload("2026-10-26", made, 0, fixes=2)["body"].startswith(
        "2 fixes to Iron Jarvis itself are ready on their own branches.")
    quiet = NR.notice_payload("2026-10-26", [], 0, fixes=1)
    assert "fix" not in quiet["body"].lower() and "fixes" not in quiet


async def test_the_night_reviews_bell_row_names_a_ready_fix_on_one_night_only(tmp_path, monkeypatch):
    """Review: through ``announce_once`` and the event bus (the bell row):
    the first night that rings names the ready fix and marks it told; the
    next night that rings does not name it again; a night with nothing to
    say rings nothing for it."""
    from iron_jarvis.core.events import EventType

    app, _script, _source_dir = _desk(tmp_path)
    platform = app.state.platform
    engine = platform.engine
    fix_id = _fix(engine, "SELFFIX-TOLD a fix")
    _set(engine, fix_id, status="ready", thread_id="build_told1", commit_sha="abc1234def")
    with session_scope(engine) as db:
        for night in ("2026-10-27", "2026-10-28"):
            db.add(NightReviewRecord(night=night, state=NR.DONE,
                                     made_json=json.dumps([{"kind": "preference", "id": f"p-{night}"}])))
        db.add(NightReviewRecord(night="2026-10-29", state=NR.DONE, made_json="[]"))
        db.commit()
    rung: list[dict] = []
    real = platform.event_bus.publish

    async def bell(kind, payload, **kw):
        if kind == EventType.IMPROVEMENT_NIGHT_REVIEW:
            rung.append(dict(payload))
        return await real(kind, payload, **kw)

    monkeypatch.setattr(platform.event_bus, "publish", bell)
    assert await NR.announce_once(platform, "2026-10-29") is False and rung == []
    assert SF.ready_untold(engine) == [fix_id]
    assert await NR.announce_once(platform, "2026-10-27") is True
    (first,) = rung
    assert first["body"].startswith(SF.told_words(1) + " ") and first["fixes"] == 1, first
    assert json.loads(_row(engine, fix_id).facts_json)["told"] == "2026-10-27"
    assert SF.ready_untold(engine) == []
    assert await NR.announce_once(platform, "2026-10-28") is True
    second = rung[-1]
    assert len(rung) == 2 and "Iron Jarvis itself" not in second["body"] and "fixes" not in second, second
    # Review 3: the fix's line leads the notice's TEXT (its body); the title
    # is the night's own, the same as on a night with no fix to tell.
    assert first["title"] == second["title"] and "Iron Jarvis itself" not in first["title"], (first, second)


# --------------------------------------------------------------------------- #
# review 5: every door that puts a night task on the list, with a fix's task
# --------------------------------------------------------------------------- #


def _chat_desk(tmp_path, specs):
    """The real app with chat's scripted stream (``_app``) and every gate of
    D-21.1 met, as :func:`_desk` meets them."""
    from tests.test_settings_records_v1321 import _app

    app = _app(tmp_path / "home", specs)
    platform = app.state.platform
    platform.config.self_dev_enabled = True
    source = _source(tmp_path / "ij-source")
    platform.config.self_dev_root = str(source)
    _established(platform.engine)
    return app, source


def _runnable(platform, fix_id: str, task_id: str) -> bool:
    """The fix still points to ITS queued task and that task's start check
    lets it start (``self_fix.start_problem`` says nothing)."""
    row = _row(platform.engine, fix_id)
    task = N.get_task(platform.engine, task_id)
    return (row.status, row.night_task_id, task["state"],
            SF.start_problem(platform.config, platform.engine, task)) == ("queued", task_id, N.QUEUED, "")


@pytest.mark.parametrize("pass_between", [True, False])
async def test_chats_undo_never_puts_a_fixs_cancelled_task_back_and_fix_it_tonight_queues_it_again(
        tmp_path, pass_between):
    """Review 5: chat's Undo of night_task_cancel on a fix's night task is
    refused in words that name the fix's own door (Fix it tonight, on
    Improvements); the task stays cancelled, whether or not a night pass
    settled the fix in between, so nothing is left on the list that the
    night would refuse (``STALE_TASK``) or that would block the item's own
    press (the twin check). The press then queues a NEW task that starts."""
    from iron_jarvis.settings import records_build as RB
    from tests.test_chat_approvals_v1187 import _drive_stream
    from tests.test_records_build_v14380 import _undo
    from tests.test_settings_chat_tools_v1321 import _body
    from tests.test_settings_records_v1321 import _approve_all, _card

    app, _source_dir = _chat_desk(tmp_path, [("night_task_cancel", {"task": "SELFFIX-UNDO"})])
    platform = app.state.platform
    engine = platform.engine
    fix_id = _fix(engine, "SELFFIX-UNDO a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    frames = await _drive_stream(app, _body("cancel the SELFFIX-UNDO night task"), await _approve_all(app, []))
    assert N.get_task(engine, out["task_id"])["state"] == N.STOPPED
    card = _card(frames, "Night task cancelled")
    # The card names the fix by its title line, never its rules or report.
    assert "SELFFIX-UNDO" in card["label"] and "Rules for this task" not in json.dumps(card), card
    if pass_between:
        await night_routes.night_pass(app.state.d)
        row = _row(engine, fix_id)
        assert (row.status, row.thread_id) == ("failed", ""), row
    undone = await _undo(app, card, status=409)
    assert undone["detail"] == RB.FIX_NOT_PUT_BACK, undone
    assert N.get_task(engine, out["task_id"])["state"] == N.STOPPED
    assert N.rows_in(engine, N.QUEUED) == []
    await night_routes.night_pass(app.state.d)
    assert _row(engine, fix_id).status == "failed"
    item = await _item(app, fix_id)
    assert item["accept"]["label"] == SF.FIX_LABEL and item["accept"]["blocked"] == "", item["accept"]
    status, again = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, again
    assert again["task_id"] != out["task_id"] and _runnable(platform, fix_id, again["task_id"])


async def test_a_fixs_second_task_on_the_list_is_refused_in_a_fixs_words(tmp_path):
    """Review 5: the list's one-per-source check says a fix's words for a
    fix's task (``SELF_FIX_ON_LIST``), never "That issue". The state is made
    by hand: no door leaves a fix answerable while its task is on the list."""
    app, _script, _source_dir = _desk(tmp_path)
    engine = app.state.platform.engine
    fix_id = _fix(engine, "SELFFIX-TWIN a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    _set(engine, fix_id, status="failed", night_task_id="", thread_id="")
    status, twin = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 409 and twin["detail"] == N.SELF_FIX_ON_LIST, twin
    assert "issue" not in N.SELF_FIX_ON_LIST
    assert len(_tasks(engine)) == 1 and _row(engine, fix_id).status == "failed"


async def test_every_other_door_leaves_a_fixs_task_runnable_or_ends_it_where_fix_it_tonight_answers(
        tmp_path, monkeypatch):
    """Review 5, the kind closed: every other door that moves, edits,
    removes or recovers a night task, on a fix's task. The Tonight list's
    move and chat's move and its Undo change only the order; the Tonight
    list's edit of its words keeps it the fix's task; a restart that finds it
    running with no session ends it failed (never back on the list); its
    removal ends the fix as gone. After each end the item's own press queues
    a new task that starts. The phone reaches only the sender's own work.
    (The board's and chat's "Do this tonight" and the edit form's folder and
    Try on: ``test_it_is_refused_for_a_folder_that_is_not_the_checked_source_folder``
    and ``test_a_queued_fixs_task_keeps_its_source_folder_and_one_model_when_edited``.)"""
    from iron_jarvis.harness import phone_code as PC
    from tests.test_chat_approvals_v1187 import _drive_stream
    from tests.test_records_build_v14380 import _undo
    from tests.test_settings_chat_tools_v1321 import _body
    from tests.test_settings_records_v1321 import _approve_all, _card

    app, _source_dir = _chat_desk(tmp_path, [("night_task_move", {"task": "SELFFIX-DOORS", "to": "bottom"})])
    platform = app.state.platform
    engine = platform.engine
    other = N.add_task(engine, folder=str(make_repo(tmp_path / "shop")), words="update the README")
    fix_id = _fix(engine, "SELFFIX-DOORS a fix")
    status, out = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200, out
    tid = out["task_id"]
    order = lambda: [t["id"] for t in N.rows_in(engine, N.QUEUED)]  # noqa: E731
    assert order() == [other["id"], tid]
    # The Tonight list's move.
    status, moved = await asgi(app, "POST", f"/build/night/{tid}/move", {"direction": "up"})
    assert status == 200 and order() == [tid, other["id"]] and _runnable(platform, fix_id, tid), moved
    # Chat's move, then its Undo.
    frames = await _drive_stream(app, _body("move the SELFFIX-DOORS task to the bottom of tonight's list"), await _approve_all(app, []))
    card = _card(frames, "Tonight's order changed")
    assert order() == [other["id"], tid] and _runnable(platform, fix_id, tid)
    await _undo(app, card)
    assert order() == [tid, other["id"]] and _runnable(platform, fix_id, tid)
    # The Tonight list's edit of its words.
    words = N.get_task(engine, tid)["words"] + "\nKeep the log line short."
    status, edited = await asgi(app, "PATCH", f"/build/night/{tid}", {"words": words})
    assert status == 200 and edited["words"] == words and _runnable(platform, fix_id, tid), edited
    # The phone: only the sender's own work, never a fix's task.
    who = PC.Asking(channel="telegram", sender_id="1001")
    assert all(t["id"] != tid for w in PC.my_works(engine, who) for t in w.tasks)
    # Only the fix's task from here on (the other would start at the pass).
    status, _ = await asgi(app, "DELETE", f"/build/night/{other['id']}")
    assert status == 200
    # A restart: running, no session made: it ends failed, never queued.
    assert N.mark_running(engine, tid)
    monkeypatch.setattr(night_routes, "NO_SESSION_GIVE_UP_S", 0.0)
    await night_routes.night_pass(app.state.d)
    assert N.get_task(engine, tid)["state"] == N.FAILED and N.rows_in(engine, N.QUEUED) == []
    row = _row(engine, fix_id)
    assert (row.status, row.thread_id) == ("failed", ""), row
    status, again = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200 and _runnable(platform, fix_id, again["task_id"]), again
    # Its removal from the Tonight list: the fix ends as gone, and is pressed again.
    status, _ = await asgi(app, "DELETE", f"/build/night/{again['task_id']}")
    assert status == 200
    await night_routes.night_pass(app.state.d)
    row = _row(engine, fix_id)
    assert row.status == "failed" and json.loads(row.facts_json)["why"] == SF.TASK_GONE, row
    status, third = await asgi(app, "POST", f"/self-fixes/{fix_id}/queue", {})
    assert status == 200 and _runnable(platform, fix_id, third["task_id"]), third
