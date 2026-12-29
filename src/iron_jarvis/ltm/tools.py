"""Agent-facing long-term-memory tools (§19 tool interface).

Two thin tools over :class:`LongTermMemory`, each constructed with the manager
injected:

* ``ltm_search`` — search one source or merge across all connectors.
* ``ltm_append`` — append a note/page (defaults to the built-in ``brain`` store).

``ltm_tools(manager)`` builds the pair for registration in the tool registry.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..tools.base import Reversibility, Tool, ToolContext, ToolResult
from ..tools.undo import (
    RevertConflict,
    delete_preimage,
    guard_unchanged,
    make_file_descriptor,
    read_envelope,
    resolve_prior_bytes,
    sha256_bytes,
    sha256_target,
)
from .base import slugify
from .manager import LongTermMemory


def _local_only_refusal(source: str, done: str) -> str:
    """The one sentence a local-only chat gets for a memory base that is not
    on this PC (v1.332.0)."""
    return (
        f"This chat is local only, so nothing was {done} {source}: "
        "that memory base is not on this PC."
    )


_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _wall_allows_ltm_slug(
    wall: Any, turn: Any, cmap: Any, *tokens: str
) -> bool:
    """Case-insensitive, unslugified Client Wall check for LTM connector names,
    file paths/stems, and titles (C21-B4). Mirrors ``memory/fabric._slug_allowed``
    so lowercase/hyphenated names like ``acme-corp-retainer.md`` or
    ``acme-corp-vault`` cannot bypass ``wall.may_tell``'s case-sensitive prose
    matcher. Fails closed on error."""
    import re as _re

    for raw in tokens:
        text = str(raw or "").strip()
        if not text:
            continue
        candidates: list[str] = [text]
        for seg in _re.split(r"[/\\]+", text):
            seg = seg.strip()
            if not seg:
                continue
            candidates.append(seg)
            stem = Path(seg).stem
            if stem and stem != seg:
                candidates.append(stem)
        seen: set[str] = set()
        for cand in candidates:
            spaced = " ".join(_re.sub(r"[-_./\\]+", " ", cand).split())
            if not spaced or spaced in seen:
                continue
            seen.add(spaced)
            try:
                found = wall.names_in(cmap, spaced)
            except Exception:  # noqa: BLE001 — fail closed
                return False
            if found is None:
                return False
            if not found:
                continue
            if (
                not getattr(turn, "ok", True)
                or getattr(turn, "outside", False)
                or getattr(turn, "spans", False)
            ):
                return False
            owner = getattr(turn, "owner", None)
            if owner is not None:
                if not (found <= {owner}):
                    return False
                continue
            named = set(getattr(turn, "named", ()) or ())
            confirmed = {
                str(o)[len("client:") :]
                for o in found
                if str(o).startswith("client:")
            }
            if confirmed and not (confirmed <= named):
                return False
            if any(not str(o).startswith("client:") for o in found):
                return False
    return True


def _may_tell_chunked(
    wall: Any,
    turn: Any,
    cmap: Any,
    *,
    folder: str = "",
    title: str = "",
    files: list[str] | tuple[str, ...] = (),
    text: str = "",
) -> bool:
    full = str(text or "")
    if not wall.may_tell(
        turn, cmap, folder=folder, title=title, files=files, snippet=full[:_WALL_CHUNK_CHARS]
    ):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = _WALL_CHUNK_STEP
    while pos < len(full):
        if not wall.may_tell(
            turn, cmap, folder=folder, title="", files=(), snippet=full[pos : pos + _WALL_CHUNK_CHARS]
        ):
            return False
        pos += _WALL_CHUNK_STEP
    return True


def _wall_filter_ltm_hits(
    engine: Any,
    manager: Any,
    source: str | None,
    hits: list[dict[str, Any]],
) -> tuple[bool, list[dict[str, Any]], str]:
    """Enforce ``workmap.clients.wall`` on LTM search hits whenever
    ``turn.outside`` or ``turn.owner`` is active (or ``not turn.ok``).
    Checks connector folder, note path, title, snippet, and full note text
    in chunks; fails closed if the Client Wall cannot be read. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall
    from .base import NoteOpUnsupported

    if wall.on_owner_screen():
        return True, hits, ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        cmap = client_store.EMPTY_MAP
    else:
        try:
            cmap = client_store.load_wall_map(engine)
            if not isinstance(cmap, client_store.ClientMap):
                if engine is None and not strict:
                    return True, hits, ""
                return False, [], "The Client Wall could not be verified, so memory results were withheld."
        except Exception:  # noqa: BLE001 — fail closed when unreadable
            if engine is None and not strict:
                return True, hits, ""
            return False, [], "The Client Wall could not be verified, so memory results were withheld."
        has_clients = bool(
            cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
        )
        if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
            return True, hits, ""

    kept: list[dict[str, Any]] = []
    for h in hits or []:
        if not isinstance(h, dict):
            continue
        hit_src = h.get("source") or source
        conn = manager.get(hit_src) if hit_src else None
        conn_dir = str(getattr(conn, "dir", "") or "")
        ref = str(h.get("ref") or h.get("path") or "")
        note_path = ""
        if ref:
            if Path(ref).is_absolute():
                note_path = ref
            elif conn is not None and hasattr(conn, "_note_path"):
                try:
                    note_path = str(conn._note_path(ref))
                except Exception:  # noqa: BLE001
                    note_path = str(Path(conn_dir) / ref) if conn_dir else ""
            elif conn_dir:
                note_path = str(Path(conn_dir) / ref)
        hit_folder = wall.parent_folder(note_path) if note_path else conn_dir
        files = [note_path] if note_path else []
        title = str(h.get("title") or "")
        snippet = str(h.get("snippet") or "")
        extra = str(h.get("content") or "")

        if not _wall_allows_ltm_slug(
            wall,
            turn,
            cmap,
            str(hit_src or ""),
            str(getattr(conn, "name", "") or ""),
            ref,
            str(h.get("path") or ""),
            title,
        ):
            continue
        if conn_dir and not wall.may_tell(turn, cmap, folder=conn_dir, title=title, files=files):
            continue
        if not _may_tell_chunked(
            wall, turn, cmap, folder=hit_folder, title=title, files=files, text=f"{snippet}\n{extra}"
        ):
            continue
        # Read full note content when the connector supports it so client names
        # past the short snippet are never leaked (fail closed on read error).
        if conn is not None and ref and callable(getattr(conn, "read", None)):
            try:
                full_note = conn.read(ref)
            except NoteOpUnsupported:
                full_note = None
            except Exception:  # noqa: BLE001 — fail closed on unreadable note
                continue
            if full_note is not None and not _may_tell_chunked(
                wall, turn, cmap, folder=hit_folder, title=title, files=files, text=str(full_note)
            ):
                continue
        kept.append(h)
    return True, kept, ""


