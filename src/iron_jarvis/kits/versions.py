"""Plug-in versioning, explicit updates, and byte-for-byte rollback (plug-in
plan P7, ``docs/PACKS-PLAN-2026-12-19.md``).

Rules:
* Iron Jarvis NEVER updates a plug-in by itself.
* Before applying an approved update, the current installed folder is copied
  byte-for-byte into ``<home>/kits/.versions/<kit_id>/<prev_version>/``.
* ``rollback_version`` restores the exact previous bytes and manifest.
* Users can mute update notices for any individual plug-in ("stop this kind").
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import pathcase
from .lifecycle import (
    KITS_DIR,
    MANIFEST_FILE,
    STATE_FILE,
    KitLifecycleError,
    _ID_RX,
    _safe_bundle_path,
    _safe_existing_bundle_path,
    _safe_kit_dir,
    _write_json_atomic,
    install_kit,
)

VERSIONS_DIR = ".versions"
PREFS_FILE = "version_prefs.json"
_SNAP_SIDECAR_DIR = ".ij-snapshot-sidecar"
_LOCK = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _versions_root(home: Path | str) -> Path:
    return Path(home) / KITS_DIR / VERSIONS_DIR


def _prefs_path(home: Path | str) -> Path:
    return Path(home) / KITS_DIR / PREFS_FILE


def _read_prefs(home: Path | str) -> dict[str, Any]:
    path = _prefs_path(home)
    if not path.is_file():
        return {"muted": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("muted"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"muted": []}


def _write_prefs(home: Path | str, data: dict[str, Any]) -> None:
    path = _prefs_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".vprefs.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def mute_update_notices(home: Path | str, kit_id: str, muted: bool = True) -> dict[str, Any]:
    """Stop (or resume) update notices for *kit_id*."""
    if not _ID_RX.fullmatch(str(kit_id or "")):
        raise KitLifecycleError("invalid_id", f"Invalid identifier '{kit_id}'.")
    with _LOCK:
        prefs = _read_prefs(home)
        cur = set(prefs.get("muted") or [])
        if muted:
            cur.add(kit_id)
        else:
            cur.discard(kit_id)
        prefs["muted"] = sorted(cur)
        _write_prefs(home, prefs)
    return {"id": kit_id, "muted": muted}


def is_muted(home: Path | str, kit_id: str) -> bool:
    return kit_id in set(_read_prefs(home).get("muted") or [])


def _file_hashes(directory: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not directory.is_dir():
        return hashes
    for p in sorted(directory.rglob("*")):
        if p.is_file() and p.name != STATE_FILE:
            rel = p.relative_to(directory).as_posix()
            raw = p.read_bytes()
            if rel == MANIFEST_FILE:
                raw = raw.replace(b"\r\n", b"\n")
            hashes[rel] = hashlib.sha256(raw).hexdigest()
    return hashes


def diff_against_installed(
    home: Path | str,
    kit_id: str,
    new_manifest: dict[str, Any],
    new_files: dict[str, bytes] | None = None,
) -> dict[str, Any]:
    """Compare an available newer version against what is currently installed
    (read-only, never modifies anything)."""
    kit_dir = _safe_kit_dir(home, kit_id)
    if not kit_dir.is_dir():
        raise KitLifecycleError("not_found", f"'{kit_id}' is not installed.")
    cur_manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    cur_hashes = _file_hashes(kit_dir)

    cand_hashes: dict[str, str] = {
        MANIFEST_FILE: hashlib.sha256(
            (json.dumps(new_manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        ).hexdigest()
    }
    for rel, raw in (new_files or {}).items():
        cand_hashes[rel] = hashlib.sha256(raw).hexdigest()

    changed = sorted(
        k for k in (set(cur_hashes) | set(cand_hashes)) if cur_hashes.get(k) != cand_hashes.get(k)
    )
    cur_ver = str(cur_manifest.get("version") or "")
    new_ver = str(new_manifest.get("version") or "")
    muted = is_muted(home, kit_id)
    return {
        "id": kit_id,
        "current_version": cur_ver,
        "available_version": new_ver,
        "has_update": new_ver != cur_ver or bool(changed),
        "changed_files": changed,
        "changed_count": len(changed),
        "muted": muted,
        "notice": (
            ""
            if muted or not changed
            else f"A newer version of {cur_manifest.get('name', kit_id)} exists ({new_ver}): {len(changed)} file{'s' if len(changed) != 1 else ''} changed."
        ),
    }


def _safe_custom_tools_dir_for_kit(home: Path | str, kit_id: str) -> Path:
    from .script_tools import custom_tools_dir, is_link_or_junction

    ct_root = custom_tools_dir(home)
    ct_root_res = ct_root.resolve()
    dest = ct_root / kit_id
    if is_link_or_junction(dest):
        raise KitLifecycleError(
            "symlink_refused",
            "Custom script destination cannot be a symbolic link or junction.",
        )
    dest_res = dest.resolve()
    if dest_res == ct_root_res or not pathcase.within(dest_res, ct_root_res):
        raise KitLifecycleError(
            "path_traversal",
            "Custom script tool destination escaped custom-tools.",
        )
    return dest


def _kit_owned_custom_tools(
    kit_state: dict[str, Any] | None,
    kit_dir: Path | None = None,
) -> tuple[set[str], bool]:
    """Return ``(owned_filenames, created_dir)`` for a kit's custom script
    tools from its recorded ``side_effects`` (falling back to installed
    ``tools/*.json`` metadata for legacy installs without ``files``)."""
    effects = list((kit_state or {}).get("side_effects") or [])
    ct_effects = [
        e for e in effects if isinstance(e, dict) and e.get("kind") == "custom_tool"
    ]
    owned: set[str] = set()
    created_dir = any(bool(e.get("created_dir", False)) for e in ct_effects)
    for eff in ct_effects:
        for fpath in eff.get("files") or []:
            name = Path(str(fpath)).name
            if name:
                owned.add(name)
    if not owned and kit_dir is not None and kit_dir.is_dir():
        from .script_tools import is_link_or_junction

        tools_meta_dir = kit_dir / "tools"
        if tools_meta_dir.is_dir() and not is_link_or_junction(tools_meta_dir):
            for mf in tools_meta_dir.glob("*.json"):
                if is_link_or_junction(mf) or not mf.is_file():
                    continue
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict) and isinstance(data.get("script"), str) and data["script"].strip():
                    sname = Path(data["script"].strip()).name
                    if sname:
                        owned.add(sname)
                        owned.add(Path(sname).with_suffix(".tool.json").name)
    return owned, created_dir


def _snapshot_custom_tools(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    kit_state: dict[str, Any] | None = None,
    kit_dir: Path | None = None,
) -> None:
    """Capture ONLY kit-owned files in ``custom-tools/<kit_id>/`` inside
    ``snap_dir/.ij-snapshot-sidecar`` so rollback puts back the exact prior
    script tools without disturbing handwritten user scripts (C3-A9 / C4-A7)."""
    from .script_tools import is_link_or_junction

    sidecar = snap_dir / _SNAP_SIDECAR_DIR
    sidecar.mkdir(parents=True, exist_ok=True)
    ct_dir = _safe_custom_tools_dir_for_kit(home, kit_id)
    owned_names, created_dir = _kit_owned_custom_tools(kit_state, kit_dir)
    saved_names: list[str] = []
    if ct_dir.is_dir() and not is_link_or_junction(ct_dir) and owned_names:
        ct_dir_res = ct_dir.resolve()
        dst_root = sidecar / "custom-tools"
        for fname in sorted(owned_names):
            src_f = ct_dir / fname
            if is_link_or_junction(src_f) or not src_f.is_file():
                continue
            if not pathcase.within(src_f.resolve(), ct_dir_res):
                continue
            dst_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_root / fname)
            saved_names.append(fname)
    (sidecar / "meta.json").write_text(
        json.dumps(
            {
                "had_custom_tools": bool(saved_names),
                "owned_files": saved_names,
                "created_dir": created_dir,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _restore_custom_tools_snapshot(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    current_owned: set[str] | None = None,
    current_created_dir: bool = False,
) -> None:
    """Restore ONLY kit-owned files in ``custom-tools/<kit_id>/`` from a
    version snapshot sidecar, preserving pre-existing user scripts (C3-A9 / C4-A7)."""
    from .script_tools import is_link_or_junction

    sidecar = snap_dir / _SNAP_SIDECAR_DIR
    meta_file = sidecar / "meta.json"
    if not meta_file.is_file():
        return
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    ct_dir = _safe_custom_tools_dir_for_kit(home, kit_id)
    saved_ct = sidecar / "custom-tools"
    snap_owned = set(meta.get("owned_files") or [])
    if not snap_owned and saved_ct.is_dir():
        snap_owned = {p.name for p in saved_ct.iterdir() if p.is_file()}
    to_remove = set(current_owned or ()) - snap_owned
    if ct_dir.is_dir() and not is_link_or_junction(ct_dir):
        ct_dir_res = ct_dir.resolve()
        for fname in to_remove:
            cand = ct_dir / fname
            try:
                if not is_link_or_junction(cand) and cand.is_file() and pathcase.within(cand.resolve(), ct_dir_res):
                    cand.unlink()
            except OSError:
                pass
    if meta.get("had_custom_tools") and saved_ct.is_dir():
        ct_dir.mkdir(parents=True, exist_ok=True)
        ct_dir_res = ct_dir.resolve()
        for fname in sorted(snap_owned):
            src_f = saved_ct / fname
            if not src_f.is_file():
                continue
            dst_f = ct_dir / fname
            if is_link_or_junction(dst_f):
                raise KitLifecycleError(
                    "symlink_refused",
                    "Custom script destination cannot be a symbolic link or junction.",
                )
            if not pathcase.within(dst_f.resolve(), ct_dir_res):
                raise KitLifecycleError(
                    "path_traversal",
                    "Custom script tool destination escaped custom-tools.",
                )
            shutil.copy2(src_f, dst_f)
    elif ct_dir.is_dir() and not is_link_or_junction(ct_dir):
        if current_created_dir or bool(meta.get("created_dir", False)):
            try:
                if not any(ct_dir.iterdir()):
                    ct_dir.rmdir()
            except OSError:
                pass


def apply_update(
    home: Path | str,
    kit_id: str,
    new_manifest: dict[str, Any],
    *,
    files: dict[str, bytes] | None = None,
    approved: bool = False,
) -> dict[str, Any]:
    """Snapshot the installed version byte-for-byte, then apply an approved update."""
    if not approved:
        return {"needs_approval": True, "diff": diff_against_installed(home, kit_id, new_manifest, files)}
    kit_dir = _safe_kit_dir(home, kit_id)
    if not kit_dir.is_dir():
        raise KitLifecycleError("not_found", f"'{kit_id}' is not installed.")

    cur_manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    cur_state = json.loads((kit_dir / STATE_FILE).read_text(encoding="utf-8"))
    prev_ver = str(cur_manifest.get("version") or "0.0.0")

    with _LOCK:
        snap_root = _versions_root(home) / kit_id
        snap_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        snap_dir = snap_root / f"{prev_ver}__{stamp}"
        shutil.copytree(kit_dir, snap_dir)
        _snapshot_custom_tools(home, kit_id, snap_dir, kit_state=cur_state, kit_dir=kit_dir)
        # Clean old files in kit_dir before installing updated files so removed files don't linger.
        # C3-A9 (P1): Restore kit_dir from snap_dir on ANY exception so a failed
        # update never permanently destroys the installed kit.
        try:
            shutil.rmtree(kit_dir)
            rec = install_kit(
                home,
                new_manifest,
                files=files,
                enabled=bool(cur_state.get("enabled", True)),
                replace=True,
                source_path=str(cur_state.get("source_path") or ""),
                side_effects=list(cur_state.get("side_effects") or []) or None,
            )
        except Exception:
            if kit_dir.exists():
                shutil.rmtree(kit_dir, ignore_errors=True)
            shutil.copytree(
                snap_dir,
                kit_dir,
                ignore=shutil.ignore_patterns(_SNAP_SIDECAR_DIR),
            )
            shutil.rmtree(snap_dir, ignore_errors=True)
            raise
    rec["previous_version"] = prev_ver
    rec["snapshot_id"] = snap_dir.name
    return rec


def list_previous_versions(home: Path | str, kit_id: str) -> list[dict[str, str]]:
    if not _ID_RX.fullmatch(str(kit_id or "")):
        return []
    snap_root = _versions_root(home) / kit_id
    if not snap_root.is_dir():
        return []
    snaps = sorted((p for p in snap_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    out: list[dict[str, str]] = []
    for p in snaps:
        ver = p.name.split("__", 1)[0]
        out.append({"snapshot_id": p.name, "version": ver})
    return out


def rollback_version(
    home: Path | str,
    kit_id: str,
    *,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """Put back the exact previous version byte-for-byte (including custom-tools)."""
    kit_dir = _safe_kit_dir(home, kit_id)
    snap_root = (_versions_root(home) / kit_id).resolve()
    if not snap_root.is_dir():
        raise KitLifecycleError("no_previous_version", f"No previous version is kept for '{kit_id}'.")

    if snapshot_id:
        if "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
            raise KitLifecycleError("invalid_snapshot", "Invalid version snapshot identifier.")
        chosen = (snap_root / snapshot_id).resolve()
        if not pathcase.within(chosen, snap_root) or not chosen.is_dir():
            raise KitLifecycleError("not_found", f"Version snapshot '{snapshot_id}' was not found.")
    else:
        candidates = sorted((p for p in snap_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
        if not candidates:
            raise KitLifecycleError("no_previous_version", f"No previous version is kept for '{kit_id}'.")
        chosen = candidates[0]

    with _LOCK:
        cur_state: dict[str, Any] = {}
        if (kit_dir / STATE_FILE).is_file():
            try:
                cur_state = json.loads((kit_dir / STATE_FILE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur_state = {}
        cur_owned, cur_created_dir = _kit_owned_custom_tools(cur_state, kit_dir)
        if kit_dir.exists():
            shutil.rmtree(kit_dir)
        shutil.copytree(
            chosen,
            kit_dir,
            ignore=shutil.ignore_patterns(_SNAP_SIDECAR_DIR),
        )
        _restore_custom_tools_snapshot(
            home,
            kit_id,
            chosen,
            current_owned=cur_owned,
            current_created_dir=cur_created_dir,
        )
    manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    return {
        "id": kit_id,
        "version": str(manifest.get("version") or ""),
        "rolled_back": True,
        "snapshot_id": chosen.name,
    }


def _bump_patch(version: str) -> str:
    parts = str(version or "1.0.0").split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return "1.0.1"


def _safe_x_source(bundle_root: Path, bundle_root_resolved: Path, unit: dict[str, Any]) -> Path | None:
    """Resolve a project-relative ``x-source`` path strictly inside ``bundle_root``."""
    raw_x = unit.get("x-source") if isinstance(unit, dict) else None
    if not isinstance(raw_x, str) or not raw_x.strip():
        return None
    return _safe_bundle_path(bundle_root_resolved, raw_x.strip(), allow_root=True)


def _candidate_from_source_with_tools(
    home: Path | str, kit_id: str
) -> tuple[dict[str, Any], dict[str, bytes], list[tuple[str, Path]]]:
    """Re-inspect an installed kit's recorded local ``source_path`` read-only
    and build the candidate manifest, unit files, and resolved custom script
    tool sources ``[(dest_name, script_path), ...]``."""
    from .inspect import inspect_target
    from .script_tools import inspect_script

    kit_dir = _safe_kit_dir(home, kit_id)
    if not kit_dir.is_dir():
        raise KitLifecycleError("not_found", f"'{kit_id}' is not installed.")
    cur_manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    cur_state = json.loads((kit_dir / STATE_FILE).read_text(encoding="utf-8"))
    src_raw = str(cur_state.get("source_path") or "").strip()
    if not src_raw:
        raise KitLifecycleError("no_source", f"'{kit_id}' does not record a local source path to check.")
    src_path = Path(src_raw)
    if not src_path.exists():
        raise KitLifecycleError("source_missing", f"Original source for '{kit_id}' is no longer at its saved location.")

    report = inspect_target(str(src_path))
    cand_manifest = report.get("manifest")
    if not isinstance(cand_manifest, dict):
        raise KitLifecycleError("invalid_source", f"Source for '{kit_id}' is no longer valid.")

    # Preserve installed kit id so diff/update stays pinned to this kit.
    cand_manifest = json.loads(json.dumps(cand_manifest))
    cand_manifest["id"] = kit_id
    kind = report.get("detected_kind")
    bundle_root = src_path.parent if (kind == "kit_manifest" and src_path.is_file()) else src_path
    bundle_root_resolved = bundle_root.resolve()
    kit_dir_resolved = kit_dir.resolve()
    scaffold_data = report.get("scaffold") if isinstance(report.get("scaffold"), dict) else {}
    unit_sources: dict[str, str] = dict(scaffold_data.get("unit_sources") or {})
    lazy_scaffold_cache: dict[str, Any] = {}

    def _fallback_unit_source(rel_path: str) -> Path | None:
        if rel_path in unit_sources:
            return _safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel_path])
        if "loaded" not in lazy_scaffold_cache:
            source_obj = cand_manifest.get("source") if isinstance(cand_manifest.get("source"), dict) else {}
            if kind == "kit_manifest" and source_obj.get("kind") == "folder" and bundle_root.is_dir():
                try:
                    from .scaffold import scaffold_project_plugin

                    lazy_scaffold_cache["data"] = scaffold_project_plugin(bundle_root)
                except Exception:  # noqa: BLE001
                    lazy_scaffold_cache["data"] = {}
            else:
                lazy_scaffold_cache["data"] = {}
            lazy_scaffold_cache["loaded"] = True
        scaf_sources = lazy_scaffold_cache["data"].get("unit_sources") or {}
        if rel_path in scaf_sources:
            return _safe_existing_bundle_path(bundle_root_resolved, scaf_sources[rel_path])
        return None

    def _safe_read_source_bytes(candidate: Path) -> bytes:
        """Refuse symlinks/junctions and bundle escapes BEFORE reading (C4-A6)."""
        from .script_tools import has_link_or_junction_ancestor, is_link_or_junction

        if is_link_or_junction(candidate):
            raise KitLifecycleError(
                "symlink_refused",
                f"Source file '{candidate.name}' cannot be a symbolic link or junction.",
            )
        if src_path.is_file() and kind != "kit_manifest":
            if has_link_or_junction_ancestor(candidate):
                raise KitLifecycleError(
                    "symlink_refused",
                    f"Source file '{candidate.name}' cannot traverse a symbolic link or junction.",
                )
            resolved = candidate.resolve()
        else:
            resolved = _safe_existing_bundle_path(bundle_root_resolved, candidate)
        return resolved.read_bytes()

    cand_files: dict[str, bytes] = {}
    tool_sources: list[tuple[str, Path]] = []
    used_tool_names: set[str] = set()

    for unit in cand_manifest.get("units") or []:
        ukind = str(unit["kind"])
        rel = str(unit["path"])
        uname = str(unit.get("name") or cand_manifest.get("name") or kit_id)
        x_src = _safe_x_source(bundle_root, bundle_root_resolved, unit)

        if ukind == "screen":
            if x_src is not None and x_src.is_file():
                p = x_src
            elif kind == "kit_manifest":
                direct = _safe_bundle_path(bundle_root_resolved, rel)
                fb = _fallback_unit_source(rel)
                p = direct if direct.is_file() else (fb if fb is not None else direct)
            elif kind == "project_plugin" and _fallback_unit_source(rel) is not None:
                p = _fallback_unit_source(rel) or src_path
            else:
                p = src_path
            if p.is_file() or p.is_symlink():
                cand_files[rel] = _safe_read_source_bytes(p)
        elif ukind == "skill":
            if x_src is not None:
                p = (
                    x_src
                    if x_src.is_file()
                    else _safe_existing_bundle_path(bundle_root_resolved, x_src / "SKILL.md")
                )
            elif kind == "kit_manifest":
                direct = _safe_bundle_path(bundle_root_resolved, f"{rel}/SKILL.md")
                fb = _fallback_unit_source(rel)
                p = direct if direct.is_file() else (fb if fb is not None else direct)
            elif kind == "project_plugin" and _fallback_unit_source(rel) is not None:
                p = _fallback_unit_source(rel) or src_path
            else:
                p = src_path if src_path.is_file() else (src_path / "SKILL.md")
            if p.is_file() or p.is_symlink():
                cand_files[f"{rel}/SKILL.md"] = _safe_read_source_bytes(p)
        elif ukind == "workflow":
            if x_src is not None and x_src.is_file():
                p = x_src
            elif kind == "kit_manifest":
                p = _safe_bundle_path(bundle_root_resolved, rel)
            else:
                p = src_path
            if p.is_file() or p.is_symlink():
                cand_files[rel] = _safe_read_source_bytes(p)
        elif ukind in ("web_service", "extension"):
            if kind == "kit_manifest":
                direct = _safe_bundle_path(bundle_root_resolved, rel)
                if direct.is_file() or direct.is_symlink():
                    cand_files[rel] = _safe_read_source_bytes(direct)
                    continue
            existing = _safe_bundle_path(kit_dir_resolved, rel)
            if existing.is_file():
                cand_files[rel] = existing.read_bytes()
        elif ukind == "tool":
            script_cand: Path | None = None
            if kind == "script_tool" and src_path.is_file():
                script_cand = src_path
            elif x_src is not None and x_src.is_file():
                script_cand = x_src
            else:
                fb = _fallback_unit_source(rel)
                direct = _safe_bundle_path(bundle_root_resolved, rel) if kind == "kit_manifest" else None
                if fb is not None and fb.is_file():
                    script_cand = fb
                elif direct is not None and direct.is_file() and direct.suffix.lower() != ".json":
                    script_cand = direct
            if script_cand is not None and script_cand.is_file():
                insp = inspect_script(script_cand)
                if not insp.get("ok"):
                    reason = "; ".join(insp.get("refusals") or []) or "Script failed static validation."
                    raise KitLifecycleError("invalid_script", reason)
                resolved_script = Path(insp["path"])
                dest_name = resolved_script.name
                if dest_name in used_tool_names:
                    idx_n = 2
                    while f"{resolved_script.stem}_{idx_n}{resolved_script.suffix}" in used_tool_names:
                        idx_n += 1
                    dest_name = f"{resolved_script.stem}_{idx_n}{resolved_script.suffix}"
                used_tool_names.add(dest_name)
                tool_sources.append((dest_name, resolved_script))
                tool_meta = {
                    "id": kit_id,
                    "name": uname,
                    "script": dest_name,
                    "runtime": insp["runtime"],
                    "fingerprint": insp["fingerprint"],
                    "tools": insp["tools"],
                }
                cand_files[rel] = (json.dumps(tool_meta, indent=2) + "\n").encode("utf-8")
            else:
                existing = _safe_bundle_path(kit_dir_resolved, rel)
                if existing.is_file():
                    cand_files[rel] = existing.read_bytes()
        else:
            existing = _safe_bundle_path(kit_dir_resolved, rel)
            if existing.is_file():
                cand_files[rel] = existing.read_bytes()

    # If file contents changed while version stayed the same (e.g., an updated saved HTML or script file),
    # bump the patch version so the update diff and rollback snapshot carry distinct versions.
    cur_hashes = _file_hashes(kit_dir)
    files_changed = any(
        hashlib.sha256(raw).hexdigest() != cur_hashes.get(rel)
        for rel, raw in cand_files.items()
    )
    if files_changed and str(cand_manifest.get("version") or "") == str(cur_manifest.get("version") or ""):
        cand_manifest["version"] = _bump_patch(str(cur_manifest.get("version") or "1.0.0"))
    return cand_manifest, cand_files, tool_sources


def _candidate_from_source(home: Path | str, kit_id: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Re-inspect an installed kit's recorded local ``source_path`` read-only
    and build the candidate manifest + unit files."""
    cand_manifest, cand_files, _tool_sources = _candidate_from_source_with_tools(home, kit_id)
    return cand_manifest, cand_files


def check_source_update(home: Path | str, kit_id: str) -> dict[str, Any]:
    """Compare an installed local kit against its saved source path (read-only)."""
    cand_manifest, cand_files = _candidate_from_source(home, kit_id)
    return diff_against_installed(home, kit_id, cand_manifest, cand_files)


def apply_source_update(
    platform: Any,
    kit_id: str,
    *,
    approved: bool = False,
) -> dict[str, Any]:
    """Snapshot the installed version and apply an approved update from its local source."""
    home = Path(platform.config.home)
    kit_dir = _safe_kit_dir(home, kit_id)
    prev_state: dict[str, Any] = {}
    prev_manifest: dict[str, Any] = {}
    if (kit_dir / STATE_FILE).is_file():
        try:
            prev_state = json.loads((kit_dir / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_state = {}
    if (kit_dir / MANIFEST_FILE).is_file():
        try:
            prev_manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_manifest = {}
    prev_owned_names, prev_created_dir = _kit_owned_custom_tools(prev_state, kit_dir)
    had_prev_tools = bool(prev_owned_names) or any(
        isinstance(u, dict) and u.get("kind") == "tool"
        for u in (prev_manifest.get("units") or [])
    )

    cand_manifest, cand_files, tool_sources = _candidate_from_source_with_tools(home, kit_id)
    res = apply_update(home, kit_id, cand_manifest, files=cand_files, approved=approved)
    if res.get("needs_approval"):
        return res
    # Refresh any wired skill, workflow, or custom script tool side-effects from the updated bytes.
    expected_custom_tool_names: list[str] = []
    for unit in cand_manifest.get("units") or []:
        ukind = str(unit["kind"])
        rel = str(unit["path"])
        if ukind == "skill" and f"{rel}/SKILL.md" in cand_files:
            try:
                from ..skills.loader import save_skill

                raw_text = cand_files[f"{rel}/SKILL.md"].decode("utf-8", errors="replace")
                save_skill(
                    home / "skills",
                    str(unit.get("name") or cand_manifest.get("name") or kit_id),
                    str(cand_manifest.get("description") or kit_id),
                    raw_text,
                    created_by="plugin",
                )
                if hasattr(getattr(platform, "skills", None), "repopulate"):
                    platform.skills.repopulate(home)
            except Exception:  # noqa: BLE001
                pass
        elif ukind == "workflow" and rel in cand_files and getattr(platform, "engine", None) is not None:
            try:
                from ..workflows.store import WorkflowStore
                from .door import _parse_workflow_payload

                wf_name, wf_desc, wf_steps = _parse_workflow_payload(
                    cand_files[rel], str(unit.get("name") or kit_id), Path(rel).suffix.lower()
                )
                WorkflowStore(platform.engine).save(wf_name, wf_steps, description=wf_desc)
            except Exception:  # noqa: BLE001
                pass
        elif ukind == "tool" and rel in cand_files:
            try:
                tmeta = json.loads(cand_files[rel].decode("utf-8", errors="replace"))
                for t_spec in (tmeta.get("tools") or []) if isinstance(tmeta, dict) else []:
                    if isinstance(t_spec, dict) and t_spec.get("name"):
                        expected_custom_tool_names.append(str(t_spec["name"]))
            except ValueError:
                pass

    # C4-A7 (P1): Reconcile kit-owned custom-tools files even when tool_sources == []
    # (e.g. v2 dropped all tool units), check dest_script/dest_sidecar symlinks,
    # inspect reload_custom_script_tools errors, preserve pre-existing user files,
    # and restore backed-up kit files on any failure.
    if tool_sources or had_prev_tools:
        from .script_tools import (
            _sidecar_path_for,
            custom_tools_dir,
            has_link_or_junction_ancestor,
            is_link_or_junction,
            reload_custom_script_tools,
        )

        dest_dir: Path | None = None
        backup_bytes: dict[str, bytes] = {}
        written_names: set[str] = set()
        created_dir_now = False
        try:
            ct_root = custom_tools_dir(home)
            if tool_sources:
                ct_root.mkdir(parents=True, exist_ok=True)
            dest_dir = _safe_custom_tools_dir_for_kit(home, kit_id)
            dest_dir_resolved = dest_dir.resolve()
            existed_before = dest_dir.exists()
            if existed_before and dest_dir.is_dir():
                for fname in sorted(prev_owned_names):
                    existing_f = dest_dir / fname
                    if (
                        not is_link_or_junction(existing_f)
                        and existing_f.is_file()
                        and pathcase.within(existing_f.resolve(), dest_dir_resolved)
                    ):
                        backup_bytes[fname] = existing_f.read_bytes()

            written_paths: list[str] = []
            if tool_sources:
                if not existed_before:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    created_dir_now = True
                for dest_name, script_src in tool_sources:
                    if is_link_or_junction(script_src) or has_link_or_junction_ancestor(script_src):
                        raise KitLifecycleError(
                            "symlink_refused",
                            "Custom script source cannot be a symbolic link or junction.",
                        )
                    dest_script = dest_dir / dest_name
                    if is_link_or_junction(dest_script):
                        raise KitLifecycleError(
                            "symlink_refused",
                            "Custom script destination cannot be a symbolic link or junction.",
                        )
                    if not pathcase.within(dest_script.resolve(), dest_dir_resolved):
                        raise KitLifecycleError(
                            "path_traversal",
                            "Custom script destination escaped custom-tools.",
                        )
                    if dest_script.exists() and dest_name not in prev_owned_names:
                        raise KitLifecycleError(
                            "file_collision",
                            f"Custom script '{dest_name}' already exists and is not owned by '{kit_id}'.",
                        )
                    dest_script.write_bytes(script_src.read_bytes())
                    written_names.add(dest_name)
                    written_paths.append(str(dest_script))
                    sidecar_src = _sidecar_path_for(script_src)
                    if (
                        sidecar_src is not None
                        and not is_link_or_junction(sidecar_src)
                        and sidecar_src.is_file()
                    ):
                        dest_sidecar = dest_script.with_suffix(".tool.json")
                        if is_link_or_junction(dest_sidecar):
                            raise KitLifecycleError(
                                "symlink_refused",
                                "Custom script sidecar destination cannot be a symbolic link or junction.",
                            )
                        if not pathcase.within(dest_sidecar.resolve(), dest_dir_resolved):
                            raise KitLifecycleError(
                                "path_traversal",
                                "Custom script sidecar destination escaped custom-tools.",
                            )
                        if dest_sidecar.exists() and dest_sidecar.name not in prev_owned_names:
                            raise KitLifecycleError(
                                "file_collision",
                                f"Custom script sidecar '{dest_sidecar.name}' already exists and is not owned by '{kit_id}'.",
                            )
                        dest_sidecar.write_bytes(sidecar_src.read_bytes())
                        written_names.add(dest_sidecar.name)
                        written_paths.append(str(dest_sidecar))

            # Unlink ONLY obsolete files owned by this kit (never touch handwritten user scripts).
            if dest_dir.is_dir():
                for obsolete_name in sorted(prev_owned_names - written_names):
                    obsolete_f = dest_dir / obsolete_name
                    if (
                        not is_link_or_junction(obsolete_f)
                        and obsolete_f.is_file()
                        and pathcase.within(obsolete_f.resolve(), dest_dir_resolved)
                    ):
                        try:
                            obsolete_f.unlink()
                        except OSError:
                            pass
                if not tool_sources and prev_created_dir:
                    try:
                        if not any(dest_dir.iterdir()):
                            dest_dir.rmdir()
                    except OSError:
                        pass

            # Update kit state.json custom_tool side_effects to track the new kit-owned files.
            state_path = kit_dir / STATE_FILE
            if state_path.is_file():
                new_state = json.loads(state_path.read_text(encoding="utf-8"))
                other_effects = [
                    e
                    for e in (new_state.get("side_effects") or [])
                    if not (isinstance(e, dict) and e.get("kind") == "custom_tool")
                ]
                if written_paths:
                    other_effects.append(
                        {
                            "kind": "custom_tool",
                            "id": kit_id,
                            "dir": str(dest_dir),
                            "files": written_paths,
                            "created_dir": prev_created_dir if existed_before else True,
                        }
                    )
                new_state["side_effects"] = other_effects
                _write_json_atomic(state_path, new_state)

            reload_res = reload_custom_script_tools(platform)
            if tool_sources:
                kit_script_id = kit_id.replace("-", "_")
                matching_errs = [
                    e
                    for e in (reload_res.get("errors") or [])
                    if str(e.get("script_id") or "") in (kit_id, kit_script_id)
                    or (
                        e.get("path")
                        and pathcase.within(Path(str(e["path"])).resolve(), dest_dir_resolved)
                    )
                ]
                if matching_errs:
                    ref_text = "; ".join(
                        r for err in matching_errs for r in (err.get("refusals") or [])
                    )
                    raise KitLifecycleError(
                        "tool_collision",
                        ref_text or f"Could not register updated custom script tool(s) for '{kit_id}'.",
                    )
                reg = getattr(platform, "registry", None)
                if reg is not None and expected_custom_tool_names:
                    missing_reg = [
                        tname
                        for tname in expected_custom_tool_names
                        if getattr(reg.get(tname), "script_path", None) is None
                        or not pathcase.within(
                            Path(reg.get(tname).script_path).resolve(), dest_dir_resolved
                        )
                    ]
                    if missing_reg:
                        raise KitLifecycleError(
                            "tool_collision",
                            f"Could not register updated custom script tool(s): {', '.join(missing_reg)}.",
                        )
        except Exception:
            # Restore backed-up kit-owned files in custom-tools/<kit_id>/ cleanly
            # while preserving any handwritten user scripts.
            if dest_dir is not None:
                try:
                    if dest_dir.is_dir() and not is_link_or_junction(dest_dir):
                        dest_dir_res = dest_dir.resolve()
                        for added_name in written_names - set(backup_bytes):
                            cand = dest_dir / added_name
                            if (
                                not is_link_or_junction(cand)
                                and cand.is_file()
                                and pathcase.within(cand.resolve(), dest_dir_res)
                            ):
                                cand.unlink()
                    if backup_bytes:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        for fname, raw_b in backup_bytes.items():
                            dst_f = dest_dir / fname
                            if not is_link_or_junction(dst_f):
                                dst_f.write_bytes(raw_b)
                    elif created_dir_now and dest_dir.is_dir():
                        if not any(dest_dir.iterdir()):
                            dest_dir.rmdir()
                except OSError:
                    pass
            snap_id = res.get("snapshot_id")
            if snap_id:
                try:
                    rollback_version(home, kit_id, snapshot_id=str(snap_id))
                    reload_custom_script_tools(platform)
                except Exception:  # noqa: BLE001
                    pass
            raise
    return res


__all__ = [
    "apply_source_update",
    "apply_update",
    "check_source_update",
    "diff_against_installed",
    "is_muted",
    "list_previous_versions",
    "mute_update_notices",
    "rollback_version",
]
