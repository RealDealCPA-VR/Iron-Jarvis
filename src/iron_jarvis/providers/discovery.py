"""LIVE model discovery — the picker shows what providers actually serve.

The curated catalog (agents/dynamic.KNOWN_MODELS) is the offline baseline, but
it goes stale (new models missing, retired ids lingering). This module queries
each CONNECTED provider's real model list — Anthropic ``/v1/models``, OpenAI
``/v1/models`` (API-key accounts), Ollama ``/api/tags`` — merges it with the
curated set, and caches the result briefly. Failures degrade to the curated
list; discovery must never break the picker.
"""

from __future__ import annotations

import contextvars
import ipaddress
import json
import logging
import math
import re
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import httpx

log = logging.getLogger(__name__)

_CACHE_TTL = 600.0  # 10 min — model lists move slowly; pickers load often
#: A fetch that learned NOTHING (failed, no key, an empty listing) is asked
#: again after this (v1.332.0). It used to be remembered for the full 10
#: minutes, so a server started a moment after the first picker load stayed
#: invisible for ten minutes.
_NEGATIVE_TTL = 60.0
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
#: Cached context-window hints harvested from ``/v1/models`` listings:
#: ``(normalized_root, model_id) -> positive_window_tokens``. Bounded and
#: cleared alongside ``_cache``.
_window_hints: dict[tuple[str, str], int] = {}
#: Provider-to-root ownership map so per-provider ``clear(provider)`` evicts
#: stale ``_window_hints`` without clobbering unrelated providers (C16-B15).
_window_hint_owners: dict[str, set[str]] = {}
_WINDOW_HINTS_MAX = 512
#: Sane bounds for server-reported context windows (C16-B15): prevents
#: malformed metadata (e.g. ``max_model_len: 1``) from collapsing budgeting.
_MIN_WINDOW_TOKENS = 512
_MAX_WINDOW_TOKENS = 16_000_000
_lock = threading.Lock()
#: Keys with a background refresh in flight (one refresh per key at a time).
_refreshing: set[str] = set()
#: Bumped by :func:`clear` and by a background refresh that CHANGED a list,
#: so the model catalog (``routes.connections``) knows its rows are older
#: than what discovery now holds.
_generation = 0


def generation() -> int:
    """A counter that moves whenever cached lists were dropped or changed."""
    return _generation


#: A listing gets 4 s to answer but only 1.5 s to CONNECT (v1.332.0). A dead
#: local port takes the whole budget to refuse on Windows (measured 4.19 s),
#: and a fleet node is now asked on the first catalog build, so the connect
#: cap keeps a dead endpoint from costing more than the old Ollama probe did.
_TIMEOUT = httpx.Timeout(4.0, connect=1.5)


_DISCOVERY_MAX_BYTES = 4 * 1024 * 1024

#: C17-B4 (P0): Non-canonical IPv4 and always-blocked IMDS/link-local guard for
#: model discovery URLs (mirrors ``fleet/probes.py`` without adding cross-pkg imports).
_DISCOVERY_THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")


def _discovery_is_noncanonical_ipv4(host: str) -> bool:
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


def _discovery_dns_guard_active() -> bool:
    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod.endswith(".no_network") or mod == "no_network"


def _discovery_dns_is_custom_stub() -> bool:
    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod not in ("socket", "_socket") and not _discovery_dns_guard_active()


def _discovery_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, egress_mod: Any) -> bool:
    if egress_mod._is_imds_ip(ip):
        return True
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in egress_mod._IPV4_COMPAT_NET and ip not in (egress_mod._UNSPEC_V6, egress_mod._LOOPBACK_V6))
            or ip in egress_mod._SIIT_NET
            or ip in egress_mod._NAT64_WK_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for cand in candidates:
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _DISCOVERY_THIS_NET_V4)
        ):
            return True
    return False


