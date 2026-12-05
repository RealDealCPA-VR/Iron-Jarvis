"""The record for this folder, in the model menu (next leaps 28-a, R2.17).

Which model is best on MY code? The model menu of a coding session says, under
each tool and model, what became of its work in this folder: "In this folder:
kept 7 of 9, passed its checks 8 of 9". Every figure carries its count; with
fewer than :data:`MIN_SAMPLES` decided pieces the line says "(too few to
judge)"; with nothing on record it says nothing. The record CHOOSES nothing
(D-28.1): it only shows the numbers, and the user picks the model.

THE UNIT is one piece of work: a REPLY that changed files (``unit`` reply, or
night for a night task's session) or one ATTEMPT of "try on several models"
(``unit`` attempt). Each is one :class:`CodingOutcome` row, ``ref`` unique
(``<session>:<turn>``, ``<session>:<turn>:<attempt>``), so a seam that fires
twice (a second press, a retried write) never counts a piece twice.

WHAT "KEPT" MEANS: the piece's changes reached the user's branch by the
user's OWN press. The seams that already write each fact settle the rows:

* Chat › Code (``routes/build_git``) and Build › Code
  (``routes/build_app_git``): Commit, Open a pull request and Merge settle
  every UNDECIDED reply row of that session as kept (``committed``,
  ``pull_request``, ``merged``); Discard settles them as thrown
  (``discarded``). Iron Jarvis's own night commit is not the user's press and
  settles nothing.
* Keep on several attempts (``attempts.keep``): the kept attempt is kept
  (``attempt_kept``), every other one that changed files thrown
  (``attempt_dropped``); Discard all (``attempts.discard``) throws them.
* A rewind that puts the files back (Chat › Code always; Build › Code with
  "and the files", or its files-only rewind) throws the rewound replies' rows
  (``rewound``). Build › Code's Undo rewind puts that rewind's rows back to
  not decided (``rewind_at`` names the rewind: :func:`unrewound`).
* Deleting a session on its own branch moves its copy of the folder to the
  trash (the Discard path, both views): its undecided replies are thrown
  (``discarded``).
* A Chat › Code session that works in the folder DIRECTLY (the default since
  v1.452.0) has no Commit of Iron Jarvis's: the user's OWN commit in the
  folder keeps its replies (``committed``, :func:`keep_own_commits`, read
  when the menu opens and by chat's ``coding_record``).
* In a folder that is not a git repository nothing can ever be kept, so a
  rewind decides nothing there either (:func:`has_git`): a figure that could
  only ever count throw-aways is never shown.

A reply still sitting uncommitted is "not decided": it is counted apart
("3 not decided yet") and NEVER in an "of N".

``checked`` is Iron Jarvis's OWN verdict on the reply, never the model's
words (CLAUDE.md, "Outcomes come from the ledger"): the finish check's
``tests`` on a Chat › Code reply line, the folder's tests Iron Jarvis ran
after a Build › Code reply (``hosted/proof``, its ``after_reply`` listener).

EVERY WRITE IS BLOCKING (SQLite) and never raises: a seam calls it off the
event loop (its route already runs in a worker thread, or through
``asyncio.to_thread``), and a write that fails is logged and never fails the
press it follows.

THE BACKFILL (:func:`backfill`, once per database, off the loop at start):
the facts that already exist become rows marked ``source="backfill"`` — each
Chat › Code reply line with a finish record, each decided attempts card, each
Build › Code reply whose own file steps changed files in its folder — settled
by what the session's own facts say (``merged_at``, ``pr_url``,
``removed_at``). A Build › Code reply keeps the tool its message went to (the
user event's ``tool``), with the model that tool had last in the session. So
someone who changes nothing sees a record the first day.

``source="replay"`` is reserved for 28-c's nightly test: every reader here
leaves it out (never mixed into the real-work figures).
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Field, SQLModel, col, select

from ..core.db import session_scope
from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

#: Fewer decided pieces than this: the line says "(too few to judge)".
MIN_SAMPLES = 5

UNIT_REPLY = "reply"
UNIT_ATTEMPT = "attempt"
UNIT_NIGHT = "night"
UNITS = (UNIT_REPLY, UNIT_ATTEMPT, UNIT_NIGHT)

#: Chat › Code (Iron Jarvis's own coding sessions) and Build › Code (the
#: user's real coding tools).
SURFACE_CODE = "code"
SURFACE_TOOL = "tool"
#: Chat › Code's coding tool is Iron Jarvis itself.
TOOL_JARVIS = "jarvis"

KEPT = "kept"
THROWN = "thrown"

HOW_MERGED = "merged"
HOW_COMMITTED = "committed"
HOW_PULL_REQUEST = "pull_request"
HOW_ATTEMPT_KEPT = "attempt_kept"
HOW_ATTEMPT_DROPPED = "attempt_dropped"
HOW_DISCARDED = "discarded"
HOW_REWOUND = "rewound"
KEPT_HOWS = (HOW_MERGED, HOW_COMMITTED, HOW_PULL_REQUEST, HOW_ATTEMPT_KEPT)
THROWN_HOWS = (HOW_ATTEMPT_DROPPED, HOW_DISCARDED, HOW_REWOUND)

CHECK_PASSED = "passed"
CHECK_FAILED = "failed"

SOURCE_WORK = "work"
SOURCE_BACKFILL = "backfill"
#: 28-c's nightly test. Shown apart and read by nothing else.
SOURCE_REPLAY = "replay"

#: The words (VOCABULARY.md).
LEAD = "In this folder:"
TOO_FEW = "too few to judge"

#: ``_ironjarvis_meta`` key: the backfill ran on this database.
BACKFILL_KEY = "coding_record_backfill"
#: Bounds of the one-time backfill (newest first).
BACKFILL_SESSIONS_MAX = 400
BACKFILL_EVENT_LINES = 5000

_LOCK = threading.Lock()
#: True inside :func:`fill_details` (28-b): :func:`note` then only gives an
#: existing row the facts it lacks and never writes a new one.
_FILL_ONLY: "contextvars.ContextVar[bool]" = contextvars.ContextVar("ij_coding_record_fill_only", default=False)
#: ``_ironjarvis_meta`` key: 28-b's one-time pass gave the rows already on
#: record their kind, time and usage.
DETAILS_KEY = "coding_record_details"


class CodingOutcome(SQLModel, table=True):
    """One piece of coding work in a folder and what became of it (28-a)."""

    __tablename__ = "codingoutcome"

    id: str = Field(default_factory=lambda: new_id("co"), primary_key=True)
    #: The folder the user PICKED (``harness/sessions.folder_key``): a branch
    #: session's copy of the folder never has its own.
    folder_key: str = Field(default="", index=True)
    #: That folder as it was spelled. The key folds case on every OS; the
    #: client wall does not on Linux, so chat asks the wall about every
    #: spelling on record (``settings/records_scoreboard``).
    folder: str = ""
    #: The Chat › Code thread id or the Build › Code session id.
    session_id: str = Field(default="", index=True)
    unit: str = UNIT_REPLY
    #: ``<session>:<turn>`` for a reply, ``<session>:<turn>:<attempt>`` for an
    #: attempt. Unique: one piece is one row.
    ref: str = Field(default="", unique=True)
    surface: str = SURFACE_CODE
    tool: str = ""
    provider: str = ""
    model: str = ""
    #: Iron Jarvis's own check: passed | failed | "" (none ran).
    checked: str = ""
    #: kept | thrown | "" (not decided yet).
    verdict: str = ""
    how: str = ""
    source: str = SOURCE_WORK
    local_only: bool = False
    app_version: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    #: A Build › Code rewind that put the files back threw this piece away:
    #: its before-rewind checkpoint's stamp (``checkpoints.restore``'s
    #: ``before``), so an Undo of THAT rewind puts it back (:func:`unrewound`).
    rewind_at: str = ""
    #: Next leaps 28-b: the kind of work (:func:`kind_of`, a fixed rule over
    #: the piece's changed files and its helpers' team roles): fix | feature
    #: | test, "" when neither says. NULL on a row from before the column.
    kind: str | None = None
    #: 28-b: how long the piece took, in seconds (the reply's own clock, an
    #: attempt's ``ms``, a Build › Code reply's message to its end). None =
    #: not known.
    seconds: float | None = None
    #: 28-b: what the piece used, three figures kept apart and NEVER added
    #: (:func:`usage_of_parts`): ``pay_usd`` (+ ``pay_measured``), ``plan_tokens``,
    #: ``free_tokens``, ``unpriced_tokens``. "" / NULL = not known.
    usage_json: str | None = None


# --------------------------------------------------------------------------- #
# keys
# --------------------------------------------------------------------------- #


def folder_key(folder: Any) -> str:
    """The record's key for a folder (the Build list's and the folder
    defaults' own key)."""
    from .sessions import folder_key as _fk

    return _fk(str(folder or ""))


def reply_ref(session_id: str, turn_id: str) -> str:
    return f"{session_id}:{turn_id}"


def attempt_ref(session_id: str, turn_id: str, attempt_id: str) -> str:
    return f"{session_id}:{turn_id}:{attempt_id}"


def _version() -> str:
    try:
        from .. import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return ""


def _checked(value: Any) -> str:
    return value if value in (CHECK_PASSED, CHECK_FAILED) else ""


# --------------------------------------------------------------------------- #
# 28-b: the kind of work, its time and what it used (pure)
# --------------------------------------------------------------------------- #

