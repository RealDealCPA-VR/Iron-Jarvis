"""28-c (R5.19): THE NIGHTLY TEST FROM YOUR OWN PAST CHANGES.

Idea 28 ("which model is best on my code"), phase c. A folder the user
turned the nightly test on for (``nightly_test_folders``, D-28.3: empty by
default) has its past KEPT changes given again, at night, to the models of
its coding record, and each is graded by the folder's own check with the
tests that change added. The panel "This folder's record" then shows a
second line per model, "Nightly test: passed 4 of 6", apart from the real
work. It chooses nothing (D-28.1).

ONE TASK, from one kept piece of a Chat › Code session (a ``work`` row of
the coding record: kept, its own check passed, a reply that names the files
it changed):

* the REQUEST is the user's own first message of that session;
* the STARTING FOLDER is the commit before the kept change (the oldest
  commit on the folder's current branch, made at or after the reply ended,
  that changed one of its files), exported with ``git archive`` into a
  scratch folder: files only, no ``.git``, no later commit;
* the GRADE is the folder's own check command from that reply's finish
  record, run in a copy of the model's finished folder with the tests the
  kept change added or changed laid on top, AFTER the run.

A task is used only when the check PASSES on the kept change itself and does
NOT pass on the folder before it with those tests (:func:`validate`): so a
"failed" is the model's, never a missing environment or a test that passes
anyway. The check borrows the folder's own ``.venv`` / ``node_modules``
(``harness/main_env``); nothing is installed.

THE HELD-OUT RULES:

1. the graded tests never enter the run folder (:func:`leaks`, before the
   run) or the model's context: every request the run's model is sent is
   read first, and one that carries a line of the graded tests is never sent
   (:class:`HeldOutLeak`; the run is then not counted). The run's reads are
   confined to its folder (``fs_policy.confine_reads``), it may use only
   :data:`REPLAY_TOOLS` (no command, no web, no extension, no helper, no
   memory tool), and every card it raises is declined;
2. its rows (``source="replay"``) are read by nothing but this module's view
   (:func:`nightly`); every other reader of the coding record leaves them
   out (``scoreboard._real``), pinned by ``tests/test_scoreboard_replay_heldout.py``;
3. one task runs ONCE per tool, model and app version: the row's ``ref`` is
   that tuple (:func:`replay_ref`), written as a claim BEFORE the run, so a
   night draws only tasks not drawn before;
4. a figure never mixes app versions: each model's line is its newest
   version's alone.

SPENDING (D-28.2): only a model on this PC, on the user's network or on a
plan with room; never one that bills per use; only while each account is
under 70% of its limits (read before each run and every
:data:`ACCOUNT_LOOK_S` during one); Local only work only on a model that
stays on the network (``improve/budget.may_spend``, the night review's own
rule). At most :data:`RUNS_A_NIGHT` runs a night, all folders together,
counted under the coding record's lock in the claim's own transaction. Only
in the night window, while Iron Jarvis is idle (``night_review.busy_reason``)
and never under Emergency stop (read before every step and every second of a
run). Runs are NOT in a sealed room (29's room needs a git copy of the
folder; the run folder has no ``.git``): each row says so.

Build › Code's coding tools (Claude Code, Codex and the rest) are not run at
night: each would start the real tool unattended.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import secrets
import shutil
import tarfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..harness import scoreboard as SB
from . import replay_folders as RF

log = logging.getLogger(__name__)

#: The most model runs the nightly test makes in one night, every folder
#: together.
RUNS_A_NIGHT = 4
#: The newest kept pieces read in one folder in one pass.
PIECES_READ = 60
#: The most graded tests one task carries.
TESTS_MAX = 20
#: A folder bigger than this is never copied for a test.
EXPORT_BYTES_MAX = 300 * 1024 * 1024
EXPORT_FILES_MAX = 20_000
#: One run's bound, and its rounds.
RUN_TIMEOUT_S = 900.0
RUN_ROUNDS = 40
#: One check's bound.
CHECK_TIMEOUT_S = 300.0
#: How often a running test reads its account's room again.
ACCOUNT_LOOK_S = 60.0
#: A graded test's line this long or longer is its own text.
LEAK_LINE_CHARS = 40
#: The request's bound.
REQUEST_CHARS = 20_000
#: A run's tool session: ``bench-`` (the approvals and the autonomy metrics
#: count its asks as the benchmark's, never the user's).
SESSION_PREFIX = "bench-replay-"
#: A run left "running" by a stop of Iron Jarvis.
ORPHAN_AFTER = timedelta(seconds=RUN_TIMEOUT_S * 2)

HOW_RUNNING = "running"
HOW_GRADED = "graded"
HOW_NOT_RUN = "not_run"

#: What a run's model may use: read, search and change files in its folder.
#: Every one is read-only or journaled (so the coding record's reading of a
#: model's commit never counts one), and none reaches past the folder.
REPLAY_TOOLS: frozenset[str] = frozenset({
    "read_file", "write_file", "edit_file", "multi_edit", "apply_patch",
    "glob", "grep", "list_files", "plan_update",
})
#: The posture: an edit inside the run folder runs; every other card is
#: declined by the run itself.
APPROVAL_MODE = "accept_edits"

#: The words (VOCABULARY.md).
LINE = "Nightly test"
SWITCH_LABEL = "Test models on this folder's past changes at night"
SWITCH_NOTE = (
    "Each night, while your PC is idle, a change you kept here is given again to the models above, "
    "on this PC, your network or a plan with room, never pay per use."
)
NOT_SEALED = "not in a sealed room"

SKIP_OFF = "off"
SKIP_STOPPED = "Emergency stop is on"
SKIP_WINDOW = "outside the night window"
SKIP_RUNNING = "a nightly test is already running"
SKIP_REVIEW = "the night review is running"

WHY_STOPPED = "Emergency stop was turned on"
WHY_ACCOUNT = "the account came near its limit during the test"
WHY_TIMEOUT = "the test ran past its time"
WHY_LEAK = "a line of the graded tests reached the model's request, so it was not sent"
WHY_RESTARTED = "Iron Jarvis stopped during the test"
WHY_FAILED_TO_RUN = "the model's run did not finish"


class HeldOutLeak(RuntimeError):
    """A request to the run's model carried a graded test's text."""


# --------------------------------------------------------------------------- #
# the task
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Piece:
    """One kept piece of a Chat › Code session, as its session kept it."""

    ref: str
    session_id: str
    turn_id: str
    #: The folder the user picked, and the session's own working folder (its
    #: copy of the folder on its own branch, else the same).
    folder: str
    work_folder: str
    local_only: bool
    #: When the reply ended (naive UTC).
    ended_at: datetime
    request: str
    command: str
    #: The absolute paths the reply's file tools made or changed.
    files: tuple[str, ...]


@dataclass(frozen=True)
class ReplayTask:
    """One task of the nightly test."""

    ref: str
    folder: str
    key: str
    #: The repository's top folder, and the picked folder inside it ("" = the
    #: top itself; ``/`` separated).
    top: str
    offset: str
    commit: str
    parent: str
    #: The graded tests (repository-relative), and of those the ones the
    #: change ADDED (no copy of them before it).
    tests: tuple[str, ...]
    added: tuple[str, ...]
    request: str
    command: str
    local_only: bool
    #: The graded tests' own lines (none the folder had before) and their
    #: contents' digests: the held-out text.
    lines: frozenset[str] = field(default_factory=frozenset)
    digests: frozenset[str] = field(default_factory=frozenset)


def _git(args: list[str], cwd: Any, *, timeout: float = 30.0, keep_bytes: bool = False) -> Any:
    """One read-only git call (no optional locks, no terminal prompt, paths
    unquoted, UTF-8). BLOCKING."""
    from ..git.integration import git_env, run_git

    return run_git(["-c", "core.quotepath=off", *args], Path(cwd), timeout=timeout,
                   env=git_env({"GIT_OPTIONAL_LOCKS": "0"}), identity=False, encoding="utf-8",
                   keep_bytes=keep_bytes)


def _naive_utc(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def pieces(engine: Any, key: str, *, limit: int = PIECES_READ) -> list[Piece]:
    """The folder's newest kept pieces a task can be made from: Chat › Code
    replies of the user's real work (never a backfilled row: its time is not
    the reply's end), kept, whose own check passed, whose session still
    names the files they changed, the check's command and a first message.
    BLOCKING; never raises."""
    from ..harness import council_hosts
    from ..harness import sessions as S

    if engine is None or not key:
        return []
    C = SB.CodingOutcome
    try:
        with session_scope(engine) as db:
            got = db.exec(
                select(C.ref, C.session_id, C.created_at, C.local_only)
                .where(C.folder_key == key, C.surface == SB.SURFACE_CODE, C.unit == SB.UNIT_REPLY,
                       C.source == SB.SOURCE_WORK, C.verdict == SB.KEPT, C.checked == SB.CHECK_PASSED)
                .order_by(col(C.created_at).desc()).limit(int(limit))
            ).all()
    except Exception:  # noqa: BLE001
        log.warning("the nightly test could not read the record of %s", key, exc_info=True)
        return []
    out: list[Piece] = []
    rows: dict[str, Any] = {}
    for ref, sid, at, local_only in got:
        sid = str(sid or "")
        ended = _naive_utc(at)
        if not sid or ended is None or not str(ref).startswith(sid + ":"):
            continue
        if sid not in rows:
            rows[sid] = SB._chat_row(engine, sid)  # noqa: SLF001
        row = rows[sid]
        if row is None or council_hosts.is_hidden(row):
            continue
        turn = str(ref)[len(sid) + 1:]
        messages = S._messages(row)  # noqa: SLF001
        first = next((m for m in messages if m.get("role") == "user"), None)
        request = _text_of((first or {}).get("content")).strip()[:REQUEST_CHARS]
        reply = next((m for m in messages if m.get("role") == "assistant" and str(m.get("turnId") or "") == turn
                      and isinstance(m.get("finish"), dict)), None)
        command = str(((reply or {}).get("finish") or {}).get("command") or "").strip()
        files = tuple(SB._documents_by_turn(row).get(turn) or ())  # noqa: SLF001
        folder = S.checkout_of(row)
        if not request or not command or not files or RF.key(folder) != key:
            continue
        setup_local = bool(S._setup(row).get("local_only"))  # noqa: SLF001
        out.append(Piece(
            ref=str(ref), session_id=sid, turn_id=turn, folder=folder,
            work_folder=S.folder_of(row) or folder, local_only=bool(local_only) or setup_local,
            ended_at=ended, request=request, command=command, files=files,
        ))
    return out


def _rel(path: str, base: str) -> "str | None":
    """``path`` relative to ``base`` (``/`` separated), None when outside."""
    try:
        rel = os.path.relpath(path, base).replace("\\", "/")
    except ValueError:
        return None
    if rel == ".." or rel.startswith("../") or os.path.isabs(rel) or rel == ".":
        return None
    return rel


def _lines(data: bytes) -> set[str]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return {ln.strip() for ln in text.split("\n") if len(ln.strip()) >= LEAK_LINE_CHARS}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


#: ``{piece ref: its task}`` read once per process (a kept change's commit
#: never moves), at most :data:`TASKS_KEPT`.
_TASKS: "dict[str, ReplayTask | None]" = {}
TASKS_KEPT = 500


def task_of(piece: Piece) -> "ReplayTask | None":
    """The task one kept piece makes, read from the folder's git history (once
    per process); None when it makes none. BLOCKING; never raises."""
    if piece.ref in _TASKS:
        return _TASKS[piece.ref]
    got = _task_of(piece)
    if len(_TASKS) >= TASKS_KEPT:
        _TASKS.clear()
    _TASKS[piece.ref] = got
    return got


def _task_of(piece: Piece) -> "ReplayTask | None":
    """The task one kept piece makes, read from the folder's git history; None
    when it makes none (not a repository, no commit of its files after the
    reply, a first commit, no test the change added or changed, a request that
    carries a line of those tests). BLOCKING (bounded git reads); never
    raises."""
    try:
        top_r = _git(["rev-parse", "--show-toplevel"], piece.folder)
        top = top_r.out.strip() if top_r.code == 0 else ""
        if not top:
            return None
        offset = "" if RF.key(top) == RF.key(piece.folder) else (_rel(piece.folder, top) or "")
        rels: list[str] = []
        for f in piece.files:
            rel = _rel(f, piece.work_folder)
            if rel is not None:
                rels.append(f"{offset}/{rel}" if offset else rel)
        if not rels:
            return None
        floor = int(piece.ended_at.replace(tzinfo=timezone.utc).timestamp())
        lg = _git(["log", "--reverse", "--no-renames", f"--since=@{max(0, floor - 1)}", "--format=%H %ct %P",
                   "HEAD", "--", *[f":(literal){r}" for r in rels]], top)
        if lg.code != 0:
            return None
        commit = parent = ""
        for line in lg.out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1].isdigit() and int(parts[1]) >= floor:
                commit, parent = parts[0], parts[2]
                break
        if not commit or not parent:
            return None
        diff = _git(["diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-status", "-z", parent, commit],
                    top)
        if diff.code != 0:
            return None
        fields = diff.out.split("\0")
        tests: list[str] = []
        added: list[str] = []
        for i in range(0, len(fields) - 1, 2):
            status, path = fields[i].strip(), fields[i + 1]
            if status in ("A", "M") and path and SB.is_test_path(path) and len(tests) < TESTS_MAX:
                tests.append(path)
                if status == "A":
                    added.append(path)
        if not tests:
            return None
        lines: set[str] = set()
        digests: set[str] = set()
        for path in tests:
            now = _git(["show", f"{commit}:{path}"], top, keep_bytes=True)
            if now.code != 0:
                return None
            before: set[str] = set()
            if path not in added:
                was = _git(["show", f"{parent}:{path}"], top, keep_bytes=True)
                before = _lines(was.stdout) if was.code == 0 else set()
            lines |= _lines(now.stdout) - before
            digests.add(_digest(now.stdout))
        if any(line in piece.request for line in lines):
            return None  # the request itself carries the graded tests
        return ReplayTask(
            ref=piece.ref, folder=piece.folder, key=RF.key(piece.folder), top=top, offset=offset,
            commit=commit, parent=parent, tests=tuple(tests), added=tuple(added),
            request=piece.request, command=piece.command, local_only=piece.local_only,
            lines=frozenset(lines), digests=frozenset(digests),
        )
    except Exception:  # noqa: BLE001
        log.warning("the nightly test could not read the change of %s", piece.ref, exc_info=True)
        return None


def _extract(tar_path: Path, dest: Path) -> None:
    with tarfile.open(tar_path) as tf:
        tf.extractall(dest, filter="data")


def export(task: ReplayTask, rev: str, dest: Path, *, paths: "tuple[str, ...]" = ()) -> str:
    """``rev``'s files (``paths`` only, when given) written into ``dest``:
    files alone, no ``.git``. "" = done, else why not. BLOCKING."""
    dest.mkdir(parents=True, exist_ok=True)
    if not paths:
        tree = _git(["ls-tree", "-r", "-l", "--full-tree", "-z", rev], task.top, timeout=60.0)
        if tree.code != 0:
            return "the folder's files could not be read"
        files = [e for e in tree.out.split("\0") if e.strip()]
        size = 0
        for entry in files:
            meta = entry.split("\t", 1)[0].split()
            if len(meta) >= 4 and meta[3].isdigit():
                size += int(meta[3])
        if len(files) > EXPORT_FILES_MAX or size > EXPORT_BYTES_MAX:
            return "the folder is too big to copy for a test"
    tar_path = dest.parent / f".{secrets.token_hex(6)}.tar"
    try:
        got = _git(["archive", "--format=tar", "-o", str(tar_path), rev, "--",
                    *[f":(literal){p}" for p in paths]], task.top, timeout=300.0)
        if got.code != 0 or not tar_path.is_file():
            return "the folder's files could not be copied"
        _extract(tar_path, dest)
        return ""
    finally:
        with contextlib.suppress(OSError):
            tar_path.unlink()


def leaks(task: ReplayTask, work: Path, prompt: str) -> list[str]:
    """Held-out rule 1 before a run: what of the graded tests is within the
    model's reach — a test the change added that is in the run folder, a
    file there with a graded test's exact content, or a graded test's line in
    the request. ``[]`` = none. BLOCKING (reads files)."""
    out: list[str] = []
    for rel in task.added:
        if (work / rel).exists():
            out.append(f"{rel} is in the run folder")
    if any(line in prompt for line in task.lines):
        out.append("the request carries a line of the graded tests")
    seen = 0
    for base, dirs, names in os.walk(work):
        dirs[:] = [n for n in dirs if n != ".git"]
        for name in names:
            seen += 1
            if seen > EXPORT_FILES_MAX:
                return out
            path = Path(base) / name
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                if _digest(path.read_bytes()) in task.digests:
                    out.append(f"{path.relative_to(work).as_posix()} holds a graded test")
            except OSError:
                continue
    return out


# --------------------------------------------------------------------------- #
# the check
# --------------------------------------------------------------------------- #
def run_check(task: ReplayTask, top: Path, *, stopped: "Callable[[], bool] | None" = None) -> tuple["bool | None", str]:
    """The folder's own check command in ``top``'s copy of the picked folder,
    with the folder's own ``.venv`` / ``node_modules`` borrowed (nothing
    installed). ``(True, why)`` passed (exit 0), ``(False, why)`` did not
    (another exit, or past :data:`CHECK_TIMEOUT_S`), ``(None, why)`` not run.
    BLOCKING (bounded)."""
    from ..core import procs
    from ..harness import main_env

    folder = top / task.offset if task.offset else top
    if not folder.is_dir():
        return None, "the folder is not in the copy"
    found = main_env.find(task.folder, str(folder), task.top, str(top))
    if found is not None and found.untrusted:
        return None, found.untrusted
    # The model's own code runs here, with nobody there: a Build session's
    # environment (``sandbox/native.build_env``: every secret by its name and
    # its value removed, this app's own folders out of PATH), never the
    # daemon's own.
    from ..sandbox.native import build_env

    env = {k: v for k, v in build_env().items() if not k.upper().startswith(("PYTHONHOME", "VIRTUAL_ENV"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if found is not None:
        env = found.apply(env)
    try:
        res = procs.run(task.command, timeout=CHECK_TIMEOUT_S, cwd=str(folder), env=env, shell=True)
    except OSError as exc:
        return None, f"the check could not start ({exc})"
    if stopped is not None and stopped():
        return None, WHY_STOPPED
    if res.timed_out:
        return False, "the check ran past its time"
    if res.returncode == 0:
        return True, "the check passed"
    return False, f"the check ended with exit code {res.returncode}"


#: ``{(task ref, commit): why}`` — a task's validation, once per process.
_VALID: dict[tuple[str, str], str] = {}


def validate(task: ReplayTask, root: Path, *, stopped: "Callable[[], bool] | None" = None) -> str:
    """"" when the task grades a model's work: its check PASSES on the kept
    change itself and does NOT pass on the folder before it with the graded
    tests laid on top. Else why not. Kept once per process. BLOCKING."""
    known = _VALID.get((task.ref, task.commit))
    if known is not None:
        return known
    kept = root / "kept"
    why = export(task, task.commit, kept)
    if not why:
        ok, said = run_check(task, kept, stopped=stopped)
        why = "" if ok else f"the check does not pass on the kept change ({said})"
    if not why:
        before = root / "before"
        why = export(task, task.parent, before) or export(task, task.commit, before, paths=task.tests)
        if not why:
            ok, said = run_check(task, before, stopped=stopped)
            if ok is None:
                why = said
            elif ok:
                why = "the graded tests already pass before the change"
    if why != WHY_STOPPED:
        _VALID[(task.ref, task.commit)] = why
    return why


# --------------------------------------------------------------------------- #
# the record (held-out rules 3 and 4)
# --------------------------------------------------------------------------- #
def replay_ref(version: str, task_ref: str, tool: str, provider: str, model: str) -> str:
    """Held-out rule 3: one row per task, tool, model and app version."""
    raw = "\0".join((version, tool, provider, model, task_ref))
    return "replay:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _facts(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else {}
    except (TypeError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def runs_tonight(engine: Any, night: str) -> int:
    """The nightly test's runs claimed for ``night``. BLOCKING."""
    C = SB.CodingOutcome
    since = utcnow() - timedelta(hours=40)
    with session_scope(engine) as db:
        got = db.exec(select(C.usage_json).where(C.source == SB.SOURCE_REPLAY, C.created_at >= since)).all()
    return sum(1 for raw in got if _facts(raw).get("night") == night)


