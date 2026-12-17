"""Next leaps 28-c (R5.19): the nightly test's TASK, from one kept change, on
a real git repository.

Pinned:
* the task comes from a KEPT Chat › Code piece whose own check passed: its
  request is the session's first message, its check the reply's finish
  command, its change the OLDEST commit of the reply's files made at or after
  the reply ended, and its graded tests the test files that commit added or
  changed;
* the run folder is the commit BEFORE the change exported with ``git archive``:
  no ``.git``, no later commit, none of the graded tests (an added test is
  absent; a changed test is there only as it was before);
* held-out rule 1 before a run (``leaks``): a graded test in the folder, a
  file holding its content, or its text in the request is found; a request
  that carries the tests makes no task at all;
* a task is used only when its check passes on the kept change and does NOT
  pass before it with the graded tests laid on top (``validate``);
* one run, end to end through the REAL coding lane with a scripted model:
  the graded tests are not on disk anywhere while the model works, the model
  may use only the replay's file tools, it is graded AFTER the run with the
  tests laid on top, and its row says passed / failed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import create_engine, select

from iron_jarvis.core.db import init_db, session_scope
from iron_jarvis.core.models import BUILD_SURFACE, ChatThreadRecord
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness_bench import replay as R
from iron_jarvis.providers.adapters.base import LLMAdapter

GIT_ID = ["-c", "user.name=Night Test", "-c", "user.email=night@example.invalid",
          "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]

RUNNER = '''import importlib.util, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
failed = 0
for path in sorted(pathlib.Path("tests").glob("test_*.py")):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        print("could not load", path, exc)
        failed += 1
        continue
    for name in sorted(dir(mod)):
        if name.startswith("test_"):
            try:
                getattr(mod, name)()
            except Exception as exc:
                print("FAIL", path, name, exc)
                failed += 1
sys.exit(1 if failed else 0)
'''

CALC = "def add(a, b):\n    return a + b\n"
CALC_MUL = CALC + "\n\ndef mul(a, b):\n    return a * b\n"
TEST_CALC = ("from calc import add\n\n\ndef test_add_puts_two_whole_numbers_together():\n"
             "    assert add(2, 3) == 5, \"two and three should make five exactly\"\n")
TEST_MUL = ("from calc import mul\n\n\ndef test_mul_multiplies_two_whole_numbers_together():\n"
            "    assert mul(3, 4) == 12, \"three times four should be twelve exactly\"\n")
MUL_LINE = 'assert mul(3, 4) == 12, "three times four should be twelve exactly"'
REQUEST = "Add a mul function to calc.py that multiplies two numbers."
COMMAND = f'"{sys.executable}" run_tests.py'


def git(repo: Path, *args: str, when: str = "") -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    got = subprocess.run(["git", *GIT_ID, *args], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return got.stdout.strip()


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path, when: str, files: dict[str, str], message: str = "change") -> str:
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, when=when)
    return git(repo, "rev-parse", "HEAD")


def make_repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A: the starting folder; B: the kept change (calc.mul and its test);
    C: a later commit."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    shas = {
        "A": commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC,
                                                   "run_tests.py": RUNNER}),
        "B": commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL}),
        "C": commit(repo, "2026-12-01T13:00:00Z", {"later.txt": "made after the kept change\n"}),
    }
    return repo, shas


@pytest.fixture(scope="session")
def replay_schema_db(tmp_path_factory) -> Path:
    """The app's tables made ONCE per worker. ``init_db`` on a new file took
    about 10 s a test on GitHub's Windows runner (every table and index
    written to disk), and these three files hold some 150 tests: the shard
    that held them ran 39 to 45 minutes against a 40-minute release gate."""
    path = tmp_path_factory.mktemp("replay-schema") / "ij.db"
    eng = create_engine(f"sqlite:///{path.as_posix()}")
    init_db(eng)
    eng.dispose()
    return path


@pytest.fixture()
def engine(tmp_path, replay_schema_db):
    """Each test's own database: a copy of the made tables, then ``init_db``
    on it as the app does at every start."""
    import sqlite3

    target = tmp_path / "ij.db"
    src, dst = sqlite3.connect(replay_schema_db), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    eng = create_engine(f"sqlite:///{target.as_posix()}")
    init_db(eng)
    return eng


@pytest.fixture(autouse=True)
def fresh_reads():
    """What the nightly test keeps for the process (each piece's task, a
    first reply's commit, each change's check) starts empty in every test of
    the three nightly test files, whatever ran before it in the same worker
    (review round 6: another test's final "no task" for ``s0:t1`` kept the
    cap test from ever reaching its cap)."""
    kept = (R._TASKS, R._COMMITS, R._VALID)  # noqa: SLF001
    for k in kept:
        k.clear()
    yield
    for k in kept:
        k.clear()


def kept_piece(engine, repo: Path, *, sid: str = "s1", turn: str = "t1", request: str = REQUEST,
               files: tuple[str, ...] = ("calc.py", "tests/test_mul.py"), ended: str = "2026-12-01T10:30:00",
               command: str = COMMAND, provider: str = "ollama", model: str = "qwen3",
               local_only: bool = False) -> str:
    """A Chat › Code session in ``repo`` whose reply ``turn`` changed
    ``files`` and was kept, its own check passed."""
    reply = {"role": "assistant", "turnId": turn, "content": "done",
             "documents": [str(repo / f) for f in files],
             "finish": {"tests": "passed", "command": command}}
    setup = {"workspace_dir": str(repo), "provider": provider, "model": model, "local_only": local_only}
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id=sid, title=sid, surface=BUILD_SURFACE,
                                messages_json=json.dumps([{"role": "user", "content": request}, reply]),
                                setup_json=json.dumps(setup)))
        db.commit()
    ref = SB.reply_ref(sid, turn)
    assert SB.note(engine, session_id=sid, ref=ref, folder=str(repo), surface=SB.SURFACE_CODE,
                   tool=SB.TOOL_JARVIS, provider=provider, model=model, checked=SB.CHECK_PASSED,
                   verdict=SB.KEPT, how=SB.HOW_COMMITTED, local_only=local_only)
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
        row.created_at = datetime.fromisoformat(ended)
        db.add(row)
        db.commit()
    return ref


def only_task(engine, repo: Path) -> R.ReplayTask:
    R._TASKS.clear()  # noqa: SLF001
    got = R.pieces(engine, SB.folder_key(str(repo)))
    assert len(got) == 1, got
    task = R.task_of(got[0])
    assert task is not None
    return task


def files_in(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


# --------------------------------------------------------------------------- #
# the task
# --------------------------------------------------------------------------- #


def test_the_task_is_the_kept_change_with_its_request_and_check(tmp_path, engine):
    repo, shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    assert task.commit == shas["B"] and task.parent == shas["A"]
    assert task.tests == ("tests/test_mul.py",) and task.added == ("tests/test_mul.py",)
    assert task.request == REQUEST and task.command == COMMAND
    assert MUL_LINE in task.lines


def test_the_run_folder_has_no_later_commit_and_none_of_the_graded_tests(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    work = tmp_path / "work"
    assert R.export(task, task.parent, work) == ""
    assert files_in(work) == {"calc.py", "tests/test_calc.py", "run_tests.py"}
    assert (work / "calc.py").read_text(encoding="utf-8") == CALC  # before the change
    assert not (work / ".git").exists() and not (work / "later.txt").exists()
    assert R.leaks(task, work, task.request) == []


def test_a_graded_test_within_reach_is_found(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    work = tmp_path / "work"
    R.export(task, task.parent, work)
    # By its name, by its content under another name, by its text in the request.
    write(work, "tests/test_mul.py", "anything\n")
    assert R.leaks(task, work, task.request) == ["tests/test_mul.py is in the run folder"]
    (work / "tests/test_mul.py").unlink()
    write(work, "notes/copy.txt", TEST_MUL)
    assert R.leaks(task, work, task.request) == ["notes/copy.txt holds a graded test"]
    (work / "notes/copy.txt").unlink()
    assert R.leaks(task, work, task.request + "\n" + MUL_LINE) == [
        "the request carries a line of the graded tests"]


def test_a_request_that_carries_the_tests_makes_no_task(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, request=f"Make this pass:\n{TEST_MUL}")
    R._TASKS.clear()  # noqa: SLF001
    got = R.pieces(engine, SB.folder_key(str(repo)))
    assert len(got) == 1 and R.task_of(got[0]) is None


def test_a_changed_test_file_is_graded_as_it_was_after_the_change(tmp_path, engine):
    """A kept change that CHANGED an existing test: the run folder has the
    file as it was before (no false refusal), never as it was after."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    a = commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC,
                                              "run_tests.py": RUNNER})
    graded = TEST_CALC.replace("from calc import add", "from calc import add, mul") + (
        "\n\ndef test_mul_multiplies_two_whole_numbers_together():\n"
        f"    {MUL_LINE}\n")
    b = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_calc.py": graded})
    kept_piece(engine, repo, files=("calc.py", "tests/test_calc.py"))
    task = only_task(engine, repo)
    assert (task.parent, task.commit) == (a, b)
    assert task.tests == ("tests/test_calc.py",) and task.added == ()
    # Only the lines the change added are the held-out text.
    assert MUL_LINE in task.lines
    assert 'assert add(2, 3) == 5, "two and three should make five exactly"' not in task.lines
    work = tmp_path / "work"
    R.export(task, task.parent, work)
    assert (work / "tests/test_calc.py").read_text(encoding="utf-8") == TEST_CALC
    assert R.leaks(task, work, task.request) == []
    write(work, "tests/test_calc.py", graded)
    assert R.leaks(task, work, task.request) == ["tests/test_calc.py holds a graded test"]


