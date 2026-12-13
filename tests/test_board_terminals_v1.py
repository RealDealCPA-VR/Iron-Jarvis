"""24-c (R5.16): terminals on the board (``harness/board``).

A coding tool the user runs in a Build terminal (Claude Code, Codex, any tool
the Launch catalog names) is a card of the board's Coding view, worked out
from the terminal's own ``agent_state`` (``terminals/agent_state.classify``)
by the board's ONE rule (``board.lane_of``):

* working -> Working ("Working on a reply.");
* blocked (a question or approval on screen) -> Needs you ("Waiting for your
  answer.");
* unknown -> Working with "Can't tell what it is doing." — NEVER Ready to
  review or Merged: a state Iron Jarvis cannot read does not prove the work
  ended (``agent_state.py``'s own rule);
* quiet at its prompt -> on the board only when 22-d's paced folder read says
  its folder changed (Ready to review, with "Check this folder" on the card)
  or 22-d's check of it stands (passed: Ready to review; failed: Needs you);
* an account limit on screen -> Needs you.

A plain shell, a closed terminal, a sign-in terminal, a terminal whose tool
went back to the shell's own prompt (whatever its last screen read), a
terminal reopened by a restart whose tool was not started again from the app,
a terminal a set-up press opened (a model download, an installer, an app's or
a coding tool's Sign in) until a tool is started there from the app, a chat
with a model (Ollama, llm), and Creative Studio's terminal are no card. A terminal is never carried on
tonight and never merged from the board; a paired phone never sees one.

What stays open is pinned too: after a tool exits, a long command in the same
terminal, or a shell prompt Iron Jarvis does not recognise, keeps the card in
Working with "Can't tell what it is doing." until the prompt is back (or the
terminal closes), and a shell whose recent output names a tool reads the same
while a command runs in it. A session resumed BY HAND in a terminal is its
one card only while the id it was resumed with is in the terminal's recent
output (Codex, Pi, OpenCode, Grok, Antigravity), and Claude Code resumed by
hand or ``codex resume --last`` is two cards, exactly as Build › Code's own
refusal reads them.

Terminals are real ``TerminalSession`` objects on the in-process
``FakeBackend`` (never a real shell or coding tool, ``docs/rules/ci.md``), fed
recorded tails through the session's own ``_ingest``; the folders are real git
repositories; the one check runs a REAL command through ``core/procs``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlmodel import create_engine

from iron_jarvis.core.db import init_db
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.phone import context as PC
from iron_jarvis.terminals import TerminalManager
from iron_jarvis.terminals import folder_check as FC
from iron_jarvis.terminals.backend import FakeBackend
from iron_jarvis.terminals.handoff import _prompt_kind

from ._build_app_helpers_v1409 import client, until

#: A FAILURE bound for a wait on a real check run, never a speed claim.
WAIT_S = 120.0

#: Recorded tails (``tests/test_build_panes_v1217.py``'s captures, as 22-d's
#: tests use them).
WORKING = "Thinking…\n· Editing src/app.py…\n  esc to interrupt\n"
IDLE = "Updated src/app.py and added test_new.py.\nAll set — the tests pass.\n> "
BLOCKED = "Edit src/app.py?\n  1. Yes\n  2. No\n"
UNKNOWN = "compiled 3 modules\nwrote build/out.js\nsize 12 kB\ngzip 4 kB\n"
#: Claude Code's account limit line (``terminals/limit_state``'s capture).
LIMIT = "You've hit your session limit · resets 3:45pm (America/New_York)\n"
#: Claude Code's welcome box: its name (what sniffing reads) and its own box
#: lines (what ``pane_exited`` reads as Claude Code still drawing).
BANNER = "╭──────────────────────────╮\n│ ✻ Welcome to Claude Code! │\n╰──────────────────────────╯\n"
#: A working line that is not Claude Code's own screen furniture.
SPINNER = "⠋ Running the tests\n"

FAILING_CHECK = (
    "import sys\n"
    "print('F')\n"
    "print('=========================== 1 failed in 0.01s ===========================')\n"
    "sys.exit(1)\n"
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No real shells, a clock the test moves, and no state between tests."""
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", lambda: FakeBackend())
    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(FC, "_now", lambda: clock.t)
    FC.reset()
    BD.forget_cache()
    yield clock
    FC.reset()


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'ij.db').as_posix()}")
    init_db(eng)
    return eng


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=T", *args], cwd=folder,
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    git(folder, "init", "-q")
    (folder / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "start")
    return folder


def terminal(folder: Path, cli: "str | None" = "claude", manager: "TerminalManager | None" = None):
    m = manager or TerminalManager()
    return m, m.create(cwd=str(folder), backend=FakeBackend(), agent_cli=cli)


def feed(session, text: str) -> None:
    session._ingest(text.encode("utf-8"))


def change(folder: Path) -> None:
    (folder / "app.py").write_text("x = 2\n", encoding="utf-8")
    (folder / "test_new.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")


def terminal_cards(view: dict) -> list[dict]:
    return [c for c in view["cards"] if c["kind"] == BD.KIND_TERMINAL]


def same_folder(a: str, b: "str | Path") -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def shell_prompt(session) -> str:
    """The terminal's own shell prompt, as ``terminals/handoff`` reads it."""
    return {"powershell": "PS C:\\work> ", "cmd": "C:\\work>", "posix": "user@host:~/work$ "}[
        _prompt_kind(session.shell)]


# --------------------------------------------------------------------------- #
# The ONE rule, from a terminal's state (pure)
# --------------------------------------------------------------------------- #
PASSED = {"state": "done", "tests": "passed", "line": "Checked by Iron Jarvis: 2 tests ran, 2 passed."}
FAILED = {"state": "done", "tests": "failed", "line": "Checked by Iron Jarvis: 1 test ran, 0 passed."}
NOT_RUN = {"state": "done", "tests": "not_run", "line": "Not checked: no test command."}
ASK = {"state": "ask", "command": "npm test", "line": "Run `npm test` in this folder?"}
CHECKING = {"state": "checking", "command": "npm test", "line": "Iron Jarvis is checking this folder."}
OFFER = {"offer": True}


@pytest.mark.parametrize(("state", "check", "limit", "lane", "why"), [
    ("working", None, False, BD.WORKING, BD.W_RUNNING),
    ("blocked", None, False, BD.NEEDS_YOU, BD.W_ASKING),
    ("unknown", None, False, BD.WORKING, BD.W_CANT_TELL),
    ("idle", None, False, "", ""),
    ("done", None, False, "", ""),
    ("idle", OFFER, False, BD.READY, BD.W_TERM_UNCHECKED),
    ("done", OFFER, False, BD.READY, BD.W_TERM_UNCHECKED),
    ("idle", PASSED, False, BD.READY, BD.W_TERM_PASSED),
    ("idle", FAILED, False, BD.NEEDS_YOU, BD.W_TESTS_FAILED),
    ("idle", NOT_RUN, False, BD.READY, BD.W_TERM_UNCHECKED),
    ("idle", ASK, False, BD.READY, BD.W_TERM_UNCHECKED),
    ("idle", CHECKING, False, BD.WORKING, BD.W_CHECKING),
    ("working", PASSED, False, BD.WORKING, BD.W_RUNNING),
    ("blocked", PASSED, False, BD.NEEDS_YOU, BD.W_ASKING),
    ("unknown", CHECKING, False, BD.WORKING, BD.W_CHECKING),
    # An account limit on screen: the user is next, unless the tool is
    # visibly working or asking.
    ("unknown", None, True, BD.NEEDS_YOU, BD.W_LIMIT),
    ("idle", None, True, BD.NEEDS_YOU, BD.W_LIMIT),
    ("idle", PASSED, True, BD.NEEDS_YOU, BD.W_LIMIT),
    ("working", None, True, BD.WORKING, BD.W_RUNNING),
    ("blocked", None, True, BD.NEEDS_YOU, BD.W_ASKING),
])
def test_each_terminal_state_lands_in_its_lane(state, check, limit, lane, why):
    facts = BD.terminal_facts(state, limit=limit, check=check)
    got = BD.lane_of(facts)
    assert got == lane
    assert BD.why_of(facts, got) == why


@pytest.mark.parametrize("state", ["unknown", "", "something new"])
@pytest.mark.parametrize("check", [None, OFFER, ASK, CHECKING, PASSED, FAILED, NOT_RUN,
                                   {"state": "done", "tests": "none", "line": "x"},
                                   {"state": "done", "tests": "off", "line": "x"}])
@pytest.mark.parametrize("limit", [False, True])
def test_a_state_iron_jarvis_cannot_read_never_lands_in_ready_to_review_or_merged(state, check, limit):
    """It never says finished from a guess: an unreadable terminal is Working
    (or Needs you for a limit on screen), whatever its folder's check says."""
    facts = BD.terminal_facts(state, limit=limit, check=check)
    lane = BD.lane_of(facts)
    assert lane not in (BD.READY, BD.MERGED, "")
    assert lane in (BD.WORKING, BD.NEEDS_YOU)
    # Its changes are never "to review": only a tool quiet at its prompt's are.
    assert facts["unsettled"] is False


ALL_CHECKS = [None, OFFER, ASK, CHECKING, PASSED, FAILED, NOT_RUN]


