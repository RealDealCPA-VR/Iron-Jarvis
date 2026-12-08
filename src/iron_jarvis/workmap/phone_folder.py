"""THE PHONE CAN STAND IN A FOLDER (next leaps 14-d; build-out plan R4.25,
idea 14 "Every worker starts with the full story"; decision D-13.2).

A message from the phone has no folder of its own, so a chat turn it starts
was never told "In this folder": "in the website folder, what is left to
do?" got only what its words happened to match. Now, when the OWNER's own
message names exactly ONE folder on record, the phone's chat turn is given
that folder FOR THE WORK RECORD ONLY:

* the work block (``block.work_block``, the chat lanes' ``work`` hop) is
  built for that folder, through that folder's wall (``wall.turn_and_map``
  of the folder and the owner's words), its lead naming the folder by its
  name only ("In the folder this message names ("Website")");
* ``work_history`` called with no folder, words, dates, kinds or client
  lists that folder, as it lists a chat's own folder.

Nothing else gains the folder: the chat body's ``workspace_dir`` (where
file tools work) is untouched, and so is the turn's own wall
(``wall.current()``, read by memory recall, memory writes, history search
and the client tools) and the client block. What is told follows D-13.2 as
13-c built it: the phone gets titles (a full path in one cut to its last
part, ``block.phone_title``), ages and how each ended, never a recap line,
the folder's own path, the files list or Local only work, and a client's
work only when the owner's message named that client
(``lookup.Reader.told``, phone branch).

THE NAME RULE (:func:`named_folder`), strict. A folder on record (every
folder with work in the record, a coding session's own copy counted as its
repository) is named when its WHOLE name (every word of it, in order) is in
the message and either

* the word "folder" stands right after it or right before it ("the website
  folder", "folder website", "the folder called website"), or
* one of its words is written as a NAME (``keys.named_words``: capitalised,
  not the first word of a sentence: "what is left in Website?").

A folder whose name has no word that can point at work (``keys.words``
less ``keys.GENERIC_FOLDER_WORDS``: "Documents", "Downloads", "2026") is
never named. A name inside a longer folder name named at the same place
("site" in "shop site") counts as the longer one. Two folders on record
with that name, or two folders named in one message: nothing is bound.
H-13: where the phone door took words out (a file's name,
``comm/inbound.folder_words``) the message holds :data:`BREAK`, a word of
its own that no name holds, so no name is read across the gap.

WHO IT MAY BE (:func:`folder_for_message`). Bound only when

* the phone chat is not tagged to a project (its folder is the project's);
* the client tables read fine, and the folder belongs to no client, or to
  a confirmed client the message itself names (a folder waiting for the
  owner's answer, or under a Clients-type folder, binds nothing);
* the folder's own name names no client the message did not name
  (``wall.names_in``, any case: the name goes into the prompt);
* the phone chat's own folder (where its files are kept) belongs to no
  client.

Unsure, or anything that faults: nothing is bound. BLOCKING (SQLite): the
phone door runs it off the loop, bounded.

THE SCOPE (:func:`scope`, :func:`current`): the phone door sets the folder
around the ONE chat turn it runs; :func:`current` answers it only while the
work in flight answers the phone (``failure_words.answers_the_phone``).
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from sqlalchemy import func
from sqlmodel import select

from ..core.db import session_scope
from . import keys
from .models import WorkEntry

log = logging.getLogger(__name__)

#: The message read for folder names, at most.
TEXT_MAX = 4000
#: Folders on record read, at most; past it nothing is bound (unsure).
FOLDERS_READ_MAX = 5000
#: The word that says a name is a folder's.
FOLDER_WORD = "folder"
#: "the folder called website", "the folder named website".
CALLED_WORDS = frozenset({"called", "named"})
#: H-13: where words were taken out of the message before its folder is
#: read (a file's name: ``comm/inbound.folder_words``). It is a word of its
#: own that no folder's name holds (NUL: no file or folder name can hold it,
#: on any system), so no name is read ACROSS the gap: "the website plan.txt
#: folder" less the file's name is not "the website folder". Less, never
#: more.
BREAK = "\x00"

_TOKEN = re.compile(r"[a-z0-9]+|\x00")

#: The folder the phone's message named, for the chat turn in flight.
STORY: ContextVar[str] = ContextVar("iron_jarvis_phone_folder", default="")


def _tokens(text: object) -> list[str]:
    """Lower-case runs of letters and digits, apostrophes dropped first
    ("Hartley's" is "hartleys"), and each :data:`BREAK` as a word of its
    own."""
    raw = str(text or "")[:TEXT_MAX].lower().replace("'", "").replace("’", "")
    return _TOKEN.findall(raw)


def _folders(wm: Any) -> "list[tuple[str, str]] | None":
    """``[(home key, folder as spelled)]``: every folder with work on
    record, a coding session's own copy as its repository. None when there
    are more than :data:`FOLDERS_READ_MAX` (unsure)."""
    W = WorkEntry
    with session_scope(wm.engine) as db:
        got = list(db.exec(
            select(W.folder_key, func.min(W.folder))
            .where(W.folder_key != "")
            .group_by(W.folder_key)
            .limit(FOLDERS_READ_MAX + 1)
        ))
    if len(got) > FOLDERS_READ_MAX:
        return None
    out: dict[str, str] = {}
    for _key, shown in got:
        home = keys.home_folder(str(shown or "").strip())
        key = keys.folder_key(home)
        if key and key not in out:
            out[key] = home
    return list(out.items())


def _named_at(toks: list[str], i: int, j: int, name: list[str], named: set[str]) -> bool:
    """Is the folder name found at ``toks[i:j]`` said to be a folder's (the
    word "folder" beside it) or written as a name?"""
    if j < len(toks) and toks[j] == FOLDER_WORD:
        return True
    if i >= 1 and toks[i - 1] == FOLDER_WORD:
        return True
    if i >= 2 and toks[i - 2] == FOLDER_WORD and toks[i - 1] in CALLED_WORDS:
        return True
    return any(w in named for w in name)


def named_folder(wm: Any, text: object) -> str:
    """The ONE folder on record the message names (module docstring, THE
    NAME RULE), as spelled on record; "" for none, for two or more, or when
    unsure. BLOCKING. RAISES on a read that fails (the caller binds
    nothing)."""
    toks = _tokens(text)
    if not any(t != BREAK for t in toks):
        return ""
    folders = _folders(wm)
    if folders is None:
        return ""
    named = keys.named_words(str(text or "")[:TEXT_MAX])
    at: dict[str, list[int]] = {}
    for n, t in enumerate(toks):
        at.setdefault(t, []).append(n)
    found: list[tuple[int, int, str, str]] = []
    for key, shown in folders:
        label = keys.folder_name(shown)
        pointing = keys.words(label) - keys.GENERIC_FOLDER_WORDS
        if not pointing:
            continue
        name = _tokens(label)
        if not name or BREAK in name:
            continue
        k = len(name)
        for i in at.get(name[0], ()):
            j = i + k
            if toks[i:j] == name and _named_at(toks, i, j, [w for w in name if w in pointing], named):
                found.append((i, j, key, shown))
    # A name inside a longer folder name found at the same place is the
    # longer one ("site" in "shop site").
    kept = [
        m for m in found
        if not any(o is not m and o[0] <= m[0] and m[1] <= o[1] and (o[0], o[1]) != (m[0], m[1])
                   for o in found)
    ]
    places = {key: shown for _i, _j, key, shown in kept}
    if len(places) != 1:
        return ""
    return next(iter(places.values()))


def folder_for_message(platform: Any, text: object, *, own_folder: str = "",
                       project_id: str = "") -> str:
    """The folder a phone message stands in (module docstring, WHO IT MAY
    BE), or "". ``own_folder``: the phone chat's own folder (where its files
    are kept), "" for none; ``project_id``: the project the phone chat is
    tagged to. BLOCKING; never raises."""
    if str(project_id or "").strip() or not str(text or "").strip():
        return ""
    try:
        from .clients import wall
        from .index import work_map
        from .lookup import TURN_REBUILD

        engine = getattr(platform, "engine", None)
        wm = work_map(engine, getattr(getattr(platform, "config", None), "home", None))
        if wm is None:
            return ""
        wm.refresh(budget=TURN_REBUILD)
        folder = named_folder(wm, text)
        if not folder:
            return ""
        turn, cmap = wall.turn_and_map(engine, folder, text)
        if not turn.ok:
            return ""
        named = {"client:" + str(cid) for cid in turn.named}
        if turn.owner is not None and turn.owner not in named:
            return ""
        said = wall.names_in(cmap, keys.folder_name(folder))
        if said is None or not said <= named:
            return ""
        if str(own_folder or "").strip():
            own, _cmap = wall.turn_and_map(engine, own_folder, text)
            if not own.ok or own.owner is not None:
                return ""
        return folder
    except Exception:  # noqa: BLE001 — unsure: the phone stands in no folder
        log.debug("the folder a phone message names could not be worked out", exc_info=True)
        return ""


@contextmanager
def scope(folder: str) -> Iterator[None]:
    """:data:`STORY` set to ``folder`` for the body of the ``with`` (the
    phone door's one chat turn), reset after however it ends."""
    token = STORY.set(str(folder or "").strip())
    try:
        yield
    finally:
        try:
            STORY.reset(token)
        except (ValueError, LookupError, RuntimeError):  # a token from another context
            STORY.set("")


def current() -> str:
    """The folder the phone's message named, for the turn in flight, or "":
    only while that work answers the phone. Never raises."""
    try:
        folder = STORY.get()
        if not folder:
            return ""
        from ..providers.failure_words import answers_the_phone

        return folder if answers_the_phone() else ""
    except Exception:  # noqa: BLE001 — unsure: no folder
        return ""


__all__ = [
    "BREAK", "CALLED_WORDS", "FOLDERS_READ_MAX", "FOLDER_WORD", "STORY", "TEXT_MAX", "current",
    "folder_for_message", "named_folder", "scope",
]