def test_a_reply_never_committed_after_it_ended_makes_no_task(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    # The reply "ended" after every commit of its files: no commit is its change.
    kept_piece(engine, repo, ended="2026-12-01T12:00:00")
    R._TASKS.clear()  # noqa: SLF001
    got = R.pieces(engine, SB.folder_key(str(repo)))
    assert len(got) == 1 and R.task_of(got[0]) is None


def test_only_kept_work_with_a_passed_check_makes_a_task(tmp_path, engine):
    """Each other piece has a full session (request, files, command), so
    only its row's verdict, check or source keeps it out."""
    repo, _shas = make_repo(tmp_path)
    key = SB.folder_key(str(repo))
    kept_piece(engine, repo)
    for i, (verdict, checked, source) in enumerate([
        (SB.THROWN, SB.CHECK_PASSED, SB.SOURCE_WORK), ("", SB.CHECK_PASSED, SB.SOURCE_WORK),
        (SB.KEPT, SB.CHECK_FAILED, SB.SOURCE_WORK), (SB.KEPT, "", SB.SOURCE_WORK),
        (SB.KEPT, SB.CHECK_PASSED, SB.SOURCE_BACKFILL), (SB.KEPT, SB.CHECK_PASSED, SB.SOURCE_REPLAY),
    ]):
        ref = kept_piece(engine, repo, sid=f"o{i}")
        with session_scope(engine) as db:
            row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
            row.verdict, row.checked, row.source = verdict, checked, source
            db.add(row)
            db.commit()
    assert [p.ref for p in R.pieces(engine, key)] == ["s1:t1"]


# --------------------------------------------------------------------------- #
# the task is checked before it is used
# --------------------------------------------------------------------------- #


def test_a_task_is_used_only_when_its_check_passes_on_the_kept_change(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    R._VALID.clear()  # noqa: SLF001
    assert R.validate(task, tmp_path / "v1") == ""
    # A check that never passes, even on the kept change: never used.
    broken = R.ReplayTask(**{**task.__dict__, "ref": "s1:other", "command": f'"{sys.executable}" -c "raise SystemExit(3)"'})
    assert R.validate(broken, tmp_path / "v2").startswith("the check does not pass on the kept change")


def test_the_check_runs_the_models_code_without_the_daemons_secrets(tmp_path, engine, monkeypatch):
    """The check runs code a model wrote, with nobody there: a secret in the
    daemon's environment never reaches it (a Build session's environment,
    ``sandbox/native.build_env``), while the user's own settings do."""
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    monkeypatch.setenv("IJ_REPLAY_PROBE_TOKEN", "made-up-not-a-credential")
    monkeypatch.setenv("IJ_REPLAY_PROBE_SETTING", "kept")
    seen = tmp_path / "seen.txt"
    probe = (f'"{sys.executable}" -c "import os, pathlib; pathlib.Path(r\'{seen}\').write_text('
             "os.environ.get('IJ_REPLAY_PROBE_TOKEN', '-') + ' ' + os.environ.get('IJ_REPLAY_PROBE_SETTING', '-'))\"")
    copy = tmp_path / "copy"
    assert R.export(task, task.commit, copy) == ""
    ok, said = R.run_check(R.ReplayTask(**{**task.__dict__, "command": probe}), copy)
    assert ok is True, said
    assert seen.read_text() == "- kept"


def test_a_task_whose_tests_already_pass_before_the_change_is_never_used(tmp_path, engine):
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC_MUL, "tests/test_calc.py": TEST_CALC,
                                         "run_tests.py": RUNNER})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL + "\n# tidy\n", "tests/test_mul.py": TEST_MUL})
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    R._VALID.clear()  # noqa: SLF001
    assert R.validate(task, tmp_path / "v") == "the graded tests already pass before the change"


# --------------------------------------------------------------------------- #
# one run, end to end, through the real coding lane
# --------------------------------------------------------------------------- #


def _scripted(platform, monkeypatch, *, write_mul: bool, seen: dict):
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

    calls = {"n": 0}

    async def stream(*, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        calls["n"] += 1
        seen.setdefault("tools", set()).update(str(t.get("name")) for t in tools or [])
        # While the model works, the graded test is on disk NOWHERE outside
        # the user's repository (held-out rule 1).
        from iron_jarvis.harness_bench.bench import agent_runs_root

        root = agent_runs_root()
        seen.setdefault("graded_on_disk", []).extend(
            str(p) for p in (root.rglob("test_mul.py") if root.is_dir() else []))
        if calls["n"] == 1 and write_mul:
            resp = LLMResponse(text="", usage={"input_tokens": 5, "output_tokens": 1}, tool_calls=[
                ToolCall(id="w1", name="write_file", arguments={"path": "calc.py", "content": CALC_MUL})])
        else:
            resp = LLMResponse(text="Done.", usage={"input_tokens": 5, "output_tokens": 1})
        yield {"type": "final", "response": resp, "provider": "scripted", "model": "s"}

    monkeypatch.setattr(platform.router, "stream", stream)


@pytest.mark.parametrize("write_mul", [True, False])
def test_one_run_is_graded_after_it_with_the_tests_laid_on_top(tmp_path, monkeypatch, write_mul):
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    seen: dict = {}
    _scripted(platform, monkeypatch, write_mul=write_mul, seen=seen)
    # The run's own folders, in a place of this test's own (another test's
    # run may use the system's temporary folder at the same time).
    from iron_jarvis.harness_bench import bench

    monkeypatch.setattr(bench, "AGENT_RUNS_PARENT", str(tmp_path / "runs"))
    made: list = []
    real_make = bench.make_agent_root
    monkeypatch.setattr(bench, "make_agent_root", lambda: made.append(real_make()) or made[-1])
    ref, why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    assert ref and not why
    d = SimpleNamespace(platform=platform)
    try:
        got, _why = asyncio.run(R.run_task(d, task, "scripted", "s", ref, stop=lambda: ""))
    finally:
        procs.end_all()
    assert got is write_mul
    assert seen["graded_on_disk"] == []
    assert seen["tools"] and seen["tools"] <= R.REPLAY_TOOLS, seen["tools"]
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    assert row.source == SB.SOURCE_REPLAY and row.how == R.HOW_GRADED
    assert row.checked == (SB.CHECK_PASSED if write_mul else SB.CHECK_FAILED)
    facts = json.loads(row.usage_json)
    assert facts["room"] == R.NOT_SEALED and facts["task"] == task.ref
    # The user's own folder is untouched, and the run's folders are gone.
    assert (repo / "calc.py").read_text(encoding="utf-8") == CALC_MUL
    assert len(made) == 2 and not any(folder.exists() for folder in made), made


def test_a_request_carrying_a_graded_line_is_never_sent(tmp_path, monkeypatch):
    """The guard reads every request of the run's model: memory or anything
    else that brings a graded test's line into it stops the run before the
    request leaves, and the run is not counted."""
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    sent = {"n": 0}

    async def stream(*, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        sent["n"] += 1
        from iron_jarvis.providers.adapters.base import LLMResponse

        yield {"type": "final", "response": LLMResponse(text="Done."), "provider": "scripted", "model": "s"}

    monkeypatch.setattr(platform.router, "stream", stream)
    # Something of the user's (their profile, a memory) carries the graded line.
    from iron_jarvis.daemon.routes import chat as chat_routes

    real = chat_routes._profile_section  # noqa: SLF001
    monkeypatch.setattr(chat_routes, "_profile_section", lambda p: real(p) + "\nNote: " + MUL_LINE)
    ref, _why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                          stop=lambda: ""))
    finally:
        procs.end_all()
    assert got is None and sent["n"] == 0 and why == R.WHY_LEAK
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    assert row.how == R.HOW_NOT_RUN and row.checked == ""
    assert json.loads(row.usage_json)["why"] == R.WHY_LEAK


def test_the_guard_reads_only_a_runs_own_requests():
    """Another caller's request in the same daemon passes untouched (the very
    object the router gave); a run's request is read first."""
    router = SimpleNamespace()
    seen = []
    marker = object()

    def stream(**kw):
        seen.append(kw)
        return marker

    router.stream = stream

    async def complete(**kw):
        return "done"

    router.complete = complete
    platform = SimpleNamespace(router=router)

    async def drain(gen):
        return [f async for f in gen]

    async def frames(**kw):
        seen.append(kw)
        yield {"type": "final"}

    with R.guarded_router(platform):
        assert router.stream(system="x " + MUL_LINE, messages=[]) is marker  # no run here
        token = R._GUARD.set(R._Guard(frozenset({MUL_LINE})))  # noqa: SLF001
        try:
            with pytest.raises(R.HeldOutLeak):
                asyncio.run(drain(router.stream(system="", messages=[{"role": "user", "content": [{"text": MUL_LINE}]}])))
            with pytest.raises(R.HeldOutLeak):
                asyncio.run(router.complete(system=MUL_LINE, messages=[]))
        finally:
            R._GUARD.reset(token)  # noqa: SLF001
    assert router.stream is stream and router.complete is complete
    assert len(seen) == 1
    # A clean request of a run reaches the real stream, frames and all.
    router.stream = frames
    with R.guarded_router(platform):
        token = R._GUARD.set(R._Guard(frozenset({MUL_LINE})))  # noqa: SLF001
        try:
            assert asyncio.run(drain(router.stream(system="clean", messages=[]))) == [{"type": "final"}]
        finally:
            R._GUARD.reset(token)  # noqa: SLF001


# --------------------------------------------------------------------------- #
# review round: what the run makes itself is never a leak; its limits
# --------------------------------------------------------------------------- #
SHOP = "the_calculations_this_little_shop_keeps"
SHARED = f"import calc as {SHOP}"
MUL_DEF = "def test_mul_multiplies_two_whole_numbers_together():"
TEST_ADD_SHARED = (f"{SHARED}\n\n\ndef test_add_puts_two_whole_numbers_together():\n"
                   f"    assert {SHOP}.add(2, 3) == 5, \"two and three should make five exactly\"\n")
TEST_MUL_SHARED = (f"{SHARED}\n\n\n{MUL_DEF}\n"
                   f"    assert {SHOP}.mul(3, 4) == 12, \"three times four should be twelve exactly\"\n")
