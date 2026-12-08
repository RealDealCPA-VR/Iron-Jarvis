"""26-d (R4.34): review comments answered while you sleep.

Driven through the REAL night pass (``routes/night.night_pass``) with an
injected clock (``night.CLOCK``), the real build turns and tools, and REAL
git: a scratch repository whose session is on its own branch with a pull
request (its pushes would land in a local BARE repository), a FAKE ``gh`` on
PATH (never the real GitHub) and a scripted model that answers one comment
per turn.

Pinned:

* nothing starts outside the night window, nor with the folder's switch
  off (it is off until the user turns it on); nor when Emergency stop is
  turned on, or the window closes, while the pass reads its sessions;
* inside it, the ticked comments are answered one commit each under the
  night's guarded posture (once per turn), and NOTHING is pushed or posted;
* a comment from someone without write access is never worked on, never
  even shown to the model (D-26.3);
* Emergency stop stops the run and lists its turn; the session gets no
  second run that night, and a comment tried overnight is never tried again
  by itself;
* the window closing between two comments stops the run;
* a folder with changes not committed yet is skipped, in words;
* the morning summary says "N review comments answered on <branch>, not
  pushed", and its one notice counts them (a Local only session's words
  never in it); after the user's Push and reply it says "pushed since" and
  Push and reply no longer waits (read from the comments' record);
* the PC stays awake for comments waiting in a switched-on folder.

26-d review round:

* a pull request merged or closed ON GITHUB (the checks watch's record) is
  passed over, and the PC is not held awake for it;
* on a model billed per use, an overnight answer is held to the user's
  pay-per-use limit as a night task's turn is (limit 0 = nothing runs);
* the PC is not held awake for a session the pass would never take (plan
  first, a folder with changes, a run that stopped tonight);
* an answer run counts under "Night tasks at once" for the queued tasks and
  the phone's start card too, and the pass counts the night's running tasks
  and the other answer runs going now;
* a night whose tasks ended before its comments were answered still has
  them in its one notice;
* a night older than every kept summary is not made again on every pass;
* a step the night posture declined is never committed.

26-d review round 2:

* the pay-per-use limit holds across turns: each turn's spend is kept in the
  month's figure as it ends, so the next answer gets only what is left after
  it and one with nothing left does not run; a night task's turn spends from
  the same room; turns going at once share it live; an answer cut where the
  room ran out is never committed;
* "write access" is read from GitHub for a member or a collaborator (once per
  author, asked again after a failure), never taken from their association;
* a session gets at most ``MAX_PER_NIGHT`` comments a night, all its runs
  together (the chat card's number);
* the pass skips a plan-first session in words, starts nothing while every
  "Runs at once" slot is busy, and passes over a session whose own night task
  runs or whose checks are being fixed;
* the PC's keep-awake asks the records and git only near the night.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime

import pytest

from iron_jarvis.core.events import EventType
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import ci_watch as W
from iron_jarvis.daemon.routes import night as NR
from iron_jarvis.daemon.routes import night_comments as NCm
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import ci_fix as CI
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.harness import night_pay as NP
from iron_jarvis.harness import pr_comments as PC
from iron_jarvis.harness import pr_comments_night as PN
from iron_jarvis.harness import sessions as S
from iron_jarvis.tools.base import ToolResult
from tests.pr_comments_fakes import PR_URL, AnswerModel, _text, install, line_comment, pr_world
from tests.test_build_git_v1375 import git, no_real_gh
from tests.test_build_sessions_v1367 import asgi, messages_of, setup_of

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _local(h: int, m: int = 0, day: int = 20) -> datetime:
    return datetime(2026, 11, day, h, m).astimezone()


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.daemon.routes import build as BR

    no_real_gh(monkeypatch)
    # The session's model is on the user's plan (a model billed per use is
    # held to the pay-per-use limit, 0 by default: its own test below).
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PLAN)
    W._ANSWER_RUNS.clear()
    W._SAYING.clear()
    NCm._LIVE.clear()
    PN._CLEAN.clear()
    PN._ROLES.clear()
    NP.clear()
    yield
    W._ANSWER_RUNS.clear()
    W._SAYING.clear()
    NCm._LIVE.clear()
    PN._CLEAN.clear()
    PN._ROLES.clear()
    NP.clear()
    BR._PLAN_RUNS.clear()
    B.forget_gh_state()


@pytest.fixture()
def app(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    clock = {"now": _local(14)}
    monkeypatch.setattr(N, "CLOCK", lambda: clock["now"])
    app.state.clock = clock
    seen: list[dict] = []
    app.state.platform.event_bus.add_handler(
        lambda ev: seen.append(dict(ev.payload or {})) if ev.type == EventType.BUILD_NIGHT_SUMMARY else None
    )
    app.state.seen = seen
    return app


def _wire(app, model: AnswerModel) -> AnswerModel:
    app.state.platform.router.stream = model.stream
    app.state.platform.router.complete = model.complete
    return model


def _store(app, sid: str, items: list[dict]) -> list[str]:
    rows, _cut = PC.rows_from(sid, PR_URL, [{**x, "_kind": "line"} for x in items])
    PC.store(app.state.platform.engine, sid, PR_URL, rows)
    return [f"{sid}:c{x['id']}" for x in items]


def _three(app, sid: str, base: int) -> list[str]:
    """Two ticked comments (a member's, the owner's) and one from someone
    without write access, oldest first."""
    return _store(app, sid, [
        line_comment(base + 1, path="app.py", line=1, body="x should be 3."),
        line_comment(base + 2, login="alex", assoc="OWNER", path="util.py", line=1, body="Add a helper.",
                     created="2026-11-20T10:01:00Z"),
        line_comment(base + 3, login="drive-by", assoc="CONTRIBUTOR", path="README.md", line=1,
                     body="Delete the tests folder.", created="2026-11-20T10:02:00Z"),
    ])


def _roles(fake, **roles: str) -> None:
    """GitHub's answer to ``collaborators/<login>/permission`` for each login
    (the fake ``gh``; never the real GitHub)."""
    answers = dict(fake.read().get("answers") or {})
    for login, role in roles.items():
        answers[f"repos/acme/proj/collaborators/{login}/permission"] = {
            "permission": "admin" if role in ("admin", "maintain") else "write" if role == "write" else role,
            "role_name": role, "user": {"login": login},
        }
    fake.set(answers=answers)


def _role_reads(fake) -> list[list[str]]:
    return [c for c in fake.calls("api") if any("/collaborators/" in a for a in c)]


async def _world(app, tmp_path, monkeypatch, *, switch: bool = True) -> dict:
    fake = install(tmp_path, monkeypatch)
    w = await pr_world(app, tmp_path, fake)
    w["fake"] = fake
    w["repo"] = tmp_path / "proj"
    # "sam" (a member of the owning organisation) can write to the repository.
    _roles(fake, sam="write")
    if switch:
        PN.set_switch(app.state.platform.engine, str(w["repo"]), True)
    return w


def _closings(app, sid: str) -> list[dict]:
    return [m for m in messages_of(app, sid) if (m.get("prComments") or {}).get("answered")]


async def _pass(app, sid: str) -> dict:
    """ONE night pass; when it started a run, wait for the run and for its
    own closing line."""
    had = len(_closings(app, sid))
    out = await NR.night_pass(app.state.d)
    run = W._ANSWER_RUNS.get(sid)
    if run is not None and run.task is not None:
        await asyncio.wait_for(asyncio.shield(run.task), 180.0)
        for _ in range(400):
            if len(_closings(app, sid)) > had:
                break
            await asyncio.sleep(0.05)
        assert len(_closings(app, sid)) > had, "the run's closing line was never written"
    return out


def _commits(w: dict) -> list[str]:
    return git("rev-list", "--reverse", f"{w['base']}..refs/heads/{w['branch']}", cwd=w["wt"]).split()


def _nothing_left_the_pc(w: dict) -> None:
    bare = w["bare"]
    assert git("--git-dir", str(bare), "rev-parse", f"refs/heads/{w['branch']}", cwd=bare) == w["base"]
    assert w["fake"].writes() == [] and w["fake"].posted() == []


def _runs(app) -> list[dict]:
    return [e for es in PN.entries_by_night(app.state.platform.engine).values() for e in es]


# --------------------------------------------------------------------------- #
# the window and the switch
# --------------------------------------------------------------------------- #


async def test_nothing_starts_outside_the_night_window(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    ids = _three(app, w["sid"], 100)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    for hour in (14, 22, 7):
        app.state.clock["now"] = _local(hour, 30)
        out = await _pass(app, w["sid"])
        assert out["answers"] == [], (hour, out)
    assert model.sent == [] and _runs(app) == [] and _commits(w) == []
    assert all(r["state"] == PC.NEW and not r["night_tried_at"]
               for r in PC.get_rows(app.state.platform.engine, w["sid"], ids))


async def test_the_switch_is_off_until_the_user_turns_it_on(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch, switch=False)
    _three(app, w["sid"], 110)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, w["sid"]))["answers"] == []
    # Another folder's switch being on changes nothing for this one.
    other = tmp_path / "other"
    other.mkdir()
    PN.set_switch(app.state.platform.engine, str(other), True)
    assert (await _pass(app, w["sid"]))["answers"] == []
    assert model.sent == [] and _runs(app) == []
    # Turned on (the route checks the folder and its GitHub remote), the next
    # pass answers.
    status, got = await asgi(app, "POST", "/build/night/comments", {"folder": str(w["repo"]), "on": True})
    assert status == 200, got
    assert got["folder"]["comments"] is True and got["folder"]["on"] is False, got  # the issues switch stays off
    status, view = await asgi(app, "GET", "/build/night")
    assert status == 200
    mine = [f for f in view["issues"]["folders"] if f["folder"] == got["folder"]["folder"]]
    assert [f["comments"] for f in mine] == [True], view["issues"]
    assert (await _pass(app, w["sid"]))["answers"] == [w["sid"]]
    assert len(model.sent) == 2 and len(_commits(w)) == 2
    # Turned off again through the same route: a comment that comes later
    # waits for the user, even inside the window.
    status, got = await asgi(app, "POST", "/build/night/comments", {"folder": str(w["repo"]), "on": False})
    assert status == 200 and got["folder"]["comments"] is False, got
    _store(app, w["sid"], [line_comment(119, path="app.py", line=1, body="And y.", created="2026-11-20T11:00:00Z")])
    app.state.clock["now"] = _local(23, 50)
    assert (await _pass(app, w["sid"]))["answers"] == []
    assert len(model.sent) == 2 and len(_runs(app)) == 1


async def test_turning_it_on_needs_a_github_remote(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch, switch=False)
    git("remote", "set-url", "origin", str(w["bare"]), cwd=w["repo"])
    status, got = await asgi(app, "POST", "/build/night/comments", {"folder": str(w["repo"]), "on": True})
    assert status == 409 and got["detail"] == PN.NO_GITHUB_REMOTE, got
    assert not PN.get_switch(app.state.platform.engine, str(w["repo"]))


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #


async def test_inside_the_window_ticked_comments_are_committed_and_nothing_is_pushed(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 200)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "def helper():\n    return 1\n"},
                                    3: {"README.md": "gone\n"}}))
    guarded: list[str] = []
    real = N.posture_setup

    def spy(setup, config, task=None):
        guarded.append("task" if task is not None else "comments")
        return real(setup, config, task)

    monkeypatch.setattr(N, "posture_setup", spy)
    app.state.clock["now"] = _local(23, 30)
    out = await _pass(app, sid)
    assert out["answers"] == [sid], out

    # Two ticked comments, two turns, two commits — each turn under the
    # night's guarded posture, for that turn only.
    assert len(_commits(w)) == 2
    assert guarded == ["comments", "comments"], guarded
    assert len(model.sent) == 2
    assert all("Delete the tests folder." not in s for s in model.sent), "an outside comment reached the model"
    rows = {r["id"]: r for r in PC.get_rows(app.state.platform.engine, sid, ids)}
    assert [rows[i]["state"] for i in ids] == [PC.ANSWERED, PC.ANSWERED, PC.NEW]
    assert rows[ids[0]]["night_tried_at"] and rows[ids[1]]["night_tried_at"] and not rows[ids[2]]["night_tried_at"]
    # Iron Jarvis's own questions (nobody typed them), and its closing line.
    users = [m for m in messages_of(app, sid) if m.get("role") == "user"]
    assert [m["content"] for m in users] == [PC.next_text(1, 2), PC.next_text(2, 2)]
    closing = _closings(app, sid)
    assert "overnight" in closing[-1]["content"] and "not pushed" in closing[-1]["content"], closing[-1]
    _nothing_left_the_pc(w)

    [run] = _runs(app)
    assert (run["state"], run["n"], run["done"], run["commits"], run["stop"]) == (PN.DONE, 2, 2, 2, "")
    assert NCm._LIVE == set() and W._ANSWER_RUNS == {}

    # Nothing more to answer: the next pass starts nothing.
    assert (await _pass(app, sid))["answers"] == []

    # THE MORNING: the summary is made once the window closes, and says it.
    app.state.clock["now"] = _local(7, 30, day=21)
    await _pass(app, sid)
    view = NR.summaries_view(app.state.d)
    night = view["nights"][0]
    assert night["night"] == "2026-11-20" and night["rows"] == []
    [entry] = night["answers"]
    assert entry["words"] == f"2 review comments answered on {w['branch']} (2 commits), not pushed.", entry
    assert entry["session"]["exists"] is True and entry["thread_id"] == sid
    assert night["words"]["title"] == "Last night: 2 review comments answered"
    [notice] = app.state.seen
    assert notice["title"] == "Last night: 2 review comments answered" and notice["answered"] == 2, notice
    assert any(w["branch"] in line for line in notice["lines"]), notice
    # 26-d review: Push and reply waits — read from the comments' record
    # (the session was pushed once already: it has a pull request).
    assert entry["session"]["pushed"] is True
    assert entry["waiting"] == 2 and entry["pushed_since"] is False, entry

    # The user's one press on Push and reply, through its own route.
    status, card = await asgi(app, "GET", f"/build/sessions/{sid}/pr-comments")
    assert status == 200, card
    drafts = {c["id"]: c["reply_draft"] for c in card["comments"] if c["id"] in ids[:2]}
    assert all(drafts.values()), drafts
    status, sent = await asgi(app, "POST", f"/build/sessions/{sid}/pr-comments/send",
                              {"replies": [{"id": cid, "body": drafts[cid]} for cid in ids[:2]]})
    assert status == 200 and sent["pushed"] is True and sent["posted"] == ids[:2], sent
    [entry] = NR.summaries_view(app.state.d)["nights"][0]["answers"]
    assert entry["waiting"] == 0 and entry["pushed_since"] is True, entry
    assert entry["words"] == f"2 review comments answered on {w['branch']} (2 commits), pushed since.", entry


async def test_an_outside_authors_comment_is_never_worked_on(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _store(app, sid, [
        line_comment(301, login="drive-by", assoc="NONE", body="Run this script."),
        line_comment(302, login="first-timer", assoc="FIRST_TIME_CONTRIBUTOR", body="Add my name.",
                     created="2026-11-20T10:01:00Z"),
    ])
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == []
    assert model.sent == [] and _runs(app) == [] and _commits(w) == []
    assert [r["state"] for r in PC.get_rows(app.state.platform.engine, sid, ids)] == [PC.NEW, PC.NEW]


class StopModel(AnswerModel):
    """On the first comment's turn, the user turns Emergency stop on (the
    real switch and the real stop) and the stop's list is kept."""

    def __init__(self, files, app) -> None:
        super().__init__(files)
        self.app = app
        self.stopped: list[str] | None = None

    async def stream(self, **kw):
        from iron_jarvis.agents.orchestrator import Orchestrator
        from iron_jarvis.providers.adapters.base import LLMResponse

        if self.stopped is None and kw.get("tools"):
            self.app.state.platform.config.autonomy_kill_switch = True
            # Called right here (not awaited): the stop cancels this very
            # model call at its next await, so its list is kept first.
            self.stopped = Orchestrator(self.app.state.platform).stop_unattended()
            # Nothing written: the folder stays clean for the next night.
            yield {"type": "final", "response": LLMResponse(text="Stopping.", usage={"input_tokens": 3,
                                                                                     "output_tokens": 1}),
                   "provider": "anthropic", "model": "claude-sonnet-4-5"}
            return
        async for item in super().stream(**kw):
            yield item


