"""The memory GRAPH — one connected view of everything Iron Jarvis remembers.

Nodes come from the three memory surfaces (learned lessons, layered working
memory, long-term markdown notes); edges are cosine SIMILARITY over the shared
embedder (real Ollama when connected, deterministic offline mock otherwise),
merged with the user's own curation: ``manual`` links always show, ``blocked``
pairs never do (see :class:`~iron_jarvis.memory.models.MemoryLinkRecord`).

Node ids are opaque strings the API and the link table share:

* ``lesson:<record id>``
* ``wm:<layer>:<scope or '-'>:<key>``
* ``ltm:<source>:<ref>``  (markdown-backed sources only — they are the only
  connectors that can ENUMERATE notes; Notion/cloud sources are search-only)
"""

from __future__ import annotations

import json
import math
from typing import Any

from sqlmodel import select

from ..core._numpy import np  # one-thread BLAS (v1.333.0)
from ..core.db import session_scope
from .models import MemoryLinkRecord

#: Bound the graph: pairwise similarity is O(n²) and the view stays readable.
MAX_NODES_PER_GROUP = 60
#: Auto-edges kept per node (strongest first).
MAX_EDGES_PER_NODE = 3
#: Minimum cosine similarity for an automatic edge.
DEFAULT_THRESHOLD = 0.45
#: Snippet length shipped to the UI.
_SNIPPET = 220


def canonical_pair(a: str, b: str) -> tuple[str, str]:
    """One row per pair regardless of click order."""
    return (a, b) if a <= b else (b, a)


def _cosine(u: list[float], v: list[float]) -> float:
    if not u or not v or len(u) != len(v):
        return 0.0
    dot = sum(x * y for x, y in zip(u, v))
    nu = math.sqrt(sum(x * x for x in u))
    nv = math.sqrt(sum(y * y for y in v))
    if nu == 0.0 or nv == 0.0:
        return 0.0
    return dot / (nu * nv)


def _local_only_sets(
    engine: Any,
) -> tuple[frozenset[str] | None, frozenset[str] | None, frozenset[str] | None]:
    """Collect Local-only chat thread ids, session ids, and round-table ids.
    Each element is ``None`` when its table could not be read (fail closed,
    C21-B3)."""
    if engine is None:
        return frozenset(), frozenset(), frozenset()
    from ..providers import egress as _egress
    from .fabric import _session_is_local_only

    try:
        local_threads: frozenset[str] | None = _egress.local_only_thread_ids(engine)
    except Exception:  # noqa: BLE001 — fail closed
        local_threads = None

    local_sessions: frozenset[str] | None = frozenset()
    try:
        from types import SimpleNamespace as _NS

        from ..core.models import Session

        with session_scope(engine) as db:
            # PERF-5: project only (id, options_json) instead of SELECT * across
            # all 30 Session columns (summary/task/used_json).
            rows = list(db.exec(select(Session.id, Session.options_json)))
        local_sessions = frozenset(
            str(sid)
            for sid, opts_json in rows
            if _session_is_local_only(_NS(options_json=opts_json))
        )
    except Exception as exc:  # noqa: BLE001 — fail closed unless table absent
        if "no such table" not in str(exc).lower():
            local_sessions = None

    local_rounds: frozenset[str] | None = frozenset()
    if local_threads is None:
        local_rounds = None
    elif local_threads:
        from sqlalchemy import text as _sql_text

        try:
            with session_scope(engine) as db:
                rows = db.execute(
                    _sql_text(
                        "SELECT id, chat_thread_id, home_chat_id FROM agentthreadrecord "
                        "WHERE (chat_thread_id IS NOT NULL AND chat_thread_id != '') "
                        "OR (home_chat_id IS NOT NULL AND home_chat_id != '')"
                    )
                ).all()
            local_rounds = frozenset(
                str(r[0])
                for r in rows
                if str(r[1] or "") in local_threads or str(r[2] or "") in local_threads
            )
        except Exception as exc:  # noqa: BLE001 — fail closed unless table absent
            low = str(exc).lower()
            if "no such table" in low:
                local_rounds = frozenset()
            elif "no such column" in low:
                try:
                    with session_scope(engine) as db:
                        rows = db.execute(
                            _sql_text(
                                "SELECT id, chat_thread_id FROM agentthreadrecord "
                                "WHERE chat_thread_id IS NOT NULL AND chat_thread_id != ''"
                            )
                        ).all()
                    local_rounds = frozenset(
                        str(r[0]) for r in rows if str(r[1] or "") in local_threads
                    )
                except Exception as exc2:  # noqa: BLE001
                    local_rounds = frozenset() if "no such table" in str(exc2).lower() else None
            else:
                local_rounds = None
    return local_threads, local_sessions, local_rounds


