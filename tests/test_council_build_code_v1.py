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
  Start and Keep held off by anything else (a rewind, a move, the council's
  own Start or Keep) say THAT reason, and while the council holds the
  session every other door says what the council is doing (review 3);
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
    _same_tool = staticmethod(HostedService._same_tool)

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


def hold_reply(app, thread_id: str, turn_id: str) -> tuple[Any, asyncio.Event]:
    """A Chat › Code reply running on ``thread_id`` in the REAL durable
    registry (its frames wait on the returned event)."""
    from iron_jarvis.daemon.routes.chat import _turn_logs

    gate = asyncio.Event()

    async def frames():
        await gate.wait()
        if False:  # an async generator that yields nothing
            yield ""

    lg = _turn_logs(SimpleNamespace(platform=app.state.platform)).start(turn_id, thread_id, frames())
    lg.surface = "build"
    return lg, gate


async def let_go(*gates: asyncio.Event) -> None:
    for g in gates:
        g.set()
    await asyncio.sleep(0.05)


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
    # refused in THAT holder's words (review 3 of 23-c), nothing changed.
    live.claim = "being archived"
    await keep_refused(H.HELD.format(what="being archived", nothing=H.NOTHING_CHANGED_TAIL))
    assert live.claim == "being archived", "another holder's claim is never let go by Keep"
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
    # A Chat › Code session working in the folder directly (review 4 of
    # 23-c): its reply running, or it held for something that may change its
    # files (a rewind, a git action): refused, nothing changed.
    from iron_jarvis.daemon.routes import build as RB

    jarvis = await asyncio.to_thread(S.create, app.state.platform.engine, str(repo), "Jarvis in the shop", {})
    jarvis_reply, gate = hold_reply(app, jarvis.id, "t-jarvis-reply")
    try:
        await keep_refused(BR.OTHER_SESSION)
    finally:
        await let_go(gate)
    await until(lambda: jarvis_reply.status != "running")
    RB._STARTING.add(jarvis.id)
    try:
        await keep_refused(H.OTHER_SESSION_BUSY)
    finally:
        RB._STARTING.discard(jarvis.id)
    assert live.claim == ""
    svc._in_a_terminal = lambda _row: True  # the session is open in a terminal
    await keep_refused(BR.IN_TERMINAL.format(label=lab))
    del svc._in_a_terminal
    assert live.claim == ""
    # The folder rule cannot be read (review 3): said as such, never a reply.
    real_words = BR.files_busy_words

    def unreadable(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("the folder rule could not be read")

    BR.files_busy_words = unreadable
    try:
        await keep_refused(H.FOLDER_UNSURE)
    finally:
        BR.files_busy_words = real_words
    # While Keep holds the session (inside its locks), every other door says
    # "This session is keeping one of the council's attempts …" (review 3).
    seen: list[tuple[str, str, str]] = []
    real_busy = H.folder_busy

    def probe(svc_: Any, rec: Any) -> str:
        seen.append(other_doors(svc, rec))
        return "The probe says the folder is busy."

    H.folder_busy = probe
    try:
        await keep_refused("The probe says the folder is busy.")
    finally:
        H.folder_busy = real_busy
    said = "This session is keeping one of the council's attempts — try again in a moment."
    assert seen == [(H.CLAIM_KEEP, said, said)]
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


async def test_start_waits_for_a_chat_code_session_working_in_the_folder(app, fake, repo, monkeypatch):
    """Review 4 of 23-c: a Chat › Code session working in the Build › Code
    session's folder — the same folder, one inside it or one that holds it —
    with a reply running (in the durable registry, or only in the turn
    registry), or held for something that may change its files (a rewind, a
    git action): Start refuses in words, the card stays good, nothing is
    written. Not counted: one on its own branch copy, one in a folder whose
    name only begins the same, one only compacting, and the council's own
    host (``host_busy`` answers for it)."""
    from iron_jarvis.core.turns import TURNS
    from iron_jarvis.daemon.routes import build as RB

    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    row = codex_session(app, svc, repo)
    sid = row.id
    engine = app.state.platform.engine
    first = head_of(repo)
    seats = [{"provider": "ollama", "model": "glm-local"}]
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, card
    host = H._find(engine, sid)[0]

    async def start_refused(words: str) -> None:
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                  {"plan_id": card["plan_id"]})
        assert (status, body.get("detail")) == (409, f"{words} {H.NOTHING_STARTED}"), body
        assert card["plan_id"] in C._PLANS, "the card stays good"
        assert svc.live[sid].claim == "" and council_lines(svc, sid) == []
        assert not S._messages(S.get_row(engine, host.id)), "nothing was sent to the host"
        assert git("status", "--porcelain", cwd=repo) == "" and head_of(repo) == first

    async def chat_code(folder: Path, title: str, setup: "dict[str, Any] | None" = None) -> Any:
        return await asyncio.to_thread(S.create, engine, str(folder), title, setup or {})

    # The same folder, a folder inside it, a folder that holds it.
    inside = repo / "src"
    inside.mkdir(exist_ok=True)
    for n, folder in enumerate((repo, inside, repo.parent)):
        jarvis = await chat_code(folder, f"Jarvis {n}")
        reply, gate = hold_reply(app, jarvis.id, f"t-jarvis-{n}")
        try:
            await start_refused(BR.OTHER_SESSION)
        finally:
            await let_go(gate)
        await until(lambda: reply.status != "running")
    # A reply only the turn registry knows of (no durable log).
    jarvis = await chat_code(repo, "Jarvis in the turn registry")
    with TURNS.thread_turn(jarvis.id):
        await start_refused(BR.OTHER_SESSION)
    # Held for a rewind or a git action, no reply running.
    RB._STARTING.add(jarvis.id)
    try:
        await start_refused(H.OTHER_SESSION_BUSY)
        # ... but only compacting writes no file: not counted.
        RB._COMPACTING.add(jarvis.id)
        try:
            assert await asyncio.to_thread(H.folder_busy, svc, row) == ""
        finally:
            RB._COMPACTING.discard(jarvis.id)
    finally:
        RB._STARTING.discard(jarvis.id)

    # NOT counted, each with a reply running: one on its own branch copy (it
    # works in that copy, beside the folder), one in a folder whose name only
    # begins the same, and the council's own host.
    made = B.start(str(repo), title="Jarvis on its branch")
    work = Path(made.pop("folder", "") or made["worktree"])
    on_branch = await chat_code(work, "Jarvis on its branch", {"git": made})
    assert S.git_of(on_branch) and S.folder_of(on_branch) == str(work)
    beside = repo.parent / f"{repo.name}-other"
    beside.mkdir(exist_ok=True)
    next_door = await chat_code(beside, "Jarvis next door")
    held = [hold_reply(app, t.id, f"t-not-{n}") for n, t in enumerate((on_branch, next_door, host))]
    try:
        assert await asyncio.to_thread(H.folder_busy, svc, row) == ""
    finally:
        await let_go(*(g for _lg, g in held))
    for lg, _g in held:
        await until(lambda lg=lg: lg.status != "running")
    assert card["plan_id"] in C._PLANS and council_lines(svc, sid) == []


