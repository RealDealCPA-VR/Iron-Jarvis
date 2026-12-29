"""Sealed artifact screens & localhost plug-in screens (plug-in plan P5,
``docs/PACKS-PLAN-2026-12-19.md``).

Two kinds of screen:
1. **Saved page** (``saved_html``): stored under ``<home>/kits/<kit_id>/screens/``,
   served with strict CSP (``connect-src 'none'``, no parent access, no daemon
   token, no cookies, iframe ``sandbox="allow-scripts"``).
2. **Plug-in's own page** (``own_page``): strictly ``http://127.0.0.1:<port>/...``
   validated by :data:`contract._OWN_PAGE_RX`. Allowed to connect ONLY to its
   own ``127.0.0.1:<port>`` origin and nothing else.

Any action a screen asks Jarvis to take arrives via ``handle_screen_ask`` and
goes straight through ``platform.registry.invoke`` — the exact same tool gate
and permission engine as chat.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..core import pathcase
from .contract import _ID_RX, _OWN_PAGE_RX, valid_own_page_url
from .lifecycle import KITS_DIR, get_installed_kit

#: C4-A1 (P0): Explicit non-network, read-only, Client-Wall-aware allowlist for
#: sealed plug-in screens when ``allowed_tools is None``. Blocks ``web_fetch``,
#: ``web_search``, all write/edit/delete/schedule/workflow/webhook/script-exec
#: tools, and non-walled workspace file readers.
DEFAULT_SCREEN_ASK_TOOLS: frozenset[str] = frozenset(
    {
        "calculate",
        "find_capability",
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
        "memory_read",
        "memory_search",
        "skill_search",
        "skill_load",
    }
)

#: C20-A7 (P1): Hard size limit for a saved HTML screen read from disk (2 MiB).
MAX_SCREEN_BYTES = 2 * 1024 * 1024

SAVED_PAGE_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'self'"
)


def _env_reserved_ports() -> tuple[int, ...]:
    out: list[int] = []
    for key in ("IRONJARVIS_PORT", "IRONJARVIS_DASHBOARD_PORT", "IRON_PROXY_PORT"):
        raw = str(os.environ.get(key) or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                out.append(val)
    return tuple(out)


def own_page_csp(url: str) -> str:
    """Build a strict CSP for a plug-in's own localhost page, permitting
    connections ONLY to that exact ``http://127.0.0.1:<port>`` origin."""
    clean = str(url or "").strip()
    if not valid_own_page_url(clean, extra_reserved_ports=_env_reserved_ports()):
        raise ValueError(
            "An extension's own page must be on http://127.0.0.1:<port> with an unprivileged non-reserved port."
        )
    parsed = urlparse(clean)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return (
        f"default-src 'none'; "
        f"script-src 'unsafe-inline' {origin}; "
        f"style-src 'unsafe-inline' {origin}; "
        f"img-src data: blob: {origin}; "
        f"connect-src {origin}; "
        f"form-action {origin}; "
        f"base-uri 'none'; "
        f"frame-ancestors 'self'"
    )


def list_screens(home: Path | str) -> list[dict[str, Any]]:
    """List every saved HTML screen and declared localhost own-page across
    installed kits."""
    from .lifecycle import list_installed_kits

    screens: list[dict[str, Any]] = []
    for kit in list_installed_kits(home):
        if not kit.get("enabled", True):
            continue
        kit_id = kit["id"]
        kit_units = kit.get("units") or (kit.get("manifest") or {}).get("units") or []
        for unit in kit_units:
            if unit.get("kind") == "screen":
                screens.append({
                    "kit_id": kit_id,
                    "name": str(unit.get("name") or kit["name"]),
                    "kind": "saved_html",
                    "path": str(unit.get("path") or ""),
                    "csp": SAVED_PAGE_CSP,
                    "sandbox": "allow-scripts",
                })
        own_pages = kit.get("own_pages") or (kit.get("manifest") or {}).get("own_pages") or []
        for idx, page_entry in enumerate(own_pages):
            if isinstance(page_entry, dict):
                page_url = str(page_entry.get("address") or "").strip()
                page_name = str(page_entry.get("name") or "").strip()
            else:
                page_url = str(page_entry or "").strip()
                page_name = ""
            if valid_own_page_url(page_url, extra_reserved_ports=_env_reserved_ports()):
                screens.append({
                    "kit_id": kit_id,
                    "name": page_name or (f"{kit['name']} page" if idx == 0 else f"{kit['name']} page {idx + 1}"),
                    "kind": "own_page",
                    "url": page_url,
                    "csp": own_page_csp(page_url),
                    "sandbox": "allow-scripts allow-forms allow-same-origin",
                })
    return screens