def _ref_is_local_only(
    ref: Any,
    local_threads: frozenset[str] | None,
    local_sessions: frozenset[str] | None,
    local_rounds: frozenset[str] | None,
) -> bool:
    """True when *ref* (a lesson source or memory origin/scope) points to a
    Local-only chat, session, or round table — or when the corresponding table
    could not be read (fail closed, C21-B3)."""
    text = str(ref or "").strip()
    if not text:
        return False
    low = text.lower()
    if low.startswith("chat:"):
        cid = text.split(":", 1)[1].strip()
        return bool(cid) and (local_threads is None or cid in local_threads)
    if low.startswith(("session:", "run:")):
        sid = text.split(":", 1)[1].strip()
        return bool(sid) and (local_sessions is None or sid in local_sessions)
    if low.startswith("round:"):
        rid = text.split(":", 1)[1].strip()
        return bool(rid) and (local_rounds is None or rid in local_rounds)
    if local_threads is None or local_sessions is None or local_rounds is None:
        return True
    return text in local_threads or text in local_sessions or text in local_rounds


def _lesson_nodes(
    platform,
    *,
    local_sets: tuple[frozenset[str] | None, frozenset[str] | None, frozenset[str] | None] | None = None,
) -> list[dict[str, Any]]:
    from .fabric import _lesson_marked_local_only, _lesson_sources

    if local_sets is None:
        local_sets = _local_only_sets(getattr(platform, "engine", None))
    local_threads, local_sessions, local_rounds = local_sets
    out = []
    for r in platform.learning.lessons(scope=None, limit=MAX_NODES_PER_GROUP):
        is_lo = bool(getattr(r, "local_only", False)) or _lesson_marked_local_only(r)
        if not is_lo and _ref_is_local_only(
            getattr(r, "source", None), local_threads, local_sessions, local_rounds
        ):
            is_lo = True
        if not is_lo:
            for kind, ref_id in _lesson_sources(r):
                if kind == "chat" and (local_threads is None or ref_id in local_threads):
                    is_lo = True
                    break
                if kind == "session" and (local_sessions is None or ref_id in local_sessions):
                    is_lo = True
                    break
                if kind == "round" and (local_rounds is None or ref_id in local_rounds):
                    is_lo = True
                    break
        out.append(
            {
                "id": f"lesson:{r.id}",
                "label": (r.text or "")[:60] or "(empty lesson)",
                "group": "lesson",
                "snippet": (r.text or "")[:_SNIPPET],
                "meta": {"source": r.source, "weight": r.effective_weight},
                "_text": r.text or "",
                "_local_only": is_lo,
            }
        )
    return out


