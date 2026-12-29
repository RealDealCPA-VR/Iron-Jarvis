"""``/mcp`` — Streamable HTTP for an external Build harness (plan 12.1, 12.3).

The second of the two routes in this app that refuse the install bearer token.
``/browser/ws`` accepts a browser pairing token and nothing else; ``/mcp``
accepts a **pane capability token** and nothing else, and refuses the install
bearer, a pairing token and no token at all — each by its own explicit check in
:func:`~iron_jarvis.browser.panetokens.authorize_mcp`, each with its own 401
sentence, and each with its own test (D17A, and the nine cross-rejections in plan
12.3's table).

This module is a TRANSPORT and deliberately little else. Every protocol decision
lives in :mod:`iron_jarvis.mcpserver.jsonrpc` (envelopes), ``session.py`` (the
``Mcp-Session-Id`` lifecycle) and ``server.py`` (the four methods, the capability
filter and the one call into ``ToolRegistry.invoke``). What is genuinely this
file's:

* **Reading the credential** off ``Authorization: Bearer`` or ``?token=``. Both,
  because the stdio shim and a CLI configured with a URL cannot always set a
  header, and the query form is the one every MCP client can express. Neither
  form is logged.
* **Getting the blocking check off the event loop.** ``authorize_mcp`` consults
  ``PairingStore.verify``, which is SQLite; on the loop that is the v1.153.1
  failure shape, which the user experiences as "Daemon offline". One
  ``asyncio.to_thread`` hop, at the door.
* **Choosing the body shape.** Streamable HTTP allows JSON or SSE and the client
  advertises both (``Accept: application/json, text/event-stream``); a client that
  asks only for SSE gets SSE, parsed by ``data:`` lines exactly as
  ``mcp/client.py:HttpTransport._parse_body`` does.
* **Putting the session id on the RESPONSE HEADER** of ``initialize``. The
  repository's own client reads ``mcp-session-id`` off the headers and nowhere
  else, so a body-only id would leave every later request session-less.

``GET /mcp`` exists and answers 405: Streamable HTTP's GET opens a
server→client SSE stream, and this server has nothing to push (it emits no
``tools/list_changed``; ``initialize`` says ``listChanged: false``). It still
authenticates first, so an unauthorised probe cannot tell a wrong credential from
an unsupported verb. ``DELETE /mcp`` ends one session.

Moved-into-routes convention: closure-local state is reached through ``d``. The
pane-token store and the session registry are coordinator additions to
``platform.py``; every access here is guarded, so the daemon boots and this route
refuses honestly while those fields do not yet exist — it never 500s.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ...browser.panetokens import PaneTokenRefused, authorize_mcp
from ...core.failures import plain_failure
from ...core.logging import get_logger
from ...mcpserver.external_tokens import (
    ALLOWED_CAPABILITIES,
    ExternalTokenStore,
    PANE_PREFIX as EXT_PANE_PREFIX,
    create_external_token,
    external_token_id_of,
    list_external_tokens,
    revoke_external_token,
    rotate_external_token,
)
from ...mcpserver.jsonrpc import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    JSON_CONTENT_TYPE,
    METHOD_NOT_FOUND,
    SSE_CONTENT_TYPE,
    JsonRpcError,
    accepts_json,
    accepts_sse,
    error_response,
    parse_body,
    sse_body,
)
from ...mcpserver.server import SUPPORTED_METHODS, dispatch
from ...mcpserver.session import SESSION_HEADER, session_id_from_headers

logger = get_logger(__name__)

#: C16-A14 (P1): Hard request body cap for ``POST /mcp`` (2 MiB) so an
#: authenticated pane/external token cannot OOM the daemon with unbounded bodies.
MCP_MAX_BODY_BYTES = 2 * 1024 * 1024


async def _read_capped_mcp_body(request: Request, max_bytes: int) -> bytes | None:
    """Stream *request* incrementally up to *max_bytes*, returning ``None`` as
    soon as declared ``Content-Length`` or cumulative streamed bytes exceed the cap."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > max_bytes:
        return None
    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            return None
        buf.extend(chunk)
    return bytes(buf)


