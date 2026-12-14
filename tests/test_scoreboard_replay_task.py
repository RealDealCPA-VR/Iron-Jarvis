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
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import create_engine, select

from iron_jarvis.core.db import init_db, session_scope
from iron_jarvis.core.models import BUILD_SURFACE, ChatThreadRecord
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness_bench import replay as R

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


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'ij.db').as_posix()}")
    init_db(eng)
    return eng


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
    ref, why = R.claim(engine, task, "scripted", "s", version="9.9.9", night="2026-12-10")
    assert ref and not why
    d = SimpleNamespace(platform=platform)
    try:
        got = asyncio.run(R.run_task(d, task, "scripted", "s", ref, stop=lambda: ""))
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
    from iron_jarvis.harness_bench.bench import agent_runs_root

    assert not any((agent_runs_root()).glob("*/work")) if agent_runs_root().is_dir() else True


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
        got = asyncio.run(R.run_task(SimpleNamespace(platform=platform), task, "scripted", "s", ref,
                                     stop=lambda: ""))
    finally:
        procs.end_all()
    assert got is None and sent["n"] == 0
    with session_scope(engine) as db:
        row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).one()
    assert row.how == R.HOW_NOT_RUN and row.checked == ""
    assert json.loads(row.usage_json)["why"] == R.WHY_LEAK


def test_the_guard_reads_only_a_runs_own_requests():
    """Another caller's request in the same daemon passes untouched."""
    router = SimpleNamespace()
    seen = []

    def stream(**kw):
        seen.append(kw)
        return "ok"

    router.stream = stream

    async def complete(**kw):
        return "done"

    router.complete = complete
    platform = SimpleNamespace(router=router)
    with R.guarded_router(platform):
        assert router.stream(system="x " + MUL_LINE, messages=[]) == "ok"  # no run here
        token = R._GUARD.set(R._Guard(frozenset({MUL_LINE})))  # noqa: SLF001
        try:
            with pytest.raises(R.HeldOutLeak):
                router.stream(system="", messages=[{"role": "user", "content": [{"text": MUL_LINE}]}])
            with pytest.raises(R.HeldOutLeak):
                asyncio.run(router.complete(system=MUL_LINE, messages=[]))
        finally:
            R._GUARD.reset(token)  # noqa: SLF001
    assert router.stream is stream and router.complete is complete
    assert len(seen) == 1
