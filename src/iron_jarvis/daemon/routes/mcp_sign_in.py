"""Signing in to an extension reached by its address (next leaps 45-a).

* ``POST /mcp/servers/{name}/sign-in`` starts it: the company's sign-in page
  to open in the user's own browser (``{address, company}``). Blocking and
  bounded (``mcp/sign_in``), so a sync ``def`` on the worker pool, never the
  event loop.
* ``GET /mcp/servers/{name}/sign-in`` says where it stands (``waiting``,
  ``signed_in``, ``failed`` with the words, ``needed``): the dashboard asks
  it only while its "waiting for your browser" line is on screen.
* The return from the company's page, ``GET /oauth/mcp-<name>/callback``
  (and the public description's ``/oauth/mcp/callback``), is answered by
  :func:`callback_page`. ``routes/connections.oauth_callback`` owns the
  ``/oauth/{provider}/callback`` path (registered first) and hands these two
  here. The path is exempt from the install token (``daemon/auth``); the
  state is the check, and a stray one changes nothing.

No answer carries a token, a refresh token or a client secret; the start's
address carries the client id because the company's page needs it.
"""

from __future__ import annotations

import html as _html
import json
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from ...core.logging import get_logger

log = get_logger("daemon.mcp_sign_in")

#: The port the desktop app serves Iron Jarvis on when a request does not say.
_DEFAULT_PORT = 8787
#: Why an extension did not start when its reload after a sign-in raised.
NOT_RELOADED = "it could not be started after the sign-in"


def _row(d: Any, name: str) -> dict[str, Any] | None:
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if isinstance(s, dict) and str(s.get("name") or "") == name:
            return json.loads(json.dumps(s))
    return None


def own_port(request: Request) -> int:
    """The port this Iron Jarvis answers on, for the return address: the
    socket the request came in on when it is this PC's loopback, else
    ``IJ_DAEMON_PORT`` (the variable ``desktop/main.js`` and the dev scripts
    read to move the daemon; the daemon inherits it from their environment
    when it is set), else 8787."""
    import os

    server = request.scope.get("server")
    from ...mcp.sign_in import note_served_port

    # 45-c: a sign-in started from chat (no request of its own) names this port.
    note_served_port(server)
    if isinstance(server, (tuple, list)) and len(server) == 2 and isinstance(server[1], int):
        host = str(server[0] or "")
        if host in ("127.0.0.1", "::1", "localhost") or host.startswith("127."):
            return int(server[1])
    env = (os.environ.get("IJ_DAEMON_PORT") or "").strip()
    return int(env) if env.isdigit() else _DEFAULT_PORT


def _vault(d: Any) -> Any:
    return d.platform.secrets


def start(d: Any, name: str, port: int) -> dict[str, Any]:
    """The body of ``POST /mcp/servers/{name}/sign-in``."""
    import contextlib

    from ...mcp import sign_in
    from ...providers import egress as _egress

    row = _row(d, name)
    if row is None:
        raise HTTPException(status_code=404, detail="no such server")
    if str(row.get("transport") or "stdio").lower() not in ("http", "sse"):
        raise HTTPException(
            status_code=409,
            detail="Only an extension reached by its web address signs in through your browser.",
        )
    from ...mcp.tools import pack_enabled

    if not pack_enabled(row):
        raise HTTPException(status_code=409, detail="This extension is switched off. Switch it on first.")
    is_local_only = bool(
        getattr(getattr(d.platform, "config", None), "local_only", False)
    ) or _egress.local_only_now()
    if is_local_only and not _egress.private_host(str(row.get("url") or "")):
        raise HTTPException(status_code=409, detail=sign_in.LOCAL_ONLY)
    scope_cm = _egress.local_only_scope(True) if is_local_only else contextlib.nullcontext()
    try:
        with scope_cm:
            out = sign_in.begin(_vault(d), row, port=port)
    except sign_in.SignInError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.words)
    return {"name": name, "state": "waiting", "address": out["address"], "company": out["company"]}


def where(d: Any, name: str) -> dict[str, Any]:
    """The body of ``GET /mcp/servers/{name}/sign-in``."""
    from ...mcp import sign_in

    row = _row(d, name)
    if row is None:
        raise HTTPException(status_code=404, detail="no such server")
    out = sign_in.status(_vault(d), row)
    if out.get("state") == "signed_in":
        # Next leaps 45-c: which tools are ready, for the chat's card (each
        # name as the Tools row says it, at most TOOL_NAMES_MAX; the rest are
        # counted). Shown on screen only, never handed to a model.
        names = tool_names(d, name)
        out["tool_names"] = names[:TOOL_NAMES_MAX]
        out["tools_ready"] = len(names)
    return out


#: How many tool names the sign-in's answer lists (the rest are counted).
TOOL_NAMES_MAX = 8
#: One tool name as the answer may carry it.
TOOL_NAME_CHARS = 64


def tool_names(d: Any, name: str) -> list[str]:
    """Extension *name*'s registered tools, by the names its Tools row shows
    (``mcp__<name>__<tool>`` -> ``<tool>``), in name order, each cut to
    :data:`TOOL_NAME_CHARS` and kept to plain one-line text. Never raises."""
    try:
        full = sorted(d.platform.registry.mcp_names(name))
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for n in full:
        short = " ".join(str(n).split("__", 2)[-1].split())[:TOOL_NAME_CHARS]
        short = "".join(ch for ch in short if ch.isprintable())
        if short:
            out.append(short)
    return out


