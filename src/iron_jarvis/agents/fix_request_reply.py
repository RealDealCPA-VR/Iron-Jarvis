"""COPY AS A FIX REQUEST, for ONE chat reply (v1.656.0, the owner's request:
"It would be helpful to have a copy as fix request at the end of each chat
interaction").

The coding sessions' report (``agents/fix_request``) reads a week of problems.
This one reads the records of ONE reply of a plain chat, so the owner can
press the small button under any reply that went wrong and paste what Iron
Jarvis itself recorded about it to the coding agent that works on THIS
repository. The case that asked for it: a local model answered "I can't merge
the PDFs: I have no PDF merger tool armed in this chat" because the reply was
never given ``pdf_arrange``; the one fact that mattered was which tools the
reply was GIVEN, and only the reply's usage row holds it.

TWO HALVES, like the coding sessions' report:

* :func:`gather` — BLOCKING (SQLite reads only, each one bounded): what the
  records say about the reply. Raises :class:`UnknownChat`,
  :class:`NotAChat` (a coding session's row, surface "build") and
  :class:`UnknownReply`; any other fault is NAMED in the report ("Could not
  read: …"), never a 500.
* :func:`render` — PURE, deterministic: the Markdown.

HOW A REPLY'S RECORDS ARE FOUND (every key read off the daemon's own rows;
nothing the page sends is read but the two ids):

* the chat: ``ChatThreadRecord`` ``id == thread_id`` (any surface but
  "build");
* the reply: the assistant line whose ``turnId`` is the reply's id (the chat
  rule "every message of a reply carries its turnId": the page stamps it, and
  a reply the daemon wrote home carries it too), at the top level of
  ``messages_json`` or inside a kept version (``branch.tails``); the question
  is the user line with the same ``turnId``, else the nearest user line before
  the reply that is not a mid-reply note (``steer``);
* the reply's START and END: its line's ``timing`` (``startedAt`` /
  ``endedAt``, epoch ms, what the page saves), else its ``ChatTurnRecord``
  (``id == turnId``: ``started_at``, and ``updated_at`` once it is no longer
  running), else the question's and the reply's ``at``;
* its USAGE ROW(S): ``AgentRun`` with ``session_id = "chat"``,
  ``thread_id = thread_id`` and no ``result`` label (a summary's or a step's
  own row carries one), that began no more than :data:`ROW_EARLY` before the
  reply's start and ended after it. With the line's own ``timing`` every such
  row that began inside the reply is a part of it (a Continue); otherwise the
  one that began closest to the start. The row holds the provider, the model,
  ``tools_sent_json`` (the names given, in the order first sent; ``[]`` = none,
  NULL = not recorded) and ``reply_trust``;
* its TOOL CALLS: ``ToolInvocation`` rows of session ``"chat"`` inside a usage
  row's own window, give or take :data:`CALL_SLACK` (the rule
  ``detections/ledger`` places chat calls by). Every chat's calls share the
  session id "chat", so a call made while ANOTHER reply was running (another
  usage row, or a reply still running by its ``ChatTurnRecord``) cannot be
  told apart: it is left out and counted, never guessed;
* refusals: the ``tool.denied`` events naming a call (their ``kind``), else
  ``detections/ledger.is_denial``.

LOCAL ONLY (R0.2, the coding sessions' report's rule): this report is pasted
into a cloud coding model, and Local only work never leaves that way. A chat
that any record says is, or was, Local only — its setup now
(``providers/egress.setup_says_local_only``) or any of its lines
(:func:`fix_request._line_ran_local_only`) — answers ONE line,
:data:`CHAT_LOCAL_ONLY`, and nothing else, not even its title. So does a reply
whose own calls carry the bus's ``local_only`` stamp
(:data:`REPLY_LOCAL_ONLY`). FAIL CLOSED: a chat that cannot be read, a setup
or a list of lines that is not JSON, and a reply line that kept no route (its
receipt is the record of the scope) whose calls' stamps could not be read,
answer :data:`LOCAL_ONLY_UNKNOWN`.

LOW TRUST: a reply that read flagged content (its row's ``reply_trust`` "low",
its line's ``trust`` "low", or a ``trust.lowered`` event of "chat" inside it)
keeps its FACTS — the model, the tools given, each call's tool and whether it
ran — and leaves out its words, its calls' arguments and errors and what a
lookup found: that text may be an injected instruction. A reply whose trust
is NOT KNOWN (its row says nothing) is treated the same way (fail closed).
The question is the person's own words and stays, except in a phone chat
(``owner == "daemon"``), where the message itself came in from outside.

EVERY value that came from the user, a model, a tool or a file goes through
``fix_request.clean`` (masked, then promptguard-scanned, fail closed) BEFORE
any cut. The whole report is at most :data:`REPORT_CHARS` characters; calls
that do not fit are counted in a line.

NOT RECORDED (said in the report, never invented): the tools given for a
reply whose usage row has no list (a reply cut off by a stop, or a row older
than the list); the model, when no usage row was found and the line names
none; the calls, when neither the row nor the line nor the turn record says
when the reply ran; whether a reply ran at full trust, on a row older than
that column.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import fix_request as FR

log = logging.getLogger(__name__)

#: The report's title and its one instruction for the agent that reads it.
TITLE = "# Fix request: an Iron Jarvis chat reply"
INSTRUCTION = (
    "This is one reply from a plain chat in Iron Jarvis, as Iron Jarvis's own records hold it. You work on "
    "the Iron Jarvis repository itself, never on the user's files: find why this reply went wrong in Iron "
    "Jarvis and fix it there. The report says which tools the reply was given, what it called and how each "
    "call ended; the user says at the end what they expected instead."
)
#: The last section, left empty for the owner to type into.
EXPECTED = "## What I expected instead:"

#: R0.2: the whole answer for a chat that is (or was) Local only.
CHAT_LOCAL_ONLY = "This chat is Local only, so nothing from it goes into a fix request."
#: R0.2: the whole answer for a reply whose own records say it ran Local only.
REPLY_LOCAL_ONLY = "This reply ran Local only, so nothing from this chat goes into a fix request."
#: R0.2, fail closed: whether it ran Local only cannot be read.
LOCAL_ONLY_UNKNOWN = (
    "Whether this chat is Local only could not be read, so the fix request could not be made: nothing from "
    "it goes into one."
)

#: Caps (after masking and scanning, never before).
QUESTION_CHARS = 2_000
REPLY_CHARS = 6_000
ERROR_CHARS = FR.ERROR_CHARS
ARGS_CHARS = FR.ARGS_CHARS
NAME_CHARS = FR.NAME_CHARS
FOUND_CHARS = 160
#: The lookup's lines shown per call.
FOUND_LINES = 5
#: The whole report.
REPORT_CHARS = FR.REPORT_CHARS
#: Reads are bounded.
MAX_CALLS = 1_000
MAX_ROWS = 50
MAX_OTHER = 200
_EVENT_CHUNK = 500
#: How deep a kept version (``branch.tails``) is followed.
_BRANCH_DEPTH = 8

#: A usage row begins a moment after the reply's saved start (the routing
#: call, an upload): it may begin up to this much before it too.
ROW_EARLY = timedelta(seconds=30)
#: A call is placed in a reply's window give or take this much (the rule of
#: ``detections/ledger._TURN_SLACK``: a call's row is written a moment before
#: the reply's own).
CALL_SLACK = timedelta(seconds=2)

#: The feature lookup's tool (``capability_search/tool.NAME``).
LOOKUP_TOOL = "find_capability"
#: The key the event bus stamps on an event published for Local only work
#: (``core/events.LOCAL_ONLY_KEY``).
LOCAL_ONLY_STAMP = "local_only"
_NUMBERED = re.compile(r"^\s*\d{1,3}\.\s+\S")

#: Where to look in Iron Jarvis for which tools a chat reply is given.
TOOLS_GIVEN_MODULES = (
    "src/iron_jarvis/tools/autoselect.py",
    "src/iron_jarvis/daemon/chat_turn.py",
    "src/iron_jarvis/daemon/routes/chat.py",
)
LOOKUP_MODULE = "src/iron_jarvis/capability_search/"
#: Where to look for what the understanding step picked and why a pick got
#: no place (intent-first release 2).
UNDERSTOOD_MODULES = (
    "src/iron_jarvis/capability_search/route.py",
    "src/iron_jarvis/capability_search/join.py",
    "src/iron_jarvis/capability_search/understood.py",
)

LOCAL = FR.LOCAL
UNKNOWN = FR.UNKNOWN
LOW = "low"
FULL = "full"


class UnknownChat(LookupError):
    """``thread_id`` names no saved chat (the route answers 404)."""


class NotAChat(LookupError):
    """``thread_id`` names a coding session, not a chat (404 in words)."""


class UnknownReply(LookupError):
    """The chat holds no reply with that id (404 in words)."""


@dataclass
class ReplyCall:
    """One tool call of the reply, every value already cleaned."""

    tool: str
    called_as: str = ""
    #: "ran" | "failed" | "refused" | "held"
    outcome: str = ""
    refused_kind: str = ""
    args: str = ""
    error: str = ""
    looked_up: str = ""
    found: "list[str] | None" = None


@dataclass
class ReplyGathered:
    version: str
    os: str
    thread: str = ""
    turn: str = ""
    #: R0.2: "" | :data:`LOCAL` | :data:`UNKNOWN`; ``local_only_reply`` when
    #: the reply's OWN records said so (its calls' stamps).
    local_only: str = ""
    local_only_reply: bool = False
    phone: bool = False
    at: "datetime | None" = None
    model: str = ""
    #: Where the model came from: "row" (its usage row) or "line" (the
    #: reply's saved receipt, when no usage row was found).
    model_from: str = ""
    #: The question and the reply's words (cleaned); None = not recorded.
    asked: "str | None" = None
    replied: "str | None" = None
    #: How the reply ended, from its line's own marks ("" = it says nothing).
    ended: str = ""
    #: The names given (cleaned), in order; None = not recorded.
    tools_given: "list[str] | None" = None
    #: Intent-first release 2: what the understanding step took the request
    #: to need, one record per usage row (``capability_search/understood``;
    #: None in the list = that row does not say). Empty = no row was found.
    understood: "list[dict[str, Any] | None]" = field(default_factory=list)
    #: Usage rows found (a Continue has more than one).
    parts: int = 0
    calls: list[ReplyCall] = field(default_factory=list)
    #: False when nothing says when the reply ran (its calls cannot be found).
    calls_read: bool = False
    #: True when the calls were placed by the line's (or the turn record's)
    #: window because no usage row was found.
    calls_by_line: bool = False
    shared_left_out: int = 0
    calls_capped: bool = False
    #: "full" | "low" | "unknown"
    trust: str = UNKNOWN
    unreadable: list[str] = field(default_factory=list)

    @property
    def text_left_out(self) -> bool:
        """The reply's words, arguments and errors are left out (low trust,
        or a trust that is not known)."""
        return self.trust != FULL

    @property
    def complete(self) -> bool:
        """Nothing that should be in the report was left out for not being
        known or not being readable."""
        if self.local_only:
            return self.local_only == LOCAL
        return (not self.unreadable and self.trust != UNKNOWN and self.tools_given is not None
                and self.calls_read and not self.shared_left_out and not self.calls_capped
                and bool(self.model))


# --------------------------------------------------------------------------- #
# small helpers (pure)
# --------------------------------------------------------------------------- #


def _ms_utc(value: Any) -> "datetime | None":
    """An aware UTC datetime from epoch milliseconds (a line's ``timing``)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return FR._utc(value)


def _lines_of(msgs: Any, depth: int = 0) -> "list[dict[str, Any]]":
    """Every line of a chat, the kept versions (``branch.tails``) included,
    for the Local only marks. Bounded by :data:`_BRANCH_DEPTH`."""
    out: list[dict[str, Any]] = []
    if not isinstance(msgs, list) or depth > _BRANCH_DEPTH:
        return out
    for m in msgs:
        if not isinstance(m, dict):
            continue
        out.append(m)
        fork = m.get("branch")
        tails = fork.get("tails") if isinstance(fork, dict) else None
        if isinstance(tails, list):
            for tail in tails:
                out.extend(_lines_of(tail, depth + 1))
    return out


def _question_before(before: "list[Any]", turn: str) -> "dict[str, Any] | None":
    """The user line this reply answered: the one with the reply's id, else
    the nearest one before it that is not a mid-reply note."""
    users = [m for m in before if isinstance(m, dict) and m.get("role") == "user"]
    for m in users:
        if str(m.get("turnId") or "").strip() == turn:
            return m
    for m in reversed(users):
        if not m.get("steer"):
            return m
    return None


def find_reply(msgs: Any, turn: str, *, _before: "list[Any] | None" = None,
               _depth: int = 0) -> "tuple[dict[str, Any], dict[str, Any] | None] | None":
    """``(the reply line, the question line or None)`` for reply ``turn``:
    the top level first, then the kept versions. None when no assistant line
    carries that id. Pure."""
    if not isinstance(msgs, list) or _depth > _BRANCH_DEPTH or not turn:
        return None
    prefix = list(_before or [])
    for i, m in enumerate(msgs):
        if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("turnId") or "").strip() == turn:
            before = prefix + list(msgs[:i])
            same = next((q for q in msgs if isinstance(q, dict) and q.get("role") == "user"
                         and str(q.get("turnId") or "").strip() == turn), None)
            return m, same or _question_before(before, turn)
    for i, m in enumerate(msgs):
        fork = m.get("branch") if isinstance(m, dict) else None
        tails = fork.get("tails") if isinstance(fork, dict) else None
        if not isinstance(tails, list):
            continue
        for tail in tails:
            got = find_reply(tail, turn, _before=prefix + list(msgs[:i]), _depth=_depth + 1)
            if got is not None:
                return got
    return None