def other_doors(svc: StandInHost, rec: Any) -> tuple[str, str, str]:
    """``(claim, a claim's refusal, a message's refusal)`` of the Build ›
    Code session ``rec`` NOW, through the service's REAL ``_claim`` (the
    door of Archive, Delete, Rewind, Branch, Open in terminal, the move to
    another account, the switch of tool) and its REAL ``_start_turn_in``
    (a message). Runs in a worker thread (``folder_busy``'s), so the message
    door gets a loop of its own; it refuses before anything is awaited."""
    live = svc.live[rec.id]
    try:
        svc._claim(live, "being archived")
        door = "it was claimed"
        live.claim = ""
    except Refused as exc:
        door = exc.sentence
    try:
        asyncio.run(HostedService._start_turn_in(svc, rec, rec.id, "t-probe", "hello", []))
        message = "it was sent"
    except Refused as exc:
        message = exc.sentence
    return live.claim, door, message


async def test_start_and_keep_held_by_anything_but_its_reply_say_that_holders_reason(app, fake, repo, monkeypatch):
    """Review 3 of 23-c: with NO reply running, a Build › Code session held
    by something else is refused by Start and by Keep in THAT holder's words
    (``council_hosts.held_words``), never "once Codex's reply has ended"; the
    card stays good, the holder's claim stays, nothing is written. While the
    council's own Start holds the session, every other door reads "This
    session is starting the council — try again in a moment.", and a
    folder rule that cannot be read is said as such."""
    from iron_jarvis.hosted import ci_fix_app as CF
    from iron_jarvis.hosted import tool_switch as TS
    from iron_jarvis.hosted import words as W

    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    row = codex_session(app, svc, repo)
    sid = row.id
    seats = [{"provider": "ollama", "model": "glm-local"}]
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, card
    host = H._find(app.state.platform.engine, sid)[0]
    live = svc.live[sid]
    label = H.tool_label(row)
    assert live.turn is None and not live.starting and not live.opening, "no reply runs"

    async def both(start_words: str, keep_words: str) -> None:
        held = live.claim
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                  {"plan_id": card["plan_id"]})
        assert (status, body.get("detail")) == (409, start_words), body
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                                  {"thread": host.id, "turn_id": "bt_earlier", "attempt": "try1"})
        assert (status, body.get("detail")) == (409, keep_words), body
        assert card["plan_id"] in C._PLANS, "the card stays good"
        assert live.claim == held, "a refused Start or Keep never lets another holder's claim go"
        assert council_lines(svc, sid) == [] and git("status", "--porcelain", cwd=repo) == ""
        assert not S._messages(S.get_row(app.state.platform.engine, host.id))

    # Every holder of the session's claim there is: its own words, the tail.
    holders = ("being archived", "being deleted", "being branched", "being rewound", "moving to another account",
               W.CLAIM_TERMINAL, TS.CLAIM, CF.CLAIM)
    for holder in holders:
        live.claim = holder
        await both(H.HELD.format(what=holder, nothing=H.NOTHING_STARTED_TAIL),
                   H.HELD.format(what=holder, nothing=H.NOTHING_CHANGED_TAIL))
    assert H.HELD.format(what="being rewound", nothing=H.NOTHING_STARTED_TAIL) == (
        "This session is being rewound right now. Try again in a moment; nothing started.")
    # The council's own Start or Keep holds it (another window, a second press).
    live.claim = H.CLAIM_START
    await both(H.COUNCIL_STARTING.format(nothing=H.NOTHING_STARTED_TAIL),
               H.COUNCIL_STARTING.format(nothing=H.NOTHING_CHANGED_TAIL))
    live.claim = H.CLAIM_KEEP
    await both(H.COUNCIL_ACTING.format(nothing=H.NOTHING_STARTED_TAIL),
               H.COUNCIL_ACTING.format(nothing=H.NOTHING_CHANGED_TAIL))
    live.claim = ""
    # The control: a reply of its tool starting (no turn yet) is its reply.
    for flag in ("starting", "opening"):
        setattr(live, flag, True)
        await both(H.RUNNING.format(tool=label), H.KEEP_WHILE_RUNNING.format(tool=label))
        setattr(live, flag, False)

    # While the council's Start holds the session, the other doors say so.
    seen: list[tuple[str, str, str]] = []
    real = H.folder_busy

    def probe(svc_: Any, rec: Any) -> str:
        seen.append(other_doors(svc, rec))
        return "The probe says the folder is busy."

    monkeypatch.setattr(H, "folder_busy", probe)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": card["plan_id"]})
    assert (status, body.get("detail")) == (409, f"The probe says the folder is busy. {H.NOTHING_STARTED}"), body
    said = "This session is starting the council — try again in a moment."
    assert seen == [(H.CLAIM_START, said, said)]
    assert live.claim == "" and card["plan_id"] in C._PLANS

    # The folder rule cannot be read: said as such, never as a reply.
    monkeypatch.setattr(H, "folder_busy", real)

    def unreadable(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("the folder rule could not be read")

    monkeypatch.setattr(BR, "files_busy_words", unreadable)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": card["plan_id"]})
    assert (status, body.get("detail")) == (409, f"{H.FOLDER_UNSURE} {H.NOTHING_STARTED}"), body
    assert live.claim == "" and card["plan_id"] in C._PLANS and council_lines(svc, sid) == []


def test_the_councils_claims_read_as_a_sentence_in_every_other_door():
    """``hosted/words.CLAIMED`` is how Archive, Delete, Rewind, Branch, Open
    in terminal, the moves and a message refuse a held session."""
    from iron_jarvis.hosted import words as W

    assert W.CLAIMED.format(what=H.CLAIM_START) == "This session is starting the council — try again in a moment."
    assert W.CLAIMED.format(what=H.CLAIM_KEEP) == (
        "This session is keeping one of the council's attempts — try again in a moment.")
    # held_words, pure: the claim first (``_claim``'s own order), then the reply.
    running = SimpleNamespace(claim="", turn=RunningTurn(), starting=False, opening=False)
    assert H.held_words(running, "Codex", keep=False) == H.RUNNING.format(tool="Codex")
    assert H.held_words(running, "Codex", keep=True) == H.KEEP_WHILE_RUNNING.format(tool="Codex")
    both = SimpleNamespace(claim="being rewound", turn=RunningTurn(), starting=False, opening=False)
    assert H.held_words(both, "Codex", keep=True) == H.HELD.format(what="being rewound",
                                                                    nothing=H.NOTHING_CHANGED_TAIL)


async def test_a_second_council_while_one_works_is_refused_in_the_councils_words(app, fake, repo, monkeypatch):
    """Review 2 of 23-c: while a council works on the host, the Build › Code
    session's tool is idle — a second Start, a Keep of another card, Keep
    or Discard all while that council works, and Keep while the host keeps
    another attempt are each refused in the COUNCIL's words, never "This
    session is still answering"; the second card stays good and nothing is
    written."""
    from iron_jarvis.daemon.routes import build_git as BG
    from iron_jarvis.daemon.routes.build import RUNNING_SENTENCE
    from iron_jarvis.daemon.routes.build_git import GIT_BUSY, GIT_RUNNING

    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = host_tools(app, SCRIPTS, hang=("codex",))
    row = codex_session(app, svc, repo)
    sid = row.id
    seats = [{"tool": "codex"}]
    status, first = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, first
    status, started = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                 {"plan_id": first["plan_id"]})
    assert status == 200, started
    host_id, turn = started["thread"], started["turn"]
    await until(lambda: len(svc.turns) == 1)
    # The Build › Code session's own tool is idle (no reply runs there).
    assert svc.live[sid].turn is None
    status, second = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, second

    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": second["plan_id"]})
    assert (status, body["detail"]) == (409, H.COUNCIL_WORKING.format(nothing=H.NOTHING_STARTED_TAIL)), body
    assert second["plan_id"] in C._PLANS, "the card stays good"
    assert len(council_lines(svc, sid)) == 1 and svc.live[sid].claim == ""

    async def refused(path: str, payload: dict, words: str) -> None:
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/{path}", payload)
        assert (status, body.get("detail")) == (409, words), body
        assert body["detail"] not in (RUNNING_SENTENCE, GIT_RUNNING, GIT_BUSY)
        assert git("status", "--porcelain", cwd=repo) == ""

    # Keep or Discard all of THIS council while it works: the attempts' words.
    await refused("keep", {"thread": host_id, "turn_id": turn, "attempt": "try1"}, A.KEEP_RUNNING)
    await refused("discard", {"thread": host_id, "turn_id": turn}, H.DISCARD_RUNNING)
    # Keep of another card while this council works.
    await refused("keep", {"thread": host_id, "turn_id": "bt_earlier", "attempt": "try1"},
                  H.COUNCIL_WORKING.format(nothing=H.NOTHING_CHANGED_TAIL))
    # While the host keeps or discards another attempt.
    BG._GIT_ACTING.add(host_id)
    try:
        await refused("keep", {"thread": host_id, "turn_id": "bt_earlier", "attempt": "try1"},
                      H.COUNCIL_ACTING.format(nothing=H.NOTHING_CHANGED_TAIL))
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start",
                                  {"plan_id": second["plan_id"]})
        assert (status, body["detail"]) == (409, H.COUNCIL_ACTING.format(nothing=H.NOTHING_STARTED_TAIL)), body
        assert second["plan_id"] in C._PLANS
    finally:
        BG._GIT_ACTING.discard(host_id)

    status, _ = await asgi(app, "POST", f"/chat/turns/{turn}/stop", {})
    assert status == 200
    await card_when_done(app, sid, host_id, turn)
    # Once it has ended, the second card starts.
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": second["plan_id"]})
    assert status == 200, body
    assert len(council_lines(svc, sid)) == 2
    status, _ = await asgi(app, "POST", f"/chat/turns/{body['turn']}/stop", {})
    assert status == 200
    await card_when_done(app, sid, host_id, body["turn"])


