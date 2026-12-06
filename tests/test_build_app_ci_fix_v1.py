"""22-c (R4.10): a failed check on a Build › Code session's pull request is
FIXED BY THE SAME TOOL (``hosted/ci_fix_app``; the watch, the review and
every refusal before a push are Chat › Code's own, ``daemon/routes/ci_watch``).

Driven with REAL ``git`` (a scratch repository, the session's ``ij/`` branch
in its copy of the folder, a local BARE remote the pushes really land in: its
fetch address says github.com, so nothing leaves this PC), the REAL app
factory and the real Code-view service; the coding tool is a stand-in (it
records what it is sent; the test writes its file and ends its reply), ``gh``
is a FAKE on PATH (never the real GitHub) and the reviewer is the
``ci_watch.REVIEWER`` seam.

Pinned, each guard mutation-checked:

* a failing check on a branch session (the yes given) starts ONE hidden
  message to the session's own tool (``carry.why == "ci"``), with the log
  fenced and masked; the reviewer's approval pushes ONCE, never forced; the
  page is told to read again while it is watched;
* the yes never given: the failed checks are said with **Fix it** and the
  ask-once card, nothing is sent; the yes then fixes the SAME failure;
* a session in the folder directly is NEVER sent anything and never pushed
  (and the push step refuses it by itself);
* Emergency stop: nothing is read or started, a running fix message is
  stopped, a review in flight is cancelled, nothing is pushed;
* a message the user sends after the fix: nothing is reviewed or pushed;
* the user's own work not committed yet: no fix is started over it (nothing
  sent, read again, reviewed or pushed), said once, fixed once it is clean;
* one watch per pull request; a deleted session's watch goes with it.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from iron_jarvis.core.events import EventType
from iron_jarvis.daemon.routes import ci_watch as W
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import ci_fix as CI
from iron_jarvis.hosted import ci_fix_app as APP
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import session_git as SG
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import make

from ._build_app_helpers_v1409 import client, stop_all
from .test_build_app_git_v1 import WAIT_S, github_remote, patient_start, reply, wrote
from .test_build_app_history_v1418 import fake_tool, until
from .test_build_git_v1375 import git, make_repo, no_real_gh
from .test_ci_fix_v1406 import FAILED, LOG, PASSED, FakeGh, FakeReviewer

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

PR_URL = "https://github.com/acme/proj/pull/7"
TOKEN_SHAPE = "ghp_" + "A" * 36  # built at run time, the way v1406's LOG holds it


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    no_real_gh(monkeypatch)
    W._REVIEWS.clear()
    W._LOCKS.clear()
    W._SEATS.clear()
    APP.ACTIVE.clear()
    monkeypatch.setattr("iron_jarvis.agents.model_team.provider_ready", lambda platform, p: True)
    # The push really lands in a local bare repository; where git would push
    # is REPORTED as the pull request's own GitHub repository (v1406's seam).
    monkeypatch.setattr(CI, "resolved_push_url", lambda wt, remote: "https://github.com/acme/proj.git",
                        raising=False)
    yield
    for t in list(W._REVIEWS.values()):
        t.cancel()
    W._REVIEWS.clear()
    W._LOCKS.clear()
    W._SEATS.clear()
    APP.ACTIVE.clear()
    B.forget_gh_state()


@pytest.fixture()
def app(tmp_path):
    from iron_jarvis.daemon.app import create_app

    return create_app(str(tmp_path / "home"))


@pytest.fixture()
def fake(tmp_path, monkeypatch) -> FakeGh:
    import os

    gh = FakeGh(tmp_path / "fakegh")
    monkeypatch.setenv("IJ_FAKE_GH_STATE", str(gh.state))
    monkeypatch.setenv("PATH", str(gh.folder) + os.pathsep + os.environ["PATH"])
    B.forget_gh_state()
    return gh


class World:
    def __init__(self, app, svc, drivers, sid: str, wt: Path, branch: str, bare: Path, sha0: str,
                 fake: FakeGh) -> None:
        self.app, self.svc, self.drivers, self.sid, self.wt = app, svc, drivers, sid, wt
        self.branch, self.bare, self.sha0, self.fake = branch, bare, sha0, fake
        self.d = app.state.d
        self.engine = app.state.platform.engine
        self.config = app.state.platform.config
        self.events: list[tuple[str, dict]] = []
        self.pushes: list[list[str]] = []

    def remote_sha(self) -> str:
        return git("--git-dir", str(self.bare), "rev-parse", f"refs/heads/{self.branch}", cwd=self.bare)

    def rec(self) -> dict:
        return CI.get(self.engine, self.sid) or {}

    def log(self) -> list[dict]:
        events, _t, _d = self.svc._live(store.get(self.engine, self.sid)).log.read(5000)
        return [e for e in events if isinstance(e, dict)]

    def ci_lines(self) -> list[dict]:
        return [e for e in self.log() if e.get("type") == "notice" and isinstance(e.get("ci"), dict)]

    def kinds(self) -> list[str]:
        return [e["ci"]["kind"] for e in self.ci_lines()]

    def carries(self) -> list[dict]:
        return [e for e in self.log() if e.get("type") == "user" and isinstance(e.get("carry"), dict)]

    def sent(self) -> list[str]:
        drv = self.drivers.get(self.sid)
        return [t for t, _f in (drv.sent if drv is not None else [])]

    async def step(self) -> dict:
        return await W.ci_pass(self.d)

    async def settle_review(self) -> None:
        task = W._REVIEWS.get(self.sid)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), WAIT_S)

    def due_now(self) -> None:
        CI.save(self.engine, self.sid, next_check_at=None)

    async def fix_and_reply(self, body: str = "x = 3\n") -> None:
        """The stand-in tool writes its fix with its own file tool, then ends
        its reply."""
        await until(lambda: self.svc.live.get(self.sid) is not None and self.svc.live[self.sid].turn is not None,
                    timeout=WAIT_S)
        wrote(self.svc, self.sid, self.wt, "app.py", body)
        await reply(self.svc, self.sid, "Fixed it.")


async def _world(app, tmp_path: Path, fake: FakeGh, monkeypatch, *, branch: bool = True,
                 consent: "bool | None" = True) -> World:
    repo = make_repo(tmp_path / "proj")
    bare = github_remote(tmp_path, repo)
    svc = S.service_for(app.state.platform)
    drivers = fake_tool(svc, monkeypatch)
    await patient_start(monkeypatch)
    engine = app.state.platform.engine
    async with client(app) as c:
        if branch:
            r = await c.post("/build/app/sessions", json={"harness": "codex", "folder": str(repo), "branch": True})
            assert r.status_code == 201, r.text
            made = r.json()
            sid, wt, name = made["id"], Path(made["folder"]), made["git"]["branch"]
        else:
            git("switch", "-q", "-c", "feature", cwd=repo)
            r = await c.post("/build/app/sessions", json={"harness": "claude-code", "folder": str(repo)})
            assert r.status_code == 201, r.text
            sid, wt, name = r.json()["id"], repo, "feature"
    (wt / "app.py").write_bytes(b"x = 2\n")
    git("add", "-A", cwd=wt)
    git("commit", "-q", "-m", "Make x two", cwd=wt)
    git("push", "-q", "origin", f"{name}:{name}", cwd=wt)
    if branch:
        store.merge_git(engine, sid, {"pr_url": PR_URL, "pr_number": "7", "pushed_at": "2026-10-29T10:00:00",
                                      "remote": "origin"})
    else:
        store.merge_git(engine, sid, {SG.DIRECT: "1", "branch": name, "pr_url": PR_URL, "pr_number": "7"})
    sha0 = git("rev-parse", f"refs/heads/{name}", cwd=wt)
    fake.set(**{"bare": str(bare), "branch": name, "checks_by_sha": {sha0: [FAILED]}, "checks": [PASSED],
                "logs": {"111": LOG}})
    config = app.state.platform.config
    config.ci_autofix = True
    config.ci_autofix_build_code = consent
    w = World(app, svc, drivers, sid, wt, name, bare, sha0, fake)
    bus = app.state.platform.event_bus
    real = bus.publish

    async def spy(etype, payload=None, *a, **k):
        if str(etype).startswith("build.ci_"):
            w.events.append((str(etype), dict(payload or {})))
        return await real(etype, payload, *a, **k)

    bus.publish = spy  # type: ignore[assignment]
    real_run_git = B.run_git

    def spy_run_git(args, *a, **k):
        if "push" in args:
            w.pushes.append(list(args))
        return real_run_git(args, *a, **k)

    monkeypatch.setattr(B, "run_git", spy_run_git)
    return w


async def _view(app, sid: str) -> dict:
    async with client(app) as c:
        r = await c.get(f"/build/app/sessions/{sid}")
        assert r.status_code == 200, r.text
        return r.json()["session"]


# --------------------------------------------------------------------------- #
# the whole way: failed → one message to the tool → reviewed → pushed once
# --------------------------------------------------------------------------- #


async def test_a_failing_check_starts_one_message_and_the_approval_pushes_once(app, tmp_path, fake, monkeypatch):
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    out = await w.step()
    assert w.rec()["state"] == CI.FIXING, w.rec()
    assert out["fixing"] == [w.sid]
    # ONE hidden message to the session's own tool: Iron Jarvis's line, never
    # the user's bubble; the log fenced, and masked for the tool.
    await until(lambda: w.sent(), timeout=WAIT_S)
    assert len(w.sent()) == 1
    text = w.sent()[0]
    assert text.startswith(APP.HEAD)
    assert "Fix the failing checks on this session's pull request: CI / test." in text
    assert "[UNTRUSTED CONTENT" in text and "assert 2 == 3" in text
    assert TOKEN_SHAPE not in text
    carries = w.carries()
    assert len(carries) == 1 and carries[0]["carry"]["why"] == "ci" and not carries[0]["carry"].get("pressed")
    assert (await _view(app, w.sid))["ci_watching"] is True, "the page reads the session again while it is watched"
    # A pass while the fix message runs sends nothing more and reads nothing.
    before = len(fake.calls("pr", "view"))
    await w.step()
    assert len(w.sent()) == 1 and len(fake.calls("pr", "view")) == before
    await w.fix_and_reply()
    await w.step()
    assert w.rec()["state"] == CI.REVIEWING, w.rec()
    await w.settle_review()
    # The reviewer read the change from the failing head.
    job = reviewer.jobs[0]
    assert job.provider == "claude-cli", "the reviewer is the OTHER vendor's tool first"
    assert "-x = 2" in job.task and "+x = 3" in job.task
    # Approved → committed and pushed ONCE to the pull request's own branch.
    assert w.remote_sha() != w.sha0
    assert git("--git-dir", str(w.bare), "show", f"refs/heads/{w.branch}:app.py", cwd=w.bare) == "x = 3"
    assert len(w.pushes) == 1, w.pushes
    assert not any(a in ("-f", "--force", "--force-with-lease") or a.startswith(("+", "--force"))
                   for a in w.pushes[0])
    assert f"{w.branch}:{w.branch}" in w.pushes[0]
    rec = w.rec()
    assert rec["state"] == CI.WATCHING and rec["pushed_sha"] == w.remote_sha()
    facts = SG.facts_of(store.get(w.engine, w.sid))
    assert facts["pushed_at"] == rec["seen_pushed_at"], "the row's own facts say Iron Jarvis pushed"
    # The pushed fix's checks pass: the news. Nothing more was sent or pushed.
    w.due_now()
    await w.step()
    assert w.rec()["state"] == CI.PASSING
    assert w.kinds() == [CI.KIND_FAILED, CI.KIND_REVIEW, CI.KIND_PUSHED, CI.KIND_PASSING]
    assert len(w.sent()) == 1 and len(w.pushes) == 1 and len(w.carries()) == 1
    assert all(p["surface"] == "build_app" and p["thread_id"] == w.sid for _t, p in w.events)
    assert [p["kind"] for t, p in w.events if t == EventType.BUILD_CI_DONE] == [CI.KIND_PASSING]
    assert (await _view(app, w.sid))["ci_watching"] is False
    assert not fake.calls("pr", "merge")
    await stop_all(app)


# --------------------------------------------------------------------------- #
# asks once; Fix it
# --------------------------------------------------------------------------- #


async def test_the_yes_never_given_says_the_failure_with_fix_it_and_asks_once(app, tmp_path, fake, monkeypatch):
    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    for _ in range(3):
        await w.step()
    assert w.rec()["state"] == CI.HELD
    assert w.sent() == [] and w.carries() == [] and not fake.calls("run", "view"), "nothing is sent or read"
    lines = w.ci_lines()
    assert len(lines) == 1, "the failure is said ONCE"
    mark = lines[0]["ci"]
    assert mark["kind"] == CI.KIND_FAILED and mark.get("ask") is True
    assert mark["offer"] == f"Fix the failing checks on this session's pull request {PR_URL}: CI / test."
    assert "Checks failed on this session's pull request (#7): CI / test." in lines[0]["text"]
    view = await _view(app, w.sid)
    assert view["ci_unset"] is True and view["ci_watching"] is False
    # The yes (the card's PUT, with its Undo): the SAME failure is fixed now.
    async with client(app) as c:
        r = await c.put("/settings/values", json={"values": {"ci_autofix_build_code": True}})
        assert r.status_code == 200, r.text
    assert w.config.ci_autofix_build_code is True
    await w.step()
    assert w.rec()["state"] == CI.FIXING, w.rec()
    await until(lambda: w.sent(), timeout=WAIT_S)
    assert len(w.sent()) == 1 and len(w.carries()) == 1
    assert (await _view(app, w.sid))["ci_unset"] is False
    await stop_all(app)


async def test_a_no_holds_every_failure_for_fix_it_and_never_asks_again(app, tmp_path, fake, monkeypatch):
    w = await _world(app, tmp_path, fake, monkeypatch, consent=False)
    for _ in range(3):
        await w.step()
    assert w.rec()["state"] == CI.HELD and w.sent() == [] and w.pushes == []
    mark = w.ci_lines()[-1]["ci"]
    assert "ask" not in mark and mark["offer"].startswith("Fix the failing checks")
    assert (await _view(app, w.sid))["ci_unset"] is False
    await stop_all(app)


# --------------------------------------------------------------------------- #
# a session in the folder directly is never pushed
# --------------------------------------------------------------------------- #


async def test_a_folder_session_is_never_sent_anything_nor_pushed(app, tmp_path, fake, monkeypatch):
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch, branch=False, consent=True)
    for _ in range(4):
        await w.step()
    assert w.rec()["state"] == CI.HELD
    assert w.sent() == [] and w.carries() == [] and w.pushes == [] and reviewer.jobs == []
    assert w.remote_sha() == w.sha0
    line = w.ci_lines()[-1]
    assert APP.FOLDER_WORDS in line["text"]
    assert "ask" not in line["ci"], "a folder session is not asked the yes: it is never fixed by itself"
    assert line["ci"]["offer"].startswith("Fix the failing checks")
    # The push step itself refuses it, whatever state the watch is put in.
    seat = W._SEATS[w.sid]
    assert seat.row_refusal(w.config) == W.GONE_WORDS
    await stop_all(app)


# --------------------------------------------------------------------------- #
# Emergency stop
# --------------------------------------------------------------------------- #


async def test_emergency_stop_reads_and_starts_nothing(app, tmp_path, fake, monkeypatch):
    w = await _world(app, tmp_path, fake, monkeypatch)
    w.config.autonomy_kill_switch = True
    try:
        for _ in range(3):
            await w.step()
        assert w.rec()["state"] == CI.WATCHING and not fake.calls("pr", "view")
        assert w.sent() == [] and w.carries() == []
    finally:
        w.config.autonomy_kill_switch = False
    await stop_all(app)


async def test_a_yes_given_under_emergency_stop_starts_nothing(app, tmp_path, fake, monkeypatch):
    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD
    w.config.autonomy_kill_switch = True
    w.config.ci_autofix_build_code = True
    try:
        for _ in range(2):
            await w.step()
        assert w.sent() == [] and w.carries() == []
        assert w.rec()["state"] in (CI.HELD, CI.FIX_DUE), w.rec()
    finally:
        w.config.autonomy_kill_switch = False
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    assert len(w.sent()) == 1, "once Emergency stop is off, the yes fixes the same failure"
    await stop_all(app)


async def test_emergency_stop_stops_the_fix_message_and_nothing_is_pushed(app, tmp_path, fake, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.step()
    assert w.rec()["state"] == CI.FIXING
    await until(lambda: w.sent(), timeout=WAIT_S)
    live = w.svc.live[w.sid]
    turn = live.turn
    assert turn is not None and turn.running
    w.config.autonomy_kill_switch = True
    try:
        stopped = await asyncio.to_thread(Orchestrator(app.state.platform).stop_unattended)
        assert any(w.sid in s or turn.id in s for s in stopped), stopped
        await until(lambda: not turn.running, timeout=WAIT_S)
        await w.step()
        assert w.rec()["state"] == CI.STOPPED
        assert reviewer.jobs == [] and w.pushes == [] and w.remote_sha() == w.sha0
    finally:
        w.config.autonomy_kill_switch = False
    await stop_all(app)


async def test_emergency_stop_cancels_a_review_in_flight_and_nothing_is_pushed(app, tmp_path, fake, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    reviewer = FakeReviewer(["good"])
    reviewer.hold = asyncio.Event()
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    await w.fix_and_reply()
    await w.step()
    assert await until(lambda: reviewer.jobs, WAIT_S)
    w.config.autonomy_kill_switch = True
    try:
        stopped = await asyncio.to_thread(Orchestrator(app.state.platform).stop_unattended)
        assert f"ci:{w.sid}" in stopped
        task = W._REVIEWS.get(w.sid)
        if task is not None:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, WAIT_S)
        assert w.pushes == [] and w.remote_sha() == w.sha0
        assert w.rec()["state"] == CI.STOPPED
        assert "Emergency stop" in w.ci_lines()[-1]["text"]
    finally:
        w.config.autonomy_kill_switch = False
    await stop_all(app)


# --------------------------------------------------------------------------- #
# the user's own message
# --------------------------------------------------------------------------- #


async def test_a_running_reply_blocks_the_fix_and_nothing_is_read(app, tmp_path, fake, monkeypatch):
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.svc.start_turn(w.sid, "add a rate limiter to the api", "t-user")
    await until(lambda: len(w.sent()) == 1, timeout=WAIT_S)
    for _ in range(3):
        await w.step()
    assert w.rec()["state"] == CI.WATCHING and not fake.calls("pr", "view"), "GitHub was read while a reply ran"
    assert w.carries() == []
    await reply(w.svc, w.sid)
    await w.step()
    assert w.rec()["state"] == CI.FIXING
    await until(lambda: len(w.sent()) == 2, timeout=WAIT_S)
    await stop_all(app)




async def test_a_message_the_user_sends_after_the_fix_stops_the_push(app, tmp_path, fake, monkeypatch):
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    await w.fix_and_reply()
    await w.svc.start_turn(w.sid, "actually, keep x at two", "t-user")
    await until(lambda: len(w.sent()) == 2, timeout=WAIT_S)
    await reply(w.svc, w.sid, "Sure.")
    await w.step()
    assert w.rec()["state"] == CI.ASKING, w.rec()
    assert reviewer.jobs == [] and w.pushes == [] and w.remote_sha() == w.sha0
    await stop_all(app)


async def test_a_long_reply_the_user_started_after_the_fix_still_stops_the_push(app, tmp_path, fake, monkeypatch):
    """22-c review: the user's message after the fix was looked for only among
    the log's newest 2000 events; a long reply of theirs pushed the fix turn
    out of that window and their own work was reviewed and pushed."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    await w.fix_and_reply()
    await w.svc.start_turn(w.sid, "now rename the module", "t-user")
    await until(lambda: len(w.sent()) == 2, timeout=WAIT_S)
    live = w.svc.live[w.sid]
    for i in range(2100):  # a long reply: every step is an event
        live.log.append(make("tool", item=f"r{i}", kind="read", name="Read", title="Read app.py", status="done",
                             turn="t-user"))
    await reply(w.svc, w.sid, "Renamed.")
    got = await asyncio.to_thread(APP.read_fix, w.svc, w.sid, w.rec()["turn_id"])
    assert got["ours"] and got["done"] is not None and got["wrote_after"] is True
    await w.step()
    assert w.rec()["state"] == CI.ASKING, w.rec()
    assert reviewer.jobs == [] and w.pushes == [] and w.remote_sha() == w.sha0
    await stop_all(app)