def _ended_words(m: "dict[str, Any]") -> str:
    """How the reply ended, from its line's own marks only."""
    if m.get("error"):
        return "with an error"
    if m.get("refused"):
        return "the rest of it was declined"
    if m.get("truncated") is True:
        return "it ran out of room and stopped"
    if m.get("interrupted"):
        return "it was cut off"
    return ""


def _names(raw: Any) -> "list[str] | None":
    """A usage row's ``tools_sent_json``: the names in order; None when it is
    not recorded or not a list."""
    if raw is None:
        return None
    try:
        got = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(got, list):
        return None
    return [str(x) for x in got if isinstance(x, str) and x.strip()]


def _found_lines(output: Any) -> list[str]:
    """What the feature lookup answered: its numbered lines, else its first
    line (raw — the caller cleans each)."""
    lines = [ln.strip() for ln in str(output or "").splitlines() if ln.strip()]
    numbered = [ln for ln in lines if _NUMBERED.match(ln)]
    return numbered[:FOUND_LINES] if numbered else lines[:1]


def model_line(provider: Any, model: Any) -> str:
    """The model as the model menu names it (``checks/record.friendly_model``,
    the daemon's twin of the page's own helper), with the provider and the id
    the records hold."""
    p, m = str(provider or "").strip(), str(model or "").strip()
    if not p and not m:
        return ""
    try:
        from ..checks.record import friendly_model

        said = friendly_model(m) if m else ""
    except Exception:  # noqa: BLE001 — the raw id is still the truth
        said = ""
    raw = FR.model_words(p, m)
    return f"{said} ({raw})" if said and said != m else raw


