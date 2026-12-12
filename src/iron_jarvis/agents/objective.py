"""ONE OBJECTIVE, THE WHOLE TEAM: the function that makes one (leap 08-d).

``POST /missions`` (the Agents page's New task, and "Start it here" in a chat)
and a goal given to the team (``goals/engine``) make an objective through
:func:`create_objective` and nothing else, so an objective is the same thing
whoever starts it: a SUPERVISOR run (Jarvis splits the objective and hands
the parts to the team), the run option ``deliverable`` (the coordinator's
final message is the work product, ``runtime.MISSION_DELIVERABLE``; children
never inherit options) and, inside a project, the project's TEAM snapshotted
onto the run (``options.team``: the coordinator is shown only those agents,
and ``delegate`` / ``spawn_agent`` / ``consult`` refuse the rest).

What differs is only what the caller states: the origin (``job:mission`` for
the Agents page, ``goal:<id>`` for a goal's try), the folder, the posture and
the run options a goal's try carries (its chat, Local only, its wake's trust).

:func:`run_tree` is the other half: every run of one objective, the
coordinator's and each member's at every depth, by the ``AgentRun.parent_id``
edge ``delegate`` and ``spawn_agent`` record. A goal settles its try's cost
from it and reads the try's ledger through it; :func:`tree_members` is the
same walk for many tries at once (the goal digest), and
:func:`member_files` the one reading of what files the members made.
"""

from __future__ import annotations

from typing import Any

from ..core.models import AgentType, Session

#: How deep :func:`run_tree` walks: the delegation depth cap
#: (``delegate_tool._MAX_DELEGATION_DEPTH`` = 3) with room to spare, so a
#: corrupt ``parent_id`` cycle is still harmless (each session is read once).
_TREE_DEPTH = 8
#: SQLite's bound-parameter limit: ``IN`` lists are read in chunks.
_CHUNK = 400


def project_team(engine: Any, project_id: str) -> list[str]:
    """A project's saved team (roster names), or ``[]`` for none / no such
    project (v1.308.0). BLOCKING (one read): callers hop off the loop. Never
    raises (no team readable = no restriction, as before)."""
    from ..core.db import session_scope
    from ..core.models import Project
    from ..projects.world import decode_team

    pid = " ".join(str(project_id or "").split())
    if not pid:
        return []
    try:
        with session_scope(engine) as db:
            row = db.get(Project, pid)
            return decode_team(getattr(row, "team_json", "")) if row is not None else []
    except Exception:  # noqa: BLE001
        return []