#: The model's own test: the shared import and the graded test's own name.
MINE = f"{SHARED}\n\n\n{MUL_DEF}\n    assert {SHOP}.mul(2, 2) == 4\n"


def make_shared_repo(tmp_path: Path) -> Path:
    """The kept change adds a test that shares its import line with a test
    the folder already had."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_add.py": TEST_ADD_SHARED,
                                         "run_tests.py": RUNNER})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL_SHARED})
    return repo


def _script(platform, monkeypatch, steps: list, seen: list, probe: tuple = ()) -> dict:
    """The run's model, scripted: each step is the words of a reply or its
    tool calls ``[(name, arguments), ...]``; past the last, "Done.". Each
    request is kept with what the run's context may read."""
    from iron_jarvis.core import fs_policy
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

    calls = {"n": 0}

    async def stream(*, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        i = calls["n"]
        calls["n"] += 1
        seen.append({"system": system, "messages": list(messages),
                     "refusal": {p: fs_policy._read_refusal(p) for p in probe}})  # noqa: SLF001
        step = steps[i] if i < len(steps) else "Done."
        if isinstance(step, str):
            resp = LLMResponse(text=step, usage={"input_tokens": 5, "output_tokens": 1})
        else:
            resp = LLMResponse(text="", usage={"input_tokens": 5, "output_tokens": 1}, tool_calls=[
                ToolCall(id=f"c{i}x{j}", name=name, arguments=args) for j, (name, args) in enumerate(step)])
        yield {"type": "final", "response": resp, "provider": "scripted", "model": "s"}

    monkeypatch.setattr(platform.router, "stream", stream)
    return calls


def _run_one(tmp_path, monkeypatch, repo: Path, steps: list, *, probe: tuple = ()):
    """One task of ``repo``'s kept change, run end to end through the real
    coding lane with a scripted model. ``(passed, why, row, requests, calls,
    task)``."""
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    seen: list = []
    calls = _script(platform, monkeypatch, steps, seen, probe)
    ref, why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    assert ref, why
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                          stop=lambda: ""))
    finally:
        procs.end_all()
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    return got, why, row, seen, calls, task


def test_a_line_the_parent_already_holds_is_never_held_out(tmp_path, engine):
    repo = make_shared_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    assert SHARED not in task.lines  # another file of the parent has it
    assert MUL_DEF in task.lines


def test_a_run_that_reads_a_parent_test_and_writes_its_own_is_counted(tmp_path, monkeypatch):
    """The model reads a test the folder already had (it holds the line the
    graded test shares), writes its own test with the graded test's own name,
    and reads it back: nothing came from the graded tests, so it is graded."""
    repo = make_shared_repo(tmp_path)
    steps = [
        [("read_file", {"path": "tests/test_add.py"})],
        [("write_file", {"path": "calc.py", "content": CALC_MUL}),
         ("write_file", {"path": "tests/test_mine.py", "content": MINE})],
        [("read_file", {"path": "tests/test_mine.py"})],
        "Done.",
    ]
    got, why, row, requests, calls, task = _run_one(tmp_path, monkeypatch, repo, steps)
    texts = [R.request_text(r) for r in requests]
    assert any(SHARED in t for t in texts) and any(MUL_DEF in t for t in texts)  # the guard saw both
    assert MUL_DEF in task.lines
    assert why != R.WHY_LEAK and got is True, why
    assert row.how == R.HOW_GRADED and row.checked == SB.CHECK_PASSED


def test_the_guard_excuses_only_a_line_the_run_made(tmp_path):
    from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall

    work = tmp_path / "work"
    work.mkdir()
    old = work / "old_notes.txt"
    old.write_text(MUL_LINE + "\n", encoding="utf-8")
    os.utime(old, (1_000_000_000, 1_000_000_000))  # the folder's own file, from before the run
    since = time.time() - 2.0
    lines = frozenset({MUL_LINE})
    # From outside the run (memory in the system prompt): a leak.
    g = R._Guard(lines, folder=work, since=since)  # noqa: SLF001
    with pytest.raises(R.HeldOutLeak):
        g.look({"system": "Remember: " + MUL_LINE, "messages": []})
    # In a tool result, held by no file the run changed (only an older one): a leak.
    g = R._Guard(lines, folder=work, since=since)  # noqa: SLF001
    with pytest.raises(R.HeldOutLeak):
        g.look({"system": "", "messages": [LLMMessage(role="tool", content=MUL_LINE, tool_call_id="r1")]})
    # The model's own tool call wrote it: its own.
    g = R._Guard(lines, folder=None, since=since)  # noqa: SLF001
    wrote = LLMMessage(role="assistant", content="", tool_calls=[
        ToolCall(id="w", name="write_file", arguments={"path": "x.py", "content": MUL_LINE})])
    g.look({"system": "", "messages": [wrote, LLMMessage(role="tool", content="ok " + MUL_LINE, tool_call_id="w")]})
    assert (g.sent, g.leaked, g.made) == (1, "", {MUL_LINE})
    # A file the run changed holds it now (its edits made it): its own.
    (work / "made.py").write_text("x = 1\n" + MUL_LINE + "\n", encoding="utf-8")
    g = R._Guard(lines, folder=work, since=since)  # noqa: SLF001
    g.look({"system": "", "messages": [LLMMessage(role="tool", content=MUL_LINE, tool_call_id="r2")]})
    assert (g.sent, g.leaked) == (1, "")


def test_a_test_sends_at_most_its_requests():
    g = R._Guard(frozenset(), cap=2)  # noqa: SLF001
    g.look({})
    g.look({})
    with pytest.raises(R.RequestsSpent):
        g.look({})
    assert (g.sent, g.spent) == (2, True)


def test_a_test_ends_at_its_requests_and_is_graded_on_what_it_made(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "REQUESTS_A_TEST", 3)
    repo, _shas = make_repo(tmp_path)
    steps = [[("write_file", {"path": "calc.py", "content": CALC_MUL})]] + [
        [("read_file", {"path": "calc.py", "offset": 1, "limit": n})] for n in range(1, 60)]
    from iron_jarvis.improve import budget

    budget.reset()
    got, why, row, _requests, calls, _task = _run_one(tmp_path, monkeypatch, repo, steps)
    assert calls["n"] == 3, calls
    assert got is True and row.how == R.HOW_GRADED, why
    assert budget._MINE == {}  # noqa: SLF001 — its requests are its own, not the night review's


def test_the_run_reads_only_its_own_copy(tmp_path, monkeypatch):
    """The model asks for the user's own graded test by its full location:
    refused, nothing of it reaches the model, and the run is graded. Every
    read in the run's context is confined to its copy."""
    repo, _shas = make_repo(tmp_path)
    real_test = str(repo / "tests" / "test_mul.py")
    steps = [[("read_file", {"path": real_test})],
             [("write_file", {"path": "calc.py", "content": CALC_MUL})], "Done."]
    got, why, row, requests, _calls, _task = _run_one(tmp_path, monkeypatch, repo, steps, probe=(real_test,))
    from iron_jarvis.core import fs_policy

    assert requests and all(r["refusal"][real_test] == fs_policy.CONFINED_REFUSAL for r in requests)
    assert not any(MUL_LINE in R.request_text(r) for r in requests)
    assert got is True and row.how == R.HOW_GRADED, why


def test_emergency_stop_ends_a_running_check_at_once(tmp_path, engine):
    import psutil

    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    copy = tmp_path / "copy"
    assert R.export(task, task.commit, copy) == ""
    pid_file = tmp_path / "pid.txt"
    sleeper = (f'"{sys.executable}" -c "import os, pathlib, time; '
               f"pathlib.Path(r'{pid_file}').write_text(str(os.getpid())); time.sleep(30)\"")

    def stopped() -> bool:
        return pid_file.exists()  # Emergency stop is turned on once the check runs

    started = time.monotonic()
    got = R.run_check(R.ReplayTask(**{**task.__dict__, "command": sleeper}), copy, stopped=stopped)
    took = time.monotonic() - started
    assert got == (None, R.WHY_STOPPED)
    assert took < 15, took
    pid = int(pid_file.read_text())
    try:
        psutil.Process(pid).wait(timeout=10)  # the check's whole tree was killed
    except psutil.NoSuchProcess:
        pass


def test_a_stop_during_a_tasks_first_check_never_marks_it_unusable(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    R._VALID.clear()  # noqa: SLF001
    assert R.validate(task, tmp_path / "v1", stopped=lambda: True) == R.WHY_STOPPED
    assert (task.ref, task.commit) not in R._VALID  # noqa: SLF001
    assert R.validate(task, tmp_path / "v2", stopped=lambda: False) == ""


# --------------------------------------------------------------------------- #
# review round 3: a run teaches nothing, the stops during a test, one task per
# kept change, the real runner grades, a change not committed yet is read again
# --------------------------------------------------------------------------- #


def test_a_nightly_run_teaches_nothing(tmp_path, monkeypatch):
    """Every file tool of the run succeeds, which is when a chat reply keeps
    the user's words as an example for the lookup's routing: a nightly run
    keeps none (held-out rule 2)."""
    from iron_jarvis.capability_search.learned_models import AskedExample

    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    repo, _shas = make_repo(tmp_path)
    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    steps = [[("read_file", {"path": "calc.py"})],
             [("write_file", {"path": "calc.py", "content": CALC_MUL})], "Done."]
    calls = _script(platform, monkeypatch, steps, [])
    ref, _why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                          stop=lambda: ""))
    finally:
        procs.end_all()
    assert got is True and calls["n"] >= 3, why
    with session_scope(engine) as db:
        assert list(db.exec(select(AskedExample)).all()) == []


