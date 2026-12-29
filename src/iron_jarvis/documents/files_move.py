"""``files_move``: many files moved in ONE call, with ONE Undo (idea 31-b).

A folder of 40 files sorted one ``rename_file`` at a time was 40 cards and 40
Undos. This tool makes every move of a sorting plan (or any list of moves the
user approves) in one call:

* ask, REVERSIBLE. Each move stays inside the chat's folder, or, for a copy
  set aside (``"trash": true``), goes into Iron Jarvis's own trash folder
  (``<home>/trash/<stamp>/moved/...``): a file is never deleted.
* EVERY move is checked before ANY is made: the file is there and is a
  plain file, the new name is free (nothing is ever written over), no two
  moves end on the same name, no move starts where another ends, and no move
  touches a hidden file or Git's or Iron Jarvis's own files. A copy set
  aside names the file it is the same as (``same_as``), and the two are
  compared byte for byte under the lock: a copy changed since its plan, or
  whose twin is gone, is never set aside. One problem and nothing is moved.
* All or nothing while it runs: a move that fails puts back the ones made
  before it, and the words say what (if anything) could not be put back.
* ONE journal row, kind ``files_rename``: the list of every move, the inverse
  of each being the ``file_rename`` one (move it back). Its Undo puts each
  file back only when it is still where the move left it AND nothing has
  taken its old name since; every file it cannot put back is NAMED, and the
  rest are put back all the same (``undo_words``). The folders the moves
  made are removed again when they are empty.
* Checks and writes run under ONE lock (:data:`MOVES_LOCK`), and so does a
  sorting plan's "written" mark, so two presses of Confirm never move twice.

Paths are absolute, or relative to the chat's folder.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tools.base import (
    Reversibility,
    RiskClass,
    Tool,
    ToolContext,
    ToolResult,
    _network_spelling,
    safe_path,
)
# UNDO_KIND ("files_rename"): the journal kind of a ``files_move`` call, a
# list of moves each undone by moving it back (``tools/undo.settle_unfinished``
# keeps it after a failure unless every file is provably where it started).
from ..tools.undo import MOVES_UNDO_KIND as UNDO_KIND
from ..tools.undo import read_envelope

#: One lock for every check-then-move this tool makes (a call, its Undo, and
#: a sorting plan's "written" mark).
MOVES_LOCK = threading.Lock()
MAX_MOVES = 500


class MoveRefused(ValueError):
    """A list of moves that cannot be made, in words the user reads."""


@dataclass
class Move:
    src: Path
    dst: Path
    trash: bool = False


@dataclass
class MovePlan:
    moves: "list[Move]" = field(default_factory=list)
    #: Folders that do not exist yet and will be made (absolute), deepest last.
    dirs: "list[str]" = field(default_factory=list)


def trash_base(home: "str | Path", stamp: str) -> Path:
    return Path(home) / "trash" / stamp / "moved"


def new_stamp() -> str:
    from ..maintenance import trash_stamp

    return f"{trash_stamp()}-{uuid.uuid4().hex[:6]}"


def _shown(p: Path, ws: Path) -> str:
    try:
        return p.resolve().relative_to(ws.resolve()).as_posix()
    except ValueError:
        return str(p)


def _sensitive(value: str, ws: Path) -> str:
    """Words when ``value`` names a network/device path, a hidden file, or Git's
    or Iron Jarvis's own files (``core/auto_approve.sensitive_kind``), else ""."""
    # C15-B8: check _network_spelling BEFORE Path(value).is_absolute() or
    # Path(value).resolve() so UNC/SMB paths never trigger outbound resolution
    # on Windows and are rejected identically on Linux.
    if _network_spelling(value):
        return f"{value} is a network or device path, and those cannot be moved."
    parts = [x for x in str(value).replace("\\", "/").split("/") if x not in ("", ".")]
    try:
        rel_parts = Path(value).resolve().relative_to(ws.resolve()).parts if Path(value).is_absolute() else parts
    except ValueError:
        rel_parts = parts
    if any(str(x).startswith(".") and x != ".." for x in rel_parts):
        return f"{value} is a hidden file or inside a hidden folder, and those are left alone."
    try:
        from ..core.auto_approve import sensitive_kind

        if sensitive_kind(value, ws):
            return f"{value} is one of Git's or Iron Jarvis's own files, and those are left alone."
    except Exception:  # noqa: BLE001 — the hidden-name rule above still holds
        pass
    return ""


def _sensitive_resolved(resolved: Path, ws_resolved: Path, raw_label: str) -> str:
    """C15-B8: re-check hidden segments and sensitive_kind on the resolved path
    after ``safe_path`` so workspace-internal symlinks/junctions pointing into
    dot-directories (e.g. ``ws/docs -> ws/.secret_dir``) are refused."""
    try:
        rel_parts = resolved.relative_to(ws_resolved).parts
    except ValueError:
        return f"{raw_label} escapes this chat's folder and cannot be moved."
    if any(str(x).startswith(".") and x != ".." for x in rel_parts):
        return f"{raw_label} points to a hidden file or inside a hidden folder, and those are left alone."
    try:
        from ..core.auto_approve import sensitive_kind

        if sensitive_kind(str(resolved), ws_resolved):
            return f"{raw_label} points to one of Git's or Iron Jarvis's own files, and those are left alone."
    except Exception:  # noqa: BLE001 — the hidden-name rule above still holds
        pass
    return ""


def _same_bytes(a: Path, b: Path) -> bool:
    """True when the two files hold the very same bytes (sizes, then SHA-256)."""
    from .folder_sort import file_hash

    try:
        return a.stat().st_size == b.stat().st_size and file_hash(a) == file_hash(b)
    except OSError:
        return False