def _assert_safe_discovery_url(url: str, *, resolve_dns: bool, egress_mod: Any) -> None:
    """C17-B4 (P0): Refuse IMDS, link-local, non-canonical IPv4, control-char,
    and DNS-rebound IMDS targets before sending model-discovery requests or
    credentials."""
    raw_in = str(url or "")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_in):
        raise ValueError("model discovery URL contains control characters")
    raw = raw_in.strip()
    if not raw or "\\" in raw or any(ch.isspace() for ch in raw):
        raise ValueError("model discovery URL is invalid")
    parsed = urlsplit(raw)
    if (parsed.scheme or "").lower() not in ("http", "https"):
        raise ValueError("model discovery URL scheme is not allowed")
    try:
        host = (parsed.hostname or "").strip().rstrip(".").lower()
        port = parsed.port
    except ValueError as exc:
        raise ValueError("model discovery URL host or port is invalid") from exc
    if not host:
        raise ValueError("model discovery URL has no host")
    eff_port = port if port is not None else (443 if (parsed.scheme or "").lower() == "https" else 80)
    from ..fleet.probes import _is_loopback_ip, _reserved_control_ports

    reserved_ports = _reserved_control_ports()
    if (
        host in egress_mod._IMDS_HOSTS
        or host == "ipv6-literal.net"
        or host.endswith(egress_mod._IMDS_SUFFIXES)
        or _discovery_is_noncanonical_ipv4(host)
    ):
        raise ValueError("model discovery URL targets a blocked metadata or link-local address")
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith(".localhost"):
        if eff_port in reserved_ports:
            raise ValueError("model discovery URL targets a reserved local control port")
        return
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        literal = ipaddress.ip_address(bare)
    except ValueError:
        literal = None
    if literal is not None:
        if _discovery_blocked_ip(literal, egress_mod):
            raise ValueError("model discovery URL targets a blocked metadata or link-local address")
        if eff_port in reserved_ports and _is_loopback_ip(literal):
            raise ValueError("model discovery URL targets a reserved local control port")
        return
    if not resolve_dns or _discovery_dns_guard_active():
        return
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError("model discovery host resolved to an invalid address") from exc
        if _discovery_blocked_ip(ip, egress_mod):
            raise ValueError("model discovery host resolves to a blocked metadata or link-local address")
        if eff_port in reserved_ports and _is_loopback_ip(ip):
            raise ValueError("model discovery host resolves to a reserved local control port")


def _is_local_target(provider: str, base_url: str) -> bool:
    """True only when *provider*/*base_url* targets a server on this network (C9-B11)."""
    from . import egress as _egress

    if provider in ("ollama", "custom") or provider.startswith("fleet-"):
        return bool(base_url) and _egress.private_host(base_url)
    return False


def _get_json(url: str, headers: dict[str, str]) -> Any:
    from ..core import http as _http
    from . import egress as _egress

    real_get = (
        getattr(_http.get, "__module__", "") == "iron_jarvis.core.http"
        and getattr(httpx.get, "__module__", "").startswith("httpx")
    )
    _assert_safe_discovery_url(
        url,
        resolve_dns=(real_get or _discovery_dns_is_custom_stub()),
        egress_mod=_egress,
    )

    local_only = _egress.local_only_now()
    is_private = _egress.private_host(url)
    if local_only and not is_private:
        raise RuntimeError("Local only is on: skipping cloud model discovery")

    # C7-B1 / C9-B11: never route local/LAN/loopback/Tailscale or Local-only
    # discovery probes through ambient HTTP_PROXY/HTTPS_PROXY, and cap response
    # payloads to _DISCOVERY_MAX_BYTES (4 MB).
    no_proxy = local_only or is_private
    if real_get:
        client_kw: dict[str, Any] = {"timeout": _TIMEOUT}
        if no_proxy:
            client_kw["trust_env"] = False
        try:
            client_cm = _http.client(**client_kw)
        except TypeError:
            if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                raise
            client_kw.pop("trust_env", None)
            client_cm = _http.client(**client_kw)
        with client_cm as client:
            if hasattr(client, "stream"):
                with client.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    try:
                        cl = int((getattr(resp, "headers", None) or {}).get("content-length") or 0)
                    except (TypeError, ValueError):
                        cl = 0
                    if cl > _DISCOVERY_MAX_BYTES:
                        raise ValueError("model discovery response exceeded size limit")
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        if len(buf) > _DISCOVERY_MAX_BYTES:
                            raise ValueError("model discovery response exceeded size limit")
                    return json.loads(bytes(buf) or b"{}")
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            raw = getattr(resp, "content", None)
            if isinstance(raw, (bytes, bytearray)) and len(raw) > _DISCOVERY_MAX_BYTES:
                raise ValueError("model discovery response exceeded size limit")
            return resp.json()

    kw: dict[str, Any] = {"headers": headers, "timeout": _TIMEOUT}
    if no_proxy:
        kw["trust_env"] = False
    try:
        resp = _http.get(url, **kw)
    except TypeError:
        if getattr(httpx.get, "__module__", "").startswith("httpx") and getattr(
            _http.get, "__module__", ""
        ) == "iron_jarvis.core.http":
            raise
        kw.pop("trust_env", None)
        resp = _http.get(url, **kw)
    resp.raise_for_status()
    try:
        cl = int((getattr(resp, "headers", None) or {}).get("content-length") or 0)
    except (TypeError, ValueError):
        cl = 0
    if cl > _DISCOVERY_MAX_BYTES:
        raise ValueError("model discovery response exceeded size limit")
    raw = getattr(resp, "content", None)
    if isinstance(raw, (bytes, bytearray)) and len(raw) > _DISCOVERY_MAX_BYTES:
        raise ValueError("model discovery response exceeded size limit")
    return resp.json()


