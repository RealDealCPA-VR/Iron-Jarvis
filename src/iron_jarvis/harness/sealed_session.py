"""ANY SESSION YOU CHOOSE, IN THE SEALED ROOM (next leaps 29-b, master plan R4.33).

29-a sealed the night's tasks. Here a Chat › Code session is sealed BY THE
USER: a "Sealed room" switch in the session's menu and in the start box. The
room itself, its refusals and its Stop are ``sandbox/room``; this module is
the SWITCH: when a session may be sealed, what turning it on and off does,
and what the screen says about it.

* THE SWITCH IS THE SESSION'S OWN (``setup.sealed``, ``room.SWITCH_KEY``), like
  Local only's. It is written ONLY here (and the night writes its own spec);
  a session PATCH has no field for it. Whether a call runs in the room is
  still decided beneath ``shell`` and ``process_start``, keyed on the session
  (``room.sealed_spec``), never on a model argument.
* ON needs a session with its OWN COPY of the folder (a session on its own
  branch: the room holds only that copy, never the folder itself), a room
  that works on this PC, and the folder's room set up (the yes on the card
  that names the image, where it comes from and the install step, D-29.2 and
  D-29.3 — the same answer the Tonight card keeps). The memory says "getting
  ready" BEFORE the switch is written, so no command of the session can run
  on the PC in between; then the folder's setup step runs (``night_room.
  prepare``: the image, then the install with the network on, on the BASE
  commit, before any model writes a line) and the room starts. Until it is
  ready EVERY command refuses in words (``room.PENDING``); nothing runs on the
  PC instead.
* OFF ASKS: the route refuses an off without ``confirm`` (the page's ask, the
  chat tool's card), and a HELD session never turns it off (``room.HOLDS_KEY``:
  the night holds its task sealed, since its record reads every command row).
  The hold check and the write are ONE transaction under the conversation
  write lock. Off removes the room (its programs end with it; its history
  copy moves to the trash) and the session's next commands run as before.
* 29-c (R5.20): on Linux with no working Docker or Podman the room is made
  by bubblewrap (``sandbox/room_bwrap``): no image and no setup step, so ON
  asks nothing more of the folder; the model is told what that room is
  (:func:`model_note`), and it has no page door.
* 29-d (R5.21): on Windows with no working Docker or Podman, the room is Iron
  Jarvis's own small Linux (``sandbox/room_wsl``), set up once for the PC;
  like bubblewrap's (``room.IMAGELESS``) ON asks nothing of the folder, and
  its model is told what that room holds (``room_wsl.MODEL_NOTE``).
* "SEALED" ON THE SCREEN is what the session's setup says (``view``); "sealed"
  on a record is still read from the ledger (``night_room.record_words``).

Every function here BLOCKS (SQLite, the engine) but :func:`run_setup`;
callers on the event loop use ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

#: The words of the switch.
NEEDS_COPY = (
    "The sealed room holds a session's own copy of the folder, never the folder itself, and this session "
    "works in the folder itself. Start a new session with the sealed room on: it gets its own copy."
)
NO_FOLDER = "A session with no folder cannot use the sealed room: start one in a folder."
HELD = (
    "The night shift runs this session's task in the sealed room, so the sealed room stays on for it."
)
OFF_ASK = (
    "Turn off the sealed room for this session? Its next commands run on your PC, as you, and can reach "
    "your other folders and the network."
)
#: The chat tool's card: the same ask, naming the session (its title and
#: folder) — review 1 of 29-b.
OFF_ASK_NAMED = (
    "Turn off the sealed room for {session}? Its next commands run on your PC, as you, and can reach your "
    "other folders and the network."
)
SET_UP_FIRST = "This folder's sealed room has not been set up yet."
GETTING_READY = "the sealed room is still getting ready"
SETUP_FAILED = "its setup failed: {why}"
GONE = "That coding session no longer exists."
#: For the MODEL of a session the user sealed (``routes/build.start_build_turn``).
MODEL_NOTE = (
    "Your commands run in a sealed room: a Linux machine (sh, not Windows) that holds only this session's "
    "copy of the folder at /workspace, with no network and none of the PC's other files. The project's "
    "packages were installed there when the room was set up, and nothing can be downloaded now. A program "
    "you start in the background (a dev server) runs in the room too; when it serves a port the room's page "
    "door opens, process_start says the address on this PC where its page can be seen."
)
#: 29-c: the same for a room bubblewrap made (no image, each command a room
#: of its own, so nothing it leaves running outlives it and it has no page door).
MODEL_NOTE_BWRAP = (
    "Your commands run in a sealed room with no network: this session's copy of the folder at /workspace "
    "(the only place you can change), and, read-only, this Linux PC's system folders (/usr, /etc, /opt) with "
    "their programs. The main folder's .venv and node_modules, and the folder of the Python or Node they use "
    "when it is installed elsewhere, are there read-only when it has them, and nothing can be downloaded or "
    "installed now. "
    "Most programs installed in the user's home folder are NOT there (uv in ~/.local/bin, cargo in ~/.cargo/bin): "
    "run the .venv's own programs instead (python -m pytest, not uv run pytest). Every command starts fresh: a "
    "program you start in the background runs on a network of its own, so no page it serves can be seen from "
    "this PC and your other commands cannot reach it either: start it and test it in one command."
)
#: 29-c: the words beside a ready room bubblewrap made, where a page door would be.
NO_DOOR_BWRAP = (
    "It has no page door: in a room bubblewrap makes, each command has a network of its own, so a page "
    "served in it cannot be seen here."
)
#: The codes a refusal carries, for the page.
CODE_CONFIRM = "confirm"
CODE_HELD = "held"
CODE_SETUP = "room_setup"
CODE_NOT_AVAILABLE = "not_available"
CODE_NEEDS_COPY = "needs_copy"
#: The states the screen shows.
READY = "ready"
GETTING_READY_STATE = "getting_ready"
NOT_READY = "not_ready"


class SealRefused(Exception):
    """The switch could not change; ``str()`` is plain words."""

    def __init__(self, words: str, *, status: int = 409, code: str = "", card: "dict[str, Any] | None" = None):
        super().__init__(words)
        self.status = status
        self.code = code
        self.card = card


#: The switch's own lock: one change of one session's switch at a time (the
#: memory and the setup move together under it).
_LOCK = threading.Lock()
#: thread id -> {"state": getting_ready | failed, "why": str, "box": {...}}
_JOBS: dict[str, dict[str, Any]] = {}


def _engine_of(platform: Any) -> Any:
    return getattr(platform, "engine", None)


def _home_of(platform: Any) -> Any:
    return getattr(getattr(platform, "config", None), "home", None)


# --------------------------------------------------------------------------- #
# what the screen says
# --------------------------------------------------------------------------- #


def view(thread_id: str, setup: Any) -> "dict[str, Any] | None":
    """``sealed`` on a session's view: None when it is not sealed; else
    ``{on, held, state, why, image, ports}`` — ``state`` ready (its room is
    set up), getting_ready (its setup step runs now) or not_ready (``why``
    says why; every command refuses). PURE but for the in-memory job."""
    from ..sandbox import room as R

    if not isinstance(setup, dict):
        return None
    spec = R.clean_spec(setup.get(R.SETUP_KEY))
    on = spec is not None or setup.get(R.SWITCH_KEY) is True
    if not on:
        return None
    # No lock here: a session's view can be built inside another writer's
    # transaction, and one dict read is whole (the job is replaced, never
    # changed in place, except its state words).
    job = dict(_JOBS.get(str(thread_id)) or {})
    if spec is not None:
        state, why = READY, ""
    elif job.get("state") == GETTING_READY_STATE:
        state, why = GETTING_READY_STATE, ""
    else:
        state = NOT_READY
        why = str(job.get("why") or "") or R.NOT_FINISHED
    return {
        "on": True,
        "held": bool(R.clean_holds(setup.get(R.HOLDS_KEY))),
        "state": state,
        "why": why,
        "image": (spec or {}).get("image", ""),
        "ports": list((spec or {}).get("ports") or []),
        # 29-c: "bwrap" when bubblewrap makes (or is making) the room; 29-d:
        # "wsl" in Iron Jarvis's own small Linux.
        "kind": str((spec or {}).get("kind") or job.get("kind") or ""),
    }


def model_note(thread_id: str, setup: Any) -> str:
    """29-c: what the MODEL of a session the user sealed is told about where
    its commands run, by its room's kind — the spec once set up, else the
    kind its setup is getting ready. PURE but for the in-memory job."""
    from ..sandbox import room as R

    spec = R.clean_spec(setup.get(R.SETUP_KEY)) if isinstance(setup, dict) else None
    kind = (spec or {}).get("kind") or (_JOBS.get(str(thread_id)) or {}).get("kind") or ""
    if kind == R.KIND_WSL:
        from ..sandbox.room_wsl import MODEL_NOTE as MODEL_NOTE_WSL

        return MODEL_NOTE_WSL
    return MODEL_NOTE_BWRAP if kind == R.KIND_BWRAP else MODEL_NOTE


def list_mark(setup: Any) -> bool:
    """A list row's "Sealed" mark: the session's switch is on or its room is
    set up. PURE."""
    from ..sandbox import room as R

    if not isinstance(setup, dict):
        return False
    return setup.get(R.SWITCH_KEY) is True or R.clean_spec(setup.get(R.SETUP_KEY)) is not None


# --------------------------------------------------------------------------- #
# turning it on
# --------------------------------------------------------------------------- #


def _folder_of(setup: dict[str, Any], git: "dict[str, Any] | None") -> str:
    return str((git or {}).get("checkout") or setup.get("workspace_dir") or "")


def folder_ready(platform: Any, folder: str, places: "tuple[tuple[str, Any], ...]" = ()) -> "dict[str, Any]":
    """For a NEW session in ``folder`` (the start box): the folder's room
    recipe when it may start sealed. Raises :class:`SealRefused` — the room is
    not available here (``not_available``), or the folder's room is not set
    up (``room_setup``, with the card the page shows). ``places`` (29-c): the
    session's other folders when known (``room_bwrap.misfit`` pairs).
    BLOCKING."""
    from ..sandbox import room as R
    from . import folder_defaults as FD
    from . import night_room as NR

    st = R.status()
    if not st.ready:
        raise SealRefused(f"{_sentence(st.reason or R.NO_ENGINE)}", code=CODE_NOT_AVAILABLE)
    # Review of 29-e: a folder (or its repository, or its copy) that is or
    # holds a sign-in is refused in words now, in every kind of room — never
    # a setup card first (the room's start checks again).
    why = R.sign_in_misfit(("its folder", folder), *places)
    if why:
        raise SealRefused(_sentence(why[:1].upper() + why[1:]), code=CODE_NOT_AVAILABLE)
    if R.imageless(st.kind):
        # 29-c / 29-d: nothing to download or set up for the folder; review of
        # 29-c: a folder this room cannot hold (inside /opt, /usr, ...; 29-d:
        # not on a drive with a letter) is refused in words now, never after
        # a setup that fails.
        why = R.misfit_for(st.kind, ("its folder", folder), *places,
                           ("Iron Jarvis's own folder", str(_home_of(platform) or "")))
        if why:
            raise SealRefused(_sentence(why[:1].upper() + why[1:]), code=CODE_NOT_AVAILABLE)
        return {"kind": st.kind}
    kept = FD.read_room(_engine_of(platform), folder)
    if kept is None or kept.get("answer") != "yes":
        raise SealRefused(SET_UP_FIRST, code=CODE_SETUP,
                          card=NR.card(folder, st.engine.label if st.engine else ""))
    return kept


def new_session_places(folder: str) -> "tuple[tuple[str, str], ...]":
    """Review of 29-e (round 4): the other folder a NEW session in ``folder``
    will have (the start box; it has no copy yet): its repository's top
    folder, named as :func:`check_on` names it (``night_room.session_places``:
    "its folder"), so a folder inside a repository that is or holds a sign-in
    is refused in words at once, never a setup card first. () when the folder
    is in no repository. BLOCKING (git, bounded)."""
    from .branches import inspect_folder

    root = str(inspect_folder(folder).get("root") or "")
    return (("its folder", root),) if root else ()


def new_session_ready(platform: Any, folder: str) -> "dict[str, Any]":
    """:func:`folder_ready` for the start box's NEW sealed session, with its
    repository (:func:`new_session_places`). BLOCKING."""
    return folder_ready(platform, folder, new_session_places(folder))


def _sentence(text: str) -> str:
    t = " ".join(str(text or "").split())
    return t if t.endswith((".", "!", "?")) else t + "."


def check_on(platform: Any, thread_id: str) -> "tuple[dict[str, Any], dict[str, Any], str]":
    """``(recipe, git facts, folder)`` when the session may be sealed now;
    raises :class:`SealRefused` in words otherwise. BLOCKING."""
    from . import sessions as S
    from .branches import facts_of

    row = S.get_row(_engine_of(platform), thread_id)
    if row is None:
        raise SealRefused(GONE, status=404)
    setup = S._setup(row)
    if setup.get(S.NO_FOLDER_KEY) is True:
        raise SealRefused(NO_FOLDER, code=CODE_NEEDS_COPY)
    git = facts_of(setup)
    if not git or not git.get("worktree") or git.get("removed_at"):
        raise SealRefused(NEEDS_COPY, code=CODE_NEEDS_COPY)
    from .night_room import session_places

    folder = _folder_of(setup, git)
    recipe = folder_ready(platform, folder, session_places(git))
    return recipe, git, folder


def _write_switch(engine: Any, thread_id: str, change: Any) -> dict[str, Any]:
    """Read the session's setup, let ``change(setup)`` check it and change it
    (it raises :class:`SealRefused` to refuse), and write it back — the check
    and the write in ONE transaction under the conversation write lock (a
    hold the night writes meanwhile cannot slip between them). Returns the
    setup written. BLOCKING."""
    from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
    from ..core.models import ChatThreadRecord
    from ..daemon.routes.chat import _clean_setup
    from . import sessions as S

    with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
        row = db.get(ChatThreadRecord, str(thread_id or ""))
        if row is None or not S.is_build_thread(row):
            raise SealRefused(GONE, status=404)
        setup = S._setup(row)
        change(setup)
        row.setup_json = _clean_setup(setup)
        db.add(row)
        db.commit()
        try:
            return json.loads(row.setup_json or "{}")
        except ValueError:
            return {}


def turn_on(platform: Any, thread_id: str) -> "dict[str, Any] | None":
    """Turn the session's switch ON. Returns ``{recipe, git, folder}`` for
    :func:`run_setup` when its room must be set up now, or None when it is
    already sealed and ready (or its setup is already running). Raises
    :class:`SealRefused` in words. BLOCKING."""
    from ..sandbox import room as R

    recipe, git, folder = check_on(platform, thread_id)
    thread = str(thread_id)
    with _LOCK:
        job = _JOBS.get(thread)
        if job is not None and job.get("state") == GETTING_READY_STATE:
            return None
        # Memory FIRST: from this moment no command of the session runs on the
        # PC (it refuses "getting ready"), before the switch is even written.
        before = R._SEALED.get(thread, "unknown")  # noqa: SLF001 — put back if the write fails
        already: dict[str, Any] = {}

        def _on(setup: dict[str, Any]) -> None:
            spec = R.clean_spec(setup.get(R.SETUP_KEY))
            if spec is not None:
                already["spec"] = spec
            setup[R.SWITCH_KEY] = True

        R.seal_pending(thread, GETTING_READY, getting_ready=True)
        try:
            _write_switch(_engine_of(platform), thread, _on)
        except BaseException:
            with R._LOCK:  # noqa: SLF001
                if before == "unknown":
                    R._SEALED.pop(thread, None)  # noqa: SLF001
                else:
                    R._SEALED[thread] = before  # noqa: SLF001
            raise
        if already.get("spec") is None:
            _JOBS[thread] = {"state": GETTING_READY_STATE, "why": "", "box": {"proc": None, "stop": False},
                             "kind": str(recipe.get("kind") or "")}
        else:
            R.seal(thread, already["spec"])
    # Its programs on the PC end now (review 1 of 29-b): from here the
    # screen says Sealed, and nothing it started keeps running as the user.
    end_pc_work(thread)
    if already.get("spec") is not None:
        return None
    return {"recipe": recipe, "git": git, "folder": folder}


def end_pc_work(thread_id: str) -> list[str]:
    """Stop what the session left running ON THIS PC: a shell command running
    there now (its tree is killed, ``room.stop_pc_commands``; review 2), every
    program it started with ``process_start`` outside a room, and what a
    finished command left running (a keep-windows job,
    ``procs.end_kept_where``). Called when
    its switch goes ON (:func:`turn_on`) and by the command doors that were
    already running then (``process_start``, ``shell``), so nothing the
    session started keeps running on the PC once the screen says Sealed.
    Returns the programs' ids it stopped. BLOCKING; never raises."""
    from ..core import procs
    from .command_env import build_session_of
    from .process import TABLE, _stop

    from ..sandbox import room as R

    thread = str(thread_id or "")
    if not thread:
        return []
    R.stop_pc_commands(thread)
    stopped: list[str] = []
    for mp in TABLE.sessions(None):
        if mp.room is not None:
            continue
        try:
            if build_session_of(mp.session_id) != thread:
                continue
            _stop(mp)
            TABLE.remove(mp)
            stopped.append(mp.handle)
        except Exception:  # noqa: BLE001 — one program never stops the rest
            log.warning("a program of session %s could not be stopped", thread, exc_info=True)
    procs.end_kept_where(lambda owner: build_session_of(owner) == thread)
    return stopped


