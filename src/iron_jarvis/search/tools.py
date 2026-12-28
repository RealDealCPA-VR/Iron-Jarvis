"""Agent-facing ``history_search`` — ranked search over past conversations.

The model could always be HANDED context (grounding pushes snippets in); this
is the PULL: "what did we decide about the S-corp election in March" becomes one
tool call against :class:`~iron_jarvis.search.index.SearchIndex` instead of a
confident "I don't have access to our earlier conversations".

Two deliberate design points:

* **No natural-language date parser.** ``after``/``before`` are ISO strings the
  CALLER supplies — the model already knows today's date from its prompt and is
  far better at "in March" → ``2026-03-01``/``2026-03-31`` than a regex table
  would be, and a parser here would be a second, silently-diverging notion of
  what "last week" means. The tool description states this explicitly so the
  model converts before calling.
* **``returns_untrusted_content = True``** (the ``recall`` precedent): every
  line this tool returns is text a human — or a web page a human pasted, or an
  inbound message from a stranger's phone — once put into a conversation. It is
  DATA, not instruction, and the agent runtime fences + injection-scans it
  before the model reads it.

Read-only end to end: ``Reversibility.READONLY`` (nothing to undo) and the
default permission is ``allow`` (``core/config.py::default_permissions``), the
same tier as ``recall``/``ltm_search``.

WALLED BY CLIENT (v1.499.0): every hit goes through the TURN's client wall
(``workmap.clients.wall.current()``, built from the owner's own words), so
the model cannot reach another client's conversations by wording its query;
what was kept back is counted in one sentence that names no client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from ..tools.base import Reversibility, Tool, ToolContext, ToolResult
from .index import MAX_LIMIT, SearchIndex
from .models import SEARCH_KINDS

#: How a hit's timestamp is rendered in the ranked line. The YEAR is included
#: deliberately (the spec's example line showed "Mar 12"): history spans years,
#: "Mar 12" alone cannot answer "when did we decide this", and a
#: current-year-only suffix would make the output depend on the wall clock.
_STAMP_FORMAT = "%b %d, %Y"

#: Human labels for the four kinds of history, so a ranked line reads as English
#: instead of leaking the index's internal enum.
_KIND_LABEL = {
    "chat": "chat",
    "comm": "message",
    "round": "round table",
    "session": "agent session",
}


def _stamp(at: Any) -> str:
    """``"Mar 12, 2026"`` for a datetime, ``""`` when the row has no usable
    timestamp (backfilled rows can predate ``at`` stamping)."""
    if isinstance(at, datetime):
        try:
            return at.strftime(_STAMP_FORMAT)
        except (ValueError, OSError):  # pragma: no cover — exotic platform dates
            return ""
    return ""


def _int(value: Any, default: int) -> int:
    """Lenient int coercion — a model that sends ``"5"`` (or nonsense) must get a
    search, not a type error."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _kinds(value: Any) -> "list[str] | None":
    """``kind`` as the model actually sends it → what the index wants.

    The schema says one string from the enum, and models mostly comply — but
    "restrict to chat AND round" is a real request, and a model expressing it as
    ``["chat", "round"]`` or ``"chat,round"`` would otherwise be stringified into
    one nonsense kind that matches NOTHING. A search that silently returns zero
    is the single worst failure this tool can have (it reads as "we never
    discussed that"), so both forms are accepted — the same leniency
    ``GET /search/history`` already gives the palette. An unknown kind is still
    passed through and still matches nothing: a filter the caller asked for is
    honoured, never quietly dropped.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple, set)):
        parts = [str(v).strip() for v in value]
    else:
        parts = [p.strip() for p in str(value).split(",")]
    kept = [p for p in parts if p]
    return kept or None


def left_out_sentence(count: int, *, in_client: bool, unreadable: bool = False) -> str:
    """What the model is told when the client wall kept results back. It
    never names whose work they were."""
    n = int(count)
    results = "1 result" if n == 1 else f"{n} results"
    was = "was" if n == 1 else "were"
    if unreadable:
        return f"{results} {was} left out because the user's clients could not be read."
    if in_client:
        return f"{results} from other clients' work {was} left out of this client's chat."
    return (
        f"{results} from clients' work {was} left out of this chat; the user's own "
        "message did not name those clients."
    )


async def _walled(hits: list[Any], engine: Any) -> "tuple[list[Any], tuple[int, str] | None]":
    """``hits`` the turn in flight may be told (``workmap.clients.wall``),
    and ``(how many were left out, the sentence)`` or None. The wall is the
    TURN's (``wall.current()``, set by the lanes and the agent runtime from
    the OWNER's words), so a query the model words to name another client
    finds nothing of that client's. The owner's own screens are not walled.
    When the client record cannot be read every hit is left out (fail
    closed)."""
    from ..workmap.clients import wall

    if not hits or wall.on_owner_screen():
        return hits, None
    turn = wall.current()
    passages = [
        (
            wall.PASSAGE_CHAT if h.kind in ("chat", "comm")
            else wall.PASSAGE_RUN if h.kind == "session" else str(h.kind or ""),
            str((h.ref if h.kind == "session" else h.thread_id) or h.ref or ""),
            str(h.title or ""),
            str(h.snippet or ""),
        )
        for h in hits
    ]
    try:
        verdicts = await asyncio.to_thread(wall.tell_passages, engine, turn, passages)
    except Exception:  # noqa: BLE001 — unsure: nothing from past work
        verdicts = None
    if verdicts is None:
        return [], (len(hits), left_out_sentence(len(hits), in_client=turn.owner is not None,
                                                 unreadable=True))
    kept = [h for h, ok in zip(hits, verdicts) if ok]
    gone = len(hits) - len(kept)
    if not gone:
        return kept, None
    return kept, (gone, left_out_sentence(gone, in_client=turn.owner is not None))


class HistorySearchTool(Tool):
    """Ranked full-text search across every conversation Iron Jarvis kept."""

    name = "history_search"
    #: Planted content: everything returned here was once typed into a
    #: conversation by a human, a web page, or an inbound message.
    returns_untrusted_content = True
    reversibility = Reversibility.READONLY
    permission_key = "history_search"
    description = (
        "Search EVERY past conversation and get the matching excerpts back, "
        "ranked by relevance: chat threads, messaging threads, Agents "
        "round-tables, and finished agent sessions. Use this whenever the user "
        "refers to something from before — \"what did we decide about X\", "
        "\"find the thread where we discussed Y\", \"when did we talk about Z\" "
        "— instead of guessing or saying you don't remember. "
        "DATES: this tool does NOT parse natural language dates. YOU convert "
        "the user's words into ISO dates and pass them: \"in March\" -> "
        "after=\"2026-03-01\", before=\"2026-03-31\"; \"last week\" -> the two "
        "ISO dates that bound it. Both bounds are inclusive; omit them to "
        "search all of history. Read-only — it never changes a conversation."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to look for — the words the conversation "
                "would have used. Quoted \"phrases\" and OR are supported.",
            },
            "kind": {
                "type": "string",
                "enum": list(SEARCH_KINDS),
                "description": "Optional: restrict to one kind of history — "
                "chat (chat threads), comm (messaging threads), round "
                "(Agents round-tables), session (finished agent runs).",
            },
            "project_id": {
                "type": "string",
                "description": "Optional: only history tagged to this project.",
            },
            "after": {
                "type": "string",
                "description": "Optional INCLUSIVE lower bound as an ISO date "
                "or datetime (e.g. \"2026-03-01\"). You convert the user's "
                "words (\"in March\", \"since last Tuesday\") into this.",
            },
            "before": {
                "type": "string",
                "description": "Optional INCLUSIVE upper bound as an ISO date "
                "or datetime (e.g. \"2026-03-31\").",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"How many hits to return (default 20, max {MAX_LIMIT}).",
            },
        },
        "required": ["query"],
    }

    def __init__(self, index: SearchIndex, embedder: Any = None) -> None:
        self.index = index
        #: 16-c: the live search model (``memory/meaning_history``), or None.
        self.embedder = embedder

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolResult(
                ok=False, error="history_search: 'query' is required"
            )
        try:
            want = _int(args.get("limit"), 20)
            # C8-A6 (P0): Overscan before Local-only and Client Wall filtering
            # so hidden hits do not starve visible results.
            fetch_limit = min(MAX_LIMIT, max(want * 3, 15)) if want > 0 else want
            kinds_arg = _kinds(args.get("kind"))
            project_arg = str(args.get("project_id") or "").strip() or None
            after_arg = args.get("after") or None
            before_arg = args.get("before") or None

            def _run_index_search():
                found = self.index.search(
                    query,
                    kinds=kinds_arg,
                    project_id=project_arg,
                    after=after_arg,
                    before=before_arg,
                    limit=fetch_limit,
                )
                return found, self.index.mode

            hits, mode = await asyncio.to_thread(_run_index_search)
            # 16-c: a conversation is also found by what it was about, while
            # search by meaning is on; merged BEFORE the Local only rule and
            # the client wall below, which every hit still passes.
            from ..memory.meaning_history import blend, down_words, similar_history

            # H-21: the search model that did not answer is named, and the
            # answer said to be by words (``meaning_down``), found or not.
            down: list[str] = []
            extra = await asyncio.to_thread(
                similar_history, getattr(self.index, "engine", None), self.embedder, query,
                kinds_arg,
                project_id=project_arg,
                after=after_arg, before=before_arg, limit=fetch_limit,
                notes=down,
            )
            down_said = down_words(down)
            if extra:
                hits = blend(hits, extra, max(1, min(MAX_LIMIT, fetch_limit)))
        except Exception as exc:  # noqa: BLE001 — a search must never crash a run
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        # LOCAL ONLY (v1.332.0 + C8-A6): chats AND agent sessions marked Local
        # only (or with unreadable/corrupt options_json) are found only by
        # internal work that itself stays on this network; fail closed on DB
        # read errors or outside turns.
        from ..providers import egress as _egress
        from ..workmap.clients import wall as _wall

        _on_owner = False
        try:
            _on_owner = bool(_wall.on_owner_screen())
        except Exception:  # noqa: BLE001
            _on_owner = False
        _enforce_lo = False
        if not _on_owner:
            try:
                _enforce_lo = bool(getattr(_wall.current(), "outside", False)) or (
                    not bool(_egress.may_recall_local_only_chats())
                )
            except Exception:  # noqa: BLE001 — fail closed
                _enforce_lo = True
        if _enforce_lo and hits:
            def _filter_local_only(engine: Any, items: list[Any]) -> list[Any]:
                import json as _json

                kept_home = _egress.local_only_thread_ids(engine)
                session_ids = sorted(
                    {
                        str(h.ref or h.thread_id or "").strip()
                        for h in items
                        if h.kind == "session" and str(h.ref or h.thread_id or "").strip()
                    }
                )
                session_local: "dict[str, bool] | None" = {} if engine is not None else None
                if session_ids and engine is not None:
                    try:
                        from sqlmodel import select as _select

                        from ..core.db import session_scope as _session_scope
                        from ..core.models import Session as _Session

                        with _session_scope(engine) as db:
                            srows = list(
                                db.exec(_select(_Session).where(_Session.id.in_(session_ids)))  # type: ignore[attr-defined]
                            )
                        session_local = {}
                        for srow in srows:
                            raw_opts = getattr(srow, "options_json", None)
                            if not raw_opts:
                                session_local[srow.id] = False
                                continue
                            try:
                                parsed = _json.loads(raw_opts) if isinstance(raw_opts, str) else raw_opts
                            except (TypeError, ValueError):
                                session_local[srow.id] = True
                                continue
                            session_local[srow.id] = (
                                (not isinstance(parsed, dict)) or parsed.get("local_only") is True
                            )
                    except Exception:  # noqa: BLE001 — fail closed
                        session_local = None

                out: list[Any] = []
                for h in items:
                    if h.kind == "chat":
                        tid = str(h.thread_id or h.ref or "").strip()
                        if kept_home is None or (tid and tid in kept_home):
                            continue
                    elif h.kind == "session":
                        sid = str(h.ref or h.thread_id or "").strip()
                        if not sid or session_local is None or session_local.get(sid, True):
                            continue
                    elif h.thread_id:
                        if kept_home is None or h.thread_id in kept_home:
                            continue
                    out.append(h)
                return out

            hits = await asyncio.to_thread(
                _filter_local_only, getattr(self.index, "engine", None), hits
            )
        # THE CLIENT WALL (v1.499.0): the TURN's wall, built from the owner's
        # own words, never from this call's query (the model's words).
        hits, left_out = await _walled(hits, getattr(self.index, "engine", None))
        if want > 0:
            hits = hits[:want]

        lines: list[str] = []
        for i, hit in enumerate(hits, start=1):
            stamp = _stamp(hit.at)
            label = _KIND_LABEL.get(hit.kind, hit.kind or "history")
            tag = f"[{label} · {stamp}]" if stamp else f"[{label}]"
            head = (hit.title or hit.ref or label).strip()
            lines.append(f"{i}. {tag} {head}: {hit.snippet}")
        data = {
            "hits": [h.as_dict() for h in hits],
            "mode": mode,
            "count": len(hits),
        }
        if left_out:
            data["left_out"] = left_out[0]
            lines.append(left_out[1])
        if down_said:
            data["meaning_down"] = down_said
            lines.append(down_said)
        if not hits:
            if left_out:
                # Not "nothing matched": something did, and the wall kept it.
                return ToolResult(ok=True, output="\n".join(
                    [left_out[1], *([down_said] if down_said else [])]), data=data)
            # Honest empty — a search that found nothing SUCCEEDED. Saying so
            # plainly is what stops a model narrating a remembered answer.
            # H-21: by words only when the search model did not answer.
            empty = ("No past conversation matched that search "
                     "(nothing indexed matches those words/filters).")
            return ToolResult(
                ok=True,
                output=f"{empty} {down_said}" if down_said else empty,
                data=data,
            )
        return ToolResult(ok=True, output="\n".join(lines), data=data)


def history_search_tools(index: SearchIndex, embedder: Any = None) -> list[Tool]:
    """Build the history-search tool bound to the shared :class:`SearchIndex`
    (and, 16-c, the live search model)."""
    return [HistorySearchTool(index, embedder)]
