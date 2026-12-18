"""Where things stand (next leaps 04-c; build-out plan R3.37, idea 04 "Pick up
where you left off"; ``docs/next-leaps/01-comes-to-you-and-scroll-back.md``).

A client's page opens with "Where things stand": for each folder of the
client holding earlier work, the last piece of work there and every open item
there, with Continue per folder. A Project's Activity shows the open items of
its folder the same way (no Continue: a chat in a project is told the
project's own recent activity, not the folder's card).

THE OWNER'S OWN SCREEN, NOTHING ELSE. What this module answers is drawn on a
page and never told to a model: the work block (``workmap/block``), the client
block (``clients/block``), the project's recent activity lines
(``projects/recent_activity.recent_lines``), every chat tool and both chat
lanes are unchanged, and no prompt seam imports this module (a test reads
them). Continue on the page opens the new-chat door 03-a built
(``motivation/notices.CHAT_DOOR``, ``/chat?new=1&folder=``) and that chat's
own card sends the one fixed sentence written in code
(``block.CONTINUE_SENTENCE``, D-04.1); nothing here writes a word a chat
sends.

Each folder is EXACTLY the card a new chat in that folder reads
(``pickup.pick_up``): the same reader, the same wall (a turn in that folder,
whose words name no one), each source asked again (deleted, archived or
forgotten work left out), every line masked and scanned, every open item of
exactly that folder, however old. ``local=True``: this is the owner's own
screen on this PC, so the owner's Local only work is shown here too, as the
client's page already lists it.

THE CLIENT'S CONFIRMED FOLDERS ONLY (:func:`for_client`): a client that is
not confirmed (a name still waiting for a yes, or one that became Not a
client) reads nothing at all. A folder counts only when THE ONE RESOLVER the
wall uses (``clients.store.load_map``, ``ClientMap.client_of``) gives it to
that client: a folder inside it that is another client's own folder is left
out, and a client map that cannot be read shows nothing and says so (fail
closed). Each folder's card is then read behind that folder's own wall
(owner = this client), so no other client's work or open item ever appears.

A FORGOTTEN FOLDER STAYS FORGOTTEN: a folder that is forgotten, or inside one,
is never read (and its work has already left the record).

A FAILED READ SAYS SO: a folder whose card cannot be read is listed with
``unreadable`` and its words, never left out as "nothing here"; when the
folders themselves cannot be listed the whole answer is ``unreadable`` with
its words.

Read when the page is opened (``GET /clients/{id}``,
``GET /projects/{id}/open-items``), never polled. BLOCKING (SQLite): the
routes are plain ``def``\\ s, so it runs off the event loop. Like every reader
of the record (the card's own ``GET /work-record/pick-up``), reading a
folder's card brings the record up to date (throttled, bounded) and carries
kept recaps into open items; it writes nothing of a client's.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import quote

from sqlalchemy import func, or_
from sqlmodel import select

from ..core.db import session_scope
from . import keys
from . import pickup as _pickup
from .index import covered
from .models import OPEN_ITEM_OPEN, WorkEntry, WorkForgotten, WorkOpenItem

log = logging.getLogger(__name__)

#: Folders whose card is read, at most (folders with open items first); the
#: rest are counted in ``more``.
FOLDERS_READ = 8
#: Folders with earlier work listed from the record, at most (a bounded read).
FOLDERS_LISTED = 400

UNREADABLE_WORDS = "Where things stand could not be read just now. Nothing was changed."
FOLDER_UNREADABLE_WORDS = "This folder's earlier work could not be read just now."
NOTHING_WORDS = "No earlier work on record in these folders yet."


class Unreadable(RuntimeError):
    """The folders holding earlier work could not be listed."""


def chat_door(folder: str) -> str:
    """The new-chat door for ``folder``: 03-a's own (``motivation/notices.
    CHAT_DOOR`` + the folder URL-quoted, as ``notices.door_for`` builds it).
    The chat page sets the folder and sends nothing by itself."""
    from ..motivation.notices import CHAT_DOOR

    place = str(folder or "").strip()
    return CHAT_DOOR + quote(place, safe="") if place else ""


def _home_key(folder: Any) -> str:
    return keys.folder_key(keys.home_folder(str(folder or "").strip()))


def _inside_any(column: Any, root_keys: Iterable[str]) -> Any:
    conds = []
    for k in root_keys:
        prefix = k if k.endswith("/") else k + "/"
        conds += [
            column == k,
            column.startswith(prefix, autoescape=True),
            # A coding session's own copies of a repository belong to it.
            column.startswith(k + keys.WORKTREES_SUFFIX + "/", autoescape=True),
        ]
    return or_(*conds)


def _label(folder: str) -> str:
    """``parent › name`` (never a whole path), as the client's page names a
    folder."""
    from .clients.page import label

    return label(folder) or keys.folder_name(folder) or folder


def _nothing(*, unreadable: bool = False) -> dict[str, Any]:
    return {
        "folders": [], "more": 0, "open_count": 0, "unreadable": unreadable,
        "words": UNREADABLE_WORDS if unreadable else NOTHING_WORDS,
    }


def unreadable() -> dict[str, Any]:
    """The answer when what holds the folders could not be read (said in
    words, never "nothing here")."""
    return _nothing(unreadable=True)


def _work_folders(engine: Any, root_keys: list[str]) -> list[dict[str, Any]]:
    """Every folder holding work on record at or under ``root_keys`` (a
    coding session's own copy counted as its repository), newest work first,
    each with ``open`` = how many open items the store holds for it (a hint
    for which cards to read first; the card decides what is shown). A
    forgotten folder, or one inside it, is never listed. RAISES."""
    from . import open_items as _items

    try:
        # Recaps kept before open items existed are carried first, as every
        # reader of the items does, so the count below is the store's own.
        _items.backfill(engine)
    except Exception:  # noqa: BLE001 — the items already carried are still counted
        log.debug("where things stand: the backfill could not run", exc_info=True)
    W = WorkEntry
    with session_scope(engine) as db:
        gone = [str(k) for k in db.exec(select(WorkForgotten.folder_key)) if k]
        rows = list(db.exec(
            select(W.folder_key, func.min(W.folder), func.max(W.updated_at))
            .where(_inside_any(W.folder_key, root_keys))
            .group_by(W.folder_key)
            .order_by(func.max(W.updated_at).desc(), W.folder_key)
            .limit(FOLDERS_LISTED)
        ))
        found: dict[str, dict[str, Any]] = {}
        for key, folder, last in rows:
            home = keys.home_folder(str(folder or key or ""))
            hk = _home_key(home)
            if not hk or any(covered(hk, g) or covered(str(key or ""), g) for g in gone):
                continue
            if not any(keys.inside(hk, r) for r in root_keys):
                continue  # a copy of a repository outside the roots
            when = _when(last)
            got = found.get(hk)
            if got is None:
                found[hk] = {"key": hk, "folder": home, "last": when, "open": 0}
            elif when is not None and (got["last"] is None or when > got["last"]):
                got["last"] = when
        # Every folder holding an open item counts, however old its work (it
        # may be past the newest FOLDERS_LISTED above). Items are keyed by
        # their home folder already.
        for fk, folder, n in db.exec(
            select(WorkOpenItem.folder_key, func.min(WorkOpenItem.folder), func.count())
            .where(_inside_any(WorkOpenItem.folder_key, root_keys))
            .where(WorkOpenItem.status == OPEN_ITEM_OPEN)
            .group_by(WorkOpenItem.folder_key)
        ):
            k = str(fk or "")
            if not k or any(covered(k, g) for g in gone) or not any(keys.inside(k, r) for r in root_keys):
                continue
            got = found.setdefault(k, {"key": k, "folder": str(folder or k), "last": None, "open": 0})
            got["open"] = int(n or 0)
    return sorted(found.values(), key=lambda f: (f["last"] or datetime.min, f["key"]), reverse=True)


def _when(value: Any) -> "datetime | None":
    """A time from the record as a naive UTC datetime (SQLite may answer an
    aggregate as text)."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _last(card: dict[str, Any]) -> "dict[str, Any] | None":
    last = card.get("last")
    if not isinstance(last, dict):
        return None
    return {k: last.get(k) for k in ("id", "kind", "title", "at", "link", "outcome")}


def _item(it: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": it.get("id"), "text": it.get("text"), "entry_id": it.get("entry_id"),
        "title": it.get("title"), "link": it.get("link"), "at": it.get("at"),
        "maybe_done": bool(it.get("maybe_done")),
    }


def _read(platform: Any, folders: list[dict[str, Any]], now: "datetime | None") -> dict[str, Any]:
    """The cards of ``folders`` (as :func:`_work_folders` lists them): those
    with open items first, then the newest, :data:`FOLDERS_READ` at most;
    shown newest work first."""
    if not folders:
        return _nothing()
    first = [f for f in folders if f["open"] > 0] + [f for f in folders if f["open"] <= 0]
    chosen = {f["key"] for f in first[:FOLDERS_READ]}
    shown: list[dict[str, Any]] = []
    total_open = 0
    for f in folders:
        if f["key"] not in chosen:
            continue
        place = f["folder"]
        base = {"folder": place, "name": keys.folder_name(place) or place, "label": _label(place),
                "door": chat_door(place)}
        try:
            card = _pickup.pick_up(platform, place, now, local=True)
        except Exception:  # noqa: BLE001 — said, never "nothing here"
            log.info("where things stand: a folder's card could not be read", exc_info=True)
            shown.append({**base, "last": None, "open": [], "open_count": 0, "unreadable": True,
                          "words": FOLDER_UNREADABLE_WORDS})
            continue
        last = _last(card)
        items = [_item(it) for it in card.get("open") or [] if isinstance(it, dict)]
        if last is None and not items:
            continue  # nothing this folder's card would show (archived, deleted, flagged)
        total_open += len(items)
        shown.append({**base, "last": last, "open": items, "open_count": len(items), "unreadable": False,
                      "words": ""})
    return {
        "folders": shown,
        "more": max(0, len(folders) - len(chosen)),
        "open_count": total_open,
        "unreadable": False,
        "words": "" if shown else NOTHING_WORDS,
    }


def under(platform: Any, roots: Iterable[str], *, now: "datetime | None" = None) -> dict[str, Any]:
    """Where things stand in ``roots`` and the folders under them (a
    Project's folder): ``{folders: [{folder, name, label, door, last, open:
    [{id, text, entry_id, title, link, at, maybe_done}], open_count,
    unreadable, words}], more, open_count, unreadable, words}``. Never
    raises: a failed read is ``unreadable`` with its words."""
    root_keys = list(dict.fromkeys(k for k in (_home_key(r) for r in roots or ()) if k))
    if not root_keys:
        return _nothing()
    engine = getattr(platform, "engine", None)
    try:
        if engine is None:
            raise Unreadable("there is no record")
        folders = _work_folders(engine, root_keys)
    except Exception:  # noqa: BLE001 — said, never "nothing here"
        log.info("where things stand: the folders could not be listed", exc_info=True)
        return _nothing(unreadable=True)
    return _read(platform, folders, now)


def for_client(platform: Any, client_id: str, status: str, folders: Iterable[str], *,
               now: "datetime | None" = None) -> "dict[str, Any] | None":
    """Where things stand for one client (``GET /clients/{id}``'s
    ``where_things_stand``). None for a client that is not CONFIRMED (a
    name still waiting for a yes, or one that became Not a client): it shows
    nothing and nothing is read. ``folders``: the client's own folders as
    the page lists them (forgotten ones are left out here too). Only folders
    the ONE resolver gives to this client count. Never raises."""
    from .clients import ClientsUnreadable
    from .clients import store as _store
    from .models import CLIENT_CONFIRMED

    if status != CLIENT_CONFIRMED:
        return None
    engine = getattr(platform, "engine", None)
    root_keys = list(dict.fromkeys(k for k in (_home_key(f) for f in folders or ()) if k))
    if not root_keys:
        return _nothing()
    try:
        if engine is None:
            raise ClientsUnreadable()
        # The resolver first: a map that cannot be read shows nothing.
        cmap = _store.load_wall_map(engine)
        listed = _work_folders(engine, root_keys)
    except Exception:  # noqa: BLE001 — fail closed: nothing shown, said in words
        log.info("where things stand: the client's folders could not be read", exc_info=True)
        return _nothing(unreadable=True)
    # Only a folder the resolver gives to THIS client: one inside its folder
    # that is another client's own folder is never read here.
    mine = []
    for f in listed:
        root = cmap.client_of(f["key"])
        if root is not None and root.client_id == client_id:
            mine.append(f)
    return _read(platform, mine, now)


__all__ = [
    "FOLDERS_READ", "FOLDER_UNREADABLE_WORDS", "NOTHING_WORDS", "UNREADABLE_WORDS", "Unreadable",
    "chat_door", "for_client", "under", "unreadable",
]
