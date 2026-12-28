"""Structured logging (§30 Observability — log component).

ONE configured logger tree, reachable under TWO names (v1.229.0, audit Wave
3, OBS1): ``ironjarvis`` (what :func:`get_logger` hands out) and
``iron_jarvis`` (the package name, which 27 modules log under directly —
``core/events``, ``core/db``, the 500 envelope in ``daemon/auth``, the chat
lanes, terminals). Before this, only ``ironjarvis`` had a handler: everything
under ``iron_jarvis.*`` fell through to a handler-less root, so its INFO
vanished and its WARNING/ERROR printed as bare text with no timestamp and no
logger name. Both names get the same timestamped handler at the same level.
NEVER ADD A THIRD NAME — alias it here.

The ROOT logger gets the same handler at WARNING, so what the libraries say
(``asyncio``, ``apscheduler``, ``uvicorn.error``) carries a timestamp and a
logger name too. That handler SKIPS the two app trees (``_NotAppTree``):
``iron_jarvis`` keeps ``propagate=True`` — pytest's ``caplog`` and any root
capture rely on it — so without the skip a WARNING under it would print twice.

Also here (OBS4): the two noise filters the daemon log needed — measured on
the live install, 48.8% of ``daemon.log`` was OPTIONS preflights, 37.3% green
polls of the same nine routes and 4.4% the Windows proactor's reset-on-close
traceback (561/day), against 0.02% app lines. ``install_noise_filters`` puts
them on the ``asyncio`` and ``uvicorn.access`` loggers; ``daemon/cli.py``
calls it where uvicorn is started. Logger-level filters survive uvicorn's
``dictConfig`` (it replaces handlers, not filters).

Also here (v1.235.0, Ship 1): :class:`QueryCredentialRedactionFilter`, installed
by the same call on ``uvicorn.access`` AND ``uvicorn.error``, because uvicorn
logs the full path-with-query on both — and a WebSocket handshake cannot carry an
``Authorization`` header, so this app's sockets put their credential on the URL
(``/events?token=<install bearer>``, ``/browser/ws?token=<pairing token>``). It
rewrites ``token=``/``secret=``-shaped query values to
:data:`REDACTED_QUERY_VALUE` before the record is formatted, so no handler ever
sees the plaintext and ``daemon.log`` stops being a credential store.

Also here (OBS5): :class:`RecentErrorsHandler`, a memory-only ring buffer of
the last :data:`RECENT_ERRORS_CAPACITY` WARNING+ records from the whole tree
(both app names AND the libraries), read by ``GET /diagnostics/errors`` so
"what went wrong recently" is one click away instead of a log file the user
has to find. It is installed by :func:`configure_logging` — a handler nobody
installs records nothing — and never touches the disk or the event loop.

Other observability consumers (metrics, traces) attach to the Event Bus.
"""

from __future__ import annotations

import collections
import copy
import logging
import re
import sys
import traceback
from datetime import datetime, timezone
from typing import Any

_CONFIGURED = False

_FORMAT = "%(asctime)s %(levelname)-5s %(name)s :: %(message)s"

#: The two names ONE app tree answers to. Do not add a third.
APP_LOGGER_NAMES = ("ironjarvis", "iron_jarvis")


#: How many WARNING+ records ``GET /diagnostics/errors`` keeps (OBS5).
RECENT_ERRORS_CAPACITY = 50


