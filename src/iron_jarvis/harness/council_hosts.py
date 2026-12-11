"""THE COUNCIL FROM BUILD › CODE, AND ASKED IN CHAT (next leaps 23-c, R4.13
of the build-out plan; ``docs/next-leaps/06-coding-proof-council-board-
landing.md``, idea 23 "Race the tools").

The council (``harness/council``, 23-a and 23-b) is an attempts turn of a
Chat › Code session. This module lets two more places start one, and starts
nothing itself:

* **Build › Code** (``routes/build_app_council``): a council asked from a
  Build › Code session runs on that session's HOST — a HIDDEN Chat › Code
  session in the same folder, one per Build › Code session
  (:func:`host_for`), never in the Chat › Code list
  (``sessions.list_grouped``). Its permission level is the Build › Code
  session's own, read through ``hosted/handoff.MODE_STRICTNESS``
  (:func:`level_for`; a session that only reads and plans is refused), so a
  tool seat is never looser than the session it was asked from. A session on
  its OWN branch (22-b) lends its branch facts to the host: Keep merges into
  that branch (or lands as changes not committed when the attempts carried
  work not committed). A session in its folder directly: Keep lands the kept
  result in the folder as changes NOT COMMITTED (``attempts.land``), never a
  move onto the attempt's branch (:func:`lands_in_folder`). Keep waits while
  the Build › Code session's tool works (:func:`keep_refusal`); Start and
  Keep held off by anything else say that holder's reason
  (:func:`held_words`). The tools
  are handed a summary of the Build › Code session so far (Release C's
  written hand-off from its own log, :func:`hosted_handoff`).
* **Chat** (``settings/records_build.CouncilStartTool``): "ask the council to
  add a rate limit in my shop folder" — its approval card IS the start card
  (:func:`card_words`), asked every time in every level, and only the
  person's yes on it starts the council, in a NEW (visible) Chat › Code
  session in that folder, through the same ``routes/build_attempts.
  maybe_start`` the Code views start it with.

Everything here is BLOCKING unless it is ``async``.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

#: The host's setup key: ``{"kind": "build_code", "of": <Build › Code id>}``.
HOST_KEY = "council_host"
KIND_BUILD_CODE = "build_code"
#: The event a Build › Code session's log gets when a council starts from it
#: (its conversation draws the start's result card there).
EVENT = "council"
#: The host's title (never on screen: the host is hidden).
HOST_TITLE = "The council for {title}"

PLANNING = (
    "This session only reads and plans, so the council would change nothing in it. Change its mode first; "
    "nothing started."
)
NO_FOLDER = "This session has no folder, so the council has no folder to copy. Nothing started."
ARCHIVED = "This session is archived. Bring it back before you ask the council; nothing started."
RUNNING = (
    "The council starts once {tool}'s reply has ended, so every attempt starts from this folder as it is "
    "then. Nothing started."
)
KEEP_WHILE_RUNNING = (
    "Keep waits until {tool}'s reply in its session has ended: the kept files go into the folder it works "
    "in. Nothing was changed."
)
#: Review 2 of 23-d: Undo Keep pressed while that reply runs (its own words).
UNDO_WHILE_RUNNING = (
    "Undo Keep waits until {tool}'s reply in its session has ended: the files go back in the folder it "
    "works in. Nothing was changed."
)
#: Said after the folder's busy rule when the council's start waits for it.
NOTHING_STARTED = "The council did not start."
#: Review 2 of 23-c: the HOST is busy — said in the council's own words,
#: never Chat › Code's "This session is still answering" (the Build › Code
#: session is not). ``{nothing}`` is :data:`NOTHING_STARTED_TAIL` (Start)
#: or :data:`NOTHING_CHANGED_TAIL` (Keep, Discard all).
COUNCIL_WORKING = (
    "The council is still working on a task in this session. Wait for its card, or press Stop on it; "
    "{nothing}."
)
COUNCIL_ACTING = (
    "The council is keeping or discarding attempts in this session right now. Try again in a moment; "
    "{nothing}."
)
COUNCIL_HOST_BUSY = "The council in this session is busy right now. Try again in a moment; {nothing}."
NOTHING_STARTED_TAIL = "nothing started"
NOTHING_CHANGED_TAIL = "nothing was changed"
#: Review 3 of 23-c: what holds a Build › Code session (``service._claim``)
#: while its council's Start makes the copies from its folder, and while Keep
#: lands there. Every other door of the session says it through
#: ``hosted/words.CLAIMED`` ("This session is starting the council — try
#: again in a moment."), so each reads as the end of "This session is …".
CLAIM_START = "starting the council"
CLAIM_KEEP = "keeping one of the council's attempts"
#: Start or Keep pressed while the council's own Start holds the session
#: (another window, a second press).
COUNCIL_STARTING = "The council is starting in this session right now. Try again in a moment; {nothing}."
#: Start or Keep pressed while something else holds the session (a rewind, a
#: branch, a move to another account, a switch of coding tool, a terminal
#: being opened, archiving): THAT holder's own words (``live.claim``).
HELD = "This session is {what} right now. Try again in a moment; {nothing}."
#: The folder's busy rule could not be read (unsure is busy): said as such,
#: never as a reply that may not be running.
FOLDER_UNSURE = (
    "Iron Jarvis could not tell whether anything is still working in this session's folder, so it waits. "
    "Try again in a moment."
)
#: Discard all pressed while ITS council still works.
DISCARD_RUNNING = "Discard all waits until every attempt has ended. Stop them, or wait for them to finish."
NOT_HOSTED = "That council is not one of this session's."
ASK_FROM_ITS_SESSION = (
    "This session holds the council of a Build › Code session: ask the council there. Nothing started."
)
#: A message (any turn: typed, queued, carried on, a night task's) on a host:
#: the host only ever runs the council its Build › Code session asked for.
MESSAGE_ON_HOST = (
    "This session only holds the council of a Build › Code session: its card is in that session's "
    "conversation, and messages go there. Nothing was sent."
)
GONE = "There is no such coding session."

#: A Build › Code session's strictness (``handoff.MODE_STRICTNESS``) as
#: Chat › Code's permission level: asks before files -> "Ask before every
#: action"; changes files, asks before commands -> "Accept edits"; asks
#: nothing -> "Auto" (read as asking before commands for a tool, so a tool
#: seat is stricter, never looser).
_LEVEL = {1: "always_ask", 2: "accept_edits", 3: "auto"}

_LOCK = threading.Lock()


class HostRefused(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def clean_host(raw: Any) -> "dict[str, str] | None":
    """``setup.council_host`` as stored (the chat setup whitelist's rule):
    the kind and the Build › Code session's id, strings only; None for
    anything else."""
    if not isinstance(raw, dict) or raw.get("kind") != KIND_BUILD_CODE:
        return None
    of = raw.get("of")
    if not isinstance(of, str) or not of.strip() or len(of) > 80:
        return None
    return {"kind": KIND_BUILD_CODE, "of": of.strip()}


def host_of(row_or_setup: Any) -> "dict[str, str] | None":
    """The host record of a Chat › Code row (or its setup dict / JSON), or
    None for every ordinary session. Never raises."""
    try:
        setup: Any = row_or_setup
        if not isinstance(setup, dict):
            raw = getattr(row_or_setup, "setup_json", row_or_setup)
            setup = json.loads(raw) if isinstance(raw, str) and raw else {}
        return clean_host(setup.get(HOST_KEY)) if isinstance(setup, dict) else None
    except (TypeError, ValueError):
        return None


def is_hidden(row: Any) -> bool:
    """A council host is never listed in Chat › Code."""
    return host_of(row) is not None


def addresses(engine: Any, thread_ids: "Any") -> "dict[str, dict[str, str]]":
    """WHERE A HOST IS SHOWN (review 1 of 23-c): ``{host id: {"session":
    <the Build › Code session's id>, "title": <its title>, "harness": <its
    tool>}}`` for every council host among ``thread_ids`` (every other id is
    left out). Each place that names or opens a Chat › Code thread — Running
    now, the finish and stall notices, an account limit's notice, the bell's
    waiting row — sends a host's line to the Build › Code session it serves,
    never to the hidden host. ONE read of the setup column (never a message
    body), then one row per host found. BLOCKING. Never raises ({})."""
    ids = sorted({str(t).strip() for t in (thread_ids or ()) if str(t or "").strip()})
    if not ids:
        return {}
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T
        from ..hosted import store

        with session_scope(engine) as db:
            rows = list(db.exec(select(T.id, T.setup_json).where(T.id.in_(ids))))  # type: ignore[attr-defined]
        out: dict[str, dict[str, str]] = {}
        for tid, setup_json in rows:
            host = host_of(setup_json or "")
            if host is None:
                continue
            rec = store.get(engine, host["of"])
            out[str(tid)] = {
                "session": host["of"],
                "title": str(getattr(rec, "title", "") or "") if rec is not None else "",
                "harness": str(getattr(rec, "harness", "") or "") if rec is not None else "",
            }
        return out
    except Exception:  # noqa: BLE001 — a listing never fails over this
        log.warning("could not read which coding sessions hold a council", exc_info=True)
        return {}


def address_of(engine: Any, thread_id: str) -> "dict[str, str] | None":
    """:func:`addresses` for one thread (None for every ordinary one).
    BLOCKING."""
    return addresses(engine, [thread_id]).get(str(thread_id or "").strip())


def notice_fields(engine: Any, thread_id: str, title: str) -> "tuple[dict[str, Any], str]":
    """``(payload fields, event session id)`` of a Chat › Code notice about
    ``thread_id`` (``build.turn_finished``, ``build.turn_stalled``,
    ``build.account_limit``): an ordinary session's own (its id, its title,
    ``build:<id>``); a HOST's are its Build › Code session's (that id, that
    title, ``surface: "build_app"``, ``build_app:<id>``), so the bell, the
    tray and the phone open the conversation the council's card is in.
    BLOCKING (one read). Never raises."""
    from ..hosted import news
    from . import sessions as S

    addr = address_of(engine, thread_id)
    if addr is None:
        return {"thread_id": thread_id, "title": title}, S.session_id_for(thread_id)
    return ({"thread_id": addr["session"], "title": addr["title"], "surface": news.SURFACE, "council": True},
            news.session_id_for(addr["session"]))


def tool_label(rec: Any) -> str:
    from ..hosted import words as W

    return W.label(str(getattr(rec, "harness", "") or "")) or "The coding tool"


def level_for(rec: Any) -> str:
    """The host's permission level for this Build › Code session (never
    looser than its mode), or :class:`HostRefused` for a mode that only
    reads and plans. Pure."""
    from ..hosted.handoff import strictness

    n = strictness(str(getattr(rec, "harness", "") or ""), str(getattr(rec, "mode", "") or ""))
    if n <= 0:
        raise HostRefused(PLANNING)
    return _LEVEL.get(n, "always_ask")


def level_now(engine: Any, setup: Any) -> "tuple[str, bool] | None":
    """A council HOST's ``(level, plan)`` NOW (review 2 of 23-c): its Build ›
    Code session's mode read through :func:`level_for` — a mode that only
    reads and plans is Plan — so a stricter mode set on that session while
    its council runs reaches every seat from its next step, as Chat › Code's
    own level does (``routes/build.LevelWatch``, fourth review CS4). The
    host's own stored level is never the answer: nothing changes it while
    the council runs. None for an ordinary session and when the Build › Code
    session cannot be read (the council keeps its level). BLOCKING (one row
    read). Never raises."""
    host = clean_host(setup.get(HOST_KEY)) if isinstance(setup, dict) else None
    if host is None:
        return None
    try:
        from ..hosted import store

        rec = store.get(engine, host["of"])
    except Exception:  # noqa: BLE001 — unread: the council keeps its level
        log.warning("could not read the mode of a council's Build › Code session", exc_info=True)
        return None
    if rec is None:
        return None
    try:
        return level_for(rec), False
    except HostRefused:
        return str(setup.get("approval_mode") or ""), True


def _same_place(row: Any, folder: str, facts: "dict[str, str] | None") -> bool:
    from . import sessions as S

    if facts is not None:
        mine = S.git_of(row)
        return bool(mine) and mine.get("worktree") == facts.get("worktree") and \
            mine.get("branch") == facts.get("branch")
    return S.git_of(row) is None and S.folder_of(row) == folder


def _find(engine: Any, sid: str, *, archived: bool = False) -> list[Any]:
    """Every unarchived host of this Build › Code session (newest first);
    ``archived=True``: every host of it, archived ones too (the delete's
    reading, :func:`hold_for_delete`)."""
    from sqlmodel import col, select

    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord

    T = ChatThreadRecord
    with session_scope(engine) as db:
        stmt = select(T).where(T.surface == BUILD_SURFACE,
                               col(T.setup_json).contains(HOST_KEY)).order_by(T.updated_at.desc())  # type: ignore[attr-defined]
        if not archived:
            stmt = stmt.where(T.archived_at.is_(None))  # type: ignore[union-attr]
        rows = list(db.exec(stmt))
        for r in rows:
            db.expunge(r)
    return [r for r in rows if (host_of(r) or {}).get("of") == sid]


def host_for(engine: Any, rec: Any) -> Any:
    """THE HOST of this Build › Code session: found, or made once (the look
    and the make under ONE lock, so two cards at once never make two). Its
    folder and branch follow the session's NOW (a host whose place no longer
    matches is left, and a new one is made); its level is set from the
    session's mode each time. :class:`HostRefused` in words. BLOCKING."""
    from . import sessions as S
    from ..hosted import session_git as SG

    if rec is None:
        raise HostRefused(GONE, 404)
    if getattr(rec, "archived_at", None) is not None:
        raise HostRefused(ARCHIVED)
    facts = SG.facts_of(rec)
    folder = str((facts or {}).get("worktree") or getattr(rec, "folder", "") or "")
    if not folder or getattr(rec, "no_folder", False):
        raise HostRefused(NO_FOLDER)
    level = level_for(rec)
    with _LOCK:
        # Review 5 of 23-c: read again under the lock the delete drops the
        # hosts under (:func:`drop_hosts`), so a card read while the session
        # is deleted either made its host before (dropped with it) or finds
        # the session gone, and no host is ever left with no session.
        from ..hosted import store

        if store.get(engine, rec.id) is None:
            raise HostRefused(GONE, 404)
        for row in _find(engine, rec.id):
            if _same_place(row, folder, facts):
                if (S._setup(row).get("approval_mode") or "") != level:  # noqa: SLF001
                    row = S.update(engine, row.id, setup={"approval_mode": level}) or row
                return row
        setup: dict[str, Any] = {"approval_mode": level, HOST_KEY: {"kind": KIND_BUILD_CODE, "of": rec.id}}
        if facts is not None:
            setup["git"] = dict(facts)
        title = HOST_TITLE.format(title=str(getattr(rec, "title", "") or "a Build › Code session"))
        return S.create(engine, folder, title=title, setup=setup)


