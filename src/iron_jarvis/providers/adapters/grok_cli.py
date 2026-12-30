"""Grok CLI adapter (§5 — CLI-session provider class).

Runs real inference through the Grok CLI's *on-disk session* — no xAI API key.
The bearer token the CLI keeps in ``~/.grok/auth.json`` calls the same proxy the
CLI itself uses (``cli-chat-proxy.grok.com/v1``), so a logged-in Grok CLI
doubles as a routable Iron Jarvis provider.

The wire shape was verified LIVE (2026-07-04) — do not "simplify" it blind:

* Endpoint: ``POST {base_url}/responses`` — the OpenAI **Responses** API shape,
  Server-Sent-Events stream (``stream: true``, ``store: false``).
* Required headers (the proxy 426s "version (none) is outdated" without the
  version one, and stalls without the identifier):
    - ``Authorization: Bearer <session key>``
    - ``x-grok-client-version: <cli version>``
    - ``x-grok-client-identifier: grok-shell``
    - ``User-Agent: grok-shell/<ver> (…)``
    - ``Accept: text/event-stream``
* Message items use a **plain-string** ``content`` (not a parts array).
* The stream ends with a ``response.completed`` event whose ``response.output``
  array carries the assistant ``message`` (``output_text`` parts) + any
  ``function_call`` items + ``usage``.

The credential is read fresh each call from ``cli_detect.grok_session()`` (the
CLI refreshes it in place). An expired session raises a clear, catchable error.
The async HTTP client is injectable so tests stay offline.

IRON-PROXY ACCOUNTS (v1.301.0, ``iron_proxy/accounts.py``): when Iron-Proxy is on
and has a Grok CLI account, each call reads the session from THAT account's
``GROK_HOME`` (never the process environment, which other calls share),
reports a limit/sign-in refusal (Iron-Proxy parks the account) or a success,
and retries with the next Grok account only while nothing has streamed. Off,
not running, or no account: exactly as before.

THE OUTPUT BUDGET IS THE GROK CLI'S OWN (v1.424.0, audit D7). Every request
used to carry a fixed ``max_output_tokens: 4096`` — a long answer, or a large
file written through a tool, stopped there. MEASURED with grok 1.0.70 in a
scratch ``GROK_HOME`` against a stand-in Responses server (no model call; the
request bodies are in ``tests/fixtures/grok_cli_requests_v14240.json``): the
CLI sends ``max_output_tokens`` ONLY when the user's config sets
``max_completion_tokens`` (``[model."<id>"]``, the server's model list, else
``[models]`` — its docs, ``05-configuration.md`` / ``11-custom-models.md``);
its built-in models leave it unset (``models_cache.json``:
``max_completion_tokens: null``), so their requests carry NO cap and xAI's
own limit applies. :func:`output_cap` reads the same settings from the same
home (an Iron-Proxy account's own ``GROK_HOME`` for a leased call) and the
request carries a cap only when one is set there.

A REPLY CUT AT THE LIMIT SAYS SO (v1.424.0): the Responses stream of an
answer that ran out of output tokens ends with ``response.incomplete``
(``incomplete_details.reason: max_output_tokens``) — the 1.0.70 program knows
that event and a ``max_output_tokens`` stop class — and it used to raise
"stream ended without response.completed". It is now an answer with
``finish_reason="max_tokens"`` (the chat offers Continue, v1.323.0), and a
tool call whose arguments never closed is reported by name in ``cut_calls``
and NEVER run (the lanes' cut-off recovery, v1.387.0) — the same reading as
the ChatGPT backend's (``openai._incomplete_for_tokens``).

AN EXPIRED KEY IS RENEWED, NOT REFUSED (v1.703.0, a USER BUG). The key in
``auth.json`` lasts six hours; the Grok program renews it whenever it starts,
and Iron Jarvis only read the file — so a Grok account nobody had opened in
the Grok program for six hours was "not logged in", and Iron-Proxy was told
so and marked it for a sign-in it never needed. An expired key with a renewal
token beside it now gets ONE bounded run of the Grok program in that home
(``providers/grok_renew.renew``) and the file is read again; only a key that
is still expired is a sign-in. THE MODEL WHEN NONE WAS CHOSEN is Grok's own
(``cli_detect.grok_default_model``: its config's default, else the first it
lists) — the fixed ``grok-build`` was retired by xAI; and a 404 "does not
exist" names the model and the ones Grok lists (:func:`_model_gone_error`).

A WHOLE REPLY'S ARGUMENTS GO THROUGH THE ONE RECOVERY LADDER (v1.424.0
review): a tool call's arguments are read by ``core/jsonish.loads_object`` and
peeled of the ``{"arguments": "<json>"}`` envelope (:func:`_call_arguments`),
as the OpenAI adapter reads them. Arguments nothing can read used to become
``{}`` — a call with invented empty arguments that a tool whose every
argument is optional would simply run. Such a reply now ends in one plain
sentence ("…whose details could not be read, so nothing was run") and runs
NOTHING (:func:`_unreadable_call_error`).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ..cli_detect import (
    GROK_PROXY_BASE,
    grok_default_model,
    grok_home,
    grok_session,
    grok_session_expired,
)
from .base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ToolCall,
    complete_arguments,
    provider_error_from_response,
)


#: C18-B8 (P1): Hard cap on accumulated SSE bytes in ``_stream_sse``.
_MAX_SSE_BYTES = 16 * 1024 * 1024
_GROK_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.internal",
        "instance-data",
        "instance-data.ec2.internal",
        "ipv6-literal.net",
    }
)
_GROK_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".lan",
    ".internal",
    ".home.arpa",
    ".ts.net",
    ".ipv6-literal.net",
    ".metadata.google.internal",
    ".metadata.goog",
    ".metadata.azure.internal",
)
_GROK_CGNAT_V4 = ipaddress.IPv4Network("100.64.0.0/10")
_GROK_THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")
_GROK_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
_GROK_AWS_IMDS_V6 = ipaddress.IPv6Address("fd00:ec2::254")
_GROK_IPV4_COMPAT_V6 = ipaddress.IPv6Network("::/96")
_GROK_SIIT_V6 = ipaddress.IPv6Network("::ffff:0:0:0/96")
_GROK_NAT64_V6 = ipaddress.IPv6Network("64:ff9b::/96")
_GROK_NAT64_LOCAL_V6 = ipaddress.IPv6Network("64:ff9b:1::/48")


def _grok_is_noncanonical_ipv4(host: str) -> bool:
    if not host or ":" in host:
        return False
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for p in parts:
        if not p:
            return False
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", p) or p.isdigit():
            continue
        return False
    if len(parts) != 4:
        return True
    return any(
        p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0"))
        for p in parts
    )


def _grok_is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _GROK_IPV4_COMPAT_V6 and ip != ipaddress.IPv6Address("::"))
            or ip in _GROK_SIIT_V6
            or ip in _GROK_NAT64_V6
            or ip in _GROK_NAT64_LOCAL_V6
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for cand in candidates:
        if (
            cand.is_private
            or cand.is_loopback
            or cand.is_link_local
            or cand.is_multicast
            or cand.is_reserved
            or cand.is_unspecified
            or cand == _GROK_AWS_IMDS_V6
            or cand == _GROK_ALIBABA_IMDS_V4
            or (
                isinstance(cand, ipaddress.IPv4Address)
                and (cand in _GROK_CGNAT_V4 or cand in _GROK_THIS_NET_V4)
            )
        ):
            return True
    return False


def _grok_dns_guard_active() -> bool:
    import socket

    fn = socket.getaddrinfo
    mod = str(getattr(fn, "__module__", "") or "")
    name = str(getattr(fn, "__name__", "") or "")
    return (
        mod.endswith(".no_network")
        or mod == "no_network"
        or (name == "loopback_only" and (mod.startswith("tests.") or mod.startswith("test_")))
    )


def _grok_dns_is_custom_stub() -> bool:
    import socket

    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod not in ("socket", "_socket") and not _grok_dns_guard_active()


def _grok_should_resolve_dns(owns_http: bool) -> bool:
    """Resolve DNS in production and whenever a test monkeypatches
    ``socket.getaddrinfo``, while avoiding live network DNS lookups during
    offline tests with injected ``http`` doubles, patched ``core.http.async_client``,
    or pytest's ``no_network`` guard (C21-B15)."""
    from ...core import http as _core_http

    if _grok_dns_is_custom_stub():
        return True
    if not owns_http or _grok_dns_guard_active():
        return False
    import httpx

    if not str(getattr(httpx.AsyncClient, "__module__", "") or "").startswith("httpx"):
        return False
    ac_mod = str(getattr(_core_http.async_client, "__module__", "") or "")
    if not (ac_mod.endswith(".http") or ac_mod == "http"):
        return False
    return True