async def test_a_stricter_mode_set_on_the_session_while_its_council_works_reaches_its_seats(
    app, fake, repo, monkeypatch,
):
    """Review 2 of 23-c: a Codex session on Full access asks the council (a
    Claude Code seat changes files unasked and asks before commands); while
    it works, the session is switched to Ask: the seat is switched to Ask
    too. Then to Plan: the seat is stopped and its row says why — never
    left looser than the session it was asked from."""
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    monkeypatch.setattr(C, "LOOK_S", 0.05)
    svc = host_tools(app, SCRIPTS, hang=("claude-code",))
    row = codex_session(app, svc, repo)
    engine = app.state.platform.engine
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": [{"tool": "claude-code"}]})
    assert status == 200, card
    status, started = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/start",
                                 {"plan_id": card["plan_id"]})
    assert status == 200, started
    await until(lambda: len(svc.turns) == 1, 60)
    tool_sid = next(iter(svc.turns.values())).sid
    assert svc.created[0]["mode"] == "edits"
    # The Build › Code session's mode, set while its council works.
    await asyncio.to_thread(store.update, engine, row.id, mode="ask")
    await until(lambda: svc.patched == [(tool_sid, "ask")], 60)
    assert svc.interrupted == []
    await asyncio.to_thread(store.update, engine, row.id, mode="plan")
    await until(lambda: tool_sid in svc.interrupted, 60)
    got = await card_when_done(app, row.id, started["thread"], started["turn"])
    item = got["card"]["items"][0]
    assert item["state"] == "stopped" and item["words"] == A._TOOL_ENDINGS[C.STATUS_PLAN_ON][2], item


