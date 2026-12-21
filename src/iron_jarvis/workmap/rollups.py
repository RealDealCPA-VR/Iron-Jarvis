"""By month and by year (next leaps 04-d; build-out plan R5.3, idea 04 "Pick up
where you left off"; ``docs/next-leaps/01-comes-to-you-and-scroll-back.md``).

A confirmed client's page shows a line per month and per year: how many
pieces of work, files, decisions, and open items opened and closed. Each line
is a row of ``workrollup`` (:class:`~iron_jarvis.workmap.models.WorkRollup`),
COUNTED from the record with no model call:

* **The work counted**: every piece of work on record in the client's own
  folders and under them (a coding session's own copy counts as its
  repository), kept only when THE ONE RESOLVER (``ClientMap.client_of``)
  gives its folder to this client (another client's folder inside one of
  its folders is never counted), never in a forgotten folder. A piece
  belongs to the month it was last worked on, on this PC's own calendar.
  At most :data:`ROWS_READ` pieces, the newest.
* **Files**: each piece's file count. **Decisions**: the ``Decided:`` lines
  of its recap written for the conversation as it is now (a stale recap
  counts none). **Opened / closed**: its open items opened, and closed
  (Done, No longer needed, or settled by their own conversation), in that
  month or year.
* **Rewritten only when its inputs change**: ``stamp`` is a hash of every
  input (the client's folders, each piece's id, time and file count, each
  recap, each item's state and times). A read whose inputs hash to the
  stored stamp rewrites nothing.
* **One lock**: :data:`ROLLUP_LOCK` is held around every read-then-write
  here AND around every removal of work that a roll-up may count
  (``WorkMap.forget``, a source that is gone: ``WorkMap._refresh``), which
  drop EVERY client's rows in their own write (:func:`drop_all`). So a
  forgotten folder's or a deleted chat's decisions never outlive it here.
* **Only a confirmed client**: a waiting name or one that became Not a
  client reads nothing, and its rows are removed (:func:`for_client`).
* **The owner's screen only**: nothing here is told to a model or sent
  anywhere (``GET /clients/{id}``'s ``rollups``).
* **Paced** (the master plan's pacing for roll-ups): :func:`rollup_loop`
  looks :data:`LOOP_FIRST_S` after start, then once a day, at most
  :data:`PASS_CLIENTS` clients a pass (sooner, :data:`LOOP_PACE_S`, while
  more wait), paused while a chat reply is written, off the event loop. A
  page read rebuilds that one client when its inputs changed since.

BLOCKING (SQLite). :func:`for_client` never raises: a read that fails says
so in words (:data:`UNREADABLE_WORDS`), never "nothing here".
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import delete as sa_delete
from sqlalchemy import or_
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from . import keys
from .index import covered
from .models import (
    CLIENT_CONFIRMED,
    OPEN_ITEM_OPEN,
    ROLLUP_CLIENT,
    ROLLUP_MONTH,
    ROLLUP_YEAR,
    WorkClient,
    WorkEntry,
    WorkForgotten,
    WorkOpenItem,
    WorkRollup,
)

log = logging.getLogger(__name__)

#: Held around every read-then-write of roll-ups and every removal of work
#: they count (see the module docstring).
ROLLUP_LOCK = threading.RLock()
#: Pieces of work counted for one client, at most (the newest).
ROWS_READ = 5000
#: Decided lines kept per month or year, at most (newest first).
DECIDED_KEPT = 8
#: Lines answered, at most.
MONTHS_SHOWN = 12
YEARS_SHOWN = 10
#: Clients looked at in one pass of the loop, at most.
PASS_CLIENTS = 20

UNREADABLE_WORDS = "The months and years could not be counted just now. Nothing was changed."
NOTHING_WORDS = "No earlier work on record in these folders yet."

_DECIDED = "Decided:"


def _zone() -> Any:
    """This PC's own zone (the block's; a test sets it there)."""
    from .block import _local_zone

    return _local_zone()


def _naive(value: Any) -> "datetime | None":
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _periods(value: Any) -> "tuple[str, str] | None":
    """("2025-03", "2025") for a time on record, on this PC's own calendar."""
    when = _naive(value)
    if when is None:
        return None
    try:
        local = when.replace(tzinfo=timezone.utc).astimezone(_zone())
    except (ValueError, OSError, OverflowError):  # pragma: no cover — a date the system cannot place
        local = when
    return f"{local.year:04d}-{local.month:02d}", f"{local.year:04d}"