def read_saved_screen(home: Path | str, kit_id: str, screen_name: str | None = None) -> tuple[str, str]:
    """Read a saved HTML screen safely inside ``<home>/kits/<kit_id>/``.

    Returns ``(html_text, csp_header)``. Raises ``ValueError`` / ``FileNotFoundError``
    on traversal or missing screen.
    """
    if not _ID_RX.fullmatch(str(kit_id or "")):
        raise ValueError("Invalid kit identifier.")
    kit = get_installed_kit(home, kit_id)
    if kit is None:
        raise FileNotFoundError(f"No installed kit named '{kit_id}'.")
    if not kit.get("enabled", True):
        raise PermissionError(f"Kit '{kit_id}' is disabled.")
    kit_units = kit.get("units") or (kit.get("manifest") or {}).get("units") or []
    units = [u for u in kit_units if u.get("kind") == "screen"]
    if not units:
        raise FileNotFoundError(f"Kit '{kit_id}' has no saved screen.")
    chosen = units[0]
    if screen_name:
        match = next((u for u in units if u.get("name") == screen_name), None)
        if match is None:
            raise FileNotFoundError(f"Screen '{screen_name}' not found in '{kit_id}'.")
        chosen = match

    from .script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    rel = str(chosen.get("path") or "").strip()
    if (
        not rel
        or "\\" in rel
        or rel.startswith("/")
        or ":" in rel
        or is_unsafe_path_spelling(rel)
    ):
        raise ValueError("Screen path is invalid or unsafe.")
    raw_segs = rel.split("/")
    if any(s == ".." for s in raw_segs):
        raise ValueError("Screen path is invalid or unsafe.")
    segs = [s for s in raw_segs if s not in ("", ".")]
    if not segs:
        raise ValueError("Screen path is invalid or unsafe.")

    kit_root_raw = Path(home) / KITS_DIR / kit_id
    if is_link_or_junction(kit_root_raw):
        raise FileNotFoundError("Screen file is missing or outside its folder.")
    raw_target = kit_root_raw.joinpath(*segs)
    if is_link_or_junction(raw_target) or has_link_or_junction_ancestor(
        raw_target, stop_at=kit_root_raw
    ):
        raise FileNotFoundError("Screen file is missing or outside its folder.")
    kit_root = kit_root_raw.resolve()
    target = raw_target.resolve()
    if not pathcase.within(target, kit_root) or not target.is_file():
        raise FileNotFoundError("Screen file is missing or outside its folder.")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise FileNotFoundError("Screen file is missing or outside its folder.") from exc
    if size > MAX_SCREEN_BYTES:
        raise ValueError(
            f"Screen file is too large ({size} bytes; limit is {MAX_SCREEN_BYTES} bytes)."
        )
    with target.open("rb") as fh:
        raw_bytes = fh.read(MAX_SCREEN_BYTES + 1)
    if len(raw_bytes) > MAX_SCREEN_BYTES:
        raise ValueError(
            f"Screen file is too large (limit is {MAX_SCREEN_BYTES} bytes)."
        )
    return raw_bytes.decode("utf-8", errors="replace"), SAVED_PAGE_CSP