KIND_FIX = "fix"
KIND_FEATURE = "feature"
KIND_TEST = "test"
KINDS = (KIND_FIX, KIND_FEATURE, KIND_TEST)
#: The words (VOCABULARY.md).
KIND_WORDS = {KIND_FIX: "Small fix", KIND_FEATURE: "Feature", KIND_TEST: "Test work"}
#: A piece that changed this many files that are not tests is a feature;
#: fewer is a small fix. Fixed in code before any record was read.
FEATURE_FILES = 3
#: The team role whose pieces are test work (``agents/model_team.ROLES``).
TEST_ROLE = "test"
#: Files one piece's rule reads, at most.
KIND_PATHS_MAX = 400

#: A test file, by its folder or its name (any language's usual spelling).
_TEST_DIR = re.compile(r"(?:^|/)(?:tests?|__tests__|specs?|e2e|testing)/", re.IGNORECASE)
_TEST_NAME = re.compile(
    r"(?:^test_.+|.+_test\.[^./]+|.+\.(?:test|spec)\.[^./]+|conftest\.py)$",
    re.IGNORECASE,
)
#: A test class's file (``FooTest.java``, ``UserTests.cs``): a capital
#: ``Test`` after a capital-led name, CASE-SENSITIVE, so ``Latest.java``,
#: ``Contest.kt`` or ``Protest.swift`` are never test files.
_TEST_CLASS = re.compile(r"^[A-Z][A-Za-z0-9_]*Tests?\.(?i:java|kt|cs|swift|scala)$")

#: ``usage_json`` keys (:func:`usage_of_parts`).
PAY_USD = "pay_usd"
PAY_MEASURED = "pay_measured"
PLAN_TOKENS = "plan_tokens"
FREE_TOKENS = "free_tokens"
UNPRICED_TOKENS = "unpriced_tokens"


def is_test_path(path: Any) -> bool:
    """A test file, read by its name alone. Pure."""
    p = str(path or "").strip().replace("\\", "/")
    if not p:
        return False
    name = p.rsplit("/", 1)[-1]
    return bool(_TEST_DIR.search(p) or _TEST_NAME.match(name) or _TEST_CLASS.match(name))


def kind_of(paths: Iterable[Any], roles: Iterable[Any] = ()) -> str:
    """THE FIXED RULE (28-b), over the piece's changed files and the team
    roles its helpers worked as. Files known: every one a test file is
    ``test``; :data:`FEATURE_FILES` or more files that are not tests is
    ``feature``; fewer is ``fix``. No file known: a helper that worked as
    :data:`TEST_ROLE` and none that wrote code makes it ``test``; else ""
    (not said). Pure; never raises."""
    try:
        # One file once (case folded where the system folds it), read in its
        # OWN spelling: a test class's name is case-sensitive.
        seen: dict[str, str] = {}
        for raw in list(paths or ())[:KIND_PATHS_MAX]:
            p = str(raw or "").strip().replace("\\", "/")
            if p:
                seen.setdefault(os.path.normcase(p), p)
        if seen:
            other = [p for p in seen.values() if not is_test_path(p)]
            if not other:
                return KIND_TEST
            return KIND_FEATURE if len(other) >= FEATURE_FILES else KIND_FIX
        held = {str(r or "").strip().lower() for r in roles or ()}
        if TEST_ROLE in held and "code" not in held:
            return KIND_TEST
    except Exception:  # noqa: BLE001 — a rule that cannot read says nothing
        pass
    return ""


def _count(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0


def _money(value: Any) -> "float | None":
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) and v >= 0 else None


#: The names a model proxy's own routing table can describe (the fleet
#: registry's ``_node_id_for``: ``fleet-<node>``, ``custom``, ``ollama``).
#: Such a proxy may send a call on to a cloud service (v1.514.0 F9).
PROXY_PREFIX = "fleet-"
PROXY_NAMES = frozenset({"custom", "ollama"})


def may_be_a_proxy(provider: Any) -> bool:
    """True when ``provider`` names a server whose routing table may send a
    call on to a cloud service. Pure."""
    p = str(provider or "").strip().lower()
    return p.startswith(PROXY_PREFIX) or p in PROXY_NAMES


def _is_local(provider: str, model: str, manager: Any = None) -> bool:
    """FREE only on the user's own hardware, asked the way 46-a's What it
    cost asks (``usage_row_is_local`` WITH the providers manager, so a proxy
    whose table sends this model to a cloud service is not free). With no
    manager a name a proxy's table could describe is never said free: not
    known is safer than free."""
    try:
        from ..eval.usage_view import usage_row_is_local

        if manager is None and may_be_a_proxy(provider):
            return False
        return usage_row_is_local(str(provider or ""), str(model or ""), manager)
    except Exception:  # noqa: BLE001 — unsure: not free
        return False


def usage_part(provider: Any, model: Any, usage: Any, *, measured: bool = False,
               manager: Any = None) -> dict[str, Any]:
    """ONE model call's (or one reply's) usage, in the receipt's shape
    (``input_tokens``, ``output_tokens``, ``cost_usd`` only when known,
    ``list_price_equivalent``), sorted the way 46-a's What it cost sorts a
    usage row: the user's own hardware is FREE (tokens); a flat
    subscription's work is YOUR PLAN (tokens, NEVER money: its dollars are a
    list-price equivalent); anything else with a known price is PAY PER USE
    (money, ``measured`` only when the vendor's own figure); a price not
    known is counted apart as tokens, never as $0. ``manager`` (the
    providers manager) is asked whether a model proxy sent the call on to a
    cloud service (:func:`_is_local`). Pure; never raises."""
    u = usage if isinstance(usage, dict) else {}
    tokens = _count(u.get("input_tokens")) + _count(u.get("output_tokens"))
    if _is_local(str(provider or ""), str(model or ""), manager):
        return {FREE_TOKENS: tokens}
    if u.get("list_price_equivalent") is True:
        return {PLAN_TOKENS: tokens}
    cost = _money(u.get("cost_usd"))
    if cost is not None:
        return {PAY_USD: cost, PAY_MEASURED: bool(measured)}
    return {UNPRICED_TOKENS: tokens}


def usage_of_parts(parts: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """A piece's usage from its parts (:func:`usage_part`): each figure summed
    WITH ITS OWN KIND ONLY. Pay-per-use money is never added to a plan's
    tokens or a list-price equivalent; money is ``measured`` only when every
    paid part was. ``{}`` when no part says anything. Pure."""
    out: dict[str, Any] = {}
    measured = True
    for part in parts or ():
        if not isinstance(part, dict):
            continue
        if PAY_USD in part:
            out[PAY_USD] = round(float(out.get(PAY_USD, 0.0)) + float(part[PAY_USD]), 9)
            measured = measured and part.get(PAY_MEASURED) is True
        for key in (PLAN_TOKENS, FREE_TOKENS, UNPRICED_TOKENS):
            n = _count(part.get(key))
            if n or key in part:
                out[key] = int(out.get(key, 0)) + n
    if PAY_USD in out:
        out[PAY_MEASURED] = measured
    return out


def _seconds(value: Any, *, ms: bool = False) -> "float | None":
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value) / (1000.0 if ms else 1.0)
    return round(v, 3) if math.isfinite(v) and v >= 0 else None


def names_under(paths: Iterable[Any], roots: Iterable[Any] = ()) -> list[str]:
    """Each path as named from the folder down: an absolute path inside one
    of ``roots`` loses that root (a folder that itself sits under a "tests"
    folder never makes every file a test file); an absolute path outside
    them keeps only its file name; a relative path is kept. Pure."""
    def norm(value: str) -> str:
        return os.path.normcase(os.path.normpath(value)).replace("\\", "/")

    def own(value: str, key: str) -> str:
        """``value`` as the user spelled it (matched on ``key``)."""
        mine = os.path.normpath(value).replace("\\", "/")
        return mine if len(mine) == len(key) else key

    keys = []
    for r in roots or ():
        r = str(r or "").strip()
        if r:
            keys.append(norm(r).rstrip("/") + "/")
    out: list[str] = []
    for raw in paths or ():
        p = str(raw or "").strip()
        if not p:
            continue
        if not (p.startswith(("/", "\\")) or _DRIVE.match(p)):
            out.append(p)
            continue
        k = norm(p)
        o = own(p, k)
        hit = next((o[len(r):] for r in keys if k.startswith(r)), None)
        out.append(hit if hit is not None else o.rsplit("/", 1)[-1])
    return out


_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def chat_details(line: dict[str, Any], roots: Iterable[Any] = (), *,
                 manager: Any = None) -> "tuple[str, float | None, dict[str, Any]]":
    """``(kind, seconds, usage)`` of a Chat › Code reply line: its files
    (``documents``: what its own file tools made or changed) and its
    helpers' roles; its own clock (``timing.ms``, else ``endedAt -
    startedAt``); each billed call (``calls``) and each helper's usage,
    sorted by :func:`usage_part` (an older line with no ``calls``: the
    reply's ``usage`` and served provider). Pure; never raises."""
    try:
        if not isinstance(line, dict):
            return "", None, {}
        helpers = [h for h in line.get("helpers") or [] if isinstance(h, dict)]
        kind = kind_of(names_under([p for p in line.get("documents") or [] if isinstance(p, str)], roots),
                       [h.get("role") for h in helpers])
        timing = line.get("timing") if isinstance(line.get("timing"), dict) else {}
        secs = _seconds(timing.get("ms"), ms=True)
        if secs is None and isinstance(timing.get("startedAt"), int) and isinstance(timing.get("endedAt"), int):
            secs = _seconds(timing["endedAt"] - timing["startedAt"], ms=True)
        parts: list[dict[str, Any]] = []
        calls = [c for c in line.get("calls") or [] if isinstance(c, dict) and isinstance(c.get("usage"), dict)]
        if calls:
            parts += [usage_part(c.get("provider"), c.get("model"), c["usage"], manager=manager) for c in calls]
        elif isinstance(line.get("usage"), dict):
            route = line.get("route") if isinstance(line.get("route"), dict) else {}
            parts.append(usage_part(route.get("provider"), route.get("model"), line["usage"], manager=manager))
        parts += [usage_part(h.get("provider"), h.get("model"), h["usage"], manager=manager)
                  for h in helpers if isinstance(h.get("usage"), dict)]
        return kind, secs, usage_of_parts(parts)
    except Exception:  # noqa: BLE001 — details never break a record
        return "", None, {}