def claim(engine: Any, task: ReplayTask, provider: str, model: str, *, version: str, night: str,
          cap: int = RUNS_A_NIGHT) -> tuple[str, str]:
    """Write the run's row BEFORE it runs: ``(ref, "")``, or ``("", why)`` —
    tonight's runs are at the cap, or this task already ran on this model
    and app version. The count and the write are ONE transaction under the
    coding record's lock. BLOCKING."""
    C = SB.CodingOutcome
    ref = replay_ref(version, task.ref, SB.TOOL_JARVIS, provider, model)
    since = utcnow() - timedelta(hours=40)
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        got = db.exec(select(C.usage_json).where(C.source == SB.SOURCE_REPLAY, C.created_at >= since)).all()
        if sum(1 for raw in got if _facts(raw).get("night") == night) >= int(cap):
            return "", f"tonight's {int(cap)} tests are done"
        db.add(C(
            folder_key=task.key, folder=task.folder, session_id="", unit=SB.UNIT_REPLY, ref=ref,
            surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS, provider=provider, model=model,
            checked="", verdict="", how=HOW_RUNNING, source=SB.SOURCE_REPLAY,
            local_only=bool(task.local_only), app_version=version,
            usage_json=json.dumps({"night": night, "task": task.ref, "commit": task.commit,
                                   "tests": len(task.tests), "room": NOT_SEALED}),
        ))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return "", "this change was already tested on this model and version"
    return ref, ""