def _working_memory_nodes(
    platform,
    *,
    local_sets: tuple[frozenset[str] | None, frozenset[str] | None, frozenset[str] | None] | None = None,
) -> list[dict[str, Any]]:
    if local_sets is None:
        local_sets = _local_only_sets(getattr(platform, "engine", None))
    local_threads, local_sessions, local_rounds = local_sets
    out = []
    mem = platform.memory
    for layer in mem.LAYERS:
        remaining = MAX_NODES_PER_GROUP - len(out)
        if remaining <= 0:
            return out
        try:
            rows = mem.list(layer, limit=remaining)
        except TypeError:
            rows = mem.list(layer)
        for r in rows:
            if len(out) >= MAX_NODES_PER_GROUP:
                return out
            scope = r.scope_id or "-"
            is_lo = (
                bool(getattr(r, "local_only", False))
                or _ref_is_local_only(
                    getattr(r, "origin_session", None),
                    local_threads,
                    local_sessions,
                    local_rounds,
                )
                or _ref_is_local_only(
                    getattr(r, "scope_id", None),
                    local_threads,
                    local_sessions,
                    local_rounds,
                )
            )
            out.append(
                {
                    "id": f"wm:{r.layer}:{scope}:{r.key}",
                    "label": r.key[:60],
                    "group": "memory",
                    "snippet": (r.text or "")[:_SNIPPET],
                    "meta": {"layer": r.layer, "scope": r.scope_id},
                    "_text": f"{r.key}. {r.text or ''}",
                    "_local_only": is_lo,
                }
            )
    return out


def _ltm_nodes(platform) -> list[dict[str, Any]]:
    """Notes from every ENUMERABLE (markdown-dir) LTM source. Search-only
    connectors (Notion, cloud drives, RAG endpoints) can't list their items —
    the UI states that honestly rather than pretending they're all here."""
    out: list[dict[str, Any]] = []
    for conn in platform.ltm.connectors():
        # Remote sources with a LIST capability (an MCP brain whose server
        # exposes a list/browse tool) enumerate too — their notes join the
        # graph like local vault files. No list tool → skipped honestly.
        lister = getattr(conn, "list_items", None)
        if callable(lister):
            try:
                items = lister(limit=MAX_NODES_PER_GROUP - len(out))
            except Exception:  # noqa: BLE001 — a dead brain must not kill the graph
                items = []
            for it in items:
                if len(out) >= MAX_NODES_PER_GROUP:
                    return out
                ref = str(it.get("ref") or it.get("title") or "note")
                snippet = str(it.get("snippet") or "")
                out.append(
                    {
                        "id": f"ltm:{conn.name}:{ref}",
                        "label": str(it.get("title") or ref)[:60],
                        "group": "note",
                        "snippet": snippet[:_SNIPPET],
                        "meta": {"source": conn.name, "ref": ref},
                        "_text": snippet or str(it.get("title") or ""),
                    }
                )
            continue
        files = getattr(conn, "_files", None)
        read = getattr(conn, "_read", None)
        if not callable(files) or not callable(read):
            continue
        try:
            paths = files()
        except Exception:  # noqa: BLE001 — a broken vault must not kill the graph
            continue
        for path in paths:
            if len(out) >= MAX_NODES_PER_GROUP:
                return out
            try:
                text = read(path)
            except Exception:  # noqa: BLE001
                continue
            out.append(
                {
                    "id": f"ltm:{conn.name}:{path}",
                    "label": getattr(path, "stem", str(path))[:60],
                    "group": "note",
                    "snippet": (text or "")[:_SNIPPET],
                    "meta": {"source": conn.name, "ref": str(path)},
                    "_text": text or "",
                }
            )
    return out


def _embedder_stays_local(embedder: Any) -> bool:
    """True only when *embedder* is verified local (mock, built-in local model,
    or private-network non-cloud server whose upstream is not cloud). Fails
    closed (False) on any doubt or error (C21-B3)."""
    if embedder is None:
        return False
    try:
        from ..fleet.library import is_cloud_name
        from ..providers import egress as _egress
        from .embeddings import MockEmbedder, _resolve_upstream_place

        # Traverse BOTH .base and .current() so CachingEmbedder -> SwitchableEmbedder
        # -> leaf embedder checks every wrapper layer's _upstream_place (C21-B3).
        layers: list[Any] = []
        seen_ids: set[int] = set()
        queue: list[Any] = [embedder]
        while queue and len(layers) < 10:
            cur = queue.pop(0)
            if cur is None or id(cur) in seen_ids:
                continue
            seen_ids.add(id(cur))
            layers.append(cur)
            nxt_base = getattr(cur, "base", None)
            if nxt_base is not None and id(nxt_base) not in seen_ids:
                queue.append(nxt_base)
            current_fn = getattr(cur, "current", None)
            if callable(current_fn):
                nxt_cur = current_fn()
                if nxt_cur is not None and id(nxt_cur) not in seen_ids:
                    queue.append(nxt_cur)
        top_current = getattr(embedder, "current", None)
        base = top_current() if callable(top_current) else layers[-1]
        if base is None:
            return False
        if (
            isinstance(base, MockEmbedder)
            or getattr(base, "builtin", False) is True
            or str(getattr(base, "model", "") or "").strip().lower() == "mock"
        ):
            return True
        model = str(getattr(base, "model", "") or "").strip()
        where = str(getattr(base, "base_url", "") or "").strip()
        if not where:
            return False
        if not _egress.private_host(where):
            return False
        if model and is_cloud_name(model):
            return False
        for layer in layers:
            up = getattr(layer, "_upstream_place", None)
            if _resolve_upstream_place(up, where, model) == "cloud":
                return False
        return True
    except Exception:  # noqa: BLE001 — fail closed
        return False


