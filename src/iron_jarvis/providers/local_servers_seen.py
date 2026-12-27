"""Are LM Studio or llama.cpp answering on this PC? (v1.358.0, lane 8D)

The ``providers/ollama_seen`` shape for the two other model servers people
run on their own PC. Before this, a running LM Studio was never detected: the
user had to know to open the "Paste an API key" door, pick "Model servers on
your network" and press its chip (v1.355.0, G72). Now the same surfaces that
offer a detected Ollama in one press (``GET /onboarding``'s ``usable`` rows,
the Connections page's Accounts card, and — once ``/health`` carries
:func:`health_field` — the chat's connect doors) offer these too.

THE PROBE: a read-only ``GET <server>/models`` on each server's DOCUMENTED
default address (LM Studio's local server listens on 1234, llama.cpp's
``llama-server`` on 8080; both answer the OpenAI-compatible model list under
``/v1``), :data:`PROBE_TIMEOUT_S` each, on this PC only (``localhost``), no
redirects, no proxy. A server counts as SEEN only when it answers that list
with at least one model a chat can use (embedding models are not counted):
port 8080 is a common port for other programs, so a llama.cpp is named only
when its list says so (llama-server writes ``"owned_by": "llamacpp"`` on
every row) — a different server there is never called llama.cpp.

:func:`seen` NEVER blocks: it returns the last answer and, when that is older
than :data:`TTL_S`, starts ONE background refresh (a closed localhost port can
take the whole timeout to refuse on Windows). :func:`probe_now` blocks (≤ the
probe timeouts): it is for the press, which runs on the threadpool and needs a
fresh answer before it saves anything. Nothing is ever saved from here.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class LocalServer:
    """One model server people run on their own PC, at its documented default."""

    key: str
    #: Its own name ("LM Studio").
    name: str
    #: The press's words ("LM Studio (on this PC)").
    label: str
    #: Where it answers by default (OpenAI-compatible, ``/v1``).
    base_url: str
    #: When set, a row of its model list must carry this ``owned_by`` before
    #: the server is called by this name (a shared port).
    owned_by: str = ""
    #: Optional fallback URLs probed in order when ``base_url`` does not answer
    #: (for example MLX / oMLX on ``:8000/v1`` or ``:8080/v1``).
    alt_base_urls: tuple[str, ...] = ()
    #: Optional accepted ``owned_by`` aliases (case-insensitive) when a local
    #: server family reports more than one owner string (e.g. ``omlx``/``mlx``).
    owned_by_any: tuple[str, ...] = ()


#: Detected local OpenAI-compatible model servers (Stage 2 aligns
#: ``dashboard/lib/onboarding.ts`` and ``dashboard/lib/localServerPresets.ts``).
SERVERS: tuple[LocalServer, ...] = (
    LocalServer("lmstudio", "LM Studio", "LM Studio (on this PC)", "http://localhost:1234/v1"),
    LocalServer(
        "llamacpp", "llama.cpp", "llama.cpp (on this PC)", "http://localhost:8080/v1", owned_by="llamacpp"
    ),
    LocalServer(
        "vllm", "vLLM", "vLLM (on this PC)", "http://localhost:8000/v1", owned_by="vllm"
    ),
    LocalServer(
        "omlx",
        "MLX / oMLX",
        "MLX / oMLX (on this PC)",
        "http://localhost:8000/v1",
        owned_by="omlx",
        alt_base_urls=("http://localhost:8080/v1",),
        owned_by_any=("omlx", "mlx", "mlx-lm", "mlx_lm"),
    ),
)
KEYS: tuple[str, ...] = tuple(s.key for s in SERVERS)

#: How long one answer is served before a background refresh is started.
TTL_S = 20.0
#: The longest one server's probe waits.
PROBE_TIMEOUT_S = 1.5

#: Tests (and a box that must never be probed) turn the probe off: every
#: server then reads "not answering", exactly what a PC without them sees.
PROBE_FORCED_OFF = os.environ.get("IRONJARVIS_LOCAL_SERVER_PROBE", "").strip().lower() in (
    "0",
    "off",
    "false",
    "no",
)


@dataclass(frozen=True)
class Seen:
    """What one probe saw: the chat models the server lists (in its order)."""

    server: LocalServer
    models: tuple[str, ...] = field(default_factory=tuple)
    base_url: str = ""

    @property
    def effective_base_url(self) -> str:
        return self.base_url or self.server.base_url

    @property
    def answering(self) -> bool:
        return bool(self.models)


_lock = threading.Lock()
#: (monotonic time of the answer, key -> models, key -> matched base_url) — None until first asked.
_answer: tuple[float, dict[str, tuple[str, ...]], dict[str, str]] | None = None
_refreshing = False


def server_for(key: str) -> LocalServer | None:
    return next((s for s in SERVERS if s.key == key), None)


def _chat_models(
    body: Any,
    owned_by: str = "",
    owned_by_any: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The chat model ids of an OpenAI-compatible model list (embedding /
    reranker names dropped). With ``owned_by`` / ``owned_by_any``, nothing
    unless a row carries one of the expected owner tags."""
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return ()
    wanted_owners = {
        o.strip().lower() for o in ((owned_by,) + tuple(owned_by_any or ())) if o and o.strip()
    }
    if wanted_owners and not any(
        isinstance(r, dict) and str(r.get("owned_by") or "").strip().lower() in wanted_owners
        for r in rows
    ):
        return ()
    try:
        from ..fleet.picker import looks_like_embedding
    except Exception:  # noqa: BLE001
        looks_like_embedding = lambda *_a: False  # noqa: E731
    out: list[str] = []
    for r in rows:
        mid = str(r.get("id") or "").strip() if isinstance(r, dict) else ""
        if mid and mid not in out and not looks_like_embedding(mid):
            out.append(mid)
    return tuple(out)