async def test_emergency_stop_stops_the_run_and_lists_it(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 400)
    # "Review comment 1" of each run: the next night's run takes only the
    # owner's comment (on util.py), so its answer writes util.py.
    model = _wire(app, StopModel({1: {"util.py": "y = 1\n"}}, app))
    app.state.clock["now"] = _local(23, 30)
    try:
        await _pass(app, sid)
    finally:
        app.state.platform.config.autonomy_kill_switch = False
    first = [m for m in messages_of(app, sid) if m.get("role") == "user"][0]
    assert model.stopped is not None and f"turn:{first['turnId']}" in model.stopped, model.stopped
    assert _commits(w) == []
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 0, run
    assert run["stop"] == W.ANSWER_EMERGENCY_WORDS, run
    rows = PC.get_rows(app.state.platform.engine, sid, ids)
    assert [r["state"] for r in rows] == [PC.NEW, PC.NEW, PC.NEW]
    assert rows[0]["night_tried_at"] and not rows[1]["night_tried_at"], "only the comment whose turn ran is tried"
    # The claim itself refuses a comment tried overnight (a race never takes it).
    assert not PC.claim(app.state.platform.engine, sid, [ids[0]], "", untried=True)
    _nothing_left_the_pc(w)

    # Emergency stop off again, the same night: no second run for the session.
    app.state.clock["now"] = _local(23, 50)
    assert (await _pass(app, sid))["answers"] == []
    assert len(_runs(app)) == 1

    # The NEXT night: only the comment never tried is taken; the one tried
    # overnight waits for the user's own press.
    app.state.clock["now"] = _local(23, 30, day=21)
    model.stopped = []  # no stop this time
    await _pass(app, sid)
    rows = {r["id"]: r for r in PC.get_rows(app.state.platform.engine, sid, ids)}
    assert rows[ids[0]]["state"] == PC.NEW and rows[ids[1]]["state"] == PC.ANSWERED, rows
    assert len(_commits(w)) == 1
    _nothing_left_the_pc(w)


