"""NIGHT TASKS IN THE SEALED ROOM (next leaps 29-a, master plan R3.9).

The rules for WHEN a night task is sealed and WHAT its record says; the room
itself is ``sandbox/room``.

* D-29.1 (settled): once a room works on this PC, night tasks use it by
  themselves — when the setting ``night_sealed`` is on (the default) and the
  task's folder has its room set up. Where no room is available the task
  runs as today and its record says "not sealed", with the reason
  (:func:`decide`).
* "The first night task in a folder asks once to set the room up for it":
  the Tonight list shows ONE card per folder with no answer yet
  (``routes/night_room``), naming the image, where it is downloaded from
  (D-29.3) and the install step, which is the ONE step with the internet
  (D-29.2). A first guess comes from the folder's files (:func:`guess`).
* THE SETUP STEP (:func:`prepare`) runs at the task's start, BEFORE its first
  turn — before any model has written a line: the image is downloaded when it
  is missing (the folder's yes named it), then the install command runs on a
  copy of the folder's BASE commit (``git archive``) with the network on and
  fills the folder's dependency volumes. Nothing a model wrote ever runs with
  the network on. A room that cannot be set up or started fails the task in
  words; nothing runs on the PC instead.
* "SEALED" IS READ FROM THE LEDGER (:func:`record_words`): the task's record
  says the sealed sentence only when every command row of the task (its own
  turn's and its helpers') says ``room`` — or ran nothing at all (a refusal
  before it ran). One row that ran anywhere else and the old sentence stays,
  with "Not sealed: …".
* 29-c (R5.20): on Linux with no working Docker or Podman, the room is made
  by bubblewrap (``sandbox/room_bwrap``): no image, no setup step, so NOTHING
  is asked — a folder's "no" still holds. Its record says the sealed sentence
  and, in the same breath, that this room shares the PC's system core and is
  weaker than a Docker or Podman room (:data:`SEALED_BWRAP`).
* 29-d (R5.21): on Windows with no working Docker or Podman, the room is
  Iron Jarvis's own small Linux (``sandbox/room_wsl``), set up ONCE for the
  PC on the user's press (the yes that names the download, D-29.3). Like
  bubblewrap's it has no image and no setup step per folder, so nothing is
  asked of a folder; its record says the sealed sentence of that room
  (``room_wsl.SEALED``). Which kinds work this way is ONE list,
  ``room.IMAGELESS``.
* The morning row lists the changed files that RUN BY THEMSELVES once the
  work is taken (hook folders, install scripts, CI files):
  :func:`self_running`. Short on purpose; never complete.

Every function BLOCKS (files, git, the engine, SQLite): callers on the event
loop use ``asyncio.to_thread``. None raises but :func:`prepare` (which raises
``RoomRefused`` in words).
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The record's sentence for a task whose every command ran in its room.
SEALED = (
    "Its commands ran in a sealed room that held only this task's copy of the folder and had no network."
)
#: 29-c: the record's sentence when bubblewrap made the room (the truth about
#: what such a room does not hide). Review of 29-c: its own first clause —
#: that room also held the PC's own programs and the main folder's packages,
#: read-only, so it never says "only this task's copy".
SEALED_BWRAP = (
    "Its commands ran in a sealed room that held this task's copy of the folder, with this PC's own programs and "
    "your main folder's packages read-only, and had no network. The room was made by bubblewrap, which shares "
    "this PC's system core with your other programs, so it is weaker than a sealed room made by Docker or Podman."
)
#: The start of the record's sentence for a task that was not sealed.
NOT_SEALED = "Not sealed: {why}."
OFF = "the sealed room for night tasks is turned off in Settings"
TRY_ON = "a task tried on several models does not use the sealed room yet"
NOT_SET_UP = (
    "this folder's sealed room has not been set up yet (Tonight asks once; or say "
    "\"set up the sealed room for this folder\" in chat)"
)
DECLINED = "you chose to run this folder's night tasks without the sealed room"
ROWS_OUTSIDE = "some of its commands did not run in its sealed room"
#: Why, when the reason its start found is no longer known (Iron Jarvis
#: restarted while the task ran).
STARTED_BEFORE = "it started without a sealed room"
#: How long the setup step may take.
PREPARE_TIMEOUT_S = 15 * 60.0
#: The note kinds this module writes (``harness/night.NOTE_KINDS``).
KIND_SEALED = "sealed"
KIND_NOT_SEALED = "not_sealed"
KIND_RUNS_ITSELF = "runs_itself"


def _why(text: str) -> str:
    """A reason as the middle of a sentence (no closing full stop)."""
    return str(text or "").strip().rstrip(".")


def not_sealed_words(why: str) -> str:
    return NOT_SEALED.format(why=_why(why))


# --------------------------------------------------------------------------- #
# the folder's first guess
# --------------------------------------------------------------------------- #

PYTHON_IMAGE = "python:3.12-slim"
NODE_IMAGE = "node:20-slim"
PLAIN_IMAGE = "debian:bookworm-slim"
#: Review (29-a): a package manager the image does not hold (pnpm, yarn) is
#: installed by the setup step into a package folder of its own, kept like
#: the packages (``sandbox/room.TOOLS_DIR``; its ``bin`` is first on the
#: room's PATH). ``corepack enable`` alone left it in the setup step's own
#: throwaway home, and the room has no network to fetch it again.
DEFAULT_PNPM = "pnpm@9"
DEFAULT_YARN = "yarn@1"
_PM_SPEC = re.compile(r"^(pnpm|yarn)@(\d+(?:\.\d+){0,2})(?:[+-][A-Za-z0-9.+-]*)?$")


def _package_manager(root: Path, name: str, default: str) -> str:
    """``pnpm@<version>`` from the folder's ``package.json`` ``packageManager``
    field when it names ``name``, else ``default``. Reads one small file;
    never raises."""
    import json

    try:
        raw = (root / "package.json").read_bytes()[:200_000]
        data = json.loads(raw.decode("utf-8", errors="replace"))
        spec = str((data or {}).get("packageManager") or "").strip() if isinstance(data, dict) else ""
    except (OSError, ValueError):
        return default
    m = _PM_SPEC.match(spec)
    if m and m.group(1) == name:
        return f"{name}@{m.group(2)}"
    return default


#: 29-b: the port a dev server of the folder's kind serves first, read from
#: its package.json's scripts (the first match wins).
_DEV_PORTS: tuple[tuple[str, int], ...] = (
    ("vite", 5173), ("astro", 4321), ("next", 3000), ("react-scripts", 3000), ("nuxt", 3000),
    ("webpack serve", 8080), ("webpack-dev-server", 8080),
)


def _dev_ports(root: Path) -> list[int]:
    """29-b: the page door's first guess for a folder: the port its dev
    server serves (a Node project: from its scripts; Django: 8000), or none.
    Reads one small file; never raises."""
    import json

    try:
        if (root / "manage.py").is_file():
            return [8000]
        raw = (root / "package.json").read_bytes()[:200_000]
    except OSError:
        return []
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return []
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return []
    words = " ".join(str(v) for k, v in scripts.items() if k in ("dev", "start", "serve", "preview"))
    for name, port in _DEV_PORTS:
        if name in words:
            return [port]
    return [3000] if words.strip() else []


def guess(folder: Any) -> dict[str, Any]:
    """A first guess at the folder's room from its own files: the image, the
    install step and the folders its packages land in. Never raises; reads
    only the folder's top level."""
    root = Path(str(folder or ""))

    def has(name: str) -> bool:
        try:
            return (root / name).is_file()
        except OSError:
            return False

    if has("pyproject.toml") or has("requirements.txt") or has("setup.py"):
        if has("requirements.txt") and not has("pyproject.toml") and not has("setup.py"):
            step = "python -m venv .venv && .venv/bin/pip install -q -r requirements.txt"
        else:
            step = "python -m venv .venv && (.venv/bin/pip install -q -e '.[dev]' || .venv/bin/pip install -q -e .)"
        return {"image": PYTHON_IMAGE, "prepare": step, "dep_paths": [".venv"], "ports": _dev_ports(root)}
    if has("package.json"):
        from ..sandbox.room import TOOLS_DIR

        tools = f"npm install -g -q --prefix /workspace/{TOOLS_DIR}"
        if has("pnpm-lock.yaml"):
            pm = _package_manager(root, "pnpm", DEFAULT_PNPM)
            step = f"{tools} {pm} && {TOOLS_DIR}/bin/pnpm install --frozen-lockfile"
            return {"image": NODE_IMAGE, "prepare": step, "dep_paths": ["node_modules", TOOLS_DIR],
                    "ports": _dev_ports(root)}
        if has("yarn.lock"):
            pm = _package_manager(root, "yarn", DEFAULT_YARN)
            step = f"{tools} {pm} && {TOOLS_DIR}/bin/yarn install --frozen-lockfile"
            return {"image": NODE_IMAGE, "prepare": step, "dep_paths": ["node_modules", TOOLS_DIR],
                    "ports": _dev_ports(root)}
        step = "npm ci" if has("package-lock.json") else "npm install"
        return {"image": NODE_IMAGE, "prepare": step, "dep_paths": ["node_modules"], "ports": _dev_ports(root)}
    return {"image": PLAIN_IMAGE, "prepare": "", "dep_paths": [], "ports": []}