def _moves_wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, str]:
    """C7-A12 (P1): Client Wall state for ``files_move`` planning. Fails closed
    when ``not turn.ok`` or the client map cannot be read. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return True, turn, client_store.EMPTY_MAP, "The Client Wall could not be verified, so nothing was moved."
    engine = getattr(ctx, "engine", None)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return False, turn, None, ""
            return True, turn, None, "The Client Wall could not be verified, so nothing was moved."
    except Exception:  # noqa: BLE001 — fail closed
        if engine is None and not strict:
            return False, turn, None, ""
        return True, turn, None, "The Client Wall could not be verified, so nothing was moved."
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, ""
    return True, turn, cmap, ""


def _moves_wall_path_ok(path: Path, turn: Any, cmap: Any) -> bool:
    """C7-A12 (P1): Verify a source, destination, or twin path (written and
    resolved) against the active Client Wall."""
    from ..workmap.clients import wall

    candidates: list[Path] = [path]
    try:
        resolved = path.resolve()
        if str(resolved) != str(path):
            candidates.append(resolved)
    except OSError:
        return False
    for cand in candidates:
        if not wall.may_tell(
            turn, cmap, folder=str(cand.parent), title=cand.stem, files=[str(cand)]
        ) or not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
            return False
    return True


def _plan_client_place_ok(
    src: Path,
    dst: Path,
    ws: Path,
    plan: "dict[str, Any] | None",
    turn: Any,
    ctx: ToolContext,
) -> bool:
    """H-33 + C7-A12: Allow an on-plan sorting move (``stack_plan``) to file a
    non-client incoming file INTO a confirmed client's folder when the file's
    OWN name/words uniquely name that client (``sort_memory.Clients.may_place``).

    Never relaxes moves OUT OF a client folder (caller already checked ``src``),
    never applies inside a client-scoped or outside-app turn, never applies when
    ``turn.ok`` is False, and never applies to ad-hoc ``files_move`` calls
    without a verified sorting plan. BLOCKING."""
    if not isinstance(plan, dict):
        return False
    if not getattr(turn, "ok", True) or getattr(turn, "outside", False):
        return False
    if getattr(turn, "owner", None) is not None:
        return False
    root = Path(str(plan.get("root") or ws))
    want_src = os.path.normcase(os.path.normpath(str(src)))
    want_dst = os.path.normcase(os.path.normpath(str(dst)))
    on_plan = False
    for r in plan.get("rows") or []:
        if not isinstance(r, dict) or r.get("trash") or not r.get("from") or not r.get("to"):
            continue
        r_src = os.path.normcase(os.path.normpath(str(root / str(r["from"]))))
        r_dst = os.path.normcase(os.path.normpath(str(root / str(r["to"]))))
        if r_src == want_src and r_dst == want_dst:
            on_plan = True
            break
    if not on_plan:
        return False
    if os.path.islink(src) or not src.is_file():
        return False
    try:
        from . import folder_sort as _fs
        from . import sort_memory as _sm

        clients = _sm.Clients(getattr(ctx, "engine", None))
        if not clients.ok:
            return False
        head = _fs.read_head(src, getattr(ctx, "config", None), [0])
        text = " ".join(x for x in (src.name, getattr(head, "text", "") or "") if x)
        return clients.may_place(dst.parent, root, text)
    except Exception:  # noqa: BLE001 — fail closed
        return False


def plan_moves(args: dict[str, Any], ctx: ToolContext, stamp: str, *, check_state: bool = True,
               check_copies: bool = True, plan_data: "dict[str, Any] | None" = None) -> MovePlan:
    """Every move resolved and checked BEFORE any is made. Raises
    :class:`MoveRefused` in words. ``check_state`` False tests only WHERE the
    paths point (a rehearsal after a held change). ``check_copies`` False
    skips comparing each copy set aside with the file it is the same as
    (the Undo capture; the call itself compares them under the lock).
    BLOCKING."""
    raw = args.get("moves") if isinstance(args, dict) else None
    if not isinstance(raw, list) or not raw:
        raise MoveRefused("Say which files to move.")
    if len(raw) > MAX_MOVES:
        raise MoveRefused(f"That is {len(raw)} files; at most {MAX_MOVES} are moved at once. Split the list.")
    ws = Path(ctx.workspace)
    ws_resolved = ws.resolve()
    wall_active, wall_turn, wall_cmap, wall_err = _moves_wall_context(ctx)
    if wall_active and wall_err:
        raise MoveRefused(wall_err)
    base = trash_base(ctx.config.home, stamp)
    plan = MovePlan()
    seen_src: dict[str, str] = {}
    seen_dst: dict[str, str] = {}
    #: A copy set aside -> the file it is the same as (absolute).
    same_as: dict[str, Path] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise MoveRefused("Each move needs a file (from) and where it goes (to).")
        src_raw = str(item.get("from") or "").strip()
        if not src_raw:
            raise MoveRefused("A move has no file (from).")
        trash = item.get("trash") is True
        dst_raw = "" if trash else str(item.get("to") or "").strip()
        if not trash and not dst_raw:
            raise MoveRefused(f"Say where {src_raw} goes (to), or set it aside (trash).")
        twin_raw = str(item.get("same_as") or "").strip() if trash else ""
        if trash and not twin_raw:
            raise MoveRefused(f"Say which file {src_raw} is the same as (same_as); only a copy is set aside.")
        for value in (src_raw, dst_raw, twin_raw):
            if value:
                why = _sensitive(value, ws)
                if why:
                    raise MoveRefused(why)
        try:
            src = safe_path(ws, src_raw)
        except Exception as exc:  # noqa: BLE001 — words, never a crash
            raise MoveRefused(f"{src_raw} is outside this chat's folder ({ws}): {exc}") from exc
        why_src = _sensitive_resolved(src, ws_resolved, src_raw)
        if why_src:
            raise MoveRefused(why_src)
        if trash:
            try:
                twin = safe_path(ws, twin_raw)
            except Exception as exc:  # noqa: BLE001
                raise MoveRefused(f"{twin_raw} is outside this chat's folder ({ws}): {exc}") from exc
            why_twin = _sensitive_resolved(twin, ws_resolved, twin_raw)
            if why_twin:
                raise MoveRefused(why_twin)
            if os.path.normcase(str(twin)) == os.path.normcase(str(src)):
                raise MoveRefused(f"{_shown(src, ws)} cannot be a copy of itself. Nothing was moved.")
            same_as[os.path.normcase(str(src))] = twin
            dst = base / Path(*[p for p in _shown(src, ws).split("/") if p not in ("", ".", "..")] or [src.name])
        else:
            try:
                # A bare name keeps the file's folder, as rename_file does.
                dst = safe_path(ws, str(Path(src_raw).parent / dst_raw)) if not Path(dst_raw).parent.parts \
                    else safe_path(ws, dst_raw)
            except Exception as exc:  # noqa: BLE001
                raise MoveRefused(f"{dst_raw} is outside this chat's folder ({ws}): {exc}") from exc
            why_dst = _sensitive_resolved(dst, ws_resolved, dst_raw)
            if why_dst:
                raise MoveRefused(why_dst)
        key_src = os.path.normcase(str(src))
        key_dst = os.path.normcase(str(dst))
        if key_src in seen_src:
            raise MoveRefused(f"{_shown(src, ws)} is moved twice. Each file is moved once.")
        if key_dst in seen_dst:
            raise MoveRefused(f"Two files would end up as {_shown(dst, ws)}. Give one of them another name.")
        if key_dst == key_src:
            raise MoveRefused(f"{_shown(src, ws)} would keep its place and name; leave it out of the list.")
        seen_src[key_src] = src_raw
        seen_dst[key_dst] = dst_raw
        if wall_active:
            if not _moves_wall_path_ok(src, wall_turn, wall_cmap):
                raise MoveRefused(
                    f"{_shown(src, ws)} belongs to a client and cannot be moved or set aside here. Nothing was moved."
                )
            if trash:
                if not _moves_wall_path_ok(twin, wall_turn, wall_cmap):
                    raise MoveRefused(
                        f"{_shown(twin, ws)} belongs to a client and cannot be used here. Nothing was moved."
                    )
            elif not _moves_wall_path_ok(dst, wall_turn, wall_cmap) and not _plan_client_place_ok(
                src, dst, ws, plan_data, wall_turn, ctx
            ):
                raise MoveRefused(
                    f"{_shown(dst, ws)} belongs to a client and cannot be moved into here. Nothing was moved."
                )
        plan.moves.append(Move(src=src, dst=dst, trash=trash))
    for m in plan.moves:
        if os.path.normcase(str(m.dst)) in seen_src:
            raise MoveRefused(f"{_shown(m.dst, ws)} is moved away in the same list, so nothing can take its name "
                              "yet. Give it another name.")
    trashed = {os.path.normcase(str(m.src)) for m in plan.moves if m.trash}
    for key, twin in same_as.items():
        if os.path.normcase(str(twin)) in trashed:
            raise MoveRefused(f"{_shown(twin, ws)} is set aside too, so {_shown(Path(key), ws)} would be the only "
                              "one left. Keep one of them. Nothing was moved.")
    if check_state:
        for m in plan.moves:
            if os.path.islink(m.src) or not m.src.is_file():
                raise MoveRefused(f"There is no file at {m.src}. Nothing was moved.")
            if os.path.lexists(m.dst):
                raise MoveRefused(f"{_shown(m.dst, ws)} already exists, and a file is never written over. "
                                  "Nothing was moved.")
            parent = m.dst.parent
            while not parent.exists():
                parent = parent.parent
            if not parent.is_dir():
                raise MoveRefused(f"{_shown(parent, ws)} is a file, so nothing can go inside it. Nothing was moved.")
        if check_copies:
            # "The same as" must still be true NOW: a plan can sit on its card
            # for hours, and a copy set aside must never be the last version.
            for m in plan.moves:
                if not m.trash:
                    continue
                twin = same_as[os.path.normcase(str(m.src))]
                if os.path.islink(twin) or not twin.is_file():
                    raise MoveRefused(f"{_shown(twin, ws)} is gone, so {_shown(m.src, ws)} may be the only one left; "
                                      "it was not set aside. Nothing was moved. Press Keep on its row, or ask for "
                                      "a new plan.")
                if not _same_bytes(m.src, twin):
                    raise MoveRefused(f"{_shown(m.src, ws)} is no longer the same as {_shown(twin, ws)} (one of them "
                                      "changed since the plan was made), so it was not set aside. Nothing was "
                                      "moved. Press Keep on its row, or ask for a new plan.")
    made: list[str] = []
    for m in plan.moves:
        chain: list[Path] = []
        parent = m.dst.parent
        while not parent.exists() and parent != parent.parent:
            chain.append(parent)
            parent = parent.parent
        for d in reversed(chain):
            if str(d) not in made:
                made.append(str(d))
    plan.dirs = made
    return plan


def _move_one(src: Path, dst: Path) -> None:
    """Move ONE file, never over another: a rename on the same drive (on
    Windows ``os.rename`` refuses an existing name; elsewhere a hard link then
    unlink, which refuses it too); a copy into a NEW file then removal of the
    original across drives."""
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "already exists", str(dst))
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.rename(src, dst)
        else:
            try:
                os.link(src, dst)
            except OSError as exc:
                if exc.errno in (errno.EXDEV, errno.EEXIST):
                    raise
                # A file system without links: a plain rename, the name checked above.
                os.rename(src, dst)
                return
            os.unlink(src)
        return
    except OSError as exc:
        cross = exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17
        if not cross:
            raise
    try:
        with open(src, "rb") as fi, open(dst, "xb") as fo:
            shutil.copyfileobj(fi, fo, 1024 * 1024)
        shutil.copystat(src, dst)
    except BaseException:
        try:
            if os.path.lexists(dst):
                os.unlink(dst)
        except OSError:
            pass
        raise
    os.unlink(src)


def _remove_empty(dirs: "list[str]") -> int:
    removed = 0
    for d in sorted(dirs, key=len, reverse=True):
        try:
            p = Path(d)
            if p.is_dir() and not any(p.iterdir()):
                p.rmdir()
                removed += 1
        except OSError:
            continue
    return removed


@dataclass
class Done:
    moved: "list[Move]" = field(default_factory=list)
    #: Moves that could not be put back when a later one failed.
    stuck: "list[str]" = field(default_factory=list)
    error: str = ""


def run_moves(plan: MovePlan, ws: Path) -> Done:
    """Make every move in order; on a failure put back the ones already made
    (newest first), and say which could not be. BLOCKING; call under
    :data:`MOVES_LOCK`."""
    done = Done()
    for m in plan.moves:
        try:
            _move_one(m.src, m.dst)
        except OSError as exc:
            done.error = f"{_shown(m.src, ws)} could not be moved ({type(exc).__name__}: {exc})"
            for back in reversed(done.moved):
                try:
                    _move_one(back.dst, back.src)
                except OSError:
                    done.stuck.append(f"{_shown(back.src, ws)} is still at {back.dst}")
            _remove_empty(plan.dirs)
            return done
        done.moved.append(m)
    return done


def envelope(plan: MovePlan, ws: Path, *, plan_id: str = "", root: str = "", stamp: str = "",
             placed: "list[dict[str, Any]] | None" = None,
             hashes: "dict[str, str] | None" = None) -> "dict[str, Any]":
    """``placed`` (idea 31-c): where each sorted file of a kind and sender
    went (``documents/sort_memory``: the next plan reads it). ``hashes``: a
    moved file's bytes as planned (by its old place), so a sorting rule's own
    move never starts the rule again (``triggers/starts._written_files``),
    and neither does a file its Undo puts back, a copy set aside included
    (``triggers/starts._put_back_files``)."""
    sums = hashes or {}
    meta = {
        "moves": [
            {"from": str(m.src), "to": str(m.dst), "trash": m.trash,
             **({"sha256": sums[os.path.normcase(str(m.src))]}
                if sums.get(os.path.normcase(str(m.src))) else {})}
            for m in plan.moves
        ],
        "dirs": list(plan.dirs),
        "workspace": str(ws),
        "plan_id": plan_id,
        "root": root,
        "stamp": stamp,
    }
    if placed:
        meta["placed"] = placed[:500]
    return {
        "kind": UNDO_KIND,
        "reversible": True,
        "pre_ref": None,
        "pre_inline": json.dumps(meta),
        "pre_sha256": None,
        "post_sha256": None,
    }


@dataclass
class PutBack:
    back: int = 0
    trash_back: int = 0
    already: int = 0
    #: Each file it could not put back, named, with why.
    left: "list[str]" = field(default_factory=list)
    folders: int = 0


def put_back(meta: "dict[str, Any]", ws: Path, home: "str | Path") -> PutBack:
    """The Undo of one call: every move undone, newest first, each only when
    the file is still where the move left it and its old name is free. A move
    whose path is outside the folder (or the trash) it was made in is refused
    for that file and named. BLOCKING; call under :data:`MOVES_LOCK`."""
    out = PutBack()
    trash_root = (Path(home) / "trash").resolve()
    moves = meta.get("moves") if isinstance(meta.get("moves"), list) else []
    for m in reversed(moves):
        if not isinstance(m, dict):
            continue
        try:
            src = safe_path(ws, str(m.get("from") or ""))
            dst = Path(str(m.get("to") or ""))
            if m.get("trash"):
                dst.resolve().relative_to(trash_root)
            else:
                dst = safe_path(ws, str(dst))
        except Exception:  # noqa: BLE001 — never put a file outside where it was moved
            out.left.append(f"{m.get('from')}: its recorded place is outside this folder, so it was left alone")
            continue
        here, there = os.path.lexists(src), os.path.lexists(dst)
        name = _shown(src, ws)
        if there and not here:
            try:
                _move_one(dst, src)
            except OSError as exc:
                out.left.append(f"{name}: could not be moved back from {dst} ({type(exc).__name__})")
                continue
            if m.get("trash"):
                out.trash_back += 1
            else:
                out.back += 1
        elif here and not there:
            out.already += 1
        elif here and there:
            out.left.append(f"{name}: something else has that name now, so the moved file stays at {dst}")
        else:
            out.left.append(f"{name}: it is no longer at {dst} (moved, renamed or removed since)")
    dirs = meta.get("dirs") if isinstance(meta.get("dirs"), list) else []
    safe_dirs: list[str] = []
    for d in dirs:
        try:
            safe_dirs.append(str(safe_path(ws, str(d))))
        except Exception:  # noqa: BLE001 — a folder outside is never removed
            continue
    out.folders = _remove_empty(safe_dirs)
    return out


def undo_words(res: PutBack, root_name: str = "") -> str:
    where = f" in {root_name}" if root_name else ""
    total = res.back + res.trash_back
    bits = [f"Put back {total} file{'' if total == 1 else 's'} where {'it was' if total == 1 else 'they were'}{where}."]
    if res.trash_back:
        bits.append(f"{res.trash_back} cop{'y' if res.trash_back == 1 else 'ies'} came back from Iron Jarvis's trash.")
    if res.already:
        bits.append(f"{res.already} {'was' if res.already == 1 else 'were'} already in {'its' if res.already == 1 else 'their'} old place.")
    if res.folders:
        bits.append(f"Removed {res.folders} empty folder{'' if res.folders == 1 else 's'} the sort had made.")
    if res.left:
        bits.append(f"Could not put back {len(res.left)}: " + "; ".join(res.left[:20])
                    + (f"; and {len(res.left) - 20} more" if len(res.left) > 20 else "") + ".")
    return " ".join(bits)


def rows_as_done(plan: "dict[str, Any]", moves: MovePlan) -> "list[dict[str, Any]]":
    """A folder plan's rows as the moves really left them (the card after
    Confirm shows what was done, never what was first proposed): a row whose
    file was moved gets its new place, a copy set aside is ``trash``, every
    other row stays where it is."""
    root = Path(str(plan.get("root") or ""))
    by_src = {os.path.normcase(str(m.src)): m for m in moves.moves}
    out: list[dict[str, Any]] = []
    for r in plan.get("rows") or []:
        row = dict(r)
        m = by_src.get(os.path.normcase(str(root / str(r.get("from") or ""))))
        if m is None:
            row.update(to=row.get("from"), trash=False)
        elif m.trash:
            row.update(to="", trash=True)
        else:
            try:
                row.update(to=m.dst.relative_to(root).as_posix(), trash=False)
            except ValueError:
                row.update(to=str(m.dst), trash=False)
        out.append(row)
    return out


def _turn_of(ctx: ToolContext) -> str:
    turn = getattr(ctx, "source_turn", None)
    return str(getattr(turn, "turn_id", "") or getattr(ctx, "turn_id", "") or "")


#: ``reflex/router.RULE_OPTION``: the run's own option naming the rule that
#: started it (a test pins the two equal; importing the router here would
#: load the whole rule engine into every document tool).
RULE_OPTION = "rule_id"
#: ``reflex/router.RULE_FILES_OPTION``: the files whose arrival started a
#: FILE rule's run, written into the run's own options by the rule's door
#: (``reflex/router.file_rule_options``; pinned equal by a test).
ARRIVED_OPTION = "rule_files"
#: The key a folder plan made in a rule's run keeps the run's id under: that
#: run carries out ONLY a plan it made itself (``FilesMoveTool``).
RULE_RUN_KEY = "rule_run"


def arrival_key(path: "str | Path") -> str:
    """One spelling of a file's place for comparing two of them: its folder
    resolved as the disk reads it (a short or linked spelling of the same
    folder is the same), the file itself never followed, case as the system
    compares it. "" for nothing. H-33 (31-c's validator): never stripped:
    on Linux "report.pdf " is another file than "report.pdf" (Windows' own
    reading of a path drops a trailing space, so there it is the same).
    BLOCKING (``resolve``)."""
    text = str(path or "")
    if not text.strip():
        return ""
    try:
        p = Path(os.path.normpath(os.path.abspath(text)))
        return os.path.normcase(str(p.parent.resolve() / p.name))
    except (OSError, RuntimeError, ValueError):
        return os.path.normcase(os.path.normpath(text))


@dataclass(frozen=True)
class RuleRun:
    """Idea 31-c: a RULE's run, read from the run's own row, never from
    anything the model wrote. ``arrived``: the files whose arrival started it
    (a file rule's; none for any other rule). A rule's run plans and moves
    only those, and carries out only a plan it made itself."""

    rule_id: str
    run_id: str
    arrived: "tuple[str, ...]" = ()

    def arrived_keys(self) -> "frozenset[str]":
        """BLOCKING (:func:`arrival_key`)."""
        return frozenset(k for k in (arrival_key(p) for p in self.arrived) if k)

    def files_to_plan(self, path: Path, is_dir: bool, asked: "list[str] | None") -> "tuple[list[str], str]":
        """``(files, "")``: the files of this run a plan of ``path`` may
        hold; or ``([], refusal)``. A folder with no files named plans every
        file that arrived; a file, or a file named, that did not arrive is
        refused. BLOCKING."""
        if not self.arrived:
            return [], RULE_NO_ARRIVALS
        if is_dir and not asked:
            return list(self.arrived), ""
        keys = self.arrived_keys()
        wanted = list(asked or []) if is_dir else [str(path)]
        for w in wanted:
            if arrival_key(w) not in keys:
                return [], not_arrived_words(w)
        return wanted, ""


def rule_of_run(ctx: ToolContext) -> "RuleRun | None":
    """Idea 31-c: the RULE's run this call belongs to, read from the run's
    own row (never from anything the model wrote), or None. A rule's run
    carries out its own sorting plan with nobody there: the person's yes was
    keeping the rule after its rehearsal, and a write outside its Limits
    still stops it. BLOCKING (one row read)."""
    sid = str(getattr(ctx, "session_id", "") or "")
    engine = getattr(ctx, "engine", None)
    if not sid or sid == "chat" or engine is None:
        return None
    try:
        from ..core.db import session_scope
        from ..core.models import Session
        from ..scheduling.knobs import session_options

        with session_scope(engine) as db:
            row = db.get(Session, sid)
            options = session_options(row) if row is not None else {}
        rule_id = str(options.get(RULE_OPTION) or "")
        if not rule_id:
            return None
        raw = options.get(ARRIVED_OPTION)
        arrived = tuple(str(p) for p in (raw if isinstance(raw, list) else [])[:500]
                        if isinstance(p, str) and p.strip())
        return RuleRun(rule_id=rule_id, run_id=sid, arrived=arrived)
    except Exception:  # noqa: BLE001 — unsure: not a rule's run
        return None


#: Why a rule's run is refused a move with no plan (plain words: a refused
#: step of a rehearsal shows its sentence on the card and on the phone).
RULE_NEEDS_PLAN = "A rule's run moves files only as the sorting plan it made says. Nothing was moved."
#: Why a rule's run is refused a plan another chat or run made.
RULE_OWN_PLAN = "A rule's run carries out only the sorting plan it made itself. Nothing was moved."
#: Why a rule's run with no file recorded plans nothing.
RULE_NO_ARRIVALS = ("A rule's run sorts only the files whose arrival started it, and none is recorded for this "
                    "run. Nothing was planned or moved.")


def not_arrived_words(path: "str | Path", *, planned: bool = True) -> str:
    """Why a rule's run is refused a file whose arrival did not start it
    (``planned`` False: refused a move, where no plan is being made)."""
    return (f"A rule's run sorts only the files whose arrival started it, and {path} is not one of them. "
            + ("Nothing was planned or moved." if planned else "Nothing was moved."))


def off_plan(plan: "dict[str, Any]", moves: MovePlan, run: "RuleRun | None" = None) -> None:
    """Idea 31-c: raise :class:`MoveRefused` for the first move a rule's run
    asks for that its plan's rows do not hold (a file the plan sets aside,
    or moves from one place to another), or (``run``) whose file did not
    arrive to start that run, so a run with nobody there can never move
    anything the plan did not say, nor a file the user already had.
    BLOCKING (:func:`arrival_key`) when ``run`` is given."""
    root = Path(str(plan.get("root") or ""))
    allowed: set[tuple[str, str]] = set()
    for r in plan.get("rows") or []:
        if not isinstance(r, dict) or not r.get("from"):
            continue
        src = os.path.normcase(os.path.normpath(str(root / str(r["from"]))))
        if r.get("trash"):
            allowed.add((src, ""))
        elif r.get("to") and r["to"] != r["from"]:
            allowed.add((src, os.path.normcase(os.path.normpath(str(root / str(r["to"]))))))
    keys = run.arrived_keys() if run is not None else None
    for m in moves.moves:
        if keys is not None and arrival_key(m.src) not in keys:
            raise MoveRefused(not_arrived_words(m.src, planned=False))
        key = (os.path.normcase(os.path.normpath(str(m.src))),
               "" if m.trash else os.path.normcase(os.path.normpath(str(m.dst))))
        if key not in allowed:
            where = "into Iron Jarvis's trash folder" if m.trash else f"to {m.dst}"
            raise MoveRefused(f"The plan does not move {m.src} {where}, and a rule's run moves files only as its "
                              "plan says. Nothing was moved.")


def own_plan_problem(plan: "dict[str, Any]", run: RuleRun) -> None:
    """Idea 31-c: :class:`MoveRefused` unless ``plan`` was made in ``run``
    itself (never a plan a chat left on its card, nor another run's). Pure."""
    if str(plan.get(RULE_RUN_KEY) or "") != run.run_id:
        raise MoveRefused(RULE_OWN_PLAN)


def placed_of(plan: "dict[str, Any]", moves: MovePlan, *, local_only: bool) -> "list[dict[str, Any]]":
    """Idea 31-c: one ``placed`` entry per file the moves really put
    somewhere (never a copy set aside), from the plan row's kind and sender
    and the folder the file went to. BLOCKING-free."""
    from .sort_memory import placed_entry

    root = Path(str(plan.get("root") or ""))
    by_src = {os.path.normcase(str(root / str(r.get("from") or ""))): r for r in plan.get("rows") or []
              if isinstance(r, dict)}
    out: list[dict[str, Any]] = []
    for m in moves.moves:
        if m.trash:
            continue
        row = by_src.get(os.path.normcase(str(m.src)))
        if row is None:
            continue
        entry = placed_entry(row.get("kind"), row.get("sender"), m.dst.parent, local_only=local_only)
        if entry is not None:
            out.append(entry)
    return out


def hashes_of(plan: "dict[str, Any]") -> "dict[str, str]":
    """``{normcase(absolute old place): sha256}`` from a folder plan's rows."""
    root = Path(str(plan.get("root") or ""))
    return {os.path.normcase(str(root / str(r.get("from") or ""))): str(r["sha256"])
            for r in plan.get("rows") or [] if isinstance(r, dict) and r.get("sha256")}


class FilesMoveTool(Tool):
    name = "files_move"
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    description = (
        "Move or rename MANY files inside the chat's folder in ONE call, with ONE Undo that puts "
        "every file back. Give `moves`: a list of {from, to} (absolute, or relative to the chat's "
        "folder; a bare name keeps the file's folder). A copy to set aside gets {from, trash: true, "
        "same_as: the file it is the same as}; it goes to Iron Jarvis's trash folder, never deleted, "
        "and only while the two hold the very same bytes. Every move is checked first and "
        "nothing is written over: one problem and nothing moves. Use it for a sort or tidy-up of "
        "several files; one file is rename_file."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "moves": {
                "type": "array",
                "description": "Every move: {from, to} or {from, trash: true, same_as}.",
                "items": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string"},
                        "to": {"type": "string"},
                        "trash": {"type": "boolean"},
                        "same_as": {"type": "string"},
                    },
                    "required": ["from"],
                },
            },
            "plan_id": {"type": "string", "description": "The folder sorting plan these moves write (optional)."},
        },
        "required": ["moves"],
    }
    preflight_state_tests = (
        "every file is where its move starts, and nothing has its new name yet",
        "the sorting plan named is there, belongs to this folder and is not written yet",
        "each copy set aside still holds the very same bytes as the file it is the same as",
    )

    def __init__(self) -> None:
        # capture_undo → execute hand-off (the registry calls both with the
        # SAME args object): the trash stamp, so both resolve the same moves.
        self._pending: dict[int, "tuple[str, dict[str, Any]]"] = {}

    def describe_effect(self, args: dict[str, Any]) -> Any:
        """Idea 31-c: what a held call would move, in a rehearsal's report
        (a sorting rule rehearses before it is live): how many files, and
        the first few with where each goes. Counted as ONE group of files
        per call (a call is one step, however many files it moves)."""
        from ..tools.rehearsal import Effect, _one_line

        moves = [m for m in (args.get("moves") if isinstance(args.get("moves"), list) else []) if isinstance(m, dict)]
        shown: list[str] = []
        for m in moves[:3]:
            src = Path(str(m.get("from") or "")).name or str(m.get("from") or "")
            if m.get("trash") is True:
                shown.append(f"{src} into Iron Jarvis's trash folder (a copy)")
            else:
                shown.append(f"{src} to {m.get('to')}")
        n = len(moves)
        words = f"move {n} file{'' if n == 1 else 's'}" + (": " + "; ".join(shown) if shown else "")
        if n > 3:
            words += f"; and {n - 3} more"
        first = _one_line(moves[0].get("from"), 160) if moves else ""
        return Effect("move", first, _one_line(words, 400), "move", "group of files")

    def rehearsal_preflight(self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False) -> str:
        try:
            plan_id = str(args.get("plan_id") or "").strip()
            # Idea 31-c: a rule's rehearsal says what its live run would
            # refuse (no plan, a plan it did not make, a move its plan does
            # not hold, or a file whose arrival did not start it).
            own_rule = rule_of_run(ctx)
            if own_rule is not None and not plan_id:
                raise MoveRefused(RULE_NEEDS_PLAN)
            plan = None
            if plan_id and (own_rule is not None or not after_held):
                plan = self._plan_problem(plan_id, ctx, check_turn=False)
                if own_rule is not None:
                    own_plan_problem(plan, own_rule)
            moves = plan_moves(args, ctx, "rehearsal", check_state=not after_held, plan_data=plan)
            if own_rule is not None and plan is not None:
                off_plan(plan, moves, own_rule)
        except MoveRefused as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 — a check that cannot run says nothing
            return ""
        return ""

    @staticmethod
    def _plan_problem(plan_id: str, ctx: ToolContext, *, check_turn: bool = True) -> "dict[str, Any]":
        """The folder plan these moves write, or :class:`MoveRefused`."""
        from . import folder_sort as F
        from . import stack as S

        try:
            plan = S.load_plan(ctx.config.home, plan_id)
        except S.StackError as exc:
            raise MoveRefused(str(exc)) from exc
        if not F.is_folder_plan(plan):
            raise MoveRefused("That plan sorts a scan, not a folder. Nothing was moved.")
        if Path(str(plan.get("workspace") or "")).resolve() != Path(ctx.workspace).resolve():
            raise MoveRefused(f"This plan belongs to another folder ({plan.get('workspace')}). Nothing was moved.")
        if plan.get("applied"):
            raise MoveRefused("This plan was already carried out. Undo on its card puts the files back first.")
        made_in = str(plan.get("turn_id") or "")
        if check_turn and made_in and made_in == _turn_of(ctx):
            raise MoveRefused("The plan was made in this reply, so the user has not seen it yet. It is on a card "
                              "under the reply, where they confirm it. Nothing was moved.")
        return plan

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        stamp = new_stamp()

        def _capture() -> "dict[str, Any] | None":
            plan_id_c = str(args.get("plan_id") or "").strip()
            plan_c = None
            if plan_id_c:
                try:
                    plan_c = self._plan_problem(plan_id_c, ctx, check_turn=False)
                except MoveRefused:
                    plan_c = None
            try:
                plan = plan_moves(args, ctx, stamp, check_copies=False, plan_data=plan_c)
            except MoveRefused:
                # H-19: refused HERE (outside the lock) is not refused where
                # it counts: the folder may change before :meth:`execute`
                # plans again under :data:`MOVES_LOCK`. The record keeps the
                # call's Undo slot (returning None let files move with no
                # Undo row) and names the moves ASKED FOR, their places
                # checked but not the disk: it is written before execute
                # runs, so a daemon that dies mid-move still leaves an Undo
                # (``put_back`` moves a file back only when it is at its new
                # place and its old name is free). Execute rewrites it, under
                # the lock, with exactly the moves it makes, or empties it,
                # and it is dropped, when it moves nothing.
                try:
                    plan = plan_moves(args, ctx, stamp, check_state=False, plan_data=plan_c)
                except MoveRefused:
                    plan = MovePlan()
            return envelope(plan, Path(ctx.workspace), plan_id=str(args.get("plan_id") or ""), stamp=stamp)

        desc = await asyncio.to_thread(_capture)
        if desc is not None:
            self._pending[id(args)] = (stamp, desc)
        return desc

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        pending = self._pending.pop(id(args), None)
        stamp, desc = pending if pending else (new_stamp(), None)
        ws = Path(ctx.workspace)
        plan_id = str(args.get("plan_id") or "").strip()

        try:
            from ..providers.egress import current_scope

            local_now = current_scope().on is True
        except Exception:  # noqa: BLE001 — unsure: kept as Local only work
            local_now = True

        def _run() -> ToolResult:
            from . import stack as S

            # Idea 31-c: a rule's own run carries out the plan it just made
            # (nobody is there to see a card), and ONLY that plan, move for
            # move, of the files whose arrival started it; every other
            # caller's plan must have been seen first. Read from the run's
            # own row, never from the model's words.
            own_rule = rule_of_run(ctx)
            with MOVES_LOCK:
                try:
                    if own_rule is not None and not plan_id:
                        raise MoveRefused(RULE_NEEDS_PLAN)
                    plan = self._plan_problem(plan_id, ctx, check_turn=own_rule is None) if plan_id else None
                    if own_rule is not None and plan is not None:
                        own_plan_problem(plan, own_rule)
                    moves = plan_moves(args, ctx, stamp, plan_data=plan)
                    if own_rule is not None and plan is not None:
                        off_plan(plan, moves, own_rule)
                except MoveRefused as exc:
                    if desc is not None:
                        # Refused before ANY move: this call moved nothing, so
                        # its Undo must hold nothing either. (Its capture ran
                        # outside the lock and may list files another press
                        # moved meanwhile; an empty list is dropped when the
                        # failed call is settled.)
                        desc["pre_inline"] = envelope(MovePlan(), ws, plan_id=plan_id, stamp=stamp)["pre_inline"]
                    return ToolResult(ok=False, error=str(exc))
                if desc is not None:
                    # What the journal keeps is exactly what is about to run,
                    # and (idea 31-c) where each sorted kind went: an Undo of
                    # this row un-teaches it.
                    local = local_now or (plan or {}).get("local_only") is True
                    desc["pre_inline"] = envelope(
                        moves, ws, plan_id=plan_id, root=str((plan or {}).get("root") or ""), stamp=stamp,
                        placed=placed_of(plan, moves, local_only=local) if plan is not None else None,
                        hashes=hashes_of(plan) if plan is not None else None,
                    )["pre_inline"]
                done = run_moves(moves, ws)
                if done.error:
                    words = f"Nothing was moved: {done.error}."
                    if done.stuck:
                        words = (f"The moves stopped: {done.error}. Could not put back {len(done.stuck)}: "
                                 + "; ".join(done.stuck[:20]) + ". Undo on this change puts them back.")
                    return ToolResult(ok=False, error=words)
                trash_dir = str(trash_base(ctx.config.home, stamp)) if any(m.trash for m in moves.moves) else ""
                if plan is not None:
                    try:
                        plan["rows"] = rows_as_done(plan, moves)
                        plan["applied"] = {"moves": len(moves.moves), "trash_dir": trash_dir}
                        S.save_plan(ctx.config.home, plan)
                    except Exception as exc:  # noqa: BLE001 — all or nothing: the moves go back
                        again = run_moves(MovePlan(moves=[Move(src=m.dst, dst=m.src, trash=m.trash)
                                                          for m in reversed(moves.moves)]), ws)
                        _remove_empty(moves.dirs)
                        extra = f" Could not put back: {again.error}." if again.error else ""
                        return ToolResult(ok=False, error=(
                            f"The files were moved, but the plan could not be kept ({type(exc).__name__}), "
                            f"so they were moved back.{extra}"))
                root_name = Path(str((plan or {}).get("root") or ws)).name
                moved = [m for m in moves.moves if not m.trash]
                aside = [m for m in moves.moves if m.trash]
                head = f"Moved {len(moved)} file(s)"
                if aside:
                    head += f" and set aside {len(aside)} cop{'y' if len(aside) == 1 else 'ies'} in Iron Jarvis's trash ({trash_dir})"
                # Never an Undo the journal cannot perform: with no record
                # for this call (its capture failed) the words say so.
                lines = [head + (f" in {root_name}. One Undo puts every file back where it was:" if desc is not None
                                 else f" in {root_name}. These moves have no Undo:")]
                lines += [f"- {m.src} -> {m.dst}" for m in moves.moves[:MAX_MOVES]]
                return ToolResult(
                    ok=True,
                    output="\n".join(lines),
                    data={"files_moved": {
                        "plan_id": plan_id, "trash_dir": trash_dir,
                        "moved": [{"from": str(m.src), "to": str(m.dst), "trash": m.trash} for m in moves.moves],
                    }},
                )

        return await asyncio.to_thread(_run)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Put every file back (``put_back``), naming each it could not; the
        sorting plan, when there is one, may be confirmed again after."""
        meta = read_envelope(undo)
        ws = Path(str(meta.get("workspace") or ctx.workspace))

        def _undo() -> ToolResult:
            from . import stack as S

            with MOVES_LOCK:
                res = put_back(meta, ws, ctx.config.home)
                plan_id = str(meta.get("plan_id") or "")
                root_name = Path(str(meta.get("root") or ws)).name
                if S.valid_plan_id(plan_id) and (res.back or res.trash_back or res.already):
                    try:
                        plan = S.load_plan(ctx.config.home, plan_id)
                        plan["applied"] = None
                        S.save_plan(ctx.config.home, plan)
                    except Exception:  # noqa: BLE001 — the plan may be gone; the files are what matter
                        pass
            words = undo_words(res, root_name)
            if res.left and not (res.back or res.trash_back or res.already):
                return ToolResult(ok=False, error=words)
            return ToolResult(ok=True, output=words)

        return await asyncio.to_thread(_undo)


__all__ = ["FilesMoveTool", "MOVES_LOCK", "MoveRefused", "RuleRun", "UNDO_KIND", "plan_moves", "put_back",
           "rule_of_run"]
