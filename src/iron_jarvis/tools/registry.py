"""Tool Registry (§19).

Central registration, discovery, permission enforcement, execution, logging,
and event emission. Every invocation is gated by the Permission Engine and
recorded as a ToolInvocation (§19 responsibilities).
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import difflib
import json
import logging
import os
import re
import threading
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import delete as sa_delete
from sqlalchemy import select as sa_select

from ..core.db import dumps, row_values, session_scope
from ..core.events import EventType
from ..core.ids import new_id
from ..core.fs_policy import fs_read_ok
from ..core.jsonish import json_type_ok
from ..core.models import PermissionMode, ToolIntent, ToolInvocation, UndoJournal
from .base import (
    Reversibility,
    RiskClass,
    Tool,
    ToolContext,
    ToolResult,
    _network_spelling,
    keep_declared_marks,
    replay_safe,
    safe_path,
)
from .permissions import PermissionDecision, PermissionEngine, asks_each_use, runs_unasked
from .undo import make_file_descriptor, sha256_target
from .undo import drop_preimages, finalize_post_hash, settle_unfinished

_log = logging.getLogger("iron_jarvis.tools.registry")


# --------------------------------------------------------------------------- #
# WHICH of an app's tools a chat arms (v1.358.0, G15/G39).
# --------------------------------------------------------------------------- #
# Chat arms at most ``chat_turn._MAX_CONNECTOR_TOOLS`` (24) of a connected
# app's tools. They used to be the first 24 in NAME order, and GitHub's own
# server (v1.355.0) sorts its pull-request tools past 24 — "list my open pull
# requests" could not reach ``list_pull_requests``. When an app has more tools
# than the room, :meth:`ToolRegistry.pick_for_message` keeps the ones whose
# name and description share the most words with the message; a tie goes to
# the read-only tool, then to name order. A tool that arrived since the user
# last looked (``quarantined``, v1.299.0 — not yet on the card they saw) is
# picked only after every tool they did see. When the app fits, every tool is
# armed exactly as before, in the same order.
_RANK_WORD_RX = re.compile(r"[a-z0-9]+")
_RANK_CAMEL_RX = re.compile(r"([a-z0-9])([A-Z])")
#: Words that say nothing about WHICH tool ("list my open pull requests").
_RANK_STOP: frozenset[str] = frozenset({
    "a", "an", "the", "my", "our", "your", "me", "i", "we", "us", "it", "its",
    "to", "of", "for", "in", "on", "at", "by", "with", "from", "into", "and",
    "or", "is", "are", "be", "was", "were", "this", "that", "these", "those",
    "please", "can", "could", "would", "will", "you", "all", "any", "some",
    "what", "which", "who", "how", "do", "does", "did", "about", "there",
    "here", "just", "also", "want", "need", "tell", "give", "let", "now",
    "jarvis", "mcp",
})
#: The short words people use for a longer one a tool names.
_RANK_ALIASES: dict[str, tuple[str, ...]] = {
    "pr": ("pull", "request"),
    "prs": ("pull", "request"),
    "repo": ("repository",),
    "repos": ("repository",),
    "dm": ("message",),
    "dms": ("message",),
    "mail": ("email",),
    "mails": ("email",),
    "doc": ("document",),
    "docs": ("document",),
}
#: A tool named by one of these verbs reads (when its server said nothing).
_RANK_READ_VERBS: frozenset[str] = frozenset({
    "get", "list", "search", "read", "fetch", "find", "query", "view", "show",
    "describe", "lookup", "count", "download", "check",
})
#: How much of a description is matched (descriptions can be long).
_RANK_DESC_CHARS = 400
#: Cached word sets per (tool name, description) — bounded.
_RANK_CACHE: "OrderedDict[tuple[str, str], tuple[frozenset[str], frozenset[str]]]" = OrderedDict()
_RANK_CACHE_MAX = 4096
#: Chat turns rank tools from worker threads at once; an OrderedDict's
#: get -> move_to_end -> popitem is not atomic, so a concurrent eviction could
#: raise KeyError between the read and the move (the turn then fell back to
#: name order). The lock covers only the cache steps, never the word work.
_RANK_CACHE_LOCK = threading.Lock()


def _rank_stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def rank_words(text: str) -> frozenset[str]:
    """The words of *text* a tool is matched on: camelCase and snake_case
    split, lower-cased, a plural folded ("requests" -> "request"), the short
    forms widened ("PRs" -> pull, request), the filler words dropped. Pure."""
    t = _RANK_CAMEL_RX.sub(r"\1 \2", str(text or "")[:4000]).lower()
    out: set[str] = set()
    for w in _RANK_WORD_RX.findall(t):
        if w in _RANK_ALIASES:
            out.update(_RANK_ALIASES[w])
            continue
        if w in _RANK_STOP or len(w) < 2:
            continue
        out.add(_rank_stem(w))
    return frozenset(out)


def _tool_rank_words(name: str, tool: Any) -> tuple[frozenset[str], frozenset[str]]:
    """``(name words, description words)`` for one registered tool, cached."""
    remote = str(getattr(tool, "remote_name", "") or name.rsplit("__", 1)[-1])
    desc = str(getattr(tool, "description", "") or "")[:_RANK_DESC_CHARS]
    key = (name, desc)
    with _RANK_CACHE_LOCK:
        hit = _RANK_CACHE.get(key)
        if hit is not None:
            _RANK_CACHE.move_to_end(key)
            return hit
    got = (rank_words(remote), rank_words(desc))
    with _RANK_CACHE_LOCK:
        _RANK_CACHE[key] = got
        while len(_RANK_CACHE) > _RANK_CACHE_MAX:
            _RANK_CACHE.popitem(last=False)
    return got


def _reads_only(name: str, tool: Any) -> bool:
    """Does this tool only read? Its server's own ``readOnlyHint`` (an MCP
    tool's ``write_like``) when it has one, else a reading verb first in its
    name. Wording only — this never grants anything."""
    ann = getattr(tool, "mcp_annotations", None)
    if isinstance(ann, dict) and "readOnlyHint" in ann:
        return ann.get("readOnlyHint") is True
    remote = str(getattr(tool, "remote_name", "") or name.rsplit("__", 1)[-1])
    first = _RANK_WORD_RX.findall(_RANK_CAMEL_RX.sub(r"\1 \2", remote).lower())[:1]
    return bool(first) and first[0] in _RANK_READ_VERBS


#: The per-call deadline scope of the tool call now executing (v1.288.0) —
#: set by ``ToolRegistry.invoke`` around ``tool.execute`` and read through
#: :func:`tool_deadline_expired`. A ContextVar, so a nested call (a sub-agent's
#: own tools) sees ITS scope and the outer call's comes back when it returns.
_DEADLINE_SCOPE: "ContextVar[asyncio.Timeout | None]" = ContextVar(
    "tool_deadline_scope", default=None
)


def tool_deadline_expired() -> bool:
    """Is the cancellation now unwinding this tool's ``execute`` the registry's
    per-call deadline, rather than the user or the client going away?

    For a tool that catches ``CancelledError`` to settle something it started
    (``delegate`` finalizing its child): a deadline is not the user, and the
    record must not say "cancelled by the user" when nobody pressed Stop."""
    cm = _DEADLINE_SCOPE.get()
    return cm is not None and cm.expired()


def tool_deadline_left() -> float | None:
    """Seconds left before the registry's per-call deadline cuts the running
    tool off (None when it has none). For a tool that WAITS on something
    (leap 06-a: ``rehearse`` on the phone waits for its report) and must
    answer before the deadline does."""
    cm = _DEADLINE_SCOPE.get()
    when = cm.when() if cm is not None else None
    if when is None:
        return None
    try:
        return when - asyncio.get_running_loop().time()
    except RuntimeError:
        return None


@dataclasses.dataclass(frozen=True)
class CallScope:
    """What the caller of ``ToolRegistry.invoke`` handed it for the call now
    executing (v1.470.0): the permission engine, this run's overrides and
    grants, and the ROSTER (``allowed_names``).

    A tool that runs OTHER tools on the model's behalf (``tool_script``)
    reads it through :func:`current_call_scope` and passes every nested call
    back through ``invoke`` with exactly these, so a call a script makes is
    judged as the same call made by the model itself would be — never by a
    second, looser rule. Set only while ``tool.execute`` runs."""

    perms: Any
    agent_overrides: "dict[str, str] | None"
    session_allow: "frozenset[str] | None"
    allowed_names: "frozenset[str] | None"
    deadline_s: "float | None"
    grants: Any = None
    scopes: Any = None
    card_allow: "frozenset[str] | None" = None


_CALL_SCOPE: "ContextVar[CallScope | None]" = ContextVar("tool_call_scope", default=None)


def check_extension_scope_and_reach(
    home: Path | str | None,
    server_name: str,
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
    local_only: bool = False,
    remote_http: bool = False,
) -> str | None:
    """C6-A4 (P0): Enforce ``kits/scope`` and ``kits/reach`` for a named MCP
    extension server (used by ``mcp_list_resources`` / ``mcp_read_resource``
    through ``tools`` so ``harness`` keeps its clean dependency boundary)."""
    if not home or not server_name:
        return None
    if project_id or workspace:
        from ..kits.scope import get_override

        ov = get_override(
            home,
            "extension",
            server_name,
            project_id=project_id,
            workspace=workspace,
        )
        if ov is False:
            return f"The '{server_name}' extension is switched off for this project — `{tool_name}` was not run."
    from ..kits.reach import check_tool_reach

    class _Proxy:
        def __init__(self, srv: str, is_http: bool) -> None:
            self.server_name = srv
            self.remote_http = is_http

    return check_tool_reach(
        home,
        tool_name,
        _Proxy(server_name, remote_http),
        args,
        local_only=local_only,
        workspace=workspace,
    )


def current_call_scope() -> "CallScope | None":
    """The :class:`CallScope` of the tool call now executing, else None."""
    return _CALL_SCOPE.get()


def values_key(ctx: Any) -> str:
    """Whose kept values a call reaches: the name its namespace is filed
    under (``_store_as`` and the ``repl`` tool both ask here).

    An agent run or a coding session has an id of its own, and that is the
    name, as it always was. Every CHAT turn runs under the one id "chat", so
    that id and the folder named ONE place for every chat in the folder: a
    long result a Local only chat set aside could be read from another chat
    answered by a cloud model. A chat's values are therefore filed under the
    chat itself, by the rule the script worker already uses
    (``tool_script.worker_key``): its saved thread, else the turn (a new
    chat's first message; the values follow the chat when it is saved,
    ``tool_script.adopt_turn_worker``). A chat call that names neither is
    filed under its own context (``ToolContext.own_id``): the values last for
    that message and no other message finds them."""
    sid = str(getattr(ctx, "session_id", "") or "")
    if sid != "chat":
        return sid
    from .tool_script import worker_key

    key, once = worker_key(ctx)
    if not once:
        return key
    own = str(getattr(ctx, "own_id", "") or "")
    return f"chat:call-{own}" if own else key


#: Sentinel for optional precomputed ``step`` passed into ``_remember_read``.
_UNSET_STEP: object = object()

#: Tools whose output is routinely LARGE enough to be worth keeping out of the
#: context window — the only ones that advertise ``_store_as`` (v1.159.0).
#:
#: Deliberately a short list rather than every tool. The parameter costs ~30
#: tokens of schema on every request it appears in, so putting it on all ~60
#: tools would spend more context than the feature saves — which would be a
#: peculiar way to build a context-saving feature. These are the ones that
#: return listings, documents, page text and search results.
VERBOSE_TOOLS: frozenset[str] = frozenset({
    "list_files", "grep", "file_search", "code_search",
    "read_file", "read_document", "extract_pdf", "convert_document",
    "excel_query", "batch_documents",
    "web_fetch", "web_search",
    "ltm_search", "recall", "history_search",
    "shell", "run_code",
})

#: What the model is told about it. One line: the `repl` tool's own description
#: carries the fuller explanation, and repeating it per tool is the cost above.
_STORE_AS_SCHEMA = {
    "type": "string",
    "description": (
        "Optional variable name. Binds this result into the session's Python "
        "namespace INSTEAD of returning it, and returns a one-line receipt — "
        "use the `repl` tool to inspect it (len, slicing, comprehensions). "
        "The variable is a dict: v['output'] is the tool's text payload, "
        "v['data'] its structured metadata. Prefer this whenever the result "
        "may be large."
    ),
}


#: v1.421.0 (Wave 1, A1): the tools whose ledger row records the shell
#: language their command was written in (``ToolInvocation.shell_syntax`` —
#: the same pair ``harness/dialects.SHELL_TARGETS`` names).
_COMMAND_TOOLS: frozenset[str] = frozenset({"shell", "process_start"})

#: Ceiling on the failure text composed for a failed tool call (v1.174.0).
#: Big enough for a real stack trace or a compiler's complaint, small enough
#: that a failing loop cannot spend the context window on repeats.
_FAILURE_DIAGNOSTIC_CHARS = 2000

#: Marker used when the captured stdout/stderr is longer than the budget. The
#: TAIL is what survives: a command that fails says WHY on its last lines, and
#: the head is usually progress noise.
_FAILURE_DROPPED = "[earlier output dropped]\n"

#: Header separating the tool's own error from the process output it captured.
_FAILURE_JOIN = "\n[output]\n"


def compose_failure_text(
    error: str | None,
    output: str | None,
    *,
    limit: int = _FAILURE_DIAGNOSTIC_CHARS,
) -> str:
    """The diagnostic a FAILED tool call hands to the model and the ledger.

    THE MEASURED BUG (v1.174.0): ``ShellTool`` already captured stderr into
    ``output`` — and every consumer threw it away, because both the runtime
    (``result.output if result.ok else result.error``) and this module's
    ``_record`` read ``error`` alone on failure. A real run spent five steps on
    five shell calls whose entire feedback was the string ``exit 1``. The model
    had nothing to correct, so it guessed, failed again, and burned its budget.

    Composed HERE, once, so the runtime, both chat lanes and the execution
    ledger all improve without touching any of them.

    Byte-identical to the old behaviour whenever there is no captured output —
    that is the additive guarantee, not a happy accident: a tool that only ever
    sets ``error`` gets its error back unchanged.

    STRICTLY ADDITIVE AT THE EDGES TOO (v1.174.0 review). Only the OUTPUT half is
    ever bounded. An earlier draft returned ``header[:limit]`` once the error
    alone filled the budget, so a feature whose entire purpose is to PRESERVE
    diagnostics could shorten the one part that was never lost before — a
    2100-char traceback got clipped only because the tool had also captured a
    byte of stdout. The error is now returned whole; the output tail is appended
    only while there is genuinely room for it (marker included), so the result
    never exceeds ``limit`` unless the error itself already did.
    """
    err = (error or "").strip()
    out = (output or "").strip()
    if not out:
        return err
    header = err or "the tool reported no error message"
    room = limit - len(header) - len(_FAILURE_JOIN)
    if room <= len(_FAILURE_DROPPED):
        # No honest room for a tail (nor for the marker that would admit the
        # tail was cut). Hand back the error EXACTLY as the tool wrote it.
        return header
    if len(out) > room:
        keep = room - len(_FAILURE_DROPPED)
        out = _FAILURE_DROPPED + out[len(out) - keep :]
    return header + _FAILURE_JOIN + out


#: What a call the process died during says on its ledger row (v1.335.0).
#: Two sentences, chosen by the intent's ``replay_safe``: a read can simply be
#: asked again; anything else may have changed something before the stop.
INTERRUPTED_SAFE = (
    "Iron Jarvis stopped while this was running (a restart or a crash), so it"
    " never finished. It only reads, so it is safe to run again."
)
INTERRUPTED_MAY_HAVE_LANDED = (
    "Iron Jarvis stopped while this was running (a restart or a crash), so its"
    " result was never recorded — its effect may have landed. Check before"
    " running it again."
)


#: The longest a tool waits for its intent to be written (v1.335.0).
INTENT_WAIT_S = 2.0
_INTENT_POOL: "Any | None" = None
_INTENT_POOL_LOCK = threading.Lock()


def _intent_pool() -> Any:
    """Two workers that only write intents — never queued behind the shared
    default executor's DB writes, grounding and notifier jobs."""
    global _INTENT_POOL
    if _INTENT_POOL is None:
        with _INTENT_POOL_LOCK:
            if _INTENT_POOL is None:
                import concurrent.futures

                _INTENT_POOL = concurrent.futures.ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="ij-tool-intent"
                )
    return _INTENT_POOL


# --------------------------------------------------------------------------- #
# THE DEADLINE COUNTS TIME AWAKE (v1.504.0, north-star 4.11).
# --------------------------------------------------------------------------- #
# asyncio's clock is ``time.monotonic``; on Windows with Python 3.12 that is
# ``GetTickCount64()``, which Microsoft documents as the time since the system
# STARTED (it names ``QueryUnbiasedInterruptTime`` for the time awake). So it
# runs on while the PC sleeps, and a call that had worked for seconds when the
# lid closed woke up past its deadline: "did not finish within 600 s". The
# per-call deadline is now measured on a clock that leaves sleep out. Python
# 3.13 moved ``time.monotonic`` to QueryPerformanceCounter, which also counts
# sleep, so this holds there too.

#: The awake clock (seconds), or None until first needed (``_awake_clock``).
#: Tests inject one here.
_AWAKE_CLOCK: "Any | None" = None


def _awake_clock() -> Any:
    """A clock that does not count time the PC spent asleep: the unbiased
    interrupt time on Windows (a plain kernel32 read that never waits),
    ``time.monotonic`` elsewhere (CLOCK_MONOTONIC already leaves suspend out
    on Linux; on macOS asyncio's own clock stops in sleep too)."""
    global _AWAKE_CLOCK
    if _AWAKE_CLOCK is not None:
        return _AWAKE_CLOCK
    import time as _time

    clock: Any = _time.monotonic
    if os.name == "nt":
        try:
            import ctypes

            query = ctypes.windll.kernel32.QueryUnbiasedInterruptTime  # type: ignore[attr-defined]
            query.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
            query.restype = ctypes.c_int

            def _unbiased() -> float:
                value = ctypes.c_ulonglong(0)
                if not query(ctypes.byref(value)):
                    raise OSError("QueryUnbiasedInterruptTime failed")
                return value.value / 10_000_000  # 100 ns units

            _unbiased()
            clock = _unbiased
        except Exception:  # noqa: BLE001 — no awake clock: the old behaviour
            _log.debug("no unbiased interrupt time; the deadline counts sleep", exc_info=True)
    _AWAKE_CLOCK = clock
    return clock


#: The check runs this much BEFORE the scope's own timer, so after a wake (when
#: both are due at once) it runs first and can move the timer on.
_AWAKE_CHECK_EARLY_S = 0.001
#: Left this little (or less) of the awake time: the scope's timer is let fire
#: (the two clocks tick at about 16 ms on Windows).
_AWAKE_SLACK_S = 0.02