def _strict_pos_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _base_root(base: str) -> str:
    stripped = base.rstrip("/")
    return stripped[:-3] if stripped.endswith("/v1") else stripped


def _is_llamacpp_props(client: Any, root: str) -> bool:
    """True when ``GET <root>/props`` returns a llama.cpp-shaped JSON body
    (``default_generation_settings`` dict or positive ``total_slots``)."""
    try:
        pr = client.get(f"{root}/props")
        if pr.status_code != 200:
            return False
        pb = pr.json()
        return isinstance(pb, dict) and (
            isinstance(pb.get("default_generation_settings"), dict)
            or _strict_pos_int(pb.get("total_slots")) is not None
        )
    except Exception:  # noqa: BLE001
        return False


def _is_vllm_metrics(client: Any, root: str) -> bool:
    """True when ``GET <root>/metrics`` exposes vLLM Prometheus metrics."""
    try:
        mr = client.get(f"{root}/metrics")
        if mr.status_code != 200:
            return False
        text = getattr(mr, "text", "") or ""
        return "vllm:" in text
    except Exception:  # noqa: BLE001
        return False


def _looks_like_mlx_model(model_id: str) -> bool:
    low = (model_id or "").strip().lower()
    return (
        low.startswith("mlx-community/")
        or "/mlx-community/" in low
        or low.endswith("-mlx")
        or "-mlx-" in low
    )


def _owners_absent(body: Any) -> bool:
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not rows:
        return False
    return not any(
        isinstance(r, dict) and str(r.get("owned_by") or "").strip()
        for r in rows
    )