@pytest.mark.parametrize("state", ["working", "blocked", "idle", "done", "unknown", "", "something new"])
def test_a_terminal_is_never_merged_and_quiet_with_nothing_changed_is_no_card(state):
    """No state, check or limit puts a terminal in Merged: Iron Jarvis merges
    nothing a terminal's tool did. Quiet at its prompt with nothing offered
    and no check standing, it is no card unless a limit is on screen."""
    for check in ALL_CHECKS:
        for limit in (False, True):
            facts = BD.terminal_facts(state, limit=limit, check=check)
            lane = BD.lane_of(facts)
            assert lane != BD.MERGED and not facts.get("merged_at"), (state, check, limit)
    if state in BD.TERMINAL_QUIET:
        assert BD.lane_of(BD.terminal_facts(state)) == ""
        assert BD.lane_of(BD.terminal_facts(state, limit=True)) == BD.NEEDS_YOU


def test_a_terminal_card_is_never_carried_on_tonight_merged_or_stopped_from_the_board():
    for lane in BD.LANES:
        acts = BD.acts_of(BD.KIND_TERMINAL, lane)
        assert acts == {"tonight": False, "merge": False, "stop": ""}


# --------------------------------------------------------------------------- #
# Through the board's read, with real terminals
# --------------------------------------------------------------------------- #
def test_a_terminal_waiting_on_a_question_shows_in_needs_you(engine, repo):
    """The phase's "done when"."""
    m, s = terminal(repo)
    feed(s, WORKING)
    feed(s, BLOCKED)
    assert s.activity().state.value == "blocked"
    view = BD.cards(engine, None, terminals=m)
    [card] = terminal_cards(view)
    assert card["lane"] == BD.NEEDS_YOU and card["why"] == BD.W_ASKING
    assert card["id"] == f"terminal:{s.id}" and card["terminal_id"] == s.id
    assert card["tool"] == "claude" and card["tool_name"] == "Claude Code"
    assert card["title"] == "Claude Code"
    assert same_folder(card["folder"], repo) and card["folder_name"] == "work"
    assert card["branch"] == "" and card["pr"] is None and card["check"] == ""
    assert (card["tonight"], card["merge"], card["stop"]) == (False, False, "")
    assert view["counts"][BD.NEEDS_YOU] == 1
    # The terminal's own name is its title.
    s.pane_name = "Claude Code · fix the cart"
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert card["title"] == "Claude Code · fix the cart"


def test_a_working_terminal_is_working_and_one_that_cannot_be_read_says_so(engine, repo):
    m, s = terminal(repo)
    feed(s, WORKING)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_RUNNING)

    feed(s, "\n" * 30 + UNKNOWN)
    assert s.activity().state.value == "unknown"
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CANT_TELL)
    assert card["why"] == "Can't tell what it is doing."


def test_a_codex_terminal_names_its_tool(engine, repo):
    m, s = terminal(repo, cli="codex")
    feed(s, WORKING)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["tool"], card["tool_name"], card["lane"]) == ("codex", "Codex", BD.WORKING)


def test_a_quiet_terminal_is_a_card_only_when_its_folder_changed(engine, repo, _clean):
    m, s = terminal(repo)
    feed(s, WORKING)
    BD.cards(engine, None, terminals=m)  # the first look takes the folder's state
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == [], "quiet, nothing changed: no card"

    feed(s, "\n" + WORKING)
    change(repo)
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.READY, BD.W_TERM_UNCHECKED)
    # 22-d's "Check this folder" is on the card: the same offer the
    # terminal's header reads.
    assert card["term_check"] == {"offer": True}
    assert FC.state_of(s.id) == {"offer": True}


def test_reading_the_board_reads_the_folder_at_the_terminals_own_pace(engine, repo, _clean, monkeypatch):
    """The board drives 22-d's paced read (``row_for``): one git read per
    terminal at most every READ_EVERY_S, none while nothing printed, and
    never a check started."""
    calls: list[str] = []
    real = FC.snapshot

    def counted(folder):
        calls.append(folder)
        return real(folder)

    monkeypatch.setattr(FC, "snapshot", counted)

    async def never(*a, **k):  # pragma: no cover — reading never presses
        raise AssertionError("the board started a check")

    monkeypatch.setattr(FC, "press", never)
    m, s = terminal(repo)
    feed(s, WORKING)
    BD.cards(engine, None, terminals=m)
    assert len(calls) == 1  # the first look
    change(repo)
    feed(s, IDLE)
    for _ in range(3):
        BD.cards(engine, None, terminals=m)
    assert len(calls) == 1, "within READ_EVERY_S of the last look: no git read"
    _clean.t += FC.READ_EVERY_S + 1
    for _ in range(3):
        BD.cards(engine, None, terminals=m)
    assert len(calls) == 2, "one look after the pace, then none while nothing printed"
    _clean.t += FC.READ_EVERY_S + 1
    BD.cards(engine, None, terminals=m)
    assert len(calls) == 2
    view = FC.state_of(s.id) or {}
    assert view.get("state") != "checking"


def test_a_limit_on_screen_is_needs_you(engine, repo):
    m, s = terminal(repo)
    feed(s, "\n" * 30 + LIMIT)
    assert s.limit_info() is not None
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.NEEDS_YOU, BD.W_LIMIT)


def test_a_plain_shell_a_closed_terminal_and_a_sign_in_terminal_are_no_card(engine, repo):
    m = TerminalManager()
    _m, shell = terminal(repo, cli=None, manager=m)
    feed(shell, "PS C:\\work> dir\napp.py\n")
    assert shell.activity().cli is None
    _m, closed = terminal(repo, manager=m)
    feed(closed, BLOCKED)
    m.kill(closed.id)
    assert m.get(closed.id) is not None and not closed.alive  # kept a while, closed
    _m, signin = terminal(repo, manager=m)
    signin.signin_for = "anthropic"
    feed(signin, BLOCKED)
    _m, live = terminal(repo, manager=m)
    feed(live, BLOCKED)
    assert [c["terminal_id"] for c in terminal_cards(BD.cards(engine, None, terminals=m))] == [live.id]


def test_a_tool_that_went_back_to_the_shell_prompt_is_no_card(engine, repo):
    """The Launch catalog's tool exited (Build's "Open in Code view"
    reading): the terminal is a shell again, so nothing is said about it."""
    m, s = terminal(repo)
    feed(s, WORKING)
    # The tool's own last lines scroll away, then the shell's prompt is back.
    feed(s, UNKNOWN + UNKNOWN + "Bye!\n" + shell_prompt(s))
    assert s.activity().state.value == "unknown"
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []
    # The same tail without the prompt (the tool still drawing): Can't tell.
    _m, still = terminal(repo, manager=m)
    feed(still, WORKING)
    feed(still, UNKNOWN + UNKNOWN + "Bye!\n")
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["terminal_id"], card["why"]) == (still.id, BD.W_CANT_TELL)
    m.kill(still.id)
    # Started again and working: a card again.
    feed(s, "claude\n" + WORKING)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert card["lane"] == BD.WORKING


@pytest.mark.parametrize("last", [BLOCKED, SPINNER, LIMIT], ids=["question", "working", "limit"])
def test_a_tool_that_exited_is_no_card_whatever_its_last_screen_read(engine, repo, last):
    """The tool's last screen stays in the terminal after it exits. Once the
    shell's own prompt is the last line, that screen is not the tool: no
    card, even when it still reads as a question, as work or as a limit."""
    m, s = terminal(repo)
    feed(s, "\n" * 30 + last)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert card["lane"] in (BD.NEEDS_YOU, BD.WORKING)
    feed(s, shell_prompt(s))
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []


def test_a_long_command_after_a_tool_exited_reads_cant_tell_until_the_prompt_is_back(engine, repo):
    """LEFT OPEN, pinned: Iron Jarvis knows a tool exited only by the shell's
    prompt on the last line. A dev server started after it keeps the card
    under the tool's name, in Working with "Can't tell what it is doing."
    (never Ready to review), until the prompt is back."""
    m, s = terminal(repo)
    feed(s, WORKING)
    feed(s, UNKNOWN + UNKNOWN + "Bye!\n" + shell_prompt(s))
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []
    feed(s, "npm run dev\n" + UNKNOWN)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"], card["tool_name"]) == (BD.WORKING, BD.W_CANT_TELL, "Claude Code")
    feed(s, "^C\n" + shell_prompt(s))
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []


def test_a_long_command_right_after_a_tool_asked_can_still_read_its_question(engine, repo):
    """LEFT OPEN, pinned: right after the tool exits, a command's first lines
    leave its question in ``agent_state``'s window, so the card reads
    "Waiting for your answer." until the question scrolls out, then "Can't
    tell". Never Ready to review."""
    m, s = terminal(repo)
    feed(s, "\n" * 30 + BLOCKED)
    feed(s, shell_prompt(s))
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []
    feed(s, "npm run dev\nready on port 3000\n")
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.NEEDS_YOU, BD.W_ASKING)
    feed(s, UNKNOWN + UNKNOWN)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CANT_TELL)


def test_an_exited_tool_under_a_prompt_iron_jarvis_does_not_recognise_stays_cant_tell(engine, repo):
    """LEFT OPEN, pinned: a shell prompt ``handoff.at_shell_prompt`` does not
    know keeps the card in Working, "Can't tell", until the terminal closes."""
    m, s = terminal(repo)
    feed(s, WORKING)
    feed(s, UNKNOWN + UNKNOWN + "Bye!\nλ ")
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CANT_TELL)
    m.kill(s.id)
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []


def test_a_shell_whose_output_names_a_tool_reads_cant_tell_while_a_command_runs(engine, repo):
    """LEFT OPEN, pinned: a terminal nobody launched a tool in whose recent
    output names one (``agent_state`` sniffs the scrollback, as Build's own
    header does) is no card at its prompt, and Working with "Can't tell"
    under that tool's name while a command runs in it."""
    m, s = terminal(repo, cli=None)
    feed(s, shell_prompt(s) + "type notes.txt\nAsk codex to tidy this.\n" + shell_prompt(s))
    assert s.activity().cli == "codex"
    assert terminal_cards(BD.cards(engine, None, terminals=m)) == []
    feed(s, "npm run dev\n" + UNKNOWN)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["lane"], card["why"], card["tool_name"]) == (BD.WORKING, BD.W_CANT_TELL, "Codex")


def test_the_terminals_own_text_never_reaches_the_card_or_chat(engine, repo):
    """The card's words are the board's own: the pane's text (its question,
    the line ``agent_state`` read) is never on the card or in chat."""
    m, s = terminal(repo)
    feed(s, "Overwrite blue_heron_9431.txt?\n  1. Yes\n  2. No\n")
    assert "blue_heron_9431" in (s.activity().line or "") + s.output_tail()
    view = BD.cards(engine, None, terminals=m)
    [card] = terminal_cards(view)
    assert card["lane"] == BD.NEEDS_YOU
    assert "blue_heron_9431" not in json.dumps(view)
    assert "blue_heron_9431" not in BD.words(view)