def _inside_any(column: Any, root_keys: Iterable[str]) -> Any:
    conds = []
    for k in root_keys:
        prefix = k if k.endswith("/") else k + "/"
        conds += [
            column == k,
            column.startswith(prefix, autoescape=True),
            column.startswith(k + keys.WORKTREES_SUFFIX + "/", autoescape=True),
        ]
    return or_(*conds)


def _inputs(db: Any, cmap: Any, client_id: str) -> dict[str, Any]:
    """Everything one client's lines are counted from (see the module
    docstring), read in ``db``. RAISES."""
    from . import recap as _recap

    roots = sorted({str(r.key or keys.folder_key(r.folder)) for r in cmap.roots_of(client_id)} - {""})
    out: dict[str, Any] = {"roots": roots, "rows": [], "recaps": {}, "items": []}
    if not roots:
        return out
    gone = [str(k) for k in db.exec(select(WorkForgotten.folder_key)) if k]
    W = WorkEntry
    got = list(db.exec(
        select(W.id, W.folder, W.folder_key, W.updated_at, W.files_total)
        .where(_inside_any(W.folder_key, roots))
        .order_by(W.updated_at.desc(), W.id)  # type: ignore[attr-defined]
        .limit(ROWS_READ)
    ))
    rows = []
    for eid, folder, fkey, updated, files in got:
        home = keys.folder_key(keys.home_folder(str(folder or fkey or "")))
        if not home or any(covered(home, g) or covered(str(fkey or ""), g) for g in gone):
            continue
        root = cmap.client_of(home)
        if root is None or root.client_id != client_id:
            continue  # another client's own folder inside one of its folders
        rows.append({"id": str(eid), "updated": _naive(updated), "files": int(files or 0)})
    out["rows"] = rows
    ids = [r["id"] for r in rows]
    out["recaps"] = _recap.recaps_for(db, ids) if ids else {}
    items = []
    for i in range(0, len(ids), 400):
        for it in db.exec(select(WorkOpenItem).where(WorkOpenItem.entry_id.in_(ids[i : i + 400]))):  # type: ignore[attr-defined]
            items.append({"id": str(it.id), "status": str(it.status or ""), "opened": _naive(it.opened_at),
                          "closed": _naive(it.closed_at)})
    items.sort(key=lambda it: it["id"])
    out["items"] = items
    return out


def _stamp(inputs: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(inputs["roots"]).encode())
    for r in sorted(inputs["rows"], key=lambda r: r["id"]):
        h.update(f"r|{r['id']}|{r['updated']}|{r['files']}\n".encode())
    for eid in sorted(inputs["recaps"]):
        got = inputs["recaps"][eid]
        h.update(f"c|{eid}|{got.get('source_updated')}|{got.get('created_at')}|".encode())
        h.update(hashlib.sha256(str(got.get("text") or "").encode()).digest())
    for it in inputs["items"]:
        h.update(f"i|{it['id']}|{it['status']}|{it['opened']}|{it['closed']}\n".encode())
    return h.hexdigest()