def attempt_details(item: dict[str, Any], *, manager: Any = None) -> "tuple[str, float | None, dict[str, Any]]":
    """``(kind, seconds, usage)`` of one attempt on its card: its files, its
    ``ms``, its usage with the provider that served it. Pure; never raises."""
    try:
        provider = item.get("served_provider") or item.get("provider")
        model = item.get("served_model") or item.get("model")
        usage = usage_of_parts([usage_part(provider, model, item["usage"], manager=manager)]) \
            if isinstance(item.get("usage"), dict) else {}
        return (kind_of([f for f in item.get("files") or [] if isinstance(f, str)]),
                _seconds(item.get("ms"), ms=True), usage)
    except Exception:  # noqa: BLE001
        return "", None, {}


def _iso(value: Any) -> "datetime | None":
    if isinstance(value, datetime):
        when = value
    elif isinstance(value, str) and value.strip():
        try:
            when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _billed_per_use(ev: dict[str, Any]) -> bool:
    """True only when the tool's own event says its cost was billed per use:
    ``per_use`` (Claude Code on a pay-per-use key), or an event stored before
    that mark, where Claude Code set ``cost_reported_by`` on such a key only.
    Pi and the ACP tools (OpenCode, Grok, Antigravity) price every call from
    their own tables and cannot tell a plan from a key: never per use."""
    if ev.get("per_use") is True:
        return True
    return "per_use" not in ev and str(ev.get("cost_reported_by") or "").strip() == "Claude Code"