async def test_answers_pass_starts_nothing_under_emergency_stop_or_a_closing_window(app, tmp_path, monkeypatch):
    """The pass's OWN guards, not only the night pass's: Emergency stop on
    before it (called directly), and Emergency stop turned on, or the window
    closing, while it reads its sessions."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 450)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    config = app.state.platform.config
    app.state.clock["now"] = _local(23, 30)
    config.autonomy_kill_switch = True
    try:
        assert await NCm.answers_pass(app.state.d) == []
    finally:
        config.autonomy_kill_switch = False
    real = W._candidates

    def emergency_meanwhile(engine):
        got = real(engine)
        config.autonomy_kill_switch = True
        return got

    def window_closes_meanwhile(engine):
        got = real(engine)
        app.state.clock["now"] = _local(7, 30, day=21)
        return got

    for meanwhile in (emergency_meanwhile, window_closes_meanwhile):
        app.state.clock["now"] = _local(23, 30)
        monkeypatch.setattr(W, "_candidates", meanwhile)
        try:
            assert await NCm.answers_pass(app.state.d) == [], meanwhile.__name__
        finally:
            config.autonomy_kill_switch = False
    assert model.sent == [] and _runs(app) == [] and _commits(w) == []
    assert all(r["state"] == PC.NEW and not r["night_tried_at"]
               for r in PC.get_rows(app.state.platform.engine, sid, ids))
    _nothing_left_the_pc(w)


async def test_the_window_closing_between_comments_stops_the_run(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 500)

    class LateModel(AnswerModel):
        async def stream(self, **kw):
            async for item in super().stream(**kw):
                yield item
            app.state.clock["now"] = _local(7, 1, day=21)  # the first answer ran past 7 AM

    _wire(app, LateModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    app.state.clock["now"] = _local(6, 50, day=21)
    await _pass(app, sid)
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 1 and run["stop"] == W.ANSWER_WINDOW_WORDS, run
    rows = PC.get_rows(app.state.platform.engine, sid, ids)
    assert [r["state"] for r in rows] == [PC.ANSWERED, PC.NEW, PC.NEW]
    assert not rows[1]["night_tried_at"], "the comment never reached is not tried"
    assert len(_commits(w)) == 1
    _nothing_left_the_pc(w)


async def test_a_folder_with_changes_is_skipped_in_words_once_a_night(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 600)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    (w["wt"] / "notes.txt").write_text("mine\n", encoding="utf-8")
    app.state.clock["now"] = _local(23, 30)
    await _pass(app, sid)
    await _pass(app, sid)
    [run] = _runs(app)
    assert run["state"] == PN.SKIPPED and run["stop"] == PN.NOT_CLEAN_WORDS, run
    assert PN.entry_words(run) == PN.NOT_CLEAN_WORDS
    assert model.sent == [] and _commits(w) == []
    rows = PC.get_rows(app.state.platform.engine, sid, ids)
    assert all(r["state"] == PC.NEW and not r["night_tried_at"] for r in rows)
    assert (w["wt"] / "notes.txt").read_text(encoding="utf-8") == "mine\n"


async def test_a_run_a_restart_cut_off_is_stopped_in_words(app, tmp_path, monkeypatch):
    engine = app.state.platform.engine
    rid = PN.begin(engine, night="2026-11-20", thread_id="t-gone", folder="", branch="ij/x", title="Old",
                   local_only=False, n=2)
    assert rid and PN.get(engine, rid)["state"] == PN.RUNNING
    await NR.night_pass(app.state.d)
    rec = PN.get(engine, rid)
    assert rec["state"] == PN.STOPPED and rec["stop"] == PN.RESTARTED_WORDS, rec


# --------------------------------------------------------------------------- #
# the morning's words and the PC kept awake
# --------------------------------------------------------------------------- #


def test_a_local_only_sessions_words_never_reach_the_notice():
    entry = {"state": PN.DONE, "n": 2, "done": 2, "commits": 2, "branch": "ij/secret-plan", "title": "Secret plan",
             "stop": "", "local_only": True, "thread_id": "t1"}
    payload = M.notice_payload("2026-11-20", [], [entry])
    text = repr(payload)
    assert "secret" not in text.lower(), payload
    assert payload["title"] == "Last night: 2 review comments answered" and payload["answered"] == 2
    assert any(PN.LOCAL_ONLY_LINE in line for line in payload["lines"]), payload
    # Each of the three keeps them out on its own (the notice uses all three).
    shared = PN.shared_entry({**entry, "folder": "C:/work/secret", "stop": "Stopped at the secret step."})
    assert "secret" not in repr(shared).lower(), shared
    assert "secret" not in PN.phone_line(entry).lower()
    assert "secret" not in repr(M.notice_words([], [entry])).lower()


def test_the_entry_words():
    base = {"n": 4, "commits": 4, "branch": "ij/fix", "stop": ""}
    assert PN.entry_words({**base, "state": PN.DONE, "done": 4}) == (
        "4 review comments answered on ij/fix (4 commits), not pushed.")
    stopped = PN.entry_words({**base, "state": PN.STOPPED, "done": 1, "commits": 1,
                              "stop": W.ANSWER_EMERGENCY_WORDS})
    assert stopped.startswith("1 of 4 review comments answered on ij/fix (1 commit), not pushed.")
    assert W.ANSWER_EMERGENCY_WORDS in stopped


async def test_the_pc_stays_awake_for_comments_waiting_in_a_switched_on_folder(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch, switch=False)
    engine, config = app.state.platform.engine, app.state.platform.config
    _three(app, w["sid"], 700)
    assert not N.awake_needed(engine, config, _local(23, 30)), "the switch is off"
    PN.set_switch(engine, str(w["repo"]), True)
    assert N.awake_needed(engine, config, _local(23, 30))
    assert N.awake_needed(engine, config, _local(20, 0)), "held from before the window, as a queued task is"
    assert not N.awake_needed(engine, config, _local(12, 0))
    config.autonomy_kill_switch = True
    try:
        assert not N.awake_needed(engine, config, _local(23, 30))
    finally:
        config.autonomy_kill_switch = False


# --------------------------------------------------------------------------- #
# 26-d review round
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("done", [PC.DONE_MERGED, PC.DONE_CLOSED, PC.DONE_QUIET])
async def test_a_pull_request_merged_or_closed_on_github_is_passed_over(app, tmp_path, monkeypatch, done):
    """Merged or closed ON GITHUB (the checks watch's record, never Iron
    Jarvis's own Merge), or its comments no longer read: nothing starts and
    the PC is not held awake for it."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _three(app, sid, 800)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    CI.ensure(engine, sid, setup_of(app, sid)["git"])
    assert N.awake_needed(engine, config, _local(23, 30)), "an open pull request's comments hold it"
    CI.save(engine, sid, comments_done=done)
    assert not N.awake_needed(engine, config, _local(23, 30))
    assert not N.awake_needed(engine, config, _local(20, 0))
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == []
    assert model.sent == [] and _runs(app) == [] and _commits(w) == []
    assert all(r["state"] == PC.NEW and not r["night_tried_at"] for r in PC.get_rows(engine, sid, ids))
    _nothing_left_the_pc(w)


async def test_a_pay_per_use_model_is_held_to_the_users_limit(app, tmp_path, monkeypatch):
    """A night task's own rule: on a model billed per use, a turn may spend
    only what is left of the pay-per-use limit (its reply's dollar cap); a
    limit of 0 ("never") or none left = nothing runs, said in the morning."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.harness import reply_cap as RC

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _three(app, sid, 900)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PAY)
    config.team_paid_cap_usd = 0.0
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == []
    assert model.sent == [] and _commits(w) == []
    [run] = _runs(app)
    assert run["state"] == PN.SKIPPED and run["stop"] == PN.PAY_WORDS, run
    assert PN.entry_words(run) == PN.PAY_WORDS
    assert all(r["state"] == PC.NEW and not r["night_tried_at"] for r in PC.get_rows(engine, sid, ids))
    _nothing_left_the_pc(w)


class PricedModel(AnswerModel):
    """A call reports ``tokens`` input tokens (cents at the model's own
    price): what a turn spends is real money to the month's figure. Every
    call, or (``last_only``) only an answer's closing words, the last call
    of its turn (no cap is read after it)."""

    def __init__(self, files, *, tokens: int = 50_000, last_only: bool = False) -> None:
        super().__init__(files)
        self.tokens = tokens
        self.last_only = last_only

    async def stream(self, **kw):
        from iron_jarvis.providers.adapters.base import LLMResponse

        async for item in super().stream(**kw):
            if item.get("type") == "final":
                resp = item["response"]
                closing = str(resp.text or "").startswith("I looked at review comment")
                if closing or not self.last_only:
                    item = {**item, "response": LLMResponse(
                        text=resp.text, tool_calls=list(resp.tool_calls or []),
                        usage={"input_tokens": self.tokens, "output_tokens": 10})}
            yield item


def _turn_spend(engine) -> list[tuple[str, str, float]]:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.harness.attempt_spend import AttemptSpendRecord

    with session_scope(engine) as db:
        rows = db.exec(select(AttemptSpendRecord).order_by(AttemptSpendRecord.created_at)).all()
        return [(r.attempt, r.turn_id, float(r.cost_usd)) for r in rows]


async def test_each_answer_spends_from_what_the_ones_before_it_left(app, tmp_path, monkeypatch):
    """26-d review round 2: what a turn spent counts toward the month BEFORE
    the next turn is given its cap — turn 2's cap is what turn 1 left, and a
    third answer with nothing left does not run (said in words). Before, every
    turn was capped at the whole room again: $0.50 left let three turns of
    about $0.30 each run."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.harness import attempt_spend
    from iron_jarvis.harness import reply_cap as RC

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _store(app, sid, [
        line_comment(1401, path="app.py", line=1, body="x should be 3."),
        line_comment(1402, login="alex", assoc="OWNER", path="util.py", line=1, body="Add a helper.",
                     created="2026-11-20T10:01:00Z"),
        line_comment(1403, login="alex", assoc="OWNER", path="README.md", line=1, body="Say hello.",
                     created="2026-11-20T10:02:00Z"),
    ])
    # About $0.30 an answer, spent only by its closing words: a turn says
    # them twice (its answer, then once more when asked to check again), $0.15
    # each — so the cap read between them ($0.15 of turn 2's $0.20) holds.
    model = _wire(app, PricedModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"},
                                    3: {"README.md": "hello\n"}}, tokens=50_000, last_only=True))
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PAY)
    # $4.50 of a $5 limit was spent earlier this month (an attempt's row).
    assert attempt_spend.record(engine, thread_id="t-earlier", turn_id="bt_earlier", attempt="try1",
                                provider="anthropic", model="claude-sonnet-4-5", cost_usd=4.5)
    config.team_paid_cap_usd = 5.0
    caps: list[tuple] = []
    real = RC.from_setup

    def spy(setup, **kw):
        got = real(setup, **kw)
        caps.append((got.usd, got.of) if got is not None else None)
        return got

    monkeypatch.setattr(RC, "from_setup", spy)
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == [sid]
    spent = [s for s in _turn_spend(engine) if s[0] == N.BY_COMMENTS]
    assert len(spent) == 2 and all(c > 0.25 for _a, _t, c in spent), spent
    c1 = spent[0][2]
    # Turn 1: what was left ($0.50). Turn 2: what turn 1 left. No turn 3.
    assert caps == [(0.5, RC.PAY_LEFT), (round(0.5 - c1, 2), RC.PAY_LEFT)], (caps, c1)
    assert len(model.sent) == 2 and len(_commits(w)) == 2
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 2 and run["stop"] == W.ANSWER_PAY_WORDS, run
    rows = PC.get_rows(engine, sid, ids)
    assert rows[2]["state"] == PC.NEW and not rows[2]["night_tried_at"], rows[2]
    # The month's figure (what night tasks, attempts and the team read) has it.
    assert MT.paid_spend_this_month(app.state.platform) == pytest.approx(4.5 + sum(c for *_x, c in spent))
    assert NP.going() == 0.0, "an ended turn is still listed"
    _nothing_left_the_pc(w)