class _AwakeDeadline:
    """Keeps an entered ``asyncio.timeout(seconds)`` scope to *seconds* of time
    AWAKE. The scope keeps a real deadline on the loop's clock (``cm.when()``,
    which ``mcp/client`` reads for its read timeout); a check due just before
    it reads the awake clock and, when the deadline was reached only because
    the PC slept, moves the scope's deadline on by what is left. A deadline
    really reached is left to the scope's own timer, so ``cm.expired()`` stays
    the one test of OUR deadline."""

    def __init__(self, cm: Any, seconds: float) -> None:
        self._loop = asyncio.get_running_loop()
        self._cm = cm
        self._seconds = float(seconds)
        self._clock = _awake_clock()
        self._start = self._clock()
        self._handle: Any = None
        self._arm(self._seconds)

    def _arm(self, left: float) -> None:
        when = self._loop.time() + left
        self._cm.reschedule(when)
        self._handle = self._loop.call_at(when - _AWAKE_CHECK_EARLY_S, self._check)

    def _check(self) -> None:
        try:
            left = self._seconds - (self._clock() - self._start)
        except Exception:  # noqa: BLE001 — cannot read it: the deadline stands
            return
        if left > _AWAKE_SLACK_S:
            self._arm(left)

    def cancel(self) -> None:
        self._done = True
        if self._handle is not None:
            self._handle.cancel()

    def restart(self) -> bool:
        """Give the call its whole time again, counted from NOW (an app's
        ``notifications/progress``: the call is alive, not wedged). Loop
        thread only. Bounded by :data:`PROGRESS_KEEPALIVE_MAX_S` from the
        first start, so a server that only ever reports progress is still cut
        off. True when the deadline moved."""
        if getattr(self, "_done", False) or self._cm.expired():
            return False
        first = getattr(self, "_first", None)
        if first is None:
            first = self._first = self._start
        try:
            now = self._clock()
        except Exception:  # noqa: BLE001 — cannot read the clock: unchanged
            return False
        if now - first + self._seconds > PROGRESS_KEEPALIVE_MAX_S:
            return False
        self._start = now
        if self._handle is not None:
            self._handle.cancel()
        self._arm(self._seconds)
        return True


#: The longest one tool call may be kept alive by its app's progress
#: notifications, counted from the call's start (an hour).
PROGRESS_KEEPALIVE_MAX_S = 3600.0

#: The current call's awake deadline (set beside ``_DEADLINE_SCOPE``).
_AWAKE_SCOPE: "ContextVar[_AwakeDeadline | None]" = ContextVar(
    "tool_awake_deadline", default=None
)


def deadline_keepalive() -> "Callable[[], None] | None":
    """A THREAD-SAFE callable that restarts the current tool call's deadline
    (:meth:`_AwakeDeadline.restart`), or None when the call has no deadline.
    For an app call: a ``notifications/progress`` for this call arrives on
    the transport's reader thread and means the call is still working."""
    awake = _AWAKE_SCOPE.get()
    if awake is None:
        return None
    loop = awake._loop

    def _keep() -> None:
        try:
            loop.call_soon_threadsafe(awake.restart)
        except RuntimeError:  # the loop closed: nothing to keep alive
            pass

    return _keep


#: v1.504.0 (4.7): the line a successful change carries when its before-copy
#: could not be taken (``capture_undo`` raised): there is no Undo for it.
CAPTURE_FAILED_NOTE = "This change can't be undone: its earlier version could not be kept."
#: How much of a call's answer its ledger row keeps.
LEDGER_OUTPUT_CHARS = 4000


def ledger_output(output: str) -> str:
    """The answer as the ledger row keeps it: its first ``LEDGER_OUTPUT_CHARS``
    characters, and ``CAPTURE_FAILED_NOTE`` when the cut would drop it
    (40-a: Your day finds a change kept without its earlier version by that
    note, so a long answer must not lose it)."""
    kept = output[:LEDGER_OUTPUT_CHARS]
    if CAPTURE_FAILED_NOTE in output and CAPTURE_FAILED_NOTE not in kept:
        kept = output[: LEDGER_OUTPUT_CHARS - len(CAPTURE_FAILED_NOTE) - 1] + "\n" + CAPTURE_FAILED_NOTE
    return kept


def interrupted_note(safe: bool) -> str:
    return INTERRUPTED_SAFE if safe else INTERRUPTED_MAY_HAVE_LANDED


def _stamp_workspace(desc: "dict[str, Any]", workspace: Any) -> "dict[str, Any]":
    """Record WHICH workspace the envelope's relative path is against
    (v1.166.3). POST /undo used to reconstruct the workspace from the
    Session table — and chat runs every turn as session id "chat",
    which has no row, so every chat undo resolved against a guessed
    folder (workspaces_dir/chat) and either 409'd or targeted the
    wrong tree. Chat's tool workspace also varies per turn (uploads
    vs. the grounded project), so only capture-time truth can work.
    Best-effort: an unparseable envelope is left untouched."""
    try:
        meta = json.loads(desc.get("pre_inline") or "{}")
    except (TypeError, ValueError):
        return desc
    if not isinstance(meta, dict) or meta.get("workspace"):
        return desc
    try:
        meta["workspace"] = str(Path(workspace).resolve())
    except Exception:  # noqa: BLE001 — never fail the recording
        return desc
    return {**desc, "pre_inline": json.dumps(meta)}


#: The longest turn or chat id a ledger row keeps (the page's own ids are
#: far shorter; a caller's own choice is cut, never refused).
STAMP_CHARS = 200


def turn_stamp(ctx: Any) -> "tuple[str | None, str | None]":
    """Next leaps 40-b: ``(turn_id, thread_id)`` a call's ledger row carries —
    the chat reply it belongs to (``ctx.turn_id``: BOTH chat lanes fill it
    from the page's named turn, MIRROR NOTE) and the saved chat. A new
    chat's first reply is asked before the chat has an id; the chat it is
    linked to while it runs (``core.turn_ref``, the LIVE id) is taken then,
    and ``records_day.home_turn`` names it on the rows written before the
    link. None for each that is unknown (an agent run, a schedule, a page:
    no reply made the call). Pure but for that one read; never raises."""
    turn = str(getattr(ctx, "turn_id", "") or "").strip()[:STAMP_CHARS]
    thread = str(getattr(ctx, "thread_id", "") or "").strip()[:STAMP_CHARS]
    if turn and not thread:
        try:
            from ..core.turn_ref import CURRENT

            ref = CURRENT.get()
            if ref is not None and ref.turn_id == turn:
                thread = str(ref.thread_id() or "").strip()[:STAMP_CHARS]
        except Exception:  # noqa: BLE001 — the link names it later
            thread = ""
    return (turn or None, thread or None)


def _journal_row(ctx: ToolContext, name: str, inv_id: str, undo: "dict[str, Any]") -> "dict[str, Any]":
    """The ``UndoJournal`` row for a captured inverse, as the ORM would write
    it (one shape for the intent's row and the finished row's)."""
    # The inverse descriptor (from Tool.capture_undo) is a small,
    # redaction-safe dict; the big pre-image itself is already a blob
    # ref or a small inline value inside it.
    stamped = _stamp_workspace(undo, ctx.workspace)
    return row_values(
        UndoJournal,
        action_id=inv_id,
        session_id=ctx.session_id,
        agent_run_id=ctx.agent_run_id,
        tool=name,
        kind=str(stamped.get("kind") or ""),
        reversible=bool(stamped.get("reversible", True)),
        pre_ref=stamped.get("pre_ref"),
        pre_inline=stamped.get("pre_inline"),
        pre_sha256=stamped.get("pre_sha256"),
        post_sha256=stamped.get("post_sha256"),
    )


def _journal_desc(j: UndoJournal) -> "dict[str, Any]":
    return {
        "kind": j.kind, "reversible": bool(j.reversible), "pre_ref": j.pre_ref,
        "pre_inline": j.pre_inline, "pre_sha256": j.pre_sha256,
        "post_sha256": j.post_sha256,
    }


def _home_of(engine: Any) -> "Path | None":
    """The app's home from its database file (``<home>/ironjarvis.db``, the
    same reading ``core/db.prune`` uses); None for a database in memory."""
    try:
        db_file = engine.url.database
    except Exception:  # noqa: BLE001
        return None
    if not db_file or db_file == ":memory:":
        return None
    return Path(db_file).parent


#: A before-copy younger than this is never reclaimed: it may belong to a
#: capture whose row is still on its way.
ORPHAN_GRACE_S = 600.0


def reclaim_orphan_preimages(
    engine: Any, home: Any, *, now: "float | None" = None, grace_s: float = ORPHAN_GRACE_S
) -> int:
    """Remove every before-copy under ``<home>/undo/`` that no journal row
    refers to (v1.504.0, 4.1). Such a blob was written by a capture whose
    call never got a row (a crash between the two, a failed ledger write);
    nothing could ever read it, and nothing pruned it. A row's ``pre_ref``
    and a ``files_patch`` envelope's per-file ``ref`` both count. Returns how
    many were removed. Sync, best-effort; never raises."""
    import time as _time

    from sqlmodel import select

    from .undo import PATCH_UNDO_KIND, patch_entries, read_envelope

    try:
        store = Path(home) / "undo"
        if not store.is_dir():
            return 0
        files = [f for f in store.iterdir() if f.is_file() and f.suffix == ".bin"]
        if not files:
            return 0
        used: set[str] = set()
        with session_scope(engine) as db:
            for ref in db.exec(
                select(UndoJournal.pre_ref).where(UndoJournal.pre_ref != None)  # noqa: E711
            ).all():
                used.add(str(ref))
            for kind, inline in db.exec(
                select(UndoJournal.kind, UndoJournal.pre_inline).where(
                    UndoJournal.kind == PATCH_UNDO_KIND
                )
            ).all():
                for entry in patch_entries(read_envelope({"pre_inline": inline})):
                    if entry.get("ref"):
                        used.add(str(entry["ref"]))
        cutoff = (now if now is not None else _time.time()) - grace_s
        removed = 0
        for f in files:
            try:
                if f.name in used or f.stat().st_mtime > cutoff:
                    continue
                f.unlink()
                removed += 1
            except OSError:
                continue
        return removed
    except Exception:  # noqa: BLE001 — reclaiming must never fail a boot
        _log.warning("could not reclaim unused before-copies", exc_info=True)
        return 0


def _settle_at_boot(db: Any, j: UndoJournal, home: "Path | None", drops: list) -> None:
    """One inverse whose call's process is gone (it died mid-call, or the call
    was cut off and its worker ran on): hashed now, every worker being dead
    (``undo.settle_unfinished``, finished). Kept with an exact after-hash, or
    deleted (its before-copy queued in *drops*, removed after the commit)."""
    desc = _journal_desc(j)
    settled = settle_unfinished(desc, workspace=None, home=home or "", finished=True, reclaim=False)
    if settled is None:
        db.delete(j)
        drops.append(desc)
        return
    j.post_sha256 = settled.get("post_sha256")
    j.pre_inline = settled.get("pre_inline")
    db.add(j)


def reconcile_interrupted_tool_calls(engine: Any) -> int:
    """Boot step (v1.335.0): every ``ToolIntent`` left by a process that died
    mid-call becomes a failed ``ToolInvocation`` with the SAME id saying so.

    An intent whose id already has a row is only removed — a cancel can write
    its row before a late intent write lands. Returns how many calls were
    recorded as interrupted. Sync; the lifespan runs it off the loop.

    v1.504.0 (4.1): the inverse such a call journaled with its intent is
    SETTLED here — kept with the after-hash of what is on disk, or removed
    with its before-copy when the hash proves nothing changed — and so is
    every inverse a stopped call left marked "interrupted". Then the
    before-copies no row refers to are reclaimed."""
    from sqlmodel import select

    from ..core.ids import new_uid
    from ..core.models import EventRecord
    from .undo import INTERRUPTED_KEY

    home = _home_of(engine)
    drops: list = []
    recorded = 0
    with session_scope(engine) as db:
        intents = list(db.exec(select(ToolIntent)).all())
        for it in intents:
            if db.get(ToolInvocation, it.id) is None:
                j = db.get(UndoJournal, it.id)
                if j is not None:
                    _settle_at_boot(db, j, home, drops)
                # The same `tool.executed` a cancelled call publishes, written
                # straight to the event log (nothing is subscribed yet at
                # boot): the Activity page reads events, not this table.
                db.add(
                    EventRecord(
                        id=new_uid("evt"),
                        type=EventType.TOOL_EXECUTED,
                        session_id=it.session_id,
                        payload_json=json.dumps({
                            "tool": it.tool, "ok": False,
                            "mode": getattr(it.verdict, "value", str(it.verdict)),
                            "invocation_id": it.id,
                            "reversibility": it.reversibility,
                            "risk_class": None, "interrupted": True,
                            "restart": True,
                        }),
                    )
                )
                db.add(
                    ToolInvocation(
                        id=it.id,
                        session_id=it.session_id,
                        agent_run_id=it.agent_run_id,
                        tool=it.tool,
                        args_json=it.args_json,
                        verdict=it.verdict,
                        ok=False,
                        output=interrupted_note(bool(it.replay_safe)),
                        reversibility=it.reversibility,
                        grant_id=it.grant_id,
                        created_at=it.started_at,
                        # 40-b: still under the reply that made the call, so
                        # a change it kept is on that reply's line.
                        turn_id=it.turn_id,
                        thread_id=it.thread_id,
                    )
                )
                recorded += 1
            db.delete(it)
        # Inverses a STOPPED call left unproven (its worker could still write
        # when its row was written): every worker of that process is gone now.
        for j in db.exec(
            select(UndoJournal)
            .where(UndoJournal.applied_at == None)  # noqa: E711
            .where(UndoJournal.pre_inline.contains(f'"{INTERRUPTED_KEY}": true'))  # type: ignore[union-attr]
        ).all():
            _settle_at_boot(db, j, home, drops)
        db.commit()
    if home is not None:
        for desc in drops:
            drop_preimages(home, desc)
        reclaim_orphan_preimages(engine, home)
    return recorded


def _note_turn_call(ctx: Any, name: str) -> None:
    """Next leaps 20-a review: a call the model MADE in a turn, whatever
    became of it (run, failed, refused, declined on its card), noted for the
    turn's end once a lookup of that turn has answered
    (``capability_search/join.FOUND.note_call``). In memory; never raises."""
    try:
        if not str(getattr(ctx, "turn_id", "") or "").strip():
            return
        from ..capability_search.join import FOUND, turn_key

        FOUND.note_call(turn_key(ctx), name)
    except Exception:  # noqa: BLE001 — a note only; the call goes on
        pass


def risk_value(tool: "Tool | None") -> str | None:
    """The ``risk_class`` string that rides a ``tool.executed`` /
    ``tool.denied`` payload (v1.237.0, D12/D24, plan §8.1 and §10.4).

    READ FOR LOGGING ONLY. Ship 1 (v1.235.0) landed ``Tool.risk_class`` inert
    and said so in its own docstring; this is the ship that starts reading it,
    and it reads it in exactly one direction: onto the event payload beside
    ``reversibility``, which is the precedent this follows line for line. It
    NEVER reaches ``perms.authorize``, is never compared against a
    ``PermissionMode``, and cannot lower a verdict — ``DENY_FLOOR_TOOLS``
    stays authoritative, so a browser tool cannot declare its way down off
    the floor by claiming ``READ``.

    The silent failure this helper's shape catches, and why it is not a bare
    ``tool.risk_class.value``:

    * **A tool that declares a plain string.** ``risk_class = "page_action"``
      is what a hand-written or dynamically-built tool will do, and
      ``.value`` on a ``str`` raises ``AttributeError`` — from inside the
      publish path of EVERY tool call, which would turn one malformed tool
      into a daemon-wide outage. ``str()`` is taken instead, so the payload
      carries what was declared.
    * **A tool with no attribute at all.** ``getattr`` with the fail-safe
      default matches ``reversibility``'s treatment above: an undeclared tool
      is logged as the strictest class, never as a read. A row that reads
      ``read`` for a call that changed a page is the one wrong answer an
      audit log must not give, because it is wrong in the reassuring
      direction.
    * **No tool at all** (an unknown name the model invented) is ``None``,
      exactly as ``reversibility`` is ``None`` on that path: there is no
      declaration to report, and inventing ``external_commit`` for a call
      that never existed would put a phantom high-risk row in the audit view.
    """
    if tool is None:
        return None
    value = getattr(tool, "risk_class", RiskClass.EXTERNAL_COMMIT)
    if isinstance(value, RiskClass):
        return value.value
    return str(value) if value else RiskClass.EXTERNAL_COMMIT.value


#: Tools whose successful text output is worth REMEMBERING for the rest of a
#: session (contract 3, v1.174.0).
#:
#: The evidence: on a 26-file folder an agent called ``extract_pdf`` six times
#: (one file twice) and then ``read_document`` six times — three of them on
#: files it had ALREADY read two steps earlier. Twelve of eighteen tool calls
#: re-derived text the run already had.
#:
#: The cache is deliberately NOT keyed on the tool name, because the wasteful
#: pattern in the evidence crosses tools: ``extract_pdf`` then ``read_document``
#: on the same PDF. What identifies a read is the FILE, not the door used to
#: open it — so the note names which call produced the text.
#:
#: BUT THE DOORS ARE NOT EQUALLY CAPABLE (v1.174.0 review), and that is the one
#: thing the file-identity key cannot see. ``read_document``/``extract_pdf``
#: carry a router and can transcribe a scan; ``read_file`` is constructed by
#: ``default_registry()`` with no resolver, so it returns a scanned PDF's empty
#: extraction. Serving THAT to a later ``read_document`` would let the blind
#: door permanently answer for the sighted one — on the acceptance folder (11
#: image-only scans) any file opened with ``read_file`` first would stay
#: unreadable for the rest of the scope. So each entry records whether the call
#: that produced it could OCR, and an OCR-capable tool never accepts an entry
#: produced without that capability. See ``_ocr_capable``.
def _source_map_of(result: "ToolResult | None") -> "dict[str, Any] | None":
    """A successful reader's own map of its answer (v1.549.0, idea 30-a:
    ``documents/sources``), or None."""
    if result is None or not result.ok or not isinstance(result.data, dict):
        return None
    smap = result.data.get("source_map")
    return smap if isinstance(smap, dict) else None


def _wrote_of(tool: Any, args: Any, result: "ToolResult | None") -> str:
    """H-1: the absolute path a SUCCESSFUL call really wrote, as its tool
    says it (``Tool.wrote_path``); "" for anything else (a failed call, a
    tool that says nothing, a relative answer). Never raises."""
    if tool is None or result is None or not result.ok:
        return ""
    try:
        path = str(tool.wrote_path(args if isinstance(args, dict) else {}, result) or "").strip()
    except Exception:  # noqa: BLE001 — the row still lands, with the call's own arguments
        _log.warning("could not read where %s wrote", getattr(tool, "name", "?"), exc_info=True)
        return ""
    import os

    return path if path and os.path.isabs(path) else ""