def card(folder: str, engine_label: str) -> dict[str, Any]:
    """What the Tonight card shows for a folder with no answer yet."""
    from ..sandbox.room import image_source

    g = guess(folder)
    return {**g, "folder": folder, "source": image_source(g["image"]), "engine": engine_label}


# --------------------------------------------------------------------------- #
# deciding, and the setup step
# --------------------------------------------------------------------------- #


def session_places(git: "dict[str, Any] | None") -> "tuple[tuple[str, str], ...]":
    """Review of 29-c: a session's other folders as ``room_bwrap.misfit``
    pairs — its copy of the folder and its repository — from its git facts.
    The ONE list :func:`decide`'s callers pass for a session (``_seal_or_say``,
    and the three doors that carry a session on tonight: the board's drop,
    ``_start_continued`` and the phone's Carry on) and the switch's
    ``check_on``. PURE."""
    git = git or {}
    return (("its copy of the folder", str(git.get("worktree") or "")), ("its folder", str(git.get("repo") or "")))


def decide(config: Any, engine: Any, task: dict[str, Any],
           places: "tuple[tuple[str, Any], ...]" = ()) -> "tuple[dict[str, Any] | None, str]":
    """``(recipe, "")`` when this night task runs sealed, else ``(None,
    reason)`` — the reason in words for its record. ``places`` (29-c): the
    task's other folders once they are known (its copy and the repository,
    :func:`session_places`), as ``room_bwrap.misfit`` pairs. Iron Jarvis's
    own folder is the room's own answer (``room.bwrap_status``: inside a
    system folder, no room at all). BLOCKING (the engine's answer,
    remembered a minute; one row read)."""
    from ..sandbox import room as R
    from . import folder_defaults as FD

    if not bool(getattr(config, "night_sealed", True)):
        return None, OFF
    if task.get("try_on"):
        return None, TRY_ON
    st = R.status()
    if not st.ready:
        return None, st.reason or R.NO_ENGINE
    # Review of 29-e: a folder (or its repository, or its copy) that is or
    # holds a sign-in runs as before, "Not sealed" and why (D-29.1), in every
    # kind of room (the room's start checks again).
    why = R.sign_in_misfit(("its folder", str(task.get("folder") or "")), *places)
    if why:
        return None, why
    kept = FD.read_room(engine, str(task.get("folder") or ""))
    if R.imageless(st.kind):
        # 29-c / 29-d: bubblewrap's room (on Linux, or in Iron Jarvis's own
        # small Linux on Windows) needs nothing downloaded or set up for a
        # folder, so nothing is asked; a folder's "no" still holds.
        if kept is not None and kept.get("answer") != "yes":
            return None, DECLINED
        # Review of 29-c: a folder this room cannot hold (inside /opt, /usr,
        # ...; 29-d: not on a drive with a letter) runs as before, "Not
        # sealed" and why (D-29.1), never refused.
        why = R.misfit_for(st.kind, ("its folder", str(task.get("folder") or "")), *places)
        if why:
            return None, why
        return {"kind": st.kind}, ""
    if kept is None:
        return None, NOT_SET_UP
    if kept.get("answer") != "yes":
        return None, DECLINED
    return kept, ""


