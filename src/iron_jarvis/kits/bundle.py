"""Portable plug-in bundle exporter with strict secret, client-name, and
local-path scrubbing (plug-in plan P8, ``docs/PACKS-PLAN-2026-12-19.md``).

"Make a plug-in of my month-end setup": packages selected skills, workflows,
and extension specs into one portable folder containing a contract-valid
``plugin.json`` and its unit files.

PRIVACY GUARANTEE:
Before writing any file into the bundle, every text/JSON payload is scrubbed
and verified against:
1. Known secret values from the vault AND standard secret/token shapes
   (API keys, bearer tokens, private keys, password assignments).
2. Confirmed client names from Iron Jarvis's Clients store (plus any explicit
   ``redact_names`` passed by the caller).
3. Local PC absolute paths (Windows ``C:\\Users\\...`` / ``D:/...`` and POSIX
   ``/Users/...`` / ``/home/...``).

A post-export audit scans the written folder and raises if ANY planted secret,
client name, or local PC path remains.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..core import pathcase
from ..core.fs_policy import is_protected_path
from ..detections.redact import mask as redact_mask
from .contract import CONTRACT, _ID_RX, validate_manifest
from .script_tools import (
    has_link_or_junction_ancestor,
    is_link_or_junction,
    is_unsafe_path_spelling,
)

_REDACT_SENTINEL = "***IJ_REDACTED_PLACEHOLDER***"

_PATH_WORD = r"[^\s'\"`,;)}\]<>|\\/:]+"
_PATH_END_DELIM = r"(?=$|[\s'\"`,;)}\].!?:<>|])"
_PATH_PROSE_STOP = (
    r"(?:and|or|to|for|in|on|at|by|of|with|from|into|using|now|then|when|if|"
    r"is|are|was|were|be|as|the|a|an|that|this|before|after|under|over|so|"
    r"but|not|please|here|there|has|have|had|will|would|can|could|should|"
    r"may|might|must|check|open|see|keep|save|run|use)"
)
_PATH_SEG_SPACED = rf"{_PATH_WORD}(?: {_PATH_WORD}){{0,16}}"
_PATH_EXT_TAIL = rf"{_PATH_SEG_SPACED}\.[A-Za-z0-9]{{1,8}}{_PATH_END_DELIM}"
_PATH_DIR_WORD = (
    rf"(?!{_PATH_PROSE_STOP}{_PATH_END_DELIM})"
    rf"(?![A-Za-z]:[\\/]|\\\\|//|/Users/|/home/|https?://)"
    r"[^\s'\"`,;)}\]<>|\\/:=]+"
    r"(?<![.!?:])"
)
_PATH_DIR_TAIL = rf"{_PATH_WORD}(?<![.!?:])(?: {_PATH_DIR_WORD}){{0,8}}"
_PATH_TAIL_BS = (
    rf"(?:{_PATH_SEG_SPACED}(?:\\{{1,2}}))*"
    rf"(?:{_PATH_EXT_TAIL}|{_PATH_DIR_TAIL}(?:\\{{1,2}})?|{_PATH_WORD}(?:\\{{1,2}})?)"
)
_PATH_TAIL_ANY = (
    rf"(?:{_PATH_SEG_SPACED}[\\/]{{1,2}})*"
    rf"(?:{_PATH_EXT_TAIL}|{_PATH_DIR_TAIL}(?:[\\/]{{1,2}})?|{_PATH_WORD}(?:[\\/]{{1,2}})?)"
)
_PATH_TAIL_SLASH = (
    rf"(?:{_PATH_SEG_SPACED}/)*"
    rf"(?:{_PATH_EXT_TAIL}|{_PATH_DIR_TAIL}/?|{_PATH_WORD}/?)"
)

_UNC_PATH_RX = re.compile(
    rf"(?:"
    rf"(?<=\")\\{{2,4}}[?.]\\{{1,2}}UNC\\{{1,2}}[A-Za-z0-9._-]+\\{{1,2}}[^\"\r\n<>|]+(?=\")"
    rf"|(?<=')\\{{2,4}}[?.]\\{{1,2}}UNC\\{{1,2}}[A-Za-z0-9._-]+\\{{1,2}}[^'\r\n<>|]+(?=')"
    rf"|(?<=`)\\{{2,4}}[?.]\\{{1,2}}UNC\\{{1,2}}[A-Za-z0-9._-]+\\{{1,2}}[^`\r\n<>|]+(?=`)"
    rf"|(?<=\")\\{{2,4}}[A-Za-z0-9._-]+\\{{1,2}}[^\"\r\n<>|]+(?=\")"
    rf"|(?<=')\\{{2,4}}[A-Za-z0-9._-]+\\{{1,2}}[^'\r\n<>|]+(?=')"
    rf"|(?<=`)\\{{2,4}}[A-Za-z0-9._-]+\\{{1,2}}[^`\r\n<>|]+(?=`)"
    rf"|(?<=\")//(?:[?.]/UNC/)?[A-Za-z0-9._-]+/[^\"\r\n<>|]+(?=\")"
    rf"|(?<=')//(?:[?.]/UNC/)?[A-Za-z0-9._-]+/[^'\r\n<>|]+(?=')"
    rf"|(?<=`)//(?:[?.]/UNC/)?[A-Za-z0-9._-]+/[^`\r\n<>|]+(?=`)"
    rf"|(?<!\\)\\{{2,4}}[?.]\\{{1,2}}UNC\\{{1,2}}[A-Za-z0-9._-]+\\{{1,2}}{_PATH_TAIL_BS}"
    rf"|(?<!\\)\\{{2,4}}[A-Za-z0-9._-]+\\{{1,2}}{_PATH_TAIL_BS}"
    rf"|(?<![:/\\])//(?:[?.]/UNC/)?[A-Za-z0-9._-]+/{_PATH_TAIL_SLASH}"
    rf")",
    re.IGNORECASE,
)
_WIN_PATH_RX = re.compile(
    rf"(?:"
    rf"(?<=\")[A-Za-z]:[\\/]{{1,2}}[^\"\r\n<>|]+(?=\")"
    rf"|(?<=')[A-Za-z]:[\\/]{{1,2}}[^'\r\n<>|]+(?=')"
    rf"|(?<=`)[A-Za-z]:[\\/]{{1,2}}[^`\r\n<>|]+(?=`)"
    rf"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/]{{1,2}}{_PATH_TAIL_ANY}"
    rf")"
)
_POSIX_HOME_RX = re.compile(
    rf"(?:"
    rf"(?<=\")(?:/Users/|/home/)[^\"\r\n<>|]+(?=\")"
    rf"|(?<=')(?:/Users/|/home/)[^'\r\n<>|]+(?=')"
    rf"|(?<=`)(?:/Users/|/home/)[^`\r\n<>|]+(?=`)"
    rf"|(?:/Users/|/home/){_PATH_TAIL_SLASH}"
    rf")"
)
_LEAKED_PATH_FRAGMENT_RX = re.compile(
    rf"(?:"
    r"<LOCAL_PATH>[ \t]+[^\s'\"`,;)}\]<>|]+[\\/]"
    rf"|<LOCAL_PATH>[ \t]+(?:(?!{_PATH_PROSE_STOP}{_PATH_END_DELIM})[^\s'\"`,;)}}\].!?:<>|\\/:=]+[ \t]+){{0,8}}"
    rf"(?!{_PATH_PROSE_STOP}{_PATH_END_DELIM})[^\s'\"`,;)}}\].!?:<>|\\/:=]+\.[A-Za-z0-9]{{1,8}}{_PATH_END_DELIM}"
    r"|(?:\\{1,2}|/)(?:Clients|Users|Documents|Desktop|AppData|OneDrive|Dropbox)(?:\\{1,2}|/)"
    r")",
    re.IGNORECASE,
)
_SECRET_TOKEN_RX = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{16,}|gho_[A-Za-z0-9]{16,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|rk_live_[A-Za-z0-9]{10,}|pk_live_[A-Za-z0-9]{10,}|"
    r"AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9._-]{16,}|"
    r"-----BEGIN [A-Z ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+ PRIVATE KEY-----)",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RX = re.compile(
    r'(?i)("?(?:api[_-]?key|token|secret|password|passwd|auth[_-]?token|private[_-]?key)"?\s*[:=]\s*"?)([^\s"\',}]+)'
)


def _safe_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug or not slug[0].isalpha():
        slug = f"b-{slug}" if slug else "b-bundle"
    slug = slug[:40].rstrip("-")
    while len(slug) < 3:
        slug += "0"
    return slug if _ID_RX.fullmatch(slug) else "b-bundle"


def _collect_client_names(platform: Any) -> list[str]:
    names: list[str] = []
    engine = getattr(platform, "engine", None)
    if engine is not None:
        try:
            from ..workmap.clients.store import load_wall_map

            cmap = load_wall_map(engine)
            for table in (cmap.names, cmap.waiting_names):
                for cname, _sig, aliases in table.values():
                    if isinstance(cname, str) and len(cname.strip()) >= 3:
                        names.append(cname.strip())
                    for alias in aliases or ():
                        if isinstance(alias, str) and len(alias.strip()) >= 3:
                            names.append(alias.strip())
        except Exception as exc:  # noqa: BLE001 — fail closed so client names are never exported unredacted
            raise RuntimeError(
                f"Export aborted: could not read client names for privacy redaction ({type(exc).__name__})."
            ) from exc
    clients = getattr(platform, "clients", None)
    if clients is not None and hasattr(clients, "list_all"):
        try:
            for c in clients.list_all():
                n = str(c.get("name") or "").strip() if isinstance(c, dict) else str(getattr(c, "name", "") or "").strip()
                if len(n) >= 3:
                    names.append(n)
        except Exception as exc:  # noqa: BLE001 — fail closed
            raise RuntimeError(
                f"Export aborted: could not list clients for privacy redaction ({type(exc).__name__})."
            ) from exc
    return list(dict.fromkeys(names))


def _collect_vault_values(platform: Any) -> list[str]:
    values: list[str] = []
    secrets = getattr(platform, "secrets", None)
    if secrets is not None and hasattr(secrets, "get"):
        try:
            secret_names: list[str] = []
            if hasattr(secrets, "list"):
                for item in secrets.list() or ():
                    if isinstance(item, dict) and item.get("name"):
                        secret_names.append(str(item["name"]))
                    elif isinstance(item, str) and item:
                        secret_names.append(item)
            elif hasattr(secrets, "list_names"):
                secret_names = [str(k) for k in (secrets.list_names() or ()) if k]
            for k in secret_names:
                val = secrets.get(k)
                if isinstance(val, str) and len(val.strip()) >= 6:
                    values.append(val.strip())
        except Exception as exc:  # noqa: BLE001 — fail closed so vault secrets are never exported unredacted
            raise RuntimeError(
                f"Export aborted: could not read vault secrets for privacy redaction ({type(exc).__name__})."
            ) from exc
    return values


def _client_name_rx(cname: str) -> re.Pattern[str]:
    """Build a case-insensitive whole-phrase regex for a client name, including
    names starting or ending with punctuation (e.g. 'Acme Inc.', 'Smith & Co.')
    where ``\\b`` fails before space, punctuation, or EOF (C17-A6)."""
    clean = cname.strip()
    return re.compile(r"(?<!\w)" + re.escape(clean) + r"(?!\w)", re.IGNORECASE)


def scrub_text(
    text: str,
    *,
    secret_values: list[str] | tuple[str, ...] = (),
    client_names: list[str] | tuple[str, ...] = (),
) -> tuple[str, dict[str, int]]:
    """Remove all secrets, client names, and local PC paths from *text*.

    Returns ``(clean_text, counts)``.
    """
    counts = {"secrets": 0, "clients": 0, "paths": 0}
    out = str(text or "")

    # 1. Exact vault secret values first.
    for val in sorted(set(v for v in secret_values if v and len(v) >= 6), key=len, reverse=True):
        if val in out:
            counts["secrets"] += out.count(val)
            out = out.replace(val, "<REDACTED_SECRET>")

    # 2. Standard token/secret shapes.
    out, n1 = _SECRET_TOKEN_RX.subn("<REDACTED_SECRET>", out)
    counts["secrets"] += n1

    def _mask_assign(m: re.Match[str]) -> str:
        val = m.group(2)
        if val.startswith("<REDACTED") or val.lower() in ("null", "none", "true", "false", ""):
            return m.group(0)
        counts["secrets"] += 1
        return f"{m.group(1)}<REDACTED_SECRET>"

    out = _SECRET_ASSIGN_RX.sub(_mask_assign, out)

    # 2b. C5-A11: Apply detections.redact.mask so AWS AKIA/ASIA keys,
    # user:pass@host URLs, JWTs, GitLab/npm/Entra tokens, etc. are caught too.
    # Shield already-scrubbed <REDACTED_SECRET> placeholders with a *** prefix
    # so redact.mask's (?![*]{3}) rule does not double-mask them.
    probe = out.replace("<REDACTED_SECRET>", _REDACT_SENTINEL)
    masked = redact_mask(probe)
    if masked != probe:
        counts["secrets"] += 1
        out = masked.replace(_REDACT_SENTINEL, "<REDACTED_SECRET>")

    # 3. Confirmed client names (case-insensitive whole-phrase replacement).
    for cname in sorted(set(c.strip() for c in client_names if c and len(c.strip()) >= 3), key=len, reverse=True):
        rx = _client_name_rx(cname)
        out, nc = rx.subn("<CLIENT>", out)
        counts["clients"] += nc

    # 4. Local PC & UNC network absolute paths (UNC, Windows & POSIX home folders).
    out, np0 = _UNC_PATH_RX.subn("<LOCAL_PATH>", out)
    out, np1 = _WIN_PATH_RX.subn("<LOCAL_PATH>", out)
    out, np2 = _POSIX_HOME_RX.subn("<LOCAL_PATH>", out)
    counts["paths"] += np0 + np1 + np2

    return out, counts


def export_bundle(
    platform: Any,
    name: str,
    description: str,
    out_dir: Path | str,
    *,
    skills: list[str] = (),
    workflows: list[str] = (),
    extensions: list[str] = (),
    extra_secret_values: list[str] = (),
    extra_client_names: list[str] = (),
) -> dict[str, Any]:
    """Export selected skills, workflows, and extension definitions into one
    clean, portable plug-in folder at *out_dir*."""
    raw_out = str(out_dir or "").strip()
    if not raw_out or is_unsafe_path_spelling(raw_out):
        raise ValueError("Invalid export folder path.")
    raw_out_path = Path(raw_out)
    if is_link_or_junction(raw_out_path) or has_link_or_junction_ancestor(raw_out_path):
        raise ValueError("Export folder cannot use a symbolic link or junction.")
    if is_protected_path(raw_out_path):
        raise ValueError("Export folder cannot target a protected system or Iron Jarvis folder.")
    kit_id = _safe_id(name)
    home = Path(platform.config.home)
    dest = raw_out_path.resolve()
    if is_protected_path(dest):
        raise ValueError("Export folder cannot target a protected system or Iron Jarvis folder.")

    secret_values = [*_collect_vault_values(platform), *extra_secret_values]
    client_names = [*_collect_client_names(platform), *extra_client_names]
    total_scrubbed = {"secrets": 0, "clients": 0, "paths": 0}

    def _clean(raw: str) -> str:
        cleaned, c = scrub_text(raw, secret_values=secret_values, client_names=client_names)
        for k in total_scrubbed:
            total_scrubbed[k] += c[k]
        return cleaned

    units: list[dict[str, str]] = []
    written_files: list[str] = []

    # C5-A11 (P1): Stage every exported file into an isolated temporary folder
    # and run the full privacy audit BEFORE atomically replacing into *dest*,
    # so an aborted export never touches or deletes existing files at *dest*.
    stage_parent = dest if dest.is_dir() else (dest.parent if dest.parent.is_dir() else None)
    stage_dir = Path(
        tempfile.mkdtemp(
            prefix=".ij-bundle-stage-",
            dir=str(stage_parent) if stage_parent is not None else None,
        )
    )
    try:
        # 1. Skills
        skills_root = home / "skills"
        skills_root_resolved = skills_root.resolve()

        def _safe_skill_file(cand: Path) -> Path | None:
            if has_link_or_junction_ancestor(cand, stop_at=skills_root):
                raise ValueError("Refused symbolic link or junction in skill path.")
            try:
                cand_res = cand.resolve()
            except OSError as exc:
                raise ValueError("Skill path could not be resolved safely.") from exc
            if not pathcase.within(cand_res, skills_root_resolved):
                raise ValueError("Skill path escaped the skills folder.")
            return cand_res if cand_res.is_file() else None

        for sname in skills:
            raw_sname = str(sname or "").strip()
            if not raw_sname:
                raise ValueError("Skill name must not be empty.")
            raw_path = Path(raw_sname)
            if (
                raw_sname in (".", "..")
                or "/" in raw_sname
                or "\\" in raw_sname
                or ".." in raw_sname
                or ":" in raw_sname
                or raw_path.is_absolute()
                or bool(raw_path.drive)
                or bool(raw_path.root)
                or bool(is_unsafe_path_spelling(raw_sname))
            ):
                raise ValueError(f"Invalid skill name '{raw_sname}': path traversal is not allowed.")
            slug = _safe_id(raw_sname)
            candidates = [
                skills_root / raw_sname / "SKILL.md",
                skills_root / slug / "SKILL.md",
            ]
            found: Path | None = None
            for cand in candidates:
                if (
                    cand.exists()
                    or is_link_or_junction(cand)
                    or is_link_or_junction(cand.parent)
                ):
                    found = _safe_skill_file(cand)
                    if found is not None:
                        break
            if found is None and skills_root.is_dir():
                for child in skills_root.iterdir():
                    if child.name.lower() == raw_sname.lower():
                        cand = child / "SKILL.md"
                        if is_link_or_junction(child) or is_link_or_junction(cand) or cand.is_file():
                            found = _safe_skill_file(cand)
                            if found is not None:
                                break
            if found is None:
                continue
            # C8-A12 (P2): Refuse exporting skills marked `local_only: true` or
            # restricted to a client (`client:` / `client_only:`).
            from ..skills.loader import _flag as _skill_flag
            from ..skills.loader import read_skill_md as _read_skill_md

            try:
                _smeta, _sbody = _read_skill_md(found.parent)
            except Exception as exc:  # noqa: BLE001 — fail closed on unreadable skill metadata
                raise ValueError(
                    f"Skill '{raw_sname}' could not be checked for privacy restrictions and was not exported."
                ) from exc
            if _skill_flag(_smeta.get("local_only"), False):
                raise ValueError(
                    f"Skill '{raw_sname}' is marked local only and cannot be exported into a kit bundle."
                )
            _client_restricted = False
            for _ckey in ("client", "client_only"):
                _cval = _smeta.get(_ckey)
                if isinstance(_cval, bool):
                    if _cval:
                        _client_restricted = True
                elif isinstance(_cval, (list, tuple, set)):
                    if any(str(x or "").strip() for x in _cval):
                        _client_restricted = True
                elif _cval is not None and str(_cval).strip():
                    _client_restricted = True
            if _client_restricted:
                raise ValueError(
                    f"Skill '{raw_sname}' is restricted to a client and cannot be exported into a kit bundle."
                )
            rel_dir = f"skills/{slug}"
            target = stage_dir / rel_dir / "SKILL.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_clean(found.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
            units.append({"kind": "skill", "name": slug, "path": rel_dir})
            written_files.append(f"{rel_dir}/SKILL.md")

        # 2. Workflows (SQLite WorkflowStore first, mock platform.workflows fallback)
        all_workflows: list[dict[str, Any]] = []
        wf_meta: dict[str, dict[str, Any]] = {}
        engine = getattr(platform, "engine", None)
        if engine is not None:
            try:
                from ..workflows.store import WorkflowStore

                wstore = WorkflowStore(engine)
                pins = wstore.pins()
                for rec in wstore.list():
                    try:
                        steps = json.loads(rec.steps_json or "[]")
                    except ValueError:
                        steps = []
                    all_workflows.append({
                        "name": rec.name,
                        "description": rec.description or "",
                        "steps": steps,
                    })
                    wf_meta[str(rec.name or "").lower()] = {
                        "local_only": bool(getattr(rec, "local_only", False)),
                        "folder": str(getattr(rec, "folder", "") or "").strip(),
                        "project_id": str(pins.get(rec.name) or "").strip(),
                        "client_restricted": False,
                    }
            except Exception:  # noqa: BLE001
                pass
        wf_store = getattr(platform, "workflows", None)
        if not all_workflows and wf_store is not None and hasattr(wf_store, "list_workflows"):
            for item in wf_store.list_workflows():
                if isinstance(item, dict):
                    d_item = dict(item)
                elif hasattr(item, "model_dump"):
                    d_item = item.model_dump()
                else:
                    d_item = {"name": str(getattr(item, "name", "") or "")}
                item_name = str(d_item.get("name") or "")
                wf_meta[item_name.lower()] = {
                    "local_only": bool(d_item.get("local_only", False)),
                    "folder": str(d_item.get("folder") or "").strip(),
                    "project_id": str(d_item.get("project_id") or "").strip(),
                    "client_restricted": bool(d_item.get("client") or d_item.get("client_only")),
                }
                all_workflows.append({
                    k: v
                    for k, v in d_item.items()
                    if k not in ("local_only", "folder", "project_id", "client", "client_only")
                })

        wf_wall_loaded = False
        wf_out_turn: Any = None
        wf_cmap: Any = None
        wf_wall_mod: Any = None

        def _ensure_wf_wall(wname: str) -> None:
            nonlocal wf_wall_loaded, wf_out_turn, wf_cmap, wf_wall_mod
            if wf_wall_loaded:
                return
            wf_wall_loaded = True
            if engine is None:
                return
            try:
                from ..workmap.clients import wall as _cwall

                wf_wall_mod = _cwall
                wf_out_turn, wf_cmap = _cwall.outside_and_map(engine)
            except Exception as exc:  # noqa: BLE001 — fail closed on unreadable wall
                raise ValueError(
                    f"Workflow '{wname}' could not be checked for client restrictions and was not exported."
                ) from exc

        for wname in workflows:
            wf_obj: dict[str, Any] | None = None
            for item in all_workflows:
                if str(item.get("name") or "").lower() == str(wname).lower():
                    wf_obj = item
                    break
            if wf_obj is None:
                continue
            # C10-A5 (P1): Refuse exporting local_only or client-folder /
            # client-project-pinned workflows (fail closed, matching C8-A12).
            meta = wf_meta.get(str(wname).lower(), {})
            if meta.get("local_only"):
                raise ValueError(
                    f"Workflow '{wname}' is marked local only and cannot be exported into a kit bundle."
                )
            if meta.get("client_restricted"):
                raise ValueError(
                    f"Workflow '{wname}' is restricted to a client and cannot be exported into a kit bundle."
                )
            wf_folder = str(meta.get("folder") or "").strip()
            wf_pid = str(meta.get("project_id") or "").strip()
            if engine is not None and (wf_folder or wf_pid):
                _ensure_wf_wall(str(wname))
                if not getattr(wf_out_turn, "ok", False) or wf_wall_mod is None:
                    raise ValueError(
                        f"Workflow '{wname}' could not be checked for client restrictions and was not exported."
                    )
                if wf_folder and not wf_wall_mod.may_tell(wf_out_turn, wf_cmap, folder=wf_folder):
                    raise ValueError(
                        f"Workflow '{wname}' belongs to a client folder and cannot be exported into a kit bundle."
                    )
                if wf_pid:
                    try:
                        from ..core.db import session_scope
                        from ..core.models import Project

                        with session_scope(engine) as db:
                            proj = db.get(Project, wf_pid)
                            p_root = str(getattr(proj, "root", "") or "").strip() if proj is not None else ""
                            p_name = str(getattr(proj, "name", "") or "").strip() if proj is not None else ""
                            p_brief = str(getattr(proj, "brief", "") or "").strip() if proj is not None else ""
                    except Exception as exc:  # noqa: BLE001 — fail closed
                        raise ValueError(
                            f"Workflow '{wname}' could not be checked for pinned project restrictions and was not exported."
                        ) from exc
                    if proj is None:
                        raise ValueError(
                            f"Workflow '{wname}' is pinned to an unavailable project and cannot be checked for client restrictions."
                        )
                    if (p_root and not wf_wall_mod.may_tell(wf_out_turn, wf_cmap, folder=p_root)) or (
                        p_name
                        and not wf_wall_mod.may_tell(
                            wf_out_turn, wf_cmap, folder="", title=p_name, snippet=p_brief[:3500]
                        )
                    ):
                        raise ValueError(
                            f"Workflow '{wname}' is pinned to a client project and cannot be exported into a kit bundle."
                        )
            slug = _safe_id(wname)
            rel = f"workflows/{slug}.json"
            target = stage_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_clean(json.dumps(wf_obj, indent=2, default=str)), encoding="utf-8")
            units.append({"kind": "workflow", "name": slug, "path": rel})
            written_files.append(rel)

        # 3. Extensions (never exporting secret values, local env tokens, or local_only/locked servers!)
        mcp_servers = list(getattr(platform.config, "mcp_servers", None) or [])
        for ename in extensions:
            srv = next((s for s in mcp_servers if str(s.get("name") or "").lower() == str(ename).lower()), None)
            if srv is None:
                continue
            # C12-A14 (P2): Refuse exporting local_only or locked MCP extensions
            # so private internal URLs/commands are never leaked without restrictions.
            if bool(srv.get("local_only")):
                raise ValueError(
                    f"Extension '{srv.get('name') or ename}' is marked local_only and cannot be exported into a kit bundle."
                )
            if bool(srv.get("locked")):
                raise ValueError(
                    f"Extension '{srv.get('name') or ename}' is locked and cannot be exported into a kit bundle."
                )
            slug = _safe_id(ename)
            safe_srv = {
                "name": str(srv.get("name") or slug),
                "transport": str(srv.get("transport") or "stdio"),
                "command": str(srv.get("command") or ""),
                "args": [str(a) for a in (srv.get("args") or [])],
                "url": str(srv.get("url") or ""),
                "required_env_keys": sorted(set(list((srv.get("env") or {}).keys()) + list((srv.get("env_secrets") or {}).keys()))),
            }
            rel = f"extensions/{slug}.json"
            target = stage_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_clean(json.dumps(safe_srv, indent=2)), encoding="utf-8")
            units.append({"kind": "extension", "name": slug, "path": rel})
            written_files.append(rel)

        if not units:
            raise ValueError("No matching skills, workflows, or extensions were found to include in this bundle.")

        clean_name = _clean(name)[:80]
        clean_desc = _clean(description or f"Exported bundle: {clean_name}")[:400]
        bundle_hash = hashlib.sha256(
            b"".join((stage_dir / f).read_bytes() for f in sorted(written_files))
        ).hexdigest()

        manifest: dict[str, Any] = {
            "contract": CONTRACT,
            "id": kit_id,
            "name": clean_name,
            "version": "1.0.0",
            "description": clean_desc,
            "source": {"kind": "folder", "address": _clean(dest.name), "revision": bundle_hash[:12]},
            "reach": {"pc": "sealed"},
            "logins": "vault" if any(u["kind"] == "extension" for u in units) else "none",
            "units": units,
        }
        refusals = validate_manifest(manifest)
        if refusals:
            raise ValueError(f"Generated bundle manifest failed validation: {refusals[0].code}")

        manifest_path = stage_dir / "plugin.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written_files.append("plugin.json")

        # Post-export privacy audit on the staged directory BEFORE touching dest.
        leaks = _audit_exported_files(
            stage_dir,
            written_files,
            secret_values=secret_values,
            client_names=client_names,
        )
        if leaks:
            raise ValueError(f"Export aborted: privacy audit found unredacted data ({', '.join(leaks[:3])}).")

        # Commit staged files to dest via atomic os.replace (verifying no link targets).
        dest.mkdir(parents=True, exist_ok=True)
        for rel in sorted(written_files):
            src_f = stage_dir / rel
            dst_f = dest / rel
            if is_link_or_junction(dst_f) or has_link_or_junction_ancestor(dst_f, stop_at=dest):
                raise ValueError(f"Export destination '{rel}' cannot use a symbolic link or junction.")
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst_f.parent / f".{dst_f.name}.{os.getpid()}.tmp"
            try:
                shutil.copy2(src_f, tmp_dst)
                os.replace(tmp_dst, dst_f)
            finally:
                if tmp_dst.exists():
                    try:
                        tmp_dst.unlink()
                    except OSError:
                        pass
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    return {
        "id": kit_id,
        "name": clean_name,
        "folder": str(dest),
        "units": len(units),
        "files": sorted(written_files),
        "scrubbed": total_scrubbed,
    }


def _audit_exported_files(
    dest: Path,
    rel_files: list[str],
    *,
    secret_values: list[str] | tuple[str, ...] = (),
    client_names: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """Scan every written bundle file for unredacted secrets, clients, or local paths."""
    leaks: list[str] = []
    client_rxs = [
        (cname, _client_name_rx(cname))
        for cname in set(c.strip() for c in client_names if c and len(c.strip()) >= 3)
    ]
    for rel in rel_files:
        p = dest / rel
        if not p.is_file():
            continue
        content = p.read_text(encoding="utf-8", errors="replace")
        for val in secret_values:
            if val and len(val) >= 6 and val in content:
                leaks.append(f"secret in {rel}")
                break
        if _SECRET_TOKEN_RX.search(content):
            leaks.append(f"token pattern in {rel}")
        probe = content.replace("<REDACTED_SECRET>", _REDACT_SENTINEL)
        if redact_mask(probe) != probe:
            leaks.append(f"secret pattern in {rel}")
        for _cname, rx in client_rxs:
            if rx.search(content):
                leaks.append(f"client name in {rel}")
                break
        if (
            _UNC_PATH_RX.search(content)
            or _WIN_PATH_RX.search(content)
            or _POSIX_HOME_RX.search(content)
            or _LEAKED_PATH_FRAGMENT_RX.search(content)
        ):
            leaks.append(f"local path in {rel}")
    return leaks


__all__ = [
    "export_bundle",
    "scrub_text",
]
