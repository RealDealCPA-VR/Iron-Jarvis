"""Fleet probes — WHAT a node is, and what it is actually doing right now.

Two entry points: :func:`detect_kind` (one-time classification of a base URL)
and :func:`probe_node` (one sampling pass over an already-classified node).
Every network call goes through an injected ``get`` so the whole module runs
offline in tests against real captured fixtures.

The honesty rule this module exists to enforce: **a metric we could not read is
``None``, never ``0``**. A node we could not reach NEVER gets a zeroed
``NodeMetrics`` — it gets a status, a human phrase for the transport error, and
(when we know why) an actionable hint. Zeros render as a healthy idle server;
that lie is far worse than a blank card.

"Not probeable" is a first-class state, not a failure. The user's LiteLLM proxy
fronts vLLM servers bound to localhost on OTHER machines: the proxy reaches
them, this machine cannot. That is topology, not breakage, so those nodes say
so and offer the one command that would change it.
"""

from __future__ import annotations

import atexit
import ipaddress
import math
import os
import re
import threading
import time
from typing import Any, Callable, get_args
from urllib.parse import urlsplit

from . import prometheus
from .models import KIND_RULES, FleetNode, ModelEntry, NodeKind, NodeMetrics, NodeRates, NodeSnapshot

#: Ollama serves no Prometheus endpoint at all — this is the honest reason we
#: show instead of an empty metrics panel (loaded models + VRAM stand in).
OLLAMA_NO_METRICS = (
    "Ollama exposes no Prometheus endpoint; showing loaded models and VRAM instead"
)

#: LiteLLM's ``model`` values are provider-prefixed (``hosted_vllm/nvidia/…``).
#: Strip only these known routing prefixes when quoting a real serve command —
#: never strip a bare ``openai/…`` which is part of the HF id itself.
_LITELLM_PREFIXES = (
    "hosted_vllm",
    "openai_like",
    "text-completion-openai",
    "openrouter",
    "vertex_ai",
    "ollama",
    "ollama_chat",
)


class ProbeUnreachable(Exception):
    """A node we could not read.

    ``phrase`` is the short human summary the UI shows ("connection refused");
    ``detail`` keeps the raw transport text verbatim so nothing is lost on the
    way to a bug report.
    """

    def __init__(self, phrase: str, detail: str = "") -> None:
        super().__init__(phrase)
        self.phrase = phrase
        self.detail = detail or phrase


#: Each step of one request (connect, each read) may take this long.
GET_STEP_S = 3.0

#: Second review F15: one request may take this long IN ALL. ``timeout=3.0``
#: bounds each read, not the request, so a server that trickled its answer a
#: byte at a time held the probe (and the thread under it) for ever.
GET_TOTAL_S = 8.0

#: Second review F15: one probe (``detect_kind``, ``probe_node``) asks no new
#: question after this long; the request already under way ends within
#: :data:`GET_TOTAL_S`. The sampler waits ``_NODE_TIMEOUT`` (10 s) for a node
#: and then walks away from its thread: this is what ends that thread.
PROBE_TOTAL_S = 10.0

#: What ``detect_kind`` reports when its time ran out before it could tell.
PROBE_OUT_OF_TIME = "the server took too long to answer"


#: DC-P0-1: shared stateless pooled HTTP client on ``core.http.ssl_context()``
#: so periodic fleet probes reuse TCP/TLS connections and never rebuild an
#: ``SSLContext`` (~12 ms) on every probe request.
_PROBE_HTTP_LOCK = threading.Lock()
_PROBE_HTTP_CLIENT: Any = None


def _probe_http_client() -> Any:
    global _PROBE_HTTP_CLIENT
    client = _PROBE_HTTP_CLIENT
    if client is not None and not getattr(client, "is_closed", False):
        return client
    with _PROBE_HTTP_LOCK:
        client = _PROBE_HTTP_CLIENT
        if client is None or getattr(client, "is_closed", False):
            import httpx

            from ..core.http import client as _http_client

            client = _http_client(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                trust_env=False,
            )
            _PROBE_HTTP_CLIENT = client
        return client


def _close_probe_http_client() -> None:
    global _PROBE_HTTP_CLIENT
    with _PROBE_HTTP_LOCK:
        client = _PROBE_HTTP_CLIENT
        _PROBE_HTTP_CLIENT = None
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


atexit.register(_close_probe_http_client)


#: Hard cap on bytes buffered from a single fleet probe HTTP response (C8-B14).
MAX_PROBE_BYTES = 4 * 1024 * 1024


def _read_bounded_probe_response(resp: Any, deadline: float) -> Any:
    """Read a streaming fleet probe response while enforcing both
    :data:`MAX_PROBE_BYTES` (on compressed wire bytes AND decompressed payload
    bytes, blocking gzip/deflate decompression bombs, C10-B12) and *deadline*."""
    import httpx
    import zlib

    headers_raw = getattr(resp, "headers", None) or {}
    req = getattr(resp, "request", None)

    def _hdr(name: str) -> str:
        low = name.lower()
        if hasattr(headers_raw, "get"):
            val = headers_raw.get(name)
            if val is None:
                val = headers_raw.get(low)
            if val is not None:
                return str(val)
        try:
            for k, v in dict(headers_raw).items():
                if str(k).lower() == low:
                    return str(v)
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _too_large() -> Any:
        return httpx.ReadError(
            f"probe response exceeded {MAX_PROBE_BYTES} bytes",
            request=req,
        )

    def _check_deadline() -> None:
        if time.monotonic() > deadline:
            raise httpx.ReadTimeout(
                f"the answer took longer than {GET_TOTAL_S:g} seconds",
                request=req,
            )

    declared = _hdr("content-length").strip()
    if declared.isdigit() and int(declared) > MAX_PROBE_BYTES:
        raise _too_large()

    ce_raw = _hdr("content-encoding").strip().lower()
    encodings = [
        p.strip() for p in ce_raw.split(",") if p.strip() and p.strip() != "identity"
    ]
    decoded_here = False
    body = bytearray()

    if not encodings:
        # Plain identity body (and iter_raw-only test doubles).
        for chunk in resp.iter_raw():
            if len(body) + len(chunk) > MAX_PROBE_BYTES:
                raise _too_large()
            body.extend(chunk)
            _check_deadline()
    elif len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate"):
        # Bounded incremental zlib decompression with max_length so even a tiny
        # compressed bomb cannot expand in RAM past MAX_PROBE_BYTES.
        enc = encodings[0]
        is_gzip = enc in ("gzip", "x-gzip")
        wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
        decomp = zlib.decompressobj(wbits)
        raw_fallback_tried = False
        raw_total = 0

        def _feed_zlib(data_chunk: bytes) -> None:
            nonlocal decomp, raw_fallback_tried
            pending = data_chunk
            while pending:
                remaining = MAX_PROBE_BYTES - len(body)
                try:
                    out = decomp.decompress(pending, remaining + 1)
                except zlib.error as exc:
                    if not is_gzip and not raw_fallback_tried and not body:
                        raw_fallback_tried = True
                        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                        try:
                            out = decomp.decompress(pending, remaining + 1)
                        except zlib.error as exc2:
                            raise httpx.DecodingError(str(exc2), request=req) from exc2
                    else:
                        raise httpx.DecodingError(str(exc), request=req) from exc
                if len(body) + len(out) > MAX_PROBE_BYTES or decomp.unconsumed_tail:
                    raise _too_large()
                body.extend(out)
                if is_gzip and decomp.eof and decomp.unused_data:
                    pending = decomp.unused_data
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                else:
                    pending = b""

        for chunk in resp.iter_raw():
            raw_total += len(chunk)
            if raw_total > MAX_PROBE_BYTES:
                raise _too_large()
            if chunk:
                _feed_zlib(chunk)
            _check_deadline()
        try:
            tail = decomp.flush(max(1, MAX_PROBE_BYTES - len(body) + 1))
        except zlib.error as exc:
            raise httpx.DecodingError(str(exc), request=req) from exc
        if len(body) + len(tail) > MAX_PROBE_BYTES:
            raise _too_large()
        body.extend(tail)
        decoded_here = True
    else:
        # Refuse stacked encodings (e.g. "gzip, gzip") and non-zlib encodings
        # (br, zstd) BEFORE decompressing so httpx's MultiDecoder cannot expand
        # an unbounded decompression bomb in RAM (C10-B12).
        raise httpx.ReadError(
            f"unsupported or stacked Content-Encoding: {ce_raw}",
            request=req,
        )

    if decoded_here:
        raw_items = (
            headers_raw.multi_items()
            if hasattr(headers_raw, "multi_items")
            else dict(headers_raw).items()
        )
        out_headers: Any = [
            (k, v)
            for k, v in raw_items
            if str(k).lower() not in ("content-encoding", "content-length")
        ]
    else:
        out_headers = resp.headers

    return httpx.Response(
        resp.status_code,
        headers=out_headers,
        content=bytes(body),
        request=req,
    )