def objective_options(engine: Any, project_id: str | None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The run options of an objective: the caller's own (``extra``), then
    ``deliverable: true`` and the project's team, which the caller can never
    turn off (they ARE the objective). BLOCKING (the project's team)."""
    options: dict[str, Any] = dict(extra or {})
    options["deliverable"] = True
    team = project_team(engine, str(project_id or ""))
    if team:
        options["team"] = team
    else:
        options.pop("team", None)
    return options


async def create_objective(
    orchestrator: Any,
    objective: str,
    *,
    engine: Any,
    origin: str,
    provider: str | None = None,
    project_id: str | None = None,
    options: dict[str, Any] | None = None,
    **create_kwargs: Any,
) -> Session:
    """Make ONE objective: a supervisor run of ``objective`` with the
    objective's options (:func:`objective_options`), through the one door
    every run passes (``orchestrator.create_session``: the folder guard, the
    posture, the step budget, Local only refused by name). ``origin`` is the
    caller's (``job:mission`` or ``goal:<id>``); ``create_kwargs`` are passed
    on as they are (``model``, ``workspace_root``, ``allow_tools``,
    ``approval_mode``, ``max_steps``, ``chat_thread_id``, ``trust``, ...).
    Starts nothing: the caller runs it. Raises what ``create_session``
    raises."""
    import asyncio

    opts = await asyncio.to_thread(objective_options, engine, project_id, options)
    return await orchestrator.create_session(
        objective,
        AgentType.SUPERVISOR,
        provider,
        project_id=project_id or None,
        origin=origin,
        options=opts,
        **create_kwargs,
    )


def run_tree(engine: Any, root_session_id: str) -> list[Session]:
    """Every run of the job rooted at ``root_session_id`` (DETACHED rows):
    the root first, then each member session in the order they were handed
    work, depth by depth, by the ``AgentRun.parent_id`` edge. No member cap
    (a cost read must never leave one out); a fixed number of statements per
    depth, ``IN`` lists chunked. A remote teammate opens no session here, so
    it is not in it (its work runs, and is counted, on its own computer).
    ``[]`` for an unknown root. BLOCKING; raises on a database fault (the
    caller decides what an unread tree means)."""
    from ..core.db import session_scope

    sid = str(root_session_id or "")
    if not sid:
        return []
    with session_scope(engine) as db:
        root = db.get(Session, sid)
        if root is None:
            return []
        return [Session(**root.model_dump()), *_walk(db, [sid])[sid]]


def tree_members(engine: Any, root_session_ids: list[str]) -> dict[str, list[Session]]:
    """Review 3 (leap 08-d): :func:`run_tree` for MANY jobs at once, the root
    left out: ``{root id: [every run under it, at every depth, DETACHED]}``,
    ``[]`` for a root that handed out no work (or is unknown). The walk is
    :func:`run_tree`'s own, done for all the roots together: a fixed number
    of statements per depth whatever the number of roots, ``IN`` lists
    chunked, no member cap. For a reader of many tries at once (the goal
    digest). BLOCKING; raises on a database fault."""
    from ..core.db import session_scope

    roots = list(dict.fromkeys(str(r or "") for r in root_session_ids if str(r or "")))
    if not roots:
        return {}
    with session_scope(engine) as db:
        return _walk(db, roots)


def _walk(db: Any, roots: list[str]) -> dict[str, list[Session]]:
    """The runs under each of ``roots`` (not the roots), depth by depth by the
    ``AgentRun.parent_id`` edge, each depth in the order the work was handed
    out. One walk for :func:`run_tree` and :func:`tree_members`."""
    from sqlmodel import select

    from ..core.models import AgentRun

    out: dict[str, list[Session]] = {r: [] for r in roots}
    root_of: dict[str, str] = {r: r for r in roots}
    seen = set(roots)
    level = list(roots)
    for _depth in range(_TREE_DEPTH):
        run_root: dict[str, str] = {}
        for chunk in _chunks(level):
            for r in db.exec(select(AgentRun).where(AgentRun.session_id.in_(chunk))):  # type: ignore[attr-defined]
                run_root[r.id] = root_of[r.session_id]
        if not run_root:
            break
        kids: list[str] = []
        for chunk in _chunks(list(run_root)):
            for r in db.exec(
                select(AgentRun)
                .where(AgentRun.parent_id.in_(chunk))  # type: ignore[union-attr]
                .order_by(AgentRun.created_at, AgentRun.id)  # type: ignore[arg-type]
            ):
                if r.session_id and r.session_id not in seen:
                    seen.add(r.session_id)
                    root_of[r.session_id] = run_root[r.parent_id]
                    kids.append(r.session_id)
        if not kids:
            break
        rows: dict[str, Session] = {}
        for chunk in _chunks(kids):
            for row in db.exec(select(Session).where(Session.id.in_(chunk))):  # type: ignore[attr-defined]
                rows[row.id] = Session(**row.model_dump())
        level = [k for k in kids if k in rows]
        for k in level:
            out[root_of[k]].append(rows[k])
        if not level:
            break
    return out


def member_files(engine: Any, own_folder: str, members: list[Session]) -> list[str]:
    """The files the runs under a try made or changed, by each one's ledger
    (``outcome.session_result``), in the order they were handed work; a file
    a member made in a folder other than ``own_folder`` (the try's) is named
    in full. ``[]`` for no members. The one reading of a try's members'
    files: the goal's checkpoint (``GoalEngine._member_files``) and the goal
    digest (``goals/digest``). BLOCKING; never raises (a member that cannot
    be read is left out, logged)."""
    from pathlib import Path

    from ..core.logging import get_logger
    from . import outcome as _outcome

    own = str(own_folder or "")
    out: list[str] = []
    for m in members:
        folder = str(getattr(m, "workspace_path", "") or "")
        try:
            res = _outcome.session_result(engine, m.id)
        except Exception:  # noqa: BLE001
            get_logger("agents.objective").warning("member %s's files were not read", m.id, exc_info=True)
            continue
        for name in list(res.get("files_created") or []) + list(res.get("files_changed") or []):
            text = str(name)
            if folder and folder != own and not Path(text).is_absolute():
                text = str(Path(folder) / text)
            if text not in out:
                out.append(text)
    return out


def _chunks(values: list[str]) -> list[list[str]]:
    return [values[i : i + _CHUNK] for i in range(0, len(values), _CHUNK)]


__all__ = [
    "create_objective", "member_files", "objective_options", "project_team", "run_tree", "tree_members",
]