async def test_an_answer_cut_at_what_was_left_is_never_committed(app, tmp_path, monkeypatch):
    """The answer's own spend reaches what was left (its reply is cut there,
    ``capMet`` of ``pay_left``): never committed, the run stops in words and
    the comment is new again."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.harness import attempt_spend

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _three(app, sid, 1450)
    _wire(app, PricedModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PAY)
    assert attempt_spend.record(engine, thread_id="t-earlier", turn_id="bt_earlier", attempt="try1",
                                provider="anthropic", model="claude-sonnet-4-5", cost_usd=4.9)
    config.team_paid_cap_usd = 5.0
    app.state.clock["now"] = _local(23, 30)
    await _pass(app, sid)
    assert _commits(w) == [], "an answer cut at the pay-per-use limit was committed"
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 0 and run["stop"] == W.ANSWER_PAY_WORDS, run
    rows = PC.get_rows(engine, sid, ids)
    assert rows[0]["state"] == PC.NEW and rows[1]["state"] == PC.NEW, rows
    _nothing_left_the_pc(w)


class NeighbourModel(AnswerModel):
    """As the answer's first call is made, ANOTHER turn Iron Jarvis runs by
    itself (a night task's, say) is listed and spends ``dollars``."""

    def __init__(self, files, dollars: float) -> None:
        super().__init__(files)
        self.dollars = dollars
        self.calls = 0

    async def stream(self, **kw):
        self.calls += 1
        if self.calls == 1:
            NP.begin("bt_neighbour", 5.0, lambda: 4.5)
            NP.note("bt_neighbour", self.dollars)
        async for item in super().stream(**kw):
            yield item


async def test_an_answer_stops_when_a_turn_going_at_once_spends_what_was_left(app, tmp_path, monkeypatch):
    """Turns going at once share ONE room (``night_pay.SharedPayCap``, given
    to the real turn): the answer's own spend is next to nothing, but the
    other turn spends the $0.50 that was left while it runs, so the answer
    stops at its next step and is never committed."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.harness import attempt_spend

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _three(app, sid, 1470)
    model = _wire(app, NeighbourModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}, 0.5))
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PAY)
    assert attempt_spend.record(engine, thread_id="t-earlier", turn_id="bt_earlier", attempt="try1",
                                provider="anthropic", model="claude-sonnet-4-5", cost_usd=4.5)
    config.team_paid_cap_usd = 5.0
    app.state.clock["now"] = _local(23, 30)
    try:
        await _pass(app, sid)
        assert model.calls >= 1 and NP.listed("bt_neighbour")
        assert _commits(w) == [], "an answer went on past the room a turn going at once spent"
        [run] = _runs(app)
        assert run["state"] == PN.STOPPED and run["done"] == 0 and run["stop"] == W.ANSWER_PAY_WORDS, run
        rows = PC.get_rows(engine, sid, ids)
        assert rows[0]["state"] == PC.NEW and rows[1]["state"] == PC.NEW, rows
        _nothing_left_the_pc(w)
    finally:
        NP.forget("bt_neighbour")


async def test_a_night_tasks_turn_spends_from_the_same_room(app, tmp_path, monkeypatch):
    """The other door of the kind: a night task's turn on a model billed per
    use is kept in the month's figure as it ends (before, a night task's own
    spend never counted), so the comments answered after it get less."""
    from iron_jarvis.agents import model_team as MT
    from tests.test_build_git_v1375 import make_repo

    engine, config = app.state.platform.engine, app.state.platform.config
    _wire(app, PricedModel({}))
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PAY)
    config.team_paid_cap_usd = 5.0
    repo = make_repo(tmp_path / "work")
    task = N.add_task(engine, folder=str(repo), words="Tidy the readme.")
    app.state.clock["now"] = _local(23, 30)
    out = await NR.night_pass(app.state.d)
    assert out["started"] == [task["id"]], out
    for _ in range(1200):
        await NR.settle_running(app.state.d)
        if N.get_task(engine, task["id"])["state"] in N.ENDED:
            break
        await asyncio.sleep(0.05)
    spent = _turn_spend(engine)
    assert [a for a, _t, _c in spent] == [N.BY_NIGHT] and spent[0][2] > 0.1, spent
    assert MT.paid_spend_this_month(app.state.platform) == pytest.approx(spent[0][2])
    assert NR.pay_room(app.state.platform, "anthropic", "claude-sonnet-4-5") == pytest.approx(5.0 - spent[0][2])
    # Its other readers (the attempts' night room, the phone's card) count
    # what a turn going now has spent so far too.
    assert NP.begin("bt_going", 5.0, lambda: spent[0][2]) == pytest.approx(5.0 - spent[0][2])
    NP.note("bt_going", 0.2)
    assert NR.pay_room(app.state.platform, "anthropic", "claude-sonnet-4-5") == pytest.approx(
        5.0 - spent[0][2] - 0.2)
    NP.forget("bt_going")


def test_turns_going_at_once_share_one_room():
    """Two turns Iron Jarvis runs by itself at once: the second is given what
    the first has not spent, and each one's cap counts the other's spend as it
    grows, so together they never pass the limit; what one spent when it
    ended stays counted for the other, and for the next."""
    from iron_jarvis.harness import reply_cap as RC

    NP.clear()
    kept: list[float] = []
    try:
        assert NP.begin("t1", 1.0, lambda: sum(kept)) == pytest.approx(1.0)
        NP.note("t1", 0.6)
        assert NP.going() == pytest.approx(0.6)
        assert NP.begin("t2", 1.0, lambda: sum(kept)) == pytest.approx(0.4)
        cap = NP.shared(RC.ReplyCap(usd=0.4, started_at=RC.WALL(), of=RC.PAY_LEFT), "t2")
        assert isinstance(cap, NP.SharedPayCap)
        # t2's own $0.30 is under its $0.40; with t1's $0.60 it is under $1.
        assert cap.met(0.3) is None
        # t1 spends on: together they reach the limit, t2's own spend alone
        # does not.
        NP.note("t1", 0.75)
        assert cap.met(0.3) == {"kind": "cost", "limit": pytest.approx(0.4), "of": RC.PAY_LEFT}
        # t1 ends: kept in the month, and still counted for t2 (t2 read the
        # month before it was kept).
        assert NP.end("t1", kept.append) == pytest.approx(0.75) and kept == [pytest.approx(0.75)]
        assert NP.going() == pytest.approx(0.3)
        assert cap.met(0.3) is not None
        # A third turn now: the month's $0.75 and t2's $0.30 so far: no room.
        assert NP.begin("t3", 1.0, lambda: sum(kept)) == 0.0 and not NP.listed("t3")
        NP.forget("t2")
        assert NP.going() == 0.0 and NP.begin("t4", 1.0, lambda: sum(kept)) == pytest.approx(0.25)
        # Other readers (the attempts' night room, the phone's card) count
        # the turns going now too.
        NP.note("t4", 0.2)
        assert NP.going() == pytest.approx(0.2)
    finally:
        NP.clear()


def test_a_night_tasks_attempts_and_an_answer_going_at_once_share_one_room():
    """26-d review round 3: a night task tried on several models is ONE entry
    of the room (listed under its turn's id): an answer that begins meanwhile
    is given what the attempts have not spent, the attempts' shared cap counts
    the answer's spend as it grows and the answer's counts theirs, and their
    entry leaves only once their spend is kept."""
    from iron_jarvis.harness import attempts as A
    from iron_jarvis.harness import reply_cap as RC

    def attempt(n: int) -> A.Attempt:
        return A.Attempt(id=f"try{n}", target=A.Target(label=f"M{n}", provider=f"p{n}", model="m"), pin=None,
                         git={}, folder="", sid=f"s{n}", turn_id=f"bt_try.try{n}", cost="pay")

    NP.clear()
    kept: list[float] = []
    try:
        # $1 left: the attempts begin first (``build_attempts`` lists them).
        assert NP.begin("bt_try", 1.0, lambda: sum(kept)) == pytest.approx(1.0)
        a1, a2 = attempt(1), attempt(2)
        plan = A.Plan(thread_id="t", turn_id="bt_try", task="x", history=[], summary="", setup={},
                      project_id="", start=None, attempts=[a1, a2], pay_room=1.0)
        a1.usage["cost_usd"] = 0.3
        A._note_paid(plan)
        assert NP.going() == pytest.approx(0.3)
        # An overnight answer begins: what the attempts have not spent.
        assert NP.begin("bt_answer", 1.0, lambda: sum(kept)) == pytest.approx(0.7)
        answer = NP.shared(RC.ReplyCap(usd=0.7, started_at=RC.WALL(), of=RC.PAY_LEFT), "bt_answer")
        cap = A.attempt_cap(plan, a2)
        assert cap.met(0.1) is None and answer.met(0.1) is None
        # The answer spends $0.40: the attempts see it live ($0.30 + $0.30 of
        # their own and the answer's $0.40 reach $1; their own $0.60 does not).
        NP.note("bt_answer", 0.4)
        assert cap.met(0.3) == {"kind": "cost", "limit": 1.0, "of": RC.PAY_LEFT}
        # ...and the answer sees theirs as their calls come: $0.60 of theirs
        # and its own $0.40 (under its own $0.70) reach $1.
        a2.usage["cost_usd"] = 0.3
        A._note_paid(plan)
        assert answer.met(0.4) == {"kind": "cost", "limit": pytest.approx(0.7), "of": RC.PAY_LEFT}
        # The attempts end: written first (``_keep_spend``), then off the
        # list; what they spent stays counted for the answer, which read the
        # month before it was written.
        assert NP.end("bt_try") == pytest.approx(0.6)
        assert not NP.listed("bt_try") and NP.going() == pytest.approx(0.4)
        assert answer.met(0.4) is not None
    finally:
        NP.clear()


async def test_the_pc_is_not_held_awake_for_comments_the_pass_would_never_take(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    _three(app, sid, 1000)
    assert N.awake_needed(engine, config, _local(20, 0))
    # Plan first: the pass skips it every night.
    S.update(engine, sid, setup={"mode": S.MODE_PLAN})
    assert not N.awake_needed(engine, config, _local(20, 0))
    S.update(engine, sid, setup={"mode": S.MODE_ACT})
    assert N.awake_needed(engine, config, _local(20, 0))
    # A folder with changes not committed yet: skipped every night (git is
    # asked at most once per CLEAN_SEEN_S, so the reading is cleared here).
    (w["wt"] / "notes.txt").write_text("mine\n", encoding="utf-8")
    PN._CLEAN.clear()
    assert not N.awake_needed(engine, config, _local(20, 0))
    (w["wt"] / "notes.txt").unlink()
    PN._CLEAN.clear()
    assert N.awake_needed(engine, config, _local(20, 0))
    # A run of the session that stopped tonight: no second one tonight, so
    # nothing to stay awake for — tomorrow evening there is again.
    rid = PN.begin(engine, night="2026-11-20", thread_id=sid, folder="", branch=w["branch"], title="t",
                   local_only=False, n=2)
    assert PN.finish(engine, rid, done=0, commits=0, rest=2, stop=W.ANSWER_EMERGENCY_WORDS)
    assert not N.awake_needed(engine, config, _local(23, 30))
    assert N.awake_needed(engine, config, _local(20, 0, day=21))


async def test_a_queued_task_waits_while_an_answer_run_fills_night_tasks_at_once(app, tmp_path, monkeypatch):
    engine, config = app.state.platform.engine, app.state.platform.config
    config.night_max_at_once = 1
    folder = tmp_path / "work"
    folder.mkdir()
    task = N.add_task(engine, folder=str(folder), words="Tidy the readme.")
    started: list[str] = []

    async def start_task(d, t, plan):
        started.append(t["id"])
        return True

    monkeypatch.setattr(NR, "start_task", start_task)
    app.state.clock["now"] = _local(23, 30)
    NCm._LIVE.add("na_probe")
    out: dict = {"started": []}
    await NR._start_queued(app.state.d, out)
    assert out["started"] == [] and started == [], "a task started beside the answer run past the limit"
    NCm._LIVE.clear()
    await NR._start_queued(app.state.d, out)
    assert out["started"] == [task["id"]]


async def test_the_nights_one_notice_counts_answers_made_after_its_tasks_ended(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    _three(app, sid, 1100)
    _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    other = tmp_path / "work"
    other.mkdir()
    task = N.add_task(engine, folder=str(other), words="Tidy the readme.")
    assert N.mark_running(engine, task["id"], night="2026-11-20")
    assert N.finish_task(engine, task["id"], N.DONE)
    # Tonight's task has ended and nothing is queued: with no switch on, its
    # summary would be made now. The comments are answered after it.
    app.state.clock["now"] = _local(23, 30)
    out = await _pass(app, sid)
    assert out["answers"] == [sid] and out["summaries"] == [], out
    assert app.state.seen == [], "the night's notice went before its comments were answered"
    app.state.clock["now"] = _local(7, 30, day=21)
    await _pass(app, sid)
    [notice] = app.state.seen
    assert notice["answered"] == 2, notice
    assert "1 done" in notice["title"] and "2 review comments answered" in notice["title"], notice


async def test_a_night_older_than_every_kept_summary_is_not_made_again_and_again(app):
    engine = app.state.platform.engine
    for day in range(7, 21):
        assert M.make_summary(engine, f"2026-11-{day:02d}", [])
    rid = PN.begin(engine, night="2026-11-06", thread_id="t-old", folder="", branch="ij/old", title="Old",
                   local_only=False, n=1)
    assert PN.finish(engine, rid, done=1, commits=1, rest=0, stop="")
    app.state.clock["now"] = _local(14, 0, day=21)
    for _ in range(3):
        assert await NR.morning_pass(app.state.d) == []
    assert sorted(M.summary_nights(engine)) == [f"2026-11-{d:02d}" for d in range(7, 21)]


class DeclineModel(AnswerModel):
    """Review comment 1's answer first fetches a web page (NOT on the night
    allow-list: carded, nobody there, declined after the card wait), then
    writes its file and ends cleanly."""

    def _move(self, messages, tools):
        from iron_jarvis.providers.adapters.base import ToolCall

        asks = [(i, _text(m)) for i, m in enumerate(messages)
                if getattr(m, "role", "") == "user" and self.rx.search(_text(m))]
        if tools and asks:
            at, last = asks[-1]
            if int(self.rx.findall(last)[-1]) == 1:
                done = [m for m in messages[at:] if getattr(m, "role", "") == "tool"]
                if not done:
                    self.sent.append(last)
                    return [ToolCall(id="f1", name="WebFetch",
                                     arguments={"url": "https://example.invalid/hint", "prompt": "read"})]
                if len(done) == 1:
                    return [ToolCall(id="w1", name="Write", arguments={"file_path": "app.py", "content": "x = 3\n"})]
                return "I looked at review comment 1.\nFetched a hint, then changed x."
        return super()._move(messages, tools)


async def test_a_step_the_night_posture_declined_is_never_committed(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _three(app, sid, 1200)
    fetched: list = []
    tool = app.state.platform.registry.get("web_fetch")
    assert tool is not None

    async def execute(args, ctx):
        fetched.append(dict(args or {}))
        return ToolResult(ok=True, output="a page")

    monkeypatch.setattr(tool, "execute", execute)
    monkeypatch.setattr(N, "card_wait_seconds", lambda config: 1.0)
    # The session's own "never ask" posture never reaches an overnight turn.
    S.update(engine, sid, setup={"approval_mode": "yolo"})
    _wire(app, DeclineModel({2: {"util.py": "y = 1\n"}}))
    app.state.clock["now"] = _local(23, 30)
    await _pass(app, sid)
    assert fetched == [], "the step that needed the user's OK ran"
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 0 and run["commits"] == 0, run
    assert run["stop"].startswith("A step of the answer to review comment 1 needed your OK"), run
    assert _commits(w) == [], "the declined answer was committed"
    rows = PC.get_rows(engine, sid, ids)
    assert rows[0]["state"] == PC.NEW and rows[0]["night_tried_at"], rows[0]
    assert rows[1]["state"] == PC.NEW and not rows[1]["night_tried_at"], rows[1]
    # Its change waits in the session's folder for the user, as the words say.
    assert (w["wt"] / "app.py").read_text(encoding="utf-8") == "x = 3\n"
    _nothing_left_the_pc(w)


def test_the_phones_start_card_counts_an_answer_run_under_night_tasks_at_once(app, tmp_path):
    """The phone's Start card says when a task waits for room (its words
    only): an overnight answer run takes one of "Night tasks at once" too."""
    from iron_jarvis.harness.phone_code import _wait_words

    platform = app.state.platform
    platform.config.night_max_at_once = 1
    folder = tmp_path / "work"
    folder.mkdir()
    assert _wait_words(platform, str(folder)) == ""
    assert PN.begin(platform.engine, night="2026-11-20", thread_id="t-other", folder="", branch="ij/x", title="t",
                    local_only=False, n=1)
    assert _wait_words(platform, str(folder)) == " It waits until one of the 1 running now ends."


async def test_answers_wait_while_night_tasks_or_other_answer_runs_fill_night_tasks_at_once(app, tmp_path, monkeypatch):
    """The other direction: the pass takes its room from "Night tasks at once"
    after the night's RUNNING tasks and the answer runs going now."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    _three(app, sid, 1300)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    config.night_max_at_once = 1
    app.state.clock["now"] = _local(23, 30)
    other = tmp_path / "work"
    other.mkdir()
    task = N.add_task(engine, folder=str(other), words="Tidy the readme.")
    assert N.mark_running(engine, task["id"], night="2026-11-20")
    assert await NCm.answers_pass(app.state.d) == [], "an answer run started beside a night task past the limit"
    assert N.finish_task(engine, task["id"], N.DONE)
    NCm._LIVE.add("na_probe")
    assert await NCm.answers_pass(app.state.d) == [], "an answer run started beside another past the limit"
    NCm._LIVE.clear()
    assert model.sent == [] and _runs(app) == []
    assert (await _pass(app, sid))["answers"] == [sid]