def _git(args: list[str], cwd: Any, timeout: float = 120.0) -> Any:
    """Iron Jarvis's own git in a sealed task's folder: only while its .git
    link is git's own (``sandbox/room.guard_host_git``, raises
    ``RoomRefused``), with hooks off and no file system monitor."""
    from ..git.integration import run_git
    from ..sandbox.room import guard_host_git, host_git_args
    from .branches import git_env

    guard_host_git(cwd)
    return run_git([*host_git_args(), *args], Path(str(cwd)), timeout=timeout,
                   env=git_env({"GIT_OPTIONAL_LOCKS": "0"}), identity=False, encoding="utf-8")


def prepare(recipe: dict[str, Any], *, folder: str, git: dict[str, Any], home: Any,
            on_spawn: Any = None) -> dict[str, Any]:
    """The folder's SETUP STEP, then the session's spec (``sandbox/room.
    clean_spec``). Downloads the image when it is missing (the folder's yes
    named it, D-29.3), then runs the install command on a copy of the
    folder's BASE commit with the network on (D-29.2), filling its dependency
    volumes. BLOCKING; raises ``RoomRefused`` in words."""
    import hashlib
    import shutil

    from ..core import procs
    from ..core.ids import utcnow
    from ..sandbox import room as R
    from .sessions import folder_key

    if R.imageless(recipe.get("kind")):
        # 29-c / 29-d: no image and no setup step; the room must still be
        # one this PC makes now.
        R.imageless_engine(recipe.get("kind"))
        return {"kind": str(recipe.get("kind")), "image": "", "deps": [], "at": utcnow().isoformat()}
    image = R.check_image(recipe.get("image"))
    deps_paths = R.check_dep_paths(recipe.get("dep_paths") or [])
    key = folder_key(folder)
    deps = [(R.volume_name(home, key, p), p) for p in deps_paths]
    eng = R._engine()
    if not R.image_present(image):
        R.pull(image, on_spawn=on_spawn)
    step = str(recipe.get("prepare") or "").strip()
    if step:
        base = str(git.get("base_commit") or "")
        worktree = str(git.get("worktree") or "")
        if not base or not worktree:
            raise R.RoomRefused("the base of its branch could not be found for the setup step")
        place = R.rooms_dir(home) / f"prep-{hashlib.sha256(key.encode()).hexdigest()[:10]}"
        R._rmtree(place)
        place.mkdir(parents=True, exist_ok=True)
        name = R.prepare_name(home, key)
        try:
            got = _git(["archive", "--format=tar", "-o", str(place / "base.tar"), base], worktree, 300.0)
            if not got.ok:
                raise R.RoomRefused(f"a copy of the folder's base could not be made ({R._first_line(got.err)})")
            for vol, _p in deps:
                R._call([*eng.cmd, "volume", "create", "--label", f"ironjarvis.room={R.home_tag(home)}", vol], 60.0)
            argv = R.prepare_argv(eng.cmd, name=name, image=image, src_dir=str(place), deps=deps, command=step,
                                  label=R.home_tag(home))
            R._call([*eng.cmd, "rm", "-f", name], R.REMOVE_TIMEOUT_S)
            r = procs.run(argv, timeout=PREPARE_TIMEOUT_S, env=R.engine_env(),
                          **({"on_spawn": on_spawn} if on_spawn is not None else {}))
            if r.timed_out:
                raise R.RoomRefused(
                    f"its setup step did not finish within {int(PREPARE_TIMEOUT_S // 60)} minutes")
            if r.returncode != 0:
                tail = [ln for ln in procs.text(r.stderr or r.stdout).splitlines() if ln.strip()]
                raise R.RoomRefused(f"its setup step failed ({R._first_line(tail[-1] if tail else '')})")
        finally:
            R.remove_container(name)
            shutil.rmtree(place, ignore_errors=True)
    return {"image": image, "deps": [[v, p] for v, p in deps], "at": utcnow().isoformat()}


