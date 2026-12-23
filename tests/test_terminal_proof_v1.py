"""22-d (R5.13): a terminal's coding tool can be checked too
(``terminals/folder_check``).

When the coding tool in a Build terminal goes QUIET at its prompt after the
terminal printed and its folder changed, the terminal's row offers "Check this
folder"; the press runs the SAME check as Build › Code (``hosted/proof``) and
the terminal's own side line shows the same line. It never runs by itself:
working, blocked and unknown offer nothing, and reading the terminals never
starts a check.

Terminals are real ``TerminalSession`` objects on the in-process
``FakeBackend`` (never a real shell or coding tool, ``docs/rules/ci.md``); the
recorded tails are fed through the session's own ``_ingest``; the folders are
real git repositories; the check runs a REAL command through ``core/procs``.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.hosted import proof as PROOF
from iron_jarvis.terminals import TerminalManager
from iron_jarvis.terminals import folder_check as FC
from iron_jarvis.terminals.backend import FakeBackend

from ._build_app_helpers_v1409 import client, until

#: A FAILURE bound for a wait on a real check run, never a speed claim.
WAIT_S = 120.0

#: Recorded tails (``tests/test_build_panes_v1217.py``'s captures).
WORKING = "Thinking…\n· Editing src/app.py…\n  esc to interrupt\n"
IDLE = "Updated src/app.py and added test_new.py.\nAll set — the tests pass.\n> "
BLOCKED = "Edit src/app.py?\n  1. Yes\n  2. No\n"
UNKNOWN = "compiled 3 modules\nwrote build/out.js\nsize 12 kB\ngzip 4 kB\n"

CHECK_SCRIPT = '''\
import pathlib, sys, time
here = pathlib.Path(__file__).resolve().parent
with (here / "runs.txt").open("a", encoding="utf-8") as fh:
    fh.write("run\\n")
if "artifact" in sys.argv[1:]:
    # What a test command leaves IN the folder it runs in (a snapshot file
    # git does not ignore): not a change by the coding tool.
    (pathlib.Path.cwd() / "artifact.snap").write_text("snap " + str(time.time()), encoding="utf-8")
if len(sys.argv) > 1 and sys.argv[1] == "gate":
    # Runs until the test lets it end (a bounded wait, never a speed claim).
    (here / "started.txt").write_text("started", encoding="utf-8")
    end = time.time() + 60
    while not (here / "release.txt").exists() and time.time() < end:
        time.sleep(0.05)
if len(sys.argv) > 1 and sys.argv[1] == "sleep":
    (here / "started.txt").write_text("started", encoding="utf-8")
    time.sleep(60)
    (here / "finished.txt").write_text("finished", encoding="utf-8")
    sys.exit(0)
print("F")
print("=========================== 1 failed in 0.01s ===========================")
sys.exit(1)
'''


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No real shells, a clock the test moves, and no state between tests."""
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", lambda: FakeBackend())
    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(FC, "_now", lambda: clock.t)
    FC.reset()
    yield clock
    FC.reset()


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


@pytest.fixture
def tools(tmp_path):
    """The check script and its run counter live OUTSIDE the terminal's folder."""
    d = tmp_path / "tools"
    d.mkdir()
    (d / "check.py").write_text(CHECK_SCRIPT, encoding="utf-8")
    return d


def command(tools: Path, *extra: str) -> str:
    return " ".join(f'"{p}"' for p in [sys.executable, str(tools / "check.py"), *extra])