def hosted_usage(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """A Build › Code reply's usage from its own ``usage`` events (``input``,
    ``output``, ``cost_usd?``, ``list_price``, ``per_use?``): the tool's plan
    (its dollars a list-price equivalent: tokens only); PAY PER USE (money,
    measured) only when the event says the cost was billed per use
    (:func:`_billed_per_use`); any other figure (a tool that prices calls
    from its own table, plan or key unknown) is tokens with no price, never
    money. Pure; never raises."""
    parts: list[dict[str, Any]] = []
    try:
        for ev in events or ():
            if not isinstance(ev, dict) or ev.get("type") != "usage":
                continue
            tokens = _count(ev.get("input")) + _count(ev.get("output"))
            cost = _money(ev.get("cost_usd"))
            if ev.get("list_price") is True:
                parts.append({PLAN_TOKENS: tokens})
            elif cost is not None and _billed_per_use(ev):
                parts.append({PAY_USD: cost, PAY_MEASURED: True})
            else:
                parts.append({UNPRICED_TOKENS: tokens})
    except Exception:  # noqa: BLE001
        return {}
    return usage_of_parts(parts)


def hosted_seconds(events: Iterable[dict[str, Any]], started: Any = None, ended: Any = None) -> "float | None":
    """A Build › Code reply's length: ``started`` (the turn's own start, else
    its first event's ``at``) to ``ended`` (its ``done``'s ``at``). None when
    either is not known. Pure."""
    evs = [e for e in events or () if isinstance(e, dict)]
    begin = _iso(started) or next((t for t in (_iso(e.get("at")) for e in evs) if t is not None), None)
    end = _iso(ended) or next((_iso(e.get("at")) for e in reversed(evs) if e.get("type") == "done"), None)
    if begin is None or end is None:
        return None
    return _seconds((end - begin).total_seconds())


def _usage_text(usage: Any) -> str:
    if not isinstance(usage, dict) or not usage:
        return ""
    try:
        return json.dumps(usage, sort_keys=True)[:2000]
    except (TypeError, ValueError):
        return ""


def usage_of(row: Any) -> dict[str, Any]:
    """A row's ``usage_json`` read back (``{}`` when not known). Pure."""
    raw = getattr(row, "usage_json", None)
    if not raw:
        return {}
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# --------------------------------------------------------------------------- #
# writes (BLOCKING, never raise)
# --------------------------------------------------------------------------- #


def note(engine: Any, *, session_id: str, ref: str, folder: str, surface: str, tool: str,
         unit: str = UNIT_REPLY, provider: str = "", model: str = "", checked: str = "",
         verdict: str = "", how: str = "", source: str = SOURCE_WORK,
         local_only: bool = False, kind: str = "", seconds: "float | None" = None,
         usage: "dict[str, Any] | None" = None) -> bool:
    """One piece of work, ONCE per ``ref``. A row that exists only takes a
    ``checked`` it did not have yet (a check that finished after the reply
    was noted) and, 28-b, a ``kind``, ``seconds`` or ``usage`` it did not
    have yet (a check's row written before the reply's end was read); its
    verdict is never changed here. True when a row was written. BLOCKING;
    never raises."""
    key = folder_key(folder)
    if engine is None or not key or not ref or not session_id:
        return False
    kind = kind if kind in KINDS else ""
    secs = _seconds(seconds)
    used = _usage_text(usage)
    try:
        with _LOCK, session_scope(engine) as db:
            row = db.exec(select(CodingOutcome).where(CodingOutcome.ref == ref)).first()
            if row is not None:
                if _fill(row, checked=_checked(checked), kind=kind, seconds=secs, usage_json=used):
                    db.add(row)
                    db.commit()
                return False
            if _FILL_ONLY.get():
                return False  # 28-b's one-time pass gives facts, never a new piece
            decided = verdict in (KEPT, THROWN)
            db.add(CodingOutcome(
                folder_key=key, folder=str(folder or "").strip()[:4096],
                session_id=str(session_id)[:200], unit=unit if unit in UNITS else UNIT_REPLY,
                ref=str(ref)[:400], surface=surface if surface in (SURFACE_CODE, SURFACE_TOOL) else SURFACE_CODE,
                tool=str(tool or "")[:60], provider=str(provider or "")[:120], model=str(model or "")[:200],
                checked=_checked(checked), verdict=verdict if decided else "", how=str(how or "")[:40] if decided else "",
                source=source if source in (SOURCE_WORK, SOURCE_BACKFILL, SOURCE_REPLAY) else SOURCE_WORK,
                local_only=bool(local_only), app_version=_version(),
                decided_at=utcnow() if decided else None,
                kind=kind, seconds=secs, usage_json=used,
            ))
            db.commit()
            return True
    except IntegrityError:
        return False  # written meanwhile (the unique ref): one piece, one row
    except Exception:  # noqa: BLE001 — a record never breaks the work
        log.warning("the coding record could not note %s", ref, exc_info=True)
        return False


def _fill(row: Any, *, checked: str = "", kind: str = "", seconds: "float | None" = None,
          usage_json: str = "") -> bool:
    """Give ``row`` each fact it does not have yet (never one it has: the
    first reading stands). Called with the row read under :data:`_LOCK` in
    the same transaction that writes it. True when anything changed."""
    changed = False
    if checked and not row.checked:
        row.checked, changed = checked, True
    if kind and not row.kind:
        row.kind, changed = kind, True
    if seconds is not None and row.seconds is None:
        row.seconds, changed = seconds, True
    if usage_json and not row.usage_json:
        row.usage_json, changed = usage_json, True
    return changed


def settle_session(engine: Any, session_id: str, verdict: str, how: str) -> int:
    """A session-level press (Commit, Open a pull request, Merge, Discard):
    every UNDECIDED reply row of that session takes ``verdict``. A row
    already decided keeps its verdict (a second press counts nothing twice).
    Attempt rows are decided by Keep and Discard all only. Returns how many
    were settled. BLOCKING; never raises."""
    if engine is None or not session_id or verdict not in (KEPT, THROWN):
        return 0
    try:
        with _LOCK, session_scope(engine) as db:
            rows = db.exec(select(CodingOutcome).where(
                CodingOutcome.session_id == str(session_id),
                CodingOutcome.verdict == "",
                col(CodingOutcome.unit).in_((UNIT_REPLY, UNIT_NIGHT)),
                CodingOutcome.source != SOURCE_REPLAY,
            )).all()
            now = utcnow()
            for row in rows:
                row.verdict, row.how, row.decided_at = verdict, str(how or "")[:40], now
                db.add(row)
            db.commit()
            return len(rows)
    except Exception:  # noqa: BLE001 — a record never breaks the press
        log.warning("the coding record could not settle session %s", session_id, exc_info=True)
        return 0


def has_git(folder: Any) -> bool:
    """Can work in ``folder`` ever be KEPT? Only in a git repository (git on
    PATH and a ``.git`` in the folder or above it, read by name: no
    subprocess). Elsewhere no Commit, merge, pull request or kept attempt
    exists, so the record decides nothing there (:func:`rewound`). Never
    raises."""
    where = str(folder or "").strip()
    if not where:
        return False
    try:
        from . import branches as B

        return B.git_path() is not None and B._inside_a_repo(Path(where))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return False


def rewound(engine: Any, session_id: str, turn_ids: Iterable[str], *, undo_key: str = "") -> int:
    """A rewind put these replies' files back: each one's UNDECIDED row is
    thrown (``rewound``). ``undo_key``: the Build › Code rewind's own
    before-rewind stamp, kept on each row it threw so :func:`unrewound` can
    take exactly that rewind back. A row of a folder that is not a git
    repository is left not decided (:func:`has_git`: there nothing can be
    kept, so a rewind alone would only ever count throw-aways). BLOCKING;
    never raises."""
    refs = [reply_ref(str(session_id), str(t)) for t in turn_ids or () if str(t or "").strip()]
    if engine is None or not session_id or not refs:
        return 0
    try:
        with _LOCK, session_scope(engine) as db:
            rows = db.exec(select(CodingOutcome).where(
                col(CodingOutcome.ref).in_(refs), CodingOutcome.verdict == "",
            )).all()
            keepable: dict[str, bool] = {}
            for row in rows:
                if row.folder not in keepable:
                    keepable[row.folder] = has_git(row.folder)
            rows = [r for r in rows if keepable[r.folder]]
            now = utcnow()
            for row in rows:
                row.verdict, row.how, row.decided_at = THROWN, HOW_REWOUND, now
                row.rewind_at = str(undo_key or "")[:80]
                db.add(row)
            db.commit()
            return len(rows)
    except Exception:  # noqa: BLE001 — a record never breaks the rewind
        log.warning("the coding record could not mark a rewind of %s", session_id, exc_info=True)
        return 0


def unrewound(engine: Any, session_id: str, undo_key: str) -> int:
    """Build › Code's Undo rewind put the files of the rewind ``undo_key``
    back: the rows THAT rewind threw away are not decided again (verdict,
    how and decided_at cleared). A row decided any other way, or thrown by
    another rewind, is never touched. BLOCKING; never raises."""
    key = str(undo_key or "")
    if engine is None or not session_id or not key:
        return 0
    try:
        with _LOCK, session_scope(engine) as db:
            rows = db.exec(select(CodingOutcome).where(
                CodingOutcome.session_id == str(session_id), CodingOutcome.how == HOW_REWOUND,
                CodingOutcome.rewind_at == key,
            )).all()
            for row in rows:
                row.verdict, row.how, row.decided_at, row.rewind_at = "", "", None, ""
                db.add(row)
            db.commit()
            return len(rows)
    except Exception:  # noqa: BLE001 — a record never breaks the undo
        log.warning("the coding record could not take back a rewind of %s", session_id, exc_info=True)
        return 0


# --------------------------------------------------------------------------- #
# Chat › Code seams
# --------------------------------------------------------------------------- #


def _chat_row(engine: Any, thread_id: str) -> Any:
    from . import sessions as S

    return S.get_row(engine, thread_id)


def _chat_facts(row: Any) -> "tuple[str, dict[str, Any], bool]":
    """``(picked folder, setup, local_only)`` of a Chat › Code session."""
    from . import sessions as S

    setup = S._setup(row)  # noqa: SLF001
    return S.checkout_of(row), setup, bool(setup.get("local_only"))


def _night_thread(engine: Any, thread_id: str) -> bool:
    try:
        from .night import NightTaskRecord

        with session_scope(engine) as db:
            return db.exec(select(NightTaskRecord.id).where(NightTaskRecord.thread_id == str(thread_id))).first() \
                is not None
    except Exception:  # noqa: BLE001 — no night table yet: not a night task
        return False


def _served(line: dict[str, Any], setup: dict[str, Any]) -> tuple[str, str]:
    """The provider and model that SERVED a reply (its route), else the
    session's own pick."""
    route = line.get("route") if isinstance(line.get("route"), dict) else {}
    provider = str(route.get("provider") or setup.get("provider") or "")
    model = str(route.get("model") or setup.get("model") or "")
    return provider, model


def reply_changed(line: dict[str, Any]) -> bool:
    """A Chat › Code reply CHANGED FILES when its line keeps a finish record
    (the finish check runs only after a reply that changed files, through
    the journal or the folder's own snapshot; a folder that turned the check
    off keeps ``{"off": "folder"}``). An attempts turn's own line is not a
    piece: its attempts are. Pure."""
    from .attempts import LINE_KEY
    from .finish import saved_record

    if not isinstance(line, dict) or isinstance(line.get(LINE_KEY), dict):
        return False
    return saved_record(line.get("finish")) is not None


def _check_of(line: dict[str, Any]) -> str:
    from .finish import saved_record

    fin = saved_record(line.get("finish")) or {}
    return _checked(fin.get("tests"))


def note_chat_reply(engine: Any, thread_id: str, turn_id: str, line: dict[str, Any], *,
                    source: str = SOURCE_WORK, verdict: str = "", how: str = "",
                    manager: Any = None) -> bool:
    """A Chat › Code reply's line was saved (``routes/build._record_turn_end``):
    a reply that changed files is one piece. ``manager``: the providers
    manager its usage is sorted with (:func:`usage_part`). BLOCKING; never
    raises."""
    try:
        if not reply_changed(line):
            return False
        row = _chat_row(engine, thread_id)
        if row is None:
            return False
        folder, setup, local_only = _chat_facts(row)
        provider, model = _served(line, setup)
        from . import sessions as S

        kind, secs, usage = chat_details(line, (S.folder_of(row), folder), manager=manager)
        return note(
            engine, session_id=thread_id, ref=reply_ref(thread_id, turn_id), folder=folder,
            surface=SURFACE_CODE, tool=TOOL_JARVIS,
            unit=UNIT_NIGHT if _night_thread(engine, thread_id) else UNIT_REPLY,
            provider=provider, model=model, checked=_check_of(line), local_only=local_only,
            source=source, verdict=verdict, how=how, kind=kind, seconds=secs, usage=usage,
        )
    except Exception:  # noqa: BLE001 — a record never breaks a reply
        log.warning("the coding record could not read reply %s of %s", turn_id, thread_id, exc_info=True)
        return False


def _counted_items(card: dict[str, Any]) -> list[dict[str, Any]]:
    """The attempts of a card that are pieces of work: each that changed
    files (an attempt that changed nothing cannot be kept)."""
    return [it for it in card.get("items") or [] if isinstance(it, dict) and it.get("id") and it.get("files")]


def note_attempts(engine: Any, thread_id: str, turn_id: str, card: dict[str, Any], *,
                  kept_id: str = "", dropped: "Iterable[str] | None" = None,
                  source: str = SOURCE_WORK, manager: Any = None) -> int:
    """Keep (``kept_id``) or Discard all (``dropped``) on an attempts card:
    the kept attempt is kept, every other one that changed files and was
    let go is thrown. A second press finds the rows written. BLOCKING; never
    raises."""
    try:
        row = _chat_row(engine, thread_id)
        if row is None or not isinstance(card, dict) or card.get("from_session"):
            return 0
        folder, setup, local_only = _chat_facts(row)
        gone = {str(i) for i in dropped or ()}
        n = 0
        for it in _counted_items(card):
            aid = str(it.get("id"))
            if kept_id and aid == kept_id:
                verdict, how = KEPT, HOW_ATTEMPT_KEPT
            elif (kept_id and aid != kept_id) or aid in gone:
                verdict, how = THROWN, HOW_ATTEMPT_DROPPED
            else:
                continue
            kind, secs, usage = attempt_details(it, manager=manager)
            n += int(note(
                engine, session_id=thread_id, ref=attempt_ref(thread_id, turn_id, aid), folder=folder,
                surface=SURFACE_CODE, tool=TOOL_JARVIS, unit=UNIT_ATTEMPT,
                provider=str(it.get("served_provider") or it.get("provider") or setup.get("provider") or ""),
                model=str(it.get("served_model") or it.get("model") or ""),
                checked=_checked(it.get("tests")), verdict=verdict, how=how, local_only=local_only, source=source,
                kind=kind, seconds=secs, usage=usage,
            ))
        return n
    except Exception:  # noqa: BLE001 — a record never breaks Keep
        log.warning("the coding record could not note the attempts of %s", thread_id, exc_info=True)
        return 0


# --------------------------------------------------------------------------- #
# Chat › Code in the folder directly: the user's own commit keeps the work
# --------------------------------------------------------------------------- #

#: Bounds of one read: the newest undecided replies looked at, the files
#: named across them (a reply whose files do not all fit waits for a later
#: read) and the commits read back.
OWN_COMMIT_ROWS_MAX = 60
OWN_COMMIT_PATHS_MAX = 120
OWN_COMMIT_LOG_MAX = 300
#: Sessions read from the ledger for the "did a coding model commit?" guard
#: (more decide nothing).
OWN_COMMIT_CALLS_MAX = 500
#: Ledger rows one read of that guard takes, newest first, through the
#: ledger's ``created_at`` index: a reply that ended before the rows read is
#: not decided by that read.
OWN_COMMIT_LEDGER_MAX = 5000


def _naive(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _documents_by_turn(row: Any) -> dict[str, list[str]]:
    """``{turn id: the ABSOLUTE paths its reply line names}`` (``documents``:
    the files the reply's own file tools made or changed, both lanes'
    ``made_docs``). A reply that changed files only through a command names
    none. Pure."""
    from . import sessions as S

    out: dict[str, list[str]] = {}
    for m in S._messages(row):  # noqa: SLF001
        if m.get("role") != "assistant" or not m.get("turnId"):
            continue
        docs = [str(p) for p in m.get("documents") or [] if isinstance(p, str) and p.strip()]
        if docs:
            out.setdefault(str(m["turnId"]), []).extend(docs)
    return out


def _when(value: Any) -> "datetime | None":
    """A ledger time read back through an aggregate (a datetime, or SQLite's
    text of one), naive UTC; else None."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return _naive(value)


def _may_commit(table: Any) -> list[Any]:
    """The filter of a call that may have committed: its arguments name
    ``commit`` and it is neither read-only nor a journaled file write."""
    from sqlalchemy import func

    rev = func.lower(func.coalesce(table.reversibility, ""))
    return [col(table.args_json).contains("commit"), rev.not_in(("readonly", "reversible"))]


def _threads_of(db: Any, at_by_session: dict[str, datetime]) -> dict[str, datetime]:
    """``{Chat › Code thread: the newest time}`` of ledger sessions: a
    ``build:<thread>`` session is its thread's; a helper's run carries the
    thread it works for (``options["build_session"]``, as
    ``rewind._helper_names``; one level is every level). Any other session is
    no Chat › Code session's. BLOCKING."""
    from sqlalchemy import case, func

    from ..core.models import Session
    from .helpers import BUILD_SESSION_OPTION, build_thread_of

    latest: dict[str, datetime] = {}
    others: dict[str, datetime] = {}
    for sid, when in at_by_session.items():
        thread = build_thread_of(sid)
        if thread:
            latest[thread] = max(latest.get(thread, when), when)
        else:
            others[sid] = when
    if others:
        options = case((func.json_valid(Session.options_json) == 1, Session.options_json), else_="{}")
        for hid, thread in db.exec(
            select(Session.id, func.json_extract(options, f"$.{BUILD_SESSION_OPTION}"))
            .where(col(Session.id).in_(list(others)))
        ).all():
            thread = str(thread or "").strip()
            if thread:
                when = others[str(hid)]
                latest[thread] = max(latest.get(thread, when), when)
    return latest


def _of_folder(engine: Any, key: str, latest: dict[str, datetime]) -> "datetime | None":
    """The newest time of the threads in ``latest`` that are sessions of the
    folder ``key`` (its working folder, or its checkout for a session on its
    own branch); a thread whose row is gone counts (its folder can no longer
    be read). BLOCKING."""
    from . import sessions as S

    newest: "datetime | None" = None
    for thread, when in latest.items():
        row = _chat_row(engine, thread)
        if row is not None and key not in (folder_key(S.folder_of(row)), folder_key(S.checkout_of(row))):
            continue  # a session of another folder
        newest = when if newest is None or when > newest else newest
    return newest


def _folder_model_commit_at(engine: Any, key: str, since: datetime) -> "datetime | None":
    """The newest time, at or after ``since``, that Iron Jarvis's coding model
    (or one of its helpers) of ANY Chat › Code session of the folder ``key``
    ran something that may have committed: a call that is neither read-only
    nor a journaled file write and whose arguments name ``commit`` (a command,
    code, a program). A commit made by a model is not the user's press, and a
    ``git commit -a`` run by one session's model commits every session's work
    in the folder.

    The ledger is read first, so EVERY session of the folder is asked: one
    with no reply of its own on record (a fresh session asked "commit my
    changes"), one with a reply running now, one on its own branch (a merge
    brings its commits). A session whose row is gone is counted (its folder
    can no longer be read). A call still RUNNING (its intent row: started,
    no ledger row yet; ``git commit -am x && pytest``, a long hook) counts as
    a commit now (``datetime.max``): nothing is decided while it runs.

    Bounded: one read takes the newest :data:`OWN_COMMIT_LEDGER_MAX` ledger
    rows since ``since`` through the ``created_at`` index (never a walk of the
    whole ledger, which keeps 90 days); when the window holds more, the
    oldest row read counts as a commit, so a reply that ended before it is
    not decided by this read. More sessions than one read holds
    (:data:`OWN_COMMIT_CALLS_MAX`) count as a commit after every reply:
    nothing is decided rather than something wrongly. None when no model
    committed. BLOCKING."""
    from ..core.models import ToolIntent, ToolInvocation

    with session_scope(engine) as db:
        # Running now: the intent table is empty whenever nothing runs.
        running = db.exec(
            select(ToolIntent.session_id).where(*_may_commit(ToolIntent)).distinct()
            .limit(OWN_COMMIT_CALLS_MAX + 1)
        ).all()
        if len(running) > OWN_COMMIT_CALLS_MAX:
            return datetime.max
        running_threads = _threads_of(db, {str(s): datetime.max for s in running})
        # The window's edge: the row past the newest OWN_COMMIT_LEDGER_MAX
        # (read off the index alone).
        edge = _when(db.exec(
            select(ToolInvocation.created_at).where(ToolInvocation.created_at >= since)
            .order_by(col(ToolInvocation.created_at).desc())
            .offset(OWN_COMMIT_LEDGER_MAX).limit(1)
        ).first())
        floor = since if edge is None else edge
        got = db.exec(
            select(ToolInvocation.session_id, ToolInvocation.created_at)
            .where(ToolInvocation.created_at >= floor)
            .where(*_may_commit(ToolInvocation))
        ).all()
        at_by_session: dict[str, datetime] = {}
        for sid, at in got:
            when = _when(at) or floor
            at_by_session[str(sid)] = max(at_by_session.get(str(sid), when), when)
        if len(at_by_session) > OWN_COMMIT_CALLS_MAX:
            return datetime.max
        latest = _threads_of(db, at_by_session)
    if running_threads and _of_folder(engine, key, running_threads) is not None:
        return datetime.max
    newest = _of_folder(engine, key, latest)
    if edge is not None:
        newest = floor if newest is None or newest < floor else newest
    return newest


def _path_key(rel: str) -> str:
    return os.path.normcase(str(rel)).replace("\\", "/")


def _committed_refs(where: str, wanted: list[tuple[str, datetime, list[str]]]) -> list[str]:
    """Of ``wanted`` (ref, the reply's end, its absolute paths), the refs
    whose every file INSIDE the repository has nothing uncommitted now and
    was changed by a commit on the current branch made at or after the
    reply ended. Three git reads (optional locks off), each bounded.
    BLOCKING."""
    from . import branches as B

    top_r = B._g(["rev-parse", "--show-toplevel"], where, reads=True)  # noqa: SLF001
    if not top_r.ok or not top_r.out.strip():
        return []
    top = top_r.out.strip()
    rels_of: dict[str, list[str]] = {}
    specs: dict[str, str] = {}
    for ref, _at, paths in wanted:
        rels: list[str] = []
        for p in paths:
            try:
                rel = os.path.relpath(p, top).replace("\\", "/")
            except ValueError:
                continue  # another drive: outside the repository
            if rel.startswith("../") or rel == ".." or os.path.isabs(rel):
                continue  # outside the repository: no commit decides it
            rels.append(rel)
        new = [r for r in rels if _path_key(r) not in specs]
        if not rels or len(specs) + len(new) > OWN_COMMIT_PATHS_MAX:
            continue  # nothing to read, or a later read (the bound)
        for r in new:
            specs[_path_key(r)] = r
        rels_of[ref] = [_path_key(r) for r in rels]
    if not rels_of:
        return []
    pathspecs = [f":(literal){r}" for r in specs.values()]
    st = B._g(["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *pathspecs], top,  # noqa: SLF001
              reads=True)
    if not st.ok:
        return []
    dirty: set[str] = set()
    parts = st.out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        dirty.add(_path_key(entry[3:]))
        if entry[:1] in ("R", "C") and i < len(parts):
            dirty.add(_path_key(parts[i]))  # the rename's old name
            i += 1
    lg =B._g(["log", "--no-renames", "--name-only", "--format=%x1e%ct", "-n", str(OWN_COMMIT_LOG_MAX),  # noqa: SLF001
               "HEAD", "--", *pathspecs], top, reads=True)
    if not lg.ok:
        return []
    newest: dict[str, int] = {}
    for rec in lg.out.split("\x1e"):
        lines = [ln.strip() for ln in rec.strip("\n").splitlines()]
        if not lines or not lines[0]:
            continue
        try:
            at = int(lines[0])
        except ValueError:
            continue
        for name in lines[1:]:
            if name:
                key = _path_key(name)
                newest[key] = max(newest.get(key, at), at)
    out = []
    for ref, at, _paths in wanted:
        keys = rels_of.get(ref)
        if not keys:
            continue
        floor = int(at.replace(tzinfo=timezone.utc).timestamp())
        if all(k not in dirty and newest.get(k, -1) >= floor for k in keys):
            out.append(ref)
    return out


def keep_own_commits(engine: Any, folder: str) -> int:
    """A Chat › Code session that works in the folder DIRECTLY (no branch of
    its own: the default since v1.452.0) has no Commit, pull request, Merge
    or Discard of Iron Jarvis's, so the user's OWN commit decides its work.
    Each undecided reply row of such a session in ``folder`` is KEPT
    (``committed``) when every file its reply line names (inside the
    repository) has nothing uncommitted now AND was changed by a commit on
    the folder's current branch made at or after that reply ended.

    Never kept by it: a reply that names no file (it changed files only
    through a command), a reply of a session with a reply RUNNING now, a reply
    after which the coding model or a helper of ANY Chat › Code session of
    the folder ran something naming ``commit``, or while such a call is still
    running (that commit may be the model's, not the user's press:
    :func:`_folder_model_commit_at`), a night
    task's reply (Iron Jarvis's own night commit), a session on its own branch
    (its own presses decide), a folder that is not a git repository, a
    reply from before this release (a ``backfill`` row: its time is the first
    start, not the reply's end, so no commit can be judged against it) or a
    rehearsal's (``replay``). All of those stay not decided. Read when the
    model menu opens (``GET /build/scoreboard``) and by chat's
    ``coding_record``, before the counts. BLOCKING (git reads); never
    raises."""
    key = folder_key(folder)
    if engine is None or not key:
        return 0
    try:
        with session_scope(engine) as db:
            got = db.exec(
                select(CodingOutcome.ref, CodingOutcome.session_id, CodingOutcome.created_at)
                .where(CodingOutcome.folder_key == key, CodingOutcome.surface == SURFACE_CODE,
                       CodingOutcome.unit == UNIT_REPLY, CodingOutcome.verdict == "",
                       CodingOutcome.source == SOURCE_WORK)
                .order_by(col(CodingOutcome.created_at).desc()).limit(OWN_COMMIT_ROWS_MAX)
            ).all()
        if not got:
            return 0
        from ..core.turns import TURNS
        from . import sessions as S

        running = TURNS.thread_states()
        by_session: dict[str, list[tuple[str, datetime]]] = {}
        for ref, sid, at in got:
            when = _naive(at)
            if when is not None and str(sid) not in running:
                by_session.setdefault(str(sid), []).append((str(ref), when))
        candidates: list[tuple[str, datetime, list[str]]] = []
        where = ""
        for sid, refs in by_session.items():
            row = _chat_row(engine, sid)
            if row is None or S.git_of(row) is not None:
                continue  # gone, or on its own branch (its presses decide)
            here = S.folder_of(row)
            if folder_key(here) != key or not has_git(here):
                continue
            docs = _documents_by_turn(row)
            for ref, at in refs:
                paths = docs.get(ref[len(sid) + 1:]) or []
                if paths:
                    candidates.append((ref, at, paths))
            where = where or here
        if not candidates:
            return 0
        # Every folder session's model is asked, read from the ledger and not
        # from the candidates: a `git commit -a` run by one session's model
        # commits another session's work too, and that session may have no
        # reply on record or a reply running now.
        since = min(at for _r, at, _p in candidates)
        model_commit = _folder_model_commit_at(engine, key, since)
        wanted = [c for c in candidates if model_commit is None or model_commit < c[1]]
        if not wanted:
            return 0
        kept = _committed_refs(where, wanted)
        if not kept:
            return 0
        with _LOCK, session_scope(engine) as db:
            rows = db.exec(select(CodingOutcome).where(
                col(CodingOutcome.ref).in_(kept), CodingOutcome.verdict == "",
            )).all()
            now = utcnow()
            for row in rows:
                row.verdict, row.how, row.decided_at = KEPT, HOW_COMMITTED, now
                db.add(row)
            db.commit()
            return len(rows)
    except Exception:  # noqa: BLE001 — a record never breaks the menu
        log.warning("the coding record could not read the commits in %s", key, exc_info=True)
        return 0


# --------------------------------------------------------------------------- #
# Build › Code seams
# --------------------------------------------------------------------------- #


def _hosted_row(engine: Any, sid: str) -> Any:
    from ..hosted import store

    return store.get(engine, sid)


#: Build › Code: the tool and model each message was SENT to, by
#: ``(session, turn)`` (``hosted/service._start_turn_in``, where the session
#: row is in hand). Iron Jarvis's check of a reply ends up to
#: ``proof.TIMEOUT_S`` after it, and a tool or model switched meanwhile must
#: not take that reply's credit. A running reply refuses a tool switch, so
#: this is also the tool at the reply's end. In this process only (a check
#: never outlives it, ``proof.stop_all``); bounded, the oldest goes first.
WRITERS_MAX = 512
_WRITERS: "OrderedDict[tuple[str, str], tuple[str, str]]" = OrderedDict()
_WRITERS_LOCK = threading.Lock()


def sent_to(sid: str, turn_id: str, tool: Any, model: Any) -> None:
    """A Build › Code message was sent to ``tool`` / ``model`` ("" = the
    tool's own default). Never raises; never waits."""
    try:
        k = (str(sid or ""), str(turn_id or ""))
        if not k[0] or not k[1]:
            return
        with _WRITERS_LOCK:
            _WRITERS[k] = (str(tool or ""), str(model or ""))
            _WRITERS.move_to_end(k)
            while len(_WRITERS) > WRITERS_MAX:
                _WRITERS.popitem(last=False)
    except Exception:  # noqa: BLE001 — a record never breaks a send
        log.debug("the coding record could not keep a message's tool", exc_info=True)


def writer_of(sid: str, turn_id: str) -> "tuple[str, str] | None":
    """The tool and model the message ``turn_id`` was sent to, or None when
    this process did not send it (a reply rejoined after a restart)."""
    with _WRITERS_LOCK:
        return _WRITERS.get((str(sid or ""), str(turn_id or "")))


def hosted_changed(events: list[dict[str, Any]], folder: str) -> bool:
    """A Build › Code reply changed files IN THE SESSION'S FOLDER when the
    tool's OWN finished edit/write steps of that message say so
    (``panes.tool_paths``; pure, so a reply's end pays no git read). A step
    whose file lies outside the folder (a scratch file in the temp folder,
    the tool's own plan or memory file in its home) changes nothing the
    session's Commit, Merge or Discard decide: not counted. ``folder`` is
    where the session works (a branch session's own copy). Pure."""
    import os

    from ..hosted import panes as PN

    where = str(folder or "").strip()
    if not where:
        return False
    try:
        root = os.path.normcase(os.path.normpath(where))
        inside = root.rstrip("\\/") + os.sep
        return any(k.startswith(inside) for k in PN.tool_paths(list(events or []), where))
    except Exception:  # noqa: BLE001
        return False


def note_hosted_reply(engine: Any, sid: str, turn_id: str, *, checked: str = "",
                      source: str = SOURCE_WORK, verdict: str = "", how: str = "",
                      tool: "str | None" = None, model: "str | None" = None,
                      kind: str = "", seconds: "float | None" = None,
                      usage: "dict[str, Any] | None" = None) -> bool:
    """A Build › Code reply that changed files is one piece (its tool and the
    model the session chose: "" is the tool's own default). ``tool`` /
    ``model``: the tool and model the message was sent to (:func:`writer_of`),
    or the backfill's own reading of an older message (the tool its user
    event names); else the session's as they are now. BLOCKING; never
    raises."""
    try:
        row = _hosted_row(engine, sid)
        if row is None or not turn_id or getattr(row, "handed_from", None) or getattr(row, "council_of", None):
            return False  # (a helper's work is its lead session's, decided there)
        from ..hosted import session_git as SG

        return note(
            engine, session_id=sid, ref=reply_ref(sid, turn_id), folder=SG.checkout_of(row),
            surface=SURFACE_TOOL, tool=str(getattr(row, "harness", "") or "") if tool is None else str(tool),
            model=str(getattr(row, "model", "") or "") if model is None else str(model),
            checked=checked, source=source, verdict=verdict, how=how, kind=kind, seconds=seconds, usage=usage,
        )
    except Exception:  # noqa: BLE001 — a record never breaks a reply
        log.warning("the coding record could not read Build › Code reply %s", turn_id, exc_info=True)
        return False


def hosted_details(events: list[dict[str, Any]], folder: str, started: Any = None,
                   ended: Any = None) -> "tuple[str, float | None, dict[str, Any]]":
    """``(kind, seconds, usage)`` of a Build › Code reply (28-b): the files
    its own finished edit/write steps changed inside ``folder``, its length
    (:func:`hosted_seconds`) and its ``usage`` events (:func:`hosted_usage`).
    Pure; never raises."""
    try:
        from ..hosted import panes as PN

        where = str(folder or "").strip()
        inside: list[str] = []
        if where:
            root = os.path.normcase(os.path.normpath(where)).rstrip("\\/") + os.sep
            # Named from the folder down (a folder that itself sits under a
            # "tests" folder never makes every file a test file), in the
            # step's OWN spelling (a test class's name is case-sensitive).
            mine: list[str] = []
            for k, evs in PN.tool_paths(list(events or []), where).items():
                if not k.startswith(root):
                    continue
                raw = str((evs[0] if evs else {}).get("path") or "").strip()
                mine.append(raw if os.path.isabs(raw) else os.path.join(where, raw))
            inside = names_under(mine, [where])
        return kind_of(inside), hosted_seconds(events, started, ended), hosted_usage(events)
    except Exception:  # noqa: BLE001
        return "", None, {}


def note_hosted_turn(engine: Any, sid: str, turn_id: str, events: list[dict[str, Any]],
                     started: Any = None) -> bool:
    """A Build › Code reply ENDED: noted when the tool's own steps changed
    files in the session's folder, with its kind, length and usage (28-b;
    ``started``: the turn's own start). BLOCKING; never raises."""
    try:
        row = _hosted_row(engine, sid)
        folder = str(getattr(row, "folder", "") or "") if row is not None else ""
        if row is None or not hosted_changed(events, folder):
            return False
        kind, secs, usage = hosted_details(events, folder, started)
        writer = writer_of(sid, turn_id)
        if writer is None:
            return note_hosted_reply(engine, sid, turn_id, kind=kind, seconds=secs, usage=usage)
        return note_hosted_reply(engine, sid, turn_id, tool=writer[0], model=writer[1],
                                 kind=kind, seconds=secs, usage=usage)
    except Exception:  # noqa: BLE001 — a record never breaks a reply
        log.warning("the coding record could not read Build › Code reply %s", turn_id, exc_info=True)
        return False


def after_hosted_turn(svc: Any, live: Any, turn: Any, done: dict[str, Any]) -> None:
    """``hosted/service._end_turn``'s hook, right after the ``done`` is out: a
    reply with a finished file step is looked at OFF the loop (a task the
    loop keeps; the row is read there). A reply with none costs nothing.
    Never raises; never waits."""
    try:
        events = [e for e in list(getattr(turn, "events", []) or []) if isinstance(e, dict)]
        if not _has_file_steps(events):
            return
        import asyncio

        from .stall import keep

        engine = getattr(svc, "engine", None)
        sid, tid = str(getattr(live, "sid", "") or ""), str(getattr(turn, "id", "") or "")
        if not sid or not tid:
            return
        # (``done`` is already in ``turn.events``: ``_end_turn`` adds it
        # before this hook runs.)
        started = getattr(turn, "started_at", None)
        keep(asyncio.ensure_future(asyncio.to_thread(note_hosted_turn, engine, sid, tid, events, started)))
    except Exception:  # noqa: BLE001 — a record never breaks a reply's end
        log.debug("the coding record could not read a Build › Code reply's end", exc_info=True)


def _has_file_steps(events: list[dict[str, Any]]) -> bool:
    """A finished edit or write step (what ``panes.tool_paths`` counts).
    Pure."""
    return any(
        ev.get("type") == "tool" and ev.get("kind") in ("edit", "write") and ev.get("status") == "done"
        and str(ev.get("path") or "").strip()
        for ev in events
    )


def on_proof(engine: Any, sid: str, turn_id: str, record: dict[str, Any]) -> bool:
    """``hosted/proof.after_reply``'s listener: the folder's tests Iron Jarvis
    ran after a Build › Code reply give that reply's ``checked`` (a check
    runs only after a reply that changed files, read from git, so a reply the
    tool's own steps missed is noted here). The piece is the tool's and
    model's the message was SENT to (:func:`writer_of`), never the session's
    when the check ends: a switch while the tests ran takes no credit. A
    message this process did not send (rejoined after a restart) only gives
    its ``checked`` to a row its own file steps wrote. BLOCKING; never
    raises."""
    got = _checked((record or {}).get("tests"))
    if not got:
        return False
    writer = writer_of(sid, turn_id)
    if writer is None:
        return _fill_checked(engine, reply_ref(str(sid), str(turn_id)), got)
    return note_hosted_reply(engine, sid, turn_id, checked=got, tool=writer[0], model=writer[1])


def _fill_checked(engine: Any, ref: str, checked: str) -> bool:
    """An EXISTING row's missing ``checked``; no row is made. BLOCKING; never
    raises."""
    if engine is None or not ref or checked not in (CHECK_PASSED, CHECK_FAILED):
        return False
    try:
        with _LOCK, session_scope(engine) as db:
            row = db.exec(select(CodingOutcome).where(CodingOutcome.ref == ref)).first()
            if row is not None and not row.checked:
                row.checked = checked
                db.add(row)
                db.commit()
        return False
    except Exception:  # noqa: BLE001
        log.warning("the coding record could not note the check of %s", ref, exc_info=True)
        return False


_ENGINE_OF: "Callable[[], Any] | None" = None
_LISTENING = False


def install(engine_of: Callable[[], Any]) -> Callable[[], None]:
    """Listen to Build › Code checks for this daemon (``app`` lifespan). One
    listener per process, whose engine is the newest daemon's; the returned
    function takes it back (only its own)."""
    global _ENGINE_OF, _LISTENING
    from ..hosted import proof as PROOF

    _ENGINE_OF = engine_of
    if not _LISTENING:
        _LISTENING = True
        PROOF.after_reply(_listener)

    def remove() -> None:
        global _ENGINE_OF
        if _ENGINE_OF is engine_of:
            _ENGINE_OF = None

    return remove


def _listener(sid: str, turn_id: str, record: dict[str, Any], folder: str) -> None:
    get = _ENGINE_OF
    if get is None:
        return
    on_proof(get(), sid, turn_id, record)


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #


def words(kept: int, thrown: int, undecided: int, passed: int, failed: int) -> str:
    """The muted line under a model row. Every figure carries its count;
    "(too few to judge)" under :data:`MIN_SAMPLES` decided pieces; work not
    decided is said apart and never counted in an "of N"; nothing on record
    says nothing. Pure."""
    decided = int(kept) + int(thrown)
    checks = int(passed) + int(failed)
    parts: list[str] = []
    if decided > 0:
        part = f"kept {int(kept)} of {decided}"
        if decided < MIN_SAMPLES:
            part += f" ({TOO_FEW})"
        parts.append(part)
    if checks > 0:
        parts.append(f"passed its checks {int(passed)} of {checks}")
    if not parts and int(undecided) <= 0:
        return ""
    out = LEAD + (" " + ", ".join(parts) if parts else "")
    if int(undecided) > 0:
        out += ("; " if parts else " ") + f"{int(undecided)} not decided yet"
    return out


def _real(q: Any) -> Any:
    """Every reader's filter: never the nightly test's rows (28-c)."""
    return q.where(CodingOutcome.source != SOURCE_REPLAY)


def summary(engine: Any, folder: str) -> dict[str, Any]:
    """``GET /build/scoreboard?folder=``: per tool and model, ``{kept,
    thrown, undecided, passed, failed, samples, words}``; ``samples`` is the
    decided count; rows by sample count, then by all their pieces. No
    percentage and no "best" anywhere (D-28.1). BLOCKING."""
    key = folder_key(folder)
    out: dict[str, Any] = {"folder": key, "min_samples": MIN_SAMPLES, "rows": []}
    if engine is None or not key:
        return out
    with session_scope(engine) as db:
        rows = db.exec(_real(select(CodingOutcome).where(CodingOutcome.folder_key == key))).all()
    groups: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for r in rows:
        g = groups.setdefault((r.surface, r.tool, r.provider, r.model),
                              {"kept": 0, "thrown": 0, "undecided": 0, "passed": 0, "failed": 0})
        if r.verdict == KEPT:
            g["kept"] += 1
        elif r.verdict == THROWN:
            g["thrown"] += 1
        else:
            g["undecided"] += 1
        if r.checked == CHECK_PASSED:
            g["passed"] += 1
        elif r.checked == CHECK_FAILED:
            g["failed"] += 1
    listed = []
    for (surface, tool, provider, model), g in groups.items():
        samples = g["kept"] + g["thrown"]
        listed.append({
            "surface": surface, "tool": tool, "provider": provider, "model": model, **g,
            "samples": samples, "words": words(g["kept"], g["thrown"], g["undecided"], g["passed"], g["failed"]),
        })
    listed.sort(key=lambda x: (-x["samples"], -(x["samples"] + x["undecided"]), x["tool"], x["provider"], x["model"]))
    out["rows"] = listed
    return out


def folders(engine: Any, limit: int = 12) -> list[str]:
    """The folders with a record, the most pieces first. BLOCKING."""
    if engine is None:
        return []
    with session_scope(engine) as db:
        keys = db.exec(_real(select(CodingOutcome.folder_key))).all()
    counts: dict[str, int] = {}
    for k in keys:
        if k:
            counts[k] = counts.get(k, 0) + 1
    return [k for k, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))][:max(1, int(limit))]


#: Spellings of one folder read for the client wall (a bound, never a cut
#: that lets a folder through: the reader holds a folder it could not check).
SPELLINGS_MAX = 50


def spellings(engine: Any, key: str) -> "list[str] | None":
    """Every spelling on record of the folder ``key`` (the wall compares
    folders by their own key, which keeps case on Linux). None when there
    are more than :data:`SPELLINGS_MAX` (the caller then tells nothing of
    it). BLOCKING."""
    if engine is None or not key:
        return []
    with session_scope(engine) as db:
        got = db.exec(_real(select(CodingOutcome.folder).where(CodingOutcome.folder_key == key)).distinct()
                      .limit(SPELLINGS_MAX + 1)).all()
    out = sorted({str(f) for f in got if str(f or "").strip()})
    return None if len(got) > SPELLINGS_MAX else out


# --------------------------------------------------------------------------- #
# the one-time backfill
# --------------------------------------------------------------------------- #


def _meta_get(engine: Any, key: str) -> str:
    from ..core.db import _ensure_meta

    _ensure_meta(engine)
    with engine.connect() as conn:
        row = conn.execute(text("SELECT value FROM _ironjarvis_meta WHERE key=:k"), {"k": key}).first()
    return str(row[0]) if row else ""


def _meta_set(engine: Any, key: str, value: str) -> None:
    from ..core.db import _ensure_meta

    _ensure_meta(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO _ironjarvis_meta(key,value) VALUES(:k,:v) ON CONFLICT(key) DO UPDATE SET value=:v"
        ), {"k": key, "v": value})