def _anthropic_models(key: str) -> list[str]:
    data = _get_json(
        "https://api.anthropic.com/v1/models?limit=100",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
    )
    return [str(m.get("id")) for m in data.get("data", []) if m.get("id")]


def _openai_models(key: str) -> list[str]:
    if not key.startswith("sk-"):
        return []  # ChatGPT-account JWTs can't list api.openai.com models
    data = _get_json(
        "https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}
    )
    ids = [str(m.get("id")) for m in data.get("data", []) if m.get("id")]
    # Keep CHAT-capable families; drop embeddings/audio/image/moderation noise.
    keep = ("gpt-4", "gpt-5", "o1", "o3", "o4", "chatgpt")
    drop = ("embedding", "audio", "tts", "whisper", "image", "dall-e", "moderation",
            "realtime", "transcribe", "search")
    return [
        i for i in ids
        if i.startswith(keep) and not any(d in i for d in drop)
    ]


#: OpenRouter serves 300+ models — surface major frontier & open-weight labs
#: plus the auto router, with curated models preserved first and a wider cap.
_OPENROUTER_KEEP = (
    "anthropic/",
    "openai/",
    "google/",
    "x-ai/",
    "deepseek/",
    "qwen/",
    "meta-llama/",
    "mistralai/",
    "z-ai/",
    "glm",
    "minimax",
    "auto",
)
_OPENROUTER_CAP = 80


def _openrouter_curated_ids() -> list[str]:
    """Curated OpenRouter model ids from the catalog (lazy import)."""
    try:
        from ..agents.dynamic import KNOWN_MODELS

        return [
            str(m["model"])
            for m in KNOWN_MODELS
            if isinstance(m, dict) and m.get("provider") == "openrouter" and m.get("model")
        ]
    except Exception:  # noqa: BLE001
        return []


def _openrouter_models(key: str) -> list[str]:
    data = _get_json(
        "https://openrouter.ai/api/v1/models", {"Authorization": f"Bearer {key}"}
    )
    rows = data.get("data", []) if isinstance(data, dict) else []
    _record_window_hints("https://openrouter.ai/api/v1", rows, provider="openrouter")
    ids = [str(m.get("id")) for m in rows if isinstance(m, dict) and m.get("id")]
    unfiltered_set = set(ids)

    # Curated-first sorting: validate curated OpenRouter IDs (e.g.
    # x-ai/grok-code-fast-1) against the UNFILTERED upstream list BEFORE
    # applying family filtering or the cap, so live curated defaults are never
    # pruned while genuinely retired IDs still drop out.
    ordered: list[str] = []
    seen: set[str] = set()
    for cid in _openrouter_curated_ids():
        if cid in unfiltered_set and cid not in seen:
            ordered.append(cid)
            seen.add(cid)
    if "openrouter/auto" not in seen:
        ordered.insert(0, "openrouter/auto")
        seen.add("openrouter/auto")

    for mid in ids:
        if len(ordered) >= _OPENROUTER_CAP:
            break
        if mid in seen:
            continue
        low = mid.lower()
        if any(
            low.startswith(k) if k.endswith("/") else (k in low)
            for k in _OPENROUTER_KEEP
        ):
            ordered.append(mid)
            seen.add(mid)
    return ordered