def _canonical_json_obj(value: Any) -> Any:
    """Recursively sort mapping keys (and string-only ``required`` arrays) so
    dynamic/MCP JSON schemas serialize with deterministic byte-stable order
    across process restarts and async server reconnects."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k in sorted(value, key=str):
            v = value[k]
            if k == "required" and isinstance(v, list) and all(isinstance(x, str) for x in v):
                out[k] = sorted(dict.fromkeys(v))
            else:
                out[k] = _canonical_json_obj(v)
        return out
    if isinstance(value, list):
        return [_canonical_json_obj(v) for v in value]
    return value


def _canonicalize_dynamic_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize a custom or MCP tool spec's schema key ordering without
    touching built-in tool specs (which preserve their literal order)."""
    out = dict(spec)
    for schema_key in ("input_schema", "parameters"):
        if isinstance(out.get(schema_key), dict):
            out[schema_key] = _canonical_json_obj(out[schema_key])
    return out


def _record_fill(tool: Any, undo: "dict[str, Any] | None") -> "Callable[[], None] | None":
    """Next leaps 40-b review 3: for a ``record_restore`` row, the blocking
    step that adds what the change LEFT (``settings.records.settle_left``) to
    the row before it is written, so its Undo never writes over a change made
    since; ``None`` for any other row. Built with no await (see the call
    site); never raises."""
    if not isinstance(undo, dict) or undo.get("kind") != "record_restore":
        return None
    platform = getattr(tool, "platform", None)
    if platform is None:
        return None
    try:
        from ..settings.records import settle_left
    except Exception:  # noqa: BLE001 — no fill: that Undo is as before
        return None
    return lambda: settle_left(platform, undo)


CACHEABLE_READ_TOOLS: frozenset[str] = frozenset(
    {"read_file", "read_document", "extract_pdf"}
)

#: Bounds. The cache lives for the life of the process, so both the entry count
#: and the size of any single entry are capped; an oversized read is simply not
#: remembered (an optimisation that declines is still correct).
_READ_CACHE_MAX_ENTRIES = 256
_READ_CACHE_MAX_CHARS = 400_000
#: v1.333.0 (D8): a budget on the cache's TOTAL text as well. By count alone
#: the cache could hold 256 x 400k chars (~100M characters, a few hundred MB
#: of str) for the life of the daemon; eviction stays least-recently-used.
_READ_CACHE_MAX_TOTAL_CHARS = 8_000_000

#: Tools whose SUCCESS means the filesystem may have changed under the cache.
#:
#: THE BUG THIS REPLACES (v1.174.0 review): the invalidation used to fire on
#: ``reversibility != READONLY``, which is UNDO semantics standing in for "wrote
#: something". ``Reversibility`` defaults to IRREVERSIBLE (the fail-safe answer
#: for undo), so 69 of the 87 registered tools purged the scope on success —
#: including pure readers like ``worklist_status``, ``memory_read``,
#: ``blackboard_read``, ``recall``, ``tool_list`` and ``web_search``. In the
#: supervisor loop this wave ships (``worklist_next`` → read → rename →
#: ``worklist_done``) a non-READONLY call sits between every pair of reads, so
#: the cache would essentially never hit in the run it was written for.
#:
#: An explicit list is a maintenance cost, and it is the honest one: undo
#: capability is not a filesystem-mutation signal and never was. It is BACKED UP
#: by two objective signals the registry already holds — a journalled undo
#: descriptor and ``created_paths`` — so a tool that really wrote something
#: still drops the scope even if nobody remembered to list it here.
_MUTATING_TOOLS: frozenset[str] = frozenset({
    # arbitrary code / commands
    "shell", "run_code", "code_run", "repl", "run_data_script",
    # direct file writes
    "write_file", "edit_file", "write_document", "convert_document",
    "redact_pii", "pdf_arrange", "pdf_split",
    "excel_edit", "excel_apply_spec", "batch_documents",
    "docx_edit", "pdf_form_fill",
    "pptx_edit",  # idea 32-c
    "image_convert", "image_resize",
    "pixio_generate",
    # the IJ harness (v1.364.0): its editors, and a long-running program
    # (which can write while it runs) and what is typed into it
    "multi_edit", "apply_patch", "notebook_edit", "process_start", "process_write",
    # anything that hands the work to something else that can write
    "delegate", "delegate_remote", "spawn_agent", "workflow_run",
    # Native Swarm (v1.805.0): worker spawns and branch merges can mutate the workspace
    "swarm_spawn", "swarm_merge",
    # next leaps 35-b: another program, which can save a file (an Export)
    "desktop_press", "desktop_type", "desktop_choose", "desktop_key",
})


#: Framework control keys stripped or consumed outside a tool's own schema
#: (must never be flagged as unknown user arguments).
_SHAPE_CONTROL_KEYS: frozenset[str] = frozenset({"_store_as", "_isolate", "_from_script"})

#: Tools that deliberately omit credential/secret fields from ``input_schema``
#: and enforce dedicated North Star no-card secure-card refusals (plus secret
#: redaction) inside ``spend_check()`` / ``execute()``. Unknown credential keys
#: on these tools defer to the tool so its specific refusal runs instead of a
#: generic unknown-argument error, while ordinary typos (e.g. ``foo``/``dir``)
#: are still caught here.
_SECRET_REFUSING_TOOLS: frozenset[str] = frozenset({
    "channel_connect",
    "app_connect",
    "secret_set",
    "config_secret",
    "web_service_add",
    "mcp_server_add",
    "model_server_add",
    "account_add",
    "memory_base_add",
})
_SECRET_DEFER_KEY_RX = re.compile(
    r"(?i)(token|key|secret|passw|pwd|auth|bearer|credential|cookie|dsn|connection|(?:^|[_.-])pat(?:$|[_.-])|_url$)"
)
_SECRET_EXTRA_KEYS_BY_TOOL: dict[str, frozenset[str]] = {
    "account_add": frozenset({"code"}),
    "secret_set": frozenset({"value"}),
    "config_secret": frozenset({"value"}),
}


def _defers_secret_arg_to_tool(tool_name: str, key: str) -> bool:
    if tool_name not in _SECRET_REFUSING_TOOLS:
        return False
    low = str(key or "").strip().lower()
    if low in _SECRET_EXTRA_KEYS_BY_TOOL.get(tool_name, ()):
        return True
    return bool(_SECRET_DEFER_KEY_RX.search(low))

#: Common cross-model parameter aliases suggested ONLY when the target key
#: exists in the tool's declared ``properties`` (M2 self-correction hints).
_ARG_ALIAS_HINTS: dict[str, tuple[str, ...]] = {
    "dir": ("path", "directory", "folder", "workspace"),
    "directory": ("path", "folder", "dir"),
    "folder": ("path", "directory", "dir"),
    "file": ("path", "file_path"),
    "file_path": ("path",),
    "filepath": ("path",),
    "filename": ("path", "name"),
    "start_line": ("offset", "start", "from_line"),
    "end_line": ("limit", "end", "to_line"),
    "line_start": ("offset", "start"),
    "line_end": ("limit", "end"),
    "lines": ("limit",),
    "max_lines": ("limit",),
    "regex": ("pattern", "query"),
    "search": ("query", "pattern"),
    "q": ("query",),
    "value": ("text", "content", "value"),
    "text": ("content", "text"),
    "body": ("content", "text", "body"),
    "cmd": ("command",),
    "old_str": ("old", "old_string"),
    "new_str": ("new", "new_string"),
    "old_text": ("old", "old_string"),
    "new_text": ("new", "new_string"),
}


def _suggest_arg_name(bad_key: str, allowed_keys: list[str]) -> str:
    """Best valid parameter name for a misspelled/aliased *bad_key*, or ``""``."""
    low = bad_key.lower()
    allowed_set = set(allowed_keys)
    for cand in _ARG_ALIAS_HINTS.get(low, ()):
        if cand in allowed_set:
            return cand
    matches = difflib.get_close_matches(bad_key, allowed_keys, n=1, cutoff=0.55)
    if matches:
        return matches[0]
    lower_map = {k.lower(): k for k in allowed_keys}
    ci_matches = difflib.get_close_matches(low, list(lower_map), n=1, cutoff=0.55)
    if ci_matches:
        return lower_map[ci_matches[0]]
    return ""


