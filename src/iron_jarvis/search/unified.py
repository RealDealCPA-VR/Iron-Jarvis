"""One search over files, memory and conversations (C-08).

THE NEED: "where's the Smith 2024 summary sheet?" and "what did we note about
the S-corp election?" lived in three different places — the palette searched
titles and conversation history, memory recall had its own box on /memory, and
files the app made were not searchable at all. ``GET /search/all`` answers all
three at once so the command palette can show them in one list.

THREE LANES, RUN SIDE BY SIDE, EACH ON ITS OWN CLOCK. A lane that is slow (a
huge project folder, a cold memory store) must not hold the others hostage,
and must not freeze the daemon: every lane runs in a worker thread under
``LANE_DEADLINE_S``, the file walk additionally stops at ``FILE_WALK_CAP``
files and ``FILES_DEADLINE_S`` seconds, and any lane that was cut short is
NAMED in ``partial`` — a list that stopped early is never presented as
complete. A lane that fails returns empty; the endpoint never raises.

WHERE THE FILES ARE: the chat's own folder root (``config.chat_files_dir``,
where attach-and-ask chats save their work) and every project's folder. Roots
the file policy refuses are skipped. The active project's folder is walked
first and its files rank first — "favour", never "filter".
"""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("iron_jarvis.search")

MIN_QUERY = 2
LANE_LIMIT = 8
LANE_DEADLINE_S = 3.0
FILES_DEADLINE_S = 2.0
FILE_WALK_CAP = 6_000
#: Memory stores this lane covers. ``chats``/``sessions`` are the history
#: lane's job and ``files`` is the file lane's, so they are not asked twice.
MEMORY_SOURCES = ["notes", "memory", "knowledge", "lessons"]
_MEMORY_KIND = {
    "notes": "note",
    "memory": "memory",
    "knowledge": "project",
    "lessons": "lesson",
}


def query_words(q: str) -> list[str]:
    return [w for w in (q or "").lower().split() if len(w) >= 2][:6]


def _active_wall(platform: Any) -> "tuple[Any, Any] | None":
    """Return ``(turn, cmap)`` when a Client Wall applies in this context,
    or ``None`` on an owner screen (e.g. ``GET /search/all``) or when no turn
    wall is armed. Fails closed if the client map cannot be read."""
    try:
        from ..workmap.clients import TurnWall, store as _cstore, wall as _wall

        if _wall.on_owner_screen():
            return None
        turn = _wall.inherited()
        if turn is None:
            return None
        engine = getattr(platform, "engine", None)
        if not turn.ok or engine is None:
            return (turn, _cstore.EMPTY_MAP)
        try:
            cmap = _wall.map_for(turn, _cstore.load_map(engine))
        except Exception:  # noqa: BLE001 — unreadable client map: fail closed
            return (
                TurnWall(ok=False, folder_key=turn.folder_key, outside=turn.outside),
                _cstore.EMPTY_MAP,
            )
        return (turn, cmap)
    except Exception:  # noqa: BLE001
        return None


