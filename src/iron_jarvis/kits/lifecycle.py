"""Manifest-backed plug-in kit lifecycle (P1b of ``docs/PACKS-PLAN-2026-12-19.md``).

Extends the read-only P0/P1a kit inventory with explicit, validated lifecycle
operations stored under ``<home>/kits/<kit_id>/``:

* :func:`install_kit` — validates a manifest strictly through
  :mod:`iron_jarvis.kits.contract` (schema, contract version, safe id, no
  ``GRANT_KEYS`` widening, no ``SECRET_KEYS``, pinned sources, narrow ``reach``,
  relative forward-slash unit paths with no traversal or Windows device names),
  then writes ``plugin.json``, declared unit files (when supplied), and
  ``state.json`` atomically into ``<home>/kits/<id>/``.
* :func:`enable_kit` / :func:`disable_kit` — re-validates the installed
  manifest, persists ``enabled`` state cleanly in ``state.json``, and
  non-destructively toggles any kit-owned components when a ``platform`` is
  supplied. Never deletes files or widens permissions.
* :func:`remove_kit` — validates the id and path boundaries, disables any
  kit-owned components when a ``platform`` is supplied, and removes
  ``<home>/kits/<id>/`` cleanly.
* :func:`list_installed_kits` / :func:`get_installed_kit` — read-only inspection
  of installed kits under ``<home>/kits/``.

TRUST RULES KEPT:
* Never runs any plug-in code inside the daemon.
* Never grants permissions, trusts tools, or stores secrets (enforced by
  ``contract.validate_manifest`` before any write and before every enable).
* Every path (kit id and every unit file path) is checked against traversal
  and symlink escapes before opening or removing anything.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import pathcase
from .contract import (
    FOLDER_KINDS,
    RESERVED_SEGMENTS,
    Refusal,
    _ID_RX,
    parse_manifest,
    path_refusal,
    validate_manifest,
)

MANIFEST_FILE = "plugin.json"
STATE_FILE = "state.json"
KITS_DIR = "kits"
TRASH_DIR = ".trash"
UNDO_META_FILE = ".undo.json"


class KitLifecycleError(ValueError):
    """Raised when a plug-in kit lifecycle operation is refused."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        refusals: list[Refusal] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.refusals: list[Refusal] = list(refusals or [])


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _kits_root(home: Path | str) -> Path:
    return Path(home) / KITS_DIR


def _validate_kit_id(kit_id: Any) -> str:
    if not isinstance(kit_id, str) or not _ID_RX.fullmatch(kit_id) or kit_id in RESERVED_SEGMENTS:
        raise KitLifecycleError(
            "invalid_id",
            f"Invalid kit id {kit_id!r}: must match 3-40 lowercase letters, digits, or hyphens and not be a reserved Windows device name.",
        )
    return kit_id