#: Non-chat model ID substrings excluded from live chat pickers (xAI, Google).
_NON_CHAT_MODEL_TOKENS: tuple[str, ...] = (
    "image",
    "imagine",
    "video",
    "audio",
    "tts",
    "whisper",
    "embedding",
    "moderation",
    "realtime",
)
#: Maximum number of ``nextPageToken`` pages fetched from Gemini ``v1beta/models``.
_GOOGLE_MAX_PAGES = 3


def _is_non_chat_model(model_id: str) -> bool:
    low = (model_id or "").strip().lower()
    return any(tok in low for tok in _NON_CHAT_MODEL_TOKENS)


def _google_models(key: str) -> list[str]:
    """Live Gemini model discovery via Generative Language ``v1beta/models``.

    Honors :func:`google_key.is_google_api_key` (``x-goog-api-key``) vs OAuth
    Bearer tokens, paginates ``nextPageToken`` up to :data:`_GOOGLE_MAX_PAGES`
    pages, and keeps only chat-capable ``generateContent`` models.
    """
    from .google_key import GOOGLE_MODELS_URL, is_google_api_key

    cred = (key or "").strip()
    if not cred:
        return []
    headers = (
        {"x-goog-api-key": cred}
        if is_google_api_key(cred)
        else {"Authorization": f"Bearer {cred}"}
    )
    out: list[str] = []
    seen_tokens: set[str] = set()
    page_token = ""
    for _ in range(_GOOGLE_MAX_PAGES):
        url = f"{GOOGLE_MODELS_URL}?pageSize=100"
        if page_token:
            url += f"&pageToken={quote(page_token, safe='')}"
        data = _get_json(url, headers)
        if not isinstance(data, dict):
            break
        rows = data.get("models")
        if isinstance(rows, list):
            for m in rows:
                if not isinstance(m, dict):
                    continue
                methods = m.get("supportedGenerationMethods") or []
                if not isinstance(methods, list) or "generateContent" not in methods:
                    continue
                mid = str(m.get("name") or "").strip().removeprefix("models/")
                if mid and not _is_non_chat_model(mid) and mid not in out:
                    out.append(mid)
        next_token = str(data.get("nextPageToken") or "").strip()
        if not next_token or next_token in seen_tokens:
            break
        seen_tokens.add(next_token)
        page_token = next_token
    return out


def _xai_models(key: str) -> list[str]:
    """Live xAI (Grok) model discovery via OpenAI-compatible ``/v1/models``,
    excluding non-chat image/video/audio/embedding endpoints."""
    ids = [
        mid
        for mid in _openai_compatible_models("https://api.x.ai/v1", key)
        if not _is_non_chat_model(mid)
    ]
    root = _ollama_host("https://api.x.ai/v1").lower()
    if root:
        with _lock:
            _window_hint_owners.setdefault("xai", set()).add(root)
    return ids


def _ollama_models(base_url: str) -> list[str]:
    root = _ollama_host(base_url)
    data = _get_json(f"{root}/api/tags", {})
    return [str(m.get("name")) for m in data.get("models", []) if m.get("name")]


