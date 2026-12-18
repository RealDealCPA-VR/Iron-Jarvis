"""It learns where things go (idea 31, phase 31-c).

"The second time, bank statements go where you put the first ones without
being asked." A sorting plan (a scanned pile, 31-a, or a messy folder, 31-b)
proposes for each document the folder an EARLIER sort put the same kind of
document from the same sender in, and a client's own folder for a document
that names that client.

WHERE IT LEARNS FROM: the Undo journal, nothing else. ``stack_apply`` (a
scan's documents written) and ``files_move`` (a folder's files moved) write a
``placed`` list into their own journal row, one entry per document they put
somewhere: ``{"key", "folder", "local_only"}``, where ``key`` is
:func:`place_key` (the document's kind and sender, folded) and ``folder`` the
ABSOLUTE folder it really went to (the user's edits on the card included).
:func:`learned_places` reads the newest rows (``LEARN_ROWS``) of those two
tools whose call succeeded and was NOT undone (an Undo un-teaches), newest
first. No new table: forgetting a sort is undoing it.

WHEN A LEARNED FOLDER IS USED, BY CODE (:func:`place_for`), never by the
model:

* the same kind AND the same sender, both named (a kind alone, "bank
  statement", is not enough: two banks' statements go to two places);
* the folder still exists on disk, as a folder (a folder the user removed or
  turned into something else is never made again from memory);
* it is inside the folder the plan writes in (a scan's: the chat's folder; a
  folder's plan: the folder being sorted), at most ``FOLDER_DEPTH_MAX``
  folders down, and spelled the way the plan's own cleaner would leave it (a
  folder the cleaner would rename is never quietly changed into another);
* placements made in Local only work are used only by a Local only plan;
* THE CLIENT WALL: a learned folder inside a client's folder (a confirmed
  client's, a waiting name's home, or a folder under a Clients-type folder) is
  used only when the folder being sorted is inside that same client's folder,
  or the document's own words name that confirmed client. A statement from
  the same bank for ANOTHER client never goes to the first client's folder.

A CLIENT'S FOLDER (:func:`client_folder_for`): with no learned place, a
document whose own words name exactly ONE confirmed client whose folder
(``WorkClientFolder``) is inside the folder being sorted goes under that
client's folder ("Clients/Hartley/Bank statements"), unless the folder being
sorted is already some client's, or the plan's cleaner would spell the
client's folder another way (it would write into a new look-alike folder).
Kinds and senders are read as words in any script. If the client tables cannot be read, no
client folder is proposed and no learned folder is used at all (fail closed:
who owns a folder is not known).

Everything here is BLOCKING (a database read, a few ``stat`` calls): callers
hop to a worker thread.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterable

log = logging.getLogger(__name__)

#: The tools whose journal rows say where documents were put.
PLACING_TOOLS = ("stack_apply", "files_move")
#: How many of the newest such rows are read (each holds up to a few hundred
#: placements). Bounded: an old sort teaches nothing a newer one did not.
LEARN_ROWS = 400
#: The most placements one row keeps.
PLACED_MAX = 500
#: The most characters of a document's words read for a client's name.
NAME_TEXT_MAX = 4000

#: How a row's reason says it, for a folder's plan (the card shows it).
LEARNED_REASON = "Where the last one of this kind from this sender went."
CLIENT_REASON = "In {client} folder, since it names them."

_COMPANY_WORDS = frozenset({
    "inc", "llc", "ltd", "plc", "co", "corp", "corporation", "company", "limited", "gmbh", "ag",
    "sa", "bv", "nv", "pty", "lp", "llp", "pllc", "pc", "the",
})
#: A word in any script (letters and digits, never "_"), as the client map's
#: own names are read (``workmap/clients/names``): a sender written in
#: Cyrillic, Greek, Japanese or with accents is learned like any other.
_TOKEN_RX = re.compile(r"[^\W_]+")


def _tokens(text: Any) -> "list[str]":
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _TOKEN_RX.findall(folded[:200])


def _fold(token: str) -> str:
    # "statements" and "statement" are one kind; "glass" stays "glass".
    if len(token) >= 4 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def kind_key(kind: Any) -> str:
    return " ".join(_fold(t) for t in _tokens(kind))[:60]


def sender_key(sender: Any) -> str:
    return " ".join(_fold(t) for t in _tokens(sender) if t not in _COMPANY_WORDS)[:80]


def place_key(kind: Any, sender: Any) -> str:
    """``"bank statement|northwind bank"``: a document's kind and sender,
    folded (case, plurals, "Ltd"/"Inc" and punctuation do not count). ""
    when either is missing: nothing is learned or looked up without both."""
    k, s = kind_key(kind), sender_key(sender)
    return f"{k}|{s}" if k and s else ""


def placed_entry(kind: Any, sender: Any, folder: "str | Path", *, local_only: bool) -> "dict[str, Any] | None":
    """One ``placed`` entry for a journal row, or None when the document has
    no kind and sender to learn by."""
    key = place_key(kind, sender)
    if not key or not str(folder or "").strip():
        return None
    return {"key": key, "folder": str(folder), "local_only": local_only is True}


# --------------------------------------------------------------------------- #
# reading what was learned
# --------------------------------------------------------------------------- #
def learned_places(engine: Any, *, local_only: bool, limit: int = LEARN_ROWS) -> "dict[str, list[str]]":
    """``{key: [absolute folder, …]}``, newest first, from the journal rows of
    :data:`PLACING_TOOLS` whose call succeeded, was not undone, and was not a
    rehearsal. A placement made in Local only work is skipped unless
    ``local_only`` (the plan being made is Local only). ``{}`` when the
    journal cannot be read. BLOCKING."""
    if engine is None:
        return {}
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ToolInvocation, UndoJournal

        with session_scope(engine) as db:
            rows = db.exec(
                select(UndoJournal.pre_inline)
                .join(ToolInvocation, ToolInvocation.id == UndoJournal.action_id)  # type: ignore[arg-type]
                .where(UndoJournal.tool.in_(PLACING_TOOLS))  # type: ignore[attr-defined]
                .where(UndoJournal.applied_at.is_(None))  # type: ignore[union-attr]
                .where(ToolInvocation.ok == True)  # noqa: E712
                .where(ToolInvocation.undone_at.is_(None))  # type: ignore[union-attr]
                .where(ToolInvocation.rehearsed == False)  # noqa: E712
                .order_by(UndoJournal.created_at.desc())  # type: ignore[attr-defined]
                .limit(max(1, int(limit)))
            ).all()
    except Exception:  # noqa: BLE001 — a journal that cannot be read teaches nothing
        log.warning("sort memory: the journal could not be read", exc_info=True)
        return {}
    out: dict[str, list[str]] = {}
    for raw in rows:
        try:
            meta = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        placed = meta.get("placed") if isinstance(meta, dict) else None
        if not isinstance(placed, list):
            continue
        for entry in placed[:PLACED_MAX]:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "")
            folder = str(entry.get("folder") or "")
            if not key or not folder:
                continue
            if entry.get("local_only") is True and not local_only:
                continue
            seen = out.setdefault(key, [])
            if folder not in seen and len(seen) < 20:
                seen.append(folder)
    return out


# --------------------------------------------------------------------------- #
# the client wall
# --------------------------------------------------------------------------- #
class Clients:
    """The client map read once per plan (``workmap.clients.store.load_map``),
    with the questions this module asks. ``ok`` False: the tables could not
    be read, so nothing client-related is proposed and every folder that may
    be a client's is treated as one we cannot place into."""

    def __init__(self, engine: Any) -> None:
        from ..workmap.clients.store import EMPTY_MAP

        self.ok = True
        self.cmap = EMPTY_MAP
        try:
            from ..workmap.clients.store import load_map

            self.cmap = load_map(engine)
        except Exception:  # noqa: BLE001 — fail closed
            self.ok = False

    #: An owner that could not be read: never the same as any other.
    UNKNOWN = "?"

    def owner(self, folder: "str | Path") -> "str | None":
        """``client:<id>``, ``waiting:<id>``, ``folder:<key>``, None for
        nobody's, :data:`UNKNOWN` when it could not be read."""
        try:
            from ..workmap.clients.real import real_map
            from ..workmap.clients.wall import _owner_of_folder  # noqa: PLC2701 — the wall's one owner rule

            # H-37 review round 4: whose a folder is, against the client list
            # where it really is (a client added by a junction or a short
            # name owns its real folder too); ``self.cmap`` stays as written
            # for the folders a file is placed in (:func:`client_folder_for`).
            return _owner_of_folder(real_map(self.cmap), str(folder))[0]
        except Exception:  # noqa: BLE001 — unsure: owned by someone unknown
            return self.UNKNOWN

    def named(self, text: Any) -> "frozenset[str]":
        """The CONFIRMED clients (ids) the words name."""
        if not self.ok:
            return frozenset()
        try:
            from ..workmap.clients import names

            table = self.cmap.names
            got = names.named_in(str(text or "")[:NAME_TEXT_MAX], table)
            return frozenset(i for i in got if i in table)
        except Exception:  # noqa: BLE001 — a name that cannot be read names nobody
            return frozenset()

    def may_place(self, folder: "str | Path", base: "str | Path", text: Any) -> bool:
        """May a document go to ``folder`` when the plan writes in ``base``?
        Yes when nobody owns ``folder``; when ``base`` is inside the same
        owner's folder; or when the document's words name that confirmed
        client. With the tables unreadable no learned folder is used at all
        (fail closed: who owns a folder is not known)."""
        if not self.ok:
            return False
        owner = self.owner(folder)
        if owner is None:
            return True
        if owner == self.UNKNOWN:
            return False
        if self.owner(base) == owner:
            return True
        if owner.startswith("client:"):
            return owner.split(":", 1)[1] in self.named(text)
        return False