#: What a request that reaches this route before the coordinator has wired the
#: store is told. 503, not 401: refusing a credential we never looked at would
#: send a harness to check its token, and the token is not the problem.
NOT_READY_MESSAGE = (
    "the Iron Jarvis MCP server is not ready on this install; restart Iron "
    "Jarvis and start the coding tool again in its Build terminal"
)

#: The 405 sentence for ``GET /mcp``. Names what to do instead, because a bare
#: 405 reads to a harness author as "wrong URL".
NO_STREAM_MESSAGE = (
    "this server has no server-initiated stream; POST JSON-RPC to /mcp instead"
)


#: What a coding tool reads when Iron Jarvis fails while running one of its
#: tools (MC8). The tool may have run before the failure, so it says so.
TOOL_CALL_CRASH_MESSAGE = (
    "Iron Jarvis hit a problem while running that tool, so it is not known "
    "whether it was done. Check before trying it again."
)

#: The same for any other request (listing tools, starting a session):
#: nothing was changed.
REQUEST_CRASH_MESSAGE = (
    "Iron Jarvis hit a problem answering that request; nothing was changed. "
    "Try again."
)


def _crash_sentence(method: str, exc: BaseException) -> str:
    """The plain sentence for a crash while serving ``method`` (MC8).

    ``core.failures.plain_failure``: a sentence our own code raised is kept
    (and, for a tool call, followed by the not-known clause); anything else is
    the plain line, its raw text logged, never shown."""
    from ...core.failures import plain_failure

    what = TOOL_CALL_CRASH_MESSAGE if method == "tools/call" else REQUEST_CRASH_MESSAGE
    said = plain_failure(what, exc)
    if said != what and method == "tools/call":
        said = f"{said.rstrip('.')}. It is not known whether the tool ran; check before trying it again."
    return said


def _bearer(request: Request) -> str:
    """The candidate credential: ``Authorization: Bearer <t>`` or ``?token=``.

    Never logged, at any level. The value is a live capability credential, and a
    DEBUG line would put it in the user's diagnostics bundle for ever (the
    pairing lesson).
    """
    header = request.headers.get("authorization") or ""
    if header[:7].lower() == "bearer ":
        candidate = header[7:].strip()
        if candidate:
            return candidate
    return (request.query_params.get("token") or "").strip()


#: 403 sentence when an external API token is presented from another computer.
EXTERNAL_LOCALHOST_ONLY_MESSAGE = (
    "External API tokens may only be used from this computer (localhost)."
)


class CreateExternalTokenBody(BaseModel):
    label: str
    capabilities: list[str] = Field(default_factory=list)
    local_only: bool = True
    expires_in_days: int | None = None


class RotateExternalTokenBody(BaseModel):
    expires_in_days: int | None = None
    clear_expiry: bool = False


def _tokens_connection_meta(d, request: Request, home: Any) -> dict[str, Any]:
    """Build non-secret connection metadata for external MCP API tokens."""
    from ...mcpserver.apps import bridge_path, installed_bridge, launch_argv
    from ...mcpserver.server import CAPABILITY_TOOLS

    mcp_url = str(getattr(getattr(getattr(d, "platform", None), "terminals", None), "mcp_url", "") or "").strip()
    if not mcp_url:
        base = str(request.base_url).rstrip("/")
        mcp_url = f"{base}/mcp" if base else "http://127.0.0.1:8787/mcp"

    bridge_exe = installed_bridge(home)
    bpath = str(bridge_exe or bridge_path(home))
    cmd, args = launch_argv(mcp_url, home)

    registry = getattr(getattr(d, "platform", None), "registry", None)
    reg_names = list(registry.names()) if registry is not None else []
    scope_tools: dict[str, list[str]] = {}
    for cap in sorted(ALLOWED_CAPABILITIES):
        fam = CAPABILITY_TOOLS.get(cap)
        if fam is None:
            scope_tools[cap] = []
        elif fam.names:
            scope_tools[cap] = sorted(fam.names)
        else:
            matched = sorted(n for n in reg_names if fam.admits(n))
            scope_tools[cap] = matched or [f"{fam.prefix}*"]

    return {
        "endpoint_url": mcp_url,
        "bridge_path": bpath,
        "bridge_command": cmd,
        "bridge_args": args,
        "scope_tools": scope_tools,
    }