class RecentErrorsHandler(logging.Handler):
    """Ring buffer of the last N WARNING+ records as plain dicts
    (``{ts, level, logger, message}``). Memory only: a bounded deque, no I/O,
    so it is safe on any thread including the event loop. Instances may share
    one ``store`` — the root and the ``ironjarvis`` tree each need their own
    handler (root's carries :class:`_NotAppTree`, and a filter is per handler)
    but the user wants ONE list."""

    def __init__(self, store: "collections.deque | None" = None) -> None:
        super().__init__(level=logging.WARNING)
        self.store: collections.deque = (
            store if store is not None else collections.deque(maxlen=RECENT_ERRORS_CAPACITY)
        )

    def emit(self, record: logging.LogRecord) -> None:
        # A handler that raises aborts the CALLER's log call — and the callers
        # are the daemon's except branches. Nothing here may escape.
        try:
            try:
                msg = record.getMessage()
            except Exception:  # noqa: BLE001 — a bad format string is still a record
                msg = str(record.msg)
            exc = record.exc_info[1] if record.exc_info else None
            if exc is not None:
                try:
                    text = str(exc)
                except Exception:  # noqa: BLE001 — an exception whose __str__ raises
                    text = "<exception str() failed>"
                msg = f"{msg} — {type(exc).__name__}: {text}"
            try:
                safe_msg = _redact_text(msg)
            except Exception:  # noqa: BLE001 — fail closed: never store unredacted secrets
                safe_msg = (
                    "a diagnostic error record was omitted because it could not be redacted "
                    "(iron_jarvis.core.logging.RecentErrorsHandler)"
                )
            self.store.append(
                {
                    "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(
                        timespec="milliseconds"
                    ),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": safe_msg[:2000],
                }
            )
        except Exception:  # noqa: BLE001
            self.handleError(record)


#: The shared store every ring handler appends to; read via :func:`recent_errors`.
_RECENT_ERRORS: collections.deque = collections.deque(maxlen=RECENT_ERRORS_CAPACITY)


def recent_errors(limit: int = RECENT_ERRORS_CAPACITY) -> list[dict]:
    """The newest ``limit`` WARNING+ records, oldest first (a snapshot copy).
    Every returned message is guaranteed redacted (C11-C6)."""
    items = list(_RECENT_ERRORS)
    limit = max(0, min(int(limit), RECENT_ERRORS_CAPACITY))
    selected = items[-limit:] if limit else []
    out: list[dict] = []
    for entry in selected:
        copy_entry = dict(entry)
        raw_msg = copy_entry.get("message")
        if isinstance(raw_msg, str):
            try:
                copy_entry["message"] = _redact_text(raw_msg)
            except Exception:  # noqa: BLE001
                copy_entry["message"] = (
                    "a diagnostic error record was omitted because it could not be redacted "
                    "(iron_jarvis.core.logging.recent_errors)"
                )
        out.append(copy_entry)
    return out


class _NotAppTree(logging.Filter):
    """Root-handler filter: the app trees have their own handler; skip them
    here so a propagating ``iron_jarvis.*`` WARNING prints once, not twice."""

    def filter(self, record: logging.LogRecord) -> bool:
        name = record.name
        for root in APP_LOGGER_NAMES:
            if name == root or name.startswith(root + "."):
                return False
        return True


def configure_logging(level: int = logging.INFO) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    formatter = logging.Formatter(_FORMAT)
    redactor = QueryCredentialRedactionFilter()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)
    handler.addFilter(redactor)
    ring = RecentErrorsHandler(_RECENT_ERRORS)
    for name in APP_LOGGER_NAMES:
        tree = logging.getLogger(name)
        tree.setLevel(level)
        tree.addHandler(handler)
        tree.addHandler(ring)
    # ``ironjarvis`` never propagated (it is the tree get_logger hands out);
    # ``iron_jarvis`` MUST keep propagating — caplog/root captures read it.
    logging.getLogger("ironjarvis").propagate = False
    lib_handler = logging.StreamHandler(sys.stderr)
    lib_handler.setFormatter(formatter)
    lib_handler.setLevel(logging.WARNING)
    lib_handler.addFilter(_NotAppTree())
    lib_handler.addFilter(redactor)
    logging.getLogger().addHandler(lib_handler)
    # The libraries' WARNING+ land in the same ring (OBS5); the app trees are
    # skipped here for the same reason as above — they already have theirs.
    lib_ring = RecentErrorsHandler(_RECENT_ERRORS)
    lib_ring.addFilter(_NotAppTree())
    logging.getLogger().addHandler(lib_ring)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(f"ironjarvis.{name}")