def hosted_row_of(engine: Any, row: Any) -> Any:
    """The Build › Code session a host serves (its record), or None."""
    from ..hosted import store

    host = host_of(row)
    return store.get(engine, host["of"]) if host else None


def session_parent(rec: Any) -> Any:
    """THE PARENT OF A HOSTED COUNCIL'S TOOL SEATS (review 2 of 23-c): the
    Build › Code session itself — its tool, its OWN account and that
    account's name — read by ``hosted/handoff.helper_account`` exactly as a
    hand-off helper of that session is: the same tool keeps the session's
    account, another tool gets an account of the SAME account group (or a
    refusal), never one of another group. Pure."""
    from types import SimpleNamespace

    from ..hosted import store

    acc = store.account_record(rec) if rec is not None else {}
    return SimpleNamespace(
        harness=str(getattr(rec, "harness", "") or ""),
        account=str(getattr(rec, "account", "") or "").strip(),
        account_name=str((acc or {}).get("title") or ""),
    )


def session_pin(platform: Any, rec: Any) -> Any:
    """The Build › Code session's OWN account as the pin its council's Jarvis
    seats and reviewer are chosen from (``model_team.member_account``: the
    same vendor runs on THAT account, another vendor on an account of its
    group). None: the session runs on this PC's own login, its tool signs
    in by itself, or Several accounts is off (Jarvis's models then run as
    every other Jarvis model does). Never the host's. Cached reads only."""
    from ..hosted import words as W
    from ..iron_proxy.pin import AccountPin

    parent = session_parent(rec)
    provider = W.PROVIDERS.get(parent.harness, "")
    svc = getattr(platform, "iron_proxy", None)
    if not parent.account or not provider or not getattr(svc, "enabled", False):
        return None
    return AccountPin(profile_id=parent.account, ij_provider=provider, title=parent.account_name)


