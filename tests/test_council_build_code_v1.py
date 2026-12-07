"""Next leaps 23-c — THE COUNCIL FROM A BUILD › CODE SESSION
(``routes/build_app_council``, ``harness/council_hosts``).

A Build › Code session's menu asks the council: the SAME start card and the
SAME result card as Chat › Code's, drawn in that session's conversation. The
council runs on the session's HIDDEN host (a Chat › Code session in the same
folder, never listed), through the very functions Chat › Code's council uses.

Driven through the REAL app factory and routes, the REAL attempts driver,
REAL git in a scratch repository, the real check runner and the scripted
models of the v1.397.0 test. The Build › Code session and the council's tool
seats are STAND-INS (:class:`StandInHost`: the 23-a stand-in tools plus the
service's own row, claim and log calls — the claim is the REAL
``HostedService._claim``). No test here starts a real Claude Code or Codex.

Pinned:
* a council asked from a stand-in Codex session in its folder ends with ONE
  card in that session's conversation (its ``council`` line, then the card
  read back); the tools are handed a summary of THAT session; Keep lands
  only the kept attempt's files in the folder as changes NOT committed, the
  folder's branch untouched;
* Keep and Start wait while the session's tool works; Keep also waits while
  anything else writes in the folder (its tool by itself, its check, a
  helper, another session's reply, a terminal), each said in its own words;
  Keep from the hidden host's own Chat › Code route is refused, and so is
  asking the council there or starting its card there;
* a session on its OWN branch (22-b) gets the kept attempt merged into its
  branch;
* the host is hidden from Chat › Code's list, the board and the session
  finder, made once for two cards at once, and a session that only plans is
  refused before anything is made.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import sessions as S
from iron_jarvis.hosted import branching as BR
from iron_jarvis.hosted import history as HIST
from iron_jarvis.hosted import proof as PROOF
from iron_jarvis.hosted import session_git as SG
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import make
from iron_jarvis.hosted.service import HostedService, LiveSession, Refused
from tests.test_build_attempts_v1397 import FIXED, TEST_CMD, World, failing_script, wire_models
from tests.test_build_git_v1375 import git
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    SEATS,
    StandInTools,
    _isolated,
    app,
    enable,
    fake,
    post_stream,
    repo,
    say_yes_to_the_check,
)

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")

TASK = "fix the add function in calc.py so the tests pass"
EARLIER = "add a rate limit to the login route of the shop"
#: A FAILURE bound for waits on git and the attempts, never a speed claim.
WAIT_S = 180.0


class RunningTurn:
    """The Build › Code session's own tool reply, working."""

    def __init__(self) -> None:
        self.id = "t-own"
        self.running = True


class StandInHost(StandInTools):
    """The 23-a stand-in coding tools, plus what a Build › Code session's
    routes call on the service: its row, its live record and log, and the
    REAL claim (``HostedService._claim``: refused while a reply runs)."""

    _claim = HostedService._claim

    def __init__(self, app, scripts, **kw) -> None:
        super().__init__(app, scripts, **kw)
        self.clock = time.monotonic

    async def _row(self, sid: str) -> Any:
        row = await asyncio.to_thread(store.get, self.engine, sid)
        if row is None:
            raise Refused("No such Code-view session.", 404)
        return row

    def _live(self, row: Any) -> LiveSession:
        live = self.live.get(row.id)
        if live is None:
            live = LiveSession(row.id, row.harness, HIST.TailLog(self.home, row.id))
            self.live[row.id] = live
        return live

    async def view(self, sid: str, **_kw: Any) -> dict[str, Any]:
        await self._row(sid)
        live = self.live.get(sid)
        return {"events": [dict(e) for e in (live.log.mine if live is not None else [])]}

    def _in_a_terminal(self, row: Any) -> bool:
        return False


def host_tools(app, scripts=None, **kw) -> StandInHost:
    svc = StandInHost(app, scripts or {}, **kw)
    app.state.platform.hosted = svc
    return svc


def codex_session(app, svc: StandInHost, folder: Path, *, mode: str = "full", git_json: str = "") -> Any:
    """A Build › Code session on Codex in ``folder``, with one earlier
    message and reply in its log."""
    row = store.create(app.state.platform.engine, harness="codex", folder=str(folder), mode=mode,
                       title="Shop work", git_json=git_json)
    live = svc._live(row)
    live.log.append(make("user", text=EARLIER, turn="t0"))
    live.log.append(make("text_done", item="a0", text="Added the limiter.", turn="t0"))
    return row