def probe_one_detail(
    server: LocalServer, *, timeout_s: float | None = None
) -> tuple[tuple[str, ...], str]:
    """Probe ``server`` across its primary ``base_url`` and any
    ``alt_base_urls``, returning ``(models, matched_base_url)``. Never raises."""
    if PROBE_FORCED_OFF:
        return (), server.base_url
    if timeout_s is None:
        timeout_s = PROBE_TIMEOUT_S
    urls = [server.base_url, *[u for u in server.alt_base_urls if u and u != server.base_url]]
    from ..core import http as _http

    for base in urls:
        try:
            with _http.client(timeout=timeout_s, follow_redirects=False, trust_env=False) as c:
                r = c.get(f"{base.rstrip('/')}/models")
                if r.status_code != 200:
                    continue
                body = r.json()
                models = _chat_models(body, server.owned_by, server.owned_by_any)
                if models:
                    return models, base
                root = _base_root(base)
                # Single-model llama-server builds omitting owned_by="llamacpp"
                # still answer /props with default_generation_settings / total_slots.
                if server.key == "llamacpp":
                    cand = _chat_models(body)
                    if cand and _is_llamacpp_props(c, root):
                        return cand, base
                # Upstream ml-explore/mlx-lm (`mlx_lm.server`) omits `owned_by`
                # entirely; match when models carry MLX naming and neither
                # llama.cpp (/props) nor vLLM (/metrics) claims the port.
                elif server.key == "omlx" and _owners_absent(body):
                    cand = _chat_models(body)
                    if (
                        cand
                        and any(_looks_like_mlx_model(m) for m in cand)
                        and not _is_llamacpp_props(c, root)
                        and not _is_vllm_metrics(c, root)
                    ):
                        return cand, base
        except Exception:  # noqa: BLE001 — not running is the normal case
            continue
    return (), server.base_url


def probe_one(server: LocalServer, *, timeout_s: float | None = None) -> tuple[str, ...]:
    """The chat models ``server`` lists right now (``()`` when it does not
    answer that way). One read-only GET per candidate URL, bounded by
    ``timeout_s`` — else :data:`PROBE_TIMEOUT_S` read when it RUNS (a default
    bound at import would ignore the module's own knob, which :func:`probe_now`'s
    join honours); never raises."""
    return probe_one_detail(server, timeout_s=timeout_s)[0]


def record(
    found: dict[str, tuple[str, ...]],
    urls: dict[str, str] | None = None,
) -> None:
    """Remember an answer someone just probed."""
    global _answer
    with _lock:
        url_map = dict(urls or {})
        _answer = (time.monotonic(), {k: tuple(v) for k, v in found.items()}, url_map)


def probe_now(keys: "tuple[str, ...] | None" = None) -> dict[str, Seen]:
    """Ask now (blocking, ≤ the probe timeout per server, the servers asked
    side by side), remember and return what each answered."""
    wanted = [s for s in SERVERS if keys is None or s.key in keys]
    found: dict[str, tuple[str, ...]] = {}
    matched_urls: dict[str, str] = {}
    threads = []

    def _one(s: LocalServer) -> None:
        models, matched = probe_one_detail(s)
        found[s.key] = models
        matched_urls[s.key] = matched

    for s in wanted:
        t = threading.Thread(target=_one, args=(s,), name=f"local-server-{s.key}", daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(PROBE_TIMEOUT_S * 2 + 2.0)
    with _lock:
        merged = dict(_answer[1]) if _answer is not None else {}
        merged_urls = dict(_answer[2]) if _answer is not None else {}
    merged.update({k: found.get(k, ()) for k in (s.key for s in wanted)})
    merged_urls.update({s.key: matched_urls.get(s.key, s.base_url) for s in wanted})
    record(merged, merged_urls)
    return {
        s.key: Seen(s, merged.get(s.key, ()), merged_urls.get(s.key, s.base_url))
        for s in wanted
    }


def seen(*, spawn: Callable[[Callable[[], None]], None] | None = None) -> dict[str, Seen]:
    """The last answer for every server (all "not answering" before the first
    lands), without blocking. A stale or missing answer starts ONE background
    refresh; ``spawn`` lets a test run it inline."""
    global _refreshing
    now = time.monotonic()
    with _lock:
        answer = _answer
        stale = answer is None or now - answer[0] >= TTL_S
        start = stale and not _refreshing
        if start:
            _refreshing = True
    if start:

        def _run() -> None:
            global _refreshing
            try:
                probe_now()
            finally:
                with _lock:
                    _refreshing = False

        try:
            (spawn or _thread)(_run)
        except Exception:  # noqa: BLE001 — no thread: the next read tries again
            with _lock:
                _refreshing = False
        with _lock:
            answer = _answer
    models = answer[1] if answer is not None else {}
    urls = answer[2] if answer is not None else {}
    return {
        s.key: Seen(s, tuple(models.get(s.key, ())), urls.get(s.key, s.base_url))
        for s in SERVERS
    }


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="local-servers-seen", daemon=True).start()