def _is_link_or_junction(path: Path) -> bool:
    """True if *path* is a symlink or Windows NTFS junction; fails closed on OS errors."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
        os_is_junc = getattr(os.path, "isjunction", None)
        if callable(os_is_junc) and os_is_junc(str(path)):
            return True
    except OSError:
        return True
    return False


def _safe_kit_dir(home: Path | str, kit_id: str) -> Path:
    """Resolve ``<home>/kits/<kit_id>`` and prove it stays strictly inside
    ``<home>/kits`` (no path traversal, no symlink or Windows junction escape)."""
    from .script_tools import has_link_or_junction_ancestor

    clean_id = _validate_kit_id(kit_id)
    root = _kits_root(home)
    if _is_link_or_junction(root) or has_link_or_junction_ancestor(root):
        raise KitLifecycleError(
            "path_traversal",
            "Refused: kits root directory is or traverses a symbolic link or junction.",
        )
    root_resolved = root.resolve()
    target = root / clean_id
    if _is_link_or_junction(target):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: kit directory for {clean_id!r} is a symbolic link or junction.",
        )
    target_resolved = target.resolve()
    if target_resolved == root_resolved or not pathcase.within(target_resolved, root_resolved):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: kit path for {clean_id!r} escapes {root_resolved}.",
        )
    return target


def _safe_bundle_path(
    bundle_root_resolved: Path,
    rel: str,
    *,
    allow_root: bool = False,
) -> Path:
    """Resolve a bundle-relative path *rel* strictly inside *bundle_root_resolved*,
    rejecting path traversal, unsafe spellings, and any symlink or Windows NTFS
    junction at or below *bundle_root_resolved* (C3-A4)."""
    from .script_tools import has_link_or_junction_ancestor, is_unsafe_path_spelling

    root_res = Path(bundle_root_resolved).resolve()
    raw = str(rel or "").strip()
    if not raw:
        raise KitLifecycleError("path_traversal", "Bundle path must not be empty.")
    if raw == ".":
        if allow_root:
            return root_res
        raise KitLifecycleError("path_traversal", "Bundle path '.' is not a file path.")
    if raw.startswith(("/", "\\")) or ":" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise KitLifecycleError("path_traversal", f"Bundle path '{raw}' must be a safe bundle-relative path.")
    why = is_unsafe_path_spelling(raw)
    if why:
        raise KitLifecycleError("path_traversal", why)
    parts = [p for p in raw.replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        raise KitLifecycleError("path_traversal", f"Bundle path '{raw}' is invalid.")
    cand = root_res / Path(*parts)
    if has_link_or_junction_ancestor(cand, stop_at=root_res):
        raise KitLifecycleError(
            "symlink_refused",
            f"Bundle path '{raw}' cannot traverse a symbolic link or junction.",
        )
    resolved = cand.resolve()
    if not pathcase.within(resolved, root_res):
        raise KitLifecycleError(
            "path_traversal",
            f"Bundle path '{raw}' escapes the bundle folder.",
        )
    return resolved


def _safe_existing_bundle_path(bundle_root_resolved: Path, candidate: Path | str) -> Path:
    """Verify an existing candidate path stays strictly inside *bundle_root_resolved*
    with no symlink or NTFS junction ancestor inside the bundle root (C3-A4)."""
    from .script_tools import has_link_or_junction_ancestor, is_unsafe_path_spelling

    raw = str(candidate or "").strip()
    why = is_unsafe_path_spelling(raw)
    if why:
        raise KitLifecycleError("path_traversal", why)
    root_res = Path(bundle_root_resolved).resolve()
    cand = Path(raw)
    if has_link_or_junction_ancestor(cand, stop_at=root_res):
        raise KitLifecycleError(
            "symlink_refused",
            f"Bundle source '{cand.name}' cannot traverse a symbolic link or junction.",
        )
    resolved = cand.resolve()
    if not pathcase.within(resolved, root_res):
        raise KitLifecycleError(
            "path_traversal",
            f"Bundle source '{cand.name}' escapes the bundle folder.",
        )
    return resolved


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        tmp.write_bytes(encoded.encode("utf-8"))
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def _parse_and_validate(manifest: dict[str, Any] | str | bytes) -> dict[str, Any]:
    if isinstance(manifest, (str, bytes)):
        parsed, parse_refusals = parse_manifest(manifest)
        if parse_refusals or not isinstance(parsed, dict):
            codes = ", ".join(r.code for r in parse_refusals) or "not_an_object"
            raise KitLifecycleError(
                "invalid_manifest",
                f"Kit manifest could not be parsed: {codes}.",
                refusals=parse_refusals,
            )
        data = parsed
    elif isinstance(manifest, dict):
        # Round-trip through parse_manifest so size/JSON/non-finite limits
        # apply identically to dict and text callers.
        try:
            raw = json.dumps(manifest, allow_nan=False, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise KitLifecycleError("invalid_manifest", f"Kit manifest is not valid JSON: {exc}") from exc
        parsed, parse_refusals = parse_manifest(raw)
        if parse_refusals or not isinstance(parsed, dict):
            codes = ", ".join(r.code for r in parse_refusals) or "not_an_object"
            raise KitLifecycleError(
                "invalid_manifest",
                f"Kit manifest refused: {codes}.",
                refusals=parse_refusals,
            )
        data = parsed
    else:
        raise KitLifecycleError("invalid_manifest", "Kit manifest must be a JSON object, string, or bytes.")

    refusals = validate_manifest(data)
    if refusals:
        summary = "; ".join(f"{r.where or '/'}: {r.code}" for r in refusals[:6])
        raise KitLifecycleError(
            "invalid_manifest",
            f"Kit manifest failed validation ({summary}).",
            refusals=refusals,
        )
    return data


def _declared_file_allowed(rel_path: str, units: list[dict[str, Any]]) -> bool:
    """True when ``rel_path`` matches a declared file unit or sits inside a
    declared folder unit (e.g., ``skills/a/SKILL.md`` under ``skills/a``)."""
    if not rel_path or "\\" in rel_path or rel_path.startswith("/") or rel_path.endswith("/"):
        return False
    # Check each segment via the contract's own path rule (no .., no hidden, no Windows device names).
    if path_refusal("", rel_path):
        return False
    low = rel_path.lower()
    for unit in units:
        upath = str(unit.get("path") or "").lower()
        kind = str(unit.get("kind") or "")
        if kind in FOLDER_KINDS:
            if low.startswith(upath + "/"):
                return True
        elif low == upath:
            return True
    return False


def _record_from(manifest: dict[str, Any], state: dict[str, Any], kit_dir: Path) -> dict[str, Any]:
    reach = manifest.get("reach")
    effective_reach = (
        {"pc": str(reach.get("pc", "sealed")), "places": list(reach.get("places") or [])}
        if isinstance(reach, dict)
        else {"pc": "sealed", "places": []}
    )
    raw_own_pages = manifest.get("own_pages") or []
    own_pages: list[dict[str, str]] = []
    for entry in raw_own_pages:
        if isinstance(entry, dict) and entry.get("address"):
            own_pages.append({
                "name": str(entry.get("name") or ""),
                "address": str(entry["address"]),
            })
        elif isinstance(entry, str) and entry.strip():
            own_pages.append({"name": "", "address": entry.strip()})
    return {
        "id": str(manifest["id"]),
        "name": str(manifest["name"]),
        "version": str(manifest["version"]),
        "description": str(manifest.get("description") or ""),
        "author": str(manifest.get("author") or ""),
        "enabled": bool(state.get("enabled", False)),
        "installed_at": str(state.get("installed_at") or ""),
        "updated_at": str(state.get("updated_at") or ""),
        "source_path": str(state.get("source_path") or ""),
        "side_effects": list(state.get("side_effects") or []),
        "path": str(kit_dir.resolve()),
        "reach": effective_reach,
        "logins": str(manifest.get("logins") or "none"),
        "own_pages": own_pages,
        "units": [
            {
                "kind": str(u["kind"]),
                "path": str(u["path"]),
                "name": str(u.get("name") or Path(str(u["path"])).stem or u["path"]),
            }
            for u in manifest.get("units") or []
        ],
    }


def _read_installed(home: Path | str, kit_id: str, *, revalidate: bool = True) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    kit_dir = _safe_kit_dir(home, kit_id)
    manifest_path = kit_dir / MANIFEST_FILE
    state_path = kit_dir / STATE_FILE
    if _is_link_or_junction(kit_dir) or _is_link_or_junction(manifest_path):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: manifest or kit directory for {kit_id!r} is a symbolic link or junction.",
        )
    if not kit_dir.is_dir() or not manifest_path.is_file():
        raise KitLifecycleError("not_found", f"Kit {kit_id!r} is not installed.")
    kit_resolved = kit_dir.resolve()
    if not pathcase.within(manifest_path.resolve(), kit_resolved):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: manifest for {kit_id!r} resolves outside its kit directory.",
        )
    try:
        raw_manifest = manifest_path.read_bytes()
    except OSError as exc:
        raise KitLifecycleError("corrupt_state", f"Could not read manifest for {kit_id!r}: {exc}") from exc
    if revalidate:
        manifest = _parse_and_validate(raw_manifest)
        if manifest["id"] != kit_id:
            raise KitLifecycleError(
                "corrupt_state",
                f"Stored manifest id {manifest['id']!r} does not match directory {kit_id!r}.",
            )
    else:
        parsed, refusals = parse_manifest(raw_manifest)
        if refusals or not isinstance(parsed, dict):
            raise KitLifecycleError("corrupt_state", f"Stored manifest for {kit_id!r} is unreadable.")
        manifest = parsed
    state: dict[str, Any] = {"id": kit_id, "enabled": False, "installed_at": "", "updated_at": ""}
    if _is_link_or_junction(state_path):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: state file for {kit_id!r} is a symbolic link or junction.",
        )
    if state_path.is_file():
        if not pathcase.within(state_path.resolve(), kit_resolved):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused: state file for {kit_id!r} resolves outside its kit directory.",
            )
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state.update(loaded)
        except (OSError, ValueError) as exc:
            raise KitLifecycleError("corrupt_state", f"Could not read state for {kit_id!r}: {exc}") from exc
    return kit_dir, manifest, state


def _toggle_platform_components(
    platform: Any, manifest: dict[str, Any], *, enabled: bool
) -> list[dict[str, Any]]:
    """Non-destructively toggle declared components owned by this kit on
    ``platform`` when present. Never deletes records or widens permissions."""
    if platform is None:
        return []
    toggled: list[dict[str, Any]] = []
    units = manifest.get("units") or []
    unit_names_by_kind: dict[str, set[str]] = {}
    for u in units:
        kind = str(u.get("kind") or "")
        name = str(u.get("name") or Path(str(u.get("path") or "")).stem or "")
        if kind and name:
            unit_names_by_kind.setdefault(kind, set()).add(name)

    # Toggle matching non-locked MCP extensions cleanly in config (never widens approval).
    ext_names = unit_names_by_kind.get("extension") or set()
    config = getattr(platform, "config", None)
    if ext_names and config is not None and isinstance(getattr(config, "mcp_servers", None), list):
        changed_cfg = False
        for row in config.mcp_servers:
            if not isinstance(row, dict):
                continue
            rname = str(row.get("name") or "")
            if rname in ext_names and not row.get("locked"):
                if bool(row.get("enabled", True)) != enabled:
                    row["enabled"] = enabled
                    changed_cfg = True
                toggled.append({"kind": "extension", "id": rname, "enabled": enabled})
        if changed_cfg and getattr(config, "home", None):
            try:
                from ..core.config import persist_config_values

                persist_config_values(Path(config.home), {"mcp_servers": config.mcp_servers})
            except Exception:  # noqa: BLE001 — non-fatal when platform is a light stand-in
                pass

    # Toggle matching web services via platform.integrations when available.
    ws_names = unit_names_by_kind.get("web_service") or set()
    integrations = getattr(platform, "integrations", None)
    if ws_names and integrations is not None and hasattr(integrations, "set_enabled"):
        for sid in sorted(ws_names):
            try:
                integrations.set_enabled(sid, enabled)
                toggled.append({"kind": "web_service", "id": sid, "enabled": enabled})
            except Exception:  # noqa: BLE001 — missing integration is simply skipped
                pass

    # C6-A10 (P1): Toggle kit-owned custom ScriptTools so disable_kit / remove_kit
    # unregister them cleanly and enable_kit reloads them.
    kit_id = str(manifest.get("id") or "").strip()
    tool_names = unit_names_by_kind.get("tool") or set()
    registry = getattr(platform, "registry", None)
    home = getattr(config, "home", None) if config is not None else None
    if registry is not None and home and (tool_names or kit_id):
        from .script_tools import (
            _is_script_tool,
            kit_id_for_script_tool,
            reload_custom_script_tools,
        )

        # Unregister any live ScriptTool owned by this kit when disabling/removing
        # (covers remove_kit where state.json may still say enabled=True prior to move).
        # Never call reload_custom_script_tools when enabled=False — during remove_kit
        # state.json is still enabled=True until shutil.move, so reloading would
        # immediately re-register the tools we just unregistered.
        removed_live: set[str] = set()
        if not enabled and kit_id:
            for tname in list(registry.names()):
                cur = registry.get(tname)
                if _is_script_tool(cur) and kit_id_for_script_tool(home, cur) == kit_id:
                    registry.unregister(tname)
                    removed_live.add(tname)
        if enabled:
            has_kit_scripts = bool(
                tool_names or (kit_id and (Path(home) / "custom-tools" / kit_id).is_dir())
            )
            if has_kit_scripts:
                reload_res = reload_custom_script_tools(platform)
                reported_ids: set[str] = set(reload_res.get("registered") or ())
                reported_ids.update(reload_res.get("updated") or ())
                reported_ids.update(tool_names)
                for tid in sorted(reported_ids):
                    toggled.append({"kind": "tool", "id": tid, "enabled": True})
        elif tool_names or removed_live:
            reported_ids = set(removed_live) | set(tool_names)
            for tid in sorted(reported_ids):
                toggled.append({"kind": "tool", "id": tid, "enabled": False})

    return toggled


def install_kit(
    home: Path | str,
    manifest: dict[str, Any] | str | bytes,
    *,
    files: Mapping[str, str | bytes] | None = None,
    enabled: bool = True,
    replace: bool = False,
    source_path: str = "",
    side_effects: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and install a plug-in kit manifest under ``<home>/kits/<id>/``.

    Validates the manifest against the v1 contract (refusing unknown keys,
    grant keys, secret keys, unpinned GitHub/file sources, wildcard reach, or
    unsafe paths), optionally writes declared unit files safely inside the kit
    directory, and persists ``state.json``. Leaves nothing behind on refusal.
    """
    data = _parse_and_validate(manifest)
    kit_id = str(data["id"])
    kit_dir = _safe_kit_dir(home, kit_id)
    if kit_dir.exists() and not replace:
        raise KitLifecycleError(
            "already_installed",
            f"Kit {kit_id!r} is already installed.",
        )

    # Validate every supplied unit file BEFORE touching the filesystem.
    staged_files: list[tuple[str, bytes]] = []
    if files:
        units = list(data.get("units") or [])
        for rel, content in files.items():
            if not isinstance(rel, str) or not _declared_file_allowed(rel, units):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused file {rel!r}: must be a safe relative path declared in manifest units.",
                )
            raw_bytes = content.encode("utf-8") if isinstance(content, str) else bytes(content)
            staged_files.append((rel, raw_bytes))

    now = _utc_now()
    installed_at = now
    if kit_dir.exists() and replace:
        prev_state_path = kit_dir / STATE_FILE
        if not _is_link_or_junction(prev_state_path) and prev_state_path.is_file():
            try:
                prev = json.loads(prev_state_path.read_text(encoding="utf-8"))
                if isinstance(prev, dict) and prev.get("installed_at"):
                    installed_at = str(prev["installed_at"])
            except (OSError, ValueError):
                pass

    # Stage into a sibling directory and swap atomically when fresh, or write
    # cleanly inside kit_dir after verifying every parent segment and resolved
    # path BEFORE creating any directory or writing any bytes (C18-A10).
    root = _kits_root(home)
    if _is_link_or_junction(root):
        raise KitLifecycleError(
            "path_traversal",
            "Refused: kits root directory is a symbolic link or junction.",
        )
    root.mkdir(parents=True, exist_ok=True)
    if _is_link_or_junction(kit_dir):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: kit directory for {kit_id!r} is a symbolic link or junction.",
        )
    kit_dir.mkdir(parents=True, exist_ok=True)
    kit_resolved = kit_dir.resolve()

    if _is_link_or_junction(kit_dir / MANIFEST_FILE) or _is_link_or_junction(kit_dir / STATE_FILE):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: manifest or state path for {kit_id!r} is a symbolic link or junction.",
        )

    # Pre-validate EVERY staged file's parent segments and final target BEFORE
    # creating any directory or writing any file.
    for rel, _raw_bytes in staged_files:
        segments = rel.split("/")
        cur = kit_dir
        for seg in segments[:-1]:
            cur = cur / seg
            if _is_link_or_junction(cur):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused file {rel!r}: parent directory is a symbolic link or junction.",
                )
            cur_resolved = cur.resolve()
            if not pathcase.within(cur_resolved, kit_resolved):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused file {rel!r}: parent directory escapes kit directory.",
                )
        dest = cur / segments[-1]
        if _is_link_or_junction(dest):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused file {rel!r}: destination is a symbolic link or junction.",
            )
        dest_resolved = dest.resolve()
        if not pathcase.within(dest_resolved, kit_resolved):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused file {rel!r}: resolved destination escapes kit directory.",
            )

    for rel, raw_bytes in staged_files:
        segments = rel.split("/")
        cur = kit_dir
        for seg in segments[:-1]:
            cur = cur / seg
            if _is_link_or_junction(cur):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused file {rel!r}: parent directory is a symbolic link or junction.",
                )
            if not cur.exists():
                cur.mkdir(exist_ok=True)
            if _is_link_or_junction(cur) or not pathcase.within(cur.resolve(), kit_resolved):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused file {rel!r}: parent directory escapes kit directory.",
                )
        dest = cur / segments[-1]
        if _is_link_or_junction(dest) or not pathcase.within(dest.resolve(), kit_resolved):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused file {rel!r}: resolved destination escapes kit directory.",
            )
        dest.write_bytes(raw_bytes)

    state = {
        "id": kit_id,
        "version": str(data["version"]),
        "enabled": bool(enabled),
        "installed_at": installed_at,
        "updated_at": now,
        **({"source_path": str(source_path)} if source_path else {}),
        **({"side_effects": list(side_effects)} if side_effects else {}),
    }
    _write_json_atomic(kit_dir / MANIFEST_FILE, data)
    _write_json_atomic(kit_dir / STATE_FILE, state)
    return _record_from(data, state, kit_dir)