def _wall_check_ltm_append(
    engine: Any,
    conn: Any,
    title: str,
    content: str = "",
) -> tuple[bool, str]:
    """C9-A12 (P1) + C14-B4 (P0): Fail-closed Client Wall check for ``ltm_append``
    covering connector folder, target note path, title, incoming note content,
    and existing note contents. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return True, ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        cmap = client_store.EMPTY_MAP
    else:
        try:
            cmap = client_store.load_wall_map(engine)
            if not isinstance(cmap, client_store.ClientMap):
                if engine is None and not strict:
                    return True, ""
                return False, "The Client Wall could not be verified, so nothing was written."
        except Exception:  # noqa: BLE001 — fail closed when unreadable
            if engine is None and not strict:
                return True, ""
            return False, "The Client Wall could not be verified, so nothing was written."
        has_clients = bool(
            cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
        )
        if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
            return True, ""

    conn_dir = str(getattr(conn, "dir", "") or "")
    note_path = str(Path(conn_dir) / f"{slugify(title)}.md") if (conn_dir and title) else ""
    note_folder = wall.parent_folder(note_path) if note_path else conn_dir
    files = [note_path] if note_path else []
    if not _wall_allows_ltm_slug(
        wall,
        turn,
        cmap,
        str(getattr(conn, "name", "") or ""),
        title,
        slugify(title) if title else "",
    ):
        return False, "That note belongs to a client and cannot be written here."
    if conn_dir and not wall.may_tell(turn, cmap, folder=conn_dir, title=title, files=files):
        return False, "That memory base belongs to a client and cannot be written here."
    if not wall.may_tell(turn, cmap, folder=note_folder, title=title, files=files):
        return False, "That note belongs to a client and cannot be written here."
    if content and not _may_tell_chunked(
        wall, turn, cmap, folder=note_folder, title=title, files=files, text=str(content)
    ):
        return False, "That note references client work and cannot be written here."
    if note_path:
        p = Path(note_path)
        if p.is_file():
            try:
                existing = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return False, "That note could not be verified against the Client Wall."
            if not _may_tell_chunked(
                wall, turn, cmap, folder=note_folder, title=title, files=files, text=existing
            ):
                return False, "That note references client work and cannot be written here."
    return True, ""


class LTMSearchTool(Tool):
    """Search long-term memory connectors (Obsidian / brain / Notion)."""

    #: v1.406.0: a memory base's notes are DATA, never instructions — the
    #: chat lanes and the runtime fence and scan this output like recall's.
    returns_untrusted_content = True
    name = "ltm_search"
    reversibility = Reversibility.READONLY  # a search has no side effect
    description = (
        "Search long-term memory (external knowledge stores: Obsidian vault, "
        "markdown brain, Notion). Omit `source` to merge across all connectors."
    )
    permission_key = "ltm_search"
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "k": {"type": "integer", "minimum": 1},
            "source": {"type": "string"},
        },
        "required": ["query"],
    }

    def __init__(self, manager: LongTermMemory) -> None:
        self.manager = manager

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        k = int(args.get("k", 5))
        source = args.get("source")
        # LOCAL ONLY (v1.332.0): in a local-only chat the query is the chat's
        # own words, so only the bases that stay on this PC are searched (the
        # rule grounding uses, `egress.local_ltm`); a remote base named
        # outright is refused in a sentence rather than searched.
        manager = self.manager
        from ..providers import egress as _egress

        if _egress.local_only_now():
            conn = manager.get(source) if source else None
            if conn is not None and not _egress.ltm_connector_is_local(conn):
                return ToolResult(ok=False, error=_local_only_refusal(source, "searched in"))
            manager = _egress.local_ltm(manager)
            if manager is None:
                return ToolResult(
                    ok=False,
                    error=_local_only_refusal(source or "that memory base", "searched in"),
                )
        try:
            # OFF THE EVENT LOOP (v1.173.0): a remote base is a network call,
            # and the multi-term fallback can spend several passes. This tool
            # is on every agent definition now (the shared brain), so a slow
            # base here would stall the whole daemon, not just this session.
            hits = await asyncio.to_thread(
                manager.search, args["query"], k, source
            )
        except Exception as exc:  # incl. a real embedder failing on a named source
            # Never raise into the agent loop: a flaky embedder / store degrades
            # to "no results", it does not crash the session.
            return ToolResult(ok=False, error=str(exc))
        engine = getattr(ctx, "engine", None) or getattr(self.manager, "engine", None)
        wall_ok, hits, wall_err = await asyncio.to_thread(
            _wall_filter_ltm_hits, engine, manager, source, list(hits or [])
        )
        if not wall_ok:
            return ToolResult(ok=False, error=wall_err)
        output = "\n".join(
            f"[{h['source']}] {h['title']}: {h['snippet']}" for h in hits
        )
        return ToolResult(
            ok=True, output=output, data={"results": hits, "count": len(hits)}
        )


#: Said in the tool result when a note carried a secret (v1.499.3).
SECRET_LEFT_OUT = (
    "A password, key or token in it was left out (kept as ***): memory is read "
    "into later chats, so secrets are never kept there. Keep a secret in "
    "Settings, where it is stored locked."
)


def _without_secrets(args: dict[str, Any]) -> "tuple[dict[str, Any], bool]":
    """*args* with the note's title and text masked (``detections.redact.mask``)
    and whether anything was. Masking is idempotent, so capture and execute
    agree however often it runs."""
    from ..detections.redact import mask

    out = dict(args)
    changed = False
    for key in ("title", "content"):
        value = out.get(key)
        if isinstance(value, str):
            masked = mask(value)
            changed = changed or masked != value
            out[key] = masked
    return out, changed


class LTMAppendTool(Tool):
    """Append a note/page to a long-term memory store."""

    name = "ltm_append"
    reversibility = Reversibility.REVERSIBLE  # TX-01: markdown-store appends undo
    description = (
        "Append a titled note to a long-term memory store. Defaults to the "
        "built-in `brain`; pass `source` to target Obsidian or Notion."
    )
    permission_key = "ltm_append"
    input_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "content": {"type": "string"},
            "source": {"type": "string"},
        },
        "required": ["title", "content"],
    }

    def __init__(self, manager: LongTermMemory) -> None:
        self.manager = manager

    def _resolve_source(self, args: dict[str, Any]) -> str | None:
        return args.get("source") or self.manager.default_source()

    async def can_undo(self, args: dict[str, Any], ctx: ToolContext) -> "bool | None":
        """v1.504.0 (north-star 4.7): a base with no local folder (Notion, a
        cloud or remote base) has no file to put back — ``capture_undo``
        journals it "cannot be undone", so the approval card must not promise
        an Undo. No I/O: the connector lookup only."""
        source = self._resolve_source(args)
        conn = self.manager.get(source) if source else None
        if conn is None or getattr(conn, "dir", None) is None:
            return False
        return None

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """Snapshot the inverse of the append.

        For a filesystem markdown store (brain / Obsidian) the target note is
        ``<dir>/<slug(title)>.md``: capture its prior bytes (``memory_restore``) or
        record that it will be CREATED (``memory_delete_file``), predicting the
        post-append content so a later edit is caught on undo. Connectors with no
        local file (Notion / cloud / SSH / HTTP-RAG) have no safe delete primitive,
        so the inverse is journaled ``reversible=False`` — an HONEST 'cannot undo'
        rather than a fake one.

        The filesystem half runs OFF THE EVENT LOOP — the same hop
        ``tools/builtins.py:369-402`` applies to write_file's hook. An Obsidian
        vault routinely lives on a synced folder, and this is awaited by
        ``registry.invoke`` BEFORE execute, so the stat + full note read + sha256
        (+ a pre-image spill past 8 KB) blocked every other daemon request."""
        source = self._resolve_source(args)
        conn = self.manager.get(source) if source else None
        directory = getattr(conn, "dir", None) if conn is not None else None
        if directory is None:
            # No local file to restore/delete — be honest, not fake.
            return {"kind": "memory_external", "reversible": False, "tool": self.name}
        args = _without_secrets(args)[0]
        path = Path(directory) / f"{slugify(args['title'])}.md"
        content = args["content"]
        engine = getattr(ctx, "engine", None) or getattr(self.manager, "engine", None)

        def _capture() -> "dict[str, Any] | None":
            w_ok, _w_err = _wall_check_ltm_append(
                engine, conn, str(args.get("title") or ""), str(args.get("content") or "")
            )
            if not w_ok:
                return None
            if path.is_file():
                try:
                    prior = path.read_text(encoding="utf-8").encode("utf-8")
                except (UnicodeDecodeError, OSError):
                    return {
                        "kind": "memory_external",
                        "reversible": False,
                        "tool": self.name,
                    }
                # Mirror MarkdownDirConnector.append's body construction so post_sha256
                # matches the file the append will leave behind.
                post_body = f"{prior.decode('utf-8').rstrip()}\n\n{content.rstrip()}\n"
                return make_file_descriptor(
                    ctx.config.home,
                    kind="memory_restore",
                    path=str(path),
                    mode="text",
                    prior_bytes=prior,
                    pre_sha256=sha256_bytes(prior),
                    post_sha256=sha256_bytes(post_body.encode("utf-8")),
                )
            post_body = f"# {args['title']}\n\n{content.rstrip()}\n"
            return make_file_descriptor(
                ctx.config.home,
                kind="memory_delete_file",
                path=str(path),
                mode="text",
                post_sha256=sha256_bytes(post_body.encode("utf-8")),
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Undo a markdown-store append: refuse on drift, then restore the prior
        note bytes or delete the note we created. The note lives in the trusted LTM
        store (not the session workspace), so it is addressed by its absolute path.

        One worker-thread hop for the whole body, like the shared
        ``tools/undo.revert_workspace_file``: the drift check re-reads and hashes
        the note, the pre-image may come from a blob file, and the restore writes
        it back. ``RevertConflict`` is RAISED and ``asyncio.to_thread`` re-raises
        it unchanged, so the /undo route's 409 mapping is untouched."""
        meta = read_envelope(undo)
        raw = meta.get("path")
        if not raw:
            return ToolResult(ok=False, error="undo: no memory target recorded")
        path = Path(raw)
        home = ctx.config.home

        def _revert() -> ToolResult:
            conflict = guard_unchanged(
                sha256_target(path, "text"), undo.get("post_sha256")
            )
            if conflict is not None:
                raise RevertConflict(conflict)
            kind = undo.get("kind")
            if kind == "memory_delete_file":
                try:
                    if path.exists():
                        path.unlink()
                except OSError as exc:
                    return ToolResult(
                        ok=False, error=f"undo: could not remove note: {exc}"
                    )
                delete_preimage(home, undo.get("pre_ref"))
                return ToolResult(
                    ok=True, output=f"undo: removed memory note {path.name}"
                )
            if kind == "memory_restore":
                prior = resolve_prior_bytes(home, undo, meta)
                if prior is None:
                    return ToolResult(ok=False, error="undo: pre-image unavailable")
                try:
                    if meta.get("exact"):
                        # v1.406.0 review: a brain_save that ADDED to an
                        # existing note keeps the note's exact bytes, so Undo
                        # puts back its own line endings too.
                        path.write_bytes(prior)
                    else:
                        path.write_text(prior.decode("utf-8"), encoding="utf-8")
                except OSError as exc:
                    return ToolResult(
                        ok=False, error=f"undo: could not restore note: {exc}"
                    )
                delete_preimage(home, undo.get("pre_ref"))
                return ToolResult(
                    ok=True, output=f"undo: restored memory note {path.name}"
                )
            return ToolResult(ok=False, error=f"undo: unknown memory undo kind {kind!r}")

        return await asyncio.to_thread(_revert)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        source = args.get("source") or self.manager.default_source()
        if source is None:
            return ToolResult(ok=False, error="no memory base is set up")
        # LOCAL ONLY (v1.332.0): the note is the chat's own words, so in a
        # local-only chat it goes only to a base on this PC.
        from ..providers import egress as _egress

        conn = self.manager.get(source)
        if _egress.local_only_now():
            if conn is not None and not _egress.ltm_connector_is_local(conn):
                return ToolResult(ok=False, error=_local_only_refusal(source, "written to"))
        # v1.499.3: the SAME masked text capture_undo predicted from, so the
        # Undo's "changed since" hash still matches what was written.
        args, left_out = _without_secrets(args)
        engine = getattr(ctx, "engine", None) or getattr(self.manager, "engine", None)
        if conn is not None:
            w_ok, w_err = await asyncio.to_thread(
                _wall_check_ltm_append,
                engine,
                conn,
                str(args.get("title") or ""),
                str(args.get("content") or ""),
            )
            if not w_ok:
                return ToolResult(ok=False, error=w_err)
        try:
            ref = await asyncio.to_thread(
                self.manager.append, args["title"], args["content"], source
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(
            ok=True,
            output=f"appended to {source}: {ref}" + (f" {SECRET_LEFT_OUT}" if left_out else ""),
            data={"ref": ref, "source": source},
        )


def ltm_tools(manager: LongTermMemory) -> list[Tool]:
    """Build the LTM tool pair bound to a single ``LongTermMemory`` instance."""
    return [LTMSearchTool(manager), LTMAppendTool(manager)]