def _read_bounded_raw_bytes(resp: Any, max_bytes: int) -> bytes:
    """Read a streaming HTTP response body up to *max_bytes* while bounding
    BOTH compressed wire bytes AND incremental zlib decompression output
    (preventing gzip/deflate decompression bombs from expanding in RAM,
    C22-B2). Raises :class:`ValueError` on overflow or unsupported/stacked
    ``Content-Encoding``."""
    import zlib

    headers_raw = getattr(resp, "headers", None) or {}

    def _hdr(name: str) -> str:
        low = name.lower()
        if hasattr(headers_raw, "get"):
            val = headers_raw.get(name)
            if val is None:
                val = headers_raw.get(low)
            if val is not None:
                return str(val)
        try:
            for k, v in dict(headers_raw).items():
                if str(k).lower() == low:
                    return str(v)
        except Exception:  # noqa: BLE001
            pass
        return ""

    declared = _hdr("content-length").strip()
    if declared.isdigit() and int(declared) > max_bytes:
        raise ValueError(f"response exceeded {max_bytes} bytes")

    if getattr(resp, "is_stream_consumed", False):
        raw_content = getattr(resp, "_content", None)
        if not isinstance(raw_content, (bytes, bytearray)):
            raw_content = getattr(resp, "content", b"")
        if isinstance(raw_content, (bytes, bytearray)):
            if len(raw_content) > max_bytes:
                raise ValueError(f"response exceeded {max_bytes} bytes")
            return bytes(raw_content)
        return b""

    ce_raw = _hdr("content-encoding").strip().lower()
    encodings = [
        p.strip() for p in ce_raw.split(",") if p.strip() and p.strip() != "identity"
    ]
    iter_raw = getattr(resp, "iter_raw", None)
    if callable(iter_raw):
        try:
            raw_chunks = iter_raw(chunk_size=65_536)
        except TypeError:
            raw_chunks = iter_raw()
        body = bytearray()
        if not encodings:
            for chunk in raw_chunks:
                if not chunk:
                    continue
                if len(body) + len(chunk) > max_bytes:
                    raise ValueError(f"response exceeded {max_bytes} bytes")
                body.extend(chunk)
            return bytes(body)
        if len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate"):
            enc = encodings[0]
            is_gzip = enc in ("gzip", "x-gzip")
            wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
            decomp = zlib.decompressobj(wbits)
            raw_fallback_tried = False
            raw_total = 0

            def _feed(data_chunk: bytes) -> None:
                nonlocal decomp, raw_fallback_tried
                pending = data_chunk
                while pending:
                    remaining = max_bytes - len(body)
                    try:
                        out = decomp.decompress(pending, remaining + 1)
                    except zlib.error as exc:
                        if not is_gzip and not raw_fallback_tried and not body:
                            raw_fallback_tried = True
                            decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                            try:
                                out = decomp.decompress(pending, remaining + 1)
                            except zlib.error as exc2:
                                raise ValueError(f"invalid compressed response: {exc2}") from exc2
                        else:
                            raise ValueError(f"invalid compressed response: {exc}") from exc
                    if len(body) + len(out) > max_bytes or decomp.unconsumed_tail:
                        raise ValueError(f"response exceeded {max_bytes} bytes")
                    body.extend(out)
                    if is_gzip and decomp.eof and decomp.unused_data:
                        pending = decomp.unused_data
                        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    else:
                        pending = b""

            for chunk in raw_chunks:
                if not chunk:
                    continue
                raw_total += len(chunk)
                if raw_total > max_bytes:
                    raise ValueError(f"response exceeded {max_bytes} bytes")
                _feed(chunk)
            try:
                tail = decomp.flush(max(1, max_bytes - len(body) + 1))
            except zlib.error as exc:
                raise ValueError(f"invalid compressed response: {exc}") from exc
            if len(body) + len(tail) > max_bytes:
                raise ValueError(f"response exceeded {max_bytes} bytes")
            body.extend(tail)
            return bytes(body)
        raise ValueError(f"unsupported or stacked Content-Encoding: {ce_raw}")

    iter_bytes = getattr(resp, "iter_bytes", None)
    if callable(iter_bytes):
        body = bytearray()
        try:
            chunks = iter_bytes(chunk_size=65_536)
        except TypeError:
            chunks = iter_bytes()
        for chunk in chunks:
            if not chunk:
                continue
            if len(body) + len(chunk) > max_bytes:
                raise ValueError(f"response exceeded {max_bytes} bytes")
            body.extend(chunk)
        return bytes(body)
    raw_content = getattr(resp, "content", None)
    if isinstance(raw_content, (bytes, bytearray)):
        if len(raw_content) > max_bytes:
            raise ValueError(f"response exceeded {max_bytes} bytes")
        return bytes(raw_content)
    return b""


def _probe_headers(headers: dict[str, str] | None) -> dict[str, str]:
    merged = dict(headers or {})
    if not any(str(k).lower() == "accept-encoding" for k in merged):
        merged["Accept-Encoding"] = "gzip, deflate"
    return merged


def _get(url: str, headers: dict[str, str] | None = None) -> Any:
    """Default transport. Short timeouts — probing runs on a loop and a hung
    node must never stall the sampler: each step within :data:`GET_STEP_S`,
    the whole request within :data:`GET_TOTAL_S` (read in pieces, the clock
    checked after each), and the body bounded by :data:`MAX_PROBE_BYTES`.
    Returns a whole ``httpx.Response``."""
    import httpx

    deadline = time.monotonic() + GET_TOTAL_S
    stream_fn = (
        httpx.stream
        if getattr(httpx.stream, "__module__", "") != "httpx"
        else _probe_http_client().stream
    )
    with stream_fn("GET", url, headers=_probe_headers(headers), timeout=GET_STEP_S) as resp:
        return _read_bounded_probe_response(resp, deadline)


Getter = Callable[..., Any]
Poster = Callable[..., Any]

#: Bounded ``/api/show`` cache: ``(root, model) -> (expires_monotonic, ctx_or_None)``.
_OLLAMA_SHOW_TTL_S = 600.0
_OLLAMA_SHOW_MAX_PER_PASS = 8
_OLLAMA_SHOW_LOCK = threading.Lock()
_OLLAMA_SHOW_CACHE: dict[tuple[str, str], tuple[float, int | None]] = {}
_NUM_CTX_PARAM_RE = re.compile(r"^\s*num_ctx\s+(\d+)\s*$", re.MULTILINE | re.IGNORECASE)