def test_a_hosts_level_is_its_build_code_sessions_mode_now(app, repo):
    """The level watch of a council host reads its Build › Code session's
    mode (Ask -> "Ask before every action", Plan -> Plan), never the host's
    own stored level; an ordinary session keeps reading its own."""
    from iron_jarvis.daemon.routes.build import LevelWatch

    engine = app.state.platform.engine
    svc = host_tools(app)
    row = codex_session(app, svc, repo)
    host = H.host_for(engine, row)
    watch = LevelWatch(engine=engine, thread_id=host.id, level="auto", plan=False)
    assert watch.read() == ("auto", False)
    store.update(engine, row.id, mode="edits")
    assert watch.read() == ("accept_edits", False)
    store.update(engine, row.id, mode="ask")
    assert watch.read() == ("always_ask", False)
    assert S._setup(S.get_row(engine, host.id))["approval_mode"] == "auto"
    store.update(engine, row.id, mode="plan")
    assert watch.read()[1] is True
    plain = S.create(engine, str(repo), title="Shop work by hand", setup={"approval_mode": "accept_edits"})
    assert LevelWatch(engine=engine, thread_id=plain.id, level="", plan=False).read() == ("accept_edits", False)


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


# --------------------------------------------------------------------------- #
# review 2: the seats follow the Build › Code session's OWN account
# --------------------------------------------------------------------------- #