# --- noise filters (OBS4) ----------------------------------------------------


class ProactorResetFilter(logging.Filter):
    """Drop the 'Exception in callback _ProactorBasePipeTransport
    ._call_connection_lost ... ConnectionResetError' record the Windows
    proactor loop emits when a client (Chromium) resets a keep-alive socket
    before the server's shutdown(SHUT_RDWR) (CPython/uvicorn #2105). ONLY that
    record: a ConnectionResetError raised anywhere else, and every other
    asyncio error, is kept."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "asyncio" or record.exc_info is None:
            return True
        exc = record.exc_info[1]
        if not isinstance(exc, ConnectionResetError):
            return True
        return "_call_connection_lost" not in record.getMessage()


#: The dashboard's polled routes: a 200 GET on one of these is not information.
QUIET_PATHS = frozenset(
    {
        "/health",
        "/metrics",
        "/sessions",
        "/diagnostics",
        "/diagnostics/reliability",
        "/workflows/runs",
        "/computeruse",
        "/chat/approvals/pending",
        "/reflex/rules",
        # v1.245.0: the Build page's 2.5 s pane-state poll was 93% of the access
        # log, so the 5 MB daemon.log held under a week of history.
        "/terminals/activity",
        # v1.311.0: the Build Files panel's 4 s poll was 72% of the current
        # daemon.log (7,494 of 10,419 lines), and the interrupted-jobs note's
        # poll another 13,183 lines — together days of history instead of weeks.
        "/fs/files",
        "/sessions/interrupted",
        # v1.333.0 (D12): the home line's ~20 s poll was 337 of ~550 log lines
        # since boot on the user's install.
        "/ui/status-line",
        # 35-c: the desktop app's read of saved tasks' steps, every 3 s (every
        # 1 s while one runs), with or without a window open.
        "/desktop/acting/tasks",
    }
)


class PolledRouteAccessFilter(logging.Filter):
    """Quiet ``uvicorn.access`` for OPTIONS preflights and status-200 GETs to
    :data:`QUIET_PATHS`. Every other status stays (a failing poll must be
    visible), every write stays (POST /sessions is a real event), every other
    GET stays. uvicorn's access record carries args
    ``(client_addr, method, path_with_query, http_version, status_code)``.

    v1.311.0: a GET 304 on a QUIET path is quiet too — it is the same poll as
    the 200, answered with "nothing changed" (the conditional /sessions poll
    alone wrote 8,900 lines). Only there: a 304 anywhere else, and every
    4xx/5xx on a quiet path, is still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        _, method, path, _, status = args
        if method == "OPTIONS":
            return status != 200
        if method != "GET" or status not in (200, 304):
            return True
        return str(path).split("?", 1)[0] not in QUIET_PATHS


#: What replaces a credential in a logged query string. A MARKER, not an empty
#: value: a reader has to be able to tell "there was a token here and we removed
#: it" from "there was no token", or the next person greps the log for ``token=``,
#: finds nothing, and concludes the add-on never sent one.
REDACTED_QUERY_VALUE = "REDACTED"

#: Query parameters whose value is a credential. ``token`` is both the browser
#: pairing token (``/browser/ws?token=``) and the install bearer every local
#: surface uses (``/events?token=``); the rest are here because a query string
#: that carries one of these words carries a secret whatever route invented it.
_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:[a-z0-9_.\-]*(?:token|secret|password|passwd|api[_-]?key|bearer)"
    r"|(?:[a-z0-9_.\-]*[_\-.])?(?:key|auth))=)[^&\s\"'<>]*"
)
#: Next leaps 45-a: the return from a company's sign-in page
#: (``/oauth/<name>/callback?code=…&state=…``) carries a one-time code and the
#: sign-in's state: on that path only, neither value reaches a log line.
_SIGN_IN_RETURN_RE = re.compile(r"(?i)/oauth/[^\s?/]+/callback\?[^\s\"'<>]*")
_SIGN_IN_RETURN_PARAM_RE = re.compile(r"(?i)([?&](?:code|state)=)[^&\s\"'<>]*")


