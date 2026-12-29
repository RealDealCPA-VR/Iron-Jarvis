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


def _is_link_or_junction_entry(path: Path) -> bool:
    """True when *path* is a symlink or Windows NTFS junction (fail-closed on OSError)."""
    from .script_tools import is_link_or_junction

    if is_link_or_junction(path):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    return False


def _assert_no_links_in_tree(root: Path, *, label: str) -> None:
    """C19-A8: Refuse any symbolic link or Windows NTFS directory junction at
    or under *root* before ``shutil.copytree`` can dereference it."""
    if _is_link_or_junction_entry(root):
        raise KitLifecycleError(
            "symlink_refused",
            f"{label} cannot be a symbolic link or junction.",
        )
    if not root.is_dir():
        return
    for walk_root, walk_dirs, walk_files in os.walk(root, followlinks=False):
        wr = Path(walk_root)
        for entry_name in (*walk_dirs, *walk_files):
            entry = wr / entry_name
            if _is_link_or_junction_entry(entry):
                rel = entry.relative_to(root).as_posix()
                raise KitLifecycleError(
                    "symlink_refused",
                    f"{label} contains a symbolic link or junction ('{rel}').",
                )


def _file_hashes(directory: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not directory.is_dir() or _is_link_or_junction_entry(directory):
        return hashes
    entries: list[tuple[str, Path]] = []
    for walk_root, walk_dirs, walk_files in os.walk(directory, followlinks=False):
        wr = Path(walk_root)
        walk_dirs[:] = sorted(
            d for d in walk_dirs if not _is_link_or_junction_entry(wr / d)
        )
        for fname in sorted(walk_files):
            if fname == STATE_FILE:
                continue
            fp = wr / fname
            if _is_link_or_junction_entry(fp):
                continue
            if fp.is_file():
                entries.append((fp.relative_to(directory).as_posix(), fp))
    for rel, p in sorted(entries, key=lambda item: item[0]):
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


def _prevalidate_custom_tools_snapshot(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    current_owned: set[str] | None = None,
) -> None:
    """Pre-validate custom-tool restore destinations BEFORE mutating ``kit_dir``
    or any files so a planted symlink/junction aborts rollback cleanly."""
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
    ct_dir_res = ct_dir.resolve()
    for fname in sorted(snap_owned | set(current_owned or ())):
        dst_f = ct_dir / fname
        if is_link_or_junction(dst_f):
            raise KitLifecycleError(
                "symlink_refused",
                "Custom script destination cannot be a symbolic link or junction.",
            )
        try:
            dst_res = dst_f.resolve()
        except OSError as exc:
            raise KitLifecycleError(
                "path_traversal",
                "Custom script tool destination could not be verified.",
            ) from exc
        if not pathcase.within(dst_res, ct_dir_res):
            raise KitLifecycleError(
                "path_traversal",
                "Custom script tool destination escaped custom-tools.",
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


def _kit_owned_skill_slugs(
    kit_state: dict[str, Any] | None,
    kit_manifest: dict[str, Any] | None = None,
    kit_id: str = "",
) -> list[str]:
    """Collect skill folder slugs owned by this kit from ``side_effects`` and
    manifest ``units``."""
    from ..skills.loader import slugify

    slugs: list[str] = []
    seen: set[str] = set()
    for eff in (kit_state or {}).get("side_effects") or []:
        if not isinstance(eff, dict) or eff.get("kind") != "skill":
            continue
        raw = str(eff.get("slug") or "").strip()
        if raw.lower() == "skills":
            raw = ""
        if not raw and eff.get("dir"):
            cand_name = Path(str(eff["dir"])).name
            if cand_name.lower() != "skills":
                raw = cand_name
        if not raw and eff.get("name"):
            raw = slugify(str(eff["name"]))
        if raw and raw not in seen:
            seen.add(raw)
            slugs.append(raw)
    manifest = kit_manifest or {}
    for unit in manifest.get("units") or []:
        if not isinstance(unit, dict) or unit.get("kind") != "skill":
            continue
        raw = slugify(str(unit.get("name") or manifest.get("name") or kit_id))
        if raw and raw not in seen:
            seen.add(raw)
            slugs.append(raw)
    return slugs


def _kit_owned_workflow_names(
    kit_state: dict[str, Any] | None,
    kit_manifest: dict[str, Any] | None = None,
    kit_dir: Path | None = None,
    kit_id: str = "",
) -> list[str]:
    """Collect SQLite ``WorkflowStore`` names owned by this kit from
    ``side_effects`` and manifest ``units``."""
    names: list[str] = []
    seen: set[str] = set()
    for eff in (kit_state or {}).get("side_effects") or []:
        if not isinstance(eff, dict) or eff.get("kind") != "workflow":
            continue
        wname = str(eff.get("name") or "").strip()
        if wname and wname not in seen:
            seen.add(wname)
            names.append(wname)
    manifest = kit_manifest or {}
    for unit in manifest.get("units") or []:
        if not isinstance(unit, dict) or unit.get("kind") != "workflow":
            continue
        rel = str(unit.get("path") or "").strip()
        fallback = str(unit.get("name") or kit_id).strip()
        parsed_name = ""
        if kit_dir is not None and rel:
            wf_file = kit_dir / Path(*rel.split("/"))
            if wf_file.is_file():
                try:
                    from .door import _parse_workflow_payload

                    parsed_name, _d, _s = _parse_workflow_payload(
                        wf_file.read_bytes(), fallback, wf_file.suffix.lower()
                    )
                except Exception:  # noqa: BLE001
                    parsed_name = ""
        wname = (parsed_name or fallback).strip()
        if wname and wname not in seen:
            seen.add(wname)
            names.append(wname)
    return names


def _validate_skill_restore_target(home: Path | str, slug: str) -> Path:
    """Validate a skill restore/removal destination strictly inside
    ``<home>/skills/<slug>``, raising ``KitLifecycleError`` on traversal or a
    planted symlink/NTFS junction."""
    from .script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    clean = str(slug or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or ":" in clean
        or is_unsafe_path_spelling(clean)
    ):
        raise KitLifecycleError(
            "path_traversal",
            "Skill restore destination escaped skills directory.",
        )
    skills_dir = Path(home) / "skills"
    if is_link_or_junction(skills_dir) or has_link_or_junction_ancestor(
        skills_dir, stop_at=Path(home)
    ):
        raise KitLifecycleError(
            "symlink_refused",
            "Skill restore destination cannot be a symbolic link or junction.",
        )
    skills_root = skills_dir.resolve()
    cand = skills_dir / clean
    if is_link_or_junction(cand) or has_link_or_junction_ancestor(cand, stop_at=Path(home)):
        raise KitLifecycleError(
            "symlink_refused",
            "Skill restore destination cannot be a symbolic link or junction.",
        )
    try:
        cand_res = cand.resolve()
    except OSError as exc:
        raise KitLifecycleError(
            "path_traversal",
            "Skill restore destination could not be verified.",
        ) from exc
    if cand_res == skills_root or not pathcase.within(cand_res, skills_root):
        raise KitLifecycleError(
            "path_traversal",
            "Skill restore destination escaped skills directory.",
        )
    return cand


def _safe_skill_dir_for_slug(home: Path | str, slug: str) -> Path | None:
    try:
        return _validate_skill_restore_target(home, slug)
    except KitLifecycleError:
        return None


def _snapshot_skills_and_workflows(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    kit_state: dict[str, Any] | None = None,
    kit_manifest: dict[str, Any] | None = None,
    kit_dir: Path | None = None,
    engine: Any = None,
    extra_skill_slugs: list[str] | tuple[str, ...] = (),
    extra_workflow_names: list[str] | tuple[str, ...] = (),
) -> None:
    """C5-A10 (P1): Snapshot the kit's installed skill dirs and SQLite workflow
    rows into ``snap_dir/.ij-snapshot-sidecar`` so ``rollback_version`` (and
    failed-update auto-rollback) restores v1 skills and workflows cleanly."""
    from .script_tools import is_link_or_junction

    sidecar = snap_dir / _SNAP_SIDECAR_DIR
    sidecar.mkdir(parents=True, exist_ok=True)

    # 1. Skills snapshot
    skill_slugs = list(
        dict.fromkeys(
            [
                *_kit_owned_skill_slugs(kit_state, kit_manifest, kit_id),
                *(str(s).strip() for s in extra_skill_slugs if str(s).strip()),
            ]
        )
    )
    skill_records: list[dict[str, Any]] = []
    snap_skills_root = sidecar / "skills"
    for slug in skill_slugs:
        sdir = _safe_skill_dir_for_slug(home, slug)
        if sdir is None:
            continue
        if sdir.is_dir() and not is_link_or_junction(sdir):
            dst = snap_skills_root / slug
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(
                sdir,
                dst,
                symlinks=False,
                ignore=lambda src_d, names: [
                    n for n in names if is_link_or_junction(Path(src_d) / n)
                ],
            )
            skill_records.append({"slug": slug, "existed": True})
        else:
            skill_records.append({"slug": slug, "existed": False})
    (sidecar / "skills_meta.json").write_text(
        json.dumps({"skills": skill_records}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 2. Workflows snapshot
    wf_names = list(
        dict.fromkeys(
            [
                *_kit_owned_workflow_names(kit_state, kit_manifest, kit_dir, kit_id),
                *(str(n).strip() for n in extra_workflow_names if str(n).strip()),
            ]
        )
    )
    wf_records: list[dict[str, Any]] = []
    if engine is not None and wf_names:
        try:
            from ..workflows.store import WorkflowStore

            store = WorkflowStore(engine)
            for wname in wf_names:
                rec = store.get(wname)
                if rec is None:
                    wf_records.append({"name": wname, "existed": False})
                else:
                    try:
                        steps = json.loads(rec.steps_json or "[]")
                    except ValueError:
                        steps = []
                    wf_records.append(
                        {
                            "name": rec.name,
                            "existed": True,
                            "description": str(rec.description or ""),
                            "steps": steps if isinstance(steps, list) else [],
                            "local_only": bool(getattr(rec, "local_only", False)),
                            "folder": str(getattr(rec, "folder", "") or ""),
                            "project_id": store.get_project_id(rec.name),
                        }
                    )
        except Exception:  # noqa: BLE001
            pass
    (sidecar / "workflows_meta.json").write_text(
        json.dumps({"workflows": wf_records}, indent=2) + "\n",
        encoding="utf-8",
    )


def _prevalidate_skills_snapshot(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    current_state: dict[str, Any] | None = None,
    current_manifest: dict[str, Any] | None = None,
) -> None:
    """Pre-validate every skill target that ``rollback_version`` would delete
    or restore BEFORE mutating ``kit_dir``, skills, or workflows."""
    sidecar = snap_dir / _SNAP_SIDECAR_DIR
    skills_meta_file = sidecar / "skills_meta.json"
    if not skills_meta_file.is_file():
        return
    try:
        smeta = json.loads(skills_meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    slugs: set[str] = set(_kit_owned_skill_slugs(current_state, current_manifest, kit_id))
    for entry in (smeta.get("skills") or []) if isinstance(smeta, dict) else []:
        if isinstance(entry, dict) and entry.get("slug"):
            slugs.add(str(entry["slug"]))
    for slug in sorted(slugs):
        _validate_skill_restore_target(home, slug)


def _restore_skills_and_workflows_snapshot(
    home: Path | str,
    kit_id: str,
    snap_dir: Path,
    *,
    current_state: dict[str, Any] | None = None,
    current_manifest: dict[str, Any] | None = None,
    current_kit_dir: Path | None = None,
    platform: Any = None,
    engine: Any = None,
) -> None:
    """C5-A10 (P1): Restore snapshotted skill dirs and SQLite workflow rows
    and reload the live skill registry."""
    from .script_tools import is_link_or_junction

    sidecar = snap_dir / _SNAP_SIDECAR_DIR

    # 1. Restore skills
    skills_meta_file = sidecar / "skills_meta.json"
    if skills_meta_file.is_file():
        try:
            smeta = json.loads(skills_meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            smeta = {}
        snap_skills_root = sidecar / "skills"
        snap_slugs: dict[str, bool] = {}
        for entry in (smeta.get("skills") or []) if isinstance(smeta, dict) else []:
            if isinstance(entry, dict) and entry.get("slug"):
                snap_slugs[str(entry["slug"])] = bool(entry.get("existed", False))
        # Pre-validate all targets before touching any skill directory.
        cur_slugs = set(_kit_owned_skill_slugs(current_state, current_manifest, kit_id))
        validated_targets: dict[str, Path] = {}
        for slug in sorted(cur_slugs | set(snap_slugs)):
            validated_targets[slug] = _validate_skill_restore_target(home, slug)
        # Remove any skill slugs that v2 introduced and that did not exist in v1.
        for slug in sorted(cur_slugs | {k for k, v in snap_slugs.items() if not v}):
            if snap_slugs.get(slug, False):
                continue
            target = validated_targets[slug]
            if target.is_dir() and not is_link_or_junction(target):
                shutil.rmtree(target, ignore_errors=True)
        # Restore snapshotted v1 skill directories byte-for-byte.
        for slug, existed in snap_slugs.items():
            if not existed:
                continue
            src = snap_skills_root / slug
            if not src.is_dir():
                continue
            target = validated_targets[slug]
            if target.exists():
                if is_link_or_junction(target):
                    raise KitLifecycleError(
                        "symlink_refused",
                        "Skill restore destination cannot be a symbolic link or junction.",
                    )
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(
                src,
                target,
                symlinks=False,
                ignore=lambda src_d, names: [
                    n for n in names if is_link_or_junction(Path(src_d) / n)
                ],
            )
        if platform is not None and hasattr(getattr(platform, "skills", None), "repopulate"):
            try:
                platform.skills.repopulate(Path(home))
            except Exception:  # noqa: BLE001
                pass

    # 2. Restore workflows
    eff_engine = engine if engine is not None else getattr(platform, "engine", None)
    wf_meta_file = sidecar / "workflows_meta.json"
    if eff_engine is not None and wf_meta_file.is_file():
        try:
            wmeta = json.loads(wf_meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            wmeta = {}
        try:
            from ..workflows.store import WorkflowStore

            store = WorkflowStore(eff_engine)
            snap_wfs: dict[str, dict[str, Any]] = {}
            for entry in (wmeta.get("workflows") or []) if isinstance(wmeta, dict) else []:
                if isinstance(entry, dict) and entry.get("name"):
                    snap_wfs[str(entry["name"])] = entry
            cur_wfs = set(
                _kit_owned_workflow_names(current_state, current_manifest, current_kit_dir, kit_id)
            )
            for wname in sorted(cur_wfs):
                entry = snap_wfs.get(wname)
                if entry is None or not entry.get("existed", False):
                    store.remove(wname)
            for wname, entry in snap_wfs.items():
                if entry.get("existed", False):
                    save_kw: dict[str, Any] = {
                        "description": str(entry.get("description") or ""),
                    }
                    if "local_only" in entry:
                        save_kw["local_only"] = bool(entry.get("local_only"))
                    if "folder" in entry:
                        save_kw["folder"] = str(entry.get("folder") or "")
                    if "project_id" in entry:
                        pid = entry.get("project_id")
                        save_kw["project_id"] = str(pid) if pid else ""
                    store.save(
                        wname,
                        list(entry.get("steps") or []),
                        **save_kw,
                    )
                else:
                    store.remove(wname)
        except Exception:  # noqa: BLE001
            pass


def apply_update(
    home: Path | str,
    kit_id: str,
    new_manifest: dict[str, Any],
    *,
    files: dict[str, bytes] | None = None,
    approved: bool = False,
    engine: Any = None,
    extra_skill_slugs: list[str] | tuple[str, ...] = (),
    extra_workflow_names: list[str] | tuple[str, ...] = (),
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
        _assert_no_links_in_tree(kit_dir, label=f"Installed kit '{kit_id}'")
        snap_root = _versions_root(home) / kit_id
        snap_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        snap_dir = snap_root / f"{prev_ver}__{stamp}"
        shutil.copytree(kit_dir, snap_dir)
        _snapshot_custom_tools(home, kit_id, snap_dir, kit_state=cur_state, kit_dir=kit_dir)
        _snapshot_skills_and_workflows(
            home,
            kit_id,
            snap_dir,
            kit_state=cur_state,
            kit_manifest=cur_manifest,
            kit_dir=kit_dir,
            engine=engine,
            extra_skill_slugs=extra_skill_slugs,
            extra_workflow_names=extra_workflow_names,
        )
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
            if _is_link_or_junction_entry(kit_dir):
                raise KitLifecycleError(
                    "symlink_refused",
                    f"Installed kit '{kit_id}' cannot be a symbolic link or junction.",
                )
            _assert_no_links_in_tree(snap_dir, label=f"Version snapshot '{snap_dir.name}'")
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
    platform: Any = None,
    engine: Any = None,
) -> dict[str, Any]:
    """Put back the exact previous version byte-for-byte (including custom-tools,
    skills, and workflows, C5-A10)."""
    kit_dir = _safe_kit_dir(home, kit_id)
    snap_root = (_versions_root(home) / kit_id).resolve()
    if not snap_root.is_dir():
        raise KitLifecycleError("no_previous_version", f"No previous version is kept for '{kit_id}'.")

    if snapshot_id:
        if "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
            raise KitLifecycleError("invalid_snapshot", "Invalid version snapshot identifier.")
        chosen_raw = snap_root / snapshot_id
        if _is_link_or_junction_entry(chosen_raw):
            raise KitLifecycleError(
                "symlink_refused",
                f"Version snapshot '{snapshot_id}' cannot be a symbolic link or junction.",
            )
        chosen = chosen_raw.resolve()
        if not pathcase.within(chosen, snap_root) or not chosen.is_dir():
            raise KitLifecycleError("not_found", f"Version snapshot '{snapshot_id}' was not found.")
    else:
        candidates = sorted((p for p in snap_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
        if not candidates:
            raise KitLifecycleError("no_previous_version", f"No previous version is kept for '{kit_id}'.")
        chosen = candidates[0]

    with _LOCK:
        # C19-A8: Refuse symlinks/junctions in the snapshot or target kit_dir
        # BEFORE mutating kit_dir, skills, workflows, or custom tools.
        _assert_no_links_in_tree(chosen, label=f"Version snapshot '{chosen.name}'")
        if _is_link_or_junction_entry(kit_dir):
            raise KitLifecycleError(
                "symlink_refused",
                f"Installed kit '{kit_id}' cannot be a symbolic link or junction.",
            )
        cur_state: dict[str, Any] = {}
        cur_manifest: dict[str, Any] = {}
        if (kit_dir / STATE_FILE).is_file():
            try:
                cur_state = json.loads((kit_dir / STATE_FILE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur_state = {}
        if (kit_dir / MANIFEST_FILE).is_file():
            try:
                cur_manifest = json.loads((kit_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur_manifest = {}
        cur_owned, cur_created_dir = _kit_owned_custom_tools(cur_state, kit_dir)
        # Pre-validate ALL skill and custom-tool restore destinations BEFORE
        # mutating kit_dir, skills, workflows, or custom-tools so a planted
        # symlink/junction never leaves a half-rolled-back kit.
        _prevalidate_skills_snapshot(
            home,
            kit_id,
            chosen,
            current_state=cur_state,
            current_manifest=cur_manifest,
        )
        _prevalidate_custom_tools_snapshot(
            home,
            kit_id,
            chosen,
            current_owned=cur_owned,
        )
        _restore_skills_and_workflows_snapshot(
            home,
            kit_id,
            chosen,
            current_state=cur_state,
            current_manifest=cur_manifest,
            current_kit_dir=kit_dir,
            platform=platform,
            engine=engine,
        )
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


def _check_local_source_path(src_raw: str, kit_id: str) -> Path:
    """C15-A1: Validate local ``source_path`` spelling and walk top-down for
    symlinks/junctions BEFORE calling ``Path.exists()`` or ``inspect_target``."""
    from .script_tools import (
        _POSIX_OS_SYMLINK_DIRS,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    why = is_unsafe_path_spelling(src_raw)
    if why:
        raise KitLifecycleError("unsafe_path", why)
    src_path = Path(src_raw)
    abs_path = Path(os.path.abspath(str(src_path)))
    parts = abs_path.parts
    if parts:
        cur = Path(parts[0])
        for part in parts[1:]:
            cur = cur / part
            if os.name != "nt" and str(cur) in _POSIX_OS_SYMLINK_DIRS:
                continue
            if is_link_or_junction(cur):
                raise KitLifecycleError(
                    "symlink_refused",
                    f"Original source for '{kit_id}' cannot be or traverse a symbolic link or junction.",
                )
    return src_path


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
    src_path = _check_local_source_path(src_raw, kit_id)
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
    prev_skill_slugs = _kit_owned_skill_slugs(prev_state, prev_manifest, kit_id)
    prev_wf_names = _kit_owned_workflow_names(prev_state, prev_manifest, kit_dir, kit_id)
    had_prev_tools = bool(prev_owned_names) or any(
        isinstance(u, dict) and u.get("kind") == "tool"
        for u in (prev_manifest.get("units") or [])
    )

    cand_manifest, cand_files, tool_sources = _candidate_from_source_with_tools(home, kit_id)

    # C5-A10 (P1): Pre-compute candidate skill slugs & workflow names so the
    # snapshot records their pre-update state (including newly added v2 names
    # as existed=False so rollback removes them cleanly).
    cand_skill_slugs: list[str] = []
    cand_workflow_names: list[str] = []
    try:
        from ..skills.loader import slugify as _slugify

        for unit in cand_manifest.get("units") or []:
            if not isinstance(unit, dict):
                continue
            ukind = str(unit.get("kind") or "")
            rel = str(unit.get("path") or "")
            if ukind == "skill":
                s = _slugify(str(unit.get("name") or cand_manifest.get("name") or kit_id))
                if s and s not in cand_skill_slugs:
                    cand_skill_slugs.append(s)
            elif ukind == "workflow" and rel in cand_files:
                try:
                    from .door import _parse_workflow_payload

                    wn, _wd, _ws = _parse_workflow_payload(
                        cand_files[rel], str(unit.get("name") or kit_id), Path(rel).suffix.lower()
                    )
                    if wn and wn not in cand_workflow_names:
                        cand_workflow_names.append(wn)
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass

    if not approved:
        return {
            "needs_approval": True,
            "diff": diff_against_installed(home, kit_id, cand_manifest, cand_files),
        }

    # C15-A1 (P0): Pre-validate every candidate skill and workflow BEFORE
    # mutating any disk/DB state (parse frontmatter cleanly so SKILL.md is never
    # double-wrapped, enforce strict prompt-injection scan, validate workflow
    # steps via workflows.checks.step_problem, and refuse hijacking pre-existing
    # skills or workflows not already owned by this kit).
    from ..core.promptguard import scan_context
    from ..skills.loader import SKILL_FILE, _parse_frontmatter, slugify as _skill_slugify

    prev_skill_slug_set = set(prev_skill_slugs)
    prev_wf_name_set = set(prev_wf_names)
    prepared_skills: dict[str, tuple[str, str, str, str]] = {}
    prepared_workflows: dict[str, tuple[str, str, list[dict[str, Any]]]] = {}
    for unit in cand_manifest.get("units") or []:
        if not isinstance(unit, dict):
            continue
        ukind = str(unit.get("kind") or "")
        rel = str(unit.get("path") or "")
        if ukind == "skill" and f"{rel}/SKILL.md" in cand_files:
            raw_text = cand_files[f"{rel}/SKILL.md"].decode("utf-8", errors="replace")
            fm_meta, fm_body = _parse_frontmatter(raw_text)
            sname = str(unit.get("name") or cand_manifest.get("name") or kit_id).strip()
            sdesc = str(fm_meta.get("description") or cand_manifest.get("description") or kit_id).strip()
            sbody = fm_body.strip()
            if not sbody:
                raise KitLifecycleError("invalid_skill", f"Skill '{sname}' has no instructions.")
            slug = _skill_slugify(sname)
            target_dir = _validate_skill_restore_target(home, slug)
            if slug not in prev_skill_slug_set and (target_dir / SKILL_FILE).exists():
                raise KitLifecycleError(
                    "skill_collision",
                    f"A skill named '{sname}' already exists in your skills folder, "
                    "so this update did not overwrite it.",
                )
            for field_label, field_val in (("name", sname), ("description", sdesc), ("instructions", sbody)):
                try:
                    scan_res = scan_context(
                        field_val,
                        source=f"kit skill {field_label}",
                        cap=None,
                        strict=True,
                    )
                except Exception as exc:  # noqa: BLE001 — fail closed on scanner error
                    raise KitLifecycleError(
                        "prompt_injection",
                        f"Skill '{sname}' could not be scanned safely ({type(exc).__name__}).",
                    ) from exc
                if scan_res.blocked:
                    raise KitLifecycleError(
                        "prompt_injection",
                        f"Skill '{sname}' holds text that tries to override Iron Jarvis's rules and was refused.",
                    )
            prepared_skills[rel] = (sname, sdesc, sbody, slug)
        elif ukind == "workflow" and rel in cand_files:
            from ..workflows.checks import step_problem
            from .door import _parse_workflow_payload

            wf_name, wf_desc, wf_steps = _parse_workflow_payload(
                cand_files[rel], str(unit.get("name") or kit_id), Path(rel).suffix.lower()
            )
            wf_prob = step_problem(wf_steps, platform)
            if wf_prob:
                raise KitLifecycleError(
                    "invalid_workflow",
                    f"Workflow '{wf_name}' has an invalid step: {wf_prob}",
                )
            if getattr(platform, "engine", None) is not None and wf_name not in prev_wf_name_set:
                from ..workflows.store import WorkflowStore

                if WorkflowStore(platform.engine).get(wf_name) is not None:
                    raise KitLifecycleError(
                        "workflow_collision",
                        f"A workflow named '{wf_name}' already exists, so this update did not overwrite it.",
                    )
            prepared_workflows[rel] = (wf_name, wf_desc, wf_steps)

    res = apply_update(
        home,
        kit_id,
        cand_manifest,
        files=cand_files,
        approved=approved,
        engine=getattr(platform, "engine", None),
        extra_skill_slugs=cand_skill_slugs,
        extra_workflow_names=cand_workflow_names,
    )
    if res.get("needs_approval"):
        return res
    # Refresh and reconcile wired skill & workflow side-effects from the updated
    # bytes (C6-A9): delete dropped/renamed kit-owned skills and workflows,
    # update state.json even when v2 drops all of them, and rollback + re-raise
    # on any error instead of silently swallowing exceptions.
    expected_custom_tool_names: list[str] = []
    new_skill_effects: list[dict[str, Any]] = []
    new_wf_effects: list[dict[str, Any]] = []
    try:
        from .script_tools import is_link_or_junction

        skills_changed = False
        for unit in cand_manifest.get("units") or []:
            ukind = str(unit["kind"])
            rel = str(unit["path"])
            if ukind == "skill" and rel in prepared_skills:
                from ..skills.loader import save_skill

                sname, sdesc, sbody, slug = prepared_skills[rel]
                _validate_skill_restore_target(home, slug)
                saved_p = save_skill(
                    home / "skills",
                    sname,
                    sdesc,
                    sbody,
                    created_by="plugin",
                )
                saved_dir = saved_p.parent if saved_p.is_file() else saved_p
                new_skill_effects.append(
                    {
                        "kind": "skill",
                        "name": sname,
                        "dir": str(saved_dir),
                        "slug": saved_dir.name,
                    }
                )
                skills_changed = True
            elif ukind == "workflow" and rel in prepared_workflows and getattr(platform, "engine", None) is not None:
                from ..workflows.store import WorkflowStore

                wf_name, wf_desc, wf_steps = prepared_workflows[rel]
                WorkflowStore(platform.engine).save(wf_name, wf_steps, description=wf_desc)
                new_wf_effects.append(
                    {
                        "kind": "workflow",
                        "name": wf_name,
                        "description": wf_desc,
                        "steps": wf_steps,
                    }
                )
            elif ukind == "tool" and rel in cand_files:
                try:
                    tmeta = json.loads(cand_files[rel].decode("utf-8", errors="replace"))
                    for t_spec in (tmeta.get("tools") or []) if isinstance(tmeta, dict) else []:
                        if isinstance(t_spec, dict) and t_spec.get("name"):
                            expected_custom_tool_names.append(str(t_spec["name"]))
                except ValueError:
                    pass

        # Remove dropped or renamed kit-owned skills cleanly.
        new_skill_slugs = {str(e["slug"]) for e in new_skill_effects if e.get("slug")}
        for old_slug in prev_skill_slugs:
            if old_slug in new_skill_slugs:
                continue
            target_dir = _validate_skill_restore_target(home, old_slug)
            if target_dir.is_dir() and not is_link_or_junction(target_dir):
                shutil.rmtree(target_dir)
                skills_changed = True
        if skills_changed and hasattr(getattr(platform, "skills", None), "repopulate"):
            platform.skills.repopulate(home)

        # Remove dropped or renamed kit-owned workflows cleanly.
        if getattr(platform, "engine", None) is not None and prev_wf_names:
            from ..workflows.store import WorkflowStore

            new_wf_names = {str(e["name"]) for e in new_wf_effects if e.get("name")}
            wf_store = WorkflowStore(platform.engine)
            for old_wf in prev_wf_names:
                if old_wf not in new_wf_names:
                    wf_store.remove(old_wf)

        # Persist reconciled skill/workflow side_effects into state.json (including
        # when v2 drops all prior skills or workflows so uninstall/rollback stay exact).
        state_path_sw = kit_dir / STATE_FILE
        had_sw_before = bool(prev_skill_slugs or prev_wf_names)
        if (new_skill_effects or new_wf_effects or had_sw_before) and state_path_sw.is_file():
            cur_st_sw = json.loads(state_path_sw.read_text(encoding="utf-8"))
            kept_effs = [
                e
                for e in (cur_st_sw.get("side_effects") or [])
                if not (
                    isinstance(e, dict)
                    and e.get("kind") in ("skill", "workflow")
                )
            ]
            kept_effs.extend(new_skill_effects)
            kept_effs.extend(new_wf_effects)
            cur_st_sw["side_effects"] = kept_effs
            _write_json_atomic(state_path_sw, cur_st_sw)
    except Exception:
        snap_id = res.get("snapshot_id")
        if snap_id:
            try:
                rollback_version(home, kit_id, snapshot_id=str(snap_id), platform=platform)
            except Exception:  # noqa: BLE001
                pass
        raise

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
                    rollback_version(home, kit_id, snapshot_id=str(snap_id), platform=platform)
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