def drawn(engine: Any, key: str, provider: str, model: str, version: str) -> set[str]:
    """The task refs already drawn for this model and version in the folder."""
    C = SB.CodingOutcome
    with session_scope(engine) as db:
        got = db.exec(select(C.usage_json).where(
            C.source == SB.SOURCE_REPLAY, C.folder_key == key, C.tool == SB.TOOL_JARVIS,
            C.provider == provider, C.model == model, C.app_version == version,
        )).all()
    return {str(_facts(raw).get("task") or "") for raw in got} - {""}


def finish(engine: Any, ref: str, *, passed: "bool | None", why: str, usage: "dict[str, Any] | None" = None) -> None:
    """The run's outcome on its row: passed / failed (graded) or not run."""
    C = SB.CodingOutcome
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        row = db.exec(select(C).where(C.ref == ref, C.source == SB.SOURCE_REPLAY)).first()
        if row is None:
            return
        facts = _facts(row.usage_json)
        facts["why"] = str(why or "")[:300]
        if usage:
            facts["usage"] = {k: usage.get(k) for k in ("input_tokens", "output_tokens") if k in usage}
        row.checked = "" if passed is None else (SB.CHECK_PASSED if passed else SB.CHECK_FAILED)
        row.how = HOW_NOT_RUN if passed is None else HOW_GRADED
        row.decided_at = utcnow()
        row.usage_json = json.dumps(facts)
        db.add(row)
        db.commit()