async def until(cond, seconds: float = WAIT_S) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("waited too long")


async def card_when_done(app, sid: str, thread: str, turn: str) -> dict:
    got: dict[str, Any] = {}

    async def read() -> bool:
        status, body = await asgi(app, "GET", f"/build/app/sessions/{sid}/council?thread={thread}&turn={turn}")
        assert status == 200, body
        got.clear()
        got.update(body)
        return body.get("card") is not None

    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        if await read():
            return got
        await asyncio.sleep(0.2)
    raise AssertionError(f"the council never ended: {got}")


def council_lines(svc: StandInHost, sid: str) -> list[dict]:
    return [e for e in svc.live[sid].log.mine if e.get("type") == H.EVENT]


def head_of(folder: Path) -> str:
    return git("rev-parse", "HEAD", cwd=folder)


# --------------------------------------------------------------------------- #
# THE PROOF: from a stand-in Codex session in its folder, to one card, Keep
# --------------------------------------------------------------------------- #


async def test_a_council_from_a_codex_session_ends_with_one_card_there_and_keep_lands_uncommitted(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    row = codex_session(app, svc, repo)
    sid = row.id
    first = head_of(repo)

    # THE START CARD — the same card as Chat › Code's, and nothing started.
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan",
                              {"task": TASK, "seats": SEATS})
    assert status == 200, card
    assert card["title"] == C.TITLE and card["plan_id"]
    assert [s["label"] for s in card["seats"]] == ["Claude Code", "Codex", "glm-local (Ollama)"]
    assert card["lead"].startswith("The council will do this task 3 times: Claude Code on your plan")
    assert card["check"]["state"] == "run" and card["check"]["command"] == TEST_CMD
    # The tools are told they get a summary of THIS session (it has messages).
    assert "given a summary of this session so far" in card["handoff_words"]
    assert svc.created == [] and council_lines(svc, sid) == []

    # The host: one hidden Chat › Code session in the folder, never listed.
    hosts = H._find(app.state.platform.engine, sid)
    assert len(hosts) == 1
    host = hosts[0]
    assert S.folder_of(host) == str(repo) and S.git_of(host) is None
    # (Codex on "full" asks nothing: the host's level asks before commands
    # for every tool seat, never looser than the session.)
    assert S._setup(host)["approval_mode"] == "auto"
    status, listed = await asgi(app, "GET", "/build/sessions")
    assert status == 200 and host.id not in json.dumps(listed)

    # Asking the council on the hidden host itself is refused.
    status, body = await asgi(app, "POST", f"/build/sessions/{host.id}/council/plan",
                              {"task": TASK, "seats": SEATS})
    assert status == 409 and body["detail"] == H.ASK_FROM_ITS_SESSION
    # So is starting THIS card from the host's own Chat › Code route (review
    # 2 of 23-c): refused before the card is used, so it still starts below.
    status, said = await post_stream(app, f"/build/sessions/{host.id}/council/start",
                                     {"plan_id": card["plan_id"]}, timeout=60)
    assert status == 409 and json.loads(said)["detail"] == H.ASK_FROM_ITS_SESSION, said
    assert S._messages(S.get_row(app.state.platform.engine, host.id)) == []

    # START: the session's log gets ONE council line naming the host's turn.
    status, started = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                 {"plan_id": card["plan_id"]})
    assert status == 200, started
    assert started["thread"] == host.id and started["turn"]
    lines = council_lines(svc, sid)
    assert len(lines) == 1
    assert (lines[0]["thread"], lines[0]["turn"], lines[0]["task"]) == (host.id, started["turn"], TASK)
    # The claim the start held is let go.
    assert svc.live[sid].claim == ""

    got = await card_when_done(app, sid, host.id, started["turn"])
    result = got["card"]
    assert result["council"] is True and result["check"] == TEST_CMD
    assert result.get("in_folder") is True and result["adopt"] is False
    items = {i["id"]: i for i in result["items"]}
    assert set(items) == {"try1", "try2", "try3"}
    codex = items["try2"]
    assert (codex["kind"], codex["tool"]) == ("tool", "codex")
    assert codex["proof"]["tests"] == "passed"
    assert items["try1"]["proof"]["tests"] == "failed"
    # The tool seats were handed a summary of the Build › Code session.
    assert EARLIER in svc.sent["codex"] and TASK in svc.sent["codex"]
    # Nothing landed yet: the folder is as it was.
    assert git("status", "--porcelain", cwd=repo) == ""

    # Keep from the host's own Chat › Code route: refused, nothing changed.
    status, body = await asgi(app, "POST", f"/build/sessions/{host.id}/attempts/keep",
                              {"turn_id": started["turn"], "attempt": "try2"})
    assert status == 409 and body["detail"] == H.KEEP_FROM_ITS_SESSION
    assert git("status", "--porcelain", cwd=repo) == ""

    async def keep_refused(words: str) -> None:
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                                  {"thread": host.id, "turn_id": started["turn"], "attempt": "try2"})
        assert (status, body.get("detail")) == (409, words), body
        assert git("status", "--porcelain", cwd=repo) == ""
        assert head_of(repo) == first

    # Keep while the session's tool works: refused, nothing changed.
    live = svc.live[sid]
    live.turn = RunningTurn()
    await keep_refused(H.KEEP_WHILE_RUNNING.format(tool=H.tool_label(row)))
    live.turn = None

    # Keep while the session is held for something else (archiving, a merge):
    # refused by the session's own claim, nothing changed.
    live.claim = "being archived"
    await keep_refused(H.KEEP_WHILE_RUNNING.format(tool=H.tool_label(row)))
    live.claim = ""

    # Keep while anything else writes in the folder (review 2 of 23-c; read
    # INSIDE Keep's locks, ``council_hosts.folder_busy``): refused in the
    # words of what it waits for, the session's claim let go, nothing changed.
    lab = BR.label("codex")
    live.driver = SimpleNamespace(busy_alone=True)  # its tool works by itself
    await keep_refused(BR.TOOL_BUSY_FILES.format(label=lab))
    live.driver = None
    assert live.claim == ""
    PROOF.note_pending(svc, sid)  # its reply's check runs
    await keep_refused(SG.CHECKING_NOW)
    PROOF.clear_pending(svc, sid)
    helper = store.create(app.state.platform.engine, harness="codex", folder=str(repo), mode="full",
                          title="Helper", handed_from=sid)
    svc._live(helper).turn = RunningTurn()  # a helper it started works
    await keep_refused(BR.HELPER_BUSY_FILES)
    svc.live[helper.id].turn = None
    other = codex_session(app, svc, repo)
    svc.live[other.id].turn = RunningTurn()  # another session's reply in the folder
    await keep_refused(BR.OTHER_SESSION)
    svc.live[other.id].turn = None
    svc._in_a_terminal = lambda _row: True  # the session is open in a terminal
    await keep_refused(BR.IN_TERMINAL.format(label=lab))
    del svc._in_a_terminal
    assert live.claim == ""

    # KEEP the second: only Codex's files, in the folder, NOT committed.
    status, kept = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                              {"thread": host.id, "turn_id": started["turn"], "attempt": "try2"})
    assert status == 200, kept
    assert "not committed yet" in kept["words"]
    assert (repo / "calc.py").read_text(encoding="utf-8").replace("\r\n", "\n") == FIXED
    assert (repo / "codex_notes.txt").exists()
    assert not (repo / "claude_notes.txt").exists()
    assert head_of(repo) == first, "Keep commits nothing on the folder's branch"
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "main"
    changed = git("status", "--porcelain", cwd=repo)
    assert "calc.py" in changed and "codex_notes.txt" in changed
    # The Build › Code session stays where it was; the claim is let go.
    assert store.get(app.state.platform.engine, sid).folder == str(repo)
    assert svc.live[sid].claim == ""
    # The card read back says it.
    got = await card_when_done(app, sid, host.id, started["turn"])
    assert got["card"]["kept"] == "try2" and got["card"]["landed"] is True