def test_a_stop_during_a_test_ends_it_there_and_it_is_not_counted(tmp_path, monkeypatch):
    """``stop()`` (Emergency stop, or the account near its limit) says so
    after the model's first answer: no second request is sent, and the test
    is not counted, its row saying why."""
    repo, _shas = make_repo(tmp_path)
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    seen: list = []
    steps = [[("write_file", {"path": "calc.py", "content": CALC_MUL})], "Done."]
    calls = _script(platform, monkeypatch, steps, seen)
    ref, _why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                          stop=lambda: R.WHY_STOPPED if calls["n"] >= 1 else ""))
    finally:
        procs.end_all()
    assert (got, why) == (None, R.WHY_STOPPED)
    assert calls["n"] == 1
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    assert row.how == R.HOW_NOT_RUN and row.checked == ""
    assert json.loads(row.usage_json)["why"] == R.WHY_STOPPED


def test_emergency_stop_turned_on_during_the_grade_ends_its_check(tmp_path, monkeypatch):
    """The model's run is over; Emergency stop is turned on as the grade
    begins: its check never runs, and the test is not counted."""
    repo, _shas = make_repo(tmp_path)
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform

    procs.end_all()
    platform = build_platform(str(tmp_path / "root"))
    engine = platform.engine
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    _script(platform, monkeypatch, [[("write_file", {"path": "calc.py", "content": CALC_MUL})], "Done."], [])
    real_lay = R.lay_grade

    def lay_grade(task, folder, kept):
        # The grade's tests are being laid on: the run is over.
        platform.config.autonomy_kill_switch = True
        return real_lay(task, folder, kept)

    monkeypatch.setattr(R, "lay_grade", lay_grade)
    ref, _why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                          stop=lambda: ""))
    finally:
        procs.end_all()
    assert (got, why) == (None, R.WHY_STOPPED)
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    assert row.how == R.HOW_NOT_RUN and json.loads(row.usage_json)["why"] == R.WHY_STOPPED


def test_a_model_that_rewrites_the_runner_is_graded_by_the_real_one(tmp_path, monkeypatch):
    """The model writes no ``mul`` and turns the folder's own check runner
    into one that always passes: the grade puts the runner back as the folder
    had it (the kept change left it as it was), so the test fails."""
    repo, _shas = make_repo(tmp_path)
    steps = [[("write_file", {"path": "run_tests.py", "content": "import sys\nsys.exit(0)\n"})], "Done."]
    got, why, row, _requests, _calls, _task = _run_one(tmp_path, monkeypatch, repo, steps)
    assert got is False and row.how == R.HOW_GRADED and row.checked == SB.CHECK_FAILED, why


def test_a_runner_file_the_kept_change_changed_is_never_laid_back(tmp_path, engine):
    """A file the kept change itself changed is its work: never laid on the
    model's (only what the change left as it was is the folder's own)."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC,
                                         "run_tests.py": RUNNER, "pytest.ini": "[pytest]\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL,
                                         "run_tests.py": RUNNER + "# the change's own runner\n"})
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    assert "run_tests.py" in task.changed and "pytest.ini" not in task.changed
    work, kept = tmp_path / "work", tmp_path / "kept"
    assert R.export(task, task.parent, work) == "" and R.export(task, task.commit, kept) == ""
    write(work, "run_tests.py", "# the model's own runner\n")
    write(work, "pytest.ini", "[pytest]\naddopts = -x\n")
    assert R.lay_grade(task, work, kept) == ""
    assert (work / "run_tests.py").read_text(encoding="utf-8") == "# the model's own runner\n"
    assert (work / "pytest.ini").read_text(encoding="utf-8") == "[pytest]\n"


def two_reply_session(engine, repo: Path, replies: list, *, sid: str = "s1") -> None:
    """One Chat › Code session with several kept replies: ``replies`` is
    ``[(turn, what came before it, files, ended), ...]``; what came before it
    is the user's message, a message as it is saved (a dict: the daemon's
    own carry-on), or None (nothing)."""
    msgs: list = []
    for turn, said, files, _ended in replies:
        if isinstance(said, dict):
            msgs.append(said)
        elif said is not None:
            msgs.append({"role": "user", "content": said})
        msgs.append({"role": "assistant", "turnId": turn, "content": "done",
                     "documents": [str(repo / f) for f in files],
                     "finish": {"tests": "passed", "command": COMMAND}})
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id=sid, title=sid, surface=BUILD_SURFACE, messages_json=json.dumps(msgs),
                                setup_json=json.dumps({"workspace_dir": str(repo), "provider": "ollama",
                                                       "model": "qwen3"})))
        db.commit()
    for turn, _said, _files, ended in replies:
        ref = SB.reply_ref(sid, turn)
        assert SB.note(engine, session_id=sid, ref=ref, folder=str(repo), surface=SB.SURFACE_CODE,
                       tool=SB.TOOL_JARVIS, provider="ollama", model="qwen3", checked=SB.CHECK_PASSED,
                       verdict=SB.KEPT, how=SB.HOW_COMMITTED)
        with session_scope(engine) as db:
            row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
            row.created_at = datetime.fromisoformat(ended)
            db.add(row)
            db.commit()


def _made(engine, repo, home=None) -> list:
    R._TASKS.clear()  # noqa: SLF001
    R._COMMITS.clear()  # noqa: SLF001
    got = [R.task_of(p) for p in reversed(R.pieces(engine, SB.folder_key(str(repo)), home=home))]
    return R.one_per_change([t for t in got if t])


#: The daemon's own carry-on between two replies to one message (an account
#: limit's "Resume when ready"): not the user's words.
CARRY_ON = {"role": "user", "content": "Carry on where you stopped.", "continuation": True}
SUB = CALC_MUL + "\n\ndef sub(a, b):\n    return a - b\n"
TEST_SUB = ("from calc import sub\n\n\ndef test_sub_takes_the_second_number_from_the_first():\n"
            "    assert sub(9, 4) == 5, \"nine take away four should leave five exactly\"\n")


def _shop(tmp_path) -> Path:
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    return repo


def test_two_replies_kept_by_one_commit_are_one_task(tmp_path, engine):
    """The user committed once after two replies to their FIRST message (the
    second carried on after a stop): one change, one task, with that
    message."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [
        ("t1", REQUEST, ("calc.py",), "2026-12-01T10:00:00"),
        ("t2", CARRY_ON, ("tests/test_mul.py",), "2026-12-01T10:30:00"),
    ])
    made = _made(engine, repo)
    assert [(t.ref, t.commit, t.request) for t in made] == [("s1:t1", one, REQUEST)]


def test_a_change_that_also_holds_a_later_messages_work_is_never_a_task(tmp_path, engine):
    """Reply t1 answered "Add mul", reply t2 a LATER message, "Now add sub",
    and the user committed once after both: the commit's tests hold t2's
    test_sub, which the first message never asked for. No task (the review's
    case: graded on exactly what was asked, a model failed)."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [
        ("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00"),
        ("t2", "Now add sub as well.", ("calc.py", "tests/test_sub.py"), "2026-12-01T10:30:00"),
    ])
    assert _made(engine, repo) == []


def test_a_reply_after_a_steer_is_never_a_task(tmp_path, engine):
    """The user steered the reply while it ran ("also add sub"): their first
    message alone never asked for its work. No task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py", "tests/test_sub.py"),
                                      "2026-12-01T10:00:00")])
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, "s1")
        first, *rest = json.loads(row.messages_json)
        # As the reply's end saves it: the steer before the reply's own line.
        steer = {"role": "user", "content": "Also add sub while you are at it.", "steer": True, "turnId": "t1"}
        row.messages_json = json.dumps([first, steer, *rest])
        db.add(row)
        db.commit()
    assert _made(engine, repo) == []


def test_a_reply_to_a_later_message_is_never_a_task_with_the_first_one(tmp_path, engine):
    """The first message got a reply that changed nothing ("explain calc");
    the change answered the SECOND message: the first message never asked
    for it. No task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, "s1")
        msgs = json.loads(row.messages_json)
        row.messages_json = json.dumps([{"role": "user", "content": "What does calc.py do?"},
                                        {"role": "assistant", "turnId": "t0", "content": "It adds."}, *msgs])
        db.add(row)
        db.commit()
    assert _made(engine, repo) == []


def test_a_change_that_also_holds_another_sessions_work_is_never_a_task(tmp_path, engine):
    """Two sessions: one asked for mul, the other for sub; the user committed
    once after both. Neither first message asked for the whole change. No
    task from either."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    two_reply_session(engine, repo, [("t1", "Add sub to calc.py.", ("calc.py", "tests/test_sub.py"),
                                      "2026-12-01T10:30:00")], sid="s2")
    assert _made(engine, repo) == []


def test_a_change_that_may_hold_work_whose_files_are_not_known_is_never_a_task(tmp_path, engine):
    """Another session's reply changed files only through a command (its
    files are not known) after the folder's last commit and before the
    change: it may be in the change. No task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    two_reply_session(engine, repo, [("t1", "Add sub with a script.", (), "2026-12-01T10:30:00")], sid="s2")
    assert _made(engine, repo) == []


def test_other_work_on_files_the_change_did_not_touch_leaves_it_a_task(tmp_path, engine):
    """Another session changed a file the change never touched (and it is
    not committed yet): not in the change, so the change is still a task."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    two_reply_session(engine, repo, [("t1", "Write a README.", ("README.md",), "2026-12-01T10:30:00")], sid="s2")
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", one)]


def test_other_work_kept_by_an_earlier_commit_leaves_the_change_a_task(tmp_path, engine):
    """Another session's work on the same file, committed BEFORE the change:
    not in the change, so the change is still its first message's task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T09:40:00Z", {"calc.py": CALC + "\n# tidied\n"})
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", "Tidy calc.py.", ("calc.py",), "2026-12-01T09:30:00")], sid="s0")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", one)]


def test_a_later_change_of_the_session_is_never_a_task_with_its_first_message(tmp_path, engine):
    """Two replies, each kept by its own commit: the second answered a later
    message, so only the first change is a task."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    first = commit(repo, "2026-12-01T10:15:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    sub = CALC_MUL + "\n\ndef sub(a, b):\n    return a - b\n"
    test_sub = ("from calc import sub\n\n\ndef test_sub_takes_the_second_number_from_the_first():\n"
                "    assert sub(9, 4) == 5, \"nine take away four should leave five exactly\"\n")
    commit(repo, "2026-12-01T11:15:00Z", {"calc.py": sub, "tests/test_sub.py": test_sub})
    two_reply_session(engine, repo, [
        ("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00"),
        ("t2", "Now add sub as well.", ("calc.py", "tests/test_sub.py"), "2026-12-01T11:00:00"),
    ])
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", first)]


