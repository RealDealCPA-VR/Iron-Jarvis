"""Which finished files go back with an answer (10-b).

ONE reading, two doors: a paired computer's answer (``agents/task_door``)
and the phone's reply (``comm/inbound``) pick the files a run made the same
way, so a file outside the folders the work was done in never leaves this
PC by either door.

* A run's files are read off its own ledger (``outcome.session_result(...,
  team=True)``: the files its tools created or changed, its workers' too),
  never from the model's closing words; :func:`files_made`.
* A plain chat turn's files are its ``documents`` (the files its own
  successful tool calls created or changed, both chat lanes,
  ``chat_turn.reported_document_paths``): ``ToolInvocation`` rows carry no
  turn id, so the turn's own record is that list; :func:`pick`.
* Only a file INSIDE one of the work's folders is picked, its path resolved
  and any link followed first (the workspace check every file tool uses,
  ``tools.base.safe_path``). A path outside is left out and named.
* Then the caps (:class:`Caps`): how many, how large each, how large in all.
  What does not fit is named with the reason, never dropped in silence.

Everything here is BLOCKING (rows and the disk): call it through
``asyncio.to_thread``. Never raises.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

from ..core.logging import get_logger

log = get_logger("agents.reply_files")

_MB = 1024 * 1024


@dataclass(frozen=True)
class Caps:
    """How many files, how large each and (when set) how large in all."""

    count: int = 5
    each: int = 20 * _MB
    total: int | None = None


#: The phone's caps (10-b): at most five files, 20 MB each (Telegram's own
#: limit for a bot is 50 MB; email adds its own 20 MB in all).
PHONE_CAPS = Caps(count=5, each=20 * _MB, total=None)


def file_key(path: Any) -> str:
    """10-c review 6: the ONE key a file is counted by, wherever the door
    counts or lists files (the files a question waits on, the files left
    out): its path, normalised as the OS compares paths
    (``os.path.normcase`` of ``os.path.normpath``), so the same file left
    out by two runs, or left out once and picked later, is one file. Never
    said: a short digest, so a key kept beside a question holds no name.
    Pure."""
    import hashlib
    import os

    raw = str(path or "").strip()
    try:
        raw = os.path.normcase(os.path.normpath(raw)) if raw else ""
    except Exception:  # noqa: BLE001 — the raw text keys it
        pass
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()[:20]


class LeftOut(tuple):
    """10-c review 6: one file left out: ``(name, why)`` as every reader
    unpacks it, and its :func:`file_key` (``key``), which no word says: the
    counts and lists of the files that stayed are of DISTINCT files."""

    key: str

    def __new__(cls, name: Any, why: Any, key: str = "") -> "LeftOut":
        self = super().__new__(cls, (str(name), str(why)))
        self.key = str(key or "")
        return self


def left_key(item: Any) -> str:
    """The key a left-out file is counted by: its :func:`file_key` when it
    carries one, else its name and why (an entry kept before review 6).
    Pure."""
    key = str(getattr(item, "key", "") or "")
    if key:
        return key
    try:
        name, why = item
    except Exception:  # noqa: BLE001
        name, why = str(item), ""
    return f"name:{name}\x00{why}"


def distinct_left(left: Any, keep_out: "set[str] | None" = None) -> list[Any]:
    """``left`` with each file once (:func:`left_key`), in order, without a
    file whose key is in ``keep_out`` (the files that may still go). Pure."""
    seen: set[str] = set(keep_out or ())
    out: list[Any] = []
    for item in left or []:
        key = left_key(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


@dataclass
class Picked:
    """The files picked, and the ones left out with why (names only)."""

    files: list[Path] = field(default_factory=list)
    #: ``(name, why)`` for every file not picked, in order, each file once
    #: (10-c review 6: :class:`LeftOut`, keyed by :func:`file_key`).
    left: list[tuple[str, str]] = field(default_factory=list)
    #: The bytes picked, in all.
    total: int = 0


def _mb(n: float) -> str:
    mb = float(n) / _MB
    return f"{mb:.0f} MB" if mb >= 1 else f"{max(mb, 0.1):.1f} MB"


def _strip_local_win_prefix(text: str) -> str:
    if len(text) >= 6 and text[:4] in ("\\\\?\\", "\\??\\") and text[4].isalpha() and text[5] == ":":
        return text[4:]
    return text


def _has_network_link(path: Path | str, *, _hops: int = 16) -> bool:
    """True when ``path``, any ancestor component, or any symlink/junction
    chain (walked strictly top-down up to 16 hops) spells or points to a
    UNC/SMB/device path. Checked BEFORE any ``resolve()`` or ``safe_path()``
    so Windows never opens an SMB/NTLM connection (C14-A2)."""
    from ..tools.base import _network_spelling

    raw = str(path or "").strip()
    if not raw:
        return False
    if _network_spelling(raw):
        return True
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    p = Path(raw)
    if not p.is_absolute():
        try:
            p = Path(os.path.abspath(raw)) if ".." not in p.parts else (Path(os.getcwd()) / p)
        except OSError:
            return True
    parts = p.parts
    if not parts:
        return False
    cur = Path(parts[0])
    if _network_spelling(str(cur)):
        return True
    for idx in range(1, len(parts)):
        part = parts[idx]
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if _network_spelling(str(cur)):
            return True
        try:
            is_link = cur.is_symlink() or bool(is_junction(cur))
        except OSError:
            return True
        if is_link:
            if _hops <= 0:
                return True
            try:
                raw_target = os.readlink(cur)
            except OSError:
                return True
            if _network_spelling(raw_target):
                return True
            clean = _strip_local_win_prefix(raw_target)
            nxt = Path(clean)
            if not nxt.is_absolute():
                nxt = cur.parent / nxt
            rest = parts[idx + 1 :]
            next_full = nxt.joinpath(*rest) if rest else nxt
            return _has_network_link(next_full, _hops=_hops - 1)
    return False


def _inside_folder_match(raw: str, folders: list[Path]) -> tuple[Path | None, Path | None]:
    """``(resolved_path, matched_folder)`` when ``raw`` is not a network/device
    spelling or network-targeting symlink/junction and resolves inside one of
    ``folders``, else ``(None, None)``."""
    from ..core.model_cwd import remap
    from ..tools.base import _network_spelling, safe_path

    if _network_spelling(raw):
        return None, None
    raw_p = Path(raw)
    if (raw_p.is_absolute() or raw_p.drive) and _has_network_link(raw_p):
        return None, None
    for folder in folders:
        if _network_spelling(str(folder)) or _has_network_link(folder):
            continue
        try:
            remapped = remap(raw, folder)
            if _network_spelling(remapped):
                continue
            cand = Path(remapped) if Path(remapped).is_absolute() else (folder / remapped)
            if _network_spelling(str(cand)) or _has_network_link(cand):
                continue
            resolved = safe_path(folder, raw)
            if _network_spelling(str(resolved)):
                continue
            return resolved, folder
        except Exception:  # noqa: BLE001 — outside this one (or unreadable)
            continue
    return None, None


def inside_a_folder(raw: str, folders: list[Path]) -> Path | None:
    """``raw`` resolved (links followed) when it is inside one of
    ``folders``, else ``None``: the workspace check every file tool uses
    (``tools.base.safe_path``). Never raises."""
    return _inside_folder_match(raw, folders)[0]


def _kept_here(path: Path) -> bool:
    """Whether ``path`` is in a protected or unreadable place (``core.fs_policy``),
    which no file ever leaves this PC from. Unknown reads as protected."""
    try:
        from ..core.fs_policy import fs_read_ok, is_protected_path

        if bool(is_protected_path(path)):
            return True
        ok, _why = fs_read_ok(str(path))
        return not bool(ok)
    except Exception:  # noqa: BLE001
        return True


def _wall_allows_reply_file(
    inside: Path,
    matched_folder: Path | None,
    *,
    engine: Any = None,
    wall_turn: Any = None,
    wall_map: Any = None,
    wall_failed: bool = False,
) -> bool:
    """Whether ``inside`` may leave this PC under the Client Wall. Fails closed
    on any error or unreadable wall state."""
    if wall_failed:
        return False
    try:
        from ..workmap.clients import TurnWall, store as client_store, wall

        def _check(turn_obj: Any, cmap_obj: Any) -> bool:
            if not getattr(turn_obj, "ok", False) or cmap_obj is None:
                return False
            return bool(
                wall.may_tell(
                    turn_obj,
                    cmap_obj,
                    folder=str(inside.parent),
                    title=inside.stem,
                    files=[str(inside)],
                    snippet=inside.stem,
                )
                and wall.may_tell(
                    turn_obj,
                    cmap_obj,
                    folder=str(inside),
                    title=inside.stem,
                    files=[str(inside)],
                    snippet=inside.stem,
                )
            )

        if wall_turn is not None or wall_map is not None:
            return _check(wall_turn, wall_map)

        if engine is not None:
            ws = str(matched_folder) if matched_folder is not None else ""
            turn_obj, cmap_obj = wall.turn_and_map(engine, ws, "")
            return _check(turn_obj, cmap_obj)

        # No engine or explicit wall passed: enforce active turn wall (if unhealthy
        # or scoped) and text-only provisional wall against the matched folder.
        cur = wall.current()
        if not wall.on_owner_screen():
            if not getattr(cur, "ok", True):
                return False
            if (
                getattr(cur, "outside", False)
                or getattr(cur, "owner", None) is not None
                or getattr(cur, "spans", False)
            ):
                if not _check(cur, client_store.EMPTY_MAP):
                    return False
        if matched_folder is not None:
            empty = client_store.EMPTY_MAP
            base_owner, _home, base_root = wall._owner_of_folder(empty, str(matched_folder))
            base_turn = TurnWall(
                owner=base_owner,
                client=base_root,
                spans=False,
                ok=True,
                folder_key=wall._key(str(matched_folder)),
            )
            if not _check(base_turn, empty):
                return False
        return True
    except Exception:  # noqa: BLE001 — fail closed
        return False


def pick(
    paths: list[str],
    folders: list[Path],
    caps: Caps,
    *,
    engine: Any = None,
    wall_turn: Any = None,
    wall_map: Any = None,
) -> Picked:
    """The files of ``paths`` that are inside ``folders`` and fit ``caps``,
    in order, each once; the rest named with why. BLOCKING. Never raises."""
    from ..tools.base import _network_spelling

    out = Picked()
    seen: set[str] = set()
    wall_failed = False
    eff_turn = wall_turn
    eff_map = wall_map
    if eff_turn is not None and eff_map is None:
        wall_failed = True
    elif eff_turn is None and eff_map is not None:
        wall_failed = True
    elif eff_turn is not None and not getattr(eff_turn, "ok", False):
        wall_failed = True
    elif eff_turn is None and engine is not None:
        try:
            from ..workmap.clients import wall

            ws = str(folders[0]) if folders else ""
            eff_turn, eff_map = wall.turn_and_map(engine, ws, "")
            if not getattr(eff_turn, "ok", False) or eff_map is None:
                wall_failed = True
        except Exception:  # noqa: BLE001 — fail closed
            wall_failed = True

    for raw in paths or []:
        raw = str(raw or "").strip()
        if not raw:
            continue
        name = Path(raw).name or raw
        if _network_spelling(raw):
            inside, matched_folder = None, None
        else:
            inside, matched_folder = _inside_folder_match(raw, folders) if folders else (None, None)
        # 10-c review 6: each file once, left out or picked (its resolved
        # path when it has one, else the path as given).
        key = file_key(inside if inside is not None else raw)
        if key in seen:
            continue
        seen.add(key)

        def leave(why: str) -> None:
            out.left.append(LeftOut(name, why, key))

        if inside is None:
            leave("it is not in the folder this work was done in")
            continue
        if _kept_here(inside):
            # 07-a (D-07.1) and every other protected or disallowed place:
            # never sent to another computer or phone.
            leave("it is kept on this PC only")
            continue
        if not _wall_allows_reply_file(
            inside,
            matched_folder,
            engine=engine,
            wall_turn=eff_turn,
            wall_map=eff_map,
            wall_failed=wall_failed,
        ):
            leave("it is kept on this PC only")
            continue
        try:
            if not inside.is_file():
                leave("it is not on this PC any more")
                continue
            size = inside.stat().st_size
        except OSError:
            leave("it could not be read on this PC")
            continue
        if len(out.files) >= caps.count:
            leave(f"at most {caps.count} files go back with one answer")
            continue
        if size > caps.each:
            leave(f"it is {_mb(size)}, and the most sent is {_mb(caps.each)}")
            continue
        if caps.total is not None and out.total + size > caps.total:
            leave(f"the files sent with one answer are at most {_mb(caps.total)} in all")
            continue
        out.files.append(inside)
        out.total += size
    return out


def run_folders(engine: Any, session_id: str) -> list[Path]:
    """The folders the run and its workers worked in (BLOCKING): the run's
    own ``workspace_path`` and each delegated member's (``mission._walk``,
    the same tree ``session_result(team=True)`` reads its files from).
    ``[]`` on any error (then nothing is picked)."""
    try:
        from ..core.db import session_scope
        from ..core.models import Session
        from .mission import _walk

        with session_scope(engine) as db:
            root = db.get(Session, session_id)
            members, _runs = _walk(db, session_id)
            rows = ([root] if root is not None else []) + list(members)
            spelled = [str(getattr(r, "workspace_path", "") or "").strip() for r in rows]
    except Exception:  # noqa: BLE001 — unreadable: no folder, nothing picked
        log.warning("reply files: the run's folders could not be read", exc_info=True)
        return []
    out: list[Path] = []
    for text in spelled:
        if text and Path(text) not in out:
            out.append(Path(text))
    return out


def run_documents(engine: Any, session_id: str) -> list[str]:
    """The files the run ``session_id`` (and its workers) created or changed,
    read off its own ledger (``outcome.session_result(team=True)``), never
    from its closing words; not yet checked against its folders or any cap.
    BLOCKING. ``[]`` when the run cannot be read."""
    try:
        from .outcome import session_result

        result = session_result(engine, session_id, team=True)
        return [str(p) for p in (result.get("documents") or []) if p] if isinstance(result, dict) else []
    except Exception:  # noqa: BLE001
        log.warning("reply files: the run's record could not be read", exc_info=True)
        return []


def _is_remote_run(engine: Any, session_id: str) -> bool:
    """True when ``session_id`` is a remote peer run (``origin == "remote:..."``)."""
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            row = db.get(Session, session_id)
            origin = str(getattr(row, "origin", "") or "").strip().lower() if row is not None else ""
        return origin.startswith("remote:")
    except Exception:  # noqa: BLE001 — fail closed as outside
        return True


def _session_is_local_only(engine: Any, session_id: str) -> bool:
    """True when ``session_id``, any delegated descendant, OR any parent/ancestor
    session in its delegation chain has ``options_json["local_only"] is True``.
    Fails closed (True) on unreadable options or DB errors (C22-A3)."""
    if engine is None or not session_id:
        return True
    try:
        import json as _json

        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import AgentRun, Session
        from .mission import _walk

        with session_scope(engine) as db:
            root = db.get(Session, session_id)
            members, _runs = _walk(db, session_id)
            # Walk upward along AgentRun.parent_id (bounded + cycle-guarded) so
            # a delegated child inherits its parent/ancestor's local_only=True.
            ancestors: list[Session] = []
            seen_sids: set[str] = {session_id}
            seen_runs: set[str] = set()
            cur_runs = list(db.exec(select(AgentRun).where(AgentRun.session_id == session_id)))
            for _depth in range(16):
                parent_run_ids = [
                    r.parent_id
                    for r in cur_runs
                    if getattr(r, "parent_id", None) and r.parent_id not in seen_runs
                ]
                if not parent_run_ids:
                    break
                seen_runs.update(parent_run_ids)
                parent_runs = list(
                    db.exec(select(AgentRun).where(AgentRun.id.in_(parent_run_ids)))  # type: ignore[attr-defined]
                )
                if not parent_runs:
                    break
                new_sids = [
                    r.session_id
                    for r in parent_runs
                    if getattr(r, "session_id", None) and r.session_id not in seen_sids
                ]
                if new_sids:
                    seen_sids.update(new_sids)
                    ancestors.extend(
                        db.exec(select(Session).where(Session.id.in_(new_sids)))  # type: ignore[attr-defined]
                    )
                cur_runs = parent_runs

            rows = ([root] if root is not None else []) + list(members) + ancestors
            for row in rows:
                raw = getattr(row, "options_json", None)
                if not raw:
                    continue
                opts = _json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(opts, dict):
                    return True
                if opts.get("local_only") is True:
                    return True
        return False
    except Exception:  # noqa: BLE001 — fail closed on unreadable options/DB
        log.warning("reply files: local_only state for %s could not be verified", session_id, exc_info=True)
        return True


def files_made(
    engine: Any,
    session_id: str,
    caps: Caps,
    *,
    outside: bool | None = None,
    allow_local_only: bool = False,
) -> Picked:
    """What the run ``session_id`` (and its workers) made, read off its own
    ledger, inside the folders it worked in, within ``caps``. BLOCKING.
    Never raises (a run that cannot be read picks nothing)."""
    docs = run_documents(engine, session_id)
    if not docs:
        return Picked()
    use_outside = _is_remote_run(engine, session_id) if outside is None else bool(outside)
    if use_outside and not allow_local_only:
        try:
            from ..providers import egress as _egress

            if _egress.local_only_now() or _session_is_local_only(engine, session_id):
                return Picked()
        except Exception:  # noqa: BLE001 — fail closed
            return Picked()
    folders = run_folders(engine, session_id)
    wall_turn = None
    wall_map = None
    try:
        from ..workmap.clients import TurnWall, store as client_store, wall

        if engine is None:
            wall_turn, wall_map = TurnWall(ok=False), client_store.EMPTY_MAP
        else:
            if use_outside:
                wall_turn, wall_map = wall.outside_and_map(engine)
            else:
                ws = str(folders[0]) if folders else ""
                wall_turn, wall_map = wall.turn_and_map(engine, ws, "")
    except Exception:  # noqa: BLE001 — fail closed
        from ..workmap.clients import TurnWall, store as client_store

        wall_turn, wall_map = TurnWall(ok=False), client_store.EMPTY_MAP
    return pick(docs, folders, caps, engine=engine, wall_turn=wall_turn, wall_map=wall_map)