def _session_verdict(facts: "dict[str, Any] | None") -> tuple[str, str]:
    """What a session's OWN facts say became of its work: merged, a pull
    request, or its copy discarded. ``("", "")`` when none."""
    f = facts or {}
    if f.get("merged_at"):
        return KEPT, HOW_MERGED
    if f.get("pr_url"):
        return KEPT, HOW_PULL_REQUEST
    if f.get("removed_at"):
        return THROWN, HOW_DISCARDED
    return "", ""


def _backfill_chat(engine: Any, manager: Any = None) -> int:
    from ..core.models import BUILD_SURFACE, ChatThreadRecord
    from . import sessions as S
    from .attempts import LINE_KEY, saved_card

    with session_scope(engine) as db:
        rows = db.exec(
            select(ChatThreadRecord).where(ChatThreadRecord.surface == BUILD_SURFACE)
            .order_by(col(ChatThreadRecord.updated_at).desc()).limit(BACKFILL_SESSIONS_MAX)
        ).all()
        for r in rows:
            db.expunge(r)
    n = 0
    for row in rows:
        try:
            verdict, how = _session_verdict(S.git_of(row))
            for m in S._messages(row):  # noqa: SLF001
                if m.get("role") != "assistant" or not m.get("turnId"):
                    continue
                tid = str(m["turnId"])
                card = saved_card(m.get(LINE_KEY))
                if card is not None:
                    kept = str(card.get("kept") or "")
                    dropped = [str(i.get("id")) for i in card["items"] if i.get("trashed")] \
                        if card.get("discarded_at") and not kept else []
                    if kept or dropped:
                        n += note_attempts(engine, row.id, tid, card, kept_id=kept, dropped=dropped,
                                           source=SOURCE_BACKFILL, manager=manager)
                    continue
                n += int(note_chat_reply(engine, row.id, tid, m, source=SOURCE_BACKFILL, verdict=verdict, how=how,
                                         manager=manager))
        except Exception:  # noqa: BLE001 — one session never stops the rest
            log.warning("the coding record could not read session %s", getattr(row, "id", "?"), exc_info=True)
    return n