# --------------------------------------------------------------------------- #
# using a learned folder
# --------------------------------------------------------------------------- #
def rel_inside(folder: "str | Path", base: "str | Path", *, depth_max: int) -> "str | None":
    """``folder`` relative to ``base`` as ``a/b`` (the disk's own spelling of
    each part), "" for ``base`` itself, None when it is outside ``base`` (as
    the disk reads names, ``core/pathcase.within``) or deeper than
    ``depth_max``. Pure."""
    from ..core import pathcase

    try:
        f, b = Path(str(folder)), Path(str(base))
        if not (f.is_absolute() and b.is_absolute()) or not pathcase.within(f, b):
            return None
    except (TypeError, ValueError):
        return None
    parts = f.parts[len(b.parts):]
    if len(parts) > depth_max or any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def _is_plain_folder(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return False
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction and isjunction(path):
            return False
        return path.is_dir()
    except OSError:
        return False


def place_for(
    key: str, places: "dict[str, list[str]]", base: "str | Path", *, text: Any, clients: "Clients | None",
    clean: Callable[[str], str], depth_max: int,
) -> "str | None":
    """The folder (relative to ``base``) the newest earlier sort put a
    document of this ``key`` in, when every rule in the module's docstring
    holds; else None. ``clean``: the plan's own folder cleaner (a learned
    folder it would change is not used). BLOCKING (``stat``)."""
    if not key:
        return None
    for folder in places.get(key) or ():
        rel = rel_inside(folder, base, depth_max=depth_max)
        if rel is None:
            continue
        if rel and clean(rel) != rel:
            continue
        if not _is_plain_folder(Path(folder)):
            continue
        if clients is not None and not clients.may_place(folder, base, text):
            continue
        return rel
    return None


def client_folder_for(
    text: Any, base: "str | Path", clients: "Clients | None", *, depth_max: int,
    clean: Callable[[str], str],
) -> "tuple[str, str] | None":
    """``(folder relative to base, client name)`` when the words name exactly
    ONE confirmed client with exactly one folder strictly inside ``base``,
    and ``base`` is nobody's folder already; else None. ``clean``: the
    plan's own folder cleaner; a client's folder it would spell another way
    is never used (the plan would write into a NEW look-alike folder, as
    :func:`place_for` refuses too). BLOCKING (``stat``)."""
    if clients is None or not clients.ok:
        return None
    ids = clients.named(text)
    if len(ids) != 1:
        return None
    if clients.owner(base) is not None:
        return None
    (cid,) = tuple(ids)
    inside: list[tuple[str, str]] = []
    for root in clients.cmap.roots_of(cid):
        rel = rel_inside(root.folder, base, depth_max=depth_max)
        if rel and _is_plain_folder(Path(str(root.folder))):
            inside.append((rel, root.name))
    if len(inside) != 1 or clean(inside[0][0]) != inside[0][0]:
        return None
    return inside[0]


def under(client_rel: str, folder: str, *, clean: Callable[[str], str], depth_max: int) -> str:
    """The plan's ``folder`` put under a client's folder, as long as it fits
    in ``depth_max`` folders and the cleaner leaves the client's part as it
    is; else the client's folder itself."""
    if not folder:
        return client_rel
    joined = f"{client_rel}/{folder}"
    if len(joined.split("/")) > depth_max:
        return client_rel
    out = clean(joined)
    if not out or not out.startswith(client_rel + "/"):
        return client_rel
    return out


def possessive(name: str) -> str:
    try:
        from ..workmap.clients.names import possessive as _possessive

        return _possessive(name)
    except Exception:  # noqa: BLE001
        return f"{name}'s"


# --------------------------------------------------------------------------- #
# a scan's documents (31-a)
# --------------------------------------------------------------------------- #
def doc_text(doc: "dict[str, Any]", page_text: "dict[int, str]") -> str:
    """What a document says, for a client's name: its sender, its title and
    the words of its first two pages (bounded)."""
    pages = " ".join(page_text.get(n, "") for n in (doc.get("pages") or [])[:2])
    return " ".join(str(x) for x in (doc.get("sender"), doc.get("title"), pages) if x)[:NAME_TEXT_MAX]


def apply_to_documents(
    docs: "list[dict[str, Any]]", page_text: "dict[int, str]", *, places: "dict[str, list[str]]",
    base: "str | Path", clients: "Clients | None",
) -> int:
    """Each document's folder becomes its learned folder, else its client's
    folder (the plan's names made unique again). Marks ``learned`` on the
    document ("place" or "client"). Returns how many changed. BLOCKING."""
    from . import stack as S

    changed = 0
    for doc in docs:
        if doc.get("unsure"):
            continue  # "Not sure" pages are never filed from memory
        text = doc_text(doc, page_text)
        key = place_key(doc.get("kind"), doc.get("sender"))
        rel = place_for(key, places, base, text=text, clients=clients, clean=S.clean_folder,
                        depth_max=S.FOLDER_DEPTH_MAX)
        how = "place" if rel is not None else ""
        if rel is None:
            found = client_folder_for(text, base, clients, depth_max=S.FOLDER_DEPTH_MAX, clean=S.clean_folder)
            if found is not None:
                rel = under(found[0], str(doc.get("folder") or ""), clean=S.clean_folder,
                            depth_max=S.FOLDER_DEPTH_MAX)
                how = "client"
        if rel is None:
            continue
        if rel != doc.get("folder"):
            changed += 1
        doc["folder"] = rel
        doc["learned"] = how
    if changed:
        S._unique_names(docs)  # noqa: SLF001 — the plan's one naming rule
    return changed


# --------------------------------------------------------------------------- #
# a folder's files (31-b)
# --------------------------------------------------------------------------- #
def apply_to_answer(
    answer: "dict[int, dict[str, Any]]", texts: "dict[int, str]", *, places: "dict[str, list[str]]",
    base: "str | Path", clients: "Clients | None",
) -> int:
    """For each file the model named a kind and a sender for, its folder in
    the answer becomes the learned folder, else its client's folder; the
    safety step (``folder_sort.safe_rows``) then checks it like any other.
    ``texts``: each file's first words by its number. Returns how many
    changed. BLOCKING."""
    from . import folder_sort as F
    from . import stack as S

    changed = 0
    for n, raw in answer.items():
        if not isinstance(raw, dict) or raw.get("stay"):
            continue  # a file the model left where it is is never moved from memory
        text = " ".join(str(x) for x in (raw.get("sender"), raw.get("name"), texts.get(n, "")) if x)
        key = place_key(raw.get("kind"), raw.get("sender"))
        rel = place_for(key, places, base, text=text, clients=clients, clean=F.clean_folder,
                        depth_max=S.FOLDER_DEPTH_MAX)
        if rel is not None:
            reason = LEARNED_REASON
        else:
            found = client_folder_for(text, base, clients, depth_max=S.FOLDER_DEPTH_MAX, clean=F.clean_folder)
            if found is None:
                continue
            rel = under(found[0], F.clean_folder(raw.get("folder")), clean=F.clean_folder,
                        depth_max=S.FOLDER_DEPTH_MAX)
            reason = CLIENT_REASON.format(client=possessive(found[1]))
        if rel != F.clean_folder(raw.get("folder")):
            changed += 1
        raw["folder"] = rel
        raw["reason"] = reason
        raw["learned"] = True
    return changed


#: H-33 (31-c's validator): a rule's run moved a file into a client's folder.
WALLED_REASON = (
    "Its new place is inside a client's folder, and nothing in the file names that client, so it stays "
    "where it is."
)


def wall_rows(rows: "list[dict[str, Any]]", entries: "Iterable[Any]", *, base: "str | Path",
              clients: "Clients | None") -> int:
    """H-33 (31-c's validator): in a sorting rule's run (nobody reads its
    card before the files move) EVERY row's new folder passes the client
    wall (:meth:`Clients.may_place`), not only a remembered one: a folder
    the planning model wrote inside a client's folder is used only when the
    folder sorted is that client's, or the FILE's own words (its name and
    its first words, never the model's) name that confirmed client. A row
    the wall stops stays where it is and says why; client tables that
    cannot be read stop every move into a folder (fail closed). Returns how
    many it stopped. BLOCKING (the owner reads)."""
    if clients is None:
        return 0
    texts = {str(getattr(e, "rel", "")): str(getattr(getattr(e, "head", None), "text", "") or "")
             for e in entries or ()}
    stopped = 0
    for row in rows:
        src, dst = str(row.get("from") or ""), str(row.get("to") or "")
        if row.get("trash") or not dst or dst == src:
            continue
        parts = [p for p in dst.replace("\\", "/").split("/") if p][:-1]
        folder = Path(str(base)).joinpath(*parts)
        name = src.replace("\\", "/").rsplit("/", 1)[-1]
        text = " ".join(x for x in (name, texts.get(src, "")) if x)
        if clients.may_place(folder, base, text):
            continue
        row["to"] = src
        row["reason"] = WALLED_REASON
        row.pop("learned", None)
        stopped += 1
    return stopped


def entries_texts(entries: "Iterable[Any]") -> "dict[int, str]":
    return {i: str(getattr(getattr(e, "head", None), "text", "") or "")
            for i, e in enumerate(entries, start=1)}


__all__ = [
    "CLIENT_REASON", "Clients", "LEARNED_REASON", "LEARN_ROWS", "PLACING_TOOLS", "WALLED_REASON", "apply_to_answer",
    "apply_to_documents", "client_folder_for", "learned_places", "place_for", "place_key", "placed_entry",
    "rel_inside", "wall_rows",
]