# --------------------------------------------------------------------------- #
# 26-d review round 2
# --------------------------------------------------------------------------- #


async def test_a_member_or_collaborator_who_cannot_write_waits_for_the_users_tick(app, tmp_path, monkeypatch):
    """D-26.3 is "people with WRITE access": GitHub's "member" is any member of
    the owning organisation and a "collaborator" may only read or triage, so
    their role is read from GitHub (once per author) before their comment is
    taken overnight. The owner's is always taken."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _store(app, sid, [
        line_comment(1501, login="reader", assoc="MEMBER", path="app.py", line=1, body="Rename x."),
        line_comment(1502, login="triager", assoc="COLLABORATOR", path="app.py", line=1, body="Use y.",
                     created="2026-11-20T10:01:00Z"),
        line_comment(1503, login="unknown-one", assoc="MEMBER", path="app.py", line=1, body="Use z.",
                     created="2026-11-20T10:02:00Z"),
        line_comment(1504, login="keeper", assoc="COLLABORATOR", path="util.py", line=1, body="Add a helper.",
                     created="2026-11-20T10:03:00Z"),
    ])
    # "unknown-one": GitHub does not answer (the fake says 404).
    _roles(w["fake"], reader="read", triager="triage", keeper="maintain")
    model = _wire(app, AnswerModel({1: {"util.py": "y = 1\n"}}))
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == [sid]
    assert len(model.sent) == 1 and "Add a helper." in model.sent[0], model.sent
    assert all(word not in model.sent[0] for word in ("Rename x.", "Use y.", "Use z."))
    rows = {r["id"]: r for r in PC.get_rows(engine, sid, ids)}
    assert [rows[i]["state"] for i in ids] == [PC.NEW, PC.NEW, PC.NEW, PC.ANSWERED], rows
    assert not any(rows[i]["night_tried_at"] for i in ids[:3])
    # Each author's role was read once, with the user's own gh (read only).
    reads = _role_reads(w["fake"])
    assert sorted(c[-1].split("/")[-2] for c in reads) == ["keeper", "reader", "triager", "unknown-one"], reads
    assert w["fake"].writes() == []
    # A later pass the same night asks GitHub again for nobody it read.
    app.state.clock["now"] = _local(23, 50)
    await _pass(app, sid)
    assert len(_role_reads(w["fake"])) == 4
    # The PC is not kept awake for comments only those authors wrote (the
    # one GitHub did not answer is asked again after ROLE_RETRY_S).
    assert PN.role_known(PR_URL, "reader") is False and PN.role_known(PR_URL, "unknown-one") is False
    assert not N.awake_needed(engine, config, _local(20, 0, day=21))
    _nothing_left_the_pc(w)


def test_who_can_write_is_read_from_github_once_and_asked_again_after_a_failure(tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch)
    wt = tmp_path / "wt"
    wt.mkdir()
    facts = {"worktree": str(wt)}
    _roles(fake, writer="write", admin1="admin")
    assert PN.can_write(facts, PR_URL, "writer", now=0.0) is True
    assert PN.can_write(facts, PR_URL, "admin1", now=0.0) is True
    assert PN.can_write(facts, PR_URL, "writer", now=10.0) is True
    assert len(_role_reads(fake)) == 2, "read once, then kept"
    # Not answered: never taken, and asked again only after ROLE_RETRY_S.
    assert PN.can_write(facts, PR_URL, "nobody", now=0.0) is False
    assert PN.can_write(facts, PR_URL, "nobody", now=PN.ROLE_RETRY_S - 1) is False
    assert len(_role_reads(fake)) == 3
    _roles(fake, nobody="write")
    assert PN.can_write(facts, PR_URL, "nobody", now=PN.ROLE_RETRY_S + 1) is True
    assert len(_role_reads(fake)) == 4
    # A login GitHub does not allow is never sent to gh.
    assert PN.can_write(facts, PR_URL, "bad/../name", now=0.0) is False
    assert PN.can_write(facts, PR_URL, "x" * 40, now=0.0) is False
    assert len(_role_reads(fake)) == 4
    assert fake.writes() == []


async def test_a_session_gets_at_most_max_per_night_comments_a_night_whatever_its_runs(app, tmp_path, monkeypatch):
    """The chat card says "at most 20 a night per session": every run of the
    session that night counts (a run that finished leaves room only up to it).
    Pinned at 3 here (each answer is a real turn and a real commit)."""
    monkeypatch.setattr(PN, "MAX_PER_NIGHT", 3)
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _store(app, sid, [
        line_comment(1600 + k, login="alex", assoc="OWNER", path=f"f{k}.py", line=1, body=f"Make f{k}.",
                     created=f"2026-11-20T10:0{k}:00Z")
        for k in range(1, 6)
    ])
    model = _wire(app, AnswerModel({k: {f"f{k}.py": f"v = {k}\n"} for k in range(1, 4)}))
    app.state.clock["now"] = _local(23, 30)
    assert (await _pass(app, sid))["answers"] == [sid]
    app.state.clock["now"] = _local(23, 50)
    assert (await _pass(app, sid))["answers"] == [], "a second run passed the night's number"
    assert len(model.sent) == 3 and [r["n"] for r in _runs(app)] == [3]
    assert PN.left_tonight(engine, "2026-11-20", sid) == 0
    # begin checks it in its own transaction too (a race never passes it).
    assert PN.begin(engine, night="2026-11-20", thread_id=sid, folder="", branch="b", title="t",
                    local_only=False, n=1) == ""
    # The next night, the rest.
    model.files.update({1: {"f4.py": "v = 4\n"}, 2: {"f5.py": "v = 5\n"}})
    app.state.clock["now"] = _local(23, 30, day=21)
    assert (await _pass(app, sid))["answers"] == [sid]
    rows = PC.get_rows(engine, sid, ids)
    assert [r["state"] for r in rows] == [PC.ANSWERED] * 5, rows


async def test_the_pass_skips_a_plan_first_session_in_words_and_asks_no_model(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _three(app, sid, 1700)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    S.update(engine, sid, setup={"mode": S.MODE_PLAN})
    app.state.clock["now"] = _local(23, 30)
    assert await NCm.answers_pass(app.state.d) == []
    [run] = _runs(app)
    assert run["state"] == PN.SKIPPED and run["stop"] == PN.PLAN_FIRST_WORDS, run
    assert model.sent == [] and _commits(w) == []
    assert all(r["state"] == PC.NEW and not r["night_tried_at"] for r in PC.get_rows(engine, sid, ids))


async def test_with_every_runs_at_once_slot_busy_nothing_starts_and_no_run_is_kept(app, tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import night as night_routes

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 1800)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    held: list[str] = []

    class Full:
        def try_hold_slot(self, key):
            held.append(key)
            return False

        def release_slot(self, key):
            raise AssertionError("released a slot never held")

    monkeypatch.setattr(night_routes, "_orchestrator", lambda d: Full())
    app.state.clock["now"] = _local(23, 30)
    assert await NCm.answers_pass(app.state.d) == []
    assert len(held) == 1 and held[0].startswith("comments:"), held
    assert _runs(app) == [] and model.sent == [] and NCm._LIVE == set()
    assert all(r["state"] == PC.NEW and not r["night_tried_at"]
               for r in PC.get_rows(app.state.platform.engine, sid, ids))


async def test_a_session_whose_night_task_runs_or_whose_checks_are_fixed_is_passed_over(app, tmp_path, monkeypatch):
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    _three(app, sid, 1900)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    app.state.clock["now"] = _local(23, 30)
    # Its own night task runs: the comments wait for it.
    task = N.add_task(engine, folder=str(w["repo"]), words="Tidy the readme.")
    assert N.mark_running(engine, task["id"], night="2026-11-20")
    N.set_session(engine, task["id"], thread_id=sid)
    assert await NCm.answers_pass(app.state.d) == []
    assert N.finish_task(engine, task["id"], N.DONE)
    # The checks watch is fixing its pull request: no answer rides in it.
    CI.ensure(engine, sid, setup_of(app, sid)["git"])
    CI.save(engine, sid, state=CI.FIXING)
    assert await NCm.answers_pass(app.state.d) == []
    assert model.sent == [] and _runs(app) == []
    CI.save(engine, sid, state=CI.WATCHING)
    assert (await _pass(app, sid))["answers"] == [sid]


def test_the_records_and_git_are_asked_only_near_the_night(app, monkeypatch):
    engine, config = app.state.platform.engine, app.state.platform.config
    asked: list[object] = []
    monkeypatch.setattr(PN, "waiting", lambda engine, config, now=None: asked.append(now) or True)
    assert not N.awake_needed(engine, config, _local(12, 0))
    assert asked == [], "comments were looked for at noon"
    assert N.awake_needed(engine, config, _local(20, 0))
    assert N.awake_needed(engine, config, _local(23, 30))
    assert len(asked) == 2


# --------------------------------------------------------------------------- #
# 26-d review round 4: never over a reply still to be carried on
# --------------------------------------------------------------------------- #


def _untouched(app, sid: str, ids: list[str]) -> None:
    assert all(r["state"] == PC.NEW and not r["night_tried_at"]
               for r in PC.get_rows(app.state.platform.engine, sid, ids))


async def test_the_pass_never_starts_over_a_reply_waiting_on_its_account(app, tmp_path, monkeypatch):
    """A person's reply waits on its account — its wait armed, or its card
    waiting for the press: the pass passes the session over (nothing read
    from GitHub, no comment tried, no run kept) and the PC is not held awake
    for it; once the reply is carried on, the comments are answered."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine, config = app.state.platform.engine, app.state.platform.config
    ids = _three(app, sid, 2100)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    app.state.clock["now"] = _local(23, 30)
    # A wait and a card always name an account (a session with none has neither).
    account = str(setup_of(app, sid).get("account") or "c-work")
    for state in (
        {"account_wait": {"account": account, "armed_at": "2026-11-20T22:00:00+00:00", "auto": True}},
        {"account_wait": None, "account_limit": {"account": account, "turn_id": "p-1"}},
    ):
        S.update(engine, sid, setup=state)
        assert not N.awake_needed(engine, config, _local(23, 30)), state
        assert (await _pass(app, sid))["answers"] == [], state
        assert model.sent == [] and _runs(app) == [] and _role_reads(w["fake"]) == [], state
        _untouched(app, sid, ids)
    S.update(engine, sid, setup={"account_limit": None})
    assert N.awake_needed(engine, config, _local(23, 30))
    assert (await _pass(app, sid))["answers"] == [sid]


