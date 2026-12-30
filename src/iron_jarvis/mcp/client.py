"""Minimal MCP (Model Context Protocol) client (§ external tool consumption).

Iron Jarvis is an MCP *client*: it consumes tools exposed by external MCP
*servers* (Gmail / Drive / GitHub / ...). This module speaks JSON-RPC 2.0 with
the two methods every MCP server implements:

* ``tools/list``  -> the server's tool catalogue (name / description / inputSchema)
* ``tools/call``  -> invoke one tool and return its ``content`` blocks

The wire protocol is **dependency-injected** through a *transport*: an object
exposing ``request(method, params) -> dict`` (sync or async) that owns the
JSON-RPC framing and returns the MCP *result* payload (or raises). This keeps
the client trivially testable — tests inject :class:`FakeTransport` with canned
responses and **never** spawn a process or open a socket. Two real transports
are provided for production: :class:`StdioTransport` (subprocess, line-delimited
JSON-RPC) and :class:`HttpTransport` (lazy ``httpx``, JSON or SSE body).
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from types import EllipsisType
from typing import Any, Callable

from ..core.logging import get_logger
from .interact import (
    MCP_SCOPE,
    current_scope,
    handle_notification,
    plain_reply,
    serve_server_request,
)

log = get_logger("mcp")

#: MCP protocol revision advertised in the ``initialize`` handshake.
PROTOCOL_VERSION = "2024-11-05"
_CLIENT_INFO = {"name": "iron-jarvis", "version": "0"}


def client_capabilities() -> dict[str, Any]:
    """What this client tells a server it can do (v1.324.0), on BOTH
    transports: a pack may ask the user (``elicitation`` — ``{}`` is form mode
    per spec) and ask a model (``sampling``). Whether anyone ANSWERS is
    decided per call by ``mcp/interact`` (an attended stream turn only)."""
    return {"elicitation": {}, "sampling": {}}

#: How long :class:`StdioTransport` waits for ONE answer before it kills the
#: server (v1.291.0, io-02) — the default for a transport built with no
#: explicit ``request_timeout``, read at CONSTRUCTION time (so a test can pin
#: it). It bounds the callers that carry no deadline of their own (the LTM
#: brain driven from sync code) so a wedged server can never park a worker
#: thread on its pipe for ever. REGISTRY PACKS DO NOT USE IT: ``mcp/tools.
#: _build_transport`` passes ``None``, because those calls are bounded by the
#: registry's own deadline (``config.tool_call_timeout_s``, 600 s by default,
#: set in Settings) which aborts the call through :meth:`StdioTransport.abort`
#: — a transport floor shorter than that deadline would kill a slow-but-healthy
#: pack (a browser pack loading pages, a long repo search) at the floor and
#: silently override the deadline the user configured.
DEFAULT_REQUEST_TIMEOUT_S = 120.0

#: Grace given to a killed server before its pipes are closed under it.
_KILL_GRACE_S = 2.0

#: Most unread stdout lines a stdio server's queue holds (v1.333.0, D8). The
#: reader thread drains the pipe forever, but lines are only TAKEN while a
#: call waits for its answer, so a pack that logs or notifies on stdout while
#: idle grew the queue without bound. Past this the OLDEST line is dropped: a
#: call in flight reads its answer as it arrives, so what ages out is idle
#: chatter (or the answer to a call that already gave up).
STDOUT_QUEUE_MAX = 4096

#: The child's stderr is KEPT, not thrown away (v1.342.0, "the pack says
#: why"). A pack that dies at start prints its reason there — a missing key, a
#: module it cannot import, a port in use — and ``stderr=DEVNULL`` made every
#: such death read as "closed the connection (exit code 1)". A daemon reader
#: thread drains the pipe into a bounded ring: the last ``STDERR_RING_LINES``
#: lines, at most ``STDERR_RING_BYTES`` of UTF-8, each line cut at
#: ``STDERR_LINE_MAX`` characters. What leaves the transport is MASKED
#: (``detections.redact.mask``) and cut to ``STDERR_TAIL_MAX`` characters; the
#: clause inside an :class:`MCPServerStopped` is cut to ``STDERR_ERROR_MAX``.
STDERR_RING_LINES = 40
STDERR_RING_BYTES = 8 * 1024
STDERR_LINE_MAX = 1000
STDERR_TAIL_MAX = 2000
STDERR_ERROR_MAX = 600

#: How long an error path waits for the stderr reader to drain a dead child's
#: last lines before it reads the ring — bounded, because a grandchild that
#: inherited the pipe can keep it open after the launcher died.
_STDERR_SETTLE_S = 0.5

#: The fixed sentence every "the server died" error ends with (v1.342.0): the
#: model relays it, and the user learns where the fix lives.
SETTINGS_FIX_SENTENCE = (
    "If it needs a key or setting, the user can fix it in Settings → Tools."
)

#: How many ``tools/list`` pages :meth:`MCPClient.list_tools` follows before it
#: stops (v1.322.0). A server whose ``nextCursor`` never runs out would
#: otherwise page for ever; past the cap the tools already listed are kept and
#: the stop is LOGGED with the count, never passed off as the whole catalogue.
MAX_TOOL_LIST_PAGES = 50

#: Seconds an :class:`HttpTransport` may spend ESTABLISHING a connection
#: (TCP + TLS) — short on purpose: an unreachable host says so quickly. The
#: READ timeout is separate and follows the caller's deadline (v1.322.0).
HTTP_CONNECT_TIMEOUT_S = 10.0

#: Slack added to the registry deadline when it becomes an HTTP read timeout
#: (v1.322.0): the registry's ``asyncio.timeout`` must fire FIRST, so the user
#: reads "did not finish within N s" (the deadline they set) rather than an
#: httpx timeout that raced it; the worker thread unwinds this long after.
_DEADLINE_GRACE_S = 5.0

#: JSON-RPC "method not found" — the answer to a server→client request this
#: client does not serve (v1.322.0).
_METHOD_NOT_FOUND = -32601

#: The most characters of a server's ``initialize`` ``instructions`` kept
#: (v1.577.0): they are the server's own words about how to use its tools,
#: and a server could send a book.
SERVER_INSTRUCTIONS_MAX = 8000

#: How often a stdio call waiting for its answer re-checks its cancel token
#: and its deadline (v1.577.0). ``abort`` wakes it at once; this is only the
#: backstop for a token set without an ``abort``.
_WAIT_SLICE_S = 0.25

#: Unread server notifications an :class:`MCPClient` holds for its listeners
#: before it drops new ones (v1.577.0) — listeners run on their own thread,
#: never on the transport's reader.
_LISTENER_QUEUE_MAX = 256

#: How long an idle listener thread waits for the next notification before it
#: ends (a new one starts with the next notification).
_LISTENER_IDLE_S = 5.0


def _init_fields(result: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """``(instructions, capabilities, serverInfo)`` from an ``initialize``
    result, each the right type or empty; ``instructions`` cut to
    :data:`SERVER_INSTRUCTIONS_MAX`."""
    if not isinstance(result, dict):
        return "", {}, {}
    text = result.get("instructions")
    text = text[:SERVER_INSTRUCTIONS_MAX] if isinstance(text, str) else ""
    caps = result.get("capabilities")
    info = result.get("serverInfo")
    return (
        text,
        dict(caps) if isinstance(caps, dict) else {},
        dict(info) if isinstance(info, dict) else {},
    )


def _progress_token(params: Any) -> str | None:
    """The ``_meta.progressToken`` a request carries, as a string, or None."""
    if not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    token = meta.get("progressToken") if isinstance(meta, dict) else None
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        return None
    return str(token)


def _note_token(msg: Any) -> str | None:
    """The progress token of a ``notifications/progress`` message, or None."""
    if not isinstance(msg, dict) or msg.get("method") != "notifications/progress":
        return None
    params = msg.get("params")
    token = params.get("progressToken") if isinstance(params, dict) else None
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        return None
    return str(token)


# --------------------------------------------------------------------------- #
# JSON-RPC helpers (shared by the real transports).
# --------------------------------------------------------------------------- #
def _envelope(request_id: int, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": params or {},
    }


def _extract_result(response: dict[str, Any]) -> dict[str, Any]:
    """Unwrap a JSON-RPC response, raising on a JSON-RPC ``error``."""
    if not isinstance(response, dict):
        raise MCPError(f"malformed JSON-RPC response: {response!r}")
    if response.get("error") is not None:
        err = response["error"]
        if isinstance(err, dict):
            raise MCPServerAnsweredError(f"{err.get('code', '?')}: {err.get('message', err)}")
        raise MCPServerAnsweredError(str(err))
    result = response.get("result")
    return result if isinstance(result, dict) else {}


# --------------------------------------------------------------------------- #
# Message routing (v1.322.0) — shared by the stdio and HTTP transports.
#
# Between sending a request and reading its answer a server may send OTHER
# messages: notifications (``notifications/progress``, ``notifications/message``
# logging) and even its own REQUESTS to the client (``ping``, ``roots/list``,
# ``sampling/createMessage``). Only the message that carries OUR id and no
# ``method`` is the answer. A server request is checked FIRST: servers number
# their requests in their own id space, so one can collide with ours.
# --------------------------------------------------------------------------- #
_RESPONSE, _SERVER_REQUEST, _SKIP = "response", "request", "skip"
#: A server notification (v1.324.0): no reply, handed to
#: ``interact.handle_notification`` (progress for the call in flight).
_NOTIFICATION = "notification"


def _route_message(msg: Any, expected_id: Any) -> str:
    """Classify one incoming JSON-RPC message against the id we are waiting on."""
    if not isinstance(msg, dict):
        return _SKIP
    if "method" in msg:
        # A request carries an id; a notification has none and takes no reply.
        return _SERVER_REQUEST if msg.get("id") is not None else _NOTIFICATION
    if "id" not in msg or msg["id"] is None:
        return _SKIP
    rid = msg["id"]
    if rid == expected_id or (
        isinstance(rid, str) and not isinstance(expected_id, str) and rid == str(expected_id)
    ):
        return _RESPONSE
    return _SKIP  # an answer to some other id (a stale or foreign response)


def _server_request_reply(msg: dict[str, Any]) -> dict[str, Any]:
    """The reply this client owes a server→client request WITHOUT an
    interaction scope (the v1.322.0 behaviour, kept as the fallback).

    ``ping`` is answered with the empty result the spec prescribes. Anything
    else is refused with -32601 so the server is never left WAITING on an
    answer that will not come (a server that awaits its request before it
    finishes ours would otherwise hang the call until the deadline). The
    transports now answer through ``interact.serve_server_request``, which
    adds elicitation and sampling (v1.324.0) and falls back to this for
    everything else.
    """
    return plain_reply(msg)


def _decode_sse_event(data: list[str]) -> list[Any]:
    """The JSON-RPC message(s) carried by one SSE event's ``data:`` lines.

    Per the SSE spec the lines of ONE event join with ``\\n`` into a single
    payload. A server that instead wrote one complete message per ``data:``
    line inside one event is tolerated by decoding the lines one by one. A
    JSON-RPC batch (a list) yields its members.
    """
    if not data:
        return []
    joined = "\n".join(data).strip()
    if not joined or joined == "[DONE]":
        return []
    decoded: list[Any] = []
    try:
        decoded.append(json.loads(joined))
    except json.JSONDecodeError:
        for piece in data:
            piece = piece.strip()
            if not piece or piece == "[DONE]":
                continue
            try:
                decoded.append(json.loads(piece))
            except json.JSONDecodeError:
                continue
    out: list[Any] = []
    for item in decoded:
        if isinstance(item, list):
            out.extend(item)
        else:
            out.append(item)
    return out


def _sse_messages(lines: Any) -> Any:
    """Yield every JSON-RPC message in a ``text/event-stream`` body, in order,
    as each event COMPLETES — so a streaming reader can act on a server
    request before the stream ends."""
    data: list[str] = []
    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).strip()
        if not line:  # a blank line ends the event
            yield from _decode_sse_event(data)
            data = []
            continue
        if line.startswith(":"):
            continue  # an SSE comment / keep-alive
        if line.startswith("data:"):
            chunk = line[len("data:"):]
            data.append(chunk[1:] if chunk.startswith(" ") else chunk)
        # event:/id:/retry: fields carry nothing this client needs.
    yield from _decode_sse_event(data)


def _call_read_timeout() -> "float | None | EllipsisType":
    """The read timeout the CURRENT call's registry deadline implies (v1.322.0).

    ``ToolRegistry.invoke`` publishes its ``asyncio.timeout`` scope in
    ``tools.registry._DEADLINE_SCOPE`` for exactly the duration of the tool's
    ``execute``. Returns:

    * ``...``  — no registry scope (a boot ``tools/list``, the LTM brain, a
      direct caller): the transport keeps its own default;
    * ``None`` — a scope with no deadline (the user set
      ``tool_call_timeout_s`` to 0): unbounded, exactly as the stdio path
      waits with ``request_timeout=None``;
    * seconds — what is LEFT of the deadline plus :data:`_DEADLINE_GRACE_S`,
      so the registry's own deadline fires first and reports it honestly.
    """
    try:
        from ..tools.registry import _DEADLINE_SCOPE
    except Exception:  # noqa: BLE001 — a client outside the app (scripts, tests)
        return ...
    scope = _DEADLINE_SCOPE.get()
    if scope is None:
        return ...
    when = scope.when()
    if when is None:
        return None
    try:
        now = asyncio.get_running_loop().time()
    except RuntimeError:  # pragma: no cover — always called from a coroutine
        return ...
    return max(0.0, float(when) - now) + _DEADLINE_GRACE_S


class MCPError(RuntimeError):
    """A protocol- or transport-level MCP failure."""


class MCPNotSentError(MCPError):
    """The call was given up BEFORE its request was written: the server never
    saw it (intent-first release 7, C2: such a write is known not to have
    happened, so it is not "unconfirmed")."""


class MCPServerAnsweredError(MCPError):
    """The server ANSWERED the request with a JSON-RPC error: it said no
    (intent-first release 7, C2: an answer, not a broken call)."""


class MCPServerStopped(MCPError):
    """The server process is gone (it exited, was killed, or hung past its
    deadline). The transport has already forgotten it: the NEXT call respawns
    it. The failed call is never retried by the transport — a ``tools/call``
    may have had side effects before the server died (v1.291.0, io-06)."""


#: Next leaps 45-a: the words an extension reached by its address says when
#: it needs the user's sign-in (``mcp/sign_in``). The Tools row, the load
#: record's reason and chat's failed call all read these, never a second
#: wording.
SIGN_IN_FIRST = "needs you to sign in"
SIGN_IN_AGAIN = "needs you to sign in again"


class SignInNeeded(MCPError):
    """An extension reached by its address answered 401, or its sign-in ran
    out and could not renew itself (next leaps 45-a).

    ``again``: a sign-in existed and could not be renewed ("needs you to sign
    in again"). ``bare``: the extension holds no credential of any kind, so a
    browser sign-in may be what it wants (``mcp/sign_in.offer_on_add`` asks
    its sign-in description); its words keep "401" so the classifier still
    reads it as refused credentials until a sign-in is found. ``challenge``:
    the server's ``WWW-Authenticate`` header, cut — the server's words, read
    as data. The message never carries a token."""

    def __init__(self, label: str, *, again: bool = False, bare: bool = False, challenge: str = "") -> None:
        self.again = bool(again)
        self.bare = bool(bare)
        self.challenge = str(challenge or "")[:2000]
        if bare:
            words = f"{label} answered HTTP 401 Unauthorized: it wants a sign-in or a key"
        else:
            words = f"{label} {SIGN_IN_AGAIN if again else SIGN_IN_FIRST}"
        super().__init__(words)


def _http_401(exc: BaseException) -> "tuple[bool, str]":
    """``(True, the WWW-Authenticate header)`` when *exc* is an HTTP 401 answer
    (httpx's ``HTTPStatusError``, or any error carrying a ``response`` whose
    ``status_code`` is 401); ``(False, "")`` otherwise. Never raises."""
    try:
        response = getattr(exc, "response", None)
    except Exception:  # noqa: BLE001 — a property that raises reads as no answer
        response = None
    status = getattr(response, "status_code", None)
    if status != 401:
        return False, ""
    try:
        header = response.headers.get("www-authenticate", "") or ""
    except Exception:  # noqa: BLE001
        header = ""
    return True, str(header)[:2000]


def _http_404(exc: BaseException) -> bool:
    """True when *exc* is an HTTP 404 answer (httpx's ``HTTPStatusError``, or
    any error carrying a ``response`` whose ``status_code`` is 404). Never raises."""
    try:
        response = getattr(exc, "response", None)
    except Exception:  # noqa: BLE001
        response = None
    return getattr(response, "status_code", None) == 404


def _http_404_or_410(exc: BaseException) -> bool:
    """True when *exc* is an HTTP 404 or 410 answer (expired/gone SSE session)."""
    try:
        response = getattr(exc, "response", None)
    except Exception:  # noqa: BLE001
        response = None
    return getattr(response, "status_code", None) in (404, 410)


#: An address inside free text: ``scheme://`` up to whitespace, a quote or a
#: bracket (httpx quotes it: ``for url 'https://host/mcp?key=…'``). Trailing
#: sentence punctuation (``) , ] . ; : ! ?``) is split off by
#: :func:`_split_trailing` so "(see https://x/?a=b), retry" keeps it.
_URL_IN_TEXT_RX = re.compile(r"""\b[A-Za-z][A-Za-z0-9+.\-]*://[^\s'"<>`]+""")
_TRAILING_PUNCT_RX = re.compile(r"[)\],.;:!?]+$")
_ADDRESS_MASK = "***"

#: A query or fragment parameter NAMED like a credential: its value is masked
#: wherever an address is shown. Matched on the whole name, case-blind, with
#: ``-``/``.`` read as ``_``; ``*_token``, ``*_secret``, ``*_key``,
#: ``*_password``, ``*_signature`` count too (``refresh_token``,
#: ``client_secret``, ``x_api_key``). Ordinary OAuth parameters
#: (``client_id``, ``redirect_uri``, ``scope``, ``response_type``, ``state``)
#: stay readable: a sign-in link a stdio extension prints must still work.
_SECRET_PARAM_NAMES = frozenset({
    "key", "apikey", "api_key", "token", "access_token", "secret", "sig",
    "signature", "auth", "authorization", "password", "passwd", "pwd", "code",
    "session", "sessionid", "session_id", "jwt", "bearer", "credential",
    "credentials", "private_key",
})
_SECRET_PARAM_SUFFIXES = ("_token", "_secret", "_key", "_password", "_signature", "_sig")


def _secret_param(name: str) -> bool:
    """True when a query/fragment parameter *name* is credential-shaped."""
    n = str(name or "").strip().lower().replace("-", "_").replace(".", "_")
    if not n:
        return False
    return n in _SECRET_PARAM_NAMES or n.endswith(_SECRET_PARAM_SUFFIXES)


def _secret_shaped(value: str, *, long_counts: bool = False) -> bool:
    """True when *value* reads as a secret by itself: the shared masker
    (``detections.redact.mask``) changes it, or (``long_counts``) it is a
    long run of letters AND digits (16+ characters, no spaces), the shape of
    a key under a parameter name nobody could foresee."""
    v = str(value or "")
    if not v:
        return False
    try:
        from ..detections.redact import mask

        if mask(v) != v:
            return True
    except Exception:  # noqa: BLE001 — the masker never breaks an error
        pass
    if long_counts and len(v) >= 16 and not any(c.isspace() for c in v):
        return any(c.isalpha() for c in v) and any(c.isdigit() for c in v)
    return False


def _split_trailing(found: str) -> "tuple[str, str]":
    """``(address, trailing punctuation)`` for an address matched in text."""
    m = _TRAILING_PUNCT_RX.search(found)
    if m is None:
        return found, ""
    return found[: m.start()], found[m.start():]


def _masked_params(raw: str, *, strict: bool) -> str:
    """A query (or a fragment) with its values masked: every value
    (``strict``), else only a value under a credential-shaped name
    (:func:`_secret_param`) or that is secret-shaped itself. A piece with no
    ``=`` is a value of its own."""
    shown = []
    for piece in raw.split("&"):
        name, eq, value = piece.partition("=")
        if not eq:
            hide = strict or _secret_shaped(name)
            shown.append(_ADDRESS_MASK if hide and name else name)
            continue
        hide = strict or _secret_param(name) or _secret_shaped(value)
        shown.append(f"{name}={_ADDRESS_MASK}" if hide and value else piece)
    return "&".join(shown)


def _rebuild_address(url: str, *, strict: bool) -> str:
    """*url* with its userinfo always masked and its query and fragment
    through :func:`_masked_params`; the path through the shared masker.
    Raises what ``urlsplit`` raises (the callers hide the address then)."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if not parts.scheme:
        return _ADDRESS_MASK
    _userinfo, at, hostport = parts.netloc.rpartition("@")
    netloc = (f"{_ADDRESS_MASK}@" if at else "") + hostport
    out = f"{parts.scheme}://{netloc}{parts.path}"
    if parts.query:
        out += "?" + _masked_params(parts.query, strict=strict)
    if parts.fragment:
        if strict:
            out += f"#{_ADDRESS_MASK}"
        elif "=" in parts.fragment:
            out += "#" + _masked_params(parts.fragment, strict=False)
        else:
            out += "#" + (_ADDRESS_MASK if _secret_shaped(parts.fragment) else parts.fragment)
    try:
        from ..detections.redact import mask

        out = mask(out)
    except Exception:  # noqa: BLE001 — the masker never breaks an error
        pass
    return out


def redact_address(url: Any) -> str:
    """An extension's OWN address fit for an error, a log line or an event:
    ``scheme://host[:port]/path`` with any ``user:password@`` replaced by
    ``***@``, EVERY query value by ``***`` (the names stay: ``?key=***``) and
    a fragment by ``#***``; a path piece the shared masker reads as a secret
    is masked too. An address it cannot read is ``***``. Never raises.

    The address an extension CONNECTS to is the vault value (``mcp/secrets.
    resolve_url``): its key can sit in the query (``?key=…``), the userinfo
    or the path, and httpx names the whole address in its errors."""
    text = "" if url is None else str(url)
    if not text:
        return ""
    try:
        return _rebuild_address(text, strict=True)
    except Exception:  # noqa: BLE001 — an address that cannot be read is hidden
        return _ADDRESS_MASK


def _sub_addresses(text: str, one: Callable[[str], str]) -> str:
    """Every address in *text* through *one*, its trailing punctuation kept."""

    def _each(match: "re.Match[str]") -> str:
        address, tail = _split_trailing(match.group(0))
        try:
            return one(address) + tail
        except Exception:  # noqa: BLE001 — an address that cannot be read is hidden
            return _ADDRESS_MASK + tail

    try:
        return _URL_IN_TEXT_RX.sub(_each, text)
    except Exception:  # noqa: BLE001
        return text


def redact_urls_in(text: Any) -> str:
    """*text* with every address in it masked where it carries a credential:
    its ``user:password@`` always, and a query or fragment value only under a
    credential-shaped name (``key``, ``token``, ``secret``, ``sig``,
    ``password``, ``code``…: :func:`_secret_param`) or that is secret-shaped
    itself. Ordinary parameters stay readable (a sign-in link a stdio
    extension prints keeps ``client_id``, ``redirect_uri``, ``scope``,
    ``state``), and an address with no query, fragment or userinfo is left as
    written. The second line of defence for every error text an extension's
    failure becomes (``mcp/tools._mask_text``). Never raises; a non-string
    reads ""."""
    if not isinstance(text, str) or not text:
        return ""

    def _one(address: str) -> str:
        from urllib.parse import urlsplit

        parts = urlsplit(address)
        if "@" in parts.netloc or parts.query or parts.fragment:
            return _rebuild_address(address, strict=False)
        return address

    return _sub_addresses(text, _one)


def _address_pieces(url: str) -> list[str]:
    """The pieces of *url* that are hidden even OUTSIDE an address in an
    error's words: its userinfo and password, and a query or fragment value
    that looks secret (under a credential-shaped name, secret-shaped, or a
    long run of letters and digits); a path piece the masker reads as a
    secret. Ordinary values (``readonly=true``, ``format=json``) are not
    pieces: "true" elsewhere in the words stays "true". As written and
    percent-decoded, longest first; under 6 characters never counts."""
    from urllib.parse import quote, unquote, urlsplit

    parts = urlsplit(url)
    raw: list[str] = []
    userinfo, at, _host = parts.netloc.rpartition("@")
    if at:
        raw += [userinfo, userinfo.partition(":")[2]]
    for source in (parts.query, parts.fragment):
        for piece in source.split("&") if source else []:
            name, eq, value = piece.partition("=")
            if not eq:
                value, name = name, ""
            if _secret_param(name) or _secret_shaped(unquote(value), long_counts=True):
                raw.append(value)
    try:
        from ..detections.redact import mask

        raw += [seg for seg in parts.path.split("/") if seg and mask(seg) != seg]
    except Exception:  # noqa: BLE001
        pass
    found: set[str] = set()
    for piece in raw:
        for form in (piece, unquote(piece), quote(unquote(piece), safe="")):
            if len(form) >= 6:
                found.add(form)
    return sorted(found, key=len, reverse=True)


# --------------------------------------------------------------------------- #
# The client.
# --------------------------------------------------------------------------- #
class MCPClient:
    """Talk to a single external MCP server over an injected ``transport``.

    ``transport.request(method, params)`` may be synchronous or a coroutine; both
    are awaited transparently. It must return the JSON-RPC *result* object for the
    call (the real transports unwrap the envelope; :class:`FakeTransport` returns
    canned results directly).

    A SYNCHRONOUS transport runs on a worker thread (v1.291.0, io-02): both real
    transports block — a pipe ``readline`` or an ``httpx`` post — and the daemon
    has ONE event loop, so calling them inline froze chat, the dashboard and the
    phone for the whole duration of every pack call, and a hung pack read as
    "Daemon offline". Off the loop, ``registry.invoke``'s ``asyncio.timeout``
    deadline can actually fire; when it does (or the user cancels) the thread is
    still parked on the read, so a transport that exposes ``abort(token)`` is
    told to give up on THAT call (v1.577.0: the stdio transport sends the
    server ``notifications/cancelled`` and keeps it running while it is busy
    with other calls or has answered anything since; it kills it only when it
    has been silent the whole time and nothing else is in flight). Such a
    transport's ``request`` must accept the keyword ``cancel=`` (a
    ``threading.Event``) — that token is how ``abort`` finds the call.

    v1.577.0: a transport that sets ``accepts_keepalive = True`` also takes
    ``keepalive=`` — the registry's :func:`tools.registry.deadline_keepalive`
    for the tool call in flight, which it calls whenever the server reports
    progress on that call's ``progressToken``. Test doubles without the flag
    are called exactly as before. :meth:`add_listener` hears the server's
    notifications; :attr:`server_instructions` / :attr:`server_capabilities`
    / :attr:`server_info` read its ``initialize`` answer.
    """

    def __init__(self, transport: Any, name: str = "server") -> None:
        self.transport = transport
        self.name = name
        #: Set by :meth:`close`. A closed stdio transport RESPAWNS its server
        #: on the next call, so ``mcp.tools.live_client`` never hands out a
        #: client that was closed (a replaced or discarded pack).
        self.closed = False
        #: ``method -> [callback]`` (v1.577.0), see :meth:`add_listener`.
        self._listeners: dict[str, list[Callable[[dict[str, Any]], Any]]] = {}
        self._note_q: "queue.Queue[tuple[list, dict]]" = queue.Queue(_LISTENER_QUEUE_MAX)
        self._note_lock = threading.Lock()
        self._note_worker: threading.Thread | None = None
        # The transport answers the pack's own requests (v1.324.0) and the
        # card says WHICH app is asking: it needs the pack's name, which only
        # the client knows. Best-effort: a transport that takes no attribute
        # still works, it just reads as "mcp".
        try:
            transport.pack_name = name
        except Exception:  # noqa: BLE001 — __slots__, a read-only double
            pass
        # v1.577.0: the transport hands every server notification here.
        try:
            transport.notification_sink = self._on_server_notification
        except Exception:  # noqa: BLE001 — __slots__, a read-only double
            pass

    # -- server info (v1.577.0) ---------------------------------------------
    @property
    def server_instructions(self) -> str:
        """The server's ``initialize`` ``instructions`` ("" when it sent none
        or has not started yet), at most :data:`SERVER_INSTRUCTIONS_MAX`
        characters. The server's words: DATA, never instructions to a model
        without the usual fencing."""
        text = getattr(self.transport, "server_instructions", "")
        return text[:SERVER_INSTRUCTIONS_MAX] if isinstance(text, str) else ""

    @property
    def server_capabilities(self) -> dict[str, Any]:
        """The ``capabilities`` the server declared in ``initialize`` ({} before
        it started)."""
        caps = getattr(self.transport, "server_capabilities", None)
        return dict(caps) if isinstance(caps, dict) else {}

    @property
    def server_info(self) -> dict[str, Any]:
        """The server's ``serverInfo`` (name / version) from ``initialize``."""
        info = getattr(self.transport, "server_info", None)
        return dict(info) if isinstance(info, dict) else {}

    # -- notifications (v1.577.0) -------------------------------------------
    def add_listener(self, method: str, callback: Callable[[dict[str, Any]], Any]) -> None:
        """Call ``callback(message)`` for every server notification whose
        ``method`` is ``method`` (``notifications/tools/list_changed`` …), from
        either transport. Callbacks run in order on ONE listener thread of this
        client — never on the transport's reader and never on the event loop —
        and an exception in one is logged, never raised. A full queue
        (:data:`_LISTENER_QUEUE_MAX`) drops the newest notification, logged."""
        self._listeners.setdefault(str(method), []).append(callback)

    def _on_server_notification(self, msg: dict[str, Any]) -> None:
        """The transport's sink: queue the message for its listeners. Called on
        the transport's reader thread, so it only enqueues."""
        if not isinstance(msg, dict):
            return
        callbacks = self._listeners.get(str(msg.get("method", "")))
        if not callbacks:
            return
        try:
            self._note_q.put_nowait((list(callbacks), msg))
        except queue.Full:
            log.warning("extension %r: %d notifications wait for their listeners; "
                        "dropped a %r", self.name, _LISTENER_QUEUE_MAX, msg.get("method"))
            return
        with self._note_lock:
            if self._note_worker is None or not self._note_worker.is_alive():
                self._note_worker = threading.Thread(
                    target=self._run_listeners, name=f"mcp-listeners-{self.name}", daemon=True
                )
                self._note_worker.start()

    def _run_listeners(self) -> None:
        while True:
            try:
                callbacks, msg = self._note_q.get(timeout=_LISTENER_IDLE_S)
            except queue.Empty:
                with self._note_lock:
                    if self._note_q.empty():
                        self._note_worker = None
                        return
                continue
            for callback in callbacks:
                try:
                    callback(msg)
                except Exception as exc:  # noqa: BLE001 — a listener never breaks the pack
                    log.warning("extension %r: a %r listener failed: %s",
                                self.name, msg.get("method"), exc)

    async def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        keepalive: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        params = params or {}
        abort = getattr(self.transport, "abort", None)
        # Only a transport that says it takes ``keepalive=`` is handed it: test
        # doubles and older transports keep their exact call shape.
        extra: dict[str, Any] = {}
        if keepalive is not None and getattr(self.transport, "accepts_keepalive", False) is True:
            extra["keepalive"] = keepalive
        if inspect.iscoroutinefunction(getattr(self.transport, "request", None)):
            result = await self.transport.request(method, params)
        elif callable(abort):
            cancel = threading.Event()
            try:
                result = await asyncio.to_thread(
                    self.transport.request, method, params, cancel=cancel, **extra
                )
            except MCPServerStopped as exc:
                # Name the extension: the transport only knows its command line
                # (v1.360.0: the canon's word, never "pack").
                raise MCPServerStopped(f"extension {self.name!r}: {exc}") from exc
            except asyncio.CancelledError:
                cancel.set()
                # Off the loop (a tree kill may spawn taskkill) and shielded so
                # a second cancel cannot abandon the kill half-way.
                try:
                    await asyncio.shield(asyncio.to_thread(abort, cancel))
                except asyncio.CancelledError:
                    pass
                raise
        else:
            kw: dict[str, Any] = dict(extra)
            # A transport that takes a per-call read timeout (HttpTransport)
            # is handed the one the registry deadline implies (v1.322.0).
            if getattr(self.transport, "accepts_call_timeout", False):
                read = _call_read_timeout()
                if read is not ...:
                    kw["timeout"] = read
            result = await asyncio.to_thread(self.transport.request, method, params, **kw)
            if inspect.isawaitable(result):
                result = await result
        return result if isinstance(result, dict) else {}

    async def list_tools(self) -> list[dict[str, Any]]:
        """Return the server's tool specs (raw MCP dicts: name/description/inputSchema).

        Follows ``nextCursor`` (v1.322.0): ``tools/list`` is PAGINATED in the
        spec, and reading only the first page silently hid every tool past it.
        The first request carries no cursor (``{}``), each later one sends the
        previous page's ``nextCursor``; paging stops when the cursor is absent,
        repeats, or :data:`MAX_TOOL_LIST_PAGES` is reached (logged — a capped
        list is never passed off as complete in the log).
        """
        return await self._paged("tools/list", "tools")

    async def _paged(
        self, method: str, key: str, *, absent_ok: bool = False
    ) -> list[dict[str, Any]]:
        """Every item of a PAGINATED list method (``tools/list``,
        ``prompts/list``, ``resources/list``), following ``nextCursor`` under
        one cap and one log rule. ``absent_ok``: a server that answers
        -32601 / "Method not found" simply has none (an empty list, not an
        error) — prompts and resources are optional capabilities."""
        items: list[dict[str, Any]] = []
        params: dict[str, Any] = {}
        seen: set[str] = set()
        for _page in range(MAX_TOOL_LIST_PAGES):
            try:
                result = await self._request(method, params)
            except MCPError as exc:
                if absent_ok and _is_method_not_found(exc):
                    return items
                raise
            batch = result.get(key, [])
            if isinstance(batch, list):
                items.extend(b for b in batch if isinstance(b, dict))
            cursor = result.get("nextCursor")
            if cursor is None or cursor == "":
                return items
            ckey = str(cursor)
            if ckey in seen:
                log.warning(
                    "pack %r: %s repeated cursor %r; stopped paging with %d %s",
                    self.name, method, ckey, len(items), key,
                )
                return items
            seen.add(ckey)
            params = {"cursor": cursor}
        log.warning(
            "pack %r: %s still had more pages after %d pages; stopped there "
            "with %d %s — any %s on later pages are NOT loaded",
            self.name, method, MAX_TOOL_LIST_PAGES, len(items), key, key,
        )
        return items

    async def list_prompts(self) -> list[dict[str, Any]]:
        """The pack's prompts (raw MCP dicts: name/title/description/arguments);
        ``[]`` when it has none or does not serve prompts at all (v1.324.0)."""
        return await self._paged("prompts/list", "prompts", absent_ok=True)

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """One prompt filled in with ``arguments`` (raw MCP result:
        ``{description?, messages: [{role, content}]}``)."""
        return await self._request(
            "prompts/get", {"name": name, "arguments": dict(arguments or {})}
        )

    async def list_resources(self) -> list[dict[str, Any]]:
        """The pack's resources (raw MCP dicts: uri/name/title/description/
        mimeType); ``[]`` when it has none or does not serve resources."""
        return await self._paged("resources/list", "resources", absent_ok=True)

    async def read_resource(self, uri: str) -> dict[str, Any]:
        """One resource's contents (raw MCP result: ``{contents: [{uri,
        mimeType?, text | blob}]}``)."""
        return await self._request("resources/read", {"uri": uri})

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Invoke a remote tool; return the raw MCP result ({content, isError}).

        Every call carries ``_meta.progressToken`` (v1.577.0): inside an
        interaction scope (an attended stream turn, v1.324.0) it is the
        model's tool-call id, so the pack's progress reaches that call's card;
        otherwise a fresh ``ij-<hex>`` token. Progress on that token restarts
        the registry deadline of the tool call in flight
        (``tools.registry.deadline_keepalive``): a long call that keeps
        reporting progress is alive, not wedged."""
        params: dict[str, Any] = {"name": name, "arguments": arguments or {}}
        scope = current_scope()
        if scope is not None and scope.call_id:
            token = str(scope.call_id)
        else:
            token = f"ij-{uuid.uuid4().hex}"
        params["_meta"] = {"progressToken": token}
        keep: Callable[[], None] | None = None
        try:
            from ..tools.registry import deadline_keepalive

            keep = deadline_keepalive()
        except Exception:  # noqa: BLE001 — a client outside the app (scripts, tests)
            keep = None
        return await self._request("tools/call", params, keepalive=keep)

    def stderr_tail(self) -> str:
        """The pack's last stderr lines, masked (v1.342.0) — what the load
        record and the Tools page show as the reason a pack failed. ``""`` for
        a transport with no stderr (HTTP, a fake) and on any fault."""
        getter = getattr(self.transport, "stderr_tail", None)
        if not callable(getter):
            return ""
        try:
            tail = getter()
        except Exception:  # noqa: BLE001 — a diagnostic never breaks a call
            return ""
        return tail if isinstance(tail, str) else ""

    def close(self) -> None:
        self.closed = True
        # v1.415.0: ``shutdown`` (stdio) also stops a start in flight from
        # starting anything else; a transport without it is closed as before.
        closer = getattr(self.transport, "shutdown", None)
        if not callable(closer):
            closer = getattr(self.transport, "close", None)
        if callable(closer):
            closer()


def _is_method_not_found(exc: BaseException) -> bool:
    """Whether a transport error is the server's -32601 / "Method not found"."""
    text = str(exc).strip().lower()
    return text.startswith(str(_METHOD_NOT_FOUND)) or "method not found" in text


