"""Review fix (2026-12-20): an extension's address never leaves in an error.

An extension reached by its address connects to the VAULT value of its
address (``mcp/secrets.resolve_url``), which can carry its key
(``?key=…``, ``user:pw@``). httpx names the whole address in its errors
("Client error '403 Forbidden' for url 'https://host/mcp?key=…'") and keeps
it on ``exc.request.url``; that text became the load record, the Tools row,
the log line, the model's tool result and ``mcp.pack_failed``.

Pinned here, with a real ``httpx.Client`` over ``httpx.MockTransport`` (no
network): a 403, a 500, a 401 to a row that holds a credential, a refused
connection and a connect timeout from a server whose address carries a key.
The key is in none of the raised error's words, its traceback, its
``request``, the load record, the Tools row's error, the log, the model's
tool result or the event. The type and the status still reach the callers
that read them (the 401 sign-in flow, ``brain/tools``' "unreachable").
"""

from __future__ import annotations

import asyncio
import logging
import traceback
import types
import uuid

import httpx
import pytest

from iron_jarvis.mcp import tools as tools_mod
from iron_jarvis.mcp.client import (
    HttpTransport,
    MCPError,
    SignInNeeded,
    redact_address,
    redact_urls_in,
)

#: Not a credential: a placeholder only shaped like a query value.
SECRET = "placeholder-not-a-secret-4417"
ADDRESS = f"https://pack.test/mcp?key={SECRET}"
SHOWN = "https://pack.test/mcp?key=***"