def _validate_grok_base_url(base_url: Any, *, resolve_dns: bool = True) -> str:
    """Validate Grok CLI session ``base_url`` before sending Bearer tokens
    (C18-B8, C21-B15).

    Requires ``https://``, rejects control chars/whitespace/backslashes,
    URL credentials, query/fragment, IMDS/link-local/private/loopback/internal
    targets, non-canonical IPv4 spellings, and (when *resolve_dns* is True)
    DNS-rebound or unresolvable hostnames. Never echoes the URL or resolved
    IPs in errors.
    """
    raw = str(base_url or "").strip()
    if (
        not raw
        or "\\" in raw
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw)
    ):
        raise ProviderError(
            "grok-cli: refusing invalid or unsafe session base_url",
            transient=False,
        )
    try:
        parts = urlsplit(raw)
        has_name = parts.username is not None or parts.password is not None
        port = parts.port
        host = (parts.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        raise ProviderError(
            "grok-cli: refusing invalid or unsafe session base_url",
            transient=False,
        ) from None
    if (
        parts.scheme.lower() != "https"
        or not host
        or has_name
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
        or "?" in raw
        or "#" in raw
    ):
        raise ProviderError(
            "grok-cli: refusing invalid or unsafe session base_url",
            transient=False,
        )
    if (
        host in _GROK_BLOCKED_HOSTS
        or host.endswith(_GROK_BLOCKED_SUFFIXES)
        or _grok_is_noncanonical_ipv4(host)
    ):
        raise ProviderError(
            "grok-cli: refusing invalid or unsafe session base_url",
            transient=False,
        )
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        ip = None
    if ip is not None:
        if _grok_is_blocked_ip(ip):
            raise ProviderError(
                "grok-cli: refusing invalid or unsafe session base_url",
                transient=False,
            )
    elif "." not in host:
        # Reject single-label LAN/internal hostnames for cloud Grok Bearer auth.
        raise ProviderError(
            "grok-cli: refusing invalid or unsafe session base_url",
            transient=False,
        )
    elif resolve_dns and not _grok_dns_guard_active():
        import socket

        try:
            infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        except OSError:
            raise ProviderError(
                "grok-cli: refusing invalid or unsafe session base_url",
                transient=False,
            ) from None
        if not infos:
            raise ProviderError(
                "grok-cli: refusing invalid or unsafe session base_url",
                transient=False,
            )
        for info in infos:
            raw_ip = str(info[4][0]).split("%", 1)[0]
            try:
                resolved = ipaddress.ip_address(raw_ip)
            except ValueError:
                raise ProviderError(
                    "grok-cli: refusing invalid or unsafe session base_url",
                    transient=False,
                ) from None
            if _grok_is_blocked_ip(resolved):
                raise ProviderError(
                    "grok-cli: refusing invalid or unsafe session base_url",
                    transient=False,
                )
    return raw.rstrip("/")


def _positive(value: Any) -> int | None:
    """A positive whole number of tokens, else None (a bool is not one)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _read_toml(path: Path) -> dict[str, Any]:
    """A TOML file as a dict, ``{}`` on any problem (missing, locked, broken)."""
    try:
        import tomllib

        if not path.is_file() or path.stat().st_size > 2_000_000:
            return {}
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — a broken config never breaks a reply
        return {}


def output_cap(model: str, home: str | Path | None = None) -> int | None:
    """BLOCKING (two small file reads; never raises): the ``max_output_tokens``
    the Grok CLI itself would send for ``model`` from the Grok home ``home``
    (default: ``cli_detect.grok_home()``), or None — send none, as the CLI
    does for its built-in models. In the CLI's own order: the user's
    ``[model."<id>"] max_completion_tokens`` (matched by its key or its
    ``model``), the server's model list (``models_cache.json``), then the
    user's ``[models] max_completion_tokens``."""
    try:
        root = Path(home) if home else grok_home()
        cfg = _read_toml(root / "config.toml")
        mine = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
        for key, spec in mine.items():
            if isinstance(spec, dict) and (key == model or spec.get("model") == model):
                cap = _positive(spec.get("max_completion_tokens"))
                if cap:
                    return cap
        from ..cli_detect import _read_json

        cache = _read_json(root / "models_cache.json")
        models = cache.get("models") if isinstance(cache, dict) else None
        for key, entry in (models if isinstance(models, dict) else {}).items():
            info = entry.get("info") if isinstance(entry, dict) else None
            if isinstance(info, dict) and model in (key, info.get("id"), info.get("model")):
                cap = _positive(info.get("max_completion_tokens"))
                if cap:
                    return cap
        every = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
        return _positive(every.get("max_completion_tokens"))
    except Exception:  # noqa: BLE001
        return None


def _call_arguments(raw: Any) -> dict[str, Any] | None:
    """A WHOLE reply's tool-call arguments through the ONE recovery ladder
    (``core/jsonish.loads_object``: fences, prose around the object, trailing
    commas, single quotes — v1.225.0) and the ``{"arguments": "<json>"}``
    envelope peel (v1.228.0), as the OpenAI adapter reads them. ``{}`` for a
    call that sent no arguments at all; None when nothing readable is there
    (v1.424.0 review). Never raises."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        args: Any = raw
    elif not isinstance(raw, str):
        return None
    elif not raw.strip():
        return {}
    else:
        try:
            args = json.loads(raw)
        except ValueError:
            args = None
        if not isinstance(args, dict):
            from ...core.jsonish import loads_object

            args = loads_object(raw)
    if not isinstance(args, dict):
        return None
    from ...core.jsonish import unwrap_arguments

    args = unwrap_arguments(args)
    return args if isinstance(args, dict) else None


def _unreadable_call_error() -> ProviderError:
    """The refusal for a whole reply holding a tool call whose arguments
    could not be read (v1.424.0 review): nothing was run, said in plain words
    (``plain_words``), and never moved to another model (``no_failover`` —
    the owner's decision D1; it is not Grok being down)."""
    err = ProviderError(
        "grok-cli: Grok wrote a tool call whose details could not be read, "
        "so nothing was run.",
        transient=False,
    )
    err.plain_words = True  # type: ignore[attr-defined]
    err.no_failover = True  # type: ignore[attr-defined]
    err.failed_provider = "grok-cli"  # type: ignore[attr-defined]
    return err


def _cut_for_tokens(response: Any) -> bool:
    """True when a Responses ``response`` object stopped because it ran out of
    OUTPUT tokens (v1.424.0; ``openai._incomplete_for_tokens``' reading)."""
    if not isinstance(response, dict) or response.get("status") != "incomplete":
        return False
    details = response.get("incomplete_details") or {}
    return isinstance(details, dict) and details.get("reason") == "max_output_tokens"


class GrokCliAdapter(LLMAdapter):
    provider = "grok-cli"

    def capabilities(self) -> dict[str, Any]:
        # The Grok CLI proxy speaks the Responses API with function tools, so it
        # CAN drive the agent tool loop — but it carries no inline image path,
        # so vision is off (the router prefers an API adapter when images are
        # present).
        return {"provider": self.provider, "model": self.model, "tool_use": True, "vision": False}

    def __init__(
        self,
        model: str | None = None,
        *,
        session_provider: Callable[[], dict[str, Any] | None] | None = None,
        http: Any = None,
        max_tokens: int | None = None,
        base_url: str | None = None,
    ) -> None:
        #: v1.703.0: no model chosen = Grok's own default (its config, else the
        #: first model it lists), never a fixed name xAI can retire.
        self.model = model or grok_default_model()
        #: How the current session (token/base_url/version/expiry) is resolved.
        #: Defaults to reading ``~/.grok`` fresh; injectable for tests.
        self._session_provider = session_provider or grok_session
        self._http = http
        #: v1.424.0 (D7): None = the Grok CLI's own rule (:func:`output_cap`:
        #: the user's Grok config, else no cap at all); a number a caller
        #: passes is sent as it is. It used to be a fixed 4,096.
        self.max_tokens = max_tokens
        self._base_url = (base_url or GROK_PROXY_BASE).rstrip("/")

    def _cap_for(self, lease: Any) -> int | None:
        """BLOCKING: the ``max_output_tokens`` for one call, or None to send
        none — the caller's number, else the Grok CLI's own rule read from the
        call's Grok home (an Iron-Proxy account's, when leased)."""
        if self.max_tokens is not None:
            return _positive(self.max_tokens)
        home = getattr(lease, "home", None) if lease is not None else None
        return output_cap(self.model, home or None)

    def _body(self, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]],
              cap: int | None) -> dict[str, Any]:
        """The Responses request both paths send (``max_output_tokens`` only
        when there is a cap, as the Grok CLI does)."""
        body: dict[str, Any] = {
            "model": self.model,
            "input": self._to_input(system, messages),
            "store": False,  # the proxy keeps no server-side state
            "stream": True,  # the endpoint is SSE-only
        }
        if cap:
            body["max_output_tokens"] = cap
        if tools:
            body["tools"] = self._to_tools(tools)
            body["tool_choice"] = "auto"
        return body

    @staticmethod
    def _stamp_cap(response: LLMResponse, cap: int | None) -> LLMResponse:
        """A capped reply carries its cap (``extra["max_tokens"]``), so a
        cut-off note can name the limit (``reply_budget.cut_off_note``)."""
        if cap:
            response.extra["max_tokens"] = cap
        return response

    # -- transport ----------------------------------------------------------
    def _client(self) -> Any:
        return self._loop_http_client(timeout=30.0, follow_redirects=False)

    # -- request shaping (Responses API, string content) --------------------
    @staticmethod
    def _to_input(system: str, messages: list[LLMMessage]) -> list[dict[str, Any]]:
        """Map the history to Responses ``input`` items with string content.

        Tool results become ``function_call_output`` items; an assistant turn
        that called tools is replayed as its ``function_call`` items (the proxy
        is stateless with ``store: false`` — the full exchange is re-sent each
        step).
        """
        items: list[dict[str, Any]] = []
        if system:
            items.append({"type": "message", "role": "system", "content": system})
        for m in messages:
            if m.role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": m.tool_call_id,
                        "output": m.content,
                    }
                )
            elif m.role == "assistant" and m.tool_calls:
                if m.content:
                    items.append(
                        {"type": "message", "role": "assistant", "content": m.content}
                    )
                for tc in m.tool_calls:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": tc.id,
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        }
                    )
            else:
                items.append(
                    {"type": "message", "role": m.role, "content": m.content}
                )
        return items

    @staticmethod
    def _to_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Responses API uses a FLAT function-tool shape (no nested "function")."""
        return [
            {
                "type": "function",
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {}),
            }
            for t in tools
        ]

    # -- response parsing (SSE) ---------------------------------------------
    @staticmethod
    def _parse_sse(raw: str) -> LLMResponse:
        """Collect the final answer from the ``response.completed`` SSE event.

        That single event's ``response.output`` is the fully-accumulated result
        — equivalent to summing every delta.
        """
        from .openai import _content_refusal, _responses_sse_error

        completed: dict[str, Any] | None = None
        failed_error: ProviderError | None = None
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "response.completed":
                completed = event.get("response") or {}
            elif etype == "response.failed":
                resp_obj = event.get("response") or {}
                err_obj = (
                    resp_obj.get("error")
                    if isinstance(resp_obj, dict) and resp_obj.get("error") is not None
                    else event.get("error") or event
                )
                failed_error = _responses_sse_error("grok-cli", err_obj)
            elif etype == "error":
                failed_error = _responses_sse_error("grok-cli", event.get("error") or event)
            elif etype == "response.incomplete" and _cut_for_tokens(event.get("response")):
                # v1.424.0 (D7): an answer that ran out of output tokens ends
                # here, not in `.completed` — a (cut) answer, said as
                # `max_tokens` below. Any OTHER incomplete reason still ends
                # in the honest "ended without" error.
                completed = event.get("response") or {}
        if completed is None and failed_error is not None:
            raise failed_error
        if completed is None:
            from ...detections.redact import mask as _redact_mask

            raise RuntimeError(
                "grok-cli: stream ended without response.completed: "
                + str(_redact_mask(raw[:300]))
            )
        cut = _cut_for_tokens(completed)
        text_parts: list[str] = []
        refusal_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        #: v1.424.0 (D7) + C13-B8: unfinished/cut calls — never run.
        cut_calls: list[str] = []
        #: v1.424.0 review: calls in a WHOLE reply whose arguments could not
        #: be read at all — never run, said in words below.
        unreadable: list[str] = []
        for item in completed.get("output") or []:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "message":
                for part in item.get("content") or []:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype == "output_text":
                        text_parts.append(part.get("text") or "")
                    elif ptype == "refusal":
                        r_txt = part.get("refusal")
                        if not isinstance(r_txt, str):
                            r_txt = part.get("text") if isinstance(part.get("text"), str) else ""
                        if r_txt.strip():
                            refusal_parts.append(r_txt)
            elif kind == "function_call":
                args_str = item.get("arguments") or ""
                status = str(item.get("status") or "").strip().lower()
                # C13-B8: divert incomplete/in_progress/failed function_call items
                # into cut_calls even on response.completed (never execute them).
                if status in ("incomplete", "in_progress", "failed") or (
                    cut
                    and complete_arguments(args_str) is None
                    and not (status == "completed" and not str(args_str).strip())
                ):
                    # Half-written arguments: a half-parsed write_file would
                    # write half a file. Named, so the lanes continue the turn.
                    cut_calls.append(str(item.get("name") or ""))
                    continue
                args = _call_arguments(args_str)
                if args is None:
                    # v1.424.0 review: arguments no rung of the recovery
                    # ladder can read. They used to become ``{}`` — a call
                    # with INVENTED empty arguments (a tool whose every
                    # argument is optional would just run). Never run.
                    unreadable.append(str(item.get("name") or ""))
                    continue
                tool_calls.append(
                    ToolCall(
                        id=item.get("call_id") or item.get("id") or "",
                        name=item.get("name", ""),
                        arguments=args,
                    )
                )
        if unreadable:
            raise _unreadable_call_error()
        details = completed.get("incomplete_details")
        inc_reason = details.get("reason") if isinstance(details, dict) else None
        refused = _content_refusal(
            finish=completed.get("finish_reason"),
            refusal="\n".join(refusal_parts),
            text="".join(text_parts),
            calls=bool(tool_calls or cut_calls),
            incomplete_reason=inc_reason,
        )
        if refused is not None:
            raise refused

        def _safe_int(val: Any) -> int:
            if isinstance(val, bool) or val is None:
                return 0
            try:
                return max(0, int(val))
            except (TypeError, ValueError, OverflowError):
                return 0

        usage = completed.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        if cut or cut_calls:
            finish = "max_tokens"
        elif tool_calls:
            finish = "tool_use"
        else:
            finish = "stop"
        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage={
                "input_tokens": _safe_int(usage.get("input_tokens")),
                "output_tokens": _safe_int(usage.get("output_tokens")),
            },
            cut_calls=cut_calls,
        )

    # -- the interface ------------------------------------------------------
    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; IGNORED — subscription CLI backend, not
        # part of the openai-compat guided-decoding family this wave.
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        from ...iron_proxy import accounts

        # v1.301.0: the Iron-Proxy account to run as (None = the default
        # session, exactly as before). Blocking HTTP: off the loop.
        lease = await asyncio.to_thread(accounts.lease, self.provider)
        if lease is None:
            return await self._complete_once(system, messages, tools, None)
        tried: list[str] = []
        while True:
            started = time.monotonic()
            try:
                resp = await self._complete_once(system, messages, tools, lease)
            except Exception as exc:  # noqa: BLE001 — re-raised unless a retry is due
                lease = await accounts.retry_lease(lease, exc, _account_signal(exc), tried)
                continue
            await accounts.report_success_async(
                lease, resp.usage, int((time.monotonic() - started) * 1000), self.model
            )
            return resp

    async def _session(self, lease: Any) -> dict[str, Any] | None:
        """The session to call with: the default provider's, or — for an
        Iron-Proxy account — the one in THAT account's home (off the loop)."""
        if lease is None:
            return await asyncio.to_thread(self._session_provider)
        return await asyncio.to_thread(account_session, lease.home)

    async def _live_session(self, lease: Any) -> dict[str, Any] | None:
        """:meth:`_session`, with a key that only EXPIRED renewed first
        (v1.703.0): one bounded run of the Grok program in the call's home
        (``grok_renew.renew``, off the loop), then the file is read again. A
        session a caller injected is left as it is."""
        session = await self._session(lease)
        if not session or not session.get("token") or not grok_session_expired(session):
            return session
        if lease is None and self._session_provider is not grok_session:
            return session
        from .. import grok_renew

        home = (getattr(lease, "home", None) or None) if lease is not None else None
        if await asyncio.to_thread(grok_renew.renew, home):
            session = await self._session(lease)
        return session

    async def _complete_once(
        self,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        lease: Any,
    ) -> LLMResponse:
        # Resolve the session off the loop (a small file read, but keep the
        # contract identical to token-refreshing adapters).
        session = await self._live_session(lease)
        if lease is not None and (not session or not session.get("token") or grok_session_expired(session)):
            raise _account_not_signed_in(lease)
        if not session or not session.get("token"):
            # v1.420.0 (C6.8): the one Sign in press, never a terminal recipe.
            raise RuntimeError(f"grok-cli: {_sign_in_fix()}")
        if grok_session_expired(session):
            raise RuntimeError(f"grok-cli: {_sign_in_fix()} (its sign-in expired)")
        token = session["token"]
        version = session.get("version") or "0.2.82"
        base_url = await asyncio.to_thread(
            _validate_grok_base_url,
            session.get("base_url") or self._base_url,
            resolve_dns=_grok_should_resolve_dns(self._http is None),
        )

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "x-grok-client-version": str(version),
            "x-grok-client-identifier": "grok-shell",
            "x-grok-model-override": self.model,
            "User-Agent": f"grok-shell/{version} (windows; x86_64)",
            "Accept": "text/event-stream",
        }
        # v1.424.0 (D7): the Grok CLI's own output cap (a config read: off the loop).
        cap = await asyncio.to_thread(self._cap_for, lease)
        body = self._body(system, messages, tools, cap)

        resp = await self._client().post(
            f"{base_url}/responses", headers=headers, json=body
        )
        # Fail LOUDLY on an HTTP error — a 426 (client too old), 401 (bad
        # token) or 5xx must raise so the router fails over, never a blank reply.
        status = getattr(resp, "status_code", 200)
        if status >= 400:
            detail = _error_detail(resp)
            if status == 426:
                detail = (
                    f"{detail} (Iron Jarvis sent x-grok-client-version="
                    f"{version}; run `grok update` if the proxy rejects it)"
                )
            if _model_gone(status, detail):
                raise await asyncio.to_thread(_model_gone_error, self.model, lease)
            # Typed error so the router classifies transient (429/5xx) vs
            # permanent (401/426) by status and honours any Retry-After.
            raise _with_signal(provider_error_from_response("grok-cli", resp, detail), resp, detail)
        return self._stamp_cap(self._parse_sse(getattr(resp, "text", "") or ""), cap)

    # -- streaming (FX-01) --------------------------------------------------
    async def stream(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted-ignored, as in complete().
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Real token stream over the Responses SSE endpoint (FX-01).

        Emits ``{"type":"text","text": <delta>}`` for each
        ``response.output_text.delta`` event as it arrives.
        ``response.function_call_arguments.delta`` events are tool-argument
        fragments — they are re-aggregated by the terminal ``response.completed``
        event, so they ride inside the final response rather than as text frames.
        The closing ``{"type":"final","response": LLMResponse}`` is built by the
        SAME :meth:`_parse_sse` that :meth:`complete` uses, so it is identical.

        Degrades to the base (non-streaming) stream ONLY when the injected
        offline transport lacks a streaming surface (``AttributeError`` /
        ``NotImplementedError``) or when an HTTP 200 SSE response arrives with
        an empty body (matching ``GoogleAdapter.stream()``). All HTTP, timeout,
        and ``ProviderError`` failures re-raise honestly without replaying
        ``/responses``. A failure MID-stream also re-raises honestly rather
        than re-running and double-emitting.

        With an Iron-Proxy account (v1.301.0) a limit/sign-in refusal before the
        first frame is reported and the next Grok account streams instead.
        """
        from ...iron_proxy import accounts

        lease = await asyncio.to_thread(accounts.lease, self.provider)
        tried: list[str] = []
        while True:
            started = False
            t0 = time.monotonic()
            try:
                async for frame in self._stream_sse(
                    system=system, messages=messages, tools=tools, lease=lease
                ):
                    started = True
                    if frame.get("type") == "final" and lease is not None:
                        await accounts.report_success_async(
                            lease, frame["response"].usage,
                            int((time.monotonic() - t0) * 1000), self.model,
                        )
                    yield frame
                return
            except Exception as exc:  # noqa: BLE001 — degrade only for stub transports or empty 200 SSE
                if started:
                    if lease is not None:
                        # Text already streamed: report the limit, raise as before.
                        await accounts.retry_lease(
                            lease, exc, _account_signal(exc), tried, retry_ok=False
                        )
                    raise
                if lease is not None and _account_signal(exc) is not None:
                    lease = await accounts.retry_lease(lease, exc, _account_signal(exc), tried)
                    continue
                is_stub = isinstance(exc, (AttributeError, NotImplementedError))
                is_empty_sse = isinstance(exc, _EmptySseResponse)
                if not (is_stub or is_empty_sse):
                    raise
            break
        async for frame in super().stream(
            system=system, messages=messages, tools=tools
        ):
            yield frame

    async def _stream_sse(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        lease: Any = None,
    ) -> AsyncIterator[dict[str, Any]]:
        session = await self._live_session(lease)
        if lease is not None and (not session or not session.get("token") or grok_session_expired(session)):
            raise _account_not_signed_in(lease)
        if not session or not session.get("token"):
            # v1.420.0 (C6.8): the one Sign in press, never a terminal recipe.
            raise RuntimeError(f"grok-cli: {_sign_in_fix()}")
        if grok_session_expired(session):
            raise RuntimeError(f"grok-cli: {_sign_in_fix()} (its sign-in expired)")
        token = session["token"]
        version = session.get("version") or "0.2.82"
        base_url = await asyncio.to_thread(
            _validate_grok_base_url,
            session.get("base_url") or self._base_url,
            resolve_dns=_grok_should_resolve_dns(self._http is None),
        )

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "x-grok-client-version": str(version),
            "x-grok-client-identifier": "grok-shell",
            "x-grok-model-override": self.model,
            "User-Agent": f"grok-shell/{version} (windows; x86_64)",
            "Accept": "text/event-stream",
        }
        cap = await asyncio.to_thread(self._cap_for, lease)  # v1.424.0 (D7)
        body = self._body(system, messages, tools, cap)

        raw_lines: list[str] = []
        raw_bytes = 0
        async with self._client().stream(
            "POST", f"{base_url}/responses", headers=headers, json=body
        ) as resp:
            status = getattr(resp, "status_code", 200)
            if status >= 400:
                # Drain a bounded prefix of the streamed error body (C22-B13)
                # so .json()/.text is populated without OOM risk, then raise a
                # typed error honestly (never replayed via complete()).
                from .openai import _read_bounded_error_body

                try:
                    await _read_bounded_error_body(resp)
                except Exception:  # noqa: BLE001
                    pass
                detail = _error_detail(resp)
                if status == 426:
                    detail = (
                        f"{detail} (Iron Jarvis sent x-grok-client-version="
                        f"{version}; run `grok update` if the proxy rejects it)"
                    )
                if _model_gone(status, detail):
                    raise await asyncio.to_thread(_model_gone_error, self.model, lease)
                raise _with_signal(
                    provider_error_from_response("grok-cli", resp, detail), resp, detail
                )

            async for line in resp.aiter_lines():
                raw_bytes += len(line.encode("utf-8", "replace")) + 1
                if raw_bytes > _MAX_SSE_BYTES:
                    raise ProviderError(
                        "grok-cli: SSE response exceeded size limit",
                        transient=False,
                    )
                raw_lines.append(line)
                stripped = line.strip()
                if not stripped.startswith("data:"):
                    continue
                payload = stripped[len("data:") :].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "response.output_text.delta":
                    delta = event.get("delta") or ""
                    if delta:
                        yield {"type": "text", "text": delta}
                # response.function_call_arguments.delta carries tool-arg
                # fragments; they are re-aggregated by response.completed below.

        if not any(ln.strip() for ln in raw_lines):
            raise _EmptySseResponse("grok-cli: empty 200 SSE response", status_code=200, transient=True)

        # Build the final aggregate with the SAME parser complete() uses, so the
        # response is byte-identical (raises if the stream lacked completed).
        final = self._stamp_cap(self._parse_sse("\n".join(raw_lines)), cap)
        yield {"type": "final", "response": final}


class _EmptySseResponse(ProviderError):
    """Internal sentinel for an HTTP 200 SSE response with an empty body,
    eligible for a single fallback to :meth:`GrokCliAdapter.complete`."""


# --------------------------------------------------------------------------- #
# Iron-Proxy accounts (v1.301.0)
# --------------------------------------------------------------------------- #
#: Statuses that may mean "this ACCOUNT is limited / signed out" — handed to
#: Iron-Proxy, whose own classifier decides. Never a 5xx/529 (an overload is
#: the provider's) and never a 403 (it may be a model/plan refusal, which is
#: not one account's limit and must keep its failover).
_LIMIT_STATUSES = (401, 429)

#: The response headers handed to Iron-Proxy (its xAI reset readers) — an
#: allow-list: never Authorization, cookies or anything else.
_EXPOSED_HEADERS = ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens")


def _model_gone(status: Any, detail: str) -> bool:
    """True for xAI's answer to a model name it does not serve (v1.703.0;
    read LIVE: ``404`` "The model grok-build does not exist or your team …
    does not have access to it")."""
    return status == 404 and "does not exist" in (detail or "").lower()


def _model_gone_error(model: str, lease: Any) -> ProviderError:
    """BLOCKING (one small file read): the one plain sentence for a model
    Grok does not serve on this account — the name asked for and the ones
    Grok lists in the call's home. ``plain_words``, so it is shown as it is
    (never "answered with an error"); nothing of xAI's own text (it carries
    the account's team id) is repeated."""
    from .. import cli_detect

    names: list[str] = []
    try:
        home = (getattr(lease, "home", None) or None) if lease is not None else None
        root = Path(home) if home else grok_home()
        names = [m for m in cli_detect._grok_listed_models(root) if m != model][:6]
    except Exception:  # noqa: BLE001 — the sentence still stands without the list
        names = []
    words = f'grok-cli: Grok does not offer the model "{model}" on this account.'
    if names:
        words += " Pick another Grok model for this session: " + ", ".join(names) + "."
    else:
        words += " Pick another Grok model for this session."
    err = ProviderError(words, status_code=404, transient=False)
    err.plain_words = True  # type: ignore[attr-defined]
    err.failed_provider = "grok-cli"  # type: ignore[attr-defined]
    return err


def _sign_in_fix() -> str:
    """Grok's sign-in remedy (v1.420.0, C6.8): the ONE sentence that names
    the Sign in press (``cli_auth.SIGN_IN_FIX``) — recognised by
    ``failure_words`` as a sign-in refusal, so the chat says "Grok CLI isn't
    signed in" with the press, never a terminal recipe."""
    from ..cli_auth import SIGN_IN_FIX

    return SIGN_IN_FIX["grok"]


def _with_signal(exc: Exception, resp: Any, detail: str) -> Exception:
    """Attach what Iron-Proxy's detector reads (status, allow-listed headers,
    the proxy's words) to an HTTP error — read only when the call ran as an
    Iron-Proxy account. Never raises."""
    try:
        status = getattr(resp, "status_code", None)
        headers: dict[str, str] = {}
        raw = getattr(resp, "headers", None)
        if raw is not None:
            for name in _EXPOSED_HEADERS:
                value = raw.get(name)
                if value:
                    headers[name] = str(value)[:200]
        exc.account_signal = {"status": status, "headers": headers, "text": (detail or "")[:4000]}  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    return exc


def _account_signal(exc: BaseException) -> dict[str, Any] | None:
    """The report for a failed attempt, or None when it is not a limit/auth signal."""
    signal = getattr(exc, "account_signal", None)
    if not isinstance(signal, dict):
        return None
    status = signal.get("status")
    if "status" in signal and status not in _LIMIT_STATUSES:
        return None
    return signal


class _AccountNotSignedIn(RuntimeError):
    pass


def _account_not_signed_in(lease: Any) -> Exception:
    """An Iron-Proxy account whose home holds no live session: reported as
    'not logged in' so Iron-Proxy marks THAT account for sign-in."""
    exc = _AccountNotSignedIn(
        f'grok-cli: the Grok account "{lease.title}" in Iron-Proxy is not logged in '
        "— sign it in on the Connections page (Iron-Proxy card)."
    )
    exc.account_signal = {"text": "not logged in: no Grok session in this account's home"}  # type: ignore[attr-defined]
    return exc


def account_session(home: str) -> dict[str, Any] | None:
    """The Grok session stored in ``home`` (an Iron-Proxy account's
    ``GROK_HOME``) — the same reading :func:`cli_detect.grok_session` does for
    the default home, without touching the process environment. Never raises."""
    from .. import cli_detect

    try:
        root = Path(home)
        entry = cli_detect._grok_session_entry(cli_detect._read_json(root / "auth.json"))
        if entry is None or not str(entry.get("key") or ""):
            return None
        version = cli_detect.GROK_MIN_VERSION
        ver = cli_detect._read_json(root / "version.json")
        if isinstance(ver, dict) and ver.get("version"):
            version = str(ver["version"])
        else:
            # The installed CLI's version (the default home's), else the floor.
            version = cli_detect._grok_client_version()
        return {
            "token": str(entry["key"]),
            "base_url": GROK_PROXY_BASE,
            "expires_at": entry.get("expires_at"),
            "version": version,
            "email": entry.get("email"),
        }
    except Exception:  # noqa: BLE001
        return None


def _error_detail(resp: Any) -> str:
    """Best-effort human-readable message from an HTTP error response body."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)[:300]
            return str(err or data)[:300]
        return str(data)[:300]
    except Exception:  # noqa: BLE001
        return (getattr(resp, "text", "") or "")[:300]
