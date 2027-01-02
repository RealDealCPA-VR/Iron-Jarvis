"""FastAPI daemon (§9).

The single long-running process that owns the Orchestrator and Event Bus and
exposes them over REST + a WebSocket event stream for the dashboard (§4).

This module is the factory + glue only: platform build, lifespan (boot
rehydration + background loops), middleware, exception handlers, and the
shared helper closures. The ~170 endpoint handlers live in routes/<domain>.py
(moved verbatim; they reach closure state through the ``d`` deps object built
at the bottom of create_app). Request models live in schemas.py.
"""

from __future__ import annotations

import asyncio
import functools
import math
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware

from .. import __version__
from ..agents.orchestrator import Orchestrator
from ..core.config import persist_config_values
from ..core.db import session_scope
from ..core.events import EventType
from ..core.logging import get_logger
from ..core.models import AgentType
from ..personas.builtins import BUILTIN_PERSONAS
from ..platform import build_platform, finish_deferred_mcp, start_deferred_mcp
from ..tools.permissions import headless_ask_resolver
from .auth import _from_another_computer
from .auth import token_matches as _token_matches

log = get_logger("daemon")


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _max_upload_bytes() -> int:
    """Decoded-upload size cap (default 100 MB); override via IRONJARVIS_MAX_UPLOAD_MB."""
    try:
        mb = int(os.environ.get("IRONJARVIS_MAX_UPLOAD_MB", "100"))
    except ValueError:
        mb = 100
    return max(1, mb) * 1024 * 1024


_MAX_UPLOAD_BYTES = _max_upload_bytes()

# BOOT BREAKDOWN (v1.250.0, S-01). The review measured 7-10 s between reading
# settings and being ready on the USER's install; on a scratch root the same
# phase is 0.73 s, and it cannot be otherwise — an empty state home has no MCP
# servers, no skills, no saved terminals and a 0-byte database. Rather than
# optimise a machine that does not show the symptom, the boot reports its own
# breakdown where it happens.
#
# NAMES AND NUMBERS ONLY. This goes into the log file and into GET /diagnostics,
# both of which users paste into bug reports, so a phase name is a code
# identifier — never a path, a file name, a server name, a credential or any
# content.
_BOOT_SLOWEST = 6  # how many phases the summary names; a 40-step list hides the cause
_BOOT_SLOW_MS = 50.0  # under this a phase is noise, not an explanation
#: Third plan G23 (CS9): the bound on each start pass over the stored chat
#: turn records (run on a worker thread; the start goes on past it).
_TURN_PASS_TIMEOUT_S = 60.0
#: v1.538.0 (fourth review group 29): the bound on the start step that puts the
#: connected apps' bridge in the home (a copy, a 20 s ``--check``, a swap that
#: may wait on Defender) and moves the apps' entries over to it.
_BRIDGE_REFRESH_TIMEOUT_S = 60.0
#: Third plan G23: a living document's regeneration that failed outside the
#: model call (which answers in its own words) says this, on its row and in
#: the 502; the raw text goes to the log.
_LIVEDOC_FAILED = "That living document could not be written. Try again."

#: How long work that fires right after boot (the assignment dispatcher) waits
#: for the background MCP load before it runs anyway (v1.311.0). Above the
#: default per-pack connect timeout (15 s), so a slow-but-healthy pack is
#: waited for and only a hung one is not.
MCP_READY_WAIT_S = 20.0


def refresh_bridge(home: Any) -> None:
    """v1.538.0 (fourth review group 29, MS2/MS3, decision D7): put the
    installed app's bridge program in ``<home>/bridge/`` once it answered
    ``--check`` (``mcpserver/apps.ensure_bridge``), then move the connected
    apps' own entries over to the checked copy there, when there is one
    (``apps.migrate_entries``). Blocking: the start runs it on a worker
    thread, bounded. When an installed app's bridge could not be put in place
    (missing, failed its check, in use), this raises with ensure_bridge's own
    plain words AFTER the move, so the step's health line says so; the apps
    keep the copy they have, or the main program (the way back)."""
    from ..mcpserver import apps as _apps

    state = _apps.ensure_bridge(home)
    _apps.migrate_entries(home)
    note = str(getattr(state, "note", "") or "")
    if note and _apps.shipped_bridge_dir() is not None:
        raise RuntimeError(note)


def _boot_line(total_ms: float, steps: "dict[str, float]") -> str:
    """The ONE summary line: the total, then the slowest phases.

    ``startup 8.42 s: platform 4.10, skills 1.90, rehydrate_terminals 0.80``

    Seconds with two decimals, because a human comparing a slow boot with a
    fast one wants the shape; ``/diagnostics`` carries the exact milliseconds.
    """
    slow = sorted(
        ((n, ms) for n, ms in steps.items() if ms >= _BOOT_SLOW_MS),
        key=lambda kv: kv[1],
        reverse=True,
    )
    named = slow[:_BOOT_SLOWEST]
    if not named:
        return f"startup {total_ms / 1000:.2f} s: nothing over {_BOOT_SLOW_MS:.0f} ms"
    body = ", ".join(f"{n} {ms / 1000:.2f}" for n, ms in named)
    if len(slow) > len(named):
        body += f" (+{len(slow) - len(named)} more)"
    return f"startup {total_ms / 1000:.2f} s: {body}"


def _ws_token_ok(ws: WebSocket) -> bool:
    """Constant-time WebSocket bearer-token check (matches the HTTP middleware).

    Shares ``auth.token_matches`` with that middleware precisely so both stay
    non-raising: a non-ASCII ``?token=`` used to blow up inside the handshake of
    /events, /terminals/{id}/ws and /voice/stream (an unhandled exception —
    FastAPI's Exception handler is HTTP-only) instead of the intended 1008
    policy close the callers already perform on a False.
    """
    token = os.environ.get("IRONJARVIS_TOKEN", "").strip()
    if not token:
        # Third plan G23 (TM20): no token = THIS PC only, the rule the HTTP
        # side has kept since v1.502.0 (``auth.TokenAuthMiddleware``, the
        # same address check). A socket here can be a shell (a terminal):
        # one from another computer's address is refused, however the app
        # was served. The packaged app always has a token: unchanged there.
        return not _from_another_computer(ws)
    # Next leaps 11-a: the phone's door hands a socket in with the install
    # token in the Authorization header (added inside this process), so the
    # token never rides a URL. A browser cannot set that header; the query
    # form stays for the dashboard's own sockets.
    headers = getattr(ws, "headers", None)
    try:
        header = str((headers.get("authorization") if headers is not None else "") or "")
    except Exception:  # noqa: BLE001 — a header that cannot be read is no header
        header = ""
    if header.lower().startswith("bearer ") and _token_matches(header[7:].strip(), token):
        return True
    return _token_matches(ws.query_params.get("token") or "", token)


_CODE_BLOCK_RE = None  # compiled lazily in _first_code_block


def _first_code_block(text: str) -> str:
    """The first fenced code block's content (the AI's suggested command), or ''."""
    global _CODE_BLOCK_RE
    if _CODE_BLOCK_RE is None:
        import re as _re

        _CODE_BLOCK_RE = _re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", _re.DOTALL)
    m = _CODE_BLOCK_RE.search(text or "")
    return m.group(1).strip() if m else ""


#: Local only (v1.332.0): the egress guard for the one-shot utilities below,
#: which call adapters directly and so never pass the router's gate.
from ..providers import egress as _egress  # noqa: E402

#: Transient-failure classification lives with the router (single source of
#: truth — it now retries/fails-over for full agent sessions too).
from ..providers.router import is_transient_error as _is_transient_provider_error  # noqa: E402


async def _complete_with_retry(adapter, *, system, messages, tools, attempts: int = 3):
    """One-shot agent utilities (workflow builder, terminal assist) call the
    adapter directly — retry TRANSIENT failures (rate limit / overloaded) with
    backoff instead of surfacing a raw 429 on the first blip. Non-transient
    errors raise immediately; the last transient error raises after the final
    attempt (callers map it to a clean HTTP 429)."""
    delay = 1.5
    for i in range(attempts):
        try:
            return await adapter.complete(system=system, messages=messages, tools=tools)
        except Exception as exc:  # noqa: BLE001 — classified below
            if not _is_transient_provider_error(exc) or i == attempts - 1:
                raise
            await asyncio.sleep(delay)
            delay *= 2.5


#: Sentinel to detect when a test monkeypatches ``_complete_with_retry``.
_DEFAULT_COMPLETE_WITH_RETRY = _complete_with_retry


def _pin_armed() -> bool:
    """Is a Build turn holding this call — to its ONE account
    (``iron_proxy.pin``, v1.368.0) or to its own model (``providers.hold``,
    v1.372.0: a session on this PC's own login, a local model or an API key
    has no account pin, and its one-shots must not move either)? Never
    raises."""
    try:
        from ..iron_proxy.pin import current
        from ..providers.hold import current_hold

        hold = current_hold()
        # A session on Auto delegated the choice: its hold holds nothing
        # (the router's ``_session_held`` says the same).
        return current() is not None or (hold is not None and hold.provider != "auto")
    except Exception:  # noqa: BLE001 — a reader never breaks a call
        return False


def _refusal_http(exc: Exception, provider: str = "", manager: Any = None) -> HTTPException | None:
    """A one-shot utility's answer to a provider's SAFETY REFUSAL (v1.378.0
    review), or None when *exc* is not one: 502 with the refusal's ONE plain
    sentence, worded as a task (``failure_words.plain_reason`` — the one-shot
    is a single request, so "change it, then run it again" is the way out),
    never the vendor's raw words ("stop_reason refusal"), never Retry. The
    caller raises it BEFORE the local-endpoint refusal (a refusal is an
    answer, not an outage) and never hands the request to another provider.
    Nothing reached the user (``partial`` False). Never raises."""
    try:
        from ..providers.adapters.base import refusal_of
        from ..providers.failure_words import plain_reason

        refused = refusal_of(exc)
        if refused is None:
            return None
        refused.partial = False
        if provider and not getattr(refused, "failed_provider", ""):
            refused.failed_provider = provider
        return HTTPException(status_code=502, detail=plain_reason(exc, manager=manager))
    except Exception:  # noqa: BLE001 — wording only
        return None


class ProviderFailedHTTP(HTTPException):
    """A one-shot's 502 when the model it asked could not answer (owner
    decision 6, v1.529.0): an ``HTTPException`` exactly as before (status
    502, a string ``detail``), carrying the provider's own text as
    ``technical`` so the app's handler answers ``{detail, technical}`` — the
    shape of the chat lane's 502 (``chat_turn.ChatTurnFailed``) and of
    ``failure_words.friendly_error``. A caller that catches
    ``HTTPException`` and reads ``.detail`` sees the plain sentence."""

    def __init__(self, detail: str, technical: str = "") -> None:
        super().__init__(status_code=502, detail=detail)
        self.technical = str(technical or "")

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {"detail": str(self.detail)}
        if self.technical:
            out["technical"] = self.technical
        return out


def _provider_failed_words(exc: Exception, manager: Any = None, provider: str = "") -> tuple[str, str]:
    """``(detail, technical)`` for a one-shot's provider failure that is not
    a rate limit: the run's plain words (``failure_words.run_failure_words``:
    a recognised failure's headline and fix, else "<Model> couldn't finish
    this task. Run it again. …"), naming the model by its plain name — the
    failure's own name for it, else *provider*, the one the one-shot asked
    (a call that failed came from a model, so it is never "Iron Jarvis's own
    fault"). The raw text is ``technical`` (masked, bounded). Ends with the
    D1 sentence when pay-per-use models were left out. Never raises."""
    from ..providers import failure_words as fw

    hint = " ".join(str(provider or "").split())
    if hint.lower() in ("auto", "mock"):
        hint = ""
    try:
        if hint and not fw.failure_facts(exc).provider:
            # The ``_refusal_http`` stamp: whose failure this is.
            exc.failed_provider = hint  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — a frozen exception keeps its own words
        pass
    try:
        reason, technical = fw.run_failure_words(exc, manager=manager, provider=hint)
    except Exception:  # noqa: BLE001 — wording only
        reason, technical = "", ""
    own_fault = f"{fw.GENERIC_TITLE_RUN}. {fw.GENERIC_FIX_RUN_OWN}"
    if not reason or reason.startswith(own_fault):
        # No name to give: still a MODEL's failure, and a one-shot has no run
        # page to open — "choose another model", never "open the run".
        rest = reason[len(own_fault):] if reason else fw._with_not_moved("", exc, manager)
        reason = f"{fw.GENERIC_TITLE_RUN}. {fw.GENERIC_FIX_RUN}" + (
            rest if rest.startswith(" ") or not rest else f" {rest}"
        )
    if not technical:
        try:
            technical = fw.technical_text(exc)
        except Exception:  # noqa: BLE001
            technical = ""
    if technical and technical.strip() == reason.strip():
        technical = ""
    return reason, technical


def _provider_error_http(exc: Exception, manager: Any = None, provider: str = "") -> HTTPException:
    """Map a provider failure to an honest, human-readable HTTP error.

    v1.424.0 (the owner's decision D1): a one-shot whose failover LEFT OUT
    pay-per-use models (its own pick was not one) ends with the one sentence
    that says so (``providers/billing.not_moved_for``) — byte-identical
    otherwise. ``manager`` names a fleet node by its label.

    Owner decision 6 (v1.529.0): a failure that is not a rate limit answers
    502 with plain words that NAME the model that could not answer
    (:func:`_provider_failed_words`; *provider* is the one the one-shot
    asked, used when the failure names none itself), never the provider's
    own text — that rides beside it as ``technical``
    (:class:`ProviderFailedHTTP`)."""
    refused = _refusal_http(exc, provider, manager)
    if refused is not None:
        return refused
    if _is_transient_provider_error(exc):
        from ..providers.billing import not_moved_for

        note = not_moved_for(exc, manager)
        tail = f" {note}" if note else ""
        return HTTPException(
            status_code=429,
            detail=(
                "the model is rate-limited right now — wait a minute and try "
                "again, or pick a different model for this terminal" + tail
            ),
        )
    detail, technical = _provider_failed_words(exc, manager, provider)
    return ProviderFailedHTTP(detail, technical)


#: The app-wide 400's plain lines (owner decision 6, v1.529.0), one per kind
#: of malformed input; :func:`_input_error_words` picks one.
INPUT_NOT_USABLE = "Iron Jarvis couldn't use what was sent. Check it and try again."
INPUT_NOT_FOUND = "Iron Jarvis couldn't find that. Check the name and try again."
_INPUT_NOT_READ = "Iron Jarvis couldn't read that {kind} text{where}. Check it and try again."


def _parser_where(exc: BaseException) -> str:
    """``" (line 2, column 18)"`` from a JSON or TOML parser's error, or ""."""
    import re as _re

    try:
        line, col = getattr(exc, "lineno", None), getattr(exc, "colno", None)
        if not (isinstance(line, int) and isinstance(col, int)):
            m = _re.search(r"line (\d+),? column (\d+)", str(getattr(exc, "msg", "") or exc))
            if m is None:
                return ""
            line, col = int(m.group(1)), int(m.group(2))
        return f" (line {line}, column {col})"
    except Exception:  # noqa: BLE001 — wording only
        return ""


def _input_error_words(exc: BaseException) -> str:
    """The one plain sentence the app-wide 400 answers for an input error
    that reached the app (owner decision 6, v1.529.0) — never the class
    name, never a parser's raw text:

    * a JSON or TOML decode error says which kind of text could not be read
      and where, when the parser says ("… that JSON text (line 2, column
      18) …");
    * a ``KeyError`` (its text is a quoted key) is :data:`INPUT_NOT_FOUND`;
    * a ``ValueError`` keeps a sentence the app's own code wrote for the
      user, else :data:`INPUT_NOT_USABLE`.

    One rule for all: ``core.failures.plain_failure``, which keeps only our
    own sentence (never a parser's or a key's) and logs the raw text,
    masked. Never raises."""
    import json as _json
    import tomllib as _tomllib

    from ..core.failures import plain_failure

    try:
        if isinstance(exc, _json.JSONDecodeError):
            what = _INPUT_NOT_READ.format(kind="JSON", where=_parser_where(exc))
        elif isinstance(exc, _tomllib.TOMLDecodeError):
            what = _INPUT_NOT_READ.format(kind="TOML", where=_parser_where(exc))
        elif isinstance(exc, KeyError):
            what = INPUT_NOT_FOUND
        else:
            what = INPUT_NOT_USABLE
        return plain_failure(what, exc)
    except Exception:  # noqa: BLE001 — the answer must never become the failure
        return INPUT_NOT_USABLE


def _graceful_stop() -> None:  # pragma: no cover — exercised via monkeypatch
    """Ask uvicorn to exit cleanly: SIGTERM -> lifespan shutdown -> exit 0.

    ``raise_signal`` triggers uvicorn's own signal handler (installed by
    ``uvicorn.run``) so open requests drain and the lifespan shutdown runs —
    the same path as Ctrl+C. Falls back to a hard exit if signaling fails.
    """
    import signal as _signal

    try:
        _signal.raise_signal(_signal.SIGTERM)
    except Exception:
        os._exit(0)


def _agent_type(name: str) -> AgentType:
    try:
        return AgentType(name)
    except ValueError:
        return AgentType.BUILDER


def _session_options(session) -> dict[str, Any]:
    """``Session.options_json`` decoded, or ``{}`` — never raises."""
    import json as _json

    try:
        raw = _json.loads(getattr(session, "options_json", "") or "{}")
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _shown_task(session) -> str:
    """H-3: ``goals.goal_list.shown_task_of`` (the one place that decides
    what a run's task shows the owner). Lazy import: this module is the
    factory and must not pull the goals package in at import time."""
    from ..goals.goal_list import shown_task_of

    return shown_task_of(session)


def _session_view(session, d=None) -> dict[str, Any]:
    """One session row. v1.227.0 (audit A4/A5): every row carries the job's
    ``outcome`` verdict; ``waiting_on`` (the ask a paused run is parked on) is
    filled when the caller passes the deps object, because the live pause
    lives in the approvals registry, not on the row. Additive — nothing that
    read the old shape changes."""
    waiting_on = None
    if d is not None:
        # Lazy: routes.sessions imports this module (import direction).
        from .routes.sessions import _waiting_on

        waiting_on = _waiting_on(d, session.id)
    return {
        "id": session.id,
        "outcome": getattr(session, "outcome", None) or None,
        # The intelligence plan, release 4: steps of the run's plan that were
        # done but could not be checked (``Session.unchecked_steps``; None
        # for none). The status badge reads it beside the verdict, so a row
        # served without it would read as a plain "Done".
        "unchecked_steps": int(getattr(session, "unchecked_steps", None) or 0) or None,
        "waiting_on": waiting_on,
        # v1.298.0: the TRUST posture, on every row every route serves
        # (routes/sessions._session_row used to add these alone).
        "trust": "low" if str(getattr(session, "trust", "") or "").lower() == "low" else "full",
        "trust_reason": (
            str(getattr(session, "trust_reason", "") or "")
            if str(getattr(session, "trust", "") or "").lower() == "low"
            else ""
        ),
        # v1.299.0: the per-session options a door set (skip_memory,
        # folder_rules); {} when none. Decoded here so no caller parses JSON.
        "options": _session_options(session),
        "tainted_at": (
            getattr(session, "tainted_at", None).isoformat()
            if getattr(session, "tainted_at", None) is not None
            else None
        ),
        "project_id": getattr(session, "project_id", None),
        # H-3: the task as the owner is shown it (``goal_list.shown_task``):
        # a goal's try in its goal's own words, never the list block its
        # model was given; every other run's task as it is.
        "task": _shown_task(session),
        # Where the session came from (v1.119.0): "schedule:<name>" for
        # schedule-fired runs, "self_dev", or None for user-started work.
        "origin": getattr(session, "origin", None),
        # The posture the run carries (v1.232.0, A7): "" = default.
        "approval_mode": getattr(session, "approval_mode", "") or "",
        "agent_type": session.agent_type.value,
        "provider": session.provider,
        "model": session.model,
        "status": session.status.value,
        "workspace_path": session.workspace_path,
        "summary": session.summary,
        "input_tokens": getattr(session, "input_tokens", 0),
        "output_tokens": getattr(session, "output_tokens", 0),
        "created_at": session.created_at.isoformat(),
        "finished_at": session.finished_at.isoformat() if session.finished_at else None,
        # v1.351.0 (G18), additive: the roster name the creating door resolved
        # (a custom agent's own name; None when no door named one — the run
        # then IS its ``agent_type``), and when a restart cut the run off
        # (the boot reconcile's tag; None otherwise), so a list can say so.
        "agent_name": " ".join(str(getattr(session, "agent_name", "") or "").split()) or None,
        "interrupted_at": (
            getattr(session, "interrupted_at", None).isoformat()
            if getattr(session, "interrupted_at", None) is not None
            else None
        ),
    }


def _blocks_for_models() -> str:
    """Idea 09 (09-a): what the workflow builder's model is told about the
    "If" and "For each" blocks — ``workflows/validate.BLOCKS_FOR_MODELS``."""
    from ..workflows.validate import BLOCKS_FOR_MODELS

    return BLOCKS_FOR_MODELS


def _extract_workflow_json(text: str) -> dict[str, Any]:
    """Pull the workflow JSON object out of a model reply.

    Read by ``core/jsonish.loads_object``, the ONE recovery parser for model
    output (a fenced block, prose around the object, braces inside step
    text, and the repairs models need: trailing commas, single quotes).
    Idea 09 (09-a review 4): this used to be a second, strict parser, so a
    local model's near-JSON reply holding a For each read as "no workflow".
    Raises :class:`ValueError` when nothing parseable is found (a truncated
    reply that never closes included) so callers surface the honest error
    path — never returns a partial/garbled object.
    """
    from ..core.jsonish import loads_object

    obj = loads_object(text or "")
    if obj is None:
        raise ValueError("no parseable workflow JSON object found")
    return obj


def _unique_workflow_name(store, base: str, explicit: bool) -> str:
    """Normalized, collision-safe workflow name.

    When the caller is REFINING a named workflow (``explicit``), the name is
    kept so :meth:`WorkflowStore.save` upserts the SAME row. Otherwise a
    GENERATED name that already exists is suffixed ``-2``/``-3``… so we never
    silently clobber a saved workflow (the ``generated-workflow`` fallback
    included).
    """
    import re as _re

    name = (
        _re.sub(r"[^a-zA-Z0-9_-]+", "-", str(base).strip().lower()).strip("-")
        or "workflow"
    )
    if explicit:
        return name
    if store.get(name) is None:
        return name
    n = 2
    while store.get(f"{name}-{n}") is not None:
        n += 1
    return f"{name}-{n}"


#: History-search backfill loop tuning. Module-level (and injectable) so the
#: loop is testable without a 60-second wait.
_FTS_INITIAL_DELAY = 60.0
_FTS_IDLE_DELAY = 3600.0
_FTS_BATCH = 200
#: Breath between chunks so a 50k-message history can't monopolise the loop.
_FTS_CHUNK_PAUSE = 0.05


def _backfill_index(platform) -> "Any | None":
    """The ``SearchIndex`` the BACKFILL LOOP writes through — the SHARED one,
    ``core.db.search_index(engine)`` (exposed as ``platform.search_index``),
    exactly like the ``history_search`` tool, ``GET /search/history``, the memory
    fabric, and all five write seams.

    HISTORY, because this was briefly the one exception and the reason matters.
    ``SearchIndex`` used to take its internal ``RLock`` on EVERY write, including
    the ones where it opens its own transaction — so the backfill's order was
    **index lock → SQLite writer**, while a write seam (already inside its own
    ``session_scope``) could be **SQLite writer → index lock**. On one shared
    instance that is an ABBA cycle broken only by SQLite's 30s ``busy_timeout``,
    and it was MEASURED at chat saves p50 33.0 s with 70% of the backfill's docs
    lost to "database is locked". The stopgap was to hand this loop a second
    instance on the same engine, which dodged the cycle by having no shared lock
    to invert — at the cost of the lock meaning nothing between the two writers.

    v1.142.0 fixed the cause instead (``search/index.py`` DECISION 4): the lock
    is now taken ONLY on the ``db=`` path, and a self-owned write opens its
    transaction with ``BEGIN IMMEDIATE`` so it holds SQLite's writer slot across
    its whole read-modify-write and holds no Python lock at all. Nothing can
    invert, and the index write is MORE atomic than the lock ever made it. Same
    bench after the fix: chat saves p50 **1.6 ms** / p95 **3.7 ms**, zero lost
    writes on either side, with the backfill hammering the SAME instance
    (``tests/test_search_index.py::test_a_backfill_sized_write_cannot_stall_a_chat_save``).

    So the loop is back on the shared instance, which is what makes the index's
    ``db=`` lock real again: two instances are two locks, i.e. no lock at all.
    """
    index = getattr(platform, "search_index", None)
    if index is None:
        return None
    try:
        index.available()  # warm the probe off the first chunk (usually already warm)
    except Exception:  # noqa: BLE001 — never let this cost the daemon a boot
        log.warning("history-search backfill index probe failed", exc_info=True)
    return index


def _optimize_sqlite(engine) -> None:
    """Run SQLite's ``PRAGMA optimize`` at shutdown (DC-P0-4).

    Best-effort and skipped for in-memory engines. Refreshes query-planner
    statistics right before WAL checkpoint + dispose so hot queries stay on
    optimal index plans across restarts.
    """
    if getattr(engine.url, "database", None) in (None, "", ":memory:"):
        return
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA busy_timeout=1000")
            conn.exec_driver_sql("PRAGMA optimize")
    except Exception:  # noqa: BLE001 — best-effort; shutdown never raises
        log.debug("sqlite optimize at shutdown skipped", exc_info=True)


def _checkpoint_wal(engine) -> None:
    """Fold the WAL back into the main file at shutdown (v1.226.0).

    Best-effort and skipped for in-memory engines. Without it a hard kill
    right after the drain leaves a -wal sidecar the next boot must replay, and
    a backup/copy taken in between misses every write still in the WAL."""
    if getattr(engine.url, "database", None) in (None, "", ":memory:"):
        return
    try:
        with engine.connect() as conn:
            # This runs ON the loop thread at lifespan exit: a worker still
            # writing must not hold exit for the pool's 30s busy_timeout
            # (Electron force-kills at 5s — the very thing F-B-3 targets).
            conn.exec_driver_sql("PRAGMA busy_timeout=1000")
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:  # noqa: BLE001 — best-effort; shutdown never raises
        log.debug("wal checkpoint at shutdown skipped", exc_info=True)


#: A full (generation 2) garbage collection longer than this is logged
#: (v1.333.0, D7). Every other pause is silent.
_GC_PAUSE_WARN_S = 0.1

#: Whether this process has already frozen its boot heap (see _freeze_boot_heap).
_GC_FROZEN = False


class _GcPauseWatch:
    """A ``gc.callbacks`` hook that logs one WARNING per full collection that
    paused the daemon longer than ``threshold_s`` (v1.333.0, D7).

    The daemon is one event loop: a 100 ms gen-2 collection is 100 ms in which
    no request, terminal or chat stream moved, and nothing measured it. Names
    and numbers only, never an object."""

    def __init__(self, threshold_s: float = _GC_PAUSE_WARN_S, clock=time.perf_counter) -> None:
        self.threshold_s = threshold_s
        self._clock = clock
        self._started: float | None = None

    def __call__(self, phase: str, info: dict) -> None:
        try:
            # An interpreter shutting down has closed the log's stream: a
            # collection there would print "--- Logging error ---" instead.
            if info.get("generation") != 2 or sys.is_finalizing():
                return
            if phase == "start":
                self._started = self._clock()
                return
            if phase != "stop" or self._started is None:
                return
            paused = self._clock() - self._started
            self._started = None
            if paused > self.threshold_s:
                log.warning(
                    "garbage collection paused the daemon for %d ms (full collection, %d objects freed)",
                    int(paused * 1000),
                    int(info.get("collected") or 0),
                )
        except Exception:  # noqa: BLE001 — a gc callback must never raise
            pass


def _freeze_boot_heap() -> "_GcPauseWatch | None":
    """Collect once and freeze what boot built, so later full collections skip
    it (v1.333.0, D7). Measured on a scratch boot: ~229k objects, a full
    collection 103 ms; after ``gc.freeze()`` almost nothing is left to walk.
    The freeze is once per process (one daemon per process; a test process
    builds many apps). The pause watch is installed unless one already is, and
    RETURNED so the lifespan takes it out again at shutdown
    (:func:`_remove_gc_watch`): left in place, a collection after the log's
    stream closed printed "I/O operation on closed file". Never raises."""
    global _GC_FROZEN
    import gc

    watch: _GcPauseWatch | None = None
    try:
        if not _GC_FROZEN:
            _GC_FROZEN = True
            # Two full passes before gc.freeze() so cyclic boot temporaries
            # with finalizers are collected rather than immortalized (v1.837.0).
            gc.collect()
            gc.collect()
            gc.freeze()
        if not any(isinstance(cb, _GcPauseWatch) for cb in gc.callbacks):
            watch = _GcPauseWatch()
            gc.callbacks.append(watch)
    except Exception:  # noqa: BLE001 — tuning must never break a boot
        log.debug("gc freeze at boot failed", exc_info=True)
    return watch


def _remove_gc_watch(watch: "_GcPauseWatch | None") -> None:
    """Take out the pause watch :func:`_freeze_boot_heap` installed. Never raises."""
    if watch is None:
        return
    import gc

    try:
        gc.callbacks.remove(watch)
    except ValueError:  # already gone
        pass


#: How often the event-log retention sweep runs after boot (v1.333.0, D12).
_EVENT_PRUNE_S = 24 * 3600.0

#: How often the Build terminals' history is written for after a restart
#: (v1.245.0; a module constant since v1.433.0 so a test can shorten it).
_TERMINAL_SNAPSHOT_S = 30.0


