"""Read-only local project introspector & ``plugin.json`` scaffolder (v1.806.0).

Given any local project folder (e.g. a FastAPI, Node, MCP, CLI, or HTML app):
* Executes ZERO code and installs ZERO packages.
* Bounds directory traversal (prunes ``.git``, ``node_modules``, ``.venv``,
  ``dist``, ``build``, ``.next``, ``__pycache__``) and refuses symlinks.
* Detects OpenAPI specs (``openapi.json``/``.yaml``/``.yml``, ``swagger.*``),
  MCP server entrypoints (``mcp.json``, ``package.json``, ``pyproject.toml``),
  Python ``@tool``/``@jarvis_tool`` or sidecar ``.tool.json`` scripts (via
  :mod:`kits.script_tools`, strictly AST/static), HTML screen files, skills,
  and workflows.
* Emits a contract-valid ``plugin.json`` (:func:`kits.contract.validate_manifest`
  passes with 0 refusals) plus a plain-English preview summary.
* :func:`write_project_plugin_manifest` writes ``plugin.json`` ONLY when
  explicitly confirmed, refusing traversal, symlinks, and invalid manifests.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from ..core import pathcase
from .contract import (
    CONTRACT,
    PLACES_MAX,
    RESERVED_SEGMENTS,
    UNITS_MAX,
    _ID_RX,
    _PLACE_RX,
    _VERSION_RX,
    validate_manifest,
)
from .script_tools import (
    SCRIPT_EXTENSIONS,
    has_link_or_junction_ancestor,
    inspect_script,
    is_link_or_junction,
    is_unsafe_path_spelling,
)

MAX_WALK_DEPTH = 3
MAX_WALK_FILES = 300
MAX_READ_BYTES = 512 * 1024


def _read_bytes_capped(path: Path, limit: int) -> bytes:
    """Read at most *limit* bytes from *path* without loading the full file into RAM."""
    with path.open("rb") as fh:
        return fh.read(limit)


def _read_text_capped(path: Path, limit: int) -> str:
    """Read and UTF-8 decode at most *limit* bytes from *path*."""
    return _read_bytes_capped(path, limit).decode("utf-8", errors="replace")

_PRUNE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".next",
        "dist",
        "build",
        "coverage",
        "target",
        ".turbo",
    }
)
_OPENAPI_FILENAMES: frozenset[str] = frozenset(
    {"openapi.json", "openapi.yaml", "openapi.yml", "swagger.json", "swagger.yaml", "swagger.yml"}
)
_MCP_CONFIG_FILENAMES: frozenset[str] = frozenset({"mcp.json", ".mcp.json"})
_HTML_SUFFIXES: frozenset[str] = frozenset({".html", ".htm"})
_WINDOWS_HINTS = ("pywin32", "win32com", "comtypes", "quickbooks", "qbxml", "winrt", "edge-js")


def _safe_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug or not slug[0].isalpha():
        slug = f"p-{slug}" if slug else "p-project"
    slug = slug[:40].rstrip("-")
    while len(slug) < 3:
        slug += "0"
    if not _ID_RX.fullmatch(slug) or slug in RESERVED_SEGMENTS:
        slug = "p-project"
    return slug


def _safe_segment(raw: str, fallback: str = "item") -> str:
    seg = re.sub(r"[^A-Za-z0-9_-]+", "-", str(raw or "")).strip(".-_")
    if not seg or not seg[0].isalnum():
        seg = f"{fallback}-{seg}" if seg else fallback
    seg = seg[:40].rstrip(".")
    if seg.lower() in RESERVED_SEGMENTS or not seg:
        seg = f"{fallback}-item"
    return seg


def _clean_text(text: str, limit: int = 360) -> str:
    cleaned = "".join(ch if (ch >= " " or ch in "\n\t") else " " for ch in str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


def _validate_folder(folder: Path | str) -> Path:
    raw = str(folder or "").strip()
    why = is_unsafe_path_spelling(raw)
    if why:
        raise ValueError(why)
    p = Path(raw).expanduser()
    if has_link_or_junction_ancestor(p):
        raise ValueError("Symbolic link and junction folders are refused.")
    if not p.exists() or not p.is_dir():
        raise FileNotFoundError(f"Project folder '{p}' does not exist.")
    resolved = p.resolve()
    if resolved == resolved.parent:
        raise ValueError("A filesystem root folder cannot be scaffolded as a project.")
    return resolved


def _bounded_walk(root: Path) -> list[Path]:
    """Walk *root* up to ``MAX_WALK_DEPTH`` and ``MAX_WALK_FILES``, skipping symlinks, junctions & build dirs."""
    files: list[Path] = []
    root_resolved = root.resolve()

    def _visit(directory: Path, depth: int) -> None:
        if depth > MAX_WALK_DEPTH or len(files) >= MAX_WALK_FILES:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda x: x.name.casefold())
        except OSError:
            return
        for entry in entries:
            if len(files) >= MAX_WALK_FILES:
                return
            if is_link_or_junction(entry):
                continue
            name = entry.name
            if entry.is_dir():
                if name in _PRUNE_DIRS or name.startswith("."):
                    continue
                _visit(entry, depth + 1)
            elif entry.is_file():
                resolved = entry.resolve()
                if pathcase.within(resolved, root_resolved):
                    files.append(resolved)

    _visit(root, 0)
    return files


def _read_openapi(path: Path) -> dict[str, Any] | None:
    try:
        raw = _read_bytes_capped(path, MAX_READ_BYTES)
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace")
    try:
        doc = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")):
        return None

    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    title = _clean_text(str(info.get("title") or path.stem), 80)
    version = str(info.get("version") or "1.0.0").strip()
    if not _VERSION_RX.fullmatch(version):
        version = "1.0.0"

    hosts: list[str] = []
    base_url = ""
    servers = doc.get("servers") if isinstance(doc.get("servers"), list) else []
    for srv in servers:
        if isinstance(srv, dict) and isinstance(srv.get("url"), str) and srv["url"].strip():
            if not base_url:
                base_url = srv["url"].strip()
            h = (urlparse(srv["url"]).hostname or "").lower()
            if h and _PLACE_RX.fullmatch(h) and h not in hosts:
                hosts.append(h)

    paths_obj = doc.get("paths") if isinstance(doc.get("paths"), dict) else {}
    read_ops = 0
    write_ops = 0
    for methods in paths_obj.values():
        if not isinstance(methods, dict):
            continue
        for m in methods:
            ml = str(m).lower()
            if ml in ("get", "head", "options"):
                read_ops += 1
            elif ml in ("post", "put", "patch", "delete"):
                write_ops += 1

    return {
        "file": str(path),
        "title": title,
        "version": version,
        "base_url": base_url,
        "hosts": hosts[:PLACES_MAX],
        "read_ops": read_ops,
        "write_ops": write_ops,
    }


def _detect_mcp(root: Path, files: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, str]], bool]:
    """Detect MCP server entrypoints & required programs without executing anything."""
    mcp_entries: list[dict[str, Any]] = []
    programs: list[dict[str, str]] = []
    needs_this_pc = False

    def _add_program(prog: str) -> None:
        if not any(p["name"].lower() == prog.lower() for p in programs):
            programs.append({"name": prog})

    # 1. mcp.json / .mcp.json
    for cfg_name in _MCP_CONFIG_FILENAMES:
        cfg_path = root / cfg_name
        if not is_link_or_junction(cfg_path) and cfg_path.is_file():
            try:
                data = json.loads(_read_text_capped(cfg_path, MAX_READ_BYTES))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                servers = data.get("mcpServers") or data.get("servers")
                if isinstance(servers, dict):
                    for sname, scfg in servers.items():
                        if not isinstance(scfg, dict):
                            continue
                        cmd = str(scfg.get("command") or "").strip()
                        args = [str(a) for a in (scfg.get("args") or []) if isinstance(a, (str, int, float))]
                        raw_url = str(scfg.get("url") or "").strip()
                        mcp_entries.append(
                            {
                                "name": _clean_text(str(sname), 80),
                                "transport": "http" if raw_url else "stdio",
                                "command": cmd,
                                "args": args,
                                "url": raw_url if raw_url.startswith(("http://", "https://")) else "",
                                "source_file": str(cfg_path),
                            }
                        )
                        if cmd and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", Path(cmd).name):
                            _add_program(Path(cmd).name)

    # 2. package.json
    pkg_path = root / "package.json"
    if not is_link_or_junction(pkg_path) and pkg_path.is_file():
        try:
            pkg = json.loads(_read_text_capped(pkg_path, MAX_READ_BYTES))
        except (OSError, ValueError):
            pkg = None
        if isinstance(pkg, dict):
            deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
            dep_str = " ".join(str(k).lower() for k in deps)
            desc = str(pkg.get("description") or "")
            if any(h in dep_str or h in desc.lower() for h in _WINDOWS_HINTS):
                needs_this_pc = True
            if "@modelcontextprotocol/sdk" in dep_str or "mcp" in str(pkg.get("name") or "").lower():
                _add_program("node")
                bin_field = pkg.get("bin")
                entry_arg = ""
                if isinstance(bin_field, str):
                    entry_arg = bin_field
                elif isinstance(bin_field, dict) and bin_field:
                    entry_arg = str(next(iter(bin_field.values())))
                elif isinstance(pkg.get("main"), str):
                    entry_arg = str(pkg["main"])
                if not any(e.get("source_file") == str(pkg_path) for e in mcp_entries):
                    mcp_entries.append(
                        {
                            "name": _clean_text(str(pkg.get("name") or root.name), 80),
                            "transport": "stdio",
                            "command": "node",
                            "args": [entry_arg] if entry_arg else [],
                            "source_file": str(pkg_path),
                        }
                    )

    # 3. pyproject.toml
    pyproject = root / "pyproject.toml"
    if not is_link_or_junction(pyproject) and pyproject.is_file():
        try:
            raw_py = _read_text_capped(pyproject, MAX_READ_BYTES)
        except OSError:
            raw_py = ""
        low = raw_py.lower()
        if any(h in low for h in _WINDOWS_HINTS):
            needs_this_pc = True
        if "fastmcp" in low or '"mcp' in low or "'mcp" in low:
            _add_program("python")
            name_m = re.search(r'^\s*name\s*=\s*"([^"]+)"', raw_py, re.MULTILINE)
            proj_name = _clean_text(name_m.group(1), 80) if name_m else root.name
            mcp_entries.append(
                {
                    "name": proj_name,
                    "transport": "stdio",
                    "command": "uv",
                    "args": ["run", proj_name],
                    "source_file": str(pyproject),
                }
            )

    # 4. Standalone stdio MCP Python/JS scripts named *mcp*.py / *mcp*.js
    if not mcp_entries:
        for f in files:
            low_name = f.name.lower()
            if "mcp" in low_name and f.suffix.lower() in (".py", ".js", ".mjs"):
                try:
                    snippet = _read_text_capped(f, 4096)
                except OSError:
                    continue
                if "FastMCP" in snippet or "Server(" in snippet or "McpServer" in snippet:
                    prog = "python" if f.suffix.lower() == ".py" else "node"
                    _add_program(prog)
                    rel = f.relative_to(root).as_posix()
                    mcp_entries.append(
                        {
                            "name": _clean_text(f.stem, 80),
                            "transport": "stdio",
                            "command": prog,
                            "args": [rel],
                            "source_file": str(f),
                        }
                    )

    return mcp_entries, programs, needs_this_pc


def scaffold_project_plugin(folder: Path | str, *, name: str = "") -> dict[str, Any]:
    """Read-only project introspector producing a contract-valid ``plugin.json`` preview.

    Executes ZERO code from *folder* and writes NOTHING to disk.
    """
    root = _validate_folder(folder)
    files = _bounded_walk(root)

    display_name = _clean_text(name or root.name, 80) or "Local Project"
    kit_id = _safe_id(display_name)
    version = "1.0.0"
    description = f"Scaffolded from local project folder {root.name}."

    # Extract name/version/description hints from package.json / pyproject.toml (read-only).
    pkg_path = root / "package.json"
    if not is_link_or_junction(pkg_path) and pkg_path.is_file():
        try:
            pkg = json.loads(_read_text_capped(pkg_path, MAX_READ_BYTES))
            if isinstance(pkg, dict):
                if not name and pkg.get("name"):
                    pkg_clean = _clean_text(str(pkg["name"]), 80)
                    if pkg_clean:
                        display_name = pkg_clean
                        kit_id = _safe_id(display_name)
                if pkg.get("description"):
                    pkg_desc = _clean_text(str(pkg["description"]), 360)
                    if pkg_desc:
                        description = pkg_desc
                v = str(pkg.get("version") or "").strip()
                if _VERSION_RX.fullmatch(v):
                    version = v
        except (OSError, ValueError):
            pass

    openapi_found: list[dict[str, Any]] = []
    script_tools_found: list[dict[str, Any]] = []
    screens_found: list[dict[str, Any]] = []
    skills_found: list[dict[str, Any]] = []
    warnings: list[str] = []
    hosts: list[str] = []

    def _add_host(h: str) -> None:
        hl = h.strip().lower()
        if hl and _PLACE_RX.fullmatch(hl) and hl not in hosts and len(hosts) < PLACES_MAX:
            hosts.append(hl)

    # 1. Detect OpenAPI specs, @tool scripts, HTML screens, and skills.
    for f in files:
        lname = f.name.lower()
        suffix = f.suffix.lower()
        rel = f.relative_to(root).as_posix()

        if lname in _OPENAPI_FILENAMES or (
            suffix in (".json", ".yaml", ".yml") and ("openapi" in lname or "swagger" in lname)
        ):
            oa = _read_openapi(f)
            if oa is not None:
                oa["rel"] = rel
                openapi_found.append(oa)
                for h in oa["hosts"]:
                    _add_host(h)
            continue

        if lname == "skill.md":
            skills_found.append({"file": str(f), "rel": rel, "name": f.parent.name})
            continue

        if suffix in _HTML_SUFFIXES:
            try:
                snippet = _read_text_capped(f, 8192)
            except OSError:
                snippet = ""
            tm = re.search(r"<title[^>]*>(.*?)</title>", snippet, re.IGNORECASE | re.DOTALL)
            title = _clean_text(tm.group(1) if tm else f.stem, 80) or f.stem
            screens_found.append({"file": str(f), "rel": rel, "title": title})
            continue

        if suffix in SCRIPT_EXTENSIONS:
            insp = inspect_script(f, root=root)
            if insp.get("refusals"):
                warnings.append(f"Skipped {rel}: {'; '.join(insp['refusals'])}")
            elif insp.get("tools"):
                script_tools_found.append(
                    {
                        "file": str(f),
                        "rel": rel,
                        "runtime": insp["runtime"],
                        "tools": insp["tools"],
                        "reach_hosts": insp["reach_hosts"],
                        "sidecar_path": insp.get("sidecar_path"),
                    }
                )
                for h in insp.get("reach_hosts") or []:
                    _add_host(h)

    # 2. Detect MCP servers & required programs.
    mcp_found, programs, needs_this_pc = _detect_mcp(root, files)
    if script_tools_found:
        for st in script_tools_found:
            rt = st["runtime"]
            prog = "python" if rt == "python" else ("node" if rt == "node" else "")
            if prog and not any(p["name"].lower() == prog for p in programs):
                programs.append({"name": prog})

    # 3. Assemble deduplicated contract-valid units & source mapping (capped at UNITS_MAX).
    units: list[dict[str, Any]] = []
    unit_sources: dict[str, str] = {}
    used_paths: set[str] = set()
    units_capped = False

    def _rel_source(source_file: str) -> str:
        try:
            src_p = Path(source_file).resolve()
            if src_p == root:
                return "."
            if pathcase.within(src_p, root):
                return src_p.relative_to(root).as_posix()
        except (OSError, ValueError):
            pass
        return ""

    def _add_unit(
        kind: str,
        unit_name: str,
        folder_prefix: str,
        ext: str,
        source_file: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        nonlocal units_capped
        if len(units) >= UNITS_MAX:
            units_capped = True
            return
        seg = _safe_segment(unit_name, kind)
        candidate = f"{folder_prefix}/{seg}{ext}"
        idx = 2
        while candidate.lower() in used_paths:
            candidate = f"{folder_prefix}/{seg}-{idx}{ext}"
            idx += 1
        used_paths.add(candidate.lower())
        unit_obj: dict[str, Any] = {
            "kind": kind,
            "name": _clean_text(unit_name, 80) or seg,
            "path": candidate,
        }
        rel_src = _rel_source(source_file)
        if rel_src:
            unit_obj["x-source"] = rel_src
        if extra:
            for ek, ev in extra.items():
                if str(ek).startswith("x-") and ev is not None:
                    unit_obj[str(ek)] = ev
        units.append(unit_obj)
        unit_sources[candidate] = source_file

    for sk in skills_found:
        _add_unit("skill", sk["name"], "skills", "", sk["file"])
    for st in script_tools_found:
        stem = Path(st["file"]).stem
        _add_unit("tool", stem, "tools", ".json", st["file"])
    for oa in openapi_found:
        _add_unit("web_service", oa["title"], "services", ".json", oa["file"])
    for mcp in mcp_found:
        mcp_extra: dict[str, Any] = {
            "x-transport": str(mcp.get("transport") or "stdio"),
        }
        if mcp.get("command"):
            mcp_extra["x-command"] = str(mcp["command"])
        if mcp.get("args"):
            mcp_extra["x-args"] = [str(a) for a in mcp["args"]]
        if mcp.get("url"):
            mcp_extra["x-url"] = str(mcp["url"])
        _add_unit("extension", mcp["name"], "extensions", ".json", mcp["source_file"], extra=mcp_extra)
    for scr in screens_found[:10]:
        _add_unit("screen", scr["title"], "screens", ".html", scr["file"])
    if units_capped:
        warnings.append(f"Manifest unit list was capped at {UNITS_MAX} parts.")

    has_rich_surfaces = bool(units)
    if not units:
        # Contract requires >= 1 unit: fall back to a read-only folder memory base.
        _add_unit("memory_base", display_name, "memory", ".json", str(root))

    reach: dict[str, Any] = {"pc": "this_pc" if needs_this_pc else "sealed"}
    if hosts:
        reach["places"] = hosts[:PLACES_MAX]

    logins = "vault" if (openapi_found or mcp_found) else "none"
    manifest: dict[str, Any] = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": display_name,
        "version": version,
        "description": description,
        "source": {"kind": "folder", "address": root.name, "revision": version},
        "reach": reach,
        "logins": logins,
        "units": units,
    }
    if programs:
        manifest["needs"] = {"programs": programs[:50]}

    refusals = validate_manifest(manifest)

    # Plain-English preview summary (canon vocabulary only).
    parts_desc: list[str] = []
    if openapi_found:
        total_ops = sum(o["read_ops"] + o["write_ops"] for o in openapi_found)
        parts_desc.append(f"{len(openapi_found)} OpenAPI description(s) ({total_ops} operations)")
    if mcp_found:
        parts_desc.append(f"{len(mcp_found)} MCP extension entrypoint(s)")
    if script_tools_found:
        tool_count = sum(len(s["tools"]) for s in script_tools_found)
        parts_desc.append(f"{tool_count} custom script tool(s) across {len(script_tools_found)} file(s)")
    if screens_found:
        parts_desc.append(f"{len(screens_found)} HTML screen file(s)")
    if skills_found:
        parts_desc.append(f"{len(skills_found)} skill file(s)")

    if parts_desc:
        summary = (
            f"Inspected '{display_name}' without running any code. Found: "
            + ", ".join(parts_desc)
            + f". Draft manifest declares {len(units)} part(s)."
        )
    else:
        summary = (
            f"Inspected '{display_name}' without running any code. No OpenAPI specs, MCP servers, "
            "custom script tools, or HTML screens were found; prepared a searchable memory base manifest."
        )

    return {
        "folder": str(root),
        "id": kit_id,
        "name": display_name,
        "version": version,
        "valid": len(refusals) == 0,
        "refusals": [r.as_pair() for r in refusals],
        "summary": summary,
        "has_rich_surfaces": has_rich_surfaces,
        "detected": {
            "openapi": openapi_found,
            "mcp": mcp_found,
            "script_tools": script_tools_found,
            "screens": screens_found[:10],
            "skills": skills_found,
        },
        "unit_sources": unit_sources,
        "units": list(units),
        "warnings": warnings,
        "manifest": manifest,
    }


def write_project_plugin_manifest(
    folder: Path | str,
    manifest: dict[str, Any],
    *,
    overwrite: bool = False,
) -> Path:
    """Write a validated ``plugin.json`` into *folder* when explicitly confirmed.

    Refuses symlinks, path traversal, existing files (unless ``overwrite=True``),
    and any manifest that fails :func:`kits.contract.validate_manifest`.
    """
    root = _validate_folder(folder)
    refusals = validate_manifest(manifest)
    if refusals:
        codes = ", ".join(f"{r.where or '/'}:{r.code}" for r in refusals[:5])
        raise ValueError(f"Manifest failed contract validation ({codes}).")

    target = root / "plugin.json"
    if is_link_or_junction(target):
        raise ValueError("Refused: target plugin.json is a symbolic link or junction.")
    if target.exists() and not overwrite:
        raise ValueError("A plugin.json file already exists in this folder.")
    resolved = target.resolve()
    if not pathcase.within(resolved, root):
        raise ValueError("Refused: target path escapes the project folder.")

    tmp = root / f".plugin.json.{os.getpid()}.{threading.get_ident()}.tmp"
    encoded = (json.dumps(manifest, indent=2, sort_keys=False, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        tmp.write_bytes(encoded)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target


__all__ = [
    "scaffold_project_plugin",
    "write_project_plugin_manifest",
]