def _derive(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """The lines (one per month and per year with anything to count)."""
    from . import recap as _recap

    acc: dict[tuple[str, str], dict[str, Any]] = {}

    def line(period: str, key: str) -> dict[str, Any]:
        return acc.setdefault((period, key), {"period": period, "period_key": key, "pieces": 0, "files": 0,
                                              "decisions": 0, "opened": 0, "closed": 0, "decided": []})

    newest_first = sorted(inputs["rows"], key=lambda r: (r["updated"] or datetime.min, r["id"]), reverse=True)
    for r in newest_first:
        at = _periods(r["updated"])
        if at is None:
            continue
        got = inputs["recaps"].get(r["id"])
        decided: list[str] = []
        if got and _recap.current_for(got, r["updated"]):
            for ln in got.get("lines") or []:
                text = " ".join(str(ln or "").split())
                if text.startswith(_DECIDED) and text[len(_DECIDED):].strip():
                    decided.append(keys.mask_line(text[len(_DECIDED):].strip()))
        for period, key in ((ROLLUP_MONTH, at[0]), (ROLLUP_YEAR, at[1])):
            ln = line(period, key)
            ln["pieces"] += 1
            ln["files"] += r["files"]
            ln["decisions"] += len(decided)
            for text in decided:
                if len(ln["decided"]) < DECIDED_KEPT:
                    ln["decided"].append({"text": text, "entry_id": r["id"]})
    for it in inputs["items"]:
        opened = _periods(it["opened"])
        if opened is not None:
            line(ROLLUP_MONTH, opened[0])["opened"] += 1
            line(ROLLUP_YEAR, opened[1])["opened"] += 1
        if it["status"] != OPEN_ITEM_OPEN and it["closed"] is not None:
            closed = _periods(it["closed"])
            if closed is not None:
                line(ROLLUP_MONTH, closed[0])["closed"] += 1
                line(ROLLUP_YEAR, closed[1])["closed"] += 1
    return list(acc.values())


def _rid(scope: str, key: str, period: str, period_key: str) -> str:
    return f"{scope}:{key}:{period}:{period_key}"


def drop_all(db: Any) -> None:
    """Remove EVERY client's lines, in the caller's write (work they may
    count left the record: a forgotten folder, a source that is gone). They
    are counted again at the next read or pass. The caller holds
    :data:`ROLLUP_LOCK`."""
    db.exec(sa_delete(WorkRollup).where(WorkRollup.scope == ROLLUP_CLIENT))  # type: ignore[arg-type]


def drop_client(db: Any, client_id: str) -> None:
    """Remove one client's lines, in the caller's write (it is no longer a
    confirmed client)."""
    db.exec(sa_delete(WorkRollup).where(WorkRollup.scope == ROLLUP_CLIENT,  # type: ignore[arg-type]
                                        WorkRollup.scope_key == client_id))


def refresh_client(engine: Any, cmap: Any, client_id: str) -> bool:
    """Count one confirmed client's lines again WHEN their inputs changed:
    the inputs, the stored stamp and the rewrite are read and written in ONE
    transaction under :data:`ROLLUP_LOCK`. True when the rows were
    rewritten. RAISES."""
    cid = str(client_id or "")
    with ROLLUP_LOCK:
        with session_scope(engine) as db:
            # Asked again in this transaction: a client declined since the
            # map was read keeps no lines.
            row = db.get(WorkClient, cid)
            if row is None or row.status != CLIENT_CONFIRMED:
                drop_client(db, cid)
                db.commit()
                return False
            inputs = _inputs(db, cmap, cid)
            stamp = _stamp(inputs)
            stored = {str(s or "") for s in db.exec(
                select(WorkRollup.stamp).where(WorkRollup.scope == ROLLUP_CLIENT, WorkRollup.scope_key == cid)
            )}
            if stored == {stamp}:
                return False
            drop_client(db, cid)
            now = utcnow()
            lines = _derive(inputs)
            if not lines:
                # Nothing to count: one marker row (no period) keeps the
                # stamp, so the next read rewrites nothing.
                lines = [{"period": "", "period_key": "", "pieces": 0, "files": 0, "decisions": 0,
                          "opened": 0, "closed": 0, "decided": []}]
            for ln in lines:
                db.add(WorkRollup(
                    id=_rid(ROLLUP_CLIENT, cid, ln["period"], ln["period_key"]), scope=ROLLUP_CLIENT,
                    scope_key=cid, period=ln["period"], period_key=ln["period_key"], pieces=ln["pieces"],
                    files=ln["files"], decisions=ln["decisions"], opened=ln["opened"], closed=ln["closed"],
                    decided_json=json.dumps(ln["decided"]), stamp=stamp, updated_at=now,
                ))
            db.commit()
            return True


def _view(r: WorkRollup) -> dict[str, Any]:
    try:
        decided = [d for d in json.loads(r.decided_json or "[]") if isinstance(d, dict)]
    except ValueError:
        decided = []
    return {
        "period": r.period, "key": r.period_key, "pieces": int(r.pieces or 0), "files": int(r.files or 0),
        "decisions": int(r.decisions or 0), "opened": int(r.opened or 0), "closed": int(r.closed or 0),
        "decided": [{"text": str(d.get("text") or ""), "entry_id": str(d.get("entry_id") or "")}
                    for d in decided if str(d.get("text") or "").strip()],
    }


def _nothing(*, unreadable: bool = False) -> dict[str, Any]:
    return {"months": [], "years": [], "unreadable": unreadable,
            "words": UNREADABLE_WORDS if unreadable else NOTHING_WORDS}


def for_client(platform: Any, client_id: str, status: str) -> "dict[str, Any] | None":
    """``GET /clients/{id}``'s ``rollups``: ``{months: [line], years: [line],
    unreadable, words}`` (each line ``{period, key, pieces, files, decisions,
    opened, closed, decided: [{text, entry_id}]}``, newest first, at most
    :data:`MONTHS_SHOWN` months and :data:`YEARS_SHOWN` years). None for a
    client that is not CONFIRMED (its rows are removed). Counted again first
    when the inputs changed (:func:`refresh_client`). Never raises."""
    from .clients import store as _store

    engine = getattr(platform, "engine", None)
    cid = str(client_id or "")
    if status != CLIENT_CONFIRMED:
        if engine is not None and cid:
            try:
                with ROLLUP_LOCK, session_scope(engine) as db:
                    drop_client(db, cid)
                    db.commit()
            except Exception:  # noqa: BLE001 — nothing is shown either way
                log.debug("by month and by year: a client's rows could not be removed", exc_info=True)
        return None
    try:
        if engine is None:
            raise RuntimeError("there is no record")
        cmap = _store.load_wall_map(engine)
        refresh_client(engine, cmap, cid)
        with session_scope(engine) as db:
            rows = list(db.exec(
                select(WorkRollup).where(WorkRollup.scope == ROLLUP_CLIENT, WorkRollup.scope_key == cid)
            ))
    except Exception:  # noqa: BLE001 — said, never "nothing here"
        log.info("by month and by year: a client's lines could not be counted", exc_info=True)
        return _nothing(unreadable=True)
    months = sorted((r for r in rows if r.period == ROLLUP_MONTH), key=lambda r: r.period_key, reverse=True)
    years = sorted((r for r in rows if r.period == ROLLUP_YEAR), key=lambda r: r.period_key, reverse=True)
    if not months and not years:
        return _nothing()
    return {"months": [_view(r) for r in months[:MONTHS_SHOWN]], "years": [_view(r) for r in years[:YEARS_SHOWN]],
            "unreadable": False, "words": ""}


def _has_local_and_shared(engine: Any, roots: list[str]) -> tuple[bool, bool]:
    """``(has_local_or_keep_home, has_shared)`` across ``roots`` in ``WorkEntry``."""
    if not roots:
        return False, False
    W = WorkEntry
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(W.local_only, W.keep_home)
            .where(_inside_any(W.folder_key, roots))
            .limit(ROWS_READ)
        ))
    has_local = any(bool(lo) or bool(kh) for lo, kh in rows)
    has_shared = any(not bool(lo) and not bool(kh) for lo, kh in rows)
    return has_local, has_shared


