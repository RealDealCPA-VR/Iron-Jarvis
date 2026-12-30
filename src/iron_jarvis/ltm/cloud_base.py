"""Shared base for cloud-drive long-term-memory connectors (§21 extension).

Google Drive, OneDrive (Microsoft Graph) and Dropbox all expose the same shape of
knowledge store: a searchable tree of files that the agent can RAG over and (for
most of them) append notes to. :class:`CloudDriveConnector` captures everything
that is identical across the three — auth, candidate download, text extraction,
chunking, embedding-based ranking and graceful degradation — leaving each provider
subclass to implement ONLY the three HTTP specifics (search / download / upload).

Design mirrors the other networked connectors in this package
(:mod:`iron_jarvis.ltm.notion`, :mod:`iron_jarvis.ltm.ssh`):

* The HTTP client is *injected* (``http``), so tests never open a socket. It is an
  ``httpx.Client``-shaped object exposing ``get``/``post``/``put`` that return a
  response with ``.content``, ``.json()`` and ``.raise_for_status()``. A real
  ``httpx.Client`` is created lazily only when none is injected.
* Auth is resolved lazily via ``token_resolver`` (a live OAuth *access* token —
  the integration layer wires this to ``connections.credential(provider)`` which
  auto-refreshes). A missing token degrades to ``[]`` on search and a clear error
  on append; nothing is ever stored on the connector.
* :class:`LTMConnector` is synchronous, so these connectors are synchronous too
  (they are driven from :class:`~iron_jarvis.ltm.manager.LongTermMemory`, itself
  called synchronously). A synchronous ``httpx.Client`` is therefore the correct,
  consistent choice — an async client cannot be driven from the sync ``search``
  contract without an event-loop bridge that deadlocks under a running loop.

Ranking follows :class:`~iron_jarvis.ltm.base.MarkdownDirConnector`: an injected
``embedder`` adds a cosine-similarity boost over lexical scoring; with no embedder
it falls back to pure lexical substring ranking. Large files are CHUNKED before
embedding, so a big PDF ranks on its most relevant passage rather than an averaged
blur. A single bad file (download error, unsupported binary, decode failure) is
skipped — never fatal — and every downloaded temp file is cleaned up.
"""

from __future__ import annotations

from collections import OrderedDict
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from ..documents.readers import extract_text
from .base import (
    LTMConnector,
    LTMWriteRefused,
    MarkdownDirConnector,
    _cosine,
    _mask_ltm_text,
    _snippet,
    slugify,
)

#: Synchronizes lazy cache initialization only for subclasses that skipped ``super().__init__``.
_INIT_CACHE_LOCK = threading.Lock()

#: Default chunk sizing — ~40 lines or ~1500 chars, whichever comes first.
DEFAULT_CHUNK_LINES = 40
DEFAULT_CHUNK_CHARS = 1500
#: How many candidate files to pull + download per search by default.
DEFAULT_MAX_FILES = 8
_SNIPPET_HEAD = 400
#: C10-A7 (P1): Hard cap on single cloud LTM file downloads (10 MiB).
MAX_CLOUD_FILE_BYTES = 10 * 1024 * 1024
#: C10-A7 (P1): Maximum manually-validated HTTPS redirect hops for downloads.
MAX_CLOUD_REDIRECTS = 2


def validate_public_https_url(
    url: str,
    *,
    resolve_dns: bool = True,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """C10-A7 (P1): Strictly validate that ``url`` is a public ``https://`` URL."""
    from ..core import http as _http

    raw_in = str(url or "")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_in):
        raise ValueError("download URL contains control characters")
    raw = raw_in.strip()
    if not raw:
        raise ValueError("empty download URL")
    _http.validate_outbound_url(
        raw,
        policy="public",
        block_control_ports=True,
        resolve_dns=resolve_dns,
        allowed_schemes=("https",),
        allow_userinfo=True,
        resolver=resolver,
        fail_closed_dns=True,
        respect_dns_guard=False,
    )
    return raw


def _uses_mock_transport(client: Any) -> bool:
    from ..core import http as _http

    return _http.is_mock_transport_or_double(client)


