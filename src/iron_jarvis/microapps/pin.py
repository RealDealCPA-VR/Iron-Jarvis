"""Pin a chat micro-app as a reusable, contract-valid Iron Jarvis Plug-in kit.

Builds a strictly validated ``plugin.json`` (verified with
``kits.contract.validate_manifest`` -> 0 refusals) plus its sealed saved HTML
screen, installs it transactionally through ``kits.door.add_from_target``
(fully reversible via ``kits.door.remove_and_stage_undo`` / ``undo_remove``),
applies project scope via ``kits.scope`` when ``scope == "project"``, and
records ``pinned_kit_id`` on the backing ``MicroAppRecord``.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from ..kits.contract import (
    CONTRACT,
    DESCRIPTION_MAX,
    NAME_MAX,
    RESERVED_SEGMENTS,
    _ID_RX,
    validate_manifest,
)
from ..kits.door import add_from_target
from ..kits.lifecycle import get_installed_kit
from ..kits.reach import set_reach
from ..kits.scope import set_project_scope
from .sdk import build_sealed_srcdoc
from .store import MicroAppError, get_microapp, set_pinned_kit_id


def _build_kit_id(title: str, microapp_id: str, *, suffix: str = "") -> str:
    """Construct a contract-valid kit id matching ``contract.ID_PATTERN``."""
    slug = re.sub(r"[^a-z0-9-]+", "-", str(title or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    tail = re.sub(r"[^a-z0-9]+", "", str(microapp_id or "").lower())[-6:] or "view01"
    extra = f"-{suffix}" if suffix else ""
    base_budget = 40 - len("ma-") - len("-") - len(tail) - len(extra)
    stem = slug[: max(1, base_budget)].strip("-") if slug else "view"
    candidate = f"ma-{stem}-{tail}{extra}"
    candidate = re.sub(r"-{2,}", "-", candidate)[:40].rstrip("-")
    if not _ID_RX.fullmatch(candidate) or candidate in RESERVED_SEGMENTS:
        candidate = f"ma-view-{tail}{extra}"[:40].rstrip("-")
    return candidate


def _unique_kit_id(home: Path, title: str, microapp_id: str) -> str:
    candidate = _build_kit_id(title, microapp_id)
    if get_installed_kit(home, candidate) is None:
        return candidate
    for idx in range(2, 100):
        alt = _build_kit_id(title, microapp_id, suffix=f"v{idx}")
        if get_installed_kit(home, alt) is None:
            return alt
    raise MicroAppError("kit_collision", "Could not allocate a unique saved view id.")


def pin_microapp_as_plugin(
    platform: Any,
    microapp_id: str,
    *,
    scope: str = "project",
    theme: str = "dark",
) -> dict[str, Any]:
    """Install *microapp_id* as a contract-valid saved-screen plug-in via ``kits.door``.

    BLOCKING (disk + SQLite): call off the event loop via ``asyncio.to_thread``.
    """
    norm_scope = str(scope or "project").strip().lower()
    if norm_scope not in ("project", "global"):
        raise MicroAppError("invalid_scope", "Scope must be 'project' or 'global'.")

    rec = get_microapp(platform.engine, microapp_id)
    if rec is None:
        raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")

    home = Path(platform.config.home)
    kit_id = _unique_kit_id(home, rec.title, rec.id)
    kit_name = (" ".join(str(rec.title or "").split()).strip() or "Pinned view")[:NAME_MAX]
    description = f"Pinned interactive view: {kit_name}"[:DESCRIPTION_MAX]
    patch_num = max(0, int(rec.version) - 1)

    screen_html = build_sealed_srcdoc(rec.html, title=kit_name, theme=theme)
    screen_bytes = screen_html.encode("utf-8")
    fingerprint = "sha256:" + hashlib.sha256(screen_bytes).hexdigest()

    manifest: dict[str, Any] = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": kit_name,
        "version": f"1.0.{patch_num}",
        "description": description,
        "author": "Iron Jarvis",
        "source": {
            "kind": "file",
            "address": "screens/index.html",
            "fingerprint": fingerprint,
        },
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [
            {
                "kind": "screen",
                "path": "screens/index.html",
                "name": kit_name,
            }
        ],
    }

    refusals = validate_manifest(manifest)
    if refusals:
        codes = ", ".join(f"{r.where or '/'}: {r.code}" for r in refusals[:5])
        raise MicroAppError(
            "invalid_manifest",
            f"Generated saved view manifest failed contract validation ({codes}).",
        )

    with tempfile.TemporaryDirectory(prefix="ij_pin_microapp_") as tmpdir:
        stage_root = Path(tmpdir)
        screens_dir = stage_root / "screens"
        screens_dir.mkdir(parents=True, exist_ok=True)
        (screens_dir / "index.html").write_bytes(screen_bytes)
        manifest_path = stage_root / "plugin.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        install_res = add_from_target(platform, str(manifest_path), approved=True)

    # Keep the pinned screen strictly Sealed; bind to workspace folder when known.
    bound_folder = str(rec.workspace or "").strip()
    set_reach(
        home,
        "kit",
        kit_id,
        "sealed",
        hosts=[],
        folder=bound_folder,
        approved=True,
    )

    applied_scope_key: str | None = None
    if norm_scope == "project":
        scope_target = (rec.project_id or "").strip() or bound_folder
        if scope_target:
            scope_res = set_project_scope(home, "extension", kit_id, scope_target, True)
            applied_scope_key = str(scope_res.get("scope") or "")

    set_pinned_kit_id(platform.engine, microapp_id, kit_id)

    return {
        "ok": True,
        "microapp_id": microapp_id,
        "kit_id": kit_id,
        "pinned_kit_id": kit_id,
        "name": kit_name,
        "scope": norm_scope,
        "scope_key": applied_scope_key,
        "kit": install_res.get("kit"),
        "reversible": True,
    }


__all__ = ["pin_microapp_as_plugin"]