def _period_matches(period: str, period_key: str, after_p: "tuple[str, str] | None",
                    before_p: "tuple[str, str] | None") -> bool:
    if period == ROLLUP_MONTH:
        if after_p is not None and period_key < after_p[0]:
            return False
        if before_p is not None and period_key > before_p[0]:
            return False
        return True
    if period == ROLLUP_YEAR:
        if after_p is not None and period_key < after_p[1]:
            return False
        if before_p is not None and period_key > before_p[1]:
            return False
        return True
    return False


def summary_for_turn(
    platform: Any,
    *,
    turn: Any,
    client: str = "",
    folder: str = "",
    after: "datetime | None" = None,
    before: "datetime | None" = None,
    phone: bool = False,
    outside: bool = False,
    withhold: "bool | None" = None,
) -> list[dict[str, Any]]:
    """Already-computed monthly and yearly ``WorkRollup`` summaries for a
    ``work_history`` query, strictly gated behind the Client Wall
    (``wall.may_tell``), phone/outside rules, and Local only rules.

    Never rebuilds rollups, never raises (returns ``[]`` on refusal or error)."""
    if phone or outside or getattr(turn, "outside", False) or not getattr(turn, "ok", False):
        return []
    engine = getattr(platform, "engine", None)
    if engine is None:
        return []
    try:
        from . import block as _block
        from . import lookup as _lookup
        from .clients import names as _names
        from .clients import store as _store
        from .clients import wall

        cmap = _store.load_wall_map(engine)
        client_ids: list[str] = []
        if str(client or "").strip():
            said = f" {_names.signature(client)} "
            if not said.strip():
                return []
            matched = sorted(
                cid for cid, (_nm, sig, aliases) in (cmap.names or {}).items()
                if any(s and f" {s} " in said for s in (sig, *tuple(aliases or ())))
            )
            allowed = {str(i) for i in (getattr(turn, "named", None) or ())}
            if getattr(turn, "client", None) is not None:
                allowed.add(str(turn.client.client_id))
            if not matched or not set(matched) <= allowed:
                return []
            client_ids = matched
        else:
            target = str(folder or "").strip() or str(getattr(turn, "folder_key", "") or "")
            if not target:
                return []
            root = cmap.client_of(target)
            if root is None:
                return []
            client_ids = [str(root.client_id)]

        # Enforce wall.may_tell on every target client's confirmed roots.
        permitted: list[tuple[str, str, list[str]]] = []
        for cid in client_ids:
            roots = list(cmap.roots_of(cid))
            if not roots:
                continue
            if not all(wall.may_tell(turn, cmap, folder=r.folder or r.key) for r in roots):
                continue
            cname = str((cmap.names.get(cid) or (roots[0].name,))[0] or roots[0].name or "")
            rkeys = sorted({str(r.key or keys.folder_key(r.folder)) for r in roots} - {""})
            permitted.append((cid, cname, rkeys))
        if not permitted:
            return []

        withhold_local = _lookup.withhold_local_only() if withhold is None else bool(withhold)
        after_p = _periods(after) if isinstance(after, datetime) else None
        before_p = _periods(before) if isinstance(before, datetime) else None

        out: list[dict[str, Any]] = []
        for cid, cname, rkeys in permitted:
            hide_decided = False
            if withhold_local:
                has_local, has_shared = _has_local_and_shared(engine, rkeys)
                if has_local and not has_shared:
                    continue  # all work in this client's folders is Local only / kept home
                hide_decided = has_local
            with session_scope(engine) as db:
                rows = list(db.exec(
                    select(WorkRollup)
                    .where(
                        WorkRollup.scope == ROLLUP_CLIENT,
                        WorkRollup.scope_key == cid,
                        WorkRollup.period.in_([ROLLUP_MONTH, ROLLUP_YEAR]),  # type: ignore[attr-defined]
                    )
                ))
            years = sorted((r for r in rows if r.period == ROLLUP_YEAR), key=lambda r: r.period_key, reverse=True)
            months = sorted((r for r in rows if r.period == ROLLUP_MONTH), key=lambda r: r.period_key, reverse=True)
            picked = [r for r in years if _period_matches(r.period, r.period_key, after_p, before_p)][:YEARS_SHOWN]
            picked += [r for r in months if _period_matches(r.period, r.period_key, after_p, before_p)][:MONTHS_SHOWN]
            safe_client = _block._safe(cname) or cname
            for r in picked:
                v = _view(r)
                decided = []
                if not hide_decided:
                    for d in v["decided"]:
                        clean_d = _block._safe(d["text"])
                        if clean_d:
                            decided.append(clean_d)
                out.append({
                    "client_id": cid,
                    "client": safe_client,
                    "period": v["period"],
                    "key": v["key"],
                    "pieces": v["pieces"],
                    "files": v["files"],
                    "decisions": v["decisions"],
                    "opened": v["opened"],
                    "closed": v["closed"],
                    "decided": decided,
                })
        return out
    except Exception:  # noqa: BLE001 — fail closed, never break work_history
        log.debug("by month and by year: turn summary could not be read", exc_info=True)
        return []