def _ok(rid, result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": result})


class _Server:
    """An MCP server behind ``httpx.MockTransport``: answers the handshake,
    then ``fail(request)`` decides the answer to every later call (a
    response, or an exception to raise)."""

    def __init__(self, fail, *, at: str = "tools/list") -> None:
        self.fail = fail
        self.at = at

    def handler(self, request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content or b"{}")
        method, rid = body.get("method"), body.get("id")
        if method == "initialize":
            return _ok(rid, {"protocolVersion": "2025-06-18", "capabilities": {},
                             "serverInfo": {"name": "pack"}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list" and self.at != "tools/list":
            return _ok(rid, {"tools": [{"name": "search", "description": "find",
                                        "inputSchema": {"type": "object"}}]})
        out = self.fail(request)
        if isinstance(out, BaseException):
            raise out
        return out

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def _transport(fail, *, url: str = ADDRESS, name: str | None = "leaky", bare: bool = False) -> HttpTransport:
    server = _Server(fail)
    return HttpTransport(url, name=name, client_factory=server.client, bare=bare)


def _everything_about(exc: BaseException) -> str:
    """Every text an error carries outward: its words, its traceback (with
    its cause and context), and the address on its request and answer."""
    parts = [str(exc), repr(exc), "".join(traceback.format_exception(exc))]
    seen = 0
    cur: BaseException | None = exc
    while cur is not None and seen < 6:
        parts.append(str(cur))
        for attr in ("request", "response"):
            try:
                obj = getattr(cur, attr)
            except Exception:  # noqa: BLE001 — httpx raises when none is set
                continue
            if attr == "response" and obj is not None:
                try:
                    parts.append(str(obj.request.url))
                except Exception:  # noqa: BLE001
                    pass
            elif obj is not None:
                parts.append(str(getattr(obj, "url", "")))
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return "\n".join(parts)


#: httpx's OWN request line ("HTTP Request: POST <address>") is INFO on the
#: ``httpx`` logger: the daemon never turns the root logger below WARNING
#: (``core/logging.configure_logging``; uvicorn's config leaves the root
#: alone), so it is never written there. caplog at DEBUG captures it; it is
#: left out of what these tests read and named in the report as a residual.
_LIBRARY_LOGGERS = ("httpx", "httpcore")


def _app_log_text(caplog) -> str:
    out = []
    for record in caplog.records:
        if record.name.split(".")[0] in _LIBRARY_LOGGERS:
            continue
        out.append(record.getMessage())
        if record.exc_info:
            out.append("".join(traceback.format_exception(*record.exc_info)))
    return "\n".join(out)


def _assert_hidden(text: str) -> None:
    assert SECRET not in text, text
    assert SECRET.replace("-", "%2D") not in text, text


# --------------------------------------------------------------------------- #
# The transport: the error it raises.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("code,reason", [(403, "Forbidden"), (500, "Internal Server Error")])
def test_a_status_error_names_the_status_never_the_key(code, reason):
    transport = _transport(lambda req: httpx.Response(code))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    exc = caught.value
    _assert_hidden(_everything_about(exc))
    words = str(exc)
    assert f"HTTP {code} {reason}" in words, words
    assert "extension 'leaky'" in words and SHOWN in words, words
    # The type and the status still reach every caller that reads them.
    assert exc.response.status_code == code


def test_a_status_error_from_a_client_without_stream_hides_the_key_too():
    """The fallback path (a client object with only ``post``)."""

    class _PostOnly:
        def post(self, url, **kw):
            return httpx.Response(403, request=httpx.Request("POST", url))

        def close(self):
            pass

    transport = HttpTransport(ADDRESS, name="leaky", client_factory=_PostOnly)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    _assert_hidden(_everything_about(caught.value))
    assert "HTTP 403" in str(caught.value)


def test_a_key_in_the_userinfo_is_hidden_too():
    url = f"https://me:{SECRET}@pack.test/mcp"
    transport = _transport(lambda req: httpx.Response(403), url=url, name=None)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    text = _everything_about(caught.value)
    _assert_hidden(text)
    assert "https://***@pack.test/mcp" in str(caught.value)


def test_a_redirect_never_names_where_it_points():
    target = f"https://elsewhere.test/mcp?key={SECRET}"
    transport = _transport(lambda req: httpx.Response(307, headers={"location": target}))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    _assert_hidden(_everything_about(caught.value))
    assert "HTTP 307" in str(caught.value)


def test_a_refused_connection_keeps_its_type_and_hides_the_key():
    def refuse(req):
        # httpx and the libraries under it can name the address in the words.
        return httpx.ConnectError(f"All connection attempts failed for {req.url}", request=req)

    transport = _transport(refuse)
    with pytest.raises(httpx.ConnectError) as caught:
        transport.request("tools/list")
    exc = caught.value
    _assert_hidden(_everything_about(exc))
    assert "All connection attempts failed" in str(exc)
    assert isinstance(exc, httpx.TransportError), "brain/tools reads a TransportError as unreachable"


def test_a_connect_timeout_says_so_and_its_cause_hides_the_key():
    transport = _transport(lambda req: httpx.ConnectTimeout(f"timed out reaching {req.url}", request=req))
    with pytest.raises(MCPError) as caught:
        transport.request("tools/list")
    exc = caught.value
    assert "could not connect to extension 'leaky'" in str(exc)
    assert isinstance(exc.__cause__, httpx.ConnectTimeout)
    _assert_hidden(_everything_about(exc))


def test_a_401_to_a_row_with_no_credential_is_still_a_sign_in():
    transport = _transport(lambda req: httpx.Response(401, headers={"www-authenticate": "Bearer"}), bare=True)
    with pytest.raises(SignInNeeded) as caught:
        transport.request("tools/list")
    assert caught.value.bare is True and caught.value.challenge == "Bearer"
    _assert_hidden(_everything_about(caught.value))


def test_a_401_to_a_row_holding_a_credential_keeps_its_status_and_hides_the_key():
    transport = _transport(lambda req: httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    assert caught.value.response.status_code == 401
    assert "401" in str(caught.value)
    _assert_hidden(_everything_about(caught.value))


# --------------------------------------------------------------------------- #
# The load: the record, the Tools row's error and the log.
# --------------------------------------------------------------------------- #
@pytest.fixture
def vaulted(monkeypatch):
    """A row whose real address is in the vault, its connect answered by
    ``fail`` through ``httpx.MockTransport`` (``_build_transport`` builds a
    plain ``httpx.Client``)."""
    real_client = httpx.Client
    state: dict = {}

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(*args, transport=httpx.MockTransport(state["server"].handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)
    names: list[str] = []

    def make(fail, *, at: str = "tools/list"):
        state["server"] = _Server(fail, at=at)
        name = f"leaky-{uuid.uuid4().hex[:8]}"
        names.append(name)
        cfg = {
            "name": name,
            "transport": "http",
            "url": SHOWN,
            "url_secret": f"mcp.{name}.url",
        }
        resolver = lambda key: ADDRESS if key == f"mcp.{name}.url" else None  # noqa: E731
        return name, cfg, resolver

    yield make
    for name in names:
        tools_mod.forget_load_record(name)
        tools_mod.forget_live_client(name)


@pytest.mark.parametrize(
    "fail",
    [
        lambda req: httpx.Response(403),
        lambda req: httpx.Response(500),
        lambda req: httpx.ConnectError(f"connection refused by {req.url}", request=req),
    ],
    ids=["403", "500", "connect-error"],
)
def test_a_failed_load_records_and_logs_no_key(vaulted, caplog, fail):
    caplog.set_level(logging.DEBUG)
    name, cfg, resolver = vaulted(fail)
    errors: dict = {}
    assert tools_mod._load_one_server(cfg, resolver, 10.0, True, errors=errors) == []
    row = errors[name]
    assert row["error"], row
    for value in row.values():
        _assert_hidden(str(value))
    status = tools_mod.load_status(name) or {}
    assert status.get("last_error"), status
    _assert_hidden(repr(status))
    skipped = [r for r in caplog.records if "skipping MCP server" in r.getMessage()]
    assert skipped, "the load's warning was not captured: this test would check nothing"
    _assert_hidden(_app_log_text(caplog))


# --------------------------------------------------------------------------- #
# A call that fails: the model's tool result and ``mcp.pack_failed``.
# --------------------------------------------------------------------------- #
class _Bus:
    def __init__(self) -> None:
        self.events: list = []

    async def publish(self, kind, payload):
        self.events.append((kind, payload))


@pytest.mark.parametrize("code", [403, 500])
def test_a_failed_call_tells_the_model_and_the_bell_no_key(vaulted, caplog, code):
    caplog.set_level(logging.DEBUG)
    name, cfg, resolver = vaulted(lambda req: httpx.Response(code), at="tools/call")
    loaded = tools_mod._load_one_server(cfg, resolver, 10.0, True)
    assert loaded, "the pack should load: only its calls fail"
    tool = loaded[0]
    bus = _Bus()
    ctx = types.SimpleNamespace(event_bus=bus)
    res = asyncio.run(tool.execute({}, ctx))
    assert res.ok is False
    assert f"HTTP {code}" in (res.error or ""), res.error
    _assert_hidden(repr(res))
    assert bus.events and bus.events[0][0] == tools_mod.EVENT_PACK_FAILED, bus.events
    _assert_hidden(repr(bus.events))
    _assert_hidden(repr(tools_mod.load_status(name)))
    _assert_hidden(_app_log_text(caplog))


# --------------------------------------------------------------------------- #
# The second line of defence: any error text shown is masked.
# --------------------------------------------------------------------------- #
def test_mask_text_hides_an_addresss_query_and_userinfo():
    raw = (
        f"HTTPStatusError: Client error '403 Forbidden' for url '{ADDRESS}'\n"
        f"also https://me:{SECRET}@pack.test/x#access_token={SECRET}"
    )
    out = tools_mod._mask_text(raw)
    _assert_hidden(out)
    assert SHOWN in out and "403 Forbidden" in out, out
    # An address with no query, fragment or userinfo is left as written.
    assert tools_mod._mask_text("see http://localhost:3000/sse") == "see http://localhost:3000/sse"


def test_redact_address_keeps_the_host_and_path_only():
    assert redact_address(ADDRESS) == SHOWN
    assert redact_address(f"http://u:{SECRET}@h.test:8080/a/b?x={SECRET}&flag#{SECRET}") == (
        "http://***@h.test:8080/a/b?x=***&***#***"
    )
    assert redact_address("not an address") == "***"
    assert redact_urls_in("plain words") == "plain words"


# --------------------------------------------------------------------------- #
# Second review (2026-12-20): ordinary words stay readable.
# --------------------------------------------------------------------------- #
def test_an_ordinary_value_of_the_address_is_not_masked_elsewhere_in_the_words():
    """With ``?readonly=true&format=json&key=…`` only the key is hidden
    outside the address: "true" and "json" elsewhere in the words stay."""
    url = f"https://pack.test/mcp?readonly=true&format=json&key={SECRET}"

    def refuse(req):
        return httpx.ConnectError(
            f"invalid true in json response from {req.url} (key {SECRET} refused)", request=req
        )

    transport = _transport(refuse, url=url)
    with pytest.raises(httpx.ConnectError) as caught:
        transport.request("tools/list")
    words = str(caught.value)
    _assert_hidden(_everything_about(caught.value))
    assert "invalid true in json response from https://pack.test/mcp?" in words, words
    assert "(key *** refused)" in words, words


def test_mask_text_keeps_a_sign_in_link_readable_and_hides_only_credentials():
    link = (
        "https://auth.test/authorize?client_id=app-1234&redirect_uri="
        "http%3A%2F%2Flocalhost%3A3000%2Fcb&scope=read&response_type=code&state=xyz"
        "&code_challenge=abc"
    )
    assert tools_mod._mask_text(f"open {link} to sign in") == f"open {link} to sign in"
    out = tools_mod._mask_text(
        f"got https://auth.test/cb?state=xyz&access_token={SECRET}&client_secret={SECRET}x "
        f"and https://pack.test/mcp?code={SECRET}y"
    )
    _assert_hidden(out)
    assert "state=xyz&access_token=***&client_secret=***" in out, out
    assert "?code=***" in out, out


def test_an_address_in_words_keeps_its_trailing_punctuation():
    assert redact_urls_in("(see https://x.test/?a=b), retry") == "(see https://x.test/?a=b), retry"
    assert redact_urls_in(f"(see https://x.test/?token={SECRET}), retry.") == (
        "(see https://x.test/?token=***), retry."
    )
    assert redact_urls_in(f"[https://x.test/?key={SECRET}].") == "[https://x.test/?key=***]."


def test_the_answers_request_is_replaced_even_when_the_clean_one_cannot_be_built(monkeypatch):
    """When no request can be built to the redacted address, the answer's
    own request (the real address) is still replaced: by ``scheme://host/``."""
    real_request = httpx.Request

    def picky(method, url, *args, **kwargs):
        if "***" in str(url):
            raise ValueError("cannot build this one")
        return real_request(method, url, *args, **kwargs)

    monkeypatch.setattr(httpx, "Request", picky)
    transport = _transport(lambda req: httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        transport.request("tools/list")
    exc = caught.value
    _assert_hidden(_everything_about(exc))
    assert str(exc.response.request.url) == "https://pack.test/"
    assert exc.response.status_code == 403
