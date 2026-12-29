"""Knowledge routes: artifacts, file search, long-term memory sources.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import httpx

from fastapi import FastAPI, HTTPException
from pathlib import Path
from typing import Any

from ...core.failures import plain_failure
from .. import app as _app
from ..schemas import IngestDocumentBody, LTMAppend, LTMSourceBody
from ...core.fs_policy import fs_read_ok, is_protected_path

#: Total wall-clock the /ltm/sources listing will spend on REMOTE availability
#: probes (v1.173.0). Each connector already bounds its own probe, but the page
#: polls this endpoint on a timer and three dead brains in a row would still
#: add up. Bases past the budget report an honest "not checked" (available
#: null) instead of a made-up verdict, and the next poll — arriving with warm
#: caches for the ones already checked — reaches them. Module-level so tests
#: can drive the exhausted-budget path without waiting for it.
_LTM_PROBE_BUDGET = 6.0


def _monotonic() -> float:
    """The clock the probe budget reads (a seam: a test moves the time
    itself. On a slow machine the reads before a probe took over half of a
    one-second budget, and a test of "what is left" then failed on real
    time)."""
    import time

    return time.monotonic()


def _unprobed(conn: Any, reason: str) -> dict[str, Any]:
    """The row for a remote base this listing deliberately did NOT check.

    It still carries ``path``: the row a user is most likely to question is the
    one with no verdict, and the location is exactly what they check against
    reality. ``location()`` is a pure accessor (no network), so filling it costs
    nothing — and a connector that predates it simply has no path, as before.
    """
    where = getattr(conn, "location", None)
    return {
        "available": None,
        "detail": f"not checked yet — {reason}",
        "path": str(where() or "") if callable(where) else "",
    }


def _base_health(conn: Any, kind: str, *, probe: bool, refresh: bool, deadline: float) -> dict[str, Any]:
    """THE health reading of one live base, the listing's rules (v1.172.0 /
    v1.173.0): a local base is checked at once; a network base is served
    from its own cache, re-checked only under ``probe`` or ``refresh``
    (which also drops the cache), and handed the time left before
    ``deadline``; a kind with no probe claims nothing (``available: None``).
    BLOCKING, never raises (a failing probe is ``available: False`` with
    the error's name). Wave C (item 28): also what :func:`read_back` asks
    right after an add, so the Memory page and chat's ``memory_base_add``
    say the same thing about a new base."""
    health = getattr(conn, "health", None)
    info: dict[str, Any] = {}
    if not callable(health):
        # Remote kinds (Notion/cloud/http_rag) have no cheap local probe;
        # claim nothing rather than a comforting default.
        return {"available": None, "detail": ""}
    cached = getattr(conn, "cached_health", None)
    try:
        if callable(cached):  # a NETWORK probe — cache + budget apply
            if refresh:
                invalidate = getattr(conn, "invalidate_health", None)
                if callable(invalidate):
                    invalidate()
            verdict = cached()
            left = deadline - _monotonic()
            if verdict is not None:
                info.update(verdict)
            elif not (probe or refresh):
                info.update(
                    _unprobed(
                        conn,
                        "this listing does not run network checks; the "
                        "Memory page's base card checks it (or ask for "
                        "it with probe=true)",
                    )
                )
            elif left <= 0:
                info.update(
                    _unprobed(
                        conn,
                        "other bases used up this page's check budget; "
                        "it is re-checked on the next refresh",
                    )
                )
            else:
                info.update(health(timeout=max(0.05, left)))
        else:
            info.update(health())
    except Exception as exc:  # noqa: BLE001 — a listing never 500s
        # A fragment on purpose (lead review): this detail is read on its own
        # in the listing and inside "Added, but it is not answering: …", as
        # the other details of this function are.
        info.update({"available": False, "detail": plain_failure("it could not be reached", exc)})
    return info


#: Wave C (item 28): what a just-added base is told back in, one sentence,
#: the SAME on the Memory page and in chat's ``memory_base_add``.
ADDED_ANSWERING = "Added and answering."
ADDED_NOT_ANSWERING = "Added, but it is not answering: {detail}"
ADDED_UNCHECKED = "Added. It is not checked until you search it."
ADDED_NOT_LIVE = "Added, but it is not live yet: {detail}"


def added_words(answering: Any, detail: str = "") -> str:
    """The read-back sentence for ``answering`` True / False / None."""
    detail = " ".join(str(detail or "").split())
    if answering is True:
        return ADDED_ANSWERING
    if answering is False:
        body = detail or "it did not answer"
        return ADDED_NOT_ANSWERING.format(detail=body if body.endswith((".", "!", "?")) else body + ".")
    return ADDED_UNCHECKED + (f" ({detail.rstrip('.')}.)" if detail else "")


def read_back(d: Any, name: str, *, budget: float | None = None) -> dict[str, Any]:
    """Wave C (item 28): read a memory base BACK right after it was added —
    ``{answering: True|False|None, detail, words}`` — through the listing's
    own :func:`_base_health` (a probe, with the listing's budget), so "added
    and answering" is never claimed by the add alone. A base the live set
    does not hold answers ``False``. BLOCKING, never raises."""
    from ...ltm.sources import CustomSourceStore

    try:
        conn = d.platform.ltm.get(name)
    except Exception:  # noqa: BLE001
        conn = None
    if conn is None:
        detail = "it is saved, but not in the live set"
        return {"answering": False, "detail": detail, "words": ADDED_NOT_LIVE.format(detail=detail + ".")}
    try:
        rec = CustomSourceStore(d.platform.engine).get(name)
        kind = str(getattr(rec, "kind", "") or name)
    except Exception:  # noqa: BLE001
        kind = name
    deadline = _monotonic() + (float(budget) if budget is not None else _LTM_PROBE_BUDGET)
    info = _base_health(conn, kind, probe=True, refresh=True, deadline=deadline)
    answering = info.get("available")
    detail = str(info.get("detail") or "")
    return {"answering": answering if isinstance(answering, bool) else None, "detail": detail,
            "words": added_words(answering if isinstance(answering, bool) else None, detail)}


def _safe_ltm_http_client(timeout: float = 30.0) -> Any:
    """C11-A7 (P1): Build a sync HTTP client for custom LTM connectors with
    ``trust_env=False`` and ``follow_redirects=False`` so ambient proxy vars
    and HTTP redirects cannot exfiltrate vaulted LTM tokens. Falls back ONLY
    for monkeypatched non-httpx test doubles that omit those kwargs."""
    target = httpx.Client
    is_real = getattr(target, "__module__", "").startswith("httpx")
    kw: dict[str, Any] = {
        "timeout": timeout,
        "trust_env": False,
        "follow_redirects": False,
    }
    try:
        return target(**kw)
    except TypeError:
        if is_real:
            raise
        kw.pop("trust_env", None)
        kw.pop("follow_redirects", None)
        return target(**kw)


def add_ltm_source_record(d: Any, body: LTMSourceBody) -> dict[str, Any]:
    """THE add of a custom memory base (v1.438.0: lifted out of ``POST
    /ltm/sources`` so chat's ``memory_base_add`` adds the same way): a new
    secret goes into the vault (only its NAME on the record), the record is
    saved, and the base is registered LIVE (no restart). BLOCKING; raises
    ``HTTPException(400)``. Wave C (item 28): the answer also carries the
    READ-BACK (:func:`read_back`) — ``answering`` and ``words`` — so every
    door says whether the new base answers, in the same words."""
    import re

    from ...ltm.sources import CustomSourceStore, connector_from_record
    from ...phone.context import from_phone

    import json

    if from_phone():
        raise HTTPException(
            status_code=403,
            detail="Memory bases are added on your PC. Open this on your PC: Memory.",
        )

    store = CustomSourceStore(d.platform.engine)
    _slug = re.sub(r"[^a-zA-Z0-9_]+", "_", body.name.strip().lower())
    # A NEW secret (SSH password / http_rag / notion / mcp bearer) is stored in
    # the ENCRYPTED vault ONLY after store.add validates the source settings
    # (C12-A5: rejected SSRF/invalid URLs never pollute the vault).
    token_secret = body.token_secret
    pending_secret: tuple[str, str] | None = None
    if body.kind == "ssh" and body.password.strip():
        token_secret = f"ltm_{_slug}_ssh"
        pending_secret = (token_secret, body.password.strip())
    elif body.kind == "http_rag" and body.token.strip():
        token_secret = f"ltm_{_slug}_http_rag"
        pending_secret = (token_secret, body.token.strip())
    elif body.kind == "notion" and body.token.strip():
        token_secret = f"ltm_{_slug}_notion"
        pending_secret = (token_secret, body.token.strip())
    elif body.kind == "mcp" and body.token.strip():
        token_secret = f"ltm_{_slug}_mcp"
        pending_secret = (token_secret, body.token.strip())
    try:
        rec = store.add(
            body.name,
            body.kind,
            path=body.path,
            database_id=body.database_id,
            token_secret=token_secret,
            host=body.host,
            port=body.port,
            username=body.username,
            key_path=body.key_path,
            endpoint_url=body.endpoint_url,
            config_json=json.dumps(body.config) if body.config else "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=plain_failure("That memory base could not be saved.", exc))
    if pending_secret is not None:
        d.platform.secrets.set(pending_secret[0], pending_secret[1], kind="token")
    try:  # register it live so it's searchable without a restart
        conn = connector_from_record(
            rec,
            secret_resolver=d.platform.secrets.get,
            http_factory=_safe_ltm_http_client,
            credential_resolver=d.platform.connections.credential,
            # The SHARED embedder (same as the boot-time sources) — falling
            # back to memory's mock only when the platform predates the field.
            embedder=(
                getattr(d.platform, "embedder", None)
                or getattr(getattr(d.platform, "memory", None), "embedder", None)
            ),
        )
        d.platform.ltm.register(conn)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=400, detail=plain_failure("The memory base was saved but could not be opened. Check its settings.", exc)
        )
    back = read_back(d, rec.name)
    return {"name": rec.name, "kind": rec.kind, "answering": back["answering"], "words": back["words"]}


def remove_ltm_source_record(d: Any, name: str) -> dict[str, Any]:
    """THE removal of a custom memory base, from the record AND the live set
    (v1.438.0: lifted out of ``DELETE /ltm/sources/{name}``). BLOCKING."""
    from ...ltm.sources import CustomSourceStore
    from ...phone.context import from_phone

    if from_phone():
        raise HTTPException(
            status_code=403,
            detail="Memory bases are removed on your PC. Open this on your PC: Memory.",
        )

    removed = CustomSourceStore(d.platform.engine).remove(name)
    unloaded = False
    if removed:
        conn = d.platform.ltm.get(name)
        unloaded = bool(d.platform.ltm.deregister(name))
        close = getattr(getattr(conn, "_client", None), "close", None)
        if callable(close):
            try:
                from ...ltm.mcp_brain import _resolve_maybe_async

                _resolve_maybe_async(close())
            except Exception:  # noqa: BLE001 — the base is gone either way
                pass
    return {"removed": removed, "unloaded": unloaded}


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/artifacts")
    def artifacts(session_id: str = "") -> dict[str, Any]:
        """All artifact names; or — with ?session_id= — the artifacts a specific
        session GENERATED (so a project task can show what it produced),
        newest first with media flags for the gallery/lightbox."""
        sid = session_id.strip()
        if not sid:
            return {"artifacts": d.platform.artifacts.list_names()}
        from sqlmodel import select

        from ...artifacts.models import ArtifactRecord
        from ...core.db import session_scope
        from ...creative.service import media_kind

        with session_scope(d.platform.engine) as db:
            rows = list(
                db.exec(
                    select(ArtifactRecord)
                    .where(ArtifactRecord.session_id == sid)
                    .order_by(ArtifactRecord.created_at.desc())  # type: ignore[attr-defined]
                )
            )
        seen: set[str] = set()
        items = []
        for r in rows:
            if r.name in seen:  # one card per artifact name (store versions it)
                continue
            seen.add(r.name)
            from pathlib import Path as _P

            items.append(
                {
                    "name": r.name,
                    "version": r.version,
                    "kind": r.kind,
                    "filename": _P(r.path).name,
                    "media": media_kind(r.path)
                    or ("image" if r.kind == "screenshot" else None),
                    "size": r.size,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "url": f"/creative/file/{r.name}",
                }
            )
        return {"artifacts": items, "session_id": sid}

    #: Never stringify an artifact bigger than this. The store holds generated
    #: MEDIA (mp4/png/mp3), and this endpoint used to hand every byte back as
    #: text: a 65 MB video became a 155 MB JSON body of U+FFFD replacement
    #: characters, which froze the browser laying it out. Text artifacts are
    #: kilobytes, so a 1 MB ceiling costs nothing real.
    _ARTIFACT_TEXT_MAX = 1_000_000

    @app.get("/artifacts/{name}")
    def artifact(name: str) -> dict[str, Any]:
        """One artifact's metadata, plus its content ONLY when it is genuinely
        text of sane size. ``content`` is null otherwise and ``content_note``
        says why — binary media is served properly by ``/creative/file/{name}``,
        and code lives in ``/code-artifacts``."""
        art = d.platform.artifacts.latest(name)
        if art is None:
            raise HTTPException(status_code=404, detail="no such artifact")
        content: str | None = None
        note = ""
        if art.size > _ARTIFACT_TEXT_MAX:
            note = (
                f"{art.size} bytes — too large to show as text; "
                f"fetch /creative/file/{name} instead"
            )
        else:
            raw = b""
            try:
                raw = d.platform.artifacts.read(name)
            except Exception:  # noqa: BLE001 — unreadable file, report honestly
                note = "artifact could not be read"
            if not note:
                # STRICT decode: unlike decode(..., "replace") this actually
                # RAISES on binary, which is the signal we want. "replace"
                # silently produced megabytes of garbage and made the old
                # except-branch below dead code.
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    note = f"binary artifact ({art.size} bytes) — not text"
        return {
            "name": art.name,
            "version": art.version,
            "size": art.size,
            "versions": d.platform.artifacts.versions(name),
            "content": content,
            "content_note": note,
        }

    def _unc_root_allowed(raw_root: str) -> bool:
        """True when a UNC/network share root is explicitly configured in
        ``readable_folders`` or ``search_roots`` (lexical check only, never
        touches SMB; C15-C8)."""
        from ...core.fs_policy import _share_form, setting_folders

        norm_target = _share_form(raw_root).casefold().rstrip("\\")
        if not norm_target.startswith("\\\\") or len(norm_target) <= 2:
            return False
        cfg = getattr(d.platform, "config", None)
        configured: list[str] = list(setting_folders())
        extra = getattr(cfg, "search_roots", None) if cfg is not None else None
        if isinstance(extra, (list, tuple)):
            configured.extend(str(r) for r in extra if isinstance(r, str) and r.strip())
        for cand in configured:
            cs = str(cand).strip()
            if not cs.startswith(("\\\\", "//", "\\??\\", "/??/")):
                continue
            norm_cfg = _share_form(cs).casefold().rstrip("\\")
            if not norm_cfg.startswith("\\\\") or len(norm_cfg) <= 2:
                continue
            if norm_target == norm_cfg or norm_target.startswith(norm_cfg + "\\"):
                return True
        return False

    @app.get("/filesearch/drives")
    def filesearch_drives() -> dict[str, Any]:
        from ...filesearch.service import list_drives
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Local files and drives are searched directly on your PC only. Open this on your PC: Documents.",
            )
        return {"drives": list_drives()}

    @app.get("/filesearch")
    def filesearch(
        q: str, mode: str = "content", limit: int = 50, root: str | None = None
    ) -> dict[str, Any]:
        from ...phone.context import from_phone
        from ...tools.base import _network_spelling

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Local files and drives are searched directly on your PC only. Open this on your PC: Documents.",
            )
        clamped_limit = max(1, min(int(limit), 500))
        raw_root = str(root).strip() if root else ""
        if raw_root:
            if (
                raw_root.startswith(("\\\\", "//", "\\??\\", "/??/"))
                or _network_spelling(raw_root)
            ) and not _unc_root_allowed(raw_root):
                raise HTTPException(
                    status_code=403,
                    detail="Network share folders must be added to your allowed folders on your PC before searching them.",
                )
            ok, reason = fs_read_ok(raw_root)
            if not ok:
                raise HTTPException(status_code=403, detail=reason)
        roots = [Path(raw_root)] if raw_root else None
        results = d.platform.filesearch.search(q, mode=mode, limit=clamped_limit, roots=roots)
        # Filter protected/out-of-allowlist hits (a default-root search can reach
        # them) — same as the agent file_search tool.
        results = [
            r
            for r in results
            if not is_protected_path(r.get("path", "")) and fs_read_ok(r.get("path", ""))[0]
        ]
        return {"results": results}

    @app.get("/ltm/search")
    def ltm_search(q: str, source: str | None = None, k: int = 5) -> dict[str, Any]:
        try:
            return {"results": d.platform.ltm.search(q, k=k, source=source)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That search could not run.", exc))

    @app.post("/ltm/append")
    def ltm_append(body: LTMAppend) -> dict[str, Any]:
        from ...detections.redact import mask as _redact_mask

        try:
            src = body.source or d.platform.ltm.default_source()
            safe_title = str(_redact_mask(body.title))
            safe_content = str(_redact_mask(body.content))
            ref = d.platform.ltm.append(safe_title, safe_content, source=src)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That note could not be saved.", exc))
        return {"ref": ref, "source": src}

    @app.post("/ltm/ingest-document")
    def ltm_ingest_document(body: IngestDocumentBody) -> dict[str, Any]:
        """Convert an uploaded document (PDF/office/HTML/text) to clean Markdown
        and store it DURABLY in long-term memory — so a PDF becomes a searchable
        knowledge-base note, not throwaway chat grounding. Structure-preserving
        for PDFs (markitdown); falls back to flattened text on any converter issue.
        """
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Documents are added to memory bases on your PC only. Open this on your PC: Memory.",
            )
        import base64
        import re
        import tempfile
        from pathlib import Path as _Path

        from ...documents import document_to_markdown

        approx_bytes = (len(body.content_b64) * 3) // 4
        if approx_bytes > _app._MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"document too large (~{approx_bytes // (1024 * 1024)} MB); "
                    f"limit is {_app._MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
                ),
            )
        safe_name = (
            re.sub(r"[^A-Za-z0-9._-]", "_", body.filename).strip("._") or "document"
        )
        try:
            data = base64.b64decode(body.content_b64, validate=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=plain_failure("That file could not be read. Choose another file.", exc))

        tmpdir = tempfile.mkdtemp(prefix="ij-ingest-")
        tmp = _Path(tmpdir) / safe_name
        try:
            tmp.write_bytes(data)
            markdown = document_to_markdown(tmp)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail=plain_failure("That document could not be converted.", exc)
            )
        finally:
            try:
                tmp.unlink(missing_ok=True)
                _Path(tmpdir).rmdir()
            except OSError:
                pass

        if not markdown.strip():
            raise HTTPException(
                status_code=422,
                detail="no extractable text in document (scanned image PDF?)",
            )
        from ...detections.redact import mask as _redact_mask

        title = str(_redact_mask(body.title.strip() or _Path(safe_name).stem))
        safe_markdown = str(_redact_mask(markdown))
        try:
            src = body.source or d.platform.ltm.default_source()
            ref = d.platform.ltm.append(title, safe_markdown, source=src)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That document could not be added to memory.", exc))
        return {
            "ref": ref,
            "source": src,
            "title": title,
            "chars": len(safe_markdown),
        }

    @app.get("/ltm/browse")
    def ltm_browse(source: str = "", limit: int = 30) -> dict[str, Any]:
        """Recent/enumerable items from ONE long-term source: an MCP memory
        base's list tool, or a markdown vault's files. Search-only sources
        return an honest note instead of pretending to be empty."""
        import os as _os
        from pathlib import Path as _Path

        from ...detections.redact import mask as _redact_mask
        from ...phone.context import from_phone

        on_phone = from_phone()
        ltm = d.platform.ltm
        name = (source or "").strip() or ltm.default_source()
        conn = ltm.get(name) if name else None
        if conn is None:
            raise HTTPException(status_code=404, detail=f"no such source: {name}")
        cap = max(1, min(int(limit or 30), 100))

        def _safe_ref(raw_ref: Any, root: Any = None) -> str:
            from pathlib import PureWindowsPath as _PureWindowsPath

            text_ref = str(raw_ref or "")
            if on_phone and text_ref:
                looks_win = "\\" in text_ref or (
                    len(text_ref) >= 2 and text_ref[0].isalpha() and text_ref[1] == ":"
                )
                if root is not None:
                    try:
                        rel = _Path(text_ref).resolve().relative_to(_Path(root).resolve())
                        text_ref = rel.as_posix()
                    except Exception:  # noqa: BLE001
                        text_ref = _PureWindowsPath(text_ref).name if looks_win else _Path(text_ref).name
                elif _os.path.isabs(text_ref) or text_ref.startswith(("\\\\", "//")) or looks_win:
                    text_ref = _PureWindowsPath(text_ref).name if looks_win else _Path(text_ref).name
            return str(_redact_mask(text_ref))

        lister = getattr(conn, "list_items", None)
        if callable(lister):
            try:
                raw_items = lister(limit=cap)
                safe_items: list[Any] = []
                for it in raw_items or []:
                    if isinstance(it, dict):
                        row = dict(it)
                        if "title" in row and isinstance(row["title"], str):
                            row["title"] = str(_redact_mask(row["title"]))
                        if "snippet" in row and isinstance(row["snippet"], str):
                            row["snippet"] = str(_redact_mask(row["snippet"]))
                        if "ref" in row:
                            row["ref"] = _safe_ref(row.get("ref"))
                        safe_items.append(row)
                    else:
                        safe_items.append(it)
                return {"source": name, "items": safe_items, "note": ""}
            except Exception as exc:  # noqa: BLE001 — honest per-source failure
                return {"source": name, "items": [], "note": plain_failure("This memory base could not list its notes.", exc)}
        files = getattr(conn, "_files", None)
        read = getattr(conn, "_read", None)
        if callable(files) and callable(read):
            items: list[dict[str, Any]] = []
            vault_root = getattr(conn, "dir", None) or getattr(conn, "root", None) or getattr(conn, "path", None)
            try:
                for p in list(files())[:cap]:
                    try:
                        text = read(p) or ""
                    except Exception:  # noqa: BLE001
                        continue
                    masked_snippet = str(_redact_mask(text[:600]))[:300]
                    items.append(
                        {
                            "title": str(_redact_mask(str(getattr(p, "stem", p)))),
                            "snippet": masked_snippet,
                            "ref": _safe_ref(p, root=vault_root),
                            "source": name,
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                return {"source": name, "items": [], "note": plain_failure("This memory base could not list its notes.", exc)}
            return {"source": name, "items": items, "note": ""}
        return {
            "source": name,
            "items": [],
            "note": (
                f"{name} is search-only — it can't list its items. "
                "Recall search still reaches it."
            ),
        }

    @app.get("/ltm/sources")
    def ltm_sources(refresh: bool = False, probe: bool = False) -> dict[str, Any]:
        """Registered memory sources + the LIVE bases.

        v1.172.0 ADDITIVE ``bases``: each active connector with whether it can
        actually be read right now. A base whose folder moved used to be
        indistinguishable from a base with no matches — the app answered from
        nothing and looked healthy doing it. ``sources`` and ``active`` are
        unchanged for existing callers.

        v1.173.0: REMOTE bases can answer too — but only when ASKED. A
        connector exposing ``cached_health`` costs a network round trip, so it
        is served from its own cache first, and an uncached one is probed only
        under ``probe=true`` (or ``refresh=true``, the explicit "re-check now",
        which also drops those caches). The default listing stays as instant as
        it was in v1.172.0: two pre-existing callers
        (``components/memory/LongTerm.tsx``, ``app/projects/[id]/page.tsx``)
        want only ``sources``/``active`` and must not start paying for network
        probes of a dead brain because a new card wanted them. Local bases (an
        instant ``stat``) are always checked, as before.

        Every probe shares the endpoint-wide ``_LTM_PROBE_BUDGET`` and is
        HANDED the time that is left, so the total really is bounded by it: the
        guard alone only decided whether to START a probe, and a probe started
        just inside the deadline could still run its own full timeout on top.
        (The contract for a network connector is therefore: exposing
        ``cached_health`` means ``health()`` also takes ``timeout=`` and
        ``location()`` answers without touching the network.)
        This handler is ``def``, not ``async def``, so FastAPI runs it in the
        threadpool: no probe ever touches the event loop.
        """
        from ...ltm.sources import CustomSourceStore

        deadline = _monotonic() + _LTM_PROBE_BUDGET
        bases: list[dict[str, Any]] = []
        # v1.408.0: a custom base's KIND is its record's kind — the connector's
        # ``name`` is the base's own name (``conn.name = rec.name``), so the
        # listing used to say a base named "hermes-brain" was of kind
        # "hermes-brain". Built-ins (brain, obsidian, notion) are their name.
        _records = CustomSourceStore(d.platform.engine).list()
        _kinds = {r.name: r.kind for r in _records}
        for base_name in d.platform.ltm.sources():
            conn = d.platform.ltm.get(base_name)
            info: dict[str, Any] = {"name": base_name, "kind": _kinds.get(base_name, base_name)}
            if _kinds.get(base_name) == "mcp":
                info["tools_set_up"] = bool(getattr(conn, "roles", None))
            # ONE health reading (Wave C: read_back asks the same function).
            info.update(_base_health(conn, info["kind"], probe=probe, refresh=refresh, deadline=deadline))
            bases.append(info)
        return {
            "sources": [s.model_dump() for s in _records],
            "active": d.platform.ltm.sources(),
            "bases": bases,
        }

    @app.post("/ltm/sources")
    def add_ltm_source(body: LTMSourceBody) -> dict[str, Any]:
        """Add a memory base and register it live (:func:`add_ltm_source_record`
        — chat's ``memory_base_add`` calls the same body)."""
        return add_ltm_source_record(d, body)

    @app.delete("/ltm/sources/{name}")
    def remove_ltm_source(name: str) -> dict[str, Any]:
        """Remove a custom memory base — from the LIVE set too (v1.408.0).
        Only the record was deleted before, so the base kept answering
        searches (and took saves) until the next restart. A built-in base
        has no record and is left alone."""
        return remove_ltm_source_record(d, name)

    # -- v1.408.0: which tool of an MCP memory base does what ---------------
    def _mcp_record(name: str):
        from ...ltm.sources import CustomSourceStore

        rec = CustomSourceStore(d.platform.engine).get(name)
        if rec is None or rec.kind != "mcp":
            raise HTTPException(status_code=404, detail=f"{name} is not an MCP memory base.")
        return rec

    def _roles_view(name: str, rec) -> dict[str, Any]:
        from ...ltm import mcp_roles

        conn = d.platform.ltm.get(name)
        saved = mcp_roles.decode(getattr(rec, "roles_json", ""))
        view: dict[str, Any] = {
            "tools": [], "roles": list(mcp_roles.ROLES), "proposed": {r: None for r in mcp_roles.ROLES},
            "saved": saved, "problems": {}, "sources": list(mcp_roles.SOURCES),
        }
        try:
            tools = conn.tool_list() if conn is not None and hasattr(conn, "tool_list") else []
        except Exception as exc:  # noqa: BLE001 — said, never a 500
            view["error"] = f"could not list {name}'s tools: {str(exc)[:300]}"
            return view
        view["tools"] = [mcp_roles.tool_view(t) for t in tools]
        view["proposed"] = mcp_roles.propose(tools)
        shown = saved or view["proposed"]
        view["problems"] = {
            r: mcp_roles.problems(r, (shown or {}).get(r), tools) for r in mcp_roles.ROLES
        }
        return view

    @app.get("/ltm/sources/{name}/roles")
    def ltm_source_roles(name: str) -> dict[str, Any]:
        """The server's tools, the app's PROPOSED role for each (a suggestion
        only), what the user CONFIRMED, and each role's problems. Sync: the
        tool listing is a network call, run in the threadpool."""
        return _roles_view(name, _mcp_record(name))

    @app.put("/ltm/sources/{name}/roles")
    def ltm_source_roles_save(name: str, body: dict[str, Any]) -> dict[str, Any]:
        """Confirm which tool does what. Validated against the server's own
        schemas (a required setting with no value, a write tool as the reader
        and an unknown tool are each a 400 sentence); the live base uses it at
        once."""
        import json as _json

        from ...core.db import session_scope
        from ...ltm import mcp_roles
        from ...ltm.sources import LTMSourceRecord
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Memory base roles are changed on your PC. Open this on your PC: Memory.",
            )

        rec = _mcp_record(name)
        conn = d.platform.ltm.get(name)
        try:
            tools = conn.tool_list() if conn is not None and hasattr(conn, "tool_list") else []
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=409, detail=plain_failure(f"Could not reach {name} to check its tools.", exc)
            ) from None
        try:
            roles = mcp_roles.clean((body or {}).get("roles"), tools)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Those roles could not be saved.", exc)) from None
        with session_scope(d.platform.engine) as db:
            row = db.get(LTMSourceRecord, rec.id)
            row.roles_json = _json.dumps(roles) if roles else ""
            db.add(row)
            db.commit()
            db.refresh(row)
            rec = row
            db.expunge(row)
        if conn is not None:
            conn.roles = roles or None
        return _roles_view(name, rec)
