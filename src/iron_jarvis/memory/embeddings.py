"""Text embeddings (§22 retrieval — Total Recall).

Two embedders implement the :class:`Embedder` protocol:

* :class:`MockEmbedder` — deterministic, network-free, offline-safe. Tokens are
  hashed into a fixed number of buckets and the vector is L2-normalized, so:
  identical text always yields one vector, and texts that share tokens land
  closer together under cosine similarity. This is the always-available fallback.
* :class:`OllamaEmbedder` — a REAL local embedding model served by Ollama
  (default ``nomic-embed-text``). It calls the local embeddings endpoint over a
  short-timeout ``httpx`` request and raises a clean, catchable
  :class:`EmbedderError` on ANY failure (unreachable / timeout / non-200 / parse).

:func:`build_embedder` is the single factory the rest of the system uses: for
``provider`` ``"ollama"``/``"auto"`` it probes the local server once and returns an
:class:`OllamaEmbedder` only when reachable, otherwise it silently falls back to
the :class:`MockEmbedder`. When an ``engine`` is supplied the chosen embedder is
wrapped in a :class:`CachingEmbedder` so vectors persist across restarts.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from collections import OrderedDict
from typing import Any, Protocol, runtime_checkable

# Importing the cache module registers EmbeddingRecord on SQLModel.metadata BEFORE
# init_db runs (the platform imports this module early). Keep this import here so
# the persistent embedding table exists wherever embeddings are used.
from .embedding_cache import EmbeddingRecord, EmbeddingStore  # noqa: F401

EMBED_DIM = 64
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CODE_TOKEN_RE = re.compile(r"(?<![a-z0-9])[a-z0-9]+(?:-[a-z0-9]+)+(?![a-z0-9])")

#: Common English stopwords stripped by :class:`MockEmbedder` so high-frequency
#: function words ("the", "is", "for", "what", "in", "this") never drown exact
#: client/code/fact tokens (H8).
_MOCK_STOPWORDS: frozenset[str] = frozenset(
    """a about all am an and any are as at be been being both but by can could
    did do does doing down each few for from further get got had has have having
    he her here hers herself him himself his how i if in into is it its itself
    just me more most my myself no nor not now of off on once only or other our
    ours ourselves out over own please same she should show so some such tell
    than that the their theirs them themselves then there these they this those
    through to too under until up us very was we were what whats when where
    which while who whom why will with would you your yours yourself yourselves""".split()
)


def _mock_content_tokens(text: str) -> list[str]:
    """Extract informative tokens for offline lexical hashing (H8): preserves
    hyphenated form/id codes (``k-1``, ``w-2``, ``1120-s``, ``82-4193021``)
    alongside non-stopword terms; falls back to raw tokens when a string holds
    only stopwords so short probes never embed to the zero vector."""
    low = (text or "").lower()
    codes = [
        m.group(0)
        for m in _CODE_TOKEN_RE.finditer(low)
        if any(len(p) == 1 or any(ch.isdigit() for ch in p) for p in m.group(0).split("-"))
    ]
    raw = _TOKEN_RE.findall(low)
    filtered = [t for t in raw if t not in _MOCK_STOPWORDS and (len(t) >= 2 or t.isdigit())]
    tokens = codes + filtered
    return tokens if tokens else raw

#: Default local embedding model served by Ollama.
DEFAULT_OLLAMA_EMBED_MODEL = "nomic-embed-text"
#: Short timeouts keep a missing/slow server from ever stalling a search or boot.
_EMBED_TIMEOUT = 10.0
_PROBE_TIMEOUT = 2.0

from ..core.logging import get_logger

_log = get_logger("embeddings")


@runtime_checkable
class Embedder(Protocol):
    """Anything that turns text into a fixed-length vector (§22)."""

    def embed(self, text: str) -> list[float]:
        ...


class EmbedderError(RuntimeError):
    """Raised by a real embedder when it cannot produce a vector (catchable)."""


def _validate_vector(vec: Any, label: str) -> list[float]:
    """Validate that *vec* is a non-empty list of finite numeric (non-bool)
    floats, raising :class:`EmbedderError` otherwise (C14-B11)."""
    if not isinstance(vec, list) or not vec:
        raise EmbedderError(f"{label}: missing/empty embedding vector")
    out: list[float] = []
    for x in vec:
        if isinstance(x, bool):
            raise EmbedderError(f"{label}: boolean value in embedding vector")
        try:
            val = float(x)
        except (TypeError, ValueError) as exc:
            raise EmbedderError(f"{label}: non-numeric vector: {exc}") from exc
        if not math.isfinite(val):
            raise EmbedderError(f"{label}: non-finite value in embedding vector")
        out.append(val)
    return out


class MockEmbedder:
    """Deterministic feature-hashing embedder; offline, no network (§22).

    H8 / PERF-7: strips English stopwords, preserves hyphenated tax/form/id
    codes (``K-1``, ``W-2``, ``82-4193021``) with boosted weight, keeps
    unsigned buckets (100% cosine-compatible with persisted ``v1.830.0``
    64-dim ``model="mock"`` vectors across ``ProjectKnowledge`` and
    ``MemoryRecord`` on upgrade), and avoids importing ``numpy`` on daemon
    boot (pure stdlib math)."""

    #: Embedder identity used as a cache key (vectors of different models differ
    #: in meaning AND dimensionality, so they must never be mixed in the cache).
    model = "mock"

    def __init__(self, dim: int = EMBED_DIM) -> None:
        self.dim = dim

    def _tokens(self, text: str) -> list[str]:
        return _mock_content_tokens(text)

    def embed(self, text: str) -> list[float]:
        """Hash informative tokens into unsigned buckets, then L2-normalize."""
        dim = self.dim
        vec = [0.0] * dim
        for token in self._tokens(text):
            digest = hashlib.sha1(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:8], "big") % dim
            weight = 1.5 if ("-" in token or any(ch.isdigit() for ch in token)) else 1.0
            vec[bucket] += weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            inv = 1.0 / norm
            vec = [v * inv for v in vec]
        return vec

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


#: Ollama hosts proven to lack the modern ``/api/embed`` endpoint (older
#: Ollama releases before 0.2.x); remembered per process so we fall back to
#: ``/api/embeddings`` without repeating a 404 round-trip.
_LEGACY_OLLAMA_EMBED_HOSTS: set[str] = set()


def _resolve_upstream_place(
    upstream_place: Any,
    base_url: str,
    model: str,
    *,
    fail_closed: bool = True,
) -> str | None:
    """Resolve an embedder's ``_upstream_place`` value (``None``, a
    ``"local"``/``"cloud"`` string, or a callable ``(base_url, model)`` /
    ``(model,)``) into ``"local"``, ``"cloud"``, or ``None`` (C21-B1).

    When *fail_closed* is True, callable errors or unexpected values return
    ``"cloud"``. When False, exceptions propagate so callers can distinguish an
    unverifiable oracle from an explicit ``"cloud"`` verdict.
    """
    if upstream_place is None:
        return None
    if isinstance(upstream_place, str):
        low = upstream_place.strip().lower()
        if not low:
            return None
        return "local" if low == "local" else "cloud"
    if callable(upstream_place):
        try:
            try:
                raw = upstream_place(base_url, model)
            except TypeError:
                raw = upstream_place(model)
        except Exception:  # noqa: BLE001 — fail closed when requested
            if fail_closed:
                return "cloud"
            raise
        if raw is None:
            return None
        if isinstance(raw, str):
            low = raw.strip().lower()
            if not low:
                return None
            return "local" if low == "local" else "cloud"
        return "cloud"
    return "cloud"


def _check_embedder_egress(
    base_url: str,
    model: str,
    upstream_place: Any,
    label: str,
    *,
    owns_http: bool = False,
) -> None:
    """Enforce baseline SSRF safety (IMDS, link-local, unspecified/multicast,
    reserved loopback control ports — even when Local-only is off, C22-B2) plus
    Local-only egress (private host, non-cloud model name, and proxy upstream
    locality when an upstream oracle is available)."""
    from urllib.parse import urlsplit

    from ..core import http as _http
    from ..fleet.library import is_cloud_name
    from ..fleet.probes import (
        _is_blocked_probe_url,
        _probe_dns_guard_active,
        _probe_dns_is_custom_stub,
    )
    from ..providers import egress as _egress

    raw_url = str(base_url or "").strip()
    if (
        not raw_url
        or "\\" in raw_url
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw_url)
    ):
        raise EmbedderError(f"{label}: invalid endpoint address")
    try:
        parsed_u = urlsplit(raw_url)
        _ = parsed_u.port
        scheme_u = (parsed_u.scheme or "").lower()
        host_u = parsed_u.hostname
    except ValueError as exc:
        raise EmbedderError(f"{label}: invalid endpoint address") from exc
    if scheme_u not in ("http", "https") or not host_u:
        raise EmbedderError(f"{label}: endpoint address must use http:// or https://")

    eff_dns = False
    if _probe_dns_is_custom_stub():
        eff_dns = True
    elif owns_http and not _probe_dns_guard_active():
        import httpx as _httpx

        eff_dns = (
            getattr(_http.client, "__module__", "") == "iron_jarvis.core.http"
            and getattr(_httpx.Client, "__module__", "").startswith("httpx")
        )
    if _is_blocked_probe_url(raw_url, resolve_dns=eff_dns):
        raise EmbedderError(
            f"{label}: endpoint targets a blocked metadata, link-local, or reserved control address"
        )

    sc = _egress.current_scope()
    if not (sc.on or sc.unread):
        return
    if not _egress.private_host(base_url):
        raise EmbedderError(
            f"this chat is local only and the {label} is not on this"
            " network, so nothing was sent to it"
        )
    if is_cloud_name(model):
        raise EmbedderError(
            f"this chat is local only and the model {model!r}"
            " runs on a cloud service, so nothing was sent to it"
        )
    if upstream_place is not None:
        try:
            place = _resolve_upstream_place(
                upstream_place, base_url, model, fail_closed=False
            )
        except Exception as exc:  # noqa: BLE001 — fail closed
            raise EmbedderError(
                f"this chat is local only and the {label}'s upstream"
                " could not be verified, so nothing was sent to it"
            ) from exc
        if place == "cloud":
            raise EmbedderError(
                f"this chat is local only and the {label} routes"
                f" {model!r} to a cloud service, so nothing was sent to it"
            )


class OllamaEmbedder:
    """Real local embeddings via an Ollama server (network optional, fail-loud).

    Calls Ollama's modern ``POST {base_url}/api/embed`` (with automatic
    fallback to legacy ``/api/embeddings`` on older servers) and returns the
    embedding vector. On ANY failure — connection error, timeout, non-200
    status, or an unparseable/empty body — it raises :class:`EmbedderError`
    so the caller (the :func:`build_embedder` factory, or a wrapping cache) can
    fall back to the offline :class:`MockEmbedder`. The HTTP client is injectable
    so tests never touch the network.
    """

    def __init__(
        self,
        base_url: str,
        model: str = DEFAULT_OLLAMA_EMBED_MODEL,
        *,
        timeout: float = _EMBED_TIMEOUT,
        http: Any = None,
        upstream_place: Any = None,
    ) -> None:
        # Normalize to the Ollama HOST ROOT: ollama_base_url is often the chat
        # endpoint (".../v1"); the native embeddings API lives at /api/embeddings
        # off the host, so strip a trailing "/v1" before appending.
        self.base_url = _ollama_host_root(base_url)
        self.model = model
        self.timeout = timeout
        self._http = http  # injectable httpx.Client-like object
        self._upstream_place = upstream_place
        self._client_lock = threading.Lock()

    def _client(self) -> Any:
        if self._http is None:
            with self._client_lock:
                if self._http is None:
                    import httpx  # lazy: keep the import cost off the offline path

                    from ..core import http as _http

                    try:
                        self._http = _http.client(
                            timeout=self.timeout,
                            follow_redirects=False,
                            trust_env=False,
                        )
                    except TypeError:
                        if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                            raise
                        self._http = httpx.Client(timeout=self.timeout)
        return self._http

    @staticmethod
    def _safe_err(exc: BaseException) -> str:
        from ..detections.redact import mask as redact_mask

        return redact_mask(str(exc or ""))[:300]

    def _check_egress(self) -> None:
        _check_embedder_egress(
            self.base_url,
            self.model,
            self._upstream_place,
            "embedding server",
            owns_http=self._http is None,
        )

    def embed(self, text: str) -> list[float]:
        # LOCAL ONLY (v1.332.0): an embedding request carries the text itself
        # (a chat's question, an attachment's chunk). Under a local-only
        # chat's scope it is never sent to a server off this network: it is
        # refused HERE, at the one embedder that touches the network, as an
        # EmbedderError, so every grounding caller takes its existing no-vector
        # path (lexical scoring, or that store answers nothing). A cached
        # vector (CachingEmbedder) still serves: it never leaves the PC.
        self._check_egress()
        use_legacy = self.base_url in _LEGACY_OLLAMA_EMBED_HOSTS
        url = f"{self.base_url}/api/embeddings" if use_legacy else f"{self.base_url}/api/embed"
        body = {"model": self.model, "prompt": text} if use_legacy else {"model": self.model, "input": text}
        try:
            resp = self._client().post(url, json=body)
        except Exception as exc:  # connection error / timeout / DNS / etc.
            raise EmbedderError(f"ollama embeddings request failed: {self._safe_err(exc)}") from exc
        status = getattr(resp, "status_code", 0)
        if not use_legacy and status in (404, 405):
            # Only remember legacy when the endpoint itself is absent (not model-not-found).
            # Try legacy /api/embeddings once; if it succeeds, remember this host as legacy.
            try:
                legacy_resp = self._client().post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self.model, "prompt": text},
                )
            except Exception as exc:
                raise EmbedderError(f"ollama embeddings request failed: {self._safe_err(exc)}") from exc
            legacy_status = getattr(legacy_resp, "status_code", 0)
            if legacy_status == 200:
                _LEGACY_OLLAMA_EMBED_HOSTS.add(self.base_url)
                resp = legacy_resp
                status = legacy_status
            else:
                status = legacy_status
        if status != 200:
            raise EmbedderError(f"ollama embeddings returned HTTP {status}")
        try:
            data = resp.json()
        except Exception as exc:
            raise EmbedderError(f"ollama embeddings: bad JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise EmbedderError("ollama embeddings: expected JSON object")
        # /api/embeddings -> {"embedding": [...]}; /api/embed -> {"embeddings": [[...]]}.
        vec = data.get("embedding")
        if vec is None:
            embeddings = data.get("embeddings")
            if isinstance(embeddings, list) and embeddings:
                vec = embeddings[0]
        if not isinstance(vec, list) or not vec:
            raise EmbedderError("ollama embeddings: missing/empty 'embedding'")
        return _validate_vector(vec, "ollama embeddings")

    def embed_many(self, texts: list[str], *, batch_size: int = 32) -> list[list[float]]:
        """Batch embed texts via Ollama's ``/api/embed`` (array ``input``) in
        chunks of ``batch_size``, falling back to legacy ``/api/embeddings`` on
        404/405. Enforces the same Local-only egress check before any POST."""
        if not texts:
            return []
        if len(texts) == 1:
            return [self.embed(texts[0])]
        self._check_egress()
        if self.base_url in _LEGACY_OLLAMA_EMBED_HOSTS:
            return [self.embed(t) for t in texts]
        out: list[list[float]] = []
        step = max(1, int(batch_size))
        for start in range(0, len(texts), step):
            chunk = texts[start : start + step]
            try:
                resp = self._client().post(
                    f"{self.base_url}/api/embed",
                    json={"model": self.model, "input": chunk},
                )
            except Exception as exc:
                raise EmbedderError(f"ollama embeddings request failed: {self._safe_err(exc)}") from exc
            status = getattr(resp, "status_code", 0)
            if status in (404, 405):
                # Older Ollama without /api/embed: probe first item on legacy endpoint.
                first_vec = self.embed(chunk[0])
                out.append(first_vec)
                for t in chunk[1:]:
                    out.append(self.embed(t))
                for t in texts[start + step :]:
                    out.append(self.embed(t))
                return out
            if status != 200:
                raise EmbedderError(f"ollama embeddings returned HTTP {status}")
            try:
                data = resp.json()
            except Exception as exc:
                raise EmbedderError(f"ollama embeddings: bad JSON: {exc}") from exc
            if not isinstance(data, dict):
                raise EmbedderError("ollama embeddings: expected JSON object")
            vecs = data.get("embeddings")
            if not isinstance(vecs, list) or len(vecs) != len(chunk):
                raise EmbedderError("ollama embeddings: unexpected batch response")
            for vec in vecs:
                if not isinstance(vec, list) or not vec:
                    raise EmbedderError("ollama embeddings: empty vector in batch")
                out.append(_validate_vector(vec, "ollama embeddings"))
        return out


class OpenAICompatEmbedder:
    """A search model on a model server that is not Ollama (next leaps 16-a):
    LM Studio, vLLM, a LiteLLM proxy, llama.cpp's server — anything that
    answers ``POST {root}/v1/embeddings`` with ``{"model", "input"}`` ->
    ``{"data": [{"embedding": [...]}]}``.

    The same contract as :class:`OllamaEmbedder`: ANY failure is a clean
    :class:`EmbedderError`, and under a Local only chat's scope a server off
    this network is refused before anything is sent (16-a never offers one,
    so this is the second line). ``headers`` are the saved server's own key
    headers (``fleet.library.auth_headers``), never logged."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        headers: "dict[str, str] | None" = None,
        timeout: float = _EMBED_TIMEOUT,
        http: Any = None,
        upstream_place: Any = None,
        max_response_bytes: int | None = None,
    ) -> None:
        self.base_url = _openai_root(base_url)
        self.model = model
        self.timeout = timeout
        self._headers = dict(headers or {})
        self._http = http
        self._upstream_place = upstream_place
        self._max_response_bytes = max_response_bytes
        self._client_lock = threading.Lock()

    def _client(self) -> Any:
        if self._http is None:
            with self._client_lock:
                if self._http is None:
                    import httpx  # lazy: keep the import cost off the offline path

                    from ..core import http as _http

                    try:
                        self._http = _http.client(
                            timeout=self.timeout,
                            follow_redirects=False,
                            trust_env=False,
                        )
                    except TypeError:
                        if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                            raise
                        self._http = httpx.Client(timeout=self.timeout)
        return self._http

    def _check_egress(self) -> None:
        _check_embedder_egress(
            self.base_url,
            self.model,
            self._upstream_place,
            "search model's server",
            owns_http=self._http is None,
        )

    def _post_embeddings_json(self, url: str, body: dict[str, Any]) -> Any:
        """POST an embeddings request with bounded streaming + incremental zlib
        decompression protection when ``max_response_bytes`` is set (C22-B2)."""
        import json as _json

        client = self._client()
        limit = self._max_response_bytes
        stream_fn = getattr(client, "stream", None)
        use_stream = (
            limit is not None
            and callable(stream_fn)
            and str(getattr(type(client), "__module__", "") or "").startswith("httpx")
        )
        if use_stream:
            from ..fleet.probes import _probe_headers, _read_bounded_raw_bytes

            try:
                with client.stream(
                    "POST", url, json=body, headers=_probe_headers(self._headers)
                ) as resp:
                    status = getattr(resp, "status_code", 0)
                    if status != 200:
                        raise EmbedderError(f"the search model's server answered HTTP {status}")
                    raw_bytes = _read_bounded_raw_bytes(resp, limit)
            except EmbedderError:
                raise
            except ValueError as exc:
                raise EmbedderError(
                    "the search model's server sent an answer that exceeded size limits"
                ) from exc
            except Exception as exc:  # noqa: BLE001 — connection error / timeout / DNS
                raise EmbedderError(
                    f"the search model's server did not answer: {type(exc).__name__}"
                ) from exc
            try:
                return _json.loads(raw_bytes.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise EmbedderError(
                    "the search model's server sent an answer it could not read"
                ) from exc

        try:
            resp = client.post(url, json=body, headers=self._headers)
        except Exception as exc:  # noqa: BLE001 — connection error / timeout / DNS
            raise EmbedderError(
                f"the search model's server did not answer: {type(exc).__name__}"
            ) from exc
        status = getattr(resp, "status_code", 0)
        if status != 200:
            raise EmbedderError(f"the search model's server answered HTTP {status}")
        if limit is not None:
            hdrs = getattr(resp, "headers", None)
            if hdrs is not None and hasattr(hdrs, "get"):
                cl = str(hdrs.get("content-length") or "").strip()
                if cl.isdigit() and int(cl) > limit:
                    raise EmbedderError(
                        "the search model's server sent an answer that exceeded size limits"
                    )
            raw_content = getattr(resp, "content", None)
            if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > limit:
                raise EmbedderError(
                    "the search model's server sent an answer that exceeded size limits"
                )
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise EmbedderError(
                "the search model's server sent an answer it could not read"
            ) from exc

    def embed(self, text: str) -> list[float]:
        self._check_egress()
        url = f"{self.base_url}/v1/embeddings"
        data = self._post_embeddings_json(url, {"model": self.model, "input": text})
        try:
            if not isinstance(data, dict):
                raise TypeError("expected JSON object")
            rows = data.get("data")
            first = rows[0] if isinstance(rows, list) and rows else {}
            if not isinstance(first, dict):
                raise TypeError("expected row object")
            vec = first.get("embedding")
        except Exception as exc:  # noqa: BLE001
            raise EmbedderError("the search model's server sent an answer it could not read") from exc
        if not isinstance(vec, list) or not vec:
            raise EmbedderError("the search model's server sent no vector")
        return _validate_vector(vec, "the search model's server")

    def embed_many(self, texts: list[str], *, batch_size: int = 32) -> list[list[float]]:
        if not texts:
            return []
        if len(texts) == 1:
            return [self.embed(texts[0])]
        self._check_egress()
        url = f"{self.base_url}/v1/embeddings"
        out: list[list[float]] = []
        step = max(1, int(batch_size))
        for start in range(0, len(texts), step):
            chunk = texts[start : start + step]
            payload = self._post_embeddings_json(url, {"model": self.model, "input": chunk})
            try:
                if not isinstance(payload, dict):
                    raise TypeError("expected JSON object")
                rows = payload.get("data") or []
            except Exception as exc:  # noqa: BLE001
                raise EmbedderError("the search model's server sent an answer it could not read") from exc
            if not isinstance(rows, list) or len(rows) != len(chunk):
                raise EmbedderError("the search model's server sent an unexpected batch size")

            def _row_idx(pos_row: tuple[int, Any]) -> int:
                pos, row = pos_row
                if not isinstance(row, dict):
                    return pos
                idx = row.get("index")
                if isinstance(idx, bool) or idx is None:
                    return pos
                if isinstance(idx, int):
                    return idx
                try:
                    return int(idx)
                except (TypeError, ValueError):
                    return pos

            rows = [r for _, r in sorted(enumerate(rows), key=_row_idx)]
            for row in rows:
                if not isinstance(row, dict):
                    raise EmbedderError("the search model's server sent an answer it could not read")
                vec = row.get("embedding")
                if not isinstance(vec, list) or not vec:
                    raise EmbedderError("the search model's server sent no vector")
                out.append(_validate_vector(vec, "the search model's server"))
        return out


def _strip_endpoint_root(base_url: str) -> str:
    """Strip common OpenAI/Ollama path suffixes so ``/v1``, ``/v1/chat/completions``,
    ``/v1/embeddings``, ``/chat/completions``, ``/embeddings``, ``/api/embed``,
    and ``/api/embeddings`` all normalize to the same server root (C7-B11)."""
    u = (base_url or "").strip().rstrip("/")
    for suffix in (
        "/v1/chat/completions",
        "/v1/embeddings",
        "/chat/completions",
        "/embeddings",
        "/api/embed",
        "/api/embeddings",
        "/v1",
    ):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
    return u


def _openai_root(base_url: str) -> str:
    """The server root with trailing API paths taken off (the embeddings path
    adds ``/v1/embeddings`` back), so a chat address (``…/v1`` or
    ``…/v1/chat/completions``) and a bare one both work."""
    return _strip_endpoint_root(base_url)


class SwitchableEmbedder:
    """THE one embedder every consumer holds (next leaps 16-a): it hands each
    call to the CURRENT base, and :meth:`switch` changes the base for every
    consumer at once, with no restart.

    ``model`` and ``embed`` read the current base under a lock, and
    :meth:`current` hands back the base itself so a caller that must stamp a
    vector with the model that MADE it (:func:`embed_with_model`, the cache)
    reads both from one base: a switch between reading the name and embedding
    can never file one model's vector under the other's name.

    ``where`` is the address the current base sends text to ("" for the
    stand-in, which sends nothing); ``held`` is the model the owner chose when
    the base is the stand-in because that model is not in use yet, and
    ``held_why`` says why (``memory/meaning``: not tried yet, did not answer,
    could not be used; "" with nothing held), so the words never claim a
    probe that was not made."""

    def __init__(self, base: Embedder, *, held: str = "", held_why: str = "") -> None:
        import threading

        self._lock = threading.Lock()
        self._base: Embedder = base
        self._gen: int = 0
        self._upstream_place: Any = None
        self.held = held
        self.held_why = held_why if held else ""

    def set_upstream_place(self, fn: Any) -> None:
        """Attach a proxy upstream-locality oracle to the current and any
        future switched base embedder."""
        with self._lock:
            self._upstream_place = fn
            if hasattr(self._base, "_upstream_place") and getattr(self._base, "_upstream_place", None) is None:
                self._base._upstream_place = fn  # type: ignore[attr-defined]

    def current(self) -> Embedder:
        with self._lock:
            return self._base

    def current_with_gen(self) -> tuple[Embedder, int]:
        """Atomically read the active base embedder and its switch generation."""
        with self._lock:
            return self._base, self._gen

    def switch(self, base: Embedder, *, held: str = "", held_why: str = "") -> Embedder:
        """Make *base* the one every consumer uses; returns the old one."""
        with self._lock:
            if (
                self._upstream_place is not None
                and hasattr(base, "_upstream_place")
                and getattr(base, "_upstream_place", None) is None
            ):
                base._upstream_place = self._upstream_place  # type: ignore[attr-defined]
            old, self._base = self._base, base
            self._gen += 1
            self.held = held
            self.held_why = held_why if held else ""
        return old

    def tried(self, held: str, why: str) -> bool:
        """The held model *held* was tried and is still not in use: record
        *why*. Only while that same model is held (a switch made meanwhile
        wins). True when it was recorded."""
        with self._lock:
            if not held or self.held != held:
                return False
            self.held_why = why
            return True

    @property
    def model(self) -> str:
        return str(getattr(self.current(), "model", "") or "")

    @property
    def where(self) -> str:
        return str(getattr(self.current(), "base_url", "") or "")

    def embed(self, text: str) -> list[float]:
        return self.current().embed(text)

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        base = self.current()
        em = getattr(base, "embed_many", None)
        if callable(em):
            return list(em(texts))
        return [base.embed(t) for t in texts]

    def embed_many_tagged(self, texts: list[str]) -> tuple[list[list[float]], str]:
        base = self.current()
        model = str(getattr(base, "model", "") or "")
        em = getattr(base, "embed_many", None)
        if callable(em):
            return [list(v) for v in em(texts)], model
        return [list(base.embed(t)) for t in texts], model


def embed_with_model(embedder: Any, text: str) -> tuple[list[float], str]:
    """``(vector, the model that made it)`` from ONE base (16-a). An embedder
    that can switch is read once (:meth:`SwitchableEmbedder.current`, or the
    cache's ``embed_tagged``); any other gives ``embed`` and its ``model``."""
    tagged = getattr(embedder, "embed_tagged", None)
    if callable(tagged):
        vec, model = tagged(text)
        return list(vec), str(model or "")
    current = getattr(embedder, "current", None)
    if callable(current):
        base = current()
        return list(base.embed(text)), str(getattr(base, "model", "") or "")
    return list(embedder.embed(text)), str(getattr(embedder, "model", "") or "")


def embed_query_with_model(embedder: Any, text: str) -> tuple[list[float], str]:
    """Embed a transient search QUERY via single-flight in-memory LRU when
    supported (``persist=False`` — never pollutes durable ``EmbeddingRecord``),
    falling back transparently to :func:`embed_with_model`."""
    qt = getattr(embedder, "embed_query_tagged", None)
    if callable(qt):
        vec, model = qt(text)
        return list(vec), str(model or "")
    eq = getattr(embedder, "embed_query", None)
    if callable(eq):
        return list(eq(text)), str(getattr(embedder, "model", "") or "")
    return embed_with_model(embedder, text)


def embed_many_with_model(
    embedder: Any, texts: list[str]
) -> tuple[list[list[float]], str]:
    """Batch-embed *texts* from ONE base, returning ``(vectors, model)``."""
    if not texts:
        return [], str(getattr(embedder, "model", "") or "")
    emt = getattr(embedder, "embed_many_tagged", None)
    if callable(emt):
        vecs, model = emt(texts)
        return [list(v) for v in vecs], str(model or "")
    current = getattr(embedder, "current", None)
    if callable(current):
        base = current()
        em = getattr(base, "embed_many", None)
        vecs = list(em(texts)) if callable(em) else [base.embed(t) for t in texts]
        return [list(v) for v in vecs], str(getattr(base, "model", "") or "")
    em = getattr(embedder, "embed_many", None)
    vecs = list(em(texts)) if callable(em) else [embedder.embed(t) for t in texts]
    return [list(v) for v in vecs], str(getattr(embedder, "model", "") or "")


#: Bounded per-instance query LRU size (never written to SQLite EmbeddingRecord).
_QUERY_LRU_MAX = 256


class _InFlightQuery:
    __slots__ = ("event", "vec", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.vec: tuple[float, ...] | None = None
        self.error: BaseException | None = None


class CachingEmbedder:
    """Wrap a base embedder with the persistent :class:`EmbeddingStore`.

    Transparent: it implements ``embed(text)`` so it drops straight into
    filesearch/ltm. Vectors are keyed by the base embedder's ``model`` so a
    cache built under one model is never reused under another.

    16-a: the model name is read AT CALL TIME from the base (a
    :class:`SwitchableEmbedder` changes it with no restart), and one call
    reads the name and embeds through the SAME base, so the cache keeps two
    models' vectors apart even while a switch happens. An explicit ``model``
    still pins the name (a caller that wants one fixed identity).

    ``embed_query`` / ``embed_query_tagged`` (``persist=False``): single-flight
    instance-level LRU for transient search queries so parallel fan-out never
    stampedes Ollama and conversational queries never pollute the durable
    ``EmbeddingRecord`` table (leaving ``embed()`` durable for files/vaults).
    """

    def __init__(self, base: Embedder, engine: Any, *, model: str | None = None) -> None:
        self.base = base
        self.engine = engine
        self._model = model or ""
        self.store = EmbeddingStore(engine)
        self._q_lock = threading.Lock()
        self._q_cache: OrderedDict[tuple[str, str, tuple[int, int, str]], tuple[float, ...]] = OrderedDict()
        # In-flight coalescing is scoped by (model, text, backend_token, local_only_on)
        # so a LOCAL_ONLY refusal or a SwitchableEmbedder.switch() to a different
        # backend sharing the same model alias never poisons cached query vectors (C7-B11).
        self._q_inflight: dict[tuple[str, str, tuple[int, int, str], bool], _InFlightQuery] = {}

    def _base_and_gen(self) -> tuple[Embedder, int]:
        cwg = getattr(self.base, "current_with_gen", None)
        if callable(cwg):
            return cwg()
        current = getattr(self.base, "current", None)
        base = current() if callable(current) else self.base
        return base, int(getattr(self.base, "_gen", 0))

    def _base_now(self) -> Embedder:
        return self._base_and_gen()[0]

    @property
    def model(self) -> str:
        if self._model:
            return self._model
        return str(getattr(self._base_now(), "model", "mock") or "mock")

    @property
    def where(self) -> str:
        return str(getattr(self._base_now(), "base_url", "") or "")

    def current(self) -> Embedder:
        return self._base_now()

    def set_upstream_place(self, fn: Any) -> None:
        setter = getattr(self.base, "set_upstream_place", None)
        if callable(setter):
            setter(fn)
        elif hasattr(self.base, "_upstream_place") and getattr(self.base, "_upstream_place", None) is None:
            self.base._upstream_place = fn  # type: ignore[attr-defined]

    def embed_tagged(self, text: str) -> tuple[list[float], str]:
        base = self._base_now()
        model = self._model or str(getattr(base, "model", "mock") or "mock")
        try:
            cached = self.store.get(text, model=model)
        except Exception:
            cached = None
        if cached is not None:
            try:
                return _validate_vector(list(cached), "embedding cache"), model
            except EmbedderError:
                pass
        raw = base.embed(text)
        vec = _validate_vector(list(raw) if isinstance(raw, (list, tuple)) else raw, "embedder")
        try:
            self.store.put(text, vec, model=model)
        except Exception:
            pass
        return vec, model

    def embed(self, text: str) -> list[float]:
        return self.embed_tagged(text)[0]

    def embed_many_tagged(self, texts: list[str]) -> tuple[list[list[float]], str]:
        base = self._base_now()
        model = self._model or str(getattr(base, "model", "mock") or "mock")
        if not texts:
            return [], model
        try:
            raw_hits = self.store.get_many(texts, model=model)
        except Exception:
            raw_hits = [None] * len(texts)
        hits: list[list[float] | None] = []
        for hv in raw_hits:
            if hv is None:
                hits.append(None)
            else:
                try:
                    hits.append(_validate_vector(list(hv), "embedding cache"))
                except EmbedderError:
                    hits.append(None)
        miss_indices = [i for i, v in enumerate(hits) if v is None]
        if miss_indices:
            # Deduplicate identical missing texts before calling the embedder.
            unique_texts: list[str] = []
            text_to_pos: dict[str, int] = {}
            for i in miss_indices:
                t = texts[i]
                if t not in text_to_pos:
                    text_to_pos[t] = len(unique_texts)
                    unique_texts.append(t)
            em = getattr(base, "embed_many", None)
            raw_computed = (
                list(em(unique_texts))
                if callable(em)
                else [base.embed(t) for t in unique_texts]
            )
            computed = [
                _validate_vector(list(v) if isinstance(v, (list, tuple)) else v, "embedder")
                for v in raw_computed
            ]
            try:
                self.store.put_many(unique_texts, computed, model=model)
            except Exception:
                pass
            for i in miss_indices:
                hits[i] = list(computed[text_to_pos[texts[i]]])
        return [list(v) for v in hits], model  # type: ignore[arg-type]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        return self.embed_many_tagged(texts)[0]

    def embed_query_tagged(self, text: str) -> tuple[list[float], str]:
        """Single-flight instance LRU for transient search queries (``persist=False``).

        Never writes ephemeral queries to SQLite ``EmbeddingRecord``, preventing
        durable file/doc/vault vectors from being evicted. Concurrent threads
        asking for the same ``(model, text, backend_token)`` coalesce onto ONE
        embedder call."""
        base, gen = self._base_and_gen()
        model = self._model or str(getattr(base, "model", "mock") or "mock")
        backend_token = (gen, id(base), str(getattr(base, "base_url", "") or ""))
        from ..providers import egress as _egress

        try:
            sc = _egress.current_scope()
            local_only_on = bool(sc.on or sc.unread)
        except Exception:  # noqa: BLE001 — fail closed (C14-B11)
            local_only_on = True
        key = (model, text, backend_token)
        inflight_key = (model, text, backend_token, local_only_on)
        waiter: _InFlightQuery | None = None
        leader: _InFlightQuery | None = None
        with self._q_lock:
            hit = self._q_cache.get(key)
            if hit is not None:
                self._q_cache.move_to_end(key)
                return list(hit), model
            waiter = self._q_inflight.get(inflight_key)
            if waiter is None:
                leader = _InFlightQuery()
                self._q_inflight[inflight_key] = leader
        if waiter is not None:
            waiter.event.wait()
            if waiter.error is not None:
                raise waiter.error
            return list(waiter.vec or ()), model
        assert leader is not None
        try:
            raw_vec = base.embed(text)
            vec = _validate_vector(
                list(raw_vec) if isinstance(raw_vec, (list, tuple)) else raw_vec,
                "embedder",
            )
            frozen = tuple(vec)
            leader.vec = frozen
            with self._q_lock:
                self._q_cache[key] = frozen
                self._q_cache.move_to_end(key)
                while len(self._q_cache) > _QUERY_LRU_MAX:
                    self._q_cache.popitem(last=False)
                self._q_inflight.pop(inflight_key, None)
            leader.event.set()
            return vec, model
        except BaseException as exc:
            leader.error = exc
            with self._q_lock:
                self._q_inflight.pop(inflight_key, None)
            leader.event.set()
            raise

    def embed_query(self, text: str) -> list[float]:
        return self.embed_query_tagged(text)[0]


def _ollama_host_root(base_url: str) -> str:
    """The Ollama host root, with trailing OpenAI-compat or native API paths
    stripped (``/v1``, ``/v1/chat/completions``, ``/v1/embeddings``, etc.), so
    ``/api/embed`` resolves correctly even when a chat URL is reused."""
    return _strip_endpoint_root(base_url)


def _ollama_embed_ok(
    base_url: str, model: str, *, http: Any = None, timeout: float = _PROBE_TIMEOUT
) -> bool:
    """STRONG probe: actually request an embedding for the configured model and
    require a valid vector. A reachable server WITHOUT the model pulled (the most
    common real failure) then correctly falls back to Mock AT BOOT — so the whole
    process is dimensionally consistent and never hot-swaps embedders mid-search."""
    try:
        vec = OllamaEmbedder(base_url, model=model, timeout=timeout, http=http).embed("ok")
        return isinstance(vec, list) and len(vec) > 0
    except Exception:
        return False


def _build_base_embedder(
    provider: str,
    base_url: str | None,
    model: str,
    *,
    http: Any = None,
    reachable: Any = None,
) -> Embedder:
    """Pick the real or mock embedder per the configured provider + reachability."""
    if provider == "mock":
        return MockEmbedder()
    if provider in ("ollama", "auto"):
        if base_url:
            ok = (
                reachable(base_url)
                if reachable is not None
                else _ollama_embed_ok(base_url, model, http=http)
            )
            if ok:
                try:
                    return OllamaEmbedder(base_url, model=model, http=http)
                except Exception:  # construction must never crash the factory
                    pass
        # Unreachable / model-not-pulled / unconfigured: degrade to the offline
        # embedder. Silent for "auto" (opportunistic); noted for explicit "ollama".
        if provider == "ollama":
            _log.warning(
                "embedder provider 'ollama' unavailable at %s (server down or "
                "model %r not pulled); using MockEmbedder",
                base_url,
                model,
            )
        return MockEmbedder()
    # Unknown provider value: fail safe to the offline embedder.
    return MockEmbedder()


def build_embedder(
    config: Any,
    engine: Any = None,
    *,
    http: Any = None,
    reachable: Any = None,
) -> Embedder:
    """The single place the system constructs an embedder (§22 Total Recall).

    Reads ``embedder_provider`` (``"auto"`` | ``"ollama"`` | ``"mock"``),
    ``embedder_model``, and ``ollama_base_url`` from ``config``. For
    ``"ollama"``/``"auto"`` it probes the local server once and returns an
    :class:`OllamaEmbedder` only when reachable, else the :class:`MockEmbedder`.
    When ``engine`` is given the chosen embedder is wrapped in a
    :class:`CachingEmbedder` so vectors persist across restarts.

    ``http``/``reachable`` are injection seams for offline tests.
    """
    provider = getattr(config, "embedder_provider", "auto") or "auto"
    model = getattr(config, "embedder_model", DEFAULT_OLLAMA_EMBED_MODEL)
    base_url = getattr(config, "ollama_base_url", None)
    base = _build_base_embedder(
        provider, base_url, model, http=http, reachable=reachable
    )
    if engine is not None:
        return CachingEmbedder(base, engine)
    return base