def _enum_value_ok(
    value: Any,
    allowed_enum: list[Any],
    extra_aliases: tuple[Any, ...] = (),
) -> bool:
    """True when *value* matches an entry in *allowed_enum* or *extra_aliases*
    (case/whitespace-tolerant for strings, respecting Python bool vs int
    distinction and string-encoded numeric leniency)."""
    candidates = [*allowed_enum, *extra_aliases]
    val_norm = value.strip().lower() if isinstance(value, str) else None
    for opt in candidates:
        if value == opt and (type(value) is bool) == (type(opt) is bool):
            return True
        if val_norm is not None and isinstance(opt, str) and val_norm == opt.strip().lower():
            return True
    if isinstance(value, str) and not any(isinstance(opt, str) for opt in candidates):
        raw = value.strip()
        for opt in candidates:
            if isinstance(opt, bool):
                continue
            if isinstance(opt, int):
                try:
                    if int(raw) == opt:
                        return True
                except ValueError:
                    pass
            elif isinstance(opt, float):
                try:
                    if float(raw) == opt:
                        return True
                except ValueError:
                    pass
    return False


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        #: names of agent/user-authored (custom) tools, expanded by the
        #: ``"custom:*"`` allowlist sentinel so every agent can reach them.
        self._custom: set[str] = set()
        #: names of external MCP tools (``mcp__<server>__<tool>``), expanded by
        #: the ``"mcp:*"`` allowlist sentinel. Kept SEPARATE from ``_custom`` so
        #: an agent can opt into user-authored tools without also inheriting
        #: every connected external integration (Gmail/Drive/GitHub/...).
        self._mcp: set[str] = set()
        #: In-flight ledger jobs — held so the tasks are not garbage-collected
        #: before they land. Two kinds live here: the interrupted-row task for a
        #: call cancelled mid-execute (v1.228.0, CL1) and, since v1.237.0, the
        #: TERMINAL row + event of every finished call, so a cancel delivered
        #: after `execute` returned cannot erase the record of an effect that
        #: already happened. Both are entered and discarded within one call.
        self._interrupt_jobs: set = set()
        #: READ CACHE (contract 3, v1.174.0). ``key -> {output, data, tool,
        #: step}``, LRU-ordered. See ``CACHEABLE_READ_TOOLS``.
        self._read_cache: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
        #: Characters held across every cached read (v1.333.0, D8).
        self._read_cache_chars = 0
        #: Per-scope mutation generation. Bumped by every SUCCESSFUL non-readonly
        #: tool call, which also purges that scope's cached reads — see
        #: ``_invalidate_scope`` for why mtime+size alone is not enough.
        self._scope_gen: dict[str, int] = {}

    def _invalidate_spec_caches(self, name: str) -> None:
        """Drop cached per-tool spec dicts for ``name`` on register/unregister."""
        for attr in ("_store_as_spec_cache", "_script_spec_cache"):
            cache = getattr(self, attr, None)
            if isinstance(cache, dict) and cache:
                for key in [k for k in cache if isinstance(k, tuple) and k and k[0] == name]:
                    cache.pop(key, None)

    def _repl_armed(self, names: "Iterable[str] | None") -> bool:
        """True only when a REPL registry is wired AND ``repl`` is reachable
        in this turn's allowed tool set (``None`` means unrestricted)."""
        if getattr(self, "_repl", None) is None:
            return False
        return names is None or "repl" in names

    def register(self, tool: Tool, custom: bool = False, mcp: bool = False) -> None:
        if not tool.name:
            raise ValueError("tool must have a name")
        self._invalidate_spec_caches(tool.name)
        self._tools[tool.name] = tool
        if custom:
            self._custom.add(tool.name)
        if mcp:
            self._mcp.add(tool.name)

    def unregister(self, name: str) -> bool:
        """Remove a tool (used when a custom or MCP tool is deleted). False if absent."""
        self._invalidate_spec_caches(name)
        self._custom.discard(name)
        self._mcp.discard(name)
        return self._tools.pop(name, None) is not None

    def register_swarm_tools(self) -> list[str]:
        """Register the Native Swarm built-in tools (v1.805.0).

        They stay unarmed by default in plain chat, Solo, and Standard Team
        coding sessions, and are armed ONLY when ``team.mode == "swarm"``.
        """
        from ..harness.swarm_tools import swarm_tools

        registered: list[str] = []
        for tool in swarm_tools():
            self.register(tool)
            registered.append(tool.name)
        return registered

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def custom_names(self) -> list[str]:
        return sorted(self._custom)

    def mcp_names(self, server: str | None = None) -> list[str]:
        """Registered external MCP tool names. With ``server`` given, only the
        tools of ``mcp__<server>__*`` (used to count/unload one server's tools)."""
        if server is None:
            return sorted(self._mcp)
        prefix = f"mcp__{server}__"
        return sorted(n for n in self._mcp if n.startswith(prefix))

    def pick_for_message(self, names: Iterable[str], text: str, limit: int) -> list[str]:
        """At most *limit* of *names* to arm for a chat message (v1.358.0,
        G15/G39 — see the note above :func:`rank_words`). Every name, in the
        order given, when they fit; else the *limit* best for *text* (most
        words shared with the tool's name, then its description; read-only
        first on a tie; a tool not yet seen on the app's card last), still in
        the order given. Only names this registry holds are considered. Dict
        reads and a bounded word match, so it may run ON the loop (the
        callers read the registry there). Never raises: a fault keeps the
        first *limit* in the order given (the old behaviour)."""
        pool = list(dict.fromkeys(n for n in names or [] if n))
        if limit <= 0:
            return []
        if len(pool) <= limit:
            return pool
        try:
            msg = rank_words(text)
            ranked: list[tuple[int, int, int, int, str]] = []
            for i, name in enumerate(pool):
                tool = self._tools.get(name)
                unseen = 1 if bool(getattr(tool, "quarantined", False)) else 0
                name_w, desc_w = _tool_rank_words(name, tool)
                score = 3 * len(msg & name_w) + len(msg & (desc_w - name_w))
                ranked.append((unseen, -score, 0 if _reads_only(name, tool) else 1, i, name))
            ranked.sort()
            keep = {name for *_rest, name in ranked[:limit]}
            return [n for n in pool if n in keep]
        except Exception:  # noqa: BLE001 — arming must never fail a turn
            _log.debug("ranking an app's tools failed", exc_info=True)
            return pool[:limit]

    def specs(
        self,
        allowed: list[str] | None = None,
        *,
        project_id: str | None = None,
        workspace: str | Path | None = None,
        home: Path | str | None = None,
    ) -> list[dict[str, Any]]:
        tools = list(self._tools.values())
        if allowed is not None:
            allow = set(allowed)
            wild = "custom:*" in allow  # reach every custom tool, by name unknown
            mcp_wild = "mcp:*" in allow  # reach every connected MCP tool
            tools = [
                t for t in tools
                if t.name in allow
                or (wild and t.name in self._custom)
                or (mcp_wild and t.name in self._mcp)
            ]
        # Plug-in plan P1b: omit extensions switched off for this project/folder
        # so the model is never offered a tool that would be refused.
        if home is not None and (project_id or workspace):
            from ..kits.scope import filter_tools_for_context

            tools = filter_tools_for_context(home, tools, project_id=project_id, workspace=workspace)
        # ADVERTISE-TIME HEALTH (v1.205.0): a custom tool whose program is no
        # longer installed is not offered to models — every model-facing
        # catalog (both chat lanes, the agent runtime, decompose) builds
        # through here, so gating once covers them all. The record itself is
        # NEVER deleted: it stays in the dynamic-tool registry and on the
        # Tools page (GET /tools/custom reads that directly), where the user
        # can see it and choose to delete it. Grounded in a live task where a
        # dead `rename_real_file` was advertised forever and failed 22/22.
        tools = [t for t in tools if not self._unavailable_custom(t)]
        # KV-CACHE DETERMINISM: keep built-in tools in their canonical boot
        # registration order first, and sort dynamic custom/MCP tools by name
        # so async MCP discovery arrival order never permutes the tools prefix.
        builtins_ordered = [
            t for t in tools if t.name not in self._custom and t.name not in self._mcp
        ]
        dynamic_ordered = sorted(
            (t for t in tools if t.name in self._custom or t.name in self._mcp),
            key=lambda t: (0 if t.name in self._custom else 1, t.name),
        )
        tools = builtins_ordered + dynamic_ordered
        dynamic_names = self._custom | self._mcp
        # A TURN THAT HAS THE SCRIPT TOOL (v1.473.0): its file tools say they
        # can take a value a script kept (`_from_script`), and the script
        # tool's own description names `apply_changes` only when that tool is
        # in this list too. A listing with no script tool is untouched.
        # Gate `_store_as` injection on REPL actually being wired AND reachable
        # in this turn (`allowed is None or "repl" in names`): advertising
        # `_store_as` when `repl` is absent wastes ~107 tokens/verbose-tool per
        # step and lures models into binding variables they cannot inspect.
        names = {t.name for t in tools}
        with_store_as = getattr(self, "_repl", None) is not None and (
            allowed is None or "repl" in names
        )
        if allowed is not None and "tool_script" in names:
            batch = "apply_changes" in names
            raw_specs = [
                self._spec_for_scripts(t, batch, with_store_as=with_store_as)
                for t in tools
            ]
        elif with_store_as:
            raw_specs = [self._spec_with_store_as(t) for t in tools]
        else:
            raw_specs = [t.spec() for t in tools]
        if not (names & dynamic_names):
            return raw_specs
        return [
            _canonicalize_dynamic_spec(s)
            if isinstance(s, dict) and s.get("name") in dynamic_names
            else s
            for s in raw_specs
        ]

    def add_script_tool(self, specs: list) -> list:
        """*specs* with `tool_script` added, for a caller that arms it PART
        WAY THROUGH a run (v1.473.0, the agent runtime): the script tool's
        own spec joins, and each file tool that can take a kept value is
        swapped for the version that says so. Every other spec — including
        one the caller rewrote — is handed back as it is. The same list when
        there is no script tool or it is already there."""
        tool = self._tools.get("tool_script")
        names = {str(s.get("name") or "") for s in specs if isinstance(s, dict)}
        if tool is None or "tool_script" in names:
            return specs
        from .script_values import FROM_SCRIPT_ARGS

        with_store_as = getattr(self, "_repl", None) is not None and "repl" in names
        out: list = []
        for spec in specs:
            name = str(spec.get("name") or "") if isinstance(spec, dict) else ""
            fillable = self._tools.get(name) if name in FROM_SCRIPT_ARGS else None
            out.append(
                self._spec_for_scripts(fillable, False, with_store_as=with_store_as)
                if fillable is not None
                else spec
            )
        out.append(
            self._spec_for_scripts(tool, "apply_changes" in names, with_store_as=with_store_as)
        )
        return out

    def _spec_for_scripts(
        self, tool: Tool, batch: bool, *, with_store_as: bool = True
    ) -> dict[str, Any]:
        """A tool's spec for a turn that has `tool_script` (v1.473.0).

        A file tool that can take a kept value (``script_values.
        FROM_SCRIPT_ARGS``) gains the ``_from_script`` argument, and the
        arguments it can be filled from stop being REQUIRED in what the model
        is shown: a schema that still demanded ``content`` would make the
        model type the rows again beside the reference. The registry checks
        the real requirement after it has filled the value in."""
        cache = getattr(self, "_script_spec_cache", None)
        if cache is None:
            cache = {}
            self._script_spec_cache = cache
        ckey = (
            tool.name,
            id(tool),
            bool(with_store_as),
            bool(batch) if tool.name == "tool_script" else False,
            getattr(tool, "description", None),
        )
        cached = cache.get(ckey)
        if cached is not None:
            return dict(cached)
        base_spec = self._spec_with_store_as(tool) if with_store_as else tool.spec()
        try:
            from .script_values import ARG, FROM_SCRIPT_ARGS

            fillable = FROM_SCRIPT_ARGS.get(tool.name)
            if fillable:
                spec = copy.deepcopy(base_spec)
                params = spec.get("parameters") or spec.get("input_schema") or {}
                props = params.get("properties")
                if isinstance(props, dict) and ARG not in props:
                    props[ARG] = {
                        "type": "object",
                        "description": (
                            "Optional. Take an argument from a value a tool "
                            "script kept with tools.keep(name, value), instead "
                            "of typing it: {\"<argument>\": \"<kept name>\"}. "
                            "Leave that argument itself OUT of the call (do "
                            "not put the name or anything else in it). "
                            "Arguments that can be taken this way: "
                            + ", ".join(sorted(fillable)) + "."
                        ),
                    }
                    required = params.get("required")
                    if isinstance(required, list):
                        params["required"] = [r for r in required if r not in fillable]
                cache[ckey] = spec
                return dict(spec)
            elif batch and tool.name == "tool_script":
                spec = copy.deepcopy(base_spec)
                spec["description"] = str(spec.get("description") or "") + str(
                    getattr(tool, "PLAN_SENTENCE", "")
                )
                cache[ckey] = spec
                return dict(spec)
        except Exception:  # noqa: BLE001 — a spec we cannot extend still works
            return base_spec
        cache[ckey] = base_spec
        return dict(base_spec)

    def _unavailable_custom(self, tool: Tool) -> bool:
        """True only for a CUSTOM tool that reports its program missing.

        Built-ins and MCP tools are never probed (they carry no
        ``missing_program``), and a probe that CRASHES fails open — a broken
        health check must not hide a working tool from every model.
        """
        if tool.name not in self._custom:
            return False
        probe = getattr(tool, "missing_program", None)
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 — health must never break the catalog
            return False

    def _spec_with_store_as(self, tool: Tool) -> dict[str, Any]:
        """A tool's spec, plus ``_store_as`` for the verbose ones.

        Cached per ``(tool.name, id(tool))`` after one deep-copy so turning
        tools into specs on every LLM step never re-deep-copies every verbose
        JSON schema, while never mutating the tool's own class-level schema.
        """
        spec = tool.spec()
        if tool.name not in VERBOSE_TOOLS:
            return spec
        cache = getattr(self, "_store_as_spec_cache", None)
        if cache is None:
            cache = {}
            self._store_as_spec_cache = cache
        ckey = (tool.name, id(tool), getattr(tool, "description", None))
        cached = cache.get(ckey)
        if cached is not None:
            return dict(cached)
        try:
            spec = copy.deepcopy(spec)
            params = spec.get("parameters") or spec.get("input_schema") or {}
            props = params.get("properties")
            if isinstance(props, dict) and "_store_as" not in props:
                props["_store_as"] = dict(_STORE_AS_SCHEMA)
            cache[ckey] = spec
            return dict(spec)
        except Exception:  # noqa: BLE001 — a spec we cannot extend still works
            return tool.spec()

    async def invoke(
        self,
        name: str,
        args: dict[str, Any],
        ctx: ToolContext,
        perms: PermissionEngine,
        agent_overrides: dict[str, str] | None = None,
        session_allow: "Iterable[str] | None" = None,
        deny_reason: str = "",
        deny_label: str = "permission denied",
        allowed_names: "set[str] | None" = None,
        deadline_s: float | None = None,
        grants: "Any | None" = None,
        scopes: "list[tuple[str, str]] | None" = None,
        kept_pins: "dict[str, str] | None" = None,
        card_allow: "Iterable[str] | None" = None,
        rehearsal_would: str = "",
    ) -> ToolResult:
        tool = self._tools.get(name)
        # Next leaps 20-a review: every call made, for the turn's end.
        _note_turn_call(ctx, name)
        if tool is None:
            # An unknown name is still a call the model MADE (v1.228.0, RT6):
            # it used to return before the ledger, so a run whose model kept
            # inventing tools showed a clean transcript with nothing in it.
            # Recorded as a failed row (no permission decision exists for a
            # tool that does not, so the verdict is `deny`) through the same
            # `_record` + `tool.executed` path as any failure.
            error = f"unknown tool '{name}'"
            inv_id = await asyncio.to_thread(
                self._record,
                ctx, name, args if isinstance(args, dict) else {},
                PermissionMode.DENY, ok=False, output=error,
                reversibility=None,
            )
            await ctx.event_bus.publish(
                EventType.TOOL_EXECUTED,
                {"tool": name, "ok": False, "mode": PermissionMode.DENY.value,
                 "invocation_id": inv_id, "reversibility": None,
                 "risk_class": None},
                session_id=ctx.session_id,
            )
            return ToolResult(ok=False, error=error)

        # THE ROSTER IS THE GATE, NOT A SUGGESTION (v1.227.0, RT1 S1). The
        # names a caller ARMED for a step (`tool_specs`) were only ever what
        # the model was SHOWN; the call went through this method by name
        # against the FULL registry, so a read-only reviewer whose model
        # hallucinated `rename_file` renamed the file (allow-tier by default)
        # and a chat turn with only `read_file` armed wrote a file. Measured
        # on the live default (a native tool-calling proxy, which does not go
        # through the prompted-tools name filter). `allowed_names` is the
        # armed set; a name outside it is refused THROUGH the deny path below
        # so the refusal is ledgered (`ToolInvocation` + `tool.denied`) and
        # the model reads plainly that nothing ran. ``None`` = no roster gate
        # (callers not yet passing one keep today's behaviour).
        if (
            not deny_reason
            and allowed_names is not None
            and name not in allowed_names
        ):
            deny_reason = (
                f"`{name}` is not one of this agent's tools — it was not run"
            )
            deny_label = "not armed"
        # NEXT LEAPS 11-a (third and fourth review): a turn that came from a
        # paired phone, and work no person at this PC started once a phone
        # was paired (a schedule, a rule, a goal, a parked run), may not add
        # or change what reaches this PC or where data goes
        # (``phone/allowed.held_for_pc``), whatever a card, a tick or "for
        # this conversation" said. Refused here, ledgered, in words.
        if not deny_reason:
            from ..phone.allowed import held_for_pc as _held_for_pc

            _no_phone = await _held_for_pc(name, args, getattr(ctx, "engine", None))
            if _no_phone:
                deny_reason, deny_label = _no_phone, "held for your PC"

        # C8-A1 (P0): Local-only fail-closed gate for INTERNET_TOOLS (web_search,
        # web_fetch, delegate_remote, pixio_*). Refused through the standard deny
        # path so every blocked call is ledgered and never executes.
        if not deny_reason:
            from ..providers.egress import INTERNET_TOOLS as _INTERNET_TOOLS

            if name in _INTERNET_TOOLS:
                _lo_internet = bool(getattr(ctx, "local_only", False))
                _lo_unread = False
                if not _lo_internet:
                    try:
                        from ..providers.egress import current_scope as _egress_scope

                        _sc = _egress_scope()
                        _lo_internet = bool(_sc.on or _sc.unread)
                        _lo_unread = bool(_sc.unread)
                    except Exception:  # noqa: BLE001 — fail closed when egress scope is unreadable
                        _lo_internet = True
                        _lo_unread = True
                if _lo_internet:
                    if _lo_unread:
                        deny_reason = (
                            f"Whether this conversation is local only could not be read, "
                            f"so `{name}` was not run."
                        )
                    else:
                        deny_reason = (
                            f"This conversation is local only, so `{name}` was not run."
                        )
                    deny_label = "local only"

        # Plug-in plan P1b + P6: ONE authoritative gate for per-project switches
        # and reach / Local-only boundaries. Refusals go through the standard
        # deny path below so every blocked call is recorded in the ledger.
        if not deny_reason:
            _home = getattr(getattr(ctx, "config", None), "home", None)
            if _home:
                from ..kits.scope import (
                    check_tool_allowed as _check_scope,
                    extension_name_for_tool as _ext_name_for_tool,
                    web_service_id_for_tool as _ws_id_for_tool,
                )
                from ..kits.reach import check_tool_reach as _check_reach
                from ..kits.script_tools import (
                    _is_script_tool as _is_kit_script_tool,
                    check_script_tool_policy as _check_script_policy,
                )

                _args_dict = args if isinstance(args, dict) else None
                if _ext_name_for_tool(name, tool) or _ws_id_for_tool(name, _args_dict, tool):
                    # Offload policy file reads and DB-backed web-service base_url
                    # lookups off the event loop so synchronous I/O never stalls it.
                    _scope_deny = await asyncio.to_thread(
                        _check_scope,
                        _home,
                        name,
                        tool,
                        _args_dict,
                        project_id=getattr(ctx, "project_id", None),
                        workspace=getattr(ctx, "workspace", None),
                    )
                    if _scope_deny:
                        deny_reason, deny_label = _scope_deny, "switched off for this project"
                    else:
                        _is_local_only = bool(getattr(ctx, "local_only", False))
                        if not _is_local_only:
                            try:
                                from ..providers.egress import current_scope as _egress_scope

                                _sc_reach = _egress_scope()
                                _is_local_only = bool(_sc_reach.on or _sc_reach.unread)
                            except Exception:  # noqa: BLE001 — fail closed when egress scope is unreadable
                                _is_local_only = True
                        _reach_deny = await asyncio.to_thread(
                            _check_reach,
                            _home,
                            name,
                            tool,
                            _args_dict,
                            local_only=_is_local_only,
                            card_approved=bool(card_allow and name in card_allow),
                            workspace=getattr(ctx, "workspace", None),
                        )
                        if _reach_deny:
                            deny_reason, deny_label = _reach_deny, "outside allowed reach"
                elif _is_kit_script_tool(tool):
                    # C6-A10 (P1): Enforce owning kit's enabled state, per-project
                    # scope, and P6 reach policy for kit-owned ScriptTools.
                    _is_local_only = bool(getattr(ctx, "local_only", False))
                    if not _is_local_only:
                        try:
                            from ..providers.egress import current_scope as _egress_scope

                            _sc_script = _egress_scope()
                            _is_local_only = bool(_sc_script.on or _sc_script.unread)
                        except Exception:  # noqa: BLE001 — fail closed when egress scope is unreadable
                            _is_local_only = True
                    _script_deny, _script_label = await asyncio.to_thread(
                        _check_script_policy,
                        _home,
                        name,
                        tool,
                        _args_dict,
                        project_id=getattr(ctx, "project_id", None),
                        workspace=getattr(ctx, "workspace", None),
                        local_only=_is_local_only,
                    )
                    if _script_deny:
                        deny_reason, deny_label = _script_deny, _script_label

        # `_store_as` (v1.159.0): put the RESULT IN A VARIABLE instead of in the
        # context window.
        #
        # This is the whole point of the session namespace. Tool output is what
        # floods a model's context, and this app spent three releases attacking
        # that from the wrong end — a 16k-char cap per result, stale-output
        # trimming, a token budget, then model-written compaction. All of them
        # decide what to THROW AWAY. `_store_as` decides what never has to
        # arrive: `list_files(path=".", _store_as="files")` returns a one-line
        # receipt, the 5,000 entries live on as `files` in the session's Python
        # namespace, and the model reaches them with len(), a slice, or a
        # comprehension through the `repl` tool.
        #
        # Stripped from `args` BEFORE the tool sees it: every tool validates its
        # own schema and an unexpected key is not the tool's problem to handle.
        store_as = ""
        if isinstance(args, dict) and args.get("_store_as"):
            args = dict(args)
            store_as = str(args.pop("_store_as") or "").strip()

        # A VALUE A SCRIPT KEPT (v1.473.0, tools/script_values.py): a direct
        # call may name it instead of typing it (`_from_script: {"content":
        # "totals"}`), so 400 rows a script worked out reach the file exactly
        # as computed. From here on there are TWO argument sets:
        #   `run_args` — what the TOOL is given (the value in place): the
        #                shape check, the undo capture and `execute`;
        #   `args`     — what is JUDGED and RECORDED: the reference, with the
        #                value's fingerprint and one-line summary. Permission
        #                (and an exact standing grant) is decided on this, so
        #                a grant never covers different data under one name,
        #                and a ledger row never holds the rows themselves.
        # A call without the argument is untouched: both names are one dict.
        run_args = args
        fill_error = ""
        # H-31 (review 9): words a script's kept value put in the call are
        # not the model's own; its answer's own-words mark is dropped below
        # (``keep_declared_marks``), so they are scanned with the rest.
        filled_by_script = isinstance(args, dict) and "_from_script" in args
        if isinstance(args, dict) and "_from_script" in args:
            from .script_values import fill_from_script

            # `kept_pins` (v1.473.0 review): the fingerprints a lane took
            # when it built this call's approval card. A value kept anew
            # since then is refused: the approval covers what was shown.
            run_args, args, fill_error = fill_from_script(name, args, ctx, kept_pins)
        elif isinstance(args, dict):
            # THE REFERENCE TYPED AS THE CONTENT (v1.473.0, seen live on the
            # packaged app): `content='_from_script={"content": "rows"}'`
            # with no `_from_script` argument wrote that line of text into a
            # workbook under a reply that said "640 rows". Refused through
            # the same failed-result path as any argument error, with the
            # right call spelled out. Only for a tool that can take a kept
            # value, and only while this chat or run has one kept.
            from .script_values import FROM_SCRIPT_ARGS as _fillable, misplaced_reference

            if name in _fillable:
                fill_error = misplaced_reference(name, args, ctx)

        # A caller that already asked a human and was refused passes the answer
        # in (v1.155.0). It goes through the SAME record-and-publish path as any
        # other denial, so the execution ledger — which `agents/outcome` derives
        # what a run did from — never loses a refusal just because the decision
        # was made upstream.
        #
        # `deny_label` names WHO refused (v1.174.0 review). The seam is also used
        # by the runtime's repeated-failure breaker, and calling the app's own
        # circuit breaker "permission denied" is a misattribution the model
        # relays to the user as "I don't have permission" — and both chat lanes
        # string-match that exact phrase to list a turn's user-refused tools.
        # Default unchanged, so every existing caller reads byte-identically.
        #
        # A TOOL THAT ASKS BEFORE EACH USE AND COULD NOT RUN HERE (owner
        # decision 8, v1.529.0): an app kept on the user's own models outside
        # a plain chat or a Local only turn refuses itself before reaching its
        # app (``MCPRemoteTool.refusal_here``). The lanes card nothing for
        # such a call (an Allow would be a lie), so it is refused here in the
        # tool's OWN words, never as a permission nobody was asked for.
        if not deny_reason and asks_each_use(tool):
            _here = getattr(tool, "refusal_here", None)
            try:
                _no_here = str(_here(ctx) or "") if callable(_here) else ""
            except Exception:  # noqa: BLE001 — cannot tell: the gate decides
                _no_here = ""
            if _no_here:
                deny_reason, deny_label = _no_here, "not run here"
        # NEXT LEAPS 20-b: an extension a lookup offered to this chat. The
        # user said no to it here: refused in those words (never carded
        # again). Still waiting for their yes: HELD below like a held-back
        # tool, so only an answer to a card about THIS call lifts it
        # (``capability_search/extensions``).
        _waits_yes = False
        if name.startswith("mcp__"):
            from ..capability_search import extensions as _ext

            if not deny_reason:
                _no_ext = _ext.refusal(ctx, name)
                if _no_ext:
                    deny_reason, deny_label = _no_ext, "not used in this chat"
            _waits_yes = _ext.waits_for_yes(ctx, name)
        # NEXT LEAPS 07-c: a run a schedule, a rule or a goal let use the
        # Jarvis browser (``ctx.jarvis_run``, from the run's own options).
        # Nobody is there to answer a card, so the SITE'S CONSENT decides:
        # a call inside it is lifted the way an armed name is (a Deny is
        # still read first by the engine: the deny floor stands), a call
        # outside it is refused here, in words that stop the run
        # (``browser/unattended.judge``). Every other call: nothing changes.
        _jarvis_stop = False
        if not deny_reason and getattr(ctx, "jarvis_run", False) is True:
            from ..browser import unattended as _unattended

            if name in _unattended.RUN_TOOLS:
                _is_lo_jr = False
                _eg_jr = None
                try:
                    from ..providers import egress as _eg_jr

                    _sc_jr = _eg_jr.current_scope()
                    _is_lo_jr = bool(
                        getattr(ctx, "local_only", False) or _sc_jr.on or _sc_jr.unread
                    )
                except Exception:  # noqa: BLE001 — fail closed
                    _is_lo_jr = True
                if _is_lo_jr and name in _unattended.OPENS:
                    _jr_url = str(
                        (run_args or {}).get("url") or ""
                    ).strip() if isinstance(run_args, dict) else ""
                    if _jr_url and _jr_url != "about:blank":
                        _priv_ok = False
                        try:
                            _priv_ok = bool(_eg_jr is not None and _eg_jr.private_host(_jr_url))
                        except Exception:  # noqa: BLE001 — fail closed
                            _priv_ok = False
                        if not _priv_ok:
                            from ..browser import managed_backend as _managed_jr

                            deny_reason, deny_label = _managed_jr.LOCAL_ONLY, "local only"
                if not deny_reason:
                    _verdict = await _unattended.judge(tool, name, run_args, ctx)
                    if _verdict.refusal:
                        deny_reason, deny_label = _verdict.refusal, _unattended.LABEL
                        _jarvis_stop = True
                    elif _verdict.lift:
                        _jarvis_lo_asks = False
                        if _is_lo_jr:
                            try:
                                if _eg_jr is None or _eg_jr.asks_first(
                                    self, name, scope=_eg_jr.LocalOnlyScope(on=True)
                                ):
                                    _card_ok_jr = bool(
                                        card_allow is not None
                                        and (name in card_allow or tool.perm_key() in card_allow)
                                    )
                                    _jarvis_lo_asks = not _card_ok_jr
                            except Exception:  # noqa: BLE001 — fail closed
                                _jarvis_lo_asks = True
                        if not _jarvis_lo_asks:
                            session_allow = {*(session_allow or ()), name, tool.perm_key()}
        if deny_reason:
            decision = PermissionDecision(False, PermissionMode.ASK, deny_reason)
        else:
            # STANDING GRANTS (v1.299.0): the store and this call's scopes
            # ride into the engine ONLY when a lane passed both — the
            # four-argument call stays byte-identical for every older caller
            # and every engine double. The engine reads them after its deny
            # check; a hit lifts an ASK and names the grant.
            _extra: dict[str, Any] = {}
            if grants is not None and scopes:
                _extra.update(grants=grants, scopes=scopes, call_name=name)
            # A LOCKED app's tool is held exactly like a held-back one (owner
            # decision 8, v1.529.0): its card promises it asks before each
            # use, and that is read from the lock ITSELF here — never from
            # the catalog keeping every locked app on the user's own models
            # (``local_only``), which is what used to make it ask.
            _held = asks_each_use(tool) or _waits_yes
            if not _held and runs_unasked(tool):
                # v1.577.0: the tool's app says Iron Jarvis needs no card for
                # it ("The app asks in its own window", or a reader under "Ask
                # only before changes"): THIS call is lifted the way an armed
                # name is (a deny is still a deny: the engine reads it first).
                session_allow = {*(session_allow or ()), name, tool.perm_key()}
            if _held:
                # QUARANTINE (v1.299.0): a pack tool the user never knowingly
                # installed is lifted by no blanket grant, name or standing —
                # only by a card answered about THIS tool (``call_name``).
                # The engine's ``quarantined`` is that one held path, for a
                # locked app's tool too (no second path to drift apart).
                _extra.update(quarantined=True, call_name=name)
                # PG1 (third fix plan): a lane that keeps its CARD answers
                # apart from the names it armed hands them here, and only
                # they lift a held-back tool (an app switched on for a chat
                # arms each of its tools by name into `session_allow`).
                # ``None``: the caller keeps one set, read as before.
                if card_allow is not None:
                    _extra["card_allow"] = frozenset(card_allow)
                elif _waits_yes:
                    # 20-b: an extension offered to a chat waits for the
                    # user's answer on a CARD; no name a caller armed or
                    # passed stands in for it.
                    _extra["card_allow"] = frozenset()
            try:
                decision = perms.authorize(
                    tool.perm_key(), args, agent_overrides, session_allow=session_allow,
                    **_extra,
                )
            finally:
                if _held:
                    # ``perm_key()`` above recorded this tool as the mcp_call
                    # question in flight (mcp/tools._ASKING_ABOUT); the
                    # platform's wrapper clears it when consulted, but a lift
                    # or a raise never reaches the wrapper and would leave it
                    # for the next bare question in this task (review fix).
                    from ..mcp.tools import take_asking_about

                    take_asking_about()
        # A TOOL THAT ACTS THROUGH OTHER TOOLS (v1.400.9, `browser_fill_form`):
        # its steps call those tools' `execute` directly, so their own Deny
        # (the global table, or this run's overrides — an agent's `deny_tools`)
        # would never be read. Any of them at Deny refuses the whole call,
        # through the ordinary denial path below. A tool without the
        # attribute, and an engine double without `mode_for`, change nothing.
        _through = tuple(getattr(tool, "acts_through", ()) or ())
        _mode_for = getattr(perms, "mode_for", None)
        if decision.allowed and _through and callable(_mode_for):
            for _sub in _through:
                try:
                    _denied = _mode_for(_sub, agent_overrides) is PermissionMode.DENY
                except Exception:  # noqa: BLE001 — an unreadable mode is not a deny
                    _denied = False
                if _denied:
                    decision = PermissionDecision(
                        False,
                        PermissionMode.DENY,
                        f"`{name}` does its work through `{_sub}`, which is set "
                        "to Deny here, so nothing was done",
                    )
                    break
        grant_id = str(getattr(decision, "grant_id", "") or "")
        reversibility = getattr(tool, "reversibility", Reversibility.IRREVERSIBLE)
        rev_value = reversibility.value if isinstance(reversibility, Reversibility) else str(reversibility)
        # v1.237.0 (D12/D24): the declared risk class rides every verdict event
        # beside `reversibility`. Derived ONCE, here, so all five publish sites
        # below carry the same string — a per-site `getattr` is how the deny
        # path and the executed path would come to report different classes for
        # the same tool. See `risk_value`: logging only, never a gate.
        risk = risk_value(tool)

        # A REHEARSAL (leap 06-a, ``tools/rehearsal``): set only by a lane from
        # its run's own options. ``would`` is what the real run would do with
        # this call: the engine's decision, or "ask" when the lane says it
        # would have shown a card (``rehearsal_would``) — an ask the engine
        # could not lift with nobody to ask is then HELD as an ask, never run
        # and never parked. A deny, the roster and a caller's own refusal stay
        # real refusals below, written down as "refuse".
        from . import rehearsal as _rehearsal

        rehearsing = str(getattr(ctx, "rehearsal_id", "") or "")
        held = bool(rehearsing) and _rehearsal.holds(tool)
        # A SKILL TRYOUT (skills/tryout, the skill tryouts plan, release A):
        # a file write whose every stated path is inside the tryout
        # attempt's OWN practice folder runs for real (there must be a result
        # to compare), with no Undo row (the copy is thrown away). Only a run
        # whose rehearsal is a tryout's asks; everything else it does is held
        # as in any rehearsal. A deny and the roster stay real refusals; an
        # ask is lifted (nobody is there, and the copy is the night's own).
        practice = False
        if held and rehearsing.startswith("tryout-"):
            from ..skills import tryout as _tryout

            practice = await asyncio.to_thread(_tryout.writes_inside_practice, tool, run_args, ctx) or \
                await asyncio.to_thread(_tryout.command_in_room, tool, run_args, ctx)
            if practice:
                held = False
                if not decision.allowed and not deny_reason and decision.mode is PermissionMode.ASK:
                    decision = PermissionDecision(True, PermissionMode.ASK, "tryout: a write inside its practice copy")
        would = "ask" if rehearsal_would == "ask" else "run"
        if (
            held
            and not decision.allowed
            and not deny_reason
            and decision.mode is PermissionMode.ASK
            and would == "ask"
        ):
            decision = PermissionDecision(True, PermissionMode.ASK, "rehearsal: would ask first")

        if not decision.allowed:
            # Only a caller-supplied refusal may relabel itself; a decision the
            # engine really made is always "permission denied".
            label = deny_label if deny_reason else "permission denied"
            inv_id = await asyncio.to_thread(
                self._record,
                ctx, name, args, decision.mode, ok=False,
                output=decision.reason, reversibility=rev_value,
                **({"rehearsed": True, "would": "refuse"} if rehearsing else {}),
            )
            await ctx.event_bus.publish(
                EventType.TOOL_DENIED,
                {"tool": name, "mode": decision.mode.value, "reason": decision.reason,
                 "invocation_id": inv_id, "reversibility": rev_value,
                 "risk_class": risk, "kind": label},
                session_id=ctx.session_id,
            )
            if _jarvis_stop and decision.reason == deny_reason:
                # 07-c: the stop's own words (they begin with its lead, which
                # the run's outcome reads) and the mark the runtime ends on.
                from ..browser import unattended as _unattended

                return _unattended.stop_result(decision.reason)
            return ToolResult(ok=False, error=f"{label}: {decision.reason}")

        # THE SCHEMA IS CHECKED BEFORE THE TOOL RUNS (v1.228.0, T1/RT7). A call
        # missing a declared-required argument used to reach `execute`, crash
        # on `args["query"]`, and hand the model the string `KeyError: 'query'`
        # (8 tools proven; live 2026-08-03 file_search, 2026-08-16 shell). A
        # traceback names nothing the model can correct. Judged AFTER the
        # permission decision — a refused call is still recorded as refused —
        # and BEFORE the read cache / undo capture / execute, through the SAME
        # `_record` + TOOL_EXECUTED path as any failure, so it is ledgered and
        # the next step can fix the call. `_store_as` was stripped above.
        # THE TASK'S WRITE RULES (v1.481.0, ``deliverables.scope``): when the
        # user's message said where the task may write ("create files only in
        # `OUTPUT/`") or what it must only read, a write elsewhere, into a
        # read-only folder, or a helper script into a deliverable folder is
        # refused here, through the same failed-result path, before anything
        # runs. Read off the loop (it resolves paths). No scope: unchanged.
        scope_error = ""
        _task_scope = getattr(ctx, "task_scope", None)
        if (
            _task_scope is not None
            and reversibility != Reversibility.READONLY
            and isinstance(run_args, dict)
            and not fill_error
        ):
            from ..deliverables.scope import write_refusal

            scope_error = await asyncio.to_thread(
                write_refusal, name, run_args, ctx.workspace, _task_scope
            )
        shape_error = fill_error or scope_error or self._argument_shape_error(tool, run_args)
        if shape_error:
            inv_id = await asyncio.to_thread(
                self._record,
                ctx, name, args, decision.mode, ok=False,
                output=shape_error, reversibility=rev_value,
                # Leap 06-a: in a rehearsal a held call refused here (its
                # shape, the task's write rules) is what the real run would
                # meet too: the report lists it as refused.
                **({"rehearsed": True, "would": "refuse"} if held else {}),
            )
            await ctx.event_bus.publish(
                EventType.TOOL_EXECUTED,
                {"tool": name, "ok": False, "mode": decision.mode.value,
                 "invocation_id": inv_id, "reversibility": rev_value,
                 "risk_class": risk},
                session_id=ctx.session_id,
            )
            if scope_error and not fill_error and getattr(_task_scope, "limits_of", ""):
                # Leap 05-c: a write outside a rule's kept Limits. The run
                # stops here (``agents/runtime`` reads this mark) and ends
                # "Needs you" (``agents/outcome`` counts the ledger row).
                return ToolResult(
                    ok=False, error=shape_error,
                    data={"outside_limits": True, "rule_id": _task_scope.limits_of},
                )
            return ToolResult(ok=False, error=shape_error)

        # THE REHEARSAL GATE (leap 06-a). Every real gate above has spoken (the
        # roster, the permission decision, the shape, the task's write rules);
        # a held call now stops HERE — before the read cache, the Undo capture,
        # the intent and execute. One ledger row says what it would have done
        # (``rehearsed`` + ``would``), the event is ``tool.rehearsed`` (never
        # ``tool.executed``) and the model is told to carry on as if it worked.
        if held:
            # Leap 06-b review: the tool's OWN check that ``execute`` would
            # make (a write outside the work folder) is asked here, off the
            # loop, so the report never says "would write" what the real run
            # would refuse. A refusal is the real run's, in the tool's words.
            # Leap 06-b final check: a test of the DISK'S STATE is made only
            # while this rehearsal has held no change yet (``held_before``,
            # read from the rehearsal's own ledger: an agent's runs and a
            # workflow's run alike); WHERE a path points is always tested.
            refusal = ""
            preflight = getattr(tool, "rehearsal_preflight", None)
            if callable(preflight):
                try:
                    def _check() -> str:
                        after = _rehearsal.held_before(ctx.engine, rehearsing)
                        return str(preflight(
                            run_args if isinstance(run_args, dict) else {}, ctx, after_held=after,
                        ) or "")

                    refusal = await asyncio.to_thread(_check)
                except Exception:  # noqa: BLE001 — a check that cannot run says nothing
                    refusal = ""
            if refusal:
                inv_id = await asyncio.to_thread(
                    self._record,
                    ctx, name, args, decision.mode, ok=False,
                    output=refusal, reversibility=rev_value,
                    rehearsed=True, would="refuse",
                )
                await ctx.event_bus.publish(
                    EventType.TOOL_REHEARSED,
                    {"tool": name, "would": "refuse", "invocation_id": inv_id,
                     "reversibility": rev_value, "risk_class": risk},
                    session_id=ctx.session_id,
                )
                return ToolResult(ok=False, error=f"PermissionError: {refusal}")
            return await self._rehearse(
                ctx, tool, name, args, decision, rev_value, risk, would, grant_id
            )

        # READ CACHE (contract 3, v1.174.0) — checked AFTER authorization, never
        # before it. The plan sketched this between the tool lookup and the
        # permission check; serving remembered file text to a call the engine
        # would have refused is a hole, and the whole benefit (skipping the
        # extraction/OCR) survives the later placement intact.
        #
        # AUTHORIZATION IS NOT THE WHOLE GATE (v1.174.0 review). The
        # PermissionEngine authorizes by tool NAME; the PATH authority lives
        # inside each tool (`safe_path` for read_file, `fs_read_ok` for the
        # document tools) and the cache sits in front of it. Measured: read_file
        # on an out-of-workspace file returned ok=False, read_document (which may
        # read anywhere) then read it, and the IDENTICAL read_file call came back
        # ok=True with the full contents. `_read_cache_key` therefore runs the
        # REQUESTING tool's own path gate and yields None when it refuses — no
        # identity, so nothing is served and nothing is remembered, and the tool
        # runs and produces its own honest error.
        cache_key: tuple | None = None
        cache_gen = 0
        if name in CACHEABLE_READ_TOOLS:
            cache_key = await self._read_cache_key(name, args, ctx)
            if cache_key is not None:
                cache_gen = self._scope_gen.get(cache_key[0], 0)
                hit = self._read_cache.get(cache_key)
                # A blind door never answers for a sighted one: an OCR-capable
                # tool re-runs rather than inherit a non-OCR extraction of what
                # may be a scan.
                if hit is not None and self._ocr_capable(name) and not hit.get(
                    "ocr_capable"
                ):
                    hit = None
                if hit is not None:
                    self._read_cache.move_to_end(cache_key)
                    cached = self._cached_result(hit)
                    inv_id = await asyncio.to_thread(
                        self._record,
                        ctx, name, args, decision.mode, ok=True,
                        output=cached.output, reversibility=rev_value,
                        grant_id=grant_id,
                        # v1.549.0 (30-a): a remembered read is a read in
                        # THIS turn too: its figures are recorded for it.
                        source_map=_source_map_of(cached),
                    )
                    await ctx.event_bus.publish(
                        EventType.TOOL_EXECUTED,
                        {"tool": name, "ok": True, "mode": decision.mode.value,
                         "invocation_id": inv_id, "reversibility": rev_value,
                         "risk_class": risk, "cached": True},
                        session_id=ctx.session_id,
                    )
                    if store_as and self._repl_armed(allowed_names):
                        cached = await self._store_result(store_as, cached, ctx)
                    return cached

        # R2.15 (27-a): a coding reply's BEFORE picture is taken here, before
        # the first screen-file write of a turn that takes pictures lands (the
        # one place a file write is journaled: both chat lanes, every helper).
        # Nothing armed (every other call): returns at once. Never raises.
        if reversibility == Reversibility.REVERSIBLE and isinstance(run_args, dict):
            from ..harness.evidence import before_write as _evidence_before

            await _evidence_before(name, run_args, getattr(ctx, "workspace", None))

        # TX-01 undo: snapshot the INVERSE *before* the mutation, for reversible
        # tools only. Best-effort — a capture failure degrades to no-undo (the
        # tool still runs) rather than blocking the action, matching the
        # returns_untrusted_content best-effort discipline.
        undo_desc: dict[str, Any] | None = None
        capture_failed = False
        if reversibility == Reversibility.REVERSIBLE and not practice:
            try:
                undo_desc = await tool.capture_undo(run_args, ctx)
            except Exception:  # noqa: BLE001 — capture never blocks the tool
                undo_desc = None
                # v1.504.0 (4.7): the card may have said "You can undo this";
                # the answer then says plainly that this change cannot be.
                capture_failed = True
        # v1.504.0 (4.1): the inverse is JOURNALED WITH THE INTENT, before
        # execute (below), so the finished row REPLACES that journal row.
        intent_undo = undo_desc is not None
        # Cut off by OUR deadline: the tool may still be writing (a worker
        # thread runs on), so its inverse is kept unproven (4.1).
        cut_off = False

        # THE INTENT (v1.335.0). Written BEFORE execute and deleted by the
        # finished row's own transaction, so a process that dies mid-call
        # leaves a row the next boot turns into "stopped while running"
        # (`reconcile_interrupted_tool_calls`). The finished row takes the
        # intent's id. Inside the try below: a cancel that lands while the
        # intent is being written is ledgered like any other cancel, under
        # the same id, so the two never disagree.
        inv_id = new_id("tool")
        try:
            await self._write_intent(
                ctx, inv_id, name, args, decision.mode, rev_value, tool, grant_id,
                undo=undo_desc,
            )

            # THE DEADLINE (v1.228.0, RT6). A wedged subprocess/MCP/HTTP tool
            # used to park the run until Cancel; `deadline_s` (the runtime
            # passes `config.tool_call_timeout_s`) turns that into an ordinary
            # failed result that flows through the SAME `_record` +
            # `tool.executed` path below — one row, the right words, and the
            # run continues to its next step. ``None`` = no deadline (every
            # caller not passing one keeps today's behaviour). Both chat
            # lanes pass the same setting since v1.246.0.
            # `asyncio.timeout` (not `wait_for`) so the deadline is told apart
            # from a TimeoutError the TOOL raised (socket.timeout, an inner
            # wait_for): on 3.11+ `asyncio.TimeoutError` IS the builtin, so a
            # bare `except TimeoutError` would ledger the tool's own failure
            # as "did not finish within N s" — or, with no deadline, crash on
            # formatting ``None``. Only `cm.expired()` is OUR deadline; every
            # other TimeoutError falls through to the generic clause below
            # with its real message, exactly as before this deadline existed.
            # A SUB-AGENT IS NOT A WEDGED CALL (v1.288.0): a tool that runs a
            # whole child agent (`Tool.deadline_exempt`) is never armed here,
            # whichever lane called — see the attribute for what bounds it.
            armed = (
                deadline_s is not None
                and deadline_s > 0
                and not getattr(tool, "deadline_exempt", False)
                # v1.471.0: a tool that runs other tools, each under this
                # deadline, keeps its own overall bound (`Tool.bounds_itself`).
                and not getattr(tool, "bounds_itself", False)
            )
            async with asyncio.timeout(float(deadline_s) if armed else None) as cm:
                # v1.504.0 (4.11): kept to time AWAKE (`_AwakeDeadline`): the
                # loop's clock counts the PC's sleep on Windows.
                _awake_deadline = _AwakeDeadline(cm, float(deadline_s)) if armed else None
                # An app's progress for this call restarts it (deadline_keepalive).
                _awake_tok = _AWAKE_SCOPE.set(_awake_deadline)
                # The scope is visible to the tool (`tool_deadline_expired`),
                # so a cancel it catches can say whether it was THIS deadline.
                _scope = _DEADLINE_SCOPE.set(cm)
                # v1.470.0: what this caller handed over, for a tool that
                # runs other tools (`current_call_scope`).
                _call = _CALL_SCOPE.set(CallScope(
                    perms=perms,
                    agent_overrides=agent_overrides,
                    session_allow=(
                        frozenset(session_allow) if session_allow is not None else None
                    ),
                    allowed_names=(
                        frozenset(allowed_names) if allowed_names is not None else None
                    ),
                    deadline_s=deadline_s,
                    grants=grants,
                    scopes=scopes,
                    card_allow=(
                        frozenset(card_allow) if card_allow is not None else None
                    ),
                ))
                # v1.481.0: the task's scope, for ``safe_path``'s scratch folder.
                from ..deliverables.scope import _SCOPE as _TASK_SCOPE

                _tscope = _TASK_SCOPE.set(getattr(ctx, "task_scope", None))
                from ..eval import call_ledger as _call_ledger

                # Leap 06-a: a call that RUNS inside a rehearsal (a read, a
                # helper's hand-off) carries it, so a helper agent's run
                # created in it inherits the rehearsal (``create_session``).
                _rscope = _rehearsal._CURRENT.set(rehearsing) if rehearsing else None
                try:
                    # v1.529.0 (owner decision 3): a model call the tool makes
                    # (a picture's question, reading a scan) is on a usage row
                    # of its own (``eval.call_ledger``; the router's one seam).
                    with _call_ledger.tool_scope(name, ctx):
                        result = await tool.execute(run_args, ctx)
                    # H-35 (part A): the tool's own answer, never one of the
                    # refusals above (``base.failure_is_outside_text``).
                    if isinstance(result, ToolResult):
                        result.tool_ran = True
                finally:
                    if _awake_deadline is not None:
                        _awake_deadline.cancel()
                    if _rscope is not None:
                        _rehearsal._CURRENT.reset(_rscope)
                    _TASK_SCOPE.reset(_tscope)
                    _CALL_SCOPE.reset(_call)
                    _DEADLINE_SCOPE.reset(_scope)
                    _AWAKE_SCOPE.reset(_awake_tok)
        except TimeoutError as exc:
            if cm.expired():
                cut_off = True
                result = ToolResult(
                    ok=False,
                    error=(
                        f"{name} did not finish within {float(deadline_s):g} s"
                        " — it was stopped"
                    ),
                )
            else:
                # The tool's own exception (it may quote what it read).
                result = ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}", tool_ran=True)
        except asyncio.CancelledError:
            # THE LEDGER SURVIVES A DISCONNECT (v1.228.0, CL1). The client
            # closing the stream (or the user pressing Cancel) cancels this
            # task at the `execute` await — while the tool's worker thread
            # keeps running and its write LANDS. `_record` sat after
            # `execute`, so the effect was on disk with no ToolInvocation, no
            # undo inverse and no event: the usage ledger said "billed", the
            # tool ledger said "nothing ran". Recorded here as a failed row,
            # SHIELDED so a second cancel cannot strip it again, then the
            # cancellation continues to unwind exactly as before.
            # ONE INDEPENDENT TASK for row + event, created BEFORE any await:
            # Starlette's disconnect runs under an anyio cancel scope that
            # re-delivers CancelledError at EVERY later await of this task, so
            # a shielded await here can be interrupted again after the row
            # and before the event (measured: 1 row, 0 events). A task of its
            # own is outside that scope and finishes regardless; the shield
            # below merely lets us wait for it when we are allowed to.
            # Chat runs every turn as session id "chat" (no Session row), and
            # its only cancel source is the client going away; an agent run's
            # is the user's Cancel. Say which — "client disconnected" on a
            # cancelled run would misattribute the user's own action.
            who = (
                "client disconnected"
                if ctx.session_id == "chat"
                else "the run was cancelled"
            )
            note = f"{who} while the tool was running — its effect may have landed"
            # v1.392.0 (never stalls silently): a coding session's step the
            # USER stopped with "Stop the step" says so, in those words — it
            # was not the run that was cancelled, and the reply carries on.
            # v1.422.0 (B2): a step that was running when the user stopped
            # the whole REPLY says that (``stall.stop_note``).
            try:
                from ..harness.stall import stop_note

                note = stop_note() or note
            except Exception:  # noqa: BLE001 — wording only; never masks the cancel
                pass
            job = asyncio.ensure_future(
                self._ledger_interrupted(
                    ctx, name, args, decision.mode, rev_value,
                    note,
                    risk=risk,
                    inv_id=inv_id,
                    # v1.504.0 (4.1): the write may land after this row;
                    # its inverse is kept (unproven), never dropped.
                    undo=undo_desc,
                    replace_undo=intent_undo,
                )
            )
            self._interrupt_jobs.add(job)
            job.add_done_callback(self._interrupt_jobs.discard)
            try:
                await asyncio.shield(job)
            except asyncio.CancelledError:
                pass  # the job still completes; we still unwind
            except Exception:  # noqa: BLE001 — the ledger must never mask a cancel
                pass
            raise
        except Exception as exc:  # tools must not crash the runtime
            # The tool's own exception (it may quote what it read).
            result = ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}", tool_ran=True)

        # CONTRACT 1 (v1.174.0): a failure carries its REAL diagnostic from here
        # on. Rewriting `error` (rather than teaching each consumer to also read
        # `output`) is what makes the runtime, both chat lanes and the ledger
        # improve without a line of change in any of them.
        if not result.ok:
            diagnostic = compose_failure_text(result.error, result.output)
            if diagnostic != (result.error or ""):
                result = dataclasses.replace(result, error=diagnostic)

        # H-31 (review 9, review 10): THE ONE GATE for the marks a fence
        # trusts. The own-words mark is kept only from a tool whose class
        # declares it, on a call no script's kept value filled (those words
        # are a script's, not the model's); ``data``'s own-source mark only
        # from a tool that declares it; ``data``'s own-words key never. A
        # remote extension's answer IS its ``data`` (``MCPRemoteTool``), and
        # so is every other bridge's: none can pass its words as ours.
        result = keep_declared_marks(tool, result, filled_by_script=filled_by_script)

        # Wave 4 / P10: track consecutive MCP extension tool failures so a
        # broken server trips the circuit breaker and surfaces a plain notice
        # on /plugins. Zero disk I/O on the healthy path.
        mcp_server = getattr(tool, "server_name", None)
        home = getattr(getattr(ctx, "config", None), "home", None)
        if mcp_server and home and getattr(result, "tool_ran", False):
            failing = getattr(self, "_failing_mcp_servers", None)
            if failing is None:
                failing = set()
                self._failing_mcp_servers = failing
            if not result.ok:
                failing.add(str(mcp_server))
                try:
                    from ..kits.housekeeping import record_failure as _hk_fail

                    await asyncio.to_thread(
                        _hk_fail,
                        home,
                        "extension",
                        str(mcp_server),
                        str(result.error or "tool error"),
                        platform=getattr(self, "_platform", None),
                    )
                except Exception:  # noqa: BLE001 — housekeeping never breaks a call
                    pass
            elif str(mcp_server) in failing:
                failing.discard(str(mcp_server))
                try:
                    from ..kits.housekeeping import record_success as _hk_ok

                    await asyncio.to_thread(_hk_ok, home, "extension", str(mcp_server))
                except Exception:  # noqa: BLE001
                    pass

        # For a raw/binary write the capture could not predict the post-image, so
        # re-hash the file NOW (after a successful write) to arm the anti-clobber
        # guard on a future undo. Best-effort & off the event loop — never blocks.
        if result.ok and undo_desc is not None:
            try:
                await asyncio.to_thread(finalize_post_hash, undo_desc, ctx)
            except Exception:  # noqa: BLE001 — telemetry/guard must never break the tool
                pass

        # v1.232.0 (audit T5): the runtime's confinement, when the tool
        # reports one (the shell tool does), rides the ledger row AND the
        # event — a native run with the policy unenforced used to be a
        # sentence in the tool output and nothing anywhere else.
        confinement = (result.data or {}).get("confinement") if isinstance(
            result.data, dict
        ) else None
        confinement = str(confinement) if isinstance(confinement, str) and confinement else None
        # FIGURES (v1.473.0, tools/script_values.py). The figures a computing
        # tool produced are remembered for this chat or run; a file tool
        # whose TYPED content holds several of them and a money figure that
        # is none of them says so in its answer (seen live twice: sixteen
        # right totals from a script, and a grand total the model had added
        # in its head, wrong). The file is written either way. Before the
        # ledger, so the row holds the answer the model was given.
        if result.ok and isinstance(args, dict):
            try:
                from . import script_values as _sv

                if name in _sv.FIGURE_SOURCES:
                    _sv.note_figures(ctx, result.output)
                elif name in _sv.FROM_SCRIPT_ARGS:
                    _check = _sv.typed_figures_note(name, args, ctx)
                    if _check:
                        result = dataclasses.replace(
                            result, output=(str(result.output or "") + "\n" + _check).strip()
                        )
            except Exception:  # noqa: BLE001 — a check never fails a call
                _log.debug("figures check failed", exc_info=True)
        if result.ok and capture_failed:
            # v1.504.0 (4.7): no before-copy, no Undo — said, never implied.
            result = dataclasses.replace(
                result, output=(str(result.output or "") + "\n" + CAPTURE_FAILED_NOTE).strip()
            )
        # THE TERMINAL LEDGER SURVIVES A LATE CANCEL (v1.237.0, Ship 3).
        # The `except asyncio.CancelledError` branch above covers a cancel that
        # arrives DURING `execute`. This is the other window, and Ship 3 is what
        # makes it matter: `execute` has RETURNED — the click landed in the
        # user's real, logged-in browser — and the cancel arrives while the row
        # is still being written. `asyncio.to_thread` submits to the default
        # executor and awaits; a cancel before a worker picks the job up
        # cancels the concurrent future, so `_record` NEVER RUNS (measured on a
        # contended executor: effect landed, 0 rows, 0 events), and even with a
        # free worker the anyio cancel scope re-delivers CancelledError at the
        # `publish` await below (measured: 1 row, 0 events).
        #
        # So the row and the event are filed the same way `_ledger_interrupted`
        # is: ONE independent task holding BOTH, created outside this task's
        # cancel scope, awaited under a shield. A cancel here still unwinds the
        # caller exactly as before — it just cannot take the ledger with it.
        job = asyncio.ensure_future(
            self._ledger_executed(
                ctx,
                name,
                args,
                decision.mode,
                ok=result.ok,
                output=result.output if result.ok else (result.error or ""),
                reversibility=rev_value,
                confinement=confinement,
                # v1.504.0 (4.1): a FAILED call keeps its inverse too unless
                # the target's hash proves nothing changed (a save that
                # failed half-way changed the file; the deadline may still be
                # writing). `_record` settles it (`undo.settle_unfinished`).
                undo=undo_desc,
                undo_settle=(
                    None if result.ok else ("cut_off" if cut_off else "finished")
                ),
                replace_undo=intent_undo,
                # Files the tool could not name until it had done the work
                # (v1.157.0) — see ToolResult.created_paths. Journaled through
                # the same path as any other creation so agents/outcome, the
                # run's result card and the preview rail all see them.
                created_paths=result.created_paths if result.ok else None,
                risk=risk,
                grant_id=grant_id,
                inv_id=inv_id,
                # v1.549.0 (idea 30-a): a reader's map of its own answer.
                source_map=_source_map_of(result),
                # H-1: the file this call really wrote, when the tool says it.
                wrote=_wrote_of(tool, args, result),
                # Next leaps 40-b review 3: a record change keeps what it
                # LEFT (no await here: read in the job, before the row).
                fill=_record_fill(tool, undo_desc) if result.ok else None,
            )
        )
        self._interrupt_jobs.add(job)
        job.add_done_callback(self._finish_ledger_job)
        # NOT swallowed: a ledger failure has always surfaced to the caller and
        # still does. Only a CANCEL is survived, and it is re-raised.
        await asyncio.shield(job)

        # Cache bookkeeping (contract 3). A cacheable read that SUCCEEDED is
        # remembered; anything else that succeeded and is not read-only has
        # changed the world, so this scope's remembered reads are dropped.
        # Failures are never cached — a transient error must not become the
        # answer for the rest of the session.
        if name in CACHEABLE_READ_TOOLS:
            # The intelligence plan, release 7: a read made while the tool was
            # armed ONLY because it stayed for the chat may be a partial one
            # (a scan's pages not read). It is never remembered, or it would be
            # the answer to the next message, which asks for the file.
            if result.ok and cache_key is not None and name not in (getattr(ctx, "stayed_only", None) or ()):
                step_num = (
                    int(ctx.step) or None
                    if getattr(ctx, "step", None) is not None
                    else await asyncio.to_thread(self._current_step, ctx)
                )
                self._remember_read(cache_key, name, result, ctx, cache_gen, step=step_num)
        elif result.ok and self._mutates(name, result, undo_desc):
            self._invalidate_scope(self._cache_scope(ctx))
            if str(getattr(ctx, "session_id", "") or "") == "chat" and not str(
                getattr(ctx, "thread_id", "") or ""
            ).strip():
                self._invalidate_scope(self._cache_scope(ctx, strict_chat_isolation=False))

        # Hand the payload to the namespace and return a RECEIPT. Only on
        # success AND when `repl` is actually armed/reachable (otherwise the
        # model would receive a receipt for a variable it cannot read). A
        # namespace that is unavailable degrades to the ordinary result — the
        # feature is an optimisation, never a precondition.
        if store_as and result.ok and self._repl_armed(allowed_names):
            result = await self._store_result(store_as, result, ctx)
        return result

    async def _write_intent(
        self,
        ctx: ToolContext,
        inv_id: str,
        name: str,
        args: dict[str, Any],
        mode: PermissionMode,
        rev_value: str,
        tool: Tool,
        grant_id: str,
        *,
        undo: "dict[str, Any] | None" = None,
    ) -> None:
        """Commit the "this call has started" row (v1.335.0) off the loop.

        Best-effort: a failed write logs and the call still runs, exactly as
        every call ran before intents existed. A CANCEL is not swallowed — the
        caller's cancel branch ledgers it under the same id.

        v1.504.0 (4.1): ``undo`` — the call's captured inverse — goes in the
        SAME transaction, under the same id, so a call that is stopped, runs
        out of time or dies mid-write still has its Undo (the finished row
        replaces this one, ``_record(replace_undo=True)``). Not written when
        the call's finished row already exists (an intent write that landed
        late), so a late write never brings back an inverse the finished
        call dropped.

        Next leaps 40-b: the intent carries the reply's stamp too, read HERE
        (the live chat id is a context read, and the intent's own worker
        does not carry the context), so a call a restart cut off keeps it."""
        stamp_turn, stamp_thread = turn_stamp(ctx)

        def _write() -> None:
            try:
                safe_args = tool.redact_args(args)
            except Exception:  # noqa: BLE001 — an unredactable call records no args
                safe_args = {}
            # A plain insert of the row the ORM would write (v1.471.0,
            # `core.db.row_values`): this runs before EVERY tool call.
            values = row_values(
                ToolIntent,
                id=inv_id,
                session_id=ctx.session_id,
                agent_run_id=ctx.agent_run_id,
                tool=name,
                args_json=dumps(safe_args),
                verdict=mode,
                reversibility=rev_value,
                replay_safe=replay_safe(tool),
                grant_id=str(grant_id or ""),
                turn_id=stamp_turn,
                thread_id=stamp_thread,
            )
            journal = _journal_row(ctx, name, inv_id, undo) if undo else None
            with ctx.engine.begin() as conn:
                if journal is not None:
                    done = conn.execute(
                        sa_select(ToolInvocation.id).where(ToolInvocation.id == inv_id)
                    ).first()
                    if done is not None:
                        return  # landed late: the finished row has settled it
                conn.execute(ToolIntent.__table__.insert(), values)
                if journal is not None:
                    conn.execute(UndoJournal.__table__.insert(), journal)

        # ITS OWN WORKERS, and a BOUND. On the shared default executor the
        # write queued behind every other offloaded job, so under load a tool
        # waited for a free worker before it could even start (a pinned test
        # that holds the one worker deadlocked outright). A write still stuck
        # after `INTENT_WAIT_S` (SQLite busy behind a long writer) is left to
        # land on its own and the tool runs: a late intent is either deleted
        # by the finished row or, if it lands after it, by the next boot's
        # reconcile, which sees the row already exists.
        try:
            fut = asyncio.get_running_loop().run_in_executor(_intent_pool(), _write)
            await asyncio.wait_for(asyncio.shield(fut), INTENT_WAIT_S)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            _log.warning("recording that %s started is slow; running it anyway", name)
        except Exception:  # noqa: BLE001 — the intent must never block the tool
            _log.warning("could not record that %s started", name, exc_info=True)

    def _finish_ledger_job(self, job) -> None:
        """Drop a finished ledger task and RETRIEVE its exception.

        Without the retrieval, a caller cancelled at the shield never awaits the
        task, and a `_record` failure would surface only as asyncio's
        "exception was never retrieved" noise at garbage-collection time. The
        awaiting caller still sees the exception — retrieving it here only marks
        it read."""
        self._interrupt_jobs.discard(job)
        if not job.cancelled():
            job.exception()

    async def _ledger_executed(
        self,
        ctx: ToolContext,
        name: str,
        args: dict[str, Any],
        mode: PermissionMode,
        *,
        ok: bool,
        output: str,
        reversibility: str | None,
        confinement: str | None,
        undo: dict[str, Any] | None,
        created_paths: Any,
        risk: str | None,
        grant_id: str = "",
        inv_id: str | None = None,
        undo_settle: str | None = None,
        replace_undo: bool = False,
        source_map: "dict[str, Any] | None" = None,
        wrote: str = "",
        fill: "Callable[[], None] | None" = None,
    ) -> None:
        """The terminal row + ``tool.executed`` for a call that FINISHED.

        Its own task for one reason: a cancel delivered after ``execute``
        returned must not be able to erase the record of an effect that already
        landed. See the call site in ``invoke``. Nothing is caught here — a
        ledger error still reaches the caller through the shielded await, which
        is the behaviour every path had before this task existed.

        ``fill`` (next leaps 40-b review 3, :func:`_record_fill`): blocking,
        run off the loop before the row; it never fails the row."""
        if fill is not None:
            try:
                await asyncio.to_thread(fill)
            except Exception:  # noqa: BLE001 — no fill: that Undo is as before
                _log.debug("the journal row's fill failed", exc_info=True)
        inv_id = await asyncio.to_thread(
            self._record,
            ctx,
            name,
            args,
            mode,
            ok=ok,
            output=output,
            reversibility=reversibility,
            confinement=confinement,
            undo=undo,
            created_paths=created_paths,
            grant_id=grant_id,
            inv_id=inv_id,
            undo_settle=undo_settle,
            replace_undo=replace_undo,
            source_map=source_map,
            wrote=wrote,
        )
        await ctx.event_bus.publish(
            EventType.TOOL_EXECUTED,
            {"tool": name, "ok": ok, "mode": mode.value,
             "invocation_id": inv_id, "reversibility": reversibility,
             "risk_class": risk,
             **({"confinement": confinement} if confinement else {}),
             # v1.299.0: a call a standing grant allowed says so on the wire too.
             **({"grant_id": grant_id} if grant_id else {})},
            session_id=ctx.session_id,
        )

    async def _ledger_interrupted(
        self,
        ctx: ToolContext,
        name: str,
        args: dict[str, Any],
        mode: PermissionMode,
        rev_value: str,
        note: str,
        *,
        risk: str | None = None,
        inv_id: str | None = None,
        undo: "dict[str, Any] | None" = None,
        replace_undo: bool = False,
    ) -> None:
        """The failed row + ``tool.executed`` for a call that was CANCELLED
        mid-execute (v1.228.0, CL1). Runs as its own task — see ``invoke``.

        ``undo`` (v1.504.0, 4.1): the call's captured inverse, KEPT — the
        worker thread may still land the write after this row — marked
        unproven (``undo.settle_unfinished``, cut off).

        ``risk`` (v1.237.0) rides this payload for the same reason the row
        itself does: a browser action whose effect LANDED while the await was
        cancelled is the worst outcome Ship 3 can produce, and an audit view
        that can see the row but not what class of action it was cannot tell a
        cancelled scroll from a cancelled click on "Delete account". Keyword,
        with a default, so any caller that does not know the class still gets a
        row rather than a TypeError — the ledger write must never be the thing
        that fails."""
        try:
            inv_id = await asyncio.to_thread(
                self._record,
                ctx, name, args, mode, ok=False,
                output=note, reversibility=rev_value, inv_id=inv_id,
                undo=undo, undo_settle="cut_off" if undo else None,
                replace_undo=replace_undo,
            )
            await ctx.event_bus.publish(
                EventType.TOOL_EXECUTED,
                {"tool": name, "ok": False, "mode": mode.value,
                 "invocation_id": inv_id, "reversibility": rev_value,
                 "risk_class": risk, "interrupted": True},
                session_id=ctx.session_id,
            )
        except Exception:  # noqa: BLE001 — best-effort; never raises into a cancel
            pass

    async def _store_result(
        self, name: str, result: ToolResult, ctx: ToolContext
    ) -> ToolResult:
        """Bind ``result`` to ``name`` in this session's namespace.

        The receipt states the TYPE and SIZE of what was stored, because a model
        that cannot see the value needs to know what it is holding before it can
        write code against it. It also names the variable back, so the next
        `repl` call has something concrete to reach for.
        """
        registry = getattr(self, "_repl", None)
        if registry is None:
            return result
        if not name.isidentifier() or name.startswith("__"):
            return ToolResult(
                ok=True,
                output=(
                    f"{result.output}\n\n[not stored: `{name}` is not a usable "
                    f"Python variable name]"
                ),
                data=result.data,
                created_paths=result.created_paths,
            )
        # BOTH halves, always (v1.166.2). The old `data if data else output`
        # pick destroyed the real payload for every actual verbose builtin:
        # list_files/grep/shell/read_file put the payload in `output` and only
        # metadata in `data`, so `list_files(_store_as="tree")` bound
        # {'count': N} and the file names existed NOWHERE — while the receipt
        # asserted "nothing else was returned". Storing the pair loses nothing
        # for any tool shape.
        payload: Any = {"output": result.output, "data": result.data}
        try:
            # Bound by EXECUTING a binding, over the namespace's own public
            # `execute` — the session module owns the pipe protocol and this
            # does not reach around it.
            #
            # The value travels as a JSON string embedded as a Python string
            # LITERAL, so nothing in a tool result can be interpreted as code:
            # json.dumps produces text, repr() makes it an inert literal, and
            # json.loads on the far side turns it back into data. A payload that
            # will not serialise degrades to its str() rather than failing the
            # tool call.
            try:
                encoded = json.dumps(payload, default=str)
            except (TypeError, ValueError):
                encoded = json.dumps(str(payload))
            # The receipt is computed INSIDE the namespace and printed, so the
            # sizes it reports are the sizes of the object that actually landed —
            # not something this side guessed about a value it then shipped. It
            # names BOTH halves explicitly (v1.166.2): a model that cannot see
            # the value must know the payload lives at ['output'] or it will
            # compute over the metadata believing it is the result.
            code = (
                "import json as __ij_json\n"
                f"{name} = __ij_json.loads({encoded!r})\n"
                f"__ij_v = {name}\n"
                "if isinstance(__ij_v, dict) and set(__ij_v) == {'output', 'data'}:\n"
                "    __ij_o, __ij_d = __ij_v['output'], __ij_v['data']\n"
                "    __ij_ds = 'None' if __ij_d is None else '%s%s' % ("
                "type(__ij_d).__name__, "
                "(', %d items' % len(__ij_d)) if hasattr(__ij_d, '__len__') else '')\n"
                "    print(\"stored as `%s` — %s['output'] holds the tool's text "
                "(str, %d chars), %s['data'] its metadata (%s); reach both in the "
                "repl tool; nothing else was returned.\" % ("
                f"{name!r}, {name!r}, len(__ij_o or ''), {name!r}, __ij_ds))\n"
                "    del __ij_o, __ij_d, __ij_ds\n"
                "else:\n"
                "    print('stored as `%s` (%s%s) — reach it in the repl tool; "
                "nothing else was returned.' % ("
                f"{name!r}, type(__ij_v).__name__, "
                "(', %d items' % len(__ij_v)) if hasattr(__ij_v, '__len__') else ''))\n"
                "del __ij_v\n"
            )
            # Filed under the CHAT, never the shared "chat" id (release 1 of
            # the intelligence plan; see `values_key`).
            reply = await registry.execute(
                values_key(ctx), code, workspace=str(ctx.workspace)
            )
            if not reply.get("ok"):
                raise RuntimeError(reply.get("error") or "namespace refused the value")
            summary = (reply.get("stdout") or "").strip() or (
                f"stored as `{name}`"
            )
        except Exception as exc:  # noqa: BLE001 — never fail a good tool call
            return ToolResult(
                ok=True,
                output=(
                    f"{result.output}\n\n[could not store as `{name}`: "
                    f"{type(exc).__name__} — the full result is above]"
                ),
                data=result.data,
                created_paths=result.created_paths,
            )
        return ToolResult(
            ok=True,
            output=summary,
            data={"stored_as": name, "kind": type(payload).__name__},
            created_paths=result.created_paths,
        )

    # ---------------------------------------------------------------- #
    # READ CACHE (contract 3, v1.174.0)
    # ---------------------------------------------------------------- #

    def _cache_scope(
        self, ctx: ToolContext, *, strict_chat_isolation: bool = True
    ) -> str:
        """``<scope_id>@<folder>`` — isolates saved chat threads (``chat:<tid>``),
        agent runs, coding sessions, and (whenever Client Wall or Local-only is
        active) unsaved chat turns via ``values_key(ctx)`` (C6-A1). Only plain
        unsaved non-client non-local-only chats fall back to ``chat@<folder>``
        so same-workspace remembered reads across unsaved turns remain intact.
        """
        sid = str(getattr(ctx, "session_id", "") or "")
        tid = str(getattr(ctx, "thread_id", "") or "").strip()
        if sid == "chat" and not tid and not strict_chat_isolation:
            scope_id = "chat"
        else:
            scope_id = values_key(ctx)
        try:
            from ..repl.session import namespace_key

            return namespace_key(scope_id, ctx.workspace)
        except Exception:  # noqa: BLE001 — never let the cache break a call
            return f"{scope_id}@{ctx.workspace}"

    def _ocr_capable(self, name: str) -> bool:
        """Can the tool registered under *name* transcribe a scan?

        The honest signal is the one the OCR reach point itself keys off: a
        ``router_resolver``. ``documents/tools.py`` passes exactly this into
        ``ocr_if_unreadable``, which returns immediately when it is None — so a
        tool without one CANNOT recover a scanned PDF, whatever its name says.

        Measured on a real built platform: ``read_document`` and ``extract_pdf``
        carry a resolver (``document_tools(router_resolver=...)``) and
        ``read_file`` does not (``default_registry()`` constructs it bare and
        nothing re-registers it), which is precisely why the entries must record
        this instead of assuming the three doors are interchangeable.
        """
        tool = self._tools.get(name)
        return getattr(tool, "_router_resolver", None) is not None

    def _mutates(
        self, name: str, result: ToolResult, undo_desc: "dict[str, Any] | None"
    ) -> bool:
        """Did this successful call change the filesystem under the cache?

        Three signals, none of them ``reversibility`` — see ``_MUTATING_TOOLS``
        for why undo semantics were the wrong proxy. The two objective ones come
        free: a captured undo descriptor means a mutation was about to happen,
        and ``created_paths`` means files appeared. The list catches the rest
        (``shell`` journals nothing and names nothing). Agent-authored custom
        tools count too: they run commands the registry cannot inspect.
        """
        if name in _MUTATING_TOOLS or name in self._custom:
            return True
        if undo_desc is not None:
            return True
        return bool(getattr(result, "created_paths", None))

    @staticmethod
    def _argument_shape_error(tool: Tool, args: Any) -> str:
        """``""`` when *args* satisfy the tool's top-level schema, else the
        one-line self-correcting diagnostic the model reads (v1.228.0 / M2).

        Checks declared ``required`` keys, top-level JSON types
        (``json_type_ok``), ``enum`` constraints, and unknown/misspelled keys
        when ``properties`` is declared and ``additionalProperties`` is not
        enabled. Actionable hints name valid parameters / enum values so a
        model can fix its call on the next round instead of silently running
        with the wrong scope.
        """
        schema = getattr(tool, "input_schema", None) or {}
        if not isinstance(schema, dict) or not isinstance(args, dict):
            return ""
        required = [k for k in (schema.get("required") or []) if isinstance(k, str)]
        raw_props = schema.get("properties")
        props = raw_props if isinstance(raw_props, dict) else {}
        # Part 3, Phase 3: a tool may name arguments that stand in for a
        # required one (``read_file``: ``paths`` for ``path``). Absent on
        # every other tool, so their check is exactly as before.
        alternatives = getattr(tool, "required_alternatives", None) or {}
        if not isinstance(alternatives, dict):
            alternatives = {}
        alt_keys: set[str] = {
            str(a) for alts in alternatives.values() for a in (alts or ()) if isinstance(a, str)
        }
        raw_arg_aliases = getattr(tool, "arg_aliases", None) or ()
        if isinstance(raw_arg_aliases, (list, tuple, set, frozenset)):
            alt_keys |= {str(a) for a in raw_arg_aliases if isinstance(a, str)}
        raw_enum_aliases = getattr(tool, "enum_aliases", None)
        enum_aliases = raw_enum_aliases if isinstance(raw_enum_aliases, dict) else {}
        required_set = set(required)
        # (An alternative counts only with a value: a model's `"paths": null`
        # is no argument at all — it must get the missing-`path` sentence,
        # not the tool's `KeyError: 'path'`. Phase 3 review.)
        missing = [
            k for k in required
            if k not in args and not any(args.get(a) is not None for a in (alternatives.get(k) or ()))
        ]
        wrong: list[str] = []
        bad_enum: list[str] = []
        unknown: list[str] = []
        add_props = schema.get("additionalProperties")
        check_unknown = (
            isinstance(raw_props, dict)
            and (bool(props) or add_props is False)
            and add_props is not True
            and not isinstance(add_props, dict)
            and not bool(getattr(tool, "ignore_unknown_args", False))
        )
        known_keys = set(props) | alt_keys | _SHAPE_CONTROL_KEYS
        allowed_sorted = sorted(set(props) | alt_keys)
        if isinstance(props, dict):
            for key, value in args.items():
                if key in props:
                    prop = props[key]
                    if isinstance(prop, dict):
                        declared = prop.get("type")
                        if not json_type_ok(value, declared):
                            wrong.append(
                                f"{key} (expected {declared}, got {type(value).__name__})"
                            )
                        else:
                            allowed_enum = prop.get("enum")
                            is_empty_optional = (
                                isinstance(value, str)
                                and value == ""
                                and key not in required_set
                            )
                            if (
                                isinstance(allowed_enum, list)
                                and allowed_enum
                                and value is not None
                                and not is_empty_optional
                                and not _enum_value_ok(
                                    value,
                                    allowed_enum,
                                    tuple(enum_aliases.get(key) or ()),
                                )
                            ):
                                bad_enum.append(
                                    f"{key}={value!r} (allowed: "
                                    + ", ".join(repr(v) for v in allowed_enum)
                                    + ")"
                                )
                elif check_unknown and key not in known_keys:
                    if _defers_secret_arg_to_tool(tool.name, str(key)):
                        continue
                    suggestion = _suggest_arg_name(str(key), allowed_sorted)
                    if suggestion:
                        unknown.append(f"{key!r} (did you mean {suggestion!r}?)")
                    else:
                        unknown.append(repr(str(key)))
        if not missing and not wrong and not bad_enum and not unknown:
            return ""
        if missing and not wrong and not bad_enum and not unknown:
            # v1.489.0: every missing argument is a detail only the USER has
            # (`Tool.user_details`) and no question card reached them (a lane
            # that cannot show one): the model is told to ask in words.
            try:
                from .details import ask_in_words, missing_for

                asks = missing_for(tool, args)
                if asks and all(k in asks for k in missing):
                    return ask_in_words(tool, asks)
            except Exception:  # noqa: BLE001 — the plain sentence below still says it
                pass
        got = sorted(str(k) for k in args)
        parts: list[str] = []
        if missing:
            parts.append("missing required: " + ", ".join(missing))
        if wrong:
            parts.append("wrong type: " + ", ".join(wrong))
        if bad_enum:
            parts.append("invalid value: " + ", ".join(bad_enum))
        if unknown:
            label = "unknown argument" if len(unknown) == 1 else "unknown arguments"
            parts.append(f"{label}: " + ", ".join(unknown))
        if missing or wrong:
            extra_allowed = (
                f"; allowed: {allowed_sorted}" if unknown and allowed_sorted else ""
            )
            return (
                "; ".join(parts)
                + f" — {tool.name} needs {required}{extra_allowed}; got {got}"
            )
        if unknown:
            if allowed_sorted:
                return (
                    "; ".join(parts)
                    + f" — {tool.name} accepts {allowed_sorted}; got {got}"
                )
            return "; ".join(parts) + f" — {tool.name} takes no arguments; got {got}"
        return "; ".join(parts) + f" — {tool.name} got {got}"

    async def _read_cache_key(
        self, name: str, args: dict[str, Any], ctx: ToolContext
    ) -> tuple | None:
        """``(scope, resolved path, mtime_ns, size, other-args)`` or None.

        None means "do not cache and do not serve" — a missing/unstattable file,
        a call with no usable ``path``, or a path the REQUESTING tool's own gate
        refuses. The tool then runs and produces its own honest error.

        THE GATE IS PART OF THE IDENTITY (v1.174.0 review). ``read_file`` is
        workspace-only by design (``safe_path`` raises on an escape) while
        ``read_document``/``extract_pdf`` may read anywhere fs-policy allows, so
        one remembered entry can be legitimately reachable through one door and
        forbidden through another. Running the requesting tool's gate here — not
        merely at serve time — means a refused path is never served AND never
        recorded against a call that had no right to it.

        The stat runs in a THREAD, and so does the gate: it resolves paths. This
        code sits on the daemon's single event loop and the paths it is handed
        are the user's real ones — an unhydrated OneDrive file or a dead network
        share is exactly the case that turns one syscall into a frozen app
        (v1.153.1).

        The rest of the arguments join the key so a page/sheet slice never
        collides with a whole-document read; empty ones are dropped so
        ``extract_pdf(path)`` and ``read_document(path, page_range=None)`` share
        one entry.
        """
        raw = args.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        if args.get("paths") is not None:
            # Part 3, Phase 3: a read of SEVERAL files (``read_file(paths=…)``)
            # is never remembered or served — the identity stats one file.
            return None
        if os.name == "nt" and _network_spelling(raw):
            # Review fix (v1.773.0): resolving or statting ``\\host\share``
            # opens an SMB connection that hands this PC's sign-in hash to that
            # host — here BEFORE the tool's own gate has looked. A read from
            # another computer is never remembered; the tool decides alone.
            return None

        local_only_active = bool(getattr(ctx, "local_only", False))
        if not local_only_active:
            try:
                from ..providers import egress as _egress

                _sc = _egress.current_scope()
                local_only_active = bool(_sc.on or _sc.unread)
            except Exception:  # noqa: BLE001 — fail closed
                local_only_active = True

        def _probe() -> tuple[str, int, int, tuple[Any, ...], bool] | None:
            if name == "read_file":
                # §17 filesystem=workspace_only + C7-A4 fs_read_ok parity.
                target = safe_path(ctx.workspace, raw)
                allowed, why = fs_read_ok(str(target))
                if not allowed:
                    raise PermissionError(why)
            else:
                target = Path(raw)
                if not target.is_absolute():
                    target = Path(ctx.workspace) / raw
                target = target.resolve()
                allowed, why = fs_read_ok(str(target))
                if not allowed:
                    raise PermissionError(why)
            # C6-A1 (P0) + C7-A4 (P0): Include Client Wall + Local-only state
            # in the cache key AND enforce the Client Wall gate right here so a
            # walled file never gets a cache identity (neither recorded nor
            # served across read_file / read_document / extract_pdf).
            from ..workmap.clients import store as _client_store
            from ..workmap.clients import wall as _wall

            on_owner = bool(_wall.on_owner_screen())
            strict_chat = bool(local_only_active)
            if on_owner:
                wall_sig: tuple[Any, ...] = (True, local_only_active)
            else:
                turn = _wall.current()
                if not getattr(turn, "ok", True):
                    return None
                strict = bool(
                    getattr(turn, "outside", False)
                    or getattr(turn, "owner", None) is not None
                    or getattr(turn, "spans", False)
                )
                engine = getattr(ctx, "engine", None)
                map_sig: Any = ()
                has_clients = False
                cmap: Any = None
                try:
                    loaded = _client_store.load_wall_map(engine)
                    if not isinstance(loaded, _client_store.ClientMap):
                        if engine is not None or strict:
                            return None
                    else:
                        cmap = loaded
                        has_clients = bool(
                            cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
                        )
                        map_sig = (
                            int(getattr(cmap, "version", 0) or 0),
                            tuple(
                                sorted(
                                    (str(r.client_id), str(r.key))
                                    for r in (getattr(cmap, "confirmed", ()) or ())
                                )
                            ),
                            tuple(
                                sorted(
                                    (str(w.client_id), tuple(sorted(str(h) for h in (w.homes or ()))))
                                    for w in (getattr(cmap, "waiting", ()) or ())
                                )
                            ),
                            tuple(sorted(str(k) for k in (getattr(cmap, "names", None) or {}))),
                            tuple(sorted(str(k) for k in (getattr(cmap, "waiting_names", None) or {}))),
                        )
                except Exception:  # noqa: BLE001 — unreadable map: bypass cache (fail closed)
                    if engine is not None or strict:
                        return None
                if isinstance(cmap, _client_store.ClientMap) and (
                    strict or has_clients or bool(getattr(turn, "folder_key", ""))
                ):
                    if not _wall.may_tell(
                        turn,
                        cmap,
                        folder=str(target.parent),
                        title=target.stem,
                        files=[str(target)],
                    ) or not _wall.may_tell(
                        turn, cmap, folder=str(target), title=target.name
                    ):
                        return None
                strict_chat = bool(strict_chat or strict or has_clients)
                wall_sig = (
                    False,
                    True,
                    local_only_active,
                    bool(getattr(turn, "outside", False)),
                    getattr(turn, "owner", None),
                    bool(getattr(turn, "spans", False)),
                    str(getattr(turn, "folder_key", "") or ""),
                    tuple(sorted(str(x) for x in (getattr(turn, "named", ()) or ()))),
                    map_sig,
                )
            stat = target.stat()
            return os.path.normcase(str(target)), stat.st_mtime_ns, stat.st_size, wall_sig, strict_chat

        try:
            probed = await asyncio.to_thread(_probe)
        except Exception:  # noqa: BLE001 — unreadable/absent: no cache identity
            return None
        if probed is None:
            return None
        resolved, mtime_ns, size, wall_sig, strict_chat = probed
        extra = {
            k: v
            for k, v in args.items()
            if k != "path" and v is not None and v != ""
        }
        try:
            signature = json.dumps(extra, sort_keys=True, default=str)
        except (TypeError, ValueError):
            signature = repr(sorted(extra))
        return (
            self._cache_scope(ctx, strict_chat_isolation=strict_chat),
            resolved,
            mtime_ns,
            size,
            signature,
            wall_sig,
        )

    def _current_step(self, ctx: ToolContext) -> int | None:
        """This run's step number, or None when there is no agent run (chat).

        Prefers ``ctx.step`` (populated by ``AgentRuntime`` before tool fan-out)
        for zero DB I/O; falls back to reading ``AgentRun.steps`` (callers on
        the event loop hop through ``asyncio.to_thread``).
        """
        ctx_step = getattr(ctx, "step", None)
        if ctx_step is not None:
            try:
                return int(ctx_step) or None
            except (TypeError, ValueError):
                pass
        run_id = (getattr(ctx, "agent_run_id", "") or "").strip()
        if not run_id:
            return None
        try:
            from ..core.models import AgentRun

            with session_scope(ctx.engine) as db:
                run = db.get(AgentRun, run_id)
                steps = int(getattr(run, "steps", 0) or 0) if run is not None else 0
        except Exception:  # noqa: BLE001 — the note degrades, the read does not
            return None
        return steps or None

    def _remember_read(
        self,
        key: tuple,
        tool: str,
        result: ToolResult,
        ctx: ToolContext,
        generation: int,
        *,
        step: "int | None | object" = _UNSET_STEP,
    ) -> None:
        """Store a successful read, unless the workspace moved under us.

        The generation check closes the concurrency hole the runtime opens on
        purpose: it gathers a turn's tool calls CONCURRENTLY, so a write can land
        while a read of the same file is in flight. If anything mutated this
        scope between the key being computed and the read finishing, the text we
        are holding may already describe a file that no longer exists in that
        form — so it is simply not remembered.
        """
        scope = key[0]
        if self._scope_gen.get(scope, 0) != generation:
            return
        text = result.output or ""
        # Release 8 of the intelligence plan: a document reader's WHOLE text
        # (``ToolResult.whole``) is remembered beside its cut answer, so a
        # read answered from here can still be kept whole and read to the end.
        # Counted with the answer: a whole too big for the cache means the
        # read is not remembered (and is made again, whole).
        whole = getattr(result, "whole", None)
        size = len(text) + len(whole or "")
        if size > _READ_CACHE_MAX_CHARS:
            return
        data = dict(result.data) if isinstance(result.data, dict) else {}
        self._drop_read(key)  # a refreshed entry replaces, never double-counts
        self._read_cache_chars += size
        resolved_step = self._current_step(ctx) if step is _UNSET_STEP else step
        self._read_cache[key] = {
            "output": text,
            "whole": whole,
            "data": data,
            "tool": tool,
            "step": resolved_step,
            # Whether the producing call could have transcribed a scan. An
            # OCR-capable read overwrites a blind one for the same key, so the
            # entry only ever gets better.
            "ocr_capable": self._ocr_capable(tool),
        }
        self._read_cache.move_to_end(key)
        while self._read_cache and (
            len(self._read_cache) > _READ_CACHE_MAX_ENTRIES
            or self._read_cache_chars > _READ_CACHE_MAX_TOTAL_CHARS
        ):
            self._drop_read(next(iter(self._read_cache)))

    def _drop_read(self, key: tuple) -> None:
        """Forget one cached read and its characters (v1.333.0)."""
        entry = self._read_cache.pop(key, None)
        if entry is not None:
            self._read_cache_chars -= len(entry.get("output") or "") + len(entry.get("whole") or "")

    def forget_session(self, session_id: str) -> None:
        """Forget every cached read (and scope generation) of a FINISHED
        session (v1.333.0, D8): the runtime calls this when a run ends. A
        continuation is a new session id, so nothing reads these again, and
        they used to stay until 256 newer reads pushed them out. Chat
        (session ``"chat"``) is never passed here."""
        prefix = f"{session_id}@"
        for key in [k for k in self._read_cache if str(k[0]).startswith(prefix)]:
            self._drop_read(key)
        for scope in [s for s in self._scope_gen if s.startswith(prefix)]:
            self._scope_gen.pop(scope, None)

    def _invalidate_scope(self, scope: str) -> None:
        """Forget this scope's reads after any successful mutation.

        mtime+size is the contract's staleness key and it is right almost
        always — but "almost" is not a property a file cache may have. Filesystem
        timestamp granularity is not universally sub-second (FAT and some network
        mounts round to 2s), so a rename-and-rewrite that preserves the byte
        count inside one tick would be invisible to it. Dropping the scope on any
        write costs a re-read; missing one would hand the model the OLD contents
        of a file it had just changed, which is the failure this whole feature
        exists to make less likely, not more.
        """
        self._scope_gen[scope] = self._scope_gen.get(scope, 0) + 1
        for key in [k for k in self._read_cache if k[0] == scope]:
            self._drop_read(key)

    def _cached_result(self, entry: dict[str, Any]) -> ToolResult:
        """The remembered text plus a note that SAYS it was not re-read.

        Silence here would be the v1.153.1 mistake in a new place: output that
        looks freshly derived but is not. The note also tells the model what to
        do with the fact, because "this is cached" alone invites a re-read to
        'make sure'.
        """
        step = entry.get("step")
        source = str(entry.get("tool") or "read")
        where = f"at step {step}" if step else "earlier in this session"
        note = (
            f"\n\n[cached — already read {where} — unchanged since (same size "
            f"and modified time), so it was not read again; the text above is "
            f"the file's current content, served from that `{source}` call. "
            f"Move on rather than re-reading it.]"
        )
        data = dict(entry.get("data") or {})
        data["cached"] = True
        data["cached_from"] = source
        if step:
            data["cached_step"] = step
        whole = entry.get("whole")
        return ToolResult(
            ok=True, output=(entry.get("output") or "") + note, data=data,
            whole=(whole + note) if whole else None,
        )

    def attach_repl(self, registry: Any) -> None:
        """Wire the session-namespace registry in (called once by platform)."""
        self._repl = registry

    async def _rehearse(
        self,
        ctx: ToolContext,
        tool: Tool,
        name: str,
        args: dict,
        decision: PermissionDecision,
        rev_value: str,
        risk: Any,
        would: str,
        grant_id: str,
    ) -> ToolResult:
        """A HELD call in a rehearsal (leap 06-a): nothing executes, no intent
        and no Undo row are written; ONE ``rehearsed`` ledger row with
        ``would`` and a ``tool.rehearsed`` event. Never parks on an approval
        (the lane already passed it by). The words are built from the call's
        REDACTED arguments, and never quote what a write would contain."""
        from . import rehearsal as _rehearsal

        try:
            safe = tool.redact_args(args) if isinstance(args, dict) else {}
        except Exception:  # noqa: BLE001 — the words fall back to the tool's name
            safe = {}
        effect = _rehearsal.effect_of(name, safe, tool)
        output = _rehearsal.held_output(effect, would)
        inv_id = await asyncio.to_thread(
            self._record,
            ctx, name, args, decision.mode, ok=True,
            output=output, reversibility=rev_value, grant_id=grant_id,
            rehearsed=True, would=would,
        )
        await ctx.event_bus.publish(
            EventType.TOOL_REHEARSED,
            # No argument text rides the event (as ``tool.executed``): the
            # words are on the ledger row, read by the report.
            {"tool": name, "would": would, "invocation_id": inv_id,
             "reversibility": rev_value, "risk_class": risk,
             "kind": effect.kind},
            session_id=ctx.session_id,
        )
        return ToolResult(
            ok=True,
            output=output,
            data={"rehearsed": True, "would": would, "kind": effect.kind},
        )

    def _record(
        self,
        ctx: ToolContext,
        name: str,
        args: dict,
        mode: PermissionMode,
        ok: bool,
        output: str,
        *,
        reversibility: str | None = None,
        undo: "dict[str, Any] | None" = None,
        created_paths: "list[str] | None" = None,
        confinement: str | None = None,
        grant_id: str = "",
        inv_id: str | None = None,
        undo_settle: str | None = None,
        replace_undo: bool = False,
        source_map: "dict[str, Any] | None" = None,
        rehearsed: bool = False,
        would: str = "",
        wrote: str = "",
    ) -> str:
        """Persist the ToolInvocation (+ an UndoJournal row when an inverse was
        captured) and return the invocation id so the caller can tag its event.

        ``wrote`` (H-1): the absolute path the call really wrote, when the
        tool says it (``Tool.wrote_path``), for the record of file changes.

        v1.549.0 (idea 30-a): ``source_map`` — a reader's own map of its
        answer (``ToolResult.data["source_map"]``). After the row is written,
        on this same worker thread, the figures of the answer are recorded
        for the chat turn (``documents/sources.record_marks``), never from a
        model's argument. A failure there is logged; the call stands.

        ``rehearsed`` / ``would`` (leap 06-a): a rehearsal's row — a held call
        or a refusal inside a rehearsal, with what the real run would do.

        SYNC; ``invoke`` hops every call through ``asyncio.to_thread`` (v1.226.0)
        so a per-tool-call write blocked behind a long writer (VACUUM) waits on
        a worker thread instead of parking the event loop.

        v1.504.0 (4.1): ``undo_settle`` — the call did NOT succeed:
        ``"finished"`` (it returned a failure or raised) or ``"cut_off"``
        (Stop, the deadline: it may still be writing). The inverse is then
        kept or dropped by ``undo.settle_unfinished`` (here, on this worker
        thread: it hashes the target). ``replace_undo`` — the intent wrote
        this call's journal row (``_write_intent``): it is replaced by what is
        decided here, or removed; a dropped inverse's before-copy is removed
        once this transaction has committed."""
        dropped: "dict[str, Any] | None" = None
        if undo and undo_settle is not None:
            try:
                settled = settle_unfinished(
                    undo,
                    workspace=ctx.workspace,
                    home=ctx.config.home,
                    finished=undo_settle != "cut_off",
                    reclaim=False,
                )
            except Exception:  # noqa: BLE001 — cannot tell: the inverse is KEPT
                _log.warning("could not check what %s left; its Undo is kept", name, exc_info=True)
                settled = undo
            if settled is None:
                dropped = undo
            undo = settled
        # Redact secret-bearing args BEFORE persisting — args_json is stored in the
        # DB at rest, returned by /sessions/{id}/export, and included in backups, so
        # a plaintext credential here would defeat the encrypted vault.
        tool = self._tools.get(name)
        safe_args = tool.redact_args(args) if tool is not None else args
        # v1.335.0: a call that wrote an intent passes its id, so the finished
        # row IS that intent's record and the intent goes in the same commit.
        clears_intent = inv_id is not None
        inv_id = inv_id or new_id("tool")
        # Next leaps 40-b: the reply (and its chat) this call belongs to.
        stamp_turn, stamp_thread = turn_stamp(ctx)
        # The row as the ORM would write it, inserted plainly (v1.471.0,
        # `core.db.row_values`): this runs after EVERY tool call.
        record = row_values(
            ToolInvocation,
            id=inv_id,
            session_id=ctx.session_id,
            agent_run_id=ctx.agent_run_id,
            tool=name,
            args_json=dumps(safe_args),
            verdict=mode,
            ok=ok,
            output=ledger_output(output),  # row_values makes it storable (v1.471.0)
            reversibility=reversibility,
            confinement=confinement,
            grant_id=str(grant_id or ""),
            # v1.366.0: the model's own name for a dialect-translated call.
            called_as=str(getattr(ctx, "called_as", "") or ""),
            # v1.421.0 (Wave 1, A1): the shell language a COMMAND tool's call
            # was written in ("bash" / "") — only on the two command tools
            # (a helper's run carries its syntax on every call's context).
            shell_syntax=(
                str(getattr(ctx, "shell_syntax", "") or "") if name in _COMMAND_TOOLS else ""
            ),
            rehearsed=bool(rehearsed),
            would=str(would or ""),
            wrote=str(wrote or "")[:1000],
            turn_id=stamp_turn,
            thread_id=stamp_thread,
        )
        journal: "dict[str, Any] | None" = None
        if undo:
            journal = _journal_row(ctx, name, inv_id, undo)
        # Post-hoc creations (v1.157.0, reshaped v1.166.0). action_id is the
        # table's PRIMARY KEY (== the ToolInvocation id), so this invocation
        # owns AT MOST ONE journal row:
        #   - a capture_undo descriptor (`undo`) already holds the slot and is
        #     strictly better information (it saw the pre-image), so when one
        #     exists the created_paths are NOT journaled again — the old
        #     unconditional loop made every reversible tool with created_paths
        #     IntegrityError, rolling back the ToolInvocation + event while
        #     the file stayed on disk (an invisible write).
        #   - multiple created paths collapse into ONE `files_delete` envelope
        #     row (pre_inline {"paths": [...]}) instead of N same-key rows.
        # Best-effort — a journal problem must never turn a successful tool
        # call into a failure.
        #
        # NEVER for a REVERSIBLE tool (v1.167.0): for those, `undo is None`
        # means the capture FAILED (disk full, blob-store permission error —
        # exactly the fragile moments), and the registry's contract is that
        # a failed capture degrades to NO undo. Journaling the write as
        # "file_delete" ("created → unlink on undo") would fabricate an
        # inverse: undoing an OVERWRITE would then delete the user's only
        # remaining copy instead of refusing.
        if (
            undo is None
            and created_paths
            and reversibility != Reversibility.REVERSIBLE.value
        ):
            rels: list[str] = []
            for raw_path in created_paths:
                try:
                    rels.append(
                        str(
                            Path(raw_path).resolve().relative_to(
                                Path(ctx.workspace).resolve()
                            )
                        ).replace("\\", "/")
                    )
                except Exception:  # noqa: BLE001 — outside the workspace: skip
                    continue
            desc = None
            try:
                # v1.499.3: each created file is HASHED as the row is written,
                # so Undo can tell the file the tool made from one edited
                # since (`guard_unchanged`) instead of deleting either. This
                # runs on the worker thread `_record` is always called on.
                ws_root = Path(ctx.workspace).resolve()
                made = {r: sha256_target(ws_root / r, "raw") for r in rels}
                if len(rels) == 1:
                    desc = make_file_descriptor(
                        ctx.config.home, kind="file_delete", path=rels[0], mode="raw",
                        post_sha256=made[rels[0]],
                    )
                elif rels:
                    desc = {
                        "kind": "files_delete",
                        "reversible": True,
                        "pre_ref": None,
                        "pre_inline": dumps({"paths": rels, "mode": "raw", "sha256": made}),
                        "pre_sha256": None,
                        "post_sha256": None,
                    }
            except Exception:  # noqa: BLE001
                desc = None
            if desc is not None:
                desc = _stamp_workspace(desc, ctx.workspace)
                journal = row_values(
                    UndoJournal,
                    action_id=inv_id,
                    session_id=ctx.session_id,
                    agent_run_id=ctx.agent_run_id,
                    tool=name,
                    kind=str(desc.get("kind") or ""),
                    reversible=True,
                    pre_ref=desc.get("pre_ref"),
                    pre_inline=desc.get("pre_inline"),
                    pre_sha256=desc.get("pre_sha256"),
                    post_sha256=desc.get("post_sha256"),
                )
        # ONE transaction: the finished row, the intent it replaces (one
        # DELETE, never load-then-delete) and its journal row land together
        # or not at all, exactly as the ORM session's one commit did.
        with ctx.engine.begin() as conn:
            conn.execute(ToolInvocation.__table__.insert(), record)
            if clears_intent:
                conn.execute(sa_delete(ToolIntent).where(ToolIntent.id == inv_id))
            if replace_undo and clears_intent:
                # v1.504.0 (4.1): the intent's journal row gives way to the
                # one decided now (or to none).
                conn.execute(sa_delete(UndoJournal).where(UndoJournal.action_id == inv_id))
            if journal is not None:
                conn.execute(UndoJournal.__table__.insert(), journal)
        if dropped is not None:
            drop_preimages(ctx.config.home, dropped)
        if ok and source_map:
            # Only a chat turn's context carries the turn's record;
            # `record_marks` writes nothing without one.
            try:
                from ..documents.sources import record_marks

                record_marks(ctx, output, source_map, inv_id)
            except Exception:  # noqa: BLE001 — a figure's record never fails a read
                _log.warning("could not record the figures %s read", name, exc_info=True)
        return inv_id