def _redact_query_credentials(text: str) -> str:
    """``?token=abc123`` -> ``?token=REDACTED``, leaving everything else alone
    (and a sign-in return's ``code`` and ``state``)."""
    text = _SECRET_QUERY_RE.sub(r"\1" + REDACTED_QUERY_VALUE, text)
    if "/oauth/" in text.lower():
        text = _SIGN_IN_RETURN_RE.sub(
            lambda m: _SIGN_IN_RETURN_PARAM_RE.sub(r"\1" + REDACTED_QUERY_VALUE, m.group(0)), text
        )
    return text


def _redact_text(text: str) -> str:
    """Scrub shared secret shapes (URL userinfo, Bearer tokens, API keys,
    passwords, PEM/JWT) AND query credentials from a log or diagnostic string
    (C11-C6). Runs ``mask`` before ``_redact_query_credentials`` so query
    credentials consistently keep the ``REDACTED`` marker (idempotent).
    Lazy-imports ``detections.redact.mask`` so ``core`` keeps zero load-time
    imports outside stdlib."""
    from ..detections.redact import mask

    return _redact_query_credentials(mask(text))


def _redact_log_value(value: Any) -> Any:
    """Redact credentials in a string or non-numeric log argument (C8-C10, C11-C6).

    Numeric/bool/None values are left untouched so ``%d``/``%f`` format specs
    keep working; non-``str`` objects (``httpx.URL``, ``Path``, exceptions) are
    replaced with the redacted ``str`` whenever redaction changes their text."""
    if isinstance(value, str):
        return _redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    redacted = _redact_text(text)
    return redacted if redacted != text else value