def settle_orphans(engine: Any) -> int:
    """Runs left "running" by a stop of Iron Jarvis are not run (counted as
    drawn, never in a figure). Called only when no run is going. BLOCKING."""
    C = SB.CodingOutcome
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        rows = db.exec(select(C).where(C.source == SB.SOURCE_REPLAY, C.how == HOW_RUNNING)).all()
        for row in rows:
            facts = _facts(row.usage_json)
            facts["why"] = WHY_RESTARTED
            row.how, row.decided_at, row.usage_json = HOW_NOT_RUN, utcnow(), json.dumps(facts)
            db.add(row)
        db.commit()
        return len(rows)


def words(passed: int, total: int) -> str:
    """"Nightly test: passed 4 of 6" (with "(too few to judge)" under the
    record's own minimum); "" with nothing graded. Pure."""
    if total <= 0:
        return ""
    said = f"{LINE}: passed {int(passed)} of {int(total)}"
    if total < SB.MIN_SAMPLES:
        said += f" ({SB.TOO_FEW})"
    return said


def nightly(engine: Any, key: str, *, withhold_local: bool = False) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    """THE VIEW (held-out rule 2: the one reader of the nightly test's rows).
    ``{(surface, tool, provider, model): {passed, failed, version, words}}``
    for the folder ``key``: each model's NEWEST app version with a graded run,
    that version's runs alone (rule 4). BLOCKING."""
    C = SB.CodingOutcome
    if engine is None or not key:
        return {}
    with session_scope(engine) as db:
        q = select(C.surface, C.tool, C.provider, C.model, C.app_version, C.checked, C.created_at).where(
            C.source == SB.SOURCE_REPLAY, C.folder_key == key,
            col(C.checked).in_((SB.CHECK_PASSED, SB.CHECK_FAILED)),
        )
        if withhold_local:
            q = q.where(C.local_only == False)  # noqa: E712
        got = db.exec(q).all()
    newest: dict[tuple[str, str, str, str], tuple[datetime, str]] = {}
    for surface, tool, provider, model, version, _checked, at in got:
        k = (str(surface), str(tool), str(provider), str(model))
        when = _naive_utc(at) or datetime.min
        if k not in newest or when > newest[k][0]:
            newest[k] = (when, str(version or ""))
    out: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for surface, tool, provider, model, version, checked, _at in got:
        k = (str(surface), str(tool), str(provider), str(model))
        if str(version or "") != newest[k][1]:
            continue
        g = out.setdefault(k, {"passed": 0, "failed": 0, "version": newest[k][1]})
        g["passed" if checked == SB.CHECK_PASSED else "failed"] += 1
    for g in out.values():
        g["words"] = words(g["passed"], g["passed"] + g["failed"])
    return out


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #
@dataclass
class _Guard:
    lines: frozenset[str]
    calls: int = 0
    leaked: str = ""

    def look(self, kwargs: dict[str, Any]) -> None:
        self.calls += 1
        if self.leaked:
            raise HeldOutLeak(self.leaked)
        text = request_text(kwargs)
        if any(line in text for line in self.lines):
            self.leaked = WHY_LEAK
            raise HeldOutLeak(WHY_LEAK)