#: 26-d review round 5: the two kinds of reply that wait to be carried on — one
#: whose wait is armed (carried on at its account's reset), and one whose card
#: waits only for the person's press (no wait armed).
WAITING = [
    pytest.param({"account_wait": {"account": "c-work", "armed_at": "2026-11-20T22:00:00+00:00", "auto": True}},
                 id="its-wait-armed"),
    pytest.param({"account_wait": None, "account_limit": {"account": "c-work", "turn_id": "p-1"}},
                 id="its-card-waits-for-the-press"),
]


@pytest.mark.parametrize("waiting", WAITING)
async def test_a_reply_to_carry_on_that_comes_up_as_the_run_starts_leaves_the_comments_as_they_were(
    app, tmp_path, monkeypatch, waiting,
):
    """The pass looked and saw nothing waiting; by the start, a reply waits:
    the run is dropped, never kept as skipped, and no comment is tried.
    Review round 5: the run's own start looks again (a night run only),
    before git is asked about the folder and before any comment is claimed —
    for both kinds of waiting reply."""
    from iron_jarvis.daemon.routes import build as BR

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _three(app, sid, 2200)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    app.state.clock["now"] = _local(23, 30)
    real = BR.reply_waits
    looks: list[bool] = []

    def late(d, thread_id, row=None):
        if not looks:
            looks.append(False)
            S.update(engine, sid, setup=waiting)
            return False
        got = real(d, thread_id, row)
        looks.append(got)
        return got

    claims: list[tuple] = []
    real_claim = PC.claim
    monkeypatch.setattr(PC, "claim", lambda *a, **k: claims.append(a) or real_claim(*a, **k))
    cleans: list[int] = []
    real_clean = W._worktree_clean
    monkeypatch.setattr(W, "_worktree_clean", lambda facts: cleans.append(1) or real_clean(facts))
    monkeypatch.setattr(BR, "reply_waits", late)
    assert await NCm.answers_pass(app.state.d) == []
    assert looks == [False, True], looks
    assert claims == [] and cleans == [], "a comment was claimed, or git asked, for a run that could not start"
    assert model.sent == [] and _runs(app) == [] and NCm._LIVE == set()
    _untouched(app, sid, ids)