def runs(tools: Path) -> int:
    f = tools / "runs.txt"
    return len(f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0


def terminal(folder: Path, cli: "str | None" = "claude"):
    m = TerminalManager()
    return m, m.create(cwd=str(folder), backend=FakeBackend(), agent_cli=cli)


def read(session):
    return FC.row_for(session, session.activity())


def feed(session, text: str) -> None:
    session._ingest(text.encode("utf-8"))


def change(folder: Path) -> None:
    (folder / "app.py").write_text("x = 2\n", encoding="utf-8")
    (folder / "test_new.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")


def offered(view) -> bool:
    return bool(view and view.get("offer"))


def quiet_after_work(session, folder: Path, clock) -> None:
    """The tool worked (the first read takes the folder's state), changed the
    folder, and went quiet at its prompt."""
    feed(session, WORKING)
    assert not offered(read(session))
    change(folder)
    feed(session, IDLE)
    clock.t += FC.READ_EVERY_S + 1


# --------------------------------------------------------------------------- #
# The offer
# --------------------------------------------------------------------------- #
def test_a_recorded_tail_that_reads_idle_offers_the_press(repo, _clean):
    _m, s = terminal(repo)
    quiet_after_work(s, repo, _clean)
    assert s.activity().state.value == "idle"
    view = read(s)
    assert offered(view), view


def test_unknown_offers_nothing(repo, _clean):
    """An unknown state does not prove the work ended (``agent_state``)."""
    _m, s = terminal(repo)
    feed(s, WORKING)
    read(s)
    change(repo)
    feed(s, "\n" * 30 + UNKNOWN)
    _clean.t += FC.READ_EVERY_S + 1
    assert s.activity().state.value == "unknown"
    assert not offered(read(s))


@pytest.mark.parametrize("tail", [WORKING, BLOCKED])
def test_working_or_blocked_offers_nothing_and_takes_the_offer_away(repo, _clean, tail):
    _m, s = terminal(repo)
    quiet_after_work(s, repo, _clean)
    assert offered(read(s))
    feed(s, "\n" * 30 + tail)
    _clean.t += FC.READ_EVERY_S + 1
    assert s.activity().state.value in ("working", "blocked")
    assert not offered(read(s))


def test_a_folder_that_did_not_change_offers_nothing(repo, _clean):
    _m, s = terminal(repo)
    feed(s, WORKING)
    read(s)
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    assert not offered(read(s))


def test_quiet_with_nothing_printed_since_the_first_look_offers_nothing(repo, _clean):
    """The folder changed while the terminal printed nothing (the user's
    editor): not the tool's work."""
    _m, s = terminal(repo)
    feed(s, IDLE)
    read(s)
    change(repo)
    _clean.t += FC.READ_EVERY_S + 1
    assert not offered(read(s))


def test_a_folder_that_is_not_a_repository_is_never_offered(tmp_path, _clean, monkeypatch):
    calls: list[str] = []
    real = FC.snapshot

    def counted(folder):
        calls.append(folder)
        return real(folder)

    monkeypatch.setattr(FC, "snapshot", counted)
    folder = tmp_path / "plain"
    folder.mkdir()
    _m, s = terminal(folder)
    quiet_after_work(s, folder, _clean)
    assert not offered(read(s))
    feed(s, "\n> ")
    _clean.t += FC.READ_EVERY_S + 1
    assert not offered(read(s))
    assert len(calls) == 1  # looked at once: git is not asked again


def test_a_plain_shell_is_never_offered(repo, _clean):
    _m, s = terminal(repo, cli=None)
    feed(s, "PS C:\\work> ")
    read(s)
    change(repo)
    feed(s, "PS C:\\work> \n")
    _clean.t += FC.READ_EVERY_S + 1
    assert not offered(read(s))


def test_reading_is_paced_and_a_quiet_terminal_costs_no_git_read(repo, _clean, monkeypatch):
    calls: list[str] = []
    real = FC.snapshot

    def counted(folder):
        calls.append(folder)
        return real(folder)

    monkeypatch.setattr(FC, "snapshot", counted)
    _m, s = terminal(repo)
    quiet_after_work(s, repo, _clean)
    assert offered(read(s))
    assert len(calls) == 2  # the first look, then the quiet one
    for _ in range(5):  # quiet, nothing printed: no git read at all
        _clean.t += FC.READ_EVERY_S + 1
        read(s)
    assert len(calls) == 2
    feed(s, "\n> ")  # it printed while quiet: one read
    read(s)
    assert len(calls) == 3
    feed(s, "\n> ")  # it printed again, moments after that read: none
    _clean.t += 1
    read(s)
    assert len(calls) == 3
    _clean.t += FC.READ_EVERY_S
    read(s)
    assert len(calls) == 4


def test_reading_the_terminals_never_starts_a_check(repo, _clean, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a check ran by itself")

    monkeypatch.setattr(PROOF, "run_checks", refuse)
    _m, s = terminal(repo)
    quiet_after_work(s, repo, _clean)
    for _ in range(3):
        assert offered(read(s))
        _clean.t += FC.READ_EVERY_S + 1
    assert (FC.state_of(s.id) or {}).get("state") is None


def test_the_status_reader_reads_renames_and_new_files():
    out = "\0".join([
        "# branch.oid 0123abcd", "# branch.head main",
        "1 .M N... 100644 100644 100644 aaa bbb src/a b.py",
        "2 R. N... 100644 100644 100644 aaa bbb R100 new name.py", "old name.py",
        "? notes/new.txt", "u UU N... 100644 100644 100644 100644 a b c clash.py", "",
    ])
    head, entries = FC.parse_status(out)
    assert head == "0123abcd"
    assert entries == [(".M", "src/a b.py"), ("R.", "new name.py"), ("?", "notes/new.txt"), ("u", "clash.py")]


# --------------------------------------------------------------------------- #
# The press (through the real routes)
# --------------------------------------------------------------------------- #
@pytest.fixture
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


def keep(app, folder: Path, cmd: str) -> None:
    FD.save_checks(app.state.platform.engine, str(folder), {
        "command": cmd, "confirmed_at": "2026-12-10T10:00:00Z", "source": "chat"})


async def open_terminal(c, folder: Path) -> str:
    r = await c.post("/terminals", json={"cwd": str(folder), "agent_cli": "claude"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def activity_check(c, tid: str):
    r = await c.get("/terminals/activity")
    assert r.status_code == 200, r.text
    # GET /terminals/activity offloads folder_check.snapshot() to a background
    # refresh worker so polls never stall; wait for that worker and re-read
    # when a refresh was queued.
    if FC.has_pending():
        await asyncio.to_thread(FC.wait_pending)
        r = await c.get("/terminals/activity")
        assert r.status_code == 200, r.text
    return next((p.get("check") for p in r.json()["panes"] if p["id"] == tid), None)


async def done(c, tid: str):
    async def ready():
        got = await activity_check(c, tid)
        return got if got and got.get("state") == "done" else None

    return await until(ready, timeout=WAIT_S)


async def test_a_press_in_a_scratch_terminal_shows_the_count_line(app, repo, tools, _clean):
    keep(app, repo, command(tools))
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        s = app.state.platform.terminals.get(tid)
        feed(s, WORKING)
        assert not offered(await activity_check(c, tid))  # the first look
        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
        r = await c.post(f"/terminals/{tid}/check")
        assert r.status_code == 200, r.text
        assert r.json()["check"]["state"] == "checking"
        got = await done(c, tid)
        assert got["line"] == "Checked by Iron Jarvis: 1 test ran, 0 passed. 1 new file: `test_new.py`."
        assert got["tests"] == "failed" and got["ran"] == 1 and got["passed"] == 0
        assert not got.get("offer")  # the folder as it was at the check is the new baseline
        assert runs(tools) == 1
        # Nothing was sent to the terminal (the coding tool is never told).
        assert "Iron Jarvis" not in s.output_tail()
        app.state.platform.terminals.kill(tid)


async def test_what_the_check_itself_writes_in_the_folder_never_takes_its_line_away(app, repo, tools, _clean):
    """The test command writes an untracked file INTO the folder: the folder
    as the check left it is the new baseline, so a quiet redraw of the prompt
    keeps the line and offers nothing; a real change by the tool afterwards
    still offers the press."""
    keep(app, repo, command(tools, "artifact"))
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        s = app.state.platform.terminals.get(tid)
        feed(s, WORKING)
        assert not offered(await activity_check(c, tid))  # the first look
        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
        assert (await c.post(f"/terminals/{tid}/check")).json()["check"]["state"] == "checking"
        got = await done(c, tid)
        assert (repo / "artifact.snap").exists() and runs(tools) == 1
        line = got["line"]
        assert line.startswith("Checked by Iron Jarvis: 1 test ran, 0 passed.")
        for _ in range(2):
            feed(s, "\n> ")  # the quiet tool redraws its prompt
            _clean.t += FC.READ_EVERY_S + 1
            after = await activity_check(c, tid)
            assert after and after.get("state") == "done" and after.get("line") == line, after
            assert not offered(after)
        # The coding tool changes the folder again: offered, the old line goes.
        (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        again = await activity_check(c, tid)
        assert offered(again) and again.get("state") is None, again
        assert runs(tools) == 1
        app.state.platform.terminals.kill(tid)


async def _tool_prints_during_a_check(app, repo, tools, c, _clean, change_folder: bool, artifact: bool = False):
    """A check that runs until released (and leaves a file in the folder when
    ``artifact``); while it runs the coding tool works (and changes the folder
    when ``change_folder``) and goes quiet again."""
    keep(app, repo, command(tools, "gate", *(["artifact"] if artifact else [])))
    tid = await open_terminal(c, repo)
    s = app.state.platform.terminals.get(tid)
    feed(s, WORKING)
    assert not offered(await activity_check(c, tid))  # the first look
    change(repo)
    feed(s, IDLE)
    _clean.t += FC.READ_EVERY_S + 1
    assert offered(await activity_check(c, tid))
    assert (await c.post(f"/terminals/{tid}/check")).json()["check"]["state"] == "checking"
    await until(lambda: (tools / "started.txt").exists(), timeout=WAIT_S)
    feed(s, WORKING)
    if change_folder:
        (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
        (repo / "later.py").write_text("y = 1\n", encoding="utf-8")
    feed(s, IDLE)
    (tools / "release.txt").write_text("go", encoding="utf-8")
    got = await done(c, tid)
    assert got["line"].startswith("Checked by Iron Jarvis: 1 test ran, 0 passed."), got
    assert runs(tools) == 1
    feed(s, "\n> ")  # the quiet tool redraws its prompt
    _clean.t += FC.READ_EVERY_S + 1
    return tid, got, await activity_check(c, tid)


async def test_a_change_the_tool_makes_while_the_check_runs_takes_the_line_away(app, repo, tools, _clean):
    """The check covered the folder as it was when it began: a change the
    coding tool makes WHILE it runs is not called checked. After a quiet
    redraw the press is offered again and the old line is gone."""
    async with client(app) as c:
        tid, _got, after = await _tool_prints_during_a_check(app, repo, tools, c, _clean, change_folder=True)
        assert offered(after) and after.get("state") is None, after
        assert runs(tools) == 1  # offered, never run by itself
        app.state.platform.terminals.kill(tid)


async def test_a_tool_that_printed_during_the_check_but_changed_nothing_keeps_the_line(app, repo, tools, _clean):
    """The other side of the same rule: printing alone is not a change, so the
    line stays and nothing is offered."""
    async with client(app) as c:
        tid, got, after = await _tool_prints_during_a_check(app, repo, tools, c, _clean, change_folder=False)
        assert after and after.get("state") == "done" and after.get("line") == got["line"], after
        assert not offered(after)
        app.state.platform.terminals.kill(tid)


async def test_what_the_check_wrote_while_the_tool_printed_cannot_be_told_apart_so_the_line_goes(
        app, repo, tools, _clean):
    """The tool printed while the check ran and the test command left a file:
    Iron Jarvis cannot tell the tool's changes from the check's own, so it
    says less (the press again), never more."""
    async with client(app) as c:
        tid, _got, after = await _tool_prints_during_a_check(app, repo, tools, c, _clean, change_folder=False,
                                                              artifact=True)
        assert (repo / "artifact.snap").exists()
        assert offered(after) and after.get("state") is None, after
        app.state.platform.terminals.kill(tid)


# --------------------------------------------------------------------------- #
# Review round 3: a check that never ran its tests never moves the baseline,
# and a line goes as soon as the folder changes, whatever the tool is doing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("how", ["stop", "emergency", "start", "timeout", "emergency_at_press", "no_command"])
async def test_a_check_that_never_ran_its_tests_leaves_the_change_offered(app, repo, tools, _clean, monkeypatch,
                                                                          how):
    """Every way a pressed check ends without its tests running (the side
    line's Stop and Emergency stop while it runs, a command that could not
    start, a run that hit its time limit, Emergency stop already on at the
    press, a folder with no test command): the changes it never checked are
    still changes, so the press is offered again on the next quiet read with
    nothing printed meanwhile (the "Not checked" line stays beside it), and
    still after × and a quiet redraw of the prompt. Nothing runs by itself."""
    from iron_jarvis.agents.orchestrator import Orchestrator

    if how == "start":
        def boom(*_a, **_k):
            raise OSError("the command could not start")

        monkeypatch.setattr(PROOF, "run_checks", boom)
    elif how == "timeout":
        monkeypatch.setattr(PROOF, "run_checks", lambda *_a, **_k: PROOF.RunResult(started=True, timed_out=True))
    if how != "no_command":
        keep(app, repo, command(tools, "sleep"))
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        s = app.state.platform.terminals.get(tid)
        feed(s, WORKING)
        assert not offered(await activity_check(c, tid))  # the first look
        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
        if how == "emergency_at_press":
            app.state.platform.config.autonomy_kill_switch = True
        pressed = (await c.post(f"/terminals/{tid}/check")).json()["check"]
        if how in ("emergency_at_press", "no_command"):
            # A press that runs nothing: its line at once.
            assert pressed["state"] == "done", pressed
            app.state.platform.config.autonomy_kill_switch = False
        else:
            assert pressed["state"] == "checking", pressed
        if how in ("stop", "emergency"):
            await until(lambda: (tools / "started.txt").exists(), timeout=WAIT_S)
            if how == "stop":
                assert (await c.post(f"/terminals/{tid}/check/stop")).json()["stopped"] is True
            else:
                await asyncio.to_thread(Orchestrator(app.state.platform).stop_unattended)
        got = await done(c, tid)
        assert got["tests"] == "not_run", got
        assert got["line"].startswith("Not checked:"), got
        line = got["line"]
        _clean.t += FC.READ_EVERY_S + 1
        again = await activity_check(c, tid)
        assert offered(again), f"never-checked change not offered again: {again}"
        assert again.get("state") == "done" and again.get("line") == line, again
        from iron_jarvis.settings.records_build import terminal_check_answer

        said = await asyncio.to_thread(terminal_check_answer, app.state.platform, "any")
        assert line in said.output and FC.OFFERED_AGAIN_WORDS in said.output, said.output
        assert (await c.post(f"/terminals/{tid}/check/dismiss")).status_code == 200
        for _ in range(2):
            feed(s, "\n> ")  # the quiet tool redraws its prompt
            _clean.t += FC.READ_EVERY_S + 1
            after = await activity_check(c, tid)
            assert offered(after) and after.get("state") is None, after
        assert not (tools / "finished.txt").exists()
        assert runs(tools) == (1 if how in ("stop", "emergency") else 0)
        app.state.platform.terminals.kill(tid)


async def _checked_line(app, repo, tools, c, _clean, cli: "str | None" = "claude"):
    """A finished check whose line stands (the tool printed nothing while it
    ran). ``cli`` None: a plain shell, opened without a coding tool."""
    keep(app, repo, command(tools))
    body = {"cwd": str(repo), **({"agent_cli": cli} if cli else {})}
    r = await c.post("/terminals", json=body)
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    s = app.state.platform.terminals.get(tid)
    if cli:
        feed(s, WORKING)
        assert not offered(await activity_check(c, tid))  # the first look
        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
    assert (await c.post(f"/terminals/{tid}/check")).json()["check"]["state"] == "checking"
    got = await done(c, tid)
    assert got["line"].startswith("Checked by Iron Jarvis: 1 test ran, 0 passed."), got
    return tid, s, got


@pytest.mark.parametrize("tail,cli", [(WORKING, "claude"), (BLOCKED, "claude"), (UNKNOWN, "claude"),
                                      ("$ vim app.py\n", None)])
async def test_a_change_made_while_the_tool_is_not_quiet_takes_the_line_away(app, repo, tools, _clean, tail, cli):
    """After a check, the tool works again (or waits for an answer, or cannot
    be told, or the terminal is a plain shell) and changes the folder: the old
    line goes on the next paced read, without waiting for the tool to go
    quiet, and nothing is offered until it does. Chat no longer repeats the
    old line as the folder's check."""
    from iron_jarvis.settings.records_build import terminal_check_answer

    async with client(app) as c:
        tid, s, got = await _checked_line(app, repo, tools, c, _clean, cli)
        feed(s, "\n" * 30 + tail)
        assert s.activity().state.value not in FC.QUIET
        (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
        (repo / "more.py").write_text("y = 1\n", encoding="utf-8")
        _clean.t += FC.READ_EVERY_S + 1
        after = await activity_check(c, tid)
        assert not (after or {}).get("state"), f"STALE line while not quiet: {after}"
        assert not offered(after)
        said = await asyncio.to_thread(terminal_check_answer, app.state.platform, "any")
        assert got["line"] not in said.output, said.output
        assert "has no check of this terminal's folder as it is now" in said.output, said.output
        if cli:
            feed(s, WORKING + IDLE)  # the tool carries on, then goes quiet
            assert s.activity().state.value in FC.QUIET
            _clean.t += FC.READ_EVERY_S + 1
            assert offered(await activity_check(c, tid))
        assert runs(tools) == 1
        app.state.platform.terminals.kill(tid)


async def test_a_tool_that_works_without_changing_the_folder_keeps_the_line(app, repo, tools, _clean,
                                                                           monkeypatch):
    """The other side: the tool prints while working but changes nothing, so
    the line stays (one paced git read per print, none while nothing prints)."""
    async with client(app) as c:
        tid, s, got = await _checked_line(app, repo, tools, c, _clean)
        calls = []
        real = FC.snapshot

        def counted(folder):
            calls.append(folder)
            return real(folder)

        monkeypatch.setattr(FC, "snapshot", counted)
        feed(s, WORKING)
        _clean.t += FC.READ_EVERY_S + 1
        after = await activity_check(c, tid)
        assert after and after.get("state") == "done" and after.get("line") == got["line"], after
        assert len(calls) == 1
        for _ in range(3):  # nothing printed: no git read at all
            _clean.t += FC.READ_EVERY_S + 1
            assert (await activity_check(c, tid)).get("line") == got["line"]
        assert len(calls) == 1
        app.state.platform.terminals.kill(tid)


async def test_chat_says_the_folder_changed_since_the_check_before_any_read(app, repo, tools, _clean):
    """Chat looks at the folder itself (one bounded git read) rather than
    trusting the side line: a change made after the check, before anything
    read the terminals, is said, and the line is never given as the folder's
    state now."""
    from iron_jarvis.settings.records_build import terminal_check_answer

    async with client(app) as c:
        tid, s, got = await _checked_line(app, repo, tools, c, _clean)
        same = await asyncio.to_thread(terminal_check_answer, app.state.platform, "any")
        assert got["line"] in same.output and "changed since" not in same.output, same.output
        (repo / "app.py").write_text("x = 4\n", encoding="utf-8")
        said = await asyncio.to_thread(terminal_check_answer, app.state.platform, "any")
        assert got["line"] in said.output and FC.CHANGED_SINCE_WORDS in said.output, said.output
        assert said.data["check"]["changed_since"] is True
        app.state.platform.terminals.kill(tid)


async def test_a_terminal_opened_during_a_slow_activity_read_keeps_its_check(app, repo, _clean, monkeypatch):
    """The activity read forgets only terminals that are closed WHEN IT
    PRUNES, never ones missing from the list it took at its start: a
    terminal opened and pressed while another terminal's folder was being
    read keeps its state and its running check."""
    real = FC.snapshot
    born: dict = {}

    def slow(folder):
        if not born:
            # While this read runs, another terminal is opened and pressed.
            born["s"] = s2 = app.state.platform.terminals.create(cwd=str(repo), backend=FakeBackend(),
                                                                 agent_cli="claude")
            with FC._LOCK:
                FC._pane(s2.id, str(repo)).ask = "a question on the new terminal"
        return real(folder)

    async with client(app) as c:
        tid = await open_terminal(c, repo)
        monkeypatch.setattr(FC, "snapshot", slow)
        await activity_check(c, tid)  # the first look reads the folder (slow)
        s2 = born["s"]
        assert s2.id in FC._PANES, "the new terminal's check state was forgotten"
        assert FC.state_of(s2.id)["state"] == "ask"
        # A terminal that is not open is still forgotten by the next read.
        with FC._LOCK:
            FC._pane("term_closed00000", str(repo))
        await activity_check(c, tid)
        assert "term_closed00000" not in FC._PANES and s2.id in FC._PANES
        app.state.platform.terminals.kill(s2.id)
        app.state.platform.terminals.kill(tid)


async def test_a_proposed_command_is_shown_first_and_runs_only_on_its_yes(app, repo, tools, _clean):
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    cmd = command(tools)
    (hdir / "plugins.toml").write_text(f"[[checks]]\ncommand = '{cmd}'\n", encoding="utf-8")
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        r = await c.post(f"/terminals/{tid}/check")
        view = r.json()["check"]
        assert view["state"] == "ask" and view["command"] == cmd
        assert view["line"] == f"Run `{cmd}` in this folder?"
        assert runs(tools) == 0
        bad = await c.post(f"/terminals/{tid}/check", json={"command": cmd + " --other"})
        assert bad.status_code == 409 and bad.json()["detail"] == FC.COMMAND_CHANGED
        assert runs(tools) == 0
        ok = await c.post(f"/terminals/{tid}/check", json={"command": cmd})
        assert ok.status_code == 200 and ok.json()["check"]["state"] == "checking"
        await done(c, tid)
        assert runs(tools) == 1
        # The yes is this terminal's only: Build › Code still asks its own question.
        assert FD.read_checks(app.state.platform.engine, str(repo)) is None
        # A second press in the same terminal runs the command it said yes to.
        again = await c.post(f"/terminals/{tid}/check")
        assert again.json()["check"]["state"] == "checking"

        async def two():
            return runs(tools) == 2 and ((await activity_check(c, tid)) or {}).get("state") == "done"

        await until(two, timeout=WAIT_S)
        app.state.platform.terminals.kill(tid)


async def test_a_proposed_command_no_card_can_show_exactly_never_runs_from_a_press(app, repo, tools, _clean):
    """H-25: the press asks the one rule (``proof.why_not_shown_exactly``): a
    command the side line cannot show exactly as it runs is refused in its
    words, whether the press names it or not, and nothing runs."""
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    cmd = command(tools) + " `quick`"
    (hdir / "plugins.toml").write_text(f"[[checks]]\ncommand = '{cmd}'\n", encoding="utf-8")
    assert PROOF.decide(app.state.platform.engine, str(repo)) == {"state": "ask", "command": cmd}
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        first = await c.post(f"/terminals/{tid}/check")
        named = await c.post(f"/terminals/{tid}/check", json={"command": cmd})
        assert first.status_code == 409 and first.json()["detail"] == PROOF.NOT_SHOWN_BACKTICK
        assert named.status_code == 409 and named.json()["detail"] == PROOF.NOT_SHOWN_BACKTICK
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_not_now_takes_the_question_away_and_runs_nothing(app, repo, tools, _clean):
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    (hdir / "plugins.toml").write_text(f"[[checks]]\ncommand = '{command(tools)}'\n", encoding="utf-8")
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        await c.post(f"/terminals/{tid}/check")
        r = await c.post(f"/terminals/{tid}/check/dismiss")
        assert r.json()["check"] is None
        assert await activity_check(c, tid) is None
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_the_folders_own_finish_file_turns_it_off(app, repo, tools, _clean):
    keep(app, repo, command(tools))
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    (hdir / "finish.toml").write_text("enabled = false\n", encoding="utf-8")
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        view = (await c.post(f"/terminals/{tid}/check")).json()["check"]
        assert view["state"] == "done" and view["tests"] == "off"
        assert view["line"].startswith("Not checked: this folder's own finish.toml")
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_a_folder_that_turns_checks_off_is_offered_again_only_after_the_tool_prints(app, repo, tools,
                                                                                         _clean):
    """A press in a folder whose own finish.toml turns checks off can only
    say so again, so the press is not offered again while nothing is printed;
    it comes back once the tool works and goes quiet again."""
    keep(app, repo, command(tools))
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    (hdir / "finish.toml").write_text("enabled = false\n", encoding="utf-8")
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        s = app.state.platform.terminals.get(tid)
        feed(s, WORKING)
        assert not offered(await activity_check(c, tid))  # the first look
        change(repo)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
        assert (await c.post(f"/terminals/{tid}/check")).json()["check"]["tests"] == "off"
        _clean.t += FC.READ_EVERY_S + 1
        assert not offered(await activity_check(c, tid))
        feed(s, WORKING)
        await activity_check(c, tid)
        feed(s, IDLE)
        _clean.t += FC.READ_EVERY_S + 1
        assert offered(await activity_check(c, tid))
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_a_folder_with_no_test_command_says_so(app, repo, _clean):
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        view = (await c.post(f"/terminals/{tid}/check")).json()["check"]
        assert view["line"] == "Not checked: Iron Jarvis found no test command for this folder."
        app.state.platform.terminals.kill(tid)


async def _long(app, repo, tools, c) -> str:
    keep(app, repo, command(tools, "sleep"))
    tid = await open_terminal(c, repo)
    r = await c.post(f"/terminals/{tid}/check")
    assert r.json()["check"]["state"] == "checking"
    await until(lambda: (tools / "started.txt").exists(), timeout=WAIT_S)
    return tid


async def test_emergency_stop_ends_a_running_check(app, repo, tools, _clean):
    from iron_jarvis.agents.orchestrator import Orchestrator

    async with client(app) as c:
        tid = await _long(app, repo, tools, c)
        stopped = await asyncio.to_thread(Orchestrator(app.state.platform).stop_unattended)
        assert f"terminal_check:{tid}" in stopped
        got = await done(c, tid)
        assert got["tests"] == "not_run" and got["why"] == "emergency"
        assert got["line"] == "Not checked: Emergency stop is on."
        assert not (tools / "finished.txt").exists()
        app.state.platform.terminals.kill(tid)


async def test_a_press_under_emergency_stop_runs_nothing(app, repo, tools, _clean):
    keep(app, repo, command(tools))
    app.state.platform.config.autonomy_kill_switch = True
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        view = (await c.post(f"/terminals/{tid}/check")).json()["check"]
        assert view["line"] == "Not checked: Emergency stop is on."
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_emergency_stop_turned_on_after_the_press_runs_nothing(app, repo, tools, _clean, monkeypatch):
    """Emergency stop turned on after the press and before the command starts
    (here: while the folder is looked at) is read right before the start."""
    keep(app, repo, command(tools))
    real = FC.snapshot

    def flip(folder):
        app.state.platform.config.autonomy_kill_switch = True
        return real(folder)

    monkeypatch.setattr(FC, "snapshot", flip)
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        assert (await c.post(f"/terminals/{tid}/check")).json()["check"]["state"] == "checking"
        got = await done(c, tid)
        assert got["why"] == "emergency" and got["line"] == "Not checked: Emergency stop is on."
        assert runs(tools) == 0
        app.state.platform.terminals.kill(tid)


async def test_the_stop_press_ends_a_running_check(app, repo, tools, _clean):
    async with client(app) as c:
        tid = await _long(app, repo, tools, c)
        r = await c.post(f"/terminals/{tid}/check/stop")
        assert r.json()["stopped"] is True
        got = await done(c, tid)
        assert got["why"] == "stopped" and got["line"] == "Not checked: you stopped the check."
        assert not (tools / "finished.txt").exists()
        app.state.platform.terminals.kill(tid)


async def test_closing_the_terminal_stops_its_check(app, repo, tools, _clean):
    async with client(app) as c:
        tid = await _long(app, repo, tools, c)
        run = FC._PANES[tid].run
        r = await c.delete(f"/terminals/{tid}")
        assert r.json()["killed"] is True
        assert run.stop.is_set() and run.why == "gone"
        assert tid not in FC._PANES
        await until(lambda: getattr(run, "task", None) is not None and run.task.done(), timeout=WAIT_S)
        assert not (tools / "finished.txt").exists()


async def test_iron_jarvis_closing_stops_a_running_check(app, repo, tools, _clean):
    async with client(app) as c:
        tid = await _long(app, repo, tools, c)
        run = FC._PANES[tid].run
        app.state.platform.terminals.kill_all()
        assert run.stop.is_set() and run.why == "closing"
        await until(lambda: run.task.done(), timeout=WAIT_S)
        assert not (tools / "finished.txt").exists()


async def test_two_presses_start_one_check(app, repo, tools, _clean):
    keep(app, repo, command(tools))
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        a, b = await asyncio.gather(c.post(f"/terminals/{tid}/check"), c.post(f"/terminals/{tid}/check"))
        assert a.json()["check"]["state"] == "checking" and b.json()["check"]["state"] == "checking"
        await done(c, tid)
        assert runs(tools) == 1
        app.state.platform.terminals.kill(tid)


async def test_a_press_on_a_terminal_that_is_not_open_is_refused(app, _clean):
    async with client(app) as c:
        r = await c.post("/terminals/nope/check")
        assert r.status_code == 404 and r.json()["detail"] == "That terminal is not open."


# --------------------------------------------------------------------------- #
# Chat reads the same record
# --------------------------------------------------------------------------- #
async def test_chat_reads_a_terminals_check_from_iron_jarviss_own_record(app, repo, tools, _clean):
    """"Did the tests pass in my Claude Code terminal?" is answered from the
    side line's record (``coding_reply_check`` with ``terminal``), and before
    any check it says where the press is (it never starts one)."""
    from iron_jarvis.settings import records_build as RB

    p = app.state.platform
    tool = next(t for t in RB.build_record_tools(p) if t.name == "coding_reply_check")
    assert "terminal" in tool.input_schema["properties"]
    keep(app, repo, command(tools))
    async with client(app) as c:
        tid = await open_terminal(c, repo)
        await c.patch(f"/terminals/{tid}", json={"name": "builder"})
        before = await tool.execute({"terminal": "builder"}, None)
        assert before.ok and before.data["check"] is None
        assert "has no check of this terminal's folder as it is now" in before.output
        assert "Check this folder" in before.output
        assert runs(tools) == 0
        await c.post(f"/terminals/{tid}/check")
        got = await done(c, tid)
        after = await tool.execute({"terminal": "any"}, None)
        assert after.ok and after.data["terminal"] == tid
        assert after.output == (f"Build terminal \"builder\" in {repo}: {got['line']} (Iron Jarvis's own record, "
                                f"written {got['at']}.)")
        missing = await tool.execute({"terminal": "no such terminal"}, None)
        assert not missing.ok and missing.error == "There is no open Build terminal that matches."
        # Chat cannot press it, so its answer opens THAT terminal on Build
        # (where the press and the line are): before a check and after one.
        from iron_jarvis.daemon.doors import door_for

        want = {"href": f"/terminals?focus={tid}", "label": "Open the terminal on Build"}
        assert door_for("coding_reply_check", before) == want
        assert door_for("coding_reply_check", after) == want
        # From a paired phone: the words every /terminals route gives it,
        # and no terminal's name or folder.
        from iron_jarvis.phone.allowed import TERMINALS_PC_ONLY
        from iron_jarvis.phone.context import as_phone

        with as_phone("phone_test1", "Test phone", True):
            phoned = await tool.execute({"terminal": "builder"}, None)
        assert not phoned.ok and phoned.error == TERMINALS_PC_ONLY
        assert "builder" not in str(phoned.output or "") and str(repo) not in str(phoned.output or "")
        assert door_for("coding_reply_check", phoned) is None
        p.terminals.kill(tid)


def test_a_terminal_door_is_built_from_a_terminal_id_only():
    """The door is built from the terminal's id alone (``term_<hex>``); any
    other text, or a Build › Code answer (no terminal), opens no door."""
    from iron_jarvis.daemon.doors import door_for

    def res(data):
        return SimpleNamespace(ok=True, data=data, output="")

    assert door_for("coding_reply_check", res({"terminal": "term_0123abcd4567"}))["href"] == (
        "/terminals?focus=term_0123abcd4567")
    for bad in ("term_x/../settings", "/settings", "term_", "chat_abcd1234", "", None, 7,
                "term_abcd&focus=other"):
        assert door_for("coding_reply_check", res({"terminal": bad})) is None, bad
    assert door_for("coding_reply_check", res({"session": "chat_abcd1234", "tests": "passed"})) is None
    assert door_for("coding_reply_check", res(None)) is None