_GUARD: "contextvars.ContextVar[_Guard | None]" = contextvars.ContextVar("ij_nightly_test_guard", default=None)


def _flatten(value: Any, out: list[str], depth: int = 0) -> None:
    if depth > 8 or len(out) > 20_000:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _flatten(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _flatten(v, out, depth + 1)
    elif value is not None and hasattr(value, "__dict__"):
        _flatten(vars(value), out, depth + 1)


def request_text(kwargs: dict[str, Any]) -> str:
    """Everything a model request carries as text: its system prompt and
    every message (the turn's memory and tool results included). Pure."""
    parts: list[str] = []
    _flatten(kwargs.get("system"), parts)
    _flatten(kwargs.get("messages"), parts)
    return "\n".join(parts)


@contextlib.contextmanager
def guarded_router(platform: Any):
    """While the block runs, every call of the platform's router made IN A
    RUN'S CONTEXT (:data:`_GUARD` set) is read first and refused when it
    carries a graded test's line; every other caller's call passes as
    before. Put back however the block ends."""
    router = platform.router
    had_stream = "stream" in vars(router)
    had_complete = "complete" in vars(router)
    real_stream = router.stream
    real_complete = router.complete

    def stream(*args: Any, **kwargs: Any):
        guard = _GUARD.get()
        if guard is not None:
            guard.look(kwargs)
        return real_stream(*args, **kwargs)

    async def complete(*args: Any, **kwargs: Any):
        guard = _GUARD.get()
        if guard is not None:
            guard.look(kwargs)
        return await real_complete(*args, **kwargs)

    router.stream = stream
    router.complete = complete
    try:
        yield
    finally:
        for name, had, real in (("stream", had_stream, real_stream), ("complete", had_complete, real_complete)):
            if had:
                setattr(router, name, real)
            else:
                with contextlib.suppress(AttributeError):
                    delattr(router, name)


def _stopped(config: Any) -> bool:
    try:
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(config))
    except Exception:  # noqa: BLE001 — cannot read the switch: hold
        return True