def forget() -> None:
    """Drop the answer, so the next read asks again (tests)."""
    global _answer, _refreshing
    with _lock:
        _answer = None
        _refreshing = False


# --------------------------------------------------------------------------- #
# What the surfaces read.
# --------------------------------------------------------------------------- #
def _norm(url: str) -> str:
    u = str(url or "").strip().rstrip("/").lower().replace("127.0.0.1", "localhost")
    for suffix in ("/v1/chat/completions", "/chat/completions", "/v1"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    return u


def fleet_node_for(fleet: Any, base_url: str) -> Any:
    """Return an existing top-level FleetNode matching *base_url*, or None."""
    if fleet is None or not base_url:
        return None
    want = _norm(base_url)
    try:
        for node in fleet.nodes():
            if getattr(node, "parent_id", None) or getattr(node, "source", "") == "peer":
                continue
            if _norm(getattr(node, "base_url", "")) == want:
                return node
    except Exception:  # noqa: BLE001
        return None
    return None


def slot_state(cfg, server: LocalServer, *, base_url: str = "") -> str:
    """Where this server stands against the ONE "your own model server" slot
    (``custom_base_url``): ``"free"`` (nothing saved — one press saves it),
    ``"saved"`` (this server is what is saved) or ``"taken"`` (another address
    is saved there; it is never replaced from here)."""
    saved = _norm(getattr(cfg, "custom_base_url", None) or "")
    if not saved:
        return "free"
    cand = _norm(base_url or server.base_url)
    return "saved" if saved == cand else "taken"


def rows(cfg, *, fleet: Any = None) -> list[dict[str, Any]]:
    """Every server for the Connections page: ``{key, name, label, base_url,
    running, models (count), slot, fleet_node_id, can_add_as_fleet}`` — from
    the cached answer only."""
    out: list[dict[str, Any]] = []
    for key, s in seen().items():
        eff_url = s.effective_base_url
        slot = slot_state(cfg, s.server, base_url=eff_url)
        existing = fleet_node_for(fleet, eff_url)
        node_id = str(getattr(existing, "id", "") or "") if existing is not None else ""
        row: dict[str, Any] = {
            "key": key,
            "name": s.server.name,
            "label": s.server.label,
            "base_url": eff_url,
            "running": s.answering,
            "models": len(s.models),
            "slot": slot,
        }
        if fleet is not None:
            row["fleet_node_id"] = node_id
            row["can_add_as_fleet"] = bool(s.answering and slot == "taken" and not node_id)
        out.append(row)
    return out


def press_ready(cfg) -> list[LocalServer]:
    """The servers ONE press can connect and choose right now: answering on
    this PC with a chat model, and the model-server slot free (the press saves
    it) — the same rule as a detected Ollama with no address saved. Cached
    answer only; never blocks."""
    out: list[LocalServer] = []
    for s in seen().values():
        if s.answering and slot_state(cfg, s.server, base_url=s.effective_base_url) == "free":
            if s.base_url and s.base_url != s.server.base_url:
                out.append(
                    LocalServer(
                        s.server.key,
                        s.server.name,
                        s.server.label,
                        s.base_url,
                        owned_by=s.server.owned_by,
                        alt_base_urls=s.server.alt_base_urls,
                        owned_by_any=s.server.owned_by_any,
                    )
                )
            else:
                out.append(s.server)
    return out


def health_field(cfg) -> list[dict[str, str]]:
    """``[{key, label, base_url}]`` for ``/health``'s ``custom`` row
    (``detected_servers``): what :func:`press_ready` offers, so the chat's
    connect doors offer it as they offer a detected Ollama."""
    return [{"key": s.key, "label": s.label, "base_url": s.base_url} for s in press_ready(cfg)]
