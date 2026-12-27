"""Plug-in reach levels and enforcement (plug-in plan P6,
``docs/PACKS-PLAN-2026-12-19.md``).

Three clear levels:
* ``sealed``    — folder-only (when a folder is bound), zero network access.
* ``may_reach`` — allowed to reach ONLY the exact hostnames approved on the card
                  (whole lower-case hostnames, never wildcards or "everywhere").
* ``this_pc``   — may interact with programs on this PC (not shut in; clearly
                  disclosed on the approval card and row).

Rules:
* Widening reach (e.g., ``sealed`` -> ``may_reach``, adding a host, or changing
  to ``this_pc``) ALWAYS requires explicit approval (``approved=True``).
* A ``Local only`` turn refuses any network-reaching extension or web service
  by name.
* A ``sealed`` plug-in attempting network access or escaping its bound folder
  is stopped at the tool gate and named in the refusal.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..core import pathcase
from .contract import _PLACE_RX
from .scope import extension_name_for_tool, web_service_id_for_tool

REACH_REL = Path("kits") / "reach.json"
REACH_LEVELS: tuple[str, ...] = ("sealed", "may_reach", "this_pc")
REACH_KINDS: frozenset[str] = frozenset({"extension", "web_service", "kit"})
_LEVEL_RANK: dict[str, int] = {"sealed": 0, "may_reach": 1, "this_pc": 2}
_URL_RX = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_PATH_ARG_KEYS = frozenset(
    {
        "path",
        "path_a",
        "path_b",
        "file",
        "file_path",
        "filepath",
        "dir",
        "directory",
        "folder",
        "root",
        "target",
        "src",
        "dst",
        "source",
        "original",
        "revised",
        "base",
        "other",
    }
)
_SCREEN_FILE_TOOLS: frozenset[str] = frozenset(
    {
        "read_document",
        "list_folder",
        "excel_read",
        "excel_profile",
        "excel_query",
        "excel_formula_check",
        "excel_accounts_diff",
        "excel_sheet_spec",
        "excel_trace",
        "compare_documents",
        "pdf_form_fields",
        "document_versions",
        "read_file",
        "list_files",
        "glob",
        "grep",
    }
)

_LOCK = threading.RLock()
_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, Any]]] = {}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _reach_path(home: Path | str) -> Path:
    return Path(home) / REACH_REL


def _read_store(home: Path | str) -> dict[str, Any]:
    path = _reach_path(home)
    key = str(path)
    with _LOCK:
        try:
            st = path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
        if sig is None:
            data: dict[str, Any] = {"version": 1, "entries": {}}
        else:
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                data = loaded if isinstance(loaded, dict) and isinstance(loaded.get("entries"), dict) else {"version": 1, "entries": {}}
            except (OSError, ValueError):
                data = {"version": 1, "entries": {}}
        _CACHE[key] = (sig, data)
        return data


def _write_store(home: Path | str, data: dict[str, Any]) -> None:
    path = _reach_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".reach.{os.getpid()}.{threading.get_ident()}.tmp"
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


def _validate_hosts(hosts: list[str] | tuple[str, ...]) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in hosts:
        h = str(raw or "").strip().lower()
        if not h or "*" in h or h in ("everywhere", "all", "any") or not _PLACE_RX.fullmatch(h):
            raise ValueError(f"Invalid host '{raw}': name an exact domain (never a wildcard or 'everywhere').")
        if h not in seen:
            seen.add(h)
            clean.append(h)
    return clean


def _item_key(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


def get_reach(home: Path | str, kind: str, item_id: str) -> dict[str, Any] | None:
    """Return stored reach policy for ``(kind, item_id)``, or None if unset."""
    entries = _read_store(home).get("entries") or {}
    rec = entries.get(_item_key(kind, item_id))
    return dict(rec) if isinstance(rec, dict) else None


def list_reaches(home: Path | str) -> dict[str, dict[str, Any]]:
    entries = _read_store(home).get("entries") or {}
    return {k: dict(v) for k, v in entries.items() if isinstance(v, dict)}


def is_widening(current: dict[str, Any] | None, level: str, hosts: list[str], folder: str) -> bool:
    """True when changing from *current* to *(level, hosts, folder)* grants
    more access than before — which ALWAYS requires an approval card."""
    if current is None:
        return level != "sealed" or bool(hosts)
    cur_level = str(current.get("level") or "sealed")
    if _LEVEL_RANK.get(level, 0) > _LEVEL_RANK.get(cur_level, 0):
        return True
    cur_hosts = set(current.get("hosts") or [])
    if set(hosts) - cur_hosts:
        return True
    cur_folder = str(current.get("folder") or "").strip()
    if cur_folder and not folder:
        return True
    if cur_folder and folder and not pathcase.same(Path(folder), Path(cur_folder)) and not pathcase.within(Path(folder), Path(cur_folder)):
        return True
    return False


def set_reach(
    home: Path | str,
    kind: str,
    item_id: str,
    level: str,
    *,
    hosts: list[str] | tuple[str, ...] = (),
    folder: str = "",
    approved: bool = False,
) -> dict[str, Any]:
    """Set or narrow a plug-in's reach level.

    Widening reach without ``approved=True`` refuses cleanly and returns
    ``{"needs_approval": True, ...}`` so the UI can show an approval card.
    """
    if kind not in REACH_KINDS:
        raise ValueError(f"Unsupported kind '{kind}'. Choose one of: extension, web_service, kit.")
    if level not in REACH_LEVELS:
        raise ValueError(f"Unsupported reach level '{level}'. Choose one of: sealed, may_reach, this_pc.")
    clean_id = str(item_id or "").strip()
    if not clean_id:
        raise ValueError("Item id is required.")
    clean_hosts = _validate_hosts(hosts) if hosts else []
    if level == "sealed" and clean_hosts:
        raise ValueError("A Sealed policy cannot allow network hosts.")
    if level == "may_reach" and not clean_hosts:
        raise ValueError("A May reach policy must name at least one exact host.")
    clean_folder = str(folder or "").strip()
    if clean_folder:
        try:
            clean_folder = str(Path(clean_folder).resolve())
        except OSError:
            pass

    ik = _item_key(kind, clean_id)
    with _LOCK:
        store = json.loads(json.dumps(_read_store(home)))
        entries = store.setdefault("entries", {})
        current = entries.get(ik)
        if is_widening(current, level, clean_hosts, clean_folder) and not approved:
            return {
                "needs_approval": True,
                "changed": False,
                "kind": kind,
                "id": clean_id,
                "current": current or {"level": "sealed", "hosts": [], "folder": ""},
                "requested": {"level": level, "hosts": clean_hosts, "folder": clean_folder},
                "reason": "Widening what this item may reach requires explicit approval.",
            }
        rec = {
            "level": level,
            "hosts": clean_hosts,
            "folder": clean_folder,
            "updated_at": _utc_now(),
        }
        entries[ik] = rec
        _write_store(home, store)
    return {
        "needs_approval": False,
        "changed": True,
        "kind": kind,
        "id": clean_id,
        **rec,
    }


def clear_reach(home: Path | str, kind: str, item_id: str) -> None:
    ik = _item_key(kind, str(item_id or "").strip())
    with _LOCK:
        store = json.loads(json.dumps(_read_store(home)))
        entries = store.get("entries")
        if isinstance(entries, dict) and ik in entries:
            entries.pop(ik, None)
            _write_store(home, store)


def _extract_hosts(args: dict[str, Any] | None) -> list[str]:
    if not isinstance(args, dict):
        return []
    hosts: list[str] = []

    def _walk(val: Any) -> None:
        if isinstance(val, str):
            for match in _URL_RX.findall(val):
                parsed = urlparse(match)
                if parsed.hostname:
                    hosts.append(parsed.hostname.lower())
        elif isinstance(val, dict):
            for v in val.values():
                _walk(v)
        elif isinstance(val, list):
            for v in val:
                _walk(v)

    _walk(args)
    return hosts


def _extract_paths(args: dict[str, Any] | None) -> list[str]:
    if not isinstance(args, dict):
        return []
    paths: list[str] = []

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if kl in _PATH_ARG_KEYS:
                    if isinstance(v, str) and v.strip():
                        paths.append(v.strip())
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, str) and item.strip():
                                paths.append(item.strip())
                            elif isinstance(item, dict):
                                _walk(item)
                elif kl in ("files", "inputs", "paths") and isinstance(v, list):
                    for item in v:
                        if isinstance(item, str) and item.strip():
                            paths.append(item.strip())
                        elif isinstance(item, dict):
                            _walk(item)
                elif isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    _walk(item)

    _walk(args)
    return paths


def check_screen_reach(
    home: Path | str | None,
    kit_id: str,
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    manifest_reach: dict[str, Any] | None = None,
) -> tuple[str | None, Path | None]:
    """C5-A9 (P1): Enforce kit-level P6 reach policy (network hosts and folder
    confinement) for ``handle_screen_ask`` calls.

    Returns ``(refusal_or_none, bound_folder_or_none)``.
    * When a kit has a bound ``folder`` under ``sealed`` / ``may_reach``, every
      path argument must stay strictly inside that folder (and callers bind
      ``ctx.workspace`` to it).
    * When a kit is ``sealed`` with NO bound folder, file/folder reads from
      the screen are refused.
    """
    from .script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    pol = get_reach(home, "kit", kit_id) if home else None
    if pol is None:
        raw_pc = str((manifest_reach or {}).get("pc") or "sealed").strip().lower()
        level = raw_pc if raw_pc in REACH_LEVELS else "sealed"
        pol = {"level": level, "hosts": [], "folder": ""}

    level = str(pol.get("level") or "sealed")
    allowed_hosts = {str(h).lower() for h in (pol.get("hosts") or [])}
    bound_raw = str(pol.get("folder") or "").strip()
    bound_folder: Path | None = None
    if bound_raw:
        if (
            is_unsafe_path_spelling(bound_raw)
            or is_link_or_junction(Path(bound_raw))
            or has_link_or_junction_ancestor(Path(bound_raw))
        ):
            return (
                f"'{kit_id}' has an invalid allowed folder, so file access from its screen was stopped.",
                None,
            )
        try:
            bound_folder = Path(bound_raw).resolve()
        except OSError:
            return (
                f"'{kit_id}' has an unreadable allowed folder, so file access from its screen was stopped.",
                None,
            )

    arg_hosts = _extract_hosts(args)
    if level == "sealed" and arg_hosts:
        return (
            f"'{kit_id}' is Sealed (no network access), so reaching {arg_hosts[0]} was stopped.",
            bound_folder,
        )
    if level == "may_reach" and arg_hosts:
        disallowed = [h for h in arg_hosts if h not in allowed_hosts]
        if disallowed:
            return (
                f"'{kit_id}' may only reach {', '.join(sorted(allowed_hosts))}; "
                f"reaching {disallowed[0]} was stopped.",
                bound_folder,
            )

    arg_paths = _extract_paths(args)
    if level in ("sealed", "may_reach"):
        if bound_folder is not None:
            for raw_p in arg_paths:
                if is_unsafe_path_spelling(raw_p):
                    return (
                        f"'{kit_id}' is limited to its allowed folder; unsafe path was stopped.",
                        bound_folder,
                    )
                cand = Path(raw_p)
                if not cand.is_absolute():
                    cand = bound_folder / cand
                if is_link_or_junction(cand) or has_link_or_junction_ancestor(
                    cand, stop_at=bound_folder
                ):
                    return (
                        f"'{kit_id}' is limited to its allowed folder; symlink or junction path was stopped.",
                        bound_folder,
                    )
                try:
                    cand_res = cand.resolve()
                except OSError:
                    return (
                        f"'{kit_id}' is limited to its allowed folder; path could not be verified.",
                        bound_folder,
                    )
                if not (
                    pathcase.same(cand_res, bound_folder)
                    or pathcase.within(cand_res, bound_folder)
                ):
                    return (
                        f"'{kit_id}' is limited to its allowed folder; reading or writing outside that folder was stopped.",
                        bound_folder,
                    )
        elif level in ("sealed", "may_reach") and (arg_paths or tool_name in _SCREEN_FILE_TOOLS):
            return (
                f"'{kit_id}' has no allowed folder; reading files from this screen was stopped.",
                None,
            )

    return None, bound_folder


def _kit_id_for_unit(home: Path | str, kind: str, item_id: str, kit_ids: list[str]) -> str | None:
    """Return the first kit id in *kit_ids* that owns ``(kind, item_id)``."""
    if not kit_ids:
        return None
    try:
        from .lifecycle import get_installed_kit

        target_low = item_id.casefold()
        for kid in kit_ids:
            if kid.casefold() == target_low:
                return kid
            kit = get_installed_kit(home, kid)
            if kit is None:
                continue
            for u in kit.get("units") or []:
                if u.get("kind") == kind and str(u.get("name") or "").casefold() == target_low:
                    return kid
    except Exception:  # noqa: BLE001
        return None
    return None


def _effective_policies(home: Path | str, kind: str, item_id: str) -> list[dict[str, Any]]:
    """Collect direct item policy plus owning kit policy (zero kit disk I/O
    unless ``reach.json`` actually holds at least one ``kit:*`` entry)."""
    entries = _read_store(home).get("entries") or {}
    out: list[dict[str, Any]] = []
    direct = entries.get(_item_key(kind, item_id))
    if isinstance(direct, dict):
        out.append(dict(direct))
    kit_ids = [
        k[len("kit:"):]
        for k, v in entries.items()
        if k.startswith("kit:") and isinstance(v, dict)
    ]
    if kit_ids:
        kit_id = _kit_id_for_unit(home, kind, item_id, kit_ids)
        if kit_id:
            kit_pol = entries.get(_item_key("kit", kit_id))
            if isinstance(kit_pol, dict):
                out.append(dict(kit_pol))
    return out


def _service_hosts(tool: Any, item_id: str) -> list[str]:
    """Extract the configured host for a saved REST web service when reachable via ``tool._registry``."""
    registry = getattr(tool, "_registry", None) if tool is not None else None
    if registry is None:
        return []
    try:
        stored = getattr(registry, "stored_config", None)
        cfg = stored(item_id) if callable(stored) else None
        base_url = str((cfg or {}).get("base_url") or "").strip() if isinstance(cfg, dict) else ""
        if base_url:
            parsed = urlparse(base_url)
            if parsed.hostname:
                return [parsed.hostname.lower()]
    except Exception:  # noqa: BLE001 — never fail enforcement lookup
        return []
    return []


def check_tool_reach(
    home: Path | str | None,
    tool_name: str,
    tool: Any,
    args: dict[str, Any] | None,
    *,
    local_only: bool = False,
    card_approved: bool = False,
    workspace: str | Path | None = None,
) -> str | None:
    """Enforce P6 reach policy and Local-only network refusal at ``ToolRegistry.invoke``.

    Returns a plain-English refusal naming the item if blocked, else ``None``.
    """
    if not home:
        return None
    ext = extension_name_for_tool(tool_name, tool)
    ws_id = web_service_id_for_tool(tool_name, args, tool)
    kind = "extension" if ext else ("web_service" if ws_id else "")
    item_id = ext or ws_id or ""
    if not kind or not item_id:
        return None

    policies = _effective_policies(home, kind, item_id)
    # Local only blocks any remote / network-reaching extension or web service by name,
    # except a web_service call the user just explicitly approved via its once-only
    # Local-only card (explicit P6 reach policies below still enforce even then).
    if local_only:
        if not (kind == "web_service" and card_approved):
            is_remote_tool = bool(getattr(tool, "remote_http", False)) or kind == "web_service"
            any_net_policy = any(p.get("level") == "may_reach" and p.get("hosts") for p in policies)
            if is_remote_tool or any_net_policy:
                return f"'{item_id}' reaches the network and cannot run in Local only mode."
            if _extract_hosts(args):
                return f"'{item_id}' tried to reach a network address during Local only mode and was stopped."

    if not policies:
        return None

    arg_hosts = _extract_hosts(args)
    if kind == "web_service":
        for h in _service_hosts(tool, item_id):
            if h not in arg_hosts:
                arg_hosts.append(h)
    arg_paths = _extract_paths(args)

    for policy in policies:
        level = str(policy.get("level") or "sealed")
        allowed_hosts = {str(h).lower() for h in (policy.get("hosts") or [])}
        bound_folder = str(policy.get("folder") or "").strip()

        # Check network hosts in arguments (and configured base_url for web services).
        if level == "sealed" and (arg_hosts or kind == "web_service"):
            if arg_hosts:
                return f"'{item_id}' is Sealed (no network access), so reaching {arg_hosts[0]} was stopped."
            return f"'{item_id}' is Sealed (no network access), so calling this web service was stopped."
        if level == "may_reach":
            if kind == "web_service" and not arg_hosts:
                allowed_text = ", ".join(sorted(allowed_hosts)) if allowed_hosts else "none configured"
                return (
                    f"'{item_id}' may only reach {allowed_text}; "
                    "its target address could not be verified, so the call was stopped."
                )
            if arg_hosts:
                disallowed = [h for h in arg_hosts if h not in allowed_hosts]
                if disallowed:
                    return (
                        f"'{item_id}' may only reach {', '.join(sorted(allowed_hosts))}; "
                        f"reaching {disallowed[0]} was stopped."
                    )

        # Check folder confinement when bound to a folder (Sealed or May reach).
        # C7-A10 (P1): Resolve relative paths against `workspace` (never against
        # `bound_path`, which falsely allowed any relative filename when cwd was
        # outside `bound_path`), reject unsafe spellings & symlinks/junctions,
        # and fail closed on OSError.
        if bound_folder and level in ("sealed", "may_reach"):
            from .script_tools import (
                has_link_or_junction_ancestor,
                is_link_or_junction,
                is_unsafe_path_spelling,
            )

            if (
                is_unsafe_path_spelling(bound_folder)
                or is_link_or_junction(Path(bound_folder))
                or has_link_or_junction_ancestor(Path(bound_folder))
            ):
                return f"'{item_id}' has an invalid allowed folder; the call was stopped."
            try:
                bound_path = Path(bound_folder).resolve()
            except OSError:
                return f"'{item_id}' has an unreadable allowed folder; the call was stopped."

            ws_path: Path | None = None
            ws_invalid = False
            if workspace is not None and str(workspace).strip():
                ws_raw = str(workspace).strip()
                if (
                    is_unsafe_path_spelling(ws_raw)
                    or is_link_or_junction(Path(ws_raw))
                    or has_link_or_junction_ancestor(Path(ws_raw))
                ):
                    ws_invalid = True
                else:
                    try:
                        ws_path = Path(ws_raw).resolve()
                    except OSError:
                        ws_invalid = True

            for raw_p in arg_paths:
                if is_unsafe_path_spelling(raw_p):
                    return f"'{item_id}' is limited to its allowed folder; unsafe path was stopped."
                candidate = Path(raw_p)
                if not candidate.is_absolute():
                    if ws_invalid or ws_path is None:
                        return (
                            f"'{item_id}' is limited to its allowed folder; relative path could not "
                            "be verified against an allowed workspace."
                        )
                    if not (pathcase.same(ws_path, bound_path) or pathcase.within(ws_path, bound_path)):
                        return (
                            f"'{item_id}' is limited to its allowed folder; reading or writing "
                            "relative paths outside that folder was stopped."
                        )
                    candidate = ws_path / candidate
                if is_link_or_junction(candidate) or has_link_or_junction_ancestor(
                    candidate, stop_at=bound_path
                ):
                    return (
                        f"'{item_id}' is limited to its allowed folder; symlink or junction path "
                        "was stopped."
                    )
                try:
                    cand_res = candidate.resolve()
                except OSError:
                    return (
                        f"'{item_id}' is limited to its allowed folder; path could not be verified."
                    )
                if not (pathcase.same(cand_res, bound_path) or pathcase.within(cand_res, bound_path)):
                    return f"'{item_id}' is limited to its allowed folder; reading or writing outside that folder was stopped."

    return None


__all__ = [
    "REACH_LEVELS",
    "check_screen_reach",
    "check_tool_reach",
    "clear_reach",
    "get_reach",
    "is_widening",
    "list_reaches",
    "set_reach",
]
