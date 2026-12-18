"""THE CLIENT WALL for what ``changes_list`` tells a turn (H-34 part A, the
fix release after 40-c).

Every other reader of past work asks the TURN's client wall
(``workmap.clients.wall.current()``, set by both chat lanes and the agent
runtime from the OWNER's own words): ``work_history`` (13-a), the usage
tool, the scoreboard, history search. ``changes_list`` did not: the day as
it happened (40-c, ``story``) and the day by place (40-a) told a chat in one
client's folder another client's chat titles, runs, schedules, workflows,
reports and changes. Here they pass the wall exactly as ``work_history``'s
rows do (``workmap.lookup.Reader.told``):

* each entry is attributed to its PLACES: the chats it was asked in, written
  into or reported to (``wall.thread_owners``: the chat's folder, else its
  project's root), the runs it is (``wall.session_owners``: the run's folder,
  else its project's root; a workflow's steps are its runs), the files the
  work record keeps for them (``wall.work_files``) and the absolute paths a
  change's journal names, with the words it would tell and its chats' titles
  and runs' tasks for NAMED ATTRIBUTION;
* ``wall.may_tell`` decides each place (every one must be told); on the
  PHONE (``failure_words.answers_the_phone``, 13-a/13-c, D-13.2) also every
  owner must be a confirmed client the owner's own message named and the
  words may name (any case, ``wall.names_in``) no client it did not;
* ANOTHER APP's task (``turn.outside``) is told nothing that has an owner
  (``may_tell`` rule 2b); a wall that cannot be read keeps to exactly the
  turn's folder (rule 1, fail closed); an attribution that cannot be read
  refuses the entry (fail closed); a workflow whose own record is gone (its
  steps unknown) is attributed by the chat its event names and told, if at
  all, WITHOUT its name (``Place.unnamed``: "A workflow ran");
* what the wall refuses is LEFT OUT and COUNTED in one sentence that names
  nobody (:func:`left_out_words`, 13-a's ``left_out_words`` said of entries).

The person's own page (Activity › Your day, ``GET /changes/day``) is the
owner's screen and keeps every name: nothing here is called for it.
Everything here is BLOCKING (SQLite and the client map): callers run it off
the event loop. Never raises.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable

log = logging.getLogger("ironjarvis.settings")

_CLIENT = "client:"
#: A chat's title or a run's task read for named attribution, at most.
_TEXT_CHARS = 400
#: Absolute paths one change's journal gives the wall, at most.
_PATHS_MAX = 50
_IN = 500
#: Ledger sources that are no chat and no run (nothing to attribute).
_NO_PLACE = frozenset({"", "chat", "settings", "improvements"})


@dataclass(frozen=True)
class Place:
    """What one told entry is about, for the wall: the chats and runs it
    belongs to (by id), extra folders, the words it would tell, and file
    paths that prove an owner."""

    chats: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    text: str = ""
    files: tuple[str, ...] = ()
    #: Its rows could not be read: never told (fail closed).
    unknown: bool = False
    #: H-34 review: told, if at all, only WITHOUT its name (a workflow whose
    #: own record is gone: its steps cannot be read, so its name never
    #: decides; :func:`unnamed_entry`).
    unnamed: bool = False


def source_place(session_id: Any, thread_id: Any = "") -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(chats, runs)`` of one ledger source: a chat call by its reply's
    chat (40-b's stamp; none = no chat known), a coding session's chat
    (``build:<thread>``), else a run. Pure."""
    sid = str(session_id or "")
    if sid == "chat":
        tid = str(thread_id or "")
        return ((tid,) if tid else ()), ()
    if sid.startswith("build:"):
        tid = sid[len("build:"):]
        return ((tid,) if tid else ()), ()
    if sid in _NO_PLACE:
        return (), ()
    return (), (sid,)