def _kill(box: dict[str, Any]) -> None:
    from ..core import procs

    box["stop"] = True
    proc = box.get("proc")
    if proc is not None:
        try:
            procs.kill_tree(proc)
        except Exception:  # noqa: BLE001
            pass


def _setup_step(platform: Any, thread_id: str, plan: dict[str, Any]) -> None:
    """The setup step and the room's start, for :func:`run_setup`. BLOCKING;
    never raises (a failure is kept on the job and in memory, in words)."""
    from ..sandbox import room as R
    from . import night_room as NR

    thread = str(thread_id)
    with _LOCK:
        job = _JOBS.get(thread)
    if job is None:
        return
    box = job["box"]

    def on_spawn(proc: Any) -> bool:
        box["proc"] = proc
        return bool(box["stop"])

    def failed(why: str) -> None:
        words = SETUP_FAILED.format(why=NR._why(why))  # noqa: SLF001
        with _LOCK:
            if _JOBS.get(thread) is job:
                job.update(state="failed", why=words)
                if R._SEALED.get(thread, {}) is not None:  # noqa: SLF001 — still on: refuse with why
                    R.seal_pending(thread, words)

    try:
        spec = NR.prepare(plan["recipe"], folder=plan["folder"], git=plan["git"], home=_home_of(platform),
                          on_spawn=on_spawn)
    except R.RoomRefused as exc:
        failed(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 — said in words, never raised into the loop
        failed(f"a program it needs could not start ({type(exc).__name__})")
        return
    recipe = plan["recipe"] or {}
    if "ports" in recipe:
        ports = list(recipe.get("ports") or [])
    else:
        # Review 1 of 29-b: an answer kept under 29-a names no ports (it was
        # never asked): the page door takes the folder's own first guess, as
        # the card would have shown it, so a dev server in the room can still
        # be looked at without asking again.
        from pathlib import Path

        ports = NR._dev_ports(Path(str(plan.get("folder") or "")))  # noqa: SLF001
    if ports:
        spec["ports"] = ports
    clean = R.clean_spec(spec)
    if clean is None:
        failed("its settings could not be used")
        return
    # The room STARTS before the session is called ready (a room that cannot
    # start is a setup that failed, in its words).
    try:
        room = R.room_for(thread, clean, home=_home_of(platform), engine=_engine_of(platform))
        room.start()
    except R.RoomRefused as exc:
        R.end_room(thread)
        failed(str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        R.end_room(thread)
        failed(f"its engine could not start it ({type(exc).__name__})")
        return
    with _LOCK:
        if _JOBS.get(thread) is not job or box["stop"]:
            R.end_room(thread)  # turned off meanwhile: nothing is kept, the room goes
            return
        try:
            def _keep(setup: dict[str, Any]) -> None:
                if setup.get(R.SWITCH_KEY) is not True:
                    raise SealRefused("turned off meanwhile")
                setup[R.SETUP_KEY] = clean

            _write_switch(_engine_of(platform), thread, _keep)
        except SealRefused:
            R.end_room(thread)
            return
        except Exception as exc:  # noqa: BLE001
            R.end_room(thread)
            words = SETUP_FAILED.format(why=f"it could not be saved ({type(exc).__name__})")
            job.update(state="failed", why=words)
            R.seal_pending(thread, words)
            return
        R.seal(thread, clean)
        _JOBS.pop(thread, None)


async def run_setup(platform: Any, thread_id: str, plan: "dict[str, Any] | None") -> None:
    """The setup step, off the loop (the route starts it as a task and
    answers at once; the screen reads ``view``'s state)."""
    import asyncio

    if not plan:
        return
    await asyncio.to_thread(_setup_step, platform, thread_id, plan)


#: The setup steps running now (kept so a task is not collected mid-way).
_TASKS: set[Any] = set()


def launch_setup(platform: Any, thread_id: str, plan: "dict[str, Any] | None") -> None:
    """Start :func:`run_setup` in the background (the route, the chat tool and
    Undo answer at once). On the event loop: a task; from a worker thread
    (an Undo): its own thread. Never raises."""
    import asyncio

    if not plan:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        task = loop.create_task(run_setup(platform, thread_id, plan))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
        return
    threading.Thread(target=_setup_step, args=(platform, thread_id, plan), name="ij-sealed-setup",
                     daemon=True).start()


# --------------------------------------------------------------------------- #
# turning it off
# --------------------------------------------------------------------------- #


def turn_off(platform: Any, thread_id: str, *, confirm: bool) -> None:
    """Turn the session's switch OFF — only with ``confirm`` (the ask was
    answered), never for a HELD session. The hold check and the write are one
    transaction. Its room is removed (its programs end; its history copy
    moves to the trash). Raises :class:`SealRefused` in words. BLOCKING."""
    from ..sandbox import room as R
    from .process import end_room_programs

    thread = str(thread_id)

    def _off(setup: dict[str, Any]) -> None:
        if R.clean_holds(setup.get(R.HOLDS_KEY)):
            raise SealRefused(HELD, code=CODE_HELD)
        if not confirm:
            raise SealRefused(OFF_ASK, code=CODE_CONFIRM)
        setup.pop(R.SWITCH_KEY, None)
        setup.pop(R.SETUP_KEY, None)

    with _LOCK:
        _write_switch(_engine_of(platform), thread, _off)
        R.unseal(thread)
        job = _JOBS.pop(thread, None)
    if job is not None:
        _kill(job["box"])
    with R._LOCK:  # noqa: SLF001
        room = R._ROOMS.get(thread)  # noqa: SLF001
    if room is not None:
        end_room_programs(room.name)
    R.end_room(thread)


# --------------------------------------------------------------------------- #
# the Session tab: what the room holds
# --------------------------------------------------------------------------- #


def room_view(platform: Any, thread_id: str, setup: Any) -> "dict[str, Any] | None":
    """What the Session tab lists of a sealed session's room: its image, its
    copy of the folder, its package folders and its page door (each port, its
    address on this PC, and whether a program in the room listens on it) —
    None when the session is not sealed. BLOCKING (two engine calls when the
    room has a door); never raises."""
    from ..sandbox import room as R
    from .branches import facts_of

    shown = view(thread_id, setup)
    if shown is None:
        return None
    spec = R.clean_spec(setup.get(R.SETUP_KEY)) if isinstance(setup, dict) else None
    git = facts_of(setup) if isinstance(setup, dict) else None
    out: dict[str, Any] = {
        **shown,
        "copy": str((git or {}).get("worktree") or ""),
        "packages": [p for _v, p in (spec or {}).get("deps") or []],
        "running": False,
        "door": [],
    }
    with R._LOCK:  # noqa: SLF001
        room = R._ROOMS.get(str(thread_id))  # noqa: SLF001
    if room is None or not room.started:
        return out
    if not getattr(room, "has_door", True):
        # 29-c: bubblewrap's room: what it borrows read-only is its package
        # folders; it is ready (each command is its own room), never "running".
        out["packages"] = list(getattr(room, "packages", []) or [])[:6]
        return out
    out["running"] = True
    try:
        if room.ports:
            mapped = room.door()
            listening = room.listening()
            out["door"] = [
                {"port": p, "address": f"http://{R.DOOR_HOST}:{mapped[p]}" if p in mapped else "",
                 "listening": p in listening}
                for p in room.ports
            ]
    except Exception:  # noqa: BLE001 — a status read never fails the tab
        log.warning("a sealed room's door could not be read", exc_info=True)
    return out


def door_ports(thread_id: str) -> "set[int]":
    """The ports ON THIS PC that lead into the session's room and that a
    program in the room listens on (its own page, served by its own program).
    BLOCKING; never raises."""
    from ..sandbox import room as R

    try:
        with R._LOCK:  # noqa: SLF001
            room = R._ROOMS.get(str(thread_id))  # noqa: SLF001
        if room is None or not room.started or not room.ports:
            return set()
        mapped = room.door()
        if not mapped:
            return set()
        listening = room.listening()
        return {host for inside, host in mapped.items() if inside in listening}
    except Exception:  # noqa: BLE001
        return set()


def reset_for_tests() -> None:
    with _LOCK:
        _JOBS.clear()


__all__ = [
    "CODE_CONFIRM", "CODE_HELD", "CODE_NEEDS_COPY", "CODE_NOT_AVAILABLE", "CODE_SETUP", "GETTING_READY",
    "HELD", "MODEL_NOTE", "MODEL_NOTE_BWRAP", "NEEDS_COPY", "NO_DOOR_BWRAP", "OFF_ASK", "OFF_ASK_NAMED",
    "SET_UP_FIRST", "SealRefused", "check_on", "door_ports", "end_pc_work", "folder_ready", "model_note",
    "list_mark", "new_session_places", "new_session_ready", "room_view", "run_setup", "turn_off", "turn_on", "view",
]