def _positive_window(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    try:
        n = int(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if _MIN_WINDOW_TOKENS <= n <= _MAX_WINDOW_TOKENS else None


def _record_window_hints(base_url: str, rows: Any, *, provider: str = "") -> None:
    """Harvest optional ``max_model_len`` / ``context_length`` /
    ``max_context_length`` / ``loaded_context_length`` from ``/v1/models``
    rows into :data:`_window_hints`. Never raises."""
    if not isinstance(rows, list) or not base_url:
        return
    root = _ollama_host(base_url).lower()
    if not root:
        return
    parsed: list[tuple[str, int]] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        top_provider = m.get("top_provider")
        meta = m.get("meta")
        win = (
            _positive_window(m.get("loaded_context_length"))
            or _positive_window(m.get("max_model_len"))
            or _positive_window(m.get("max_context_length"))
            or _positive_window(m.get("context_length"))
            or _positive_window(m.get("context_window"))
            or _positive_window(m.get("max_input_tokens"))
            or _positive_window(m.get("n_ctx"))
            or (
                _positive_window(meta.get("n_ctx_train"))
                if isinstance(meta, dict)
                else None
            )
            or (
                _positive_window(top_provider.get("context_length"))
                if isinstance(top_provider, dict)
                else None
            )
        )
        if win is not None:
            parsed.append((mid, win))
    if not parsed:
        return
    with _lock:
        if len(_window_hints) + len(parsed) > _WINDOW_HINTS_MAX:
            _window_hints.clear()
            _window_hint_owners.clear()
        for mid, win in parsed:
            _window_hints[(root, mid)] = win
        if provider:
            _window_hint_owners.setdefault(provider, set()).add(root)


def has_window_hints() -> bool:
    """True when at least one server-reported ``/v1/models`` context window
    hint is currently cached."""
    with _lock:
        return bool(_window_hints)


def discovered_window(base_url: str, model: str) -> int | None:
    """Cached context window observed during ``/v1/models`` discovery for
    ``(base_url, model)``, or ``None`` when none was reported. Pure cached
    read; zero network calls; never raises."""
    try:
        root = _ollama_host(base_url).lower()
        mid = str(model or "").strip()
        if not root or not mid:
            return None
        with _lock:
            return _window_hints.get((root, mid))
    except Exception:  # noqa: BLE001
        return None


def _openai_compatible_models(base_url: str, key: str = "") -> list[str]:
    """``GET <base>/v1/models`` on ANY OpenAI-compatible server (LM Studio,
    vLLM, LocalAI, llama.cpp, Ollama's /v1 shim, private gateways). Accepts a
    bare host, a ``/v1`` base, or a full chat URL — same normalization as the
    provider manager."""
    u = (base_url or "").strip().rstrip("/")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")].rstrip("/")
    if not u.endswith("/v1"):
        u += "/v1"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = _get_json(f"{u}/models", headers)
    rows = data.get("data", []) if isinstance(data, dict) else []
    _record_window_hints(base_url, rows)
    return [str(m.get("id")) for m in rows if isinstance(m, dict) and m.get("id")]


def _status_of(exc: BaseException) -> int:
    """The HTTP status an ``httpx.HTTPStatusError`` carries, else 0."""
    resp = getattr(exc, "response", None)
    try:
        return int(getattr(resp, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def ollama_fallback_allowed(exc: BaseException, ollama_ok: bool | None) -> bool:
    """May a listing that failed with *exc* be retried at Ollama's native
    ``/api/tags`` (the gateway-key fix)?

    * ``ollama_ok`` True (the Ollama settings slot, a node detected as Ollama)
      → yes;
    * False (a server known to be LiteLLM / vLLM / OpenAI-compatible) → never:
      a LiteLLM gateway 404s every ``/api/*`` address;
    * None (nothing known) → only when the server ANSWERED 404 — an Ollama old
      enough to predate its ``/v1`` shim. Never after an auth refusal
      (401/403: Ollama has no keys, so that server is not Ollama) and never
      after a transport failure (a dead host is asked once, not twice)."""
    if ollama_ok is True:
        return True
    if ollama_ok is False:
        return False
    return _status_of(exc) == 404


def _ollama_host(base_url: str) -> str:
    host = (base_url or "").strip().rstrip("/")
    for suffix in (
        "/v1/chat/completions",
        "/v1/embeddings",
        "/chat/completions",
        "/embeddings",
        "/api/tags",
        "/api/embed",
        "/api/embeddings",
        "/v1",
    ):
        if host.endswith(suffix):
            host = host[: -len(suffix)].rstrip("/")
    return host


_ANTHROPIC_VERSION = "2023-06-01"
#: Rows per page and the most pages followed for an Anthropic-compatible
#: listing (the same 1,000-id ceiling the Connections form's probe keeps).
_ANTHROPIC_PAGE_LIMIT = 100
_ANTHROPIC_MAX_PAGES = 10


def _anthropic_compatible_models(base_url: str, key: str = "") -> list[str]:
    """``GET <base>/v1/models`` the Anthropic way (v1.332.0): ``x-api-key`` +
    ``anthropic-version``, paged by ``after_id`` while ``has_more``. A pasted
    messages or models URL is cut back to its base first (the same rule as
    the Connections form's probe, ``routes.connections._anthropic_models_url``)."""
    u = (base_url or "").strip().rstrip("/")
    for suffix in ("/messages", "/models"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    url = f"{u}/models" if u.endswith("/v1") else f"{u}/v1/models"
    headers = {"anthropic-version": _ANTHROPIC_VERSION}
    if key:
        headers["x-api-key"] = key
    ids: list[str] = []
    after = ""
    for _ in range(_ANTHROPIC_MAX_PAGES):
        query = f"?limit={_ANTHROPIC_PAGE_LIMIT}"
        if after:
            query += "&after_id=" + quote(after, safe="")
        data = _get_json(url + query, headers)
        rows = data.get("data") if isinstance(data, dict) else None
        page = [str(m.get("id")) for m in rows or [] if isinstance(m, dict) and m.get("id")]
        for mid in page:
            if mid not in ids:
                ids.append(mid)
        if not page or data.get("has_more") is not True:
            break
        nxt = str(data.get("last_id") or page[-1])
        if nxt == after:
            break
        after = nxt
    return ids


def _fleet_endpoint_models(
    base_url: str, key: str, protocol: str, ollama_ok: bool | None = None
) -> list[str]:
    """One fleet endpoint's live model ids, asked the way it chats (v1.332.0):
    ``anthropic`` → the Anthropic Models API; anything else → the
    OpenAI-compatible ``/v1/models``, then Ollama's native ``/api/tags`` only
    when :func:`ollama_fallback_allowed` says so (the gateway-key fix: it used
    to follow ANY error status — a keyed LiteLLM gateway's 401 included — so
    the gateway was asked Ollama's address it 404s, on every catalog refresh)."""
    if protocol == "anthropic":
        return _anthropic_compatible_models(base_url, key)
    try:
        return _openai_compatible_models(base_url, key)
    except Exception as exc:
        import httpx

        if not isinstance(exc, httpx.HTTPStatusError):
            raise
        if not ollama_fallback_allowed(exc, ollama_ok):
            raise
        return _ollama_models(_ollama_host(base_url))


def _fetch(
    provider: str,
    credential: Callable[[], str | None],
    base_url: str,
    protocol: str,
    ollama_ok: bool | None = None,
) -> list[str]:
    """Ask the provider NOW. Never raises: a failure is ``[]`` (nothing learned)."""
    from . import egress as _egress

    if _egress.local_only_now() and not _is_local_target(provider, base_url):
        return []
    ids: list[str] = []
    try:
        if provider == "ollama" and base_url:
            ids = _ollama_models(base_url)
        elif provider == "custom" and base_url:
            ids = _openai_compatible_models(base_url, credential() or "")
            root = _ollama_host(base_url).lower()
            if root:
                with _lock:
                    _window_hint_owners.setdefault("custom", set()).add(root)
        elif provider.startswith("fleet-") and base_url:
            # v1.332.0: a fleet endpoint ("fleet-<id>") is asked for its real
            # list. Before this every one fell through to the key branch below,
            # matched no provider, and listed only its default model.
            ids = _fleet_endpoint_models(base_url, credential() or "", protocol, ollama_ok)
            root = _ollama_host(base_url).lower()
            if root:
                with _lock:
                    _window_hint_owners.setdefault(provider, set()).add(root)
        else:
            key = credential() or ""
            if not key:
                ids = []
            elif provider == "anthropic":
                ids = _anthropic_models(key)
            elif provider == "openai":
                ids = _openai_models(key)
            elif provider == "google":
                ids = _google_models(key)
            elif provider == "xai":
                ids = _xai_models(key)
            elif provider == "openrouter":
                ids = _openrouter_models(key)
    except Exception as exc:  # noqa: BLE001 — degrade to curated, never break
        log.debug("model discovery failed for %s: %s", provider, exc)
        ids = []
    return ids


def _store(cache_key: str, ids: list[str], *, at: float) -> bool:
    """Remember ``ids`` for ``cache_key``; True when that changed the list."""
    rows = [{"model": i} for i in ids]
    with _lock:
        old = _cache.get(cache_key)
        _cache[cache_key] = (at, rows)
    return old is None or old[1] != rows


def _refresh_in_background(
    cache_key: str,
    provider: str,
    credential: Callable[[], str | None],
    base_url: str,
    protocol: str,
    ollama_ok: bool | None = None,
) -> None:
    """Start ONE refresh thread for ``cache_key`` unless one is running."""
    with _lock:
        if cache_key in _refreshing:
            return
        _refreshing.add(cache_key)

    def _run() -> None:
        global _generation
        try:
            ids = _fetch(provider, credential, base_url, protocol, ollama_ok)
            if _store(cache_key, ids, at=time.monotonic()):
                with _lock:
                    _generation += 1
        except Exception:  # noqa: BLE001 — a refresh never breaks anything
            log.debug("background model discovery failed", exc_info=True)
        finally:
            with _lock:
                _refreshing.discard(cache_key)

    ctx = contextvars.copy_context()
    try:
        threading.Thread(
            target=ctx.run,
            args=(_run,),
            name=f"discover-{provider}",
            daemon=True,
        ).start()
    except Exception:  # noqa: BLE001 — no thread: the next caller tries again
        with _lock:
            _refreshing.discard(cache_key)


def discover_models(
    provider: str,
    credential: Callable[[], str | None],
    *,
    base_url: str = "",
    protocol: str = "openai",
    ollama_ok: bool | None = None,
) -> list[str]:
    """Live model ids for one provider (cached). Empty list = nothing learned
    (caller keeps the curated entries).

    v1.332.0: a list older than its TTL (10 min when something was learned,
    :data:`_NEGATIVE_TTL` when nothing was) is returned AT ONCE and refreshed
    behind it, one refresh per key, so a picker never waits on a provider it
    already has an answer from; only a key never asked (or :func:`clear`-ed)
    waits for the fetch. ``protocol`` is a fleet endpoint's
    (``FleetNode.protocol``); ``ollama_ok`` (the gateway-key fix) is the
    registry's ``ollama_style_ok`` for its address — whether a failed listing
    may be retried at Ollama's ``/api/tags``."""
    from . import egress as _egress

    if _egress.local_only_now() and not _is_local_target(provider, base_url):
        return []
    now = time.monotonic()
    # Key by provider AND endpoint URL: a re-pointed local/custom endpoint is a
    # DIFFERENT server, so its cache entry must miss — with a provider-only key
    # the old endpoint's model list kept serving for the full TTL (live-hit
    # 2026-07-18: a freshly saved endpoint showed the previous endpoint's models).
    cache_key = f"{provider}|{base_url}"
    if protocol and protocol != "openai":
        cache_key += f"|{protocol}"
    with _lock:
        hit = _cache.get(cache_key)
    if hit is not None:
        ids = [m["model"] for m in hit[1]]
        ttl = _CACHE_TTL if ids else _NEGATIVE_TTL
        if now - hit[0] >= ttl:
            _refresh_in_background(cache_key, provider, credential, base_url, protocol, ollama_ok)
        return ids
    ids = _fetch(provider, credential, base_url, protocol, ollama_ok)
    _store(cache_key, ids, at=now)
    return ids


def clear(provider: str = "", *, base_url: str = "") -> None:
    """Forget cached lists, so the next picker load asks again (Re-detect, a
    connection or an endpoint changed): every list, or only ``provider``'s
    (any URL). Also clears matching ``_window_hints`` entries so re-pointed or
    reloaded endpoints never keep stale context windows (C16-B15). The catalog
    sees the generation move."""
    global _generation
    with _lock:
        if provider:
            roots_to_clear: set[str] = set(_window_hint_owners.pop(provider, set()))
            if base_url:
                r = _ollama_host(base_url).lower()
                if r:
                    roots_to_clear.add(r)
            for key in [k for k in _cache if k.split("|", 1)[0] == provider]:
                parts = key.split("|")
                if len(parts) >= 2 and parts[1]:
                    r = _ollama_host(parts[1]).lower()
                    if r:
                        roots_to_clear.add(r)
                del _cache[key]
            for key in [k for k in _refreshing if k.split("|", 1)[0] == provider]:
                _refreshing.discard(key)
            if provider == "openrouter":
                roots_to_clear.add(_ollama_host("https://openrouter.ai/api/v1").lower())
            # For local/fleet/custom/ollama providers, also evict unowned
            # window hints (not owned by another provider) so direct/re-pointed
            # endpoints cannot leave stale hints behind.
            owned_by_others: set[str] = set()
            for owner, roots in _window_hint_owners.items():
                if owner != provider:
                    owned_by_others.update(roots)
            evict_unowned = (
                provider in ("custom", "ollama") or provider.startswith("fleet-")
            )
            for hk in [
                hk
                for hk in _window_hints
                if hk[0] in roots_to_clear
                or (evict_unowned and hk[0] not in owned_by_others)
            ]:
                del _window_hints[hk]
        else:
            _cache.clear()
            _refreshing.clear()
            _window_hints.clear()
            _window_hint_owners.clear()
        _generation += 1


def clear_cache() -> None:  # test hook (the app calls clear())
    clear()