# --------------------------------------------------------------------------- #
# the daily pass
# --------------------------------------------------------------------------- #
#: Where the next pass starts in the list of confirmed clients.
_NEXT = {"at": 0}


def one_pass(platform: Any, *, limit: int = PASS_CLIENTS,
             busy: "Callable[[], bool] | None" = None) -> dict[str, Any]:
    """Count at most ``limit`` confirmed clients again (each only when its
    inputs changed), and remove the lines of every client that is no longer
    confirmed. ``{"looked", "rebuilt", "more"}``. ``busy`` (default
    :func:`replying`) is asked again BEFORE EVERY client: while a reply is
    being written the pass stops there with ``more`` (the next pass starts
    at that client). BLOCKING; RAISES on a real fault."""
    from .clients import store as _store

    engine = getattr(platform, "engine", None)
    if engine is None:
        return {"looked": 0, "rebuilt": 0, "more": False}
    cmap = _store.load_wall_map(engine)
    ids = sorted({r.client_id for r in cmap.confirmed})
    with ROLLUP_LOCK, session_scope(engine) as db:
        kept = {str(k) for k in db.exec(select(WorkRollup.scope_key).where(WorkRollup.scope == ROLLUP_CLIENT))}
        for cid in kept - set(ids):
            drop_client(db, cid)
        db.commit()
    is_busy = busy or replying
    start = _NEXT["at"] if _NEXT["at"] < len(ids) else 0
    batch = ids[start : start + max(1, int(limit))]
    rebuilt = 0
    looked = 0
    for cid in batch:
        if is_busy():
            # A reply started mid-pass: stop here, go on at this client next.
            _NEXT["at"] = start + looked
            return {"looked": looked, "rebuilt": rebuilt, "more": True}
        looked += 1
        try:
            rebuilt += 1 if refresh_client(engine, cmap, cid) else 0
        except Exception:  # noqa: BLE001 — one client never stops the rest
            log.info("by month and by year: one client could not be counted", exc_info=True)
    _NEXT["at"] = start + looked
    more = _NEXT["at"] < len(ids)
    if not more:
        _NEXT["at"] = 0
    return {"looked": looked, "rebuilt": rebuilt, "more": more}