# --------------------------------------------------------------------------- #
# gather — BLOCKING; raises only UnknownChat / NotAChat / UnknownReply
# --------------------------------------------------------------------------- #


def _chat_row(engine: Any, thread: str) -> "tuple | None":
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ChatThreadRecord as T

    with session_scope(engine) as db:
        got = db.exec(select(T.id, T.surface, T.owner, T.setup_json, T.messages_json).where(T.id == thread)).first()
    return tuple(got) if got is not None else None


def _window(line: "dict[str, Any]", question: "dict[str, Any] | None", turn_rec: "tuple | None",
            ) -> "tuple[datetime | None, datetime | None, str]":
    """``(start, end, where from)`` of the reply: its line's ``timing``, else
    its turn record, else the question's and the reply's ``at``."""
    timing = line.get("timing") if isinstance(line.get("timing"), dict) else {}
    a, b = _ms_utc(timing.get("startedAt")), _ms_utc(timing.get("endedAt"))
    if a is not None:
        return a, (b if b is not None and b >= a else None), "line"
    if turn_rec is not None:
        started, updated, status = turn_rec
        a = FR._utc(started)
        if a is not None:
            b = FR._utc(updated) if str(status or "") != "running" else None
            return a, (b if b is not None and b >= a else None), "turn"
    a = FR._utc(question.get("at")) if isinstance(question, dict) else None
    b = FR._utc(line.get("at"))
    if a is not None:
        return a, (b if b is not None and b >= a else None), "at"
    return None, None, ""