def test_the_folder_filter_keeps_a_terminals_card_and_more_terminals_than_the_bound_say_so(
        engine, repo, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    m = TerminalManager()
    _m, here = terminal(repo, manager=m)
    feed(here, WORKING)
    _m, there = terminal(other, manager=m)
    feed(there, WORKING)
    got = BD.cards(engine, None, folder=str(repo), terminals=m)
    assert [c["terminal_id"] for c in terminal_cards(got)] == [here.id]
    assert got["truncated"] is False

    monkeypatch.setattr(BD, "MAX_PER_KIND", 1)
    # Newest first: the bound keeps the terminal opened last.
    from datetime import timedelta

    for newest in (here, there):
        older = there if newest is here else here
        newest.created_at = older.created_at + timedelta(seconds=5)
        got = BD.cards(engine, None, terminals=m)
        assert [c["terminal_id"] for c in terminal_cards(got)] == [newest.id] and got["truncated"] is True


def test_one_terminal_that_cannot_be_read_never_empties_the_board(engine, repo, monkeypatch):
    m = TerminalManager()
    _m, bad = terminal(repo, manager=m)
    _m, good = terminal(repo, manager=m)
    feed(good, BLOCKED)
    feed(bad, BLOCKED)

    def broken(*a, **k):
        raise RuntimeError("cannot read")

    monkeypatch.setattr(bad, "activity", broken)
    assert [c["terminal_id"] for c in terminal_cards(BD.cards(engine, None, terminals=m))] == [good.id]


def test_chat_says_a_terminals_card_by_lane_and_never_offers_it_for_tonight(engine, repo):
    m, s = terminal(repo)
    feed(s, BLOCKED)
    view = BD.cards(engine, None, terminals=m)
    said = BD.words(view)
    assert "Needs you 1" in said
    assert "\"Claude Code\" (work): Waiting for your answer" in said
    assert "Can go on Tonight's list" not in said


# --------------------------------------------------------------------------- #
# Through the real app: the route, a real check, the doors, the phone
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(tmp_path, monkeypatch):
    # Its own account manager's folder, never the PC's (``docs/rules/ci.md``).
    monkeypatch.setenv("IRON_PROXY_DATA_DIR", str(tmp_path / "ipd"))
    monkeypatch.setenv("IRONJARVIS_IRON_PROXY_BUNDLE", str(tmp_path / "no-bundle.mjs"))
    monkeypatch.delenv("IRONJARVIS_IRON_PROXY_NODE", raising=False)
    return create_app(str(tmp_path / "home"))


async def open_terminal(c, folder: Path) -> str:
    r = await c.post("/terminals", json={"cwd": str(folder), "agent_cli": "claude"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def board(c, **params) -> httpx.Response:
    r = await c.get("/board/coding", params=params)
    assert r.status_code == 200, r.text
    return r


async def test_the_route_shows_a_terminal_and_a_failed_check_of_its_folder_is_needs_you(
        app, repo, tmp_path, _clean):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "check.py").write_text(FAILING_CHECK, encoding="utf-8")
    FD.save_checks(app.state.platform.engine, str(repo), {
        "command": f'"{sys.executable}" "{tools / "check.py"}"', "confirmed_at": "2026-12-10T10:00:00Z",
        "source": "chat"})
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        s = app.state.platform.terminals.get(tid)
        feed(s, BLOCKED)
        r1 = await board(c)
        [card] = terminal_cards(r1.json())
        assert (card["lane"], card["terminal_id"]) == (BD.NEEDS_YOU, tid)
        etag = r1.headers.get("etag")
        r2 = await c.get("/board/coding", headers={"If-None-Match": etag})
        assert r2.status_code == 304 and r2.content == b""

        feed(s, "\n" * 30 + WORKING)
        r3 = await board(c)
        assert r3.headers.get("etag") != etag
        [card] = terminal_cards(r3.json())
        assert card["lane"] == BD.WORKING

        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        [card] = terminal_cards((await board(c)).json())
        assert card["lane"] == BD.READY and card["term_check"] == {"offer": True}

        # The card's press is the terminal's own route (22-d).
        r = await c.post(f"/terminals/{tid}/check")
        assert r.status_code == 200 and r.json()["check"]["state"] == "checking"
        [card] = terminal_cards((await board(c)).json())
        assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CHECKING)

        async def ended():
            got = terminal_cards((await board(c)).json())
            return got[0] if got and (got[0].get("term_check") or {}).get("state") == "done" else None

        card = await until(ended, timeout=WAIT_S)
        assert (card["lane"], card["why"]) == (BD.NEEDS_YOU, BD.W_TESTS_FAILED)
        assert card["term_check"]["tests"] == "failed"
        assert card["term_check"]["line"].startswith("Checked by Iron Jarvis: 1 test ran, 0 passed.")
        app.state.platform.terminals.kill(tid)


async def test_a_terminal_card_is_refused_in_words_at_every_door_that_acts(app, repo):
    from iron_jarvis.daemon.routes import board_act as BA
    from iron_jarvis.settings import records_build as RB

    assert BA.parse_card("terminal:term_ab12") == ("terminal", "term_ab12")
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        card = f"terminal:{tid}"
        r = await c.get("/board/coding/tonight", params={"card": card})
        assert r.status_code == 200 and r.json()["refused"] == BA.TERMINAL_CARD
        r = await c.post("/build/night", json={"from": {"kind": "terminal", "id": tid}})
        assert r.status_code == 409 and r.json()["detail"] == BA.TERMINAL_CARD
        r = await c.get("/board/coding/merge", params={"card": card})
        assert r.status_code == 409 and r.json()["detail"] == BA.MERGE_SESSIONS_ONLY
        r = await c.post("/board/coding/merge", json={"card": card, "preview_id": "x"})
        assert r.status_code == 409 and r.json()["detail"] == BA.MERGE_SESSIONS_ONLY
        tool = next(t for t in RB.build_record_tools(app.state.platform) if t.name == "night_task_add")
        res = await tool.execute({"card": card}, None)
        assert not res.ok and res.error == BA.TERMINAL_CARD
        from iron_jarvis.harness import night as N

        assert N.list_tasks(app.state.platform.engine) == []
        app.state.platform.terminals.kill(tid)


@pytest.mark.parametrize("launched", [True, False], ids=["from-launch", "typed-by-hand"])
async def test_a_terminal_reopened_by_a_restart_is_no_card_until_its_tool_is_started_again(app, repo, launched):
    """Iron Jarvis restarting (an update) ends every terminal's tool: the
    terminal comes back with a fresh shell under the dead tool's last screen
    (``TerminalManager.restore``). That screen still reads as a question, but
    nothing asks: no card, at the new prompt or while a command runs, until a
    tool is started again from the app (Resume or Launch name it through
    ``PATCH /terminals/{id}``)."""
    entry = {"id": f"term_restored_{int(launched)}", "cwd": str(repo),
             "scrollback_b64": base64.b64encode((BANNER + WORKING + BLOCKED).encode("utf-8")).decode("ascii")}
    if launched:
        entry["agent_cli"] = "claude"
    s = app.state.platform.terminals.restore(entry, backend=FakeBackend())
    assert s is not None and s.agent_cli is None
    act = s.activity()
    assert (act.cli, act.state.value) == ("claude", "blocked"), "the old screen still reads as a question"
    async with client(app) as c:
        assert terminal_cards((await board(c)).json()) == []
        feed(s, "\n" + shell_prompt(s))
        assert terminal_cards((await board(c)).json()) == []
        feed(s, "npm run dev\n" + UNKNOWN)
        assert terminal_cards((await board(c)).json()) == []
        r = await c.patch(f"/terminals/{s.id}", json={"agent_cli": "claude", "resume_cli": ""})
        assert r.status_code == 200, r.text
        feed(s, "\n" * 30 + WORKING)
        [card] = terminal_cards((await board(c)).json())
        assert (card["terminal_id"], card["lane"], card["why"]) == (s.id, BD.WORKING, BD.W_RUNNING)
        app.state.platform.terminals.kill(s.id)


async def test_creative_studios_terminal_is_no_card(app, repo, tmp_path, monkeypatch):
    """Creative Studio drives Claude Code in a terminal of its own for media,
    not code: the Coding view holds coding work only. A Build terminal beside
    it is still a card."""
    from iron_jarvis.terminals import ai_clis

    monkeypatch.setattr(ai_clis, "detect_ai_clis", lambda: [{
        "id": "claude", "label": "Claude Code", "command": "claude", "provider": "anthropic", "url": "",
        "installed": True, "path": ""}])
    studio_dir = tmp_path / "media"
    studio_dir.mkdir()
    async with client(app) as c:
        r = await c.post("/creative/studio/start", json={"cli": "claude", "cwd": str(studio_dir), "autopilot": False})
        assert r.status_code == 200, r.text
        studio = app.state.platform.terminals.get(r.json()["terminal_id"])
        feed(studio, BANNER + WORKING)
        assert studio.activity().cli == "claude" and studio.activity().state.value == "working"
        tid = await open_terminal(c, repo)
        feed(app.state.platform.terminals.get(tid), WORKING)
        assert [card["terminal_id"] for card in terminal_cards((await board(c)).json())] == [tid]
        app.state.platform.terminals.kill(studio.id)
        app.state.platform.terminals.kill(tid)


# --------------------------------------------------------------------------- #
# Set-up and chats with a model are not coding work: every door of the kind
# --------------------------------------------------------------------------- #
#: The Launch catalog's coding tools; ``BD.NOT_CODING_TOOLS`` holds the rest.
CODING_TOOLS = frozenset({"claude", "codex", "grok", "opencode", "pi", "agy", "gemini", "cursor-agent",
                          "aider", "crush", "goose", "qwen"})
#: Tails in each program's shape (each test asserts what ``agent_state`` reads
#: from it, so the guard under test is the only thing that keeps the card off).
OLLAMA_PULL = "pulling manifest\npulling dde5aa3fc5ff:  45% ▕████████        ▏ 913 MB/2.0 GB\n"
OLLAMA_CHAT = ">>> Send a message (/? for help)\n"
LLM_CHAT = "Chatting with a local model\nType 'exit' or 'quit' to exit\nType '!multi' to enter multiple lines\n"
CLAUDE_INSTALL = "Setting up Claude Code...\n" + SPINNER
CODEX_INSTALL = "Installing Codex CLI\n⠋ Downloading codex\n"
SIGN_IN_SCREEN = "Select login method:\n ❯ 1. Claude account with subscription\n   2. Anthropic Console account\n"


def close_all(app) -> None:
    terminals = app.state.platform.terminals
    for s in list(terminals.sessions()):
        terminals.kill(s.id)


def test_every_launch_catalog_program_is_a_coding_tool_or_a_chat_with_a_model():
    """A program added to the Launch catalog is decided here, never let onto
    the board by default."""
    from iron_jarvis.terminals.ai_clis import AI_CLIS

    assert {str(c["id"]) for c in AI_CLIS} == CODING_TOOLS | BD.NOT_CODING_TOOLS
    assert not CODING_TOOLS & BD.NOT_CODING_TOOLS


@pytest.mark.parametrize("cli", sorted(CODING_TOOLS))
def test_each_coding_tool_on_the_launch_menu_is_a_card(engine, repo, cli):
    m, s = terminal(repo, cli=cli)
    feed(s, WORKING)
    [card] = terminal_cards(BD.cards(engine, None, terminals=m))
    assert (card["tool"], card["lane"]) == (cli, BD.WORKING)


def test_every_set_up_job_is_a_set_up_press_whatever_its_body():
    """``routes/terminals.set_up_press``: each of the catalog's set-up jobs
    (a model download, an installer, an app's Sign in), however it is asked
    for."""
    from iron_jarvis.daemon.routes.terminals import set_up_press
    from iron_jarvis.daemon.schemas import TerminalLaunch
    from iron_jarvis.terminals.ai_clis import SETUP_LAUNCHES, launch_entry

    jobs = [str(j["id"]) for j in SETUP_LAUNCHES]
    assert {"ollama-starter", "claude-code-install", "codex-install", "microsoft-365-signin"} <= set(jobs)
    for job in jobs:
        cat = launch_entry(job)
        for body in (TerminalLaunch(cli=job), TerminalLaunch(cli=job, cwd="C:/work", near="term_1", account="acc_1")):
            assert set_up_press(cat, body) is True, (job, body)
            assert set_up_press(cat, body, command="x") is True, (job, body)


def test_a_coding_tool_is_a_set_up_press_only_when_started_alone_on_this_pcs_login():
    """Each condition of the Sign in press's shape, one at a time: a folder,
    a terminal beside it, an account of the account manager, a line of the
    caller's own or Iron Jarvis's tools makes it coding work."""
    from iron_jarvis.daemon.routes.terminals import set_up_press
    from iron_jarvis.daemon.schemas import TerminalLaunch
    from iron_jarvis.terminals.ai_clis import launch_entry

    for cli in ("claude", "codex", "grok", "agy"):
        cat = launch_entry(cli)
        assert set_up_press(cat, TerminalLaunch(cli=cli, account="default")), cli
        assert set_up_press(cat, TerminalLaunch(cli=cli)), cli
        assert not set_up_press(cat, TerminalLaunch(cli=cli, account="default", near="term_1")), cli
        assert not set_up_press(cat, TerminalLaunch(cli=cli, cwd="C:/work")), cli
        assert not set_up_press(cat, TerminalLaunch(cli=cli, account="acc_1")), cli
        assert not set_up_press(cat, TerminalLaunch(cli=cli), command=f"{cli} --resume s1"), cli
        assert not set_up_press(cat, TerminalLaunch(cli=cli), tools={"memory": True}), cli


@pytest.mark.parametrize(("job", "tail", "sniffed"), [
    ("ollama-starter", OLLAMA_PULL, "ollama"),
    ("claude-code-install", CLAUDE_INSTALL, "claude"),
    ("codex-install", CODEX_INSTALL, "codex"),
])
async def test_a_set_up_jobs_terminal_is_no_card(app, repo, job, tail, sniffed):
    """"Download a starter model" and "Install Claude Code / Codex for me"
    open a Build terminal through the real ``POST /terminals/launch``: set-up,
    not coding work. Its output reads as a tool (so without the mark it would
    be a card); a Build terminal beside it still is one."""
    async with client(app) as c:
        r = await c.post("/terminals/launch", json={"cli": job})
        assert r.status_code == 200, r.text
        s = app.state.platform.terminals.get(r.json()["id"])
        assert s.setup_job == job
        feed(s, "\n" * 30 + tail)
        act = s.activity()
        assert act.cli == sniffed and act.state.value in ("working", "unknown"), (act.cli, act.state)
        tid = await open_terminal(c, repo)
        feed(app.state.platform.terminals.get(tid), WORKING)
        assert [card["terminal_id"] for card in terminal_cards((await board(c)).json())] == [tid]
        # The Launch menu starts a coding tool in it: a card from then on.
        r = await c.patch(f"/terminals/{s.id}", json={"agent_cli": "claude"})
        assert r.status_code == 200 and s.setup_job is None, r.text
        feed(s, "\n" * 30 + WORKING)
        got = {card["terminal_id"] for card in terminal_cards((await board(c)).json())}
        assert got == {tid, s.id}
        close_all(app)


async def test_an_apps_sign_in_terminal_is_no_card(app, repo, monkeypatch):
    """An app's Sign in (Settings › Connections, ``microsoft-365-signin``)
    is a set-up job too: its terminal is marked and is no card."""
    from iron_jarvis.connectors import service as CS

    monkeypatch.setattr(CS, "locked_signin", lambda platform, cid: (["node", "server.js", "--login"], {}, ""))
    async with client(app) as c:
        r = await c.post("/terminals/launch", json={"cli": "microsoft-365-signin"})
        assert r.status_code == 200, r.text
        s = app.state.platform.terminals.get(r.json()["id"])
        assert s.setup_job == "microsoft-365-signin"
        feed(s, "\n" * 30 + "To sign in, open the page in your browser and enter the code ABCD-1234.\n" + BLOCKED)
        tid = await open_terminal(c, repo)
        feed(app.state.platform.terminals.get(tid), BLOCKED)
        assert [card["terminal_id"] for card in terminal_cards((await board(c)).json())] == [tid]
        r = await c.patch(f"/terminals/{s.id}", json={"agent_cli": "codex"})
        assert r.status_code == 200 and s.setup_job is None, r.text
        feed(s, "\n" * 30 + WORKING)
        assert {card["terminal_id"] for card in terminal_cards((await board(c)).json())} == {tid, s.id}
        close_all(app)


@pytest.mark.parametrize("body", [
    {"cli": "claude", "account": "default"},
    {"cli": "codex", "account": "default"},
    {"cli": "grok", "account": "default"},
    {"cli": "agy"},
], ids=["claude", "codex", "grok", "antigravity"])
async def test_a_coding_tools_sign_in_terminal_is_no_card_until_a_tool_is_started_there(app, repo, monkeypatch, body):
    """The Sign in presses (the connect door, Settings › Connections, a failed
    reply's press: ``lib/cliSignIn``) start the tool alone, on this PC's own
    login, to sign in: set-up, not coding work, even while its screen asks.
    Once Resume or the Launch menu starts a tool there (``PATCH
    /terminals/{id}``), it is coding work and a card again."""
    from iron_jarvis.terminals import signin_watch as SW

    monkeypatch.setattr(SW, "watch_default_login", lambda *a, **k: None)  # never the PC's own CLI
    cli = body["cli"]
    async with client(app) as c:
        r = await c.post("/terminals/launch", json=body)
        assert r.status_code == 200, r.text
        s = app.state.platform.terminals.get(r.json()["id"])
        assert s.setup_job == cli
        feed(s, "\n" * 30 + SIGN_IN_SCREEN)
        assert (s.activity().cli, s.activity().state.value) == (cli, "blocked")
        assert terminal_cards((await board(c)).json()) == []
        r = await c.patch(f"/terminals/{s.id}", json={"name": "renamed"})
        assert r.status_code == 200 and s.setup_job == cli, "a rename starts no tool"
        r = await c.patch(f"/terminals/{s.id}", json={"agent_cli": cli})
        assert r.status_code == 200, r.text
        assert s.setup_job is None
        feed(s, "\n" * 30 + WORKING)
        [card] = terminal_cards((await board(c)).json())
        assert (card["terminal_id"], card["lane"]) == (s.id, BD.WORKING)
        close_all(app)


async def test_every_door_that_opens_a_tool_for_coding_still_makes_a_card(app, repo, monkeypatch):
    """The other side of ``set_up_press``, door by door: a terminal opened
    beside another (the account chip, "continue on the next account"), in a
    folder, with Build › Code's own line, or on an account of the account
    manager (Open in Build) is coding work."""
    from iron_jarvis.daemon.routes.terminals import launch_pane
    from iron_jarvis.daemon.schemas import TerminalLaunch
    from iron_jarvis.terminals import signin_watch as SW
    from iron_jarvis.terminals.pane_accounts import PaneAccounts

    monkeypatch.setattr(SW, "watch_default_login", lambda *a, **k: None)
    platform = app.state.platform
    async with client(app) as c:
        near = await open_terminal(c, repo)
        r = await c.post("/terminals/launch", json={"cli": "claude", "account": "default", "near": near})
        assert r.status_code == 200, r.text
        chip = r.json()["id"]
        r = await c.post("/terminals/launch", json={"cli": "codex", "cwd": str(repo)})
        assert r.status_code == 200, r.text
        folder = r.json()["id"]
        hosted = await asyncio.to_thread(launch_pane, platform, TerminalLaunch(cli="codex", cwd=str(repo)),
                                         command="codex resume s1")
        on_account = await asyncio.to_thread(launch_pane, platform, TerminalLaunch(cli="claude", account="acc_1"),
                                             accounts=PaneAccounts())
        ids = [chip, folder, hosted.id, on_account.id]
        for tid in ids:
            s = platform.terminals.get(tid)
            assert s.setup_job is None, tid
            feed(s, "\n" * 30 + BLOCKED)
        got = {card["terminal_id"]: card["lane"] for card in terminal_cards((await board(c)).json())}
        assert all(got.get(tid) == BD.NEEDS_YOU for tid in ids), got
        close_all(app)


@pytest.mark.parametrize(("cli", "tail"), [("ollama", OLLAMA_CHAT), ("llm", LLM_CHAT)])
async def test_a_chat_with_a_model_is_no_card(app, repo, cli, tail):
    """Ollama and llm on the Launch menu chat with a model; they are not
    coding tools. Opened from the Launch menu in a new terminal or named in
    one already open, they are no card, while a coding tool beside them is."""
    platform = app.state.platform
    async with client(app) as c:
        r = await c.post("/terminals/launch", json={"cli": cli, "cwd": str(repo)})
        assert r.status_code == 200, r.text
        launched = platform.terminals.get(r.json()["id"])
        assert launched.setup_job is None
        named = await open_terminal(c, repo)
        r = await c.patch(f"/terminals/{named}", json={"agent_cli": cli})
        assert r.status_code == 200, r.text
        for s in (launched, platform.terminals.get(named)):
            feed(s, "\n" * 30 + tail)
            assert (s.activity().cli, s.activity().state.value) == (cli, "unknown")
        coding = await open_terminal(c, repo)
        feed(platform.terminals.get(coding), WORKING)
        assert [card["terminal_id"] for card in terminal_cards((await board(c)).json())] == [coding]
        close_all(app)


def _as_phone(app):
    """The phone's door, as ``phone/door.py`` makes it: the phone's id on the
    request's scope."""
    async def door(scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            scope = {**scope, "ij_phone": "phone_1"}
        await app(scope, receive, send)

    return door


async def test_a_paired_phone_never_sees_a_terminal_on_the_board(app, repo):
    from iron_jarvis.settings import records_build as RB

    async with client(app) as c:
        tid = await open_terminal(c, repo)
        feed(app.state.platform.terminals.get(tid), BLOCKED)
        assert terminal_cards((await board(c)).json())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_as_phone(app)),
                                     base_url="http://testserver", timeout=60.0) as phone:
            r = await phone.get("/board/coding")
            assert r.status_code == 200, r.text
            body = r.json()
            assert terminal_cards(body) == [] and body.get("terminals_hidden") is True
            assert tid not in r.text and str(repo) not in r.text

        tool = next(t for t in RB.build_record_tools(app.state.platform) if t.name == "coding_board")
        got = await tool.execute({}, None)
        assert got.ok and "\"Claude Code\"" in got.output
        token = PC.FROM_PHONE.set("phone_1")
        try:
            got = await tool.execute({}, None)
        finally:
            PC.FROM_PHONE.reset(token)
        assert got.ok and "\"Claude Code\"" not in got.output
        assert BD.TERMINALS_ON_PC_WORDS in got.output
        assert all(c["id"] != f"terminal:{tid}" for c in got.data["cards"])
        app.state.platform.terminals.kill(tid)