def _log_tail(home: Any, sid: str) -> list[dict[str, Any]]:
    from ..hosted.events import session_dir

    path = Path(session_dir(home, sid)) / "events.jsonl"
    try:
        with open(path, "rb") as fh:
            lines = fh.read().splitlines()[-BACKFILL_EVENT_LINES:]
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw in lines:
        try:
            ev = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _parked_tools(home: Any, sid: str) -> dict[str, Any]:
    """The tools a Build › Code session switched away from, each with what it
    had last (``tool_switch``'s own record). ``{}`` when none or unreadable."""
    try:
        from ..hosted import tool_switch as TS

        got = TS.read(home, sid).get("parked")
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _backfill_hosted(engine: Any, home: Any) -> int:
    from ..hosted import session_git as SG
    from ..hosted import store

    try:
        rows = store.list_rows(engine, archived=True)[:BACKFILL_SESSIONS_MAX]
    except Exception:  # noqa: BLE001 — no Build › Code table yet
        return 0
    n = 0
    for row in rows:
        try:
            folder = str(getattr(row, "folder", "") or "")
            if not folder or home is None:
                continue
            raw = getattr(row, "git_json", "") or ""
            try:
                facts = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                facts = {}
            verdict, how = _session_verdict(facts if isinstance(facts, dict) else {})
            if SG.facts_of(row) is None and how in (HOW_MERGED, HOW_DISCARDED):
                verdict, how = "", ""  # a folder session has no branch to merge or discard
            events = _log_tail(home, row.id)
            by_turn: dict[str, list[dict[str, Any]]] = {}
            checks: dict[str, str] = {}
            #: The tool each message went to (its user event, v1.545.0): a
            #: session that switched tools keeps each reply with its writer.
            tool_of: dict[str, str] = {}
            #: 28-b: each turn whose OWN start (its ``user`` event, always a
            #: turn's first) is in the lines read. The tail (and the log's
            #: own bound) can cut the oldest turn's head: that turn gets no
            #: kind and no time (its first steps and its start are gone), so
            #: a half-read turn never stores a wrong reading for good.
            begun: set[str] = set()
            for ev in events:
                if ev.get("type") == "proof" and ev.get("state") == "done" and ev.get("for_turn"):
                    checks[str(ev["for_turn"])] = _checked(ev.get("tests"))
                tid = str(ev.get("turn") or "")
                if tid:
                    by_turn.setdefault(tid, []).append(ev)
                    if ev.get("type") == "user":
                        begun.add(tid)
                        if str(ev.get("tool") or "").strip():
                            tool_of.setdefault(tid, str(ev["tool"]).strip())
            current = str(getattr(row, "harness", "") or "")
            parked: "dict[str, Any] | None" = None
            for tid, evs in by_turn.items():
                if not hosted_changed(evs, folder):
                    continue
                if tid not in begun:
                    # Its start was cut off, and with it the tool it was sent
                    # to: in a session that switched tools it is not counted.
                    if parked is None:
                        parked = _parked_tools(home, row.id)
                    if parked:
                        continue
                tool = tool_of.get(tid) or current
                if tool == current:
                    model = str(getattr(row, "model", "") or "")
                else:
                    # Another tool wrote it: the model that tool had last in
                    # this session (its parked record). None on record: not
                    # counted (never credited to a model it may not have used).
                    if parked is None:
                        parked = _parked_tools(home, row.id)
                    if tool not in parked:
                        continue
                    model = str(parked[tool].get("model") or "")
                kind, secs, usage = hosted_details(evs, folder)
                if tid not in begun:
                    kind, secs = "", None  # its start was cut off: the usage (sent at its end) stands
                n += int(note_hosted_reply(engine, row.id, tid, checked=checks.get(tid, ""),
                                           source=SOURCE_BACKFILL, verdict=verdict, how=how,
                                           tool=tool, model=model, kind=kind, seconds=secs, usage=usage))
        except Exception:  # noqa: BLE001 — one session never stops the rest
            log.warning("the coding record could not read Build › Code session %s", getattr(row, "id", "?"),
                        exc_info=True)
    return n