def _post(url: str, json_body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    """Default bounded POST transport for optional ``/api/show`` probes."""
    import httpx

    deadline = time.monotonic() + GET_TOTAL_S
    stream_fn = (
        httpx.stream
        if getattr(httpx.stream, "__module__", "") != "httpx"
        else _probe_http_client().stream
    )
    with stream_fn(
        "POST", url, json=json_body, headers=_probe_headers(headers), timeout=GET_STEP_S
    ) as resp:
        return _read_bounded_probe_response(resp, deadline)


def _within_post(post: Poster, deadline: float) -> Poster:
    def within(url: str, json_body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        if time.monotonic() >= deadline:
            raise TimeoutError(PROBE_OUT_OF_TIME)
        return post(url, json_body, headers=headers)

    return within


def _keyed_post(post: Poster, headers: dict[str, str] | None) -> Poster:
    if not headers:
        return post
    base = dict(headers)

    def keyed(url: str, json_body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        merged = dict(base)
        if headers:
            merged.update(headers)
        return post(url, json_body, headers=merged)

    return keyed


def _extract_ollama_show_ctx(body: Any) -> int | None:
    """Read a model's max context length from an Ollama ``/api/show`` payload."""
    if not isinstance(body, dict):
        return None
    # Explicit Modelfile `PARAMETER num_ctx <N>` overrides base architecture max.
    params = body.get("parameters")
    if isinstance(params, str) and params:
        m = _NUM_CTX_PARAM_RE.search(params)
        if m:
            n = _pos_int(m.group(1))
            if n is not None:
                return n
    for top_key in ("max_model_len", "max_context_length", "context_length"):
        n = _pos_int(body.get(top_key))
        if n is not None:
            return n
    info = body.get("model_info")
    if isinstance(info, dict):
        for info_key in ("context_length", "max_model_len", "max_context_length"):
            direct = _pos_int(info.get(info_key))
            if direct is not None:
                return direct
        for key, val in info.items():
            if isinstance(key, str) and key.endswith(".context_length"):
                n = _pos_int(val)
                if n is not None:
                    return n
    details = body.get("details")
    if isinstance(details, dict):
        for d_key in ("context_length", "max_model_len", "max_context_length"):
            n = _pos_int(details.get(d_key))
            if n is not None:
                return n
    return None


def _ollama_show_ctx(
    root: str, model: str, post: Poster | None, *, use_cache: bool = True
) -> int | None:
    """Best-effort ``POST /api/show`` to learn a cold model's max context
    length. Degrades cleanly to ``None`` on 404, timeout, or any error."""
    if post is None or not root or not model:
        return None
    cache_key = (root, model)
    now = time.monotonic()
    if use_cache:
        with _OLLAMA_SHOW_LOCK:
            hit = _OLLAMA_SHOW_CACHE.get(cache_key)
            if hit is not None and now < hit[0]:
                return hit[1]
    ctx: int | None = None
    settled = False
    try:
        resp = post(f"{root}/api/show", {"name": model}, headers=None)
        code = int(getattr(resp, "status_code", 0) or 0)
        if 200 <= code < 300:
            ctx = _extract_ollama_show_ctx(_payload(resp))
            settled = True
        elif code in (400, 404, 405):
            settled = True
    except Exception:  # noqa: BLE001 — optional best-effort probe
        return None
    if use_cache and settled:
        with _OLLAMA_SHOW_LOCK:
            if len(_OLLAMA_SHOW_CACHE) >= 256:
                _OLLAMA_SHOW_CACHE.clear()
            _OLLAMA_SHOW_CACHE[cache_key] = (now + _OLLAMA_SHOW_TTL_S, ctx)
    return ctx


def _within(get: Getter, deadline: float) -> Getter:
    """*get* that asks nothing once *deadline* (``time.monotonic``) has
    passed (second review F15): it raises a timeout, which every probe
    already reads as "timed out". The request under way is the transport's
    to end (:func:`_get`: within :data:`GET_TOTAL_S`)."""

    def within(url: str, headers: dict[str, str] | None = None) -> Any:
        if time.monotonic() >= deadline:
            raise TimeoutError(PROBE_OUT_OF_TIME)
        return get(url, headers=headers)

    return within


def _keyed(get: Getter, headers: dict[str, str] | None) -> Getter:
    """*get* with *headers* (the node's saved key, from
    ``fleet/endpoint_auth``) on EVERY request it makes — the probes' own
    per-request headers (the Anthropic version) are merged over them. With no
    headers it is *get* itself, so a keyless node's requests are unchanged."""
    if not headers:
        return get
    base = dict(headers)

    def keyed(url: str, headers: dict[str, str] | None = None) -> Any:
        merged = dict(base)
        if headers:
            merged.update(headers)
        return get(url, headers=merged)

    return keyed


# --------------------------------------------------------------------------- #
# url + error normalization
# --------------------------------------------------------------------------- #
def normalize_root(base_url: str) -> str:
    """Host root for a node URL. Accepts a bare host, a ``/v1`` base, or a full
    ``/v1/chat/completions`` URL — same stripping ladder as
    ``providers/discovery.py``, except we want the ROOT (``/api/ps``,
    ``/metrics`` and ``/model/info`` all live above ``/v1``)."""
    u = (base_url or "").strip().rstrip("/")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")].rstrip("/")
    if u.endswith("/v1"):
        u = u[: -len("/v1")].rstrip("/")
    return u


def _human_error(exc: BaseException) -> str:
    """One plain phrase for a transport failure. The user should never have to
    read a Python traceback to learn their server is down."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "timeout" in name or "timed out" in msg or "timeout" in msg:
        return "timed out"
    if (
        "gaierror" in name
        or "getaddrinfo" in msg
        or "name or service not known" in msg
        or "nodename nor servname" in msg
        or "no address associated" in msg
    ):
        return "dns failure"
    if "refused" in msg or "connectionrefused" in name:
        return "connection refused"
    if "unreachable" in msg:
        return "network unreachable"
    if "connect" in name or "connection" in name:
        return "connection failed"
    if "ssl" in name or "certificate" in msg or "ssl" in msg:
        return "certificate problem"
    # Lead's review (second review F13): a phrase, never the library's own
    # text or a class name on a server's row. The raw text is not lost:
    # every caller keeps ``str(exc)`` as ``ProbeUnreachable.detail``.
    return "could not be read"


def _fetch(get: Getter, url: str, headers: dict[str, str] | None = None) -> Any:
    """One GET. Raises :class:`ProbeUnreachable` with a human phrase for any
    transport failure OR non-2xx status — the single funnel every probe goes
    through, so no probe can invent data for a request that did not land."""
    try:
        resp = get(url, headers=headers)
    except Exception as exc:  # noqa: BLE001 — every transport failure is data
        raise ProbeUnreachable(_human_error(exc), str(exc)) from exc
    code = int(getattr(resp, "status_code", 0) or 0)
    if not 200 <= code < 300:
        raise ProbeUnreachable(f"http {code}", f"{url} returned http {code}")
    return resp


def _payload(resp: Any) -> dict[str, Any]:
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise ProbeUnreachable("invalid json response", str(exc)) from exc
    return body if isinstance(body, dict) else {}


def _int(value: Any) -> int | None:
    """``None`` for anything we cannot read as an int — NOT 0."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _pos_int(value: Any) -> int | None:
    """Positive int, rejecting booleans and non-positive values."""
    if isinstance(value, bool):
        return None
    n = _int(value)
    return n if n is not None and n > 0 else None


def _strict_pos_int(value: Any) -> int | None:
    """Strict positive ``int`` (rejects ``bool``, ``float`` including ``1.5`` /
    ``inf`` / ``nan``, strings, and non-positive values)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _nonneg_float(value: Any) -> float | None:
    """Non-negative finite float, rejecting booleans, None, NaN, +/-Inf, and
    negative sentinels such as ``-1``."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if (math.isfinite(f) and f >= 0.0) else None


def _slug(text: str) -> str:
    out = "".join(ch if ch.isalnum() else "-" for ch in (text or "").strip().lower())
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")


# --------------------------------------------------------------------------- #
# detection
# --------------------------------------------------------------------------- #
#: Said when a server answered detection with 401/403: it is a keyed server
#: (so not Ollama, which has no keys) and nothing more can be learned without
#: the key. Plain words; the Fleet page shows it as the reason.
NEEDS_KEY_REASON = "the server asked for an API key"


def _auth_refused(resp: Any) -> bool:
    return int(getattr(resp, "status_code", 0) or 0) in (401, 403)


def detect_kind(
    base_url: str, *, get: Getter = _get, headers: dict[str, str] | None = None
) -> tuple[NodeKind, str]:
    """Classify a server by what it answers. Returns ``(kind, error)`` — the
    error is the last transport failure, kept verbatim, and is only meaningful
    when the kind is ``unknown``.

    ORDER MATTERS: LiteLLM is checked BEFORE the generic ``/v1/models`` probe.
    A LiteLLM proxy also answers ``/v1/models``, so probing that first would
    classify it as a plain ``openai-compat`` endpoint and the entire topology
    behind it (which servers, which are reachable) would be lost.

    THE GATEWAY-KEY FIX: every request carries *headers* (the node's saved
    key, ``fleet/endpoint_auth``), and LiteLLM is now asked FIRST — before
    Ollama's ``/api/version``. A server that answers 401/403 is a keyed server
    and is never Ollama (Ollama has no keys), so detection stops there with
    :data:`NEEDS_KEY_REASON` instead of asking it Ollama's addresses or
    repeating the refused request at three more paths. An Ollama box costs one
    404 at ``/model/info`` before its own ``/api/version`` answers.
    """
    root = normalize_root(base_url)
    if not root:
        return "unknown", "no base_url"
    eff_dns = get is _get or _probe_dns_is_custom_stub()
    if _is_blocked_probe_host(_url_host(root), resolve_dns=eff_dns):
        return "unknown", "blocked metadata or link-local address"
    if _is_reserved_control_target(root, resolve_dns=eff_dns):
        return "unknown", "blocked reserved local control port"
    last = ""  # last real transport failure
    last_status = ""  # last "host answered, just not this API"
    refused = False  # a 401/403 — a keyed server: stop asking

    # Second review F15: the four questions together have a time limit.
    get = _keyed(_within(get, time.monotonic() + PROBE_TOTAL_S), headers)

    def _try(path: str) -> Any | None:
        nonlocal last, last_status, refused
        url = f"{root}{path}"
        try:
            resp = get(url, headers=None)
        except Exception as exc:  # noqa: BLE001 — every transport failure is data
            last = str(exc) or _human_error(exc)
            return None
        if _auth_refused(resp):
            refused = True
            return None
        code = int(getattr(resp, "status_code", 0) or 0)
        if not 200 <= code < 300:
            last_status = f"{url} returned http {code}"
            return None
        return resp

    # 1. LiteLLM — the only server that reports its own upstream topology.
    resp = _try("/model/info")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        try:
            data = _payload(resp).get("data")
        except ProbeUnreachable:
            data = None
        if isinstance(data, list) and any(
            isinstance(e, dict) and e.get("litellm_params") for e in data
        ):
            return "litellm", ""

    # 2. Ollama — native API, no /metrics, no OpenAI /v1 on older builds.
    resp = _try("/api/version")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        try:
            if str(_payload(resp).get("version") or ""):
                return "ollama", ""
        except ProbeUnreachable:
            pass

    # 3. vLLM / TensorFold — Prometheus engine metric namespaces are unmistakable.
    resp = _try("/metrics")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        metrics_text = str(getattr(resp, "text", "") or "")
        if "vllm:" in metrics_text:
            return "vllm", ""
        if "tensorfold_" in metrics_text:
            return "tensorfold", ""

    # 4. LM Studio 0.4 and newer (next leaps 43-c): its own REST API lists
    #    what is installed and what is loaded under ``models``.
    resp = _try("/api/v1/models")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        try:
            if isinstance(_payload(resp).get("models"), list):
                return "lmstudio", ""
        except ProbeUnreachable:
            pass

    # 5. llama.cpp (router mode OR single-model ``/models`` carrying
    #    ``owned_by == "llamacpp"``). Record whether ``/models`` answered 200
    #    so older single-model llama-server builds without ``owned_by`` still
    #    get the ``/props`` fallback below without adding a round-trip for
    #    ordinary OpenAI-compatible servers.
    models_200 = False
    resp = _try("/models")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        try:
            data = _payload(resp).get("data")
        except ProbeUnreachable:
            data = None
        if isinstance(data, list):
            models_200 = True
            if any(_router_entry(e) for e in data[:200]):
                return "llamacpp", ""
            if any(
                isinstance(e, dict)
                and str(e.get("owned_by") or "").strip().lower() == "llamacpp"
                for e in data[:200]
            ):
                return "llamacpp", ""

    # 6. Anything else speaking the OpenAI API — inspect ``owned_by`` to tell
    #    oMLX, TensorFold, Strata, and single-model llama-server apart with
    #    zero extra round-trips; only probe ``/props`` when the response has
    #    llama-server clues (``/models`` answered 200, ``owned_by`` is blank,
    #    or entries carry llama.cpp ``meta``) so generic OpenAI-compat servers
    #    keep the exact 6-request budget.
    resp = _try("/v1/models")
    if refused:
        return "unknown", NEEDS_KEY_REASON
    if resp is not None:
        try:
            data = _payload(resp).get("data")
        except ProbeUnreachable:
            data = None
        if isinstance(data, list):
            owners = {
                str(e.get("owned_by") or "").strip().lower()
                for e in data[:200]
                if isinstance(e, dict)
            }
            if owners & {"omlx", "mlx", "mlx-lm", "mlx_lm"}:
                return "omlx", ""
            if "tensorfold" in owners:
                return "tensorfold", ""
            if "strata" in owners:
                return "strata", ""
            if "llamacpp" in owners:
                return "llamacpp", ""
            # Single-model llama-server whose /v1/models omits owned_by="llamacpp"
            # (or served /models 200 / carries llama.cpp ``meta``) still serves
            # /props (default_generation_settings or total_slots). Never turn an
            # auth-refused /props into NEEDS_KEY_REASON since /v1/models succeeded.
            maybe_llamacpp = (
                models_200
                or not owners
                or "" in owners
                or any(isinstance(e, dict) and isinstance(e.get("meta"), dict) for e in data[:200])
            )
            if maybe_llamacpp:
                try:
                    props_resp = get(f"{root}/props", headers=None)
                    props_code = int(getattr(props_resp, "status_code", 0) or 0)
                    if 200 <= props_code < 300:
                        props_body = _payload(props_resp)
                        if isinstance(props_body, dict) and (
                            isinstance(props_body.get("default_generation_settings"), dict)
                            or _strict_pos_int(props_body.get("total_slots")) is not None
                        ):
                            return "llamacpp", ""
                except Exception:  # noqa: BLE001 — optional llama.cpp /props fallback
                    pass
            # Upstream ml-explore/mlx-lm (`mlx_lm.server`) omits `owned_by`
            # entirely; when owners are blank, /props did not match llama.cpp,
            # and any listed model ID uses MLX naming, classify as "omlx".
            non_empty_owners = {o for o in owners if o}
            if not non_empty_owners:
                for entry in data[:200]:
                    if not isinstance(entry, dict):
                        continue
                    mid = str(entry.get("id") or "").strip().lower()
                    if (
                        mid.startswith("mlx-community/")
                        or "/mlx-community/" in mid
                        or mid.endswith("-mlx")
                        or "-mlx-" in mid
                    ):
                        return "omlx", ""
            return "openai-compat", ""

    return "unknown", last or last_status


# --------------------------------------------------------------------------- #
# next leaps 43-c (review): the servers saved before, asked once more
# --------------------------------------------------------------------------- #
#: Third review: a saved server is asked again by WHICH rules last asked it
#: (``FleetNode.kind_rules`` below :data:`~.models.KIND_RULES`), never by a
#: date: an older version saving or re-detecting a server after any date
#: still asked it under the older rules.
#: The kinds a saved server may have had for want of this version's detection.
RECHECK_FROM: frozenset[str] = frozenset({"openai-compat", "unknown"})
#: The only kinds the background check writes (anything else stays as it was).
RECHECK_TO: frozenset[str] = frozenset({"lmstudio", "llamacpp", "omlx", "tensorfold", "strata"})
#: No more servers than this are asked in one start.
RECHECK_MAX = 16
#: Every kind ``detect_kind`` may say (anything else is not an answer).
_KINDS: frozenset[str] = frozenset(get_args(NodeKind))


def recheck_candidates(fleet: Any) -> list[FleetNode]:
    """The saved servers :func:`recheck_kinds` asks: top level, switched on,
    speaking the OpenAI protocol, read as a plain OpenAI-compatible server or
    not read, and last asked under rules older than :data:`KIND_RULES`. Never
    a paired computer's server or a proxy's model. Never raises.

    Fourth review: never a Settings address either (``source == "config"``:
    the custom and Ollama slots, renamed or not). Its address is Settings',
    and may later point at another server while a kind written here stays,
    so its kind is written only by the user's own Re-detect, as before."""
    try:
        nodes = list(fleet.nodes())
    except Exception:  # noqa: BLE001
        return []
    out: list[FleetNode] = []
    for n in nodes:
        if not isinstance(n, FleetNode):
            continue  # a double, or a row that is not a saved server
        if n.parent_id or not n.enabled or n.source in ("peer", "topology", "config"):
            continue
        if (n.protocol or "openai") != "openai" or n.kind not in RECHECK_FROM:
            continue
        if not normalize_root(n.base_url) or int(getattr(n, "kind_rules", 0) or 0) >= KIND_RULES:
            continue
        out.append(n)
    return out[:RECHECK_MAX]


def recheck_kinds(
    fleet: Any,
    *,
    detect: "Callable[..., tuple[NodeKind, str]] | None" = None,
    now: Callable[[], float] = time.time,
) -> list[str]:
    """Ask each of :func:`recheck_candidates` what it is, once (each bounded
    by :data:`PROBE_TOTAL_S`, one after the other, on the caller's thread):
    the daemon runs it in the background after it starts. LM Studio or
    llama.cpp's router is saved as that kind (through
    ``FleetRegistry.set_kind_if``: only while its address and old kind are
    unchanged and nothing asked it under :data:`KIND_RULES` meanwhile); one
    saved as a plain OpenAI-compatible server that still reads as one is
    marked read; one that answers as anything else keeps its kind and is
    marked asked (third review: every one that answers is asked once, not at
    every start); one that does not answer (or answers that it needs a key)
    is left as it was, asked again at the next start. Returns the ids whose
    kind changed. BLOCKING; never raises."""
    ask = detect or detect_kind
    changed: list[str] = []
    for node in recheck_candidates(fleet):
        try:
            lookup = getattr(fleet, "headers_for", None)
            headers = dict(lookup(node) or {}) if callable(lookup) else {}
        except Exception:  # noqa: BLE001 — asked without a key
            headers = {}
        try:
            kind, _why = ask(node.base_url, headers=headers or None)
        except Exception:  # noqa: BLE001 — not read: asked again next start
            continue
        if kind not in _KINDS or kind == "unknown":
            continue  # it did not answer what it is: asked again next start
        if kind in RECHECK_TO or (kind == node.kind == "openai-compat"):
            write: dict[str, Any] = {"kind": kind, "at": now()}
        else:
            write = {"kind": None, "at": None}  # answered: asked once, kind kept
        try:
            done = fleet.set_kind_if(
                node.id, base_url=node.base_url, was=RECHECK_FROM, rules=KIND_RULES, **write
            )
        except Exception:  # noqa: BLE001
            done = None
        if done is not None and write["kind"] is not None and kind != node.kind:
            changed.append(node.id)
    return changed


# --------------------------------------------------------------------------- #
# unreachable — the honesty core
# --------------------------------------------------------------------------- #
def _is_private_host(host: str) -> bool:
    """True for a host only reachable from inside some other network: loopback,
    RFC1918/CGNAT, link-local, an mDNS/LAN suffix, or a bare hostname."""
    h = (host or "").strip().lower().strip("[]")
    if not h:
        return False
    if h == "localhost" or h.endswith((".local", ".lan", ".internal", ".home")):
        return True
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        return "." not in h  # "spark-049d" — a LAN name, not a public one
    return addr.is_private or addr.is_loopback or addr.is_link_local


#: C16-B4 (P0): Cloud metadata and link-local addresses/hostnames refused for
#: fleet probing and LiteLLM proxy-reported child backends (mirrors
#: ``daemon/routes/fleet.py:_is_metadata_or_link_local_host``).
_PROBE_METADATA_HOSTS = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})
_PROBE_IMDS_V6 = ipaddress.IPv6Address("fd00:ec2::254")
_PROBE_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
_PROBE_UNSPEC_V6 = ipaddress.IPv6Address("::")
_PROBE_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_PROBE_IPV4_COMPAT = ipaddress.IPv6Network("::/96")
_PROBE_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_PROBE_NAT64_WK = ipaddress.IPv6Network("64:ff9b::/96")
_PROBE_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_PROBE_THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")


def _probe_dns_guard_active() -> bool:
    import socket

    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod.endswith(".no_network") or mod == "no_network"


def _probe_dns_is_custom_stub() -> bool:
    import socket

    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod not in ("socket", "_socket") and not _probe_dns_guard_active()


def _is_metadata_or_link_local_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _PROBE_IPV4_COMPAT and ip not in (_PROBE_UNSPEC_V6, _PROBE_LOOPBACK_V6))
            or ip in _PROBE_SIIT_NET
            or ip in _PROBE_NAT64_WK
            or ip in _PROBE_NAT64_LOCAL
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _PROBE_NAT64_LOCAL:
            return True
    for cand in candidates:
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or cand == _PROBE_IMDS_V6
            or cand == _PROBE_ALIBABA_IMDS_V4
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _PROBE_THIS_NET_V4)
        ):
            return True
    return False


