"""That's wrong works for every kind of memory (next leaps 15-b, master plan R3.20).

Idea 15, "See what it remembered, and correct it". A chat reply carries
``used`` (``memory/used.py``): what Iron Jarvis was GIVEN from memory for it.
15-a let the owner fix a kept preference and a client's preference from the
"From memory" box through their own routes. This module fixes EVERY kind,
each where it is kept, through ONE door used by the box
(``POST /memory/used/fix``, ``daemon/routes/memory_fix.py``) and by chat
(``memory_fix``, ``settings/records_memory.py``):

============== ===================================================================
kind           what "That's wrong" does
============== ===================================================================
preference     ``correct``: the owner's words replace it; ``forget``: it is forgotten
client_pref.   the same, through the client record (``workmap/clients/store``)
memory         ``correct``: the entry holds the owner's words; ``forget``: removed
recap          ``forget``: the ONE wrong line is WITHDRAWN (``workmap/recap.withdraw``,
               :func:`pick_line`), never rewritten for the owner, and no later
               rewrite brings it back; the other lines stay; ``correct``: that
               line withdrawn, and the owner's words kept as a preference
note, chat,    ``exclude``: not brought up again (``memory/excluded.py``); a note is
run, file,     never edited for the owner (D-15.2): the box opens it where it lives;
work, project  ``correct``: not brought up again, and the owner's words kept as a
               preference
============== ===================================================================

THE ITEM MUST BE THE REPLY'S. A fix names a turn and an item; the item must
be in that turn's ``used`` list as the reply carried it (the list this
process kept, ``used.turn_items``, else the reply saved in its chat), and the
action must be one the item offers (its ``fix``). Anything else is refused
(:class:`FixRefused`): a fix never reaches a store the reply was not given.

THE OWNER'S WORDS. ``correct`` text is the owner's own sentence, typed in the
box or approved on chat's card: it goes through ``learning.preferences.
clean_text`` (1 to 280 characters, scanned, every secret masked) before it is
kept anywhere. Kept as a preference it is ``confirmed`` at once
(``learning.preferences.add_lesson``: "only the owner's own word is kept
unasked", ``docs/rules/memory.md``).

EVERY FIX HAS ITS UNDO. Each fix is a list of steps, each with what Undo needs
(:func:`apply`); the box's fix is one ledger row and one journal row
(``page_records.journal_removal``, record ``memory_fix``), chat's is the
registry's own row for its call; ``POST /undo/{id}`` runs :func:`restore`,
which undoes the steps in reverse and refuses (``RecordError``) a step whose
thing was changed again since, saying so, never guessing. A step that cannot
be journaled leaves the fix standing and the answer without an ``action_id``
(the box then says "This one can't be undone here.").

BLOCKING (SQLite): the route and the tools run it through
``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from . import used as _used

log = logging.getLogger(__name__)

#: The record kind of a fix in the undo journal (``settings/records.restore``).
RECORD = "memory_fix"
#: The tool name in the ledger for a fix made in the box.
PAGE_TOOL = "memory_fix"
#: Kinds a fix stops using instead of changing (``memory/excluded.KINDS``).
EXCLUDE_KINDS: tuple[str, ...] = ("note", "chat", "run", "file", "work", "project")

#: What each finished fix is, as the box and chat say it.
STATE_FIXED = "fixed"
STATE_FORGOTTEN = "forgotten"
STATE_WITHDRAWN = "withdrawn"
STATE_EXCLUDED = "excluded"

NOT_IN_REPLY = "That was not in what this reply was given, so nothing was changed."
REPLY_GONE = "That reply is no longer on record here, so nothing was changed. Fix it on the Memory page."
#: Next leaps 15-c: the same two refusals for an agent run's list.
NOT_IN_RUN = "That was not in what this run was given, so nothing was changed."
RUN_GONE = "That run is no longer on record here, so nothing was changed. Fix it on the Memory page."
CANT_THAT = "That fix does not fit this item, so nothing was changed."
NO_WORDS = "Write what is right first."


class FixRefused(Exception):
    """A fix that did not happen. ``sentence`` is what the owner reads;
    ``status`` what the route answers with."""

    def __init__(self, sentence: str, status: int = 400) -> None:
        self.sentence = " ".join(str(sentence or "That could not be done.").split())
        self.status = int(status)
        super().__init__(self.sentence)


@dataclass
class Fixed:
    """What one fix did."""

    state: str
    #: What Undo needs, in the order they were done.
    steps: list[dict[str, Any]] = field(default_factory=list)
    #: One plain sentence for the ledger and chat (the owner's words masked).
    summary: str = ""
    #: The owner's sentence as it was kept as a preference ("" when none).
    kept: str = ""


# --------------------------------------------------------------------------- #
# which item
# --------------------------------------------------------------------------- #
def find_item(items: Any, kind: str, item_id: str) -> "dict[str, Any] | None":
    """The item of ``kind`` and ``item_id`` in ``items`` (a ``used`` list),
    or None. Pure."""
    want_kind, want_id = str(kind or "").strip(), str(item_id or "").strip()
    if not want_id:
        return None
    for it in list(items or ()):
        if not isinstance(it, dict):
            continue
        if str(it.get("id") or "") == want_id and (not want_kind or str(it.get("kind") or "") == want_kind):
            return it
    return None


def _thread_messages(engine: Any, thread_id: str) -> list[Any]:
    from ..core.db import session_scope
    from ..core.models import ChatThreadRecord

    if not thread_id or engine is None:
        return []
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, thread_id)
        raw = row.messages_json if row is not None else "[]"
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _used_of(message: Any) -> list[dict[str, Any]]:
    used = message.get("used") if isinstance(message, dict) else None
    return [u for u in used if isinstance(u, dict)] if isinstance(used, list) else []


def turn_list(platform: Any, turn_id: str, thread_id: str = "") -> "list[dict[str, Any]] | None":
    """The ``used`` list reply ``turn_id`` carried: as this process kept it
    (``used.turn_items``), else as its chat ``thread_id`` saved it (the
    reply with that ``turnId``). None when neither knows the turn. BLOCKING."""
    turn = str(turn_id or "").strip()
    if not turn:
        return None
    got = _used.turn_items(turn)
    if got is not None:
        return got[1]
    for m in _thread_messages(getattr(platform, "engine", None), str(thread_id or "").strip()):
        if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("turnId") or "") == turn:
            return _used_of(m)
    return None


def run_items(platform: Any, session_id: str) -> "list[dict[str, Any]] | None":
    """Next leaps 15-c: the ``used`` list agent run ``session_id`` kept on
    its own row (``agents.runtime.run_used``: never a task from another
    computer's), or None for no such run. BLOCKING."""
    from ..core.db import session_scope
    from ..core.models import Session

    sid = str(session_id or "").strip()
    engine = getattr(platform, "engine", None)
    if not sid or engine is None:
        return None
    from ..agents.runtime import run_used

    with session_scope(engine) as db:
        row = db.get(Session, sid)
        if row is None:
            return None
        return run_used(row)[0]


def last_list(platform: Any, thread_id: str) -> "tuple[str, list[dict[str, Any]]] | None":
    """``(turn id, list)`` of the newest reply in chat ``thread_id`` that was
    given something from memory: as this process kept it, else as the chat
    saved it. None when there is none. BLOCKING."""
    chat = str(thread_id or "").strip()
    if not chat:
        return None
    got = _used.last_items(chat)
    if got is not None:
        return got
    for m in reversed(_thread_messages(getattr(platform, "engine", None), chat)):
        if isinstance(m, dict) and m.get("role") == "assistant":
            used = _used_of(m)
            if used:
                return str(m.get("turnId") or ""), used
    return None


#: Next leaps 15-c: what :func:`last_source` names: a chat reply, or an
#: agent run handed over from the chat.
SOURCE_REPLY = "reply"
SOURCE_RUN = "run"
#: The keys a chat line names its agent run by: the daemon's delivered line
#: (``agents.chat_delivery``) and the page's hand-off reply.
_RUN_KEYS = ("sessionId", "fromSession")


def _run_of(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    for key in _RUN_KEYS:
        sid = message.get(key)
        if isinstance(sid, str) and sid.strip():
            return sid.strip()[:200]
    return ""


def _asked_run_items(platform: Any, session_id: str, chat: str) -> "list[dict[str, Any]] | None":
    """A run's list as chat ``chat`` may read it: ``run_items``, except that
    a run that keeps its words on this PC gives a chat that is not Local
    only nothing (``checks.turn.line_stays_home``, the rule of its card), so
    it is passed over like a run given nothing. BLOCKING."""
    got = run_items(platform, session_id)
    if not got:
        return got
    from ..checks.turn import line_stays_home

    return [] if line_stays_home(getattr(platform, "engine", None), session_id, chat) else got


def last_source(platform: Any, thread_id: str) -> "tuple[str, str, list[dict[str, Any]]] | None":
    """Next leaps 15-c: the NEWEST thing in chat ``thread_id`` that was given
    something from memory: ``(SOURCE_REPLY, turn id, list)`` for a chat
    reply, ``(SOURCE_RUN, session id, list)`` for an agent run handed over
    from it (its list read from its OWN row, ``run_items``: [] for a task
    from another computer, so such a run is passed over like a reply given
    nothing; nor for a run that keeps its words on this PC asked from a
    chat that is not Local only, ``_asked_run_items``). The order is the chat's as this process kept it
    (``used.chat_order``: replies and the runs handed over from it), else as
    the chat saved it (a reply's ``used``; a line naming its run by
    ``sessionId`` / ``fromSession``). None when there is none. BLOCKING."""
    chat = str(thread_id or "").strip()
    if not chat:
        return None
    looked: set[str] = set()
    for kind, ref, items in _used.chat_order(chat):
        if kind == "turn":
            if items:
                return SOURCE_REPLY, ref, items
        elif ref not in looked:
            looked.add(ref)
            got = _asked_run_items(platform, ref, chat)
            if got:
                return SOURCE_RUN, ref, got
    for m in reversed(_thread_messages(getattr(platform, "engine", None), chat)):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        used = _used_of(m)
        if used:
            return SOURCE_REPLY, str(m.get("turnId") or ""), used
        sid = _run_of(m)
        if sid and sid not in looked:
            looked.add(sid)
            got = _asked_run_items(platform, sid, chat)
            if got:
                return SOURCE_RUN, sid, got
    return None


# --------------------------------------------------------------------------- #
# the fix
# --------------------------------------------------------------------------- #
def _engine(platform: Any) -> Any:
    return getattr(platform, "engine", None)


def _said(text: Any, n: int = 80) -> str:
    """Words quoted in a ledger line or chat: masked, then cut."""
    from ..learning.engine import without_secrets

    flat = " ".join(without_secrets(str(text or "")).split())
    return flat if len(flat) <= n else flat[: n - 1].rstrip() + "…"


def _clean(text: Any) -> str:
    from ..learning import preferences as P

    if not str(text or "").strip():
        raise FixRefused(NO_WORDS)
    try:
        return P.clean_text(text)
    except P.PreferenceInvalid as exc:
        raise FixRefused(str(exc)) from exc


def _keep_sentence(platform: Any, clean: str) -> dict[str, Any]:
    """Keep the owner's sentence as a confirmed preference; the step that
    takes it away again on Undo."""
    from ..learning import preferences as P
    from ..settings.records_self import snap_preference

    row = P.add_lesson(_engine(platform), clean)
    return {"do": "kept", "id": row.id, "after": snap_preference(platform, row.id)}


def _fix_preference(platform: Any, item: dict[str, Any], action: str, text: Any) -> Fixed:
    from ..learning import preferences as P
    from ..settings.records_self import snap_preference

    pid = str(item.get("id") or "")
    prior = snap_preference(platform, pid)
    if prior is None:
        raise FixRefused("That preference is no longer there.", 404)
    try:
        if action == _used.FIX_CORRECT:
            clean = _clean(text)
            row = P.edit(_engine(platform), pid, clean)
            after = snap_preference(platform, pid)
            return Fixed(STATE_FIXED, [{"do": "preference", "id": pid, "prior": prior, "after": after}],
                         f"Changed the preference “{_said(prior.get('text'))}” to “{_said(row.text)}”.")
        P.forget(_engine(platform), pid)
    except KeyError as exc:
        raise FixRefused("That preference is no longer there.", 404) from exc
    except P.PreferenceConflict as exc:
        raise FixRefused(str(exc), 409) from exc
    except P.PreferenceInvalid as exc:
        raise FixRefused(str(exc)) from exc
    return Fixed(STATE_FORGOTTEN, [{"do": "preference", "id": pid, "prior": prior, "after": None}],
                 f"Forgot the preference “{_said(prior.get('text'))}”.")


def _fix_client_preference(platform: Any, item: dict[str, Any], action: str, text: Any) -> Fixed:
    from ..settings import records_clients as RC
    from ..workmap.clients import ClientError
    from ..workmap.clients import store as client_store

    cid, pid = str(item.get("client") or ""), str(item.get("id") or "")
    if not cid:
        raise FixRefused(CANT_THAT)
    try:
        prior = RC.snap_client(platform, cid)
        if action == _used.FIX_CORRECT:
            clean = _clean(text)
            out = client_store.change_preference(platform, cid, pid, clean)
            op = {"op": "change_pref", "id": cid, "pref_id": pid,
                  "text": str((out.get("preference") or {}).get("text") or ""), "old": str(out.get("before") or "")}
            old = op["old"]
            state, verb = STATE_FIXED, "Changed"
        else:
            out = client_store.forget_preference(platform, cid, pid)
            op = {"op": "forget_pref", "id": cid, "pref_id": pid, "view": dict(out.get("preference") or {})}
            old = str((out.get("preference") or {}).get("text") or "")
            state, verb = STATE_FORGOTTEN, "Forgot"
        after = RC.snap_client(platform, cid)
    except ClientError as exc:
        raise FixRefused(exc.sentence, exc.status) from exc
    name = str((out.get("client") or {}).get("name") or (prior or {}).get("name") or "")
    steps = [{"do": "client", "id": cid, "prior": prior, "ops": [op], "after": after, "label_name": name}]
    return Fixed(state, steps, f"{verb} what is kept for {name}: “{_said(old)}”.")


def _memory_row(platform: Any, row_id: str) -> Any:
    from ..core.db import session_scope
    from .models import MemoryRecord

    with session_scope(_engine(platform)) as db:
        return db.get(MemoryRecord, row_id) if row_id else None


def _hash(text: str) -> str:
    from ..tools.undo import sha256_bytes

    return sha256_bytes(str(text or "").encode("utf-8"))


def _fix_memory(platform: Any, item: dict[str, Any], action: str, text: Any) -> Fixed:
    from ..detections.redact import mask

    layers = getattr(platform, "memory", None)
    row = _memory_row(platform, str(item.get("id") or ""))
    if row is None or layers is None:
        raise FixRefused("That memory entry is no longer there.", 404)
    entry = {"layer": row.layer, "key": row.key, "scope_id": row.scope_id}
    prior = {
        "text": row.text,
        "origin_session": row.origin_session,
        "origin_folder": row.origin_folder,
        "local_only": bool(getattr(row, "local_only", False)),
    }
    if action == _used.FIX_CORRECT:
        clean = _clean(text)
        layers.write(
            row.layer,
            row.key,
            clean,
            scope_id=row.scope_id,
            local_only=bool(getattr(row, "local_only", False)),
        )
        step = {"do": "memory", "entry": entry, "prior": prior, "post": _hash(mask(clean))}
        return Fixed(STATE_FIXED, [step], f"Changed the memory “{_said(row.text)}” to “{_said(clean)}”.")
    layers.delete(row.layer, row.key, row.scope_id)
    step = {"do": "memory", "entry": entry, "prior": prior, "post": None}
    return Fixed(STATE_FORGOTTEN, [step], f"Forgot the memory “{_said(row.text)}”.")


#: 15-b: a recap's lines are fixed one at a time; with more than one and no
#: way to tell which, nothing is changed and the lines are named.
WHICH_LINE = "Say which line of the recap is wrong, so only that one is withdrawn:"
LINE_GONE = "That line is no longer in the recap, so nothing was changed."


def _told_lines(item: dict[str, Any]) -> list[str]:
    raw = item.get("lines")
    return [str(x) for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []


def pick_line(item: dict[str, Any], now: list[str], line: Any = None, text: Any = None) -> str:
    """Which ONE line of a recap the owner means. ``now``: the recap's lines
    as kept now (``recap.kept_lines``); the item's ``lines``: the lines the
    reply was told. A named ``line`` must be one the reply was told (when the
    item lists them) and still in the recap. With none named: the only line
    the reply was told that is still there, else the one line whose words
    the owner's ``text`` shares most with (a tie is no answer). RAISES
    :class:`FixRefused` (nothing changed), naming the lines when it cannot
    tell. Pure but for the stems."""
    from ..workmap import recap as R

    told = _told_lines(item)
    want = " ".join(str(line or "").split())
    if want:
        if told and not any(R.same_recap_line(want, t) or R.same_recap_line(t, want) for t in told):
            raise FixRefused(NOT_IN_REPLY, 404)
        if not any(R.same_recap_line(want, ln) for ln in now):
            raise FixRefused(LINE_GONE, 409)
        return want
    here = [ln for ln in now if not told or any(R.same_recap_line(t, ln) for t in told)]
    if not here:
        raise FixRefused(LINE_GONE, 409)
    if len(here) == 1:
        return here[0]
    said = _used.stems(text or "")
    if said:
        scored = sorted(((len(_used.stems(ln) & said), ln) for ln in here), key=lambda p: -p[0])
        if scored[0][0] > 0 and scored[0][0] > scored[1][0]:
            return scored[0][1]
    raise FixRefused(" ".join([WHICH_LINE, *(f"“{_said(ln, 160)}”" for ln in here)]))


def _fix_recap(platform: Any, item: dict[str, Any], action: str, text: Any, line: Any = None) -> Fixed:
    from ..workmap import recap as R

    clean = _clean(text) if action == _used.FIX_CORRECT else ""
    wid = str(item.get("id") or "")
    now = R.kept_lines(_engine(platform), wid)
    if not now:
        raise FixRefused("That recap has no lines left to withdraw.", 409)
    chosen = pick_line(item, now, line, text)
    prior = R.withdraw(_engine(platform), wid, chosen)
    if prior is None:
        raise FixRefused(LINE_GONE, 409)
    steps: list[dict[str, Any]] = [{"do": "recap", "id": wid, "prior": prior}]
    gone = _said(prior.get("line"))
    if not clean:
        return Fixed(STATE_WITHDRAWN, steps, f"Withdrew “{gone}” from the recap; it will not come back.")
    steps.append(_keep_sentence(platform, clean))
    return Fixed(STATE_FIXED, steps, f"Withdrew “{gone}” from the recap and kept “{_said(clean)}” as your preference.",
                 kept=clean)


def _fix_excluded(platform: Any, item: dict[str, Any], action: str, text: Any) -> Fixed:
    from . import excluded as X

    kind = str(item.get("kind") or "")
    clean = _clean(text) if action == _used.FIX_CORRECT else ""
    href = str(item.get("where") or item.get("href") or "")
    row = X.add(_engine(platform), kind, str(item.get("id") or ""), str(item.get("label") or ""), href)
    steps: list[dict[str, Any]] = []
    if row is not None:
        steps.append({"do": "exclude", "kind": kind, "ref": row["ref"]})
    label = _said(item.get("label"))
    if not clean:
        return Fixed(STATE_EXCLUDED, steps, f"Will not bring up “{label}” again.")
    steps.append(_keep_sentence(platform, clean))
    return Fixed(STATE_FIXED, steps, f"Will not bring up “{label}” again, and kept “{_said(clean)}” as your preference.",
                 kept=clean)


def apply(platform: Any, item: dict[str, Any], action: str, text: Any = None, line: Any = None) -> Fixed:
    """Fix ``item`` (an item of a reply's ``used`` list) with ``action``.
    ``line``: on a recap, the one line that is wrong (:func:`pick_line`).
    RAISES :class:`FixRefused` (nothing changed) for an action the item does
    not offer, an empty or refused sentence, or a source that is gone.
    BLOCKING."""
    action = str(action or "").strip()
    if action not in _used.FIXES or action not in set(item.get("fix") or ()):
        raise FixRefused(CANT_THAT)
    kind = str(item.get("kind") or "")
    if kind == "preference":
        return _fix_preference(platform, item, action, text)
    if kind == "client_preference":
        return _fix_client_preference(platform, item, action, text)
    if kind == "memory":
        return _fix_memory(platform, item, action, text)
    if kind == "recap":
        return _fix_recap(platform, item, action, text, line)
    if kind in EXCLUDE_KINDS:
        return _fix_excluded(platform, item, action, text)
    raise FixRefused(CANT_THAT)


def journal(platform: Any, item: dict[str, Any], fixed: Fixed) -> str:
    """Record a fix made in the box: one ledger row and its Undo. The row's
    id, or "" when there is nothing to undo or it could not be recorded
    (the fix stands either way). BLOCKING."""
    if not fixed.steps:
        return ""
    from ..settings import page_records as _pr

    return _pr.journal_removal(
        platform, tool=PAGE_TOOL, record=RECORD, name=f"{item.get('kind')}:{item.get('id')}"[:240],
        prior=None, summary=f"That's wrong: {fixed.summary}", extra={"steps": fixed.steps},
    )


# --------------------------------------------------------------------------- #
# "Use again" on the Memory page
# --------------------------------------------------------------------------- #
def use_again(platform: Any, row_id: str) -> "tuple[dict[str, Any], str]":
    """Use an excluded item again (the Memory page's press): the row it was,
    and the ledger row whose Undo leaves it out again ("" when it could not
    be recorded). RAISES :class:`FixRefused` (404) for an unknown row.
    BLOCKING."""
    from ..settings import page_records as _pr
    from . import excluded as X

    row = X.by_id(_engine(platform), row_id)
    if row is None:
        raise FixRefused("That is not on the list any more.", 404)
    X.remove(_engine(platform), row["kind"], row["ref"])
    action_id = _pr.journal_removal(
        platform, tool="memory_use_again", record=RECORD, name=f"{row['kind']}:{row['ref']}"[:240], prior=None,
        summary=f"Will bring up “{_said(row.get('label'))}” again.",
        extra={"steps": [{"do": "include", "kind": row["kind"], "ref": row["ref"], "label": row.get("label") or "",
                          "href": row.get("href") or ""}]},
    )
    return row, action_id


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #
def _undo_memory(platform: Any, step: dict[str, Any]) -> str:
    from ..settings.records import RecordError

    layers = getattr(platform, "memory", None)
    entry = step.get("entry") if isinstance(step.get("entry"), dict) else None
    prior = step.get("prior") if isinstance(step.get("prior"), dict) else None
    if layers is None or entry is None or prior is None:
        raise RecordError("This memory change has nothing Undo can put back.")
    layer, key, scope = str(entry.get("layer") or ""), str(entry.get("key") or ""), entry.get("scope_id")
    row = layers.find(layer, key, scope)
    post = step.get("post")
    if post is None:
        if row is not None:
            raise RecordError("A memory entry with the same name was saved since, so Undo would overwrite it.")
    elif row is None or _hash(row.text) != post:
        raise RecordError("That memory entry was changed again since, so it was left as it is.")
    layers.write(
        layer,
        key,
        str(prior.get("text") or ""),
        scope_id=scope,
        origin=(prior.get("origin_session"), prior.get("origin_folder")),
        local_only=bool(prior.get("local_only", False)),
    )
    return "the memory entry is back as it was"


def _undo_step(platform: Any, step: dict[str, Any]) -> str:
    from ..settings import records_self as RS
    from ..settings.records import RecordError
    from . import excluded as X

    do = str(step.get("do") or "")
    if do == "preference":
        prior = step.get("prior") if isinstance(step.get("prior"), dict) else None
        return RS.restore_preference(platform, str(step.get("id") or ""), prior, {"after": step.get("after")})
    if do == "kept":
        return RS.restore_preference(platform, str(step.get("id") or ""), None, {"after": step.get("after")})
    if do == "client":
        from ..settings import records_clients as RC

        return RC.restore_client(platform, str(step.get("id") or ""), step.get("prior"), step)
    if do == "memory":
        return _undo_memory(platform, step)
    if do == "recap":
        from ..workmap import recap as R

        try:
            return R.put_back(_engine(platform), str(step.get("id") or ""), step.get("prior") or {})
        except R.WithdrawConflict as exc:
            raise RecordError(str(exc)) from exc
    if do == "exclude":
        X.remove(_engine(platform), str(step.get("kind") or ""), str(step.get("ref") or ""))
        return "it may be brought up again"
    if do == "include":
        X.add(_engine(platform), str(step.get("kind") or ""), str(step.get("ref") or ""),
              str(step.get("label") or ""), str(step.get("href") or ""))
        return "it is not brought up again"
    raise RecordError("This change has nothing Undo can put back.")


def restore(platform: Any, name: str, prior: Any, desc: dict[str, Any]) -> str:
    """``POST /undo/{id}`` for a ``memory_fix`` row: its steps undone in
    reverse. A step that refuses stops the Undo there with its sentence
    (``RecordError``); the steps after it in the fix are already back, and
    the sentence says so. BLOCKING."""
    from ..settings.records import RecordError

    steps = [s for s in (desc.get("steps") or []) if isinstance(s, dict)]
    if not steps:
        raise RecordError("This change has nothing Undo can put back.")
    done: list[str] = []
    for step in reversed(steps):
        try:
            done.append(_undo_step(platform, step))
        except RecordError as exc:
            if done:
                raise RecordError(f"{exc} Part of it was put back: {'; '.join(done)}.") from exc
            raise
    return "undo: " + "; ".join(done)


__all__ = [
    "CANT_THAT", "EXCLUDE_KINDS", "LINE_GONE", "WHICH_LINE", "FixRefused", "Fixed", "NOT_IN_REPLY", "PAGE_TOOL", "RECORD", "REPLY_GONE",
    "STATE_EXCLUDED", "STATE_FIXED", "STATE_FORGOTTEN", "STATE_WITHDRAWN", "apply", "find_item", "journal",
    "SOURCE_REPLY", "SOURCE_RUN", "last_list", "last_source", "pick_line", "restore", "turn_list", "use_again",
]
