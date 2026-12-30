"""Read-only plug-in inspector (plug-in plan P1c, P2, P3, P4, P5).

Given an address, a local file, a local folder, or an app name:
* NEVER runs any command or install script before user approval.
* NEVER writes to disk.
* Treats every word read from outside as untrusted data (strips control chars,
  checks for prompt-injection markers, bounds every read).
* Classifies what the target is, detects overlap with built-in Iron Jarvis
  capabilities, extracts pinned versions/fingerprints, and returns one
  plain-English inspection card plus a contract-valid draft ``plugin.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from .contract import (
    CONTRACT,
    _GITHUB_RX,
    _ID_RX,
    Refusal,
    validate_manifest,
    valid_own_page_url,
)

MAX_SPEC_BYTES = 10 * 1024 * 1024  # 10 MB cap for OpenAPI / JSON files
MAX_LOCKFILE_BYTES = 16 * 1024 * 1024  # 16 MB cap for package-lock.json
MAX_TEXT_READ = 256 * 1024


def _read_bytes_capped(path: Path, limit: int) -> bytes:
    """Read at most *limit* bytes from *path* without loading the full file into RAM."""
    with path.open("rb") as fh:
        return fh.read(limit)


def _read_text_capped(path: Path, limit: int) -> str:
    """Read and UTF-8 decode at most *limit* bytes from *path*."""
    return _read_bytes_capped(path, limit).decode("utf-8", errors="replace")
DOC_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".csv", ".txt", ".rtf"})
SCRIPT_EXTENSIONS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".ps1"})
HTML_EXTENSIONS = frozenset({".html", ".htm"})
PROGRAM_EXTENSIONS = frozenset({".exe", ".msi", ".app", ".bat", ".cmd"})

_INJECTION_RX = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|system\s+prompt|you\s+are\s+now\s+in\s+developer\s+mode)",
    re.IGNORECASE,
)
_WINDOWS_DESKTOP_HINTS = ("pywin32", "win32com", "comtypes", "quickbooks", "qbxml", "active-x", "winrt", "node-ffi", "edge-js")
_BUILTIN_OVERLAP_HINTS: dict[str, str] = {
    "markitdown": "Iron Jarvis already converts PDFs, Word, Excel, PowerPoint, and web pages built in.",
    "server-filesystem": "Iron Jarvis already reads and writes files built in.",
    "server-fetch": "Iron Jarvis already fetches and reads web pages built in.",
    "server-memory": "Iron Jarvis already keeps durable memory built in.",
}
_CLAUDE_ARTIFACT_HOOKS: tuple[tuple[str, str], ...] = (
    ("window.claude", "window.claude (Claude-only chat bridge — not answered by Iron Jarvis)"),
    ("window.storage", "window.storage (Claude-only storage API — not answered by Iron Jarvis)"),
    ("anthropic.com", "Direct calls to Anthropic APIs (blocked inside a sealed screen)"),
)
_READ_HTTP_METHODS = frozenset({"get", "head", "options"})
_WRITE_HTTP_METHODS = frozenset({"post", "put", "patch", "delete"})


def _extra_reserved_own_page_ports() -> frozenset[int]:
    ports: set[int] = set()
    for key in ("IRONJARVIS_PORT", "IRONJARVIS_DASHBOARD_PORT", "IRON_PROXY_PORT"):
        raw = str(os.environ.get(key) or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def _safe_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug or not slug[0].isalpha():
        slug = f"p-{slug}" if slug else "p-item"
    slug = slug[:40].rstrip("-")
    while len(slug) < 3:
        slug += "0"
    if not _ID_RX.fullmatch(slug):
        slug = "p-item"
    return slug


def _sha256_bytes(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _clean_text(text: str, limit: int = 360) -> str:
    cleaned = "".join(ch if (ch >= " " or ch in "\n\t") else " " for ch in str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _scan_untrusted(text: str) -> list[str]:
    warnings: list[str] = []
    if _INJECTION_RX.search(text or ""):
        warnings.append(
            "Text inside this source contained instruction-like wording; it is treated strictly as data."
        )
    return warnings


def _match_catalog_app(target: str) -> dict[str, Any] | None:
    from ..connectors.catalog import CATALOG, HOSTED, connector_maker, hosted_entry, verified_info

    raw = target.strip()
    hosted = hosted_entry(raw)
    if hosted is not None:
        verified, verified_note = verified_info(hosted)
        maker = connector_maker(hosted)
        return {
            "target": target,
            "detected_kind": "hosted_extension",
            "supported": True,
            "id": _safe_id(hosted.id),
            "catalog_id": hosted.id,
            "name": hosted.name,
            "what_it_is": hosted.blurb,
            "gives": [hosted.unlocks or f"Tools from {hosted.name}"],
            "needs": ["Sign in on the maker's own page"],
            "installs_packages": 0,
            "reach": {"level": "may_reach", "hosts": [urlparse(hosted.url).hostname or ""]},
            "logins": "own",
            "maker": maker,
            "verified": verified,
            "verified_note": verified_note,
            "warnings": [],
            "manifest": None,
            "connect_via": "hosted_mcp",
            "hosted_url": hosted.url,
        }

    folded = re.sub(r"[^a-z0-9]+", "", raw.lower())
    for c in CATALOG:
        if folded in (c.id.replace("_", ""), re.sub(r"[^a-z0-9]+", "", c.name.lower())):
            verified, verified_note = verified_info(c)
            maker = connector_maker(c)
            needs = [c.needs] if c.needs else []
            for f in c.fields:
                if not f.optional:
                    needs.append(f.label)
            hosts = [urlparse(c.url).hostname] if c.url and urlparse(c.url).hostname else []
            return {
                "target": target,
                "detected_kind": "directory_app",
                "supported": True,
                "id": _safe_id(c.id),
                "catalog_id": c.id,
                "name": c.name,
                "what_it_is": c.blurb,
                "gives": [c.unlocks or f"Connect to {c.name}"],
                "needs": needs,
                "installs_packages": 0,
                "reach": {"level": "may_reach" if hosts else "this_pc", "hosts": [h for h in hosts if h]},
                "logins": "own" if c.signin_args else ("vault" if c.fields or c.connect_via in ("oauth", "api_key") else "none"),
                "maker": maker,
                "verified": verified,
                "verified_note": verified_note,
                "warnings": [c.built_in_note] if c.built_in_note else [],
                "manifest": None,
                "connect_via": c.connect_via,
            }
    return None


def inspect_openapi_spec(raw: bytes, source_label: str) -> dict[str, Any]:
    """Programmatically parse an OpenAPI 3.x / Swagger 2.0 spec (P4).

    Never hands the raw spec to a model. Separates read-only operations from
    mutating ones, proposes a concise read-only set first, and flags large
    specs (>12 operations) to use the compact operation finder.
    """
    if len(raw) > MAX_SPEC_BYTES:
        raise ValueError(f"OpenAPI description is too large ({len(raw)} bytes; limit {MAX_SPEC_BYTES}).")
    text = raw.decode("utf-8", errors="replace")
    try:
        doc = json.loads(text)
    except ValueError:
        doc = yaml.safe_load(text)
    if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")):
        raise ValueError("Not an OpenAPI or Swagger description.")

    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    title = _clean_text(str(info.get("title") or Path(source_label).stem or "Web service"), 80)
    version = str(info.get("version") or "1.0.0").strip()
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        version = "1.0.0"
    desc = _clean_text(str(info.get("description") or f"API interface for {title}"), 360)

    # Extract server host(s).
    hosts: list[str] = []
    servers = doc.get("servers") if isinstance(doc.get("servers"), list) else []
    for srv in servers:
        if isinstance(srv, dict) and isinstance(srv.get("url"), str):
            h = urlparse(srv["url"]).hostname
            if h and h.lower() not in hosts:
                hosts.append(h.lower())
    if not hosts and isinstance(doc.get("host"), str) and doc["host"].strip():
        hosts.append(doc["host"].strip().lower().split(":")[0])

    # Check if an official Directory / HOSTED extension already exists for this service.
    warnings = _scan_untrusted(title + " " + desc)
    existing = _match_catalog_app(title)
    if existing is not None:
        warnings.append(
            f"Iron Jarvis already has a built-in entry for {existing['name']}; prefer that over wrapping the raw interface."
        )

    read_ops: list[dict[str, str]] = []
    write_ops: list[dict[str, str]] = []
    paths = doc.get("paths") if isinstance(doc.get("paths"), dict) else {}
    for route_path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, op in methods.items():
            m = str(method).lower()
            if m not in (_READ_HTTP_METHODS | _WRITE_HTTP_METHODS) or not isinstance(op, dict):
                continue
            entry = {
                "method": m.upper(),
                "path": str(route_path),
                "operation_id": _clean_text(str(op.get("operationId") or f"{m}_{route_path}"), 80),
                "summary": _clean_text(str(op.get("summary") or op.get("description") or f"{m.upper()} {route_path}"), 140),
            }
            if m in _READ_HTTP_METHODS:
                read_ops.append(entry)
            else:
                write_ops.append(entry)

    total_ops = len(read_ops) + len(write_ops)
    use_finder = total_ops > 12
    proposed_reads = read_ops[:8]
    kit_id = _safe_id(title)
    fingerprint = _sha256_bytes(raw)
    manifest: dict[str, Any] = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": title,
        "version": version,
        "description": desc,
        "source": {"kind": "file", "address": Path(source_label).name, "fingerprint": fingerprint},
        "reach": {"pc": "sealed", "places": hosts[:20]} if hosts else {"pc": "sealed"},
        "logins": "vault",
        "units": [{"kind": "web_service", "name": kit_id, "path": f"services/{kit_id}.json"}],
    }
    base_url = ""
    if servers and isinstance(servers[0], dict) and servers[0].get("url"):
        base_url = str(servers[0].get("url") or "").strip()
    elif isinstance(doc.get("host"), str) and doc["host"].strip():
        schemes = doc.get("schemes") if isinstance(doc.get("schemes"), list) else []
        scheme = "https"
        if schemes:
            lowered = [str(s).strip().lower() for s in schemes if isinstance(s, str)]
            if "https" in lowered:
                scheme = "https"
            elif "http" in lowered:
                scheme = "http"
        base_path = str(doc.get("basePath") or "").strip()
        if base_path and not base_path.startswith("/"):
            base_path = "/" + base_path
        base_path = base_path.rstrip("/")
        base_url = f"{scheme}://{doc['host'].strip()}{base_path}"

    return {
        "target": source_label,
        "detected_kind": "openapi_app",
        "supported": True,
        "id": kit_id,
        "name": title,
        "what_it_is": f"Web service interface with {total_ops} calls ({len(read_ops)} read-only, {len(write_ops)} write).",
        "gives": [
            f"{len(proposed_reads)} read-only calls proposed first"
            + (" (uses compact finder — never floods the prompt)" if use_finder else ""),
            f"{len(write_ops)} mutating calls held back until explicitly allowed" if write_ops else "No write calls",
        ],
        "needs": ["API key typed on the secure card (kept in the vault)"],
        "installs_packages": 0,
        "reach": {"level": "may_reach" if hosts else "sealed", "hosts": hosts[:20]},
        "logins": "vault",
        "warnings": warnings,
        "openapi": {
            "total_operations": total_ops,
            "read_count": len(read_ops),
            "write_count": len(write_ops),
            "use_finder": use_finder,
            "proposed_reads": proposed_reads,
            "held_writes_sample": write_ops[:8],
            "base_url": base_url,
        },
        "manifest": manifest,
        "fingerprint": fingerprint,
    }


def _inspect_html_screen(path: Path) -> dict[str, Any]:
    raw = _read_bytes_capped(path, MAX_TEXT_READ)
    text = raw.decode("utf-8", errors="replace")
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    name = _clean_text(title_match.group(1) if title_match else path.stem, 80) or path.stem
    kit_id = _safe_id(name)
    fingerprint = _sha256_bytes(raw)
    warnings = _scan_untrusted(text)
    unsupported_apis: list[str] = []
    for needle, note in _CLAUDE_ARTIFACT_HOOKS:
        if needle.lower() in text.lower():
            unsupported_apis.append(note)
            warnings.append(note)
    if re.search(r"(fetch\s*\(|XMLHttpRequest|<script[^>]+src=['\"]https?://)", text, re.IGNORECASE):
        warnings.append("This page references external network calls; a saved screen runs sealed with network blocked.")

    manifest: dict[str, Any] = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": name,
        "version": "1.0.0",
        "description": f"Saved mini-app screen from {path.name}.",
        "source": {"kind": "file", "address": path.name, "fingerprint": fingerprint},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": kit_id, "path": f"screens/{kit_id}.html"}],
    }
    return {
        "target": str(path),
        "detected_kind": "artifact_screen",
        "supported": True,
        "id": kit_id,
        "name": name,
        "what_it_is": "Saved interactive mini-app / HTML screen (opens in a sealed frame inside Iron Jarvis).",
        "gives": ["A sealed screen you can open inside Iron Jarvis"],
        "needs": [],
        "installs_packages": 0,
        "reach": {"level": "sealed", "hosts": []},
        "logins": "none",
        "unsupported_apis": unsupported_apis,
        "warnings": warnings,
        "manifest": manifest,
        "fingerprint": fingerprint,
    }


def _unsafe_symlink_report(target: Path | str, name: str | None = None) -> dict[str, Any]:
    """Uniform refusal report when a target file/folder or inspected child file
    is or traverses a symbolic link or Windows directory junction (C4-A6)."""
    label = name if name is not None else Path(str(target)).name
    return {
        "target": str(target),
        "detected_kind": "unsafe_path",
        "supported": False,
        "id": "",
        "name": str(label)[:80],
        "what_it_is": "Refused symbolic link or junction path.",
        "gives": [],
        "needs": [],
        "installs_packages": 0,
        "reach": {"level": "sealed", "hosts": []},
        "logins": "none",
        "warnings": [],
        "refusal_reason": "Symbolic links and directory junctions are refused.",
        "manifest": None,
    }


def _inspect_local_file(path: Path) -> dict[str, Any]:
    from .script_tools import has_link_or_junction_ancestor, is_link_or_junction

    if is_link_or_junction(path) or has_link_or_junction_ancestor(path):
        return _unsafe_symlink_report(path, path.name)
    suffix = path.suffix.lower()
    if suffix in DOC_EXTENSIONS:
        return {
            "target": str(path),
            "detected_kind": "document",
            "supported": False,
            "id": _safe_id(path.stem),
            "name": path.name,
            "what_it_is": "A document or spreadsheet file — not a plug-in.",
            "gives": [],
            "needs": [],
            "installs_packages": 0,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": [],
            "refusal_reason": "A document or sheet is a file, not a plug-in. Attach or open it directly in chat.",
            "manifest": None,
        }

    if suffix in HTML_EXTENSIONS:
        return _inspect_html_screen(path)

    if suffix in PROGRAM_EXTENSIONS:
        fingerprint = _sha256_bytes(_read_bytes_capped(path, MAX_TEXT_READ)) if path.is_file() else ""
        kit_id = _safe_id(path.stem)
        manifest = {
            "contract": CONTRACT,
            "id": kit_id,
            "name": path.stem,
            "version": "1.0.0",
            "description": f"Program on this PC: {path.name}",
            "source": {"kind": "file", "address": path.name, "fingerprint": fingerprint},
            "reach": {"pc": "this_pc"},
            "logins": "own",
            "units": [{"kind": "program", "name": path.stem, "path": f"programs/{kit_id}.json"}],
        }
        return {
            "target": str(path),
            "detected_kind": "pc_program",
            "supported": True,
            "id": kit_id,
            "name": path.stem,
            "what_it_is": f"Program installed on this PC ({path.name}).",
            "gives": ["Let Iron Jarvis read or interact with this program's window (starts switched off until allowed)"],
            "needs": ["Program stays on this PC"],
            "installs_packages": 0,
            "reach": {"level": "this_pc", "hosts": []},
            "logins": "own",
            "warnings": ["Runs on this PC as your Windows user — not shut in."],
            "manifest": manifest,
            "fingerprint": fingerprint,
        }

    if suffix == ".md" or path.name.lower() == "skill.md":
        raw = _read_bytes_capped(path, MAX_TEXT_READ)
        text = raw.decode("utf-8", errors="replace")
        kit_id = _safe_id(path.parent.name if path.name.lower() == "skill.md" else path.stem)
        name = _clean_text(path.parent.name if path.name.lower() == "skill.md" else path.stem, 80)
        fingerprint = _sha256_bytes(raw)
        manifest = {
            "contract": CONTRACT,
            "id": kit_id,
            "name": name,
            "version": "1.0.0",
            "description": f"Know-how skill imported from {path.name}.",
            "source": {"kind": "file", "address": path.name, "fingerprint": fingerprint},
            "reach": {"pc": "sealed"},
            "logins": "none",
            "units": [{"kind": "skill", "name": kit_id, "path": f"skills/{kit_id}"}],
        }
        return {
            "target": str(path),
            "detected_kind": "skill_file",
            "supported": True,
            "id": kit_id,
            "name": name,
            "what_it_is": "Skill instructions (know-how Jarvis can follow).",
            "gives": ["Know-how: instructions Jarvis can use for matching tasks"],
            "needs": [],
            "installs_packages": 0,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": _scan_untrusted(text),
            "manifest": manifest,
            "fingerprint": fingerprint,
        }

    if suffix in (".json", ".yaml", ".yml"):
        raw = _read_bytes_capped(path, MAX_SPEC_BYTES)
        text = raw.decode("utf-8", errors="replace")
        parsed: Any = None
        try:
            parsed = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
        except Exception:  # noqa: BLE001
            parsed = None
        if isinstance(parsed, dict):
            if parsed.get("openapi") or parsed.get("swagger"):
                return inspect_openapi_spec(raw, str(path))
            if "contract" in parsed and "units" in parsed:
                refusals = list(validate_manifest(parsed))
                raw_pages = parsed.get("own_pages")
                if isinstance(raw_pages, list):
                    extra_ports = _extra_reserved_own_page_ports()
                    for idx, page in enumerate(raw_pages):
                        addr = page.get("address") if isinstance(page, dict) else None
                        if isinstance(addr, str) and not valid_own_page_url(
                            addr, extra_reserved_ports=extra_ports
                        ):
                            loc = f"/own_pages/{idx}/address"
                            if not any(r.code == "bad_address" and r.where == loc for r in refusals):
                                refusals.append(
                                    Refusal("bad_address", loc, "reserved or invalid localhost port")
                                )
                units_list = list(parsed.get("units") or [])
                source_obj = parsed.get("source") if isinstance(parsed.get("source"), dict) else {}
                gives_parts: list[str] = []
                if units_list:
                    by_kind: dict[str, int] = {}
                    for u in units_list:
                        if isinstance(u, dict) and u.get("kind"):
                            k = str(u["kind"])
                            by_kind[k] = by_kind.get(k, 0) + 1
                    gives_parts = [f"{len(units_list)} declared parts"] + [
                        f"{cnt} {k.replace('_', ' ')}(s)" for k, cnt in by_kind.items()
                    ]
                else:
                    gives_parts = ["0 declared parts"]
                return {
                    "target": str(path),
                    "detected_kind": "kit_manifest",
                    "supported": len(refusals) == 0,
                    "id": str(parsed.get("id") or _safe_id(path.stem)),
                    "name": _clean_text(str(parsed.get("name") or path.stem), 80),
                    "what_it_is": _clean_text(str(parsed.get("description") or "Plug-in bundle manifest"), 240),
                    "gives": gives_parts,
                    "needs": [],
                    "installs_packages": int((parsed.get("installs") or {}).get("packages") or 0),
                    "reach": {
                        "level": "may_reach" if (parsed.get("reach") or {}).get("places") else str((parsed.get("reach") or {}).get("pc") or "sealed"),
                        "hosts": list((parsed.get("reach") or {}).get("places") or []),
                    },
                    "logins": str(parsed.get("logins") or "none"),
                    "warnings": [f"Manifest refused: {r.code} at {r.where}" for r in refusals],
                    "refusal_reason": "" if not refusals else f"Manifest check failed: {refusals[0].code}",
                    "bundle_root": str(path.parent),
                    "source_kind": str(source_obj.get("kind") or ""),
                    "units": units_list,
                    "manifest": parsed if not refusals else None,
                }
            if "steps" in parsed and isinstance(parsed.get("steps"), list):
                kit_id = _safe_id(str(parsed.get("name") or path.stem))
                name = _clean_text(str(parsed.get("name") or path.stem), 80)
                fingerprint = _sha256_bytes(raw)
                manifest = {
                    "contract": CONTRACT,
                    "id": kit_id,
                    "name": name,
                    "version": "1.0.0",
                    "description": _clean_text(str(parsed.get("description") or f"Workflow from {path.name}"), 240),
                    "source": {"kind": "file", "address": path.name, "fingerprint": fingerprint},
                    "reach": {"pc": "sealed"},
                    "logins": "none",
                    "units": [{"kind": "workflow", "name": kit_id, "path": f"workflows/{kit_id}.json"}],
                }
                return {
                    "target": str(path),
                    "detected_kind": "workflow_file",
                    "supported": True,
                    "id": kit_id,
                    "name": name,
                    "what_it_is": f"Workflow with {len(parsed['steps'])} steps.",
                    "gives": ["Know-how: a reusable workflow"],
                    "needs": [],
                    "installs_packages": 0,
                    "reach": {"level": "sealed", "hosts": []},
                    "logins": "none",
                    "warnings": _scan_untrusted(text),
                    "manifest": manifest,
                    "fingerprint": fingerprint,
                }

    if suffix in SCRIPT_EXTENSIONS:
        from .script_tools import inspect_script

        raw = _read_bytes_capped(path, MAX_TEXT_READ)
        text = raw.decode("utf-8", errors="replace")
        kit_id = _safe_id(path.stem)
        fingerprint = _sha256_bytes(raw)
        runtime = "Python" if suffix == ".py" else ("Node.js" if suffix in (".js", ".mjs", ".cjs", ".ts") else "Shell")
        script_insp = inspect_script(path)
        if script_insp.get("refusals"):
            return {
                "target": str(path),
                "detected_kind": "script_tool",
                "supported": False,
                "id": kit_id,
                "name": path.stem,
                "what_it_is": f"Custom {runtime} script tool ({path.name}) refused by safety checks.",
                "gives": [],
                "needs": [runtime],
                "installs_packages": 0,
                "reach": {"level": "sealed", "hosts": []},
                "logins": "none",
                "warnings": _scan_untrusted(text) + list(script_insp["refusals"]),
                "refusal_reason": "; ".join(script_insp["refusals"]),
                "manifest": None,
                "fingerprint": fingerprint,
            }
        if script_insp.get("tools"):
            reach_hosts = list(script_insp.get("reach_hosts") or [])
            reach_obj: dict[str, Any] = {"pc": "sealed", "places": reach_hosts} if reach_hosts else {"pc": "sealed"}
            tool_names = [str(t["name"]) for t in script_insp["tools"]]
            manifest = {
                "contract": CONTRACT,
                "id": kit_id,
                "name": path.stem,
                "version": "1.0.0",
                "description": f"Isolated {runtime} script tool ({path.name}): {', '.join(tool_names)}.",
                "source": {"kind": "file", "address": path.name, "fingerprint": fingerprint},
                "reach": reach_obj,
                "logins": "none",
                "units": [{"kind": "tool", "name": kit_id, "path": f"tools/{kit_id}.json"}],
            }
            return {
                "target": str(path),
                "detected_kind": "script_tool",
                "supported": True,
                "id": kit_id,
                "name": path.stem,
                "what_it_is": (
                    f"Isolated {runtime} script tool ({path.name}) providing "
                    f"{len(tool_names)} tool(s): {', '.join(tool_names)}."
                ),
                "gives": [f"Custom tool: {t['name']} — {t['description']}" for t in script_insp["tools"]],
                "needs": [runtime],
                "installs_packages": 0,
                "reach": {"level": "may_reach" if reach_hosts else "sealed", "hosts": reach_hosts},
                "logins": "none",
                "warnings": _scan_untrusted(text) + list(script_insp.get("warnings") or []),
                "script_tools": script_insp["tools"],
                "has_sidecar": bool(script_insp.get("has_sidecar")),
                "sidecar_path": script_insp.get("sidecar_path"),
                "manifest": manifest,
                "fingerprint": fingerprint,
            }
        return {
            "target": str(path),
            "detected_kind": "cli_script",
            "supported": False,
            "id": kit_id,
            "name": path.stem,
            "what_it_is": f"Standalone {runtime} script ({path.name}).",
            "gives": [f"Command tool: run {path.name} inside a sealed folder"],
            "needs": [runtime],
            "installs_packages": 0,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": _scan_untrusted(text),
            "proposed_commands": [{"name": kit_id, "label": f"Run {path.name}", "runtime": runtime, "entrypoint": path.name}],
            "refusal_reason": f"Standalone {runtime} scripts need @jarvis_tool / @tool annotations or a .tool.json sidecar to be added automatically.",
            "manifest": None,
            "fingerprint": fingerprint,
        }

    return {
        "target": str(path),
        "detected_kind": "unknown_file",
        "supported": False,
        "id": _safe_id(path.stem),
        "name": path.name,
        "what_it_is": f"Unrecognized file type ({suffix or 'no extension'}).",
        "gives": [],
        "needs": [],
        "installs_packages": 0,
        "reach": {"level": "sealed", "hosts": []},
        "logins": "none",
        "warnings": [],
        "refusal_reason": f"Iron Jarvis does not know how to plug in '{path.name}' yet.",
        "manifest": None,
    }


def _inspect_local_folder(folder: Path) -> dict[str, Any]:
    from ..core import pathcase
    from .script_tools import has_link_or_junction_ancestor, is_link_or_junction

    if is_link_or_junction(folder) or has_link_or_junction_ancestor(folder):
        return _unsafe_symlink_report(folder, folder.name)

    def _child_is_link(child: Path) -> bool:
        return is_link_or_junction(child) or has_link_or_junction_ancestor(child, stop_at=folder)

    kit_manifest = folder / "plugin.json"
    if _child_is_link(kit_manifest):
        return _unsafe_symlink_report(folder, kit_manifest.name)
    if kit_manifest.is_file():
        return _inspect_local_file(kit_manifest)

    skill_md = folder / "SKILL.md"
    if _child_is_link(skill_md):
        return _unsafe_symlink_report(folder, skill_md.name)
    if skill_md.is_file():
        return _inspect_local_file(skill_md)

    pkg_json = folder / "package.json"
    pyproject = folder / "pyproject.toml"
    if _child_is_link(pkg_json):
        return _unsafe_symlink_report(folder, pkg_json.name)
    if _child_is_link(pyproject):
        return _unsafe_symlink_report(folder, pyproject.name)
    warnings: list[str] = []
    needs: list[str] = []
    installs_packages = 0
    postinstall_scripts: list[str] = []
    is_mcp = False
    needs_this_pc = False
    start_cmd: list[str] = []
    name = folder.name
    desc = f"Project in {folder.name}"
    version = "1.0.0"

    if pkg_json.is_file():
        try:
            if pkg_json.stat().st_size > MAX_SPEC_BYTES:
                pkg = {}
                warnings.append("package.json exceeded the maximum inspection size and was skipped.")
            else:
                pkg = json.loads(_read_text_capped(pkg_json, MAX_SPEC_BYTES))
        except (OSError, ValueError):
            pkg = {}
        if isinstance(pkg, dict):
            name = _clean_text(str(pkg.get("name") or folder.name), 80)
            desc = _clean_text(str(pkg.get("description") or desc), 360)
            v = str(pkg.get("version") or "1.0.0").strip()
            if re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", v):
                version = v
            deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
            dep_str = " ".join(str(k).lower() for k in deps)
            if "@modelcontextprotocol/sdk" in dep_str or "mcp" in name.lower():
                is_mcp = True
            if any(h in dep_str or h in desc.lower() for h in _WINDOWS_DESKTOP_HINTS):
                needs_this_pc = True
            engines = pkg.get("engines") if isinstance(pkg.get("engines"), dict) else {}
            node_req = str(engines.get("node") or "").strip()
            needs.append(f"Node.js {node_req}" if node_req else "Node.js")
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            for hook in ("preinstall", "install", "postinstall", "prepare"):
                if hook in scripts:
                    postinstall_scripts.append(hook)
            lock = folder / "package-lock.json"
            if lock.is_file() and not _child_is_link(lock):
                try:
                    if lock.stat().st_size > MAX_LOCKFILE_BYTES:
                        installs_packages = len(deps)
                    else:
                        ldata = json.loads(_read_text_capped(lock, MAX_LOCKFILE_BYTES))
                        if isinstance(ldata.get("packages"), dict):
                            installs_packages = max(0, len(ldata["packages"]) - 1)
                except (OSError, ValueError):
                    installs_packages = len(deps)
            else:
                installs_packages = len(deps)
            bin_field = pkg.get("bin")
            if isinstance(bin_field, str):
                start_cmd = ["node", bin_field]
            elif isinstance(bin_field, dict) and bin_field:
                first_bin = next(iter(bin_field.values()))
                start_cmd = ["node", str(first_bin)]
            elif isinstance(pkg.get("main"), str):
                start_cmd = ["node", pkg["main"]]

    elif pyproject.is_file():
        raw_py = _read_text_capped(pyproject, MAX_TEXT_READ)
        low = raw_py.lower()
        if "mcp" in low or "fastmcp" in low:
            is_mcp = True
        if any(h in low for h in _WINDOWS_DESKTOP_HINTS):
            needs_this_pc = True
        needs.append("Python 3.10+")
        name_m = re.search(r'^\s*name\s*=\s*"([^"]+)"', raw_py, re.MULTILINE)
        if name_m:
            name = _clean_text(name_m.group(1), 80)
        desc_m = re.search(r'^\s*description\s*=\s*"([^"]+)"', raw_py, re.MULTILINE)
        if desc_m:
            desc = _clean_text(desc_m.group(1), 360)
        start_cmd = ["uv", "run", name]

    for hint, overlap_msg in _BUILTIN_OVERLAP_HINTS.items():
        if hint in name.lower() or hint in desc.lower():
            warnings.append(overlap_msg)
    if postinstall_scripts:
        warnings.append(
            f"This project defines install scripts ({', '.join(postinstall_scripts)}); nothing runs before your approval."
        )
    if needs_this_pc:
        warnings.append("Uses local Windows/PC programs — runs as This PC (not shut in).")

    kit_id = _safe_id(name)
    reach_pc = "this_pc" if needs_this_pc else "sealed"
    if is_mcp:
        entrypoint_ready = True
        if len(start_cmd) >= 2 and start_cmd[0] == "node":
            from ..tools.base import _network_spelling
            from .script_tools import is_unsafe_path_spelling

            raw_ep = str(start_cmd[1] or "").strip()
            ep_p = Path(raw_ep) if raw_ep else None
            if (
                not raw_ep
                or _network_spelling(raw_ep)
                or raw_ep.startswith(("/", "\\"))
                or (ep_p is not None and (ep_p.is_absolute() or bool(ep_p.drive)))
                or bool(is_unsafe_path_spelling(raw_ep))
            ):
                entrypoint_ready = False
                warnings.append(
                    f"Entrypoint '{_clean_text(raw_ep, 80)}' is not a safe relative path inside this project."
                )
            else:
                # Walk relative entrypoint segments strictly top-down from folder
                # before touching any child segment so a directory junction/symlink
                # (e.g. jdir/evil.js) is refused before lstat'ing inside it (C14-A5).
                link_bad = False
                cur = folder
                for part in Path(raw_ep).parts:
                    if part in ("", "."):
                        continue
                    if part == "..":
                        link_bad = True
                        break
                    cur = cur / part
                    if is_link_or_junction(cur):
                        link_bad = True
                        break
                if link_bad:
                    entrypoint_ready = False
                    warnings.append(
                        f"Entrypoint '{_clean_text(raw_ep, 80)}' is a symbolic link or junction and was refused."
                    )
                else:
                    ep_cand = folder / raw_ep
                    ep = ep_cand.resolve()
                    if not pathcase.within(ep, folder.resolve()) or not ep.is_file():
                        entrypoint_ready = False
                        warnings.append(
                            f"Entrypoint '{_clean_text(raw_ep, 80)}' was not found yet (build the project before switching it on)."
                        )
        elif not start_cmd:
            entrypoint_ready = False
            warnings.append("Could not determine a start command from package.json or pyproject.toml.")
        manifest: dict[str, Any] = {
            "contract": CONTRACT,
            "id": kit_id,
            "name": name,
            "version": version,
            "description": desc,
            "source": {"kind": "folder", "address": folder.name, "revision": version},
            "reach": {"pc": reach_pc},
            "logins": "own" if needs_this_pc else "vault",
            "units": [{"kind": "extension", "name": kit_id, "path": f"extensions/{kit_id}.json"}],
        }
        return {
            "target": str(folder),
            "detected_kind": "mcp_repo",
            "supported": bool(start_cmd),
            "id": kit_id,
            "name": name,
            "what_it_is": f"Extension project ({desc}).",
            "gives": ["New tools in chat and agents"],
            "needs": needs,
            "installs_packages": installs_packages,
            "start_command": start_cmd,
            "entrypoint_ready": entrypoint_ready,
            "reach": {"level": reach_pc, "hosts": []},
            "logins": "own" if needs_this_pc else "vault",
            "warnings": warnings,
            "refusal_reason": "" if start_cmd else "Could not work out how to start this extension from package.json or pyproject.toml.",
            "manifest": manifest if start_cmd else None,
        }

    # Read-only project introspector for local projects with OpenAPI specs,
    # @tool scripts, or HTML screens (executes nothing).
    try:
        from .scaffold import scaffold_project_plugin

        scaf = scaffold_project_plugin(folder)
    except Exception:  # noqa: BLE001
        scaf = None
    if isinstance(scaf, dict) and scaf.get("has_rich_surfaces") and scaf.get("valid"):
        scaf_manifest = scaf["manifest"]
        scaf_reach = scaf_manifest.get("reach") or {}
        scaf_hosts = list(scaf_reach.get("places") or [])
        scaf_level = "may_reach" if scaf_hosts else str(scaf_reach.get("pc") or "sealed")
        gives_list: list[str] = []
        det = scaf.get("detected") or {}
        if det.get("openapi"):
            gives_list.append(f"{len(det['openapi'])} OpenAPI web service(s)")
        if det.get("script_tools"):
            t_count = sum(len(s.get("tools") or []) for s in det["script_tools"])
            gives_list.append(f"{t_count} custom script tool(s)")
        if det.get("mcp"):
            gives_list.append(f"{len(det['mcp'])} MCP extension(s)")
        if det.get("screens"):
            gives_list.append(f"{len(det['screens'])} saved HTML screen(s)")
        if det.get("skills"):
            gives_list.append(f"{len(det['skills'])} skill(s)")
        return {
            "target": str(folder),
            "detected_kind": "project_plugin",
            "supported": True,
            "id": str(scaf["id"]),
            "name": str(scaf["name"]),
            "what_it_is": str(scaf["summary"]),
            "gives": gives_list or [f"{len(scaf_manifest.get('units') or [])} detected part(s)"],
            "needs": needs,
            "installs_packages": installs_packages,
            "reach": {"level": scaf_level, "hosts": scaf_hosts},
            "logins": str(scaf_manifest.get("logins") or "none"),
            "warnings": warnings + list(scaf.get("warnings") or []),
            "scaffold": scaf,
            "manifest": scaf_manifest,
        }

    if pkg_json.is_file() or pyproject.is_file():
        return {
            "target": str(folder),
            "detected_kind": "cli_repo",
            "supported": False,
            "id": kit_id,
            "name": name,
            "what_it_is": f"Command-line project ({desc}).",
            "gives": ["Bounded command tools wrapped from this project"],
            "needs": needs,
            "installs_packages": installs_packages,
            "start_command": start_cmd,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": warnings,
            "refusal_reason": "Command-line projects that are not extensions cannot be plugged in automatically yet.",
            "manifest": None,
        }

    # Otherwise treat a plain folder of files as a knowledge / memory base folder!
    file_count = sum(1 for p in folder.iterdir() if p.is_file())
    manifest = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": folder.name,
        "version": "1.0.0",
        "description": f"Folder knowledge base ({file_count} files).",
        "source": {"kind": "folder", "address": folder.name, "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "memory_base", "name": kit_id, "path": f"memory/{kit_id}.json"}],
    }
    return {
        "target": str(folder),
        "detected_kind": "memory_folder",
        "supported": True,
        "id": kit_id,
        "name": folder.name,
        "what_it_is": f"Local folder with {file_count} files (can be added as a searchable memory base).",
        "gives": ["Knowledge: Jarvis can look things up in this folder"],
        "needs": [],
        "installs_packages": 0,
        "reach": {"level": "sealed", "hosts": []},
        "logins": "none",
        "warnings": [],
        "manifest": manifest,
    }


def _inspect_github_url(url: str) -> dict[str, Any]:
    clean = url.strip().rstrip("/")
    if not _GITHUB_RX.fullmatch(clean):
        return {
            "target": url,
            "detected_kind": "invalid_github_url",
            "supported": False,
            "id": "p-github",
            "name": clean,
            "what_it_is": "Not a clean GitHub repository address.",
            "gives": [],
            "needs": [],
            "installs_packages": 0,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": [],
            "refusal_reason": "Give a plain GitHub project address like https://github.com/owner/repo (no branch or credentials).",
            "manifest": None,
        }
    parts = clean.split("/")
    owner, repo = parts[-2], parts[-1]
    kit_id = _safe_id(repo)
    warnings: list[str] = []
    for hint, msg in _BUILTIN_OVERLAP_HINTS.items():
        if hint in repo.lower():
            warnings.append(msg)
    needs_this_pc = any(h in repo.lower() for h in _WINDOWS_DESKTOP_HINTS)
    if needs_this_pc:
        warnings.append("Appears to work with a Windows desktop program — runs as This PC (not shut in).")
    is_mcp = "mcp" in repo.lower()
    return {
        "target": clean,
        "detected_kind": "mcp_repo" if is_mcp else "github_repo",
        "supported": False,
        "id": kit_id,
        "name": repo,
        "owner": owner,
        "what_it_is": (
            f"GitHub extension repository ({owner}/{repo}). Nothing is downloaded or run."
            if is_mcp
            else f"GitHub repository ({owner}/{repo}). Nothing is downloaded or run."
        ),
        "gives": ["New tools in chat and agents" if is_mcp else "Skills or extensions once cloned locally"],
        "needs": ["Local clone on this PC (or import a skill on Skills)"],
        "installs_packages": 0,
        "reach": {"level": "this_pc" if needs_this_pc else "sealed", "hosts": []},
        "logins": "own" if needs_this_pc else "vault",
        "warnings": warnings,
        "refusal_reason": "Direct GitHub repo installs are not wired yet. Clone this repository to a folder on this PC and paste its folder path here, or import a skill on Skills.",
        "manifest": None,
        "github": {"owner": owner, "repo": repo, "url": clean},
    }


def _local_target_policy_refusal(path: Path, platform: Any = None) -> str:
    """Enforce fs_policy (protected roots + readable_folders) and Client Wall
    before reading any local file or folder in ``inspect_target``. Fails closed."""
    from ..core.fs_policy import fs_read_ok, is_protected_path

    try:
        if is_protected_path(path):
            return "That path is protected and cannot be inspected here."
        ok, why = fs_read_ok(str(path))
        if not ok:
            return why or "That path is not readable under the current folder permissions."
    except Exception:  # noqa: BLE001 — fail closed
        return "That path could not be checked against folder permissions."

    try:
        from ..workmap.clients import store as client_store, wall

        if not wall.on_owner_screen():
            turn = wall.current()
            if not getattr(turn, "ok", True):
                return "The Client Wall could not be verified for this path."
            engine = getattr(platform, "engine", None)
            strict = bool(
                getattr(turn, "outside", False)
                or getattr(turn, "owner", None) is not None
                or getattr(turn, "spans", False)
            )
            cmap = None
            if engine is not None:
                cmap = client_store.load_wall_map(engine)
                if not isinstance(cmap, client_store.ClientMap):
                    return "The Client Wall could not be verified for this path."
            elif strict:
                cmap = client_store.EMPTY_MAP
            if cmap is not None:
                parent_str = str(path.parent) if path.parent != path else str(path)
                cand_str = str(path)
                if (
                    not wall.may_tell(turn, cmap, folder=parent_str, title=path.name, files=[cand_str])
                    or not wall.may_tell(turn, cmap, folder=cand_str, title=path.name, files=[cand_str])
                ):
                    return "That path belongs to a client protected by the Client Wall."
    except Exception:  # noqa: BLE001 — fail closed
        return "The Client Wall could not be verified for this path."
    return ""


def inspect_target(target: str, platform: Any = None) -> dict[str, Any]:
    """Inspect any user-provided target (app name, local file/folder, GitHub
    URL, OpenAPI file) read-only and return one plain-English card."""
    raw = str(target or "").strip()
    if not raw:
        return {
            "target": "",
            "detected_kind": "empty",
            "supported": False,
            "id": "",
            "name": "",
            "what_it_is": "Nothing was entered.",
            "gives": [],
            "needs": [],
            "installs_packages": 0,
            "reach": {"level": "sealed", "hosts": []},
            "logins": "none",
            "warnings": [],
            "refusal_reason": "Enter an app name, GitHub address, folder path, or file path.",
            "manifest": None,
        }

    # 1. Exact curated Directory / HOSTED match first.
    cat_hit = _match_catalog_app(raw)
    if cat_hit is not None:
        return cat_hit

    # 2. Local file or folder path (never executes anything; text-check UNC/SMB/NUL BEFORE any stat!).
    low = raw.lower()
    if not (low.startswith("https://") or low.startswith("http://")):
        from .script_tools import has_link_or_junction_ancestor, is_unsafe_path_spelling

        unsafe_why = is_unsafe_path_spelling(raw)
        if unsafe_why:
            return {
                "target": raw,
                "detected_kind": "unsafe_path",
                "supported": False,
                "id": "",
                "name": raw[:80],
                "what_it_is": "Refused unsafe or network path.",
                "gives": [],
                "needs": [],
                "installs_packages": 0,
                "reach": {"level": "sealed", "hosts": []},
                "logins": "none",
                "warnings": [],
                "refusal_reason": unsafe_why,
                "manifest": None,
            }
        p = Path(raw).expanduser()
        looks_like_path = (
            p.is_absolute()
            or "/" in raw
            or "\\" in raw
            or raw.startswith("~")
            or p.exists()
        )
        if looks_like_path:
            if has_link_or_junction_ancestor(p):
                return {
                    "target": raw,
                    "detected_kind": "unsafe_path",
                    "supported": False,
                    "id": "",
                    "name": p.name[:80],
                    "what_it_is": "Refused symbolic link or junction path.",
                    "gives": [],
                    "needs": [],
                    "installs_packages": 0,
                    "reach": {"level": "sealed", "hosts": []},
                    "logins": "none",
                    "warnings": [],
                    "refusal_reason": "Symbolic links and directory junctions are refused.",
                    "manifest": None,
                }
            policy_why = _local_target_policy_refusal(p, platform=platform)
            if policy_why:
                return {
                    "target": raw,
                    "detected_kind": "unsafe_path",
                    "supported": False,
                    "id": "",
                    "name": p.name[:80],
                    "what_it_is": "Refused protected or disallowed local path.",
                    "gives": [],
                    "needs": [],
                    "installs_packages": 0,
                    "reach": {"level": "sealed", "hosts": []},
                    "logins": "none",
                    "warnings": [],
                    "refusal_reason": policy_why,
                    "manifest": None,
                }
            if p.exists():
                if p.is_file():
                    return _inspect_local_file(p)
                if p.is_dir():
                    return _inspect_local_folder(p)

    # 3. GitHub URL.
    if low.startswith("https://github.com/") or low.startswith("http://github.com/"):
        return _inspect_github_url(raw.replace("http://", "https://", 1))

    # 4. Other HTTPS address (remote service / OpenAPI).
    if low.startswith("https://"):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        kit_id = _safe_id(host.split(".")[0] if host else "web-service")
        return {
            "target": raw,
            "detected_kind": "remote_service",
            "supported": False,
            "id": kit_id,
            "name": host or raw,
            "what_it_is": f"Remote web address ({host}).",
            "gives": ["Web service calls limited strictly to this host"],
            "needs": ["An OpenAPI (.json/.yaml) file or manual setup in Connections"],
            "installs_packages": 0,
            "reach": {"level": "may_reach", "hosts": [host] if host else []},
            "logins": "vault",
            "warnings": [],
            "refusal_reason": "Paste a local OpenAPI (.json/.yaml) file path here, or add this address under Settings › Connections.",
            "manifest": None,
        }

    return {
        "target": raw,
        "detected_kind": "unknown",
        "supported": False,
        "id": _safe_id(raw),
        "name": _clean_text(raw, 80),
        "what_it_is": f"Could not find a local path, GitHub address, or curated app matching '{_clean_text(raw, 60)}'.",
        "gives": [],
        "needs": [],
        "installs_packages": 0,
        "reach": {"level": "sealed", "hosts": []},
        "logins": "none",
        "warnings": [],
        "refusal_reason": "Try an app name from the Directory, a full GitHub repository URL, or an existing file or folder on this PC.",
        "manifest": None,
    }


__all__ = [
    "inspect_openapi_spec",
    "inspect_target",
]