def backfill(engine: Any, home: Any = None, manager: Any = None) -> int:
    """ONCE per database: the facts that already exist become rows marked
    ``backfill`` (each ``ref`` once, so a run cut short and run again counts
    nothing twice). Returns how many rows it wrote (-1 when it had run).
    BLOCKING; never raises."""
    if engine is None:
        return 0
    try:
        if _meta_get(engine, BACKFILL_KEY):
            return -1
        CodingOutcome.__table__.create(bind=engine, checkfirst=True)
        n = _backfill_chat(engine, manager) + _backfill_hosted(engine, home)
        _meta_set(engine, BACKFILL_KEY, utcnow().isoformat())
        log.info("the coding record was filled from %d earlier pieces of work", n)
        return n
    except Exception:  # noqa: BLE001 — tried again at the next start
        log.warning("the coding record's backfill failed; it is tried again at the next start", exc_info=True)
        return 0


def fill_details(engine: Any, home: Any = None, manager: Any = None) -> int:
    """ONCE per database (28-b): the rows already on record are given the
    kind, time and usage the same facts say (:func:`_backfill_chat` and
    :func:`_backfill_hosted` read again with :data:`_FILL_ONLY` set, so
    :func:`note` only fills a fact a row lacks, under :data:`_LOCK` in the
    transaction that writes it, and never writes a new row or changes a
    verdict). Returns 0, or -1 when it had run. BLOCKING; never raises."""
    if engine is None:
        return 0
    try:
        if _meta_get(engine, DETAILS_KEY):
            return -1
        CodingOutcome.__table__.create(bind=engine, checkfirst=True)
        mark = _FILL_ONLY.set(True)
        try:
            _backfill_chat(engine, manager)
            _backfill_hosted(engine, home)
        finally:
            _FILL_ONLY.reset(mark)
        _meta_set(engine, DETAILS_KEY, utcnow().isoformat())
        log.info("the coding record's earlier pieces were given their kind, time and usage")
        return 0
    except Exception:  # noqa: BLE001 — tried again at the next start
        log.warning("the coding record's details pass failed; it is tried again at the next start", exc_info=True)
        return 0