async def run_model(d: Any, task: ReplayTask, provider: str, model: str, folder: Path, top: Path, *,
                    stop: Callable[[], str]) -> dict[str, Any]:
    """ONE run: the request sent to ``provider`` / ``model`` (held for the
    turn: never another model) in ``folder``, on the coding lane with
    :data:`REPLAY_TOOLS` only, every card declined, reads confined to
    ``top``, every request read by the guard. ``stop()`` says why to stop
    now ("" = carry on). Returns ``{done, error, stopped, leaked, usage}``."""
    from types import SimpleNamespace

    from ..core import procs
    from ..core.approvals import resolve_as
    from ..core.fs_policy import confine_reads, release_reads, usable_workspace_root
    from ..daemon.chat_stream import stream_chat_turn
    from ..daemon.chat_turn import _harness_model
    from ..daemon.routes.chat import _approvals
    from ..daemon.schemas import ChatBody, ChatMessageBody
    from ..harness.sessions import session_id_for
    from ..personas.builtins import BUILTIN_PERSONAS
    from ..providers.hold import reset_hold, set_hold
    from .runners import parse_sse

    platform = d.platform
    out: dict[str, Any] = {"done": None, "error": "", "stopped": "", "leaked": "", "usage": {}}
    if not await asyncio.to_thread(usable_workspace_root, str(folder)):
        out["error"] = "the run folder was refused"
        return out
    try:
        names = set(platform.registry.names())
    except Exception:  # noqa: BLE001 — nothing armed rather than more
        names = set()
    ceiling = frozenset(n for n in REPLAY_TOOLS if n in names)
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content=task.request)], provider=provider, model=model,
        workspace_dir=str(folder), approval_mode=APPROVAL_MODE, local_only=bool(task.local_only),
    )
    session = session_id_for(SESSION_PREFIX + secrets.token_hex(6))
    approvals = _approvals(SimpleNamespace(platform=platform))
    deadline = time.monotonic() + RUN_TIMEOUT_S
    guard = _Guard(task.lines)

    def should_stop() -> bool:
        if guard.leaked:
            return True
        if time.monotonic() > deadline:
            out["stopped"] = out["stopped"] or WHY_TIMEOUT
            return True
        why = stop()
        if why:
            out["stopped"] = out["stopped"] or why
            return True
        return False

    g_token = _GUARD.set(guard)
    r_token = confine_reads([str(top)])
    hold = set_hold(*_harness_model(platform, provider, model))
    try:
        gen = await stream_chat_turn(
            platform, BUILTIN_PERSONAS, body, should_stop=should_stop, round_budget=RUN_ROUNDS,
            stay_in_chat=True, harness="auto", session_id=session, tool_ceiling=ceiling,
        )
        async with asyncio.timeout(RUN_TIMEOUT_S + 60.0):
            async with contextlib.aclosing(gen) as frames:
                async for chunk in frames:
                    for event, data in parse_sse(chunk):
                        if event == "approval":
                            # Nobody is there: the run's own answer is no.
                            resolve_as(approvals, str(data.get("id") or ""), "deny", actor="bench")
                        elif event == "error":
                            out["error"] = str(data.get("detail") or data.get("title") or "the run failed")[:300]
                        elif event == "done":
                            out["done"] = data
                            used = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                            out["usage"] = used
                    if should_stop() and out["stopped"] and out["stopped"] != WHY_TIMEOUT:
                        break
    except HeldOutLeak:
        pass
    except TimeoutError:
        out["stopped"] = out["stopped"] or WHY_TIMEOUT
    except Exception as exc:  # noqa: BLE001 — a run's failure is its own outcome
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        reset_hold(hold)
        release_reads(r_token)
        _GUARD.reset(g_token)
        await asyncio.to_thread(procs.end_session, session)
    out["leaked"] = guard.leaked
    return out


