"""NIGHT TASKS BEHIND THE FENCE (next leaps 29-f, master plan R5.23, idea 29).

The rules for WHEN a night task is fenced and WHAT its record says; the fence
itself is ``sandbox/fence``.

* A night task is fenced only when it is NOT sealed (``night_room.decide``
  said why), on Windows, with the setting ``night_sealed`` on (the fence is
  the sealed room's weaker sibling: the same switch, D-29.1), for a new task
  of the night's own (never a council, never a session the user started and
  carries on: that runs as it does by day), when the fence works on this PC
  (``fence.status``, its measured trial) and the folder's OWN check — the
  command the user said yes to (``hosted/proof.decide`` state "run"), run
  exactly as kept — passes fenced in the task's own copy, at its base,
  before any model has written a line (``fence.try_folder``). Anything else
  runs as before (:func:`decide` says why: a failed trial is said on the
  record, "Not fenced: …"; a folder with no check command, or a PC where
  the fence does not work, adds nothing to the record).
* "FENCED" IS READ FROM THE LEDGER (:func:`record_words`): the fenced
  sentence only when every command row of the task (its turn's and its
  helpers') says ``fenced`` or ran nothing; one row that ran anywhere else
  and the record says "Not fenced: some of its commands did not run fenced."
  beside the old sentence. A fenced task's record never holds the word
  "sealed" (``routes/night.settle_running`` leaves "Not sealed: …" out).

Every function BLOCKS (files, child processes, SQLite): callers on the event
loop use ``asyncio.to_thread``. None raises.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

log = logging.getLogger(__name__)

#: The note kinds this module writes (``harness/night.NOTE_KINDS``).
KIND_FENCED = "fenced"
KIND_NOT_FENCED = "not_fenced"


def candidate(config: Any, task: dict[str, Any], *, platform_name: str = "") -> bool:
    """Could this night task be fenced at all (before anything is measured)?
    Windows, the setting on, not a council. PURE."""
    if (platform_name or sys.platform) != "win32":
        return False
    if not bool(getattr(config, "night_sealed", True)):
        return False
    return not task.get("try_on")


def check_for(engine: Any, folder: str, key: str = "") -> "dict[str, Any] | None":
    """The folder's own check the fence is tried with: ``{command,
    timeout_s}`` only for a command the user said yes to (``proof.decide``
    state "run"; a proposal never runs unasked). BLOCKING; never raises."""
    try:
        from ..hosted import proof as P

        got = P.decide(engine, folder, key=key or folder)
    except Exception:  # noqa: BLE001 — cannot tell: no trial
        log.warning("a folder's check could not be read for the fence", exc_info=True)
        return None
    command = str(got.get("command") or "").strip() if got.get("state") == "run" else ""
    if not command:
        return None
    return {"command": command, "timeout_s": int(got.get("timeout_s") or P.TIMEOUT_S)}


def trial_words(trial: "dict[str, Any] | None") -> str:
    """Why a folder's trial did not let it be fenced ("" when it passed).
    PURE."""
    from ..sandbox import fence as F

    if not trial or trial.get("ok"):
        return ""
    if trial.get("cancelled"):
        return "its check was stopped before it finished"
    return F.CHECK_FAILED.format(detail=str(trial.get("detail") or "it did not pass").strip().rstrip("."))


def not_fenced_words(why: str) -> str:
    from ..sandbox import fence as F

    return F.NOT_FENCED.format(why=str(why or "").strip().rstrip("."))


def ran_outside(engine: Any, thread: str, messages: Any) -> "int | None":
    """How many command rows of the task RAN somewhere other than the fence
    (None = the ledger could not be read). A row that ran nothing (no
    ``confinement`` and not ok, or refused fenced) and a rehearsed row are
    not counted. BLOCKING."""
    from . import night_room as NR

    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ToolInvocation

        ids = NR._session_ids(thread, messages)  # noqa: SLF001 — the one list of a task's sessions
        with session_scope(engine) as db:
            rows = db.exec(
                select(ToolInvocation.ok, ToolInvocation.confinement, ToolInvocation.rehearsed)
                .where(ToolInvocation.session_id.in_(ids))  # type: ignore[attr-defined]
                .where(ToolInvocation.tool.in_(NR.COMMAND_TOOLS))  # type: ignore[attr-defined]
            ).all()
    except Exception:  # noqa: BLE001
        log.warning("a night task's commands could not be read from the record", exc_info=True)
        return None
    from ..sandbox import fence as F

    outside = 0
    for ok, confinement, rehearsed in rows:
        if rehearsed:
            continue
        word = str(confinement or "")
        if word in (F.CONFINEMENT, F.CONFINEMENT_REFUSED):
            continue
        if not word and not ok:
            continue  # refused before it ran: nothing ran anywhere
        outside += 1
    return outside


def record_words(engine: Any, thread: str, messages: Any, setup: Any) -> "tuple[bool, str]":
    """``(True, RECORD)`` only for a fenced session whose every command row
    says ``fenced``; ``(False, "")`` for a session that was never fenced;
    else ``(False, "Not fenced: …")``. BLOCKING."""
    from ..sandbox import fence as F

    spec = F.clean_spec(setup.get(F.SETUP_KEY)) if isinstance(setup, dict) else None
    if spec is None:
        return False, ""
    outside = ran_outside(engine, thread, messages)
    if outside == 0:
        return True, F.RECORD
    if outside is None:
        return False, not_fenced_words("its record of commands could not be read")
    return False, not_fenced_words(F.ROWS_OUTSIDE)


def folder_line(home: Any, folder: Any) -> str:
    """29-f: the fence's words for one folder, as chat's folder record says
    them: "Fenced: …" when its own check passed fenced, "Not fenced: …" and
    why when it did not; "" when it was never tried (or not on Windows).
    BLOCKING; never raises."""
    if sys.platform != "win32" or not home or not folder:
        return ""
    from ..sandbox import fence as F

    try:
        trial = F.trial_of(home, folder)
    except Exception:  # noqa: BLE001
        return ""
    if not trial:
        return ""
    return F.LINE if trial.get("ok") else not_fenced_words(trial_words(trial))


def view(config: Any, engine: Any, home: Any, *, probe: bool = True) -> "dict[str, Any] | None":
    """The fence as Settings shows it (Windows only; None elsewhere): ready
    or not and why, the folders whose check was tried fenced, each with its
    line. BLOCKING (the PC's trial once per run of the app)."""
    if sys.platform != "win32" or not probe:
        return None
    from ..sandbox import fence as F

    st = F.status()
    folders = []
    for _key, trial in sorted(F.trials(home).items(), key=lambda kv: str(kv[1].get("folder") or "")):
        folder = str(trial.get("folder") or "")
        if not folder:
            continue
        ok = bool(trial.get("ok"))
        folders.append({"folder": folder, "fenced": ok, "line": F.LINE if ok else not_fenced_words(trial_words(trial)),
                        "seconds": trial.get("seconds"), "command": str(trial.get("command") or "")})
    return {
        "ready": bool(st.get("ready")),
        "line": F.READY_LINE if st.get("ready") else F.NOT_READY_LINE.format(
            why=str(st.get("reason") or "").strip().rstrip(".")),
        "on": bool(getattr(config, "night_sealed", True)),
        "folders": folders[:50],
    }


__all__ = [
    "KIND_FENCED", "KIND_NOT_FENCED", "candidate", "check_for", "folder_line", "not_fenced_words", "ran_outside",
    "record_words", "trial_words", "view",
]