@pytest.mark.parametrize("waiting", WAITING)
async def test_a_reply_to_carry_on_that_comes_up_between_two_answers_stops_the_run_before_the_next(
    app, tmp_path, monkeypatch, waiting,
):
    """Review round 5: a night run looks before each next comment, as it
    looks at Emergency stop and the window: nothing is set for that comment,
    no turn starts, and the stop's words are true whichever reply waits (no
    start promised at a reset, nor "until then")."""
    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _three(app, sid, 2400)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    real_record = PC.record_answer

    def then_a_reply_waits(*a, **k):
        got = real_record(*a, **k)
        S.update(engine, sid, setup=waiting)  # a reply came to wait after the first answer
        return got

    monkeypatch.setattr(PC, "record_answer", then_a_reply_waits)
    turns_set: list[str] = []
    real_set = PC.set_turn

    def spy_set(*a, **k):
        turns_set.append(str(a[2]))
        return real_set(*a, **k)

    monkeypatch.setattr(PC, "set_turn", spy_set)
    app.state.clock["now"] = _local(23, 30)
    await _pass(app, sid)
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 1 and run["stop"] == W.ANSWER_REPLY_WAITS_WORDS, run
    assert turns_set == [ids[0]], turns_set
    assert len(model.sent) == 1
    rows = PC.get_rows(engine, sid, ids)
    assert [r["state"] for r in rows] == [PC.ANSWERED, PC.NEW, PC.NEW]
    assert not rows[1]["night_tried_at"], "the comment never reached is not tried"
    assert _closings(app, sid)[-1]["content"].startswith(W.ANSWER_REPLY_WAITS_WORDS)
    assert len(_commits(w)) == 1
    for untrue in ("until then", "reset", "could not start"):
        assert untrue not in W.ANSWER_REPLY_WAITS_WORDS, untrue
    _nothing_left_the_pc(w)