def left_out_words(count: int, noun: str = "entry", *, in_client: bool, wall_ok: bool = True,
                   phone: bool = False, outside: bool = False) -> str:
    """The one sentence for what the wall kept back (13-a's
    ``workmap.tools.left_out_words``, said of entries or runs); it never
    names whose work it was."""
    n = int(count)
    plural = {"entry": "entries", "run": "runs", "change": "changes",
              "piece of work": "pieces of work"}.get(noun, noun + "s")
    what = f"1 {noun}" if n == 1 else f"{n} {plural}"
    was = "was" if n == 1 else "were"
    if not wall_ok:
        return f"{what} {was} left out because the user's clients could not be read."
    if outside:
        return f"{what} for clients {was} left out: another app is told no client's work."
    if phone:
        return f"{what} for clients {was} left out of this answer to the phone."
    if in_client:
        return f"{what} from other clients' work {was} left out of this client's chat."
    return (
        f"{what} for clients {was} left out of this chat; the user's own message did not name "
        "those clients."
    )


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def journal_paths(pre_inline: Any) -> tuple[str, ...]:
    """The ABSOLUTE file paths a change's journal names (``path``, a
    patch's ``files``, ``paths``), a relative one joined to the journal's
    ``workspace`` (the folder the call ran in: a chat of no folder writing
    into a client's folder is that client's work). A relative path with no
    absolute ``workspace`` is left out (its run's or chat's own folder,
    which the wall reads already). Never a file's bytes. Pure."""
    try:
        meta = json.loads(pre_inline or "{}")
    except (TypeError, ValueError, RecursionError):
        return ()
    if not isinstance(meta, dict):
        return ()
    found: list[str] = []
    one = meta.get("path")
    if isinstance(one, str):
        found.append(one)
    for key in ("paths", "files"):
        many = meta.get(key)
        if isinstance(many, list):
            for item in many[:_PATHS_MAX]:
                path = item.get("path") if isinstance(item, dict) else item
                if isinstance(path, str):
                    found.append(path)
    ws = meta.get("workspace")
    ws = ws if isinstance(ws, str) and ws and _absolute(ws) else ""
    out: list[str] = []
    for p in found:
        if not p:
            continue
        if _absolute(p):
            out.append(p)
        elif ws:
            out.append(_joined(ws, p))
    return tuple(dict.fromkeys(out))[:_PATHS_MAX]


def _joined(folder: str, rel: str) -> str:
    """*rel* under *folder*, in the folder's own spelling (a Windows folder
    on Windows, a POSIX one on Linux). Pure."""
    base = PureWindowsPath(folder) if PureWindowsPath(folder).is_absolute() and not folder.startswith("/") \
        else PurePosixPath(folder)
    return str(base / rel)


