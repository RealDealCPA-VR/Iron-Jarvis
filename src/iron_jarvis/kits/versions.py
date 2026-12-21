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
    _safe_kit_dir,
    install_kit,
)

VERSIONS_DIR = ".versions"
PREFS_FILE = "version_prefs.json"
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
        # Clean old files in kit_dir before installing updated files so removed files don't linger.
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
    """Put back the exact previous version byte-for-byte."""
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
        if kit_dir.exists():
            shutil.rmtree(kit_dir)
        shutil.copytree(chosen, kit_dir)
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


def _candidate_from_source(home: Path | str, kit_id: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Re-inspect an installed kit's recorded local ``source_path`` read-only
    and build the candidate manifest + unit files."""
    from .inspect import inspect_target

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
    cand_files: dict[str, bytes] = {}
    for unit in cand_manifest.get("units") or []:
        ukind = str(unit["kind"])
        rel = str(unit["path"])
        if ukind == "screen":
            p = (bundle_root / Path(*rel.split("/"))) if kind == "kit_manifest" else src_path
            if p.is_file():
                cand_files[rel] = p.read_bytes()
        elif ukind == "skill":
            p = (bundle_root / Path(*rel.split("/")) / "SKILL.md") if kind == "kit_manifest" else (src_path if src_path.is_file() else src_path / "SKILL.md")
            if p.is_file():
                cand_files[f"{rel}/SKILL.md"] = p.read_bytes()
        elif ukind == "workflow":
            p = (bundle_root / Path(*rel.split("/"))) if kind == "kit_manifest" else src_path
            if p.is_file():
                cand_files[rel] = p.read_bytes()
        else:
            existing = kit_dir / Path(*rel.split("/"))
            if existing.is_file():
                cand_files[rel] = existing.read_bytes()

    # If file contents changed while version stayed the same (e.g., an updated saved HTML file),
    # bump the patch version so the update diff and rollback snapshot carry distinct versions.
    cur_hashes = _file_hashes(kit_dir)
    files_changed = any(
        hashlib.sha256(raw).hexdigest() != cur_hashes.get(rel)
        for rel, raw in cand_files.items()
    )
    if files_changed and str(cand_manifest.get("version") or "") == str(cur_manifest.get("version") or ""):
        cand_manifest["version"] = _bump_patch(str(cur_manifest.get("version") or "1.0.0"))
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
    cand_manifest, cand_files = _candidate_from_source(home, kit_id)
    res = apply_update(home, kit_id, cand_manifest, files=cand_files, approved=approved)
    if res.get("needs_approval"):
        return res
    # Refresh any wired skill or workflow side-effects from the updated unit bytes.
    for unit in cand_manifest.get("units") or []:
        ukind = str(unit["kind"])
        rel = str(unit["path"])
        if ukind == "skill" and f"{rel}/SKILL.md" in cand_files:
            try:
                from ..skills.loader import save_skill

                raw_text = cand_files[f"{rel}/SKILL.md"].decode("utf-8", errors="replace")
                save_skill(
                    home / "skills",
                    str(cand_manifest.get("name") or kit_id),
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