def _at_start(engine: Any, home: Any, manager: Any = None) -> int:
    n = backfill(engine, home, manager)
    fill_details(engine, home, manager)
    return n


async def backfill_at_start(platform: Any) -> int:
    """The daemon's start: :func:`backfill`, then 28-b's :func:`fill_details`,
    off the loop. Boot never waits."""
    import asyncio

    return await asyncio.to_thread(
        _at_start, getattr(platform, "engine", None), getattr(getattr(platform, "config", None), "home", None),
        getattr(platform, "providers", None),
    )


__all__ = [
    "CHECK_FAILED", "CHECK_PASSED", "CodingOutcome", "HOW_ATTEMPT_DROPPED", "HOW_ATTEMPT_KEPT",
    "HOW_COMMITTED", "HOW_DISCARDED", "HOW_MERGED", "HOW_PULL_REQUEST", "HOW_REWOUND", "KEPT",
    "MIN_SAMPLES", "SOURCE_BACKFILL", "SOURCE_REPLAY", "SOURCE_WORK", "SURFACE_CODE", "SURFACE_TOOL",
    "THROWN", "TOOL_JARVIS", "TOO_FEW", "after_hosted_turn", "attempt_details", "backfill", "backfill_at_start",
    "chat_details", "fill_details", "folder_key", "hosted_details", "kind_of", "usage_of_parts", "usage_part",
    "folders", "has_git", "install", "keep_own_commits", "may_be_a_proxy", "note", "note_attempts", "note_chat_reply",
    "note_hosted_reply", "note_hosted_turn", "on_proof",
    "reply_changed", "rewound", "sent_to", "settle_session", "spellings", "summary", "unrewound", "words",
    "writer_of",
]