def session_caller(platform: Any, sid: str) -> "tuple[Any, Any]":
    """``(pin, parent)`` of the council a Build › Code session asked
    (:func:`session_pin`, :func:`session_parent`). :class:`HostRefused`
    when that session is gone. BLOCKING (one row read)."""
    from ..hosted import store

    rec = store.get(platform.engine, sid)
    if rec is None:
        raise HostRefused(GONE, 404)
    return session_pin(platform, rec), session_parent(rec)


def account_title(platform: Any, account: str) -> str:
    """An account's name as the account manager lists it ("" when it is not
    listed). Cached reads only; never raises."""
    if not account:
        return ""
    try:
        from . import build_accounts as BA

        row = BA.find(getattr(platform, "iron_proxy", None), account)
        return str((row or {}).get("name") or "")
    except Exception:  # noqa: BLE001 — a name is never worth a failure
        return ""


def lands_in_folder(row: Any) -> bool:
    """Keep of a council hosted for a Build › Code session that works in its
    folder directly LANDS the result there as changes not committed (it
    never moves anything onto the attempt's branch)."""
    from . import sessions as S

    return host_of(row) is not None and S.git_of(row) is None


KEEP_FROM_ITS_SESSION = (
    "This council was asked from a Build › Code session: keep its attempt there, where the session is "
    "held while the files land. Nothing was changed."
)
#: Review 7 of 23-c: Discard all of a hosted council from Chat › Code's own
#: door on the hidden host (``attempts.discard`` without ``hosted_held``).
DISCARD_FROM_ITS_SESSION = (
    "This council was asked from a Build › Code session: press Discard all on its card there. Nothing was "
    "changed."
)
#: Review 4 of 23-c: a Chat › Code session in the same folder is held for
#: something that may change its files (a reply starting, a rewind, a git
#: action, Keep or Discard of its attempts, a night task landing) while no
#: reply of its runs. A reply of its that runs is ``branching.OTHER_SESSION``,
#: the words a Build › Code session's reply there gets.
OTHER_SESSION_BUSY = "Another session is busy in this folder right now: wait until it is done first."