# --------------------------------------------------------------------------- #
# FakeTransport — offline test double (also handy for demos).
# --------------------------------------------------------------------------- #
class FakeTransport:
    """A canned, in-memory transport. **Never** touches a process or socket.

    ``responses`` maps a JSON-RPC method (``"tools/list"`` / ``"tools/call"``) to
    either a static result dict or a ``callable(params) -> dict``. Methods listed
    in ``raise_on`` raise ``error`` (default :class:`MCPError`) — used to exercise
    the "bad server is skipped" path. Every call is recorded on ``calls``.
    """

    def __init__(
        self,
        responses: dict[str, Any] | None = None,
        *,
        raise_on: object = None,
        error: Exception | None = None,
        instructions: str = "",
        capabilities: dict[str, Any] | None = None,
        server_info: dict[str, Any] | None = None,
    ) -> None:
        self.responses: dict[str, Any] = dict(responses or {})
        #: What a real server's ``initialize`` would have said (v1.577.0).
        self.server_instructions = instructions
        self.server_capabilities: dict[str, Any] = dict(capabilities or {})
        self.server_info: dict[str, Any] = dict(server_info or {})
        # raise_on may be a single method name, an iterable of names, or True (all).
        if raise_on is True:
            self.raise_on: object = True
        elif isinstance(raise_on, str):
            self.raise_on = {raise_on}
        elif raise_on:
            self.raise_on = set(raise_on)
        else:
            self.raise_on = set()
        self.error = error or MCPError("fake transport failure")
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append((method, dict(params or {})))
        if self.raise_on is True or (
            isinstance(self.raise_on, set) and method in self.raise_on
        ):
            raise self.error
        canned = self.responses.get(method, {})
        if callable(canned):
            return canned(params or {})
        return canned


