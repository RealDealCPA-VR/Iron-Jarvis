"""Quiet end-to-end request correlation IDs (Track 0).

Each inbound HTTP request receives a sanitized reference ID (``X-IJ-Trace-Id``)
stored in a ``contextvars.ContextVar`` for the duration of the request. It
correlates daemon logs, ``FaultRecord`` entries, and diagnostics bundles without
altering existing response bodies or user-facing screens.
"""

from __future__ import annotations

import contextvars
import re
import uuid

TRACE_HEADER = "X-IJ-Trace-Id"
_TRACE_ID_RX = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

_CURRENT_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "ij_trace_id", default=""
)


def new_trace_id() -> str:
    """Mint a short, safe reference ID (``ref_<12 hex>``)."""
    return f"ref_{uuid.uuid4().hex[:12]}"


def sanitize_trace_id(raw: str | None) -> str:
    """Accept only bounded ASCII token characters to prevent log/header injection."""
    if not raw or not isinstance(raw, str):
        return ""
    if "\r" in raw or "\n" in raw:
        return ""
    cleaned = raw.strip(" \t")
    return cleaned if _TRACE_ID_RX.fullmatch(cleaned) else ""


def get_trace_id() -> str:
    """Return the active request's correlation ID, or ``""`` outside a request."""
    return _CURRENT_TRACE_ID.get()


def set_trace_id(trace_id: str) -> contextvars.Token[str]:
    """Bind *trace_id* (sanitized, or freshly minted if empty/invalid) to the context."""
    clean = sanitize_trace_id(trace_id) or new_trace_id()
    return _CURRENT_TRACE_ID.set(clean)


def reset_trace_id(token: contextvars.Token[str]) -> None:
    """Restore the previous correlation ID context."""
    _CURRENT_TRACE_ID.reset(token)


__all__ = [
    "TRACE_HEADER",
    "get_trace_id",
    "new_trace_id",
    "reset_trace_id",
    "sanitize_trace_id",
    "set_trace_id",
]