def _overlaps(mine: str, theirs: str) -> bool:
    """The same folder, one inside the other, or one holding it
    (``branching._same_folder_running``'s own test). Pure."""
    import os

    a = os.path.normcase(os.path.abspath(mine))
    b = os.path.normcase(os.path.abspath(theirs))
    return a == b or b.startswith(a.rstrip(os.sep) + os.sep) or a.startswith(b.rstrip(os.sep) + os.sep)


def chat_code_busy_words(svc: Any, rec: Any) -> str:
    """REVIEW 4 OF 23-c: a CHAT › CODE session working in the Build › Code
    session ``rec``'s folder — its own working folder (``sessions.folder_of``:
    one on its own branch works in its copy, elsewhere) is that folder, one
    inside it or one that holds it — with a reply running (the durable
    registry's ``running()`` or ``TURNS.thread_states``, as
    ``routes/build._running_turn`` reads it): ``branching.OTHER_SESSION``;
    or held for something that may change its files
    (``routes/build._STARTING``, its Compact left out — that writes no
    file): :data:`OTHER_SESSION_BUSY`. A council HOST (review 5): THIS
    session's own is never counted (``build_app_council.host_busy`` answers
    for it; Start and Keep hold it in ``_STARTING`` themselves); ANOTHER
    Build › Code session's counts while it is held (its council's Keep
    landing, its Start making copies, Discard all, a delete) and says
    :data:`OTHER_SESSION_BUSY`, never while its council only runs (its
    attempts work in copies). "" = none. BLOCKING (one read of the rows).
    Raises when it cannot read (:func:`folder_busy` says that as
    :data:`FOLDER_UNSURE`)."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord as T
    from ..core.turns import TURNS
    from ..daemon.routes import build as RB
    from ..hosted import branching as BR
    from . import sessions as S

    mine = str(getattr(rec, "folder", "") or "").strip()
    if not mine:
        return ""
    logs = getattr(getattr(svc, "platform", None), "turn_logs", None)
    running = {str(lg.thread_id) for lg in (logs.running() if logs is not None else []) if lg.thread_id}
    running |= {str(t) for t, s in TURNS.thread_states().items() if (s or {}).get("running")}
    held = frozenset(RB._STARTING) - frozenset(RB._COMPACTING)  # noqa: SLF001 — the sessions held now
    ids = sorted((running | set(held)) - {""})
    if not ids:
        return ""
    with session_scope(svc.engine) as db:
        rows = list(db.exec(select(T).where(T.id.in_(ids), T.surface == BUILD_SURFACE)))  # type: ignore[attr-defined]
        for r in rows:
            db.expunge(r)
    found = ""
    for r in sorted(rows, key=lambda r: str(r.id)):
        host = host_of(r)
        if host is not None and (host["of"] == str(rec.id) or r.id not in held):
            continue
        theirs = S.folder_of(r)
        if not theirs or not _overlaps(mine, theirs):
            continue
        if host is None and r.id in running:
            return BR.OTHER_SESSION
        found = OTHER_SESSION_BUSY
    return found


def folder_busy(svc: Any, rec: Any) -> str:
    """Why the Build › Code session ``rec``'s folder may not be copied or
    written now, in words ("" = it may): its check runs
    (``hosted/proof.checking``), or anything Iron Jarvis knows of writes in
    it — a reply, its tool working by itself or its helpers, a helper
    session, the session open in a terminal, another Build › Code session's
    reply in the same folder (``hosted/branching.files_busy_words``, the
    Changes pane's one rule), and a Chat › Code session working there
    (:func:`chat_code_busy_words`, review 4). The council's start (with the
    session held, and again inside the folder's lock, :func:`copy_locked`)
    and Keep (inside its locks) both refuse by it. BLOCKING. Never raises
    (unsure is busy)."""
    from ..hosted import branching as BR
    from ..hosted import proof as PROOF
    from ..hosted import session_git as SG

    if svc is None or rec is None:
        return ""
    try:
        if PROOF.checking(svc, rec.id):
            return SG.CHECKING_NOW
        live = getattr(svc, "live", {}).get(rec.id)
        return BR.files_busy_words(svc, rec, live) or chat_code_busy_words(svc, rec)
    except Exception:  # noqa: BLE001 — unsure is busy
        log.warning("could not tell whether a Build › Code session's folder is free", exc_info=True)
        return FOLDER_UNSURE


class CopyRefused(Exception):
    """The council's copies were not made (:func:`copy_locked`): said in
    words; nothing was copied."""


def copy_locked(svc: Any, rec: Any, make: Any) -> Any:
    """REVIEW 5 OF 23-c: ``make()`` (the council's ``attempts.start_point``
    and ``make_worktrees``) under the lock of the Build › Code session
    ``rec``'s FOLDER (``hosted/checkpoints.folder_locked``), the lock these
    doors of a Build › Code session hold while they write (H-12: exactly
    these, ``tests/test_h12_folder_lock_writers.py``): another session's
    rewind (``build_app_branch``), its Changes-pane revert
    (``build_app_panes``), its git actions (``build_app_git``), its
    council's Keep (``build_app_council``), its pull request's fix
    (``hosted/ci_fix_app``) and its delete moving its copy
    (``service._move_own_copy``). The copies wait while one of them writes,
    and are made from the folder as it left it. A reply, a terminal and
    Chat › Code's own doors take no folder lock: :func:`folder_busy` sees
    them by one look. The folder's busy rule
    (:func:`folder_busy`) is read AGAIN inside the lock, so the look and the
    copies are one step. :class:`CopyRefused` in words (nothing copied):
    the folder busy, or its lock still held after its whole wait. BLOCKING
    (the start's worker thread)."""
    from ..daemon.routes.build_app_branch import FOLDER_BUSY
    from ..daemon.routes.build_git import GIT_BUSY
    from ..hosted import checkpoints as CK
    from . import branches as B

    folder = str(getattr(rec, "folder", "") or "")

    def inside() -> Any:
        busy = folder_busy(svc, rec)
        if busy:
            raise CopyRefused(f"{busy} {NOTHING_STARTED}")
        return make()

    try:
        return CK.folder_locked(folder, inside)
    except B.GitRefused as exc:
        # The lock's own words are about a branch; here it is the folder.
        words = FOLDER_BUSY if str(exc) == GIT_BUSY else str(exc)
        raise CopyRefused(f"{words} {NOTHING_STARTED}") from None


# --- Review 5 of 23-c: a Build › Code session deleted with its council

#: Said by the Build › Code delete (``hosted/service.HostedService.delete``)
#: while the session's council works or lands; and after a folder that
#: could not move.
NOT_DELETED_TAIL = "the session was not deleted"
NOT_DELETED = "The session was not deleted."


class DeleteHold:
    """The council hosts a Build › Code delete holds (in
    ``routes/build._STARTING``, the guard every start on them reads, and
    ``_DELETING`` for the words) from :func:`hold_for_delete` until
    :meth:`release` (the delete's ``finally``, on the loop)."""

    def __init__(self, ids: list[str]) -> None:
        self.ids = list(ids)

    def release(self) -> None:
        from ..daemon.routes import build as RB

        for t in self.ids:
            RB._DELETING.discard(t)  # noqa: SLF001
            RB._STARTING.discard(t)  # noqa: SLF001
        self.ids = []


async def hold_for_delete(platform: Any, sid: str) -> DeleteHold:
    """ON THE LOOP, with the Build › Code session ``sid`` claimed for its
    delete: every host of it (archived ones too) is read, then — in ONE
    step on the loop, nothing awaited between the look and the hold — the
    delete is refused while any host's council works (its turn running or
    starting: :data:`COUNCIL_WORKING`) or keeps or discards
    (``build_git._GIT_ACTING``: :data:`COUNCIL_ACTING`), as Chat › Code's
    delete is while it answers; else every host is held. :class:`HostRefused`
    in words (nothing held)."""
    import asyncio
    from types import SimpleNamespace

    from ..daemon.routes import build as RB
    from ..daemon.routes.build_git import _GIT_ACTING

    ids = [str(r.id) for r in await asyncio.to_thread(_find, platform.engine, sid, archived=True)]
    d = SimpleNamespace(platform=platform)
    for t in ids:
        if t in _GIT_ACTING:
            raise HostRefused(COUNCIL_ACTING.format(nothing=NOT_DELETED_TAIL))
        if t in RB._STARTING or RB._running_turn(d, t):  # noqa: SLF001
            raise HostRefused(COUNCIL_WORKING.format(nothing=NOT_DELETED_TAIL))
    for t in ids:
        RB._STARTING.add(t)  # noqa: SLF001
        RB._DELETING.add(t)  # noqa: SLF001
    return DeleteHold(ids)


def _live_cards(row: Any) -> "list[tuple[dict[str, Any], list[dict[str, Any]]]]":
    """``(card, its attempts still in their folders)`` of every council card
    on the host ``row`` that has any. BLOCKING (a stat per folder)."""
    from . import attempts as A
    from . import sessions as S

    out = []
    for m in S._messages(row):  # noqa: SLF001
        if m.get("role") != "assistant":
            continue
        card = A.saved_card(m.get(A.LINE_KEY))
        if card is None:
            continue
        live = A.live_items(card, row)
        if live:
            out.append((card, live))
    return out


def clear_for_delete(platform: Any, hold: DeleteHold, archive: Any = None) -> str:
    """Every held host's attempt folders go to the trash, their branches
    kept (``attempts.discard_for_delete``, Chat › Code's delete's own), each
    under its host's git lock. "" when every one moved (or there were none);
    else the words of what stayed, and the delete is refused with the
    session and its hosts kept (what moved is said on the card). Review 6:
    ``archive`` (``council.archiver``, as Keep and Discard all pass it)
    archives the sessions the council's coding tools worked in FIRST, so
    their programs stop and their folders can move, and none stays listed
    on a folder in the trash. BLOCKING."""
    from ..daemon.routes.build_git import _locked
    from . import attempts as A
    from . import branches as B
    from . import sessions as S

    left: list[str] = []
    for t in hold.ids:
        def one(t: str = t) -> str:
            row = S.get_row(platform.engine, t)
            if row is None:
                return ""
            if archive is not None:
                seats = [str(it.get("session")) for _card, live in _live_cards(row) for it in live
                         if it.get("session")]
                if seats:
                    archive(list(dict.fromkeys(seats)))
            return A.discard_for_delete(platform, row)

        try:
            words = _locked(t, one)
        except B.GitRefused as exc:
            return str(exc)
        if words:
            left.append(words)
    return " ".join(left)


def drop_hosts(platform: Any, sid: str) -> None:
    """After the Build › Code session ``sid`` is gone: every host of it goes
    (its programs stopped, its thread deleted, its failed replies' kept
    rounds, page pictures and before and after pictures moved out, as Chat ›
    Code's delete does), under :data:`_LOCK`, the lock :func:`host_for`
    makes a host under. BLOCKING. Never raises (a host that could not go is
    logged)."""
    with _LOCK:
        try:
            rows = _find(platform.engine, sid, archived=True)
        except Exception:  # noqa: BLE001
            log.warning("could not read the council sessions of a deleted Build › Code session", exc_info=True)
            return
        for r in rows:
            _drop_one(platform, r)


def _drop_one(platform: Any, r: Any) -> None:
    """One host goes (:func:`drop_hosts`), called under :data:`_LOCK`.
    BLOCKING. Never raises (logged)."""
    from ..daemon.routes.chat import delete_thread
    from . import sessions as S
    from .evidence import trash_session_evidence
    from .page_shot import trash_session_shots
    from .reply_record import drop_failed

    home = getattr(getattr(platform, "config", None), "home", None)
    try:
        S.end_session_programs(r.id)
        delete_thread(platform.engine, r.id)
        drop_failed(platform.engine, S.session_id_for(r.id))
        if home is not None:
            trash_session_shots(home, r.id)
            trash_session_evidence(home, r.id)
    except Exception:  # noqa: BLE001 — the session itself is gone; said in the log
        log.warning("a council session of a deleted Build › Code session could not be removed", exc_info=True)


def sweep_orphans(platform: Any) -> int:
    """REVIEW 6 OF 23-c, at the daemon's start (off the loop): a host whose
    Build › Code session is gone — the daemon stopped between the delete's
    ``store.delete`` and its :func:`drop_hosts` — goes now, re-read under
    :data:`_LOCK` (the lock :func:`host_for` makes a host under). A host
    whose card still knows an attempt's folder beside the repository is
    KEPT and logged: only a delete moves those. Nothing while the database
    is set aside. Returns how many went. BLOCKING. Never raises."""
    from sqlmodel import col, select

    from ..core.db import read_set_aside_marker, session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord as T
    from ..hosted import store

    home = getattr(getattr(platform, "config", None), "home", None)
    try:
        if home is not None and read_set_aside_marker(home) is not None:
            return 0
        with session_scope(platform.engine) as db:
            rows = list(db.exec(select(T).where(T.surface == BUILD_SURFACE,
                                                col(T.setup_json).contains(HOST_KEY))))  # type: ignore[attr-defined]
            for r in rows:
                db.expunge(r)
        if not rows:
            return 0  # a PC that never asked the council from Build › Code
        ids = store.all_ids(platform.engine)
    except Exception:  # noqa: BLE001 — tried again at the next start
        log.warning("could not read the council sessions to tidy", exc_info=True)
        return 0
    from ..daemon.routes.build_git import _locked

    gone = 0
    for r in rows:
        host = host_of(r)
        if host is None or host["of"] in ids:
            continue

        def tidy(r: Any = r, of: str = host["of"]) -> bool:
            # Review 7 of 23-c: inside the host's git lock (the one Keep,
            # Discard all and the delete's ``clear_for_delete`` move its
            # attempts' folders and write its card under) and then
            # ``_LOCK``, so the look at its card and the drop are one step.
            with _LOCK:
                if store.get(platform.engine, of) is not None:
                    return False
                if _live_cards(r):
                    log.warning("a council session of a deleted Build › Code session still knows an "
                                "attempt's folder, so it is kept")
                    return False
                _drop_one(platform, r)
                return True

        try:
            if _locked(str(r.id), tidy):
                gone += 1
        except Exception:  # noqa: BLE001 — its lock held past the wait too: tried at the next start
            log.warning("a council session of a deleted Build › Code session could not be tidied", exc_info=True)
    if gone:
        log.info("removed %d council session(s) of deleted Build › Code sessions", gone)
    return gone


# --- Review 6 of 23-c: the council's line stays where its card is reachable

#: Rewind to here of a Build › Code session would cut away the ``council``
#: line of a council whose attempts are still in their folders (its card,
#: with Keep and Discard all, is drawn ONLY from that line).
REWIND_ATTEMPTS = (
    "The council's attempts on {names} are still in their folders: keep one or press Discard all on its "
    "card first. Nothing was changed."
)
#: A card in the part a rewind would cut could not be read (unsure is kept).
REWIND_UNSURE = (
    "Iron Jarvis could not read the council's card in this part of the conversation, so nothing was "
    "changed. Try again in a moment."
)
#: What a Branch from here holds where the original's ``council`` line was:
#: that council's host serves the ORIGINAL session, so its card (Keep,
#: Discard all) is read and pressed there only.
BRANCHED = (
    "The council asked here stays with the session this one was branched from: keep or discard its "
    "attempts there."
)


def councils_in(events: "list[dict[str, Any]]") -> "list[tuple[str, str]]":
    """``(host, turn)`` of every ``council`` line among ``events``, each
    once, in order. Pure."""
    out: list[tuple[str, str]] = []
    for ev in events or []:
        if isinstance(ev, dict) and ev.get("type") == EVENT:
            pair = (str(ev.get("thread") or ""), str(ev.get("turn") or ""))
            if all(pair) and pair not in out:
                out.append(pair)
    return out


def _attempts_left(engine: Any, sid: str, councils: "list[tuple[str, str]]") -> str:
    """:data:`REWIND_ATTEMPTS` for the first of ``councils`` — a host of
    THIS session's (another's card is never drawn here) — whose saved card
    has attempts still in their folders; "" for none. BLOCKING (a stat per
    folder). Raises when a host cannot be read."""
    from . import attempts as A
    from . import sessions as S

    for thread, turn in councils:
        row = S.get_row(engine, thread)
        if row is None or (host_of(row) or {}).get("of") != sid:
            continue
        line = next((m for m in reversed(S._messages(row))  # noqa: SLF001
                     if m.get("role") == "assistant" and m.get("turnId") == turn), None)
        card = A.saved_card(line.get(A.LINE_KEY)) if isinstance(line, dict) else None
        if card is None:
            continue
        live = A.live_items(card, row)
        if live:
            return REWIND_ATTEMPTS.format(
                names=A._names(str(it.get("label") or it.get("id")) for it in live))  # noqa: SLF001
    return ""


async def rewind_refusal(platform: Any, sid: str, cut: "list[dict[str, Any]]") -> str:
    """REVIEW 6 OF 23-c — ON THE LOOP, inside Rewind to here
    (``hosted/branching.rewind``), which claims the Build › Code session
    ``sid`` BEFORE it reads the history ``cut`` comes from, and cuts the log
    from that same read with the claim still held (review 7). The council's
    Start writes its ``council`` line, and Keep lands, only while holding
    that same claim; Discard all of this session's council is refused while
    the session is held for a rewind (``build_app_council.held_for_rewind``)
    and from any other door (``attempts.discard``'s ``hosted_held``). So a
    council whose Start ended before the claim is in ``cut``, and no Start,
    Keep or Discard all of this session's councils runs between this look
    and the cut. Returns why the rewind may not drop ``cut`` (the message
    rewound to and every event after it), in words ("" = it may). A
    ``council`` line among them is the only place that council's card is
    drawn from, so the rewind is refused while that council's host works or
    starts (:data:`COUNCIL_WORKING`) or keeps or discards
    (:data:`COUNCIL_ACTING`) — read FIRST: a council that has ended has
    saved its card — and then while the card's attempts are still in their
    folders (:data:`REWIND_ATTEMPTS`), as Chat › Code's own rewind is
    (``attempts.rewind_facts``). A card that cannot be read refuses
    (:data:`REWIND_UNSURE`). Never raises."""
    import asyncio
    from types import SimpleNamespace

    from ..daemon.routes import build as RB
    from ..daemon.routes.build_git import _GIT_ACTING

    councils = councils_in(cut)
    if not councils:
        return ""
    d = SimpleNamespace(platform=platform)
    nothing = NOTHING_CHANGED_TAIL
    for t in dict.fromkeys(t for t, _turn in councils):
        if t in _GIT_ACTING:
            return COUNCIL_ACTING.format(nothing=nothing)
        if t in RB._STARTING or RB._running_turn(d, t):  # noqa: SLF001
            return COUNCIL_WORKING.format(nothing=nothing)
    try:
        return await asyncio.to_thread(_attempts_left, platform.engine, sid, councils)
    except Exception:  # noqa: BLE001 — unsure is kept
        log.warning("could not read a council's card before a Build › Code rewind", exc_info=True)
        return REWIND_UNSURE


def branched_line(ev: "dict[str, Any]") -> "dict[str, Any]":
    """A Branch from here's copy of a ``council`` line: a notice saying
    where that council's card is (:data:`BRANCHED`), at the line's time.
    Pure."""
    from ..hosted.events import now_iso

    return {"type": "notice", "at": str(ev.get("at") or "") or now_iso(), "text": BRANCHED}


def held_words(live: Any, tool: str, *, keep: bool, undo: bool = False) -> str:
    """WHY THE BUILD › CODE SESSION COULD NOT BE HELD for its council's Start
    (``keep=False``) or Keep (``keep=True``), in the council's words — read
    right after ``service._claim`` refused, in the order that function
    refuses (review 3 of 23-c: the one true reason, never "its reply" when
    no reply runs):

    * a claim (``live.claim``): the council's own Start (:data:`CLAIM_START`,
      :data:`COUNCIL_STARTING`) or Keep (:data:`CLAIM_KEEP`,
      :data:`COUNCIL_ACTING`) in another window, else THAT holder's own words
      (:data:`HELD`: "This session is being rewound right now. …");
    * else its tool's reply runs or is starting (``live.turn`` /
      ``live.starting`` / ``live.opening``): :data:`RUNNING` (Start) or
      :data:`KEEP_WHILE_RUNNING` (Keep), :data:`UNDO_WHILE_RUNNING` (Undo
      Keep, ``undo``).

    Every ``_claim`` refusal of ``routes/build_app_council`` is said by this
    one function. Pure."""
    nothing = NOTHING_CHANGED_TAIL if keep else NOTHING_STARTED_TAIL
    claim = str(getattr(live, "claim", "") or "")
    if claim == CLAIM_START:
        return COUNCIL_STARTING.format(nothing=nothing)
    if claim == CLAIM_KEEP:
        return COUNCIL_ACTING.format(nothing=nothing)
    if claim:
        return HELD.format(what=claim, nothing=nothing)
    if keep and undo:
        return UNDO_WHILE_RUNNING.format(tool=tool)
    return (KEEP_WHILE_RUNNING if keep else RUNNING).format(tool=tool)


def keep_refusal(platform: Any, row: Any, *, held: bool = False) -> str:
    """Why Keep may not land in a Build › Code session's folder now ("" =
    it may): ONLY through that session's own route, which holds the session
    (``held``), and never while anything writes in its folder
    (:func:`folder_busy`) — read HERE, inside Keep's locks, so the check and
    the landing are one step. BLOCKING."""
    if host_of(row) is None:
        return ""
    if not held:
        return KEEP_FROM_ITS_SESSION
    rec = hosted_row_of(platform.engine, row)
    if rec is None:
        return GONE
    return folder_busy(getattr(platform, "hosted", None), rec)


def last_question(events: list[dict[str, Any]]) -> str:
    """The Build › Code session's last message of the user's (its words)."""
    for ev in reversed(events or []):
        if ev.get("type") == "user" and str(ev.get("text") or "").strip() and not ev.get("carry"):
            return str(ev["text"]).strip()
    return ""


def hosted_handoff(events: list[dict[str, Any]], *, folder: str, tool: str, event_bus: Any = None) -> str:
    """Release C's written hand-off of the Build › Code session so far, for
    the council's tool seats: from Iron Jarvis's OWN record of that session,
    masked, scanned and fenced (``hosted/tool_switch.build``). "" when it
    holds nothing. Never raises."""
    try:
        from ..hosted import tool_switch as TS

        return TS.build(list(events or []), to_tool="", folder=folder, fallback_tool=tool, event_bus=event_bus)
    except Exception:  # noqa: BLE001 — the task's own words still go
        log.warning("the council's hand-off of a Build › Code session could not be written", exc_info=True)
        return ""


async def read_events(svc: Any, sid: str) -> list[dict[str, Any]]:
    """The Build › Code session's log as its view reads it (newest
    ``DEFAULT_EVENTS``). Never raises ([] when it cannot be read)."""
    try:
        view = await svc.view(sid)
        events = view.get("events") if isinstance(view, dict) else None
        return [e for e in events or [] if isinstance(e, dict)]
    except Exception:  # noqa: BLE001
        log.info("a Build › Code session's log could not be read for the council", exc_info=True)
        return []


async def write_event(svc: Any, sid: str, record: dict[str, Any]) -> bool:
    """The council's line goes into the Build › Code session's log (its
    conversation draws the result card from it). False when it could not."""
    from ..hosted.events import make

    try:
        live = svc.live.get(sid)
        if live is None:
            row = await svc._row(sid)  # noqa: SLF001 — the service's own row read
            live = svc._live(row)  # noqa: SLF001
        live.log.append(make(EVENT, **record))
        return True
    except Exception:  # noqa: BLE001
        log.warning("the council's line could not be written in a Build › Code session", exc_info=True)
        return False


def card_words(card: dict[str, Any]) -> str:
    """The START CARD (``council.Prepared.card()``) in words, for an approval
    card in chat: the lead, every seat with where it runs and what it costs,
    the reviewer, the usage line, the one check and what the tools are given
    — the same facts, in the same order, as Chat › Code's start card. Pure."""
    lines = [str(card.get("lead") or "").strip()]
    for s in card.get("seats") or []:
        bits = [str(s.get("label") or "")]
        if s.get("where_words"):
            bits.append(str(s["where_words"]))
        cost = str(s.get("cost_words") or "")
        if isinstance(s.get("percent"), int):
            cost += f" · {s['percent']}% of this window used"
        if cost:
            bits.append(cost)
        if s.get("account_name"):
            bits.append(f"account “{s['account_name']}”")
        lines.append("• " + " · ".join(b for b in bits if b))
    rv = card.get("reviewer")
    if isinstance(rv, dict) and rv.get("label"):
        # The reviewer is one more seat row (its place and cost), then its line.
        cost = str(rv.get("cost_words") or "")
        if isinstance(rv.get("percent"), int):
            cost += f" · {rv['percent']}% of this window used"
        bits = [str(rv["label"]), "the reviewer · " + str(rv.get("where_words") or ""), cost]
        lines.append("• " + " · ".join(b for b in bits if b))
    if isinstance(rv, dict) and rv.get("line"):
        lines.append(str(rv["line"]))
    elif card.get("reviewer_note"):
        lines.append(str(card["reviewer_note"]))
    lines.append(str(card.get("usage_line") or ""))
    check = card.get("check") if isinstance(card.get("check"), dict) else {}
    if check.get("words"):
        lines.append(str(check["words"]))
    if card.get("handoff_words"):
        lines.append(str(card["handoff_words"]))
    plain = card.get("plain") if isinstance(card.get("plain"), dict) else {}
    if plain.get("words"):
        # Next leaps 23-d: a folder that is not a repository (the press that
        # makes it one is on the coding session's own card).
        lines.append(" ".join(str(plain.get(k) or "") for k in ("lead", "words")).strip())
    return "\n".join(x for x in lines if x)


__all__ = [
    "ARCHIVED", "ASK_FROM_ITS_SESSION", "BRANCHED", "CLAIM_KEEP", "CLAIM_START", "COUNCIL_ACTING",
    "COUNCIL_HOST_BUSY", "REWIND_ATTEMPTS", "REWIND_UNSURE", "branched_line", "councils_in", "rewind_refusal",
    "sweep_orphans",
    "COUNCIL_STARTING", "COUNCIL_WORKING", "CopyRefused", "DISCARD_RUNNING", "DeleteHold", "NOT_DELETED",
    "NOT_DELETED_TAIL", "clear_for_delete", "copy_locked", "drop_hosts", "hold_for_delete",
    "EVENT", "FOLDER_UNSURE", "HELD", "HOST_KEY", "HostRefused", "KEEP_WHILE_RUNNING", "UNDO_WHILE_RUNNING", "KIND_BUILD_CODE",
    "MESSAGE_ON_HOST", "NOTHING_CHANGED_TAIL", "NOTHING_STARTED", "NOTHING_STARTED_TAIL", "NOT_HOSTED", "NO_FOLDER",
    "OTHER_SESSION_BUSY", "PLANNING", "RUNNING", "account_title", "address_of", "addresses", "card_words",
    "chat_code_busy_words", "clean_host", "host_for", "host_of", "hosted_handoff", "hosted_row_of", "is_hidden", "keep_refusal",
    "folder_busy", "held_words", "lands_in_folder", "last_question", "level_for", "level_now", "notice_fields",
    "read_events",
    "session_caller", "session_parent", "session_pin", "tool_label", "write_event",
]