#: The fake account manager's accounts (``test_build_accounts_v1368.make_fake``)
#: in two groups. Each vendor's FIRST account (its usual choice) is Personal.
GROUPS = {"Work": ["x-team", "c-spare"], "Personal": ["x-plus", "c-work"]}


def on_account(app, svc: StandInHost, folder: Path, account: str, name: str) -> Any:
    """A Build › Code session on Codex running on ``account``."""
    row = store.create(app.state.platform.engine, harness="codex", folder=str(folder), mode="full",
                       title="Shop work", account=account,
                       account_json=json.dumps({"id": account, "title": name}))
    live = svc._live(row)
    live.log.append(make("user", text=EARLIER, turn="t0"))
    return row


async def test_a_hosted_councils_seats_follow_the_sessions_own_account_never_another_group(
    app, fake, repo, monkeypatch,
):
    """A Codex session on "Codex Team" (the Work group) asks the council with
    Codex, Claude Code and a local model: the Codex seat keeps "Codex Team",
    the Claude Code seat gets the Work group's Claude Code account ("Spare"),
    never a Personal account and never this PC's own login; the Jarvis seat
    and the reviewer are chosen from "Codex Team" too, and the hidden host
    is never given an account of its own."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.daemon.routes import build as R

    await enable(app)
    platform = app.state.platform
    monkeypatch.setattr(platform.config, "account_groups", GROUPS, raising=False)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    row = on_account(app, svc, repo, "x-team", "Codex Team")
    callers: list[tuple[str, str]] = []
    real_check = A.check_target

    def spy_check(platform_, target, **kw):
        callers.append(("model", str(getattr(kw.get("caller_pin"), "profile_id", "") or "")))
        return real_check(platform_, target, **kw)

    real_member = MT.member_account

    def spy_member(platform_, record, caller=None, **kw):
        got = real_member(platform_, record, caller, **kw)
        callers.append((str(getattr(record, "provider", "") or ""),
                        str(getattr(caller, "profile_id", "") or "")))
        return got

    monkeypatch.setattr(A, "check_target", spy_check)
    monkeypatch.setattr(MT, "member_account", spy_member)
    reviewed: list[Any] = []

    async def reviewer(_platform, job):
        reviewed.append(job)
        return C.ReviewResult({}, report="")

    monkeypatch.setattr(C, "REVIEWER", reviewer)

    seats = [{"tool": "codex"}, {"tool": "claude-code"}, {"provider": "ollama", "model": "glm-local"}]
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan", {"task": TASK, "seats": seats})
    assert status == 200, card
    # The start card names the account each tool seat runs on.
    named = {s["label"]: s.get("account_name") for s in card["seats"]}
    assert named == {"Codex": "Codex Team", "Claude Code": "Spare", "glm-local (Ollama)": None}, named
    # Every account choice so far was made from the session's own account.
    assert callers and all(who == "x-team" for _what, who in callers), callers
    host = H._find(platform.engine, row.id)[0]
    assert not S._setup(host).get("account"), "the hidden host is never given an account"

    callers.clear()
    status, started = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/start",
                                 {"plan_id": card["plan_id"]})
    assert status == 200, started
    await card_when_done(app, row.id, host.id, started["turn"])
    # Each tool's session was made on the account the card named.
    assert {c["harness"]: c["account"] for c in svc.created} == {"codex": "x-team", "claude-code": "c-spare"}
    assert callers and all(who == "x-team" for _what, who in callers), callers
    # The reviewer read the passing attempt on an account of the Work group.
    assert card["reviewer"]["cost"] == "plan" and len(reviewed) == 1, (card.get("reviewer"), reviewed)
    assert reviewed[0].pin is not None and reviewed[0].pin.profile_id in GROUPS["Work"], reviewed[0].pin
    assert not S._setup(S.get_row(platform.engine, host.id)).get("account")

    # The host's own model account: chosen from the session's, never stored.
    setup = {**S._setup(host), "provider": "claude-cli"}
    pin, provider = R.turn_account(platform, host.id, setup)
    assert (pin.profile_id, provider) == ("c-spare", "claude-cli")
    pin, provider = R.turn_account(platform, host.id, {**setup, "provider": "codex-cli"})
    assert (pin.profile_id, provider) == ("x-team", "codex-cli")
    assert not S._setup(S.get_row(platform.engine, host.id)).get("account")


async def test_with_several_accounts_off_the_same_tools_seat_keeps_the_sessions_account(app, repo, monkeypatch):
    """Several accounts off, the Codex session on "Codex Team": its Codex
    seat runs on "Codex Team" (the card names it), never this PC's own
    login."""
    wire_models(app, monkeypatch, World({}))
    svc = host_tools(app, SCRIPTS)
    row = on_account(app, svc, repo, "x-team", "Codex Team")
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": [{"tool": "codex"}]})
    assert status == 200, card
    assert [s.get("account_name") for s in card["seats"]] == ["Codex Team"], card["seats"]
    seat = C._PLANS[card["plan_id"]].seats[0]
    assert seat.account == "x-team"


async def test_a_hosted_council_with_no_account_of_the_group_is_refused_never_another_groups(
    app, fake, repo, monkeypatch,
):
    """The Work group has no Claude Code account: the Claude Code seat is
    refused in words, and nothing is made."""
    from iron_jarvis.hosted.handoff import NO_GROUP_ACCOUNT

    await enable(app)
    platform = app.state.platform
    monkeypatch.setattr(platform.config, "account_groups", {"Work": ["x-team"], "Personal": ["x-plus", "c-work"]},
                        raising=False)
    wire_models(app, monkeypatch, World({}))
    svc = host_tools(app, SCRIPTS)
    row = on_account(app, svc, repo, "x-team", "Codex Team")
    status, body = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": [{"tool": "codex"}, {"tool": "claude-code"}]})
    assert status == 409, body
    assert body["detail"] == NO_GROUP_ACCOUNT.format(label="Claude Code", group="Work").rstrip(".") + \
        ". Nothing started."
    assert svc.created == []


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