def _embed_subset(embedder: Any, texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    em = getattr(embedder, "embed_many", None)
    if callable(em):
        try:
            raw = em(texts)
            if isinstance(raw, list) and len(raw) == len(texts):
                return [list(v) if v is not None else [] for v in raw]
        except Exception:  # noqa: BLE001 — fall back to per-node embed
            pass
    vectors: list[list[float]] = []
    for t in texts:
        try:
            vectors.append(list(embedder.embed(t)))
        except Exception:  # noqa: BLE001 — an embed failure = an isolated node
            vectors.append([])
    return vectors


def _embed_all(platform, nodes: list[dict[str, Any]]) -> tuple[list[list[float]], str]:
    """One vector per node via the SHARED embedder (platform.embedder — real
    when connected, mock offline); memory's own embedder is the last resort.

    C21-B3: Local-only memories and lessons are NEVER sent to a remote/cloud or
    cloud-routed embedder (they receive empty vectors instead). When the
    embedder is verified local, Local-only nodes are still embedded inside
    ``local_only_scope(True)`` as defense-in-depth."""
    embedder = getattr(platform, "embedder", None) or platform.memory.embedder
    name = str(getattr(embedder, "model", type(embedder).__name__))
    if not nodes:
        return [], name
    has_local_only = any(bool(node.get("_local_only")) for node in nodes)
    if not has_local_only:
        texts = [node["_text"][:2000] for node in nodes]
        return _embed_subset(embedder, texts), name

    if _embedder_stays_local(embedder):
        from ..providers.egress import local_only_scope

        texts = [node["_text"][:2000] for node in nodes]
        with local_only_scope(True):
            return _embed_subset(embedder, texts), name

    public_idx = [i for i, node in enumerate(nodes) if not node.get("_local_only")]
    public_texts = [nodes[i]["_text"][:2000] for i in public_idx]
    public_vecs = _embed_subset(embedder, public_texts) if public_texts else []
    vectors: list[list[float]] = [[] for _ in nodes]
    for i, vec in zip(public_idx, public_vecs):
        vectors[i] = vec
    return vectors, name


def build_memory_graph(
    platform, *, threshold: float = DEFAULT_THRESHOLD
) -> dict[str, Any]:
    """Assemble the full graph payload: nodes, similarity+manual edges, and
    which embedder scored the similarities (so the UI can say so)."""
    local_sets = _local_only_sets(getattr(platform, "engine", None))
    nodes = (
        _lesson_nodes(platform, local_sets=local_sets)
        + _working_memory_nodes(platform, local_sets=local_sets)
        + _ltm_nodes(platform)
    )
    ids = {n["id"] for n in nodes}

    with session_scope(platform.engine) as db:
        links = list(db.exec(select(MemoryLinkRecord)))
    blocked = {(l.a, l.b) for l in links if l.kind == "blocked"}
    manual = [l for l in links if l.kind == "manual"]

    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    # The user's own connections first — they beat any similarity math.
    for link in manual:
        pair = (link.a, link.b)
        if link.a in ids and link.b in ids and pair not in seen:
            seen.add(pair)
            edges.append({"a": link.a, "b": link.b, "weight": 1.0, "kind": "manual"})

    vectors, embedder_name = _embed_all(platform, nodes)
    # Vectorized pairwise cosine (M @ M.T) grouped by vector dimension so
    # dim-mismatched nodes stay isolated cleanly while replacing the O(N^2)
    # pure-Python cosine loop.
    candidates: dict[int, list[tuple[float, int]]] = {}
    by_dim: dict[int, list[tuple[int, np.ndarray]]] = {}
    for idx, vec in enumerate(vectors):
        if not vec:
            continue
        arr = np.asarray(vec, dtype=np.float32)
        nrm = float(np.linalg.norm(arr))
        if nrm == 0.0:
            continue
        by_dim.setdefault(int(arr.size), []).append((idx, arr / nrm))

    for group in by_dim.values():
        if len(group) < 2:
            continue
        orig_indices = [g[0] for g in group]
        mat = np.vstack([g[1] for g in group])
        sims = mat @ mat.T
        gi_arr, gj_arr = np.where(np.triu(sims >= threshold, k=1))
        for gi, gj in zip(gi_arr.tolist(), gj_arr.tolist()):
            i, j = orig_indices[gi], orig_indices[gj]
            if canonical_pair(nodes[i]["id"], nodes[j]["id"]) in blocked:
                continue
            sim = float(sims[gi, gj])
            candidates.setdefault(i, []).append((sim, j))
            candidates.setdefault(j, []).append((sim, i))
    for i, neigh in candidates.items():
        for sim, j in sorted(neigh, reverse=True)[:MAX_EDGES_PER_NODE]:
            pair = canonical_pair(nodes[i]["id"], nodes[j]["id"])
            if pair in seen:
                continue
            seen.add(pair)
            edges.append(
                {"a": pair[0], "b": pair[1], "weight": round(sim, 3), "kind": "similar"}
            )

    for n in nodes:
        n.pop("_text", None)
        n.pop("_local_only", None)
    payload: dict[str, Any] = {
        "nodes": nodes,
        "edges": edges,
        "embedder": embedder_name,
    }
    if embedder_name == "mock":
        payload["note"] = (
            "similarity is scored by word overlap (no embedding model is connected); "
            "connect a local Ollama for true semantic edges"
        )
    return payload


def set_link(platform, a: str, b: str) -> dict[str, Any]:
    """Create a MANUAL edge (and lift any block on the pair)."""
    if not a or not b or a == b:
        raise ValueError("two distinct node ids are required")
    ca, cb = canonical_pair(a, b)
    with session_scope(platform.engine) as db:
        rows = list(
            db.exec(
                select(MemoryLinkRecord)
                .where(MemoryLinkRecord.a == ca)
                .where(MemoryLinkRecord.b == cb)
            )
        )
        for row in rows:
            if row.kind == "manual":
                return {"linked": True, "note": "already linked"}
            db.delete(row)  # lift the block — the user changed their mind
        db.add(MemoryLinkRecord(a=ca, b=cb, kind="manual"))
        db.commit()
    return {"linked": True}


def remove_link(platform, a: str, b: str) -> dict[str, Any]:
    """Disconnect a pair: a manual link is deleted; a similarity edge is
    BLOCKED (persisted) so it never reappears."""
    if not a or not b or a == b:
        raise ValueError("two distinct node ids are required")
    ca, cb = canonical_pair(a, b)
    with session_scope(platform.engine) as db:
        rows = list(
            db.exec(
                select(MemoryLinkRecord)
                .where(MemoryLinkRecord.a == ca)
                .where(MemoryLinkRecord.b == cb)
            )
        )
        had_manual = any(r.kind == "manual" for r in rows)
        for row in rows:
            db.delete(row)
        if not had_manual:
            db.add(MemoryLinkRecord(a=ca, b=cb, kind="blocked"))
        db.commit()
    return {"removed": "manual" if had_manual else "auto", "blocked": not had_manual}