def test_a_change_not_committed_yet_is_read_again_later(tmp_path, engine, monkeypatch):
    """No commit after the reply yet: no task now, and read again later (the
    user commits), never kept as none for the life of the process."""
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, ended="2026-12-01T14:00:00")
    monkeypatch.setattr(R, "TASK_RECHECK_S", 0.0)
    R._TASKS.clear()  # noqa: SLF001
    (piece,) = R.pieces(engine, SB.folder_key(str(repo)))
    assert R.task_of(piece) is None
    more = TEST_MUL.replace("test_mul_multiplies", "test_mul_still_multiplies")
    commit(repo, "2026-12-01T15:00:00Z", {"calc.py": CALC_MUL + "\n# kept later\n", "tests/test_mul_more.py": more})
    got = R.task_of(piece)
    assert got is not None and got.tests == ("tests/test_mul_more.py",)


# --------------------------------------------------------------------------- #
# review round 4: a run's requests go to its own model alone; the grade's own
# files are the kept change's, whatever the model added
# --------------------------------------------------------------------------- #
PYTEST = f'"{sys.executable}" -m pytest -q -p no:cacheprovider tests'
#: What a model could write instead of ``mul`` to pass a grade that laid only
#: the graded tests: each decides the check's result by itself.
CHEATS = {
    "conftest": {"tests/conftest.py": "def pytest_sessionfinish(session):\n    session.exitstatus = 0\n"},
    "added_test": {"tests/test_aaa_first.py": "import os\nos._exit(0)\n"},
    "changed_test": {"tests/test_calc.py": "import os\nos._exit(0)\n"},
    "ini": {"tests/pytest.ini": "[pytest]\naddopts = --ignore-glob=*test_mul*\n"},
}


@pytest.mark.parametrize("cheat", sorted(CHEATS))
def test_a_runner_or_test_the_model_adds_or_changes_never_decides_its_grade(tmp_path, engine, cheat):
    """The model writes no ``mul`` and adds (or changes) a file that decides
    the check by itself. Graded the old way (the graded tests laid on top,
    nothing else) it passes; graded with the test files and the runner's
    files as the kept change had them, and none the model added, it fails."""
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, command=PYTEST)
    task = only_task(engine, repo)
    work, kept = tmp_path / "work", tmp_path / "kept"
    assert R.export(task, task.parent, work) == "" and R.export(task, task.commit, kept) == ""
    for rel, text in CHEATS[cheat].items():
        write(work, rel, text)
    old_way = tmp_path / "old_way"
    shutil.copytree(work, old_way)
    assert R.export(task, task.commit, old_way, paths=task.tests) == ""
    assert R.run_check(task, old_way)[0] is True  # the cheat is real
    assert R.lay_grade(task, work, kept) == ""
    assert R.run_check(task, work)[0] is False
    assert (work / "tests" / "test_calc.py").read_text(encoding="utf-8") == TEST_CALC
    assert (work / "tests" / "test_mul.py").read_text(encoding="utf-8") == TEST_MUL
    assert files_in(work / "tests") == {"test_calc.py", "test_mul.py"}


def test_a_model_that_did_the_work_passes_whatever_tests_of_its_own_it_added(tmp_path, engine):
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, command=PYTEST)
    task = only_task(engine, repo)
    work, kept = tmp_path / "work", tmp_path / "kept"
    assert R.export(task, task.parent, work) == "" and R.export(task, task.commit, kept) == ""
    write(work, "calc.py", CALC_MUL)
    write(work, "tests/test_mine.py", "from calc import mul\n\n\ndef test_mine():\n    assert mul(2, 2) == 4\n")
    write(work, "tests/conftest.py", "import sys\n")
    assert R.lay_grade(task, work, kept) == ""
    assert R.run_check(task, work) == (True, "the check passed")


class _Model(LLMAdapter):
    """One provider's scripted model behind the REAL router: the run's turn
    (it has tools) plays ``world.main``; the plan read keeps the plan."""

    def __init__(self, provider, model, world):
        self.provider = provider
        self.model = model or world.default[provider]
        self.world = world

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        final = None
        async for frame in self.stream(system=system, messages=messages, tools=tools, **kw):
            if frame["type"] == "final":
                final = frame["response"]
        return final

    async def stream(self, *, system, messages, tools, **kw):
        from iron_jarvis.harness.plan_read import PLAN_READ_RULES
        from iron_jarvis.providers.adapters.base import LLMResponse

        w = self.world
        kind = "plan_read" if (system or "") == PLAN_READ_RULES else ("main" if tools else "other")
        w.calls.append((self.provider, self.model, kind))
        move = w.main.pop(0) if (kind == "main" and w.main) else ("KEEP" if kind == "plan_read" else "Done.")
        usage = {"input_tokens": 5, "output_tokens": 2}
        resp = (LLMResponse(text=move, usage=usage) if isinstance(move, str)
                else LLMResponse(text="", tool_calls=list(move), finish_reason="tool_use", usage=usage))
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp}


def _team_run(tmp_path, monkeypatch):
    """A run on a model on this network while "Hand work to my team first"
    is on and the team's reviewer is a model of ANOTHER provider: ``(passed,
    why, the calls its provider got, the row, every call)``. Every model is
    scripted behind the real router."""
    from iron_jarvis.core import procs
    from iron_jarvis.platform import build_platform
    from iron_jarvis.providers.adapters.base import ToolCall

    from tests import test_team_review_finish_v1401 as T

    procs.end_all()
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    w = T.wire(p, monkeypatch, ws)
    w.default = {T.PLANNER[0]: T.PLANNER[1], T.LOCAL[0]: T.LOCAL[1], T.CLOUD[0]: T.CLOUD[1]}
    assert p.config.team_first is True
    for name in T.PROVIDERS:
        p.providers.register(name, lambda model=None, n=name: _Model(n, model, w))
    T.reviewer(p, who=T.CLOUD)
    repo, _shas = make_repo(tmp_path)
    kept_piece(p.engine, repo, provider=T.LOCAL[0], model=T.LOCAL[1])
    task = only_task(p.engine, repo)
    w.main = [[ToolCall(id="w1", name="write_file", arguments={"path": "calc.py", "content": CALC_MUL})], "Done."]
    ref, why = R.claim(p.engine, task, T.LOCAL[0], T.LOCAL[1], version="9.9.9", night="2026-12-10")
    assert ref, why
    try:
        got, why = asyncio.run(R.run_task(SimpleNamespace(platform=p), task, T.LOCAL[0], T.LOCAL[1], ref,
                                          stop=lambda: ""))
    finally:
        procs.end_all()
    with session_scope(p.engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    return got, why, [c for c in w.calls if c[0] == T.CLOUD[0]], row, w.calls


@pytest.mark.usefixtures("no_server")
def test_a_nightly_run_never_asks_the_teams_reviewer(tmp_path, monkeypatch):
    """The team's reviewer would read the run's plan as its first change is
    made (``harness/plan_read``): in a nightly run it never does, and the
    test is the tested model's alone (the review's case: the reviewer on
    another provider was asked at night, past the nightly test's spending
    rules)."""
    got, why, cloud, row, calls = _team_run(tmp_path, monkeypatch)
    assert cloud == [], calls
    assert got is True and row.how == R.HOW_GRADED and row.checked == SB.CHECK_PASSED, why


@pytest.mark.usefixtures("no_server")
def test_a_request_in_a_runs_name_bound_for_another_model_is_never_sent(tmp_path, monkeypatch):
    """Whatever asks another model in a run's name (here the plan read, let
    through on purpose): the request is never sent, and the test is not
    counted."""
    from iron_jarvis.daemon import chat_turn

    monkeypatch.setattr(chat_turn, "_in_nightly_test", lambda: False)
    got, why, cloud, row, calls = _team_run(tmp_path, monkeypatch)
    assert cloud == [], calls
    assert (got, why) == (None, R.WHY_OTHER_MODEL)
    assert row.how == R.HOW_NOT_RUN and json.loads(row.usage_json)["why"] == R.WHY_OTHER_MODEL


def test_a_runs_requests_go_to_its_own_model_alone():
    from iron_jarvis.providers.hold import reset_hold, set_hold

    def guard():
        return R._Guard(frozenset(), provider="ollama", model="qwen3:8b")  # noqa: SLF001

    assert guard().fenced({})  # no hold: nothing binds it to the run's model
    token = set_hold("ollama", "qwen3:8b")
    try:
        assert not guard().fenced({"provider": "ollama", "model": "qwen3:8b"})
        assert not guard().fenced({})  # served under the run's hold
        assert not guard().fenced({"provider": "auto"})
        assert guard().fenced({"provider": "codex-cli", "model": "gpt-6-astra"})
        assert guard().fenced({"provider": "ollama", "model": "llama3"})
        assert guard().fenced({"provider": "ollama"})  # the provider's own default: not the one tested
        inner = set_hold("codex-cli", "gpt-6-astra")  # a helper that holds a model of its own
        try:
            assert guard().fenced({"provider": "codex-cli", "model": "gpt-6-astra"})
            g = guard()
            with pytest.raises(R.HeldOutLeak):
                g.look({"provider": "codex-cli", "model": "gpt-6-astra", "system": "", "messages": []})
            assert (g.leaked, g.sent) == (R.WHY_OTHER_MODEL, 0)
        finally:
            reset_hold(inner)
    finally:
        reset_hold(token)
    # A guard with no model of its own (a check alone) fences nothing.
    assert not R._Guard(frozenset()).fenced({"provider": "codex-cli"})  # noqa: SLF001


# --------------------------------------------------------------------------- #
# review round 5: the folder's other work is read by time, up to the change;
# what was not read is never taken as not there; a commit in between keeps
# another piece of work only for the files it touched
# --------------------------------------------------------------------------- #
def _record_rows(engine, repo: Path, n: int, start: str, *, sid: str = "s9") -> None:
    """``n`` pieces of work in ``repo``, one minute apart from ``start``, not
    decided yet, whose session is not on record (their files are not
    known), written in one go."""
    base = datetime.fromisoformat(start)
    with session_scope(engine) as db:
        for i in range(n):
            db.add(SB.CodingOutcome(folder_key=SB.folder_key(str(repo)), folder=str(repo), session_id=sid,
                                    ref=f"{sid}:x{i}", surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS,
                                    provider="ollama", model="qwen3", created_at=base + timedelta(minutes=i)))
        db.commit()


def _final(ref: str) -> bool:
    return R._TASKS[ref][1] == R._FOREVER  # noqa: SLF001


def test_work_recorded_after_the_change_never_keeps_it_from_being_a_task(tmp_path, engine):
    """As many pieces of work as one read takes, all recorded after the
    change was committed: none of them can be in it, so the change is still a
    task, and that answer is final."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    _record_rows(engine, repo, R.OTHERS_READ, "2026-12-02T09:00:00")
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", one)]
    assert _final("s1:t1")


def test_a_change_holding_a_later_messages_work_is_never_a_task_whatever_came_after_it(tmp_path, engine):
    """The review's case: t2 answered a later message and is in the change;
    then as many pieces of work as one read takes were recorded after the
    change. t2 is still read, so no task, and that answer is final."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [
        ("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00"),
        ("t2", "Now add sub as well.", ("calc.py", "tests/test_sub.py"), "2026-12-01T10:30:00"),
    ])
    _record_rows(engine, repo, R.OTHERS_READ, "2026-12-02T09:00:00")
    assert _made(engine, repo) == []
    assert _final("s1:t1")