async def _event_prune_loop(platform, *, interval_s: float = _EVENT_PRUNE_S) -> None:
    """Apply ``event_retention_days`` once a day, not only at boot (v1.333.0).

    A daemon that stays up for weeks (the desktop app does) never pruned
    again, so the event table grew past its own retention setting. The setting
    is read on every pass (0 = keep forever); the delete runs off the loop."""
    from ..core.db import prune_events

    while True:
        await asyncio.sleep(interval_s)
        try:
            days = int(getattr(platform.config, "event_retention_days", 0) or 0)
            if days > 0:
                pruned = await asyncio.to_thread(prune_events, platform.engine, days)
                if pruned:
                    log.info(
                        "event-log retention: pruned %d event(s) older than %d days",
                        pruned, days,
                    )
            # v1.504.0 (north-star plan 4.2, D7): a cleared run's record is
            # kept 30 days in the trash, then removed (its files stay in the
            # trash: the media card's Delete for good never removes them).
            from ..maintenance import sweep_cleared_records

            gone = await asyncio.to_thread(sweep_cleared_records, platform.config.home)
            if gone:
                log.info("removed %d cleared run record(s) kept in the trash past 30 days", gone)
            # Release 8 of the intelligence plan: a long result kept whole
            # for its chat is removed 30 days after it was kept.
            from ..tools.kept_results import sweep as _sweep_kept

            old = await asyncio.to_thread(_sweep_kept, platform.config.home)
            if old:
                log.info("removed %d kept result(s) past 30 days", old)
            # The intelligence plan, release 5: the record of what Iron
            # Jarvis checked keeps 90 days (``checks/record.KEEP_DAYS``).
            from ..checks.record import prune as _prune_checks

            await asyncio.to_thread(_prune_checks, platform.engine)
            # Next leaps 34-a (D-34.1): a document's versions on the canvas
            # keep 30 days (its newest always stays).
            from ..documents.versions import sweep as _sweep_versions

            await asyncio.to_thread(_sweep_versions, platform.engine, platform.config.home)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a sweep must never kill the daemon
            # v1.433.0 (L2): WARNING, not DEBUG — a sweep that fails every day
            # lets the event table grow past its own retention setting, and a
            # DEBUG line is one nobody reads.
            log.warning("event-log retention sweep failed", exc_info=True)
        # DC-P0-3: prune finished ChatTurnRecord rows daily, not only at boot,
        # so long-running desktop daemons keep the table bounded.
        if getattr(platform, "engine", None) is not None:
            try:
                from .durable_turns import drop_old_records as _drop_old_turns

                dropped_turns = await asyncio.to_thread(_drop_old_turns, platform.engine)
                if dropped_turns:
                    log.info(
                        "removed %d finished chat turn record(s) past retention",
                        dropped_turns,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — logged; tomorrow's pass tries again
                log.warning("pruning old chat turn records failed", exc_info=True)
        # Next leaps 20-a (D-20.1): the things you asked for that Iron Jarvis
        # can't do yet are removed after 90 days (their group's count is
        # kept). Its own try, so the sweeps above failing never keeps them.
        try:
            from ..capability_search.misses import prune as _prune_misses

            removed = await asyncio.to_thread(_prune_misses, platform.engine)
            if removed:
                log.info("removed %d asked-for request(s) kept past 90 days", removed)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — logged; tomorrow's pass tries again
            log.warning("removing asked-for requests past 90 days failed", exc_info=True)


#: The most the start-up tidy of kept results is waited for (its thread
#: finishes by itself; nothing waits on it past this).
_KEPT_TIDY_WAIT_S = 120.0


#: Delay before running non-critical boot maintenance sweeps (S4) so cold
#: startup starts accepting requests immediately without lock/disk contention.
_BOOT_MAINTENANCE_DELAY_S = 2.0


async def _boot_maintenance_sweep(
    platform, orchestrator, *, delay_s: float | None = None
) -> None:
    """S4: offload non-critical boot maintenance sweeps (orphan worktrees,
    event-log retention, cleared run records past 30 days) off the lifespan
    critical path and off the event loop. Cancelled cleanly on shutdown."""
    delay = _BOOT_MAINTENANCE_DELAY_S if delay_s is None else float(delay_s)
    if delay > 0:
        await asyncio.sleep(delay)
    try:  # GC worktrees orphaned by a prior restart (failed/missing sessions)
        await asyncio.to_thread(orchestrator.prune_orphan_worktrees)
    except asyncio.CancelledError:
        raise
    except Exception:  # pragma: no cover - never block or kill the daemon
        log.debug("boot orphan-worktree prune skipped", exc_info=True)
    try:  # event-log retention sweep (config.event_retention_days > 0)
        days = int(getattr(platform.config, "event_retention_days", 0) or 0)
        if days > 0:
            from ..core.db import prune_events

            pruned = await asyncio.to_thread(prune_events, platform.engine, days)
            if pruned:
                # Surface it — the 90-day default means the first boot after an
                # upgrade from keep-forever prunes old trace history; don't do it
                # silently. Set event_retention_days=0 in config.toml to disable.
                log.warning(
                    "event-log retention: pruned %d event(s) older than %d days "
                    "(set event_retention_days=0 to keep forever)",
                    pruned, days,
                )
    except asyncio.CancelledError:
        raise
    except Exception:  # pragma: no cover - never block or kill the daemon
        log.debug("boot event-retention prune skipped", exc_info=True)
    try:  # v1.504.0 (plan 4.2, D7): cleared run records past 30 days
        from ..maintenance import sweep_cleared_records

        await asyncio.to_thread(sweep_cleared_records, platform.config.home)
    except asyncio.CancelledError:
        raise
    except Exception:  # pragma: no cover - never block or kill the daemon
        log.debug("boot cleared-records sweep skipped", exc_info=True)


async def _kept_results_boot_tidy(platform, *, boot_seq: int | None = None) -> int:
    """ONE pass at start-up over the kept results (``tools/kept_results``),
    off the event loop and off the start-up path. Returns how many were
    removed; never raises."""
    from ..tools.kept_results import sweep as _sweep_kept

    try:
        return int(await asyncio.wait_for(
            asyncio.to_thread(_sweep_kept, platform.config.home, boot=True, boot_seq=boot_seq),
            _KEPT_TIDY_WAIT_S,
        ))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a tidy-up never stops the daemon
        log.warning("the kept-results start-up tidy did not finish", exc_info=True)
        return 0


async def _turn_stamp_indexes_boot(platform) -> list[str]:
    """Next leaps 40-b: build the reply stamp's two indexes (``core.db.
    ensure_turn_stamp_indexes``) BESIDE start-up, on a worker thread: on an
    old install the first build reads the whole tool-call table, which
    ``init_db`` must never do. Waited for at most 120 s (the thread finishes
    by itself). Never raises."""
    from ..core.db import ensure_turn_stamp_indexes

    try:
        return list(await asyncio.wait_for(asyncio.to_thread(ensure_turn_stamp_indexes, platform.engine), 120.0))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a reply's changes are read without them
        log.warning("the reply-stamp indexes were not built at start-up", exc_info=True)
        return []


async def _sealed_rooms_boot_tidy(platform) -> int:
    """29-a: remove the sealed rooms this home left running (``sandbox/room.
    sweep``: only ``ij-room-<this home's tag>-…``), bounded. Never raises."""
    from ..sandbox.room import sweep

    try:
        return int(await asyncio.wait_for(asyncio.to_thread(sweep, platform.config.home), 120.0))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a tidy-up never stops the daemon
        log.warning("the sealed rooms' start-up tidy did not finish", exc_info=True)
        return 0


async def _offer_claims_boot_tidy(platform) -> int:
    """19-b: clear every Rehearse claim left on an offer (``scheduling/
    offers.clear_claims``), off the loop. Never raises."""
    from ..scheduling.offers import clear_claims

    try:
        return int(await asyncio.to_thread(clear_claims, platform.engine))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - a tidy-up never stops the daemon
        log.warning("the schedule offers' start-up tidy did not finish", exc_info=True)
        return 0


async def _ocr_cache_boot_seed(platform) -> bool:
    """MD-P1-5: register ``<home>/ocr`` in ``documents.ocr`` once at daemon boot
    (off the event loop, non-blocking) ONLY when cached ``*.json`` transcripts
    already exist, so cached OCR survives restarts without paying sha256
    hashing on installs that have never cached OCR. Never raises."""
    from ..documents.ocr import seed_cache_root

    try:
        return bool(await asyncio.to_thread(seed_cache_root, platform.config.home))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — seeding OCR cache never stops boot
        log.debug("OCR cache boot seed skipped", exc_info=True)
        return False


async def _tool_failure_pass(platform, tick=None) -> list[dict]:
    """ONE daily read of tool failures (v1.507.0, north-star plan 7.2): the
    improvement engine's ``sweep`` (a tool that failed repeatedly in the last
    week leaves ONE suggestion in Improvements), off the event loop, its
    health reported as ``tool_failures`` through ``tick`` (the lifespan's
    ``_tick``). Returns the clusters it found; never raises (a failed pass is
    reported, never fatal)."""
    improvement = getattr(platform, "improvement", None)
    if improvement is None:
        return []
    try:
        # 17-a: the night review runs this scan; a day it covered is left
        # alone here (the scan would only find the same week again).
        engine = getattr(platform, "engine", None)
        if engine is not None:
            from ..improve.night_review import reviewed_within

            if await asyncio.to_thread(reviewed_within, engine, hours=24):
                if tick is not None:
                    tick("tool_failures", True)
                return []
        out = await asyncio.to_thread(improvement.sweep)
        found = list((out or {}).get("tool_failure_proposals") or [])
        if found:
            log.info("tool failures: %d tool(s) failed repeatedly this week", len(found))
        if tick is not None:
            tick("tool_failures", True)
        return found
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a pass must never kill the daemon
        log.warning("tool-failure pass failed", exc_info=True)
        if tick is not None:
            tick("tool_failures", False, exc)
        return []


async def _change_results_pass(platform, _tick=None) -> "dict | None":
    """ONE daily measure of the results of the changes the owner accepted
    (18-a, ``improve/results.refresh``: no model, the records only, its own
    table), off the event loop, its health reported as ``change_results``
    through ``_tick`` (the lifespan's, so the background-names scan sees
    the name; ``lib/loopWords.ts`` words it). A day a count that read every
    record already covered (the night review's pass) is left alone (None);
    one whose count could NOT read a record is counted again here, and the
    health row names what is still unreadable (never green over it). Never
    raises."""
    engine = getattr(platform, "engine", None)
    if engine is None:
        return None

    def _say(ok: bool, exc: "BaseException | None" = None) -> None:
        if _tick is not None:
            if ok:
                _tick("change_results", True)
            else:
                _tick("change_results", False, exc)

    try:
        from ..improve import results as _results

        if await asyncio.to_thread(_results.refreshed_within, engine, hours=24):
            _say(True)
            return None
        got = await asyncio.to_thread(_results.refresh, engine)
        if got.get("unreadable"):
            # Named, never shown as "no results": the health row says which.
            _say(False, RuntimeError("could not be read: " + ", ".join(str(k) for k in got["unreadable"])))
        else:
            _say(True)
        return got
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a pass must never kill the daemon
        log.warning("change-results pass failed", exc_info=True)
        _say(False, exc)
        return None


#: How often the daemon reclaims idle REPL namespaces (v1.333.0, D3).
_REPL_SWEEP_S = 60.0


async def _repl_sweep_loop(repl, *, interval_s: float = _REPL_SWEEP_S) -> None:
    """Dispose REPL namespaces idle past their TTL, once a minute (v1.333.0).

    Every ``repl`` namespace is a child process. ``ReplRegistry.sweep`` had no
    caller: an idle child was reclaimed only when a 17th namespace was asked
    for, so the 15-minute TTL never applied and a chat's interpreter lived as
    long as the daemon. The sweep itself is cheap (a dict scan; a dispose hops
    off the loop to kill). Never lets a failure kill the daemon."""
    failing = False
    while True:
        await asyncio.sleep(interval_s)
        try:
            gone = await repl.sweep()
            failing = False
            if gone:
                log.info("reclaimed %d idle python session(s)", len(gone))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a sweep must never kill the daemon
            # v1.433.0 (L2): WARNING — a sweep that keeps failing leaves idle
            # Python processes running for as long as Iron Jarvis does. Once
            # per run of failures (review): every minute would flood the log
            # and push real problems out of GET /diagnostics/errors.
            if not failing:
                log.warning("repl idle sweep failed", exc_info=True)
            else:
                log.debug("repl idle sweep still failing", exc_info=True)
            failing = True


async def _fts_backfill_loop(
    index,
    loop_health: "dict[str, dict[str, Any]]",
    *,
    initial_delay: float = _FTS_INITIAL_DELAY,
    idle_delay: float = _FTS_IDLE_DELAY,
    batch: int = _FTS_BATCH,
    pause: float = _FTS_CHUNK_PAUSE,
) -> None:
    """Index the history that existed BEFORE history search shipped.

    Live sync (Pair S2) only ever sees writes from now on; without this loop a
    user's first search of a two-year-old install would find their newest thread
    and nothing else. Shape mirrors ``_auto_backup_loop``: sleep first (never
    compete with boot), do the work in ``asyncio.to_thread`` (``backfill`` is
    synchronous SQLite), never let one failure kill the daemon, re-raise
    ``CancelledError`` so shutdown is clean.

    Chunked and resumable: each pass feeds the previous pass's keyset cursor
    back in until ``done``, then the loop IDLES for ``idle_delay`` and re-checks
    from ``cursor=None``. The re-check is cheap because ``backfill`` skips
    already-indexed threads, and it is what makes the POISON-CHUNK path safe: a
    chunk that fails PARKS itself (``done: True, error: True``) instead of
    hot-looping, and the hourly restart-from-scratch is the retry — a chunk that
    fails forever costs one bounded pass an hour, not a spinning core.

    ``loop_health["fts_backfill"]`` (surfaced at ``GET /diagnostics`` as
    ``background_loops``) carries ``ok`` / ``done`` / cumulative ``indexed`` /
    ``scanned`` plus timestamps, so a stuck or parked backfill is VISIBLE
    instead of buried in the log.

    ``ok`` is per-SWEEP, not per-pass, and that distinction is the whole value
    of the field. ``backfill`` reports a failed PHASE by skipping to the next
    one (``error: True``) and then finishes the remaining phases normally — so a
    per-pass ``ok`` would be overwritten by the very next pass, and a run that
    silently gave up on every chat thread after a bad page would report
    ``ok: True`` at ``/diagnostics`` while the user's chat history was missing
    from search. The flag therefore latches for the sweep and clears only when
    the next sweep starts, which is exactly the window a human reading
    ``/diagnostics`` is asking about.
    """
    from ..core.ids import utcnow

    if index is None:  # pragma: no cover — always built by build_platform
        return
    await asyncio.sleep(initial_delay)
    cursor: "str | None" = None
    indexed_total = 0
    scanned_total = 0
    sweep_error: "str | None" = None
    while True:
        try:
            result = await asyncio.to_thread(index.backfill, batch, cursor)
            indexed_total += int(result.get("indexed") or 0)
            scanned_total += int(result.get("scanned") or 0)
            done = bool(result.get("done"))
            cursor = result.get("cursor")
            if result.get("error"):
                sweep_error = "backfill chunk failed; retrying next sweep"
            health: dict[str, Any] = {
                "ok": sweep_error is None,
                "done": done,
                "indexed": indexed_total,
                "scanned": scanned_total,
                "last_pass_at": utcnow().isoformat(),
            }
            if sweep_error:
                health["last_error"] = sweep_error
            else:
                health["last_success_at"] = health["last_pass_at"]
            loop_health["fts_backfill"] = health
            if done:
                if indexed_total:
                    log.info("history-search backfill indexed %d doc(s)", indexed_total)
                # Idle, then re-check from the top for anything still unindexed
                # (a parked chunk, or history written while the index was off).
                # The health dict just published KEEPS the sweep's verdict for
                # the whole idle window; only the NEXT sweep starts clean.
                cursor = None
                sweep_error = None
                await asyncio.sleep(idle_delay)
            else:
                await asyncio.sleep(pause)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — never kill the daemon
            log.exception("history-search backfill pass failed")
            loop_health["fts_backfill"] = {
                "ok": False,
                "done": False,
                "indexed": indexed_total,
                "scanned": scanned_total,
                "last_error": f"{type(exc).__name__}: {exc}"[:300],
                "at": utcnow().isoformat(),
            }
            cursor = None
            await asyncio.sleep(idle_delay)



def _route_reader_for(platform):
    """The fleet sampler's routing-table reader (v1.365.2): ``read_routes``
    with the node's own API key from the vault (``FleetNode.api_key_name`` —
    the custom slot's is ``custom_api_key``). Runs in the sampler's worker
    thread. A vault that cannot answer means no key, never a crash.

    The gateway-key fix: the headers come from THE one helper
    (``FleetRegistry.headers_for`` → ``fleet/endpoint_auth``), not a second
    copy of the vault read."""
    from ..fleet.upstreams import read_routes

    def reader(node):
        headers: dict = {}
        try:
            headers = dict(platform.fleet.headers_for(node) or {})
        except Exception:  # noqa: BLE001 — read without a key
            headers = {}
        return read_routes(node, headers=headers)

    return reader

class _NobodysArms(dict):
    """``_live_rearm`` (next leaps 11-a, fourth review): a callable stored
    here is wrapped so it runs as nobody's work, whoever calls it."""

    def __setitem__(self, key: str, value: Any) -> None:
        if callable(value):
            import functools

            from ..phone.context import as_nobodys_work

            fn = value

            @functools.wraps(fn)
            def _arm(*args: Any, **kwargs: Any) -> Any:
                return as_nobodys_work(fn, *args, **kwargs)

            value = _arm
        super().__setitem__(key, value)


def create_app(project_root: str | None = None) -> FastAPI:
    # BOOT BREAKDOWN (v1.250.0, S-01 — see _boot_line). `_boot` spans THIS
    # function as well as the lifespan, because the gap the review blamed
    # ("State home" -> "Started server process") is create_app, not the
    # lifespan: uvicorn prints "Started server process" BEFORE it runs the
    # lifespan at all, so timing only the rehydrate steps would measure
    # everything except the suspect. Handed to `d` BY REFERENCE, so
    # /diagnostics reports the boot that actually ran.
    _boot: dict[str, Any] = {"total_ms": None, "at": None, "steps_ms": {}}
    _boot_t0 = time.perf_counter()

    def _boot_step(name: str, started: float) -> None:
        """Record one phase's elapsed ms. Never raises, never reorders
        anything: every caller records AFTER the work, from a `finally`."""
        try:
            _boot["steps_ms"][name] = int((time.perf_counter() - started) * 1000)
        except Exception:  # noqa: BLE001 — bookkeeping never breaks a boot
            pass

    # Headless mode: no human can answer an "ask", so wire a resolver that
    # auto-approves only low-risk orchestration (delegate) and keeps dangerous
    # tools (shell) fail-closed. This is what lets supervised sessions delegate.
    _t = time.perf_counter()
    try:
        # `defer_mcp` (v1.311.0): the daemon is the ONE caller with a lifespan,
        # so it is the one that may take the pack handshakes off the boot path
        # (`platform.start_deferred_mcp`, called first thing in lifespan).
        platform = build_platform(
            project_root or os.getcwd(),
            ask_resolver=headless_ask_resolver(),
            defer_mcp=True,
        )
    finally:
        # A build that RAISES still reports how long it spent: the phase that
        # dies is exactly the one worth having a number for.
        _boot_step("platform", _t)
    # Opt-in git-native sessions (run→review→approve over HTTP) via env/--git-native.
    if _env_truthy("IRONJARVIS_GIT_NATIVE"):
        platform.config.git_native = True
    orchestrator = Orchestrator(platform)
    # Task-kind schedules (v1.119.0) fire real agent sessions: the scheduler's
    # dispatcher lives in build_platform, so hand it the orchestrator here.
    platform.orchestrator = orchestrator
    # Goal contracts (v1.208.0): the engine shares THIS orchestrator so goal
    # iterations ride the same session machinery as everything else.
    platform.goal_engine._orch = orchestrator
    # Health of the background loops (auto-backup/autonomy/sentinel/inbound), so a
    # silent failure (e.g. backups failing) is visible in /diagnostics, not just
    # buried in the log. Keyed by loop name.
    loop_health: dict[str, dict[str, Any]] = {}

    def _tick(name: str, ok: bool, err: BaseException | None = None) -> None:
        """v1.226.0: ONE line per loop pass. Before this only auto_backup and
        fts_backfill reported; the other eight loops (autonomy, sentinels,
        calendar, inbound, lesson compaction, slack socket, fleet arm, the
        scheduler start) logged and vanished — a loop that failed every pass
        for a week was invisible on /diagnostics."""
        from ..core.ids import utcnow

        # Never raises: this runs inside every loop's except branch, so an
        # exception whose __str__ itself raises would escape it and kill the
        # loop this helper exists to keep visible.
        try:
            now = utcnow().isoformat()
            if ok:
                loop_health[name] = {"ok": True, "last_success_at": now}
                return
            try:
                detail = f"{type(err).__name__}: {err}" if err is not None else "failed"
            except Exception:  # noqa: BLE001 — __str__ raised; keep the type
                detail = f"{type(err).__name__}: <unprintable>"
            # v1.355.0 integrate (lane 5C note 2): `since` keeps the START of
            # the failing run while `at` moves with every failure. A loop that
            # retries every few minutes (a revoked Slack token backs off to
            # 300 s) never had an `at` older than the bell's 5-minute bar, so
            # its row almost never showed; the bell reads `since` first.
            prev = loop_health.get(name)
            since = now
            if isinstance(prev, dict) and prev.get("ok") is False:
                since = str(prev.get("since") or prev.get("at") or now)
            loop_health[name] = {"ok": False, "last_error": detail[:300], "at": now, "since": since}
        except Exception:  # noqa: BLE001 — health bookkeeping never kills a loop
            loop_health[name] = {"ok": bool(ok), "last_error": "unrecordable"}

    # Wire the executor into the Motivation Layer so an auto-approved (or
    # human-approved) proposal can become a real session. The engine is safe
    # with this unset; setting it does NOT enable autonomy (that's config-gated).
    if platform.intent is not None:
        platform.intent.orchestrator = orchestrator
    # Two-way comm: the inbound poller. Constructed always (cheap), but it only
    # does anything when a channel has inbound_enabled + credentials; the loop
    # below is created ONLY when poller.enabled() — off-by-default, no network.
    # Reflex Loop / Ambient Operator: the router turns an inbound signal (webhook
    # or comm) into a workflow / remote-agent / session run; the interpreter is
    # the phone command grammar. ``spawn_bg`` is set once it's defined below (the
    # router only needs it at fire time, never at construction).
    from ..reflex import CommandInterpreter, ReflexRouter
    from ..reflex.router import summarize_fires as _summarize_fires

    reflex_router = ReflexRouter(platform, orchestrator, spawn_bg=None)
    command_interpreter = CommandInterpreter(platform, orchestrator, reflex_router)

    from ..comm import InboundPoller
    from ..comm.threads import CommThreadStore
    from .chat_turn import run_chat_turn

    # FULL CHAT over comm (v1.136.0): the store that owns daemon-side chat
    # threads (identity → thread, atomic appends, chat.thread_updated), plus
    # the injected turn service — a chat-enabled destination runs the SAME
    # engine as POST /chat. ``personas`` is assigned below once the builtin
    # defaults dict exists (it is defined later in this factory).
    comm_thread_store = CommThreadStore(platform.engine, event_bus=platform.event_bus)

    # PENDING PROMPTS (v1.137.0): parked workflow runs become answerable from
    # the phone. The store is durable rows; ``answer_run`` (the atomic-claim
    # answer path, same semantics as POST /workflows/runs/{id}/answer) is
    # attached below once ``_spawn_bg`` exists.
    from ..comm.prompts import PendingPromptStore, handle_workflow_waiting

    pending_prompt_store = PendingPromptStore(platform.engine)
    # 10-c: the one door that sends a file to the phone asks a Local only
    # run's question through the same store and phone chats as the poller.
    platform.prompt_store = pending_prompt_store
    platform.comm_thread_store = comm_thread_store

    inbound_poller = InboundPoller(
        platform.notifier,
        orchestrator,
        platform.engine,
        event_bus=platform.event_bus,
        command_interpreter=command_interpreter,
        reflex_router=reflex_router,
        thread_store=comm_thread_store,
        chat_turn=run_chat_turn,
        platform=platform,
        prompt_store=pending_prompt_store,
    )

    def _on_workflow_waiting(event: Any) -> None:
        """workflow.waiting → register answerable prompts on every chat-enabled
        identity's thread (+ send them the question). A sync bus handler (runs
        off the loop via to_thread); the body is fully guarded in comm/prompts."""
        handle_workflow_waiting(
            event,
            store=pending_prompt_store,
            notifier=platform.notifier,
            thread_store=comm_thread_store,
        )

    platform.event_bus.add_handler(_on_workflow_waiting)

    def _on_work_notice(event: Any) -> None:
        """Next leaps 03-b (D-03.2): a NEW suggestion about the owner's work
        goes to their two-way destinations ONCE, answered with a number, only
        once ``notice_to_destination`` is on (never Local only, never a
        client's folder). A sync bus handler (off the loop); fully guarded in
        ``motivation/notice_phone.deliver``."""
        if getattr(event, "type", "") != "autonomy.proposed":
            return
        from ..motivation.notice_phone import deliver as _deliver_notice

        _deliver_notice(
            event, platform=platform, store=pending_prompt_store, notifier=platform.notifier,
            thread_store=comm_thread_store,
        )

    platform.event_bus.add_handler(_on_work_notice)

    def _on_phone_code(event: Any) -> None:
        """Next leaps 12-a: a phone task's start and its ending, read from
        its record, to the phone chat that pressed Start (a sync bus handler,
        off the loop; fully guarded in ``harness/phone_code.deliver``)."""
        from ..harness.phone_code import EVENT as _PHONE_CODE_EVENT
        from ..harness.phone_code import deliver as _deliver_phone_code

        if getattr(event, "type", "") != _PHONE_CODE_EVENT:
            return
        from ..harness.peer_code import ending_rung as _peer_ending_rung

        # Next leaps 12-c: a task a paired computer started sends its ending
        # home (its own tracked try, the kept answer's ladder); any other
        # task is not its business.
        if _peer_ending_rung(event, platform):
            return
        _deliver_phone_code(
            event, notifier=platform.notifier, thread_store=comm_thread_store,
            engine=platform.engine, config=platform.config,
        )

    platform.event_bus.add_handler(_on_phone_code)

    def _on_emergency_stop_others(event: Any) -> None:
        """H-33: Emergency stop turned ON by a door other than the Autonomy
        page's press (the Settings row, Ctrl K, chat: each writes through the
        ConfigWriter, which publishes ONE ``config.changed``) sends each paired
        computer that holds coding work this computer sent the phone's own
        stop (``harness/peer_code.stop_sent_work_from``): marked here, on this
        worker thread, and asked on the daemon's loop. Turned OFF by such a
        door, what the last turn-on's stops came to is forgotten
        (``forget_stop_answers``), unless it is on again by then. The press's
        own writes (actor "autonomy_page") are its route's, both ways, as the
        platform's ``_emergency_stop_watch`` leaves them. Never raises."""
        try:
            from ..core.events import EventType as _ET

            if getattr(event, "type", "") != _ET.CONFIG_CHANGED:
                return
            payload = getattr(event, "payload", None) or {}
            if "autonomy_kill_switch" not in (payload.get("keys") or []):
                return
            if payload.get("actor") == "autonomy_page":
                return
            from ..agents.orchestrator import emergency_stop_on
            from ..harness.peer_code import forget_stop_answers, stop_sent_work_from

            if emergency_stop_on(platform.config):
                stop_sent_work_from(platform, _live_rearm.get("loop"))
            else:
                forget_stop_answers(platform.engine, still_off=lambda: not emergency_stop_on(platform.config))
        except Exception:  # noqa: BLE001 — the bus must survive any handler
            log.warning("Emergency stop could not reach the other computers", exc_info=True)

    platform.event_bus.add_handler(_on_emergency_stop_others)

    # CX-05 "inbound everything": the calendar trigger poller. Cheap to build (no
    # network); OFF unless calendar_trigger_enabled AND a secret ICS URL is stored
    # (its .enabled() gates loop creation, exactly like inbound_poller). Fires
    # `calendar` reflex rules for events coming due through the same gated path.
    from ..triggers import CalendarPoller

    calendar_poller = CalendarPoller(platform, reflex_router, platform.engine)
    # LOCAL FLEET telemetry sampler. Hybrid cadence: a slow background pass so
    # history exists the moment the page opens, speeding up while someone is
    # actually watching (GET /fleet touches the lease). Constructed here but NOT
    # started until lifespan — a bare create_app() in tests must never poll.
    from ..fleet.sampler import FleetSampler

    fleet_sampler = FleetSampler(
        platform.fleet,
        interval_idle=float(max(5, getattr(platform.config, "fleet_sampling_seconds", 30))),
        # v1.229.0: the loop reports its OWN cycles — ok after one that ran,
        # failed with the exception after one that raised. Arming is not health.
        on_tick=lambda ok, exc: _tick("fleet", ok, exc),
        # v1.362.0: each model proxy's routing table, so a name it sends to
        # the cloud is not called local (fleet/upstreams.py). v1.365.2: with
        # the node's own saved key, so a proxy behind a master key is read too.
        route_reader=_route_reader_for(platform),
    )
    # v1.395.0 (the long-jobs plan's Phase 6): the model team's router reads
    # a local box's LOAD (requests waiting) off the sampler's last pass — a
    # cached read (``agents/model_team.local_box``); it never starts a probe.
    try:
        platform.fleet_sampler = fleet_sampler
    except Exception:  # noqa: BLE001 — no load reading: every box reads "ok"
        pass

    # LIVE re-arm bridge: lifespan drops its event loop + the autonomy/sentinel
    # arm functions in here so put_settings (which runs in a threadpool) can
    # re-arm the background loops the moment a toggle changes — no restart.
    # Next leaps 11-a (fourth review): every arm function kept here runs as
    # nobody's work (``phone/context.as_nobodys_work``): a loop it starts
    # from inside a settings change made on the PC (or the phone) must not
    # carry that request's mark into all the work it later runs.
    _live_rearm: dict[str, Any] = _NobodysArms()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # A START THAT DOES NOT FINISH SAYS WHERE (v1.400.4): twice on
        # 2026-10-27 the first start after an update hung in here with nothing
        # in the log. The watch reports the step and where the boot thread is
        # waiting at 30/60/120 s, and stops at the boot summary below.
        from .boot_watch import BootWatch

        _boot_watch = BootWatch().start()
        _boot_watch.step("mcp")
        # MCP PACKS LOAD IN THE BACKGROUND (v1.311.0, finding
        # boot-blocked-by-mcp-and-pane-respawn). Started FIRST so the
        # handshakes overlap the rest of boot instead of preceding it; the
        # packs read "starting" on /diagnostics and the Tools row until they
        # answer, then register ON THIS LOOP (`finish_deferred_mcp`), get the
        # quarantine pass, the boot breakdown gains `platform.mcp`, and
        # `mcp.loaded` goes out. `_mcp_ready` lets work that fires right
        # after boot (the assignment dispatcher below) wait a BOUNDED time
        # for the packs instead of building a loadout that lacks them.
        _mcp_ready = asyncio.Event()
        # The same event is what a chat turn or an agent run waits on (bounded,
        # `mcp.tools.wait_for_starting_packs`) before it arms its tools.
        platform.mcp_ready = _mcp_ready
        _tm = time.perf_counter()
        # The handshakes start NOW, on their own thread — not when the loop
        # first gets round to a task (the rehydrate steps below run without
        # yielding), so they overlap the whole rest of the lifespan.
        _mcp_started = start_deferred_mcp(platform)

        async def _load_mcp_after_boot() -> None:
            summary: dict[str, Any] = {"packs": [], "tools": 0}
            try:
                summary = await finish_deferred_mcp(platform, _mcp_started)
            finally:
                # Recorded in the same synchronous step as the registration
                # (no await in between), so no request can see the tools
                # without the number.
                _boot_step("platform.mcp", _tm)
                _mcp_ready.set()
            try:
                summary["ms"] = _boot["steps_ms"].get("platform.mcp")
                log.info(
                    "MCP packs loaded in %.2f s: %s",
                    (summary.get("ms") or 0) / 1000,
                    ", ".join(
                        f"{p['name']} {p['state']} ({p['tools_loaded']})"
                        for p in summary.get("packs") or []
                    )
                    or "none",
                )
                await platform.event_bus.publish(EventType.MCP_LOADED, summary)
            except Exception:  # noqa: BLE001 — the report never breaks the daemon
                log.debug("mcp.loaded report failed", exc_info=True)
            # v1.577.0 (`mcp/resilience`): a pack whose start failed is tried
            # again in the background (10 s, 30 s, 90 s, 5 min), silently;
            # cancelled with this task at shutdown.
            try:
                from ..mcp.resilience import failed_after_boot, retry_failed_packs

                _again = failed_after_boot(summary)
                if _again:
                    await retry_failed_packs(platform, _again)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.debug("retrying the packs that did not start failed", exc_info=True)

        _mcp_task: asyncio.Task | None = None
        if _mcp_started is not None:
            _mcp_task = asyncio.create_task(_load_mcp_after_boot())
        else:
            _mcp_ready.set()

        _t = time.perf_counter()
        _boot_watch.step("scheduler")
        try:  # start the cron scheduler when the daemon boots
            platform.scheduler.start()
            _tick("scheduler", True)
        except Exception as exc:  # noqa: BLE001 — never block boot (v1.226.0: but SAY so)
            log.exception("scheduler failed to start — schedules will not fire")
            _tick("scheduler", False, exc)
        finally:
            _boot_step("scheduler", _t)
        # Restart survival. Each step is INDEPENDENT: a failure in one (e.g. a
        # review rehydrate tripping on a bad worktree) must NOT skip the others —
        # previously a single try-block meant a session/review failure silently
        # left every inbound webhook un-armed until the next restart, with no
        # signal. Record each in loop_health so a silent skip is visible in
        # /diagnostics.
        def _rehydrate_step(name, fn, off_loop_s: float | None = None):
            # v1.250.0 (S-01): timed in a `finally` so a step that FAILS still
            # gets a number — the breakdown must not go quiet exactly when
            # something is wrong. Order and failure behaviour are unchanged.
            # Third plan G23 (CS9): with *off_loop_s* the step runs on a
            # worker thread and this returns the awaitable
            # (:func:`_rehydrate_step_off_loop`), so the caller awaits it.
            if off_loop_s is not None:
                return _rehydrate_step_off_loop(name, fn, off_loop_s)
            _t = time.perf_counter()
            _boot_watch.step(name)
            try:
                fn()
                _tick(name, True)
            except Exception as exc:  # noqa: BLE001 - never block boot
                # v1.229.0: ONE failure key. This wrote `error` while _tick
                # wrote `last_error`, and the dashboard read only `error` —
                # so a failing background loop rendered with no reason at
                # all. Routed through _tick (`last_error` + `at`); `error`
                # stays as an alias for one release.
                _tick(name, False, exc)
                loop_health[name]["error"] = loop_health[name].get("last_error", "failed")
                log.exception("boot rehydration step %s failed", name)
            finally:
                _boot_step(name, _t)

        async def _rehydrate_step_off_loop(name, fn, timeout_s: float) -> bool:
            """Third plan G23 (CS9): ``_rehydrate_step(..., off_loop_s=)`` for a step that
            reads the database at size — run on a worker thread, bounded by
            *timeout_s*, with the same health line and timing. True when it
            finished (failed or not); False when it was still running at the
            bound (it goes on in its thread). Never raises but a cancel."""
            _t = time.perf_counter()
            _boot_watch.step(name)
            try:
                await asyncio.wait_for(asyncio.to_thread(fn), timeout=timeout_s)
                _tick(name, True)
                return True
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError as exc:
                _tick(name, False, exc)
                loop_health[name]["error"] = loop_health[name].get("last_error", "failed")
                log.warning("boot step %s still running after %.0f s; the start goes on",
                            name, timeout_s)
                return False
            except Exception as exc:  # noqa: BLE001 - never block boot
                _tick(name, False, exc)
                loop_health[name]["error"] = loop_health[name].get("last_error", "failed")
                log.exception("boot rehydration step %s failed", name)
                return True
            finally:
                _boot_step(name, _t)

        # v1.250.0 (S-01): warm the OpenCode allowlist FIRST, before any other
        # boot step. `available("opencode-cli")` resolves it through
        # `_opencode_allowed`, which SHELLS OUT to `opencode models` — measured
        # 1,647 ms cold on this machine — and the first caller is the first
        # `GET /health`, which is the desktop's own startup gate. Started here
        # it overlaps the rest of boot instead of being paid serially after it
        # (measured on the frozen build: startup-complete -> first healthy
        # /health was 1.96 s before this warm existed). Fire-and-forget on a
        # thread; a failure caches "none allowed" exactly as the lazy path
        # would, and `refresh_opencode()` still re-resolves when the user saves
        # the setting.
        _rehydrate_step("warm_opencode", platform.providers.warm_opencode)
        # v1.291.0 (io-03): stamped BEFORE the reconcile so the poller can
        # tell the rows THIS boot marked from ones an older boot did.
        from ..core.ids import utcnow as _utcnow

        _boot_started_at = _utcnow()

        # v1.335.0: a tool call the last process died during has an intent row
        # and no ledger row. Recorded first, so the session reconcile (and a
        # resumed run) reads a ledger that already says what was cut off.
        def _reconcile_tool_calls() -> None:
            from ..tools.registry import reconcile_interrupted_tool_calls

            n = reconcile_interrupted_tool_calls(platform.engine)
            if n:
                log.info("recorded %d tool call(s) a restart or crash cut off", n)

        _rehydrate_step("reconcile_tool_calls", _reconcile_tool_calls)

        # v1.806.0: Idempotent off-loop check/reload of <home>/custom-tools/
        # (mtime-cached, fail-safe on malformed user scripts, never blocks boot).
        def _reload_custom_scripts() -> None:
            from ..kits.script_tools import reload_custom_script_tools

            reload_custom_script_tools(platform)

        await _rehydrate_step(
            "custom_script_tools", _reload_custom_scripts, off_loop_s=10.0
        )

        # Next leaps 21-c: which version of Iron Jarvis runs from now (one
        # small row when it is another than the last one noted), so a kept
        # fix is counted from the first start of a version that holds it.
        # Off the loop and bounded; a failure only leaves a fix waiting.
        def _note_version() -> None:
            from ..core.self_dev import app_version
            from ..improve.fix_proof import note_version
            from ..kits.housekeeping import post_update_check_if_changed

            ver = app_version()
            note_version(platform.engine, ver)
            post_update_check_if_changed(platform, ver)

        try:
            await asyncio.wait_for(asyncio.to_thread(_note_version), timeout=10.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never blocks the start
            log.warning("the running version could not be noted", exc_info=True)

        # v1.336.0: a daemon-owned chat turn still "running" on disk was cut
        # off with the process; its log now ends saying so, so a reopened
        # window shows what it had written and offers Retry.
        def _reconcile_chat_turns() -> None:
            from .durable_turns import reconcile_interrupted_turns

            n = reconcile_interrupted_turns(platform.engine)
            if n:
                log.info("kept %d chat answer(s) a restart or crash cut off", n)
            # v1.367.0 (IJ harness Phase 4): a Build session's transcript is
            # written by the daemon, so a turn the crash cut off gets its
            # (interrupted) reply line now — AFTER the records are marked.
            from ..harness.sessions import reconcile_interrupted_turns as _build_reconcile

            m = _build_reconcile(platform.engine)
            if m:
                log.info("kept %d Build session answer(s) a restart or crash cut off", m)

        # Third plan G23 (CS9): the passes over the stored turn records read
        # and rewrite them on a worker thread, bounded — they ran on the
        # event loop, so a large record store held every other start task.
        # Awaited, so the order stands: cut-off turns marked, coding replies
        # put back (both above), replies brought home, old records dropped.
        _turns_reconciled = await _rehydrate_step(
            "reconcile_chat_turns", _reconcile_chat_turns, off_loop_s=_TURN_PASS_TIMEOUT_S
        )
        # v1.529.0 (owner decision 4): the model calls of a chat reply an
        # earlier daemon was cut off in are counted, one usage row per reply
        # (``eval.call_ledger``). Only records ANOTHER process wrote; before
        # the tidy below, so a cut-off reply's chat can still be read.
        from ..eval.call_ledger import settle_open_calls as _settle_open_calls

        await _rehydrate_step(
            "settle_open_model_calls",
            lambda: _settle_open_calls(platform.engine),
            off_loop_s=_TURN_PASS_TIMEOUT_S,
        )
        # v1.532.0 (fourth review OT2, owner decision D1): work-record rows and
        # reported chats stored before the mask are masked once, in place
        # (again when the mask widens). Off the loop, bounded.
        from ..workmap.masked_once import mask_stored as _mask_stored

        await _rehydrate_step(
            "mask_stored_work", lambda: _mask_stored(platform.engine), off_loop_s=_TURN_PASS_TIMEOUT_S
        )
        # Next leaps 41-a (D-41.1): the paired computers' store is made here,
        # once, off the loop. Making it settles the switches of pairings made
        # before them ("Send me tasks" kept on, ``PeerStore.settle_older``), a
        # write that must not land on the loop when a door is the first caller.
        from ..peers.store import store_for as _peer_store_for

        await _rehydrate_step(
            "settle_paired_computers", lambda: _peer_store_for(platform), off_loop_s=_TURN_PASS_TIMEOUT_S
        )
        # Next leaps 20-a (D-20.1): the things you asked for that Iron Jarvis
        # can't do yet are removed after 90 days (the group's count is kept),
        # at start-up too: an app that restarts every day never reaches the
        # daily pass. Off the loop, bounded.
        from ..capability_search.misses import prune as _prune_misses

        await _rehydrate_step(
            "prune_capability_misses", lambda: _prune_misses(platform.engine), off_loop_s=_TURN_PASS_TIMEOUT_S
        )
        # Third plan G6 / RB9: AFTER the coding sessions' replies were put
        # back (above), a chat reply that never reached its chat is written
        # into it, and only THEN are old turn records removed — never one
        # whose reply has not reached its chat or session. Off the loop,
        # bounded; never blocks the start. G23: skipped when the pass above
        # did not finish in time (it may still be running): nothing is
        # removed before the replies are back; the next start does it.
        try:
            if not _turns_reconciled:
                raise TimeoutError("the cut-off pass did not finish; the next start tidies")
            from .durable_turns import home_and_tidy as _home_and_tidy

            _homed, _tidied = await asyncio.wait_for(
                asyncio.to_thread(_home_and_tidy, platform.engine), timeout=_TURN_PASS_TIMEOUT_S
            )
            if _homed or _tidied:
                log.info("chat replies written home: %d; old turn records removed: %d",
                         _homed, _tidied)
        except Exception:  # noqa: BLE001 — never block boot
            log.warning("could not write chat replies home at start", exc_info=True)
        # v1.409.0: a Code-view turn a crash cut off gets its done (interrupted)
        # appended to its events.jsonl, so a reopened window shows it ended. Off
        # the loop (a tail read per session), bounded, never blocks boot.
        # v1.422.0: a session whose tool the CODE HOST kept running across the
        # restart is left alone here and carried on (hosted/adopt.py).
        _hosted_kept: list[str] = []
        try:
            from ..hosted import adopt as _hosted_adopt

            _hosted_kept = await asyncio.wait_for(
                asyncio.to_thread(_hosted_adopt.keep_ids, platform.config.home), timeout=30.0
            )
        except Exception:  # noqa: BLE001 — never block boot
            log.warning("could not ask the code host what it kept", exc_info=True)
        try:
            from ..hosted.service import reconcile_cut_turns as _hosted_reconcile

            _cut = await asyncio.wait_for(
                asyncio.to_thread(_hosted_reconcile, platform.config.home, _hosted_kept), timeout=30.0
            )
            if _cut:
                log.info("closed %d Code-view turn(s) a restart or crash cut off", _cut)
        except Exception:  # noqa: BLE001 — never block boot
            log.warning("could not close Code-view turns a crash cut off", exc_info=True)
        if _hosted_kept:
            # v1.422.0 review: one step that carries them on AND ends, in
            # words, each one that could not be (bounded inside; never raises).
            try:
                await _hosted_adopt.at_boot(platform, _hosted_kept)
            except Exception:  # noqa: BLE001 — never block boot
                log.warning("could not carry on the Code-view sessions the code host kept", exc_info=True)
        _rehydrate_step("reconcile_sessions", orchestrator.reconcile_interrupted_sessions)
        # Assignments (v1.296.0): AFTER the session reconcile by contract —
        # every claimed/running row's session was just settled FAILED on a
        # fresh process, so each goes back to `queued` (held reason "restarted
        # after an update or crash") and ONE assignment.requeued goes out.
        # The dispatcher loop itself is armed with the other loops below.
        assignment_dispatcher = None
        if platform.assignments is not None and getattr(
            platform.config, "assignments_enabled", True
        ):
            from ..assignments import AssignmentDispatcher

            assignment_dispatcher = AssignmentDispatcher(platform, tick=_tick)
            platform.assignment_dispatcher = assignment_dispatcher
            _t = time.perf_counter()
            _boot_watch.step("requeue_assignments")
            try:
                await assignment_dispatcher.requeue_lost_at_boot(set(orchestrator._running))
                _tick("requeue_assignments", True)
            except Exception as exc:  # noqa: BLE001 — never block boot, but SAY so
                _tick("requeue_assignments", False, exc)
                log.exception("boot rehydration step requeue_assignments failed")
            finally:
                _boot_step("requeue_assignments", _t)
        # v1.291.0 (io-03): a phone-started job runs outside the poll pass
        # now, so a restart mid-run no longer trips the inflight marker; the
        # reconcile above settled its row, this tells the phone (a tracked
        # task — boot never waits on the network).
        _rehydrate_step(
            "notify_interrupted_comm",
            lambda: inbound_poller.notify_interrupted(since=_boot_started_at),
        )
        # Media jobs (v1.346.0): a generation the last process was waiting on
        # is RE-POLLED by the service's own job id (Pixio keeps the record;
        # the fake answers "lost at restart") and never started again — a
        # second dispatch would be a second spend. The read is off the loop
        # and the polling runs in each job's tracked task: boot never waits
        # on the network.
        _media_jobs = getattr(platform, "media_jobs", None)
        if _media_jobs is not None:
            _t = time.perf_counter()
            _boot_watch.step("reconcile_media_jobs")
            try:
                await _media_jobs.reconcile_at_boot()
                _tick("reconcile_media_jobs", True)
            except Exception as exc:  # noqa: BLE001 — never block boot, but SAY so
                _tick("reconcile_media_jobs", False, exc)
                log.exception("boot rehydration step reconcile_media_jobs failed")
            finally:
                _boot_step("reconcile_media_jobs", _t)
        # Idea 33-a: a recording the last process was turning into text is
        # started again once (its own task, the worker in the background
        # lane); boot never waits on it.
        _t = time.perf_counter()
        _boot_watch.step("reconcile_recordings")
        try:
            from ..documents import recording_jobs as _rec_jobs

            await _rec_jobs.reconcile_at_boot(_rec_jobs.Env(
                engine=platform.engine, event_bus=platform.event_bus, config=platform.config,
                router_resolver=lambda: getattr(platform, "router", None),
            ))
            _tick("reconcile_recordings", True)
        except Exception as exc:  # noqa: BLE001 — never block boot, but SAY so
            _tick("reconcile_recordings", False, exc)
            log.exception("boot rehydration step reconcile_recordings failed")
        finally:
            _boot_step("reconcile_recordings", _t)
        # AFTER session reconciliation by contract: a goal stranded mid-iteration
        # reads its session's honest FAILED/interrupted verdict (v1.208.0).
        _rehydrate_step("rehydrate_goals", platform.goal_engine.rehydrate)
        _rehydrate_step("rehydrate_reviews", orchestrator.rehydrate_reviews)

        def _revalidate_active_project() -> None:
            """The active project (context spine) must still exist and be active
            — a manual DB edit, a restore, or an out-of-band delete can leave
            active_project_id dangling, which would then tag every new session
            into a ghost project. Clear it if it's gone or archived."""
            pid = getattr(platform.config, "active_project_id", None)
            if not pid:
                return
            from ..core.db import session_scope as _scope
            from ..core.models import Project as _Project

            with _scope(platform.engine) as _db:
                proj = _db.get(_Project, pid)
            if proj is None or proj.status != "active":
                w = getattr(platform, "config_writer", None)
                if w is not None:
                    w.apply({"active_project_id": ""}, actor="boot", journal=False)
                else:
                    platform.config.active_project_id = None
                    d._persist_config(["active_project_id"])

        _rehydrate_step("revalidate_active_project", _revalidate_active_project)

        def _reconcile_workflow_runs() -> None:
            """A daemon restart kills any in-flight background workflow run —
            mark stale 'running'/'cancelling' records 'interrupted' so the UI
            never shows a zombie run as live."""
            from ..workflows.models import reconcile_interrupted_runs

            reconcile_interrupted_runs(platform.engine)

        _rehydrate_step("reconcile_workflow_runs", _reconcile_workflow_runs)

        def _prune_workflow_runs() -> None:
            """Run-history retention (v1.170.0): nothing ever deleted these rows
            and the bell polls the list app-wide. Boot-time sweep; live/waiting
            rows are untouchable and resumable `interrupted` rows age out only
            past the store's threshold (so a rendered Resume button doesn't
            404 the day after a restart)."""
            from ..workflows.store import prune_runs

            prune_runs(platform.engine, keep=500)

        _rehydrate_step("prune_workflow_runs", _prune_workflow_runs)
        if platform.intent is not None:  # reset proposals stranded 'executing' by a crash
            _rehydrate_step("reconcile_proposals", platform.intent.reconcile_executing_proposals)

        def _make_webhook_handler(slug):
            async def _handler(body, _slug=slug):
                await platform.event_bus.publish(
                    "webhook.received", {"slug": _slug, "body": body}
                )
                # Reflex Loop: fire any rule bound to this webhook (run a
                # workflow / remote agent / session). Best-effort — a reflex
                # failure never fails the webhook ack.
                fired: list[Any] = []
                try:
                    # Leap 05-a: through the start hub (the one entry for
                    # every kind of start), which calls on_webhook as before.
                    from ..triggers.starts import hub_for as _hub_for

                    fired = await _hub_for(app.state.reflex_router).signal(
                        "webhook", fields={"slug": _slug, "body": body}
                    )
                except Exception:  # noqa: BLE001 — never break the ack
                    log.exception("reflex on_webhook failed for %r", _slug)
                return {"ok": True, **_summarize_fires(fired)}  # AE6: failed != fired

            return _handler

        _rehydrate_step(
            "rehydrate_webhooks",
            lambda: platform.inbound_webhooks.rehydrate(_make_webhook_handler),
        )
        # Terminal panes survive a restart / app update: re-open each persisted
        # session (fresh shell, same id + cwd + prior scrollback shown).
        # v1.311.0: the panes spawn CONCURRENTLY inside `rehydrate`, so this
        # step costs the SLOWEST spawn (~0.3 s for pwsh under ConPTY), no longer
        # the sum (0.85-1.0 s on a 3-pane install). It deliberately stays IN the
        # lifespan rather than becoming a post-startup task: the Build page
        # calls `prunePaneStorage(liveIds)` after its first successful
        # `GET /terminals` (v1.280.0), and a daemon serving while panes are
        # still coming back would answer a PARTIAL list — pruning the restored
        # panes' saved view/thread/layout keys — and the 30 s snapshot loop
        # could persist that partial set over the real one. max(spawn) is the
        # accepted boot cost.
        # v1.837.0: lazy=None honors terminals.manager.LAZY_REHYDRATE (True by
        # default) to restore metadata and saved scrollback immediately without
        # spawning idle ConPTY / OpenConsole.exe shells until first attach/input.
        _rehydrate_step("rehydrate_terminals", lambda: platform.terminals.rehydrate(lazy=None))
        # v1.234.0: start the subscription-CLI sign-in probes on a thread so
        # the first /health after boot already knows whether `claude` /
        # `codex` can answer (warm() returns at once; nothing blocks boot).
        _rehydrate_step("probe_cli_logins", platform.providers.warm_cli_logins)
        # Living documents: their schedules fire event-kind tasks; regenerate
        # in the background when one lands (sync handler → task on the loop).
        def _on_livedoc_event(event: Any) -> None:
            etype = getattr(event, "type", None) or (
                event.get("type") if isinstance(event, dict) else None
            )
            if etype != "livedoc.regenerate":
                return
            payload = getattr(event, "payload", None) or (
                event.get("payload") if isinstance(event, dict) else {}
            ) or {}
            doc_id = payload.get("livedoc_id")
            if not doc_id:
                return

            async def _regen() -> None:
                try:
                    await app.state.regenerate_livedoc(doc_id)
                except Exception:  # noqa: BLE001 — recorded on the doc row
                    log.exception("living-doc regeneration failed for %s", doc_id)

            # Sync handlers run OFF the loop (bus._dispatch → to_thread), so
            # get_running_loop() raises here in PRODUCTION, not only in unit
            # tests: the old `except RuntimeError: pass` dropped EVERY
            # scheduled / Run-now refresh while the schedule ledger said
            # "done" (v1.292.0, platform-01). Hop onto the lifespan loop
            # thread-safely — the _publish_skill_proposal pattern — and say
            # so when there is no loop to hop to (never silent).
            coro = _regen()
            try:
                asyncio.get_running_loop().create_task(coro)
            except RuntimeError:
                loop = _live_rearm.get("loop")
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(coro, loop)
                else:
                    coro.close()
                    log.warning(
                        "living-doc regeneration for %s dropped: no daemon loop",
                        doc_id,
                    )

        platform.event_bus.add_handler(_on_livedoc_event)

        # First run only: seed a few self-explanatory starter templates so the
        # Templates page (and the Overview "Your apps" tiles) start useful.
        def _seed_templates() -> None:
            from ..templates import TemplateStore

            TemplateStore(platform.engine).seed_starters()

        _rehydrate_step("seed_starter_templates", _seed_templates)
        # S4: orphan-worktree GC, event-log retention, and cleared-record trash
        # sweeps run off the lifespan critical path in ``bg_tasks["boot_maintenance"]``
        # below so cold startup accepts requests immediately.
        _boot_watch.step("arming background loops")
        # Periodic auto-backup safety net — a daily driver shouldn't depend on the
        # user remembering to run `ironjarvis backup`. Disable with
        # IRONJARVIS_AUTO_BACKUP=off; tune via *_HOURS (default 24) / *_KEEP (7).
        backup_task = None
        if (os.environ.get("IRONJARVIS_AUTO_BACKUP", "on").strip().lower()
                not in {"0", "false", "no", "off"}):

            async def _auto_backup_loop() -> None:
                from ..core.ids import utcnow
                from ..maintenance import (
                    boot_backup_delay_s,
                    mirror_loop_health,
                    mirror_status,
                    run_auto_backup,
                )

                try:
                    hours = float(os.environ.get("IRONJARVIS_AUTO_BACKUP_HOURS", "24"))
                except ValueError:
                    hours = 24.0
                try:
                    keep = int(os.environ.get("IRONJARVIS_AUTO_BACKUP_KEEP", "7"))
                except ValueError:
                    keep = 7
                interval = max(3600.0, hours * 3600.0)
                await asyncio.sleep(60)  # don't slow boot; first snapshot ~1 min in
                # v1.229.0 (audit CL7): a boot snapshot only when one is DUE.
                # Every restart used to write one, so a restart-heavy week
                # filled keep=7 with copies of the same day.
                try:
                    delay = await asyncio.to_thread(
                        boot_backup_delay_s, platform.config.home, interval
                    )
                except Exception:  # noqa: BLE001 - an unreadable dir means "due"
                    delay = 0.0
                if delay > 0:
                    log.info(
                        "auto-backup: newest snapshot is fresh; next in %.0f min",
                        delay / 60,
                    )
                    await asyncio.sleep(delay)
                while True:
                    try:
                        await asyncio.to_thread(
                            run_auto_backup,
                            platform.config.home,
                            engine=platform.engine,
                            keep=keep,
                            # v1.249.0 (R-05): the copy to a second drive reads
                            # the LIVE config each run, so a Settings change
                            # applies to the next backup without a restart.
                            config=platform.config,
                        )
                        log.info("auto-backup written (keep=%d)", keep)
                        loop_health["auto_backup"] = {
                            "ok": True, "last_success_at": utcnow().isoformat()
                        }
                        # The second-drive copy reports as its OWN loop, so a
                        # failed copy (an unplugged drive) is named on the
                        # Overview and in the bell like any other loop.
                        try:
                            _ms = await asyncio.to_thread(
                                mirror_status, platform.config.home, platform.config
                            )
                            _entry = mirror_loop_health(_ms)
                            if _entry is not None:
                                loop_health["backup_mirror"] = _entry
                            else:
                                loop_health.pop("backup_mirror", None)
                        except Exception:  # noqa: BLE001 - status is best-effort
                            pass
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - never kill the daemon
                        log.exception("auto-backup failed")
                        loop_health["auto_backup"] = {
                            "ok": False,
                            "last_error": f"{type(exc).__name__}: {exc}"[:300],
                            "at": utcnow().isoformat(),
                        }
                    await asyncio.sleep(interval)

            backup_task = asyncio.create_task(_auto_backup_loop())

        # History-search backfill (v1.142.0): index the conversations that
        # already existed before this feature shipped. See _fts_backfill_loop
        # for the chunking / parked-chunk contract, and _backfill_index for the
        # lock-order history behind sharing ONE index with the write seams.
        # Disable with
        # IRONJARVIS_FTS_BACKFILL=off (the index still serves whatever live
        # sync has written — search just won't reach back in time).
        fts_task = None
        if (os.environ.get("IRONJARVIS_FTS_BACKFILL", "on").strip().lower()
                not in {"0", "false", "no", "off"}):
            fts_task = asyncio.create_task(
                _fts_backfill_loop(_backfill_index(platform), loop_health)
            )

        # Lesson compaction — keeps "what I've learned" DISTILLED instead of a
        # pile of session-summary echoes. Deterministic dedup runs daily for
        # everyone (offline, free); MODEL distillation joins the pass only when
        # autonomy is enabled — the user's explicit opt-in to self-initiated
        # model spend (mirrors the suggest-don't-act ethos; the Memory page's
        # "Distill now" button is the anytime manual path). Disable via
        # IRONJARVIS_LESSON_COMPACT=off.
        compact_task = None
        if (os.environ.get("IRONJARVIS_LESSON_COMPACT", "on").strip().lower()
                not in {"0", "false", "no", "off"}):

            async def _lesson_compact_loop() -> None:
                from ..learning.engine import tidy_pass

                await asyncio.sleep(300)  # never compete with boot
                while True:
                    try:
                        # v1.501.0 (north-star plan 1.7): ONE recorded pass —
                        # dedup, then (with autonomy and a real model) the
                        # condensed lessons, which wait in Improvements as
                        # suggestions (D3). It publishes one memory.updated
                        # event naming what it merged and suggested.
                        raw = await asyncio.to_thread(
                            platform.learning.raw_reflection_count
                        )
                        _complete = None
                        _is_local = False
                        if getattr(platform.config, "autonomy_enabled", False) and raw >= 20:
                            adapter, used = _failover_adapter("mock")
                            if adapter is not None:
                                import contextlib

                                from ..providers import egress as _egress
                                from ..providers.adapters.base import LLMMessage

                                _is_local = _egress.stays_on_this_network(
                                    used,
                                    getattr(platform, "providers", None),
                                    getattr(platform, "config", None),
                                    str(getattr(adapter, "model", "") or ""),
                                )

                                async def _complete(prompt: str) -> str:
                                    scope_cm = (
                                        _egress.local_only_scope(True)
                                        if _is_local
                                        else contextlib.nullcontext()
                                    )
                                    with scope_cm:
                                        resp, _, _ = await _one_shot_complete(
                                            used,
                                            adapter,
                                            system=(
                                                "You distill working notes into short, "
                                                "general, reusable lessons. Reply with "
                                                "ONLY a JSON array of strings."
                                            ),
                                            messages=[LLMMessage(role="user", content=prompt)],
                                            named=False,  # a stand-in nobody named
                                        )
                                    return resp.text or ""

                        res = await tidy_pass(
                            platform.learning, event_bus=platform.event_bus,
                            complete=_complete, min_notes=20,
                            is_local_provider=_is_local,
                        )
                        if res["deduped"] or res["suggested"]:
                            log.info(
                                "lesson tidy-up: %d echo(es) merged, %d suggestion(s)",
                                res["deduped"], len(res["suggested"]),
                            )
                        _tick("lesson_compaction", True)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - a pass must never kill the daemon
                        log.exception("lesson compaction pass failed")
                        _tick("lesson_compaction", False, exc)
                    # v1.507.0 (north-star plan 7.2): the day's read of tool
                    # failures (its own health entry; never raises).
                    await _tool_failure_pass(platform, _tick)
                    # 18-a: the day's measure of the results of the changes
                    # the owner accepted, unless the night review's pass
                    # measured them in the last 24 hours (its own health
                    # entry; never raises).
                    await _change_results_pass(platform, _tick)
                    await asyncio.sleep(24 * 3600)

            compact_task = asyncio.create_task(_lesson_compact_loop())

        # Motivation Layer deliberation tick — the pulse. GUARDED by
        # config.autonomy_enabled (OFF by default), so by default + in tests the
        # loop is never created and nothing self-initiates. Mirrors the auto-backup
        # loop: sleeps before the first tick (never blocks boot) and is cancelled
        # on shutdown. Armed at boot AND re-armed live from put_settings, so the
        # dashboard toggle takes effect without a daemon restart. Disable
        # explicitly via IRONJARVIS_AUTONOMY=off.
        bg_tasks: dict[str, asyncio.Task] = {}

        # v1.538.0 (fourth review group 29): the connected apps' bridge is put
        # in the home and the apps moved over to it, on a worker thread,
        # bounded, in the background: the start does not wait on its 20 s
        # `--check`. A failure is the step's health line ("refresh_bridge").
        bg_tasks["refresh_bridge"] = asyncio.create_task(
            _rehydrate_step(
                "refresh_bridge",
                lambda: refresh_bridge(platform.config.home),
                off_loop_s=_BRIDGE_REFRESH_TIMEOUT_S,
            )
        )

        async def _autonomy_loop() -> None:
            try:
                interval = max(60, int(platform.config.autonomy_tick_seconds))
            except (TypeError, ValueError):
                interval = 900
            await asyncio.sleep(30)  # let boot settle before the first pulse
            while True:
                try:
                    await platform.intent.deliberate()
                    _tick("autonomy", True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a tick must never kill the daemon
                    log.exception("autonomy deliberation tick failed")
                    _tick("autonomy", False, exc)
                await asyncio.sleep(interval)

        def _arm_autonomy() -> None:
            """(Re)arm or disarm the pulse to match CURRENT config. Always
            restarts an armed loop so an interval change applies too."""
            task = bg_tasks.pop("autonomy", None)
            if task is not None:
                task.cancel()
            if (
                getattr(platform.config, "autonomy_enabled", False)
                and platform.intent is not None
                and os.environ.get("IRONJARVIS_AUTONOMY", "on").strip().lower()
                not in {"0", "false", "no", "off"}
            ):
                bg_tasks["autonomy"] = asyncio.create_task(_autonomy_loop())
                log.info("autonomy loop (re)armed")
            else:
                # v1.433.0 (A11): a loop the user turned OFF is not failing.
                # Its last failing row used to stay forever, so the bell and
                # Status kept saying "isn't working" about something switched off.
                loop_health.pop("autonomy", None)
                if task is not None:
                    log.info("autonomy loop disarmed")

        _arm_autonomy()

        # The assignment dispatcher (v1.296.0): a job queued for an agent
        # starts when that agent is free. Wired exactly like the autonomy
        # pulse — a named bg task, `_tick("dispatcher", …)` per pass (so
        # `loop_health["dispatcher"]` shows on /diagnostics), cancelled with
        # the others at shutdown; `_dispatcher_stop` ends the loop cleanly
        # before the cancel lands. Guarded by `config.assignments_enabled`
        # (default True; absent on this config = on).
        # Standing grants (v1.299.0): bind the store to THIS loop so a sync
        # route's create/revoke still publishes grant.* (unbound = quiet bell).
        _grants = getattr(platform, "grants", None)
        if _grants is not None and hasattr(_grants, "bind_loop"):
            try:
                _grants.bind_loop(asyncio.get_running_loop())
            except Exception:  # noqa: BLE001 — a quiet bell beats a dead boot
                log.exception("grant store bind_loop failed")

        _dispatcher_stop = asyncio.Event()
        if assignment_dispatcher is not None:

            async def _dispatch_once_packs_are_up() -> None:
                # v1.311.0 (verifier adjustment a): a queued assignment that
                # starts the instant the daemon is up would build its tool
                # loadout before the MCP packs register, and its agent would
                # then say a pack tool "does not exist". Wait for the packs —
                # BOUNDED, so one hung pack never parks the queue — then run.
                if not _mcp_ready.is_set():
                    try:
                        await asyncio.wait_for(_mcp_ready.wait(), timeout=MCP_READY_WAIT_S)
                    except asyncio.TimeoutError:
                        log.warning(
                            "assignment dispatcher starting while MCP packs are still "
                            "starting (waited %d s)",
                            int(MCP_READY_WAIT_S),
                        )
                await assignment_dispatcher.run_forever(_dispatcher_stop)

            bg_tasks["dispatcher"] = asyncio.create_task(_dispatch_once_packs_are_up())
            log.info("assignment dispatcher armed")

        # The skill curator (v1.297.0): agent-made skills that nobody used
        # are ARCHIVED (never deleted) on a daily sweep, first run an hour
        # after boot. Same discipline as the dispatcher: a named bg task,
        # `_tick("skill_curator", …)` per pass, its own stop Event set
        # before the cancel lands. `config.curator_enabled` gates the SWEEP
        # only — a manual sweep from the Skills page still works when off.
        # v1.433.0 (Wave 1, A12): the loop is armed whatever the switch says
        # and reads it on every pass (`run_forever` skips the sweep while it
        # is off), so turning it on from Settings or chat applies without a
        # restart. It used to be read here once, at boot.
        _curator_stop = asyncio.Event()
        if getattr(platform, "skill_curator", None) is not None:
            bg_tasks["skill_curator"] = asyncio.create_task(
                platform.skill_curator.run_forever(
                    _curator_stop, lambda ok, exc: _tick("skill_curator", ok, exc)
                )
            )
            log.info("skill curator armed (first sweep in 1 h)")

        # BUILD PANES KEEP RECENT HISTORY THROUGH A CRASH (v1.245.0). The
        # terminal snapshot was written only on create/kill/rename and at a
        # clean shutdown, and the 2026-09-09 Patch-Tuesday kill skipped every
        # one of them — restored panes came back with history hours old. Every
        # 30 s, IF any pane printed since the last write, write it again (off
        # the loop; at most 64 KB of scrollback per pane).
        async def _terminal_snapshot_loop() -> None:
            raising = False  # review: warn once per run of failures, not every 30 s
            while True:
                await asyncio.sleep(_TERMINAL_SNAPSHOT_S)
                try:
                    await asyncio.to_thread(platform.terminals.snapshot_if_changed)
                    raising = False
                    # v1.433.0 (L2): a pane whose history file cannot be
                    # written is retried every pass — and used to fail at
                    # DEBUG for ever, so a restart lost that history with no
                    # word. Each pass now reports its own outcome.
                    problem = getattr(platform.terminals, "snapshot_problem", None)
                    err = problem() if callable(problem) else None
                    _tick("terminal_snapshot", err is None, err)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — a snapshot must never kill the daemon
                    if not raising:
                        log.warning("periodic terminal snapshot failed: %s", exc, exc_info=True)
                    else:
                        log.debug("periodic terminal snapshot still failing", exc_info=True)
                    raising = True
                    _tick("terminal_snapshot", False, exc)
                # v1.510.0 (second review F3): the same 30 s pass carries the
                # answers owed to other computers (their next try) and ends a
                # wait for one past its limit. Never raises; its tries run on
                # their own tracked tasks, so this loop never waits on them.
                try:
                    from ..agents.task_door import periodic_pass

                    await periodic_pass(platform)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 — a pass must never kill the daemon
                    log.warning("owed answers pass failed", exc_info=True)

        bg_tasks["terminal_snapshot"] = asyncio.create_task(_terminal_snapshot_loop())

        # IDLE PYTHON SESSIONS ARE RECLAIMED (v1.333.0, D3): see
        # _repl_sweep_loop. A finished agent run disposes its own namespaces
        # (runtime._release_repl); this catches chat's and any left behind.
        if getattr(platform, "repl", None) is not None:
            bg_tasks["repl_sweep"] = asyncio.create_task(_repl_sweep_loop(platform.repl))
        # EVENT RETENTION EVERY DAY (v1.333.0, D12), not only at boot.
        bg_tasks["event_prune"] = asyncio.create_task(_event_prune_loop(platform))
        # v1.837.0: one-shot post-boot memory trim + once-per-idle-window trim
        # (non-blocking SQLite shrink_memory, gc.collect, Windows WS trim).
        from .memory_trim import idle_trim_loop as _idle_trim_loop

        _last_act_ref: list[float] = getattr(_app.state, "last_activity_ref", None) or [time.monotonic()]
        _app.state.last_activity_ref = _last_act_ref

        def _daemon_is_busy() -> bool:
            if TURNS.thread_states():
                return True
            if getattr(orchestrator, "_active_tasks", None):
                return True
            return False

        bg_tasks["idle_memory_trim"] = asyncio.create_task(
            _idle_trim_loop(
                platform.engine,
                app=_app,
                is_busy=_daemon_is_busy,
                last_activity=lambda: _last_act_ref[0],
                on_tick=lambda ok, exc: _tick("idle_memory_trim", ok, exc),
            )
        )
        # S4: non-critical boot maintenance sweeps (orphan worktrees, event
        # retention, 30-day cleared-records trash walk) run off the lifespan
        # critical path and off the event loop, cancelled cleanly on shutdown.
        bg_tasks["boot_maintenance"] = asyncio.create_task(
            _boot_maintenance_sweep(platform, orchestrator)
        )
        # Release 8 of the intelligence plan: the kept results' start-up
        # tidy (what is past its 30 days, and what a reply that never ended
        # left behind) runs BESIDE start-up, never in it: it reads every kept
        # result's record, which took seconds on a large store.
        from ..tools.kept_results import write_seq as _kept_write_seq

        bg_tasks["kept_results_tidy"] = asyncio.create_task(
            _kept_results_boot_tidy(platform, boot_seq=_kept_write_seq())
        )
        # Next leaps 40-b: the reply stamp's indexes, built beside start-up
        # (the first build on an old install reads the whole tool-call table).
        bg_tasks["turn_stamp_indexes"] = asyncio.create_task(_turn_stamp_indexes_boot(platform))
        # Next leaps 19-b: a Rehearse press the stopped daemon never finished
        # left a claim on its offer; every one is cleared, off the loop.
        bg_tasks["schedule_offer_claims"] = asyncio.create_task(_offer_claims_boot_tidy(platform))
        # 29-a: the sealed rooms THIS home left behind (a crash) are removed,
        # off the loop and off the start-up path; no engine call at all when
        # this home never made a room.
        bg_tasks["sealed_rooms_tidy"] = asyncio.create_task(_sealed_rooms_boot_tidy(platform))
        # MD-P1-5: seed the synchronous OCR cache root off-loop once at boot
        # when ``<home>/ocr/*.json`` already exist so cached transcripts
        # survive daemon restarts without hashing otherwise.
        bg_tasks["ocr_cache_seed"] = asyncio.create_task(_ocr_cache_boot_seed(platform))
        # Next leaps 42-a: the models paired computers share with this one are
        # listed from what was kept, then each pairing that shares is asked
        # ONCE (bounded, beside start-up; never again on a timer).
        from ..peers import model_relay as _peer_models

        bg_tasks["peer_models"] = asyncio.create_task(_peer_models.start(_app.state.d))

        # EVENT-LOOP STALL TELEMETRY (v1.245.0). The daemon is ONE loop: a
        # blocking call anywhere freezes every terminal, chat stream and poll,
        # and a long enough freeze trips the desktop watchdog, which kills the
        # daemon and every shell with it. Nothing measured it, so a stall left
        # no trace. Sleep 1 s and log any overshoot past 250 ms.
        # v1.407.1: a freeze that never ends is reported from ANOTHER thread
        # (daemon/boot_watch.LoopWatch) before the desktop watchdog's kill.
        # v1.409.1: the frozen daemon also arms a C-level stack dump into
        # logs/daemon-freeze.txt (a freeze that silenced every Python report
        # left nothing to read) and reports every request worker being busy.
        # The process has ONE such dump, so a test's app never arms it.
        from .boot_watch import LoopWatch, trace_path_for

        _trace_path = None
        if getattr(sys, "frozen", False) or os.environ.get("IRONJARVIS_FREEZE_TRACE") == "1":
            try:
                _trace_path = trace_path_for(platform.config.home)
            except Exception:  # noqa: BLE001
                _trace_path = None
        _pool_full = None
        try:
            import anyio.to_thread

            _limiter = anyio.to_thread.current_default_thread_limiter()

            def _workers_full() -> bool:
                return _limiter.borrowed_tokens >= _limiter.total_tokens

            _pool_full = _workers_full
        except Exception:  # noqa: BLE001
            log.debug("request workers cannot be watched", exc_info=True)
        _loop_watch = LoopWatch(trace_path=_trace_path, pool_full=_pool_full).start()

        async def _loop_lag_loop() -> None:
            loop = asyncio.get_running_loop()
            while True:
                _loop_watch.beat()
                started = loop.time()
                await asyncio.sleep(1.0)
                lag = loop.time() - started - 1.0
                if lag > 0.25:
                    log.warning(
                        "event loop stalled for %d ms — every request waited", int(lag * 1000)
                    )

        bg_tasks["loop_lag"] = asyncio.create_task(_loop_lag_loop())

        # Sentinels ("always-on watchers") polling loop. GUARDED by
        # config.sentinels_enabled (OFF by default), so by default + in tests the
        # loop is never created and nothing is polled. Mirrors the autonomy loop:
        # rehydrates the durable registry, sleeps before the first poll (never
        # blocks boot), is cancelled on shutdown, and re-arms live on a settings
        # change. Each poll diffs every enabled sentinel and mints SUGGEST-ONLY
        # proposals — never a session. Disable explicitly via IRONJARVIS_SENTINELS=off.

        async def _sentinel_loop() -> None:
            try:
                interval = max(15, int(platform.config.sentinels_tick_seconds))
            except (TypeError, ValueError):
                interval = 300
            await asyncio.sleep(30)  # let boot settle before the first poll
            while True:
                try:
                    # Leap 05-a: while suggestion watchers are off, the loop
                    # runs only for the folders a file rule watches.
                    await asyncio.to_thread(
                        functools.partial(
                            platform.sentinels.poll_once,
                            platform.intent,
                            rules_only=not getattr(platform.config, "sentinels_enabled", False),
                        )
                    )
                    _tick("sentinels", True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a poll must never kill the daemon
                    log.exception("sentinel poll failed")
                    _tick("sentinels", False, exc)
                await asyncio.sleep(interval)

        def _arm_sentinels() -> None:
            task = bg_tasks.pop("sentinels", None)
            if task is not None:
                task.cancel()
            # Leap 05-a: a FILE rule's folder is watched even while
            # suggestion watchers are off (the rule is the user's switch;
            # its card says folder watching is on). One small read, at arm
            # time only (boot, a settings change, a file rule made/removed).
            _rule_watchers = False
            if platform.sentinels is not None:
                try:
                    _rule_watchers = platform.sentinels.has_rule_watchers()
                except Exception:  # noqa: BLE001 — unreadable: as before
                    _rule_watchers = False
            if (
                (
                    (getattr(platform.config, "sentinels_enabled", False) and platform.intent is not None)
                    or _rule_watchers
                )
                and platform.sentinels is not None
                and os.environ.get("IRONJARVIS_SENTINELS", "on").strip().lower()
                not in {"0", "false", "no", "off"}
            ):
                try:  # restart survival: rehydrate seen-state (never re-fires)
                    platform.sentinels.load()
                except Exception:  # pragma: no cover - never block arming
                    pass
                bg_tasks["sentinels"] = asyncio.create_task(_sentinel_loop())
                log.info("sentinel loop (re)armed")
            else:
                loop_health.pop("sentinels", None)  # v1.433.0 (A11): off is not failing
                if task is not None:
                    log.info("sentinel loop disarmed")

        _arm_sentinels()

        # CX-05 calendar trigger poll loop. GUARDED by calendar_poller.enabled()
        # (calendar_trigger_enabled + a stored ICS URL secret), OFF by default, so
        # the default install + tests create nothing. Mirrors the loops above:
        # rehydration is implicit (the fired-event cursor lives in the DB and is
        # read each pass), sleeps before the first poll (never blocks boot),
        # cancelled on shutdown via bg_tasks, and re-arms live on a settings
        # change. Disable explicitly via IRONJARVIS_CALENDAR=off.
        async def _calendar_loop() -> None:
            try:
                interval = max(30, int(platform.config.calendar_tick_seconds))
            except (TypeError, ValueError):
                interval = 300
            await asyncio.sleep(25)  # let boot settle before the first poll
            while True:
                try:
                    # DC-P1-1: use _poll_once_checked so broken ICS feeds
                    # surface honestly to loop_health instead of reporting
                    # false-green ok=True while poll_once() swallows errors.
                    poll_fn = getattr(calendar_poller, "_poll_once_checked", None) or calendar_poller.poll_once
                    await poll_fn()
                    _tick("calendar", True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a poll must never kill the daemon
                    log.exception("calendar trigger poll failed")
                    _tick("calendar", False, exc)
                await asyncio.sleep(interval)

        def _arm_calendar() -> None:
            task = bg_tasks.pop("calendar", None)
            if task is not None:
                task.cancel()
            # v1.226.0: the enabled() probe reads a secret — a boot-time raise
            # here (mismatched key, bad row) aborted the whole lifespan. Same
            # posture as _arm_fleet: a probe failure disarms, never bricks.
            cal_probe_error: BaseException | None = None
            try:
                cal_enabled = bool(calendar_poller.enabled())
            except Exception as exc:  # noqa: BLE001 — a probe never breaks boot
                log.exception("calendar trigger: enabled() probe failed; not armed")
                cal_enabled = False
                cal_probe_error = exc
            if (
                cal_enabled
                and os.environ.get("IRONJARVIS_CALENDAR", "on").strip().lower()
                not in {"0", "false", "no", "off"}
            ):
                bg_tasks["calendar"] = asyncio.create_task(_calendar_loop())
                log.info("calendar trigger loop (re)armed")
            else:
                if cal_probe_error is not None:
                    # v1.433.0 review: a probe that RAISED is not "off" — the
                    # user may have turned it on and it could not start. Say
                    # so with the reason instead of dropping the row.
                    _tick("calendar", False, cal_probe_error)
                else:
                    loop_health.pop("calendar", None)  # v1.433.0 (A11): off is not failing
                if task is not None:
                    log.info("calendar trigger loop disarmed")

        _arm_calendar()

        # LOCAL FLEET sampler: start it only when telemetry is enabled AND at
        # least one node exists, so a fresh install with no local endpoints
        # never opens a socket. Re-armed live when the fleet settings change.
        def _arm_fleet() -> None:
            try:
                enabled = bool(getattr(platform.config, "fleet_sampling_enabled", True))
                has_nodes = bool(platform.fleet and platform.fleet.nodes())
                if enabled and has_nodes:
                    fleet_sampler.interval_idle = float(
                        max(5, getattr(platform.config, "fleet_sampling_seconds", 30))
                    )
                    bg_tasks["fleet"] = asyncio.create_task(fleet_sampler.start())
                    log.info("fleet sampler (re)armed")
                    # Next leaps 43-c (review): a saved server read before LM
                    # Studio and llama.cpp's router were told apart is asked
                    # once more, off the loop and bounded, the first time the
                    # sampler (which asks the same servers) is armed.
                    if "fleet_kinds" not in bg_tasks:
                        from ..fleet.probes import recheck_kinds as _recheck_kinds

                        bg_tasks["fleet_kinds"] = asyncio.create_task(
                            asyncio.to_thread(_recheck_kinds, platform.fleet)
                        )
                    # No _tick here (v1.229.0): the sampler's on_tick reports
                    # each cycle. Ticking ok at arm time read "healthy" over a
                    # loop whose every cycle failed (audit OBS2).
                else:
                    # v1.433.0 (A11): sampling off (or no model server left) is
                    # not failing — its last failing row goes now, and again
                    # once the sampler has stopped (a cycle in flight could
                    # report on its way out).
                    loop_health.pop("fleet", None)

                    async def _stop_fleet() -> None:
                        try:
                            await fleet_sampler.stop()
                        finally:
                            loop_health.pop("fleet", None)

                    bg_tasks["fleet"] = asyncio.create_task(_stop_fleet())
            except Exception as exc:  # noqa: BLE001 — telemetry never breaks boot
                log.debug("fleet sampler arm failed", exc_info=True)
                _tick("fleet", False, exc)

        _arm_fleet()

        # IRON-PROXY (v1.301.0): when the switch is on, start (or reuse)
        # Iron-Proxy AFTER boot — the watch loop's first cycle runs off the
        # event loop once this lifespan yields, so a slow or failing start
        # never delays the daemon. Each cycle reports ITS OWN outcome on
        # loop_health["iron_proxy"] (armed is not healthy); off clears the row.
        _iron_proxy = getattr(platform, "iron_proxy", None)
        if _iron_proxy is not None:
            from ..iron_proxy.service import watch as _iron_proxy_watch

            bg_tasks["iron_proxy"] = asyncio.create_task(
                _iron_proxy_watch(
                    _iron_proxy,
                    lambda ok, exc: _tick("iron_proxy", ok, exc),
                    clear=lambda: loop_health.pop("iron_proxy", None),
                )
            )
            # IJ HARNESS ACCOUNTS (v1.368.0): "Resume when ready". The waits
            # live on the Build sessions (setup.account_wait), so they survive
            # a restart; this loop re-checks each at its reset and continues
            # the session when its account is usable. Each pass reports ITS
            # OWN outcome on loop_health["build_accounts"].
            from .routes.build import account_wait_loop as _build_wait_loop

            bg_tasks["build_accounts"] = asyncio.create_task(
                _build_wait_loop(_app.state.d, lambda ok, exc: _tick("build_accounts", ok, exc))
            )
            # v1.439.0: an account a reply RUNS on has its usage re-read from
            # its own CLI (no model call) every few minutes, so the menus and
            # the router's floors see a number that is not hours old. Nothing
            # in use = no read at all. Each pass reports ITS OWN outcome on
            # loop_health["account_usage"].
            from ..iron_proxy.usage_read import usage_loop as _usage_loop

            bg_tasks["account_usage"] = asyncio.create_task(
                _usage_loop(
                    platform,
                    lambda ok, exc: _tick("account_usage", ok, exc),
                    on_off=lambda: loop_health.pop("account_usage", None),
                )
            )

        # v1.391.0 (the long-jobs plan's Phase 2, decision 2): a coding
        # session's reply that a restart or a crash cut off WHILE IT WORKED
        # carries on by itself from its last finished step. ONE pass, after
        # the reconciles above, as its own task — it waits (bounded) for the
        # packs and Iron-Proxy, and boot never waits on it. Its outcome is a
        # row (loop_health["build_resume"]).
        async def _resume_cut_off_replies() -> None:
            from .routes.build import resume_after_restart

            try:
                carried = await resume_after_restart(_app.state.d)
                if carried:
                    log.info("carried on %d coding-session repl(ies) a restart cut off", len(carried))
                _tick("build_resume", True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a boot pass never breaks the daemon
                log.warning("carrying on cut-off coding-session replies failed", exc_info=True)
                _tick("build_resume", False, exc)

        bg_tasks["build_resume"] = asyncio.create_task(_resume_cut_off_replies())

        # v1.422.0 (Wave 2, B3 + B5): Build › Code carries on by itself — FIRST
        # the replies a restart cut off (the tool's own resume, once each),
        # then every account limit's wait (the reset, or a move within the
        # user's account group). Each pass reports ITS OWN outcome on
        # loop_health["build_app_carry"]; a PC that never used the Code view
        # costs one folder look per pass.
        from ..hosted.carry_on import carry_loop as _hosted_carry_loop

        bg_tasks["build_app_carry"] = asyncio.create_task(
            _hosted_carry_loop(platform, lambda ok, exc: _tick("build_app_carry", ok, exc))
        )

        # FU-3a (Build › Code follow-up, privacy): a copy of a DELETED Code-view
        # session's files (its own checkpoint store, v1.546.0) that its delete
        # could not remove — a file in it held open — is removed now, off the
        # loop, and again after STORE_RETRY_S while one is left. Never a store
        # whose session row exists, archived or not, nor one whose row is only
        # missing (a backup restored: its session's folder is still there);
        # nothing while the database is set aside. A PC with no store costs
        # one folder look; boot never waits on it; it logs how many it removed.
        from ..hosted.service import sweep_stores_until_gone as _sweep_left_stores

        bg_tasks["build_code_stores"] = asyncio.create_task(
            _sweep_left_stores(platform.config.home, platform.engine)
        )
        # Next leaps 23-c (review 6): a council's hidden session whose Build ›
        # Code session is gone (the daemon stopped inside that delete) goes
        # too, off the loop; one whose card still knows an attempt's folder
        # is kept. Nothing while the database is set aside.
        from ..harness.council_hosts import sweep_orphans as _sweep_council_hosts

        bg_tasks["council_hosts"] = asyncio.create_task(asyncio.to_thread(_sweep_council_hosts, platform))

        # Next leaps 28-a: the folder's coding record. Build › Code checks give
        # their replies' verdicts (one listener per process, this daemon's
        # engine), and ONCE per database the facts already on record fill it
        # (off the loop; boot never waits; a failure is tried at the next start).
        from ..harness import scoreboard as _scoreboard

        _coding_record_off = _scoreboard.install(lambda: _app.state.d.platform.engine)
        bg_tasks["coding_record"] = asyncio.create_task(_scoreboard.backfill_at_start(platform))

        # NIGHT SHIFT (v1.398.0, N1): the queued coding tasks start by
        # themselves inside the night window, each on its own branch, on THIS
        # loop (never a scheduler thread). Each pass reports ITS OWN outcome on
        # loop_health["night_shift"]; an empty queue costs one indexed read.
        from .routes.night import night_loop as _night_loop

        bg_tasks["night_shift"] = asyncio.create_task(
            _night_loop(_app.state.d, lambda ok, exc: _tick("night_shift", ok, exc))
        )

        # A PULL REQUEST'S CHECKS (v1.406.0 part 3): a coding session that
        # opened a pull request has its checks watched; a failure is fixed in
        # that session, reviewed by a cloud reviewer, then pushed (routes/
        # ci_watch). Each pass reports ITS OWN outcome on
        # loop_health["ci_watch"]; no pull request costs one indexed read.
        from .routes.ci_watch import ci_loop as _ci_loop

        bg_tasks["ci_watch"] = asyncio.create_task(
            _ci_loop(_app.state.d, lambda ok, exc: _tick("ci_watch", ok, exc))
        )

        # RECAPS OF FINISHED WORK (v1.492.0, vision plan leap 3, Phase 2): a
        # chat or coding session quiet for ten minutes gets a short recap,
        # checked against its own record (workmap/recap). At most ONE model
        # call a pass; with nothing to recap a pass is one indexed read. Each
        # pass reports ITS OWN outcome on loop_health["work_recaps"]; switched
        # off pops the row (off is neither failing nor healthy).
        from ..workmap.recap import recap_loop as _recap_loop

        bg_tasks["work_recaps"] = asyncio.create_task(
            _recap_loop(
                platform,
                lambda ok, exc: _tick("work_recaps", ok, exc),
                on_off=lambda: loop_health.pop("work_recaps", None),
            )
        )

        # THE NIGHT REVIEW (17-a, build-out plan R1.8): inside the night
        # window, while Iron Jarvis is idle, ONE pass a night looks at
        # yesterday's records and runs the right suggestion maker for each
        # problem, through the night budget (improve/budget: never pay per
        # use, under 70% of each account, at most night_review_requests a
        # night). A look every 5 minutes; off, not answered yet or outside the
        # window, a look reads no table. Each look reports ITS OWN outcome on
        # loop_health["night_review"]; off pops the row.
        from ..improve.night_review import review_loop as _review_loop

        bg_tasks["night_review"] = asyncio.create_task(
            _review_loop(
                _app.state.d,
                lambda ok, exc: _tick("night_review", ok, exc),
                on_off=lambda: loop_health.pop("night_review", None),
            )
        )

        # SEARCH BY MEANING (next leaps 16-a, build-out plan R2.11): one look
        # 120 s after start, then paced (30 s while rows still wait to be read
        # again with the chosen search model, 200 a pass; else up to an hour,
        # woken sooner by a switch), paused while a chat reply is written, off
        # the loop. Never answered: it looks for search models (and measures
        # the first) at most once a day, so the offer can wait on Improvements.
        # Each pass reports on loop_health["meaning_search"].
        from ..memory.meaning import meaning_loop as _meaning_loop

        bg_tasks["meaning_search"] = asyncio.create_task(
            _meaning_loop(_app.state.d, lambda ok, exc: _tick("meaning_search", ok, exc))
        )

        # BY MONTH AND BY YEAR (next leaps 04-d, build-out plan R5.3): a
        # confirmed client's month and year lines counted from the record
        # (no model call), rewritten only when what they count changed. One
        # look 300 s after start, then once a day, at most 20 clients a pass
        # (60 s apart while more wait), paused while a chat reply is
        # written, off the loop. Each pass reports on loop_health["rollups"].
        from ..workmap.rollups import rollup_loop as _rollup_loop

        bg_tasks["rollups"] = asyncio.create_task(
            _rollup_loop(_app.state.d, lambda ok, exc: _tick("rollups", ok, exc))
        )

        # YOUR OWN MODELS SET THEMSELVES UP (the intelligence plan, release 9):
        # a model of the user's own used for the first time is tried while the
        # PC is idle — one at a time, made-up text only, cut the moment the
        # user types (envelope/autotrial, built in routes/envelope.register).
        # A look every 30 s reads three small things off the loop. Each look
        # reports on loop_health["model_trials"].
        # Release 9 review: a model guided before this start is still guided
        # on its first reply (its state is read into memory, off the loop).
        _warm = getattr(platform.providers, "load_guided_states", None)
        if callable(_warm):
            bg_tasks["guided_states"] = asyncio.create_task(asyncio.to_thread(_warm))
        _trials = getattr(_app.state.d, "auto_trials", None)
        if _trials is not None:
            bg_tasks["model_trials"] = asyncio.create_task(
                _trials.run_forever(lambda ok, exc: _tick("model_trials", ok, exc))
            )

        # CLIENTS IN YOUR FOLDERS (v1.499.0, vision plan leap 3, Phase 3):
        # names in the work record's own folder names that look like clients
        # wait for ONE answer each (workmap/clients/detect). No model call, no
        # file read. The first pass 120 s after start, then every 30 min, off
        # the loop; time from an injected clock and sleep. Each pass reports
        # ITS OWN outcome on loop_health["work_clients"]; switched off pops
        # the row. It never raises.
        from ..workmap.clients.detect import clients_loop as _clients_loop

        bg_tasks["work_clients"] = asyncio.create_task(
            _clients_loop(
                platform,
                clock=time.monotonic,
                sleep=asyncio.sleep,
                on_tick=lambda ok, exc: _tick("work_clients", ok, exc),
                on_off=lambda: loop_health.pop("work_clients", None),
            )
        )

        # SUGGESTIONS FROM YOUR OWN RECORD (next leaps 03-a, build-out plan
        # R3.1): every 4 hours (the first pass 10 minutes after start), with
        # no model, Iron Jarvis withdraws waiting suggestions that are no
        # longer true and leaves at most notice_max_per_day new ones (open
        # items that waited, work that did not finish) on Improvements, with
        # a quiet bell row. No pass under Emergency stop; off the loop; time
        # from an injected clock and sleep. Each pass reports ITS OWN outcome
        # on loop_health["work_notices"]; switched off pops the row.
        from ..motivation.notices import notices_loop as _notices_loop

        # 03-c review: the mail and the calendar each have their OWN row: a
        # source that is on but cannot be read (a refused sign-in, a dead
        # calendar link) says so on the bell and Status, with the reason;
        # read again, the row is fine; switched off, it goes.
        def _notice_source(src: str, why: "str | None") -> None:
            if src == "mail":
                if why is None:
                    loop_health.pop("notice_mail", None)
                else:
                    _tick("notice_mail", not why, OSError(why) if why else None)
            elif src == "calendar":
                if why is None:
                    loop_health.pop("notice_calendar", None)
                else:
                    _tick("notice_calendar", not why, OSError(why) if why else None)

        bg_tasks["work_notices"] = asyncio.create_task(
            _notices_loop(
                platform,
                clock=time.monotonic,
                sleep=asyncio.sleep,
                on_tick=lambda ok, exc: _tick("work_notices", ok, exc),
                on_off=lambda: loop_health.pop("work_notices", None),
                on_source=_notice_source,
            )
        )

        # SHARE MY PROFILE WITH BUILD (v1.306.0): when a switch is on, bring
        # its block up to date — on a timer THREAD (poke returns at once), so
        # boot never waits on a file write.
        _profile_share = getattr(platform, "profile_share", None)
        if _profile_share is not None:
            _profile_share.poke()

        # C2-08: preload persisted MCP reach continuity off the event loop at
        # boot so chat turns never do sync disk I/O on the loop.
        try:
            from ..mcp import reach as _mcp_reach_boot

            if getattr(getattr(platform, "config", None), "home", None):
                await asyncio.to_thread(_mcp_reach_boot.RECENT.load, platform.config.home)
        except Exception:  # noqa: BLE001 — boot never fails on continuity preload
            log.debug("mcp reach preload failed", exc_info=True)

        # Expose the arm functions + this loop to put_settings (threadpool).
        _live_rearm["loop"] = asyncio.get_running_loop()

        # Idea 09 (09-c): "Wait until". The keeper arms every run that waits
        # until something (a restart loses none: the run's own record holds
        # the wait) and carries each on when it is due; its loop runs only
        # while a wait is parked. Resumes go through the managed runner.
        try:
            from ..workflows.waits import WaitKeeper

            _wait_keeper = WaitKeeper(
                platform, orchestrator,
                spawn=lambda rid, coro: orchestrator.spawn_managed(rid, coro),
                on_tick=lambda ok, exc: _tick("wait_until", ok, exc),
            )
            platform.wait_keeper = _wait_keeper
            _wait_keeper.start(_live_rearm["loop"])
        except Exception:  # noqa: BLE001 — a boot never fails on this
            log.exception("the Wait until keeper did not start")
        # Leap 08-c: a goal wakes when what it waits for happens. The waker
        # arms the hub from the goals' own records (a restart loses none);
        # its loop runs only while an active goal watches a web page or
        # holds a start. Tries go through the managed runner.
        try:
            from ..goals.wake import GoalWaker

            _goal_waker = GoalWaker(
                platform,
                spawn=lambda name, coro: orchestrator.spawn_managed(name, coro),
                on_tick=lambda ok, exc: _tick("goal_wake", ok, exc),
            )
            platform.goal_waker = _goal_waker
            _goal_waker.start(_live_rearm["loop"])
        except Exception:  # noqa: BLE001 — a boot never fails on this
            log.exception("the goal waker did not start")
        # Comm thread appends can happen from sync route threads — hand the
        # store this loop so chat.thread_updated still publishes from there.
        comm_thread_store.set_loop(_live_rearm["loop"])

        # "This PC" destination (v1.118.0): DesktopChannel.send runs in sync
        # route threads, so its sink schedules the bus publish onto THIS loop
        # thread-safely. The dashboard's bridge turns the comm.desktop event
        # into a native OS toast via the Electron preload.
        from ..comm.channels import DesktopChannel

        def _desktop_sink(title: str, message: str) -> None:
            loop = _live_rearm.get("loop")
            if loop is None:
                raise RuntimeError("Iron Jarvis is not running yet")
            asyncio.run_coroutine_threadsafe(
                platform.event_bus.publish(
                    "comm.desktop", {"title": title, "message": message}
                ),
                loop,
            )

        DesktopChannel.sink = staticmethod(_desktop_sink)
        _live_rearm["autonomy"] = _arm_autonomy
        _live_rearm["sentinels"] = _arm_sentinels
        _live_rearm["calendar"] = _arm_calendar
        _live_rearm["fleet"] = _arm_fleet

        def _arm_browser() -> None:
            """Re-read ``browser_access`` and drop the paired socket when it is off.

            Runs on the loop via ``_live_rearm`` (PUT /settings hops it there). A
            capability the user just switched off that kept driving their real
            Chrome until the next restart is the one failure this switch exists to
            prevent, so the enforcement is a DISCONNECT, not a flag other code is
            trusted to consult. Never raises: a settings save must not 500 because
            a browser was already gone.
            """
            browser = getattr(platform, "browser", None)
            if browser is None:
                return
            try:
                if str(getattr(platform.config, "browser_access", "off")).strip() == "off":
                    asyncio.ensure_future(browser.disconnect())
            except Exception:  # noqa: BLE001 - a settings save never fails on this
                log.debug("browser re-arm skipped", exc_info=True)

        _live_rearm["browser"] = _arm_browser

        # Next leaps 11-a: THE PHONE'S DOOR. A second server inside this
        # process (phone/door.py), on ``phone_port``, open only while
        # ``phone_access`` is on (off by default) and only to Tailscale. A
        # settings change re-arms it here (settings/writer ``phone``), with
        # no restart. It reports its own state: running, failing in words
        # (a port another program holds), or nothing while it is off.
        from ..phone.door import PhoneDoor

        def _tick_phone(_name: str, ok: Any, err: BaseException | None = None) -> None:
            if ok is None:
                loop_health.pop("phone_door", None)
            else:
                _tick("phone_door", bool(ok), err)

        _phone_door = PhoneDoor(platform, _app, tick=_tick_phone)
        platform.phone_door = _phone_door

        _phone_applies: set[asyncio.Future[Any]] = set()

        def _arm_phone() -> None:
            fut = asyncio.ensure_future(_phone_door.apply())
            _phone_applies.add(fut)  # held until it ends (the loop keeps a weak one)
            fut.add_done_callback(_phone_applies.discard)

        _live_rearm["phone"] = _arm_phone
        if bool(getattr(platform.config, "phone_access", False)):
            _arm_phone()

        # Two-way comm inbound poller — the receive leg. The task is ALWAYS
        # created (v1.136.0 live re-arm) but each pass re-checks
        # poller.enabled() and IDLES when no channel is inbound-enabled +
        # credentialed — so enabling two-way from the Channels page starts
        # polling within one interval, NO RESTART (the old boot-only gate
        # meant a runtime toggle silently did nothing until restart). With
        # nothing enabled the pass is a cheap in-memory check: zero network,
        # zero sessions — the same posture the boot-only gate gave tests +
        # default installs. Disable the whole loop via IRONJARVIS_INBOUND=off
        # (the env kill-switch still gates task CREATION, unchanged).
        inbound_task = None
        if os.environ.get("IRONJARVIS_INBOUND", "on").strip().lower() not in {
            "0", "false", "no", "off",
        }:

            async def _inbound_loop() -> None:
                # 15s default (was 3s): a 3s short-poll is ~28,800 round-trips/day that
                # keep a laptop's event loop from idling; 15s stays responsive for an
                # inbound message while cutting idle wakeups ~5x. Override for faster.
                try:
                    interval = max(
                        1, int(os.environ.get("IRONJARVIS_INBOUND_INTERVAL", "15"))
                    )
                except ValueError:
                    interval = 15
                await asyncio.sleep(20)  # let boot settle before the first poll
                while True:
                    try:
                        # Idle-sleep re-arm: the enabled() verdict is LIVE —
                        # POST/DELETE /comm/channels changes what the next
                        # pass sees without touching this task.
                        if inbound_poller.enabled():
                            # v1.231.0 (AE8): a refused token comes back as an
                            # error row, not an empty batch — tick honestly.
                            ok, why = inbound_poller.poll_verdict(
                                await inbound_poller.poll_once()
                            )
                            _tick("inbound", ok, why)
                        else:
                            # v1.433.0 (A11): nothing listens for messages any
                            # more (the channel was turned off or removed) —
                            # not a failing poll. Its last failing row goes.
                            loop_health.pop("inbound", None)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - a poll must never kill the daemon
                        log.exception("inbound comm poll failed")
                        _tick("inbound", False, exc)
                    await asyncio.sleep(interval)

            inbound_poller.resume_background()  # v1.291.0: the flag is per lifespan
            inbound_task = asyncio.create_task(_inbound_loop())

        # Slack SOCKET MODE — two-way Slack with zero internet exposure: the
        # daemon dials OUT (wss://) so no public URL is ever needed. GUARDED:
        # only when a slack channel opted in (inbound_enabled + allowlist +
        # app token), so default installs and tests create nothing. Disable
        # explicitly via IRONJARVIS_SLACK_SOCKET=off.
        # v1.292.0 (platform-04): the CURRENT pump lives in a mutable holder —
        # ``_arm_slack_socket`` swaps it, and shutdown stops whichever is
        # current — so a Slack channel added / re-tokened / removed on the
        # Channels page re-arms live (``_live_rearm["slack"]``), like the
        # inbound poller, autonomy, sentinels, calendar and fleet already do.
        slack_socket: dict[str, Any] = {"task": None, "stop": None}
        if os.environ.get("IRONJARVIS_SLACK_SOCKET", "on").strip().lower() not in (
            "0", "false", "no", "off",
        ):
            from ..comm.slack_socket import SlackSocketMode

            _socket = SlackSocketMode(
                inbound_poller,
                platform.notifier,
                platform.secrets.get,
                lambda: platform.config.comm or {},
                # v1.229.0: health comes from the pump — ok on a real connect,
                # failed (with the reason) on every refused dial or drop.
                on_tick=lambda ok, exc: _tick("slack_socket", ok, exc),
            )

            def _arm_slack_socket(*, settle: float = 0.0) -> None:
                """(Re)start the Socket Mode pump from the CURRENT channel set.

                Runs on the daemon loop: once here at boot, then from POST /
                DELETE /comm/channels via ``_live_rearm["slack"]`` (hopped
                onto the loop the way PUT /settings does). Every arm gets its
                OWN stop Event + task: the previous pump is told to stop and
                cancelled, the new one waits for it to finish before dialling
                (never two pumps on one channel), and ``run()`` re-reads
                ``candidates()`` — the token is read per run, never captured
                once, so an edited app token takes effect without a restart.
                A channel set with no candidate stops the old pump and arms
                nothing (boot with none → no task). Never raises.
                """
                old_task, old_stop = slack_socket["task"], slack_socket["stop"]
                slack_socket["task"] = slack_socket["stop"] = None
                if old_stop is not None:
                    old_stop.set()
                if old_task is not None:
                    old_task.cancel()
                if _live_rearm.get("loop") is None:
                    # Daemon going down (the finally cleared _live_rearm) — a
                    # route re-arm landing here must not start a fresh pump,
                    # whether or not one was running (review: a daemon that
                    # booted with NO Slack channel had an empty holder, so the
                    # old `old_task is not None and` guard let it dial after
                    # the teardown). Boot arms only after "loop" is set.
                    return
                probe_error: BaseException | None = None
                try:  # v1.226.0: a secret read in here must never abort boot
                    _socket_enabled = bool(_socket.enabled())
                except Exception as exc:  # noqa: BLE001 — a probe never breaks boot
                    log.exception("slack socket mode: enabled() probe failed; not armed")
                    _socket_enabled = False
                    probe_error = exc
                if not _socket_enabled and probe_error is not None:
                    # v1.433.0 review: a probe that RAISED is not "off" — a
                    # Slack channel the user turned on could not start. Say so
                    # with the reason; the old pump (if any) still stops, and
                    # its own last report never overwrites this one.
                    _tick("slack_socket", False, probe_error)
                    if old_task is not None:

                        def _say_after(_t: "asyncio.Task[Any]", _err: BaseException = probe_error) -> None:
                            if slack_socket["task"] is None:
                                _tick("slack_socket", False, _err)

                        old_task.add_done_callback(_say_after)
                    return
                if not _socket_enabled:
                    # v1.433.0 (A11): no Slack channel listens any more (turned
                    # off or removed) — that is not a failing socket. Its last
                    # failing row goes now, and again when the old pump has
                    # finished, unless a newer arm started a pump meanwhile.
                    loop_health.pop("slack_socket", None)
                    if old_task is not None:
                        log.info("slack socket mode disarmed")

                        def _forget_after(_t: "asyncio.Task[Any]") -> None:
                            if slack_socket["task"] is None:
                                loop_health.pop("slack_socket", None)

                        old_task.add_done_callback(_forget_after)
                    return
                stop = asyncio.Event()

                async def _slack_socket_loop() -> None:
                    if old_task is not None:
                        await asyncio.wait({old_task})  # the old pump is gone first
                    if settle:
                        await asyncio.sleep(settle)  # let boot settle first
                    try:
                        # No arm-time _tick (v1.229.0): "armed and dialling
                        # out" is not "connected" — the pump ticks on_tick.
                        await _socket.run(stop=stop)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 — never kill the daemon
                        log.exception("slack socket mode loop failed")
                        _tick("slack_socket", False, exc)

                slack_socket["stop"] = stop
                slack_socket["task"] = asyncio.create_task(_slack_socket_loop())
                log.info("slack socket mode (re)armed")

            _arm_slack_socket(settle=15.0)
            _live_rearm["slack"] = _arm_slack_socket
        # ONE line, once, when boot is genuinely done (v1.250.0, S-01):
        # everything above has run and the app is about to serve. Wrapped
        # because the boot's own summary must never become the thing that
        # breaks the boot (the v1.229.0 OBS5 lesson, one layer up).
        _boot_watch.done()
        try:
            from ..core.ids import utcnow

            _boot["total_ms"] = int((time.perf_counter() - _boot_t0) * 1000)
            _boot["at"] = utcnow().isoformat()
            log.info("%s", _boot_line(float(_boot["total_ms"]), _boot["steps_ms"]))
        except Exception:  # noqa: BLE001 — never let the summary abort a boot
            log.debug("boot summary failed", exc_info=True)
        # v1.333.0 (D7): AFTER the boot line, so the boot's own number is not
        # charged for it. One collection now instead of one in every later
        # full pass for the life of the daemon.
        _gc_watch = _freeze_boot_heap()
        try:
            yield
        finally:
            _remove_gc_watch(_gc_watch)  # v1.333.0: before the log closes
            _coding_record_off()  # 28-a: this daemon's checks are no longer heard
            _live_rearm.clear()  # daemon going down — no more live re-arms

            async def _safe_stop(coro, timeout: float, label: str = "") -> None:
                try:
                    await asyncio.wait_for(coro, timeout=timeout)
                except Exception:  # noqa: BLE001 — shutdown never raises
                    if label:
                        log.debug("%s at shutdown failed", label, exc_info=True)

            # 09-c (wait_keeper), Leap 08-c (goal_waker), Next leaps 11-a
            # (phone door): close these doors concurrently BEFORE stopping the
            # session-queue governor so no new work starts while the rest stops.
            _early_doors = []
            _keeper = getattr(platform, "wait_keeper", None)
            if _keeper is not None:
                _early_doors.append(_safe_stop(_keeper.stop(), 5.0))
            _waker = getattr(platform, "goal_waker", None)
            if _waker is not None:
                _early_doors.append(_safe_stop(_waker.stop(), 5.0))
            _early_doors.append(_safe_stop(_phone_door.stop(), 10.0))
            await asyncio.gather(*_early_doors, return_exceptions=True)

            # Stop the session-queue governor FIRST (v1.166.0): cancelling a
            # running session below fires its slot-free hook, which would
            # otherwise promote a parked run and start a brand-new agent run
            # mid-shutdown. shutdown_queue() drains + closes parked coroutines.
            try:
                orchestrator.shutdown_queue()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass

            # DC-P1-5: stop all 5 pre-turn loops concurrently BEFORE cutting
            # turns off (v1.368.0 build_accounts, v1.391.0 build_resume,
            # v1.398.0 night_shift, v1.406.0 ci_watch, v1.422.0 build_app_carry).
            # Cancelling all 5 and draining them in ONE bounded wait cuts up to
            # 25s of serial worst-case latency down to <= 5s while strictly
            # preserving the ordering invariant before daemon chat turns stop.
            _build_resume = bg_tasks.pop("build_resume", None)
            _ci_watch = bg_tasks.pop("ci_watch", None)
            _night_shift = bg_tasks.pop("night_shift", None)
            _hosted_carry = bg_tasks.pop("build_app_carry", None)
            _build_waits = bg_tasks.pop("build_accounts", None)
            _pre_turn_tasks = [
                t for t in (_build_resume, _ci_watch, _night_shift, _hosted_carry, _build_waits)
                if t is not None
            ]
            for _pt in _pre_turn_tasks:
                _pt.cancel()
            # 25-a: a running Merge all stops (its test is killed, the base is
            # not moved) before the loop waits for its worker threads.
            try:
                from .routes.night_land import stop_all as _stop_merges

                _stop_merges()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            # 21-c: so does a fix's proof (its test child is killed, nothing
            # is recorded; it runs again after the next start).
            try:
                from .routes.night import stop_proof as _stop_proof

                _stop_proof(platform)
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            # 25-b: a running Settle it stops (its test is killed, its review
            # cancelled) and puts its branch back.
            try:
                from .routes.night_settle import stop_all as _stop_settles

                _stop_settles()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            if _pre_turn_tasks:
                try:
                    _done_pre, _ = await asyncio.wait(_pre_turn_tasks, timeout=5.0)
                    for _pt in _done_pre:
                        if not _pt.cancelled():
                            try:
                                _pt.exception()
                            except Exception:  # noqa: BLE001
                                pass
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass

            # v1.336.0: daemon-owned chat turns are cut off HERE, with what
            # they wrote saved and an "interrupted" end on their log — not
            # destroyed with the loop, which saved nothing.
            _turn_logs = getattr(platform, "turn_logs", None)
            if _turn_logs is not None and callable(getattr(_turn_logs, "shutdown", None)):
                await _safe_stop(_turn_logs.shutdown(), 5.0)

            # Fast synchronous signal/cancel phase: notify every loop, worker,
            # and background job right away before waiting on teardowns.
            # Whichever pump is CURRENT (a live re-arm may have swapped it).
            if slack_socket["stop"] is not None:
                slack_socket["stop"].set()
            if slack_socket["task"] is not None:
                slack_socket["task"].cancel()
            if inbound_task is not None:
                inbound_task.cancel()
            # v1.291.0 (io-03): phone-started sessions run in the poller's own
            # tracked tasks now; cancel before draining concurrently below.
            try:
                inbound_poller.cancel_background()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            # Media jobs (v1.346.0): cancel running polls before draining.
            _media_jobs_svc = getattr(platform, "media_jobs", None)
            if _media_jobs_svc is not None:
                try:
                    _media_jobs_svc.cancel_all()
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass
            # Idea 33-a: a recording still being heard stops with the daemon.
            try:
                from ..documents import recording_jobs as _rec_jobs

                _rec_jobs.cancel_all()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            _dispatcher_stop.set()
            _curator_stop.set()
            _loop_watch.stop()
            for task in bg_tasks.values():
                task.cancel()
            # v1.311.0: cancel any in-flight MCP pack load.
            if _mcp_task is not None and not _mcp_task.done():
                _mcp_task.cancel()
            # v1.630.0: forget in-memory model-server notes chats.
            try:
                from . import chat_notes as _chat_notes

                _chat_notes.forget_all(getattr(platform, "engine", None))
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass
            _share_svc = getattr(platform, "profile_share", None)
            if _share_svc is not None:
                try:
                    _share_svc.close()
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass
            if compact_task is not None:
                compact_task.cancel()
            if backup_task is not None:
                backup_task.cancel()
            if fts_task is not None:
                fts_task.cancel()
            try:
                platform.scheduler.shutdown()
            except Exception:  # pragma: no cover
                pass
            # v1.370.0 review: Build library idle waits stop with the daemon.
            _library = sys.modules.get("iron_jarvis.harness.library")
            if _library is not None:
                try:
                    _library.shutdown()
                except Exception:  # noqa: BLE001 — shutdown never raises
                    log.debug("build library shutdown failed", exc_info=True)

            # DC-P1-5: run independent post-turn async/thread teardowns
            # concurrently so shutdown fits well within Electron's 5s kill
            # window instead of summing every timeout serially.
            _teardowns = []
            if callable(getattr(fleet_sampler, "stop", None)):
                _teardowns.append(_safe_stop(fleet_sampler.stop(), 5.0))
            if callable(getattr(inbound_poller, "drain", None)):
                _teardowns.append(_safe_stop(inbound_poller.drain(), 5.0))
            if callable(getattr(_media_jobs_svc, "drain", None)):
                _teardowns.append(_safe_stop(_media_jobs_svc.drain(), 5.0))

            async def _stop_second_checks() -> None:
                try:
                    from ..checks import second as _second_checks

                    await _second_checks.shutdown(timeout_s=5.0)
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass

            async def _stop_turn_checks() -> None:
                try:
                    from ..checks import turn as _turn_checks

                    await asyncio.wait_for(_turn_checks.late_writes_done(), timeout=5.0)
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass

            async def _stop_kept_results() -> None:
                try:
                    from ..tools import kept_results as _kept_results

                    await asyncio.wait_for(_kept_results.removals_done(), timeout=5.0)
                except Exception:  # noqa: BLE001 — shutdown never raises
                    pass

            async def _stop_terminals() -> None:
                try:
                    # Snapshot terminals (fresh scrollback) STRICTLY BEFORE
                    # killing them, so an update restart re-opens latest panes.
                    platform.terminals.snapshot()
                except Exception:  # pragma: no cover
                    pass
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(platform.terminals.kill_all), timeout=30.0
                    )
                except Exception:  # pragma: no cover
                    pass

            async def _stop_procs() -> None:
                try:
                    from ..core import procs as _procs

                    await asyncio.wait_for(asyncio.to_thread(_procs.end_all), timeout=10.0)
                except Exception:  # noqa: BLE001 — shutdown never raises
                    log.debug("kept process jobs at shutdown failed", exc_info=True)

            async def _stop_hosted() -> None:
                try:
                    from ..hosted import adopt as _hosted_adopt

                    await asyncio.wait_for(
                        _hosted_adopt.shutdown(platform, keep=bool(getattr(platform, "code_host_keep", False))),
                        timeout=30.0,
                    )
                except Exception:  # noqa: BLE001 — shutdown never raises
                    log.debug("code view shutdown failed", exc_info=True)

            _teardowns.extend((
                _stop_second_checks(),
                _stop_turn_checks(),
                _stop_kept_results(),
                _stop_terminals(),
                _stop_procs(),
                _stop_hosted(),
            ))
            _share_wait_idle = getattr(_share_svc, "wait_idle", None)
            if callable(_share_wait_idle):
                _teardowns.append(
                    _safe_stop(asyncio.to_thread(_share_wait_idle, 5.0), 6.0)
                )
            _iron_proxy_svc = getattr(platform, "iron_proxy", None)
            _iron_proxy_stop = getattr(_iron_proxy_svc, "stop", None)
            if callable(_iron_proxy_stop):
                _teardowns.append(
                    _safe_stop(asyncio.to_thread(_iron_proxy_stop), 20.0, "iron-proxy stop")
                )
            _jb = getattr(platform, "jarvis_browser", None)
            _jb_shutdown = getattr(getattr(_jb, "backend", None), "shutdown", None)
            if callable(_jb_shutdown):
                _teardowns.append(
                    _safe_stop(
                        asyncio.to_thread(_jb_shutdown),
                        20.0,
                        "closing the Jarvis browser",
                    )
                )
            _codex = sys.modules.get("iron_jarvis.providers.adapters.codex_native.session")
            if _codex is not None and callable(getattr(getattr(_codex, "POOL", None), "stop_all", None)):
                _teardowns.append(
                    _safe_stop(
                        asyncio.to_thread(_codex.POOL.stop_all),
                        30.0,
                        "codex sessions",
                    )
                )
            _claude_live = sys.modules.get("iron_jarvis.providers.adapters.claude_native.live")
            if _claude_live is not None and callable(getattr(_claude_live, "stop_all", None)):
                _teardowns.append(
                    _safe_stop(
                        asyncio.to_thread(_claude_live.stop_all),
                        30.0,
                        "claude-cli live sessions",
                    )
                )

            async def _stop_claude_t() -> None:
                _claude_t = sys.modules.get("iron_jarvis.providers.adapters.claude_native.transport")
                if _claude_t is not None:
                    try:
                        await asyncio.wait_for(_claude_t.drain_teardowns(), timeout=15.0)
                    except Exception:  # noqa: BLE001 — shutdown never raises
                        log.debug("claude-cli teardowns at shutdown failed", exc_info=True)

            _teardowns.append(_stop_claude_t())

            async def _stop_build_prewarm() -> None:
                _build_mod = sys.modules.get("iron_jarvis.daemon.routes.build")
                if _build_mod is not None and callable(getattr(_build_mod, "shutdown_prewarm_tasks", None)):
                    try:
                        await _build_mod.shutdown_prewarm_tasks(timeout_s=1.0)
                    except Exception:  # noqa: BLE001 — shutdown never raises
                        log.debug("build prewarm shutdown failed", exc_info=True)

            _teardowns.append(_stop_build_prewarm())

            async def _stop_active_swarms() -> None:
                _swarm_rt_mod = sys.modules.get("iron_jarvis.harness.swarm_runtime")
                if _swarm_rt_mod is not None and callable(
                    getattr(_swarm_rt_mod, "shutdown_active_swarms", None)
                ):
                    try:
                        await _swarm_rt_mod.shutdown_active_swarms(timeout_s=5.0)
                    except Exception:  # noqa: BLE001 — shutdown never raises
                        log.debug("active swarm shutdown failed", exc_info=True)

            _teardowns.append(_stop_active_swarms())
            async def _stop_mcp_clients() -> None:
                _mcp_tools_mod = sys.modules.get("iron_jarvis.mcp.tools")
                if _mcp_tools_mod is not None and callable(
                    getattr(_mcp_tools_mod, "close_all_live_clients", None)
                ):
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(_mcp_tools_mod.close_all_live_clients),
                            timeout=5.0,
                        )
                    except Exception:  # noqa: BLE001 — shutdown never raises
                        log.debug("closing live MCP clients at shutdown failed", exc_info=True)
                _mcp_reach_mod = sys.modules.get("iron_jarvis.mcp.reach")
                if _mcp_reach_mod is not None and callable(
                    getattr(getattr(_mcp_reach_mod, "RECENT", None), "flush", None)
                ):
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(_mcp_reach_mod.RECENT.flush, 2.0),
                            timeout=3.0,
                        )
                    except Exception:  # noqa: BLE001 — shutdown never raises
                        log.debug("flushing mcp reach at shutdown failed", exc_info=True)

            _teardowns.append(_stop_mcp_clients())
            _repl = getattr(platform, "repl", None)
            if _repl is not None and callable(getattr(_repl, "dispose_all", None)):
                _teardowns.append(_safe_stop(_repl.dispose_all(), 10.0, "repl dispose"))
            br = getattr(getattr(platform, "computeruse", None), "browser", None)
            if br is not None and callable(getattr(br, "aclose", None)):
                _teardowns.append(_safe_stop(br.aclose(), 10.0))

            await asyncio.gather(*_teardowns, return_exceptions=True)

            # DC-P0-1: drain async EventBus delivery workers (notifier,
            # outbound webhooks) and flush the batched EventRecord writer
            # BEFORE optimizing/checkpointing SQLite and disposing the engine.
            _bus = getattr(platform, "event_bus", None)
            if _bus is not None and hasattr(_bus, "close"):
                await _safe_stop(asyncio.to_thread(_bus.close, 3.0), 4.0, "event bus drain")
            try:
                from ..core.db import shutdown_event_batcher as _shutdown_event_batcher

                await _safe_stop(
                    asyncio.to_thread(_shutdown_event_batcher, platform.engine),
                    3.0,
                    "event batcher shutdown",
                )
            except Exception:  # noqa: BLE001 — shutdown never raises
                log.debug("event batcher shutdown failed", exc_info=True)
            # DC-P0-4: update SQLite planner statistics right before
            # checkpointing the WAL and releasing pooled connections.
            try:
                _optimize_sqlite(platform.engine)
            except Exception:  # noqa: BLE001 — shutdown never raises
                log.debug("sqlite optimize at shutdown failed", exc_info=True)
            # v1.226.0: last, once nothing above can write any more — checkpoint
            # the WAL, then release every pooled connection. Each best-effort.
            try:
                _checkpoint_wal(platform.engine)
            except Exception:  # noqa: BLE001 — shutdown never raises
                log.debug("wal checkpoint at shutdown failed", exc_info=True)
            try:
                platform.engine.dispose()
            except Exception:  # noqa: BLE001 — shutdown never raises
                pass

    from .route_cache import CachedAPIRoute

    app = FastAPI(title="Iron Jarvis", version=__version__, lifespan=lifespan)
    app.router.route_class = CachedAPIRoute
    # Optional bearer-token auth (env IRONJARVIS_TOKEN) — required for a public
    # deployment; no-op locally.
    from .auth import (
        BodyLimitMiddleware,
        ErrorEnvelopeMiddleware,
        HostOriginGuardMiddleware,
        NoStoreMiddleware,
        TokenAuthMiddleware,
    )

    # FIRST = innermost (add_middleware stacks outermost-last), so the JSON 500
    # it produces passes back OUT through CORSMiddleware and gets its headers.
    # Without this, an unhandled error is served by ServerErrorMiddleware —
    # outside CORS — and the browser cannot read it, so every 500 in the app
    # surfaced to the user as "daemon offline". See the class docstring.
    app.add_middleware(ErrorEnvelopeMiddleware)

    app.add_middleware(TokenAuthMiddleware)  # inner: token check
    # Reject an oversized request body (413) before it is buffered — DoS guard.
    # ADDED HERE, INSIDE CORS, DELIBERATELY (v1.195.0). It used to be added after
    # the CORS block, which made it OUTERMOST-but-one, so its 413 went back to the
    # browser with NO access-control-allow-origin — the browser then refuses to
    # let the page read the response at all, `fetch` rejects, and `lib/api.ts`
    # maps that to `ApiError(status=0)`, which every page renders as "daemon
    # offline". That is the identical failure ErrorEnvelopeMiddleware above was
    # written to fix, and it went unnoticed because the guard only ever fired on
    # a content-length the dashboard never sent. Now that the chunked path is
    # covered too, a user dropping an oversized file would have been told their
    # daemon was down instead of that the file is too big.
    # Still OUTSIDE TokenAuthMiddleware, so an unauthenticated oversized body is
    # refused before the token check and before the body is buffered — the DoS
    # property this guard exists for is unchanged.
    app.add_middleware(BodyLimitMiddleware)
    # v1.230.0 (audit FP1): `Cache-Control: no-store` on every response — 200s,
    # 401/413 from the guards above, the JSON 500 envelope. INSIDE CORS on
    # purpose: the preflight CORSMiddleware answers itself keeps its max-age,
    # which is the whole point (the dashboard dropped its client-side no-store
    # so Chromium can cache that preflight again). See the class docstring.
    # v1.837.0: cheap activity timestamp for idle_trim_loop (1 float write).
    _activity_ref: list[float] = [time.monotonic()]
    app.state.last_activity_ref = _activity_ref

    @app.middleware("http")
    async def _track_activity(request, call_next):
        if request.url.path != "/health":
            _activity_ref[0] = time.monotonic()
        return await call_next(request)

    app.add_middleware(NoStoreMiddleware)
    # CORS: default to loopback dashboard origins ONLY (never wildcard, since the
    # daemon is RCE-by-design); a public deployment sets IRONJARVIS_CORS_ORIGINS.
    _origins = os.environ.get("IRONJARVIS_CORS_ORIGINS", "").strip()
    # PATCH is required for the autonomy goal controls (PATCH /autonomy/goals/{id} — the
    # per-goal dial + pause/activate). Without it the browser preflight fails and
    # the call surfaces as a misleading "daemon offline".
    _methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    # ETag is not a CORS-safelisted response header: without exposing it the
    # dashboard's `res.headers.get("etag")` reads null cross-origin and the
    # /sessions 304 path (v1.230.0, FP3) silently never engages.
    _expose = ["ETag", "X-IJ-Trace-Id"]
    if _origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[o.strip() for o in _origins.split(",") if o.strip()],
            allow_methods=_methods,
            allow_headers=["*"],
            expose_headers=_expose,
        )
    else:
        # A browser can only present a loopback Origin from a locally-served page,
        # so any loopback origin may read responses; evil.com cannot.
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
            allow_methods=_methods,
            allow_headers=["*"],
            expose_headers=_expose,
        )
    # OUTERMOST (added last): reject non-loopback Host (DNS rebinding) + untrusted
    # cross-origin browser requests (drive-by RCE) before anything — covers WS.
    app.add_middleware(HostOriginGuardMiddleware)

    # Exception handling: an endpoint that raises an UNHANDLED error should return
    # a clean, actionable message — input/parse errors as 400, everything else as a
    # logged 500 — instead of an opaque "Internal Server Error". The input-error
    # types are registered as SPECIFIC handlers so they're served by Starlette's
    # ExceptionMiddleware WITHOUT an ERROR-level "Exception in ASGI application"
    # traceback (a routine bad-TOML/unknown-name 400 shouldn't spam the log); only
    # genuinely-unexpected exceptions hit the Exception handler + log.exception.
    import json as _json
    import tomllib as _tomllib

    from fastapi.responses import JSONResponse

    async def _input_error(request: Request, exc: Exception):  # noqa: ANN202
        # Owner decision 6 (v1.529.0): one plain sentence, never
        # "<ClassName>: <text>" (``_input_error_words``); still 400.
        return JSONResponse(status_code=400, content={"detail": _input_error_words(exc)})

    for _exc_type in (ValueError, KeyError, _tomllib.TOMLDecodeError, _json.JSONDecodeError):
        app.add_exception_handler(_exc_type, _input_error)

    async def _provider_failed(request: Request, exc: Exception):  # noqa: ANN202
        # Owner decision 6 (v1.529.0): a one-shot's 502 answers its plain
        # words as ``detail`` and the provider's own text as ``technical``
        # (``ProviderFailedHTTP``), the chat lane's 502 shape.
        return JSONResponse(
            status_code=exc.status_code,  # type: ignore[attr-defined]
            content=exc.body(),  # type: ignore[attr-defined]
            headers=getattr(exc, "headers", None),
        )

    app.add_exception_handler(ProviderFailedHTTP, _provider_failed)

    async def _local_only_refused(request: Request, exc: Exception):  # noqa: ANN202
        # LOCAL ONLY (v1.332.0): nothing was sent because the chat is local
        # only. ONE shape on every route a local-only chat can reach — POST
        # /chat, compaction, follow-ups, share/remember/crystallize, the panel,
        # session escalation: HTTP 409 {detail, code: "local_only", provider,
        # model}, so the dashboard can offer "send to X once" from any of them.
        return JSONResponse(status_code=409, content=exc.payload())  # type: ignore[attr-defined]

    app.add_exception_handler(_egress.LocalOnlyRefused, _local_only_refused)

    from ..agents.orchestrator import EmergencyStopOn as _EmergencyStopOn

    async def _emergency_stop_refused(request: Request, exc: Exception):  # noqa: ANN202
        # EMERGENCY STOP (v1.351.0, G13): a route door that starts unattended
        # work (a goal's Run now, Rerun of a schedule-made session, a desktop
        # reply that hands a phone thread to an agent) answers the switch's
        # own sentence as a 409 — never "internal error [err_…]:
        # EmergencyStopOn: …". Doors that already turn a refused start into a
        # recorded failure (reflex rows, workflow steps) never reach here.
        return JSONResponse(
            status_code=409, content={"detail": str(exc), "code": "emergency_stop"}
        )

    app.add_exception_handler(_EmergencyStopOn, _emergency_stop_refused)

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):  # noqa: ANN202
        # v1.226.0 (contract C4): pydantic's list-of-dicts detail rendered as
        # "[object Object]" in every dashboard error note. Flatten it to the
        # STRING shape every other error envelope in this app uses:
        # "<field>: <msg>; <field>: <msg>" (the leading body/query/path token
        # of each location is dropped — it names the transport, not the field).
        parts: list[str] = []
        for err in exc.errors():
            loc = [str(x) for x in (err.get("loc") or ())]
            if loc and loc[0] in ("body", "query", "path", "header", "cookie"):
                loc = loc[1:]
            parts.append(f"{'.'.join(loc) or 'request'}: {err.get('msg', 'invalid')}")
        return JSONResponse(
            status_code=422, content={"detail": "; ".join(parts) or "invalid request"}
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):  # noqa: ANN202
        # Same envelope as ErrorEnvelopeMiddleware (err_ id in detail + log).
        from .auth import record_unhandled_fault_async, unhandled_error_response

        await record_unhandled_fault_async(request, exc)
        return unhandled_error_response(request, exc)

    app.state.platform = platform
    app.state.orchestrator = orchestrator
    # Reflex Loop: the webhook handler + reflex routes reach these via app.state.
    app.state.reflex_router = reflex_router
    # Also reachable from platform-bound tools (v1.122.0): the agent-facing
    # webhook_add must install a reflex-firing handler like the route does.
    platform.reflex_router = reflex_router
    # Leap 05-a: the start hub, and the two starts a folder or a download
    # makes. Both reach the hub of the router app.state holds NOW (a test that
    # swaps the router swaps the hub) on the daemon's loop (set by lifespan;
    # before it runs, nothing is started: a file waits, a download is let go).
    from ..triggers import starts as _starts

    def _current_hub() -> Any:
        return _starts.hub_for(getattr(app.state, "reflex_router", None))

    def _current_loop() -> Any:
        return _live_rearm.get("loop")

    platform.start_hub = reflex_router.start_hub
    if platform.sentinels is not None:
        platform.sentinels.rule_fire = _starts.file_rule_fire(
            _current_hub, _current_loop, mark_seen=platform.sentinels.mark_rule_seen,
        )
    platform.event_bus.add_handler(_starts.download_handler(_current_hub, _current_loop))
    # Leap 05-b: "when another task fails". A run or a workflow that ended
    # short, and a schedule's fire once its row records how it went, each
    # send ONE run_ended signal to the hub on the daemon's loop.
    platform.event_bus.add_handler(_starts.run_ended_handler(_current_hub, _current_loop))
    platform.schedule_ended = _starts.schedule_ended_signal(_current_hub, _current_loop)
    app.state.command_interpreter = command_interpreter
    # v1.136.0 messaging surfaces: reachable for tests + diagnostics (the
    # routes go through ``d``; TestClient callers only have app.state).
    app.state.inbound_poller = inbound_poller
    app.state.comm_thread_store = comm_thread_store
    app.state.pending_prompt_store = pending_prompt_store
    # Background session tasks are registered on the orchestrator keyed by
    # session_id (a strong ref preventing premature GC, and the handle the
    # cancel endpoint uses). Exceptions are surfaced (logged), not swallowed.
    # v1.166.0: routed through the orchestrator's concurrency governor —
    # under `max_concurrent_sessions` (0 = unlimited, the default) this is
    # byte-identical to the old create_task+register; at the limit the run is
    # parked FIFO and the session marked QUEUED. Returns None when parked.
    def _spawn_bg(session_id: str, coro) -> "asyncio.Task | None":
        return orchestrator.spawn_managed(session_id, coro)

    # The Reflex Router launches its long-running actions through the daemon's
    # background task launcher (now that it exists), so a webhook POST returns
    # immediately while the bound workflow/session runs in the background.
    reflex_router.spawn_bg = _spawn_bg

    # PENDING PROMPTS: the poller's answer path — the exact atomic-claim +
    # background-resume semantics of POST /workflows/runs/{id}/answer, with
    # the resume launched through the same _spawn_bg the route uses.
    async def _answer_parked_run(run_id: str, answer: str) -> dict[str, Any]:
        from ..comm.prompts import answer_parked_run

        return await answer_parked_run(platform, orchestrator, _spawn_bg, run_id, answer)

    inbound_poller.answer_run = _answer_parked_run

    def _visible_providers() -> list[dict[str, Any]]:
        """Provider health with the internal 'mock' offline model hidden.

        'mock' is the load-bearing offline fallback + the autopromote sentinel,
        so it stays in the ENGINE — but it must not surface as a selectable
        model/tile in the UI (pickers, connections, the switcher). Filtered here
        (and in /models + /connections) rather than removed from the registry.

        v1.232.0 (audit R4): each row also carries the router's breaker
        state — ``circuit: {open, retry_in_s}`` — so the composer can say
        "in cooldown, retry in N s" BEFORE the user types, the same words
        the refusal uses. Additive; never fails the health answer."""
        rows = [p for p in platform.providers.health() if p.get("provider") != "mock"]
        from ..providers.cli_auth import CLI_BINARIES, SIGN_IN_FIX

        for row in rows:
            try:
                row["circuit"] = platform.router.health.circuit(str(row.get("provider") or ""))
            except Exception:  # noqa: BLE001 — health must never fail
                pass
            # v1.310.0 (W2-3): a subscription-CLI row also carries the remedy
            # in the user's words, so the wizard's "I already pay" door can
            # say how to sign in (or that the tool isn't installed) instead
            # of "Rescan" forever. Static text -- nothing is spawned here;
            # installed/signed_in come from the cached probe in health().
            binary = CLI_BINARIES.get(str(row.get("provider") or ""))
            if binary:
                row["sign_in_fix"] = SIGN_IN_FIX.get(binary, "")
                row.setdefault("installed", False)
                row.setdefault("signed_in", None)
            # v1.353.0 (G34): the ollama row says whether Ollama answers on
            # THIS PC with a model to use -- even before its address is
            # saved, which is exactly when the one press can save it. The
            # cached probe only (providers/ollama_seen: never blocks, nothing
            # spawned); a stale answer refreshes behind this read.
            if row.get("provider") == "ollama":
                try:
                    from ..providers import ollama_seen

                    found = ollama_seen.state(getattr(platform.config, "ollama_base_url", None))
                    row["detected"] = bool(found.has_model)
                    # v1.449.0 (readiness Wave C, item 21): the two facts
                    # under "detected", so the first-run door can grey its
                    # download step until Ollama is on this PC and say
                    # "running but has no model yet" instead of "not seen".
                    row["installed"] = bool(found.installed)
                    row["running"] = bool(found.running)
                except Exception:  # noqa: BLE001 — health must never fail
                    row["detected"] = False
                    row["installed"] = False
                    row["running"] = False
                # v1.353.0 integrate: whether the user saved an Ollama
                # address (a config read). A saved address that does not
                # answer is "not answering there" -- never "Get Ollama", which
                # the one press would not act on (it never overwrites it).
                row["address_saved"] = bool(
                    (getattr(platform.config, "ollama_base_url", None) or "").strip()
                )
            # v1.358.0 (lane 8D): the custom row names LM Studio / llama.cpp
            # answering on THIS PC while the model-server slot is free -- what
            # ONE press (POST /onboarding/use-model {provider: key}) connects
            # and chooses, so the chat's connect doors, the first-run wizard
            # and the suggestion chip offer them where they offer a detected
            # Ollama. The cached probe only (providers/local_servers_seen:
            # never blocks, a stale answer refreshes behind this read).
            if row.get("provider") == "custom":
                try:
                    from ..providers import local_servers_seen

                    row["detected_servers"] = local_servers_seen.health_field(platform.config)
                except Exception:  # noqa: BLE001 — health must never fail
                    row["detected_servers"] = []
        return rows

    # --- Chat (direct conversation — frontier-chat parity) -----------------

    # The built-in catalog now lives in personas/builtins.py (v1.144.0) so the
    # agent runtime + round table can resolve the user's default persona too —
    # a dict local to this factory was reachable only from HTTP routes. Same
    # object, same `d._PERSONAS` exposure: nothing downstream changes.
    _PERSONAS: dict[str, dict[str, str]] = BUILTIN_PERSONAS

    # The inbound poller's full-chat turns resolve personas from the SAME
    # builtin defaults POST /chat uses (constructed above, before this dict
    # existed — completed here).
    inbound_poller.personas = _PERSONAS

    # --- Voice (server-side dictation fallback) ---------------------------
    # The dashboard prefers the browser's Web Speech engine (free, streaming),
    # but the packaged Electron app has none — these endpoints give the desktop
    # app working dictation via a connected transcription-capable backend.

    _VOICE_MAX_BYTES = 25 * 1024 * 1024  # OpenAI's audio upload cap

    def _voice_backend() -> tuple[str, str, str | None] | None:
        """First available speech-to-text backend as (label, url, api_key).

        Preference order: (1) a DEDICATED transcription endpoint
        (``voice_transcribe_base_url`` — a real whisper server, separate from the
        chat endpoint); (2) an OpenAI API KEY, ONLY when the owner picked
        OpenAI for voice (a ChatGPT OAuth token is deliberately NOT used — the
        audio API rejects account tokens); (3) the ``custom`` chat endpoint
        (works ONLY if it actually serves /v1/audio/transcriptions with a
        whisper model — an Ollama LLM endpoint does not). None = no backend,
        be honest.

        DICTATION STAYS ON THIS PC UNLESS PICKED (v1.502.0, north-star 2.12,
        the owner's decision D9): an OpenAI key in the vault was added for
        chat, not for voice. It reaches dictation only when the owner chose
        it for voice (``config.voice_backend == "openai"``; any other value,
        or none, is "on this PC"), so the bundled offline model wins
        (``routes/voice.voice_capability``).
        """
        def _v1(raw: str) -> str:
            u = raw.strip().rstrip("/")
            if u.endswith("/chat/completions"):
                u = u[: -len("/chat/completions")]
            if not u.endswith("/v1"):
                u += "/v1"
            return u

        # (1) dedicated STT endpoint wins — the self-hosted-whisper path.
        stt = (getattr(platform.config, "voice_transcribe_base_url", None) or "").strip()
        if stt:
            try:
                skey = platform.secrets.get("voice_transcribe_key")
            except Exception:  # noqa: BLE001
                skey = None
            # No key of its own: the key saved for THIS server, when it is one
            # the user saved (the custom gateway serving speech too). The
            # gateway-key review: this used to take the custom endpoint's key
            # whatever server the speech endpoint was — another machine, or a
            # cloud service — and send it there.
            if not skey:
                skey = _saved_key_for(stt)
            return ("stt", _v1(stt) + "/audio/transcriptions", skey)
        # (2) OpenAI key — only when OpenAI was picked for voice (D9).
        if _voice_choice() == "openai":
            try:
                key = platform.secrets.get("openai_api_key")
            except Exception:  # noqa: BLE001 - vault miss = not available
                key = None
            if key:
                return ("openai", "https://api.openai.com/v1/audio/transcriptions", key)
        # (3) the custom chat endpoint (may or may not serve transcription).
        base = (getattr(platform.config, "custom_base_url", None) or "").strip()
        if base:
            return ("custom", _v1(base) + "/audio/transcriptions", _custom_slot_key())
        return None

    def _voice_choice() -> str:
        """The voice backend the owner picked (v1.502.0, D9): ``"openai"``
        when OpenAI was chosen for dictation, else ``""`` — on this PC (the
        offline model), the default. Read live off the config
        (``voice_backend``); a missing or unreadable value is "on this PC".
        Never raises."""
        try:
            raw = str(getattr(platform.config, "voice_backend", "") or "")
        except Exception:  # noqa: BLE001
            return ""
        return "openai" if raw.strip().lower() == "openai" else ""

    def _custom_slot_key() -> str | None:
        """The custom endpoint's saved key through THE one helper (the
        gateway-key fix: ``FleetRegistry.slot_key``), never a second vault
        read. None when there is none or the vault cannot answer."""
        try:
            return platform.fleet.slot_key("custom") or None
        except Exception:  # noqa: BLE001
            return None

    def _saved_key_for(url: str) -> str | None:
        """The saved key of the endpoint that IS *url*'s server
        (``FleetRegistry.key_for_url``), else None — a key only ever goes to
        the server it was saved for."""
        try:
            return platform.fleet.key_for_url(url) or None
        except Exception:  # noqa: BLE001
            return None

    # --- Bundled OFFLINE speech-to-text (Vosk streaming) --------------------
    # A fully local, real-time dictation backend that ships WITH the desktop app:
    # no API key, no server, no internet. The renderer streams 16 kHz mono PCM
    # over /voice/stream and gets live partial + final text back — the same feel
    # as the browser's speech engine, which the packaged Electron app can't use.
    # OFF unless a model is present (vosk installed + a model dir), so the default
    # source install + the offline test suite are untouched.
    _vosk_state: dict[str, Any] = {}

    def _vosk_model_path() -> str | None:
        """Directory of the bundled/configured Vosk model, or None.

        Delegates to :func:`iron_jarvis.voice.vosk_model_path` — the single
        source of truth shared with the onboarding checklist (v1.197.0). The
        logic used to live inline here, which let the checklist's own copy
        drift into telling desktop users to buy an OpenAI key for a voice
        feature that already worked offline. One function, two callers, no
        second copy to shadow it."""
        from ..voice import vosk_model_path

        return vosk_model_path(platform.config)

    def _vosk_model() -> Any:
        """Lazily load + cache the Vosk model (~1s, ~40 MB RAM). None when
        unavailable (vosk not installed / no model) — the streaming path then
        reports unavailable and nothing else in the daemon is affected."""
        path = _vosk_model_path()
        if not path:
            return None
        if _vosk_state.get("model") is not None and _vosk_state.get("path") == path:
            return _vosk_state["model"]
        try:
            import vosk

            vosk.SetLogLevel(-1)
            model = vosk.Model(path)
        except Exception:  # noqa: BLE001 — missing native lib / bad model dir
            log.exception("vosk model load failed for %r", path)
            return None
        _vosk_state.update(model=model, path=path)
        return model

    # --- Living documents (§reports that stay fresh) -----------------------

    async def _regenerate_livedoc(doc_id: str) -> dict[str, Any]:
        """Regenerate one living doc: prompt → model → rewrite the SAME file."""
        from datetime import datetime, timezone

        from ..core.ids import utcnow as _now
        from ..core.models import LiveDocRecord
        from ..documents.writers import write_document
        from ..providers.adapters.base import LLMMessage

        def _load_doc() -> Any:  # DC-P0-6: SQLite read off the event loop
            with session_scope(platform.engine) as db:
                return db.get(LiveDocRecord, doc_id)

        doc = await asyncio.to_thread(_load_doc)
        if doc is None:
            raise HTTPException(status_code=404, detail="no such living document")
        provider = doc.provider or platform.config.default_provider
        model = doc.model or platform.config.default_model
        adapter = platform.providers.get(provider, model)
        system = (
            "You maintain a LIVING DOCUMENT that is regenerated on a schedule. "
            "Produce the complete, current content as clean markdown ('# ' title "
            "first). Today is "
            + datetime.now(timezone.utc).strftime("%Y-%m-%d")
            + ". Output ONLY the document."
        )
        try:
            resp, _p, _m = await _one_shot_complete(
                provider, adapter, system=system,
                messages=[LLMMessage(role="user", content=doc.prompt[:8000])],
                named=bool(doc.provider),  # v1.502.0: the document's own pick
            )
            out_dir = platform.config.home / "livedocs"
            import re as _re

            slug = _re.sub(r"[^a-zA-Z0-9_-]+", "-", doc.name.lower()).strip("-") or "doc"
            path = out_dir / f"{slug}.{doc.format}"
            doc_body = resp.text or "(empty)"

            def _write_and_mark() -> None:  # DC-P0-6: disk write + SQLite commit off the loop
                out_dir.mkdir(parents=True, exist_ok=True)
                write_document(path, doc_body)
                with session_scope(platform.engine) as db:
                    row = db.get(LiveDocRecord, doc_id)
                    row.path = str(path)
                    row.updated_at = _now()
                    row.last_error = ""
                    db.add(row)
                    db.commit()

            await asyncio.to_thread(_write_and_mark)
            return {"id": doc_id, "path": str(path), "ok": True}
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — record the failure honestly
            # Third plan G23 (RB12's sweep): the page and the 502 read a plain
            # sentence; the raw text goes to the log (``plain_failure``).
            from ..core.failures import plain_failure

            err_text = plain_failure(_LIVEDOC_FAILED, exc)[:300]

            def _mark_failed() -> None:  # v1.226.0: SQLite write off the loop
                with session_scope(platform.engine) as db:
                    row = db.get(LiveDocRecord, doc_id)
                    if row is not None:
                        row.last_error = err_text
                        db.add(row)
                        db.commit()

            await asyncio.to_thread(_mark_failed)
            raise HTTPException(status_code=502, detail=err_text)

    app.state.regenerate_livedoc = _regenerate_livedoc  # for the schedule handler

    # --- Skills (§23) -----------------------------------------------------

    def _rescan_skills() -> dict[str, int]:
        """Rebuild the skill registry IN PLACE from every source and return a
        per-source tally. Shared by boot-adjacent create/rescan endpoints."""
        platform.skills.repopulate(
            platform.config.home, getattr(platform.config, "extra_skill_paths", None)
        )
        counts: dict[str, int] = {}
        for s in platform.skills.list():
            counts[s.source] = counts.get(s.source, 0) + 1
        return counts

    # --- LLM Connections (API key + OAuth2/PKCE) --------------------------

    #: A sane default model per provider, used when auto-promoting the FIRST real
    #: connection away from the out-of-box "mock" default (see _maybe_autopromote).
    from ..providers.manager import GEMINI_DEFAULT_MODEL

    _PROMOTE_DEFAULT_MODEL = {
        "anthropic": "claude-opus-4-8",
        "openai": "gpt-4o-mini",
        # v1.355.0 (G46): the adapter's own default -- gemini-1.5-flash was
        # retired, so connecting a key, "Use for answers" and the first-
        # connect autopromote all wrote an id whose first chat 404'd.
        "google": GEMINI_DEFAULT_MODEL,
        "xai": "grok-4-1-fast",
        "openrouter": "openrouter/auto",
    }

    def _maybe_autopromote_default(provider: str) -> bool:
        """If the default provider is still the offline "mock" when the first REAL
        provider connects, promote that provider (+ a matching default model) so a
        "Default" session uses a real model instead of silently faking output.
        Returns True if it promoted."""
        cfg = platform.config
        if provider == "mock" or cfg.default_provider != "mock":
            return False
        # Only INFERENCE providers may become the default — connecting a
        # non-LLM service (Pixio, a storage source) must never hijack routing.
        try:
            if provider not in platform.providers._factories:  # noqa: SLF001
                return False
        except Exception:  # noqa: BLE001 — be conservative, don't promote
            return False
        # v1.445.0: an API name served THROUGH a sign-in (no key of its own)
        # gets the plan's own default, never a fixed API id the plan may not
        # run (Codex refuses gpt-4o-mini). A stored key keeps the table.
        try:
            through_sign_in = bool(platform.providers.inherited_from(provider))
        except Exception:  # noqa: BLE001 — keep the old pairing on a fault
            through_sign_in = False
        model = (
            "subscription"
            if through_sign_in
            else _PROMOTE_DEFAULT_MODEL.get(provider, cfg.default_model)
        )
        w = getattr(platform, "config_writer", None)
        if w is not None:
            w.apply({"default_provider": provider, "default_model": model}, actor="autopromote")
        else:
            cfg.default_provider = provider
            cfg.default_model = model
            _persist_config(["default_provider", "default_model"])
        return True

    # One live loopback listener per provider (see connections/loopback.py) —
    # restarted on every new flow, self-expiring on TTL.
    _loopback_servers: dict[str, Any] = {}

    # --- Computer use (opt-in; gated by allowlists + human approval) ------

    def _cu_status() -> dict[str, Any]:
        p = platform.computeruse.policy
        return {
            "enabled": p.enabled,
            "domain_allowlist": list(p.domain_allowlist),
            "action_allowlist": list(p.action_allowlist),
            "isolation": getattr(p, "isolation", "isolated"),
            "max_steps": p.max_steps,
            "max_retries": p.max_retries,
            "pending_approvals": len(platform.computeruse.approvals.pending()),
        }

    # --- One-shot completion utilities (terminal assist / builders) -------

    def _failover_candidates(
        exclude: str, *, pick_pays: "bool | None" = None,
        left_out: "list[str] | None" = None,
    ):
        """Ordered, identity-deduped list of AVAILABLE real adapters to absorb a
        one-shot call, sharing the router's CLI-first arbitrage order (import
        ``_FAILOVER_ORDER`` — single source of truth) with the DEFAULT provider
        bumped first. Includes the subscription CLIs (claude-cli/codex-cli/
        grok-cli — $0 marginal) that the old hardcoded list omitted. Never mock.

        Dedup is by RESOLVED provider identity (not the requested name), so the
        inherited alias (openai→codex-cli) that ``exclude`` maps to is skipped.

        MONEY (v1.424.0, the owner's decision D1): a pay-per-use candidate
        (``providers/billing.py``, the one definition the router reads) is
        offered ONLY when the call's own pick was itself pay per use.
        ``pick_pays`` None reads it off ``exclude``: the demo model (every
        ``_failover_adapter("mock")`` — a background utility whose default is
        the demo model) is not, so it never reaches a key the user never
        chose; a reading that fails reads "not pay per use". Candidates left
        out for that reason are added to ``left_out`` (provider ids), so the
        failure can say so in one sentence."""
        from ..providers import billing as _billing
        from ..providers.router import _FAILOVER_ORDER

        if pick_pays is None:
            pick_pays = exclude != "mock" and _billing.is_pay_per_use(
                exclude, platform.providers, platform.config, unsure=False,
            )

        order = list(_FAILOVER_ORDER)
        dp = platform.config.default_provider
        if dp in order:
            order.remove(dp)
            order.insert(0, dp)
        # Resolve the excluded provider to its ACTUAL adapter identity so the
        # failed provider's inherited alias isn't retried under another name.
        excluded_providers = {exclude}
        try:
            if exclude != "mock" and platform.providers.available(exclude):
                excluded_providers.add(platform.providers.get(exclude).provider)
        except Exception:  # noqa: BLE001
            pass
        out: list[tuple[Any, str]] = []
        seen_ids: set[int] = set()
        seen_providers: set[str] = set()
        # LOCAL ONLY (v1.332.0): under a local-only chat's scope a candidate
        # must stay on this network — the one-message OK covers the provider
        # the user named, never a stand-in. Fleet nodes join the order here
        # (they are this network's machines) so a local-only one-shot still
        # has somewhere to go when the default is a cloud.
        _local_only = _egress.current_scope().on
        if _local_only:
            try:
                order += [n for n in platform.router._fleet_names() if n not in order]
            except Exception:  # noqa: BLE001 — candidate discovery never breaks a call
                pass
        from ..fleet.registry import may_pick_by_itself

        for p in order:
            if p == "mock" or p in excluded_providers or not platform.providers.available(p):
                continue
            if not may_pick_by_itself(p):
                continue  # next leaps 42-a review round 5: never a paired computer's
            try:
                adapter = platform.providers.get(p)
            except Exception:  # noqa: BLE001 — try the next one
                continue
            if (
                id(adapter) in seen_ids
                or adapter.provider in seen_providers
                or adapter.provider in excluded_providers
            ):
                continue
            if _local_only and not _egress.stays_on_this_network(
                adapter.provider, platform.providers, platform.config,
                str(getattr(adapter, "model", "") or ""),
            ):
                continue
            # MONEY (v1.424.0, decision D1): never a pay-per-use stand-in for
            # a pick that was not one. MIRROR NOTE: the router's (A)/(B).
            if not pick_pays and _billing.adapter_pays(
                adapter, platform.providers, platform.config, unsure=True,
            ):
                if left_out is not None and adapter.provider not in left_out:
                    left_out.append(adapter.provider)
                continue
            seen_ids.add(id(adapter))
            seen_providers.add(adapter.provider)
            out.append((adapter, p))
        return out

    def _failover_adapter(exclude: str):
        """The single strongest real provider to absorb a rate-limited one-shot
        call. Returns (adapter, provider) or (None, None). Never picks mock."""
        cands = _failover_candidates(exclude)
        return cands[0] if cands else (None, None)

    def _paid_only_note(exclude: str = "mock") -> str:
        """v1.424.0 review (the owner's decision D1): the refusals at the end of
        a ``_failover_adapter`` hop said "connect a model on the Connections
        page" / "no real model connected" even when a pay-per-use key WAS
        connected and was left out by the money rule — the user went to a page
        that showed it connected. When the hop found nothing BECAUSE of that
        rule, this is " " + the one D1 sentence naming what it did not use
        (``providers/billing.not_moved_sentence``), else "" (byte-identical).
        In memory and cheap (the same walk the hop made). Never raises."""
        try:
            from ..providers.billing import not_moved_sentence

            left: list[str] = []
            if _failover_candidates(exclude, left_out=left):
                return ""
            note = not_moved_sentence(left, platform.providers)
            return f" {note}" if note else ""
        except Exception:  # noqa: BLE001 — wording only
            return ""

    def _one_shot_named(provider: str, named: "bool | None") -> bool:
        """Did the one-shot's CALLER name *provider* (v1.502.0, north-star
        2.14)? The caller says so with ``named``; when it does not, a provider
        that is not the configured default was named (a caller that falls
        back to the default passes the default). Never raises."""
        if named is not None:
            return bool(named)
        p = (provider or "").strip()
        try:
            dp = str(getattr(platform.config, "default_provider", "") or "").strip()
        except Exception:  # noqa: BLE001
            dp = ""
        return bool(p) and p not in ("mock", "auto") and p != dp

    @contextmanager
    def _one_shot_usage_scope():
        """Record one-shot token/cost usage on an ``AgentRun`` row via
        ``eval.call_ledger.note_model_call`` unless the caller already opened
        a ``tool_scope`` or ``counted_scope`` (never double-counting)."""
        from types import SimpleNamespace as _NS

        from ..eval import call_ledger as _call_ledger

        if (
            _call_ledger._SCOPE.get() is not None
            or getattr(platform, "engine", None) is None
        ):
            yield
            return
        ctx = _NS(engine=platform.engine, session_id="one-shot", thread_id="")
        with _call_ledger.tool_scope("one_shot", ctx):
            yield

    async def _one_shot_complete(
        provider: str, adapter, *, system: str, messages, named: "bool | None" = None,
    ):
        """Complete a ONE-SHOT utility call (terminal assist / workflow builder)
        through ``ModelRouter.complete`` whenever backed by a registered
        provider so circuit breakers, ``PROVIDER_HOLD``, failover, and real
        token/cost accounting (``eval.call_ledger``) all apply uniformly.
        Returns (response, used_provider, used_model). Raises a clean
        HTTPException.

        STRICT MODEL PIN (v1.502.0, north-star 2.14): with the pin on, a
        provider the caller NAMED (:func:`_one_shot_named`) answers or the
        call fails, in words that name it — never another provider, as the
        router does for an explicit pick. A move that does happen publishes
        ``provider.failover`` (``{from, to, reason}``, the router's payload),
        so the move is on the record and on the phone like the router's.

        LOCAL ONLY (v1.332.0): under a local-only chat's scope an adapter that
        leaves this network is refused BEFORE the call
        (:class:`~iron_jarvis.providers.egress.LocalOnlyRefused`, which the
        app's handler answers as 409), and the failover candidates below are
        already filtered to this network (``_failover_candidates``)."""
        from ..providers import router as _router_mod
        from ..providers.adapters.base import ProviderError as _ProviderError

        router = platform.router
        primary = getattr(adapter, "provider", "") or provider
        adapter_model = str(getattr(adapter, "model", "") or "")

        _egress.check_egress(
            primary,
            adapter_model,
            manager=platform.providers,
            config=platform.config,
            also=(provider,),
        )
        # Honor PROVIDER_HOLD via ModelRouter before any model call.
        try:
            router._bind_to_hold(primary, adapter_model or None)
        except Exception as hold_exc:
            raise _provider_error_http(hold_exc, platform.providers, primary) from hold_exc

        strict_on = bool(getattr(platform.config, "strict_model_pin", False))
        is_named = _one_shot_named(provider, named)
        is_default = provider == str(getattr(platform.config, "default_provider", "") or "")
        providers_get_genuine = (
            getattr(platform.providers.get, "__func__", None)
            is getattr(type(platform.providers), "get", None)
        )
        router_complete_patched = (
            getattr(router.complete, "__func__", None)
            is not getattr(type(router), "complete", None)
        )
        can_route_via_router = (
            _complete_with_retry is _DEFAULT_COMPLETE_WITH_RETRY
            and providers_get_genuine
            and hasattr(adapter, "provider")
            and (not strict_on or is_named or is_default)
        )
        if can_route_via_router:
            try:
                if platform.providers.available(provider):
                    reg = platform.providers.get(provider, adapter_model or None)
                    if not (
                        reg is adapter
                        or (
                            type(reg) is type(adapter)
                            and getattr(reg, "provider", None) == primary
                        )
                    ):
                        can_route_via_router = False
                else:
                    can_route_via_router = False
            except Exception:  # noqa: BLE001
                can_route_via_router = False

        if can_route_via_router:
            router_provider = None if (not is_named and is_default) else provider
            router_model = adapter_model or None
            router_pin = bool(strict_on and is_named)
            try:
                from ..harness.local_tuning import background_slot_kw, yield_if_local_background

                await yield_if_local_background(platform, primary, adapter_model, timeout_s=2.0)
                with _one_shot_usage_scope():
                    route = await router.complete(
                        provider=router_provider,
                        model=router_model,
                        system=system,
                        messages=messages,
                        tools=[],
                        task_class="one_shot",
                        pin=router_pin,
                        **background_slot_kw(router.complete, primary, adapter_model, platform=platform),
                    )
                if not (
                    router_complete_patched
                    and primary != "mock"
                    and route.provider == "mock"
                ):
                    return route.response, route.provider, route.model
            except _egress.LocalOnlyRefused:
                raise
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001 — map router failure to HTTPException
                refused = _refusal_http(exc, primary, platform.providers)
                if refused is not None:
                    raise refused from exc
                if getattr(exc, "local_refusal", "") or router._refuses_failover(primary, exc):
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
                if strict_on and is_named and _is_transient_provider_error(exc):
                    base = _provider_error_http(exc, platform.providers, primary)
                    who = _egress.friendly_name(primary, platform.providers)
                    raise HTTPException(
                        status_code=base.status_code,
                        detail=(
                            f"{base.detail} Strict model pin is on, so Iron Jarvis"
                            f" didn't move this to another model than {who}."
                        ),
                    ) from exc
                raise _provider_error_http(
                    exc,
                    platform.providers,
                    getattr(exc, "failed_provider", "") or primary,
                ) from exc

        try:
            # Honor ModelRouter's circuit breaker even on the direct-adapter
            # fallback path (used when tests supply an unregistered stand-in or
            # monkeypatch ``_complete_with_retry``).
            if not router.health.allow(primary):
                wait_s = int(math.ceil(router.health.retry_in(primary)))
                raise _ProviderError(
                    f"{primary} is temporarily unavailable (cooldown, retry in {wait_s} s)",
                    status_code=503,
                    transient=True,
                )
            resp = await _complete_with_retry(
                adapter, system=system, messages=messages, tools=[]
            )
            router.health.record_success(primary)
            with _one_shot_usage_scope():
                _router_mod._note_call(adapter, resp)
            return resp, provider, getattr(adapter, "model", None)
        except Exception as exc:  # noqa: BLE001 — classified below
            # v1.378.0 review: a SAFETY REFUSAL is an answer, not an outage —
            # its own sentence, BEFORE the local-endpoint refusal below (which
            # read a local proxy's content filter as "answered with an error"
            # and raised the not-connected banner), and never another provider.
            refused = _refusal_http(exc, primary, platform.providers)
            if refused is not None:
                raise refused from exc
            if not _router_mod.is_no_failover(exc) and router.health.allow(primary):
                router.health.record_failure(primary)
            refusal = router._refuses_failover(primary, exc)
            if refusal:
                await router._publish_not_connected(primary, None, kind=refusal)
                raise HTTPException(
                    status_code=502,
                    detail=str(
                        router._unavailable_error(primary, False, kind=refusal)
                    ),
                ) from exc
            if not _is_transient_provider_error(exc):
                raise _provider_error_http(exc, platform.providers, primary)
            # A BUILD SESSION'S ACCOUNT (v1.368.0 review): a one-shot made
            # inside a Build turn (its automatic compaction) is HELD like the
            # turn itself — the router holds the turn (``held``), so the hold
            # is repeated here. A pinned account or held model that failed is
            # surfaced, never handed to another provider the session did not
            # choose.
            if _pin_armed():
                raise _provider_error_http(exc, platform.providers, primary)
            # STRICT MODEL PIN (v1.502.0, north-star 2.14): a provider the
            # caller named answers or the call fails — by name, never moved.
            if strict_on and is_named:
                base = _provider_error_http(exc, platform.providers, primary)
                who = _egress.friendly_name(primary, platform.providers)
                raise HTTPException(
                    status_code=base.status_code,
                    detail=(
                        f"{base.detail} Strict model pin is on, so Iron Jarvis"
                        f" didn't move this to another model than {who}."
                    ),
                ) from exc
            # MONEY (v1.424.0, the owner's decision D1): the pick is the
            # adapter this one-shot was handed (the default, or the stand-in
            # ``_failover_adapter`` chose for a demo-model default — itself
            # never pay per use unless the pick was); pay-per-use candidates
            # stay out unless it was one, and the failure says which.
            from ..providers import billing as _billing

            _pick_pays = _billing.adapter_pays(
                adapter, platform.providers, platform.config, unsure=False,
            )
            _left_out: list[str] = []
            for alt, alt_provider in _failover_candidates(
                provider, pick_pays=_pick_pays, left_out=_left_out,
            ):
                alt_actual = getattr(alt, "provider", "") or alt_provider
                if not router.health.allow(alt_actual):
                    continue
                try:
                    resp = await _complete_with_retry(
                        alt, system=system, messages=messages, tools=[]
                    )
                except Exception as aexc:  # noqa: BLE001 — try the next candidate
                    # v1.378.0 review: a candidate that DECLINES ends it —
                    # the request is never handed on until one accepts.
                    # MIRROR NOTE (lock-step): the router's (A)/(B).
                    declined = _refusal_http(
                        aexc, alt_actual, platform.providers,
                    )
                    if declined is not None:
                        raise declined from aexc
                    if not _router_mod.is_no_failover(aexc):
                        router.health.record_failure(alt_actual)
                    continue
                router.health.record_success(alt_actual)
                with _one_shot_usage_scope():
                    _router_mod._note_call(alt, resp)
                # v1.502.0 (north-star 2.14): the move is on the record, in
                # the router's own event and payload. A bus fault never
                # loses the answer.
                try:
                    from ..providers.router import failure_reason

                    await platform.event_bus.publish(
                        EventType.PROVIDER_FAILOVER,
                        {
                            "from": primary,
                            "to": alt_actual,
                            "reason": failure_reason(exc),
                        },
                    )
                except Exception:  # noqa: BLE001
                    log.debug("one-shot failover event failed", exc_info=True)
                return resp, alt_provider, getattr(alt, "model", None)
            # Every connected provider is rate-limited: surface the ORIGINAL error
            # — plus, when pay-per-use models were left out (v1.424.0), the
            # one sentence that says so.
            _billing.mark_left_out(exc, _left_out)
            raise _provider_error_http(exc, platform.providers, primary)

    # --- Skill learning (v1.135.0): distill glue + proposal event ---------

    def _skill_distill_complete():
        """The REAL-provider ``complete`` callable a skill distill sweep rides,
        or ``None`` when only the offline mock is available. Crystallize's
        honest-mock rule: a fabricated skill draft would poison future runs, so
        mock-only installs get None (the handler skips silently; the manual
        route 400s honestly). The returned callable goes through
        ``_one_shot_complete`` — retry-on-transient + cross-provider failover,
        the one-shot hard rule."""
        from ..providers.adapters.mock import MockLLMAdapter

        provider = platform.config.default_provider
        model = platform.config.default_model
        try:
            adapter = platform.providers.get(provider, model)
        except Exception:  # noqa: BLE001 — fall through to failover
            adapter = None
        if adapter is None or isinstance(adapter, MockLLMAdapter):
            adapter, provider = _failover_adapter("mock")
        if adapter is None:
            return None

        from ..providers.adapters.base import LLMMessage

        async def _complete(system: str, prompt: str) -> str:
            resp, _p, _m = await _one_shot_complete(
                provider,
                adapter,
                system=system,
                messages=[LLMMessage(role="user", content=prompt)],
                named=False,  # the default or a stand-in: nobody named it
            )
            return resp.text or ""

        return _complete

    def _compaction_complete(provider: str = "", model: str = ""):
        """The ``complete`` callable context COMPACTION rides (v1.153.0), or
        ``None`` when only the offline mock is available.

        Same honest-mock rule as ``_skill_distill_complete`` and for a sharper
        reason: a compaction summary is injected into the SYSTEM prompt of every
        later turn, so mock prose would not merely be useless, it would be read
        back as an authoritative account of the conversation. With no real model
        the caller keeps the deterministic recap, which is exactly what shipped
        before this feature existed.

        Returns ``async (system, user) -> (text, provider, model)`` so the
        record can attribute the summary to the model that actually wrote it —
        including after a cross-provider failover.
        """
        from ..providers.adapters.mock import MockLLMAdapter
        from ..providers.hold import current_hold

        # A Build turn's hold BINDS (v1.372.0 review): a helper's run asks for
        # its compaction with no provider, and the summary of its transcript
        # is written by the session's model, never the configured default.
        _hold = current_hold()
        # v1.502.0 (north-star 2.14): the caller named the provider (Strict
        # model pin holds it); the default or a stand-in below is not named.
        _named = bool((provider or "").strip())
        if (
            not (provider or "").strip()
            and _hold is not None and _hold.provider and _hold.provider != "auto"
        ):
            provider, model = _hold.provider, (model or _hold.model)
        prov = (provider or "").strip() or platform.config.default_provider
        mdl = (model or "").strip() or platform.config.default_model
        try:
            adapter = platform.providers.get(prov, mdl)
        except Exception:  # noqa: BLE001 — fall through to failover
            adapter = None
        if adapter is None or isinstance(adapter, MockLLMAdapter):
            if _pin_armed():
                # A Build turn on its ONE account (v1.368.0 review): the
                # summary is written by the turn's own model or by nobody
                # (the deterministic recap keeps the job), never a stand-in.
                return None
            adapter, prov = _failover_adapter("mock")
            _named = False
        if adapter is None:
            return None
        # LOCAL ONLY (v1.332.0): under a local-only chat's scope the summary
        # is written by a model on this network or by nobody — refused by
        # name HERE (the manual compact answers 409; the turn's automatic one
        # swallows it and keeps the deterministic recap). The failover pick
        # above is already filtered to this network.
        _egress.check_egress(
            getattr(adapter, "provider", "") or prov,
            str(getattr(adapter, "model", "") or ""),
            manager=platform.providers, config=platform.config, also=(prov,),
        )

        from ..providers.adapters.base import LLMMessage

        async def _complete(system: str, user: str):
            from ..eval import call_ledger as _call_ledger

            with _call_ledger.counted_scope():
                resp, used_provider, used_model = await _one_shot_complete(
                    prov,
                    adapter,
                    system=system,
                    messages=[LLMMessage(role="user", content=user)],
                    named=_named,
                )
            # v1.516.0 (second review L3): the call's usage, kept for the
            # caller that bills it (``chat_turn.bill_summary``). The return
            # shape stays ``(text, provider, model)`` for every caller.
            _complete.last_usage = dict(getattr(resp, "usage", None) or {})
            return (resp.text or ""), (used_provider or prov), (used_model or mdl)

        _complete.last_usage = None
        return _complete

    # The agent runtime compacts its own transcript mid-run and cannot reach
    # the deps object, so the factory is published on the PLATFORM. A bare
    # AgentRuntime in a unit test finds nothing here and skips compaction.
    platform._compaction_complete = _compaction_complete

    def _publish_skill_proposal(record) -> None:
        """``on_proposal`` callback: publish ``skill.proposal_created`` so the
        dashboard event feed + Notifications routing can deliver it.
        Best-effort: normally called on the daemon loop (the distill sweep is
        an asyncio task), falls back to the lifespan loop for a foreign-thread
        caller, and drops silently when no loop exists (bare create_app in
        unit tests — the engine logs callback failures itself)."""
        from ..core.events import EventType

        coro = platform.event_bus.publish(
            EventType.SKILL_PROPOSAL_CREATED,
            {
                "proposal_id": record.id,
                "kind": record.kind,
                "skill_name": record.skill_name,
                # status "approved" means the explicit auto-approve setting
                # already wrote the skill to disk — the alert should say so.
                "auto": record.status == "approved",
            },
        )
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            loop = _live_rearm.get("loop")
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(coro, loop)
            else:
                coro.close()  # no loop to publish on — best-effort by design

    if platform.skill_learning is not None:
        platform.skill_learning.on_proposal = _publish_skill_proposal

    # LOCAL ONLY (v1.502.0, north-star 2.6): the phone alerts read a Local
    # only run's session row (or chat) for an event the bus did not stamp —
    # a run finished at boot after a restart, a chat's finished answer.
    try:
        if getattr(platform.notifier, "engine", None) is None:
            platform.notifier.engine = platform.engine
    except Exception:  # noqa: BLE001 — a bare platform keeps the stamp alone
        pass

    def _on_skill_session_completed(event: Any) -> None:
        """SESSION_COMPLETED → schedule a distill sweep (the _on_livedoc_event
        precedent: a SYNC bus handler that schedules async work). Fully guarded
        so it can never break the event bus. Under a mock-only install the
        sweep exits before any model call — never fabricate. Overlapping
        sweeps are debounced by the engine itself."""
        try:
            from ..core.events import EventType

            etype = getattr(event, "type", None) or (
                event.get("type") if isinstance(event, dict) else None
            )
            if etype != EventType.SESSION_COMPLETED:
                return
            engine_ = getattr(platform, "skill_learning", None)
            if engine_ is None:
                return
            if not bool(getattr(platform.config, "skill_learning_enabled", True)):
                return

            async def _sweep() -> None:
                try:
                    complete = _skill_distill_complete()
                    if complete is None:
                        return  # mock-only — candidates keep queueing offline
                    await engine_.distill_candidates(complete)
                except Exception:  # noqa: BLE001 — a sweep must never surface
                    log.exception("skill distill sweep failed")

            # Sync handlers run off the loop (bus._dispatch → to_thread), so
            # hop onto the daemon loop thread-safely; without one (bare
            # create_app in unit tests) skip silently — _on_livedoc_event's rule.
            try:
                asyncio.get_running_loop().create_task(_sweep())
            except RuntimeError:
                loop = _live_rearm.get("loop")
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(_sweep(), loop)
        except Exception:  # noqa: BLE001 — the bus must survive any handler
            log.exception("skill-learning session handler failed")

    platform.event_bus.add_handler(_on_skill_session_completed)

    # --- Workflows (§24, §25) ---------------------------------------------

    async def _build_workflow(
        description: str,
        provider: str = "",
        model: str = "",
        name: str = "",
        current: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Turn a natural-language ``description`` into a saved ``{name, steps}``
        workflow via an agent. Shared by the chat builder and the
        terminal-session → workflow bridge."""
        import json as _json

        from ..providers.adapters.base import LLMMessage

        # v1.502.0 (north-star 2.14): a provider the caller NAMED is held by
        # Strict model pin; the default (or a stand-in below) is not.
        _named = bool((provider or "").strip())
        provider = provider or platform.config.default_provider
        model = model or platform.config.default_model
        try:
            adapter = platform.providers.get(provider, model)
        except Exception as exc:  # noqa: BLE001
            # Third plan G23 (RB12's sweep): the provider's own sentence when
            # it wrote one, else a plain one that names it (never the raw
            # exception text; that goes to the log).
            from ..core.failures import plain_failure

            _gone = _egress.peer_gone_name(provider, platform.providers)
            if _gone:
                # 42-a review round 7: a model a paired computer no longer
                # shares, by the computer's name (routes/chat._model_unusable).
                from ..providers.failure_words import peer_gone_words

                raise HTTPException(status_code=400, detail=(
                    f"{peer_gone_words(_gone)} Pick another model and try again."
                )) from None
            raise HTTPException(status_code=400, detail=plain_failure(
                f"{_egress.friendly_name(provider, platform.providers) or 'That model'}"
                " can't be used right now."
                " Pick another model and try again.",
                exc,
            ))
        # Honest offline hint: when the RESOLVED adapter is the built-in offline
        # mock (a fresh/SIMULATED install) and no real provider exists to fail
        # over to, say "connect a model" instead of building a fabricated
        # workflow (and later blaming the reply). Checking the resolved adapter
        # — not the provider NAME — keeps an explicitly supplied working adapter
        # (as tests inject) on the normal path.
        from ..providers.adapters.mock import MockLLMAdapter

        if isinstance(adapter, MockLLMAdapter):
            # ADOPT the failover adapter, don't merely test for one. This copy
            # used to bind the pair to ``_alt_*`` and then call the MOCK anyway,
            # so an install with a real provider connected but ``default_provider
            # = "mock"`` fed the request to the mock, whose non-JSON reply 422s
            # with "try rephrasing" — blaming the user while a working provider
            # sat unused. The sibling routes (share_chat_thread /
            # crystallize_chat_thread / _skill_distill_complete /
            # _compaction_complete) all reassign; this one had drifted.
            adapter, provider = _failover_adapter("mock")
            _named = False
            if adapter is None:
                raise HTTPException(
                    status_code=400,
                    detail="connect a model on the Connections page to build workflows"
                    + _paid_only_note(),
                )

        # Idea 09 (09-a): a step may also be a tool call, a question, a
        # notice, or one of the two blocks (the ONE text every door that
        # lets a model write a workflow uses). The repair round below says it
        # too, so a restated workflow keeps its blocks (review 4).
        kinds_and_blocks = (
            "A step's `kind` may be agent (the default), tool (`tool` + `args`, "
            "no model), ask (`message`: the run waits for the user) or notify "
            "(`message`). " + _blocks_for_models()
        )
        system = (
            "You design Iron Jarvis workflows. A workflow is a repeatable, ordered "
            "list of steps. Respond with ONLY a JSON object (no prose, no code "
            "fence) of the exact shape: "
            '{"name": "kebab-case-name", "description": "one line", '
            '"steps": [{"name": "Step name", "agent": "builder", "task": '
            '"a clear instruction for this step", "tool": null}]}. '
            "agent MUST be one of: builder, planner, researcher, reviewer, "
            "supervisor. Keep tasks concrete and self-contained. Prefer 2-6 steps. "
            + kinds_and_blocks
        )
        user = f"Create a workflow for this request:\n\n{description}"
        if current:
            user += (
                "\n\nRefine THIS existing workflow (return the full updated "
                f"workflow):\n{_json.dumps(current)}"
            )
        resp, _used_provider, _used_model = await _one_shot_complete(
            provider,
            adapter,
            system=system,
            messages=[LLMMessage(role="user", content=user)],
            named=_named,
        )

        # Extract the workflow JSON from the reply (string-aware; tolerant of
        # stray prose, fenced blocks, and braces inside step text), and pass
        # the steps through the SAME sanitizer chat's draft card uses — one
        # hardened shape (deduped names, bounded fields, the engine's own
        # kind/on_failure vocabularies) whichever door a workflow came in by.
        from .chat_turn import _sanitize_draft

        from ..core.jsonish import loads_object

        def _steps_from(text: str) -> list[dict[str, Any]]:
            # Model output is almost JSON: the ONE recovery parser reads it
            # (idea 09, review 4), so a trailing comma after a For each's
            # inner step is not "no workflow" and a second model call.
            wf_obj = loads_object(text or "")
            if wf_obj is None:  # no parseable object (garbled/truncated)
                return []
            draft = _sanitize_draft(
                {"name": wf_obj.get("name") or name or "x", "steps": wf_obj.get("steps")}
            )
            if draft is None:
                return []
            _steps_from.obj = wf_obj  # type: ignore[attr-defined]
            return draft["steps"]

        _steps_from.obj = {}  # type: ignore[attr-defined]
        steps = _steps_from(resp.text or "")
        if not steps:
            # ONE REPAIR ROUND (v1.225.0). Local models answer the design
            # prompt with a numbered list or an explanation first, then the
            # JSON — or only the list. Hand the reply back and ask for the
            # exact shape once, instead of 422-ing "try rephrasing" at the
            # user, whose phrasing was never the problem. The repair is
            # deterministic in intent: it may only RESTATE what the reply
            # already said, never add steps.
            repair_system = (
                "Convert the workflow described below into ONLY a JSON object "
                "(no prose, no code fence) of the exact shape "
                '{"name": "kebab-case-name", "description": "one line", '
                '"steps": [{"name": "Step name", "agent": "builder", "task": '
                '"instruction", "tool": null}]}. agent MUST be one of: builder, '
                "planner, researcher, reviewer, supervisor. "
                + kinds_and_blocks
                + " Keep every step the text describes, and every If or For "
                "each with the steps inside it; add none."
            )
            try:
                resp2, _p2, _m2 = await _one_shot_complete(
                    provider,
                    adapter,
                    system=repair_system,
                    messages=[LLMMessage(role="user", content=(resp.text or "")[:8000])],
                    named=_named,
                )
                steps = _steps_from(resp2.text or "")
            except Exception:  # noqa: BLE001 — the repair is best-effort
                steps = []
        if not steps:
            raise HTTPException(
                status_code=422,
                detail=(
                    "the model did not return a valid workflow (no steps could be "
                    "read from its reply, even after asking it to restate them as "
                    "JSON) — try again, or describe the steps one per line"
                ),
            )
        wf = _steps_from.obj  # type: ignore[attr-defined]

        from ..workflows.store import WorkflowStore

        # Unique name: refinement (explicit ``name``) upserts the SAME workflow;
        # a fresh generated name that collides is suffixed -2/-3… (never clobbers
        # a saved workflow — the "generated-workflow" fallback included).
        store = WorkflowStore(platform.engine)
        explicit = bool(name)
        wf_name = _unique_workflow_name(
            store, name or wf.get("name") or "generated-workflow", explicit
        )
        wf_desc = str(wf.get("description") or description)[:200]

        # The intelligence plan, release 3: these steps were written by a
        # model, and this route saves them. The one check every door that
        # saves makes (``workflows/checks.step_problem``) is made here too,
        # so a step that cannot work is said now and nothing is saved.
        from ..workflows.checks import step_problem
        from ..workflows.validate import count_steps

        # Off the loop: the check reads what listens on this PC (09-c).
        problem = await asyncio.to_thread(step_problem, steps, platform)
        if problem:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"the workflow the model wrote has a step that cannot work ({problem}); "
                    "nothing was saved. Try again, or describe the steps one per line"
                ),
            )
        store.save(wf_name, steps, description=wf_desc)
        return {
            "name": wf_name,
            "description": wf_desc,
            "steps": steps,
            "reply": f"Built **{wf_name}** with {count_steps(steps)} step(s). Loaded into the editor — tweak and Run when ready.",
        }

    # --- Motivation Layer (the pulse): standing goals + proposals ---------

    def _goal_view(g) -> dict[str, Any]:
        return {
            "id": g.id, "text": g.text, "source": g.source, "category": g.category,
            "priority": g.priority, "autonomy_level": g.autonomy_level,
            "status": g.status, "action_budget": g.action_budget,
            "spend_budget": g.spend_budget, "actions_taken": g.actions_taken,
            "tokens_spent": g.tokens_spent,
            "last_acted_at": g.last_acted_at.isoformat() if g.last_acted_at else None,
            "created_at": g.created_at.isoformat(),
        }

    def _proposal_view(p) -> dict[str, Any]:
        return {
            "id": p.id, "goal_id": p.goal_id, "title": p.title,
            "rationale": p.rationale, "action": p.decoded_action(), "risk": p.risk,
            "source": p.source, "status": p.status, "session_id": p.session_id,
            "tokens": p.tokens, "created_at": p.created_at.isoformat(),
            # Next leaps 03-a: a suggestion from the record says its kind.
            "kind": getattr(p, "kind", "") or "",
        }

    def _persist_config(keys: list[str], *, actor: str = "system") -> None:
        """Persist whitelisted config keys to the project config.toml via
        ConfigWriter (lock + atomic write + config.changed SSE sync)."""
        w = getattr(platform, "config_writer", None)
        if w is not None:
            w.persist_collection(keys, actor=actor)
            return
        cfg = platform.config
        persist_config_values(cfg.home, {k: getattr(cfg, k, None) for k in keys})

    # --- Sentinels (always-on watchers): suggest-only, never act ----------

    def _sentinel_view(s) -> dict[str, Any]:
        return {
            "id": s.id, "name": s.name, "kind": s.kind,
            "config": s.decoded_config(), "task": s.task,
            "agent_type": s.agent_type, "risk": s.risk, "enabled": s.enabled,
            "last_checked_at": s.last_checked_at.isoformat() if s.last_checked_at else None,
            # v1.231.0 (audit AE7): "root unreachable since <t>" / scan error.
            "last_error": getattr(s, "last_error", None),
            "created_at": s.created_at.isoformat(),
            # Idea 39 (39-a): the chat it reports to ("" = none).
            "chat_thread_id": str(getattr(s, "chat_thread_id", "") or ""),
            # Leap 05-a: a watcher that STARTS a rule (its folder is the rule's).
            "mode": str(getattr(s, "mode", "") or "suggest"),
            "rule_id": str(getattr(s, "rule_id", "") or ""),
        }

    # --- Communication channels -------------------------------------------

    #: The user-addable channel types + their form fields. ``secret`` fields are
    #: stored ENCRYPTED in the vault (referenced by name); the rest live in
    #: config.comm. This drives the Channels "add" form.
    _CHANNEL_TYPE_FIELDS = {
        "slack": [
            {"key": "webhook_url", "label": "Incoming webhook URL (option A)", "secret": True,
             "help": "Simplest: Slack app → Incoming Webhooks → Add New Webhook. "
                     "Fill EITHER this, OR the bot token + channel below."},
            {"key": "token", "label": "Bot token (option B)", "secret": True,
             "help": "xoxb-… from your Slack app → OAuth & Permissions → Bot User "
                     "OAuth Token. Needs the chat:write scope (see the app "
                     "manifest below — create the app from it in one paste)."},
            {"key": "channel", "label": "Channel (option B)", "secret": False,
             "help": "Where messages go, e.g. #general or a channel ID (C0123…). "
                     "Invite the bot to the channel: /invite @Iron Jarvis."},
            {"key": "signing_secret", "label": "Signing secret (two-way)", "secret": True,
             "help": "App → Basic Information → Signing Secret. UNLOCKS inbound "
                     "events: point Slack's Event Subscriptions request URL at "
                     "/comm/slack/events/<channel-name> (needs a public URL — "
                     "e.g. a Tailscale funnel); Iron Jarvis verifies every "
                     "request against this secret."},
            {"key": "app_id", "label": "App ID (optional)", "secret": False,
             "help": "Basic Information → App ID (A0…). Stored for reference."},
            {"key": "client_id", "label": "Client ID (optional)", "secret": False,
             "help": "Basic Information → Client ID. Stored (vault) for future "
                     "OAuth installs to other workspaces."},
            {"key": "client_secret", "label": "Client secret (optional)", "secret": True,
             "help": "Basic Information → Client Secret. Stored encrypted for "
                     "future OAuth installs."},
            {"key": "verification_token", "label": "Verification token (optional)", "secret": True,
             "help": "Basic Information → Verification Token (legacy — Slack "
                     "deprecates it in favor of the signing secret). Stored "
                     "encrypted."},
            {"key": "app_token", "label": "App-level token (two-way, no exposure)", "secret": True,
             "help": "xapp-… from Basic Information → App-Level Tokens "
                     "(connections:write scope). POWERS SOCKET MODE: Iron Jarvis "
                     "dials OUT to Slack over a WebSocket — two-way DMs with "
                     "ZERO public URL / internet exposure. Enable Socket Mode in "
                     "the app (the manifest below already does)."},
            # Wave C (item 29): the two switches are said in plain words — the
            # page draws them as real toggles (``type: bool``); "(true/false)"
            # and "Set to true" were the wire's words on the screen.
            {"key": "inbound_enabled", "label": "Listen for incoming messages", "secret": False, "type": "bool",
             "help": "Let the people on the allowlist message the bot and get "
                     "Iron Jarvis's replies. Off until you turn it on."},
            {"key": "chat_enabled", "label": "Chat with Iron Jarvis", "secret": False, "type": "bool",
             "help": "Hold a real conversation with Iron Jarvis in your Slack "
                     "messages with the bot — replies remember the thread, and "
                     "the conversation shows up live on the desktop. Turning "
                     "this on also turns listening on when saved."},
            {"key": "allowed_senders", "label": "Allowlist (Slack member IDs)", "secret": False,
             "help": "Comma-separated member IDs (U0123…). Yours: in Slack, click "
                     "your profile picture → Profile → ⋯ → Copy member ID. "
                     "FAIL-CLOSED: an empty allowlist means nobody may message "
                     "Jarvis, so it does not listen at all."},
        ],
        "discord": [
            {"key": "webhook_url", "label": "Webhook URL", "secret": True,
             "help": "Channel → Edit → Integrations → Webhooks."},
        ],
        "telegram": [
            {"key": "token", "label": "Bot token", "secret": True,
             "help": "From @BotFather."},
            {"key": "chat_id", "label": "Chat ID", "secret": False,
             "help": "Your numeric chat id (message @userinfobot to find it)."},
            {"key": "inbound_enabled", "label": "Listen for incoming messages", "secret": False, "type": "bool",
             "help": "Let Iron Jarvis read messages sent to the bot (commands "
                     "like /status, and chat when it is on below). Off until "
                     "you turn it on."},
            {"key": "chat_enabled", "label": "Chat with Iron Jarvis", "secret": False, "type": "bool",
             "help": "Hold a real conversation with Iron Jarvis from this "
                     "destination — replies remember the thread, and the whole "
                     "conversation shows up live on the desktop. Turning this "
                     "on also turns listening on when saved."},
            {"key": "allowed_senders", "label": "Allowlist (Telegram user IDs)", "secret": False,
             "help": "Comma-separated numeric user ids allowed to talk to the "
                     "bot (message @userinfobot to find yours). FAIL-CLOSED: an "
                     "empty allowlist means NOBODY may command or chat."},
        ],
        "email": [
            {"key": "host", "label": "SMTP host", "secret": False, "help": "e.g. smtp.gmail.com"},
            {"key": "port", "label": "SMTP port", "secret": False, "help": "usually 587"},
            {"key": "username", "label": "Username", "secret": False},
            {"key": "password", "label": "Password / app password", "secret": True},
            {"key": "from_addr", "label": "From address", "secret": False},
            {"key": "to_addr", "label": "Send to", "secret": False},
            # v1.446.0 (ease-of-use review item 13): the two-way keys chat's
            # channel_connect / channel_toggle already write, so the page can
            # show them and an edit no longer drops them. EmailChannel.poll
            # reads imap_host (else host) and imap_port (else 993).
            {"key": "imap_host", "label": "IMAP host", "secret": False,
             "help": "e.g. imap.gmail.com — needed only to listen for incoming mail."},
            {"key": "imap_port", "label": "IMAP port", "secret": False, "help": "usually 993"},
            {"key": "inbound_enabled", "label": "Listen for incoming mail", "secret": False, "type": "bool",
             "help": "Let Iron Jarvis read the inbox and act on mail from the "
                     "allowed senders. Off until you turn it on."},
            {"key": "allowed_senders", "label": "Allowlist (email addresses)", "secret": False,
             "help": "Comma-separated From addresses allowed to message Iron Jarvis. "
                     "FAIL-CLOSED: an empty allowlist means nobody may."},
        ],
    }

    # Pre-formatted app manifest (JSON — the format Slack's "Create New App →
    # From an app manifest" editor now expects; it dropped the YAML tab): paste it
    # at api.slack.com/apps and every required scope/setting lands in one step.
    # (Socket Mode is on, so Iron Jarvis dials OUT to Slack — two-way DMs with no
    # public URL; create an App-Level Token with connections:write after install.)
    # v1.444.0: message.channels / message.groups / app_mention + the read and
    # join scopes, so what the user writes in the destination's own channel (and
    # an @mention elsewhere) reaches Jarvis too. With message.im alone a message
    # in #iron-jarvis never left Slack (comm/slack_socket.py says where each one
    # is answered).
    # 10-a: files:read so a file sent to Jarvis can be downloaded (without it
    # Slack answers the download with its sign-in page, said in words), and
    # files:write + interactivity for 10-b (files back, approval buttons), so
    # the app is updated once.
    _CHANNEL_MANIFESTS = {
        "slack": """{
  "display_information": {
    "name": "Iron Jarvis",
    "description": "Notifications and two-way chat from your local Iron Jarvis",
    "background_color": "#0a0c11"
  },
  "features": {
    "app_home": {
      "home_tab_enabled": false,
      "messages_tab_enabled": true,
      "messages_tab_read_only_enabled": false
    },
    "bot_user": {
      "display_name": "Iron Jarvis",
      "always_online": true
    }
  },
  "oauth_config": {
    "scopes": {
      "bot": [
        "app_mentions:read",
        "chat:write",
        "chat:write.public",
        "channels:history",
        "channels:join",
        "channels:read",
        "groups:history",
        "groups:read",
        "im:history",
        "im:write",
        "files:read",
        "files:write"
      ]
    }
  },
  "settings": {
    "event_subscriptions": {
      "bot_events": [
        "app_mention",
        "message.channels",
        "message.groups",
        "message.im"
      ]
    },
    "interactivity": {
      "is_enabled": true
    },
    "org_deploy_enabled": false,
    "socket_mode_enabled": true,
    "token_rotation_enabled": false
  }
}""",
    }

    # --- External MCP servers: the Tools page's catalog ---------------------
    # v1.357.0 (G82): built from the ONE catalog file (connectors/catalog.py),
    # where the Directory's cards live too. This used to be a second table
    # here that named the same packs with other names and copy (and, once, a
    # package npm never had — v1.350.1). routes/agents.py reads it as
    # ``d._MCP_CATALOG`` (GET /mcp/catalog adds ``runtime_ready`` on copies).
    from ..connectors.catalog import mcp_catalog_rows as _mcp_catalog_rows

    _MCP_CATALOG = _mcp_catalog_rows()

    # --- Domain route modules (routes/) -------------------------------------
    # Handlers moved out of this factory VERBATIM; ``d`` carries the
    # closure-local state their bodies resolve at request time. Register
    # order preserves the original within-prefix route order.
    from types import SimpleNamespace

    from . import routes as _routes

    # Memory housekeeping (v1.143.0): the SUGGEST-ONLY proposal store the review
    # card and the steward file into. Built once here so every request shares an
    # instance (and the table is ensured at boot, not on first click); the route
    # module builds its own if this field is ever missing.
    try:
        from ..memory.proposals import MemoryProposalStore as _MemoryProposalStore

        _memory_proposals = _MemoryProposalStore(
            platform.engine, ltm=platform.ltm, home=platform.config.home
        )
    except Exception:  # noqa: BLE001 — a review card must never block boot
        _memory_proposals = None

    d = SimpleNamespace(
        platform=platform,
        orchestrator=orchestrator,
        # v1.226.0 (contract C5): one random uid per create_app, echoed by
        # /health so the desktop shell can tell its own daemon from a stale one.
        instance=uuid.uuid4().hex,
        loop_health=loop_health,
        # Boot breakdown (v1.250.0, S-01): the SAME dict create_app and the
        # lifespan fill, BY REFERENCE — /diagnostics must report the boot that
        # actually ran, and a copy taken here would be empty forever (this wire
        # was missed once and the route answered zeros while the log line was
        # already correct).
        startup=_boot,
        inbound_poller=inbound_poller,
        comm_thread_store=comm_thread_store,
        _live_rearm=_live_rearm,
        _loopback_servers=_loopback_servers,
        _spawn_bg=_spawn_bg,
        _visible_providers=_visible_providers,
        _PERSONAS=_PERSONAS,
        _VOICE_MAX_BYTES=_VOICE_MAX_BYTES,
        _voice_backend=_voice_backend,
        _vosk_model=_vosk_model,
        _vosk_model_path=_vosk_model_path,
        _regenerate_livedoc=_regenerate_livedoc,
        _rescan_skills=_rescan_skills,
        _PROMOTE_DEFAULT_MODEL=_PROMOTE_DEFAULT_MODEL,
        _maybe_autopromote_default=_maybe_autopromote_default,
        _cu_status=_cu_status,
        _failover_adapter=_failover_adapter,
        _paid_only_note=_paid_only_note,
        _one_shot_complete=_one_shot_complete,
        _skill_distill_complete=_skill_distill_complete,
        _compaction_complete=_compaction_complete,
        _build_workflow=_build_workflow,
        _goal_view=_goal_view,
        _proposal_view=_proposal_view,
        _persist_config=_persist_config,
        _sentinel_view=_sentinel_view,
        _CHANNEL_TYPE_FIELDS=_CHANNEL_TYPE_FIELDS,
        _CHANNEL_MANIFESTS=_CHANNEL_MANIFESTS,
        _MCP_CATALOG=_MCP_CATALOG,
        # Local fleet: the registry lives on the platform (providers close over
        # it); the sampler is daemon-owned because it needs the event loop.
        fleet=platform.fleet,
        fleet_sampler=fleet_sampler,
        # History search (v1.142.0): the ONE shared index (built in
        # build_platform, capability probe already warmed).
        search_index=getattr(platform, "search_index", None),
        # Memory housekeeping (v1.143.0): the shared suggest-only proposal store.
        memory_proposals=_memory_proposals,
    )
    # search FIRST: nothing else claims a /search prefix today, and registering
    # ahead of every other module makes it impossible for a future
    # ``GET /search/{...}`` catch-all to shadow ``/search/history`` (the
    # /skills/learning lesson below). Pair S4 detects a 404 to switch its
    # palette lane off — see routes/search.py's degradation contract.
    # The deps object is reachable from tests as ``app.state.d`` (v1.285.0):
    # a route that reaches the phone lane (``d.inbound_poller``,
    # ``d.comm_thread_store``) is only provable with a test double in its
    # place, and a closure cannot be handed one any other way.
    app.state.d = d
    # Calm UI redesign S2: THE one settings writer (validate, apply, side
    # effects, ledger + undo, config.changed) — routes, Undo and chat's
    # config tools all write through it.
    from ..settings.credentials import CredentialStore
    from ..settings.writer import ConfigWriter

    platform.config_writer = ConfigWriter(d)
    platform.credential_store = CredentialStore(d)
    # 10-a: phone voice notes are heard with the same offline model and the
    # same chosen speech service as dictation (``comm/voice_note``), so the
    # poller borrows the deps that hold them.
    inbound_poller.voice_deps = d
    # Idea 33-a: a recording handed to a chat is heard the same way (the
    # offline model, the speech service chosen for voice).
    from ..documents import recording_jobs as _recording_jobs

    _recording_jobs.lend_voice_deps(d)

    # THE WINDOW LADDER, handed to the agents package (v1.285.0): the panel's
    # per-speaker transcript budget reads the same pin → envelope → fleet →
    # default ladder both chat lanes plan against, but ``agents/threads.py``
    # may not import from the daemon — so the daemon lends it the resolver.
    def _context_window_for(provider: str, model: str):
        from .chat_turn import _context_window

        return _context_window(d, provider, model)

    d.context_window = _context_window_for
    _routes.search.register(app, d)
    _routes.chat.register(app, d)
    _routes.projects.register(app, d)
    _routes.envelope.register(app, d)
    _routes.fsbrowse.register(app, d)
    _routes.helpdocs.register(app, d)
    _routes.guide.register(app, d)
    _routes.voice.register(app, d)
    _routes.sessions.register(app, d)
    _routes.documents.register(app, d)
    # memory_review BEFORE learning: learning.py owns GET /memory/{layer}/{key},
    # and a literal path registered after a same-prefix catch-all is exactly the
    # shape that once swallowed /skills/learning. Pinned by a test.
    _routes.memory_review.register(app, d)
    # Next leaps 16-a: search by meaning (/memory/meaning/*), for the same
    # reason BEFORE learning's catch-all.
    from .routes import meaning as _meaning_routes

    _meaning_routes.register(app, d)
    # Next leaps 15-b: That's wrong for every kind of memory
    # (/memory/used/fix, /memory/excluded), BEFORE learning's catch-all.
    from .routes import memory_fix as _memory_fix_routes

    _memory_fix_routes.register(app, d)
    # The intelligence plan, 5b: the second model's double-check
    # (/checks/double-check, ``checks/second``).
    from .routes import checks as _checks_routes

    _checks_routes.register(app, d)
    _routes.profile.register(app, d)
    _routes.learning.register(app, d)
    _routes.computeruse.register(app, d)
    # Browser (v1.235.0): /browser/ws + the Your browser card's routes. Its
    # socket authenticates with the PAIRING token, never this install's bearer.
    _routes.browser.register(app, d)
    # OUTWARD MCP (v1.238.0): Jarvis as the MCP SERVER, so an external Build
    # harness reaches the SAME tools through the SAME gates. /mcp accepts ONLY a
    # pane-scoped capability token — never this install's bearer, never a browser
    # pairing token — which is the whole of D17A.
    _routes.mcpserver.register(app, d)
    _routes.terminals.register(app, d)
    _routes.workflows.register(app, d)
    _routes.autonomy.register(app, d)
    _routes.goals.register(app, d)
    # Standing grants (v1.299.0): exact-argument grants, listed + revoked here.
    _routes.grants.register(app, d)
    _routes.settings.register(app, d)
    from .routes import diagnostics_issues as _diagnostics_issues_routes

    _diagnostics_issues_routes.register(app, d)
    # What Jarvis can reach (v1.352.0, G27): Settings › Permissions & ledger.
    _routes.access_summary.register(app, d)
    _routes.knowledge.register(app, d)
    _routes.codelab.register(app, d)
    _routes.creative.register(app, d)
    _routes.connections.register(app, d)
    _routes.connectors.register(app, d)
    _routes.routing.register(app, d)
    _routes.comm.register(app, d)
    # skill_learning BEFORE agents: agents.py's GET /skills/{name} catch-all
    # would otherwise swallow the literal /skills/learning path.
    _routes.skill_learning.register(app, d)
    # Skill curator (v1.297.0) — BEFORE agents: agents.py's `GET /skills/{name}`
    # catch-all would otherwise swallow `/skills/curator`.
    from .routes import skills_curator as _curator_routes

    _curator_routes.register(app, d)
    # Starter skill bundles + skills from GitHub (v1.464.0): the Templates
    # page's "Starter skills" card.
    from .routes import skill_bundles as _skill_bundles_routes

    _skill_bundles_routes.register(app, d)
    _routes.agents.register(app, d)
    # Next leaps 45-a: signing in to an extension reached by its address.
    from .routes import mcp_sign_in as _mcp_sign_in_routes

    _mcp_sign_in_routes.register(app, d)
    # Next leaps 45-b: search the public list of extensions (the Directory).
    from .routes import public_list as _public_list_routes

    _public_list_routes.register(app, d)
    _routes.reflex.register(app, d)
    # Leap 06-a: rehearse a rule or a schedule, and read its report.
    _routes.rehearsals.register(app, d)
    _routes.triggers.register(app, d)
    _routes.ui.register(app, d)
    _routes.audit.register(app, d)
    _routes.undo.register(app, d)
    _routes.fleet.register(app, d)
    _routes.system.register(app, d)
    # History (v1.290.0): the user's Claude Code / Codex sessions, read-only.
    from .routes import history as _history_routes

    _history_routes.register(app, d)
    # Detections (v1.290.0): rule findings over the tool ledger + the
    # post-session scan that puts high/critical ones on the bell.
    from .routes import detections as _detections_routes

    _detections_routes.register(app, d)
    # Assignments (v1.296.0): give an agent a job and the job waits for it.
    from .routes import assignments as _assignments_routes

    _assignments_routes.register(app, d)
    # The reflection coach (v1.297.0): reads an agent's runs, proposes the
    # smallest instruction change behind an accept/decline diff.
    from .routes import coach as _coach_routes

    _coach_routes.register(app, d)
    # Your model team (v1.394.0): Settings › Model team's list and the
    # "Make a starter team" preview + create.
    from .routes import team as _team_routes

    _team_routes.register(app, d)
    # Copy as a fix request (v1.423.0): the problems the coding sessions and
    # their team ran into, as a report for the agent that fixes Iron Jarvis.
    from .routes import fix_request as _fix_request_routes

    _fix_request_routes.register(app, d)
    # Preferences you approve (v1.305.0): kept / suggested / never-ask rows,
    # and the consent-per-press look through Claude Code / Codex messages.
    from .routes import preferences as _preferences_routes

    _preferences_routes.register(app, d)
    # Follow-up questions under a reply (v1.323.0), when chat_followups is on.
    # The work record (v1.491.0, vision plan leap 3): every folder Iron
    # Jarvis has worked in and what was done there, for the Memory page.
    from .routes import work_map as _work_map_routes

    _work_map_routes.register(app, d)
    # Idea 39 (39-a): where a schedule, watcher, goal, workflow run or night
    # task reports (Stop reporting on its row and on each report).
    from .routes import reports as _reports_routes

    _reports_routes.register(app, d)
    # Your clients (v1.499.0, vision plan leap 3, Phase 3): the people and
    # businesses the owner works for, known by their folders and confirmed by
    # the owner; the list, each client's page, the answers and preferences.
    from .routes import clients as _clients_routes

    _clients_routes.register(app, d)
    # The Improvements inbox (v1.495.0, vision plan leap 5): every
    # suggestion that is waiting for an answer, in one read.
    from .routes import improvements as _improvements_routes

    _improvements_routes.register(app, d)
    # Plug-in plan P1a: what the user plugged in from outside, in one read
    # (the Plug-ins page and chat's answer).
    from .routes import plugins as _plugins_routes

    _plugins_routes.register(app, d)
    # Next leaps 18-b: Undo this change and Keep it on a result that may be
    # making things worse (its result on Improvements names them).
    from .routes import change_results as _change_results_routes

    _change_results_routes.register(app, d)
    # Next leaps 20-a: the two answers to a thing you asked for that Iron
    # Jarvis can't do yet (its item on Improvements names them).
    from .routes import capability_misses as _capability_misses_routes

    _capability_misses_routes.register(app, d)
    # Intent-first release 6: the answers to a request that went wrong, and
    # Forget on a way of asking kept from a reply that did the job.
    from .routes import learned as _learned_routes

    _learned_routes.register(app, d)
    # Problem reports 2c: Send and Not now on a problem Iron Jarvis could
    # send to its team (its item on Improvements names them).
    from .routes import problem_reports as _problem_reports_routes

    _problem_reports_routes.register(app, d)
    # Next leaps 21-a: Fix it tonight (refused in this version, in one
    # sentence), Not now and Copy the report on a fix to Iron Jarvis itself.
    from .routes import self_fix as _self_fix_routes

    _self_fix_routes.register(app, d)
    # Next leaps 19-b: Accept, Decline and Rehearse on an offer to run a
    # repeated task by itself (its item on Improvements names them).
    from .routes import schedule_offers as _schedule_offers_routes

    _schedule_offers_routes.register(app, d)
    # Next leaps 19-c: "Not for this" and "Stop noticing repeats" under the
    # repeat line (learning/repeat_line).
    from .routes import repeats as _repeats_routes

    _repeats_routes.register(app, d)
    # Your other computers (v1.497.0, vision plan leap 7): pair two PCs
    # running Iron Jarvis with a six-digit code.
    from .routes import peers as _peers_routes

    _peers_routes.register(app, d)
    # Your phone (next leaps 11-a): pair a phone and switch it off, on the PC.
    from .routes import phone as _phone_routes

    _phone_routes.register(app, d)
    from .routes import followups as _followups_routes

    _followups_routes.register(app, d)
    # What a chat turn changed on disk (v1.328.0): POST /chat/changes.
    from .routes import chat_changes as _chat_changes_routes

    _chat_changes_routes.register(app, d)

    # Apps that talk back (v1.324.0): answer a pack's question / model request,
    # and list the packs' prompts and resources.
    from .routes import mcp_interact as _mcp_interact_routes

    _mcp_interact_routes.register(app, d)
    # Build's IJ harness sessions (v1.367.0, plan Phase 4): sessions grouped
    # by folder, their turns (harness mode, durable), plan mode, ask_user.
    from .routes import build as _build_routes

    _build_routes.register(app, d)
    # Build's experience library (v1.370.0, plan Phase 7): a folder's kept
    # lessons and proposed harness edits — accepted or declined by the user.
    from .routes import build_library as _build_library_routes

    _build_library_routes.register(app, d)
    # 24-a (R3.6): the board's Coding view — every piece of coding work as a
    # card in its lane (GET /board/coding, read only).
    from .routes import board as _board_routes

    _board_routes.register(app, d)
    # v1.426.0 (Wave 6, E1): SEE the instructions Iron Jarvis gives a coding
    # session's model — the component tree, put together as a turn does it,
    # read-only and never stored.
    from .routes import build_harness as _build_harness_routes

    _build_harness_routes.register(app, d)
    # A Build session's own git branch (v1.375.0, part 2 Phase 4): the
    # Branch view, Commit (a drafted message), Push, Create PR, Merge into
    # the base, Discard — each a person's action.
    from .routes import build_git as _build_git_routes

    _build_git_routes.register(app, d)
    # Try one task on several models (v1.397.0, harness/attempts): Keep one
    # attempt (its work joins the session's branch; the others' folders go
    # to the trash, their branches kept). The attempts themselves start from
    # the build turn route.
    from .routes import build_attempts as _build_attempts_routes

    _build_attempts_routes.register(app, d)
    # R2.15 (27-a, harness/evidence): Show me under a coding reply, and its
    # kept before and after pictures.
    from .routes import build_evidence as _build_evidence_routes

    _build_evidence_routes.register(app, d)
    # R4.33 (29-b, harness/sealed_session): a session's own "Sealed room"
    # switch.
    from .routes import build_sealed as _build_sealed_routes

    _build_sealed_routes.register(app, d)
    # Open a file in VS Code / Cursor at a line (v1.405.0, harness/
    # code_editor): the coding session's review pane, steps and findings.
    from .routes import editor as _editor_routes

    _editor_routes.register(app, d)
    # Animated backgrounds (v1.410.0, backgrounds/): downloaded on pick from
    # the running version's tag, served sealed off (no network, sandboxed).
    from .routes import backgrounds as _backgrounds_routes

    _backgrounds_routes.register(app, d)
    # Build's Code view (v1.409.0, hosted/): the user's REAL Claude Code /
    # Codex with all of their own tools on; every permission question they
    # ask becomes a card the user answers.
    from .routes import build_app as _build_app_routes

    _build_app_routes.register(app, d)
    # v1.414.0: Build › Code's right panes (Changes, Usage, Session) — reads
    # only, each off the loop.
    from .routes import build_app_panes as _build_app_panes_routes

    _build_app_panes_routes.register(app, d)
    # 22-a (R1.9): the answer to the card "Run `<command>` after each reply
    # in this folder?" (hosted/proof).
    from .routes import build_app_proof as _build_app_proof_routes

    _build_app_proof_routes.register(app, d)
    # 27-c (R5.18, harness/evidence_tools): Show me under a Build › Code
    # reply, and its kept before and after pictures of the folder's page.
    from .routes import build_app_evidence as _build_app_evidence_routes

    _build_app_evidence_routes.register(app, d)
    # 22-d (R5.13): "Check this folder" on a Build terminal (terminals/folder_check).
    from .routes import terminal_check as _terminal_check_routes

    _terminal_check_routes.register(app, d)
    # 22-b (R3.4): Build › Code's Commit and Open a pull request, and a
    # session's own branch (hosted/session_git).
    from .routes import build_app_git as _build_app_git_routes

    _build_app_git_routes.register(app, d)
    # Next leaps 23-c (R4.13): the council from a Build › Code session
    # (harness/council_hosts), on the session's hidden Chat › Code host.
    from .routes import build_app_council as _build_app_council_routes

    _build_app_council_routes.register(app, d)
    # v1.426.0 (Wave 6 lane B, E5): a folder's defaults for NEW coding
    # sessions in it (harness/folder_defaults), for both coding views.
    from .routes import build_folder_defaults as _build_folder_defaults_routes

    _build_folder_defaults_routes.register(app, d)
    # v1.422.0 (Wave 2): Build › Code's Continue on a reply a restart cut off,
    # and Cancel on a limit's wait (hosted/carry_on).
    from .routes import build_app_carry as _build_app_carry_routes

    _build_app_carry_routes.register(app, d)
    # v1.441.0: Build › Code's Branch from here / Rewind to here (hosted/branching).
    from .routes import build_app_branch as _build_app_branch_routes

    _build_app_branch_routes.register(app, d)
    # v1.798.0: Build › Code Pi config UI & local-engine sync (hosted/pi_config).
    from .routes import build_app_pi as _build_app_pi_routes

    _build_app_pi_routes.register(app, d)
    # v1.799.0: Build › Code contextual Swarm / Hive visualizer (hosted/swarm_view).
    from .routes import build_app_swarm as _build_app_swarm_routes

    _build_app_swarm_routes.register(app, d)
    # v1.800.0: Build › Code Multi-Harness Team orchestration & presets (hosted/multi_team).
    from .routes import build_app_team as _build_app_team_routes

    _build_app_team_routes.register(app, d)
    # v1.801.0: Build › Code CLI status, refresh & visible update terminal (hosted/cli_updates).
    from .routes import build_app_cli as _build_app_cli_routes

    _build_app_cli_routes.register(app, d)
    # Brain Profiles (v1.406.0, brain/): which memory base is the durable
    # brain, app-wide and per project, and the saves that are still waiting.
    from .routes import brain as _brain_routes

    _brain_routes.register(app, d)
    # Night shift (v1.398.0, N1): Coding sessions › Tonight — the queue of
    # coding tasks that start by themselves in the night window, each on its
    # own branch (harness/night; the loop is started in the lifespan).
    from .routes import night as _night_routes

    _night_routes.register(app, d)
    # v1.406.0 part 3: where a coding session's pull-request watch stands
    # (the watch itself is a lifespan loop: routes/ci_watch.ci_loop).
    from .routes import ci_watch as _ci_watch_routes

    _ci_watch_routes.register(app, d)
    # Share my profile with Build (v1.306.0): the per-CLI switches on the
    # Memory page's "What Jarvis knows about you" card.
    from .routes import profile_share as _profile_share_routes

    _profile_share_routes.register(app, d)
    # Iron-Proxy (v1.301.0): shared subscription accounts on Connections.
    from .routes import iron_proxy as _iron_proxy_routes

    _iron_proxy_routes.register(app, d)
    # v1.439.0: "Check usage now" on an account (Connections, Chat › Code,
    # Build › Code's Usage tab).
    from .routes import account_usage as _account_usage_routes

    _account_usage_routes.register(app, d)
    # Worklist (v1.174.0): the durable per-item checkpoints a chunked
    # job reports progress through — without this the store exists and
    # no surface can read it.
    from ..worklist import register as _register_worklist

    _register_worklist(app, d)
    # Capability requests (v1.178.0): the queue an agent files into when the app
    # has no verb for the job — without this the store exists, the tool files
    # rows, and nothing the user can reach ever shows them.
    from ..capability import register as _register_capability

    _register_capability(app, d)
    # On-demand sealed micro-apps in the chat side canvas.
    from .routes import microapps as _microapps_routes

    _microapps_routes.register(app, d)
    return app