def forget(engine: Any, folder: str, home: Any) -> bool:
    """Forget a folder's answer (the card asks again) and remove its
    dependency volumes. BLOCKING; never raises."""
    from ..sandbox import room as R
    from . import folder_defaults as FD
    from .sessions import folder_key

    kept = FD.read_room(engine, folder)
    try:
        FD.save_room(engine, folder, None)
    except Exception:  # noqa: BLE001
        log.warning("a folder's sealed room could not be forgotten", exc_info=True)
        return False
    if kept and kept.get("dep_paths"):
        key = folder_key(folder)
        R.remove_volumes([R.volume_name(home, key, p) for p in kept["dep_paths"]])
    return True


# --------------------------------------------------------------------------- #
# what the record says
# --------------------------------------------------------------------------- #

#: The tools that run a command.
COMMAND_TOOLS = ("shell", "process_start", "process_write")


def _session_ids(thread: str, messages: Any) -> list[str]:
    from .sessions import session_id_for

    ids = [session_id_for(thread)]
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        for h in m.get("helpers") or []:
            sid = str((h or {}).get("session") or "") if isinstance(h, dict) else ""
            if sid and sid not in ids:
                ids.append(sid)
    return ids[:200]


def ran_outside(engine: Any, thread: str, messages: Any) -> "int | None":
    """How many command rows of the task RAN somewhere other than its room
    (None = the ledger could not be read). A row that ran nothing (refused
    before it ran: no ``confinement`` and not ok) is not counted; a rehearsed
    row is not counted. BLOCKING."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ToolInvocation

        ids = _session_ids(thread, messages)
        with session_scope(engine) as db:
            rows = db.exec(
                select(ToolInvocation.ok, ToolInvocation.confinement, ToolInvocation.rehearsed)
                .where(ToolInvocation.session_id.in_(ids))  # type: ignore[attr-defined]
                .where(ToolInvocation.tool.in_(COMMAND_TOOLS))  # type: ignore[attr-defined]
            ).all()
    except Exception:  # noqa: BLE001
        log.warning("a night task's commands could not be read from the record", exc_info=True)
        return None
    outside = 0
    for ok, confinement, rehearsed in rows:
        if rehearsed:
            continue
        word = str(confinement or "")
        if word.startswith("room"):
            continue
        if not word and not ok:
            continue  # refused before it ran: nothing ran anywhere
        outside += 1
    return outside


def sealed_words(kind: Any) -> str:
    """The record's sealed sentence for a room of ``kind``: Docker's or
    Podman's (:data:`SEALED`), bubblewrap's (:data:`SEALED_BWRAP`), Iron
    Jarvis's own small Linux's (29-d: ``room_wsl.SEALED``). PURE."""
    if kind == "bwrap":
        return SEALED_BWRAP
    if kind == "wsl":
        from ..sandbox.room_wsl import SEALED as SEALED_WSL

        return SEALED_WSL
    return SEALED


def record_words(engine: Any, thread: str, messages: Any, setup: Any) -> "tuple[bool, str]":
    """``(True, SEALED)`` only for a sealed session whose every command row
    says ``room``; else ``(False, why)`` — "" for a session that was never
    sealed (its start already wrote why), or the "Not sealed" sentence when
    a row ran outside its room (or the record could not be read). BLOCKING."""
    from ..sandbox.room import SETUP_KEY, clean_spec

    spec = clean_spec(setup.get(SETUP_KEY)) if isinstance(setup, dict) else None
    if spec is None:
        return False, ""
    outside = ran_outside(engine, thread, messages)
    if outside == 0:
        return True, sealed_words(spec.get("kind"))
    if outside is None:
        return False, not_sealed_words("its record of commands could not be read")
    return False, not_sealed_words(ROWS_OUTSIDE)


#: Files that run by themselves once the work is taken (a merge, a commit, an
#: install, a push): hook folders, install scripts, CI files.
_SELF_RUNNING = re.compile(
    r"^(?:\.husky/|\.githooks/|\.git-hooks/|\.github/workflows/|\.circleci/|\.gitlab/|\.devcontainer/)"
    r"|(?:^|/)(?:\.pre-commit-config\.ya?ml|\.gitlab-ci\.yml|azure-pipelines\.ya?ml|Jenkinsfile"
    r"|package\.json|setup\.py|setup\.cfg|pyproject\.toml|\.npmrc|\.yarnrc(?:\.yml)?|\.envrc"
    r"|conftest\.py|Makefile|\.vscode/tasks\.json|\.vscode/settings\.json)$",
    re.IGNORECASE,
)
MAX_LISTED = 8


def self_running(worktree: str, base_commit: str) -> list[str]:
    """The changed (or new) files of a task's copy of the folder that run by
    themselves once the work is taken. BLOCKING; never raises."""
    if not worktree or not base_commit or not os.path.isdir(worktree):
        return []
    from ..sandbox.room import git_link_problem, guarded_copy, nested_git

    if git_link_problem(worktree):
        # Its .git link is not git's own any more: no git runs in it, and
        # the link itself is the file that would run things on the PC.
        return [".git"]
    # 29-a review: a repository the ROOM made inside a sealed copy (``N/.git``)
    # — its own config can name programs any git that goes into it runs (your
    # editor's, your terminal's). Found by a walk of the files, never by git
    # (git lists such a folder as ``N/``, or not at all once it is a submodule
    # entry). A task that ran on the PC made nothing the room could plant: a
    # submodule it fetched is no alarm.
    # 29-f: a FENCED copy's commands could plant one too (``guarded_copy``).
    out: list[str] = list(nested_git(worktree)) if guarded_copy(worktree) else []
    names: list[str] = []
    try:
        changed = _git(["-c", "core.quotepath=off", "diff", "--name-only", base_commit], worktree, 60.0)
        new = _git(["-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard"], worktree, 60.0)
        for got in (changed, new):
            if got.ok:
                names += [ln.strip() for ln in got.out.splitlines() if ln.strip()]
    except Exception:  # noqa: BLE001
        return out
    for n in names:
        n = n.replace("\\", "/")
        if _SELF_RUNNING.search(n) and n not in out:
            out.append(n)
    return out


def self_running_words(files: list[str]) -> str:
    if not files:
        return ""
    shown = ", ".join(files[:MAX_LISTED]) + (f" and {len(files) - MAX_LISTED} more" if len(files) > MAX_LISTED else "")
    return (f"Files that run by themselves once you take this work changed: {shown}. "
            "Look at them before you merge.")


def view(config: Any, engine: Any, *, probe: bool = True) -> dict[str, Any]:
    """The sealed room as Settings and Tonight show it: ready or not (and
    why), the engine's name, the setting, and the folders set up. BLOCKING."""
    from ..sandbox import room as R
    from . import folder_defaults as FD

    st = R.status() if probe else R.Status(False, None, "")
    bare = st.ready and R.imageless(st.kind)
    out = {
        **st.public(),
        "on": bool(getattr(config, "night_sealed", True)),
        "folders": [
            {"folder": r["folder"], "answer": r["room"].get("answer", ""),
             "image": r["room"].get("image", ""), "prepare": r["room"].get("prepare", ""),
             "dep_paths": list(r["room"].get("dep_paths") or []), "ports": list(r["room"].get("ports") or []),
             # 29-c (review): why bubblewrap's room cannot hold this folder
             # (its night tasks run as before), or ""; 29-d: the same for
             # Iron Jarvis's own small Linux.
             "why": R.misfit_for(st.kind, ("its folder", r["folder"])) if bare else ""}
            for r in FD.rooms_kept(engine)
        ],
    }
    # 29-d: on Windows, the setup of Iron Jarvis's own small Linux (offered
    # while there is no room; Windows' Linux layer off: Microsoft's page).
    from ..sandbox import room_wsl as RW

    home = getattr(config, "home", None)
    # Docker or Podman ready: nothing to set up (that room is used first).
    setup = RW.setup_view(home, None) if (home and probe and not (st.ready and st.kind == "container")) else None
    if setup is not None:
        out["setup"] = setup
    # 29-f (R5.23): on Windows, the fence for night tasks the room cannot
    # hold: ready on this PC or not (its measured trial) and each folder
    # whose own check was tried fenced. Absent off Windows.
    from . import night_fence as NF

    fence = NF.view(config, engine, home, probe=probe) if home else None
    if fence is not None:
        out["fence"] = fence
    return out


__all__ = [
    "DECLINED", "KIND_NOT_SEALED", "KIND_RUNS_ITSELF", "KIND_SEALED", "NOT_SET_UP", "OFF", "SEALED", "SEALED_BWRAP",
    "TRY_ON",
    "card", "decide", "forget", "sealed_words", "guess", "not_sealed_words", "prepare", "ran_outside", "record_words",
    "self_running", "self_running_words", "session_places", "view",
]