def _origin_of(url: str) -> tuple[str, str, int]:
    from urllib.parse import urlparse

    p = urlparse(url)
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    port = p.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def chunk_text(
    text: str,
    max_lines: int = DEFAULT_CHUNK_LINES,
    max_chars: int = DEFAULT_CHUNK_CHARS,
) -> list[str]:
    """Split ``text`` into ~``max_lines``/``max_chars`` chunks for embedding.

    A chunk boundary is hit at either limit. An oversized single line (e.g. a PDF
    that extracts to one giant line) is windowed by characters so it still chunks.
    Empty/whitespace-only chunks are dropped.
    """
    if not text or not text.strip():
        return []
    max_lines = max(1, int(max_lines or DEFAULT_CHUNK_LINES))
    max_chars = max(1, int(max_chars or DEFAULT_CHUNK_CHARS))
    lines = text.splitlines() or [text]
    chunks: list[str] = []
    buf: list[str] = []
    buf_chars = 0

    def flush() -> None:
        nonlocal buf, buf_chars
        if buf:
            joined = "\n".join(buf).strip()
            if joined:
                chunks.append(joined)
            buf = []
            buf_chars = 0

    for line in lines:
        # A single line longer than the char budget is windowed on its own.
        while len(line) > max_chars:
            flush()
            head, line = line[:max_chars], line[max_chars:]
            if head.strip():
                chunks.append(head)
        buf.append(line)
        buf_chars += len(line) + 1
        if len(buf) >= max_lines or buf_chars >= max_chars:
            flush()
    flush()
    return chunks


