"""Project knowledge store — the substrate for Claude-Projects-style grounding.

Each item (a file's extracted text, or a pasted note) is embedded on write via
the SHARED embedder. :func:`ground` returns the text to inject into a project's
chats/tasks: the WHOLE knowledge base when it's small, or the query-relevant
items (cosine over the stored vectors) when it exceeds the context budget.
Everything degrades gracefully — no embedder, no query, or a mock embedder all
still yield useful (recency-ordered) grounding.

One degradation used to be invisible: the embedder is chosen per BOOT (offline
mock = 64 dims, a local ``nomic-embed-text`` = 768), so items written while
Ollama was down are stored at a length the next boot's query vector cannot be
compared against. ``_cosine`` returns 0.0 on a length mismatch, which quietly
turned relevance ranking back into recency ranking over a knowledge base too
large to include whole. Those items are now ranked by KEYWORD instead (damped,
so a real cosine hit always wins) and :func:`ground` appends a note saying it
happened — the grounding block never claims to be relevance-ranked when it isn't.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

from sqlalchemy import literal_column
from sqlmodel import select

from ..core.db import session_scope
from ..core.models import ProjectKnowledge

log = logging.getLogger(__name__)

#: Chars of an item we embed for retrieval (one representative vector/item).
_EMBED_CHARS = 4000
#: Default grounding budget injected into a prompt.
DEFAULT_GROUND_CHARS = 6000
#: A keyword rescue is a weaker claim than a real cosine hit — damped so it can
#: never outrank genuine similarity (same convention as ``memory/retrieval.py``).
_ORPHAN_DAMP = 0.5

_WORD = re.compile(r"[a-z0-9]+")


def _embed(embedder, text: str) -> list[float]:
    if embedder is None or not text.strip():
        return []
    try:
        return list(embedder.embed(text[:_EMBED_CHARS]))
    except Exception:  # noqa: BLE001 — retrieval is best-effort; store text anyway
        return []


def _stand_in(embedder) -> bool:
    return str(getattr(embedder, "model", "") or "") == "mock"


def _embed_stored(embedder, text: str) -> tuple[list[float], bool]:
    """``(vector, by the stand-in)`` for a knowledge row being STORED (an add
    or an edit; never a query). Next leaps 16-a: the pass that reads
    knowledge rows again with the chosen search model walks them by one
    cursor per model, and a row the stand-in that matches words writes may
    sort before it, so once such a row is committed the caller calls
    :func:`_stored_by_stand_in`. The name is read before and after the
    embed, so a switch in between still counts."""
    before = _stand_in(embedder)
    vec = _embed(embedder, text)
    return vec, before or _stand_in(embedder)


def _stored_by_stand_in(platform) -> None:
    """A knowledge row the stand-in embedded was committed: the re-read walk
    starts over (``memory/meaning.restart_knowledge_walk``). Never raises."""
    try:
        from ..memory.meaning import restart_knowledge_walk

        restart_knowledge_walk(platform.config.home)
    except Exception:  # noqa: BLE001 — the row is still stored
        log.warning("project knowledge: the re-read walk could not be restarted", exc_info=True)


def _cosine(u: list[float], v: list[float]) -> float:
    if not u or not v or len(u) != len(v):
        return 0.0
    dot = sum(a * b for a, b in zip(u, v))
    nu = math.sqrt(sum(a * a for a in u))
    nv = math.sqrt(sum(b * b for b in v))
    return dot / (nu * nv) if nu and nv else 0.0


def _lexical(query_tokens: set[str], text: str) -> float:
    """Fraction of query terms present in the text, in ``[0,1]`` — the cheap
    offline relevance the rest of the system gives its non-embedded stores.
    Local by design: this module must stay importable without the memory package.
    """
    if not query_tokens:
        return 0.0
    hit = query_tokens & set(_WORD.findall((text or "").lower()))
    return len(hit) / len(query_tokens)


def _stored_vector(raw: str | None) -> list[float]:
    try:
        vec = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    return vec if isinstance(vec, list) else []


def add_knowledge(
    platform, project_id: str, name: str, text: str, *, kind: str = "note"
) -> ProjectKnowledge:
    """Store one knowledge item (embedded on write). Text is required."""
    text = (text or "").strip()
    if not text:
        raise ValueError("knowledge text is empty")
    vec, by_stand_in = _embed_stored(getattr(platform, "embedder", None), text)
    rec = ProjectKnowledge(
        project_id=project_id,
        name=(name or "untitled").strip()[:200],
        kind=kind if kind in ("note", "file") else "note",
        text=text,
        size=len(text),
        # A BARE list on purpose: ProjectKnowledge vectors are also read by
        # memory/fabric.py and rewritten by the knowledge-edit route, both of
        # which assume a list. Tagging this cell with the embedder identity (as
        # MemoryRecord now is) has to land in the SAME change as those two, or a
        # tagged row silently scores 0.0 in the fabric. Dimension is intrinsic to
        # the vector, and dimension is what ground() checks.
        embedding_json=json.dumps(vec),
    )
    with session_scope(platform.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
    if by_stand_in:
        _stored_by_stand_in(platform)
    return rec


def list_knowledge(platform, project_id: str) -> list[dict[str, Any]]:
    """Metadata for every knowledge item (newest first) — no text/vectors."""
    with session_scope(platform.engine) as db:
        rows = list(
            db.exec(
                select(
                    ProjectKnowledge.id,
                    ProjectKnowledge.name,
                    ProjectKnowledge.kind,
                    ProjectKnowledge.size,
                    ProjectKnowledge.created_at,
                )
                .where(ProjectKnowledge.project_id == project_id)
                # v1.292.0: rowid breaks a created_at tie — two items added
                # inside one 15.6 ms Windows clock tick listed in coin-flip
                # order (the v1.286.0 blackboard lesson, proven on the gate).
                .order_by(
                    ProjectKnowledge.created_at.desc(),  # type: ignore[attr-defined]
                    literal_column("rowid").desc(),
                )
            )
        )
    return [
        {
            "id": rid,
            "name": name,
            "kind": kind,
            "size": size,
            "created_at": created_at.isoformat() if created_at else None,
        }
        for rid, name, kind, size, created_at in rows
    ]


def remove_knowledge(platform, project_id: str, knowledge_id: str) -> bool:
    """Delete one item. Returns False when it didn't exist (for a clean 404)."""
    with session_scope(platform.engine) as db:
        rec = db.get(ProjectKnowledge, knowledge_id)
        if rec is None or rec.project_id != project_id:
            return False
        db.delete(rec)
        db.commit()
    return True