# --------------------------------------------------------------------------- #
# a session on its own branch: the kept attempt is merged into its branch
# --------------------------------------------------------------------------- #


async def test_a_branch_session_gets_the_kept_attempt_merged_into_its_branch(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    made = B.start(str(repo), title="Shop work")
    work = Path(made.pop("folder", "") or made["worktree"])
    say_yes_to_the_check(app, work)
    say_yes_to_the_check(app, repo)
    row = codex_session(app, svc, work, git_json=json.dumps(made, sort_keys=True))
    sid = row.id
    main_before = head_of(repo)

    seats = [{"tool": "codex"}, {"provider": "ollama", "model": "glm-local"}]
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, card
    host = H._find(app.state.platform.engine, sid)[0]
    assert (S.git_of(host) or {}).get("branch") == made["branch"]

    status, started = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                 {"plan_id": card["plan_id"]})
    assert status == 200, started
    got = await card_when_done(app, sid, host.id, started["turn"])
    result = got["card"]
    assert result["adopt"] is False and not result.get("in_folder")
    assert {i["id"]: i for i in result["items"]}["try1"]["proof"]["tests"] == "passed"

    status, kept = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                              {"thread": host.id, "turn_id": started["turn"], "attempt": "try1"})
    assert status == 200, kept
    assert (work / "calc.py").read_text(encoding="utf-8").replace("\r\n", "\n") == FIXED
    assert (work / "codex_notes.txt").exists()
    assert git("status", "--porcelain", cwd=work) == ""
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=work) == made["branch"]
    # The user's main checkout is untouched.
    assert head_of(repo) == main_before and not (repo / "codex_notes.txt").exists()


