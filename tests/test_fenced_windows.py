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
    assert "They can still read them and use the network." in F.LINE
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
    import time

    time.sleep(0.5)  # a child that ran would have written by now
    assert not marker.exists()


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
    assert got["reason"] == "its check on this PC did not hold: a fenced program did not start at the fence's level"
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
    await asyncio.sleep(0.5)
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
    wire(app, Script([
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


async def test_a_folder_whose_check_fails_fenced_runs_as_before_and_says_why(tmp_path, fence_app):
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