def _guard_name(platform, rec: ProjectKnowledge, session_id: str | None) -> str:
    """The item's heading, scanned (a name is 200 chars of somebody's text)."""
    from ..core.promptguard import guard

    return guard(
        rec.name, source=f"project knowledge: {rec.name}",
        event_bus=getattr(platform, "event_bus", None), session_id=session_id,
    ).replace("\n", " ")


def _guard_text(platform, rec: ProjectKnowledge, session_id: str | None) -> str:
    """The item's text with every flagged paragraph replaced (promptguard)."""
    from ..core.promptguard import guard

    return guard(
        rec.text, source=f"project knowledge: {rec.name}",
        event_bus=getattr(platform, "event_bus", None), session_id=session_id,
    )


def ground(
    platform,
    project_id: str,
    query: str = "",
    *,
    char_budget: int = DEFAULT_GROUND_CHARS,
    session_id: str | None = None,
    keep: Any = None,
) -> str:
    """The knowledge text to inject for this project. Small base → include it
    ALL; large base → the query-relevant items (cosine) up to ``char_budget``,
    falling back to newest-first when there's no usable query/embedder.

    ``keep`` (next leaps 44-b): a run whose answer goes back to ANOTHER APP
    passes the judge of what that app may be told (``mcpserver/app_work.
    AppTold.text``, given each chosen item's name and text): an item it does
    not say yes to (or that it fails on) is left out. Left out (every other
    caller), nothing changes.

    v1.298.0: every item is SCANNED for prompt injection before it rides the
    prompt (``core/promptguard``): a flagged paragraph becomes a
    ``[BLOCKED: …]`` placeholder and the rest of the item still loads. One
    ``context.blocked`` event per (session, item) goes to ``platform.event_bus``
    when ``session_id`` is given (the chat lanes pass theirs; an agent run may).
    """
    from ..core.models import Project

    with session_scope(platform.engine) as db:
        proj = db.get(Project, project_id)
        rows = list(
            db.exec(
                select(ProjectKnowledge)
                .where(ProjectKnowledge.project_id == project_id)
                # v1.292.0: rowid breaks a created_at tie — two items added
                # inside one 15.6 ms Windows clock tick listed in coin-flip
                # order (the v1.286.0 blackboard lesson, proven on the gate).
                .order_by(
                    ProjectKnowledge.created_at.desc(),  # type: ignore[attr-defined]
                    literal_column("rowid").desc(),
                )
            )
        )
    if rows:
        # Next leaps 15-b: an item the owner said not to bring up again
        # ("That's wrong" under a reply) is left out (``memory/excluded.py``;
        # nothing changes while nothing is excluded).
        from ..memory.excluded import is_excluded, refs

        table = refs(platform.engine, ("project",))
        if table:
            rows = [r for r in rows if not is_excluded(table, "project", r.id)]
    if not rows:
        return ""
    # C8-A7 (P1): Enforce the active Client Wall even when `keep` is None
    # (normal chat turns, agent runs, panel rounds). Mirrors
    # MemoryFabric._walled_knowledge(): when `keep` is provided by the caller
    # (e.g. AppTold.text for another app), the caller's own judge filters each
    # item; otherwise when not on an owner screen:
    # - Fail closed whenever `not turn.ok`.
    # - Always check the project root/name against `wall.may_tell()` whenever
    #   clients exist or a walled turn is active (blocking client-owned/named
    #   projects even in general no-folder chats), while failing closed on
    #   unreadable client maps whenever a turn wall scope is entered
    #   (`wall.inherited() is not None` or `_walled_turn`).
    # - Enforce per-item chunked `_item_wall_ok()` whenever `_walled_turn` is
    #   active (outside, client folder, spanning folder, folder_key, or named).
    if keep is None:
        try:
            from ..workmap.clients import store as _client_store
            from ..workmap.clients import wall as _wall

            if not _wall.on_owner_screen():
                _inherited = _wall.inherited()
                _turn = _wall.current()
                if not getattr(_turn, "ok", False):
                    return ""
                _walled_turn = bool(
                    getattr(_turn, "outside", False)
                    or getattr(_turn, "owner", None) is not None
                    or getattr(_turn, "spans", False)
                    or bool(getattr(_turn, "folder_key", ""))
                    or bool(getattr(_turn, "named", ()))
                )
                _cmap: Any = None
                if _inherited is not None or _walled_turn:
                    _cmap = _client_store.load_wall_map(platform.engine)
                    if not isinstance(_cmap, _client_store.ClientMap):
                        return ""
                else:
                    try:
                        _loaded = _client_store.load_wall_map(platform.engine)
                        if isinstance(_loaded, _client_store.ClientMap):
                            _cmap = _loaded
                    except Exception:  # noqa: BLE001 — bare non-scoped owner call
                        _cmap = None
                if _cmap is not None:
                    _has_clients = bool(
                        _cmap.confirmed
                        or _cmap.waiting
                        or _cmap.names
                        or _cmap.waiting_names
                    )
                    if _has_clients or _walled_turn:
                        _proj_root = str(getattr(proj, "root", "") or "").strip()
                        _proj_name = str(getattr(proj, "name", "") or "").strip()
                        if (_proj_root or _proj_name) and not _wall.may_tell(
                            _turn, _cmap, folder=_proj_root, title=_proj_name
                        ):
                            return ""
                    if _walled_turn:
                        def _item_wall_ok(rec: ProjectKnowledge) -> bool:
                            full = str(getattr(rec, "text", "") or "")
                            rname = str(getattr(rec, "name", "") or "")
                            if not _wall.may_tell(
                                _turn, _cmap, folder="", title=rname, snippet=full[:3500]
                            ):
                                return False
                            if len(full) > 3500:
                                pos = 3300
                                while pos < len(full):
                                    if not _wall.may_tell(
                                        _turn, _cmap, folder="", title="", snippet=full[pos : pos + 3500]
                                    ):
                                        return False
                                    pos += 3300
                            return True

                        rows = [r for r in rows if _item_wall_ok(r)]
                        if not rows:
                            return ""
        except Exception:  # noqa: BLE001 — fail closed when Client Wall cannot be verified
            log.debug("project knowledge: client wall check failed; withholding items", exc_info=True)
            return ""
    total = sum(r.size for r in rows)
    note = ""
    chosen: list[ProjectKnowledge]
    if total <= char_budget:
        chosen = list(reversed(rows))  # oldest→newest reads naturally
    else:
        embedder = getattr(platform, "embedder", None)
        qvec = _embed(embedder, query) if query.strip() else []
        if qvec:
            qdim = len(qvec)
            qtokens = set(_WORD.findall((query or "").lower()))
            unrankable = 0
            rescued = 0
            scored = []
            for r in rows:
                vec = _stored_vector(r.embedding_json)
                if len(vec) == qdim:
                    scored.append((_cosine(qvec, vec), r))
                    continue
                # A vector of a DIFFERENT length came from a different embedder
                # (the offline mock is 64-dim, nomic-embed-text 768-dim, and the
                # choice is made per BOOT). _cosine scores it 0.0, which silently
                # sinks every item written under the other embedder below every
                # item written under this one — relevance ranking replaced by an
                # accident, wearing the same face. Rank it by keyword instead,
                # damped, and SAY SO in the block we hand the model.
                unrankable += 1
                rel = _lexical(qtokens, f"{r.name}\n{r.text}")
                if rel > 0.0:
                    rescued += 1
                scored.append((rel * _ORPHAN_DAMP, r))
            scored.sort(key=lambda x: x[0], reverse=True)
            ordered = [r for _, r in scored]
            if unrankable:
                active = str(getattr(embedder, "model", "") or "unnamed embedder")
                note = (
                    f"_(Note: {unrankable} of {len(rows)} knowledge items carry a "
                    f"vector the active embedder ({active}, {qdim} dims) cannot be "
                    f"compared against — a different embedding model wrote them — "
                    f"so they could not be relevance-ranked; {rescued} were matched "
                    f"by keyword instead. Some project knowledge may therefore be "
                    f"missing from this block.)_"
                )
        else:
            ordered = rows  # newest-first fallback
        chosen = []
        used = 0
        for r in ordered:
            if used and used + r.size > char_budget:
                continue
            chosen.append(r)
            used += r.size
            if used >= char_budget:
                break

    if keep is not None:
        chosen = [r for r in chosen if _kept(keep, r)]
        if not chosen:
            return ""
    named = [(_guard_name(platform, r, session_id), r) for r in chosen]
    blocks = [f"## {head}\n{_guard_text(platform, r, session_id)}" for head, r in named]
    body = "\n\n".join(blocks)
    if len(body) > char_budget + 500:  # hard clamp (a single huge item)
        body = body[:char_budget].rstrip() + "\n…(truncated)"
    _note_told(body, named, project_id)
    if note:  # appended AFTER the clamp — a degradation notice must not be cut
        body = f"{body}\n\n{note}" if body else note
    return body