# --------------------------------------------------------------------------- #
# refusals and the hidden host
# --------------------------------------------------------------------------- #


async def test_start_waits_while_the_sessions_tool_works_and_the_card_stays_good(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    row = codex_session(app, svc, repo)
    seats = [{"provider": "ollama", "model": "glm-local"}]
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": seats})
    assert status == 200, card
    svc.live[row.id].turn = RunningTurn()
    status, body = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/start",
                              {"plan_id": card["plan_id"]})
    assert status == 409 and body["detail"] == H.RUNNING.format(tool=H.tool_label(row)), body
    assert council_lines(svc, row.id) == [] and svc.live[row.id].claim == ""
    svc.live[row.id].turn = None
    # Its tool working by itself (no message of the user's runs): the copies
    # would catch the folder midway, so the start waits too (review 2 of
    # 23-c), read with the session held.
    svc.live[row.id].driver = SimpleNamespace(busy_alone=True)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/start",
                              {"plan_id": card["plan_id"]})
    assert status == 409 and body["detail"] == (
        f"{BR.TOOL_BUSY_FILES.format(label=BR.label('codex'))} {H.NOTHING_STARTED}"), body
    assert council_lines(svc, row.id) == [] and svc.live[row.id].claim == ""
    # The card stays good (it was never used).
    assert card["plan_id"] in C._PLANS
    host = H._find(app.state.platform.engine, row.id)
    assert not host or not S._messages(host[0])


async def test_a_session_that_only_plans_is_refused_and_no_host_is_made(app, repo):
    svc = host_tools(app)
    row = codex_session(app, svc, repo, mode="plan")
    status, body = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": SEATS})
    assert status == 409 and body["detail"] == H.PLANNING
    assert H._find(app.state.platform.engine, row.id) == []


async def test_a_council_of_another_session_is_not_read_or_kept_here(app, repo):
    svc = host_tools(app)
    one = codex_session(app, svc, repo)
    two = codex_session(app, svc, repo)
    host = await asyncio.to_thread(H.host_for, app.state.platform.engine, one)
    status, body = await asgi(app, "GET", f"/build/app/sessions/{two.id}/council?thread={host.id}&turn=bt_x")
    assert status == 404 and body["detail"] == H.NOT_HOSTED
    status, body = await asgi(app, "POST", f"/build/app/sessions/{two.id}/council/keep",
                              {"thread": host.id, "turn_id": "bt_x", "attempt": "try1"})
    assert status == 404 and body["detail"] == H.NOT_HOSTED


def test_two_cards_at_once_make_one_host_and_it_is_hidden_everywhere(app, repo):
    from iron_jarvis.harness import board
    from iron_jarvis.projects import coding_sessions as CS

    svc = host_tools(app)
    row = codex_session(app, svc, repo)
    engine = app.state.platform.engine
    got: list[Any] = []

    def make() -> None:
        got.append(H.host_for(engine, row))

    threads = [threading.Thread(target=make) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len({h.id for h in got}) == 1 and len(H._find(engine, row.id)) == 1
    host = got[0]
    # An ordinary Chat › Code session in the same folder IS listed (the
    # filters below hide the host only).
    plain = S.create(engine, str(repo), title="Shop work by hand")
    listed = json.dumps(S.list_grouped(engine))
    assert plain.id in listed and host.id not in listed
    # (Both working right now: a working session is a board card.)
    working = {plain.id: {"running": True}, host.id: {"running": True}}
    shown = json.dumps(board.cards(engine, states=working), default=str)
    assert plain.id in shown and host.id not in shown
    _projects, rows = CS.read_rows(engine)
    assert plain.id in [r["id"] for r in rows] and host.id not in [r["id"] for r in rows]