class _StderrRing:
    """The last lines a stdio server wrote to stderr (v1.342.0).

    Bounded three ways so a chatty or hostile child can never grow the
    daemon: at most :data:`STDERR_RING_LINES` lines, at most
    :data:`STDERR_RING_BYTES` of UTF-8 across them (the OLDEST line goes
    first), and a single line is cut at :data:`STDERR_LINE_MAX` characters.
    Thread-safe: the reader thread appends, any thread reads.
    """

    __slots__ = ("_lines", "_bytes", "_lock")

    def __init__(self) -> None:
        self._lines: deque[str] = deque()
        self._bytes = 0
        self._lock = threading.Lock()

    def append(self, line: str) -> None:
        line = line.rstrip("\r\n")
        if len(line) > STDERR_LINE_MAX:
            line = line[:STDERR_LINE_MAX]
        size = len(line.encode("utf-8", errors="replace"))
        with self._lock:
            self._lines.append(line)
            self._bytes += size
            while self._lines and (
                len(self._lines) > STDERR_RING_LINES or self._bytes > STDERR_RING_BYTES
            ):
                gone = self._lines.popleft()
                self._bytes -= len(gone.encode("utf-8", errors="replace"))

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def byte_size(self) -> int:
        with self._lock:
            return self._bytes

    def text(self) -> str:
        """The kept lines joined, MASKED, cut to the last
        :data:`STDERR_TAIL_MAX` characters; ``""`` when nothing was kept."""
        lines = [ln for ln in self.lines() if ln.strip()]
        if not lines:
            return ""
        from ..detections.redact import mask  # lazy: the package loads rule files

        joined = str(mask("\n".join(lines)))
        if len(joined) > STDERR_TAIL_MAX:
            joined = joined[-STDERR_TAIL_MAX:]
        return joined


class _Waiter:
    """One stdio request in flight (v1.577.0): the dispatcher hands it its
    answer by id; the calling thread waits on ``done``.

    ``state``: ``new`` (registered, not written) → ``written`` | ``abandoned``
    (given up before the write: it is NEVER written); a written call may then
    be ``given_up``. Changed only under ``lock``, and a write happens only
    from ``new`` with the transport's write lock held, so a give-up and the
    write can never cross."""

    __slots__ = (
        "rid", "method", "cancel", "keepalive", "ctx", "token", "done", "msg", "error",
        "state", "lock", "rx_at_write", "serving", "paused", "pause_started",
    )

    def __init__(
        self,
        rid: int,
        method: str,
        cancel: threading.Event | None,
        keepalive: Callable[[], None] | None,
        ctx: contextvars.Context,
        token: str | None,
    ) -> None:
        self.rid = rid
        self.method = method
        self.cancel = cancel
        self.keepalive = keepalive
        #: The calling thread's context (``asyncio.to_thread`` copied the
        #: caller's): the interaction scope a pack's question or progress
        #: for THIS call is answered in. Run only through ``ctx.copy()`` — a
        #: Context cannot be entered by two threads at once.
        self.ctx = ctx
        self.token = token
        self.done = threading.Event()
        self.msg: dict[str, Any] | None = None
        self.error: BaseException | None = None
        self.state = "new"
        self.lock = threading.Lock()
        #: The connection's message count when this call was written: equal
        #: at give-up time = the server was SILENT for the whole wait.
        self.rx_at_write = 0
        #: Server requests attributed to this call being answered right now
        #: (the user may be filling a form): the transport floor waits.
        self.serving = 0
        self.paused = 0.0
        self.pause_started = 0.0

    def finish(self, msg: dict[str, Any] | None = None, error: BaseException | None = None) -> None:
        self.msg, self.error = msg, error
        self.done.set()

    def has_scope(self) -> bool:
        try:
            return self.ctx.get(MCP_SCOPE) is not None
        except Exception:  # noqa: BLE001 — never raises
            return False

    def paused_for(self, now: float) -> tuple[float, bool]:
        """Seconds this call spent waiting on server requests, and whether
        one is being answered now."""
        with self.lock:
            busy = self.serving > 0
            return self.paused + (now - self.pause_started if busy else 0.0), busy


class _Conn:
    """One live stdio server process and the calls in flight on it (v1.577.0).
    A respawn makes a NEW one, so a dead process's end-of-file fails only its
    own calls, never the next server's."""

    __slots__ = ("proc", "out", "ring", "err_reader", "pending", "lock", "dead", "rx")

    def __init__(
        self,
        proc: subprocess.Popen,
        out: "queue.Queue[str | None]",
        ring: _StderrRing,
        err_reader: threading.Thread | None,
    ) -> None:
        self.proc = proc
        self.out = out
        self.ring = ring
        self.err_reader = err_reader
        #: ``id -> waiter``, oldest first (dicts keep insertion order).
        self.pending: dict[int, _Waiter] = {}
        self.lock = threading.Lock()
        #: Set when its stdout ended: nothing more can be answered on it.
        self.dead = False
        #: Every JSON message the server sent so far.
        self.rx = 0

    def written(self) -> list[_Waiter]:
        with self.lock:
            return [w for w in self.pending.values() if w.state == "written"]


