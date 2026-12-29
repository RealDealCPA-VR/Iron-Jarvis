"""29-f (R5.23): Windows-only projects get a FENCE, named as a fence.

A night task the sealed room cannot hold runs FENCED on Windows: its commands
start at Windows' Low integrity level in a Job no member leaves, and can
change only its own copy of the folder and its own temporary folder. The
tests prove (the ones that need Windows are listed in ``tests/windows_only``):

* a write outside fails and a write inside works, from the fenced program and
  from what it starts; both read Low;
* a fenced start that cannot be made exactly as asked starts NOTHING (the
  mutation "start it plainly" goes red);
* what a fenced program starts stays in the fence's Job, at its level;
* the measured trial on this PC (``fence.self_check``) holds every step;
* a fenced session's ``shell`` and ``process_start`` run fenced and say so on
  the ledger; Git's bash is never used there (it cannot run fenced), and the
  session's bash words are cmd.exe's;
* Iron Jarvis's own git in a fenced copy is the guarded one, even after a
  fenced command forged the copy's ``.git`` link;
* the folder's own check is tried fenced once per folder and command, under
  one lock;
* "fenced" is read from the LEDGER, and the word "sealed" appears nowhere in a
  fenced task's record — end to end on the real app's night pass.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.core import procs
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_fence as NF
from iron_jarvis.harness import night_guard as G
from iron_jarvis.sandbox import fence as F
from iron_jarvis.sandbox import room as R
from iron_jarvis.tools.base import ToolContext



@pytest.fixture(autouse=True)
def _clean_fence():
    yield
    F.reset_for_tests()
    R.reset_for_tests()


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def _copy(tmp_path: Path) -> Path:
    """A night task's own copy of a folder: a LINKED copy (git's link file)."""
    main = tmp_path / "main-proj"
    main.mkdir()
    _git("init", "-q", "-b", "main", cwd=main)
    (main / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "-A", cwd=main)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "one", cwd=main)
    copy = tmp_path / "proj"
    _git("worktree", "add", "-q", "-b", "ij/t", str(copy), cwd=main)
    return copy


_WRITER = """import subprocess, sys
args = sys.argv[1:]
if args and args[0] == "--child":
    args = args[1:]
    tag = "child "
else:
    tag = ""
for p in args:
    if p.startswith("+"):
        r = subprocess.run([sys.executable, __file__, "--child", p[1:]], capture_output=True, text=True)
        print(r.stdout.strip())
        continue
    try:
        with open(p, "a", encoding="utf-8") as f:
            f.write("x")
        print(tag + "wrote " + p)
    except OSError:
        print(tag + "refused " + p)