def test_the_board_reads_terminals_only_through_the_one_source(monkeypatch):
    """Both readers (the route and chat's ``coding_board``) ask
    ``board.terminal_source``: the app's terminals, none for a phone (scope
    or context), none when the phone's mark cannot be read (fails closed)."""
    mgr = object()
    platform = SimpleNamespace(terminals=mgr)
    assert BD.terminal_source(platform) == (mgr, False)
    assert BD.terminal_source(platform, {"ij_phone": "phone_1"}) == (None, True)
    token = PC.FROM_PHONE.set("phone_1")
    try:
        assert BD.terminal_source(platform) == (None, True)
    finally:
        PC.FROM_PHONE.reset(token)
    assert BD.terminal_source(SimpleNamespace()) == (None, False)
    monkeypatch.setattr(PC, "from_phone", lambda scope=None: PC.UNREADABLE)
    assert BD.terminal_source(platform) == (None, True)

    def broken(scope=None):
        raise RuntimeError("the mark cannot be read")

    monkeypatch.setattr(PC, "from_phone", broken)
    assert BD.terminal_source(platform) == (None, True)


def test_a_phones_board_with_other_work_still_says_its_terminals_are_on_the_pc():
    """The sentence is said whether the phone's board is empty or not."""
    card = {"id": "night:t1", "kind": "night", "lane": BD.QUEUED, "title": "Tidy the readme",
            "folder_name": "work", "why": "On tonight's list.", "tonight": False}
    view = {"cards": [card], "parents": {}, "counts": {BD.QUEUED: 1}, "terminals_hidden": True}
    said = BD.words(view)
    assert "\"Tidy the readme\" (work)" in said and said.endswith(BD.TERMINALS_ON_PC_WORDS)
    assert BD.TERMINALS_ON_PC_WORDS not in BD.words({**view, "terminals_hidden": False})
    empty = {"cards": [], "parents": {}, "counts": {}, "terminals_hidden": True}
    assert BD.words(empty).endswith(BD.TERMINALS_ON_PC_WORDS)


# --------------------------------------------------------------------------- #
# A Build › Code session in a Build terminal is ONE card: the session's
# --------------------------------------------------------------------------- #
#: A Claude Code conversation id (Build › Code types it into the terminal).
HID = "3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e"
#: A Codex conversation id.
CODEX_HID = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
#: The doors by which a Build terminal holds a Build › Code session's
#: conversation (``hosted.service.pane_holds_row``): the terminal "Open in
#: terminal" started for it (the row's ``terminal_id``), a terminal whose
#: Claude Code runs that conversation (its recorded id), and a Codex
#: terminal whose own screen shows the id it was resumed with.
HOLDING_DOORS = ["open-in-terminal", "its-claude-conversation", "codex-resume"]


def hosted_row(engine, folder, *, sid: str = "app_t", harness: str = "claude-code", hid: str = HID,
               terminal_id: str = "", changes: int = 1, git_facts: "dict | None" = None, checked: str = ""):
    """A Build › Code session ("Fix the cart") with ``changes`` replies on
    the folder's coding record (Iron Jarvis's check of each: ``checked``),
    none kept or thrown away yet."""
    from iron_jarvis.harness import scoreboard as SB
    from iron_jarvis.hosted import store as HSTORE

    HSTORE.create(engine, id=sid, harness=harness, folder=str(folder), title="Fix the cart",
                  harness_session_id=hid, terminal_id=terminal_id,
                  git_json=json.dumps(git_facts) if git_facts else "")
    for i in range(changes):
        assert SB.note(engine, session_id=sid, ref=f"{sid}:t{i + 1}", folder=str(folder),
                       surface=SB.SURFACE_TOOL, tool=harness, checked=checked)