async def test_work_not_committed_yet_is_never_fixed_over_nor_pushed(app, tmp_path, fake, monkeypatch):
    """22-c review: the user's own work, not committed yet, sat in the
    session's copy when a check failed; the fix was started over it, the
    reviewer read it as part of the fix and the push step's ``git add -A``
    committed and pushed it. Now nothing is sent, read again, reviewed or
    pushed; the failure waits with Fix it, said once, and is fixed once the
    copy is clean."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    (w.wt / "mine.txt").write_text("the user's own work\n", encoding="utf-8")
    await w.step()
    assert w.rec()["state"] == CI.HELD, w.rec()
    assert w.sent() == [] and w.carries() == [] and int(w.rec().get("rounds") or 0) == 0
    reads = len(fake.calls("pr", "view"))
    assert reads == 1 and not fake.calls("run", "view"), "the fix's own reads ran for a fix that could not start"
    for _ in range(3):
        await w.step()
    await w.settle_review()
    assert w.rec()["state"] == CI.HELD
    assert len(fake.calls("pr", "view")) == reads, "GitHub was read again while the copy was not clean"
    assert w.sent() == [] and reviewer.jobs == [] and w.pushes == [] and w.remote_sha() == w.sha0
    lines = w.ci_lines()
    assert len(lines) == 1, "said ONCE"
    assert APP.NOT_CLEAN_WORDS in lines[0]["text"] and "Checks failed" in lines[0]["text"]
    assert lines[0]["ci"]["offer"].startswith("Fix the failing checks") and "ask" not in lines[0]["ci"]
    # 22-c review 3: the user COMMITS it and does not push: the copy is clean
    # but its branch carries the user's own commit past the failing head.
    # Nothing is sent or reviewed (the reviewer would read that commit as the
    # fix, which could never be pushed); why is said once.
    git("add", "-A", cwd=w.wt)
    git("commit", "-q", "-m", "My own work", cwd=w.wt)
    for _ in range(3):
        await w.step()
    await w.settle_review()
    assert w.rec()["state"] == CI.HELD, w.rec()
    assert len(fake.calls("pr", "view")) == reads, "GitHub was read again while the commit was not pushed"
    assert w.sent() == [] and w.carries() == [] and reviewer.jobs == [] and w.pushes == []
    lines = w.ci_lines()
    assert len(lines) == 2 and APP.NOT_PUSHED_WORDS in lines[1]["text"], [x["text"] for x in lines]
    # The user pushes it (the row's Push): a new head, a new streak, fixed.
    git("push", "-q", "origin", f"{w.branch}:{w.branch}", cwd=w.wt)
    sha1 = git("rev-parse", "HEAD", cwd=w.wt)
    fake.set(checks_by_sha={w.sha0: [FAILED], sha1: [FAILED]})
    store.merge_git(w.engine, w.sid, {"pushed_at": "2026-10-29T11:00:00"})
    await w.step()
    assert w.rec()["state"] == CI.FIXING and w.rec()["base_sha"] == sha1, w.rec()
    await until(lambda: w.sent(), timeout=WAIT_S)
    assert len(w.sent()) == 1
    await w.fix_and_reply()
    await w.step()
    await w.settle_review()
    assert len(reviewer.jobs) == 1 and "mine.txt" not in reviewer.jobs[0].task, "the user's pushed work was reviewed"
    assert w.remote_sha() != sha1 and len(w.pushes) == 1
    await stop_all(app)


async def _round_one_rejected(w: "World", reviewer: "FakeReviewer") -> dict:
    """Round 1: the fix message, the reply, a review that asks for changes:
    the fix waits on its side branch for round 2."""
    await w.step()
    await until(lambda: len(w.sent()) == 1, timeout=WAIT_S)
    await w.fix_and_reply()
    await w.step()
    await w.settle_review()
    rec = w.rec()
    assert rec["state"] == CI.FIX_DUE and rec["due_note"] and rec["rounds"] == 1, rec
    assert rec["side_branch"].startswith(w.branch + "-ci-fix-") and rec["own_commits"], rec
    assert len(reviewer.jobs) == 1 and w.pushes == [] and w.remote_sha() == w.sha0
    return rec


async def test_a_rejected_fix_waits_on_a_side_branch_and_round_two_is_one_more_hidden_message(
        app, tmp_path, fake, monkeypatch):
    """22-c review 4: Build › Code's later round, driven. The review asks for
    changes: the fix waits on a side branch (the pull request's branch does
    not move), round 2 is ONE more hidden message to the same tool with what
    the review found, and the approval of round 2 pushes ONCE."""
    reviewer = FakeReviewer(["bad", "good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    rec = await _round_one_rejected(w, reviewer)
    side = rec["side_branch"]
    assert git("show", f"refs/heads/{side}:app.py", cwd=w.wt) == "x = 3"
    assert w.kinds()[-1] == CI.KIND_SIDE and side in w.ci_lines()[-1]["text"]
    await w.step()
    assert w.rec()["state"] == CI.FIXING and w.rec()["rounds"] == 2, w.rec()
    await until(lambda: len(w.sent()) == 2, timeout=WAIT_S)
    second = w.sent()[1]
    assert second.startswith(APP.HEAD) and "still wrong" in second, second
    carries = w.carries()
    assert len(carries) == 2 and all(c["carry"]["why"] == "ci" and not c["carry"].get("pressed") for c in carries)
    assert carries[1]["carry"]["round"] == 2
    await until(lambda: w.svc.live[w.sid].turn is not None, timeout=WAIT_S)
    wrote(w.svc, w.sid, w.wt, "app.py", "x = 4\n", item="w2")
    await reply(w.svc, w.sid, "Fixed it again.")
    await w.step()
    await w.settle_review()
    assert w.rec()["state"] == CI.WATCHING, w.rec()
    assert len(reviewer.jobs) == 2 and "-x = 2" in reviewer.jobs[1].task and "+x = 4" in reviewer.jobs[1].task
    assert len(w.pushes) == 1 and len(w.sent()) == 2
    assert git("--git-dir", str(w.bare), "show", f"refs/heads/{w.branch}:app.py", cwd=w.bare) == "x = 4"
    assert w.kinds() == [CI.KIND_FAILED, CI.KIND_REVIEW, CI.KIND_SIDE, CI.KIND_FIXING, CI.KIND_REVIEW,
                         CI.KIND_PUSHED]
    await stop_all(app)


async def test_a_commit_of_the_users_after_a_rejected_round_ends_the_next_round_asking(
        app, tmp_path, fake, monkeypatch):
    """22-c review 4: the user commits on the side branch after round 1 was
    rejected. Round 2 is never sent over it: the watch ends ASKING (not the
    first round's HELD), its rounds put back, naming the side branch."""
    reviewer = FakeReviewer(["bad", "good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    rec = await _round_one_rejected(w, reviewer)
    (w.wt / "mine.txt").write_text("the user's own work\n", encoding="utf-8")
    git("add", "-A", cwd=w.wt)
    git("commit", "-q", "-m", "My own work", cwd=w.wt)
    for _ in range(2):
        await w.step()
    await w.settle_review()
    now = w.rec()
    assert now["state"] == CI.ASKING and now["rounds"] == 1, now
    assert len(w.sent()) == 1 and len(reviewer.jobs) == 1 and w.pushes == [] and w.remote_sha() == w.sha0
    last = w.ci_lines()[-1]
    assert last["ci"]["kind"] == CI.KIND_ASKING
    assert W.NOT_PUSHED_WORDS in last["text"] and rec["side_branch"] in last["text"], last["text"]
    await stop_all(app)


async def test_a_push_from_the_sessions_copy_is_watched_again(app, tmp_path, fake, monkeypatch):
    """22-c review 4: the line said "push them first", and the user had the
    session's own tool push (``git push`` in the copy): the row's
    ``pushed_at`` never moves for that. The copy's pushed head moved past the
    failing head, so the HELD watch starts a new streak: the new head's
    failed check is read and fixed."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    (w.wt / "mine.txt").write_text("the user's own work\n", encoding="utf-8")
    git("add", "-A", cwd=w.wt)
    git("commit", "-q", "-m", "My own work", cwd=w.wt)
    await w.step()
    assert w.rec()["state"] == CI.HELD and APP.NOT_PUSHED_WORDS in w.ci_lines()[-1]["text"], w.rec()
    reads = len(fake.calls("pr", "view"))
    await w.step()
    assert w.rec()["state"] == CI.HELD and len(fake.calls("pr", "view")) == reads
    pushed_at = SG.facts_of(store.get(w.engine, w.sid))["pushed_at"]
    git("push", "-q", "origin", f"{w.branch}:{w.branch}", cwd=w.wt)
    sha1 = git("rev-parse", "HEAD", cwd=w.wt)
    fake.set(checks_by_sha={w.sha0: [FAILED], sha1: [FAILED]})
    await w.step()
    assert SG.facts_of(store.get(w.engine, w.sid))["pushed_at"] == pushed_at, "the row's Push was not pressed"
    rec = w.rec()
    assert rec["state"] == CI.FIXING and rec["base_sha"] == sha1 and rec["rounds"] == 1, rec
    await until(lambda: w.sent(), timeout=WAIT_S)
    assert len(w.sent()) == 1 and w.pushes == [] and reviewer.jobs == []
    await stop_all(app)


def _commit_mine(w: "World", name: str = "mine.txt") -> str:
    (w.wt / name).write_text("the user's own work\n", encoding="utf-8")
    git("add", "-A", cwd=w.wt)
    git("commit", "-q", "-m", f"My own work ({name})", cwd=w.wt)
    return git("rev-parse", "HEAD", cwd=w.wt)


def _pushed_elsewhere(w: "World", sha: str = "HEAD") -> None:
    """A push that reached ANOTHER address (a mirror, a push address that is
    not the pull request's repository): the copy's remote-tracking ref
    moves, GitHub's pull-request head does not."""
    git("update-ref", f"refs/remotes/origin/{w.branch}", sha, cwd=w.wt)


def _counts(w: "World") -> tuple[int, int, int]:
    """(lines, bell rows, GitHub reads of the pull request)."""
    return len(w.ci_lines()), len(w.events), len(w.fake.calls("pr", "view"))


@pytest.mark.parametrize("consent", [True, None])
async def test_a_push_that_never_reached_the_pull_request_is_counted_once(app, tmp_path, fake, monkeypatch,
                                                                         consent):
    """22-c review 5: HELD (with the yes: over commits not pushed; without
    it: waiting for Fix it), and the copy's pushed head moved past the
    failing head while GitHub's did not. Five passes: GitHub is read ONCE
    for that head, no line and no bell row, nothing sent, HELD on every
    pass, and the page is not told to read again (it once read GitHub on
    every 20-second pass, for as long as the daemon ran)."""
    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch, consent=consent)
    _commit_mine(w)
    await w.step()
    assert w.rec()["state"] == CI.HELD, w.rec()
    lines, bells, reads = _counts(w)
    _pushed_elsewhere(w)
    states = []
    for _ in range(5):
        await w.step()
        states.append(w.rec()["state"])
    assert states == [CI.HELD] * 5, states
    assert _counts(w) == (lines, bells, reads + 1)
    assert w.rec()["tip_reads"] == 1 and w.sent() == [] and w.pushes == []
    assert w.sid not in APP.ACTIVE and (await _view(app, w.sid)).get("ci_watching") is not True
    await stop_all(app)


async def test_github_is_read_for_one_pushed_head_at_most_three_times(app, tmp_path, fake, monkeypatch):
    """The same with each wait over at once: three reads for one head in
    all; nothing is read while the session is busy."""
    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch)
    _commit_mine(w)
    await w.step()
    lines, bells, reads = _counts(w)
    _pushed_elsewhere(w)
    busy, real_busy = [True], APP.AppSeat.busy
    monkeypatch.setattr(APP.AppSeat, "busy", lambda self: True if busy[0] else real_busy(self))
    for _ in range(2):
        CI.save(w.engine, w.sid, tip_next_at=None)
        await w.step()
    assert _counts(w) == (lines, bells, reads), "GitHub was read while the session was busy"
    busy[0] = False
    for _ in range(5):
        CI.save(w.engine, w.sid, tip_next_at=None)
        await w.step()
    assert _counts(w) == (lines, bells, reads + W.TIP_READS_MAX) and W.TIP_READS_MAX == 3
    assert w.rec()["state"] == CI.HELD and w.sent() == []
    # 22-c review 6 (note 3): once that head's reads are used up, a resting
    # pass runs no more merge-base for it (it once ran on every pass).
    tip, real_g, ancestry = w.rec()["seen_tip"], B._g, []

    def counting_g(args, *a, **k):
        if args[:2] == ["merge-base", "--is-ancestor"] and str(args[-1]).lower() == tip:
            ancestry.append(args)
        return real_g(args, *a, **k)

    monkeypatch.setattr(B, "_g", counting_g)
    for _ in range(3):
        CI.save(w.engine, w.sid, tip_next_at=None)
        await w.step()
    assert ancestry == [] and _counts(w) == (lines, bells, reads + W.TIP_READS_MAX)
    assert w.rec()["state"] == CI.HELD and w.sent() == []
    await stop_all(app)


async def test_the_tools_own_push_of_its_fix_is_not_the_users(app, tmp_path, fake, monkeypatch):
    """22-c review 5 (the review's note): the tool pushed Iron Jarvis's own
    side-branch commit itself while the watch rests. Neither an own commit
    nor the side branch's head (once no own commit is listed) is the user's
    push: GitHub is not read for it and the rounds are not started again. A
    commit of the user's on top of it is the user's (read once)."""
    reviewer = FakeReviewer(["bad", "good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    rec = await _round_one_rejected(w, reviewer)
    side_head = git("rev-parse", f"refs/heads/{rec['side_branch']}", cwd=w.wt)
    assert side_head in rec["own_commits"]
    CI.save(w.engine, w.sid, state=CI.ASKING, words="Resting.")  # rests, as after a busy session
    lines, bells, reads = _counts(w)
    _pushed_elsewhere(w, side_head)
    for keep in ("own_commits", "side_branch"):
        # each guard alone: the other one's mark is taken away first
        CI.save(w.engine, w.sid, **({"side_branch": ""} if keep == "own_commits" else {"own_commits": []}))
        for _ in range(5):
            CI.save(w.engine, w.sid, tip_next_at=None)
            await w.step()
        assert _counts(w) == (lines, bells, reads), keep
        assert w.rec()["state"] == CI.ASKING and w.rec()["rounds"] == 1 and not w.rec().get("seen_tip"), keep
        CI.save(w.engine, w.sid, side_branch=rec["side_branch"], own_commits=rec["own_commits"])
    mine = _commit_mine(w)
    _pushed_elsewhere(w, mine)
    for _ in range(5):
        await w.step()
    assert _counts(w) == (lines, bells, reads + 1) and w.rec()["seen_tip"] == mine
    assert w.rec()["state"] == CI.ASKING and w.rec()["rounds"] == 1
    assert len(w.sent()) == 1 and len(reviewer.jobs) == 1 and w.pushes == []
    await stop_all(app)


@pytest.mark.parametrize("consent", [True, None])
async def test_the_same_held_line_is_said_once_for_one_failing_head(app, tmp_path, fake, monkeypatch, consent):
    """The row's ``pushed_at`` moved five times and GitHub's head never did:
    one streak and one read for each value, the same failure of the same
    head HELD again, its line NOT said again (with the yes: over commits not
    pushed, ``_hold_not_ready``; without it: Fix it, ``_due``)."""
    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch, consent=consent)
    _commit_mine(w)
    await w.step()
    assert w.rec()["state"] == CI.HELD, w.rec()
    lines, bells, reads = _counts(w)
    for n in range(5):
        store.merge_git(w.engine, w.sid, {"pushed_at": f"2026-10-29T12:00:0{n}"})
        await w.step()
        assert w.rec()["state"] == CI.HELD, w.rec()
    assert _counts(w)[:2] == (lines, bells)
    assert _counts(w)[2] == reads + 5
    assert w.sent() == []
    await stop_all(app)


async def test_a_pushed_head_counts_only_past_the_failing_head(app, tmp_path, fake, monkeypatch):
    """``ci_watch.pushed_past``: the copy's pushed head ON the failing head,
    OLDER than it (not fetched since), or Iron Jarvis's own push is no push
    of the user's; one past it is."""
    w = await _world(app, tmp_path, fake, monkeypatch)
    facts = SG.facts_of(store.get(w.engine, w.sid))
    tracking = f"refs/remotes/origin/{w.branch}"
    assert git("rev-parse", tracking, cwd=w.wt) == w.sha0
    assert W.pushed_past(w.sid, facts, w.sha0) is False
    git("update-ref", tracking, f"{w.sha0}~1", cwd=w.wt)
    assert W.pushed_past(w.sid, facts, w.sha0) is False, "an older pushed head is no push"
    (w.wt / "mine.txt").write_text("mine\n", encoding="utf-8")
    git("add", "-A", cwd=w.wt)
    git("commit", "-q", "-m", "Mine", cwd=w.wt)
    sha1 = git("rev-parse", "HEAD", cwd=w.wt)
    git("update-ref", tracking, sha1, cwd=w.wt)
    assert W.pushed_past(w.sid, facts, w.sha0) is True
    assert W.pushed_past(w.sid, facts, w.sha0, sha1[:12]) is False, "Iron Jarvis's own push"
    assert W.pushed_past(w.sid, facts, "") is False
    await stop_all(app)


async def test_work_written_while_the_pull_request_is_read_is_never_fixed_over(app, tmp_path, fake, monkeypatch):
    """The copy is read again AFTER the fix is claimed: work the user wrote
    while the pull request and its logs were read stops the fix all the
    same."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    real, said = W.folder_ready, []

    def racing(sid, facts, base, own=None):
        got = real(sid, facts, base, own)
        said.append(got)
        if len(said) == 1:
            (w.wt / "mine.txt").write_text("written meanwhile\n", encoding="utf-8")
        return got

    monkeypatch.setattr(W, "folder_ready", racing)
    await w.step()
    assert said == ["", W.CHANGES] and w.rec()["state"] == CI.HELD, (said, w.rec())
    assert w.sent() == [] and w.carries() == [] and int(w.rec().get("rounds") or 0) == 0
    await stop_all(app)


async def test_a_yes_given_over_work_not_committed_yet_sends_nothing(app, tmp_path, fake, monkeypatch):
    """The HELD way in: the yes came after the user's own changes (Fix it's
    reply, say) were left uncommitted. The fix is not sent on top of them,
    nothing is read from GitHub, and why is said once."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD and len(w.ci_lines()) == 1
    (w.wt / "app.py").write_bytes(b"x = 5\n")  # a tracked file, changed and not committed
    w.config.ci_autofix_build_code = True
    reads = len(fake.calls("pr", "view"))
    for _ in range(3):
        await w.step()
    await w.settle_review()
    assert w.rec()["state"] == CI.HELD, w.rec()
    assert len(fake.calls("pr", "view")) == reads, "GitHub was read while the copy was not clean"
    assert w.sent() == [] and w.carries() == [] and reviewer.jobs == [] and w.pushes == []
    lines = w.ci_lines()
    assert len(lines) == 2 and APP.NOT_CLEAN_WORDS in lines[1]["text"], [x["text"] for x in lines]
    await stop_all(app)


def test_a_fix_turn_missing_from_the_log_reads_as_written_after(tmp_path):
    """FAILS CLOSED: a fix turn the log no longer holds is never pushed by
    itself."""
    from types import SimpleNamespace

    from iron_jarvis.hosted.events import EventLog

    home = tmp_path / "home"
    log_ = EventLog(home, "s1")
    log_.append(make("user", text="hello", turn="t-other"))
    log_.close()
    got = APP.read_fix(SimpleNamespace(live={}, home=home), "s1", "turn-ci-gone")
    assert got["wrote_after"] is True and got["done"] is None


async def test_the_push_step_holds_the_session(app, tmp_path, fake, monkeypatch):
    """While Iron Jarvis commits and pushes the reviewed fix, no message
    starts and the session cannot be deleted; the hold goes with the step."""
    import threading

    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    entered, go = threading.Event(), threading.Event()
    real_push = CI.push_fix

    def held_push(*a, **k):
        entered.set()
        go.wait(WAIT_S)
        return real_push(*a, **k)

    monkeypatch.setattr(CI, "push_fix", held_push)
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    await w.fix_and_reply()
    await w.step()
    try:
        assert await until(entered.is_set, WAIT_S)
        with pytest.raises(S.Refused) as sent:
            await w.svc.start_turn(w.sid, "one more thing", "t-late")
        assert APP.CLAIM in sent.value.sentence
        with pytest.raises(S.Refused) as deleted:
            await w.svc.delete(w.sid)
        assert APP.CLAIM in deleted.value.sentence
        assert store.get(w.engine, w.sid) is not None
    finally:
        go.set()
    await w.settle_review()
    assert len(w.pushes) == 1 and w.rec()["state"] == CI.WATCHING
    assert w.svc.live[w.sid].claim == "", "the hold goes with the push step"
    assert len(w.sent()) == 1, "the refused message was never sent"
    await stop_all(app)


CHECK = """\
import sys, unittest
class T(unittest.TestCase):
    def test_limit(self):
        self.assertEqual(4, 5 if sys.argv[-1] == "fail" else 4)
unittest.main(argv=[sys.argv[0]])
"""


def _keep_check(w: "World", tmp_path: Path, how: str) -> None:
    import sys

    from iron_jarvis.harness import folder_defaults as FD

    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    (tools / "check.py").write_text(CHECK, encoding="utf-8")
    cmd = " ".join(f'"{p}"' for p in (sys.executable, str(tools / "check.py"), how))
    picked = SG.checkout_of(store.get(w.engine, w.sid))
    FD.save_checks(w.engine, picked, {"command": cmd, "confirmed_at": "2026-11-20T10:00:00Z", "source": "chat"})


def _proofs(w: "World", turn_id: str) -> list[dict]:
    return [e for e in w.log() if e.get("type") == "proof" and e.get("for_turn") == turn_id
            and e.get("state") == "done"]


async def test_a_fix_whose_own_tests_fail_is_never_reviewed_or_pushed(app, tmp_path, fake, monkeypatch):
    """The reviewer cannot run tests (the v1.513.0 D4 rule): the folder's
    confirmed tests run on the fix message, and a failing run waits for the
    user, as Chat › Code's finish check does."""
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    _keep_check(w, tmp_path, "fail")
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    turn_id = w.rec()["turn_id"]
    await w.fix_and_reply()
    await w.step()
    await w.settle_review()
    assert w.rec()["state"] == CI.ASKING, w.rec()
    assert "The fix's own tests still fail" in w.ci_lines()[-1]["text"]
    assert reviewer.jobs == [] and w.pushes == [] and w.remote_sha() == w.sha0
    assert [p["tests"] for p in _proofs(w, turn_id)] == ["failed"]
    await stop_all(app)


async def test_a_fix_whose_own_tests_pass_is_reviewed_and_pushed(app, tmp_path, fake, monkeypatch):
    reviewer = FakeReviewer(["good"])
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    _keep_check(w, tmp_path, "pass")
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    turn_id = w.rec()["turn_id"]
    await w.fix_and_reply()
    await w.step()
    await w.settle_review()
    assert [p["tests"] for p in _proofs(w, turn_id)] == ["passed"]
    assert len(reviewer.jobs) == 1 and len(w.pushes) == 1 and w.rec()["state"] == CI.WATCHING, w.rec()
    await stop_all(app)


# --------------------------------------------------------------------------- #
# one watch per pull request; a deleted session's watch goes with it
# --------------------------------------------------------------------------- #


def test_one_watch_per_pull_request_and_never_a_helper(tmp_path):
    from iron_jarvis.core.db import make_engine

    engine = make_engine(str(tmp_path / "db.sqlite"))
    folder = str(tmp_path / "f")
    first = store.create(engine, harness="codex", folder=folder)
    second = store.create(engine, harness="claude-code", folder=folder)
    for row in (first, second):
        store.merge_git(engine, row.id, {SG.DIRECT: "1", "branch": "feature", "pr_url": PR_URL, "pr_number": "7"})
    other = store.create(engine, harness="codex", folder=folder)
    store.merge_git(engine, other.id, {SG.DIRECT: "1", "branch": "x", "pr_url": "not a pull request"})
    # A hand-off's helper and a council's attempt, each with a pull request
    # of its own: never watched (never sent a fix message, never pushed from).
    helper = store.create(engine, harness="codex", folder=folder, handed_from=first.id)
    council = store.create(engine, harness="codex", folder=folder, council_of=first.id)
    for row, n in ((helper, 50), (council, 51)):
        store.merge_git(engine, row.id, {SG.DIRECT: "1", "branch": f"b{n}",
                                         "pr_url": f"https://github.com/acme/proj/pull/{n}", "pr_number": str(n)})
    got = APP.candidates(engine)
    assert [x.sid for x in got] == [first.id], "the oldest session is the pull request's one watch"
    assert got[0].branch is False and got[0].facts["branch"] == "feature"


def _open(engine, folder: str, n: int, **extra) -> str:
    row = store.create(engine, harness="codex", folder=folder)
    store.merge_git(engine, row.id, {SG.DIRECT: "1", "branch": f"b{n}", "pr_url": f"https://github.com/acme/proj/pull/{n}",
                                     "pr_number": str(n), **extra})
    return row.id


def test_merged_and_discarded_sessions_never_crowd_out_a_newer_pull_request(tmp_path, monkeypatch):
    """22-c review: sessions merged in Iron Jarvis keep their pull request; the
    bound once took the OLDEST rows and dropped the merged ones after it, so
    past MAX_ROWS of them every newer pull request went unwatched."""
    from iron_jarvis.core.db import make_engine

    monkeypatch.setattr(APP, "MAX_ROWS", 3)
    engine = make_engine(str(tmp_path / "db.sqlite"))
    folder = str(tmp_path / "f")
    oldest = _open(engine, folder, 1)
    for n in (2, 3, 4):
        _open(engine, folder, n, merged_at="2026-11-01T10:00:00")
    for n in (5, 6, 7):
        _open(engine, folder, n, removed_at="2026-11-01T10:00:00")
    newest = _open(engine, folder, 8)
    assert {x.sid for x in APP.candidates(engine)} == {oldest, newest}
    # More open pull requests than the bound: the NEWEST are watched.
    engine2 = make_engine(str(tmp_path / "db2.sqlite"))
    made = [_open(engine2, folder, n) for n in (1, 2, 3, 4)]
    assert [x.sid for x in APP.candidates(engine2)] == made[1:]


def test_chat_code_reads_its_newest_pull_requests_first(tmp_path, monkeypatch):
    """The same bound in Chat › Code's half of the watch: the NEWEST sessions
    are read, so a new pull request is never left behind old ones."""
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import BUILD_SURFACE, ChatThreadRecord

    monkeypatch.setattr(W, "MAX_THREADS", 3)
    engine = make_engine(str(tmp_path / "db.sqlite"))
    init_db(engine)
    made = []
    with session_scope(engine) as db:
        for n in (1, 2, 3, 4):
            row = ChatThreadRecord(surface=BUILD_SURFACE, setup_json=json.dumps(
                {"git": {"pr_url": f"https://github.com/acme/proj/pull/{n}"}}))
            db.add(row)
            db.commit()
            made.append(row.id)
    assert sorted(t for t, _title, _setup in W._candidates(engine)) == sorted(made[1:])


async def test_deleting_a_session_forgets_its_watch(app, tmp_path, fake, monkeypatch):
    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD and w.sid in W._SEATS
    await w.svc.delete(w.sid)
    assert CI.get(w.engine, w.sid) is None and w.sid not in W._SEATS
    await w.step()
    assert CI.get(w.engine, w.sid) is None
    await stop_all(app)


async def test_deleting_a_session_cancels_its_review_in_flight(app, tmp_path, fake, monkeypatch):
    reviewer = FakeReviewer(["good"])
    reviewer.hold = asyncio.Event()
    monkeypatch.setattr(W, "REVIEWER", reviewer)
    w = await _world(app, tmp_path, fake, monkeypatch)
    await w.step()
    await until(lambda: w.sent(), timeout=WAIT_S)
    await w.fix_and_reply()
    await w.step()
    assert await until(lambda: reviewer.jobs, WAIT_S)
    task = W._REVIEWS[w.sid]
    await w.svc.delete(w.sid)
    assert await until(task.done, 10.0), "the review went on for a session that is gone"
    assert task.cancelled() and w.pushes == []
    await stop_all(app)


def test_the_setting_asks_once_and_turning_it_on_from_chat_asks_first():
    from iron_jarvis.core.config import Config
    from iron_jarvis.settings.schema import get

    spec = get("ci_autofix_build_code")
    assert spec.type == "bool" and spec.unset_ok and True in spec.floor_when
    assert Config.model_fields["ci_autofix_build_code"].default is None
    assert "Fix my pull requests" in spec.help


# --------------------------------------------------------------------------- #
# H-5: Emergency stop holds EVERY step of the watch (Build › Code's half)
# --------------------------------------------------------------------------- #
# Each test presses Emergency stop the real way (the config's switch) and
# counts what the watch then does: GitHub calls (the fake gh's own log),
# git runs (``branches.run_git``), lines and bell rows, messages sent.


def _all_counts(w: "World", gits) -> tuple[int, int, int, int, int]:
    """(GitHub calls of any kind, git runs, lines, bell rows, messages sent)."""
    return len(w.fake.calls()), len(gits), len(w.ci_lines()), len(w.events), len(w.sent())


async def _held_with_a_pushed_failing_head(w: "World") -> str:
    """HELD over the user's commit not pushed; then the user PUSHES it (the
    copy's pushed head and GitHub's both move) and its check fails too."""
    _commit_mine(w)
    await w.step()
    assert w.rec()["state"] == CI.HELD, w.rec()
    git("push", "-q", "origin", f"{w.branch}:{w.branch}", cwd=w.wt)
    sha1 = git("rev-parse", "HEAD", cwd=w.wt)
    w.fake.set(checks_by_sha={w.sha0: [FAILED], sha1: [FAILED]})
    return sha1


async def test_under_emergency_stop_a_pushed_head_and_a_failing_check_read_say_and_start_nothing(
        app, tmp_path, fake, monkeypatch):
    """H-5: the watch rests HELD, the user pushed, the new head's check fails,
    and Emergency stop is on. Three passes (every clock due): 0 GitHub calls,
    0 git runs, no line, no bell row, nothing sent. The stop off, the same
    pass reads it and fixes it (so the harness is not empty)."""
    from ._ci_watch_stop_h5 import GitRuns

    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch)
    sha1 = await _held_with_a_pushed_failing_head(w)
    gits = GitRuns(monkeypatch)
    w.config.autonomy_kill_switch = True
    before = _all_counts(w, gits)
    for _ in range(3):
        CI.save(w.engine, w.sid, tip_next_at=None, next_check_at=None)
        await w.step()
    assert _all_counts(w, gits) == before, (gits.calls, w.fake.calls())
    assert before[1] == 0 and w.rec()["state"] == CI.HELD
    w.config.autonomy_kill_switch = False
    await w.step()
    assert w.rec()["state"] == CI.FIXING and w.rec()["base_sha"] == sha1, w.rec()
    assert len(w.fake.calls("pr", "view")) > before[0]
    await until(lambda: w.sent(), timeout=WAIT_S)
    await stop_all(app)


async def test_emergency_stop_pressed_while_the_pushed_head_is_read_reads_nothing_from_github(
        app, tmp_path, fake, monkeypatch):
    """H-5 (the validators' break): the stop lands while git reads the copy's
    pushed head; GitHub is not read for it, nothing is said."""
    from ._ci_watch_stop_h5 import stop_after

    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch)
    await _held_with_a_pushed_failing_head(w)
    reads, lines = len(w.fake.calls()), len(w.ci_lines())
    made = stop_after(monkeypatch, W, "pushed_tip", w.config)
    await w.step()
    assert len(made) == 1, "the copy's pushed head was read"
    assert len(w.fake.calls()) == reads, w.fake.calls()[reads:]
    assert len(w.ci_lines()) == lines and w.sent() == [] and w.rec()["state"] == CI.HELD
    await stop_all(app)