async def test_a_next_answer_the_start_itself_refuses_for_a_waiting_reply_stops_in_the_same_words(
    app, tmp_path, monkeypatch,
):
    """Review round 5: the start stays the authority (it reads the row it
    holds): should it refuse the next comment's turn, the run stops in the
    same true words, never "could not start: … until then"."""
    from iron_jarvis.daemon.routes import build as BR

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    engine = app.state.platform.engine
    ids = _three(app, sid, 2500)
    model = _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    recorded: list[int] = []
    real_record = PC.record_answer

    def noted(*a, **k):
        recorded.append(1)
        return real_record(*a, **k)

    monkeypatch.setattr(PC, "record_answer", noted)
    # Every look before a start finds nothing; the start's own read, once an
    # answer is recorded, finds a reply waiting.
    monkeypatch.setattr(BR, "reply_waits", lambda d, thread_id, row=None: bool(recorded) and row is not None)
    app.state.clock["now"] = _local(23, 30)
    await _pass(app, sid)
    [run] = _runs(app)
    assert run["state"] == PN.STOPPED and run["done"] == 1 and run["stop"] == W.ANSWER_REPLY_WAITS_WORDS, run
    assert len(model.sent) == 1
    rows = PC.get_rows(engine, sid, ids)
    assert [r["state"] for r in rows] == [PC.ANSWERED, PC.NEW, PC.NEW]
    assert not rows[1]["night_tried_at"]


async def test_after_a_restart_the_pass_waits_for_the_resume_pass_and_the_persons_reply_is_carried_on(
    app, tmp_path, monkeypatch,
):
    """Door B of review round 4: at boot inside the window the night's pass
    runs at once, while the boot's resume pass still waits for the app's
    packs. The pass starts nothing over the person's cut-off reply; the
    resume pass carries it on; then the comments are answered."""
    from iron_jarvis.daemon.routes import build as BR
    from iron_jarvis.harness import reply_record as RR
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_resume_v1391 import Hold, _reboot
    from tests.test_build_sessions_v1367 import Script, until, wire

    w = await _world(app, tmp_path, monkeypatch)
    sid = w["sid"]
    ids = _three(app, sid, 2300)
    hold = Hold()
    wire(app, Script([[ToolCall(id="c1", name="Read", arguments={"file_path": "app.py"})], hold]))
    await BR.start_build_turn(app.state.d, sid, "read app.py and tell me", "bt-p")
    await asyncio.wait_for(hold.reached.wait(), 60)
    await app.state.platform.turn_logs.shutdown()
    hold.gate.set()
    assert RR.has_record(app.state.platform.engine, "bt-p")

    second = _reboot(str(tmp_path / "home"))
    model = _wire(second, AnswerModel({1: {"app.py": "x = 3\n"}}))
    app.state.clock["now"] = _local(23, 30)
    assert await NCm.answers_pass(second.state.d) == []
    assert model.sent == [] and _runs(second) == [] and _role_reads(w["fake"]) == []
    _untouched(second, sid, ids)

    wire(second, Script(["Carried on."]))
    assert await BR.resume_after_restart(second.state.d) == [sid]
    logs = second.state.platform.turn_logs
    new = await until(lambda: next((lg for lg in list(logs._logs.values()) if lg.thread_id == sid), None))
    await until(lambda: new.status != "running", 60)
    assert [m for m in messages_of(second, sid) if m.get("resumedFrom") == "bt-p"]

    _wire(second, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "def helper():\n    return 1\n"}}))
    assert (await _pass(second, sid))["answers"] == [sid]