def held_terminal(repo, door: str, manager: TerminalManager, engine, **row):
    """A Build terminal holding session ``app_t`` by ``door``."""
    if door == "codex-resume":
        _m, s = terminal(repo, cli="codex", manager=manager)
        hosted_row(engine, repo, harness="codex", hid=CODEX_HID, **row)
        feed(s, shell_prompt(s) + f"codex resume {CODEX_HID}\n")
        return s
    _m, s = terminal(repo, manager=manager)
    if door == "its-claude-conversation":
        s.claude_session_id = HID
        hosted_row(engine, repo, **row)
    else:
        hosted_row(engine, repo, terminal_id=s.id, **row)
    return s


def build_code_holds(engine, manager, sid: str = "app_t") -> bool:
    """Build › Code's OWN answer (``HostedService._in_a_terminal``: what
    refuses a message, a second terminal, a rewind or a merge while the
    conversation is in a terminal)."""
    from iron_jarvis.hosted import service as HS
    from iron_jarvis.hosted import store as HSTORE

    ns = SimpleNamespace(platform=SimpleNamespace(terminals=manager), engine=engine)
    ns._opened_terminal_runs = lambda row: HS.HostedService._opened_terminal_runs(ns, row)
    return bool(HS.HostedService._in_a_terminal(ns, HSTORE.get(engine, sid)))


def by_id(view: dict) -> dict:
    return {c["id"]: c for c in view["cards"]}


@pytest.mark.parametrize("door", HOLDING_DOORS)
def test_a_build_code_session_in_its_terminal_is_one_card_in_the_terminals_lane(engine, repo, door):
    """The review's case: a session handed to a Build terminal is ONE card,
    the session's, in the lane the terminal's tool is in (counted once),
    never a terminal card beside it; once the shell's prompt is back it is
    the session's own card in its own lane again. The board holds it exactly
    when Build › Code's own rule does."""
    m = TerminalManager()
    alone = BD.cards(engine, None, terminals=m)
    assert alone["cards"] == []
    s = held_terminal(repo, door, m, engine)
    _m, beside = terminal(repo, manager=m)  # another terminal in the same folder: its own card
    feed(beside, WORKING)

    feed(s, BLOCKED)
    assert build_code_holds(engine, m) is True
    view = BD.cards(engine, None, terminals=m)
    cards = by_id(view)
    assert set(cards) == {"tool:app_t", f"terminal:{beside.id}"}, list(cards)
    card = cards["tool:app_t"]
    assert (card["lane"], card["why"], card["terminal_id"]) == (BD.NEEDS_YOU, BD.W_ASKING, s.id)
    assert card["title"] == "Fix the cart" and card["kind"] == BD.KIND_TOOL
    assert (view["counts"][BD.NEEDS_YOU], view["counts"][BD.READY], view["counts"][BD.WORKING]) == (1, 0, 1)
    assert card["merge"] is False and card["stop"] == ""

    feed(s, "\n" * 30 + WORKING)
    view = BD.cards(engine, None, terminals=m)
    card = by_id(view)["tool:app_t"]
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_RUNNING)
    assert [c["terminal_id"] for c in terminal_cards(view)] == [beside.id]
    assert (view["counts"][BD.WORKING], view["counts"][BD.READY]) == (2, 0)

    feed(s, "\n" * 30 + UNKNOWN)
    card = by_id(BD.cards(engine, None, terminals=m))["tool:app_t"]
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CANT_TELL)

    if door != "codex-resume":  # a limit on screen is read for Claude Code only (``limit_info``)
        feed(s, "\n" * 30 + LIMIT)
        card = by_id(BD.cards(engine, None, terminals=m))["tool:app_t"]
        assert (card["lane"], card["why"]) == (BD.NEEDS_YOU, BD.W_LIMIT)

    # The tool exited: its last lines scroll by, then the shell's own prompt.
    feed(s, UNKNOWN + UNKNOWN + "Bye!\n" + shell_prompt(s))
    assert build_code_holds(engine, m) is False
    view = BD.cards(engine, None, terminals=m)
    card = by_id(view)["tool:app_t"]
    assert (card["lane"], card["why"]) == (BD.READY, BD.W_UNCHECKED)
    assert not card.get("terminal_id") and card.get("term_check") is None
    assert [c["terminal_id"] for c in terminal_cards(view)] == [beside.id]


def test_held_row_reads_each_door_as_build_code_does(engine, repo):
    """``hosted.service.held_row``, door by door, beside Build › Code's own
    answer: the terminal Open in terminal started is the session's whatever
    its screen says; Claude Code by the id the terminal recorded; another
    tool only when it runs that tool and the id is on its screen."""
    from iron_jarvis.hosted import service as HS
    from iron_jarvis.hosted import store as HSTORE

    m = TerminalManager()
    _m, opened = terminal(repo, cli="codex", manager=m)
    HSTORE.create(engine, id="app_o", harness="codex", folder=str(repo), harness_session_id=CODEX_HID,
                  terminal_id=opened.id)
    HSTORE.create(engine, id="app_c", harness="claude-code", folder=str(repo), harness_session_id=HID)
    feed(opened, WORKING)
    rows = HSTORE.list_rows(engine)
    assert CODEX_HID not in opened.output_tail()
    assert HS.held_row(opened, rows).id == "app_o"
    assert build_code_holds(engine, m, "app_o") is True

    _m, claude = terminal(repo, manager=m)
    feed(claude, WORKING + f"codex resume {CODEX_HID}\n")
    assert HS.held_row(claude, rows) is None, "another tool's id on a Claude Code screen holds nothing"
    assert build_code_holds(engine, m, "app_c") is False
    claude.claude_session_id = HID
    assert HS.held_row(claude, rows).id == "app_c"
    assert build_code_holds(engine, m, "app_c") is True

    _m, codex = terminal(repo, cli="codex", manager=m)
    feed(codex, WORKING + f"claude --resume {HID}\n")
    assert HS.held_row(codex, [r for r in rows if r.id == "app_c"]) is None
    assert HS.held_row(codex, []) is None


# --------------------------------------------------------------------------- #
# The stated limit (review 6): a conversation resumed BY HAND in a terminal
# --------------------------------------------------------------------------- #
#: Each tool Build › Code knows other than Claude Code: (the terminal's tool,
#: Build › Code's name for it, the line a user types to resume a session).
BY_HAND = [
    ("codex", "codex", "codex resume {id}"),
    ("pi", "pi", "pi --session {id}"),
    ("opencode", "opencode", "opencode --session {id}"),
    ("grok", "grok", "grok --resume {id}"),
    ("agy", "antigravity", "agy --conversation {id}"),
]