def _kept(keep: Any, rec: ProjectKnowledge) -> bool:
    """Does the judge ``keep`` say yes to ``rec`` (its name and text)? An
    error is no. Never raises."""
    try:
        return keep(str(rec.name or ""), str(rec.text or "")) is True
    except Exception:  # noqa: BLE001 — unsure: left out
        log.debug("project knowledge: an item could not be judged; it is left out", exc_info=True)
        return False


def _note_told(body: str, named: "list[tuple[str, Any]]", project_id: str) -> None:
    """Next leaps 15-a: each knowledge item whose heading the final text
    still carries (the clamp may cut the rest), as an item of the reply's
    ``used`` list (``memory.used``; nothing without a collector). Never
    raises."""
    try:
        from ..memory import used as _used

        if not _used.collecting() or not body:
            return
        for head, r in named:
            if head.startswith("[BLOCKED") or not (body.startswith(f"## {head}\n")
                                                   or f"\n## {head}\n" in body):
                continue
            _used.note("project", r.id, head, when=getattr(r, "created_at", None),
                       href=f"/projects/{project_id}", text=f"{head} {str(r.text or '')[:600]}",
                       fix=_used.EXCLUDE_FIXES)
    except Exception:  # noqa: BLE001 — the list is extra; the knowledge is not
        log.debug("project knowledge: the items told could not be listed", exc_info=True)