def file_roots(platform: Any, project_id: str = "") -> list[tuple[Path, str | None]]:
    """``[(folder, owning project id or None)]``, active project first.

    Covers active/all projects, ``config.chat_files_dir``, user-added
    ``config.search_roots``, and confirmed Client folders (``workmap/clients``).
    Never walks the app's own ``config.home``. Respects
    :func:`workmap.clients.wall.may_tell` whenever a Client Wall applies.
    BLOCKING (database + disk)."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.fs_policy import fs_read_ok
    from ..core.models import Project

    roots: list[tuple[Path, str | None]] = []
    seen: set[str] = set()
    wall_ctx = _active_wall(platform)

    home: Path | None = None
    try:
        raw_home = getattr(getattr(platform, "config", None), "home", None)
        if raw_home:
            home = Path(raw_home).resolve()
    except (OSError, ValueError):
        home = None

    def _in_home(rp: Path) -> bool:
        if home is None:
            return False
        try:
            return rp == home or rp.is_relative_to(home)
        except (TypeError, ValueError):
            return False

    def add(raw: Any, pid: str | None, *, skip_home: bool = False) -> None:
        try:
            rp = Path(str(raw)).expanduser().resolve()
        except (OSError, ValueError):
            return
        if skip_home and _in_home(rp):
            return
        key = str(rp).lower()
        if key in seen or not rp.is_dir():
            return
        ok, _why = fs_read_ok(rp)
        if not ok:
            return
        if wall_ctx is not None:
            try:
                from ..workmap.clients import wall as _wall

                if not _wall.may_tell(wall_ctx[0], wall_ctx[1], folder=str(rp)):
                    return
            except Exception:  # noqa: BLE001 — unsure: fail closed
                return
        seen.add(key)
        roots.append((rp, pid))

    projects: list[tuple[str, str]] = []
    try:
        with session_scope(platform.engine) as db:
            projects = [
                (p.id, p.root) for p in db.exec(select(Project)) if (p.root or "").strip()
            ]
    except Exception:  # noqa: BLE001 — no projects readable = just the chat folder
        projects = []
    for pid, root in sorted(projects, key=lambda t: t[0] != project_id):
        add(root, pid)
    try:
        add(platform.config.chat_files_dir, None)
    except Exception:  # noqa: BLE001 — an unset Documents folder is not an error
        pass
    # Include user-added File Search folders (config.search_roots).
    try:
        raw_roots = getattr(platform.config, "search_roots", None) or []
        if isinstance(raw_roots, (list, tuple)):
            for r in raw_roots:
                if isinstance(r, (str, Path)) and str(r).strip():
                    add(str(r).strip(), None, skip_home=True)
    except Exception:  # noqa: BLE001
        pass
    # Include confirmed Client folders (workmap/clients), walled above by may_tell.
    try:
        engine = getattr(platform, "engine", None)
        if engine is not None:
            from ..workmap.clients import store as _cstore

            cmap = _cstore.load_wall_map(engine)
            for root in getattr(cmap, "confirmed", ()) or ():
                folder = str(getattr(root, "folder", "") or "").strip()
                if folder:
                    add(folder, None, skip_home=True)
    except Exception:  # noqa: BLE001
        pass
    return roots


def _from_phone() -> bool:
    """True when the current context came from a paired phone (C16-C6).

    Reads ``iron_jarvis.phone.context.from_phone`` from ``sys.modules`` (if the
    phone context module has not been imported yet, no request can be inside an
    ``as_phone`` scope) so ``search`` introduces no new package edge to ``phone``.
    Fails closed if the phone-context predicate raises.
    """
    mod = sys.modules.get("iron_jarvis.phone.context")
    fn = getattr(mod, "from_phone", None) if mod is not None else None
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001 — fail closed when phone context errors
        return True


def find_files(platform: Any, words: list[str], project_id: str = "") -> tuple[list[dict], bool]:
    """The file lane. BLOCKING."""
    if _from_phone():
        return [], False
    roots = file_roots(platform, project_id)
    fs = getattr(platform, "filesearch", None)
    if not roots or not words or fs is None:
        return [], False
    wall_ctx = _active_wall(platform)
    hits, partial = fs.search_words(
        words,
        [r for r, _ in roots],
        limit=LANE_LIMIT * 3,
        max_walk=FILE_WALK_CAP,
        deadline_s=FILES_DEADLINE_S,
    )
    from ..core.fs_policy import fs_read_ok, is_protected_path

    owner = {str(r).lower(): pid for r, pid in roots}
    rows: list[dict[str, Any]] = []
    for h in hits:
        p = Path(h["path"])
        if is_protected_path(p) or not fs_read_ok(p)[0]:
            continue
        if wall_ctx is not None:
            try:
                from ..workmap.clients import wall as _wall

                if not _wall.may_tell(
                    wall_ctx[0],
                    wall_ctx[1],
                    folder=str(p.parent),
                    title=p.name,
                    files=[str(p)],
                ):
                    continue
            except Exception:  # noqa: BLE001 — unsure: fail closed
                continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        rows.append(
            {
                "kind": "file",
                "title": p.name,
                "path": str(p),
                "folder": str(p.parent),
                "at": datetime.fromtimestamp(mtime, timezone.utc).isoformat(),
                "project_id": owner.get(str(h["root"]).lower()),
                "_mtime": mtime,
            }
        )
    rows.sort(
        key=lambda r: (
            bool(project_id) and r["project_id"] != project_id,
            -r["_mtime"],
        )
    )
    # Deduplicate paths when e.g. search_roots overlaps a project or client
    # folder (active-project hit already sorted first).
    deduped: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for r in rows:
        key = str(r["path"]).lower()
        if key in seen_paths:
            continue
        seen_paths.add(key)
        r.pop("_mtime", None)
        deduped.append(r)
        if len(deduped) >= LANE_LIMIT:
            break
    return deduped, partial


def find_memory(platform: Any, q: str, project_id: str = "") -> list[dict]:
    """The memory lane: notes, remembered facts, project knowledge, lessons."""
    fabric = getattr(platform, "fabric", None)
    if fabric is None:
        return []
    hits = fabric.recall(
        q,
        k=LANE_LIMIT,
        project_id=project_id or None,
        sources=MEMORY_SOURCES,
        min_score=0.05,
    )
    out: list[dict[str, Any]] = []
    for h in hits:
        pid = str((h.extra or {}).get("project_id") or "")
        out.append(
            {
                "kind": _MEMORY_KIND.get(h.source, h.source),
                "source": h.source,
                "title": (h.title or h.ref or _MEMORY_KIND.get(h.source, h.source))[:160],
                "snippet": (h.snippet or "")[:200],
                "href": f"/projects/{pid}" if h.source == "knowledge" and pid else "/memory",
                "project_id": pid or None,
                "score": round(float(h.score), 4),
            }
        )
    if project_id:
        out.sort(key=lambda r: r["project_id"] != project_id)
    return out


def find_history(index: Any, q: str, project_id: str = "", platform: Any = None,
                 notes: "list[str] | None" = None) -> list[dict]:
    """The conversation lane (the palette already shows this one; other
    callers get it here too). 16-c: with ``platform``, a conversation is also
    found by what it was about while search by meaning is on. H-21:
    ``notes`` names the search model that did not answer."""
    if index is None:
        return []
    if platform is not None:
        from ..memory.meaning_history import history_hits

        found = history_hits(platform, index, q, limit=LANE_LIMIT, notes=notes)
    else:
        found = index.search(q, limit=LANE_LIMIT)
    rows = [h.as_dict() for h in found]
    if project_id:
        rows.sort(key=lambda r: r.get("project_id") != project_id)
    return rows


async def search_all(
    platform: Any,
    index: Any,
    q: str,
    project_id: str = "",
    *,
    include_files: bool = True,
) -> dict[str, Any]:
    """Run the three lanes side by side; never raises."""
    q = " ".join((q or "").split())[:200]
    pid = (project_id or "").strip()
    out: dict[str, Any] = {"q": q, "files": [], "memory": [], "history": [], "partial": []}
    if len(q) < MIN_QUERY:
        return out

    async def lane(name: str, fn: Any, *args: Any) -> tuple[str, Any, bool]:
        try:
            value = await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=LANE_DEADLINE_S)
            return name, value, False
        except asyncio.TimeoutError:
            return name, None, True
        except Exception:  # noqa: BLE001 — one broken store is one empty lane
            log.warning("search lane %s failed", name, exc_info=True)
            return name, None, False

    down: list[str] = []
    # C16-C6: never enumerate host files/folders over a paired phone door.
    skip_files = (not include_files) or _from_phone()
    lanes = [
        lane("memory", find_memory, platform, q, pid),
        lane("history", find_history, index, q, pid, platform, down),
    ]
    if not skip_files:
        lanes.insert(0, lane("files", find_files, platform, query_words(q), pid))
    results = await asyncio.gather(*lanes)
    # H-21: the conversation lane's search model did not answer: named, and
    # the lane said to be by words.
    if down:
        from ..memory.meaning_history import down_words

        out["meaning_down"] = down_words(down)
    for name, value, timed_out in results:
        if timed_out:
            out["partial"].append(name)
            continue
        if value is None:
            continue
        if name == "files":
            rows, cut = value
            out["files"] = rows
            if cut:
                out["partial"].append("files")
        else:
            out[name] = value
    return out