def text_from_bytes(data: bytes, filename: str) -> str:
    """Extract plain text from downloaded ``data`` by staging a temp file.

    The temp file keeps ``filename``'s suffix so :func:`extract_text` dispatches to
    the right reader (pdf/docx/xlsx/pptx/csv/text). The temp file is always removed.
    Raises whatever :func:`extract_text` raises for unsupported/binary content — the
    caller is expected to catch and skip.
    """
    suffix = Path(filename or "").suffix or ".txt"
    fd, tmp = tempfile.mkstemp(prefix="ij-cloud-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return extract_text(tmp)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


class CloudDriveConnector(LTMConnector):
    """Base connector for a cloud file store; subclasses supply the API specifics.

    Subclasses MUST override :attr:`provider` and the three hooks
    :meth:`_search_files`, :meth:`_download` and :meth:`_upload`.
    """

    #: Provider id used both as the default connector name AND as the credential
    #: key the integration layer passes to ``connections.credential(provider)``.
    provider = "cloud"
    name = "cloud"

    def __init__(
        self,
        token_resolver: Callable[[], str | None],
        http: Any = None,
        *,
        name: str | None = None,
        folder: str = "",
        max_files: int = DEFAULT_MAX_FILES,
        embedder: Any = None,
        chunk_lines: int = DEFAULT_CHUNK_LINES,
        chunk_chars: int = DEFAULT_CHUNK_CHARS,
    ) -> None:
        self.token_resolver = token_resolver
        self._http = http
        self.name = name or self.provider
        self.folder = folder or ""
        self.max_files = max(1, int(max_files or DEFAULT_MAX_FILES))
        self.embedder = embedder
        self.chunk_lines = int(chunk_lines or DEFAULT_CHUNK_LINES)
        self.chunk_chars = int(chunk_chars or DEFAULT_CHUNK_CHARS)
        self._file_cache_lock = threading.Lock()
        self._file_cache: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()

    # -- HTTP + auth ------------------------------------------------------
    def _client(self) -> Any:
        if self._http is None:
            from ..core import http as _http

            self._http = _http.client(
                timeout=30.0, follow_redirects=False, trust_env=False
            )
        return self._http

    def _auth_headers(self, token: str) -> dict[str, str]:
        """Bearer auth header. Providers may extend for per-endpoint needs."""
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def _raise(resp: Any) -> None:
        rfs = getattr(resp, "raise_for_status", None)
        if callable(rfs):
            rfs()

    def _download_url_bounded(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        content: bytes | None = None,
        max_bytes: int | None = None,
        max_redirects: int | None = None,
        validate_initial: bool = True,
    ) -> bytes:
        """C10-A7 / C11-A8 (P1): Download *url* with bounded manual HTTPS
        redirect validation, cross-origin ``Authorization`` stripping, and a
        hard streaming byte cap (``max_bytes``). Supports GET and POST
        (used by OneDrive, Google Drive, and Dropbox).
        """
        from urllib.parse import urljoin

        byte_cap = MAX_CLOUD_FILE_BYTES if max_bytes is None else int(max_bytes)
        redirect_cap = MAX_CLOUD_REDIRECTS if max_redirects is None else int(max_redirects)
        verb = (method or "GET").upper()
        client = self._client()
        resolve_dns = not _uses_mock_transport(client)
        is_real_httpx = False
        try:
            import httpx as _httpx

            real_cls = getattr(getattr(_httpx, "_client", None), "Client", None)
            is_real_httpx = real_cls is not None and isinstance(client, real_cls)
        except Exception:  # noqa: BLE001
            is_real_httpx = False
        cur_url = str(url or "").strip()
        if validate_initial:
            validate_public_https_url(cur_url, resolve_dns=resolve_dns)
        cur_headers: dict[str, str] = dict(headers) if headers else {}

        for hop in range(redirect_cap + 1):
            hop_params = params if hop == 0 else None
            hop_content = content if hop == 0 else None
            stream_fn = getattr(client, "stream", None)
            if callable(stream_fn):
                s_kw: dict[str, Any] = {
                    "headers": cur_headers or None,
                    "follow_redirects": False,
                }
                if hop_params is not None:
                    s_kw["params"] = hop_params
                if hop_content is not None:
                    s_kw["content"] = hop_content
                try:
                    stream_cm = stream_fn(verb, cur_url, **s_kw)
                except TypeError:
                    if is_real_httpx:
                        raise
                    s_kw.pop("follow_redirects", None)
                    stream_cm = stream_fn(verb, cur_url, **s_kw)
                with stream_cm as resp:
                    status = int(getattr(resp, "status_code", 200))
                    if 300 <= status < 400:
                        resp_headers = getattr(resp, "headers", None) or {}
                        loc = resp_headers.get("location") or resp_headers.get("Location")
                        if not loc or hop >= redirect_cap:
                            raise ValueError(
                                f"download redirect rejected (status {status}, hop {hop})"
                            )
                        next_url = urljoin(cur_url, str(loc))
                        validate_public_https_url(next_url, resolve_dns=resolve_dns)
                        if _origin_of(next_url) != _origin_of(cur_url):
                            cur_headers = {
                                k: v for k, v in cur_headers.items() if k.lower() != "authorization"
                            }
                        cur_url = next_url
                        verb = "GET"
                        continue
                    self._raise(resp)
                    import httpx as _httpx

                    from ..core import http as _http

                    try:
                        data, _, _ = _http.read_bounded_bytes(
                            resp,
                            byte_cap,
                            overflow_message=f"cloud file exceeds {byte_cap} byte cap",
                            allow_non_streaming=True,
                        )
                        return data
                    except (_httpx.ReadError, _httpx.DecodingError) as exc:
                        raise ValueError(str(exc)) from exc
            else:
                if verb == "POST":
                    p_kw: dict[str, Any] = {
                        "headers": cur_headers or None,
                        "follow_redirects": False,
                    }
                    if hop_content is not None:
                        p_kw["content"] = hop_content
                    if hop_params is not None:
                        p_kw["params"] = hop_params
                    try:
                        resp = client.post(cur_url, **p_kw)
                    except TypeError:
                        if is_real_httpx:
                            raise
                        p_kw.pop("follow_redirects", None)
                        resp = client.post(cur_url, **p_kw)
                else:
                    g_kw: dict[str, Any] = {
                        "headers": cur_headers or None,
                        "follow_redirects": False,
                    }
                    if hop_params is not None:
                        g_kw["params"] = hop_params
                    try:
                        resp = client.get(cur_url, **g_kw)
                    except TypeError:
                        if is_real_httpx:
                            raise
                        g_kw.pop("follow_redirects", None)
                        resp = client.get(cur_url, **g_kw)
                status = int(getattr(resp, "status_code", 200))
                if 300 <= status < 400:
                    resp_headers = getattr(resp, "headers", None) or {}
                    loc = resp_headers.get("location") or resp_headers.get("Location")
                    if not loc or hop >= redirect_cap:
                        raise ValueError(
                            f"download redirect rejected (status {status}, hop {hop})"
                        )
                    next_url = urljoin(cur_url, str(loc))
                    validate_public_https_url(next_url, resolve_dns=resolve_dns)
                    if _origin_of(next_url) != _origin_of(cur_url):
                        cur_headers = {
                            k: v for k, v in cur_headers.items() if k.lower() != "authorization"
                        }
                    cur_url = next_url
                    verb = "GET"
                    continue
                self._raise(resp)
                raw = bytes(getattr(resp, "content", b""))
                if len(raw) > byte_cap:
                    raise ValueError(f"cloud file exceeds {byte_cap} byte cap")
                return raw
        raise ValueError("too many download redirects")

    # -- provider hooks (override these) ----------------------------------
    def _search_files(
        self, query: str, headers: dict[str, str], limit: int
    ) -> list[dict[str, Any]]:
        """Return candidate file metas: ``{id, name, ref, ...}`` (provider fields)."""
        raise NotImplementedError

    def _download(self, meta: dict[str, Any], headers: dict[str, str]) -> bytes:
        """Return the raw bytes of the file described by ``meta``."""
        raise NotImplementedError

    def _upload(self, title: str, content: str, headers: dict[str, str]) -> str:
        """Upload ``title``.md with ``content``; return a ref (web link / id)."""
        raise NotImplementedError

    def _rank_candidates(
        self,
        candidates: list[dict[str, Any]],
        headers: dict[str, str],
        query: str,
        q_emb: list[float] | None,
    ) -> list[tuple[float, dict[str, Any]]]:
        import contextvars
        import time
        from concurrent.futures import ThreadPoolExecutor

        if not hasattr(self, "_file_cache_lock"):
            with _INIT_CACHE_LOCK:
                if not hasattr(self, "_file_cache_lock"):
                    self._file_cache_lock = threading.Lock()
                    self._file_cache = OrderedDict()

        def _version_key(meta: dict[str, Any]) -> tuple[str, str]:
            fid = str(meta.get("id") or meta.get("ref") or meta.get("name") or "")
            ver = str(
                meta.get("modifiedTime")
                or meta.get("lastModifiedDateTime")
                or meta.get("rev")
                or meta.get("etag")
                or meta.get("content_hash")
                or meta.get("size")
                or ""
            )
            return fid, ver

        def _fetch_text(meta: dict[str, Any]) -> str:
            filename = str(meta.get("name") or meta.get("id") or "")
            key = _version_key(meta)
            now = time.monotonic()
            with self._file_cache_lock:
                hit = self._file_cache.get(key)
                if hit is not None:
                    ts, cached_text = hit
                    # Versioned entries stay valid until version changes;
                    # unversioned entries expire after 60 s.
                    if key[1] or (now - ts) < 60.0:
                        self._file_cache.move_to_end(key)
                        return cached_text
            data = self._download(meta, headers)
            if not data:
                return ""
            if len(data) > MAX_CLOUD_FILE_BYTES:
                raise ValueError(f"cloud file exceeds {MAX_CLOUD_FILE_BYTES} byte cap")
            text = text_from_bytes(data, filename)
            with self._file_cache_lock:
                self._file_cache[key] = (now, text)
                self._file_cache.move_to_end(key)
                while len(self._file_cache) > 128:
                    self._file_cache.popitem(last=False)
            return text

        def _score_one(meta: dict[str, Any]) -> tuple[float, dict[str, Any]] | None:
            filename = str(meta.get("name") or meta.get("id") or "")
            try:
                text = _fetch_text(meta)
            except Exception:  # noqa: BLE001 — skip one bad file, keep going
                return None
            if not text.strip():
                return None
            ranked = self._rank_file(filename, text, query, q_emb)
            if ranked is None:
                return None
            score, snippet = ranked
            return (
                score,
                {
                    "title": filename,
                    "snippet": snippet,
                    "ref": str(meta.get("ref") or meta.get("id") or ""),
                    "source": self.name,
                },
            )

        batch = candidates[: self.max_files]
        if len(batch) <= 1:
            scored_opt = [_score_one(m) for m in batch]
        else:
            try:
                pool = ThreadPoolExecutor(
                    max_workers=min(len(batch), 4),
                    thread_name_prefix="ij-cloud-ltm",
                )
            except RuntimeError:
                scored_opt = [_score_one(m) for m in batch]
            else:
                with pool:
                    futs = []
                    for m in batch:
                        try:
                            futs.append(
                                pool.submit(contextvars.copy_context().run, _score_one, m)
                            )
                        except RuntimeError:
                            futs.append(None)
                    scored_opt = [
                        _score_one(m) if f is None else f.result()
                        for m, f in zip(batch, futs)
                    ]
        return [item for item in scored_opt if item is not None]

    # -- LTMConnector -----------------------------------------------------
    def _check_local_only(self) -> None:
        """C14-B4 (P0): Refuse cloud-drive LTM requests while Local only is active."""
        try:
            from ..providers import egress as _egress

            sc = _egress.current_scope()
            local_only_on = bool(sc.on or sc.unread)
        except Exception as exc:  # noqa: BLE001 — fail closed
            raise LTMWriteRefused(
                "Local only status could not be checked, so that cloud memory base was not contacted."
            ) from exc
        if local_only_on:
            raise LTMWriteRefused(
                f"Local only is on, so {self.name} (a cloud memory base) cannot be accessed."
            )

    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        self._check_local_only()
        token = self.token_resolver()
        if not token:
            return []  # not connected -> empty, never a crash
        headers = self._auth_headers(token)
        try:
            candidates = self._search_files(query, headers, self.max_files)
        except Exception:  # noqa: BLE001 — a failed search yields no hits, not a crash
            return []

        q_emb = None
        if self.embedder is not None and query.strip():
            try:
                eq = getattr(self.embedder, "embed_query", None)
                q_emb = eq(query) if callable(eq) else self.embedder.embed(query)
            except Exception:  # noqa: BLE001 — embedder trouble -> lexical fallback
                q_emb = None

        scored = self._rank_candidates(candidates, headers, query, q_emb)
        scored.sort(key=lambda item: item[0], reverse=True)
        return [hit for _, hit in scored[:k]]

    def append(self, title: str, content: str) -> str:
        self._check_local_only()
        token = self.token_resolver()
        if not token:
            raise RuntimeError(
                f"{self.name}: no access token; connect the {self.provider} account "
                "to append notes."
            )
        headers = self._auth_headers(token)
        # C18-B4 (P0): Mask secrets before uploading off-machine.
        safe_title = _mask_ltm_text(str(title or ""))
        safe_content = _mask_ltm_text(str(content or ""))
        return self._upload(safe_title, safe_content, headers)

    # -- ranking ----------------------------------------------------------
    def _rank_file(
        self, title: str, text: str, query: str, q_emb: list[float] | None
    ) -> tuple[float, str] | None:
        """Score one file's text against ``query``; return ``(score, snippet)``.

        With an embedding available, the file is chunked and scored on its BEST
        chunk (cosine), plus a small lexical boost for filename/content matches;
        the snippet is drawn from that winning chunk. Without an embedder it degrades
        to pure lexical scoring (skipping non-matches, like the markdown connector).
        """
        chunks = chunk_text(text, self.chunk_lines, self.chunk_chars)
        if not chunks:
            return None
        if q_emb is not None:
            best_score = -2.0
            best_chunk = chunks[0]
            for chunk in chunks:
                try:
                    emb = self.embedder.embed(chunk)
                except Exception:  # noqa: BLE001 — a bad chunk embed just doesn't win
                    continue
                sim = _cosine(q_emb, emb)
                if sim > best_score:
                    best_score = sim
                    best_chunk = chunk
            lexical = MarkdownDirConnector._lexical_score(title, text, query)
            score = best_score * 10.0 + lexical
            return score, _snippet(best_chunk, query, _SNIPPET_HEAD)
        # Lexical-only fallback: the drive API already matched on the query, but we
        # still drop a candidate with zero textual overlap to keep hits relevant.
        lexical = MarkdownDirConnector._lexical_score(title, text, query)
        if lexical <= 0.0:
            return None
        return lexical, _snippet(text, query, _SNIPPET_HEAD)

    # -- small shared helpers for subclasses ------------------------------
    @staticmethod
    def _dumps(obj: Any) -> str:
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)

    def _note_name(self, title: str) -> str:
        """Filesystem-safe ``<slug>.md`` name for an appended note."""
        return f"{slugify(title)}.md"