def enable_kit(
    home: Path | str,
    kit_id: str,
    *,
    platform: Any = None,
) -> dict[str, Any]:
    """Enable an installed plug-in kit, persisting state in ``state.json`` and
    non-destructively enabling its declared components when ``platform`` is
    provided. Re-validates the stored manifest before enabling."""
    kit_dir, manifest, state = _read_installed(home, kit_id, revalidate=True)
    was_enabled = bool(state.get("enabled", False))
    now = _utc_now()
    new_state = {
        **state,
        "id": kit_id,
        "version": str(manifest["version"]),
        "enabled": True,
        "installed_at": str(state.get("installed_at") or now),
        "updated_at": now if not was_enabled else str(state.get("updated_at") or now),
    }
    _write_json_atomic(kit_dir / STATE_FILE, new_state)
    toggled = _toggle_platform_components(platform, manifest, enabled=True)
    out = _record_from(manifest, new_state, kit_dir)
    out["changed"] = not was_enabled
    out["toggled_units"] = toggled
    return out


def disable_kit(
    home: Path | str,
    kit_id: str,
    *,
    platform: Any = None,
) -> dict[str, Any]:
    """Disable an installed plug-in kit without removing its files, persisting
    ``enabled: false`` in ``state.json`` and toggling declared components off
    when ``platform`` is provided."""
    kit_dir, manifest, state = _read_installed(home, kit_id, revalidate=True)
    was_enabled = bool(state.get("enabled", False))
    now = _utc_now()
    new_state = {
        **state,
        "id": kit_id,
        "version": str(manifest["version"]),
        "enabled": False,
        "installed_at": str(state.get("installed_at") or now),
        "updated_at": now if was_enabled else str(state.get("updated_at") or now),
    }
    _write_json_atomic(kit_dir / STATE_FILE, new_state)
    toggled = _toggle_platform_components(platform, manifest, enabled=False)
    out = _record_from(manifest, new_state, kit_dir)
    out["changed"] = was_enabled
    out["toggled_units"] = toggled
    return out