def _home_of(d) -> Any:
    return getattr(getattr(getattr(d, "platform", None), "config", None), "home", None)


def _tokens(d) -> Any:
    """The :class:`~iron_jarvis.browser.panetokens.PaneTokenStore`, or ``None``.

    Looked for on ``d.platform`` first (where ``registry``, ``terminals`` and
    ``browser`` live) and then on ``d`` itself, because the wiring is another
    lane's edit and this route must not be the reason a boot fails. It is a
    lookup, never a policy: with no store, nothing is authorised at all.
    """
    store = None
    for holder in (getattr(d, "platform", None), d):
        store = getattr(holder, "pane_tokens", None)
        if store is not None:
            break
    # v1.414.0: a Build › Code session's tokens live in a store of their own
    # (``hosted/jarvis_tools.HostedTokens``: a terminal's ``purge_dead``
    # revokes every pane id it does not know). One door still: the same
    # ``authorize_mcp`` checks, then either store's grant.
    code = getattr(getattr(getattr(d, "platform", None), "hosted", None), "tokens", None)
    # v1.528.0: a connected app's key (Claude desktop, Codex) is a third
    # store (``mcpserver/apps.py``), kept across restarts by its digest.
    apps = getattr(getattr(d, "platform", None), "app_connections", None)
    # v1.806.0: revocable localhost-only external API tokens (SHA-256 hashed on disk).
    home = _home_of(d)
    ext = ExternalTokenStore(home) if home else None
    if store is None:
        return store
    stores = [s for s in (store, code, apps, ext) if s is not None]
    return stores[0] if len(stores) == 1 else _EitherStore(*stores)


class _EitherStore:
    """``resolve`` through the terminals' store, then Build › Code's, then
    (v1.528.0) the connected apps'. All are random 32-byte tokens checked in
    constant time; a token is in one store."""

    def __init__(self, *stores: Any) -> None:
        self._stores = stores

    def resolve(self, token: str) -> Any:
        for store in self._stores:
            grant = store.resolve(token)
            if grant is not None:
                return grant
        return None


def _sessions(d) -> Any:
    """The :class:`~iron_jarvis.mcpserver.session.McpSessionRegistry`, or ``None``."""
    for holder in (getattr(d, "platform", None), d):
        registry = getattr(holder, "mcp_sessions", None)
        if registry is not None:
            return registry
    return None


def _pairing_verify(d) -> Any:
    """``PairingStore.verify``, or ``None`` when no browser runtime exists yet.

    Passed into ``authorize_mcp`` rather than imported by it, so the pairing
    cross-rejection is exercised against the REAL store in the app and against a
    lambda in a test. Blocking (SQLite) — which is why the caller hops threads.
    """
    try:
        pairing = getattr(getattr(getattr(d, "platform", None), "browser", None), "pairing", None)
    except Exception:  # noqa: BLE001 — a stand-in platform with an exploding property
        return None
    verify = getattr(pairing, "verify", None)
    return verify if callable(verify) else None


def _envelope_response(
    payload: dict[str, Any], status_code: int, accept: str, *, session_id: str = ""
) -> Response:
    """Serialise one JSON-RPC envelope as JSON or SSE, per the caller's Accept.

    ``detail`` is added beside the JSON-RPC ``error`` on a failure so the message
    is readable by BOTH audiences: a harness parsing JSON-RPC reads ``error``, and
    every HTTP-shaped reader in this app (``lib/api.ts``'s ``flattenDetail``, a
    ``curl`` in a bug report) reads ``detail``. Two spellings of one sentence,
    never two sentences.
    """
    body = dict(payload)
    error = body.get("error")
    if isinstance(error, dict) and error.get("message"):
        body["detail"] = str(error["message"])
    headers = {SESSION_HEADER: session_id} if session_id else None
    if not accepts_json(accept) and accepts_sse(accept):
        return Response(
            content=sse_body(body),
            status_code=status_code,
            media_type=SSE_CONTENT_TYPE,
            headers=headers,
        )
    return JSONResponse(content=body, status_code=status_code, headers=headers)


