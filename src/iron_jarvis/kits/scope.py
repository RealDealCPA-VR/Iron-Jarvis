"""Per-project and per-folder plug-in scoping (plug-in plan P1b,
``docs/PACKS-PLAN-2026-12-19.md``).

Each plug-in can be switched on or off for a specific project id or workspace
folder while keeping its app-wide default ("on everywhere"). Absence of a
scoped row always falls back to the plug-in's app-wide enabled flag.

Storage: atomic JSON at ``<home>/kits/scopes.json`` cached by file mtime+size
under a re-entrant lock so hot-path checks inside ``ToolRegistry.invoke`` and
``ToolRegistry.specs`` never contend on SQLite and cost microseconds.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import pathcase

SCOPES_REL = Path("kits") / "scopes.json"
SCOPED_KINDS: frozenset[str] = frozenset({"extension", "web_service", "memory_base", "program"})

_LOCK = threading.RLock()
_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, Any]]] = {}
_LISTED_SERVICE_RX = re.compile(r"^(.*\S)\s*\(([a-z0-9_]+)\)$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _scopes_path(home: Path | str) -> Path:
    return Path(home) / SCOPES_REL


def normalize_scope_key(scope_key: str | Path | None) -> str:
    """Normalize a project id or folder path into a stable lookup key.

    Empty string or ``"*"`` means app-wide (no per-project scope).
    """
    if scope_key is None:
        return ""
    raw = str(scope_key).strip()
    if not raw or raw in ("*", "everywhere", "all"):
        return ""
    # Looks like a filesystem path if it has a path separator or drive letter.
    if "/" in raw or "\\" in raw or (len(raw) >= 2 and raw[1] == ":"):
        try:
            resolved = str(Path(raw).resolve())
        except OSError:
            resolved = raw
        norm = resolved.replace("\\", "/").rstrip("/")
        if os.name == "nt":
            norm = norm.lower()
        return f"folder:{norm}"
    return f"project:{raw}"


def _read_store(home: Path | str) -> dict[str, Any]:
    path = _scopes_path(home)
    cache_key = str(path)
    with _LOCK:
        try:
            st = path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        hit = _CACHE.get(cache_key)
        if hit is not None and hit[0] == sig:
            return hit[1]
        if sig is None:
            data: dict[str, Any] = {"version": 1, "entries": {}}
        else:
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict) or not isinstance(loaded.get("entries"), dict):
                    data = {"version": 1, "entries": {}}
                else:
                    data = loaded
            except (OSError, ValueError):
                data = {"version": 1, "entries": {}}
        _CACHE[cache_key] = (sig, data)
        return data


def _write_store(home: Path | str, data: dict[str, Any]) -> None:
    path = _scopes_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".scopes.{os.getpid()}.{threading.get_ident()}.tmp"
    encoded = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with _LOCK:
        try:
            tmp.write_text(encoded, encoding="utf-8")
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        _CACHE.pop(str(path), None)


def _item_key(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


def set_project_scope(
    home: Path | str,
    kind: str,
    item_id: str,
    scope_key: str | Path,
    enabled: bool | None,
) -> dict[str, Any]:
    """Set or clear a per-project/folder switch for ``(kind, item_id)``.

    Passing ``enabled=None`` clears the override so the item follows its
    app-wide switch ("on everywhere").
    """
    if kind not in SCOPED_KINDS:
        raise ValueError(f"unsupported kind '{kind}'")
    clean_id = str(item_id or "").strip()
    if not clean_id:
        raise ValueError("item id is required")
    norm_scope = normalize_scope_key(scope_key)
    if not norm_scope:
        raise ValueError("a project or folder is required for a scoped switch")
    ik = _item_key(kind, clean_id)
    with _LOCK:
        store = json.loads(json.dumps(_read_store(home)))
        entries: dict[str, dict[str, Any]] = store.setdefault("entries", {})
        bucket = dict(entries.get(ik) or {})
        if enabled is None:
            bucket.pop(norm_scope, None)
            if bucket:
                entries[ik] = bucket
            else:
                entries.pop(ik, None)
        else:
            bucket[norm_scope] = {"enabled": bool(enabled), "updated_at": _utc_now()}
            entries[ik] = bucket
        _write_store(home, store)
    return {
        "kind": kind,
        "id": clean_id,
        "scope": norm_scope,
        "enabled": enabled,
    }


def clear_all_scopes_for_item(home: Path | str, kind: str, item_id: str) -> None:
    """Remove all per-project overrides for a removed item."""
    ik = _item_key(kind, str(item_id or "").strip())
    with _LOCK:
        store = json.loads(json.dumps(_read_store(home)))
        entries = store.get("entries")
        if isinstance(entries, dict) and ik in entries:
            entries.pop(ik, None)
            _write_store(home, store)


def list_scopes(home: Path | str, *, scope_key: str | Path | None = None) -> dict[str, dict[str, bool]]:
    """Return ``{ "kind:id": { scope_key: enabled, ... } }`` (or filtered to one scope)."""
    entries = _read_store(home).get("entries") or {}
    want = normalize_scope_key(scope_key) if scope_key else ""
    out: dict[str, dict[str, bool]] = {}
    for ik, bucket in entries.items():
        if not isinstance(bucket, dict):
            continue
        if want:
            rec = bucket.get(want)
            if isinstance(rec, dict) and "enabled" in rec:
                out[ik] = {want: bool(rec["enabled"])}
        else:
            row = {sk: bool(v["enabled"]) for sk, v in bucket.items() if isinstance(v, dict) and "enabled" in v}
            if row:
                out[ik] = row
    return out


def _folder_override(bucket: dict[str, Any], workspace: str | Path | None) -> bool | None:
    if not workspace:
        return None
    norm = normalize_scope_key(workspace)
    if not norm.startswith("folder:"):
        return None
    target_path = Path(norm[len("folder:"):])
    # Exact match first, then nearest ancestor folder match.
    best_len = -1
    best_val: bool | None = None
    for sk, rec in bucket.items():
        if not sk.startswith("folder:") or not isinstance(rec, dict) or "enabled" not in rec:
            continue
        folder_str = sk[len("folder:"):]
        folder_path = Path(folder_str)
        if pathcase.same(target_path, folder_path) or pathcase.within(target_path, folder_path):
            if len(folder_str) > best_len:
                best_len = len(folder_str)
                best_val = bool(rec["enabled"])
    return best_val


def get_override(
    home: Path | str,
    kind: str,
    item_id: str,
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
) -> bool | None:
    """Return explicit per-project/folder override, or ``None`` if none set."""
    entries = _read_store(home).get("entries") or {}
    bucket = entries.get(_item_key(kind, item_id))
    if not isinstance(bucket, dict) or not bucket:
        return None
    if project_id:
        pk = normalize_scope_key(project_id)
        rec = bucket.get(pk)
        if isinstance(rec, dict) and "enabled" in rec:
            return bool(rec["enabled"])
    return _folder_override(bucket, workspace)


def is_enabled_for_context(
    home: Path | str,
    kind: str,
    item_id: str,
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
    global_enabled: bool = True,
) -> bool:
    """Effective enabled state for ``(kind, item_id)`` in a given project/folder."""
    ov = get_override(home, kind, item_id, project_id=project_id, workspace=workspace)
    if ov is not None:
        return ov
    return bool(global_enabled)


def extension_name_for_tool(tool_name: str, tool: Any = None) -> str | None:
    """Extract the extension server name for a registered tool, or None."""
    srv = getattr(tool, "server_name", None) if tool is not None else None
    if isinstance(srv, str) and srv.strip():
        return srv.strip()
    if isinstance(tool_name, str) and tool_name.startswith("mcp__"):
        parts = tool_name.split("__", 2)
        if len(parts) >= 2 and parts[1]:
            return parts[1]
    return None


def web_service_id_for_tool(
    tool_name: str,
    args: dict[str, Any] | None = None,
    tool: Any = None,
) -> str | None:
    """If a tool call invokes a saved web service, return its canonical service id.

    Supports the registered ``rest_call`` tool (parameter ``service`` — resolved
    against ``tool._registry`` via :func:`integrations.hookups.find_hookup` when
    available so display names like ``"My CRM"`` or ``"My CRM (my_crm)"`` map to
    the stored id ``"my_crm"``) as well as legacy/test aliases.
    """
    if tool_name in ("rest_call", "call_integration", "web_service_call", "integration_call") and isinstance(args, dict):
        for key in ("service", "integration_id", "service_id", "id", "name"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                raw = val.strip()
                registry = getattr(tool, "_registry", None) if tool is not None else None
                if registry is not None:
                    try:
                        from ..integrations.hookups import find_hookup

                        spec = find_hookup(registry, raw)
                        if spec is not None and getattr(spec, "id", None):
                            return str(spec.id)
                    except Exception:  # noqa: BLE001 — fall through to raw identifier
                        pass
                listed = _LISTED_SERVICE_RX.match(raw)
                if listed is not None:
                    return listed.group(2)
                return raw
    return None


def check_tool_allowed(
    home: Path | str | None,
    tool_name: str,
    tool: Any,
    args: dict[str, Any] | None,
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
) -> str | None:
    """Authoritative per-project check called from ``ToolRegistry.invoke``.

    Returns a plain-English refusal sentence when the tool's extension or web
    service is switched off for this project or folder, else ``None``.
    """
    if not home or (not project_id and not workspace):
        return None
    ext = extension_name_for_tool(tool_name, tool)
    if ext is not None:
        ov = get_override(home, "extension", ext, project_id=project_id, workspace=workspace)
        if ov is False:
            return f"The '{ext}' extension is switched off for this project — `{tool_name}` was not run."
    ws_id = web_service_id_for_tool(tool_name, args, tool)
    if ws_id is not None:
        ov = get_override(home, "web_service", ws_id, project_id=project_id, workspace=workspace)
        if ov is False:
            return f"The '{ws_id}' web service is switched off for this project — `{tool_name}` was not run."
    return None


def filter_tools_for_context(
    home: Path | str | None,
    tools: list[Any],
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
) -> list[Any]:
    """Filter a list of ``Tool`` objects, omitting extensions switched off for
    the active project or folder so the model is never offered them."""
    if not home or (not project_id and not workspace):
        return tools
    out = []
    for t in tools:
        ext = extension_name_for_tool(getattr(t, "name", ""), t)
        if ext is not None:
            ov = get_override(home, "extension", ext, project_id=project_id, workspace=workspace)
            if ov is False:
                continue
        out.append(t)
    return out


def filter_mcp_servers_for_context(
    home: Path | str | None,
    servers: list[dict[str, Any]],
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Filter configured MCP server dicts for coding-session handoff."""
    if not home or (not project_id and not workspace):
        return list(servers)
    out = []
    for srv in servers:
        name = str(srv.get("name") or "").strip()
        if name:
            ov = get_override(home, "extension", name, project_id=project_id, workspace=workspace)
            if ov is False:
                continue
        out.append(srv)
    return out


__all__ = [
    "SCOPED_KINDS",
    "check_tool_allowed",
    "clear_all_scopes_for_item",
    "extension_name_for_tool",
    "filter_mcp_servers_for_context",
    "filter_tools_for_context",
    "get_override",
    "is_enabled_for_context",
    "list_scopes",
    "normalize_scope_key",
    "set_project_scope",
    "web_service_id_for_tool",
]