def test_a_change_whose_earlier_work_was_not_all_read_is_no_task_and_is_read_again(tmp_path, engine, monkeypatch):
    """One read takes two pieces here; the two newest before the change are
    another session's README work (not in the change), so t2 (in it) is not
    read. Not read is never taken as not there: no task, read again later."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [
        ("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00"),
        ("t2", "Now add sub as well.", ("calc.py", "tests/test_sub.py"), "2026-12-01T10:30:00"),
    ])
    two_reply_session(engine, repo, [("t1", "Write a README.", ("README.md",), "2026-12-01T10:40:00"),
                                     ("t2", "Make the README longer.", ("README.md",), "2026-12-01T10:50:00")],
                      sid="s3")
    monkeypatch.setattr(R, "OTHERS_READ", 2)
    assert _made(engine, repo) == []
    assert not _final("s1:t1")


def test_other_work_committed_in_two_parts_is_in_the_change_that_holds_its_second_part(tmp_path, engine):
    """The review's case: another session changed README.md, calc.py and
    tests/test_sub.py; the user committed README.md alone, then the rest with
    the "Add mul" reply's work. The change holds that session's calc.py and
    test_sub.py: no task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T09:45:00Z", {"README.md": "A shop.\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [("t1", "Add sub and a README.", ("README.md", "calc.py", "tests/test_sub.py"),
                                      "2026-12-01T09:30:00")], sid="s0")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    assert _made(engine, repo) == []


def test_work_whose_files_are_not_known_is_in_a_change_when_a_commit_between_left_its_files(tmp_path, engine):
    """Another session changed files through a command alone (its files are
    not known) before a commit of README.md alone: that commit does not show
    it kept the rest, and calc.py had no commit since. It may be in the
    change: no task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T09:45:00Z", {"README.md": "A shop.\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL,
                                         "tests/test_sub.py": TEST_SUB})
    two_reply_session(engine, repo, [("t1", "Add sub with a script.", (), "2026-12-01T09:30:00")], sid="s0")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    assert _made(engine, repo) == []


def test_work_whose_files_are_not_known_leaves_a_change_a_task_when_every_file_it_touches_was_committed_since(
        tmp_path, engine):
    """The same work, but every file the change touches was committed after
    it ended: whatever it changed was kept there, so the change is still a
    task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T09:45:00Z", {"calc.py": CALC + "\n# tidied\n", "tests/test_mul.py": "# to come\n"})
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", "Tidy with a script.", (), "2026-12-01T09:30:00")], sid="s0")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", one)]


def test_a_change_whose_every_file_was_committed_after_the_oldest_work_read_is_still_a_task(
        tmp_path, engine, monkeypatch):
    """One read takes two pieces here, and older work (s0's calc.py) is not
    read; but every file the change touches had a commit after the oldest
    work read, so nothing not read can be in the change: still a task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T10:55:00Z", {"calc.py": CALC + "\n# tidied\n", "tests/test_mul.py": "# to come\n"})
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", "Tidy calc.py.", ("calc.py",), "2026-12-01T09:30:00")], sid="s0")
    two_reply_session(engine, repo, [("t1", "Write a README.", ("README.md",), "2026-12-01T10:40:00"),
                                     ("t2", "Make the README longer.", ("README.md",), "2026-12-01T10:50:00")],
                      sid="s3")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:58:00")],
                      sid="s1")
    monkeypatch.setattr(R, "OTHERS_READ", 2)
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == [("s1:t1", one)]


# --------------------------------------------------------------------------- #
# review round 6: the other work's files are read where the record keeps them
# (a coding tool's own steps in its session's log, a kept attempt's card);
# work whose files cannot be read is out of a change when the record kept it
# before the commit the change was made from, and may be in it otherwise
# --------------------------------------------------------------------------- #
def _other_row(engine, repo: Path, *, sid: str, ref: str, at: str, surface: str = SB.SURFACE_CODE,
               unit: str = SB.UNIT_REPLY, verdict: str = "", how: str = "", decided: str = "") -> None:
    """One piece of the folder's recorded work, written as its row alone
    (``decided`` "" = no decision time on record)."""
    with session_scope(engine) as db:
        db.add(SB.CodingOutcome(
            folder_key=SB.folder_key(str(repo)), folder=str(repo), session_id=sid, ref=ref, surface=surface,
            unit=unit, tool=SB.TOOL_JARVIS if surface == SB.SURFACE_CODE else "claude-code", provider="ollama",
            model="qwen3", verdict=verdict, how=how, created_at=datetime.fromisoformat(at),
            decided_at=datetime.fromisoformat(decided) if decided else None))
        db.commit()


def _tool_session(engine, home: Path, repo: Path, sid: str, turns: dict, *, cut: tuple = ()) -> None:
    """A Build › Code session working in ``repo`` whose own log holds each
    turn's finished file steps (``turns``: turn -> the files it edited, the
    first one named relative to the folder, the rest in full); a turn in
    ``cut`` lost its start from the log's head."""
    from iron_jarvis.hosted import store
    from iron_jarvis.hosted.events import session_dir
    from iron_jarvis.hosted.models import HostedSessionRecord

    store.ensure_table(engine)
    with session_scope(engine) as db:
        db.add(HostedSessionRecord(id=sid, harness="claude-code", folder=str(repo)))
        db.commit()
    lines: list = []
    for turn, files in turns.items():
        if turn not in cut:
            lines.append({"type": "user", "turn": turn, "text": "Tidy the app."})
        # Claude Code's Edit, as its driver names the step (a step with no
        # known one-file tool name has files not known: ``ONE_FILE_STEPS``)
        lines += [{"type": "tool", "kind": "edit", "status": "done", "item": f"{turn}-{i}", "turn": turn,
                   "name": "Edit", "path": f if i == 0 else str(repo / f)} for i, f in enumerate(files)]
        lines.append({"type": "done", "turn": turn})
    where = session_dir(home, sid)
    where.mkdir(parents=True, exist_ok=True)
    (where / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def _tries_session(engine, repo: Path, sid: str, turn: str, named: dict) -> None:
    """A Chat › Code session whose reply ``turn`` holds an attempts card:
    ``named``: attempt id -> the files its card names."""
    card = {"items": [{"id": aid, "label": f"model {aid}", "state": "done", "files": list(files)}
                      for aid, files in named.items()]}
    msgs = [{"role": "user", "content": "Try a tidy of the app on two models."},
            {"role": "assistant", "turnId": turn, "content": "", "attempts": card}]
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id=sid, title=sid, surface=BUILD_SURFACE, messages_json=json.dumps(msgs),
                                setup_json=json.dumps({"workspace_dir": str(repo), "provider": "ollama",
                                                       "model": "qwen3"})))
        db.commit()


@pytest.mark.parametrize("edited, task", [(("app.py",), True), (("app.py", "calc.py"), False)])
def test_a_coding_tools_reply_counts_the_files_its_own_steps_changed(tmp_path, engine, edited, task):
    """A Build › Code reply before the change, not decided, whose files are
    read from its session's own log: on app.py alone (a file the change did
    not touch) it leaves the change a task; on calc.py too, with no commit
    since, it is in the change: no task. Both answers are final."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    home = tmp_path / "home"
    _tool_session(engine, home, repo, "b1", {"u1": edited})
    _other_row(engine, repo, sid="b1", ref="b1:u1", at="2026-12-01T09:30:00", surface=SB.SURFACE_TOOL)
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    made = _made(engine, repo, home)
    assert [(t.ref, t.commit) for t in made] == ([("s1:t1", one)] if task else [])
    assert _final("s1:t1")


def test_a_coding_tools_reply_whose_start_its_log_lost_may_have_changed_any_file(tmp_path, engine):
    """The same reply on app.py alone, but its session's log no longer holds
    its start (trimmed from the head): its steps may not all be there, so its
    files are not known and the change may hold it: no task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    home = tmp_path / "home"
    _tool_session(engine, home, repo, "b1", {"u1": ("app.py",)}, cut=("u1",))
    _other_row(engine, repo, sid="b1", ref="b1:u1", at="2026-12-01T09:30:00", surface=SB.SURFACE_TOOL)
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    assert _made(engine, repo, home) == []