def _is_noncanonical_ipv4(host: str) -> bool:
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


def _is_metadata_or_link_local_host(host: str) -> bool:
    """True for cloud IMDS hosts, link-local ranges (``169.254.0.0/16``,
    ``fe80::/10``), ``fd00:ec2::254``, ``100.100.100.200``,
    ``*.ipv6-literal.net``, unspecified / multicast / ``0.0.0.0/8``,
    IPv6-transition encodings of them, or non-canonical IPv4 literals
    (C16-B4, C17-B4)."""
    h = (host or "").strip().rstrip(".").lower()
    if not h:
        return True
    if (
        h in _PROBE_METADATA_HOSTS
        or h == "ipv6-literal.net"
        or h.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
    ):
        return True
    if _is_noncanonical_ipv4(h):
        return True
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    return _is_metadata_or_link_local_ip(ip)


def _is_blocked_probe_host(host: str, *, resolve_dns: bool = True) -> bool:
    """Literal/hostname + DNS-rebinding IMDS/link-local guard (C17-B4)."""
    if _is_metadata_or_link_local_host(host):
        return True
    if not resolve_dns or _probe_dns_guard_active():
        return False
    h = (host or "").strip().rstrip(".").lower()
    if h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost"):
        return False
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ipaddress.ip_address(bare)
        return False  # literal IP already verified above
    except ValueError:
        pass
    import socket

    try:
        infos = socket.getaddrinfo(h, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return True
        if _is_metadata_or_link_local_ip(ip):
            return True
    return False


def _url_host(url: str) -> str:
    try:
        raw = str(url or "").strip()
        if not raw or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            return ""
        if "://" not in raw:
            raw = "http://" + raw
        return (urlsplit(raw).hostname or "").strip().lower().rstrip(".")
    except Exception:  # noqa: BLE001
        return ""


_RESERVED_CONTROL_PORTS = frozenset({8787, 8788, 8765})
_CONTROL_PORT_ENV_VARS = (
    "IRONJARVIS_PORT",
    "IRONJARVIS_DAEMON_PORT",
    "IRONJARVIS_DASHBOARD_PORT",
    "IRONJARVIS_PROXY_PORT",
    "IRON_PROXY_PORT",
)


def _reserved_control_ports() -> frozenset[int]:
    """Reserved Iron Jarvis loopback control-plane ports (daemon, dashboard,
    iron-proxy) plus any configured env overrides (C22-B1)."""
    ports = set(_RESERVED_CONTROL_PORTS)
    for var in _CONTROL_PORT_ENV_VARS:
        raw = str(os.environ.get(var, "") or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def _is_loopback_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for IPv4/IPv6 loopback addresses and IPv6-embedded loopback IPv4."""
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None and mapped.is_loopback:
            return True
        if ip.sixtofour is not None and ip.sixtofour.is_loopback:
            return True
        if ip.teredo is not None and any(a.is_loopback for a in ip.teredo):
            return True
        if (
            (ip in _PROBE_IPV4_COMPAT and ip not in (_PROBE_UNSPEC_V6, _PROBE_LOOPBACK_V6))
            or ip in _PROBE_SIIT_NET
            or ip in _PROBE_NAT64_WK
            or ip in _PROBE_NAT64_LOCAL
        ):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF).is_loopback
    return False


def _is_loopback_host_literal(host: str) -> bool:
    """True for localhost/loopback hostnames or literal loopback IP addresses."""
    h = (host or "").strip().rstrip(".").lower()
    if not h:
        return False
    if h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost"):
        return True
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    return _is_loopback_ip(ip)


def _is_reserved_control_target(url: str, *, resolve_dns: bool = False) -> bool:
    """True when *url* targets a reserved Iron Jarvis control-plane port on
    loopback/localhost (or a hostname resolving to loopback when *resolve_dns*
    is True, C22-B1). Non-control loopback/LAN ports always return False."""
    try:
        raw = str(url or "").strip()
        if not raw:
            return False
        if "://" not in raw:
            raw = "http://" + raw
        parts = urlsplit(raw)
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port
    except ValueError:
        return False
    if not host:
        return False
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    if eff_port not in _reserved_control_ports():
        return False
    if _is_loopback_host_literal(host):
        return True
    if not resolve_dns or _probe_dns_guard_active():
        return False
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ipaddress.ip_address(bare)
        return False  # non-loopback literal IP
    except ValueError:
        pass
    import socket

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_loopback_ip(ip):
            return True
    return False


def _is_blocked_probe_url(url: str, *, resolve_dns: bool = True) -> bool:
    """True when *url* has an unreadable/blocked IMDS/link-local host or
    targets a reserved Iron Jarvis loopback control port (C22-B1)."""
    host = _url_host(url)
    if not host:
        return True
    if _is_blocked_probe_host(host, resolve_dns=resolve_dns):
        return True
    return _is_reserved_control_target(url, resolve_dns=resolve_dns)


def _child_on_this_network(url: str) -> bool:
    """May a proxy-reported address be called from here (second review F11 /
    C16-B4 / C17-B4)? Only when it is on this network, by the one test Local
    only uses (``egress.private_host``), AND never a cloud metadata, link-local,
    unspecified, multicast, DNS-rebound IMDS, reserved control port, or
    non-canonical host. Never raises; anything unreadable is not."""
    try:
        eff_dns = _probe_dns_is_custom_stub() or not _probe_dns_guard_active()
        if _is_blocked_probe_url(url, resolve_dns=eff_dns):
            return False
        from ..providers.egress import private_host

        return private_host(url)
    except Exception:  # noqa: BLE001 — fail closed: never called
        return False


def _serve_model(default_model: str) -> str:
    """The model id as the SERVER knows it (LiteLLM prefixes its routing
    provider onto the real id)."""
    model = (default_model or "").strip()
    if not model:
        return "<model>"
    head, _, rest = model.partition("/")
    return rest if rest and head in _LITELLM_PREFIXES else model


def _bind_hint(node: FleetNode) -> dict[str, Any] | None:
    """Why this node is dark, and the one change that would light it up.

    A topology child with NO ``api_base`` is not broken at all — it is served
    by a remote provider through the proxy, so there is nothing local to reach.
    Saying "connection refused" about it would be a lie.
    """
    base = (node.base_url or "").strip()
    if not base or not _child_on_this_network(base):
        # F11: an address outside this network is a remote provider's too.
        return {
            "text": (
                "This model runs at a remote provider and is reached "
                "through the proxy. There is nothing local to probe."
            ),
            "action": "none",
            "commands": [],
        }
    parts = urlsplit(base if "//" in base else f"http://{base}")
    host = parts.hostname or ""
    if not _is_private_host(host):
        return None
    port = parts.port or "<port>"
    return {
        "text": (
            f"{host} listens on localhost/LAN only, so this machine cannot "
            "reach it directly. The proxy can, so what is shown for it comes "
            "from the proxy, not the server."
        ),
        "action": "bind-to-tailscale",
        "commands": [
            f"# on {host}:",
            f"vllm serve {_serve_model(node.default_model)} "
            f"--host 0.0.0.0 --port {port}",
        ],
    }


def _unreadable(node: FleetNode, error: str, started: float) -> NodeSnapshot:
    """The ONE constructor for a node we could not read.

    ``metrics`` and ``rates`` stay ``None`` unconditionally — there is no code
    path in this module that builds a ``NodeMetrics`` for an unreached node.
    A topology child is ``not-probeable`` (we know it exists secondhand, via
    the proxy: evidence ``proxy``); a node we own directly is ``offline``.
    """
    child = bool(node.parent_id)
    return NodeSnapshot(
        node=node,
        status="not-probeable" if child else "offline",
        evidence="proxy" if child else "none",
        latency_ms=_elapsed_ms(started),
        error=error,
        # Bind advice only makes sense for a topology child: we learned it from
        # a proxy that CAN reach it, so "bind it wider" is a real fix. For a
        # node the user added themselves, "it's down" is the whole story.
        hint=_bind_hint(node) if child else None,
        metrics_supported=False,
        metrics_reason="Not read, because the node could not be reached.",
        metrics=None,
        rates=None,
        models=[],
        sampled_at=time.time(),
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


# --------------------------------------------------------------------------- #
# per-kind probes
# --------------------------------------------------------------------------- #
def _v1_model_windows(m: dict[str, Any]) -> tuple[int | None, int | None]:
    """Read ``(max_model_len, context_length)`` uniformly from a ``/v1/models``
    entry across vLLM, oMLX, TensorFold, Strata, LM Studio, and generic
    OpenAI-compatible servers."""
    max_len = _pos_int(m.get("max_model_len")) or _pos_int(m.get("max_context_length"))
    ctx_len = _pos_int(m.get("context_length")) or _pos_int(m.get("loaded_context_length"))
    return max_len, ctx_len


def _probe_ollama(
    node: FleetNode,
    root: str,
    get: Getter,
    post: Poster | None = None,
    *,
    cache_show: bool = False,
) -> NodeSnapshot:
    """``/api/ps`` (what is resident in VRAM right now, including VRAM-spill
    telemetry ``size_vram`` vs ``size``) unioned with ``/api/tags`` (what is
    installed). Optionally probes ``/api/show`` (bounded) to record each
    model's max context length. No Prometheus anywhere — that is stated, not
    hidden behind zeros."""
    from ..providers.reply_budget import sync_vram_telemetry
    from .windows import vram_spill_telemetry

    ps = _payload(_fetch(get, f"{root}/api/ps"))
    models: dict[str, ModelEntry] = {}
    vram_pass: dict[str, tuple[int | None, int | None]] = {}
    shown_this_pass = 0
    for m in ps.get("models") or []:
        name = str((m.get("name") or m.get("model") or "")).strip()
        if not name:
            continue
        details = m.get("details") or {}
        size_b = _int(m.get("size"))
        raw_vram = m.get("size_vram")
        vram_b = None if isinstance(raw_vram, bool) else _int(raw_vram)
        if vram_b is not None and vram_b < 0:
            vram_b = None
        spilled, ratio = vram_spill_telemetry(size_b, vram_b)
        if ratio is not None:
            vram_pass[name] = (size_b, vram_b)
        show_max: int | None = None
        if post is not None and shown_this_pass < _OLLAMA_SHOW_MAX_PER_PASS:
            show_max = _ollama_show_ctx(root, name, post, use_cache=cache_show)
            shown_this_pass += 1
        models[name] = ModelEntry(
            id=name,
            loaded=True,
            size_bytes=size_b,
            vram_bytes=vram_b,
            context_length=_int(m.get("context_length")),
            parameter_size=str(details.get("parameter_size") or ""),
            quantization=str(details.get("quantization_level") or ""),
            expires_at=str(m.get("expires_at") or ""),
            max_model_len=show_max,
            vram_spilled=spilled,
            vram_ratio=ratio,
        )
    if cache_show:
        sync_vram_telemetry(root, vram_pass)
    # /api/tags is a bonus (installed-but-cold models). Its failure must not
    # sink a node whose /api/ps already answered.
    try:
        tags = _payload(_fetch(get, f"{root}/api/tags"))
    except ProbeUnreachable:
        tags = {}
    for m in tags.get("models") or []:
        name = str((m.get("name") or m.get("model") or "")).strip()
        if not name or name in models:
            continue
        details = m.get("details") or {}
        max_ctx: int | None = None
        if post is not None and shown_this_pass < _OLLAMA_SHOW_MAX_PER_PASS:
            max_ctx = _ollama_show_ctx(root, name, post, use_cache=cache_show)
            shown_this_pass += 1
        models[name] = ModelEntry(
            id=name,
            loaded=False,
            size_bytes=_int(m.get("size")),
            parameter_size=str(details.get("parameter_size") or ""),
            quantization=str(details.get("quantization_level") or ""),
            max_model_len=max_ctx,
        )
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=False,
        metrics_reason=OLLAMA_NO_METRICS,
        metrics=None,
        rates=None,
        models=list(models.values()),
    )


def _probe_vllm(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """Full Prometheus. Every field is whatever ``sum_by`` found — a metric the
    server does not export stays ``None`` rather than collapsing to 0."""
    body = str(getattr(_fetch(get, f"{root}/metrics"), "text", "") or "")
    idx = prometheus.index(prometheus.parse_text(body))
    metrics = NodeMetrics(
        requests_running=prometheus.sum_by(idx, "vllm:num_requests_running"),
        requests_waiting=prometheus.sum_by(idx, "vllm:num_requests_waiting"),
        # A RATIO (0..1 per engine), so it is reduced with max, not sum: two
        # engines at 0.9 summed would render an impossible "180% KV cache".
        # Max answers what the number is for — how close to full is the
        # most-pressured engine.
        kv_cache_usage=prometheus.max_by(idx, "vllm:kv_cache_usage_perc"),
        generation_tokens_total=prometheus.sum_by(idx, "vllm:generation_tokens_total"),
        prompt_tokens_total=prometheus.sum_by(idx, "vllm:prompt_tokens_total"),
        prefix_cache_queries_total=prometheus.sum_by(
            idx, "vllm:prefix_cache_queries_total"
        ),
        prefix_cache_hits_total=prometheus.sum_by(idx, "vllm:prefix_cache_hits_total"),
    )
    models: list[ModelEntry] = []
    try:
        listing = _payload(_fetch(get, f"{root}/v1/models"))
    except ProbeUnreachable:
        listing = {}  # metrics already prove the node is up; model list is extra
    for m in listing.get("data") or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        max_len, ctx_len = _v1_model_windows(m)
        models.append(
            ModelEntry(
                id=mid,
                loaded=True,  # vLLM serves exactly what it has loaded
                max_model_len=max_len,
                context_length=ctx_len,
                hf_id=str(m.get("root") or ""),
            )
        )
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=True,
        metrics=metrics,
        rates=None,  # rates need two samples — the sampler derives them
        models=models,
    )


#: How long a proxy's ``/metrics`` answer is remembered before it is asked
#: again (the gateway-key review). The answer only feeds a sentence on the
#: Fleet page ("not enabled" / "enabled, but proxy counters are not engine
#: metrics"), and it does not change pass to pass; asking on EVERY sampler
#: pass — every 2 s while the Fleet page is open — was 1,800 keyed requests an
#: hour against the user's gateway, each one a whole Prometheus page when
#: metrics are on (the user's proxy answers /metrics 401 to a caller with no
#: key, and an unknown address 404: the route is there, behind the key).
METRICS_TTL_S = 600.0

#: Answers that say what ``/metrics`` IS (there, not there, behind other
#: auth). A server error or no answer is asked again next pass.
_METRICS_SETTLED = (401, 403, 404)

_METRICS_NOT_ENABLED = "LiteLLM /metrics is not enabled on this proxy"


class MetricsMemo:
    """Remembers, per proxy root, the sentence a settled ``/metrics`` answer
    gave (a 2xx, 401, 403 or 404) for :data:`METRICS_TTL_S` on *clock*. A
    server error or a transport failure is never remembered. The fleet sampler
    holds one and forgets a node on a forced Refresh or a Re-detect, so the
    user asking always asks the server. Thread-safe (sampler passes run in
    worker threads)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl: float = METRICS_TTL_S) -> None:
        self._clock = clock
        self._ttl = float(ttl)
        self._held: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def recall(self, root: str) -> str | None:
        with self._lock:
            held = self._held.get(root)
            if held is None:
                return None
            if self._clock() >= held[0]:
                self._held.pop(root, None)
                return None
            return held[1]

    def remember(self, root: str, reason: str) -> None:
        with self._lock:
            self._held[root] = (self._clock() + self._ttl, reason)

    def forget(self, root: str | None = None) -> None:
        with self._lock:
            if root is None:
                self._held.clear()
            else:
                self._held.pop(root, None)


def _litellm_metrics_reason(root: str, get: Getter, memo: MetricsMemo | None = None) -> str:
    """Probe ``/metrics`` ONCE to learn the real reason, instead of guessing.
    Some proxies 404 here; others enable it. A settled answer is remembered in
    *memo* (when the caller keeps one), so it is not asked again for
    :data:`METRICS_TTL_S`."""
    if memo is not None:
        held = memo.recall(root)
        if held is not None:
            return held
    try:
        resp = get(f"{root}/metrics", headers=None)
    except Exception as exc:  # noqa: BLE001
        return f"LiteLLM /metrics could not be read ({_human_error(exc)})"
    code = int(getattr(resp, "status_code", 0) or 0)
    if code == 404:
        reason = _METRICS_NOT_ENABLED
    elif not 200 <= code < 300:
        reason = f"LiteLLM /metrics returned http {code}"
    else:
        reason = (
            "LiteLLM /metrics is enabled, but proxy counters are not engine "
            "metrics. Per-node numbers come from the servers behind it."
        )
    if memo is not None and (200 <= code < 300 or code in _METRICS_SETTLED):
        memo.remember(root, reason)
    return reason


def _health_sets(
    root: str, get: Getter
) -> tuple[set[str], set[str], set[str], set[str]]:
    """``(healthy_ids, healthy_models, unhealthy_ids, unhealthy_models)`` from
    ``/health``. Empty sets mean "the proxy did not tell us" — which maps to
    ``unknown``, never to ``unhealthy``."""
    try:
        health = _payload(_fetch(get, f"{root}/health"))
    except ProbeUnreachable:
        return set(), set(), set(), set()

    def _split(key: str) -> tuple[set[str], set[str]]:
        ids: set[str] = set()
        names: set[str] = set()
        for e in health.get(key) or []:
            if not isinstance(e, dict):
                continue
            if e.get("model_id"):
                ids.add(str(e["model_id"]))
            if e.get("model"):
                names.add(str(e["model"]))
        return ids, names

    healthy_ids, healthy_models = _split("healthy_endpoints")
    unhealthy_ids, unhealthy_models = _split("unhealthy_endpoints")
    return healthy_ids, healthy_models, unhealthy_ids, unhealthy_models


def _probe_litellm(
    node: FleetNode, root: str, get: Getter, memo: MetricsMemo | None = None
) -> tuple[NodeSnapshot, list[FleetNode]]:
    """The proxy is the only node that knows the SHAPE of the fleet: every
    alias, and the upstream URL it routes to. Those upstreams become topology
    children — never routable themselves, because the proxy is the routable
    surface and the children usually are not reachable from here at all.

    Per-child ``proxy_health`` comes from :func:`litellm_child_health` (it
    belongs on the CHILD's snapshot, which this call does not build)."""
    info = _payload(_fetch(get, f"{root}/model/info"))
    children: list[FleetNode] = []
    models: list[ModelEntry] = []
    for entry in info.get("data") or []:
        if not isinstance(entry, dict):
            continue
        alias = str(entry.get("model_name") or "").strip()
        if not alias:
            continue
        params = entry.get("litellm_params") or {}
        model = str(params.get("model") or "")
        api_base = str(params.get("api_base") or "")
        child = FleetNode(
            id=f"{node.id}-{_slug(alias)}",
            label=alias,
            base_url=api_base,
            kind="unknown",  # detection runs against the child's own URL
            source="topology",
            parent_id=node.id,
            alias=alias,
            default_model=model,
            routable=False,  # ALWAYS — route through the proxy, not around it
        )
        children.append(child)
        models.append(ModelEntry(id=alias, hf_id=model))
    snap = NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=False,
        metrics_reason=_litellm_metrics_reason(root, get, memo),
        metrics=None,
        rates=None,
        models=models,
        children=[c.id for c in children],
        proxy_health="healthy",  # it answered us
    )
    return snap, children