def _mask_screen_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively mask any string values in a tool's structured ``data``
    before returning it to a sealed plug-in screen (C4-A1)."""
    from ..detections.redact import mask as redact_mask

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_mask(value)
    if _depth >= 8:
        return redact_mask(str(value))
    if isinstance(value, dict):
        return {
            redact_mask(str(k)): _mask_screen_data(v, _depth=_depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_mask_screen_data(v, _depth=_depth + 1) for v in value]
    return redact_mask(str(value))


async def _screen_own_check_refusal(
    platform: Any,
    tool_name: str,
    args: dict[str, Any],
    ctx: Any,
    *,
    allowed_names: set[str] | None = None,
) -> str:
    """Honour a tool's own spend/file-guard check before a sealed screen can
    invoke it: any call whose own check asks is refused, never run."""
    from types import SimpleNamespace

    from ..tools.base import spend_checks_for

    call = SimpleNamespace(name=tool_name, arguments=args)
    checks = await spend_checks_for(platform.registry, [call], ctx, allowed_names)
    check = checks.get(id(call))
    if check is None or not getattr(check, "ask", False):
        return ""
    reason = str(
        getattr(check, "words", "")
        or getattr(check, "reason", "")
        or getattr(check, "question", "")
        or "needs your approval"
    ).strip()
    return f'"{tool_name}" requires approval in chat ({reason}). Not run from a sealed screen.'


def _has_live_office_arg(value: Any, *, _depth: int = 0) -> bool:
    """C5-A4 (P0): Detect any ``live:`` Office workbook path inside *value* so
    sealed plug-in screens can never reach open Excel/Office documents."""
    if _depth >= 8:
        return False
    if isinstance(value, str):
        return value.strip().lower().startswith("live:")
    if isinstance(value, dict):
        return any(_has_live_office_arg(v, _depth=_depth + 1) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_live_office_arg(v, _depth=_depth + 1) for v in value)
    return False


async def handle_screen_ask(
    platform: Any,
    kit_id: str,
    tool_name: str,
    args: dict[str, Any],
    *,
    allowed_tools: set[str] | None = None,
) -> dict[str, Any]:
    """Route a sealed screen's ``jarvis:ask`` request through the real tool gate.

    Enforces:
    * Explicit non-network, read-only default allowlist (``DEFAULT_SCREEN_ASK_TOOLS``)
      when ``allowed_tools is None``.
    * Refusal of ``live:`` live-Office paths (C5-A4) and kit P6 folder/reach
      confinement via ``kits.reach.check_screen_reach`` (C5-A9).
    * Outside-app Client Wall (``wall.outside_and_map`` + ``wall.turn_scope``)
      and ``egress.local_only_scope(False)`` so client files/memory and
      Local-only data cannot leak to a sealed screen.
    * Low-trust deny overrides (``core.trust.low_trust_overrides`` including
      registered custom host tools) on every call.
    * ``spend_checks_for`` via ``_screen_own_check_refusal`` and no
      ``session_allow`` / ``card_allow``.
    * ``redact_mask`` on ``output``, ``error``, and ``data``.
    """
    from ..core.trust import deny_names, low_trust_overrides
    from ..detections.redact import mask as redact_mask
    from ..providers import egress
    from ..tools.base import ToolContext
    from ..workmap.clients import wall
    from .reach import check_screen_reach

    if not _ID_RX.fullmatch(str(kit_id or "")):
        return {"ok": False, "error": "Invalid kit identifier."}

    clean_args = args if isinstance(args, dict) else {}
    if _has_live_office_arg(clean_args):
        return {"ok": False, "error": "Sealed screens cannot read live Office documents."}

    def _load_kit_and_wall() -> tuple[dict[str, Any] | None, Any, str | None, Path | None]:
        loaded_kit = get_installed_kit(platform.config.home, kit_id)
        if loaded_kit is None or not loaded_kit.get("enabled", False):
            return loaded_kit, None, None, None
        manifest_reach = (loaded_kit.get("manifest") or {}).get("reach")
        reach_err, bound_folder = check_screen_reach(
            platform.config.home,
            kit_id,
            tool_name,
            clean_args,
            manifest_reach=manifest_reach if isinstance(manifest_reach, dict) else None,
        )
        if reach_err:
            return loaded_kit, None, reach_err, bound_folder
        outside_turn, _cmap = wall.outside_and_map(getattr(platform, "engine", None))
        return loaded_kit, outside_turn, None, bound_folder

    kit, outside_turn, reach_err, bound_folder = await asyncio.to_thread(_load_kit_and_wall)
    if kit is None or not kit.get("enabled", False):
        return {"ok": False, "error": f"'{kit_id}' is not enabled."}
    if reach_err:
        return {"ok": False, "error": reach_err}

    effective_allowed = (
        set(DEFAULT_SCREEN_ASK_TOOLS) if allowed_tools is None else set(allowed_tools)
    )
    low_overrides = low_trust_overrides(
        None, deny_names(True, registry=getattr(platform, "registry", None))
    )
    ws_raw = (
        bound_folder
        if bound_folder is not None
        else (
            getattr(platform.config, "workspace", None)
            or getattr(platform.config, "project_root", None)
            or platform.config.home
        )
    )
    ctx = ToolContext(
        workspace=Path(ws_raw),
        session_id=f"screen:{kit_id}",
        agent_run_id=f"screen:{kit_id}",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        cannot_ask=True,
    )
    with egress.local_only_scope(False), wall.turn_scope(outside_turn):
        own_refusal = await _screen_own_check_refusal(
            platform, tool_name, clean_args, ctx, allowed_names=effective_allowed
        )
        res = await platform.registry.invoke(
            tool_name,
            clean_args,
            ctx,
            platform.permissions,
            agent_overrides=low_overrides,
            deny_reason=own_refusal,
            deny_label="needs approval" if own_refusal else "permission denied",
            allowed_names=effective_allowed,
        )
    masked_output = redact_mask(res.output) if isinstance(res.output, str) else res.output
    masked_error = redact_mask(res.error) if isinstance(res.error, str) else res.error
    return {
        "ok": bool(res.ok),
        "output": masked_output,
        "error": masked_error,
        "data": _mask_screen_data(res.data),
    }


__all__ = [
    "DEFAULT_SCREEN_ASK_TOOLS",
    "SAVED_PAGE_CSP",
    "handle_screen_ask",
    "list_screens",
    "own_page_csp",
    "read_saved_screen",
]