def scroll_past_the_recent_output(s) -> None:
    """The tool keeps printing (a long reply, its redraws) until more than
    ``OUTPUT_TAIL_BYTES`` came after the line it was resumed with."""
    from iron_jarvis.terminals.session import OUTPUT_TAIL_BYTES

    feed(s, WORKING * (OUTPUT_TAIL_BYTES // len(WORKING.encode("utf-8")) + 10))


@pytest.mark.parametrize(("cli", "harness", "line"), BY_HAND, ids=[t[0] for t in BY_HAND])
def test_a_tool_resumed_by_hand_is_the_sessions_card_only_while_its_resume_line_is_in_the_recent_output(
        engine, repo, cli, harness, line):
    """Review 6, the limit the Handbook and the rules entry state: a session
    resumed BY HAND in a terminal (the user types ``codex resume <id>``) is
    held by the id on the terminal's screen, read in its recent output
    (``output_tail``: the last ``OUTPUT_TAIL_BYTES``), as Build › Code's own
    refusal reads it. While the line is there: ONE card, the session's. Once
    the tool printed past it: the session's own card AND the terminal's card
    (the work counted twice), and Build › Code's refusal lets go at the same
    moment, so the board and the refusal still agree."""
    m = TerminalManager()
    _m, s = terminal(repo, cli=cli, manager=m)
    hosted_row(engine, repo, harness=harness, hid=CODEX_HID)
    feed(s, shell_prompt(s) + line.format(id=CODEX_HID) + "\n" + WORKING)
    card_id, lane, _why, tid = one_card(engine, m)
    assert (card_id, lane, tid) == ("tool:app_t", BD.WORKING, s.id)
    assert build_code_holds(engine, m) is True

    scroll_past_the_recent_output(s)
    assert CODEX_HID not in s.output_tail()
    view = BD.cards(engine, None, terminals=m)
    cards = by_id(view)
    assert set(cards) == {"tool:app_t", f"terminal:{s.id}"}, list(cards)
    assert (cards["tool:app_t"]["lane"], cards["tool:app_t"]["why"]) == (BD.READY, BD.W_UNCHECKED)
    assert not cards["tool:app_t"].get("terminal_id")
    assert cards[f"terminal:{s.id}"]["lane"] == BD.WORKING
    assert (view["counts"][BD.WORKING], view["counts"][BD.READY]) == (1, 1)
    assert build_code_holds(engine, m) is False


@pytest.mark.parametrize("door", ["open-in-terminal", "open-in-terminal-codex", "its-claude-conversation"])
def test_open_in_terminal_and_claude_codes_recorded_conversation_stay_one_card_whatever_the_terminal_prints(
        engine, repo, door):
    """Review 6: the doors that do not read the screen (the terminal Open in
    terminal started, for any tool; Claude Code's conversation id Iron Jarvis
    recorded for the terminal) stay ONE card however much the tool prints,
    and Build › Code's refusal still holds."""
    m = TerminalManager()
    if door == "open-in-terminal-codex":
        _m, s = terminal(repo, cli="codex", manager=m)
        hosted_row(engine, repo, harness="codex", hid=CODEX_HID, terminal_id=s.id)
    else:
        s = held_terminal(repo, door, m, engine)
    feed(s, WORKING)
    assert one_card(engine, m)[::3] == ("tool:app_t", s.id)
    scroll_past_the_recent_output(s)
    assert HID not in s.output_tail() and CODEX_HID not in s.output_tail()
    card_id, lane, _why, tid = one_card(engine, m)
    assert (card_id, lane, tid) == ("tool:app_t", BD.WORKING, s.id)
    assert build_code_holds(engine, m) is True


@pytest.mark.parametrize("case", ["claude-resume-typed", "codex-resume-last"])
def test_claude_code_resumed_by_hand_or_codex_resume_last_is_two_cards_as_build_code_reads_it(engine, repo, case):
    """Review 6, the rest of the stated limit: Claude Code resumed by hand
    (``claude --resume <id>`` typed, so no conversation id is recorded for
    the terminal) and ``codex resume --last`` (no id on the screen) are not
    held by Build › Code's own rule, so the board shows the session's own
    card and the terminal's card from the start, and the refusal agrees."""
    m = TerminalManager()
    if case == "claude-resume-typed":
        _m, s = terminal(repo, manager=m)
        assert not s.claude_session_id
        hosted_row(engine, repo)
        feed(s, shell_prompt(s) + f"claude --resume {HID}\n" + WORKING)
    else:
        _m, s = terminal(repo, cli="codex", manager=m)
        hosted_row(engine, repo, harness="codex", hid=CODEX_HID)
        feed(s, shell_prompt(s) + "codex resume --last\n" + WORKING)
    view = BD.cards(engine, None, terminals=m)
    cards = by_id(view)
    assert set(cards) == {"tool:app_t", f"terminal:{s.id}"}, list(cards)
    assert cards["tool:app_t"]["lane"] == BD.READY and not cards["tool:app_t"].get("terminal_id")
    assert cards[f"terminal:{s.id}"]["lane"] == BD.WORKING
    assert build_code_holds(engine, m) is False


def one_card(engine, m) -> "tuple":
    """The board's only card as (id, lane, why, terminal_id), with the counts
    checked: that card counted once and no terminal card."""
    view = BD.cards(engine, None, terminals=m)
    [card] = view["cards"]
    assert terminal_cards(view) == []
    assert sum(view["counts"].values()) == 1 and view["counts"][card["lane"]] == 1, view["counts"]
    return card["id"], card["lane"], card["why"], card.get("terminal_id")


def test_continue_on_the_next_account_keeps_a_held_session_one_card(engine, repo):
    """Review 5: "Continue on the next account" opens a SECOND terminal on
    the session's conversation (``claude --resume <id>`` near the old one,
    which is left at its limit screen), never through Build › Code's
    one-terminal refusal. Build › Code's own rule holds the session through
    both, so both fold into the session's ONE card: any terminal asking is
    Needs you (Answer opens the asking one), any working is Working, else
    the old one's limit still on its screen; neither is a card of its own.
    Once the old terminal is closed, the new one alone decides."""
    from datetime import timedelta

    m = TerminalManager()
    _m, old = terminal(repo, manager=m)
    old.claude_session_id = HID
    hosted_row(engine, repo, terminal_id=old.id)
    feed(old, LIMIT)
    assert one_card(engine, m) == ("tool:app_t", BD.NEEDS_YOU, BD.W_LIMIT, old.id)
    _m, new = terminal(repo, manager=m)
    new.created_at = old.created_at + timedelta(seconds=5)
    new.claude_session_id = HID
    feed(new, WORKING)
    assert build_code_holds(engine, m) is True
    assert one_card(engine, m) == ("tool:app_t", BD.WORKING, BD.W_RUNNING, new.id)

    feed(new, "\n" * 30 + BLOCKED)
    assert one_card(engine, m) == ("tool:app_t", BD.NEEDS_YOU, BD.W_ASKING, new.id)

    # The new one quiet with nothing changed: the old one's limit is still on its screen.
    feed(new, "\n" * 30 + WORKING)
    feed(new, IDLE)
    assert one_card(engine, m) == ("tool:app_t", BD.NEEDS_YOU, BD.W_LIMIT, old.id)
    # The OLDER one asking while the newer works: Needs you, answered in the older one.
    feed(new, "\n" * 30 + WORKING)
    feed(old, "\n" * 30 + BLOCKED)
    assert one_card(engine, m) == ("tool:app_t", BD.NEEDS_YOU, BD.W_ASKING, old.id)

    m.kill(old.id)
    assert one_card(engine, m) == ("tool:app_t", BD.WORKING, BD.W_RUNNING, new.id)
    feed(new, IDLE)
    assert one_card(engine, m) == ("tool:app_t", BD.READY, BD.W_UNCHECKED, new.id)


@pytest.mark.parametrize("older", ["open-in-terminal", "its-claude-conversation"])
def test_every_terminal_holding_a_session_is_folded_into_its_one_card(engine, repo, older):
    """Two terminals on one conversation, by each pair of doors: the older
    one Open in terminal started (or running the conversation by its id) and
    a newer one running it by its id. ONE card, the session's, in the lane
    the two decide together ("Can't tell" only while neither visibly works),
    opening the terminal whose state decides it."""
    from datetime import timedelta

    m = TerminalManager()
    _m, a = terminal(repo, manager=m)
    _m, b = terminal(repo, manager=m)
    b.created_at = a.created_at + timedelta(seconds=5)
    a.claude_session_id = b.claude_session_id = HID
    hosted_row(engine, repo, terminal_id=a.id if older == "open-in-terminal" else "")
    feed(a, UNKNOWN)
    feed(b, WORKING)
    assert build_code_holds(engine, m) is True
    assert one_card(engine, m) == ("tool:app_t", BD.WORKING, BD.W_RUNNING, b.id)
    feed(b, "\n" * 30 + UNKNOWN)
    assert one_card(engine, m) == ("tool:app_t", BD.WORKING, BD.W_CANT_TELL, b.id)
    feed(a, "\n" * 30 + BLOCKED)
    assert one_card(engine, m) == ("tool:app_t", BD.NEEDS_YOU, BD.W_ASKING, a.id)


def test_a_branch_sessions_terminal_says_its_changes_are_on_its_branch_not_in_your_folder(
        engine, repo, tmp_path, monkeypatch):
    """Review 5: a session on its OWN branch works in its copy (Open in
    terminal opens the terminal there, the row's ``folder``), not in the
    folder the user picked (``session_git.checkout_of``). Its terminal's tool
    changing the copy is Ready to review in the session's own words ("Not
    merged yet. …"), never "The changes are in your folder."; a terminal
    running the conversation in the picked folder itself keeps those words."""
    copy = tmp_path / "copy"
    copy.mkdir()
    facts = {"worktree": str(copy), "repo": str(repo), "branch": "ij/fix-1", "base": "main",
             "checkout": str(repo)}
    m = TerminalManager()
    _m, s = terminal(copy, manager=m)
    hosted_row(engine, copy, terminal_id=s.id, changes=0, git_facts=facts)
    feed(s, WORKING)
    feed(s, IDLE)
    monkeypatch.setattr(FC, "row_for", lambda pane, act=None: dict(OFFER))
    assert one_card(engine, m) == ("tool:app_t", BD.READY, BD.W_UNCHECKED, s.id)
    monkeypatch.setattr(FC, "row_for", lambda pane, act=None: dict(PASSED))
    assert one_card(engine, m) == ("tool:app_t", BD.READY, BD.W_PASSED, s.id)

    m.kill(s.id)
    _m, here = terminal(repo, manager=m)
    here.claude_session_id = HID
    feed(here, WORKING)
    feed(here, IDLE)
    assert one_card(engine, m) == ("tool:app_t", BD.READY, BD.W_TERM_PASSED, here.id)
    monkeypatch.setattr(FC, "row_for", lambda pane, act=None: dict(OFFER))
    assert one_card(engine, m) == ("tool:app_t", BD.READY, BD.W_TERM_UNCHECKED, here.id)


def test_a_session_with_nothing_of_its_own_is_not_lost_while_its_terminal_works(engine, repo, _clean):
    """The session changed nothing yet (no card of its own): its terminal's
    tool asking, or changing the folder, is the SESSION's card, never lost
    and never a terminal card."""
    m = TerminalManager()
    _m, s = terminal(repo, manager=m)
    hosted_row(engine, repo, terminal_id=s.id, changes=0)
    feed(s, WORKING)
    view = BD.cards(engine, None, terminals=m)  # the first look takes the folder's state
    assert [(c["id"], c["lane"]) for c in view["cards"]] == [("tool:app_t", BD.WORKING)]
    feed(s, "\n" * 30 + BLOCKED)
    assert [(c["id"], c["lane"]) for c in BD.cards(engine, None, terminals=m)["cards"]] == [
        ("tool:app_t", BD.NEEDS_YOU)]
    feed(s, "\n" * 30 + WORKING)
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    assert BD.cards(engine, None, terminals=m)["cards"] == [], "quiet, nothing changed: no card"
    feed(s, "\n" + WORKING)
    change(repo)
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["id"], card["lane"], card["why"]) == ("tool:app_t", BD.READY, BD.W_TERM_UNCHECKED)
    assert card["term_check"] == {"offer": True} and card["terminal_id"] == s.id


def test_a_council_attempt_in_its_terminal_is_its_own_card_only_while_it_asks(engine, repo):
    """A council's tool attempt is one attempt of its Chat › Code session's
    card, never a card of its own, unless it waits for the user's answer
    (23-a). Handed to a terminal, the same holds: working there it is still
    no card (and no terminal card beside it); its tool asking there is ITS
    Needs you card, never lost."""
    from iron_jarvis.hosted import store as HSTORE

    m = TerminalManager()
    _m, s = terminal(repo, manager=m)
    HSTORE.create(engine, id="app_c", harness="claude-code", folder=str(repo), title="Attempt",
                  harness_session_id=HID, terminal_id=s.id, council_of="t1:cn-1")
    feed(s, WORKING)
    assert BD.cards(engine, None, terminals=m)["cards"] == []
    feed(s, "\n" * 30 + BLOCKED)
    view = BD.cards(engine, None, terminals=m)
    assert [(c["id"], c["lane"], c["why"], c.get("terminal_id")) for c in view["cards"]] == [
        ("tool:app_c", BD.NEEDS_YOU, BD.W_ASKING, s.id)]
    assert view["counts"][BD.NEEDS_YOU] == 1


def test_a_session_held_by_its_terminal_offers_no_merge_and_takes_its_folders_newest_check(
        engine, repo, tmp_path, monkeypatch):
    """On its own branch and Ready to review, a session offers Merge; while
    its terminal's tool still runs (quiet at its own prompt), the merge would
    be refused (Build › Code's ``IN_TERMINAL``), so the card offers none and
    opens the terminal. 22-d's check of the folder there is the folder's
    newest: failed is Needs you (its own line on the card, not the session's
    older "passed"), running is Working. Back at the shell's prompt, the
    session's own card and Merge are back."""
    from iron_jarvis.hosted import store as HSTORE

    facts = {"worktree": str(tmp_path / "wt"), "repo": str(repo), "branch": "ij/fix-1", "base": "main",
             "checkout": str(repo)}
    m = TerminalManager()
    hosted_row(engine, repo, git_facts=facts, checked="passed")
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["lane"], card["why"], card["merge"]) == (BD.READY, BD.W_PASSED, True)
    assert card["check"] == BD.CHECK_PASSED_WORDS
    _m, s = terminal(repo, manager=m)
    HSTORE.update(engine, "app_t", terminal_id=s.id)
    feed(s, WORKING)
    feed(s, IDLE)
    assert s.activity().state.value in BD.TERMINAL_QUIET
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["id"], card["lane"], card["why"]) == ("tool:app_t", BD.READY, BD.W_PASSED)
    assert card["merge"] is False and card["terminal_id"] == s.id

    real_row_for = FC.row_for
    monkeypatch.setattr(FC, "row_for", lambda pane, act=None: dict(FAILED))
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["id"], card["lane"], card["why"]) == ("tool:app_t", BD.NEEDS_YOU, BD.W_TESTS_FAILED)
    assert card["check"] == "" and card["term_check"]["line"] == FAILED["line"]
    monkeypatch.setattr(FC, "row_for", lambda pane, act=None: dict(CHECKING))
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["lane"], card["why"]) == (BD.WORKING, BD.W_CHECKING)
    monkeypatch.setattr(FC, "row_for", real_row_for)

    feed(s, UNKNOWN + UNKNOWN + "Bye!\n" + shell_prompt(s))
    [card] = BD.cards(engine, None, terminals=m)["cards"]
    assert (card["lane"], card["why"], card["merge"]) == (BD.READY, BD.W_PASSED, True)
    assert not card.get("terminal_id") and card["check"] == BD.CHECK_PASSED_WORDS