def register(app: FastAPI, d) -> None:
    """Wire ``GET``/``POST``/``DELETE /mcp`` onto ``app``."""

    async def _authorize(request: Request):
        """The one door. Returns a grant, or a ``Response`` that refuses.

        Order matters and is the contract: no store is 503 (nothing was checked),
        then ``authorize_mcp``'s own four checks, each 401 with its own sentence.
        """
        tokens = _tokens(d)
        sessions = _sessions(d)
        if tokens is None or sessions is None:
            logger.warning("/mcp refused a request: the pane token store is not wired")
            return None, _envelope_response(
                error_response(None, INTERNAL_ERROR, NOT_READY_MESSAGE),
                503,
                request.headers.get("accept", ""),
            )
        candidate = _bearer(request)
        try:
            # BLOCKING: `authorize_mcp` runs `PairingStore.verify` (SQLite).
            grant = await asyncio.to_thread(
                authorize_mcp,
                candidate,
                tokens=tokens,
                pairing_verify=_pairing_verify(d),
            )
        except PaneTokenRefused as exc:
            return None, JSONResponse(
                content={"detail": exc.message, "reason": exc.reason},
                status_code=exc.status_code,
            )
        if external_token_id_of(getattr(grant, "pane_id", "")):
            from ..auth import _peer_is_this_computer

            if not _peer_is_this_computer(request):
                return None, JSONResponse(
                    content={
                        "detail": EXTERNAL_LOCALHOST_ONLY_MESSAGE,
                        "reason": "localhost_only",
                    },
                    status_code=403,
                )
        return grant, None

    @app.post("/mcp")
    async def mcp_post(request: Request) -> Response:  # noqa: D401 - route
        """One JSON-RPC request in, one response (or nothing, for a notification).

        A notification — ``notifications/initialized``, which carries no ``id`` —
        gets an empty 202 and no body. Answering it would break the handshake the
        repository's own client performs.
        """
        grant, refusal = await _authorize(request)
        if refusal is not None:
            return refusal
        accept = request.headers.get("accept", "")
        raw = await _read_capped_mcp_body(request, MCP_MAX_BODY_BYTES)
        if raw is None:
            return _envelope_response(
                error_response(
                    None,
                    INVALID_REQUEST,
                    "That request is too large for the MCP server.",
                ),
                413,
                accept,
            )
        try:
            parsed = parse_body(raw)
        except JsonRpcError as exc:
            return _envelope_response(exc.envelope(None), 400, accept)
        session_id = session_id_from_headers(request.headers)
        try:
            reply = await dispatch(
                parsed,
                d=d,
                grant=grant,
                sessions=_sessions(d),
                session_id=session_id,
            )
        except JsonRpcError as exc:
            return _envelope_response(exc.envelope(parsed.id), 500, accept)
        except Exception as exc:  # noqa: BLE001 — a tool crash is not a 500 page
            # A plain sentence, not a traceback and not the exception's name
            # (MC8, third fix plan): the coding tool relays this to its own model
            # and on to the user. What failed, and whether anything was done; the
            # detail goes to the log.
            logger.exception("/mcp failed handling %s", parsed.method)
            return _envelope_response(
                error_response(parsed.id, INTERNAL_ERROR, _crash_sentence(parsed.method, exc)),
                500,
                accept,
            )
        if reply.payload is None:
            return Response(status_code=reply.status_code)
        return _envelope_response(
            reply.payload, reply.status_code, accept, session_id=reply.session_id
        )

    @app.get("/mcp")
    async def mcp_get(request: Request) -> Response:  # noqa: D401 - route
        """405. Authenticated first, so a probe learns nothing from the verb.

        Streamable HTTP's GET opens a server→client SSE stream. This server pushes
        nothing (``initialize`` reports ``listChanged: false``), and a stream that
        never sends is worse than an honest refusal: a harness would hold it open
        and wait.
        """
        grant, refusal = await _authorize(request)
        if refusal is not None:
            return refusal
        return _envelope_response(
            error_response(None, METHOD_NOT_FOUND, NO_STREAM_MESSAGE,
                           {"supported": list(SUPPORTED_METHODS)}),
            405,
            request.headers.get("accept", ""),
        )

    @app.delete("/mcp")
    async def mcp_delete(request: Request) -> Response:  # noqa: D401 - route
        """End the session named by ``Mcp-Session-Id``.

        Bound to the pane the TOKEN resolved to, so one harness cannot close
        another pane's session by guessing its id. Unknown ids answer 200 with
        ``closed: false`` rather than 404 — a client tidying up after a session
        that already expired has done nothing wrong, and a 404 would tell an
        unauthorised caller which ids exist.
        """
        grant, refusal = await _authorize(request)
        if refusal is not None:
            return refusal
        session_id = session_id_from_headers(request.headers)
        closed = bool(_sessions(d).close(session_id, pane_id=grant.pane_id))
        return JSONResponse(content={"closed": closed}, media_type=JSON_CONTENT_TYPE)

    @app.get("/mcpserver/tokens")
    async def mcpserver_tokens_list(request: Request) -> dict[str, Any]:
        """List active external API tokens (metadata only; never returns secrets or hashes)."""
        home = _home_of(d)
        if not home:
            raise HTTPException(status_code=503, detail="Iron Jarvis is not ready yet.")
        tokens_list = await asyncio.to_thread(list_external_tokens, home)
        meta = await asyncio.to_thread(_tokens_connection_meta, d, request, home)
        return {"tokens": tokens_list, **meta}

    @app.post("/mcpserver/tokens")
    async def mcpserver_tokens_create(body: CreateExternalTokenBody, request: Request) -> dict[str, Any]:
        """Mint one revocable localhost-only scoped external API token."""
        home = _home_of(d)
        if not home:
            raise HTTPException(status_code=503, detail="Iron Jarvis is not ready yet.")
        try:
            created = await asyncio.to_thread(
                create_external_token,
                home,
                label=body.label,
                capabilities=body.capabilities,
                local_only=body.local_only,
                expires_in_days=body.expires_in_days,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("That API token could not be created.", exc),
            )
        meta = await asyncio.to_thread(_tokens_connection_meta, d, request, home)
        return {**created, **meta}

    @app.post("/mcpserver/tokens/{token_id}/rotate")
    async def mcpserver_tokens_rotate(
        token_id: str,
        request: Request,
        body: RotateExternalTokenBody | None = None,
    ) -> dict[str, Any]:
        """Atomically rotate an external API token's secret (returns new secret once)
        and close active MCP sessions bound to the old secret."""
        home = _home_of(d)
        if not home:
            raise HTTPException(status_code=503, detail="Iron Jarvis is not ready yet.")
        exp_days = body.expires_in_days if body is not None else None
        clear_exp = bool(body.clear_expiry) if body is not None else False
        try:
            rotated = await asyncio.to_thread(
                rotate_external_token,
                home,
                token_id,
                expires_in_days=exp_days,
                clear_expiry=clear_exp,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("That API token could not be rotated.", exc),
            )
        if rotated is None:
            raise HTTPException(status_code=404, detail="That API token was not found.")
        sessions = _sessions(d)
        if sessions is not None and hasattr(sessions, "revoke_pane"):
            try:
                sessions.revoke_pane(f"{EXT_PANE_PREFIX}{token_id}")
            except Exception:  # noqa: BLE001
                logger.debug("could not close sessions for rotated external token %s", token_id, exc_info=True)
        meta = await asyncio.to_thread(_tokens_connection_meta, d, request, home)
        return {**rotated, **meta}

    @app.delete("/mcpserver/tokens/{token_id}")
    async def mcpserver_tokens_revoke(token_id: str) -> dict[str, Any]:
        """Revoke an external API token immediately and close its active MCP sessions."""
        home = _home_of(d)
        if not home:
            raise HTTPException(status_code=503, detail="Iron Jarvis is not ready yet.")
        revoked = await asyncio.to_thread(revoke_external_token, home, token_id)
        if not revoked:
            raise HTTPException(status_code=404, detail="That API token was not found.")
        sessions = _sessions(d)
        if sessions is not None and hasattr(sessions, "revoke_pane"):
            try:
                sessions.revoke_pane(f"{EXT_PANE_PREFIX}{token_id}")
            except Exception:  # noqa: BLE001
                logger.debug("could not close sessions for revoked external token %s", token_id, exc_info=True)
        return {"revoked": True, "id": token_id}