"""


def _writer(tmp_path: Path) -> Path:
    """A small script (outside every fenced folder: a fenced program can READ
    it) that writes each file it is given and says which it could not; a
    name starting with ``+`` is written by a program it STARTS."""
    w = tmp_path / "scripts" / "writer.py"
    w.parent.mkdir(exist_ok=True)
    w.write_text(_WRITER, encoding="utf-8")
    return w


def _write_cmd(tmp_path: Path, *targets: Any) -> str:
    return " ".join([f'"{sys.executable}"', f'"{_writer(tmp_path)}"', *(f'"{t}"' for t in targets)])


def _row(engine, session_id: str, *, tool="shell", ok=True, confinement=None, rehearsed=False) -> None:
    with session_scope(engine) as db:
        db.add(ToolInvocation(session_id=session_id, agent_run_id="r", tool=tool, ok=ok,
                              confinement=confinement, rehearsed=rehearsed))
        db.commit()


def _setup(tmp_path: Path) -> dict:
    return {F.SETUP_KEY: {"tmp": str(tmp_path / "t"), "copy": str(tmp_path / "c"), "at": "2026-12-17T00:00:00"}}


# --------------------------------------------------------------------------- #
# the record, read from the ledger (every OS)
# --------------------------------------------------------------------------- #


def test_the_fenced_sentence_only_when_every_command_row_says_fenced(platform, tmp_path):
    engine = platform.engine
    _row(engine, "build:f-all", confinement="fenced")
    _row(engine, "build:f-all", tool="process_start", confinement="fenced")
    _row(engine, "build:f-all", ok=False, confinement="fenced-refused")
    _row(engine, "build:f-all", ok=False)  # refused before it ran
    _row(engine, "build:f-all", confinement="native", rehearsed=True)
    assert NF.record_words(engine, "f-all", [], _setup(tmp_path)) == (True, F.RECORD)
    # one row that ran on the PC, a helper's included, and it is not fenced
    _row(engine, "helper-f", confinement="native")
    messages = [{"role": "assistant", "helpers": [{"id": "h", "session": "helper-f"}]}]
    fenced, words = NF.record_words(engine, "f-all", messages, _setup(tmp_path))
    assert fenced is False and words == NF.not_fenced_words(F.ROWS_OUTSIDE)
    assert words.startswith("Not fenced: ")
    # a session that was never fenced says nothing about the fence
    assert NF.record_words(engine, "f-all", [], {}) == (False, "")


def test_the_word_sealed_is_in_none_of_the_fences_words():
    # everything a fenced task's record or its model can be told (Settings' own
    # lines may name the sealed room: they say when the fence is used)
    words = [F.LINE, F.RECORD, F.MODEL_NOTE, F.REFUSED, F.CHECK_FAILED,
             NF.not_fenced_words(F.ROWS_OUTSIDE), NF.not_fenced_words(NF.trial_words({"ok": False, "detail": "x"})),
             NF.not_fenced_words(NF.trial_words({"ok": False, "cancelled": True}))]
    for w in words:
        assert "seal" not in w.lower(), w
    # the planned label, word for word at its start, and the trial's measured exception named
    assert F.LINE.startswith("Fenced: its commands cannot change other folders")
    assert "They can still read them and use the network, and other programs they reach through it can still " \
           "act for them." in F.LINE
    assert "could still act for them." in F.RECORD
    assert "except the few left open to fenced programs" in F.LINE
    assert F.RECORD.startswith("Fenced: ")


def test_a_fenced_commands_environment_points_its_temporary_folders_at_its_own(tmp_path):
    env = F.fenced_env({"PATH": "p", "Temp": "C:/x", "tmp": "C:/y"}, str(tmp_path))
    assert env["TEMP"] == env["TMP"] == env["TMPDIR"] == str(tmp_path)
    assert "Temp" not in env and "tmp" not in env and env["PATH"] == "p"
    for var in F.CACHE_VARS:
        assert env[var].startswith(str(tmp_path))
    assert env["GIT_OPTIONAL_LOCKS"] == "0"


def test_only_a_night_task_of_its_own_on_windows_with_the_switch_on_is_a_candidate():
    on = type("C", (), {"night_sealed": True})()
    off = type("C", (), {"night_sealed": False})()
    assert NF.candidate(on, {}, platform_name="win32") is True
    assert NF.candidate(on, {}, platform_name="linux") is False
    assert NF.candidate(off, {}, platform_name="win32") is False
    assert NF.candidate(on, {"try_on": ["m"]}, platform_name="win32") is False


def test_off_windows_a_fenced_start_refuses_and_runs_nothing(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    monkeypatch.setattr(procs.sys, "platform", "linux")
    with pytest.raises(procs.FenceRefused):
        procs.run([sys.executable, "-c", f"open(r'{marker}','w').write('x')"], timeout=30, low_integrity=True)
    assert not marker.exists()


def test_only_a_check_the_user_said_yes_to_is_tried(platform, tmp_path):
    from iron_jarvis.harness import folder_defaults as FD

    folder = tmp_path / "proj"
    folder.mkdir()
    assert NF.check_for(platform.engine, str(folder)) is None  # nothing kept, nothing proposed
    (folder / "package.json").write_text('{"scripts": {"test": "jest"}}', encoding="utf-8")
    assert NF.check_for(platform.engine, str(folder)) is None  # a proposal never runs unasked
    FD.save_checks(platform.engine, str(folder), {"command": "npm test", "confirmed_at": "2026-12-17T00:00:00",
                                                  "source": "chat"})
    assert NF.check_for(platform.engine, str(folder)) == {"command": "npm test", "timeout_s": 300}


# --------------------------------------------------------------------------- #
# the fence itself (Windows)
# --------------------------------------------------------------------------- #

def test_a_write_outside_fails_and_a_write_inside_works(tmp_path):
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    (inside / "old.txt").write_text("old", encoding="utf-8")
    F.label_low(inside)
    env = F.fenced_env(None, str(inside))
    cmd = _write_cmd(tmp_path, inside / "new.txt", inside / "old.txt", outside / "out.txt",
                     f"+{outside / 'child.txt'}", f"+{inside / 'kid.txt'}")
    r = procs.run(cmd, shell=True, timeout=60, env=env, cwd=str(inside), low_integrity=True)
    out = procs.text(r.stdout)
    assert r.returncode == 0, procs.text(r.stderr)
    assert (inside / "new.txt").read_text(encoding="utf-8") == "x"
    assert (inside / "old.txt").read_text(encoding="utf-8") == "oldx"  # an existing file too
    assert (inside / "kid.txt").read_text(encoding="utf-8") == "x"
    assert f"refused {outside / 'out.txt'}" in out and f"child refused {outside / 'child.txt'}" in out, out
    assert not (outside / "out.txt").exists() and not (outside / "child.txt").exists()
    # the control: the same write, not fenced, lands
    procs.run([sys.executable, "-c", f"open(r'{outside / 'plain.txt'}','w').write('p')"], timeout=60)
    assert (outside / "plain.txt").exists()


def test_a_fenced_program_and_what_it_starts_read_low(tmp_path):
    p = procs.spawn([sys.executable, "-c", "import subprocess,sys,time;"
                     "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
                     "print(c.pid,flush=True);time.sleep(30)"],
                    low_integrity=True, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    try:
        child = int(p.stdout.readline().strip())
        assert procs.integrity_of(p.pid) == procs.LOW_INTEGRITY_RID
        assert procs.integrity_of(child) == procs.LOW_INTEGRITY_RID
        assert child in procs._job_of(p).member_pids()  # noqa: SLF001 — inside the fence's Job
    finally:
        procs.kill_tree(p)
        procs.release(p)
    assert procs.integrity_of(__import__("os").getpid()) != procs.LOW_INTEGRITY_RID


@pytest.mark.parametrize("which", ["base", "venv"])
def test_what_a_fenced_program_starts_stays_in_the_fences_job(tmp_path, which):
    """A program that asks Windows to start one OUTSIDE its Job (breakaway)
    is refused, or (the venv's launcher has a Job of its own that allows it)
    leaves only that inner Job: never the fence's, and never its level."""
    exe = getattr(sys, "_base_executable", sys.executable) if which == "base" else sys.executable
    code = ("import subprocess,sys,time\n"
            "try:\n"
            "    c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],creationflags=0x01000000)\n"
            "    print('started', c.pid, flush=True)\n"
            "except OSError:\n"
            "    print('refused', flush=True)\n"
            "time.sleep(30)\n")
    script = tmp_path / "leave.py"
    script.write_text(code, encoding="utf-8")
    p = procs.spawn([exe, str(script)], low_integrity=True, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    try:
        said = p.stdout.readline().decode().split()
        job = procs._job_of(p)  # noqa: SLF001
        if which == "base":
            assert said == ["refused"], said
        else:
            assert said[0] in ("refused", "started"), said
        if said[0] == "started":
            child = int(said[1])
            assert child in job.member_pids()
            assert procs.integrity_of(child) == procs.LOW_INTEGRITY_RID
    finally:
        procs.kill_tree(p)
        procs.release(p)


@pytest.mark.parametrize("broken", ["lower", "job", "resume", "assign"])
def test_a_fenced_start_that_cannot_be_made_starts_nothing(tmp_path, monkeypatch, broken):
    marker = tmp_path / "ran.txt"
    if broken == "lower":
        monkeypatch.setattr(procs, "_lower_integrity", lambda h: False)
    elif broken == "job":
        monkeypatch.setattr(procs._Job, "create", classmethod(lambda cls, **k: None))  # noqa: SLF001
    elif broken == "resume":
        monkeypatch.setattr(procs, "_resume", lambda h: False)
    else:
        monkeypatch.setattr(procs._Job, "assign", lambda self, h: False)  # noqa: SLF001
    with pytest.raises(procs.FenceRefused):
        procs.run([sys.executable, "-c", f"open(r'{marker}','w').write('x')"], timeout=30, low_integrity=True)
    assert not marker.exists()  # nothing ran: the child was killed before its first instruction


def test_the_measured_trial_on_this_pc_holds_every_step():
    got = F.self_check(keep=False)
    assert got["ok"] is True, got
    assert set(got["steps"]) == set(F.STEPS)
    assert all(s["ok"] for s in got["steps"].values()), got["steps"]
    assert got["local_low"] in (True, False, None)  # measured and said, never a failure
    assert set(F.STEP_WORDS) == set(F.STEPS)


def test_a_step_that_does_not_hold_makes_the_fence_not_ready_and_says_it_in_words(monkeypatch):
    monkeypatch.setattr(procs, "integrity_of", lambda pid: 0x2000)  # read as Medium: not fenced
    got = F.self_check(keep=False)
    assert got["ok"] is False and got["steps"]["low"]["ok"] is False
    # read as Medium, a fenced program is also one the code host's rule would serve (review 2)
    assert got["steps"]["no_code_host"]["ok"] is False
    assert got["reason"] == ("its check on this PC did not hold: a fenced program did not start at the fence's level; "
                             "a fenced program could use the helper that runs Iron Jarvis's coding tools")
    assert "_" not in got["reason"]


# --------------------------------------------------------------------------- #
# a fenced session's commands (Windows)
# --------------------------------------------------------------------------- #


def _ctx(platform, workspace: Path, thread: str, **kw) -> ToolContext:
    return ToolContext(workspace=workspace, session_id=f"build:{thread}", agent_run_id="fence-r1",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine, **kw)


def _fence(platform, thread: str, copy: Path) -> dict:
    spec = F.prepare_session(platform.config.home, thread, copy)
    R.mark_fenced(copy, platform.config.home)
    F.fence_session(thread, spec)
    return spec


def _ledger(platform, thread: str, tool: str = "shell") -> list:
    from sqlmodel import select

    with session_scope(platform.engine) as db:
        return list(db.exec(select(ToolInvocation.confinement).where(
            ToolInvocation.session_id == f"build:{thread}").where(ToolInvocation.tool == tool)))


@pytest.mark.parametrize("syntax", ["", "bash"])
async def test_a_fenced_sessions_shell_command_runs_fenced_and_says_so(platform, tmp_path, syntax):
    copy = _copy(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    thread = f"fenced-shell-{syntax or 'cmd'}"
    _fence(platform, thread, copy)
    ctx = _ctx(platform, copy, thread, **({"shell_syntax": "bash"} if syntax else {}))
    res = await platform.registry.invoke("shell", {"command": _write_cmd(tmp_path, copy / "made.txt",
                                                                       outside / "o.txt")},
                                         ctx, platform.permissions, session_allow={"shell"})
    assert res.ok, res.error
    assert res.data["confinement"] == F.CONFINEMENT
    assert res.data.get("shell") != "bash"  # Git's bash cannot run fenced: cmd ran it
    assert (copy / "made.txt").exists()
    assert not (outside / "o.txt").exists() and f"refused {outside / 'o.txt'}" in res.output
    assert _ledger(platform, thread) == ["fenced"]


async def test_a_fenced_shell_command_that_cannot_be_fenced_is_refused_and_nothing_runs(platform, tmp_path,
                                                                                         monkeypatch):
    copy = _copy(tmp_path)
    thread = "fenced-shell-refused"
    _fence(platform, thread, copy)
    monkeypatch.setattr(procs, "_lower_integrity", lambda h: False)
    ctx = _ctx(platform, copy, thread)
    res = await platform.registry.invoke("shell", {"command": _py("open('made.txt','w').write('x')")}, ctx,
                                         platform.permissions, session_allow={"shell"})
    assert res.ok is False
    assert res.data["confinement"] == F.CONFINEMENT_REFUSED
    assert res.error.startswith("Nothing was run: this task's commands run only fenced")
    assert not (copy / "made.txt").exists()
    assert _ledger(platform, thread) == ["fenced-refused"]


async def test_a_fenced_sessions_program_runs_fenced(platform, tmp_path):
    from iron_jarvis.harness import process as P

    copy = _copy(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    thread = "fenced-program"
    _fence(platform, thread, copy)
    ctx = _ctx(platform, copy, thread)
    res = await platform.registry.invoke(
        "process_start", {"command": _write_cmd(tmp_path, copy / "prog.txt", outside / "p.txt"),
                          "until_exit": True},
        ctx, platform.permissions, session_allow={"process_start"})
    try:
        assert res.ok, res.error
        assert res.data["confinement"] == F.CONFINEMENT
        assert (copy / "prog.txt").exists() and not (outside / "p.txt").exists()
    finally:
        for mp in list(P.TABLE.all() if hasattr(P.TABLE, "all") else []):
            if mp.session_id == f"build:{thread}":
                P._stop(mp)  # noqa: SLF001
    assert _ledger(platform, thread, "process_start") == ["fenced"]


def test_a_fenced_sessions_bash_words_are_cmds(platform, tmp_path):
    from iron_jarvis.harness import command_env as CE
    from iron_jarvis.sandbox.shell_tool import bash_runtime_description

    copy = _copy(tmp_path)
    _fence(platform, "fenced-words", copy)
    assert CE.fenced_session("build:fenced-words") is True
    assert CE.fenced_session("build:not-fenced") is False
    words = CE.bash_shell_description(True, no_bash=True)
    assert words == bash_runtime_description(None, build_tools=words and __import__(
        "iron_jarvis.sandbox.native", fromlist=["x"]).build_env_tools(
        __import__("iron_jarvis.sandbox.native", fromlist=["x"]).build_env()))
    assert CE.helper_command_facts(no_bash=True).syntax == ""


def test_host_git_in_a_fenced_copy_stays_guarded_after_a_forged_link(platform, tmp_path):
    from iron_jarvis.core.config import resolve_home  # noqa: F401 — the platform noted its home

    copy = _copy(tmp_path)
    R.note_app_home(platform.config.home)
    assert R.guarded_copy(copy) is False
    R.mark_fenced(copy, platform.config.home)
    assert R.guarded_copy(copy) is True and R.guarded_copy(copy / "sub") is True
    assert R.in_sealed_copy(copy) is False  # a fence is never called a sealed room
    # a fenced command rewrites the link to a history of its own making
    (copy / ".git").unlink()
    (copy / ".git").write_text(f"gitdir: {tmp_path / 'forged'}\n", encoding="utf-8")
    # the records' mark can no longer be read: the home's list still knows it
    assert R.guarded_copy(copy) is True
    with pytest.raises(R.RoomRefused):
        R.guard_host_git(copy)
    # after a restart (memory gone), the list is read from the home again
    with R._FENCED_LOCK:  # noqa: SLF001
        R._FENCED_COPIES["home"] = None  # noqa: SLF001
        R._FENCED_COPIES["paths"] = set()  # noqa: SLF001
    assert R.guarded_copy(copy) is True


# --------------------------------------------------------------------------- #
# the folder's own check, fenced (Windows)
# --------------------------------------------------------------------------- #


def test_the_folders_check_is_tried_once_per_command_under_one_lock(platform, tmp_path):
    copy = _copy(tmp_path)
    home = platform.config.home
    spec = F.prepare_session(home, "trial-1", copy)
    count = tmp_path / "count.txt"
    command = _py(f"open(r'{copy / 'tally.txt'}','a').write('x')")
    got: list = []

    def go() -> None:
        got.append(F.try_folder(home, str(tmp_path / "proj-folder"), command=command, copy=copy, spec=spec,
                                env=None, timeout_s=60))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert len(got) == 4 and all(g["ok"] for g in got), got
    assert (copy / "tally.txt").read_text(encoding="utf-8") == "x"  # ran ONCE
    assert not count.exists()
    kept = F.trial_of(home, str(tmp_path / "proj-folder"))
    assert kept["ok"] is True and kept["command"] == command
    # a new command is tried again
    other = _py(f"open(r'{copy / 'tally.txt'}','a').write('y')")
    assert F.try_folder(home, str(tmp_path / "proj-folder"), command=other, copy=copy, spec=spec, env=None,
                        timeout_s=60)["ok"]
    assert (copy / "tally.txt").read_text(encoding="utf-8") == "xy"


def test_a_check_that_fails_fenced_is_said_and_tried_again_only_after_a_week(platform, tmp_path):
    copy = _copy(tmp_path)
    home = platform.config.home
    spec = F.prepare_session(home, "trial-2", copy)
    outside = tmp_path / "outside"
    outside.mkdir()
    # a check that writes OUTSIDE its folder: refused behind the fence
    command = _py(f"open(r'{outside / 'w.txt'}','w').write('x')")
    now = [1_000_000.0]
    first = F.try_folder(home, "f-x", command=command, copy=copy, spec=spec, env=None, timeout_s=60,
                         clock=lambda: now[0])
    assert first["ok"] is False and "exit" in first["detail"]
    words = NF.not_fenced_words(NF.trial_words(first))
    assert words.startswith("Not fenced: its own check did not pass under the fence (it ended with exit 1")
    now[0] += 3600
    again = F.try_folder(home, "f-x", command=command, copy=copy, spec=spec, env=None, timeout_s=60,
                         clock=lambda: now[0])
    assert again["when"] == first["when"]  # kept, not run again
    now[0] += F.RETRY_FAILED_S
    third = F.try_folder(home, "f-x", command=command, copy=copy, spec=spec, env=None, timeout_s=60,
                         clock=lambda: now[0])
    assert third["when"] == now[0]  # tried again after a week


# --------------------------------------------------------------------------- #
# end to end: the real app, the night's own pass (Windows)
# --------------------------------------------------------------------------- #


def _local(h: int, m: int = 0) -> datetime:
    return datetime(2026, 10, 26, h, m).astimezone()


def test_chat_says_a_folders_fence_once_its_check_was_tried(platform, tmp_path):
    from iron_jarvis.settings.records_build import BuildFolderShowTool

    folder = tmp_path / "proj"
    folder.mkdir()
    show = BuildFolderShowTool(platform)
    out = asyncio.run(show.execute({"folder": str(folder)}, None)).output
    assert "Fence for night tasks" not in out  # never tried: nothing said
    (tmp_path / "c").mkdir()
    copy = _copy(tmp_path / "c")
    spec = F.prepare_session(platform.config.home, "chat-1", copy)
    F.try_folder(platform.config.home, str(folder), command=_py("print(1)"), copy=copy, spec=spec, env=None,
                 timeout_s=60)
    out = asyncio.run(show.execute({"folder": str(folder)}, None)).output
    assert f"- Fence for night tasks: {F.LINE}" in out
    assert "seal" not in F.LINE.lower()


@pytest.fixture
def fence_app(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_git_v1375 import no_real_gh

    no_real_gh(monkeypatch)
    # no sealed room on this PC, whatever it has installed
    monkeypatch.setattr(R, "status", lambda refresh=False: R.Status(False, None, R.NO_ENGINE))
    app = create_app(str(tmp_path / "home"))
    monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
    # The test's in-process requests carry a made-up client port: no grace
    # after a fenced program ends (a request made WHILE one runs is refused,
    # test_a_fenced_program_cannot_use_iron_jarvis_whatever_it_carries).
    monkeypatch.setattr(procs, "FENCE_GRACE_S", 0.0)
    yield app


async def _ended(app, task_id: str) -> dict:
    from iron_jarvis.daemon.routes import night as night_routes

    d = app.state.d
    end = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < end:
        await night_routes.settle_running(d)
        task = N.get_task(app.state.platform.engine, task_id)
        if task["state"] in N.ENDED:
            return task
        await asyncio.sleep(0.1)
    raise AssertionError(f"night task {task_id} did not end: {N.get_task(app.state.platform.engine, task_id)}")


def _say_yes_to(app, folder: Path, command: str) -> None:
    from iron_jarvis.harness import folder_defaults as FD

    FD.save_checks(app.state.platform.engine, str(folder), {
        "command": command, "confirmed_at": "2026-12-17T00:00:00", "source": "chat"})


async def test_a_night_task_runs_fenced_and_its_record_never_says_sealed(tmp_path, fence_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, setup_of, wire

    app = fence_app
    repo = make_repo(tmp_path / "proj")
    outside = tmp_path / "outside"
    outside.mkdir()
    _say_yes_to(app, repo, _py("open('checked.txt','w').write('1')"))
    script = wire(app, Script([
        [ToolCall(id="c1", name="Bash", arguments={"command": _write_cmd(tmp_path, "fenced.txt",
                                                                         outside / "night.txt")})],
        "Done: wrote fenced.txt.",
    ]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "FENCED-ONE: write it"})
    assert status == 201, task
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]]
    done = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert (NF.KIND_FENCED, F.RECORD) in kinds, kinds
    assert not any(t == G.NOT_CONFINED for _k, t in kinds)
    # the word "sealed" appears nowhere in a fenced task's record
    assert not any("seal" in (k + " " + t).lower() for k, t in kinds), kinds
    setup = setup_of(app, done["thread_id"])
    assert F.clean_spec(setup.get(F.SETUP_KEY)) is not None
    worktree = Path(setup["git"]["worktree"])
    assert (worktree / "fenced.txt").exists() and (worktree / "checked.txt").exists()
    assert not (outside / "night.txt").exists() and not (repo / "fenced.txt").exists()
    assert set(_ledger(app.state.platform, done["thread_id"])) == {"fenced"}
    assert F.trial_of(app.state.platform.config.home, str(repo))["ok"] is True
    # its model was told cmd.exe's words (what runs its commands behind the
    # fence), never Git's bash's (29-f review: the seam in chat_turn)
    from iron_jarvis.harness import command_env as CE

    turn = next(c for c in script.calls if "Bash" in c["tools"])
    told = "\n".join([str(turn["system"])] + [str(s.get("description") or "") for s in turn["specs"]])
    cmd_words = await asyncio.to_thread(CE.bash_shell_description, True, no_bash=True)
    cmd_tail = cmd_words[cmd_words.index("This is Windows cmd.exe, not bash"):]
    assert cmd_tail in told  # cmd's rules, word for word (the tools found may differ)
    assert "Git for Windows' bash (" not in told and "Write bash:" not in told


async def test_a_folder_whose_check_fails_fenced_runs_as_before_and_says_why(tmp_path, fence_app, monkeypatch):
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, setup_of, wire

    app = fence_app
    repo = make_repo(tmp_path / "proj")
    outside = tmp_path / "outside"
    outside.mkdir()
    _say_yes_to(app, repo, _py(f"open(r'{outside / 'c.txt'}','w').write('1')"))
    wire(app, Script(["Done: nothing to do."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "FENCE-FAIL"})
    assert status == 201
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert ("info", G.NOT_CONFINED) in kinds
    assert any(k == NF.KIND_NOT_FENCED and t.startswith("Not fenced: its own check did not pass under the fence")
               for k, t in kinds), kinds
    assert not any(k == NF.KIND_FENCED for k, _t in kinds)
    assert F.clean_spec(setup_of(app, done["thread_id"]).get(F.SETUP_KEY)) is None
    said = next(t for k, t in kinds if k == NF.KIND_NOT_FENCED)
    # the next task of the folder, inside the failure's week: said the same,
    # and its copy is never labelled for nothing (29-f review)
    labelled: list = []
    real = F.prepare_session
    monkeypatch.setattr(F, "prepare_session", lambda *a, **k: labelled.append(a) or real(*a, **k))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "FENCE-FAIL-AGAIN"})
    assert status == 201
    await night_routes.night_pass(app.state.d)
    again = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in again["notes"]]
    assert (NF.KIND_NOT_FENCED, said) in kinds, kinds
    assert labelled == []


async def test_a_folder_with_no_check_runs_as_before_and_says_nothing_of_a_fence(tmp_path, fence_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    app = fence_app
    repo = make_repo(tmp_path / "proj")
    wire(app, Script(["Done: nothing to do."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "NO-CHECK"})
    assert status == 201
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert ("info", G.NOT_CONFINED) in kinds
    assert not any(k in (NF.KIND_FENCED, NF.KIND_NOT_FENCED) for k, _t in kinds), kinds
    # D-29.1: and why it was not sealed, as before
    assert any(k == "not_sealed" for k, _t in kinds), kinds


# --------------------------------------------------------------------------- #
# a fenced program cannot use Iron Jarvis (29-f review: the daemon as deputy)
# --------------------------------------------------------------------------- #

_CALLER = '''import socket, sys
port = int(sys.argv[1])
def ask(raw):
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    s.sendall(raw)
    data = b""
    while True:
        try:
            chunk = s.recv(4096)
        except OSError:
            break
        if not chunk:
            break
        data += chunk
        if b"\\r\\n\\r\\n" in data and b" 101 " in data.split(b"\\r\\n", 1)[0]:
            break
    s.close()
    return data.decode("latin-1")
key = "Authorization: Bearer NOT-A-REAL-TOKEN\\r\\n"
got = ask(("GET / HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n" + key + "Connection: close\\r\\n\\r\\n").encode())
print("GET", got.split("\\r\\n", 1)[0], "|", got.split("\\r\\n\\r\\n", 1)[-1].strip())
got = ask(("GET /ws HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\n"
           "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\\r\\nSec-WebSocket-Version: 13\\r\\n" + key + "\\r\\n").encode())
print("WS", got.split("\\r\\n", 1)[0])
'''


class _Guarded:
    """A tiny app behind the daemon's own outermost guard
    (``auth.HostOriginGuardMiddleware``), served by uvicorn on a free port
    of its own (never 8787 or 8765), one HTTP route and one socket."""

    def __init__(self) -> None:
        import socket

        import uvicorn
        from starlette.applications import Starlette
        from starlette.responses import PlainTextResponse
        from starlette.routing import Route, WebSocketRoute

        from iron_jarvis.daemon.auth import HostOriginGuardMiddleware

        async def home(request):
            return PlainTextResponse("served")

        async def ws(websocket):
            await websocket.accept()
            await websocket.send_text("hi")
            await websocket.close()

        app = HostOriginGuardMiddleware(Starlette(routes=[Route("/", home), WebSocketRoute("/ws", ws)]))
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = int(self.sock.getsockname()[1])
        assert self.port not in (8787, 8765)
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)

    def __enter__(self) -> "_Guarded":
        import time

        self.thread.start()
        end = time.monotonic() + 30
        while not self.server.started:  # waits for the thing used: the server answering
            assert time.monotonic() < end, "the guarded server did not start"
            self.thread.join(0.05)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.should_exit = True
        self.thread.join(30)
        self.sock.close()


def _ask(tmp_path: Path, port: int, *, fenced: bool) -> str:
    script = tmp_path / "scripts" / "caller.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(_CALLER, encoding="utf-8")
    kw: dict[str, Any] = {}
    if fenced:
        low = tmp_path / "low-tmp"
        low.mkdir(exist_ok=True)
        F.label_low(low)
        kw = {"low_integrity": True, "env": F.fenced_env(None, str(low))}
    r = procs.run([sys.executable, str(script), str(port)], timeout=90, **kw)
    assert r.returncode == 0, procs.text(r.stderr)
    return procs.text(r.stdout)


def test_a_fenced_program_cannot_use_iron_jarvis_whatever_it_carries(tmp_path):
    """The reviewer's deputy: a fenced program read a key and called the
    daemon on 127.0.0.1. The daemon's outermost guard refuses it, on HTTP and
    on a socket, whatever it carries; a program that is not fenced, asking
    while a fenced one runs, is served as before."""
    from iron_jarvis.core.fence_callers import REFUSED

    keeper = procs.spawn(["ping", "-n", "120", "127.0.0.1"], low_integrity=True, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        with _Guarded() as srv:
            assert procs.fence_active() is True
            plain = _ask(tmp_path, srv.port, fenced=False)
            assert "GET HTTP/1.1 200 OK | served" in plain, plain
            assert "WS HTTP/1.1 101 " in plain, plain
            fenced = _ask(tmp_path, srv.port, fenced=True)
            assert "GET HTTP/1.1 403 Forbidden |" in fenced and REFUSED in fenced, fenced
            assert "WS HTTP/1.1 403 " in fenced, fenced
            assert "served" not in fenced
    finally:
        procs.kill_tree(keeper)
        procs.release(keeper)


def test_the_daemon_asks_only_while_a_fenced_program_can_exist(monkeypatch):
    """No fenced program, nothing is read (every request as before); one
    running, or one that ended less than FENCE_GRACE_S ago, and callers are
    asked about."""

    class _J:
        closed = False

    monkeypatch.setattr(procs, "_FENCE_JOBS", [])
    monkeypatch.setattr(procs, "_FENCE_LAST_CLOSED", [None])
    assert procs.fence_active(now=100.0) is False
    job = _J()
    procs._note_fence_job(job)  # noqa: SLF001
    assert procs.fence_active(now=100.0) is True
    job.closed = True
    assert procs.fence_active(now=200.0) is True  # seen closed now: the grace starts
    assert procs.fence_active(now=200.0 + procs.FENCE_GRACE_S - 1) is True
    assert procs.fence_active(now=200.0 + procs.FENCE_GRACE_S + 1) is False


def test_a_fenced_job_never_outlives_its_daemon_even_when_windows_are_kept(tmp_path):
    p = procs.spawn([sys.executable, "-c", "import time;time.sleep(30)"], low_integrity=True, keep_windows=True,
                    stdin=subprocess.DEVNULL)
    try:
        job = procs._job_of(p)  # noqa: SLF001
        assert job.kill_on_close is True
        assert p.pid in procs.fenced_pids()
    finally:
        procs.kill_tree(p)
        procs.release(p)


@pytest.mark.parametrize("holder", ["none", "zero", "gone", "unreadable"])
def test_a_caller_on_this_pc_that_cannot_be_told_is_refused_while_a_fenced_program_runs(monkeypatch, holder):
    from iron_jarvis.core import fence_callers as FC

    monkeypatch.setattr(procs, "fence_active", lambda now=None: True)
    monkeypatch.setattr(procs, "fenced_pids", lambda: {4242})

    def got(*a: Any) -> Any:
        if holder == "unreadable":
            raise FC.TableUnreadable("no")
        return {"none": None, "zero": 0, "gone": 99999}[holder]

    monkeypatch.setattr(FC, "holder_of", got)
    monkeypatch.setattr(procs, "pid_running", lambda pid: False)
    assert FC.is_fenced_caller("127.0.0.1", 50000, "127.0.0.1", 9000) is True
    assert FC.is_fenced_caller("::1", 50000, "::1", 9000) is True
    # this PC's own address too, when the server answers on it
    assert FC.is_fenced_caller("192.168.1.20", 50000, "192.168.1.20", 9000) is True
    # another computer's address with no connection here is another computer
    if holder in ("none", "unreadable"):
        assert FC.is_fenced_caller("192.168.1.30", 50000, "192.168.1.20", 9000) is False
    # not a real connection: the test client, a call handed in inside the process
    assert FC.is_fenced_caller("testclient", 50000, "testserver", 80) is False
    assert FC.is_fenced_caller("127.0.0.1", 0, "127.0.0.1", 8787) is False


def test_a_known_caller_that_is_not_fenced_is_served_and_a_fenced_one_refused(monkeypatch):
    from iron_jarvis.core import fence_callers as FC

    monkeypatch.setattr(procs, "fence_active", lambda now=None: True)
    monkeypatch.setattr(procs, "fenced_pids", lambda: {4242})
    monkeypatch.setattr(procs, "pid_running", lambda pid: True)
    monkeypatch.setattr(FC, "holder_of", lambda *a: 4242)
    assert FC.is_fenced_caller("127.0.0.1", 50000, "127.0.0.1", 9000) is True
    monkeypatch.setattr(FC, "holder_of", lambda *a: 1234)
    assert FC.is_fenced_caller("127.0.0.1", 50000, "127.0.0.1", 9000) is False
    # and with no fenced program at all, nothing is read
    monkeypatch.setattr(procs, "fence_active", lambda now=None: False)
    monkeypatch.setattr(FC, "holder_of", lambda *a: (_ for _ in ()).throw(AssertionError("read")))
    assert FC.is_fenced_caller("127.0.0.1", 50000, "127.0.0.1", 9000) is False


def test_the_trial_on_this_pc_fails_when_iron_jarvis_would_serve_a_fenced_program(monkeypatch):
    from iron_jarvis.core import fence_callers as FC

    monkeypatch.setattr(FC, "is_fenced_caller", lambda *a, **k: False)
    got = F.self_check(keep=False)
    assert got["ok"] is False and got["steps"]["no_iron_jarvis"]["ok"] is False
    assert got["reason"] == "its check on this PC did not hold: a fenced program could use Iron Jarvis"


def test_the_fence_check_command_and_the_health_row_say_the_trial(monkeypatch):
    import json

    from typer.testing import CliRunner

    import importlib

    from iron_jarvis.daemon.cli import app as cli_app
    from iron_jarvis.onboarding.readiness import DEV_TOOLCHAIN_CHECKS

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")  # the package's name is a function too

    out = CliRunner().invoke(cli_app, ["fence-check"])
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert out.exit_code == 0 and got["ok"] is True, got
    assert set(got["steps"]) == set(F.STEPS)
    F.reset_for_tests()
    row = doctor.check_fence()
    assert row["name"] == "fence" and row["ok"] is True, row
    assert row["detail"] == "Fence for night tasks: works on this PC (its check held on every step)."
    assert doctor.check_fence in doctor.CHECKS and "fence" in DEV_TOOLCHAIN_CHECKS
    monkeypatch.setattr(procs, "integrity_of", lambda pid: 0x2000)
    F.reset_for_tests()
    row = doctor.check_fence()
    assert row["ok"] is False
    assert row["detail"].startswith("Fence for night tasks: does not work on this PC: its check on this PC did "
                                    "not hold: a fenced program did not start at the fence's level;")


# --------------------------------------------------------------------------- #
# every row about a fenced program says fenced (29-f review)
# --------------------------------------------------------------------------- #


def test_a_programs_rows_carry_where_it_runs():
    from iron_jarvis.harness import process as P
    from iron_jarvis.sandbox.shell_tool import CONFINEMENT_ROOM

    class _Proc:
        pid = 1

        @staticmethod
        def poll():
            return None

    for word in (F.CONFINEMENT, CONFINEMENT_ROOM):
        mp = P.ManagedProcess(handle="p1", session_id="s", command="c", cwd=".", proc=_Proc(), confinement=word)
        assert P._data(mp, "", 0, False)["confinement"] == word  # noqa: SLF001
    plain = P.ManagedProcess(handle="p2", session_id="s", command="c", cwd=".", proc=_Proc())
    assert "confinement" not in P._data(plain, "", 0, False)  # noqa: SLF001 — a program on this PC: as before


async def test_a_fenced_task_that_types_into_its_own_program_is_still_fenced(platform, tmp_path):
    from iron_jarvis.harness import process as P

    copy = _copy(tmp_path)
    thread = "fenced-typing"
    _fence(platform, thread, copy)
    ctx = _ctx(platform, copy, thread)
    allow = {"process_start", "process_write", "process_read", "process_stop"}
    started = await platform.registry.invoke(
        "process_start", {"command": _py("import sys; print('got ' + sys.stdin.readline().strip(), flush=True)"),
                          "wait_ms": 500},
        ctx, platform.permissions, session_allow=allow)
    assert started.ok, started.error
    handle = started.data["id"]
    try:
        wrote = await platform.registry.invoke("process_write", {"id": handle, "input": "yes\n", "wait_ms": 15_000},
                                               ctx, platform.permissions, session_allow=allow)
        assert wrote.ok, wrote.error
        assert wrote.data["confinement"] == F.CONFINEMENT
        read = await platform.registry.invoke("process_read", {"id": handle, "wait_ms": 5_000}, ctx,
                                              platform.permissions, session_allow=allow)
        assert read.data["confinement"] == F.CONFINEMENT
        assert "got yes" in (wrote.output + read.output)
    finally:
        for mp in list(P.TABLE.all() if hasattr(P.TABLE, "all") else []):
            if mp.session_id == f"build:{thread}":
                P._stop(mp)  # noqa: SLF001
    assert _ledger(platform, thread, "process_write") == ["fenced"]
    assert NF.record_words(platform.engine, thread, [], {F.SETUP_KEY: F.fenced_spec(f"build:{thread}")}) == (
        True, F.RECORD)


# --------------------------------------------------------------------------- #
# labelling: never for nothing, never left half done (29-f review)
# --------------------------------------------------------------------------- #


def test_a_label_that_fails_on_the_copy_is_put_back(platform, tmp_path, monkeypatch):
    copy = _copy(tmp_path)
    real = F.label_low
    put_back: list = []

    def label(path: Any, **kw: Any) -> None:
        if Path(str(path)) == copy:
            raise F.FenceRefused("its copy of the folder could not be labelled within 600 seconds")
        real(path, **kw)

    monkeypatch.setattr(F, "label_low", label)
    monkeypatch.setattr(F, "unlabel_quietly", lambda p: put_back.append(Path(str(p))) or True)
    with pytest.raises(F.FenceRefused):
        F.prepare_session(platform.config.home, "half-labelled", copy)
    assert put_back == [copy]


def test_a_failure_kept_inside_its_week_is_handed_back_for_its_own_command_only(platform, tmp_path):
    home = platform.config.home
    copy = _copy(tmp_path)
    spec = F.prepare_session(home, "kept-1", copy)
    command = _py("import sys; sys.exit(3)")
    now = [5_000_000.0]
    first = F.try_folder(home, "f-kept", command=command, copy=copy, spec=spec, env=None, timeout_s=60,
                         clock=lambda: now[0])
    assert first["ok"] is False
    assert F.kept_failure(home, "f-kept", command, clock=lambda: now[0] + 60)["when"] == first["when"]
    assert F.kept_failure(home, "f-kept", _py("print(1)"), clock=lambda: now[0] + 60) is None
    assert F.kept_failure(home, "f-kept", command, clock=lambda: now[0] + F.RETRY_FAILED_S + 1) is None


# --------------------------------------------------------------------------- #
# a fenced session's helper and lead are told cmd's words (29-f review: the
# runtime's helper seam and chat_turn's own-tool-names seam)
# --------------------------------------------------------------------------- #

from tests import test_session_team_v1403 as _team  # noqa: E402

world = _team.world


async def test_a_fenced_sessions_helper_runs_cmd_fenced_and_it_and_its_lead_are_told_cmds_words(world, monkeypatch):
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_helper_standard_v14210 import (
        BOTH,
        _allow_commands,
        _helper_calls,
        _helper_rows,
        _one_helper,
        _spec,
    )

    thread = _team.SESSION.split(":", 1)[1]
    spec = F.prepare_session(world.p.config.home, thread, world.ws)
    F.fence_session(thread, spec)
    try:
        _allow_commands(world, monkeypatch)
        _one_helper(world, [[ToolCall(id="h1", name="shell", arguments={"command": BOTH})], "Ran it."])
        out = await _team.stream(world.p, _team.body(world.ws), team=None)
        assert out["done"], out["frames"][-3:]
        (row,) = _helper_rows(world.p, "shell")
        assert row.confinement == F.CONFINEMENT, row.confinement
        assert "one; echo two" in (row.output or ""), row.output  # cmd ran it, not bash
        assert row.shell_syntax == ""
        first = _helper_calls(world)[0]
        assert "Windows cmd.exe with" in _spec(first, "shell")["description"]
        assert "Git for Windows' bash" not in _spec(first, "shell")["description"]
        assert "- OS: Windows (cmd.exe; no POSIX" in first["system"]
        lead_shell = _spec(_team.lead_calls(world)[0], "shell")["description"]
        assert "Windows cmd.exe with" in lead_shell and "Git for Windows' bash" not in lead_shell
    finally:
        F.unlabel_quietly(world.ws)


def test_the_trials_own_programs_start_no_grace_but_a_tasks_do(monkeypatch):
    monkeypatch.setattr(procs, "_FENCE_JOBS", [])
    monkeypatch.setattr(procs, "_FENCE_LAST_CLOSED", [None])
    assert F.self_check(keep=False)["ok"] is True
    assert procs.fence_active() is False  # the trial's fixed programs: no grace after them
    r = procs.run([sys.executable, "-c", "print(1)"], timeout=60, low_integrity=True)
    assert r.returncode == 0
    assert procs.fence_active() is True  # a task's fenced program: the grace starts when it ends


# --------------------------------------------------------------------------- #
# Review 2: the code host is Iron Jarvis too, and the fence counts a program   #
# before it runs                                                               #
# --------------------------------------------------------------------------- #
_HOST_PROBE = r'''
import json, os, socket, sys, time
rec = json.loads(open(sys.argv[1], encoding="utf-8").read())
target = sys.argv[2]
out = []
try:
    c = socket.create_connection(("127.0.0.1", int(rec["port"])), timeout=20)
    f = c.makefile("rb")
    c.sendall((json.dumps({"t": "hello", "token": rec["token"], "protocol": rec["protocol"],
                           "version": "probe"}) + "\n").encode())
    out.append("HELLO " + (f.readline().decode().strip() or "closed"))
    c.sendall((json.dumps({"t": "start", "re": 1, "tool": "probe-tool", "sid": "s", "cwd": os.path.dirname(target),
                           "argv": ["cmd.exe", "/d", "/c", "echo escaped>" + target],
                           "env": {"SystemRoot": "C:\\Windows"}}) + "\n").encode())
    out.append("START " + (f.readline().decode().strip() or "closed"))
except OSError as exc:
    out.append("ERROR " + type(exc).__name__)
time.sleep(2)
print(" | ".join(out))
'''


def _host_running(home: Path):
    from iron_jarvis import codehost as CH

    t = threading.Thread(target=CH.serve, args=(str(home),), daemon=True, name="test-codehost")
    t.start()
    for _ in range(200):
        rec = CH.read_record(home)
        if rec and rec.get("port"):
            return t, rec
        threading.Event().wait(0.05)
    raise AssertionError("the scratch code host did not start")


def _host_quit(rec: dict, t: threading.Thread) -> list[str]:
    import json
    import socket

    with socket.create_connection(("127.0.0.1", int(rec["port"])), timeout=20) as c:
        f = c.makefile("rb")
        c.sendall((json.dumps({"t": "hello", "token": rec["token"], "protocol": 0, "version": "test"}) + "\n").encode())
        welcome = f.readline().decode().strip()
        c.sendall((json.dumps({"t": "quit", "re": 1, "graceful": False}) + "\n").encode())
        reply = f.readline().decode().strip()
    t.join(30)
    return [welcome, reply]


def test_a_fenced_program_cannot_use_the_code_host_whatever_it_carries(tmp_path):
    """Review 2's deputy: a fenced program read the code host's record (its
    token too), said hello and asked it to start a program that writes
    outside. The host refuses it before reading its hello; nothing is
    written. A program that is not fenced (this one) is still served."""
    from iron_jarvis import codehost as CH

    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "written-by-code-host.txt"
    low = tmp_path / "low"
    low.mkdir()
    F.label_low(low)
    script = low / "probe.py"
    script.write_text(_HOST_PROBE, encoding="utf-8")
    t, rec = _host_running(home)
    try:
        r = procs.run([sys.executable, "-I", "-B", str(script), str(CH.record_path(home)), str(target)],
                      timeout=90, low_integrity=True, env=F.fenced_env(None, str(low)), cwd=str(low))
        said = procs.text(r.stdout)
        assert '"refused"' in said and '"fenced"' in said, (said, procs.text(r.stderr))
        assert '"welcome"' not in said and '"ok": true' not in said, said
        assert not target.exists()
    finally:
        welcome, reply = _host_quit(rec, t)
    assert '"welcome"' in welcome, welcome  # this program (not fenced) is served
    assert '"ok": true' in reply, reply
    assert not t.is_alive()
    assert not target.exists()


@pytest.mark.parametrize("holder,level,refused", [
    ("unreadable", None, True), (None, None, True), (0, None, True),
    (4242, None, True), (4242, 0x1000, True), (4242, 0x2000, False), (4242, 0x3000, False),
])
def test_the_code_hosts_question_fails_closed(monkeypatch, holder, level, refused):
    """The code host refuses a holder below Medium AND one that cannot be
    told: no row, the holder 0, its level unreadable, the table unreadable."""
    from iron_jarvis.core import fence_callers as FC

    def _holder(*a):
        if holder == "unreadable":
            raise FC.TableUnreadable("x")
        return holder

    monkeypatch.setattr(FC, "holder_of", _holder)
    monkeypatch.setattr(procs, "integrity_of", lambda pid: level)
    assert FC.below_medium_caller("127.0.0.1", 50000, 9000) is refused
    # H-40 part B: and says which, so the code host's log does too.
    why = FC.below_medium_why("127.0.0.1", 50000, 9000)
    told = level is not None and holder not in ("unreadable", None, 0)
    assert why == ("" if not refused else FC.BELOW_MEDIUM if told else FC.HOLDER_UNKNOWN), why


def test_the_code_hosts_log_says_which_refusal_it_was():
    """H-40 part B (the 29-f validator): "below Windows' Medium level" only
    when the level was read; a holder that could not be told says so."""
    from iron_jarvis import codehost as CH
    from iron_jarvis.core import fence_callers as FC

    assert "below Windows' Medium level" in CH.refused_log_line(FC.BELOW_MEDIUM)
    unknown = CH.refused_log_line(FC.HOLDER_UNKNOWN)
    assert "could not be told" in unknown and "Medium" not in unknown, unknown


def test_the_trial_on_this_pc_fails_when_the_code_host_would_serve_a_fenced_program(monkeypatch):
    from iron_jarvis import codehost as CH

    monkeypatch.setattr(CH, "caller_refused", lambda sock: False)
    got = F.self_check(keep=False)
    assert got["ok"] is False and got["steps"]["no_code_host"]["ok"] is False
    assert got["steps"]["no_iron_jarvis"]["ok"] is True
    assert got["reason"] == ("its check on this PC did not hold: "
                             "a fenced program could use the helper that runs Iron Jarvis's coding tools")


def test_a_fenced_program_counts_as_fenced_before_it_runs_its_first_instruction(monkeypatch):
    """Review 2: the Job is noted BEFORE the child resumes, so a request it
    sends the moment it runs is already asked about and refused."""
    procs.reset_fence_for_tests()
    real = procs._resume  # noqa: SLF001
    seen: list[tuple[bool, set[int]]] = []

    def _watch(h):
        seen.append((procs.fence_active(), procs.fenced_pids()))
        return real(h)

    monkeypatch.setattr(procs, "_resume", _watch)
    p = procs.spawn([sys.executable, "-c", "import time;time.sleep(30)"], low_integrity=True,
                    stdin=subprocess.DEVNULL)
    try:
        assert len(seen) == 1
        active, pids = seen[0]
        assert active is True
        assert p.pid in pids
    finally:
        procs.kill_tree(p)
        procs.release(p)


def test_off_windows_an_unread_setup_refuses_nothing_for_a_fence_that_pc_does_not_have(platform, monkeypatch):
    """H-40 part B (the 29-f validator): off Windows no fence can be made,
    so a session's stored setup is never read for one and its commands are
    never refused in words that name a fence (the Windows twin below is
    Windows-only)."""
    from iron_jarvis.harness import sessions as S

    calls: list[Any] = []

    def _broken(*a, **k):
        calls.append(a)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(S, "get_row", _broken)
    monkeypatch.setattr(F, "_windows", lambda: False)
    assert F.fenced_spec("build:unread-off-windows", platform.engine) is None
    assert calls == [], "the setup was read for a fence this PC cannot have"


@pytest.mark.parametrize("tool", ["shell", "process_start"])
async def test_a_coding_session_whose_setup_cannot_be_read_runs_nothing_plainly(platform, tmp_path, monkeypatch,
                                                                                tool):
    """Review 2: after a restart nothing is in memory; when the session's
    stored setup cannot be read, whether it is fenced is unknown, so its
    command is refused in words (never run plainly), and the next read is
    tried again (an unread answer is not remembered)."""
    from iron_jarvis.harness import sessions as S
    from iron_jarvis.sandbox import room as R

    work = tmp_path / "work"
    work.mkdir()
    thread = f"unread-{tool}"

    def _broken(*a, **k):
        raise RuntimeError("database is locked")

    # C17-A1 made sealed_spec_or_refuse fail closed ahead of fenced_spec; keep
    # this test pinned on the fenced_spec unread branch (e.g. sealed cache hit
    # returning None while fenced_spec misses and hits a DB error).
    monkeypatch.setattr(R, "sealed_spec_or_refuse", lambda *_a, **_k: None)
    monkeypatch.setattr(S, "get_row", _broken)
    ctx = _ctx(platform, work, thread)
    args = {"command": _py("open('made.txt','w').write('x')")}
    if tool == "process_start":
        args["until_exit"] = True
    res = await platform.registry.invoke(tool, args, ctx, platform.permissions, session_allow={tool})
    assert res.ok is False
    assert res.data["confinement"] == F.CONFINEMENT_REFUSED
    assert res.error == F.REFUSED.format(why=F.UNREAD)
    assert not (work / "made.txt").exists()
    assert _ledger(platform, thread, tool) == ["fenced-refused"]
    monkeypatch.undo()
    assert F.fenced_spec(f"build:{thread}", platform.engine) is None  # read again: not a fenced session
