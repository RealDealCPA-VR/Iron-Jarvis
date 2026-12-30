"""Learning routes: lessons, memory layers, improvement engine.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException
from typing import Any

from ...core.failures import plain_failure
from ..schemas import (
    GraphNodeDeleteBody,
    GraphLinkBody,
    LessonCreateBody,
    MemoryImportCommitBody,
    MemoryImportPreviewBody,
    MemoryWrite,
)
from ...core.db import session_scope


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/lessons")
    def lessons(scope: str | None = "user", limit: int = 20) -> dict[str, Any]:
        return {
            "lessons": [
                lr.model_dump() for lr in d.platform.learning.lessons(scope=scope, limit=limit)
            ]
        }

    @app.post("/lessons/compact")
    async def compact_lessons(distill: bool = True) -> dict[str, Any]:
        """Compact the learned-lesson pile: deterministic dedup of reflection
        echoes ALWAYS, then model distillation of the remaining raw reflections
        into a few short generalized lessons — only through a REAL provider
        (mock distillation would fabricate lessons into every future prompt).
        Honest note when no real model is connected."""
        # v1.501.0 (north-star plan 1.7): the press goes through the SAME
        # recorded pass as the daily loop (``learning.engine.tidy_pass``): the
        # dedup runs off the loop and one ``memory.updated`` event names what
        # was merged and what was suggested. It used to dedup on the loop and
        # leave no record of the rows it removed.
        from ...learning.engine import tidy_pass

        out: dict[str, Any] = {"deduped": 0, "distilled": 0, "removed": 0}
        adapter, used = d._failover_adapter("mock") if distill else (None, "")
        if not distill or adapter is None:
            res = await tidy_pass(d.platform.learning, event_bus=d.platform.event_bus)
            out["deduped"] = res["deduped"]
            if distill:
                # v1.424.0 review (D1): names a key left out by the money rule.
                out["note"] = "no real model connected — deterministic dedup only" + (getattr(d, "_paid_only_note", None) or (lambda: ""))()
            return out

        from ...providers import egress as _egress
        from ...providers.adapters.base import LLMMessage

        is_local = _egress.stays_on_this_network(
            used,
            getattr(d.platform, "providers", None),
            getattr(d.platform, "config", None),
            str(getattr(adapter, "model", "") or ""),
        )

        async def _complete(prompt: str) -> str:
            import contextlib

            scope_cm = _egress.local_only_scope(True) if is_local else contextlib.nullcontext()
            with scope_cm:
                resp, _, _ = await d._one_shot_complete(
                    used,
                    adapter,
                    system=(
                        "You distill working notes into short, general, reusable "
                        "lessons. Reply with ONLY a JSON array of strings."
                    ),
                    messages=[LLMMessage(role="user", content=prompt)],
                )
            return resp.text or ""

        try:
            res = await tidy_pass(
                d.platform.learning,
                event_bus=d.platform.event_bus,
                complete=_complete,
                is_local_provider=is_local,
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — unusable model reply etc.
            raise HTTPException(status_code=422, detail=plain_failure("The lessons could not be tidied. Try again.", exc))
        out["deduped"] = res["deduped"]
        out.update(res.get("distill") or {})
        return out

    @app.post("/lessons")
    def create_lesson(body: LessonCreateBody) -> dict[str, Any]:
        """User-authored lesson ('remember that I prefer…') — injected into
        future runs like any learned one, weighted as an explicit preference."""
        from ...learning.preferences import PreferenceInvalid, add_lesson

        # v1.438.0: the body lives in learning.preferences (chat's lesson_add
        # takes the same path; it also re-renders a shared Build block).
        try:
            rec = add_lesson(d.platform.engine, body.text, body.scope or "user")
        except PreferenceInvalid as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"id": rec.id, "text": rec.text}

    @app.post("/memory")
    def memory_write(body: MemoryWrite) -> dict[str, Any]:
        """Write straight into working memory (the layered store agents search).

        THE only POST /memory. A second, richer handler used to be registered
        further down this module; FastAPI dispatches the FIRST match, so that one
        was dead code while ``/openapi.json`` advertised ITS schema (OpenAPI
        generation keeps the last) — ``scope_id`` was documented but silently
        dropped. Merged here: ``scope_id`` is honored, and the layer default
        stays ``"user"`` (what actually shipped) rather than the dead handler's
        ``"project"``, so no caller that omits ``layer`` changes destination.

        ``key`` falls back to "note" when blank and ``text`` is capped, both
        carried over from the handler that was live. The response echoes the
        RECORD, so a substituted key or layer is visible rather than reflected
        back as sent. An unknown layer is a client error (400); anything else
        stays a 500 — a DB failure must not masquerade as bad input.
        """
        try:
            rec = d.platform.memory.write(
                body.layer,
                body.key.strip() or "note",
                (body.text or "").strip()[:8000],
                scope_id=body.scope_id,
            )
        except ValueError as exc:  # unknown layer -> client error, not a 500
            raise HTTPException(status_code=400, detail=plain_failure("That memory could not be saved.", exc))
        return {
            "id": rec.id, "layer": rec.layer, "key": rec.key, "scope_id": rec.scope_id,
        }

    @app.delete("/lessons/{lesson_id}")
    def delete_lesson(lesson_id: str) -> dict[str, Any]:
        """Remove one learned lesson — the user curates what sticks.

        v1.504.0 (north-star plan 4.8): recorded with its Undo, the way chat's
        preference_forget is (the same "preference" snapshot of the row)."""
        from ...learning.models import LessonRecord
        from ...settings import page_records as _pr

        prior = _pr.snapshot(d.platform, "preference", lesson_id)
        with session_scope(d.platform.engine) as db:
            r = db.get(LessonRecord, lesson_id)
            if r is None:
                raise HTTPException(status_code=404, detail="no such lesson")
            db.delete(r)
            db.commit()
        from ...profile.share import notify_changed

        notify_changed()  # v1.306.0: a shared block re-renders (debounced)
        action_id = ""
        if prior is not None:
            action_id = _pr.journal_removal(
                d.platform, tool="preference_forget", record="preference", name=lesson_id, prior=prior,
                summary=f"Forgot the lesson “{str(prior.get('text') or '')[:120]}”.",
                extra={"after": None},
            )
        return {"deleted": lesson_id, "action_id": action_id}

    @app.get("/improvement")
    def improvement_stats() -> dict[str, Any]:
        """Per-lesson + per-agent outcome stats and quality trend."""
        if d.platform.improvement is None:
            raise HTTPException(status_code=503, detail="improvement engine unavailable")
        return d.platform.improvement.stats()

    @app.post("/improvement/reflect")
    async def improvement_reflect(limit: int = 5) -> dict[str, Any]:
        """Run model reflection over recent low-scoring sessions (on-demand).

        Returns structured suggestions; applies NOTHING (no prompt/lesson/source
        edits). Safe + deterministic offline via the heuristic fallback.

        v1.507.0 (north-star plan 7.3): each suggestion is STORED as one that
        waits for the owner (``ImprovementEngine.keep_suggestions``: listed
        in Improvements and on the Memory page with Keep and Not this, the
        low-scoring runs as evidence) and carries its ``status`` and ``id``.
        ``made_by`` says whether a model wrote them or the scores did, and
        ``note`` says why when no model's answer was used.
        """
        if d.platform.improvement is None:
            raise HTTPException(status_code=503, detail="improvement engine unavailable")
        from ...learning.preferences import publish_suggested_noticed

        bounded_limit = max(1, min(int(limit), 50))
        out = await d.platform.improvement.reflect(limit=bounded_limit)
        out = await asyncio.to_thread(d.platform.improvement.keep_suggestions, out)
        for row in out.pop("_minted", []):
            await publish_suggested_noticed(d.platform.event_bus, row)
        return out

    @app.get("/memory/overview")
    async def memory_overview_route() -> dict[str, Any]:
        """What Jarvis knows about the user, for the Memory page (v1.279.0).
        Off the loop: the note count is a folder glob."""
        from ...memory.overview import memory_overview

        return await asyncio.to_thread(memory_overview, d.platform)

    @app.get("/memory/search")
    def memory_search(q: str, k: int = 5) -> dict[str, Any]:
        hits = d.platform.memory.search(q, k=k)
        return {
            "results": [
                {"layer": r.layer, "key": r.key, "text": r.text, "score": score}
                for r, score in hits
            ]
        }

    @app.get("/memory/recall")
    def memory_recall(
        q: str,
        k: int = 8,
        project_id: str | None = None,
        sources: str | None = None,
    ) -> dict[str, Any]:
        """Federated recall across EVERY memory store via the Memory Fabric:
        files, notes (LTM), the memory graph, a project's knowledge, lessons,
        and past sessions — ranked + de-duplicated. ``sources`` optionally filters
        by a comma-separated subset (files,notes,memory,knowledge,lessons,sessions)."""
        fabric = getattr(d.platform, "fabric", None)
        if fabric is None:
            raise HTTPException(status_code=503, detail="memory fabric unavailable")
        want = [s.strip() for s in (sources or "").split(",") if s.strip()] or None
        from ...workmap.clients import wall

        # The owner's own screen (the Memory page): the client wall is for
        # what a TURN is told, so nothing is walled here (v1.499.0).
        # H-21: the search model that did not answer is named, and the
        # answer said to be by words (``meaning_down``, shown on the page).
        down: list[str] = []
        with wall.owner_screen():
            hits = fabric.recall(
                q, k=max(1, min(int(k), 50)), project_id=(project_id or None), sources=want,
                meaning_down=down,
            )
        by_source: dict[str, int] = {}
        for h in hits:
            by_source[h.source] = by_source.get(h.source, 0) + 1
        out: dict[str, Any] = {
            "results": [h.as_dict() for h in hits],
            "by_source": by_source,
            "count": len(hits),
            "query": q,
        }
        if down:
            from ...memory.meaning_history import down_words

            out["meaning_down"] = down_words(down)
        return out

    # ---- import another model's memories (v1.123.0) ---------------------- #
    # (POSTs — no clash with GET /memory/{layer}/{key}; registered up here
    #  anyway per this file's ordering rule.)

    _IMPORT_PROVIDERS = {"chatgpt", "claude", "gemini", "grok", "other"}

    def _provider_label(p: str) -> str:
        p = (p or "other").strip().lower()
        return p if p in _IMPORT_PROVIDERS else "other"

    # NOTE: must register before GET /memory/{layer}/{key} (this file's
    # ordering rule) or "import"/"prompt" would be swallowed as layer/key.
    @app.get("/memory/import/prompt")
    def memory_import_prompt() -> dict[str, Any]:
        """The predefined categorized-export prompt (v1.129.0) the user
        pastes into another AI — served from the same module as its parser
        so the ask and the read-back can never drift."""
        from ...memory.importers import CATEGORIES, EXPORT_PROMPT

        return {"prompt": EXPORT_PROMPT, "categories": list(CATEGORIES)}

    @app.post("/memory/import/preview")
    async def memory_import_preview(body: MemoryImportPreviewBody) -> dict[str, Any]:
        """CANDIDATE memories from a pasted dump or an uploaded export —
        nothing is saved. The deterministic list parser runs first (offline-
        safe); prose and conversation exports go through one-shot distillation
        via a REAL model only — an invented identity fact is worse than none,
        so offline refuses with the working alternative (paste the list)."""
        from ...memory.importers import (
            DISTILL_SYSTEM,
            MAX_EXPORT_INPUT,
            extract_export_text,
            parse_categorized_dump,
            parse_memory_dump,
        )

        provider = _provider_label(body.provider)
        text = (body.text or "").strip()
        detected = ""
        if body.path:
            # Same fail-closed gate every path-accepting route uses — the
            # upload flow always passes, but a hand-crafted request must not
            # read secrets/ or protected files through the extractor.
            from ...core.fs_policy import fs_read_ok, is_protected_path
            from ...tools.base import _network_spelling

            if _network_spelling(body.path):
                raise HTTPException(
                    status_code=403, detail="path not allowed"
                )

            def _check_and_extract(raw_path: str) -> tuple[bool, str, str, str]:
                ok_read, why = fs_read_ok(raw_path)
                if not ok_read or is_protected_path(raw_path):
                    return False, why or "path not allowed", "", ""
                extracted_text, det = extract_export_text(raw_path)
                return True, "", extracted_text, det

            try:
                allowed, deny_reason, text, detected = await asyncio.to_thread(
                    _check_and_extract, body.path
                )
            except (ValueError, OSError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail=plain_failure("That import could not be read.", exc),
                )
            if not allowed:
                raise HTTPException(status_code=403, detail=deny_reason)
            if provider == "other" and detected in _IMPORT_PROVIDERS:
                provider = detected
        if not text:
            raise HTTPException(
                status_code=400,
                detail="paste your model's memory list, or upload its data export",
            )

        # The predefined-prompt shape first (v1.129.0): categories + dates
        # survive the round trip. Anything else takes the loose list parser.
        entries = parse_categorized_dump(text)
        structured = bool(entries)
        facts = [e["text"] for e in entries] if structured else parse_memory_dump(text)
        distilled = False
        used_provider = None
        # A recognizable pasted LIST needs no model at all. Prose (or an
        # export's conversation text) needs distillation to become memories —
        # but a small STRUCTURED export is already exact; never distill it.
        if not structured and len(facts) < 3:
            from ...providers.adapters.base import LLMMessage
            from ...providers.adapters.mock import MockLLMAdapter

            llm = body.llm_provider or d.platform.config.default_provider
            model = body.model or d.platform.config.default_model
            try:
                adapter = d.platform.providers.get(llm, model)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=plain_failure("That model could not be used. Choose another model in Settings.", exc))
            if isinstance(adapter, MockLLMAdapter):
                adapter, llm = d._failover_adapter("mock")
                if adapter is None:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "distilling needs a real model — connect one on the "
                            "Connections page, or paste your model's memory "
                            "LIST instead (that works offline)"
                            # v1.424.0 review (D1): names a key left out.
                            + (getattr(d, "_paid_only_note", None) or (lambda: ""))()
                        ),
                    )
            try:
                resp, used_provider, _m = await d._one_shot_complete(
                    llm, adapter, system=DISTILL_SYSTEM,
                    messages=[LLMMessage(role="user", content=text[:MAX_EXPORT_INPUT])],
                )
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=502, detail=plain_failure("The model did not answer. Try again, or choose another model.", exc))
            facts = parse_memory_dump(resp.text or "")
            distilled = True
            if not facts:
                raise HTTPException(
                    status_code=422,
                    detail="no durable memories could be extracted from this text",
                )

        # Near-duplicate flags against what Iron Jarvis ALREADY remembers —
        # surfaced, never silently merged. Degrades to no-flag on embedder
        # trouble (the attachment-RAG rule: similarity is an assist, not a gate).
        def _cos(a: list[float], b: list[float]) -> float:
            num = sum(x * y for x, y in zip(a, b))
            da = sum(x * x for x in a) ** 0.5
            db = sum(y * y for y in b) ** 0.5
            return num / (da * db) if da and db else 0.0

        candidates: list[dict[str, Any]] = []
        embedder = d.platform.embedder

        def _dedup_flags() -> list[bool]:
            """v1.226.0: the whole pass (an LTM search + embed HTTP round-trips
            per fact) runs on ONE worker thread — inline in this async handler
            it parked the loop for the sum of every embed call. A fact is
            embedded at most once (was once per hit)."""
            flags: list[bool] = []
            for fact in facts:
                dup = False
                try:
                    fact_vec: list[float] | None = None
                    # k=5 across the MERGED stores: with k=1 the round-robin gave
                    # the single slot to the brain's top lexical hit, so the
                    # import base's own copy was never consulted and re-imports
                    # sailed through unflagged on any lived-in install.
                    for h in d.platform.ltm.search(fact, k=5):
                        known = f"{h.get('title', '')}\n{h.get('snippet', '')}"
                        # Exact containment catches the common case (re-importing
                        # the same dump) deterministically; the embedder adds
                        # fuzzy matches when a real one is connected.
                        if fact.lower() in known.lower():
                            dup = True
                            break
                        if embedder is not None:
                            if fact_vec is None:
                                fact_vec = embedder.embed(fact)
                            if _cos(fact_vec, embedder.embed(known)) >= 0.93:
                                dup = True
                                break
                except Exception:  # noqa: BLE001 — a flaky embedder never blocks preview
                    dup = False
                flags.append(dup)
            return flags

        dup_flags = await asyncio.to_thread(_dedup_flags)
        for idx, fact in enumerate(facts):
            cand: dict[str, Any] = {"text": fact, "duplicate": dup_flags[idx]}
            if structured:
                cand["category"] = entries[idx]["category"]
                cand["date"] = entries[idx]["date"]
            candidates.append(cand)

        out: dict[str, Any] = {
            "candidates": candidates,
            "count": len(candidates),
            "distilled": distilled,
            "structured": structured,
            "provider": provider,
        }
        if detected:
            out["detected"] = detected
        if used_provider and distilled:
            out["llm_provider"] = used_provider
        return out

    @app.post("/memory/import/commit")
    def memory_import_commit(body: MemoryImportCommitBody) -> dict[str, Any]:
        """Write reviewed candidates into a provenance-tagged memory base
        ('chatgpt-memories', …) — its own base, not anonymously stirred into
        the brain, so recall/graph show WHERE a fact came from and the whole
        import stays deletable as a unit."""
        from datetime import date

        from ...ltm.sources import CustomSourceStore, connector_from_record
        from ...memory.importers import MAX_FACT_CHARS, MAX_FACTS

        provider = _provider_label(body.provider)
        # entries carry category+date (v1.129.0); bare items normalize to
        # the same triple so one storage loop serves both bodies.
        raw = (
            [(e.text, e.category, e.date) for e in body.entries]
            if body.entries
            else [(i, "", "") for i in (body.items or [])]
        )
        items = [
            (" ".join((f or "").split())[:MAX_FACT_CHARS], (c or "").strip(), (dt or "").strip())
            for f, c, dt in raw
            if (f or "").strip()
        ][:MAX_FACTS]
        if not items:
            raise HTTPException(status_code=400, detail="nothing selected to import")

        base = f"{provider}-memories"
        if d.platform.ltm.get(base) is None:
            root = d.platform.config.home / "imported" / provider
            root.mkdir(parents=True, exist_ok=True)
            store = CustomSourceStore(d.platform.engine)
            try:
                rec = store.add(base, "markdown", path=str(root))
            except ValueError:
                rec = next((r for r in store.list() if r.name == base), None)
                if rec is None:
                    raise HTTPException(
                        status_code=500, detail=f"could not create base '{base}'"
                    )
            from ...core import http as _http

            d.platform.ltm.register(
                connector_from_record(
                    rec,
                    secret_resolver=d.platform.secrets.get,
                    http_factory=lambda: _http.client(timeout=30, trust_env=False),
                    embedder=getattr(d.platform, "embedder", None),
                )
            )

        import hashlib

        from ...detections.redact import mask as _redact_mask

        stamp = date.today().isoformat()
        added = 0
        for fact, category, original_date in items:
            # The 4-hex tag keeps DISTINCT facts that share their first words
            # from slugging into one note (append would merge them silently).
            tag = hashlib.md5(fact.encode("utf-8")).hexdigest()[:4]
            title = str(_redact_mask(f"From {provider}: {' '.join(fact.split()[:6])[:60]} \u00b7 {tag}"))
            meta = [
                *((f"category: {category}",) if category else ()),
                *((f"original date: {original_date}",) if original_date else ()),
                f"imported from {provider} on {stamp}",
            ]
            content = str(_redact_mask(f"{fact}\n\n---\n" + "\n".join(meta)))
            try:
                d.platform.ltm.append(title, content, source=base)
                added += 1
            except Exception as exc:  # noqa: BLE001 — surface, don't half-lie
                raise HTTPException(
                    status_code=422,
                    detail=plain_failure(f"Stored {added} of {len(items)}, then stopped. Try again for the rest.", exc),
                )
        return {"added": added, "source": base}

    # NOTE: /memory/graph* must register BEFORE /memory/{layer}/{key}.
    @app.get("/memory/graph")
    def memory_graph(threshold: float = 0.45) -> dict[str, Any]:
        """The graph view of everything remembered: lessons + working memory +
        enumerable long-term notes as nodes; similarity (shared embedder) and
        user-drawn manual links as edges. Blocked pairs stay hidden."""
        from ...memory.graph import build_memory_graph

        return build_memory_graph(
            d.platform, threshold=max(0.0, min(float(threshold), 1.0))
        )

    @app.post("/memory/graph/node")
    def memory_graph_node_detail(body: GraphNodeDeleteBody) -> dict[str, Any]:
        """FULL contents of one graph node (v1.116.0) — the sidecar's read.

        The graph payload clips every snippet to ~220 chars so a 300-node
        scene stays light; "see what is in the node" needs the real text. POST
        with the id in the body (like the delete sibling) because wm keys
        legally contain ':' and '/' — a path/query param is an encoding bug
        farm. ltm nodes return partial=True with an empty text: long-term
        notes are files in the user's base and the connectors are search/append
        surfaces, not random-access readers — the sidecar says where to look.
        """
        node_id = (body.id or "").strip()
        if not node_id:
            raise HTTPException(status_code=400, detail="node id required")
        if node_id.startswith("lesson:"):
            from ...learning.models import LessonRecord

            with session_scope(d.platform.engine) as db:
                r = db.get(LessonRecord, node_id.split(":", 1)[1])
            if r is None:
                raise HTTPException(status_code=404, detail=f"no such node: {node_id}")
            return {
                "id": node_id,
                "group": "lesson",
                "text": r.text or "",
                "partial": False,
                "meta": {"created_at": str(getattr(r, "created_at", "") or "")},
            }
        if node_id.startswith("wm:"):
            parts = node_id.split(":", 3)
            if len(parts) != 4:
                raise HTTPException(status_code=400, detail=f"malformed node id: {node_id}")
            _, layer, scope, key = parts
            try:
                text = d.platform.memory.read(
                    layer, key, scope_id=None if scope == "-" else scope
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=plain_failure("That memory could not be changed.", exc))
            if text is None:
                raise HTTPException(status_code=404, detail=f"no such node: {node_id}")
            return {
                "id": node_id,
                "group": "memory",
                "text": text,
                "partial": False,
                "meta": {"layer": layer, "scope": None if scope == "-" else scope},
            }
        if node_id.startswith("ltm:"):
            base = node_id.split(":", 2)[1]
            return {
                "id": node_id,
                "group": "note",
                "text": "",
                "partial": True,
                "meta": {"base": base},
            }
        raise HTTPException(status_code=400, detail=f"unknown node kind: {node_id}")

    @app.post("/memory/graph/node/delete")
    def memory_graph_node_delete(body: GraphNodeDeleteBody) -> dict[str, Any]:
        """Delete the MEMORY behind a graph node (v1.115.0), by composite id.

        Dispatches on the id prefix the graph builder mints:
          lesson:<id>              -> the lesson row
          wm:<layer>:<scope>:<key> -> the working-memory row (scope "-" = None;
                                      the key may itself contain ':' — split 3)
          ltm:<base>:<ref>         -> REFUSED. Long-term notes are files in the
                                      user's memory base (their vault, Notion…);
                                      a canvas click must never reach into those
                                      — the error says where to manage it.
        Either way the node's graph links (manual AND blocks) are cleaned up,
        so a later note with the same key doesn't inherit ghost edges.
        """
        from ...memory.graph import MemoryLinkRecord

        node_id = (body.id or "").strip()
        if not node_id:
            raise HTTPException(status_code=400, detail="node id required")

        deleted = False
        if node_id.startswith("lesson:"):
            from ...learning.models import LessonRecord

            with session_scope(d.platform.engine) as db:
                r = db.get(LessonRecord, node_id.split(":", 1)[1])
                if r is not None:
                    db.delete(r)
                    db.commit()
                    deleted = True
            if deleted:
                from ...profile.share import notify_changed

                # v1.306.0: a preference deleted from the graph leaves the
                # shared Build block too (debounced, off the loop).
                notify_changed()
        elif node_id.startswith("wm:"):
            parts = node_id.split(":", 3)
            if len(parts) != 4:
                raise HTTPException(status_code=400, detail=f"malformed node id: {node_id}")
            _, layer, scope, key = parts
            try:
                deleted = d.platform.memory.delete(
                    layer, key, scope_id=None if scope == "-" else scope
                )
            except ValueError as exc:  # unknown layer
                raise HTTPException(status_code=400, detail=plain_failure("That memory could not be removed.", exc))
        elif node_id.startswith("ltm:"):
            base = node_id.split(":", 2)[1]
            raise HTTPException(
                status_code=400,
                detail=(
                    f"this note lives in the '{base}' memory base — manage it "
                    "there (deleting from the graph would reach into your own "
                    "files)"
                ),
            )
        else:
            raise HTTPException(status_code=400, detail=f"unknown node kind: {node_id}")

        if not deleted:
            raise HTTPException(status_code=404, detail=f"no such node: {node_id}")

        # Sweep this node's edges — manual links AND similarity blocks — so a
        # future item reusing the key starts clean.
        with session_scope(d.platform.engine) as db:
            from sqlmodel import or_, select as _select

            rows = list(
                db.exec(
                    _select(MemoryLinkRecord).where(
                        or_(MemoryLinkRecord.a == node_id, MemoryLinkRecord.b == node_id)
                    )
                )
            )
            for r in rows:
                db.delete(r)
            db.commit()
        return {"deleted": node_id, "links_removed": len(rows)}

    @app.post("/memory/graph/link")
    def memory_graph_link(body: GraphLinkBody) -> dict[str, Any]:
        """User-drawn connection between two nodes (lifts any block)."""
        from ...memory.graph import set_link

        try:
            return set_link(d.platform, body.a.strip(), body.b.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Those memories could not be linked.", exc))

    @app.post("/memory/graph/unlink")
    def memory_graph_unlink(body: GraphLinkBody) -> dict[str, Any]:
        """Disconnect two nodes: manual links are deleted; similarity edges are
        blocked (persisted) so they never reappear."""
        from ...memory.graph import remove_link

        try:
            return remove_link(d.platform, body.a.strip(), body.b.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Those memories could not be unlinked.", exc))

    @app.get("/memory/{layer}/{key}")
    def memory_read(layer: str, key: str, scope_id: str | None = None) -> dict[str, Any]:
        """Read one working-memory entry. ``scope_id`` addresses the same
        (layer, key, scope) triple POST /memory writes — omitted means the
        unscoped record, since ``_find`` treats None as ``scope_id IS NULL``
        rather than "any scope". Without this param a scoped write would not be
        readable back through the API at all."""
        text = d.platform.memory.read(layer, key, scope_id=scope_id)
        if text is None:
            raise HTTPException(status_code=404, detail="not found")
        return {"layer": layer, "key": key, "text": text, "scope_id": scope_id}
