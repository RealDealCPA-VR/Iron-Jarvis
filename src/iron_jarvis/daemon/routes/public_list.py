"""Search the public list of extensions (next leaps 45-b, master plan R5.37).

``GET /mcp/public-search?q=<words>&cursor=<the list's own>`` answers the
results ``connectors/public_list.search`` reads off the official public list,
each named for THIS install and carrying the text its Add hands to the paste
door (``POST /mcp/import/preview`` then ``/mcp/import/apply``). The Directory
calls it only when the user presses Enter in its search box or the line "Not
here? Search all public extensions" under it; nothing else does, and nothing
here reaches a model.

A sync ``def`` on purpose: the search is a bounded network request
(``public_list.SEARCH_BUDGET_S``), so FastAPI runs it on the worker pool,
never on the event loop. A search that cannot be answered is said in plain
words with its status (502 / 503 / 504), never the server's text.
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, HTTPException

from ...connectors import public_list


def taken_names(d: Any) -> set[str]:
    """Every name an extension of this install already answers to: the
    stored extensions', and the Directory's own cards' (and the names those
    cards save under), so a result added from the public list never lights a
    Directory card it is not."""
    names: set[str] = set()
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if isinstance(s, dict) and s.get("name"):
            names.add(str(s["name"]))
    try:
        from ...connectors.catalog import CATALOG, LINK_CARDS, TOOLS_ONLY

        for c in [*CATALOG, *TOOLS_ONLY, *LINK_CARDS]:
            names.add(str(c.id))
            if getattr(c, "tools_id", ""):
                names.add(str(c.tools_id))
    except Exception:  # noqa: BLE001 — the stored names still count
        pass
    return names


def same_server(d: Any) -> Callable[[dict[str, Any]], str]:
    """``item -> the stored extension's name`` when one already runs the same
    server (the same address, or the same first package), else ``""``: the
    add door then says "already added" instead of adding it twice. The same
    reading the import preview uses (``routes/agents._server_key``)."""
    from .agents import _server_key

    by_key: dict[tuple[str, str], str] = {}
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        key = _server_key(s.get("transport"), s.get("command"), s.get("args"), s.get("url"))
        if key[1]:
            by_key.setdefault(key, str(s["name"]))

    def _same(item: dict[str, Any]) -> str:
        entry = item.get("entry") or {}
        transport = entry.get("type") if item.get("runs") == "hosted" else "stdio"
        key = _server_key(transport, entry.get("command"), entry.get("args"), entry.get("url"))
        return by_key.get(key, "") if key[1] else ""

    return _same


#: The most names a next page is told are already shown.
SHOWN_MAX = 200


def shown_names(raw: str) -> set[str]:
    """The names the page already shows for the same words (a next page
    must not give a second result the same name): extension names only."""
    from ...mcp.import_config import is_safe_name

    out: set[str] = set()
    for part in str(raw or "").split(",")[:SHOWN_MAX]:
        name = part.strip()
        if is_safe_name(name):
            out.add(name)
    return out


def register(app: FastAPI, d: Any) -> None:
    @app.get("/mcp/public-search")
    def mcp_public_search(q: str = "", cursor: str = "", shown: str = "") -> dict[str, Any]:
        """Search the public list of extensions for the words ``q``:
        ``{words, results, next, left_out, sent_to}``. ``cursor`` (the
        list's own, from ``next``) asks for the next page; ``shown`` names
        the results the page already shows."""
        taken = taken_names(d) | shown_names(shown)
        try:
            return public_list.search(q, cursor, taken=taken, same=same_server(d))
        except public_list.PublicListError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None


__all__ = ["register", "same_server", "taken_names"]