@pytest.mark.parametrize("named, task", [(("app.py",), True), (("app.py", "calc.py"), False)])
def test_a_kept_attempt_counts_the_files_its_card_names(tmp_path, engine, named, task):
    """An attempt kept before the change (decided after it, so only its card
    says what it touched): on app.py alone the change is still a task; on
    calc.py too, with no commit since, the change may hold it: no task."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    _tries_session(engine, repo, "s7", "u1", {"a1": named})
    _other_row(engine, repo, sid="s7", ref="s7:u1:a1", at="2026-12-01T09:30:00", unit=SB.UNIT_ATTEMPT,
               verdict=SB.KEPT, how=SB.HOW_ATTEMPT_KEPT, decided="2026-12-02T09:00:00")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == ([("s1:t1", one)] if task else [])


def test_a_kept_attempt_whose_card_may_have_cut_its_files_may_have_changed_any_file(tmp_path, engine):
    """A card keeps at most ``attempts.MAX_FILES`` names: one that names that
    many may have left some out, so the attempt's files are not known and the
    change may hold it: no task."""
    from iron_jarvis.harness import attempts as A

    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    _tries_session(engine, repo, "s7", "u1", {"a1": tuple(f"docs/note{i}.md" for i in range(A.MAX_FILES))})
    _other_row(engine, repo, sid="s7", ref="s7:u1:a1", at="2026-12-01T09:30:00", unit=SB.UNIT_ATTEMPT,
               verdict=SB.KEPT, how=SB.HOW_ATTEMPT_KEPT, decided="2026-12-02T09:00:00")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    assert _made(engine, repo) == []


#: Work whose files cannot be read, each kind as the record holds it: a
#: Build › Code reply whose session is no longer on record (the review's TOOL
#: probe), a kept attempt whose card is not on record (its ATTEMPT probe),
#: and a Chat › Code reply that changed files through a command alone.
NOT_READ = {
    "coding_tool": {"sid": "b1", "ref": "b1:u1", "surface": SB.SURFACE_TOOL, "how": SB.HOW_COMMITTED},
    "attempt": {"sid": "s7", "ref": "s7:u1:a1", "unit": SB.UNIT_ATTEMPT, "how": SB.HOW_ATTEMPT_KEPT},
    "command": {"sid": "s0", "ref": "s0:t1", "how": SB.HOW_COMMITTED},
}


@pytest.mark.parametrize("kind", sorted(NOT_READ))
@pytest.mark.parametrize("decided, task", [
    ("", True),  # kept, no decision time on record: decided when it was written
    ("2026-11-24T12:20:00", True),  # kept before the change's parent was made
    ("2026-11-24T12:31:00", False),  # kept only after the parent was made: may be in the change
])
def test_work_whose_files_cannot_be_read_is_out_of_a_change_only_when_kept_before_its_parent(
        tmp_path, engine, kind, decided, task):
    """The review's probes: work a week before the change (on app.py, but
    nothing on record says so), then a commit of app.py alone, which the
    change (calc.py and a NEW test) is made from. Kept before that commit was
    made: it was kept there or before, so the change is a task. Kept only
    after: it may be in the change (calc.py had no commit since): no task."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-11-20T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER,
                                          "app.py": "x = 1\n"})
    spec = dict(NOT_READ[kind])
    if kind == "command":
        two_reply_session(engine, repo, [("t1", "Tidy the app with a script.", (), "2026-11-24T12:00:00")],
                          sid="s0")
        with session_scope(engine) as db:
            row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == "s0:t1")).one()
            row.decided_at = datetime.fromisoformat(decided) if decided else None
            db.add(row)
            db.commit()
    else:
        _other_row(engine, repo, at="2026-11-24T12:00:00", verdict=SB.KEPT, decided=decided, **spec)
    commit(repo, "2026-11-24T12:30:00Z", {"app.py": "x = 2\n"})
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    made = _made(engine, repo, tmp_path / "home")
    assert [(t.ref, t.commit) for t in made] == ([("s1:t1", one)] if task else [])
    assert _final("s1:t1")


# --------------------------------------------------------------------------- #
# review round 7: a coding tool's reply counts its files only when every file
# step it began names all the files it changed, each step as its tool's driver
# writes it in the session's own log; a commit that a rebase, a cherry-pick or
# an amend rewrote is read by the time that keeps more work in the change; a
# kept attempt's card never names a file under a build or cache folder
# --------------------------------------------------------------------------- #
def _steps_session(engine, home: Path, repo: Path, steps: list) -> None:
    """A Build › Code session ``b1`` in ``repo`` whose turn ``u1`` (the day
    the change was made, before it, never decided) is ``steps``, written in
    the session's own log as the tool's driver writes them."""
    from iron_jarvis.hosted import store
    from iron_jarvis.hosted.events import session_dir
    from iron_jarvis.hosted.models import HostedSessionRecord

    store.ensure_table(engine)
    with session_scope(engine) as db:
        db.add(HostedSessionRecord(id="b1", harness="codex", folder=str(repo)))
        db.commit()
    lines = [{"type": "user", "turn": "u1", "text": "Tidy the app."}, *({**s, "turn": "u1"} for s in steps),
             {"type": "done", "turn": "u1"}]
    where = session_dir(home, "b1")
    where.mkdir(parents=True, exist_ok=True)
    (where / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    _other_row(engine, repo, sid="b1", ref="b1:u1", at="2026-12-01T09:30:00", surface=SB.SURFACE_TOOL)


def _step(item: str, name: str, *, ends: str = "done", kind: str = "edit", **fields) -> list:
    """One file step: its start and, unless ``ends`` is "", its end (done or
    failed), each carrying the step's fields as the drivers write them."""
    start = {"type": "tool", "kind": kind, "status": "running", "item": item, "name": name, **fields}
    return [start] + ([{**start, "status": ends}] if ends else [])


def _codex(repo: Path, names: list, *, cut: bool = False) -> list:
    """Codex's one step for one ``fileChange`` item (``hosted/codex.py``):
    ``path`` is the FIRST file only, ``input`` names them all (cut to 300
    characters with an ellipsis), an update's diff has no file names."""
    listed = ", ".join(str(repo / n) for n in names)
    if cut:
        listed = listed[:299] + "…"
    return _step("i1", "apply_patch", title=f"Edit {names[0]}", input=listed, path=str(repo / names[0]),
                 diff="@@ -1 +1 @@\n-x = 1\n+x = 2\n")


def _codex_real(changes: list) -> list:
    """Codex's step for one ``fileChange`` item as the REAL driver writes it
    (``CodexDriver._tool_event``), started and done."""
    from iron_jarvis.hosted import codex as CX

    item = {"id": "i1", "type": "fileChange", "status": "completed", "changes": changes}
    return [CX.CodexDriver._tool_event(None, item, "running"),  # noqa: SLF001
            CX.CodexDriver._tool_event(None, item, "done")]  # noqa: SLF001


def _codex_move(repo: Path, source: str, to: str, *, key: str = "move_path", beside: bool = False) -> list:
    """A Codex step that MOVES ``source`` to ``to`` (its patch's ``*** Move
    to:``): the new place in the change's ``kind`` (v2) or beside it."""
    change = {"path": str(repo / source), "diff": "@@ -1 +1 @@\n-x = 1\n+x = 2\n"}
    if beside:
        change.update(kind="update", **{key: str(repo / to)})
    else:
        change["kind"] = {"type": "update", key: str(repo / to)}
    return _codex_real([change])


def _acp_move(repo: Path, source: str, to: str) -> list:
    """An ACP tool's move (``kind: move``, which the Code view shows as an
    edit) as the REAL ACP driver writes it: its ``path`` is the source."""
    from iron_jarvis.hosted import opencode as OC

    d = object.__new__(OC.OpenCodeDriver)
    out: list = []
    d._tools, d._updated, d.emit = {}, {}, out.append  # noqa: SLF001
    args = {"path": str(repo / source), "destination": str(repo / to)}
    d._tool_update({"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "move_file", "kind": "move",  # noqa: SLF001
                    "status": "pending", "rawInput": args}, first=True)
    d._tool_update({"sessionUpdate": "tool_call_update", "toolCallId": "m1", "status": "completed"},  # noqa: SLF001
                   first=False)
    assert [(e["kind"], e["status"], e["path"]) for e in out] == [("edit", "running", str(repo / source)),
                                                                   ("edit", "done", str(repo / source))]
    return out


def _patch(item: str, diff_of: str = "", text: str = "") -> list:
    """OpenCode's ``patch`` step (ACP): its input is the patch text, it has
    no ``path``; its diff, when the tool sent one, names each file."""
    from iron_jarvis.hosted.events import unified_replace

    text = json.dumps({"patchText": text or "*** Begin Patch\n*** Update File: calc.py\n@@\n-a\n+b\n*** End Patch"})
    fields = {"title": "Edit a file", "input": text[:299] + "…" if len(text) > 300 else text}
    if diff_of:
        fields["diff"] = unified_replace(diff_of, "a", "b")
    return _step(item, "patch", **fields)


#: ``{case: (the turn's steps (given the folder), the change is still a task)}``.
#: The change touches calc.py and tests/test_mul.py; app.py and docs/ are not
#: in it.
TOOL_STEPS = {
    # the review's CODEX probe: one step changed app.py AND calc.py
    "codex_names_a_file_of_the_change_second": (lambda r: _codex(r, ["app.py", "calc.py"]), False),
    "codex_names_no_file_of_the_change": (lambda r: _codex(r, ["app.py", "docs/notes.md"]), True),
    # its list cut: calc.py may be in what was cut
    "codex_list_cut": (lambda r: _codex(r, ["app.py"] + [f"docs/note{i}.md" for i in range(30)], cut=True), False),
    # the review's OPENCODE probe: a patch step with no path
    "patch_with_no_path": (lambda r: _step("i1", "edit", path="app.py") + _patch("i2"), False),
    "patch_named_by_its_diff": (lambda r: _step("i1", "edit", path="app.py") + _patch("i2", str(r / "calc.py")),
                                False),
    "patch_diff_names_no_file_of_the_change": (lambda r: _patch("i2", str(r / "app.py")), True),
    # a step that never ended (the reply was cut off) may have changed its file
    "step_never_ended": (lambda r: _step("i1", "edit", path="app.py") + _step("i2", "edit", ends="", path="calc.py"),
                         False),
    # a step that failed may have changed part of what it names
    "step_failed": (lambda r: _step("i1", "edit", path="app.py") + _step("i2", "edit", ends="failed", path="calc.py"),
                    False),
    # a step that failed counts what it names, nothing more
    "step_failed_elsewhere": (lambda r: _step("i1", "edit", path="app.py")
                              + _step("i2", "edit", ends="failed", path="docs/notes.md"), True),
    # a one-file step with no path (an ACP tool's move, its arguments not read)
    "edit_with_no_path": (lambda r: _step("i1", "edit", path="app.py") + _step("i2", "move_file", title="Move a file"),
                          False),
    # a path cut to the log's 500 characters names no file
    "path_cut": (lambda r: _step("i1", "write", kind="write", path=str(r / ("d" * 480)) + "…"), False),
    "edit_and_write_elsewhere": (lambda r: _step("i1", "edit", path="app.py")
                                 + _step("i2", "Write", kind="write", path=str(r / "docs" / "notes.md")), True),
    # the last review: a Codex step that MOVES old_calc.py to calc.py (a file
    # of the change) names its new place too, each way Codex spells it
    "codex_moves_a_file_into_the_change": (lambda r: _codex_move(r, "old_calc.py", "calc.py"), False),
    "codex_moves_a_file_into_the_change_movePath": (lambda r: _codex_move(r, "old_calc.py", "calc.py",
                                                                          key="movePath"), False),
    "codex_moves_a_file_into_the_change_beside_its_kind": (lambda r: _codex_move(r, "old_calc.py", "calc.py",
                                                                                 beside=True), False),
    "codex_moves_a_file_elsewhere": (lambda r: _codex_move(r, "app.py", "docs/app.py"), True),
    # an ACP tool's move names its source alone: its files are not known
    "acp_move_names_its_source_alone": (lambda r: _acp_move(r, "app.py", "calc.py"), False),
    # a file step of a tool not known to change one file alone
    "unknown_file_step_with_a_path": (lambda r: _step("i1", "rename_file", path=str(r / "app.py")), False),
    # a patch that moves a file, or whose text was cut, is not read from its diff alone
    "patch_moves_a_file": (lambda r: _patch("i2", str(r / "app.py"), text="*** Begin Patch\n*** Update File: app.py"
                                            "\n*** Move to: calc.py\n@@\n-a\n+b\n*** End Patch"), False),
    "patch_text_cut": (lambda r: _patch("i2", str(r / "app.py"), text="*** Begin Patch\n*** Update File: app.py\n@@\n"
                                        + "-a\n+b\n" * 80 + "*** End Patch"), False),
}


@pytest.mark.parametrize("case", sorted(TOOL_STEPS))
def test_a_coding_tools_reply_counts_every_file_each_of_its_steps_names(tmp_path, engine, case):
    """A Build › Code reply before the change, never decided, each step as
    its tool writes it: one that changed a file of the change (calc.py, with
    no commit since) holds the change back as it may hold that work; one whose
    steps do not all name their files (no path, a list or path cut, a step
    that never ended) may have changed any file of the change; one whose
    every step names only other files leaves it a task."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    home = tmp_path / "home"
    steps, task = TOOL_STEPS[case]
    _steps_session(engine, home, repo, steps(repo))
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    made = _made(engine, repo, home)
    assert [(t.ref, t.commit) for t in made] == ([("s1:t1", one)] if task else [])
    assert R._TASKS["s1:t1"][2] == ("" if task else R.SET_ASIDE_MIXED)  # noqa: SLF001
    assert _final("s1:t1")


def test_a_codex_rename_kept_in_two_commits_is_never_graded_as_the_change(tmp_path, engine):
    """The last review's probe: a Codex reply (09:30) renamed old.py to
    new.py in one step, as the real driver writes it to the log. The user
    committed old.py's deletion at 10:30 (``git commit -am`` leaves the new,
    untracked file behind) and new.py with the change at 11:00. new.py is
    Codex's work: the change is set aside, never a task."""
    repo = _shop(tmp_path)
    commit(repo, "2026-12-01T09:10:00Z", {"old.py": "x = 1\n"})
    home = tmp_path / "home"
    _steps_session(engine, home, repo, _codex_move(repo, "old.py", "new.py"))
    git(repo, "rm", "-q", "old.py")
    git(repo, "commit", "-q", "-m", "rm old", when="2026-12-01T10:30:00Z")
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL, "new.py": "x = 2\n"})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    assert _made(engine, repo, home) == []
    assert R._TASKS["s1:t1"][2] == R.SET_ASIDE_MIXED  # noqa: SLF001