class QueryCredentialRedactionFilter(logging.Filter):
    """Strip credentials out of query strings BEFORE a record is formatted.

    uvicorn logs the whole path-with-query on both of its loggers — the access
    line for HTTP, and ``'%s - "WebSocket %s" [accepted]'`` on ``uvicorn.error``
    for a handshake — and the desktop tees both into
    ``%APPDATA%/Iron Jarvis/logs/daemon.log``. A WebSocket handshake cannot carry
    an ``Authorization`` header, so both of this app's sockets put their
    credential on the URL: ``/events?token=<install bearer>`` (leaking into that
    file today) and ``/browser/ws?token=<pairing token>`` (D06A says the pairing
    token is never in a log). The file is a 5 MB rotation readable by any local
    process without holding either credential, and it is what a user pastes into
    a bug report. Holding the pairing token, a caller opens ``/browser/ws``, D08
    hands authority to the NEWER socket, and the user's real Chrome is replaced by
    an impostor answering for their browser.

    So the fix belongs one layer above whoever built the URL: the record is
    rewritten here, on the logger, where every emitter of a query string passes.
    Both ``record.args`` (uvicorn's shape) and ``record.msg`` (an f-string
    someone writes later) are covered, and the record is rewritten in place BEFORE
    formatting, so no handler — stream, file, or the OBS5 ring buffer — can ever
    see the plaintext.

    Never raises, and never falls through with the secret intact (v1.229.0: a log
    handler runs inside every except branch the daemon has). If redaction itself
    fails, the record's CONTENT is replaced by a named placeholder rather than
    printed unredacted — fail CLOSED, because a record we could not read might be
    exactly the one carrying the token — and only an interpreter too broken to
    assign that placeholder drops the record entirely.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            args = record.args
            if args:
                # Render first so split-arg secrets (`("%s=%s", ("token", secret))`)
                # and placeholder-adjacent labels (`("key=%s", (secret,))`) are
                # caught without corrupting format placeholders or crashing
                # `record.getMessage()` (C11-C6).
                rendered = record.getMessage()
                red_rendered = _redact_text(rendered)
                if isinstance(args, tuple):
                    red_args: Any = tuple(_redact_log_value(a) for a in args)
                elif isinstance(args, dict):
                    red_args = {k: _redact_log_value(v) for k, v in args.items()}
                else:
                    red_args = _redact_log_value(args)
                red_msg = _redact_log_value(record.msg)
                preserve = False
                try:
                    if (str(red_msg) % red_args) == red_rendered:
                        preserve = True
                except Exception:  # noqa: BLE001
                    preserve = False
                if preserve:
                    record.msg = red_msg
                    record.args = red_args
                else:
                    record.msg = red_rendered
                    record.args = ()
            else:
                record.msg = _redact_log_value(record.msg)
            # C11-C6: Scrub secrets from exception text and exc_info so
            # upstream HTTP errors or tracebacks carrying query credentials,
            # URL passwords, or Bearer headers never leak to logs.
            exc_info = record.exc_info
            if (
                isinstance(exc_info, tuple)
                and len(exc_info) == 3
                and exc_info[1] is not None
            ):
                exc_type, exc_val, exc_tb = exc_info
                try:
                    raw_exc = str(exc_val)
                except Exception:  # noqa: BLE001
                    raw_exc = "<exception str() failed>"
                red_exc = _redact_text(raw_exc)
                try:
                    raw_tb = "".join(
                        traceback.format_exception(exc_type, exc_val, exc_tb)
                    ).rstrip("\n")
                except Exception:  # noqa: BLE001
                    raw_tb = f"{getattr(exc_type, '__name__', 'Exception')}: {raw_exc}"
                red_tb = _redact_text(raw_tb)
                if red_tb != raw_tb or red_exc != raw_exc:
                    record.exc_text = red_tb
                    safe_exc: BaseException = Exception(red_exc)
                    try:
                        if isinstance(exc_type, type) and issubclass(exc_type, BaseException):
                            safe_exc = exc_type(red_exc)
                    except Exception:  # noqa: BLE001
                        pass
                    record.exc_info = (exc_type, safe_exc, None)
            if isinstance(record.exc_text, str) and record.exc_text:
                record.exc_text = _redact_text(record.exc_text)
            return True
        except Exception:  # noqa: BLE001 - a filter that raises aborts the log call
            return self._fail_closed(record)

    @staticmethod
    def _fail_closed(record: logging.LogRecord) -> bool:
        try:
            record.msg = (
                "a log record was dropped: its query string could not be redacted "
                "(iron_jarvis.core.logging.QueryCredentialRedactionFilter)"
            )
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            return True
        except Exception:  # noqa: BLE001 - then the record cannot be made safe
            return False


def install_noise_filters() -> None:
    """Attach the filters to their loggers (idempotent). Called where uvicorn is
    started; logger-level filters survive uvicorn's dictConfig.

    :class:`QueryCredentialRedactionFilter` goes on BOTH uvicorn loggers: the
    access logger logs HTTP query strings, and ``uvicorn.error`` is where the
    WebSocket handshake line is written — the one that leaks ``?token=``.
    """
    for name, cls in (
        ("asyncio", ProactorResetFilter),
        ("uvicorn.access", PolledRouteAccessFilter),
        ("uvicorn.access", QueryCredentialRedactionFilter),
        ("uvicorn.error", QueryCredentialRedactionFilter),
    ):
        lg = logging.getLogger(name)
        if not any(isinstance(f, cls) for f in lg.filters):
            lg.addFilter(cls())


def uvicorn_log_config() -> dict:
    """uvicorn's own LOGGING_CONFIG with a timestamp and the logger name on
    both formatters, so ``uvicorn.error``/access lines in ``daemon.log`` can
    be placed in time next to the app's. Everything else (handlers, levels,
    ``disable_existing_loggers=False``) is uvicorn's."""
    import uvicorn.config as uc

    cfg = copy.deepcopy(uc.LOGGING_CONFIG)
    for fmt in cfg.get("formatters", {}).values():
        fmt["fmt"] = "%(asctime)s %(name)s :: " + fmt["fmt"]
    return cfg