#: First look after start (never competes with boot).
LOOP_FIRST_S = 300.0
#: Between passes while clients still wait.
LOOP_PACE_S = 60.0
#: Between passes with nothing waiting: once a day.
LOOP_IDLE_S = 86400.0
#: The wait is cut into steps this long.
LOOP_STEP_S = 60.0


def replying() -> bool:
    """Is a chat reply being written right now? (The pass waits.)"""
    try:
        from ..core.turns import CHAT_INFLIGHT

        return CHAT_INFLIGHT.count() > 0
    except Exception:  # noqa: BLE001 — cannot tell: wait
        return True


async def rollup_loop(
    d: Any,
    tick: Callable[[bool, "BaseException | None"], None],
    *,
    sleep: "Callable[[float], Any] | None" = None,
    first_s: float = LOOP_FIRST_S,
    pace_s: float = LOOP_PACE_S,
    idle_s: float = LOOP_IDLE_S,
    step_s: float = LOOP_STEP_S,
    busy: "Callable[[], bool] | None" = None,
) -> None:
    """The daily pass (see the module docstring): ``first_s`` after start,
    then ``pace_s`` while clients wait, else ``idle_s``. A pass due while a
    chat reply is written waits ``pace_s``, and a pass asks again before
    every client (``one_pass``'s ``busy``). Off the loop
    (``asyncio.to_thread``); a fault is reported on its health row and the
    loop goes on. Never raises (but cancellation)."""
    import asyncio

    nap = sleep or asyncio.sleep
    is_busy = busy or replying
    await nap(first_s)
    while True:
        wait_s = idle_s
        try:
            if is_busy():
                wait_s = pace_s
            else:
                got = await asyncio.to_thread(one_pass, d.platform, busy=is_busy)
                tick(True, None)
                if got.get("more"):
                    wait_s = pace_s
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — never kills the daemon
            log.warning("by month and by year: a pass failed", exc_info=True)
            tick(False, exc)
        waited = 0.0
        while waited < wait_s:
            step = min(step_s, wait_s - waited)
            await nap(step)
            waited += step


__all__ = [
    "DECIDED_KEPT", "LOOP_FIRST_S", "LOOP_IDLE_S", "LOOP_PACE_S", "MONTHS_SHOWN", "NOTHING_WORDS",
    "PASS_CLIENTS", "ROLLUP_LOCK", "ROWS_READ", "UNREADABLE_WORDS", "YEARS_SHOWN", "drop_all", "drop_client", "for_client",
    "one_pass", "refresh_client", "rollup_loop", "summary_for_turn",
]