class DayWall:
    """One turn's wall over the day's entries (see the module docstring).
    Made by :meth:`of` (BLOCKING: reads the client map)."""

    def __init__(self, engine: Any, turn: Any, cmap: Any, *, phone: bool, open_: bool) -> None:
        self.engine = engine
        self.turn = turn
        self.cmap = cmap
        self.phone = bool(phone)
        #: The owner's own screen: nothing is walled.
        self.open = bool(open_)

    @classmethod
    def of(cls, engine: Any, turn: Any, *, phone: bool = False) -> "DayWall":
        """The wall of ``turn`` (the caller read ``wall.current()`` in the
        turn's own context); a client map that cannot be read fails closed
        (``ok=False``: exactly the turn's folder). BLOCKING; never raises."""
        from ..workmap.clients import TurnWall, wall
        from ..workmap.clients import store as client_store
        from ..workmap.lookup import _load_map

        if wall.on_owner_screen():
            return cls(engine, turn, client_store.EMPTY_MAP, phone=phone, open_=True)
        try:
            turn, cmap = _load_map(engine, turn if isinstance(turn, TurnWall) else wall.current())
        except Exception:  # noqa: BLE001 — unsure: closed
            log.debug("your day: the wall could not be read; it fails closed", exc_info=True)
            turn, cmap = TurnWall(ok=False, folder_key=str(getattr(turn, "folder_key", "") or ""),
                                  outside=bool(getattr(turn, "outside", False))), client_store.EMPTY_MAP
        return cls(engine, turn, cmap, phone=phone, open_=False)

    # -- the words --------------------------------------------------------
    @property
    def outside(self) -> bool:
        return bool(getattr(self.turn, "outside", False))

    def left(self, count: int, noun: str = "entry") -> str:
        """:func:`left_out_words` for this turn ("" for none)."""
        if count <= 0:
            return ""
        return left_out_words(
            count, noun, in_client=getattr(self.turn, "owner", None) is not None,
            wall_ok=bool(getattr(self.turn, "ok", False)), phone=self.phone, outside=self.outside,
        )

    # -- the verdicts -----------------------------------------------------
    def told(self, places: list[Place]) -> list[bool]:
        """One verdict per place, in order. Never raises (a fault is False
        for every place)."""
        if self.open:
            return [True] * len(places)
        try:
            return self._told(places)
        except Exception:  # noqa: BLE001 — unsure: not told
            log.warning("your day: the wall could not decide; nothing named is told", exc_info=True)
            return [False] * len(places)

    def _told(self, places: list[Place]) -> list[bool]:
        from ..workmap.clients import wall

        chats = sorted({c for p in places for c in p.chats if c})
        runs = sorted({r for p in places for r in p.runs if r})
        engine, cmap = self.engine, self.cmap
        chat_folders = wall.thread_owners(engine, cmap, chats) if chats else {}
        run_folders = wall.session_owners(engine, cmap, runs) if runs else {}
        chat_files = wall.work_files(engine, wall.PASSAGE_CHAT, chats) if chats else {}
        run_files = wall.work_files(engine, wall.PASSAGE_RUN, runs) if runs else {}
        titles = _chat_titles(engine, chats) if chats else {}
        tasks = _run_tasks(engine, runs) if runs else {}
        named = {_CLIENT + str(i) for i in getattr(self.turn, "named", ()) or ()}
        out: list[bool] = []
        for p in places:
            if p.unknown:
                out.append(False)
                continue
            if (p.chats and (chat_folders is None or chat_files is None or titles is None)) or (
                    p.runs and (run_folders is None or run_files is None or tasks is None)):
                out.append(False)  # an attribution that cannot be read: not told
                continue
            folders = [chat_folders.get(c, "") for c in p.chats] + [run_folders.get(r, "") for r in p.runs]
            folders += [str(f or "") for f in p.folders]
            files = list(p.files)
            for c in p.chats:
                files += chat_files.get(c, [])
            for r in p.runs:
                files += run_files.get(r, [])
            text = " \n ".join([p.text, *(titles.get(c, "") for c in p.chats), *(tasks.get(r, "") for r in p.runs)])
            out.append(self._one(cmap, list(dict.fromkeys(folders)) or [""], text, files, named))
        return out

    def _one(self, cmap: Any, folders: list[str], text: str, files: list[str], named: set[str]) -> bool:
        from ..workmap.clients import wall

        for folder in folders:
            if not wall.may_tell(self.turn, cmap, folder=folder, title=text, files=files):
                return False
            if self.phone:
                owners = wall.owners_of(cmap, folder=folder, title=text, files=files, waiting=True)
                if owners is None or not owners <= named:
                    return False
        if self.phone:
            said = wall.names_in(cmap, text)
            if said is None or not said <= named:
                return False
        return True

    def runs_told(self, session_ids: Iterable[Any], names: dict[str, str] | None = None) -> set[str]:
        """Which of ``session_ids`` (runs, or ``build:<thread>``) this turn
        may be told by name (``names``: what it would say of each)."""
        ids = [str(s or "") for s in session_ids or () if str(s or "")]
        places = []
        for sid in ids:
            chats, runs = source_place(sid)
            places.append(Place(chats=chats, runs=runs, text=str((names or {}).get(sid, ""))))
        return {sid for sid, ok in zip(ids, self.told(places)) if ok}


def rows_told(engine: Any, turn_wall: "tuple[Any, bool]", rows: Iterable[Any], place_for: Any, noun: str, *,
              walled: "DayWall | None" = None) -> "tuple[list[Any], str, int]":
    """H-40 part A: THE one search wall of every chat tool that finds a
    task, session, merge or terminal the user names (to act on it or to say
    it): ``(the rows the turn's client wall allows, in order; the one
    sentence that counts the rest, naming nobody ("" for none); how many
    those are)``. ``turn_wall`` is ``(wall.current(), answers the phone)``
    read in the turn's own context; ``place_for(row)`` is the row's
    :class:`Place` (its folder, and its words for named attribution);
    ``walled`` an already made wall. BLOCKING (the client map); never raises
    (unsure: none told, all counted)."""
    rows = list(rows or ())
    if not rows:
        return [], "", 0
    turn, phone = turn_wall
    try:
        walled = walled if walled is not None else DayWall.of(engine, turn, phone=phone)
        verdicts = walled.told([place_for(r) for r in rows])
        kept = [r for r, ok in zip(rows, verdicts) if ok]
        n = len(rows) - len(kept)
        return kept, walled.left(n, noun), n
    except Exception:  # noqa: BLE001 — unsure: not told
        log.warning("%ss could not be checked against the client wall", noun, exc_info=True)
        return [], left_out_words(len(rows), noun, in_client=False, wall_ok=False), len(rows)