def _router_entry(e: Any) -> bool:
    """A llama.cpp router's ``/models`` entry: an id and a status with a value."""
    return isinstance(e, dict) and bool(e.get("id")) and isinstance(e.get("status"), dict) and isinstance(
        e["status"].get("value"), str
    )


def lmstudio_models(payload: dict[str, Any]) -> list[ModelEntry]:
    """LM Studio's ``/api/v1/models``: each model it has, loaded or not, the
    room its first loaded copy was given. A number it does not report (it
    reports no memory use) stays ``None``."""
    out: list[ModelEntry] = []
    for m in payload.get("models") or []:
        if not isinstance(m, dict) or not m.get("key"):
            continue
        inst = [i for i in (m.get("loaded_instances") or []) if isinstance(i, dict)]
        cfg = (inst[0].get("config") if inst else None) or {}
        quant = m.get("quantization") if isinstance(m.get("quantization"), dict) else {}
        loaded_ctx = _int(cfg.get("context_length")) if isinstance(cfg, dict) else None
        max_ctx = _int(m.get("max_context_length"))
        # When LM Studio has a loaded instance with an explicit context_length
        # (e.g. 4096/8192), cap max_model_len to the actual loaded room so the
        # history planner never overflows the loaded KV cache.
        effective_max = (
            min(max_ctx, loaded_ctx)
            if (loaded_ctx and max_ctx)
            else (loaded_ctx if loaded_ctx else max_ctx)
        )
        out.append(ModelEntry(
            id=str(m.get("key")),
            loaded=bool(inst),
            size_bytes=_int(m.get("size_bytes")),
            context_length=loaded_ctx,
            parameter_size=str(m.get("params_string") or ""),
            quantization=str(quant.get("name") or ""),
            max_model_len=effective_max,
        ))
    return out


