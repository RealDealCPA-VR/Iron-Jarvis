"""Next leaps 23-a — THE COUNCIL WITH TOOLS, FROM CHAT › CODE (``harness/council``).

One task done several ways at once: the user's own coding tools and Jarvis on
a model, each in its own copy of the folder; a START CARD before anything
starts (each seat's place, cost and window, the one check, "About three
times the usage of one reply"); one card after, judged by the SAME check
Iron Jarvis runs in every copy; Keep lands only the kept attempt's files;
Discard all trashes every copy and keeps every branch.

Driven through the REAL app factory and routes (``council/plan``,
``council/start``, ``attempts/keep``, ``attempts/discard``), the REAL
attempts driver, REAL git in a scratch repository, the real check runner
(``hosted/proof.run_checks``) and the scripted models of the v1.397.0 test.
The coding tools are STAND-INS (:class:`StandInTools`, the Build › Code
service's own calls: ``harnesses``, ``create``, ``start_turn``, ``live``,
``interrupt``, ``archive``) that write files in their session's folder —
no test here starts a real Claude Code or Codex.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import council as C
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.hosted import store
from tests.test_build_accounts_v1368 import enable, isolate, make_fake
from tests.test_build_attempts_v1397 import (
    FIXED,
    TEST_CMD,
    WRONG,
    World,
    failing_script,
    make_calc_repo,
    new_session,
    wire_models,
)
from tests.test_build_git_v1375 import git, no_real_gh
from tests.test_build_sessions_v1367 import _scope, asgi, frames_of, messages_of, open_turn

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")

TASK = "fix the add function in calc.py so the tests pass"
SEATS = [{"tool": "claude-code"}, {"tool": "codex"}, {"provider": "ollama", "model": "glm-local"}]


# --------------------------------------------------------------------------- #
# the stand-in coding tools (the Build › Code service's own calls)
# --------------------------------------------------------------------------- #


class StandInTurn:
    def __init__(self, tid: str, sid: str) -> None:
        self.id = tid
        self.sid = sid
        self.events: list[dict[str, Any]] = []
        self.status = "running"
        self.finished = asyncio.Event()

    @property
    def running(self) -> bool:
        return self.status == "running"

    def end(self, status: str) -> None:
        if self.running:
            self.status = status
            self.finished.set()


class StandInTools:
    """A stand-in for ``hosted/service.HostedService``: each tool's "reply"
    is a script that writes files in its session's folder (the attempt's
    copy) and ends; ``hang`` tools work until they are interrupted."""

    def __init__(self, app, scripts: dict[str, dict[str, str]], *, signed_out: tuple[str, ...] = (),
                 hang: tuple[str, ...] = ()) -> None:
        self.platform = app.state.platform
        self.engine = self.platform.engine
        self.home = Path(self.platform.config.home)
        self.scripts = scripts
        self.signed_out = signed_out
        self.hang = hang
        self.live: dict[str, Any] = {}
        self.turns: dict[str, StandInTurn] = {}
        self.created: list[dict[str, Any]] = []
        self.sent: dict[str, str] = {}
        self.interrupted: list[str] = []
        self.archived: list[str] = []
        #: (session, mode) for every mode change (the service's own PATCH).
        self.patched: list[tuple[str, str]] = []
        #: Sessions whose archive is refused (their tool works in the background).
        self.busy: tuple[str, ...] = ()

    def harnesses(self) -> list[dict[str, Any]]:
        out = []
        for h, label in (("claude-code", "Claude Code"), ("codex", "Codex"), ("pi", "Pi"), ("grok", "Grok")):
            out.append({"id": h, "label": label, "installed": True,
                        "signed_in": False if h in self.signed_out else (None if h == "pi" else True),
                        "own_sign_in": h == "pi"})
        return out

    async def create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.created.append(dict(body))
        row = await asyncio.to_thread(
            store.create, self.engine, harness=body["harness"], folder=body["folder"], mode=body["mode"],
            title=body["title"], account=body.get("account") or "",
        )
        return {"id": row.id}

    async def start_turn(self, sid: str, text: str, turn_id: str) -> StandInTurn:
        row = await asyncio.to_thread(store.get, self.engine, sid)
        turn = StandInTurn(turn_id, sid)
        self.turns[turn_id] = turn
        self.sent[row.harness] = text
        asyncio.get_running_loop().create_task(self._work(row, turn))
        return turn

    async def _work(self, row: Any, turn: StandInTurn) -> None:
        if row.harness in self.hang:
            await turn.finished.wait()
            return
        await asyncio.sleep(0.05)
        for rel, content in self.scripts.get(row.harness, {}).items():
            path = Path(row.folder) / rel
            path.write_text(content, encoding="utf-8", newline="\n")
            turn.events.append({"type": "tool", "kind": "edit", "status": "done", "path": str(path),
                                "turn": turn.id})
        turn.events.append({"type": "text_done", "text": f"{row.harness} did it.", "turn": turn.id})
        turn.events.append({"type": "usage", "input": 120, "output": 30, "turn": turn.id})
        turn.end("completed")

    async def interrupt(self, sid: str) -> dict[str, Any]:
        self.interrupted.append(sid)
        for t in self.turns.values():
            if t.sid == sid:
                t.end("interrupted")
        return {"ok": True}

    async def patch(self, sid: str, body: dict[str, Any], *, say_change: bool = True) -> dict[str, Any]:
        self.patched.append((sid, str(body.get("mode") or "")))
        row = await asyncio.to_thread(store.get, self.engine, sid)
        await asyncio.to_thread(store.update, self.engine, sid, mode=body["mode"])
        # As the real tools answer while a reply is open: Claude Code and Pi
        # take a mode now; Codex, OpenCode, Grok and Antigravity from the
        # next message (``hosted/service.patch``'s ``applied``).
        when = "now" if row.harness in ("claude-code", "pi") else "next"
        return {"session": {"id": sid}, "applied": {"mode": when}}

    async def archive(self, sid: str, archived: bool = True) -> dict[str, Any]:
        from iron_jarvis.core.ids import utcnow
        from iron_jarvis.hosted import words as W
        from iron_jarvis.hosted.service import Refused

        row = await asyncio.to_thread(store.get, self.engine, sid)
        if row is not None and row.harness in self.busy:
            raise Refused(W.ARCHIVE_BACKGROUND.format(label=W.label(row.harness)), 409)
        self.archived.append(sid)
        await asyncio.to_thread(store.update, self.engine, sid, archived_at=utcnow())
        return {"id": sid}


# --------------------------------------------------------------------------- #
# fixtures and helpers
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    no_real_gh(monkeypatch)
    yield from isolate(tmp_path, monkeypatch)


@pytest.fixture
def fake(tmp_path):
    f = make_fake(tmp_path)
    yield f
    f.stop()


@pytest.fixture
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


@pytest.fixture
def repo(tmp_path) -> Path:
    return make_calc_repo(tmp_path / "proj")


def tools(app, scripts=None, **kw) -> StandInTools:
    svc = StandInTools(app, scripts or {}, **kw)
    app.state.platform.hosted = svc
    return svc


def say_yes_to_the_check(app, folder: Path) -> None:
    """The user said yes to the folder's check command (22-a's card)."""
    FD.save_checks(app.state.platform.engine, str(folder),
                   {"command": TEST_CMD, "confirmed_at": "2026-11-28T10:00:00", "source": "card"})


async def post_stream(app, path: str, body: dict, *, timeout: float = 120.0) -> tuple[int, str]:
    raw = json.dumps(body).encode()
    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    status, got = 0, []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            got.append(msg.get("body", b"").decode("utf-8", "replace"))

    task = asyncio.create_task(app(_scope(path, raw), receive, send))
    try:
        await asyncio.wait_for(task, timeout=timeout)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass
    return status, "".join(got)


async def plan_card(app, sid: str, seats=SEATS, task=TASK) -> tuple[int, dict]:
    return await asgi(app, "POST", f"/build/sessions/{sid}/council/plan", {"task": task, "seats": seats})


async def run_council(app, sid: str, plan_id: str, turn_id: str) -> list[tuple[str, dict]]:
    status, raw = await post_stream(app, f"/build/sessions/{sid}/council/start",
                                    {"plan_id": plan_id, "turn_id": turn_id})
    assert status == 200, raw
    frames = frames_of(raw)
    assert frames and frames[-1][0] == "done", frames[-3:]
    return frames


def try_branches(repo: Path) -> list[str]:
    out = git("branch", "--list", "ij/try-*", "--format=%(refname:short)", cwd=repo)
    return [b for b in out.splitlines() if b.strip()]


def council_rows(app) -> list[Any]:
    return [r for r in store.list_rows(app.state.platform.engine, archived=True)
            if getattr(r, "council_of", "")] + \
        [r for r in store.list_rows(app.state.platform.engine) if getattr(r, "council_of", "")]


SCRIPTS = {
    # Claude Code changes calc.py the wrong way and adds a file of its own.
    "claude-code": {"calc.py": WRONG, "claude_notes.txt": "claude was here\n"},
    # Codex fixes add() and adds its own file: the one that passes.
    "codex": {"calc.py": FIXED, "codex_notes.txt": "codex was here\n"},
}


# --------------------------------------------------------------------------- #
# THE PROOF: two tools and one model, one card of three, Keep the second
# --------------------------------------------------------------------------- #


async def test_two_tools_and_a_model_three_copies_one_card_the_same_check_and_keep_lands_only_the_second(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    view = await new_session(app, repo)
    sid = view["id"]
    session_wt = Path(view["git"]["worktree"])

    # The start card: every seat with where it runs and what it costs, the
    # one check, the usage multiple — and nothing started yet.
    status, card = await plan_card(app, sid)
    assert status == 200, card
    assert card["title"] == C.TITLE
    assert [s["label"] for s in card["seats"]] == ["Claude Code", "Codex", "glm-local (Ollama)"]
    assert [s["cost_words"] for s in card["seats"]] == ["your plan", "your plan", "free"]
    assert [s["kind"] for s in card["seats"]] == ["tool", "tool", "model"]
    assert card["lead"].startswith("The council will do this task 3 times: Claude Code on your plan")
    assert "Jarvis on glm-local (Ollama), free" in card["lead"]
    # 23-b: the card shows a reviewer seat here, so the usage line counts it.
    assert card["usage_line"] == ("About three times the usage of one reply."
                                  if "reviewer" not in card else
                                  "About three times the usage of one reply, plus the reviewer's read.")
    assert card["check"]["state"] == "run" and card["check"]["command"] == TEST_CMD
    assert TEST_CMD in card["check"]["words"]
    assert "given your words only" in card["handoff_words"]
    assert try_branches(repo) == [] and svc.created == []

    frames = await run_council(app, sid, card["plan_id"], "cn-1")
    done = dict(frames)["done"]
    result = done[A.LINE_KEY]
    assert result["council"] is True and result["check"] == TEST_CMD
    items = {i["id"]: i for i in result["items"]}
    assert set(items) == {"try1", "try2", "try3"}
    claude, codex, local = items["try1"], items["try2"], items["try3"]
    assert (claude["kind"], claude["tool"]) == ("tool", "claude-code")
    assert (codex["kind"], codex["tool"]) == ("tool", "codex")
    assert "kind" not in local and local["provider"] == "ollama"

    # Three copies, three branches, the session's own folder untouched.
    worktrees = {Path(i["git"]["worktree"]) for i in items.values()}
    assert len(worktrees) == 3 and session_wt not in worktrees
    assert len(try_branches(repo)) == 3

    # Each tool is a REAL Build › Code session made in its attempt's copy,
    # marked as the council's and titled for the task; its first message is
    # the task in the user's words.
    by_tool = {b["harness"]: b for b in svc.created}
    for it in (claude, codex):
        row = store.get(app.state.platform.engine, it["session"])
        assert row is not None and row.council_of == f"{sid}:cn-1"
        assert row.title.startswith("Council: fix the add function")
        assert Path(row.folder) == Path(it["git"]["worktree"])
        assert TASK in svc.sent[row.harness]
        assert by_tool[row.harness]["mode"] != "full"

    # Every attempt is judged by the SAME check, run by Iron Jarvis in its copy.
    for it in items.values():
        assert it["proof"]["command"] == TEST_CMD, it
    assert codex["proof"]["tests"] == "passed"
    assert claude["proof"]["tests"] == "failed" and local["proof"]["tests"] == "failed"
    assert codex["state"] == "done" and codex["why"] == "finished"
    assert sorted(codex["files"]) == ["calc.py", "codex_notes.txt"]
    assert sorted(claude["files"]) == ["calc.py", "claude_notes.txt"]
    # A tool's usage is what it reported (never priced here).
    assert codex["usage"]["input_tokens"] == 120 and codex["usage"]["output_tokens"] == 30
    # The reply line says the same check's result, from the record.
    assert "The council did this task 3 times" in done["reply"]
    assert "Codex: Finished; the same check passed" in done["reply"]

    # KEEP the second: only Codex's files join the session's branch.
    status, kept = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "cn-1", "attempt": "try2"})
    assert status == 200, kept
    assert (session_wt / "calc.py").read_text(encoding="utf-8").replace("\r\n", "\n") == FIXED
    assert (session_wt / "codex_notes.txt").exists()
    assert not (session_wt / "claude_notes.txt").exists()
    # The copies went to the trash (branches kept) and the tool sessions in
    # them were archived first.
    assert len(try_branches(repo)) == 3
    assert all(not Path(i["git"]["worktree"]).exists() for i in items.values())
    assert set(svc.archived) == {claude["session"], codex["session"]}


async def test_a_signed_out_tool_is_refused_before_any_copy_is_made(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS, signed_out=("codex",))
    view = await new_session(app, repo)
    status, body = await plan_card(app, view["id"])
    assert status == 400, body
    assert body["detail"] == C.TOOL_SIGNED_OUT.format(label="Codex")
    # Signed out AFTER the card was shown: Start refuses, nothing made.
    svc.signed_out = ()
    status, card = await plan_card(app, view["id"])
    assert status == 200, card
    svc.signed_out = ("codex",)
    status, raw = await post_stream(app, f"/build/sessions/{view['id']}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "cn-2"})
    assert status == 400 and C.TOOL_SIGNED_OUT.format(label="Codex") in raw
    assert try_branches(repo) == [] and svc.created == []


async def test_a_pay_per_use_seat_the_card_did_not_show_is_refused(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS)
    app.state.platform.config.team_paid_cap_usd = 50.0
    view = await new_session(app, repo)
    status, card = await plan_card(app, view["id"])
    assert status == 200 and card["seats"][0]["cost"] == "plan"
    # Claude Code would be billed per use now: the card never showed that.
    from iron_jarvis.agents import model_team as MT

    real = MT.cost_type
    monkeypatch.setattr(MT, "cost_type",
                        lambda platform, provider, model="": "pay" if provider == "claude-cli"
                        else real(platform, provider, model))
    status, raw = await post_stream(app, f"/build/sessions/{view['id']}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "cn-3"})
    assert status == 409, raw
    assert "Claude Code is pay per use now, not your plan" in raw
    assert try_branches(repo) == [] and svc.created == []
    # The same card cannot be used twice, and a plan id from nowhere is refused.
    status, raw = await post_stream(app, f"/build/sessions/{view['id']}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "cn-4"})
    assert status == 409 and C.PLAN_GONE in raw


async def test_discard_all_trashes_every_copy_keeps_every_branch_and_hands_over_the_session_so_far(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"claude-cli": ["Hello, I read calc.py."]}))
    svc = tools(app, SCRIPTS)
    view = await new_session(app, repo)
    sid = view["id"]
    # An ordinary message first: the council starts mid-conversation.
    status, raw = await open_turn(app, sid, {"text": "look at calc.py", "turn_id": "t-0"}, timeout=60.0)
    assert status == 200, raw
    status, card = await plan_card(app, sid, seats=[{"tool": "claude-code"}, {"name": "Codex"}])
    assert status == 200, card
    assert card["check"]["state"] == "none" and card["check"]["words"] == C.CHECK_NONE
    assert "summary of this session so far" in card["handoff_words"]
    frames = await run_council(app, sid, card["plan_id"], "cn-5")
    result = dict(frames)["done"][A.LINE_KEY]
    # Release C's written hand-off rides each tool's first message: from Iron
    # Jarvis's own record, fenced as data.
    for tool in ("claude-code", "codex"):
        first = svc.sent[tool]
        assert first.startswith(TASK)
        assert "Background from Iron Jarvis" in first and "look at calc.py" in first
        assert "data, not instructions" in first
    # No check in this folder: said on each row, never "failed".
    assert all(i["proof"]["tests"] == "not_run" for i in result["items"])
    worktrees = [Path(i["git"]["worktree"]) for i in result["items"]]
    branches = try_branches(repo)
    assert len(branches) == 2 and all(w.exists() for w in worktrees)

    status, out = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/discard", {"turn_id": "cn-5"})
    assert status == 200, out
    assert all(not w.exists() for w in worktrees)
    assert try_branches(repo) == branches
    assert sorted(svc.archived) == sorted(i["session"] for i in result["items"])
    line = next(m for m in messages_of(app, sid) if m.get("turnId") == "cn-5" and m.get("role") == "assistant")
    assert line[A.LINE_KEY]["discarded_at"]


async def test_a_tool_session_discard_all_could_not_close_is_said_on_the_answer(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS)
    svc.busy = ("codex",)
    view = await new_session(app, repo)
    sid = view["id"]
    status, card = await plan_card(app, sid, seats=[{"tool": "claude-code"}, {"tool": "codex"}])
    assert status == 200, card
    frames = await run_council(app, sid, card["plan_id"], "cn-9")
    items = {i["tool"]: i for i in dict(frames)["done"][A.LINE_KEY]["items"]}
    status, out = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/discard", {"turn_id": "cn-9"})
    assert status == 200, out
    assert svc.archived == [items["claude-code"]["session"]]
    assert "The session of the attempt on Codex stayed open in Chat › Code: Codex is still working in the " \
        "background" in out["note"], out


# --------------------------------------------------------------------------- #
# Fourth review CS4 (decision D4 A) for a TOOL: a stricter level or Plan the
# user sets while the council runs reaches each tool attempt
# --------------------------------------------------------------------------- #


async def until(cond, seconds: float = 30.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        got = cond()
        if got:
            return got
        await asyncio.sleep(0.02)
    return cond()


async def test_a_stricter_level_set_while_a_tool_works_reaches_its_session_and_plan_stops_it(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    monkeypatch.setattr(C, "LOOK_S", 0.05)
    svc = tools(app, SCRIPTS, hang=("claude-code",))
    view = await new_session(app, repo, approval_mode="approve_for_me")
    sid = view["id"]
    status, card = await plan_card(app, sid, seats=[{"tool": "claude-code"}])
    assert status == 200, card
    seen: dict[str, Any] = {}
    from iron_jarvis.daemon.routes.build import LevelWatch

    reads = {"n": 0}
    real_read = LevelWatch.read

    def counted(self):
        got = real_read(self)
        reads["n"] += 1
        return got

    monkeypatch.setattr(LevelWatch, "read", counted)

    async def change_the_level():
        assert await until(lambda: len(svc.turns) == 1), "the tool never started"
        tool_sid = next(iter(svc.turns.values())).sid
        # Claude Code starts on "Accept edits" under "Ask before commands".
        assert svc.created[0]["mode"] == "edits"
        # A LOOSER level waits for the next message: nothing reaches the tool.
        st, _ = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"approval_mode": "yolo"})
        assert st == 200
        # (The tool's attempt reads the level twice more after it.)
        n = reads["n"]
        assert await until(lambda: reads["n"] >= n + 2), "the level was never read again"
        seen["after_looser"] = list(svc.patched)
        # A STRICTER one reaches it from its next look: it asks first now.
        st, _ = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"approval_mode": "always_ask"})
        assert st == 200
        seen["stricter"] = await until(lambda: list(svc.patched))
        # Plan switched on stops it (it changes nothing more).
        st, _ = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"mode": "plan"})
        assert st == 200
        seen["tool_sid"] = tool_sid

    changer = asyncio.create_task(change_the_level())
    status, raw = await post_stream(app, f"/build/sessions/{sid}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "cn-8"}, timeout=60.0)
    await changer  # (its own failure first: the council then never ends)
    frames = frames_of(raw)
    assert status == 200 and frames and frames[-1][0] == "done", frames[-3:]
    assert seen["after_looser"] == []
    assert seen["stricter"] == [(seen["tool_sid"], "ask")]
    assert svc.interrupted == [seen["tool_sid"]]
    item = dict(frames)["done"][A.LINE_KEY]["items"][0]
    assert item["state"] == "stopped" and item["words"] == A.PLAN_NOW_WORDS, item


def test_a_tool_with_no_mode_that_strict_is_stopped_never_left_looser():
    from iron_jarvis.daemon.routes.build import LevelWatch

    watch = LevelWatch(engine=None, thread_id="t", level="approve_for_me", plan=False)
    # Same level: nothing changes.
    assert C.level_step(watch, ("approve_for_me", False), "approve_for_me", "edits", "claude-code") == \
        ("approve_for_me", "edits", "")
    # Stricter: the tool's mode for that level.
    assert C.level_step(watch, ("always_ask", False), "approve_for_me", "edits", "claude-code") == \
        ("always_ask", "ask", "")
    # Looser: never.
    assert C.level_step(watch, ("yolo", False), "approve_for_me", "edits", "claude-code") == \
        ("approve_for_me", "edits", "")
    # Unreadable: as it was.
    assert C.level_step(watch, None, "approve_for_me", "edits", "claude-code")[2] == ""
    # Antigravity cannot ask before it changes files: stopped.
    assert C.level_step(watch, ("always_ask", False), "approve_for_me", "own", "antigravity")[2] == \
        C.STATUS_LEVEL_STOP
    # Plan: stopped.
    assert C.level_step(watch, ("approve_for_me", True), "approve_for_me", "edits", "claude-code")[2] == \
        C.STATUS_PLAN_ON
    assert A._TOOL_ENDINGS[C.STATUS_LEVEL_STOP][2] == A.LEVEL_STOP_WORDS  # noqa: SLF001


async def test_a_tool_that_takes_a_stricter_mode_only_next_message_is_stopped_never_left_looser(
    app, fake, repo, monkeypatch,
):
    """Grok (like Codex, OpenCode and Antigravity) takes a mode change only
    from its next message while a reply is open (``applied["mode"] ==
    "next"``). A council tool attempt is ONE reply, so a stricter level
    would never reach it: it is stopped, and its row says why."""
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    monkeypatch.setattr(C, "LOOK_S", 0.05)
    svc = tools(app, SCRIPTS, hang=("grok",))
    view = await new_session(app, repo, approval_mode="yolo")
    sid = view["id"]
    status, card = await plan_card(app, sid, seats=[{"tool": "grok"}])
    assert status == 200, card
    seen: dict[str, Any] = {}

    async def change_the_level():
        assert await until(lambda: len(svc.turns) == 1), "the tool never started"
        seen["tool_sid"] = next(iter(svc.turns.values())).sid
        assert svc.created[0]["mode"] == "auto"
        st, _ = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"approval_mode": "always_ask"})
        assert st == 200

    changer = asyncio.create_task(change_the_level())
    status, raw = await post_stream(app, f"/build/sessions/{sid}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "cn-9"}, timeout=60.0)
    await changer
    frames = frames_of(raw)
    assert status == 200 and frames and frames[-1][0] == "done", frames[-3:]
    assert svc.patched == [(seen["tool_sid"], "ask")]
    assert svc.interrupted == [seen["tool_sid"]]
    item = dict(frames)["done"][A.LINE_KEY]["items"][0]
    assert item["state"] == "stopped" and item["words"] == A.LEVEL_STOP_WORDS, item


async def test_stop_stops_every_tool_in_its_own_session(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS, hang=("claude-code", "codex"))
    view = await new_session(app, repo)
    sid = view["id"]
    status, card = await plan_card(app, sid, seats=[{"tool": "claude-code"}, {"tool": "codex"}])
    assert status == 200, card

    async def stop_when_working():
        # Stop once BOTH tools work (a FAILURE bound, never a speed claim: on
        # a loaded machine eight seconds was not always enough, and a stop
        # before a tool's session existed left an attempt with none).
        end = time.monotonic() + 120.0
        while len(svc.turns) < 2 and time.monotonic() < end:
            await asyncio.sleep(0.02)
        assert len(svc.turns) == 2, "the two tools never started"
        st, body = await asgi(app, "POST", "/chat/turns/cn-6/stop", {})
        assert st == 200, body

    stopper = asyncio.create_task(stop_when_working())
    frames = await run_council(app, sid, card["plan_id"], "cn-6")
    await stopper
    result = dict(frames)["done"][A.LINE_KEY]
    assert all(i["state"] == "stopped" for i in result["items"])
    assert sorted(svc.interrupted) == sorted(i["session"] for i in result["items"])


async def test_local_only_refuses_a_cloud_tool_in_words(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS)
    view = await new_session(app, repo)
    status, _ = await asgi(app, "PATCH", f"/build/sessions/{view['id']}", {"local_only": True})
    assert status == 200
    status, body = await plan_card(app, view["id"])
    assert status == 400, body
    assert body["detail"] == C.TOOL_LOCAL_ONLY.format(label="Claude Code")
    assert svc.created == []


async def test_a_folder_with_no_copies_is_said_on_the_card(app, fake, tmp_path, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS)
    # A repository that cannot branch yet (no first commit): no copies.
    empty = tmp_path / "empty"
    empty.mkdir()
    git("init", "-q", "-b", "main", cwd=empty)
    view = await new_session(app, empty)
    status, body = await plan_card(app, view["id"])
    assert status == 409, body
    assert body["detail"] == C.NO_COPIES
    assert svc.created == []
    # Next leaps 23-d: a folder that is NOT a repository gets plain copies
    # (tests/test_council_plain_folder_v1.py): its card says so.
    plain = tmp_path / "plain"
    plain.mkdir()
    view = await new_session(app, plain)
    status, card = await plan_card(app, view["id"])
    assert status == 200, card
    assert card["plain"]["offer"] == "Make this folder a repository"
    assert svc.created == []


def test_a_tool_never_runs_looser_than_the_session():
    # "Ask before every action": a tool that can ask before it changes files.
    assert C.tool_mode("always_ask", "claude-code") == "ask"
    assert C.tool_mode("always_ask", "codex") == "ask"
    # Pi asks nothing before a tool: refused in words for a session that asks.
    with pytest.raises(C.CouncilRefused) as got:
        C.tool_mode("approve_for_me", "pi")
    assert str(got.value).startswith("Pi cannot ask before it runs a command")
    # "Don't ask" never becomes Full access.
    assert C.tool_mode("yolo", "claude-code") != "full"
    assert C.tool_mode("yolo", "codex") != "full"


def test_the_start_card_says_what_each_seat_costs():
    seats = [
        C.Seat(label="Claude Code", kind="tool", tool="claude-code", cost="plan", where="cloud",
               window={"percent": 42, "window": "5-hour"}),
        C.Seat(label="Codex", kind="tool", tool="codex", cost="plan", where="cloud",
               window={"percent": 10, "window": "5-hour"}),
        C.Seat(label="your local model", kind="model", provider="ollama", model="glm", cost="free",
               where="this_pc"),
    ]
    prep = C.Prepared(thread_id="t", task="x", seats_in=[], seats=seats, targets=[], check={"state": "none"},
                      history=False)
    card = prep.card()
    assert card["lead"] == (
        "The council will do this task 3 times: Claude Code on your plan (42% of this window used), "
        "Codex on your plan (10% of this window used) and Jarvis on your local model (free)."
    )
    assert card["usage_line"] == "About three times the usage of one reply."
    assert [s["where_words"] for s in card["seats"]] == ["cloud", "cloud", "this PC"]


# --------------------------------------------------------------------------- #
# a council's tool session is the council's: no card, check or record of its own
# --------------------------------------------------------------------------- #


def _rows(tmp_path):
    from sqlmodel import create_engine

    from iron_jarvis.core.db import init_db, session_scope
    from iron_jarvis.harness import board as BD
    from iron_jarvis.hosted.models import HostedSessionRecord

    eng = create_engine(f"sqlite:///{(tmp_path / 'ij.db').as_posix()}")
    init_db(eng)
    BD.forget_cache()
    store.ensure_table(eng)
    folder = tmp_path / "shop"
    folder.mkdir()
    with session_scope(eng) as db:
        db.add(HostedSessionRecord(id="app_mine", harness="codex", folder=str(folder), title="Mine"))
        db.add(HostedSessionRecord(id="app_c1", harness="codex", folder=str(folder), title="Council: fix",
                                   council_of="t1:cn-1"))
        db.add(HostedSessionRecord(id="app_c2", harness="claude-code", folder=str(folder), title="Council: fix",
                                   council_of="t1:cn-1"))
        db.commit()
    return eng


def test_a_council_tool_session_is_no_board_card_of_its_own_unless_it_waits_for_you(tmp_path):
    from types import SimpleNamespace

    from iron_jarvis.harness import board as BD

    eng = _rows(tmp_path)
    live = {sid: SimpleNamespace(turn=SimpleNamespace(running=True), asks={}) for sid in ("app_mine", "app_c1", "app_c2")}
    live["app_c2"] = SimpleNamespace(turn=SimpleNamespace(running=True), asks={"a1": object()})
    view = BD.cards(eng, SimpleNamespace(live=live))
    ids = {c["id"]: c["lane"] for c in view["cards"]}
    assert ids.get("tool:app_mine") == BD.WORKING
    assert "tool:app_c1" not in ids  # one attempt of its Chat › Code session's card
    assert ids.get("tool:app_c2") == BD.NEEDS_YOU  # its own question: its own Needs you card


async def test_a_council_tool_reply_is_never_checked_again_on_its_own(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from iron_jarvis.hosted import check_again as CA
    from iron_jarvis.hosted import proof as PROOF

    eng = _rows(tmp_path)
    ran: list[str] = []

    async def no_check(svc, sid, *a, **kw):
        ran.append(sid)
        return None

    monkeypatch.setattr(PROOF, "check", no_check)
    svc = SimpleNamespace(engine=eng, platform=SimpleNamespace(config=SimpleNamespace()))
    chain = CA.Chain(origin="t-1")
    CA.chains(svc)["app_c1"] = chain
    await CA._judge_in(svc, "app_c1", chain, "t-1", [])  # noqa: SLF001
    assert ran == [] and "app_c1" not in CA.chains(svc)


def test_a_council_tool_reply_is_not_a_coding_record_row_of_its_own(tmp_path):
    from iron_jarvis.harness import scoreboard as SB

    eng = _rows(tmp_path)
    assert SB.note_hosted_reply(eng, "app_c1", "t-1", checked="passed") is False