async def test_a_failure_due_is_not_said_under_emergency_stop(app, tmp_path, fake, monkeypatch):
    """H-5: a failure moved to "due" and Emergency stop came before it was
    said: no Fix it line, no bell row, until the stop is off."""
    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD and len(w.ci_lines()) == 1
    CI.save(w.engine, w.sid, state=CI.FIX_DUE, words="", said_sha="")  # due, not said yet
    w.config.autonomy_kill_switch = True
    lines, bells = len(w.ci_lines()), len(w.events)
    for _ in range(2):
        await w.step()
    assert (len(w.ci_lines()), len(w.events)) == (lines, bells)
    assert w.rec()["state"] == CI.FIX_DUE and w.sent() == []
    w.config.autonomy_kill_switch = False
    await w.step()
    assert len(w.ci_lines()) == lines + 1 and w.rec()["state"] == CI.HELD
    await stop_all(app)


async def test_a_yes_under_emergency_stop_runs_no_git_and_the_failure_stays_held(app, tmp_path, fake, monkeypatch):
    """H-5: the HELD step under the stop: the folder is not read (no git) and
    the failure is not moved on."""
    from ._ci_watch_stop_h5 import GitRuns

    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD
    w.config.ci_autofix_build_code = True
    w.config.autonomy_kill_switch = True
    gits = GitRuns(monkeypatch)
    before = _all_counts(w, gits)
    await w.step()
    assert _all_counts(w, gits) == before, gits.calls
    assert w.rec()["state"] == CI.HELD
    await stop_all(app)