def llamacpp_models(payload: dict[str, Any]) -> list[ModelEntry]:
    """llama.cpp's router ``/models``: each model it can serve, loaded when
    its status says so. It reports no size and no room: both ``None``."""
    return [
        ModelEntry(id=str(e["id"]), loaded=e["status"]["value"] == "loaded")
        for e in (payload.get("data") or [])
        if _router_entry(e)
    ]


def _native_snapshot(
    node: FleetNode,
    models: list[ModelEntry],
    *,
    total_slots: int | None = None,
) -> NodeSnapshot:
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=False,
        metrics_reason="This server lists its models and which are loaded, but has no Prometheus /metrics endpoint",
        metrics=None,
        rates=None,
        models=models,
        total_slots=total_slots,
    )


def lmstudio_v0_models(payload: dict[str, Any]) -> list[ModelEntry]:
    """LM Studio's ``/api/v0/models`` REST endpoint: lists models under
    ``data`` (or ``models``) with ``state``, ``loaded_context_length``, and
    ``max_context_length``. Honors loaded room before theoretical max."""
    out: list[ModelEntry] = []
    rows = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    for m in rows or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("key") or "").strip()
        if not mid:
            continue
        raw_state = m.get("state")
        if isinstance(raw_state, str) and raw_state.strip():
            loaded: bool | None = raw_state.strip().lower() == "loaded"
        elif isinstance(m.get("loaded"), bool):
            loaded = bool(m["loaded"])
        else:
            loaded = None
        loaded_ctx = _pos_int(m.get("loaded_context_length"))
        max_ctx = _pos_int(m.get("max_context_length")) or _pos_int(m.get("max_model_len"))
        effective_max = (
            min(max_ctx, loaded_ctx)
            if (loaded_ctx and max_ctx)
            else (loaded_ctx if loaded_ctx else max_ctx)
        )
        quant = m.get("quantization")
        quant_name = (
            str(quant.get("name") or "") if isinstance(quant, dict) else str(quant or "")
        )
        out.append(
            ModelEntry(
                id=mid,
                loaded=loaded,
                size_bytes=_pos_int(m.get("size_bytes")),
                context_length=loaded_ctx,
                quantization=quant_name,
                max_model_len=effective_max,
            )
        )
    return out


def _lmstudio_v0_fallback(root: str, get: Getter) -> dict[str, ModelEntry]:
    """Best-effort ``GET /api/v0/models`` lookup (LM Studio 0.3.x / compat).
    Never raises; returns ``{}`` on 404/error."""
    try:
        entries = lmstudio_v0_models(_payload(_fetch(get, f"{root}/api/v0/models")))
        return {e.id: e for e in entries if e.id}
    except Exception:  # noqa: BLE001 — optional endpoint
        return {}