def _chat_titles(engine: Any, ids: list[str]) -> dict[str, str] | None:
    """``{thread_id: title}`` (None when it cannot be read)."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord

        out: dict[str, str] = {}
        with session_scope(engine) as db:
            for start in range(0, len(ids), _IN):
                for tid, title in db.exec(
                    select(ChatThreadRecord.id, ChatThreadRecord.title).where(
                        ChatThreadRecord.id.in_(ids[start:start + _IN])  # type: ignore[attr-defined]
                    )
                ):
                    out[str(tid)] = str(title or "")[:_TEXT_CHARS]
        return out
    except Exception:  # noqa: BLE001 — unreadable: the caller refuses
        log.debug("your day: chat titles unread", exc_info=True)
        return None


def _run_tasks(engine: Any, ids: list[str]) -> dict[str, str] | None:
    """``{session_id: what the run's name is made of}``: its task (the
    owner's words, H-3's ``shown_task_of``) and its origin (a schedule's
    name). None when it cannot be read."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import Session
        from ..goals.goal_list import shown_task_of

        out: dict[str, str] = {}
        with session_scope(engine) as db:
            for start in range(0, len(ids), _IN):
                for s in db.exec(select(Session).where(Session.id.in_(ids[start:start + _IN]))):  # type: ignore[attr-defined]
                    out[str(s.id)] = f"{str(shown_task_of(s) or '')[:_TEXT_CHARS]} \n {str(s.origin or '')[:200]}"
        return out
    except Exception:  # noqa: BLE001 — unreadable: the caller refuses
        log.debug("your day: run tasks unread", exc_info=True)
        return None


def _ledger(engine: Any, ids: list[str]) -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """``{action id: (session_id, thread_id, journal paths)}``. RAISES."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation, UndoJournal

    out: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    with session_scope(engine) as db:
        for start in range(0, len(ids), _IN):
            chunk = ids[start:start + _IN]
            paths: dict[str, tuple[str, ...]] = {}
            for aid, pre in db.exec(
                select(UndoJournal.action_id, UndoJournal.pre_inline).where(
                    UndoJournal.action_id.in_(chunk)  # type: ignore[attr-defined]
                )
            ):
                paths[str(aid)] = journal_paths(pre)
            for aid, sid, tid in db.exec(
                select(ToolInvocation.id, ToolInvocation.session_id, ToolInvocation.thread_id).where(
                    ToolInvocation.id.in_(chunk)  # type: ignore[attr-defined]
                )
            ):
                out[str(aid)] = (str(sid or ""), str(tid or ""), paths.get(str(aid), ()))
    return out


def _workflows(engine: Any, ids: list[str]) -> dict[str, tuple[tuple[str, ...], str, str]]:
    """``{workflow run id: (its steps' runs, its chat, its project's
    root)}`` from its own record. RAISES."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import Project
    from ..workflows.models import WorkflowRunRecord

    out: dict[str, tuple[tuple[str, ...], str, str]] = {}
    projects: dict[str, str] = {}
    with session_scope(engine) as db:
        for start in range(0, len(ids), _IN):
            for rec in db.exec(select(WorkflowRunRecord).where(
                WorkflowRunRecord.id.in_(ids[start:start + _IN])  # type: ignore[attr-defined]
            )):
                try:
                    steps = json.loads(rec.session_ids_json or "[]")
                except (TypeError, ValueError):
                    steps = []
                runs = tuple(str(s) for s in steps if isinstance(s, str) and s) if isinstance(steps, list) else ()
                current = str(getattr(rec, "current_session_id", "") or "")
                if current and current not in runs:
                    runs += (current,)
                out[str(rec.id)] = (runs, str(getattr(rec, "chat_thread_id", "") or ""),
                                    str(rec.project_id or ""))
        wanted = sorted({p for _r, _c, p in out.values() if p})
        if wanted:
            for pid, root in db.exec(select(Project.id, Project.root).where(Project.id.in_(wanted))):  # type: ignore[attr-defined]
                projects[str(pid)] = str(root or "")
    return {k: (r, c, projects.get(p, "")) for k, (r, c, p) in out.items()}


#: A place that cannot be attributed (its rows could not be read): refused.
_UNKNOWN = Place(unknown=True)