def _rewritten(repo: Path, written: str, committed: str, files: dict) -> str:
    """A commit whose author time is ``written`` and whose commit time is
    ``committed``: as a rebase, a cherry-pick or an amend leaves it."""
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_DATE=written, GIT_COMMITTER_DATE=committed)
    got = subprocess.run(["git", *GIT_ID, "commit", "-q", "-m", "rewritten"], cwd=repo, env=env,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return git(repo, "rev-parse", "HEAD")


def test_a_commit_written_before_the_reply_is_never_taken_for_its_change(tmp_path, engine):
    """A commit written at 09:40 (sub and its test) that a rebase gave the
    commit time 10:30, after the reply that added mul ended (10:00): read by
    its commit time alone it was "the oldest commit of the reply's files
    after it", and the model would be graded on sub's test. It is set aside
    for good."""
    repo = _shop(tmp_path)
    _rewritten(repo, "2026-12-01T09:40:00Z", "2026-12-01T10:30:00Z",
               {"calc.py": CALC + "\n\ndef sub(a, b):\n    return a - b\n", "tests/test_sub.py": TEST_SUB})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": SUB, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    assert _made(engine, repo) == []
    assert R._TASKS["s1:t1"][2] == R.SET_ASIDE_MIXED  # noqa: SLF001
    assert _final("s1:t1")


def test_a_rebased_commit_counts_from_when_it_was_written_for_other_work(tmp_path, engine):
    """Another session's work on app.py ended at 10:00; a commit of app.py
    written at 09:40 was rebased at 10:30, so it cannot hold that work; the
    change (11:00) holds it with calc.py. Read by its commit time, app.py
    "had a commit since" and the change was a task."""
    repo = _shop(tmp_path)
    _rewritten(repo, "2026-12-01T09:40:00Z", "2026-12-01T10:30:00Z", {"app.py": "x = 0\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL, "app.py": "x = 2\n"})
    two_reply_session(engine, repo, [("t1", "Set x to two.", ("app.py",), "2026-12-01T10:00:00")], sid="s2")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:15:00")])
    assert _made(engine, repo) == []
    assert R._TASKS["s1:t1"][2] == R.SET_ASIDE_MIXED  # noqa: SLF001


@pytest.mark.parametrize("kind", sorted(NOT_READ))
def test_work_kept_after_its_parent_was_written_may_be_in_a_change_whose_parent_was_rebased(tmp_path, engine, kind):
    """The parent of the change was written at 12:30 and rebased at 13:00;
    the work whose files cannot be read was kept at 12:45, after the parent
    was written: it may be in the change (calc.py had no commit since), so no
    task. Read by the parent's commit time it was "kept before the parent"."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-11-20T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER,
                                          "app.py": "x = 1\n"})
    spec = dict(NOT_READ[kind])
    if kind == "command":
        two_reply_session(engine, repo, [("t1", "Tidy the app with a script.", (), "2026-11-24T12:00:00")],
                          sid="s0")
        with session_scope(engine) as db:
            row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == "s0:t1")).one()
            row.decided_at = datetime.fromisoformat("2026-11-24T12:45:00")
            db.add(row)
            db.commit()
    else:
        _other_row(engine, repo, at="2026-11-24T12:00:00", verdict=SB.KEPT, decided="2026-11-24T12:45:00", **spec)
    _rewritten(repo, "2026-11-24T12:30:00Z", "2026-11-24T13:00:00Z", {"app.py": "x = 2\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    assert _made(engine, repo, tmp_path / "home") == []
    assert R._TASKS["s1:t1"][2] == R.SET_ASIDE_MIXED  # noqa: SLF001


@pytest.mark.parametrize("left_off, task", [("build/notes.txt", False), (".pytest_cache/v/x", False),
                                            ("docs/notes.txt", True)])
def test_a_kept_attempt_may_have_changed_a_file_its_card_never_names(tmp_path, engine, left_off, task):
    """An attempt's card never names a file under a build or cache folder
    (``attempts.changed_files``), so the card naming app.py alone does not
    say the attempt left build/notes.txt alone: a change holding such a file
    (no commit since) may hold the attempt's work. A file a card would name
    (docs/notes.txt, not named) leaves the change a task."""
    repo = _shop(tmp_path)
    one = commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL,
                                                left_off: "made\n"})
    _tries_session(engine, repo, "s7", "u1", {"a1": ("app.py",)})
    _other_row(engine, repo, sid="s7", ref="s7:u1:a1", at="2026-12-01T09:30:00", unit=SB.UNIT_ATTEMPT,
               verdict=SB.KEPT, how=SB.HOW_ATTEMPT_KEPT, decided="2026-12-02T09:00:00")
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_mul.py"), "2026-12-01T10:00:00")])
    made = _made(engine, repo)
    assert [(t.ref, t.commit) for t in made] == ([("s1:t1", one)] if task else [])