async def test_open_in_terminal_makes_one_card_through_the_real_door_and_a_phone_sees_no_terminal(app, repo):
    """Through Build › Code's own press (``POST /build/app/sessions/{id}
    /open-terminal``): the board, chat's ``coding_board`` and the count say
    the session once, in the terminal's lane; a paired phone's read shows the
    session in its own lane with no terminal's id."""
    from iron_jarvis.harness import scoreboard as SB
    from iron_jarvis.hosted import store as HSTORE
    from iron_jarvis.settings import records_build as RB

    platform = app.state.platform
    row = HSTORE.create(platform.engine, harness="claude-code", folder=str(repo), title="Fix the cart",
                        harness_session_id=HID)
    assert SB.note(platform.engine, session_id=row.id, ref=f"{row.id}:t1", folder=str(repo),
                   surface=SB.SURFACE_TOOL, tool="claude-code")
    async with client(app) as c:
        r = await c.post(f"/build/app/sessions/{row.id}/open-terminal")
        assert r.status_code == 200, r.text
        tid = r.json()["terminal_id"]
        s = platform.terminals.get(tid)
        assert s.setup_job is None and s.claude_session_id == HID
        feed(s, "\n" * 30 + BLOCKED)
        body = (await board(c)).json()
        assert [(x["id"], x["lane"], x.get("terminal_id")) for x in body["cards"]] == [
            (f"tool:{row.id}", BD.NEEDS_YOU, tid)]
        assert body["counts"][BD.NEEDS_YOU] == 1 and body["counts"][BD.READY] == 0
        # Like a session whose own reply runs, it can still go on Tonight's list.
        assert (body["cards"][0]["tonight"], body["cards"][0]["merge"]) == (True, False)
        tool = next(t for t in RB.build_record_tools(platform) if t.name == "coding_board")
        got = await tool.execute({}, None)
        assert got.ok and "Needs you 1" in got.output and "Ready to review 0" in got.output, got.output
        assert "Needs you: \"Fix the cart\" (work): Waiting for your answer." in got.output
        assert "Ready to review:" not in got.output and "Working:" not in got.output
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_as_phone(app)),
                                     base_url="http://testserver", timeout=60.0) as phone:
            r = await phone.get("/board/coding")
            assert r.status_code == 200, r.text
            assert [(x["id"], x["lane"]) for x in r.json()["cards"]] == [(f"tool:{row.id}", BD.READY)]
            assert tid not in r.text and "terminal_id" not in r.text
        feed(s, UNKNOWN + UNKNOWN + "Bye!\n" + shell_prompt(s))
        body = (await board(c)).json()
        assert [(x["id"], x["lane"]) for x in body["cards"]] == [(f"tool:{row.id}", BD.READY)]
        close_all(app)


async def test_continue_on_the_next_account_through_its_own_doors_is_still_one_card(app, repo):
    """Review 5, through the doors themselves: Build › Code's Open in
    terminal (``POST /build/app/sessions/{id}/open-terminal``), its tool at
    its limit, then the terminal "Continue on the next account" opens beside
    it (``launch_pane`` exactly as ``routes/terminals.continue_on_next`` calls
    it once the next account is picked: ``near`` the old terminal, ``claude
    --resume <id>`` typed, the id recorded). Build › Code still refuses a
    message (its own rule holds the session), and the board and chat's
    ``coding_board`` say the session ONCE, in the new terminal's lane."""
    from iron_jarvis.daemon.routes.terminals import launch_pane
    from iron_jarvis.daemon.schemas import TerminalLaunch
    from iron_jarvis.harness import scoreboard as SB
    from iron_jarvis.hosted import store as HSTORE
    from iron_jarvis.settings import records_build as RB
    from iron_jarvis.terminals.pane_accounts import PaneAccounts

    platform = app.state.platform
    row = HSTORE.create(platform.engine, harness="claude-code", folder=str(repo), title="Fix the cart",
                        harness_session_id=HID)
    assert SB.note(platform.engine, session_id=row.id, ref=f"{row.id}:t1", folder=str(repo),
                   surface=SB.SURFACE_TOOL, tool="claude-code")
    async with client(app) as c:
        r = await c.post(f"/build/app/sessions/{row.id}/open-terminal")
        assert r.status_code == 200, r.text
        old_id = r.json()["terminal_id"]
        old = platform.terminals.get(old_id)
        feed(old, "\n" * 30 + LIMIT)
        new = await asyncio.to_thread(
            launch_pane, platform, TerminalLaunch(cli="claude", near=old_id), accounts=PaneAccounts(),
            command=f"claude --resume {HID}", name_base="Claude Code · next (continued)", claude_session_id=HID)
        assert new.id != old_id and new.claude_session_id == HID and new.setup_job is None
        assert build_code_holds(platform.engine, platform.terminals, row.id) is True
        tool = next(t for t in RB.build_record_tools(platform) if t.name == "coding_board")
        for tail, lane, why in ((BLOCKED, BD.NEEDS_YOU, BD.W_ASKING), (WORKING, BD.WORKING, BD.W_RUNNING)):
            feed(new, "\n" * 30 + tail)
            body = (await board(c)).json()
            assert [(x["id"], x["lane"], x["why"], x.get("terminal_id")) for x in body["cards"]] == [
                (f"tool:{row.id}", lane, why, new.id)]
            assert sum(body["counts"].values()) == 1 and body["counts"][lane] == 1, body["counts"]
            got = await tool.execute({}, None)
            assert got.ok and f"{BD.LANE_WORDS[lane]}: \"Fix the cart\"" in got.output, got.output
            assert "Claude Code · next" not in got.output, got.output
        close_all(app)