def story_places(engine: Any, story: list[dict[str, Any]]) -> list[Place]:
    """The :class:`Place` of each story entry (``records_story.day_story``'s
    shape), in order. A change or what cannot be undone by its ledger row's
    source (40-b's chat stamp, else its run) and its journal's absolute
    paths; a workflow by its steps' runs, its chat and its project; a run by
    itself; what was asked and a report by their chat. The words checked are
    what the entry would tell, with its place's name. BLOCKING; never raises
    (what cannot be read is refused)."""
    actions = [str(e.get("ref") or "") for e in story if e.get("kind") in ("change", "cannot")]
    flows = [str(e.get("ref") or "") for e in story if e.get("kind") == "workflow"]
    try:
        ledger = _ledger(engine, sorted({a for a in actions if a})) if actions else {}
    except Exception:  # noqa: BLE001 — unread: those entries are refused
        log.debug("your day: the ledger rows unread", exc_info=True)
        ledger = None
    try:
        records = _workflows(engine, sorted({f for f in flows if f})) if flows else {}
    except Exception:  # noqa: BLE001 — unread: those entries are refused
        log.debug("your day: the workflow runs unread", exc_info=True)
        records = None
    out: list[Place] = []
    for e in story:
        kind, ref = str(e.get("kind") or ""), str(e.get("ref") or "")
        text = " \n ".join(str(e.get(k) or "") for k in ("words", "place"))
        if kind in ("asked", "report"):
            out.append(Place(chats=(ref,) if ref else (), text=text))
        elif kind == "run":
            out.append(Place(runs=(ref,) if ref else (), text=text))
        elif kind in ("change", "cannot"):
            row = ledger.get(ref) if ledger is not None else None
            if row is None:
                out.append(_UNKNOWN)
                continue
            chats, runs = source_place(row[0], row[1])
            out.append(Place(chats=chats, runs=runs, text=text, files=row[2] if kind == "change" else ()))
        elif kind == "workflow":
            rec = records.get(ref) if records is not None else None
            if records is None:
                out.append(_UNKNOWN)
            elif rec is None:
                # H-34 review: its record is gone (start-up keeps the newest
                # runs; the events stay longer), so its steps cannot be read
                # and its name never decides: by the chat its event names,
                # and told, if at all, without its name.
                chat = str(e.get("from_chat") or "")
                out.append(Place(chats=(chat,) if chat else (), unnamed=True))
            else:
                steps, chat, root = rec
                out.append(Place(chats=(chat,) if chat else (), runs=steps, folders=(root,) if root else (),
                                 text=text))
        else:  # a schedule fired: no name, no place
            out.append(Place(text=text))
    return out


def walled_story(engine: Any, walled: "DayWall", story: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """``(the entries this turn is told, how many were left out)``: each
    entry of *story* through *walled* (:func:`story_places`); an entry whose
    place is ``unnamed`` is told without its name (:func:`unnamed_entry`).
    BLOCKING; never raises."""
    places = story_places(engine, story)
    verdicts = walled.told(places)
    kept = [unnamed_entry(e) if p.unnamed else e for e, p, ok in zip(story, places, verdicts) if ok]
    return kept, len(story) - len(kept)


def unnamed_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """*entry* told with no name (H-34 review): a workflow as "A workflow
    ran", whatever this turn may recall. Pure."""
    from .records_story import WORKFLOW_UNNAMED

    return {**entry, "words": WORKFLOW_UNNAMED, "words_safe": WORKFLOW_UNNAMED, "local_work": False}


def change_places(engine: Any, rows: list[dict[str, Any]], sources: dict[str, Any]) -> list[Place]:
    """The :class:`Place` of each 40-a row (a change, or a folded row of
    what cannot be undone, which holds every call's id in ``ids``): every
    call's source and chat, its journal's paths, its words and its
    source's name. BLOCKING; never raises (what cannot be read is
    refused)."""
    ids = sorted({str(a) for r in rows for a in (r.get("ids") or [r.get("id")]) if a})
    try:
        ledger = _ledger(engine, ids) if ids else {}
    except Exception:  # noqa: BLE001 — unread: every row is refused
        log.debug("your day: the ledger rows unread", exc_info=True)
        return [_UNKNOWN for _r in rows]
    out: list[Place] = []
    for r in rows:
        calls = [str(a) for a in (r.get("ids") or [r.get("id")]) if a]
        chats: list[str] = []
        runs: list[str] = []
        files: list[str] = []
        missing = False
        for aid in calls:
            row = ledger.get(aid)
            if row is None:
                missing = True
                break
            c, rr = source_place(row[0], row[1])
            chats += c
            runs += rr
            files += row[2]
        if missing:
            out.append(_UNKNOWN)
            continue
        src = (sources or {}).get(str(r.get("session_id") or "")) or {}
        text = " \n ".join(str(x or "") for x in (r.get("what"), r.get("target"), src.get("name")))
        out.append(Place(chats=tuple(dict.fromkeys(chats)), runs=tuple(dict.fromkeys(runs)), text=text,
                         files=tuple(dict.fromkeys(files))[:_PATHS_MAX]))
    return out


__all__ = [
    "DayWall", "Place", "change_places", "journal_paths", "left_out_words", "source_place", "story_places",
    "unnamed_entry", "walled_story",
]