def _probe_lmstudio(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """LM Studio: ``/api/v1/models`` (0.4+), falling back to ``/api/v0/models``
    (``loaded_context_length`` / ``max_context_length``) and finally
    ``/v1/models``."""
    try:
        return _native_snapshot(node, lmstudio_models(_payload(_fetch(get, f"{root}/api/v1/models"))))
    except ProbeUnreachable as exc_v1:
        try:
            v0_models = lmstudio_v0_models(_payload(_fetch(get, f"{root}/api/v0/models")))
            if v0_models:
                return _native_snapshot(node, v0_models)
        except ProbeUnreachable:
            pass
        try:
            listing = _payload(_fetch(get, f"{root}/v1/models"))
        except ProbeUnreachable:
            raise exc_v1 from None
        models: list[ModelEntry] = []
        for m in listing.get("data") or []:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            max_len, ctx_len = _v1_model_windows(m)
            models.append(
                ModelEntry(
                    id=str(m.get("id")).strip(),
                    max_model_len=max_len,
                    context_length=ctx_len,
                    hf_id=str(m.get("root") or ""),
                )
            )
        return _native_snapshot(node, models)


def _extract_llamacpp_props(body: Any) -> tuple[int | None, int | None]:
    """Extract ``(n_ctx, total_slots)`` from a llama.cpp/Strata ``/props``
    JSON body. Unknown or non-positive values stay ``None``, never ``0``."""
    if not isinstance(body, dict):
        return None, None

    n_ctx: int | None = None
    dgs = body.get("default_generation_settings")
    if isinstance(dgs, dict):
        n_ctx = _pos_int(dgs.get("n_ctx"))
    if n_ctx is None:
        for key in ("n_ctx", "context_length"):
            n_ctx = _pos_int(body.get(key))
            if n_ctx is not None:
                break
    slots = body.get("slots")
    if n_ctx is None and isinstance(slots, list):
        for slot in slots:
            if isinstance(slot, dict):
                ctx = _pos_int(slot.get("n_ctx"))
                if ctx is not None:
                    n_ctx = ctx
                    break

    total_slots = _strict_pos_int(body.get("total_slots"))
    if total_slots is None and isinstance(slots, list) and slots and all(isinstance(s, dict) for s in slots):
        total_slots = len(slots)

    return n_ctx, total_slots


def _llamacpp_props(root: str, get: Getter) -> tuple[int | None, int | None]:
    """Best-effort read of ``GET /props`` (llama.cpp / Strata) returning
    ``(n_ctx, total_slots)``. Never raises; returns ``(None, None)`` if absent
    or unparseable."""
    try:
        body = _payload(_fetch(get, f"{root}/props"))
        return _extract_llamacpp_props(body)
    except Exception:  # noqa: BLE001 — optional probe
        return None, None


def _llamacpp_props_ctx(root: str, get: Getter) -> int | None:
    """Best-effort read of ``GET /props`` (llama.cpp / Strata) to discover the
    loaded server context size (``default_generation_settings.n_ctx``,
    ``n_ctx``, ``context_length``, or ``slots[0].n_ctx``). Never raises;
    returns ``None`` if absent or unparseable."""
    return _llamacpp_props(root, get)[0]


def _omlx_status_rows(resp: Any) -> list[dict[str, Any]]:
    """Extract model status dicts from oMLX ``/v1/models/status`` or
    ``/admin/api/models`` (list or dict with ``models``/``data``/``items``)."""
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return []
    if isinstance(body, list):
        return [r for r in body if isinstance(r, dict)]
    if isinstance(body, dict):
        for key in ("models", "data", "items"):
            val = body.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
    return []


def _probe_omlx(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """oMLX: ``GET /v1/models`` plus best-effort ``GET /v1/models/status``
    (falling back to ``GET /admin/api/models``) inheriting the node's saved
    Bearer key to merge per-model ``loaded``, ``size_bytes``,
    ``context_length``, and ``max_model_len`` (including
    ``settings.max_context_window``). Any 401/403/404/transport error on the
    optional status/admin routes is silently ignored."""
    listing = _payload(_fetch(get, f"{root}/v1/models"))
    by_id: dict[str, ModelEntry] = {}
    for m in listing.get("data") or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        max_len, ctx_len = _v1_model_windows(m)
        by_id[mid] = ModelEntry(
            id=mid,
            max_model_len=max_len,
            context_length=ctx_len,
            hf_id=str(m.get("root") or ""),
        )
    status_rows: list[dict[str, Any]] = []
    for path in ("/v1/models/status", "/admin/api/models"):
        try:
            resp = _fetch(get, f"{root}{path}")
            rows = _omlx_status_rows(resp)
            if rows:
                status_rows = rows
                break
        except Exception:  # noqa: BLE001 — optional endpoint (401/403/404/network)
            continue
    for row in status_rows:
        mid = str(row.get("id") or row.get("model") or row.get("name") or "").strip()
        if not mid:
            continue
        raw_loaded = row.get("loaded")
        raw_state = row.get("state")
        state_str = raw_state.strip().lower() if isinstance(raw_state, str) else ""
        if isinstance(raw_loaded, bool):
            row_loaded: bool | None = raw_loaded
        elif state_str:
            row_loaded = state_str == "loaded"
        else:
            row_loaded = None
        size_raw = row.get("size_bytes") if row.get("size_bytes") is not None else row.get("size")
        row_size = _pos_int(size_raw)
        settings = row.get("settings") if isinstance(row.get("settings"), dict) else {}
        row_ctx = _pos_int(row.get("context_length"))
        row_max = (
            _pos_int(row.get("max_model_len"))
            or _pos_int(row.get("max_context_length"))
            or _pos_int(row.get("max_context_window"))
            or _pos_int(settings.get("max_context_window"))
            or _pos_int(settings.get("max_context_length"))
            or _pos_int(settings.get("context_length"))
        )
        row_root = str(row.get("root") or "")

        def _merge_entry(existing: ModelEntry) -> ModelEntry:
            return ModelEntry(
                id=existing.id,
                loaded=row_loaded if row_loaded is not None else existing.loaded,
                size_bytes=row_size if row_size is not None else existing.size_bytes,
                vram_bytes=existing.vram_bytes,
                context_length=row_ctx if row_ctx is not None else existing.context_length,
                parameter_size=existing.parameter_size,
                quantization=existing.quantization,
                expires_at=existing.expires_at,
                max_model_len=existing.max_model_len if existing.max_model_len is not None else row_max,
                hf_id=existing.hf_id or row_root,
            )

        if mid in by_id:
            by_id[mid] = _merge_entry(by_id[mid])
        else:
            # oMLX exposes profile aliases such as ``<model>:<profile>`` in
            # ``/v1/models`` while status/admin rows report the base ``<model>``.
            profile_matches = [k for k in by_id if k.partition(":")[0] == mid]
            if profile_matches:
                for k in profile_matches:
                    by_id[k] = _merge_entry(by_id[k])
            else:
                by_id[mid] = ModelEntry(
                    id=mid,
                    loaded=row_loaded,
                    size_bytes=row_size,
                    context_length=row_ctx,
                    max_model_len=row_max,
                    hf_id=row_root,
                )
    return _native_snapshot(node, list(by_id.values()))


def _probe_tensorfold(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """TensorFold: ``GET /v1/models`` (served models marked ``loaded=True``)
    plus best-effort ``GET /health`` rich JSON telemetry and ``/metrics`` (or
    ``/v1/metrics``) ``tensorfold_*`` Prometheus counters. Unreadable fields
    stay ``None``, never fabricated as ``0``."""
    listing = _payload(_fetch(get, f"{root}/v1/models"))
    models: list[ModelEntry] = []
    for m in listing.get("data") or []:
        if not isinstance(m, dict) or not str(m.get("id") or "").strip():
            continue
        max_len, ctx_len = _v1_model_windows(m)
        models.append(
            ModelEntry(
                id=str(m.get("id")).strip(),
                loaded=True,
                max_model_len=max_len,
                context_length=ctx_len,
                hf_id=str(m.get("root") or ""),
            )
        )
    req_running: float | None = None
    req_waiting: float | None = None
    kv_usage: float | None = None
    gen_total: float | None = None
    prompt_total: float | None = None
    cache_queries: float | None = None
    cache_hits: float | None = None
    health_gen_tps: float | None = None
    health_prompt_tps: float | None = None

    try:
        health = _payload(_fetch(get, f"{root}/health"))
    except Exception:  # noqa: BLE001 — optional telemetry
        health = {}
    if isinstance(health, dict):
        live = health.get("live") if isinstance(health.get("live"), dict) else {}
        r_run = _nonneg_float(live.get("connections"))
        if r_run is None:
            r_run = _nonneg_float(live.get("running"))
        r_wait = _nonneg_float(live.get("waiting"))
        if r_wait is None:
            r_wait = _nonneg_float(live.get("queue_depth"))
        if r_run is not None:
            req_running = r_run
        if r_wait is not None:
            req_waiting = r_wait
        health_gen_tps = _nonneg_float(health.get("decode_tokens_per_second"))
        health_prompt_tps = _nonneg_float(health.get("prefill_tokens_per_second"))

    prom_supported = False
    prom_body = ""
    for mpath in ("/metrics", "/v1/metrics"):
        try:
            mresp = _fetch(get, f"{root}{mpath}")
            txt = str(getattr(mresp, "text", "") or "")
            if "tensorfold_" in txt:
                prom_body = txt
                prom_supported = True
                break
        except Exception:  # noqa: BLE001 — optional Prometheus endpoint
            continue

    if prom_supported:
        idx = prometheus.index(prometheus.parse_text(prom_body))

        def _first_sum(*names: str) -> float | None:
            for nm in names:
                val = prometheus.sum_by(idx, nm)
                if val is not None:
                    return val
            return None

        def _first_max(*names: str) -> float | None:
            for nm in names:
                val = prometheus.max_by(idx, nm)
                if val is not None:
                    return val
            return None

        p_run = _first_sum(
            "tensorfold_requests_running",
            "tensorfold_active_requests",
            "tensorfold_live_connections",
            "tensorfold_num_requests_running",
        )
        p_wait = _first_sum(
            "tensorfold_requests_waiting",
            "tensorfold_queued_requests",
            "tensorfold_num_requests_waiting",
        )
        p_kv = _first_max(
            "tensorfold_kv_cache_usage",
            "tensorfold_kv_cache_usage_ratio",
            "tensorfold_kv_cache_usage_perc",
        )
        p_gen = _first_sum(
            "tensorfold_generation_tokens_total",
            "tensorfold_output_tokens_total",
            "tensorfold_decode_tokens_total",
        )
        p_prompt = _first_sum(
            "tensorfold_prompt_tokens_total",
            "tensorfold_input_tokens_total",
            "tensorfold_prefill_tokens_total",
        )
        p_q = _first_sum("tensorfold_prefix_cache_queries_total")
        p_h = _first_sum("tensorfold_prefix_cache_hits_total")
        if p_run is not None:
            req_running = p_run
        if p_wait is not None:
            req_waiting = p_wait
        if p_kv is not None:
            kv_usage = p_kv
        if p_gen is not None:
            gen_total = p_gen
        if p_prompt is not None:
            prompt_total = p_prompt
        if p_q is not None:
            cache_queries = p_q
        if p_h is not None:
            cache_hits = p_h

    has_metric_values = any(
        v is not None
        for v in (req_running, req_waiting, kv_usage, gen_total, prompt_total, cache_queries, cache_hits)
    )
    metrics: NodeMetrics | None = (
        NodeMetrics(
            requests_running=req_running,
            requests_waiting=req_waiting,
            kv_cache_usage=kv_usage,
            generation_tokens_total=gen_total,
            prompt_tokens_total=prompt_total,
            prefix_cache_queries_total=cache_queries,
            prefix_cache_hits_total=cache_hits,
        )
        if (has_metric_values or prom_supported)
        else None
    )
    rates: NodeRates | None = (
        NodeRates(
            generation_tps=health_gen_tps,
            prompt_tps=health_prompt_tps,
        )
        if (health_gen_tps is not None or health_prompt_tps is not None)
        else None
    )
    metrics_supported = metrics is not None or rates is not None
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=metrics_supported,
        metrics_reason=(
            ""
            if metrics_supported
            else "This server lists its models, but exposes no live telemetry or Prometheus /metrics endpoint"
        ),
        metrics=metrics,
        rates=rates,
        models=models,
    )


def _probe_strata(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """Strata: ``GET /v1/models`` plus best-effort ``GET /health`` (marking the
    active loaded model ``loaded=True``) and ``GET /props`` context fallback
    when any model lacks both ``max_model_len`` and ``context_length``."""
    listing = _payload(_fetch(get, f"{root}/v1/models"))
    models: list[ModelEntry] = []
    for m in listing.get("data") or []:
        if not isinstance(m, dict) or not str(m.get("id") or "").strip():
            continue
        max_len, ctx_len = _v1_model_windows(m)
        models.append(
            ModelEntry(
                id=str(m.get("id")).strip(),
                max_model_len=max_len,
                context_length=ctx_len,
                hf_id=str(m.get("root") or ""),
            )
        )
    health_loaded: bool | None = None
    health_model = ""
    try:
        health = _payload(_fetch(get, f"{root}/health"))
        if isinstance(health, dict):
            if isinstance(health.get("loaded"), bool):
                health_loaded = health["loaded"]
            health_model = str(health.get("model") or "").strip()
    except Exception:  # noqa: BLE001 — optional health check
        pass

    if health_loaded is not None and models:
        updated: list[ModelEntry] = []
        for m in models:
            if health_loaded:
                if health_model:
                    is_active = m.id == health_model or (bool(m.hf_id) and m.hf_id == health_model)
                    loaded_val: bool | None = is_active
                elif len(models) == 1:
                    loaded_val = True
                else:
                    # Multi-model listing with no active model named: honest None.
                    loaded_val = m.loaded
            else:
                if not health_model or m.id == health_model or (bool(m.hf_id) and m.hf_id == health_model):
                    loaded_val = False
                else:
                    loaded_val = m.loaded
            updated.append(m.model_copy(update={"loaded": loaded_val}))
        models = updated

    total_slots: int | None = None
    if (
        health_loaded is not False
        and models
        and any(m.loaded is not False for m in models)
    ):
        # Always probe /props for total_slots (and n_ctx fallback) whenever at
        # least one model may be active, even if max_model_len is already set.
        n_ctx, total_slots = _llamacpp_props(root, get)
        if n_ctx is not None:
            models = [
                m.model_copy(update={"context_length": n_ctx})
                if (m.loaded is not False and m.max_model_len is None and m.context_length is None)
                else m
                for m in models
            ]
    return _native_snapshot(node, models, total_slots=total_slots)


def _probe_llamacpp(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    single_model = False
    raw_models_rows: list[Any] | None = None
    try:
        raw_payload = _payload(_fetch(get, f"{root}/models"))
        models = llamacpp_models(raw_payload)
        if not models and isinstance(raw_payload.get("data"), list):
            raw_models_rows = raw_payload.get("data")
    except ProbeUnreachable as exc_models:
        models = []
        try:
            listing = _payload(_fetch(get, f"{root}/v1/models"))
        except ProbeUnreachable:
            raise exc_models from None
        raw_models_rows = listing.get("data") if isinstance(listing.get("data"), list) else []

    if not models and raw_models_rows:
        # Single-model llama-server exposes /models or /v1/models entries
        # without router "status" dicts; all listed models are loaded.
        single_model = True
        for m in raw_models_rows:
            if not isinstance(m, dict) or not str(m.get("id") or "").strip():
                continue
            max_len, ctx_len = _v1_model_windows(m)
            models.append(
                ModelEntry(
                    id=str(m.get("id")).strip(),
                    loaded=True,
                    max_model_len=max_len,
                    context_length=ctx_len,
                    hf_id=str(m.get("root") or ""),
                )
            )
    total_slots: int | None = None
    # Probe /props for total_slots (and n_ctx fallback) even when max_model_len
    # is already populated on /models or /v1/models.
    should_probe_props = bool(models) and any((m.loaded or single_model) for m in models)
    if should_probe_props:
        n_ctx, total_slots = _llamacpp_props(root, get)
        if n_ctx is not None:
            models = [
                ModelEntry(
                    id=m.id,
                    loaded=m.loaded,
                    size_bytes=m.size_bytes,
                    context_length=n_ctx if ((m.loaded or single_model) and m.context_length is None) else m.context_length,
                    parameter_size=m.parameter_size,
                    quantization=m.quantization,
                    max_model_len=m.max_model_len,
                    hf_id=m.hf_id,
                )
                for m in models
            ]
    return _native_snapshot(node, models, total_slots=total_slots)


def _probe_openai_compat(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """``/v1/models`` is all a generic OpenAI-compatible server owes us. When
    models report neither ``max_model_len`` nor ``context_length`` (e.g.
    single-model ``llama-server``), best-effort probe ``/props`` for ``n_ctx``
    and ``total_slots``.

    Never probes Ollama-style ``/api/...`` routes here (LM Studio's
    ``/api/v0/models`` fallback lives strictly in :func:`_probe_lmstudio`)."""
    listing = _payload(_fetch(get, f"{root}/v1/models"))
    models: list[ModelEntry] = []
    for m in listing.get("data") or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        max_len, ctx_len = _v1_model_windows(m)
        models.append(
            ModelEntry(
                id=str(m.get("id")),
                max_model_len=max_len,
                context_length=ctx_len,
                hf_id=str(m.get("root") or ""),
            )
        )
    total_slots: int | None = None
    if models and all(m.max_model_len is None and m.context_length is None for m in models):
        n_ctx, total_slots = _llamacpp_props(root, get)
        if n_ctx is not None:
            models = [
                ModelEntry(
                    id=m.id,
                    loaded=m.loaded,
                    size_bytes=m.size_bytes,
                    context_length=n_ctx,
                    parameter_size=m.parameter_size,
                    quantization=m.quantization,
                    max_model_len=m.max_model_len,
                    hf_id=m.hf_id,
                )
                for m in models
            ]
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=False,
        metrics_reason=(
            "This server exposes an OpenAI-compatible API but no Prometheus "
            "/metrics endpoint"
        ),
        metrics=None,
        rates=None,
        models=models,
        total_slots=total_slots,
    )


#: Sent on the Anthropic-compatible listing GET (the same value the chat
#: adapter and the "Fetch available models" probe send).
_ANTHROPIC_VERSION = "2023-06-01"


def _probe_anthropic(node: FleetNode, root: str, get: Getter) -> NodeSnapshot:
    """An Anthropic-compatible node (v1.329.0): ``GET /v1/models`` the
    Anthropic way, with the node's saved key when it has one (the gateway-key
    fix: ``probe_node`` adds ``x-api-key`` to every request). Such servers
    usually list their models only to a keyed caller, so a 401/403 is still a
    server that ANSWERED: the node is reachable and its model list is simply
    not readable from here (said in ``metrics_reason``, never shown as an
    empty list that means "no models"). Any other non-2xx, or no answer, is
    offline."""
    url = f"{root}/v1/models"
    try:
        resp = get(url, headers={"anthropic-version": _ANTHROPIC_VERSION})
    except Exception as exc:  # noqa: BLE001 — every transport failure is data
        raise ProbeUnreachable(_human_error(exc), str(exc)) from exc
    code = int(getattr(resp, "status_code", 0) or 0)
    reason = "This server speaks the Anthropic Messages API and has no metrics endpoint"
    models: list[ModelEntry] = []
    if code in (401, 403):
        reason = (
            "This server speaks the Anthropic Messages API; it lists its models "
            "only to a caller with the key, and has no metrics endpoint"
        )
    elif 200 <= code < 300:
        listing = _payload(resp)
        models = [
            ModelEntry(id=str(m.get("id")))
            for m in (listing.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        ]
    else:
        raise ProbeUnreachable(f"http {code}", f"{url} returned http {code}")
    return NodeSnapshot(
        node=node,
        status="online",
        evidence="direct",
        metrics_supported=False,
        metrics_reason=reason,
        metrics=None,
        rates=None,
        models=models,
    )


# --------------------------------------------------------------------------- #
# public probe
# --------------------------------------------------------------------------- #
def probe_node(
    node: FleetNode,
    *,
    get: Getter = _get,
    post: Poster | None = None,
    headers: dict[str, str] | None = None,
    metrics_memo: MetricsMemo | None = None,
) -> tuple[NodeSnapshot, list[FleetNode]]:
    """One sampling pass. Returns ``(snapshot, discovered_children)`` — children
    are only ever produced by a LiteLLM proxy, every other kind returns ``[]``.

    Any failure lands in :func:`_unreadable`, so an unreachable node can only
    come back with ``metrics=None`` / ``rates=None``.

    *headers* (the gateway-key fix) ride EVERY request of the pass: the node's
    saved key from ``FleetRegistry.headers_for`` (``fleet/endpoint_auth``).
    The sampler, the add-node route and the probe form pass them; a keyed
    proxy used to be asked with none, every 30 s, and answered 401.

    *metrics_memo* (the gateway-key review): the sampler's
    :class:`MetricsMemo`, so a proxy with no ``/metrics`` is not asked for it
    on every pass. None (every other caller) asks, as before.

    Second review F15: the pass asks no new question after
    :data:`PROBE_TOTAL_S`; a question it could not ask reads "timed out".
    """
    deadline = time.monotonic() + PROBE_TOTAL_S
    real_transport = get is _get
    get = _keyed(_within(get, deadline), headers)
    post_fn: Poster | None = None
    if post is not None:
        post_fn = _keyed_post(_within_post(post, deadline), headers)
    elif real_transport:
        post_fn = _keyed_post(_within_post(_post, deadline), headers)
    started = time.perf_counter()
    root = normalize_root(node.base_url)
    eff_dns = real_transport or _probe_dns_is_custom_stub()
    blocked_host = bool(root) and _is_blocked_probe_host(_url_host(root), resolve_dns=eff_dns)
    blocked_port = bool(root) and not blocked_host and _is_reserved_control_target(root, resolve_dns=eff_dns)
    blocked_target = blocked_host or blocked_port
    if not root or blocked_target or (node.parent_id and not _child_on_this_network(root)):
        # Second review F11 / C16-B4: a topology child's address is one a PROXY
        # wrote (its ``api_base``), so it is called only when it is on this
        # network and never cloud metadata/link-local. Any other child is
        # served at a remote provider through the proxy, exactly like a child
        # with no address, and is never called.
        if node.parent_id:
            return (
                NodeSnapshot(
                    node=node,
                    status="not-probeable",
                    evidence="proxy",
                    error="",
                    hint=_bind_hint(node),
                    metrics_supported=False,
                    metrics_reason=(
                        "It runs at a remote provider, so there is nothing "
                        "local to measure."
                    ),
                    metrics=None,
                    rates=None,
                    latency_ms=None,
                    sampled_at=time.time(),
                ),
                [],
            )
        if blocked_port:
            return _unreadable(node, "blocked reserved local control port", started), []
        if blocked_host:
            return _unreadable(node, "blocked metadata or link-local address", started), []
        return _unreadable(node, "no base_url configured", started), []

    children: list[FleetNode] = []
    try:
        if getattr(node, "protocol", "openai") == "anthropic" and node.kind in (
            "unknown",
            "openai-compat",
        ):
            # v1.329.0: a node that chats the Anthropic way is asked the
            # Anthropic way. A kind detection DID establish (Ollama, vLLM, a
            # LiteLLM proxy) keeps its own richer probe below.
            snap = _probe_anthropic(node, root, get)
        elif node.kind == "ollama":
            snap = _probe_ollama(node, root, get, post=post_fn, cache_show=real_transport)
        elif node.kind == "vllm":
            snap = _probe_vllm(node, root, get)
        elif node.kind == "litellm":
            snap, children = _probe_litellm(node, root, get, metrics_memo)
        elif node.kind == "lmstudio":
            snap = _probe_lmstudio(node, root, get)
        elif node.kind == "llamacpp":
            snap = _probe_llamacpp(node, root, get)
        elif node.kind == "omlx":
            snap = _probe_omlx(node, root, get)
        elif node.kind == "tensorfold":
            snap = _probe_tensorfold(node, root, get)
        elif node.kind == "strata":
            snap = _probe_strata(node, root, get)
        elif node.kind == "openai-compat":
            snap = _probe_openai_compat(node, root, get)
        else:
            # Kind not established yet (a fresh topology child). We still have
            # to answer "can this machine reach it at all?" — that reachability
            # question is what produces the not-probeable state and its hint.
            snap = _probe_openai_compat(node, root, get)
            snap.metrics_reason = (
                "The server type is not known yet, so only a basic check runs."
            )
    except ProbeUnreachable as exc:
        return _unreadable(node, exc.phrase, started), []
    snap.latency_ms = _elapsed_ms(started)
    snap.sampled_at = time.time()
    return snap, children


def litellm_child_health(
    node: FleetNode, *, get: Getter = _get, headers: dict[str, str] | None = None
) -> dict[str, str]:
    """``{child_id: healthy|unhealthy|unknown}`` for one LiteLLM proxy.

    ``NodeSnapshot.proxy_health`` lives on the CHILD's snapshot, but only the
    parent can learn it (``/health`` is a proxy endpoint). The sampler applies
    this map onto child snapshots after probing the parent. Every request
    carries *headers* (the proxy's saved key), like :func:`probe_node`, and
    the same total time limit (second review F15).
    """
    real_transport = get is _get
    get = _keyed(_within(get, time.monotonic() + PROBE_TOTAL_S), headers)
    root = normalize_root(node.base_url)
    if not root or _is_blocked_probe_url(
        root, resolve_dns=(real_transport or _probe_dns_is_custom_stub())
    ):
        return {}
    try:
        info = _payload(_fetch(get, f"{root}/model/info"))
    except ProbeUnreachable:
        return {}
    healthy_ids, healthy_models, unhealthy_ids, unhealthy_models = _health_sets(
        root, get
    )
    out: dict[str, str] = {}
    for entry in info.get("data") or []:
        if not isinstance(entry, dict):
            continue
        alias = str(entry.get("model_name") or "").strip()
        if not alias:
            continue
        model = str((entry.get("litellm_params") or {}).get("model") or "")
        model_id = str((entry.get("model_info") or {}).get("id") or "")
        child_id = f"{node.id}-{_slug(alias)}"
        if model_id in healthy_ids or model in healthy_models:
            out[child_id] = "healthy"
        elif model_id in unhealthy_ids or model in unhealthy_models:
            out[child_id] = "unhealthy"
        else:
            out[child_id] = "unknown"
    return out