async def run_task(d: Any, task: ReplayTask, provider: str, model: str, ref: str, *,
                   stop: Callable[[], str]) -> "bool | None":
    """Run one claimed task on one model and write its outcome. True passed,
    False failed, None not counted (and why on its row). Its folders are
    removed afterwards."""
    from .bench import discard_agent_root, make_agent_root

    engine = d.platform.engine
    agent = await asyncio.to_thread(make_agent_root)
    grader: "Path | None" = None
    passed: "bool | None" = None
    why = ""
    usage: dict[str, Any] = {}
    try:
        top = agent / "work"
        why = await asyncio.to_thread(export, task, task.parent, top)
        if not why:
            problems = await asyncio.to_thread(leaks, task, top, task.request)
            why = "; ".join(problems)
        if not why:
            folder = top / task.offset if task.offset else top
            with guarded_router(d.platform):
                got = await run_model(d, task, provider, model, folder, top, stop=stop)
            usage = got.get("usage") or {}
            if got["leaked"]:
                why = got["leaked"]
            elif got["stopped"] and got["stopped"] != WHY_TIMEOUT:
                why = got["stopped"]
            elif got["done"] is None and not got["stopped"]:
                why = got["error"] or WHY_FAILED_TO_RUN
        if not why:
            # The graded tests are written only now, after the run, beside
            # its folder (held-out rule 1).
            grader = await asyncio.to_thread(make_agent_root)
            copy = grader / "copy"
            await asyncio.to_thread(shutil.copytree, top, copy, symlinks=True)
            why = await asyncio.to_thread(export, task, task.commit, copy, paths=task.tests)
            if not why:
                ok, said = await asyncio.to_thread(
                    run_check, task, copy, stopped=lambda: bool(stop()))
                passed, why = ok, said
    except Exception as exc:  # noqa: BLE001 — recorded as not run
        log.warning("the nightly test of %s failed to run", task.ref, exc_info=True)
        passed, why = None, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        await asyncio.to_thread(discard_agent_root, agent)
        if grader is not None:
            await asyncio.to_thread(discard_agent_root, grader)
    await asyncio.to_thread(finish, engine, ref, passed=passed, why=why, usage=usage)
    return passed


# --------------------------------------------------------------------------- #
# the night pass
# --------------------------------------------------------------------------- #
_RUNNING = False


def models_of(engine: Any, key: str) -> list[tuple[str, str]]:
    """The Chat › Code models of the folder's REAL record (``scoreboard._real``),
    most pieces first; never Auto or the demo model. BLOCKING."""
    from sqlalchemy import func

    C = SB.CodingOutcome
    with session_scope(engine) as db:
        got = db.exec(
            SB._real(select(C.provider, C.model, func.count()).where(  # noqa: SLF001
                C.folder_key == key, C.surface == SB.SURFACE_CODE, C.tool == SB.TOOL_JARVIS,
            )).group_by(C.provider, C.model).order_by(func.count().desc())
        ).all()
    out = []
    for provider, model, _n in got:
        p, m = str(provider or "").strip(), str(model or "").strip()
        if p and m and p.lower() != "auto" and not p.lower().startswith("mock"):
            out.append((p, m))
    return out