def remove_kit(
    home: Path | str,
    kit_id: str,
    *,
    platform: Any = None,
) -> dict[str, Any]:
    """Remove an installed plug-in kit by MOVING ``<home>/kits/<id>/`` into
    ``<home>/kits/.trash/<undo_id>/`` so Undo can restore every file
    byte-for-byte. Disables declared components first when ``platform`` is
    provided."""
    kit_dir, manifest, state = _read_installed(home, kit_id, revalidate=False)
    was_enabled = bool(state.get("enabled", False))
    toggled = _toggle_platform_components(platform, manifest, enabled=False)

    trash_root = _kits_root(home) / TRASH_DIR
    trash_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    undo_id = f"{kit_id}__{stamp}"
    trash_entry = trash_root / undo_id
    trash_kit_dest = trash_entry / "kit"
    trash_entry.mkdir(parents=True, exist_ok=True)
    shutil.move(str(kit_dir), str(trash_kit_dest))
    _write_json_atomic(
        trash_entry / UNDO_META_FILE,
        {
            "undo_id": undo_id,
            "id": kit_id,
            "version": str(manifest.get("version") or ""),
            "was_enabled": was_enabled,
            "removed_at": _utc_now(),
        },
    )
    return {
        "id": kit_id,
        "version": str(manifest.get("version") or ""),
        "removed": True,
        "undo_id": undo_id,
        "toggled_units": toggled,
    }