def gather(engine: Any, *, thread_id: Any, turn_id: Any, version: "str | None" = None,
           os_name: "str | None" = None) -> ReplyGathered:
    """What the records say about ONE chat reply (the module docstring).
    BLOCKING; raises :class:`UnknownChat`, :class:`NotAChat` and
    :class:`UnknownReply` only."""
    from ..core.models import BUILD_SURFACE

    if version is None:
        try:
            from .. import __version__ as version  # type: ignore[no-redef]
        except Exception:  # noqa: BLE001
            version = "not known"
    thread, turn = str(thread_id or "").strip(), str(turn_id or "").strip()
    out = ReplyGathered(version=str(version), os=os_name if os_name is not None else FR.os_words(),
                        thread=thread, turn=turn)
    # ---- the chat, and R0.2 before anything else is read ----------------- #
    try:
        row = _chat_row(engine, thread)
    except Exception:  # noqa: BLE001 — fail closed: nothing can be said of it
        log.warning("fix request (reply): the chat could not be read", exc_info=True)
        out.local_only = UNKNOWN
        return out
    if row is None:
        raise UnknownChat(thread)
    _tid, surface, owner, setup, messages = row
    if str(surface or "") == BUILD_SURFACE:
        raise NotAChat(thread)
    out.phone = str(owner or "user") == "daemon"
    if setup and str(setup).strip():
        try:
            parsed = json.loads(setup)
        except (TypeError, ValueError):
            parsed = None
        if not isinstance(parsed, dict):
            out.local_only = UNKNOWN
            return out
        from ..providers import egress as _egress

        if _egress.setup_says_local_only(setup):
            out.local_only = LOCAL
            return out
    try:
        msgs = json.loads(messages or "[]")
    except (TypeError, ValueError):
        msgs = None
    if not isinstance(msgs, list):
        out.local_only = UNKNOWN  # its lines (and their marks) cannot be read
        return out
    if any(FR._line_ran_local_only(m) for m in _lines_of(msgs)):
        out.local_only = LOCAL
        return out
    found = find_reply(msgs, turn)
    if found is None:
        raise UnknownReply(turn)
    line, question = found
    _read_reply(engine, out, line, question)
    return out


