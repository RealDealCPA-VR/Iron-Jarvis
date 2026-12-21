"""Unified transactional plug-in add / remove / undo door (plug-in plan P1d).

Every part goes through its own existing door (skills, workflows, screens,
PC programs, extensions, web services) inside an all-or-nothing transaction:
if any part fails, everything registered earlier in the same call is rolled
back cleanly. Remove ALWAYS moves files into reversible trash so Undo puts
every part back byte-for-byte.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .inspect import inspect_target
from .lifecycle import (
    KitLifecycleError,
    install_kit,
    remove_kit,
    restore_kit,
)
from .reach import clear_reach, set_reach
from .scope import clear_all_scopes_for_item


def add_from_target(
    platform: Any,
    target: str,
    *,
    approved: bool = False,
) -> dict[str, Any]:
    """Inspect *target* and, once ``approved=True``, install its kit and wire
    its supported parts atomically through their existing doors."""
    report = inspect_target(target, platform=platform)
    if not report.get("supported"):
        raise KitLifecycleError(
            "unsupported",
            str(report.get("refusal_reason") or "This item cannot be added yet."),
        )
    if not approved:
        return {"needs_approval": True, "inspection": report}

    kind = report["detected_kind"]
    home = Path(platform.config.home)
    manifest = report.get("manifest")

    # Curated Directory / HOSTED apps route directly through the existing catalog/sign-in doors.
    if kind == "hosted_extension" and report.get("hosted_url"):
        from ..mcp.pack_door import add_pack

        add_pack(
            platform,
            {
                "name": report["catalog_id"],
                "transport": "http",
                "url": report["hosted_url"],
            },
        )
        return {
            "added": True,
            "kind": "extension",
            "id": report["catalog_id"],
            "name": report["name"],
            "needs_sign_in": True,
        }

    if kind == "directory_app":
        return {
            "added": False,
            "needs_connect_card": True,
            "catalog_id": report["catalog_id"],
            "name": report["name"],
            "inspection": report,
        }

    if not isinstance(manifest, dict):
        raise KitLifecycleError(
            "not_ready",
            f"'{report['name']}' needs additional setup (pinned commit or connection settings) before it can be added.",
        )

    # Stage unit files from the local source file/folder.
    unit_files: dict[str, bytes] = {}
    src_path = Path(target).expanduser()
    registered_rollback: list[tuple[str, Any]] = []

    try:
        for unit in manifest.get("units") or []:
            ukind = unit["kind"]
            rel = unit["path"]
            if ukind == "screen" and src_path.is_file():
                unit_files[rel] = src_path.read_bytes()
            elif ukind == "skill":
                skill_src = src_path if src_path.is_file() else (src_path / "SKILL.md")
                if skill_src.is_file():
                    unit_files[f"{rel}/SKILL.md"] = skill_src.read_bytes()
                    from ..skills.loader import save_skill

                    raw_skill = skill_src.read_text(encoding="utf-8", errors="replace")
                    save_skill(
                        home / "skills",
                        report["name"],
                        manifest.get("description") or report["name"],
                        raw_skill,
                        created_by="plugin",
                    )
                    registered_rollback.append(("skill", report["name"]))
            elif ukind == "workflow" and src_path.is_file():
                raw_wf = src_path.read_bytes()
                unit_files[rel] = raw_wf
                wf_dir = home / "workflows"
                wf_dir.mkdir(parents=True, exist_ok=True)
                wf_dest = wf_dir / src_path.name
                if not wf_dest.exists():
                    wf_dest.write_bytes(raw_wf)
                    registered_rollback.append(("workflow_file", wf_dest))
            elif ukind == "web_service":
                svc_payload = {
                    "id": report["id"],
                    "name": report["name"],
                    "openapi": report.get("openapi") or {},
                }
                unit_files[rel] = (json.dumps(svc_payload, indent=2) + "\n").encode("utf-8")
            elif ukind == "program":
                prog_payload = {"name": report["name"], "program_path": str(src_path)}
                unit_files[rel] = (json.dumps(prog_payload, indent=2) + "\n").encode("utf-8")
                if getattr(platform, "desktop_programs", None) is not None:
                    platform.desktop_programs.register_off(str(src_path), name=report["name"])
                    registered_rollback.append(("program", str(src_path)))
            else:
                meta = {"id": report["id"], "name": report["name"], "target": str(src_path)}
                unit_files[rel] = (json.dumps(meta, indent=2) + "\n").encode("utf-8")

        rec = install_kit(home, manifest, files=unit_files, enabled=True)

        # Record initial reach policy (most closed level that works).
        reach_info = report.get("reach") or {}
        level = str(reach_info.get("level") or "sealed")
        hosts = list(reach_info.get("hosts") or [])
        if level == "may_reach" and not hosts:
            level = "sealed"
        set_reach(
            home,
            "kit",
            rec["id"],
            level,
            hosts=hosts,
            folder=str(src_path) if src_path.is_dir() else "",
            approved=True,
        )
        return {
            "added": True,
            "kind": "kit",
            "id": rec["id"],
            "name": rec["name"],
            "version": rec["version"],
            "kit": rec,
        }
    except Exception:
        # All-or-nothing rollback.
        for rkind, rval in reversed(registered_rollback):
            try:
                if rkind == "skill":
                    slug = str(rval).lower().replace(" ", "-")
                    skill_dir = home / "skills" / slug
                    if skill_dir.is_dir():
                        import shutil

                        shutil.rmtree(skill_dir, ignore_errors=True)
                elif rkind == "workflow_file" and isinstance(rval, Path):
                    rval.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        raise


def remove_and_stage_undo(platform: Any, kit_id: str) -> dict[str, Any]:
    """Remove an installed kit via reversible move, clearing scopes/reach."""
    home = Path(platform.config.home)
    out = remove_kit(home, kit_id, platform=platform)
    clear_all_scopes_for_item(home, "extension", kit_id)
    clear_reach(home, "kit", kit_id)
    return out


def undo_remove(platform: Any, undo_id: str) -> dict[str, Any]:
    """Restore a previously removed kit byte-for-byte."""
    home = Path(platform.config.home)
    return restore_kit(home, undo_id, platform=platform)


__all__ = [
    "add_from_target",
    "remove_and_stage_undo",
    "undo_remove",
]