_UNDO_ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_undo_id(undo_id: Any) -> str:
    """Validate a single-segment undo identifier, rejecting ``.``, ``..``,
    path separators, colons, and Windows reserved device names (C21-A1)."""
    clean = str(undo_id or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or ":" in clean
        or not _UNDO_ID_RX.fullmatch(clean)
        or clean.split(".", 1)[0].lower() in RESERVED_SEGMENTS
    ):
        raise KitLifecycleError("invalid_undo", "Invalid undo identifier.")
    return clean


def _validate_kit_dir_contents(
    kit_dir: Path,
    kit_id: str,
    *,
    revalidate: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a kit directory (installed or staged in trash) without mutating
    disk: rejects symlinks/junctions anywhere inside *kit_dir*, validates
    ``plugin.json`` through ``_parse_and_validate`` when *revalidate* is True,
    and checks ``state.json`` (C21-A1)."""
    manifest_path = kit_dir / MANIFEST_FILE
    state_path = kit_dir / STATE_FILE
    if _is_link_or_junction(kit_dir) or _is_link_or_junction(manifest_path):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: manifest or kit directory for {kit_id!r} is a symbolic link or junction.",
        )
    if not kit_dir.is_dir() or not manifest_path.is_file():
        raise KitLifecycleError("corrupt_undo", f"Saved kit snapshot for {kit_id!r} is incomplete.")
    kit_resolved = kit_dir.resolve()
    if not pathcase.within(manifest_path.resolve(), kit_resolved):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: manifest for {kit_id!r} resolves outside its kit directory.",
        )
    # Reject any symlink or NTFS junction tucked inside the kit directory tree.
    for dirpath, dirnames, filenames in os.walk(kit_dir, followlinks=False):
        dp = Path(dirpath)
        if _is_link_or_junction(dp):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused: kit directory for {kit_id!r} contains a symbolic link or junction.",
            )
        for name in (*dirnames, *filenames):
            entry = dp / name
            if _is_link_or_junction(entry):
                raise KitLifecycleError(
                    "path_traversal",
                    f"Refused: kit file '{name}' for {kit_id!r} is a symbolic link or junction.",
                )
    try:
        raw_manifest = manifest_path.read_bytes()
    except OSError as exc:
        raise KitLifecycleError("corrupt_state", f"Could not read manifest for {kit_id!r}: {exc}") from exc
    if revalidate:
        manifest = _parse_and_validate(raw_manifest)
        if manifest["id"] != kit_id:
            raise KitLifecycleError(
                "corrupt_state",
                f"Stored manifest id {manifest['id']!r} does not match directory {kit_id!r}.",
            )
    else:
        parsed, refusals = parse_manifest(raw_manifest)
        if refusals or not isinstance(parsed, dict):
            raise KitLifecycleError("corrupt_state", f"Stored manifest for {kit_id!r} is unreadable.")
        manifest = parsed
    state: dict[str, Any] = {"id": kit_id, "enabled": False, "installed_at": "", "updated_at": ""}
    if _is_link_or_junction(state_path):
        raise KitLifecycleError(
            "path_traversal",
            f"Refused: state file for {kit_id!r} is a symbolic link or junction.",
        )
    if state_path.is_file():
        if not pathcase.within(state_path.resolve(), kit_resolved):
            raise KitLifecycleError(
                "path_traversal",
                f"Refused: state file for {kit_id!r} resolves outside its kit directory.",
            )
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state.update(loaded)
        except (OSError, ValueError) as exc:
            raise KitLifecycleError("corrupt_state", f"Could not read state for {kit_id!r}: {exc}") from exc
    return manifest, state


def restore_kit(
    home: Path | str,
    undo_id: str,
    *,
    platform: Any = None,
    cleanup_entry: bool = True,
    toggle_components: bool = True,
) -> dict[str, Any]:
    """Undo a prior :func:`remove_kit`, moving every file back byte-for-byte
    and restoring enabled state.

    C21-A1: Strictly validates *undo_id*, rejects symlinks/junctions across
    home, trash, and destination paths, guards JSON parsing, and revalidates the
    staged kit manifest BEFORE moving anything into ``<home>/kits/``."""
    from .script_tools import has_link_or_junction_ancestor

    clean_undo = _validate_undo_id(undo_id)
    kits_root = _kits_root(home)
    raw_trash_root = kits_root / TRASH_DIR
    raw_entry = raw_trash_root / clean_undo
    if (
        _is_link_or_junction(kits_root)
        or has_link_or_junction_ancestor(kits_root)
        or _is_link_or_junction(raw_trash_root)
        or _is_link_or_junction(raw_entry)
        or has_link_or_junction_ancestor(raw_entry)
    ):
        raise KitLifecycleError(
            "path_traversal",
            "Refused: kit restore trash path cannot be or traverse a symbolic link or junction.",
        )
    trash_root = raw_trash_root.resolve()
    entry_dir = raw_entry.resolve()
    if entry_dir == trash_root or not pathcase.within(entry_dir, trash_root):
        raise KitLifecycleError("invalid_undo", "Invalid undo identifier.")
    if not raw_entry.is_dir():
        raise KitLifecycleError("not_found", f"Nothing found to restore for '{clean_undo}'.")
    meta_path = raw_entry / UNDO_META_FILE
    staged_kit = raw_entry / "kit"
    if _is_link_or_junction(meta_path) or _is_link_or_junction(staged_kit):
        raise KitLifecycleError(
            "path_traversal",
            "Refused: restore snapshot metadata or kit folder cannot be a symbolic link or junction.",
        )
    if not meta_path.is_file() or not staged_kit.is_dir():
        raise KitLifecycleError("corrupt_undo", "Saved restore snapshot is incomplete.")
    if not pathcase.within(meta_path.resolve(), entry_dir) or not pathcase.within(
        staged_kit.resolve(), entry_dir
    ):
        raise KitLifecycleError(
            "path_traversal",
            "Refused: restore snapshot escaped its trash entry.",
        )
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KitLifecycleError("invalid_undo", "Saved restore snapshot metadata is invalid.") from exc
    if not isinstance(meta, dict):
        raise KitLifecycleError("invalid_undo", "Saved restore snapshot metadata is invalid.")
    kit_id = _validate_kit_id(meta.get("id"))
    dest_dir = _safe_kit_dir(home, kit_id)
    if dest_dir.exists():
        raise KitLifecycleError("already_exists", f"'{kit_id}' is already installed.")
    # Validate staged kit manifest and tree BEFORE moving into live <home>/kits/.
    _validate_kit_dir_contents(staged_kit, kit_id, revalidate=True)
    shutil.move(str(staged_kit), str(dest_dir))
    try:
        _, manifest, state = _read_installed(home, kit_id, revalidate=True)
    except Exception:
        # Roll back live install if post-move validation fails.
        if dest_dir.exists() and not staged_kit.exists():
            try:
                shutil.move(str(dest_dir), str(staged_kit))
            except OSError:
                pass
        raise
    if cleanup_entry:
        shutil.rmtree(entry_dir, ignore_errors=True)
    toggled: list[dict[str, Any]] = []
    if toggle_components and meta.get("was_enabled"):
        toggled = _toggle_platform_components(platform, manifest, enabled=True)
    out = _record_from(manifest, state, dest_dir)
    out["restored"] = True
    out["toggled_units"] = toggled
    return out


def get_installed_kit(home: Path | str, kit_id: str) -> dict[str, Any] | None:
    """Return the installed kit record for ``kit_id``, or ``None`` if absent.
    Still raises :class:`KitLifecycleError` for invalid/traversal ids."""
    _validate_kit_id(kit_id)
    try:
        kit_dir, manifest, state = _read_installed(home, kit_id, revalidate=True)
    except KitLifecycleError as exc:
        if exc.code == "not_found":
            return None
        raise
    return _record_from(manifest, state, kit_dir)


def list_installed_kits(home: Path | str) -> list[dict[str, Any]]:
    """Return every valid installed plug-in kit under ``<home>/kits/``, sorted
    by ``id``. Never raises on missing ``kits/`` directory."""
    root = _kits_root(home)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if not child.is_dir() or child.is_symlink():
            continue
        if not _ID_RX.fullmatch(child.name):
            continue
        try:
            kit_dir, manifest, state = _read_installed(home, child.name, revalidate=True)
        except KitLifecycleError:
            continue
        out.append(_record_from(manifest, state, kit_dir))
    return out


__all__ = [
    "KITS_DIR",
    "KitLifecycleError",
    "MANIFEST_FILE",
    "STATE_FILE",
    "TRASH_DIR",
    "disable_kit",
    "enable_kit",
    "get_installed_kit",
    "install_kit",
    "list_installed_kits",
    "remove_kit",
    "restore_kit",
]