async def test_emergency_stop_pressed_while_the_held_step_reads_the_folder_says_nothing(
        app, tmp_path, fake, monkeypatch):
    """H-5 review: the yes came while the watch rests HELD and the copy holds
    the user's own commit; the stop lands while the HELD step reads the
    folder (real git). The not-ready line is not said, no bell row is made,
    nothing is sent, and the failure stays HELD."""
    from ._ci_watch_stop_h5 import stop_after

    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    assert w.rec()["state"] == CI.HELD and len(w.ci_lines()) == 1
    _commit_mine(w)
    w.config.ci_autofix_build_code = True
    lines, bells = len(w.ci_lines()), len(w.events)
    made = stop_after(monkeypatch, W, "folder_ready", w.config)
    await w.step()
    assert len(made) == 1, "the HELD step read the folder"
    assert (len(w.ci_lines()), len(w.events)) == (lines, bells), w.ci_lines()[lines:]
    assert w.sent() == [] and w.rec()["state"] == CI.HELD
    # The stop off: the same step now says the not-ready line once (the
    # harness is not empty).
    w.config.autonomy_kill_switch = False
    await w.step()
    assert len(w.ci_lines()) == lines + 1 and w.rec()["state"] == CI.HELD
    await stop_all(app)


async def test_the_fix_step_itself_does_nothing_under_emergency_stop(app, tmp_path, fake, monkeypatch):
    """H-5: ``_start_fix`` refuses on its own (it is reached only past other
    checks, so it is called directly): no git, no GitHub, no line, nothing
    sent, the failure still due."""
    from ._ci_watch_stop_h5 import GitRuns

    w = await _world(app, tmp_path, fake, monkeypatch, consent=None)
    await w.step()
    w.config.ci_autofix_build_code = True
    CI.save(w.engine, w.sid, state=CI.FIX_DUE)
    (watched,) = [x for x in APP.candidates(w.engine) if x.sid == w.sid]
    seat = APP.AppSeat(w.d, watched)
    w.config.autonomy_kill_switch = True
    gits = GitRuns(monkeypatch)
    before = _all_counts(w, gits)
    out: dict = {"fixing": []}
    await APP._start_fix(w.d, watched, seat, CI.get(w.engine, w.sid), out)
    assert _all_counts(w, gits) == before and out["fixing"] == []
    assert w.rec()["state"] == CI.FIX_DUE
    await stop_all(app)