def _account_watch(platform: Any, provider: str, model: str, local_only: bool, night: str) -> Callable[[], str]:
    """``stop()`` for a run: Emergency stop at once, the account's room every
    :data:`ACCOUNT_LOOK_S` (read off the loop by the caller's task)."""
    state = {"at": time.monotonic(), "why": ""}

    def stop() -> str:
        if _stopped(getattr(platform, "config", None)):
            return WHY_STOPPED
        return state["why"]

    async def watch() -> None:
        from ..improve import budget

        while True:
            await asyncio.sleep(ACCOUNT_LOOK_S)
            why = await asyncio.to_thread(budget._account_refusal, platform, provider, "")  # noqa: SLF001
            if why:
                state["why"] = WHY_ACCOUNT
                return

    stop.watch = watch  # type: ignore[attr-defined]
    return stop


async def night_pass(d: Any, *, now: "datetime | None" = None, cap: int = RUNS_A_NIGHT) -> dict[str, Any]:
    """ONE look of the nightly test (inside the night review's loop, after
    its look). ``{"skipped": why}`` when nothing ran, else ``{"ran": n,
    "passed": n, "held": [why, ...]}``."""
    global _RUNNING
    from ..harness import night as N
    from ..improve import budget
    from ..improve import night_review as NR

    platform = d.platform
    config = platform.config
    folders = RF.folders_of(config)
    if not folders:
        return {"skipped": SKIP_OFF}
    if _stopped(config):
        return {"skipped": SKIP_STOPPED}
    at = now or N.now_local()
    if not N.window_open(config, at):
        return {"skipped": SKIP_WINDOW}
    if _RUNNING:
        return {"skipped": SKIP_RUNNING}
    if NR._IN_PASS:  # noqa: SLF001
        return {"skipped": SKIP_REVIEW}
    busy = await asyncio.to_thread(NR.busy_reason, d, at)
    if busy:
        return {"skipped": busy}
    _RUNNING = True
    engine = platform.engine
    version = SB._version()  # noqa: SLF001
    start, end = N.window_of(config)
    from ..harness.night_morning import night_key

    night = night_key(at, start, end)
    ran = passed_n = 0
    held: list[str] = []
    try:
        await asyncio.to_thread(settle_orphans, engine)
        for folder in folders:
            key = RF.key(folder)
            models = await asyncio.to_thread(models_of, engine, key)
            if not models:
                continue
            made: "list[ReplayTask] | None" = None
            for provider, model in models:
                done = await asyncio.to_thread(drawn, engine, key, provider, model, version)
                if made is None:
                    got = await asyncio.to_thread(pieces, engine, key)
                    made = [t for t in [await asyncio.to_thread(task_of, p) for p in reversed(got)] if t]
                for task in made:
                    if task.ref in done:
                        continue
                    # Every step reads the switches again (the run takes time).
                    if _stopped(config):
                        return {"ran": ran, "passed": passed_n, "held": [*held, WHY_STOPPED]}
                    if not N.window_open(config, now or N.now_local()):
                        return {"ran": ran, "passed": passed_n, "held": [*held, SKIP_WINDOW]}
                    if not RF.is_on(config, folder):
                        break
                    why = await asyncio.to_thread(
                        budget.may_spend, platform, provider=provider, model=model,
                        local_only=task.local_only, night=night,
                    )
                    if why:
                        held.append(why)
                        break  # this model, tonight
                    scratch = await asyncio.to_thread(_scratch)
                    try:
                        bad = await asyncio.to_thread(validate, task, scratch,
                                                      stopped=lambda: _stopped(config))
                    finally:
                        await asyncio.to_thread(_discard, scratch)
                    if bad:
                        continue
                    ref, why = await asyncio.to_thread(claim, engine, task, provider, model,
                                                       version=version, night=night, cap=cap)
                    if not ref:
                        if why.startswith("tonight"):
                            return {"ran": ran, "passed": passed_n, "held": [*held, why]}
                        continue
                    stop = _account_watch(platform, provider, model, task.local_only, night)
                    watcher = asyncio.create_task(stop.watch())  # type: ignore[attr-defined]
                    try:
                        result = await run_task(d, task, provider, model, ref, stop=stop)
                    finally:
                        watcher.cancel()
                        await asyncio.gather(watcher, return_exceptions=True)
                    ran += 1
                    passed_n += 1 if result else 0
                    break  # one task per model per look: the others get theirs
    finally:
        _RUNNING = False
    return {"ran": ran, "passed": passed_n, "held": held}


def _scratch() -> Path:
    from .bench import make_agent_root

    return make_agent_root()


def _discard(folder: Path) -> None:
    from .bench import discard_agent_root

    discard_agent_root(folder)


__all__ = [
    "APPROVAL_MODE", "HeldOutLeak", "LINE", "Piece", "REPLAY_TOOLS", "RUNS_A_NIGHT", "ReplayTask",
    "SWITCH_LABEL", "SWITCH_NOTE", "claim", "drawn", "export", "finish", "guarded_router", "leaks",
    "models_of", "night_pass", "nightly", "pieces", "replay_ref", "request_text", "run_check", "run_model",
    "run_task", "runs_tonight", "settle_orphans", "task_of", "validate", "words",
]
