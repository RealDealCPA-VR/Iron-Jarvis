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

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..core import pathcase
from .contract import _ID_RX, _OWN_PAGE_RX
from .lifecycle import KITS_DIR, get_installed_kit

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


def own_page_csp(url: str) -> str:
    """Build a strict CSP for a plug-in's own localhost page, permitting
    connections ONLY to that exact ``http://127.0.0.1:<port>`` origin."""
    clean = str(url or "").strip()
    if not _OWN_PAGE_RX.fullmatch(clean):
        raise ValueError("An extension's own page must be on http://127.0.0.1:<port>.")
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
            if _OWN_PAGE_RX.fullmatch(page_url):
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

    kit_root = (Path(home) / KITS_DIR / kit_id).resolve()
    rel = str(chosen.get("path") or "")
    target = (kit_root / Path(*rel.split("/"))).resolve()
    if not pathcase.within(target, kit_root) or not target.is_file():
        raise FileNotFoundError("Screen file is missing or outside its folder.")
    return target.read_text(encoding="utf-8", errors="replace"), SAVED_PAGE_CSP


async def _screen_own_check_refusal(
    platform: Any,
    tool_name: str,
    args: dict[str, Any],
    ctx: Any,
) -> str:
    """Honour a tool's own spend/file-guard check before a sealed screen can
    invoke it: any call whose own check asks is refused, never run."""
    from types import SimpleNamespace

    from ..tools.base import spend_checks_for

    call = SimpleNamespace(name=tool_name, arguments=args)
    checks = await spend_checks_for(platform.registry, [call], ctx)
    check = checks.get(id(call))
    if check is None or not getattr(check, "ask", False):
        return ""
    reason = str(getattr(check, "reason", "") or getattr(check, "question", "") or "needs your approval").strip()
    return f"`{tool_name}` requires approval in chat ({reason}) — not run from a sealed screen."


async def handle_screen_ask(
    platform: Any,
    kit_id: str,
    tool_name: str,
    args: dict[str, Any],
    *,
    allowed_tools: set[str] | None = None,
) -> dict[str, Any]:
    """Route a sealed screen's ``jarvis:ask`` request through the real tool gate.

    Honours ``spend_checks_for`` and never bypasses ``ToolRegistry.invoke`` or
    ``PermissionEngine`` (passes no ``session_allow``).
    """
    from ..tools.base import ToolContext

    if not _ID_RX.fullmatch(str(kit_id or "")):
        return {"ok": False, "error": "Invalid kit identifier."}
    kit = get_installed_kit(platform.config.home, kit_id)
    if kit is None or not kit.get("enabled", False):
        return {"ok": False, "error": f"'{kit_id}' is not enabled."}

    clean_args = args if isinstance(args, dict) else {}
    ctx = ToolContext(
        workspace=Path(platform.config.workspace),
        session_id=f"screen:{kit_id}",
        agent_run_id=f"screen:{kit_id}",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        cannot_ask=True,
    )
    own_refusal = await _screen_own_check_refusal(platform, tool_name, clean_args, ctx)
    res = await platform.registry.invoke(
        tool_name,
        clean_args,
        ctx,
        platform.permissions,
        deny_reason=own_refusal,
        deny_label="needs approval" if own_refusal else "permission denied",
        allowed_names=allowed_tools,
    )
    return {
        "ok": bool(res.ok),
        "output": res.output,
        "error": res.error,
        "data": res.data,
    }


__all__ = [
    "SAVED_PAGE_CSP",
    "handle_screen_ask",
    "list_screens",
    "own_page_csp",
    "read_saved_screen",
]