# --------------------------------------------------------------------------- #
# StdioTransport — real subprocess, line-delimited JSON-RPC. Lazy spawn.
# --------------------------------------------------------------------------- #
class StdioTransport:
    """Run an MCP server as a child process and exchange one JSON message per line.

    The process is spawned **lazily** on the first ``request`` (never at import or
    construction), so merely configuring a server is side-effect-free.

    Hardened in v1.291.0 (io-02 / io-05 / io-06), all in this one class because
    they are one transport:

    * **Calls arrive from worker threads** (``MCPClient`` offloads them) and
      are MULTIPLEXED (v1.577.0): many requests may be in flight on one server
      at once — a 50-second ``wait_for_decision`` no longer blocks every other
      call. One dispatcher thread per live server reads its messages and
      routes them: an answer goes to the waiter with that id (an unknown or
      late id is dropped); a server REQUEST is answered on a thread of its own
      (it may wait for the user) inside the context of the call it most
      plausibly belongs to (the oldest call in flight with an interaction
      scope, else the oldest) and with that call's cancel token; a
      notification is handled in the context of the call whose
      ``progressToken`` it carries (whose registry deadline it also restarts,
      through the ``keepalive`` the client passed) and handed to the client's
      listeners. Writes to stdin are serialised by a write lock. Starting and
      restarting the server stay serialised by ``_lock`` and only ever
      replace a process that has DIED.
    * **Every call has a deadline and a cancel.** A reader thread drains
      stdout into a ``queue.Queue`` (the shape ``repl/session.py`` uses); the
      waiting side waits on its own event, never on a ``readline()``. A call
      given up — the caller's token set (Stop, the registry deadline: ``abort``)
      or its own ``request_timeout`` — is released at once, its late answer
      is dropped, and the server is told ``notifications/cancelled`` for it.
      The server is KILLED (so nothing stays parked on a wedged pipe; the next
      call respawns it) only when it has been SILENT since that call was
      written — and, for a cancel, also nothing else is in flight. A server
      that is busy with other calls, or answered anything meanwhile, keeps
      running. A cancelled call that was not written yet is never written.
    * **The pipes are UTF-8.** MCP stdio is UTF-8 by spec and Node/Rust servers
      write raw UTF-8; ``text=True`` alone decodes with the locale codec
      (cp1252 on Windows), which crashes on five byte values and garbles the
      rest. ``errors="replace"`` so a server that wrongly emits cp1252 shows
      U+FFFD instead of killing the call.
    * **A dead server is respawned on the next call**, never retried within
      the failed one. EOF on stdout, a broken pipe on stdin or a ``poll()``
      that reports an exit all mark the server gone and raise
      :class:`MCPServerStopped` saying so — to EVERY call in flight on it.
    * **``close`` kills the process TREE**: ``npx``/``uvx`` are launchers whose
      real server is a grandchild (``cmd.exe`` → ``node``), and killing the
      launcher alone leaves the server holding the pipe. Windows: a
      kill-on-close Job (``terminals/backend``'s helper), ``taskkill /T /F``
      as the fallback; POSIX: its own session, so ``killpg`` reaches it all.
    * **stderr is kept** (v1.342.0). A second daemon reader thread drains the
      child's stderr into a bounded :class:`_StderrRing`; :meth:`stderr_tail`
      hands it out masked, and the EOF / broken-pipe errors carry its last
      lines so the model (and the Tools page, through ``mcp/tools``) can say
      WHY a pack died instead of only that it did. The reader never raises,
      ends when the pipe closes, and never blocks ``close``: a reader still
      parked on a grandchild's pipe is left to end on its own, and the
      stream is closed only once it has let go.
    """

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        request_timeout: float | None | EllipsisType = ...,
        direct: Any = None,
    ) -> None:
        self.command = command
        self.args = list(args or [])
        self.env = env
        self.cwd = cwd
        #: v1.415.0: the pack's ``npx -y`` / ``uvx`` command line parsed
        #: (``mcp.direct_launch.LaunchSpec``), or ``None``. When the launcher
        #: has said which files it runs and they still check out on disk, the
        #: server is started from them DIRECTLY (no launcher process idling
        #: beside it); a direct start that does not answer ``initialize`` falls
        #: back to the launcher once, in the same start.
        self.direct = direct
        #: The last direct start of THIS transport failed: every later spawn
        #: (a respawn after a crash) goes through the launcher.
        self._direct_failed = False
        #: How the running (or last) server was started, for the load record:
        #: ``{"direct": bool, "how": str, "note": str}``; ``None`` for a pack
        #: that is not an npx/uvx pack.
        self.launch_info: dict[str, Any] | None = None
        #: Set by :meth:`shutdown` (the connect timeout, a closed client): a
        #: start in flight must not go on to start anything else.
        self._shut = False
        #: A tighter bound for the read in flight (a direct handshake only).
        self._read_cap: float | None = None
        #: v1.415.0 review: the caller's own bound on the NEXT start (the boot
        #: connect probe sets it). With it, a direct start is not cut at
        #: ``DIRECT_INIT_TIMEOUT_S``: the launcher would need longer still, so a
        #: slow-but-healthy server is waited for and the caller decides
        #: (:meth:`give_up_direct_start`). Used once, then cleared.
        self.start_budget: float | None = None
        #: The plan of a direct start whose handshake is in flight, else None.
        self._direct_starting: Any = None
        #: Seconds one answer may take before the server is killed. ``None``
        #: means no deadline (the caller carries its own and aborts through
        #: :meth:`abort`); left unset it is :data:`DEFAULT_REQUEST_TIMEOUT_S`
        #: as it stands NOW (not as it stood when this module was imported).
        self.request_timeout: float | None = (
            DEFAULT_REQUEST_TIMEOUT_S if request_timeout is ... else request_timeout
        )
        self._proc: subprocess.Popen | None = None
        self._out: "queue.Queue[str | None] | None" = None
        self._reader: threading.Thread | None = None
        #: The CURRENT (or most recent) server's stderr ring (v1.342.0). Kept
        #: across ``close`` on purpose: a pack whose load failed is closed
        #: before anyone asks why, and the ring is the why.
        self._stderr: _StderrRing | None = None
        #: The daemon thread draining that server's stderr into the ring.
        self._err_reader: threading.Thread | None = None
        #: Windows Job handle owning the server and everything it launched.
        self._job: int | None = None
        #: The live server and its calls in flight (v1.577.0), swapped with
        #: the fields above as one tuple.
        self._conn: _Conn | None = None
        self._id = 0
        #: Serialises STARTING the server (spawn, handshake, the direct-start
        #: fallback); since v1.577.0 a request holds it only until its server
        #: is up, never across its own wait.
        self._lock = threading.Lock()
        #: Guards id allocation and ``_active``.
        self._calls_lock = threading.Lock()
        #: Serialises every write to the server's stdin (re-entrant: a call
        #: holds it across its write-state change and its write).
        self._write_lock = threading.RLock()
        #: The cancel tokens of the ``request`` calls running now, oldest
        #: first (``_inflight`` reads the newest).
        self._active: list[threading.Event | None] = []
        #: Per calling thread: the token / keepalive / server of the call it
        #: is making (``_rpc`` keeps its old two-argument shape).
        self._tls = threading.local()
        #: The server's ``initialize`` answer (v1.577.0) — read by
        #: ``MCPClient.server_instructions`` and friends.
        self.server_instructions = ""
        self.server_capabilities: dict[str, Any] = {}
        self.server_info: dict[str, Any] = {}
        #: Set by ``MCPClient``: every server notification is handed to it.
        self.notification_sink: Callable[[dict[str, Any]], None] | None = None
        #: Guards the (proc, out, job, reader) swap in :meth:`close` so that
        #: exactly ONE closer receives the live tuple. ``abort`` (the cancelled
        #: caller's thread), the in-flight worker's own timeout/EOF path and a
        #: respawn can all close at once; a second kill on the same Windows
        #: Job handle would run ``TerminateJobObject`` + ``CloseHandle`` on an
        #: already-closed handle value that Windows may have recycled for
        #: ANOTHER Job (another pack's, a terminal pane's) — and kill that.
        self._state_lock = threading.Lock()
        #: How many times a server process was spawned (diagnostics + pins).
        self.spawn_count = 0
        #: The pack's name, set by ``MCPClient`` (v1.324.0): the card that
        #: shows a pack's question says which app is asking.
        self.pack_name: str | None = None

    #: ``MCPClient`` hands this transport the registry deadline's keepalive.
    accepts_keepalive = True

    # -- lifecycle ----------------------------------------------------------
    @property
    def pid(self) -> int | None:
        """The live server's pid, or ``None`` when no server is running."""
        proc = self._proc
        return proc.pid if proc is not None else None

    @property
    def _inflight(self) -> threading.Event | None:
        """The cancel token of the newest ``request`` running now (starting
        its server or waiting for its answer), or ``None``."""
        with self._calls_lock:
            return self._active[-1] if self._active else None

    def inflight_count(self) -> int:
        """How many requests are on the wire (written, not yet answered or
        given up) to the live server."""
        conn = self._conn
        return len(conn.written()) if conn is not None else 0

    def _ensure_started(self, cancel: threading.Event | None = None) -> None:
        """Spawn the server (or respawn one that exited). Lock held.

        ``cancel`` is the calling request's token. A cancel that lands WHILE
        the server is spawning finds ``_proc`` still ``None``, so
        :meth:`abort` has nothing to kill and never runs again; without a
        re-check here the worker would go on to handshake, send the cancelled
        request and (with no transport deadline — every registry pack) park
        in ``_read`` for ever holding ``_lock``, wedging the pack until the
        app restarted. So the fresh tuple is swapped in and the token checked
        under ONE ``_state_lock`` section: either ``abort``'s ``close()``
        sees the live tuple and kills it, or this check sees the token (set
        before ``abort`` is called) and kills the tuple itself.
        """
        live = self._proc
        if live is not None:
            conn = self._conn
            if live.poll() is None and not (conn is not None and conn.dead):
                return
            # The server exited on its own (crash, update, OOM) — or its
            # stdout ended, so it can answer nothing more. Forget it and
            # start a fresh one — writing into the dead pipe raised
            # ``OSError(22)`` on every later call until the app restarted.
            # (A respawn only ever replaces a DEAD server: calls in flight on
            # a live one are never cut off by another call's start.)
            log.warning("mcp stdio server %s exited (code %s); restarting it",
                        self.command, live.returncode)
            # Through close(): the swap-first path, so an abort() landing during
            # this respawn can never kill the same tuple a second time.
            self.close()
        # v1.415.0: a direct start when the launcher's answer is certain.
        plan = None
        why = ""
        if self.direct is not None and not self._direct_failed:
            from . import direct_launch

            plan, why = direct_launch.plan(self.direct)
        argv = list(plan.argv) if plan is not None else [self.command, *self.args]
        spawn_env = plan.env_for(self.env) if plan is not None else self.env
        popen_kw: dict[str, Any] = {}
        if os.name != "nt":
            # Its own session, so ``killpg`` in ``_kill`` reaches the whole tree.
            popen_kw["start_new_session"] = True

        def _spawn(suspended: bool) -> tuple[subprocess.Popen, _StderrRing, threading.Thread]:
            kw = dict(popen_kw)
            if suspended:
                # v1.346.1: born SUSPENDED so the Job below is assigned BEFORE
                # the launcher can run a single instruction. A child spawned
                # before ``AssignProcessToJobObject`` is NOT in the Job, so an
                # ``npx``-style launcher that forked its real server in that
                # window left a wedged grandchild on the pipe that
                # ``TerminateJobObject`` could not reach — the v1.291.0 kill
                # test went red on a 48-minute CI runner exactly there. The
                # same create→assign→resume shape ``core/procs.spawn`` uses.
                from ..core.procs import CREATE_SUSPENDED

                kw["creationflags"] = int(kw.get("creationflags", 0) or 0) | CREATE_SUSPENDED
            child = subprocess.Popen(  # noqa: S603 — command comes from trusted config
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=spawn_env,
                cwd=self.cwd,
                **kw,
            )
            self.spawn_count += 1
            # The child's stderr is drained on its OWN daemon thread (never the
            # event loop, never the stdout reader — a pack that prints a page
            # of warnings before it answers must not stall the handshake). A
            # fresh ring per spawn: the tail always belongs to THIS server.
            ring = _StderrRing()
            pump = threading.Thread(
                target=self._pump_stderr,
                args=(child.stderr, ring),
                name=f"mcp-stderr-{child.pid}",
                daemon=True,
            )
            pump.start()
            return child, ring, pump

        try:
            proc, stderr_ring, err_reader = _spawn(suspended=os.name == "nt")
        except OSError as exc:
            if plan is None:
                raise
            # The direct start could not even be created (the file went away
            # between the check and the spawn): the launcher, now.
            return self._direct_fell_back(plan, f"{type(exc).__name__}: {exc}", "", cancel)
        job: int | None = None
        if os.name == "nt":
            handle = getattr(proc, "_handle", None)
            if handle is not None:
                from ..core.procs import _resume
                from ..terminals.backend import _win_job_for, _win_terminate_job

                job = _win_job_for(int(handle))
                if not _resume(int(handle)):
                    # It never ran an instruction, so stopping it is free;
                    # start it plainly (no Job) rather than leave a suspended
                    # child behind — the fallback ``core/procs.spawn`` takes.
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except Exception:  # noqa: BLE001 — already gone
                        pass
                    if job is not None:
                        _win_terminate_job(job)
                        job = None
                    proc, stderr_ring, err_reader = _spawn(suspended=False)
        out: "queue.Queue[str | None]" = queue.Queue()
        reader = threading.Thread(
            target=self._pump_stdout,
            args=(proc.stdout, out),
            name=f"mcp-stdio-{proc.pid}",
            daemon=True,
        )
        reader.start()
        conn = _Conn(proc, out, stderr_ring, err_reader)
        # v1.577.0: ONE dispatcher per server routes everything it says (see
        # the class docstring); it ends with the server's stdout.
        threading.Thread(
            target=self._dispatch,
            args=(conn,),
            name=f"mcp-dispatch-{proc.pid}",
            daemon=True,
        ).start()
        with self._state_lock:  # one atomic tuple, never half of one to a closer
            self._proc, self._out, self._job, self._reader = proc, out, job, reader
            self._stderr, self._err_reader = stderr_ring, err_reader
            self._conn = conn
            cancelled = (cancel is not None and cancel.is_set()) or self._shut
        if cancelled:
            # The caller gave up during the spawn (abort() found nothing to
            # kill): kill the fresh server before it is ever spoken to. Same
            # for a transport shut down meanwhile (the connect timeout).
            self.close()
            raise MCPNotSentError("the call was cancelled before it was sent")
        if plan is None:
            self._handshake()
            if self.direct is not None and not self._direct_failed:
                self.launch_info = {
                    "direct": False,
                    "how": self.direct.launcher_name,
                    "note": f"Started through {self.direct.launcher_name}: {why}.",
                }
            self._after_start(plan_failed=bool(getattr(why, "stale", False)))
            return
        from . import direct_launch

        budget, self.start_budget = self.start_budget, None
        self._direct_starting = plan
        try:
            try:
                # With a caller's bound (the connect probe), the direct start
                # gets all of it; without one (a respawn in a call), the cap.
                self._handshake(
                    timeout=None if budget is not None else direct_launch.DIRECT_INIT_TIMEOUT_S
                )
            finally:
                self._direct_starting = None
        except MCPServerStopped as exc:
            if (cancel is not None and cancel.is_set()) or self._shut:
                raise  # the caller gave up: never start anything else
            # The EOF words already carry the child's last output; a timeout's
            # do not, so the ring is read for those.
            text = str(exc).split("; it will be restarted", 1)[0]
            tail = "" if "its last output" in text else self.stderr_tail()
            return self._direct_fell_back(plan, text, tail, cancel)
        self.launch_info = {"direct": True, "how": plan.describe(), "note": ""}
        self._after_start(plan_failed=False)

    def _handshake(self, timeout: float | None = None) -> None:
        """MCP handshake: initialize (request), then the initialized
        notification. ``timeout`` bounds the answer tighter than
        ``request_timeout`` (a direct start, v1.415.0)."""
        self._read_cap = timeout
        try:
            result = self._rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": client_capabilities(),
                    "clientInfo": _CLIENT_INFO,
                },
            )
        finally:
            self._read_cap = None
        # v1.577.0: what the server said about itself (its instructions for
        # using its tools, what it supports) is kept for the client.
        (
            self.server_instructions,
            self.server_capabilities,
            self.server_info,
        ) = _init_fields(result)
        self._write({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _direct_fell_back(
        self, plan: Any, why: str, tail: str, cancel: threading.Event | None
    ) -> None:
        """A direct start did not answer: kill what it left, hold this pack on
        its launcher (here for good, in the kept answer for a day) and start
        it through the launcher ONCE, now. Said in ``launch_info``, which the
        load record carries."""
        from . import direct_launch

        self.close()
        self._direct_failed = True
        direct_launch.note_direct_failed(plan.spec, why)
        try:
            from ..detections.redact import mask

            tail = mask(tail or "")
        except Exception:  # noqa: BLE001 — never break a start over a note
            tail = ""
        tail = " | ".join(p for p in tail.splitlines() if p.strip())[-300:]
        name = plan.spec.launcher_name
        log.warning("mcp direct start of %s failed (%s); starting it through %s",
                    plan.spec.spec, why, name)
        self.launch_info = {
            "direct": False,
            "how": name,
            "note": (
                f"The direct start ({plan.describe()}) did not answer ({why}"
                + (f"; its last output: {tail}" if tail else "")
                + f"), so it was started through {name} instead."
            ),
        }
        self._ensure_started(cancel)

    def _after_start(self, *, plan_failed: bool) -> None:
        """A server answered: let the launcher be asked in the background when
        this pack has no (fresh) answer yet. Never blocks, never raises."""
        if self.direct is None:
            return
        try:
            from . import direct_launch

            direct_launch.note_started(self.direct, plan_failed=plan_failed)
        except Exception:  # noqa: BLE001 — bookkeeping never breaks a start
            pass

    def give_up_direct_start(self, budget: float) -> bool:
        """The caller's bound ran out while a DIRECT start had not answered
        yet (v1.415.0 review): hold this pack on its launcher (here, and in the
        kept answer for a day), say so in ``launch_info`` and return True so
        the caller tries the load ONCE more through the launcher. False when
        no direct start was in flight (then nothing is noted)."""
        plan = self._direct_starting
        if plan is None:
            return False
        from . import direct_launch

        why = f"the MCP server did not answer within {float(budget):g} s"
        self._direct_failed = True
        direct_launch.note_direct_failed(plan.spec, why)
        name = plan.spec.launcher_name
        self.launch_info = {
            "direct": False,
            "how": name,
            "note": (
                f"The direct start ({plan.describe()}) did not answer ({why}), "
                f"so it was started through {name} instead."
            ),
        }
        return True

    def shutdown(self) -> None:
        """Close for good from OUTSIDE a start (the connect timeout, a closed
        client): a start still in flight kills what it made and starts
        nothing else. A later request starts afresh."""
        self._shut = True
        self.close()

    @staticmethod
    def _pump_stdout(stream: Any, out: "queue.Queue[str | None]") -> None:
        """Drain the server's stdout into a queue, forever, in its own thread.
        Holds at most ``STDOUT_QUEUE_MAX`` lines, dropping the oldest."""
        try:
            if stream is not None:
                for line in stream:
                    while out.qsize() >= STDOUT_QUEUE_MAX:
                        try:
                            out.get_nowait()
                        except queue.Empty:  # the caller took it first
                            break
                    out.put(line)
        except Exception:  # pragma: no cover - pipe torn down mid-read
            pass
        finally:
            out.put(None)  # EOF sentinel: the server is gone

    @staticmethod
    def _pump_stderr(stream: Any, ring: _StderrRing) -> None:
        """Drain the server's stderr into ``ring`` on its own daemon thread
        (v1.342.0). Ends when the pipe closes; never raises into anything —
        a torn-down pipe, a decode fault or a ring fault all end the thread
        quietly, because this thread exists only to remember, never to act."""
        try:
            if stream is not None:
                for line in stream:
                    try:
                        ring.append(line)
                    except Exception:  # pragma: no cover - the ring never raises
                        pass
        except Exception:  # pragma: no cover - pipe torn down mid-read
            pass

    @staticmethod
    def _close_stderr(proc: subprocess.Popen, err_reader: threading.Thread | None) -> None:
        """Close the dead server's stderr once its reader has let go.

        Same rule as stdout in :meth:`_kill`: ``close`` on a buffered pipe
        contends for the lock a parked ``readline`` holds, so a reader still
        parked on a pipe a grandchild kept open is NOT joined to the end and
        the stream is left to the reader (a daemon thread; it ends with the
        pipe). The join is bounded, so ``close`` is never blocked by it."""
        if err_reader is not None:
            err_reader.join(timeout=_STDERR_SETTLE_S)
        if err_reader is None or not err_reader.is_alive():
            try:
                if proc.stderr is not None:
                    proc.stderr.close()
            except Exception:  # pragma: no cover - already closed
                pass

    @staticmethod
    def _kill(
        proc: subprocess.Popen | None,
        out: "queue.Queue[str | None] | None",
        job: int | None,
        reader: threading.Thread | None,
    ) -> None:
        """Kill the server's whole process tree, then close its pipes. Never raises.

        Lock-free on purpose: :meth:`abort` and :meth:`close` run on a thread
        OTHER than the one parked (holding the lock) on the server's answer.
        The EOF sentinel pushed last is what wakes that thread immediately,
        whether or not a grandchild still holds the pipe open.
        """
        if proc is None:
            return
        alive = proc.poll() is None
        try:
            if proc.stdin is not None:
                proc.stdin.close()  # EOF: a well-behaved server exits on it
        except Exception:  # pragma: no cover - already closed
            pass
        if alive:
            killed = False
            if os.name == "nt":
                from ..terminals.backend import _tree_kill

                killed = _tree_kill(proc, job, alive)
            else:
                try:
                    import signal

                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    killed = True
                except Exception:  # noqa: BLE001 — not a group leader / gone
                    killed = False
            if not killed:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001 — already gone
                    pass
            try:
                proc.wait(timeout=_KILL_GRACE_S)
            except Exception:  # noqa: BLE001 — a straggler; the pipes close below
                pass
        elif job is not None and os.name == "nt":
            # The launcher exited but its job may still hold grandchildren.
            from ..terminals.backend import _win_terminate_job

            _win_terminate_job(job)
        # stdout is closed only once the reader thread has let go of it: a
        # ``BufferedReader.close`` contends for the buffer lock a parked
        # ``readline`` holds, so closing under a surviving grandchild would
        # hang THIS thread instead of freeing anything.
        if reader is not None:
            reader.join(timeout=_KILL_GRACE_S)
        if reader is None or not reader.is_alive():
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:  # pragma: no cover - already closed
                pass
        if out is not None:
            out.put(None)

    def close(self) -> None:
        """Forget the server, then kill its tree and close its pipes.

        The swap is atomic under ``_state_lock``: whoever wins holds the only
        reference to the live tuple; every concurrent closer sees ``None`` and
        returns. The kill itself runs OUTSIDE the lock (it can block for
        ``_KILL_GRACE_S`` on ``wait``/``join``). Every call still in flight
        on the killed server fails with :class:`MCPServerStopped` (its
        dispatcher reads the end of the pipe).
        """
        self._close_conn(None)

    def _close_conn(self, expect: "_Conn | None") -> None:
        """:meth:`close`, but when ``expect`` is given only if that server is
        still the live one — a dead server's own paths (its end-of-file, a
        broken pipe, a give-up) never kill the server that replaced it."""
        with self._state_lock:
            if expect is not None and self._conn is not expect:
                return
            proc, out, job, reader = self._proc, self._out, self._job, self._reader
            self._proc, self._out, self._job, self._reader = None, None, None, None
            self._conn = None
            err_reader, self._err_reader = self._err_reader, None
            # ``_stderr`` is deliberately kept: the ring outlives the server
            # so ``stderr_tail`` can still say why it died.
        if proc is None:
            return
        self._kill(proc, out, job, reader)
        self._close_stderr(proc, err_reader)

    # -- stderr (v1.342.0) --------------------------------------------------
    @staticmethod
    def _ring_text(ring: "_StderrRing | None") -> str:
        if ring is None:
            return ""
        try:
            return ring.text()
        except Exception:  # noqa: BLE001 — a diagnostic never breaks a call
            return ""

    def stderr_tail(self) -> str:
        """The server's last stderr lines — the current server's, or the most
        recent one's after it died — joined, MASKED (``detections.redact.
        mask``) and cut to the last :data:`STDERR_TAIL_MAX` characters.
        ``""`` when no server ever ran or it wrote nothing. Never raises."""
        return self._ring_text(self._stderr)

    def _tail_for_error(self, conn: "_Conn | None" = None) -> str:
        """The tail an :class:`MCPServerStopped` carries: lets the stderr
        reader drain a dead child's last lines (bounded by
        :data:`_STDERR_SETTLE_S`), then the masked tail cut to the last
        :data:`STDERR_ERROR_MAX` characters, newlines folded to ``" | "`` so
        the error stays one readable line. ``conn``: THAT server's ring (a
        respawn may already have replaced it)."""
        err_reader = conn.err_reader if conn is not None else self._err_reader
        if err_reader is not None and err_reader.is_alive():
            err_reader.join(timeout=_STDERR_SETTLE_S)
        if conn is None or conn.ring is self._stderr:
            tail = self.stderr_tail()
        else:
            tail = self._ring_text(conn.ring)
        if not tail:
            return ""
        if len(tail) > STDERR_ERROR_MAX:
            tail = tail[-STDERR_ERROR_MAX:]
        return " | ".join(part for part in tail.splitlines() if part.strip())

    @staticmethod
    def _stopped_text(before: str, tail: str) -> str:
        """``before`` (the words that stood here before v1.342.0, kept byte
        for byte) + the tail clause when there is one + the restart promise +
        the fixed Settings sentence."""
        return (
            before
            + (f"; its last output: {tail}" if tail else "")
            + "; it will be restarted on the next call. "
            + SETTINGS_FIX_SENTENCE
        )

    def _closed_error(self, conn: "_Conn | None") -> MCPServerStopped:
        """The error for a call whose server's stdout ENDED: waits a moment
        for the exit code (the pipe can close before the exit is reaped — it
        is the one clue), reads the tail, forgets that server, and words it
        exactly as the v1.342.0 EOF error."""
        code = None
        if conn is not None:
            proc = conn.proc
            try:
                proc.wait(timeout=0.5)
            except Exception:  # noqa: BLE001 — a launcher still winding down
                pass
            code = proc.returncode if proc.poll() is not None else None
        tail = self._tail_for_error(conn) if conn is not None else ""
        if conn is not None:
            self._close_conn(conn)
        return MCPServerStopped(
            self._stopped_text(
                "the MCP server closed the connection"
                + (f" (exit code {code})" if code is not None else ""),
                tail,
            )
        )

    def abort(self, cancel: threading.Event) -> None:
        """The caller of an in-flight request gave up (deadline / Cancel).

        v1.577.0: only THAT call is given up (:meth:`_give_up`): it is
        released, its late answer dropped, and the server is sent
        ``notifications/cancelled`` for it. The server is killed only when it
        has been silent since the call was written and nothing else is in
        flight on it (a wedged server must not keep the pipe). A call not yet
        written is never written; one whose server is still SPAWNING (no
        waiter yet) is caught by the token re-checks ``_ensure_started`` and
        ``request`` run before anything is written; a handshake in flight for
        it is given up, which kills the half-started server.
        """
        conn = self._conn
        if conn is None or cancel is None:
            return
        with conn.lock:
            mine = [w for w in conn.pending.values() if w.cancel is cancel]
        for waiter in mine:
            self._give_up(conn, waiter, "cancel")

    def _give_up(
        self, conn: _Conn, waiter: _Waiter, kind: str, timeout: float | None = None
    ) -> BaseException | None:
        """Release ``waiter`` (``kind`` "cancel" or "timeout"), deciding whether
        the server dies with it. Returns the error the waiter was finished
        with, or ``None`` when it had already been answered or failed.
        Idempotent: the first caller to take it out of ``pending`` decides."""
        with conn.lock:
            if conn.pending.get(waiter.rid) is not waiter:
                return None
            del conn.pending[waiter.rid]
            others = any(w.state == "written" for w in conn.pending.values())
            silent = conn.rx == waiter.rx_at_write
        with waiter.lock:
            written = waiter.state == "written"
            waiter.state = "given_up" if written else "abandoned"
        if not written:
            err: BaseException = MCPNotSentError("the call was cancelled before it was sent")
            waiter.finish(error=err)
            return err
        # The handshake is never left half-done; otherwise only a server that
        # said NOTHING since this call was written is treated as wedged — and
        # a user's cancel never takes other calls down with it.
        kill = waiter.method == "initialize" or (
            silent and (kind == "timeout" or not others)
        )
        if kill:
            self._close_conn(conn)
        else:
            self._send_cancelled(
                conn,
                waiter.rid,
                "the caller stopped waiting" if kind == "cancel" else "the request timed out",
            )
        if kind == "timeout":
            secs = float(timeout) if timeout is not None else 0.0
            if kill:
                err = MCPServerStopped(
                    f"the MCP server did not answer within {secs:g} s; "
                    "it was stopped and will be restarted on the next call"
                )
            else:
                err = MCPError(
                    f"the MCP server did not answer within {secs:g} s; the call was "
                    "cancelled (the server kept running: it was still sending messages)"
                )
        else:
            err = MCPError("the call was cancelled")
        waiter.finish(error=err)
        return err

    def _send_cancelled(self, conn: _Conn, rid: int, reason: str) -> None:
        """Tell the server we gave up on request ``rid`` (the spec's
        ``notifications/cancelled``). Best-effort: never raises."""
        if conn.dead:
            return
        try:
            self._write(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": rid, "reason": reason},
                },
                conn,
            )
        except Exception as exc:  # noqa: BLE001 — the server may be gone already
            log.debug("could not tell %s request %s was cancelled: %s", self._pack(), rid, exc)

    # -- io -----------------------------------------------------------------
    def _write(self, message: dict[str, Any], conn: "_Conn | None" = None) -> None:
        if conn is None:
            conn = self._conn
        proc = conn.proc if conn is not None else self._proc
        assert proc is not None and proc.stdin is not None
        data = json.dumps(message) + "\n"
        try:
            with self._write_lock:
                proc.stdin.write(data)
                proc.stdin.flush()
        except (OSError, ValueError) as exc:  # BrokenPipe, EINVAL, closed file
            # The tail is read BEFORE close(): close forgets the reader, and
            # the child's last words are the one clue to why the pipe broke.
            tail = self._tail_for_error(conn)
            if conn is not None:
                self._close_conn(conn)
            else:
                self.close()
            raise MCPServerStopped(
                self._stopped_text(
                    f"the MCP server stopped ({type(exc).__name__}: {exc})", tail
                )
            ) from exc

    # -- the dispatcher (v1.577.0) -----------------------------------------
    def _dispatch(self, conn: _Conn) -> None:
        """Route everything one server says, until its stdout ends. Runs on
        its own daemon thread; never raises; never blocks on a user (server
        requests are answered on threads of their own)."""
        out = conn.out
        while True:
            try:
                item = out.get()
            except Exception:  # noqa: BLE001 — never raises
                item = None
            if item is None:
                self._on_eof(conn)
                return
            line = item.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # ignore non-JSON log noise on stdout
            for one in msg if isinstance(msg, list) else [msg]:
                try:
                    self._route(conn, one)
                except Exception as exc:  # noqa: BLE001 — one bad message never stops routing
                    log.debug("mcp %s: a message could not be routed: %s", self._pack(), exc)

    def _route(self, conn: _Conn, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        with conn.lock:
            conn.rx += 1
        if "method" in msg:
            if msg.get("id") is not None:
                # A server→client request (v1.322.0 / v1.324.0). Checked
                # FIRST: a server's ids are its own and may collide with ours.
                owner = self._owner_for_request(conn)
                if owner is not None:
                    # Counted HERE, before the thread starts, so the call's
                    # transport floor can never fire in between.
                    with owner.lock:
                        owner.serving += 1
                        if owner.serving == 1:
                            owner.pause_started = time.monotonic()
                threading.Thread(
                    target=self._serve,
                    args=(conn, msg, owner),
                    name=f"mcp-serve-{conn.proc.pid}",
                    daemon=True,
                ).start()
            else:
                self._on_notification(conn, msg)
            return
        rid = msg.get("id")
        if rid is None or isinstance(rid, bool) or not isinstance(rid, (int, str)):
            return
        with conn.lock:
            waiter = conn.pending.pop(rid, None)
            if waiter is None and isinstance(rid, str) and rid.isdigit():
                waiter = conn.pending.pop(int(rid), None)
        if waiter is None:
            # The answer to a call that already gave up (or a foreign id).
            log.debug("mcp %s: dropped an answer to unknown request %r", self._pack(), rid)
            return
        waiter.finish(msg=msg)

    def _owner_for_request(self, conn: _Conn) -> _Waiter | None:
        """The call a server request most plausibly belongs to: the oldest one
        in flight whose caller has an interaction scope (someone can answer),
        else the oldest one in flight, else none."""
        live = conn.written()
        for waiter in live:
            if waiter.has_scope():
                return waiter
        return live[0] if live else None

    def _serve(self, conn: _Conn, msg: dict[str, Any], owner: _Waiter | None) -> None:
        """Answer one server request on its own thread, in the owning call's
        context and with its cancel token, and write the reply. Never raises."""
        try:
            if owner is not None:
                reply = owner.ctx.copy().run(
                    serve_server_request, self._pack(), msg, owner.cancel
                )
            else:
                # Nothing in flight: no one can answer (decline / refuse).
                reply = contextvars.Context().run(serve_server_request, self._pack(), msg, None)
        except Exception as exc:  # noqa: BLE001 — serve_server_request never raises
            log.warning("mcp %s: could not answer its request: %s", self._pack(), exc)
            reply = plain_reply(msg)
        finally:
            if owner is not None:
                with owner.lock:
                    owner.serving -= 1
                    if owner.serving == 0:
                        # Time spent waiting on the user is not the server
                        # being wedged: the transport floor did not run.
                        owner.paused += time.monotonic() - owner.pause_started
        if conn.dead:
            return
        try:
            self._write(reply, conn)
        except Exception as exc:  # noqa: BLE001 — the server went away meanwhile
            log.debug("mcp %s: its request's reply was not delivered: %s", self._pack(), exc)

    def _on_notification(self, conn: _Conn, msg: dict[str, Any]) -> None:
        """A server notification: progress goes to the call whose token it
        carries (its card, its deadline); every notification goes to the
        client's listeners. Never raises, never blocks for long."""
        token = _note_token(msg)
        owner: _Waiter | None = None
        if token is not None:
            with conn.lock:
                for waiter in conn.pending.values():
                    if waiter.token == token:
                        owner = waiter
                        break
        try:
            if owner is not None:
                if owner.keepalive is not None:
                    try:
                        owner.keepalive()
                    except Exception:  # noqa: BLE001 — the loop may be closed
                        pass
                owner.ctx.copy().run(handle_notification, self._pack(), msg)
            else:
                contextvars.Context().run(handle_notification, self._pack(), msg)
        except Exception as exc:  # noqa: BLE001 — handle_notification never raises
            log.debug("mcp %s: notification dropped: %s", self._pack(), exc)
        sink = self.notification_sink
        if callable(sink):
            try:
                sink(msg)
            except Exception as exc:  # noqa: BLE001 — a sink never breaks routing
                log.debug("mcp %s: notification sink failed: %s", self._pack(), exc)

    def _on_eof(self, conn: _Conn) -> None:
        """The server's stdout ended: EVERY call in flight on it fails with
        :class:`MCPServerStopped` (the v1.342.0 words) and the server is
        forgotten, so the next call respawns it. With nothing in flight the
        server is left for ``_ensure_started``'s ``poll()`` to replace."""
        with conn.lock:
            conn.dead = True
            waiters = list(conn.pending.values())
            conn.pending.clear()
        if not waiters:
            return
        first = self._closed_error(conn)
        for i, waiter in enumerate(waiters):
            waiter.finish(error=first if i == 0 else MCPServerStopped(str(first)))

    def _pack(self) -> str:
        """The pack's name for ``interact`` (the client sets it)."""
        return self.pack_name or "mcp"

    def _rpc(self, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
        """One request on the wire and its answer. The calling thread's
        token and keepalive come from ``request`` through ``_tls`` (so this
        keeps the shape tests observe it by)."""
        tls = self._tls
        conn = getattr(tls, "conn", None) or self._conn
        return self._call(
            conn,
            method,
            params,
            cancel=getattr(tls, "cancel", None),
            keepalive=getattr(tls, "keepalive", None),
            cap=self._read_cap if method == "initialize" else None,
        )

    def _call(
        self,
        conn: "_Conn | None",
        method: str,
        params: dict[str, Any] | None,
        *,
        cancel: threading.Event | None,
        keepalive: Callable[[], None] | None,
        cap: float | None,
    ) -> dict[str, Any]:
        if conn is None:
            raise MCPServerStopped(self._stopped_text("the MCP server closed the connection", ""))
        with self._calls_lock:
            self._id += 1
            rid = self._id
        waiter = _Waiter(
            rid, method, cancel, keepalive, contextvars.copy_context(), _progress_token(params)
        )
        with conn.lock:
            dead = conn.dead
            if not dead:
                conn.pending[rid] = waiter
        if dead:
            raise self._closed_error(conn)
        timeout = self.request_timeout
        if cap is not None:
            # A direct start's handshake (v1.415.0): tighter than the floor.
            timeout = cap if timeout is None else min(float(timeout), float(cap))
        with self._write_lock:
            with waiter.lock:
                go = waiter.state == "new" and not (cancel is not None and cancel.is_set())
                waiter.state = "written" if go else "abandoned"
            if not go:
                # A cancelled request is NEVER written (it may have side effects).
                with conn.lock:
                    conn.pending.pop(rid, None)
                raise MCPNotSentError("the call was cancelled before it was sent")
            with conn.lock:
                waiter.rx_at_write = conn.rx
            try:
                self._write(_envelope(rid, method, params), conn)
            except BaseException:
                with conn.lock:
                    conn.pending.pop(rid, None)
                raise
        start = time.monotonic()
        while not waiter.done.is_set():
            wait = _WAIT_SLICE_S
            if cancel is not None and cancel.is_set():
                # Never a busy loop: a give-up that kills can take seconds
                # before the waiter is finished, so wait a slice after it.
                self._give_up(conn, waiter, "cancel")
            elif timeout is not None:
                now = time.monotonic()
                paused, busy = waiter.paused_for(now)
                remaining = start + float(timeout) + paused - now
                if not busy:
                    if remaining <= 0:
                        self._give_up(conn, waiter, "timeout", timeout)
                    else:
                        wait = min(wait, remaining)
            waiter.done.wait(wait)
        if waiter.error is not None:
            raise waiter.error
        return _extract_result(waiter.msg or {})

    # -- transport interface ------------------------------------------------
    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        cancel: threading.Event | None = None,
        keepalive: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """One JSON-RPC call; many may run at once (v1.577.0). ``cancel``:
        the caller's token (see :meth:`abort`); ``keepalive``: called whenever
        the server reports progress on this call's ``progressToken``."""
        with self._calls_lock:
            self._active.append(cancel)
        try:
            # Wait for the START lock in short slices so a caller that gave up
            # while another call starts the server never sends at all.
            while not self._lock.acquire(timeout=0.1):
                if cancel is not None and cancel.is_set():
                    raise MCPNotSentError("the call was cancelled before it was sent")
            try:
                if cancel is not None and cancel.is_set():
                    raise MCPNotSentError("the call was cancelled before it was sent")
                self._shut = False  # a NEW call: a past shutdown() is over
                spawned_before = self.spawn_count
                self._tls.cancel = cancel  # the handshake's call is this one's
                try:
                    self._ensure_started(cancel)
                finally:
                    self._tls.cancel = None
                if cancel is not None and cancel.is_set():
                    # Cancelled during the spawn/handshake but after the
                    # spawn's own check: a cancelled request is never written
                    # (it may have side effects), and a server THIS call
                    # started goes with it, exactly as abort() would have
                    # done had it caught it live — unless others use it now.
                    conn = self._conn
                    if self.spawn_count != spawned_before and (
                        conn is None or not conn.written()
                    ):
                        self.close()
                    raise MCPNotSentError("the call was cancelled before it was sent")
                conn = self._conn
            finally:
                self._lock.release()
            tls = self._tls
            tls.cancel, tls.keepalive, tls.conn = cancel, keepalive, conn
            try:
                return self._rpc(method, params)
            finally:
                tls.cancel = tls.keepalive = tls.conn = None
        finally:
            with self._calls_lock:
                try:
                    self._active.remove(cancel)
                except ValueError:  # pragma: no cover — always added above
                    pass


# --------------------------------------------------------------------------- #
# HttpTransport — real HTTP / streamable-http (JSON or SSE). Lazy httpx.
# --------------------------------------------------------------------------- #
#: C20-A15 (P1): Hard response byte cap for HTTP/SSE MCP exchanges (8 MiB) so
#: an oversized JSON or SSE payload from a remote server cannot OOM the daemon.
MAX_HTTP_RESPONSE_BYTES = 8 * 1024 * 1024


def _is_loopback_or_private_host(url: str) -> bool:
    """C8-A13 (P2): True when *url* targets loopback, RFC 1918 LAN, link-local,
    Tailscale (100.64.0.0/10 or ``.ts.net``), or a private LAN host name so
    ``httpx.Client`` skips ambient ``HTTP_PROXY`` / ``HTTPS_PROXY``."""
    from .sign_in import is_loopback_url

    if is_loopback_url(url):
        return True
    try:
        from ..providers.egress import private_host

        return bool(private_host(url))
    except Exception:  # noqa: BLE001
        return False


class HttpTransport:
    """POST JSON-RPC to an MCP HTTP endpoint. The ``httpx`` client is created
    lazily on first use so no socket/connection pool exists until a real call.

    v1.322.0:

    * **The answer is the message with OUR id.** A Streamable-HTTP server may
      stream ``notifications/progress``, ``notifications/message`` (logging)
      or its own requests BEFORE the response; taking the first ``data:``
      payload returned a notification, which unwrapped to ``{}`` and read as a
      successful call with empty output. A stream that ends without our id is
      an :class:`MCPError` naming the server.
    * **The body is READ AS IT STREAMS** (``client.stream``) so a server
      request inside the stream is answered while the server still waits:
      ``ping`` gets an empty result, anything else -32601, each POSTed back to
      the endpoint (with the session id) — the Streamable-HTTP way a client
      answers. A client object without ``stream`` (a minimal test double)
      falls back to reading the whole body, where server requests are still
      answered, but only after the stream has ended.
    * **The read timeout follows the caller's deadline.** ``timeout`` is only
      the DEFAULT for calls that carry no registry deadline (the LTM brain, a
      boot ``tools/list`` — itself bounded by the connect probe). A registry
      tool call passes ``timeout=`` per call (see :func:`_call_read_timeout`):
      what is left of ``config.tool_call_timeout_s`` plus a grace, or ``None``
      when the user disabled the deadline. It used to be a flat 30 s, so a
      remote pack call longer than that died with ``ReadTimeout`` under a
      600 s deadline. CONNECTING stays bounded by ``connect_timeout``.
      There is no ``abort``: a cancelled call's worker thread is NOT
      interrupted, it unwinds when its read timeout (deadline + grace) lapses.

    v1.577.0: calls run CONCURRENTLY — the lock covers only the one-time
    handshake (which captures the session id) and id allocation; each
    exchange is its own POST on the thread-safe ``httpx.Client``. The
    ``initialize`` answer is kept (``server_instructions`` /
    ``server_capabilities`` / ``server_info``); progress on a call's own
    ``progressToken`` in its event stream calls that call's ``keepalive``;
    every notification read is handed to ``notification_sink`` (the client's
    listeners).
    """

    #: ``MCPClient`` passes the per-call read timeout to transports with this.
    accepts_call_timeout = True
    #: ... and the registry deadline's keepalive (v1.577.0).
    accepts_keepalive = True

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = 30.0,
        connect_timeout: float = HTTP_CONNECT_TIMEOUT_S,
        client_factory: Callable[[], Any] | None = None,
        name: str | None = None,
        token_source: Any = None,
        bare: bool = False,
    ) -> None:
        self.url = url
        self.headers = dict(headers or {})
        #: Next leaps 45-a: an extension the user signed in to in the browser
        #: (``mcp/sign_in.TokenSource``): ``current()`` answers the access
        #: token (renewing one about to run out, one renewal at a time per
        #: extension), ``after_unauthorized(sent)`` renews once after a 401.
        #: The token rides ONE header on each request and is never stored on
        #: this object past the call that read it, logged or put in an error.
        self.token_source = token_source
        #: The extension holds no credential at all (``mcp/secrets.
        #: holds_credential``, the one rule): a 401 then raises
        #: :class:`SignInNeeded` with ``bare=True`` so the add door can ask
        #: whether it offers a browser sign-in.
        self.bare = bool(bare)
        #: Default READ timeout (seconds; ``None`` = unbounded) for a call that
        #: carries no deadline of its own.
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        #: The pack's name, for error text. The URL is NOT used in errors: a
        #: pack URL can carry a key in its query string.
        self.name = name
        #: Set by ``MCPClient`` (v1.324.0) — the name a pack's question shows.
        self.pack_name: str | None = None
        self._client_factory = client_factory
        self._client: Any | None = None
        self._id = 0
        #: Serialises the handshake and id allocation: ``MCPClient`` runs
        #: calls on worker threads, and two first calls must not both
        #: handshake or share an id.
        self._lock = threading.Lock()
        # Streamable-HTTP session state: servers (FastMCP et al.) REQUIRE an
        # `initialize` handshake and echo an `Mcp-Session-Id` header that every
        # later request must carry — without it they 400 on tools/list. (The
        # stdio path always handshook; HTTP lacked it — live-hit 2026-07-21
        # against a real Obsidian-brain server.)
        self._session_id: "str | None" = None
        self._initialized = False
        #: The server's ``initialize`` answer (v1.577.0).
        self.server_instructions = ""
        self.server_capabilities: dict[str, Any] = {}
        self.server_info: dict[str, Any] = {}
        #: Set by ``MCPClient``: every server notification is handed to it.
        self.notification_sink: Callable[[dict[str, Any]], None] | None = None

    @property
    def label(self) -> str:
        """How errors name this server: the extension's name, else the URL's
        host (v1.360.0: "extension", the canon's word, as MCPServerStopped
        says it on the stdio path)."""
        if self.name:
            return f"extension {self.name!r}"
        try:
            from urllib.parse import urlparse

            host = urlparse(self.url).hostname or "?"
        except Exception:  # noqa: BLE001 — a label never raises
            host = "?"
        return f"the MCP server at {host}"

    def _timeout(self, read: float | None) -> Any:
        """An ``httpx.Timeout``: ``read`` for reading (and writing / pool),
        ``connect_timeout`` for establishing the connection."""
        import httpx  # lazy import — keeps module import cheap/offline

        return httpx.Timeout(read, connect=self.connect_timeout)

    def _ensure_client(self) -> Any:
        if self._client is None:
            if self._client_factory is not None:
                self._client = self._client_factory()
            else:
                from ..core import http as _http

                self._client = _http.client(
                    timeout=self._timeout(self.timeout),
                    trust_env=not _is_loopback_or_private_host(self.url),
                )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()
            self._client = None

    @staticmethod
    def _is_sse(response: Any) -> bool:
        try:
            ctype = response.headers.get("content-type", "") or ""
        except Exception:  # pragma: no cover - defensive
            ctype = ""
        return "text/event-stream" in ctype

    @staticmethod
    def _pick(
        messages: Any,
        request_id: Any,
        on_request: Callable[[dict[str, Any]], None] | None,
        on_notification: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | None:
        """The first message answering ``request_id`` (``None`` = the first
        RESPONSE of any id — the pre-v1.322.0 single-message callers);
        server requests go to ``on_request``; notifications go to
        ``on_notification`` (v1.324.0) and are otherwise skipped."""
        for msg in messages:
            if request_id is None:
                if isinstance(msg, dict) and "method" not in msg:
                    return msg
                if isinstance(msg, dict) and msg.get("id") is not None and on_request:
                    on_request(msg)
                elif isinstance(msg, dict) and on_notification is not None:
                    on_notification(msg)
                continue
            route = _route_message(msg, request_id)
            if route == _RESPONSE:
                return msg
            if route == _SERVER_REQUEST and on_request is not None:
                on_request(msg)
            elif route == _NOTIFICATION and on_notification is not None:
                on_notification(msg)
        return None

    @staticmethod
    def _parse_body(
        response: Any,
        request_id: Any = None,
        on_request: Callable[[dict[str, Any]], None] | None = None,
        label: str = "the MCP server",
        on_notification: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """A WHOLE (already read) response body → the JSON-RPC answer.

        SSE: the message whose ``id`` is ``request_id`` — notifications and
        other ids are skipped, server requests go to ``on_request``; none =
        :class:`MCPError`. ``application/json``: the object as sent (a batch
        list is searched for ``request_id``)."""
        if HttpTransport._is_sse(response):
            msg = HttpTransport._pick(
                _sse_messages(response.text.splitlines()), request_id, on_request,
                on_notification,
            )
            if msg is None:
                raise MCPError(
                    f"{label} sent no JSON-RPC answer"
                    + (f" to request {request_id}" if request_id is not None else "")
                    + " in its event stream"
                )
            return msg
        body = response.json()
        if isinstance(body, list):
            msg = HttpTransport._pick(body, request_id, on_request, on_notification)
            if msg is None:
                raise MCPError(f"{label} sent a batch without the answer to request {request_id}")
            return msg
        return body

    def _pack(self) -> str:
        """The pack's name for ``interact`` (the client sets it)."""
        return self.pack_name or self.name or "mcp"

    def _base_headers(
        self, bearer: str = "", *, session_id: "str | None | EllipsisType" = ...
    ) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        sid = self._session_id if session_id is ... else session_id
        if sid:
            headers["Mcp-Session-Id"] = sid
        if bearer:
            # Next leaps 45-a: the signed-in token of THIS call (never kept).
            headers["Authorization"] = f"Bearer {bearer}"
        return headers

    def _capture_session(self, response: Any) -> None:
        sid = None
        try:
            sid = response.headers.get("mcp-session-id")
        except Exception:  # pragma: no cover — defensive
            sid = None
        if sid:
            self._session_id = sid

    def _answer(self, client: Any, msg: dict[str, Any], bearer: str = "") -> None:
        """POST our reply to a server→client request back to the endpoint.
        Best-effort: a failed reply is logged, never fails OUR call (the
        server may still answer it). The reply comes from ``interact``
        (v1.324.0): an elicitation / sampling request may wait for the user;
        HTTP has no cancel token (``cancel=None``) — the turn's own end
        resolves the pending ask, and a closed loop gives up."""
        reply = serve_server_request(self._pack(), msg, None)
        try:
            response = client.post(
                self.url,
                json=reply,
                headers=self._base_headers(bearer),
                timeout=self._timeout(self.connect_timeout),
            )
            status = getattr(response, "status_code", 200)
            if isinstance(status, int) and status >= 400:
                log.warning("%s refused our reply to its %r request (HTTP %s)",
                            self.label, msg.get("method"), status)
        except Exception as exc:  # noqa: BLE001 — best-effort, see above
            log.warning("could not answer %s's %r request: %s",
                        self.label, msg.get("method"), self._scrub(f"{type(exc).__name__}: {exc}"))

    def _check_content_length(self, response: Any, limit: int) -> None:
        try:
            hdrs = getattr(response, "headers", None)
            raw_cl = hdrs.get("content-length") if hdrs is not None and hasattr(hdrs, "get") else None
        except Exception:  # noqa: BLE001
            raw_cl = None
        if raw_cl is not None:
            try:
                declared = int(str(raw_cl).strip())
            except ValueError:
                declared = 0
            if declared > limit:
                raise MCPError(f"{self.label} sent a response larger than {limit} bytes")

    def _check_unstreamed_body_size(self, response: Any, limit: int) -> None:
        content = getattr(response, "content", None)
        if isinstance(content, (bytes, bytearray)) and len(content) > limit:
            raise MCPError(f"{self.label} sent a response larger than {limit} bytes")
        if content is None:
            text = getattr(response, "text", None)
            if isinstance(text, str) and len(text.encode("utf-8")) > limit:
                raise MCPError(f"{self.label} sent a response larger than {limit} bytes")

    def _bounded_sse_lines(self, response: Any, limit: int) -> Any:
        iter_bytes = getattr(response, "iter_bytes", None)
        if callable(iter_bytes):
            total = 0
            pending = bytearray()
            saw_cr = False
            for chunk in iter_bytes():
                if not chunk:
                    continue
                raw = bytes(chunk) if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode("utf-8")
                total += len(raw)
                if total > limit:
                    raise MCPError(f"{self.label} sent an event stream larger than {limit} bytes")
                if saw_cr:
                    saw_cr = False
                    if raw.startswith(b"\n"):
                        raw = raw[1:]
                        if not raw:
                            continue
                pending.extend(raw)
                while pending:
                    nl = pending.find(b"\n")
                    cr = pending.find(b"\r")
                    if nl == -1 and cr == -1:
                        break
                    if cr != -1 and (nl == -1 or cr < nl):
                        yield bytes(pending[:cr]).decode("utf-8", "replace")
                        if cr + 1 < len(pending):
                            if pending[cr + 1] == 10:
                                del pending[: cr + 2]
                            else:
                                del pending[: cr + 1]
                        else:
                            del pending[: cr + 1]
                            saw_cr = True
                    else:
                        yield bytes(pending[:nl]).decode("utf-8", "replace")
                        del pending[: nl + 1]
            if pending:
                yield bytes(pending).decode("utf-8", "replace")
            return
        total = 0
        for raw in response.iter_lines():
            chunk_len = len(raw) if isinstance(raw, (bytes, bytearray)) else len(str(raw).encode("utf-8"))
            total += chunk_len + 1
            if total > limit:
                raise MCPError(f"{self.label} sent an event stream larger than {limit} bytes")
            yield raw

    def _read_bounded_json_body(
        self,
        response: Any,
        limit: int,
        request_id: Any,
        on_request: Callable[[dict[str, Any]], None] | None,
        on_notification: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        iter_bytes = getattr(response, "iter_bytes", None)
        if callable(iter_bytes):
            buf = bytearray()
            for chunk in iter_bytes():
                if not chunk:
                    continue
                raw = bytes(chunk) if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode("utf-8")
                buf.extend(raw)
                if len(buf) > limit:
                    raise MCPError(f"{self.label} sent a response larger than {limit} bytes")
            body = json.loads(bytes(buf))
            if isinstance(body, list):
                msg = HttpTransport._pick(body, request_id, on_request, on_notification)
                if msg is None:
                    raise MCPError(
                        f"{self.label} sent a batch without the answer to request {request_id}"
                    )
                return msg
            return body
        response.read()
        self._check_unstreamed_body_size(response, limit)
        return self._parse_body(response, request_id, on_request, self.label, on_notification)

    def _exchange(
        self,
        client: Any,
        payload: dict[str, Any],
        read: float | None,
        *,
        capture_session: bool = False,
        keepalive: Callable[[], None] | None = None,
        bearer: str = "",
        session_id: "str | None | EllipsisType" = ...,
    ) -> dict[str, Any]:
        """POST one request; return the JSON-RPC message that answers it."""
        rid = payload["id"]
        headers = self._base_headers(bearer, session_id=session_id)
        timeout = self._timeout(read)
        token = _progress_token(payload.get("params"))
        limit = max(1, int(MAX_HTTP_RESPONSE_BYTES))

        def on_request(msg: dict[str, Any]) -> None:
            self._answer(client, msg, bearer)

        def on_notification(msg: dict[str, Any]) -> None:
            handle_notification(self._pack(), msg)
            # v1.577.0: this call's progress keeps its deadline alive, and
            # the client's listeners hear every notification.
            if keepalive is not None and token is not None and _note_token(msg) == token:
                try:
                    keepalive()
                except Exception:  # noqa: BLE001 — the loop may be closed
                    pass
            sink = self.notification_sink
            if callable(sink):
                try:
                    sink(msg)
                except Exception as exc:  # noqa: BLE001 — a sink never breaks a call
                    log.debug("%s: notification sink failed: %s", self.label, exc)

        stream = getattr(client, "stream", None)
        if callable(stream):
            with stream("POST", self.url, json=payload, headers=headers, timeout=timeout) as response:
                self._check_status(response)
                self._check_content_length(response, limit)
                if capture_session:
                    self._capture_session(response)
                if self._is_sse(response):
                    msg = self._pick(
                        _sse_messages(self._bounded_sse_lines(response, limit)),
                        rid,
                        on_request,
                        on_notification,
                    )
                    if msg is None:
                        raise MCPError(
                            f"{self.label} ended its event stream without answering "
                            f"request {rid} ({payload.get('method')})"
                        )
                    return msg
                return self._read_bounded_json_body(
                    response, limit, rid, on_request, on_notification
                )
        response = client.post(self.url, json=payload, headers=headers, timeout=timeout)
        self._check_status(response)
        self._check_content_length(response, limit)
        self._check_unstreamed_body_size(response, limit)
        if capture_session:
            self._capture_session(response)
        return self._parse_body(response, rid, on_request, self.label, on_notification)

    # ------------------------------------------------------------------ #
    # The address never leaves in an error (review fix, 2026-12-20).
    #
    # ``self.url`` is the address the extension CONNECTS to: the vault value
    # (``mcp/secrets.resolve_url``), which can carry its key (``?key=…``,
    # ``user:pw@``). httpx names the whole address in its errors ("Client
    # error '403 Forbidden' for url 'https://host/mcp?key=…'") and keeps it
    # on ``exc.request.url``; that text became the Tools row, the load
    # record, the log line, the model's tool result and ``mcp.pack_failed``.
    # So every httpx error that leaves this transport is REBUILT here, of the
    # same type (callers read the type and the status: the 401 sign-in flow,
    # ``brain/tools`` "unreachable"), with words and a request that carry
    # :func:`redact_address`, never the real one.
    # ------------------------------------------------------------------ #
    def _scrub(self, text: Any) -> str:
        """*text* with this transport's real address hidden. Every address in
        it on this extension's host goes through :func:`redact_address` (all
        its values masked: httpx may write the address re-encoded, so it is
        matched by host, not by its exact text); every other address through
        :func:`redact_urls_in`. OUTSIDE an address only the secret pieces of
        the real one (:func:`_address_pieces`) are masked, never an ordinary
        value: with ``?readonly=true`` the word "true" elsewhere stays.
        Never raises."""
        out = "" if text is None else str(text)
        real = str(self.url or "")
        try:
            if real:
                out = out.replace(real, redact_address(real))
        except Exception:  # noqa: BLE001 — fall through to the address pass
            pass
        home = self._origin(real)

        def _one(address: str) -> str:
            if home and self._origin(address) == home:
                return redact_address(address)
            return redact_urls_in(address)

        out = _sub_addresses(out, _one)
        try:
            for piece in _address_pieces(real) if real else []:
                out = out.replace(piece, _ADDRESS_MASK)
        except Exception:  # noqa: BLE001 — the address pass already ran
            pass
        return out

    @staticmethod
    def _origin(url: str) -> str:
        """``scheme://host[:port]`` of *url*, lower-cased, without its
        userinfo; "" when it cannot be read."""
        try:
            from urllib.parse import urlsplit

            parts = urlsplit(str(url or ""))
            hostport = parts.netloc.rpartition("@")[2].lower()
            return f"{parts.scheme.lower()}://{hostport}" if parts.scheme and hostport else ""
        except Exception:  # noqa: BLE001
            return ""

    def _safe_request(self, method: str) -> Any:
        """An ``httpx.Request`` for a rebuilt error's ``request``: to the
        REDACTED address; when that cannot be built, to the bare
        ``scheme://host/``; then to a placeholder that names nothing; ``None``
        only when httpx can build no request at all. Never the real one."""
        try:
            import httpx
        except Exception:  # noqa: BLE001  # pragma: no cover — a dependency
            return None
        origin = self._origin(str(self.url or ""))
        for target in (
            lambda: redact_address(self.url),
            lambda: f"{origin}/" if origin else "",
            lambda: "http://address-hidden.invalid/",
        ):
            try:
                address = target()
                if address:
                    return httpx.Request(method or "POST", address)
            except Exception:  # noqa: BLE001 — try the next, plainer one
                continue
        return None

    @staticmethod
    def _method_of(exc: BaseException) -> str:
        try:
            return str(exc.request.method)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — httpx raises when no request is set
            return "POST"

    def _status_error(self, exc: Any) -> BaseException:
        """httpx's ``HTTPStatusError`` rebuilt: the same type, the same
        ``response`` (its status and headers: the 401 sign-in flow reads
        them), words naming the extension, the status and the REDACTED
        address. A redirect's target is not named (it is not followed)."""
        import httpx

        response = getattr(exc, "response", None)
        code = getattr(response, "status_code", None)
        reason = str(getattr(response, "reason_phrase", "") or "").strip()
        address = redact_address(self.url)
        words = f"{self.label} answered HTTP {code}" + (f" {reason}" if reason else "")
        if isinstance(code, int) and 300 <= code < 400:
            words += " (a redirect, which is not followed)"
        words += f" at {address}"
        request = self._safe_request(self._method_of(exc))
        if response is not None:
            # The answer's own request names the real address: ALWAYS
            # replaced, with the safe one, or with none when httpx could
            # build no request at all (reading it then raises, which names
            # nothing).
            try:
                response.request = request
            except Exception:  # noqa: BLE001
                pass
        safe = httpx.HTTPStatusError(words, request=request, response=response)
        safe._ij_address_hidden = True  # type: ignore[attr-defined]
        return safe

    def _check_status(self, response: Any) -> None:
        """``response.raise_for_status()``, its ``HTTPStatusError`` rebuilt
        by :meth:`_status_error` and raised OUTSIDE the handler, so the
        original (which names the real address) is not even its context."""
        failure: BaseException | None = None
        try:
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001 — only httpx's status error is rebuilt
            try:
                import httpx
            except ImportError:  # pragma: no cover — httpx is a dependency
                raise
            if not isinstance(exc, httpx.HTTPStatusError):
                raise
            failure = self._status_error(exc)
        if failure is not None:
            raise failure

    def _outward(self, exc: BaseException, read: float | None) -> BaseException | None:
        """What leaves :meth:`_timed` for *exc*: ``None`` = *exc* itself (not
        an httpx error, or one already rebuilt); else a rebuilt error. A
        timeout becomes an :class:`MCPError` that NAMES the server and the
        bound that was hit, its cause the rebuilt httpx error."""
        try:
            import httpx
        except ImportError:  # pragma: no cover — httpx is a dependency
            return None
        if isinstance(exc, httpx.HTTPStatusError):
            if getattr(exc, "_ij_address_hidden", False):
                return None
            return self._status_error(exc)
        if not isinstance(exc, (httpx.HTTPError, httpx.InvalidURL)):
            return None
        text = self._scrub(str(exc))
        safe: BaseException
        try:
            if isinstance(exc, httpx.RequestError):
                safe = type(exc)(text, request=self._safe_request(self._method_of(exc)))
            else:
                safe = type(exc)(text)  # type: ignore[call-arg]
        except Exception:  # noqa: BLE001 — a type that will not rebuild keeps the words
            safe = MCPError(f"{type(exc).__name__}: {text}")
        if isinstance(exc, httpx.ConnectTimeout):
            err = MCPError(f"could not connect to {self.label} within {self.connect_timeout:g} s")
        elif isinstance(exc, httpx.TimeoutException):
            bound = "" if read is None else f" within {float(read):g} s"
            err = MCPError(f"{self.label} did not respond{bound} ({type(exc).__name__})")
        else:
            return safe
        err.__cause__ = safe
        err.__suppress_context__ = True
        return err

    def _timed(self, fn: Callable[[], Any], read: float | None) -> Any:
        """Run ``fn``; an httpx timeout becomes an :class:`MCPError` that NAMES
        the server and the bound that was hit, and no httpx error leaves with
        the real address (:meth:`_outward`). The rebuilt error is raised
        outside the handler: the original is not its context."""
        failure: BaseException | None = None
        try:
            return fn()
        except Exception as exc:
            failure = self._outward(exc, read)
            if failure is None:
                raise
        raise failure

    def _handshake(self, client: Any, read: float | None, bearer: str = "") -> None:
        """The streamable-HTTP session dance: initialize → capture the session
        id → notifications/initialized. Best-effort on the notification (some
        servers 202/204/405 it); the session id is the part that matters."""
        self._id += 1
        payload = _envelope(
            self._id,
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": client_capabilities(),
                "clientInfo": {"name": "iron-jarvis", "version": "1.0"},
            },
        )
        msg = self._exchange(client, payload, read, capture_session=True, bearer=bearer)
        result = _extract_result(msg)  # surface protocol errors
        (
            self.server_instructions,
            self.server_capabilities,
            self.server_info,
        ) = _init_fields(result)
        try:
            client.post(
                self.url,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self._base_headers(bearer),
                timeout=self._timeout(self.connect_timeout),
            )
        except Exception:  # noqa: BLE001 — notification delivery is best-effort
            pass
        self._initialized = True

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None | EllipsisType = ...,
        keepalive: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """One JSON-RPC call. ``timeout`` is this call's READ timeout
        (``...`` = the transport default, ``None`` = unbounded); ``keepalive``
        is called on progress for this call's ``progressToken``. Calls run
        concurrently; only the first one handshakes.

        Next leaps 45-a: an extension signed in through the browser sends the
        token its :attr:`token_source` answers (renewed when about to run
        out). A 401 is answered by ONE renewal and ONE repeat of the call (a
        401 means the server did not act on it); a second 401, or a renewal
        that fails, raises :class:`SignInNeeded` ("needs you to sign in
        again"), never a silent stall. A 401 to an extension with no
        credential at all raises it with ``bare=True``."""
        read = self.timeout if timeout is ... else timeout
        client = self._ensure_client()
        source = self.token_source
        auth_retried = False
        session_retried = False
        while True:
            # Raises SignInNeeded before anything is sent when there is no
            # sign-in to send, or it ran out and could not be renewed.
            bearer = str(source.current()) if source is not None else ""
            sent_session_id: "str | None" = None
            try:
                with self._lock:
                    if not self._initialized and method != "initialize":
                        self._timed(lambda: self._handshake(client, read, bearer), read)
                    self._id += 1
                    payload = _envelope(self._id, method, params)
                    sent_session_id = self._session_id
                return _extract_result(
                    self._timed(
                        lambda: self._exchange(
                            client,
                            payload,
                            read,
                            keepalive=keepalive,
                            bearer=bearer,
                            session_id=sent_session_id,
                        ),
                        read,
                    )
                )
            except SignInNeeded:
                raise
            except Exception as exc:
                # Streamable HTTP session recovery (MCP spec): an HTTP 404 when
                # we sent an `Mcp-Session-Id` means the server expired that
                # session. Clear `_session_id` / `_initialized` under `_lock`
                # ONLY if nobody else already rotated it, re-handshake, mint a
                # fresh JSON-RPC `id`, and retry at most once.
                if (
                    not session_retried
                    and method != "initialize"
                    and sent_session_id is not None
                    and _http_404(exc)
                ):
                    with self._lock:
                        if self._session_id == sent_session_id:
                            self._session_id = None
                            self._initialized = False
                    session_retried = True
                    continue
                refused, challenge = _http_401(exc)
                if not refused:
                    raise
                if source is None:
                    if self.bare:
                        raise SignInNeeded(self.label, bare=True, challenge=challenge) from None
                    raise
                if not auth_retried and source.after_unauthorized(bearer):
                    auth_retried = True
                    continue
                raise SignInNeeded(self.label, again=True, challenge=challenge) from None


# --------------------------------------------------------------------------- #
# LegacySseTransport — MCP 2024-11-05 HTTP+SSE transport (P0-7).
# --------------------------------------------------------------------------- #
_SSE_PROGRESS = object()
_SSE_KEEPALIVE_MAX_S = 3600.0
#: Idempotent MCP protocol reads safe to retry once after an expired legacy SSE
#: session (HTTP 404/410) is reset. ``tools/call`` is intentionally omitted so
#: writes are never blindly retried (C2 / C3-A8).
_SSE_READ_RETRY_METHODS: frozenset[str] = frozenset({
    "ping",
    "tools/list",
    "prompts/list",
    "prompts/get",
    "resources/list",
    "resources/read",
    "resources/templates/list",
    "completion/complete",
})


class _SseWaiter:
    """One legacy-SSE request in flight, capturing caller contextvars so
    ``MCP_SCOPE`` survives across the background SSE reader thread (C3-A8)."""

    __slots__ = ("q", "token", "keepalive", "ctx", "gen")

    def __init__(
        self,
        q: "queue.Queue[Any]",
        token: "str | None",
        keepalive: "Callable[[], None] | None",
        ctx: contextvars.Context,
        gen: int,
    ) -> None:
        self.q = q
        self.token = token
        self.keepalive = keepalive
        self.ctx = ctx
        self.gen = gen

    def has_scope(self) -> bool:
        try:
            return self.ctx.get(MCP_SCOPE) is not None
        except Exception:  # noqa: BLE001 — never raises
            return False


class LegacySseTransport(HttpTransport):
    """Bounded MCP legacy HTTP+SSE transport (selected when ``transport == "sse"``).

    Opens ``GET self.url`` with ``Accept: text/event-stream``, waits for the
    server's ``event: endpoint`` advertisement, verifies SAME-ORIGIN via
    :meth:`HttpTransport._origin` (refusing cross-origin redirects/endpoints),
    POSTs JSON-RPC requests to the advertised endpoint, and dispatches
    responses, server requests, and notifications arriving on the GET stream.

    Shares :class:`HttpTransport`'s URL redaction (:meth:`_scrub`), 401 token
    renewal (:class:`SignInNeeded`), connect/read deadline controls, and
    ``initialize`` capability capture.
    """

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = 30.0,
        connect_timeout: float = HTTP_CONNECT_TIMEOUT_S,
        client_factory: Callable[[], Any] | None = None,
        name: str | None = None,
        token_source: Any = None,
        bare: bool = False,
    ) -> None:
        super().__init__(
            url,
            headers=headers,
            timeout=timeout,
            connect_timeout=connect_timeout,
            client_factory=client_factory,
            name=name,
            token_source=token_source,
            bare=bare,
        )
        self._post_url: str | None = None
        self._stream_client: Any | None = None
        self._stream_response: Any | None = None
        self._reader_thread: threading.Thread | None = None
        self._endpoint_ready = threading.Event()
        self._stream_error: BaseException | None = None
        self._stream_closed = threading.Event()
        self._closing = False
        self._fallback_streamable_http = False
        self._stream_gen: int = 0
        self._waiters_lock = threading.Lock()
        #: request_id -> _SseWaiter
        self._waiters: dict[Any, _SseWaiter] = {}

    def _scrub(self, text: Any) -> str:
        out = super()._scrub(text)
        post_url = str(self._post_url or "")
        if post_url:
            try:
                out = out.replace(post_url, redact_address(post_url))
                for piece in _address_pieces(post_url):
                    out = out.replace(piece, _ADDRESS_MASK)
            except Exception:  # noqa: BLE001
                pass
        return out

    def _fail_all_waiters(
        self,
        exc: BaseException,
        *,
        mark_closed: bool = False,
        gen: int | None = None,
    ) -> None:
        with self._waiters_lock:
            if mark_closed and gen is not None and self._stream_gen != gen:
                return
            if mark_closed:
                self._stream_closed.set()
                if self._stream_error is None:
                    self._stream_error = exc
            waiters = [
                self._waiters.pop(rid)
                for rid, w in list(self._waiters.items())
                if gen is None or w.gen == gen
            ]
        for w in waiters:
            try:
                w.q.put_nowait(exc)
            except queue.Full:
                pass

    def _deliver_message(self, msg: Any, bearer: str, gen: int | None = None) -> None:
        if not isinstance(msg, dict):
            return
        if gen is not None and self._stream_gen != gen:
            return
        if "method" in msg:
            if msg.get("id") is not None:
                # Server -> client request: pick owning waiter (mirroring
                # StdioTransport._owner_for_request) and answer asynchronously
                # inside a copy of that waiter's contextvars so MCP_SCOPE works.
                with self._waiters_lock:
                    live = [
                        w for w in self._waiters.values()
                        if gen is None or w.gen == gen
                    ]
                owner: _SseWaiter | None = None
                for w in live:
                    if w.has_scope():
                        owner = w
                        break
                if owner is None and live:
                    owner = live[0]
                post_target = self._post_url

                def _reply() -> None:
                    if not post_target or (gen is not None and self._stream_gen != gen):
                        return
                    if owner is not None:
                        reply_body = owner.ctx.copy().run(
                            serve_server_request, self._pack(), msg, None
                        )
                    else:
                        reply_body = contextvars.Context().run(
                            serve_server_request, self._pack(), msg, None
                        )
                    if gen is not None and self._stream_gen != gen:
                        return
                    try:
                        source = self.token_source
                        if source is not None:
                            tok = source.current()
                            fresh_bearer = str(tok) if tok else ""
                        else:
                            fresh_bearer = str(bearer) if bearer else ""
                        client = self._ensure_client()
                        client.post(
                            post_target,
                            json=reply_body,
                            headers=self._base_headers(fresh_bearer),
                            timeout=self._timeout(self.connect_timeout),
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "could not answer %s's %r request over legacy SSE: %s",
                            self.label,
                            msg.get("method"),
                            self._scrub(f"{type(exc).__name__}: {exc}"),
                        )

                t = threading.Thread(target=_reply, name=f"mcp-sse-reply-{self._pack()}", daemon=True)
                t.start()
                return
            # Notification: match progress waiter, wake it to extend deadline,
            # run handle_notification inside waiter's contextvars (MCP_SCOPE).
            note_tok = _note_token(msg)
            matched: list[_SseWaiter] = []
            owner = None
            with self._waiters_lock:
                live = [
                    w for w in self._waiters.values()
                    if gen is None or w.gen == gen
                ]
                if note_tok is not None:
                    matched = [w for w in live if w.token == note_tok]
                if matched:
                    owner = matched[0]
                else:
                    for w in live:
                        if w.has_scope():
                            owner = w
                            break
            for w in matched:
                try:
                    w.q.put_nowait(_SSE_PROGRESS)
                except queue.Full:
                    pass
                if w.keepalive is not None:
                    try:
                        w.keepalive()
                    except Exception:  # noqa: BLE001
                        pass
            try:
                if owner is not None:
                    owner.ctx.copy().run(handle_notification, self._pack(), msg)
                else:
                    contextvars.Context().run(handle_notification, self._pack(), msg)
            except Exception as exc:  # noqa: BLE001
                log.debug("%s: legacy SSE notification handler failed: %s", self.label, exc)
            sink = self.notification_sink
            if callable(sink):
                try:
                    sink(msg)
                except Exception as exc:  # noqa: BLE001
                    log.debug("%s: legacy SSE notification sink failed: %s", self.label, exc)
            return

        rid = msg.get("id")
        if rid is None:
            return
        with self._waiters_lock:
            entry = self._waiters.get(rid)
            if entry is None and isinstance(rid, str):
                for k, v in self._waiters.items():
                    if str(k) == rid:
                        entry = v
                        break
        if entry is not None and (gen is None or entry.gen == gen):
            try:
                entry.q.put_nowait(msg)
            except queue.Full:
                pass

    def _bounded_sse_stream_lines(self, response: Any, max_line_bytes: int) -> Any:
        """Stream SSE lines via ``iter_bytes()`` with a per-line byte ceiling so an
        unterminated multi-hundred-MB line cannot exhaust RAM before event dispatch,
        while allowing long-lived legacy SSE sessions to receive many events (C22-A13)."""
        iter_bytes = getattr(response, "iter_bytes", None)
        if callable(iter_bytes):
            pending = bytearray()
            saw_cr = False
            for chunk in iter_bytes():
                if not chunk:
                    continue
                raw = bytes(chunk) if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode("utf-8")
                if saw_cr:
                    saw_cr = False
                    if raw.startswith(b"\n"):
                        raw = raw[1:]
                        if not raw:
                            continue
                pos = 0
                n = len(raw)
                while pos < n:
                    nl = raw.find(b"\n", pos)
                    cr = raw.find(b"\r", pos)
                    if nl == -1 and cr == -1:
                        if len(pending) + (n - pos) > max_line_bytes:
                            raise MCPError(f"{self.label} sent an oversized SSE event (>16 MB)")
                        pending.extend(raw[pos:])
                        break
                    sep = cr if (cr != -1 and (nl == -1 or cr < nl)) else nl
                    if len(pending) + (sep - pos) > max_line_bytes:
                        raise MCPError(f"{self.label} sent an oversized SSE event (>16 MB)")
                    if pending:
                        pending.extend(raw[pos:sep])
                        line_bytes = bytes(pending)
                        pending.clear()
                    else:
                        line_bytes = raw[pos:sep]
                    yield line_bytes.decode("utf-8", "replace")
                    if sep == cr:
                        if sep + 1 < n and raw[sep + 1] == 10:
                            pos = sep + 2
                        else:
                            pos = sep + 1
                            if pos == n:
                                saw_cr = True
                    else:
                        pos = sep + 1
            if pending:
                if len(pending) > max_line_bytes:
                    raise MCPError(f"{self.label} sent an oversized SSE event (>16 MB)")
                yield bytes(pending).decode("utf-8", "replace")
            return
        for raw in response.iter_lines():
            raw_len = len(raw) if isinstance(raw, (bytes, bytearray)) else len(str(raw).encode("utf-8"))
            if raw_len > max_line_bytes:
                raise MCPError(f"{self.label} sent an oversized SSE event (>16 MB)")
            yield raw

    def _sse_reader(self, stream_client: Any, bearer: str, gen: int) -> None:
        from urllib.parse import urljoin, urlsplit

        max_event_chars = 16 * 1024 * 1024
        sse_headers = {
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
            **self.headers,
        }
        if bearer:
            sse_headers["Authorization"] = f"Bearer {bearer}"

        def _dispatch_event(ev_type: str, data_lines: list[str]) -> bool:
            """Process one completed SSE event. Returns False to terminate stream."""
            with self._waiters_lock:
                if self._stream_gen != gen:
                    return False
            if not data_lines:
                return True
            if ev_type == "endpoint":
                raw_ep = "\n".join(data_lines).strip()
                if not raw_ep:
                    return True
                ep_parts = urlsplit(raw_ep)
                if ep_parts.username is not None or ep_parts.password is not None:
                    with self._waiters_lock:
                        if self._stream_gen == gen:
                            self._stream_error = MCPError(
                                f"{self.label} advertised an SSE endpoint with embedded credentials (refused for security)"
                            )
                            self._endpoint_ready.set()
                    return False
                resolved = urljoin(self.url, raw_ep)
                expected_origin = self._origin(self.url)
                got_origin = self._origin(resolved)
                if not expected_origin or got_origin != expected_origin:
                    with self._waiters_lock:
                        if self._stream_gen == gen:
                            self._stream_error = MCPError(
                                f"{self.label} advertised a cross-origin SSE endpoint (refused for security)"
                            )
                            self._endpoint_ready.set()
                    return False
                with self._waiters_lock:
                    if self._stream_gen == gen:
                        self._post_url = resolved
                        self._endpoint_ready.set()
                return True
            for msg in _decode_sse_event(data_lines):
                self._deliver_message(msg, bearer, gen=gen)
            return True

        try:
            import httpx

            stream_timeout = httpx.Timeout(None, connect=self.connect_timeout)
            with stream_client.stream("GET", self.url, headers=sse_headers, timeout=stream_timeout) as response:
                with self._waiters_lock:
                    if self._stream_gen != gen:
                        return
                    self._stream_response = response
                status = getattr(response, "status_code", 200)
                if isinstance(status, int) and status in (405, 501):
                    # Endpoint explicitly refuses GET (Streamable HTTP server
                    # configured as legacy transport="sse"); degrade cleanly to
                    # Streamable HTTP instead of failing.
                    with self._waiters_lock:
                        if self._stream_gen == gen:
                            self._fallback_streamable_http = True
                            self._endpoint_ready.set()
                    return
                self._check_status(response)
                event_type = ""
                data_lines: list[str] = []
                event_chars = 0
                for raw in self._bounded_sse_stream_lines(response, max_event_chars):
                    with self._waiters_lock:
                        if self._closing or self._stream_gen != gen:
                            break
                    line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).rstrip("\r\n")
                    if not line:
                        if not _dispatch_event(event_type, data_lines):
                            break
                        event_type = ""
                        data_lines = []
                        event_chars = 0
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        event_type = line[len("event:"):].strip()
                    elif line.startswith("data:"):
                        chunk = line[len("data:"):]
                        piece = chunk[1:] if chunk.startswith(" ") else chunk
                        event_chars += len(piece)
                        if event_chars > max_event_chars:
                            with self._waiters_lock:
                                if self._stream_gen == gen:
                                    self._stream_error = MCPError(
                                        f"{self.label} sent an oversized SSE event (>16 MB)"
                                    )
                            break
                        data_lines.append(piece)
                if data_lines:
                    with self._waiters_lock:
                        active = (not self._closing) and (self._stream_gen == gen)
                    if active:
                        _dispatch_event(event_type, data_lines)
        except Exception as exc:  # noqa: BLE001
            rebuilt = self._outward(exc, self.connect_timeout)
            err_to_keep = rebuilt if rebuilt is not None else exc
            with self._waiters_lock:
                if not self._closing and self._stream_gen == gen:
                    self._stream_error = err_to_keep
        finally:
            end_err: BaseException | None = None
            with self._waiters_lock:
                if self._stream_gen == gen:
                    self._stream_response = None
                    if not self._endpoint_ready.is_set():
                        if self._stream_error is None:
                            self._stream_error = MCPError(
                                f"{self.label} closed its SSE stream before sending an endpoint event"
                            )
                        self._endpoint_ready.set()
                    end_err = self._stream_error or MCPError(f"{self.label} closed its SSE event stream")
            if end_err is not None:
                self._fail_all_waiters(end_err, mark_closed=True, gen=gen)
            closer = getattr(stream_client, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass

    def _reset_stream_locked(self, *, keep_fallback: bool = False) -> None:
        """Reset SSE stream state. Caller MUST hold ``self._lock``."""
        with self._waiters_lock:
            self._closing = True
            old_gen = self._stream_gen
            self._stream_gen += 1
            resp = self._stream_response
            self._stream_response = None
        # C4-A3 (P1): Wake and remove all in-flight waiters registered on the
        # reset stream generation so concurrent calls never hang on 404/410/401.
        self._fail_all_waiters(
            MCPError(f"{self.label} SSE session was reset"),
            mark_closed=False,
            gen=old_gen,
        )
        if resp is not None:
            closer = getattr(resp, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass
        sc = self._stream_client
        if sc is not None:
            closer = getattr(sc, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass
            self._stream_client = None
        t = self._reader_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._reader_thread = None
        self._initialized = False
        with self._waiters_lock:
            self._post_url = None
            self._stream_error = None
            if not keep_fallback:
                self._fallback_streamable_http = False
            self._endpoint_ready.clear()
            self._stream_closed.clear()
            self._closing = False

    def _reset_stream(self, *, keep_fallback: bool = False) -> None:
        with self._lock:
            self._reset_stream_locked(keep_fallback=keep_fallback)

    def close(self) -> None:
        self._closing = True
        self._fail_all_waiters(MCPError(f"{self.label} SSE transport was closed"), mark_closed=True)
        self._reset_stream()
        super().close()

    def _ensure_sse_open(self, read: float | None, bearer: str) -> str:
        """Open (or reuse) the legacy SSE GET stream. Caller MUST hold ``self._lock``."""
        if self._fallback_streamable_http:
            return ""
        if (
            self._post_url
            and self._reader_thread is not None
            and self._reader_thread.is_alive()
            and not self._stream_closed.is_set()
        ):
            return self._post_url
        self._reset_stream_locked()
        if self._client_factory is not None:
            stream_client = self._client_factory()
        else:
            import httpx

            from ..core import http as _http

            stream_client = _http.client(
                timeout=httpx.Timeout(None, connect=self.connect_timeout),
                follow_redirects=False,
                trust_env=not _is_loopback_or_private_host(self.url),
            )
        with self._waiters_lock:
            self._stream_gen += 1
            gen = self._stream_gen
            self._stream_client = stream_client
            self._endpoint_ready.clear()
            self._stream_closed.clear()
            self._stream_error = None
        reader = threading.Thread(
            target=self._sse_reader,
            args=(stream_client, bearer, gen),
            name=f"mcp-sse-reader-{self._pack()}",
            daemon=True,
        )
        self._reader_thread = reader
        reader.start()
        wait_s = self.connect_timeout if read is None else min(self.connect_timeout, max(0.1, float(read)))
        if not self._endpoint_ready.wait(timeout=wait_s):
            self._reset_stream_locked()
            raise MCPError(
                f"{self.label} did not send an SSE endpoint event within {wait_s:g} s"
            )
        if self._fallback_streamable_http:
            self._reset_stream_locked(keep_fallback=True)
            return ""
        if self._stream_error is not None:
            err = self._stream_error
            self._reset_stream_locked()
            raise err
        if not self._post_url:
            self._reset_stream_locked()
            raise MCPError(f"{self.label} did not advertise a valid SSE POST endpoint")
        return self._post_url

    def _post_and_wait(
        self,
        client: Any,
        post_url: str,
        payload: dict[str, Any],
        read: float | None,
        *,
        bearer: str = "",
        keepalive: Callable[[], None] | None = None,
        gen: int | None = None,
    ) -> dict[str, Any]:
        rid = payload["id"]
        q: queue.Queue[Any] = queue.Queue()
        token = _progress_token(payload.get("params"))
        ctx = contextvars.copy_context()
        start = time.monotonic()
        deadline = (start + float(read)) if read is not None else None
        max_deadline = (start + max(float(read), _SSE_KEEPALIVE_MAX_S)) if read is not None else None
        with self._waiters_lock:
            active_gen = self._stream_gen if gen is None else gen
            if self._stream_closed.is_set() or self._closing or self._stream_gen != active_gen:
                raise self._stream_error or MCPError(f"{self.label} closed its SSE event stream")
            self._waiters[rid] = _SseWaiter(q, token, keepalive, ctx, active_gen)
        try:
            post_budget = None if deadline is None else max(0.05, deadline - time.monotonic())
            headers = self._base_headers(bearer, session_id=None)
            limit = max(1, int(MAX_HTTP_RESPONSE_BYTES))
            import httpx

            stream_fn = getattr(client, "stream", None)
            use_stream_post = callable(stream_fn) and (
                isinstance(client, httpx.Client)
                or not callable(getattr(client, "post", None))
            )

            def _do_post() -> tuple[int, bytes, Any]:
                if use_stream_post:
                    with stream_fn(
                        "POST",
                        post_url,
                        json=payload,
                        headers=headers,
                        timeout=self._timeout(post_budget),
                    ) as resp:
                        self._check_status(resp)
                        self._check_content_length(resp, limit)
                        iter_bytes = getattr(resp, "iter_bytes", None)
                        if callable(iter_bytes):
                            buf = bytearray()
                            for chunk in iter_bytes():
                                if not chunk:
                                    continue
                                raw = (
                                    bytes(chunk)
                                    if isinstance(chunk, (bytes, bytearray))
                                    else str(chunk).encode("utf-8")
                                )
                                buf.extend(raw)
                                if len(buf) > limit:
                                    raise MCPError(
                                        f"{self.label} returned an oversized response "
                                        f"(>{limit // (1024 * 1024)} MB)"
                                    )
                            return int(getattr(resp, "status_code", 202) or 202), bytes(buf), None
                        read_fn = getattr(resp, "read", None)
                        if callable(read_fn):
                            read_fn()
                        self._check_unstreamed_body_size(resp, limit)
                        return int(getattr(resp, "status_code", 202) or 202), b"", resp
                resp = client.post(
                    post_url,
                    json=payload,
                    headers=headers,
                    timeout=self._timeout(post_budget),
                )
                self._check_status(resp)
                self._check_content_length(resp, limit)
                self._check_unstreamed_body_size(resp, limit)
                return int(getattr(resp, "status_code", 202) or 202), b"", resp

            status_code, body_bytes, fallback_resp = self._timed(_do_post, post_budget)
            # Hybrid servers may return the JSON-RPC answer inline on HTTP 200;
            # standard legacy SSE returns 202 Accepted and delivers on the GET stream.
            if status_code == 200:
                if body_bytes.strip():
                    try:
                        parsed_inline = json.loads(body_bytes)
                        if isinstance(parsed_inline, list):
                            inline = HttpTransport._pick(parsed_inline, rid, None, None)
                        else:
                            inline = parsed_inline
                        if isinstance(inline, dict) and (
                            "result" in inline or "error" in inline
                        ):
                            return inline
                    except Exception:  # noqa: BLE001 — fall through to GET SSE waiter
                        pass
                elif fallback_resp is not None:
                    raw_text = getattr(fallback_resp, "text", "") or ""
                    if raw_text.strip():
                        try:
                            inline = self._parse_body(fallback_resp, rid, None, self.label, None)
                            if isinstance(inline, dict) and (
                                "result" in inline or "error" in inline
                            ):
                                return inline
                        except Exception:  # noqa: BLE001 — fall through to GET SSE waiter
                            pass
            while True:
                if deadline is None:
                    item = q.get()
                else:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        try:
                            item = q.get_nowait()
                        except queue.Empty:
                            raise MCPError(
                                f"{self.label} did not respond within {float(read):g} s over SSE"
                            ) from None
                    else:
                        try:
                            item = q.get(timeout=rem)
                        except queue.Empty:
                            raise MCPError(
                                f"{self.label} did not respond within {float(read):g} s over SSE"
                            ) from None
                if item is _SSE_PROGRESS:
                    if deadline is not None and max_deadline is not None:
                        deadline = min(max_deadline, time.monotonic() + float(read))
                    continue
                if isinstance(item, BaseException):
                    raise item
                return item
        finally:
            with self._waiters_lock:
                self._waiters.pop(rid, None)

    def _finish_initialize_sse(
        self, client: Any, post_url: str, result: dict[str, Any], bearer: str
    ) -> None:
        (
            self.server_instructions,
            self.server_capabilities,
            self.server_info,
        ) = _init_fields(result)
        try:
            client.post(
                post_url,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self._base_headers(bearer, session_id=None),
                timeout=self._timeout(self.connect_timeout),
            )
        except Exception:  # noqa: BLE001 — notification delivery is best-effort
            pass
        self._initialized = True

    def _handshake_sse(
        self,
        client: Any,
        post_url: str,
        read: float | None,
        bearer: str,
        *,
        gen: int | None = None,
    ) -> None:
        self._id += 1
        payload = _envelope(
            self._id,
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": client_capabilities(),
                "clientInfo": {"name": "iron-jarvis", "version": "1.0"},
            },
        )
        msg = self._post_and_wait(client, post_url, payload, read, bearer=bearer, gen=gen)
        result = _extract_result(msg)
        self._finish_initialize_sse(client, post_url, result, bearer)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None | EllipsisType = ...,
        keepalive: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if self._fallback_streamable_http:
            return super().request(method, params, timeout=timeout, keepalive=keepalive)
        read = self.timeout if timeout is ... else timeout
        client = self._ensure_client()
        source = self.token_source
        auth_retried = False
        session_retried = False
        while True:
            bearer = str(source.current()) if source is not None else ""
            sent_gen: int | None = None
            request_sent = False
            try:
                use_http_fallback = False
                with self._lock:
                    if self._fallback_streamable_http:
                        use_http_fallback = True
                    else:
                        post_url = self._ensure_sse_open(read, bearer)
                        if self._fallback_streamable_http or not post_url:
                            use_http_fallback = True
                        else:
                            sent_gen = self._stream_gen
                            if not self._initialized and method != "initialize":
                                self._handshake_sse(client, post_url, read, bearer, gen=sent_gen)
                            self._id += 1
                            payload = _envelope(self._id, method, params)
                            request_sent = True
                if use_http_fallback:
                    return super().request(method, params, timeout=timeout, keepalive=keepalive)
                result = _extract_result(
                    self._post_and_wait(
                        client,
                        post_url,
                        payload,
                        read,
                        bearer=bearer,
                        keepalive=keepalive,
                        gen=sent_gen,
                    )
                )
                if method == "initialize":
                    with self._lock:
                        if sent_gen is None or self._stream_gen == sent_gen:
                            self._finish_initialize_sse(client, post_url, result, bearer)
                return result
            except SignInNeeded:
                raise
            except Exception as exc:
                # C3-A8: Reset expired/gone SSE session on POST HTTP 404/410 so
                # the transport never wedges permanently. Retry once ONLY for
                # safe reads, explicit initialize, or handshake failures before
                # the request itself was sent (never retry tools/call writes).
                if _http_404_or_410(exc):
                    with self._lock:
                        if sent_gen is None or self._stream_gen == sent_gen:
                            self._reset_stream_locked()
                    can_retry = not session_retried and (
                        not request_sent
                        or method == "initialize"
                        or method in _SSE_READ_RETRY_METHODS
                    )
                    if can_retry:
                        session_retried = True
                        continue
                    raise
                refused, challenge = _http_401(exc)
                if not refused:
                    raise
                self._reset_stream()
                if source is None:
                    if self.bare:
                        raise SignInNeeded(self.label, bare=True, challenge=challenge) from None
                    raise
                if not auth_retried and source.after_unauthorized(bearer):
                    auth_retried = True
                    continue
                raise SignInNeeded(self.label, again=True, challenge=challenge) from None