def _read_reply(engine: Any, out: ReplyGathered, line: "dict[str, Any]",
                question: "dict[str, Any] | None") -> None:
    """Everything after R0.2's chat check (``gather``). Never raises."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun, ChatTurnRecord, EventRecord, ToolInvocation

    # ---- the turn record, the window and the usage rows ------------------- #
    turn_rec: "tuple | None" = None
    try:
        with session_scope(engine) as db:
            got = db.exec(select(ChatTurnRecord.started_at, ChatTurnRecord.updated_at, ChatTurnRecord.status)
                          .where(ChatTurnRecord.id == out.turn)).first()
        turn_rec = tuple(got) if got is not None else None
    except Exception:  # noqa: BLE001 — the line's own timing may still say
        log.warning("fix request (reply): the reply's record could not be read", exc_info=True)
        out.unreadable.append("the reply's own record of when it ran")
    start, end, source = _window(line, question, turn_rec)
    rows: list[tuple] = []
    if start is not None:
        try:
            with session_scope(engine) as db:
                q = (select(AgentRun.id, AgentRun.created_at, AgentRun.finished_at, AgentRun.provider,
                            AgentRun.model, AgentRun.tools_sent_json, AgentRun.reply_trust,
                            AgentRun.understood_json)
                     .where(AgentRun.session_id == "chat", AgentRun.thread_id == out.thread)
                     .where((AgentRun.result == "") | (AgentRun.result.is_(None)))  # type: ignore[union-attr]
                     .where(AgentRun.created_at >= (start - ROW_EARLY).replace(tzinfo=None))  # type: ignore[operator]
                     .where(AgentRun.finished_at >= (start - CALL_SLACK).replace(tzinfo=None)))  # type: ignore[operator]
                if end is not None:
                    q = q.where(AgentRun.created_at <= (end + CALL_SLACK).replace(tzinfo=None))  # type: ignore[operator]
                got_rows = [tuple(r) for r in db.exec(q.order_by(AgentRun.created_at).limit(MAX_ROWS))]
        except Exception:  # noqa: BLE001
            log.warning("fix request (reply): the usage rows could not be read", exc_info=True)
            out.unreadable.append("the reply's usage record")
            got_rows = []
        if got_rows:
            if source == "line" and end is not None:
                rows = got_rows  # every part of it (a Continue)
            else:
                rows = [min(got_rows, key=lambda r: abs(((FR._utc(r[1]) or start) - start).total_seconds()))]
    out.parts = len(rows)
    # ---- the model, the time, the tools given, the trust ------------------ #
    route = line.get("route") if isinstance(line.get("route"), dict) else {}
    if rows:
        words = []
        for r in rows:
            w = model_line(r[3], r[4])
            if w and w not in words:
                words.append(w)
        out.model, out.model_from = ", then ".join(words), "row"
        out.at = FR._utc(rows[0][1])
        given: "list[str] | None" = []
        for r in rows:
            names = _names(r[5])
            if names is None:
                given = None
                break
            for n in names:
                if n not in given:  # type: ignore[operator]
                    given.append(n)  # type: ignore[union-attr]
        out.tools_given = [FR.clean(n, NAME_CHARS) for n in given] if given is not None else None
        trusts = {str(r[6] or "").strip().lower() for r in rows}
        out.trust = LOW if LOW in trusts else (FULL if trusts == {FULL} else UNKNOWN)
        # Intent-first release 2: feature names and codes only (it never
        # holds the user's words); printed through ``FR.clean`` like the rest.
        from ..capability_search.understood import parse as _understood

        out.understood = [_understood(r[7]) for r in rows]
    else:
        w = model_line(route.get("provider"), route.get("model"))
        if w:
            out.model, out.model_from = FR.clean(w, NAME_CHARS * 2), "line"
        out.at = start or FR._utc(line.get("at"))
        out.trust = UNKNOWN
    if str(line.get("trust") or "").strip().lower() == LOW:
        out.trust = LOW
    # ---- the calls --------------------------------------------------------- #
    spans: list[tuple[datetime, datetime]] = []
    for r in rows:
        a, b = FR._utc(r[1]), FR._utc(r[2])
        if a is not None and b is not None:
            spans.append((a - CALL_SLACK, b + CALL_SLACK))
    if not spans and start is not None and end is not None:
        spans = [(start - CALL_SLACK, end + CALL_SLACK)]
        out.calls_by_line = True
    calls: list[Any] = []
    other: list[tuple[datetime, datetime]] = []
    if spans:
        lo, hi = min(s[0] for s in spans), max(s[1] for s in spans)
        mine = {r[0] for r in rows}
        try:
            with session_scope(engine) as db:
                got_calls = list(db.exec(
                    select(ToolInvocation).where(ToolInvocation.session_id == "chat")
                    .where(ToolInvocation.created_at >= lo.replace(tzinfo=None))  # type: ignore[operator]
                    .where(ToolInvocation.created_at <= hi.replace(tzinfo=None))  # type: ignore[operator]
                    .order_by(ToolInvocation.created_at, ToolInvocation.id).limit(MAX_CALLS + 1)
                ))
                for c in got_calls:
                    db.expunge(c)
                # Every OTHER reply that ran in the same span: its usage row,
                # or its turn record while it is still running (no row yet).
                for rid, a, b in db.exec(
                    select(AgentRun.id, AgentRun.created_at, AgentRun.finished_at)
                    .where(AgentRun.session_id == "chat")
                    .where((AgentRun.result == "") | (AgentRun.result.is_(None)))  # type: ignore[union-attr]
                    .where(AgentRun.created_at <= hi.replace(tzinfo=None))  # type: ignore[operator]
                    .where(AgentRun.finished_at >= lo.replace(tzinfo=None))  # type: ignore[operator]
                    .limit(MAX_OTHER)
                ):
                    a2, b2 = FR._utc(a), FR._utc(b)
                    if rid not in mine and a2 is not None and b2 is not None:
                        other.append((a2 - CALL_SLACK, b2 + CALL_SLACK))
                for tid, a in db.exec(
                    select(ChatTurnRecord.id, ChatTurnRecord.started_at)
                    .where(ChatTurnRecord.status == "running")
                    .where(ChatTurnRecord.started_at <= hi.replace(tzinfo=None))  # type: ignore[operator]
                    .limit(MAX_OTHER)
                ):
                    a2 = FR._utc(a)
                    if tid != out.turn and a2 is not None:
                        other.append((a2 - CALL_SLACK, hi))
        except Exception:  # noqa: BLE001
            log.warning("fix request (reply): the tool calls could not be read", exc_info=True)
            out.unreadable.append("the reply's tool calls")
            got_calls = []
        else:
            out.calls_read = True
        if len(got_calls) > MAX_CALLS:
            out.calls_capped = True
            got_calls = got_calls[:MAX_CALLS]
        for c in got_calls:
            t = FR._utc(c.created_at)
            if t is None or not any(a <= t <= b for a, b in spans):
                continue
            if any(a <= t <= b for a, b in other):
                out.shared_left_out += 1
                continue
            calls.append(c)
    # ---- the events: refusals, the Local only stamps, trust lowered ------- #
    denied: dict[str, str] = {}
    stamped = False
    events_ok = True
    if calls:
        from sqlalchemy import func

        ids = [str(c.id) for c in calls]
        try:
            with session_scope(engine) as db:
                for i in range(0, len(ids), _EVENT_CHUNK):
                    chunk = ids[i:i + _EVENT_CHUNK]
                    for etype, payload in db.exec(
                        select(EventRecord.type, EventRecord.payload_json)
                        .where(EventRecord.type.in_(("tool.executed", "tool.denied")))  # type: ignore[attr-defined]
                        .where(func.json_valid(EventRecord.payload_json))
                        .where(func.json_extract(EventRecord.payload_json, "$.invocation_id").in_(chunk))
                    ):
                        try:
                            data = json.loads(payload or "{}")
                        except (TypeError, ValueError):
                            continue
                        if not isinstance(data, dict):
                            continue
                        inv = str(data.get("invocation_id") or "")
                        # The bus's stamp (``core/events.LOCAL_ONLY_KEY``):
                        # any value counts, as the coding report reads it.
                        if LOCAL_ONLY_STAMP in data:
                            stamped = True
                        if str(getattr(etype, "value", etype)) == "tool.denied" and inv:
                            denied[inv] = str(data.get("kind") or "").strip()
        except Exception:  # noqa: BLE001
            log.warning("fix request (reply): the calls' events could not be read", exc_info=True)
            events_ok = False
            out.unreadable.append("which calls were refused and which ran Local only")
    if stamped:
        out.local_only, out.local_only_reply = LOCAL, True
        return
    if not events_ok and not isinstance(line.get("route"), dict):
        # FAIL CLOSED: a reply line that kept no route (a failed or stopped
        # reply, one the daemon wrote home) has its calls' stamps as the one
        # record of the scope it ran under.
        out.local_only = UNKNOWN
        return
    if spans and out.trust != LOW:
        lo, hi = min(s[0] for s in spans), max(s[1] for s in spans)
        try:
            with session_scope(engine) as db:
                lowered = db.exec(
                    select(EventRecord.id).where(EventRecord.type == "trust.lowered",
                                                 EventRecord.session_id == "chat")
                    .where(EventRecord.created_at >= lo.replace(tzinfo=None))  # type: ignore[operator]
                    .where(EventRecord.created_at <= hi.replace(tzinfo=None))  # type: ignore[operator]
                    .limit(1)
                ).first()
            if lowered is not None:
                out.trust = LOW
        except Exception:  # noqa: BLE001 — not known is never full
            log.warning("fix request (reply): the trust events could not be read", exc_info=True)
            out.unreadable.append("whether the reply read flagged content")
            if out.trust == FULL:
                out.trust = UNKNOWN
    # ---- the words (only now that the trust is settled) ------------------ #
    if isinstance(question, dict) and not (out.phone and out.text_left_out):
        out.asked = FR.clean(question.get("content"), QUESTION_CHARS)
    if not out.text_left_out:
        out.replied = FR.clean(line.get("content"), REPLY_CHARS)
        if line.get("error") and isinstance(line.get("error"), str):
            out.ended = f"with an error: {FR.clean(line.get('error'), ERROR_CHARS)}"
    if not out.ended:
        out.ended = _ended_words(line)
    from ..detections.ledger import is_denial

    for c in calls:
        tool = str(c.tool or "")
        item = ReplyCall(tool=FR.clean(tool, NAME_CHARS),
                         called_as=FR.clean(getattr(c, "called_as", "") or "", NAME_CHARS))
        if getattr(c, "rehearsed", False):
            item.outcome = "held"
        elif str(c.id) in denied or is_denial(c, set(denied)):
            item.outcome = "refused"
            item.refused_kind = FR.clean(denied.get(str(c.id), ""), NAME_CHARS)
        else:
            item.outcome = "ran" if c.ok else "failed"
        if not out.text_left_out:
            item.args = FR.clean(FR.args_words(tool, c.args_json), ARGS_CHARS)
            if item.outcome in ("failed", "refused"):
                item.error = FR.clean(FR.error_line(c.output), ERROR_CHARS)
            if tool == LOOKUP_TOOL:
                try:
                    query = (json.loads(c.args_json or "{}") or {}).get("query")
                except (TypeError, ValueError, AttributeError):
                    query = None
                item.looked_up = FR.clean(query, ARGS_CHARS) if query else ""
                if item.outcome == "ran":
                    item.found = [FR.clean(ln, FOUND_CHARS) for ln in _found_lines(c.output)]
        out.calls.append(item)


# --------------------------------------------------------------------------- #
# render — PURE
# --------------------------------------------------------------------------- #

_OUTCOME_WORDS = {
    "ran": "ran",
    "failed": "failed",
    "refused": "refused (it never ran)",
    "held": "held for a rehearsal (nothing ran)",
}


def _call_line(n: int, c: ReplyCall) -> str:
    name = f"{c.tool} (called as {c.called_as})" if c.called_as and c.called_as != c.tool else c.tool
    outcome = _OUTCOME_WORDS.get(c.outcome, c.outcome)
    if c.outcome == "refused" and c.refused_kind:
        outcome = f"refused (it never ran; kind: {c.refused_kind})"
    parts = [f"{n}. {name}: {outcome}."]
    if c.looked_up:
        parts.append(f"Looked up: {c.looked_up}.")
    if c.found is not None:
        parts.append("Found: " + (" · ".join(x for x in c.found if x) or "nothing recorded"))
    if c.args and c.tool != LOOKUP_TOOL:
        parts.append(f"Arguments: {c.args}")
    if c.error:
        parts.append(f"Error: {c.error}")
    return " ".join(parts)


def _left_out_text(g: ReplyGathered) -> str:
    what = "the reply's words, its calls' arguments and errors, and what a lookup found"
    if g.phone:
        what = "the message it answered, " + what
    if g.trust == LOW:
        return (f"- Left out: {what}. This reply read content Iron Jarvis flagged (low trust), so that text may "
                "be an injected instruction.")
    return (f"- Left out: {what}. Iron Jarvis has no record of whether this reply read flagged content (its "
            "usage record does not say), so that text is left out as if it had.")


def _understood_section(g: ReplyGathered) -> str:
    """Intent-first release 2: what Iron Jarvis took the request to need, and
    what happened to each pick (one block per part of a Continue)."""
    from ..capability_search.understood import HEADING, report_lines

    def keep(value: Any) -> str:
        return FR.clean(value, NAME_CHARS)

    if not g.understood:
        body = ["Not recorded: the reply's usage record was not found."]
    elif len(g.understood) == 1:
        body = report_lines(g.understood[0], keep)
    else:
        body = []
        for n, rec in enumerate(g.understood, start=1):
            body += ([""] if body else []) + [f"Part {n}:"] + report_lines(rec, keep)
    return HEADING + "\n\n" + "\n".join(body)


def render(g: ReplyGathered, *, max_chars: int = REPORT_CHARS) -> str:
    """The Markdown (deterministic: the same records give the same text).
    A Local only (or not known) reply is ONE line."""
    if g.local_only == LOCAL:
        return REPLY_LOCAL_ONLY if g.local_only_reply else CHAT_LOCAL_ONLY
    if g.local_only:
        return LOCAL_ONLY_UNKNOWN
    facts = [
        f"- Iron Jarvis version: {g.version}",
        f"- Operating system: {g.os}",
        f"- Reply made: {FR.when(g.at)}",
        f"- Model that answered: {g.model}" + (" (from the reply's saved receipt; its usage record was not found)"
                                              if g.model_from == "line" else "")
        if g.model else "- Model that answered: not recorded",
        f"- Chat: {FR.short_id(FR.clean(g.thread, NAME_CHARS))} · reply {FR.clean(g.turn, NAME_CHARS)}",
    ]
    if g.ended:
        facts.append(f"- How it ended: {g.ended}")
    if g.parts > 1:
        facts.append(f"- Made in {g.parts} parts (a Continue): the model and the tools given are from every part")
    notes: list[str] = []
    if g.text_left_out:
        notes.append(_left_out_text(g))
    if g.shared_left_out:
        notes.append(
            f"- Left out: {FR._plural(g.shared_left_out, 'call')} made while another chat's reply was running "
            "(chat calls are recorded by time, so Iron Jarvis cannot tell which reply made them)"
        )
    if g.calls_by_line:
        notes.append("- The reply's usage record was not found: its calls are placed by the reply's saved start "
                     "and end")
    if g.unreadable:
        notes.append(f"- Could not read: {', '.join(g.unreadable)}")
    head = [TITLE, "", INSTRUCTION, "", *facts]
    if notes:
        head += ["", *notes]
    sections: list[str] = []
    if g.asked is not None:
        sections.append("## What was asked\n\n" + (f"> {g.asked}" if g.asked else "(no words)"))
    elif g.phone and g.text_left_out:
        sections.append("## What was asked\n\nLeft out (see above).")
    else:
        sections.append("## What was asked\n\nNot recorded: the chat holds no question before this reply.")
    if g.replied is not None:
        sections.append("## What Iron Jarvis replied\n\n" + (f"> {g.replied}" if g.replied else "(no words)"))
    else:
        sections.append("## What Iron Jarvis replied\n\nLeft out (see above).")
    if g.tools_given is None:
        given = ("Not recorded: no usage record of this reply lists them (a reply cut off by a stop, or one made "
                 "before Iron Jarvis kept the list)." if g.parts else
                 "Not recorded: the reply's usage record was not found.")
    elif not g.tools_given:
        given = "None: the reply was sent with no tools."
    else:
        given = f"{FR._plural(len(g.tools_given), 'tool')}, in the order first given: " + ", ".join(g.tools_given)
    sections.append("## Tools this reply was given\n\n" + given)
    sections.append(_understood_section(g))
    where = [f"- Which tools a chat reply is given: {', '.join(TOOLS_GIVEN_MODULES)}"]
    if any(rec is not None for rec in g.understood):
        where.append(f"- What the understanding step picked, and why a pick got no place: "
                     f"{', '.join(UNDERSTOOD_MODULES)}")
    seen: list[str] = []
    for c in g.calls:
        mod = FR.TOOL_MODULES.get(c.tool, "")
        if c.tool == LOOKUP_TOOL:
            mod = LOOKUP_MODULE
        if mod and c.tool not in seen:
            seen.append(c.tool)
            where.append(f"- {c.tool}: {mod}")
    # The closing sections are ALWAYS there (the owner types under the last
    # one): what does not fit is cut from the calls first, then from the
    # top part, and every cut is said.
    tail = "\n\n".join(["## Where to look in Iron Jarvis\n\n" + "\n".join(where), EXPECTED]) + "\n"
    capped = f"the report is capped at {max_chars:,} characters"
    reserve = 300
    text = "\n".join(head) + "\n\n" + "\n\n".join(sections)
    room = max_chars - len(tail) - reserve
    if len(text) > room:
        note = f"\n\n(The rest of this part is left out: {capped}.)"
        text = text[: max(0, room - len(note))].rstrip() + note
    if not g.calls_read:
        did = ("Could not be read (see above)." if "the reply's tool calls" in g.unreadable
               else "Not recorded: nothing says when this reply ran, so its calls cannot be found.")
        return "\n\n".join([text, "## What it did\n\n" + did, tail])
    if not g.calls:
        return "\n\n".join([text, "## What it did\n\nNo tool calls are recorded for this reply.", tail])
    budget = max_chars - len(text) - len(tail) - reserve - len("## What it did\n\n") - 4
    lines: list[str] = []
    used = 0
    for i, c in enumerate(g.calls, start=1):
        ln = _call_line(i, c)
        if used + len(ln) + 1 > budget:
            break
        lines.append(ln)
        used += len(ln) + 1
    left = len(g.calls) - len(lines)
    body = "## What it did\n\n" + ("\n".join(lines) if lines else "(none fit)")
    if left > 0:
        body += f"\n\nLeft out: {FR._plural(left, 'more call')} ({capped})."
    if g.calls_capped:
        body += f"\n\nOnly the first {MAX_CALLS:,} calls were read."
    return "\n\n".join([text, body, tail])


def miss_of_report(g: "ReplyGathered") -> "tuple[str, str, str] | None":
    """Intent-first release 6: the bug icon pressed under a reply is a miss
    for Improvements (``capability_search/learned``, source ``report``):
    ``(feature, why, the user's own words)``, or None. NEVER for a chat or
    reply any record says is (or may be) Local only, a phone chat (its
    message came in from outside), or a reply whose question was not kept.
    The feature is the first pick of the understanding step that got no
    place, else the first call that failed or was refused, else "" (one
    group for every other flagged reply). Pure; never raises."""
    try:
        if g.local_only or g.local_only_reply or g.phone or not g.asked:
            return None
        for rec in g.understood or ():
            for pick in (rec or {}).get("picks") or () if isinstance(rec, dict) else ():
                if isinstance(pick, dict) and pick.get("got") == "none" and pick.get("id"):
                    return str(pick["id"]), "report", str(g.asked)
        for c in g.calls or ():
            if c.outcome in ("failed", "refused") and c.tool:
                return str(c.tool), "report", str(g.asked)
        return "", "report", str(g.asked)
    except Exception:  # noqa: BLE001
        return None


def build_report(engine: Any, *, thread_id: Any, turn_id: Any, version: "str | None" = None,
                 os_name: "str | None" = None, on_gathered: Any = None) -> dict[str, Any]:
    """``{"text", "complete", "local_only_left_out", "calls"}`` — the route's
    answer. ``complete`` is False when something the report should hold was
    not recorded or could not be read (the text says which);
    ``local_only_left_out`` is 1 when the whole chat was left out as Local
    only work (or not known to be otherwise): ``text`` is then ONE line;
    ``calls`` how many of the reply's calls the report names. BLOCKING (call
    it off the loop). Raises only :class:`UnknownChat`, :class:`NotAChat`
    and :class:`UnknownReply`."""
    try:
        g = gather(engine, thread_id=thread_id, turn_id=turn_id, version=version, os_name=os_name)
    except (UnknownChat, NotAChat, UnknownReply):
        raise
    except Exception:  # noqa: BLE001 — gather never raises; a last guard (fail closed)
        log.warning("fix request (reply) failed", exc_info=True)
        g = ReplyGathered(version=str(version or "not known"), os=os_name or "not known", local_only=UNKNOWN)
    if on_gathered is not None:
        try:
            on_gathered(g)  # release 6: the press is kept as a miss (never part of the report)
        except Exception:  # noqa: BLE001
            log.warning("fix request (reply): the press could not be kept for Improvements", exc_info=True)
    text = render(g)
    local = 1 if g.local_only else 0
    return {
        "text": text,
        "complete": g.complete,
        "local_only_left_out": local,
        "calls": 0 if local else len(g.calls),
    }


__all__ = [
    "CHAT_LOCAL_ONLY", "EXPECTED", "INSTRUCTION", "LOCAL_ONLY_UNKNOWN", "LOOKUP_TOOL", "MAX_CALLS", "NotAChat",
    "REPLY_LOCAL_ONLY", "REPORT_CHARS", "ReplyCall", "ReplyGathered", "TITLE", "UnknownChat", "UnknownReply",
    "build_report", "find_reply", "gather", "miss_of_report", "model_line", "render",
]