async def test_emergency_stop_pressed_at_each_step_of_starting_a_fix_holds_the_next(app, tmp_path, fake, monkeypatch):
    """H-5: the stop lands while each step of starting a fix runs; the NEXT
    step never runs: the folder read (then GitHub is not read), the pull
    request read (then its logs are not read), the logs read (then nothing is
    claimed and no git runs), the folder read after the claim (then nothing
    is said and nothing is sent; the failure goes back to due)."""
    from ._ci_watch_stop_h5 import GitRuns, stop_after

    monkeypatch.setattr(W, "REVIEWER", FakeReviewer(["good"]))
    w = await _world(app, tmp_path, fake, monkeypatch)
    real_ready, real_read, real_logs = W.folder_ready, CI.read_pr, CI.failed_logs
    cases = [
        # (owner, step, nth call, what must not have happened)
        (W, "folder_ready", 1, "pr"),
        (CI, "read_pr", 2, "logs"),  # the 1st read is the check's own
        (CI, "failed_logs", 1, "git"),
        (W, "folder_ready", 2, "said"),
    ]
    for owner, step, nth, never in cases:
        monkeypatch.setattr(W, "folder_ready", real_ready)
        monkeypatch.setattr(CI, "read_pr", real_read)
        monkeypatch.setattr(CI, "failed_logs", real_logs)
        CI.save(w.engine, w.sid, state=CI.WATCHING, next_check_at=None, base_sha="", rounds=0, turn_id="")
        w.config.autonomy_kill_switch = False
        gits = GitRuns(monkeypatch)
        reads, logs = len(w.fake.calls("pr", "view")), len(w.fake.calls("run", "view"))
        lines, bells = len(w.ci_lines()), len(w.events)
        made = stop_after(monkeypatch, owner, step, w.config, nth=nth, gits=gits)
        await w.step()
        label = f"{step}#{nth}"
        assert len(made) >= nth, label
        if never == "pr":
            assert len(w.fake.calls("pr", "view")) == reads + 1, label  # the check's own read only
        if never == "logs":
            assert len(w.fake.calls("run", "view")) == logs, label
        if never == "git":
            assert gits.since_stop() == [], (label, gits.since_stop())
        assert (len(w.ci_lines()), len(w.events)) == (lines, bells), label
        assert w.sent() == [] and w.carries() == [], label
        rec = w.rec()
        assert rec["state"] == CI.FIX_DUE and int(rec.get("rounds") or 0) == 0 and not rec.get("turn_id"), (label, rec)
    w.config.autonomy_kill_switch = False
    await stop_all(app)