def finish(d: Any, name: str, *, code: str, state: str, error: str = "") -> dict[str, Any]:
    """Finish a sign-in that came back from the company's page: the token to
    the vault, the row marked as one that signs in through the browser, the
    extension reloaded. Answers ``{company, tools_loaded, reason}``. Raises
    ``sign_in.SignInError`` (``StraySignIn`` for a state that is not a
    pending one of *name*).

    The press keeps reading "waiting" through the reload: only once it has
    finished does ``note_loaded`` say "signed_in" (with the tool count), so
    the press stops asking and re-reads a Tools list that already holds the
    extension's tools. A reload that raised is a reload that did not start
    (:data:`NOT_RELOADED`): the sign-in is kept and the press is never left
    waiting."""
    import contextlib

    from ...mcp import pack_door, sign_in
    from ...providers import egress as _egress

    row = _row(d, name)
    if row is None:
        # The extension was removed while its page was open: nothing to keep.
        raise sign_in.StraySignIn()
    is_local_only = bool(
        getattr(getattr(d.platform, "config", None), "local_only", False)
    ) or _egress.local_only_now()
    if is_local_only and not _egress.private_host(str(row.get("url") or "")):
        raise sign_in.SignInError(sign_in.LOCAL_ONLY, status=409)
    scope_cm = _egress.local_only_scope(True) if is_local_only else contextlib.nullcontext()
    with scope_cm:
        result = sign_in.complete(_vault(d), name, state=state, code=code, error=error)
    company = result["company"]
    if not sign_in.is_sign_in_row(row) or sign_in.row_company(row) != company:
        row = sign_in.mark_row(row, company)
    errors: dict[str, dict[str, Any]] = {}
    try:
        loaded = int(pack_door.install_config(d.platform, row, persist=d._persist_config, load=True, errors=errors))
        reason = str((errors.get(name) or {}).get("reason") or "")
    except Exception as exc:  # noqa: BLE001 — said in words, never the error's text
        log.warning("extension %r: it could not be started after its sign-in (%s)", name, type(exc).__name__)
        loaded, reason = 0, NOT_RELOADED
    sign_in.note_loaded(name, loaded, "" if loaded else reason)
    return {"company": company, "tools_loaded": loaded, "reason": reason}


def _page(title: str, words: str, ok: bool, status: int) -> HTMLResponse:
    """The page the browser shows on its way back (every value escaped)."""
    color = "#22d3ee" if ok else "#fb7185"
    body = (
        "<!doctype html><meta charset=utf-8>"
        # A narrow window lays it out at its own width (without this, a phone-
        # sized view draws it 980 px wide and small).
        "<meta name=viewport content='width=device-width,initial-scale=1'><title>Iron Jarvis</title>"
        "<body style='background:#0a0a0f;color:#e5e7eb;font-family:system-ui;"
        "display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box'>"
        f"<div style='text-align:center;max-width:32rem'><div style='font-size:42px;color:{color}'>"
        f"{'&#10003;' if ok else '&#10005;'}</div><h1 style='font-size:18px;margin:8px 0'>{_html.escape(title)}</h1>"
        f"<p style='line-height:1.5'>{_html.escape(words)}</p></div></body>"
    )
    return HTMLResponse(
        body,
        status_code=status,
        headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


def callback_page(d: Any, provider: str, *, code: str, state: str, error: str = "") -> HTMLResponse:
    """The return from the company's page (``provider`` is ``mcp-<name>``, or
    ``mcp`` for the public description's one address, whose state names the
    extension)."""
    from ...mcp import sign_in

    name = provider[4:] if provider.startswith("mcp-") else sign_in.pending_name(state)
    try:
        out = finish(d, name, code=code, state=state, error=error)
    except sign_in.SignInError as exc:
        return _page("Not signed in", exc.words, False, exc.status if exc.status < 500 else 400)
    except Exception as exc:  # noqa: BLE001 — the page says it in words, never the error's text
        log.warning("extension %r: a sign-in could not be finished (%s)", name, type(exc).__name__)
        # The press stops waiting and says the same words (a stray return
        # still changes nothing: ``sign_in.abandon``).
        return _page("Not signed in", sign_in.abandon(name, state), False, 500)
    company, loaded = out["company"], int(out["tools_loaded"])
    if loaded:
        words = (
            f"{loaded} tool{'' if loaded == 1 else 's'} from {name} "
            f"{'is' if loaded == 1 else 'are'} ready in Iron Jarvis. You can close this tab."
        )
    else:
        why = out.get("reason") or "it did not start"
        words = f"But {name} did not start: {why}. See its row in Tools. You can close this tab."
    return _page(f"Signed in to {company}", words, True, 200)


def register(app: FastAPI, d: Any) -> None:
    @app.post("/mcp/servers/{name}/sign-in")
    def mcp_sign_in_start(name: str, request: Request) -> dict[str, Any]:
        """Start the browser sign-in of extension ``name``: answers the
        company's page to open (``address``) and ``company``."""
        return start(d, name, own_port(request))

    @app.get("/mcp/servers/{name}/sign-in")
    def mcp_sign_in_where(name: str) -> dict[str, Any]:
        """Where extension ``name``'s sign-in stands."""
        return where(d, name)


__all__ = ["callback_page", "finish", "own_port", "register", "start", "where"]
