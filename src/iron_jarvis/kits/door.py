"""Unified transactional plug-in add / remove / undo door (plug-in plan P1d).

Every part goes through its own existing door (hosted MCP packs, local MCP
repos, skills, workflows in SQLite, LTM memory bases, REST web services, PC
programs, saved HTML screens, and portable ``plugin.json`` bundles) inside an
all-or-nothing transaction: if any part fails, everything registered earlier in
the same call is rolled back cleanly. Remove ALWAYS moves files and snapshots
side-effects into reversible trash so Undo puts every part back byte-for-byte.
"""

from __future__ import annotations

import inspect
import ipaddress
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .inspect import inspect_target
from .lifecycle import (
    KITS_DIR,
    TRASH_DIR,
    UNDO_META_FILE,
    KitLifecycleError,
    _safe_bundle_path,
    _safe_existing_bundle_path,
    install_kit,
    remove_kit,
    restore_kit,
)
from .reach import clear_reach, get_reach, set_reach
from .scope import clear_all_scopes_for_item


MAX_KIT_FILE_BYTES = 32 * 1024 * 1024  # 32 MB ceiling per kit source/config file


def _read_bounded_kit_bytes(path: Path, limit: int = MAX_KIT_FILE_BYTES) -> bytes:
    """Read *path* up to *limit* bytes, failing closed with ``file_too_large``."""
    try:
        st_size = path.stat().st_size
    except OSError as exc:
        raise KitLifecycleError("unreadable_file", f"Could not inspect file '{path.name}'.") from exc
    if st_size > limit:
        raise KitLifecycleError(
            "file_too_large",
            f"File '{path.name}' exceeds the maximum allowed size ({limit // (1024 * 1024)} MB).",
        )
    try:
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        raise KitLifecycleError("unreadable_file", f"Could not read file '{path.name}'.") from exc
    if len(data) > limit:
        raise KitLifecycleError(
            "file_too_large",
            f"File '{path.name}' exceeds the maximum allowed size ({limit // (1024 * 1024)} MB).",
        )
    return data


_IMDS_HOSTS: frozenset[str] = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "metadata.local",
    "metadata.internal",
    "instance-data.local",
    "metadata",
    "instance-data",
    "169.254.169.254",
    "100.100.100.200",
    "fd00:ec2::254",
})
_BLOCKED_HOST_ALIASES: frozenset[str] = frozenset({
    "host.docker.internal",
    "gateway.docker.internal",
    "host.containers.internal",
})
_LOOPBACK_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "ip6-localhost",
    "ip6-loopback",
    "localhost.localdomain",
})
_EMBEDDED_V4_NETS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
)


def _control_plane_ports() -> frozenset[int]:
    ports = {8787, 8788, 8765}
    for key in (
        "IRONJARVIS_PORT",
        "IRONJARVIS_DASHBOARD_PORT",
        "IRON_PROXY_PORT",
        "IJ_DAEMON_PORT",
        "IJ_DASHBOARD_PORT",
    ):
        raw = str(os.environ.get(key) or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


_NUMERIC_LABEL_RX = re.compile(r"^(?:0x[0-9a-f]*|[0-9]+)$", re.IGNORECASE)


def _parse_lenient_ipv4(host: str) -> tuple[ipaddress.IPv4Address | None, bool]:
    """Parse WHATWG/``inet_aton`` non-canonical IPv4 spellings (decimal/hex/octal
    integers and shorthand/octal/hex dotted forms). Returns
    ``(ipv4_or_none, malformed_numeric)``."""
    if not host or ":" in host:
        return None, False
    labels = host.split(".")
    if not labels or not all(_NUMERIC_LABEL_RX.fullmatch(lbl) for lbl in labels):
        return None, False
    if len(labels) > 4:
        return None, True
    vals: list[int] = []
    for lbl in labels:
        low = lbl.lower()
        try:
            if low.startswith("0x"):
                if len(low) <= 2:
                    return None, True
                val = int(low, 16)
            elif len(low) > 1 and low.startswith("0"):
                if any(ch not in "01234567" for ch in low):
                    return None, True
                val = int(low, 8)
            else:
                val = int(low, 10)
        except ValueError:
            return None, True
        vals.append(val)
    for v in vals[:-1]:
        if v < 0 or v > 255:
            return None, True
    last_bits = 8 * (5 - len(vals))
    if vals[-1] < 0 or vals[-1] >= (1 << last_bits):
        return None, True
    acc = 0
    for v in vals[:-1]:
        acc = (acc << 8) | v
    acc = (acc << last_bits) | vals[-1]
    return ipaddress.IPv4Address(acc), False


def _validate_web_service_base_url(base_url: str, svc_name: str) -> None:
    """Reject non-HTTP(S) schemes, credentials in URL, cloud metadata/link-local
    IPs, non-canonical IPv4 spellings, unspecified/multicast IPs, and Iron
    Jarvis's own control-plane ports before registering a web service hookup
    (C14-A5)."""
    raw = str(base_url or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' has an invalid server URL.",
        ) from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' must use an http:// or https:// server URL with a host name.",
        )
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' cannot embed credentials inside its server URL.",
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' has an invalid server port.",
        ) from exc
    eff_port = port or (443 if parts.scheme.lower() == "https" else 80)
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if "%" in host:
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' has an invalid percent-encoded or zoned host name.",
        )
    bare_host = host
    if bare_host == "ipv6-literal.net" or bare_host.endswith(".ipv6-literal.net"):
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' cannot use an ipv6-literal.net host name.",
        )
    if bare_host in _BLOCKED_HOST_ALIASES or bare_host.endswith(".docker.internal"):
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' points at a blocked container host alias.",
        )
    first_label = bare_host.split(".", 1)[0]
    if bare_host in _IMDS_HOSTS or first_label in ("metadata", "instance-data"):
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' points at a blocked cloud metadata host.",
        )
    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(bare_host)
    except ValueError:
        ip = None
    if ip is None:
        lenient_ip, bad_num = _parse_lenient_ipv4(bare_host)
        if bad_num or lenient_ip is not None:
            raise KitLifecycleError(
                "unsafe_base_url",
                f"'{svc_name}' must use a standard host name or canonical IP address.",
            )
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            else:
                embedded = [x for x in (ip.sixtofour,) if x is not None]
                if ip.teredo is not None:
                    embedded.extend(ip.teredo)
                if any(ip in net for net in _EMBEDDED_V4_NETS):
                    embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
                for emb in embedded:
                    if emb.is_link_local or emb.is_multicast or emb.is_unspecified or str(emb) in _IMDS_HOSTS:
                        raise KitLifecycleError(
                            "unsafe_base_url",
                            f"'{svc_name}' points at a blocked link-local or metadata address.",
                        )
                    if emb.is_loopback and eff_port in _control_plane_ports():
                        raise KitLifecycleError(
                            "unsafe_base_url",
                            f"'{svc_name}' cannot target Iron Jarvis's own local service port.",
                        )
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or str(ip) in _IMDS_HOSTS:
            raise KitLifecycleError(
                "unsafe_base_url",
                f"'{svc_name}' points at a blocked link-local or metadata address.",
            )
        if ip.is_loopback and eff_port in _control_plane_ports():
            raise KitLifecycleError(
                "unsafe_base_url",
                f"'{svc_name}' cannot target Iron Jarvis's own local service port.",
            )
    elif (
        bare_host in _LOOPBACK_HOSTNAMES
        or bare_host.endswith(".localhost")
        or bare_host.endswith(".local")
    ) and eff_port in _control_plane_ports():
        raise KitLifecycleError(
            "unsafe_base_url",
            f"'{svc_name}' cannot target Iron Jarvis's own local service port.",
        )


def _validate_memory_folder_target(folder_target: Path, platform: Any) -> str:
    """Validate a local memory_base folder against unsafe spellings, symlinks or
    junctions, fs_policy, and Client Wall before registering it (C14-A5)."""
    from ..core.fs_policy import fs_read_ok, is_protected_path
    from .script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    why_spell = is_unsafe_path_spelling(str(folder_target))
    if why_spell:
        raise KitLifecycleError("unsafe_path", why_spell)
    if is_link_or_junction(folder_target) or has_link_or_junction_ancestor(folder_target):
        raise KitLifecycleError(
            "symlink_refused",
            "Memory base folder cannot be or traverse a symbolic link or junction.",
        )
    try:
        if is_protected_path(folder_target):
            raise KitLifecycleError(
                "unsafe_path",
                "Memory base folder cannot be inside a protected directory.",
            )
        ok, why = fs_read_ok(str(folder_target))
        if not ok:
            raise KitLifecycleError(
                "unsafe_path",
                why or "Memory base folder is not readable under the current folder permissions.",
            )
        folder_abs = str(folder_target.resolve(strict=True))
        if is_protected_path(folder_abs):
            raise KitLifecycleError(
                "unsafe_path",
                "Memory base folder cannot resolve inside a protected directory.",
            )
        ok_res, why_res = fs_read_ok(folder_abs)
        if not ok_res:
            raise KitLifecycleError(
                "unsafe_path",
                why_res or "Memory base folder is not readable under the current folder permissions.",
            )
    except KitLifecycleError:
        raise
    except Exception as exc:  # noqa: BLE001 — fail closed
        raise KitLifecycleError(
            "unsafe_path",
            "Memory base folder could not be verified.",
        ) from exc

    try:
        from ..workmap.clients import store as client_store, wall

        if not wall.on_owner_screen():
            turn = wall.current()
            if not getattr(turn, "ok", True):
                raise KitLifecycleError(
                    "client_wall_refused",
                    "The Client Wall could not be verified for this memory base folder.",
                )
            engine = getattr(platform, "engine", None)
            if engine is not None:
                cmap = client_store.load_wall_map(engine)
                if not isinstance(cmap, client_store.ClientMap):
                    raise KitLifecycleError(
                        "client_wall_refused",
                        "The Client Wall could not be verified for this memory base folder.",
                    )
                if not wall.may_tell(turn, cmap, folder=folder_abs, title=Path(folder_abs).name):
                    raise KitLifecycleError(
                        "client_wall_refused",
                        "That folder belongs to a client protected by the Client Wall.",
                    )
    except KitLifecycleError:
        raise
    except Exception as exc:  # noqa: BLE001 — fail closed
        raise KitLifecycleError(
            "client_wall_refused",
            "The Client Wall could not be verified for this memory base folder.",
        ) from exc
    return folder_abs


def _make_mcp_body(
    *,
    name: str,
    transport: str = "stdio",
    url: str = "",
    command: str = "",
    args: list[str] | None = None,
    cwd: str = "",
) -> Any:
    from ..daemon.schemas import McpServerBody

    return McpServerBody(
        name=name,
        transport=transport,
        url=url,
        command=command,
        args=list(args or []),
        cwd=cwd,
    )


def _safe_httpx_client(httpx_mod: Any, **kwargs: Any) -> Any:
    """Build an ``httpx.Client`` with ``trust_env=False`` and
    ``follow_redirects=False`` without breaking test doubles that stub
    ``httpx.Client`` with narrower signatures."""
    cls = httpx_mod.Client
    real_cls = getattr(getattr(httpx_mod, "_client", None), "Client", None)
    if real_cls is not None and cls is real_cls:
        return cls(trust_env=False, follow_redirects=False, **kwargs)
    try:
        params = inspect.signature(cls).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        extra: dict[str, Any] = {}
        if has_varkw or "trust_env" in params:
            extra["trust_env"] = False
        if has_varkw or "follow_redirects" in params:
            extra["follow_redirects"] = False
        return cls(**extra, **kwargs)
    except (TypeError, ValueError):
        return cls(**kwargs)


def _register_memory_folder(platform: Any, name: str, folder_path: str) -> str:
    """Register a local folder as a live markdown LTM source via the real store."""
    import httpx

    from ..ltm.sources import CustomSourceStore, connector_from_record

    store = CustomSourceStore(platform.engine)
    rec = store.add(name, "markdown", path=folder_path)
    try:
        conn = connector_from_record(
            rec,
            secret_resolver=platform.secrets.get,
            http_factory=lambda: _safe_httpx_client(httpx, timeout=30),
            credential_resolver=getattr(getattr(platform, "connections", None), "credential", None),
            embedder=(
                getattr(platform, "embedder", None)
                or getattr(getattr(platform, "memory", None), "embedder", None)
            ),
        )
        platform.ltm.register(conn)
    except Exception:
        store.remove(rec.name)
        raise
    return rec.name


def _unregister_memory_folder(platform: Any, name: str) -> None:
    from ..ltm.sources import CustomSourceStore

    CustomSourceStore(platform.engine).remove(name)
    ltm = getattr(platform, "ltm", None)
    if ltm is not None and hasattr(ltm, "deregister"):
        ltm.deregister(name)


def _parse_workflow_payload(raw: bytes, fallback_name: str, suffix: str) -> tuple[str, str, list[dict[str, Any]]]:
    text = raw.decode("utf-8", errors="replace")
    parsed = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("steps"), list):
        raise ValueError("Workflow file must contain a 'steps' list.")
    wf_name = str(parsed.get("name") or fallback_name).strip() or fallback_name
    wf_desc = str(parsed.get("description") or "").strip()
    steps = [dict(s) for s in parsed["steps"] if isinstance(s, dict)]
    if not steps:
        raise ValueError("Workflow file has no valid steps.")
    return wf_name, wf_desc, steps


def _rollback_side_effects(platform: Any, home: Path, effects: list[dict[str, Any]]) -> None:
    """Undo side-effects registered earlier in a failed add transaction."""
    for eff in reversed(effects):
        kind = eff.get("kind")
        try:
            if kind == "skill":
                sdir = Path(str(eff.get("dir") or ""))
                backup_raw = str(eff.get("_backup_dir") or "")
                backup = Path(backup_raw) if backup_raw else None
                if backup is not None and backup.is_dir():
                    if sdir.is_dir():
                        shutil.rmtree(sdir, ignore_errors=True)
                    shutil.copytree(backup, sdir, dirs_exist_ok=True)
                    shutil.rmtree(backup.parent if backup.name == "skill" else backup, ignore_errors=True)
                elif sdir.is_dir() and not eff.get("_existed_before"):
                    shutil.rmtree(sdir, ignore_errors=True)
                if hasattr(getattr(platform, "skills", None), "repopulate"):
                    platform.skills.repopulate(home)
            elif kind == "workflow" and getattr(platform, "engine", None) is not None:
                from ..workflows.store import WorkflowStore

                WorkflowStore(platform.engine).remove(str(eff.get("name") or ""))
            elif kind == "memory_base" and getattr(platform, "engine", None) is not None:
                _unregister_memory_folder(platform, str(eff.get("name") or ""))
            elif kind == "web_service":
                from ..integrations.hookups import remove_hookup

                remove_hookup(platform, str(eff.get("id") or ""))
            elif kind == "extension":
                from ..mcp.pack_door import remove_pack

                remove_pack(platform, str(eff.get("name") or ""))
            elif kind == "custom_tool":
                cdir = Path(str(eff.get("dir") or ""))
                written_files = list(eff.get("files") or [])
                created_dir = bool(eff.get("created_dir", False))
                for fpath in written_files:
                    p = Path(str(fpath))
                    try:
                        if p.is_file() or p.is_symlink():
                            p.unlink()
                    except OSError:
                        pass
                if cdir.is_dir():
                    try:
                        remaining = list(cdir.iterdir())
                    except OSError:
                        remaining = [cdir]
                    if not remaining:
                        try:
                            cdir.rmdir()
                        except OSError:
                            pass
                    elif created_dir and not written_files:
                        shutil.rmtree(cdir, ignore_errors=True)
                from .script_tools import reload_custom_script_tools

                reload_custom_script_tools(platform)
            elif kind == "program" and getattr(platform, "engine", None) is not None:
                from sqlmodel import select

                from ..core.db import session_scope
                from ..desktop.programs import DesktopApp, clean_path

                p_key = clean_path(eff.get("path") or "")
                with session_scope(platform.engine) as db:
                    row = db.exec(select(DesktopApp).where(DesktopApp.program_path == p_key)).first()
                    if row is not None:
                        db.delete(row)
                        db.commit()
        except Exception:  # noqa: BLE001
            pass


def add_from_target(
    platform: Any,
    target: str,
    *,
    approved: bool = False,
) -> dict[str, Any]:
    """Inspect *target* and, once ``approved=True``, install its kit and wire
    its supported parts atomically through their real existing doors."""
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

    # Curated HOSTED sign-in extensions route directly through pack_door.add_pack.
    if kind == "hosted_extension" and report.get("hosted_url"):
        from ..mcp.pack_door import PackDoorError, add_pack

        body = _make_mcp_body(
            name=str(report["catalog_id"]),
            transport="http",
            url=str(report["hosted_url"]),
        )
        try:
            add_pack(platform, body, replace=True)
        except PackDoorError as exc:
            raise KitLifecycleError("pack_error", exc.detail) from exc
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
            f"'{report['name']}' needs additional setup before it can be added.",
        )
    from .contract import valid_own_page_url

    for page_entry in manifest.get("own_pages") or []:
        page_addr = (
            str(page_entry.get("address") or "").strip()
            if isinstance(page_entry, dict)
            else str(page_entry or "").strip()
        )
        if page_addr and not valid_own_page_url(page_addr, extra_reserved_ports=_control_plane_ports()):
            raise KitLifecycleError(
                "bad_own_page",
                "An extension's own page must use an unprivileged non-reserved localhost port.",
            )

    src_path = Path(target).expanduser()
    bundle_root = src_path.parent if (kind == "kit_manifest" and src_path.is_file()) else src_path
    bundle_root_resolved = bundle_root.resolve() if bundle_root.exists() else bundle_root
    scaffold_data = report.get("scaffold") if isinstance(report.get("scaffold"), dict) else {}
    unit_sources: dict[str, str] = dict(scaffold_data.get("unit_sources") or {})
    lazy_scaffold_cache: dict[str, Any] = {}

    def _lazy_scaffold() -> dict[str, Any]:
        """Recover source mappings for local folder manifests written without x-source."""
        if "loaded" not in lazy_scaffold_cache:
            source_obj = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
            if kind == "kit_manifest" and source_obj.get("kind") == "folder" and bundle_root.is_dir():
                try:
                    from .scaffold import scaffold_project_plugin

                    lazy_scaffold_cache["data"] = scaffold_project_plugin(bundle_root)
                except Exception:  # noqa: BLE001
                    lazy_scaffold_cache["data"] = {}
            else:
                lazy_scaffold_cache["data"] = {}
            lazy_scaffold_cache["loaded"] = True
        return lazy_scaffold_cache["data"]

    def _safe_x_source(unit_obj: dict[str, Any]) -> Path | None:
        """Resolve a project-relative ``x-source`` path strictly inside ``bundle_root``."""
        raw_x = unit_obj.get("x-source")
        if not isinstance(raw_x, str) or not raw_x.strip():
            return None
        return _safe_bundle_path(bundle_root_resolved, raw_x.strip(), allow_root=True)

    def _fallback_unit_source(rel_path: str) -> Path | None:
        if rel_path in unit_sources:
            return _safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel_path])
        scaf_sources = (_lazy_scaffold().get("unit_sources") or {})
        if rel_path in scaf_sources:
            return _safe_existing_bundle_path(bundle_root_resolved, scaf_sources[rel_path])
        return None

    def _safe_read_source_bytes(candidate: Path) -> bytes:
        """Validate *candidate* is not (and does not traverse) a symbolic link
        or NTFS junction, and stays inside ``bundle_root_resolved`` when
        installing from a folder or bundle manifest, BEFORE reading (C4-A6)."""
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
        return _read_bounded_kit_bytes(resolved)

    unit_files: dict[str, bytes] = {}
    side_effects: list[dict[str, Any]] = []
    custom_tool_effect_by_dir: dict[str, dict[str, Any]] = {}
    expected_custom_tool_names: list[str] = []
    seen_skill_slugs: set[str] = set()

    try:
        for unit in manifest.get("units") or []:
            ukind = str(unit["kind"])
            rel = str(unit["path"])
            uname = str(unit.get("name") or report["name"])
            x_src = _safe_x_source(unit) if isinstance(unit, dict) else None

            if ukind == "screen":
                if x_src is not None and x_src.is_file():
                    scr_src = x_src
                elif kind == "kit_manifest":
                    direct = _safe_bundle_path(bundle_root_resolved, rel)
                    fb = _fallback_unit_source(rel)
                    scr_src = direct if direct.is_file() else (fb if fb is not None else direct)
                elif kind == "project_plugin" and rel in unit_sources:
                    scr_src = _safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel])
                else:
                    scr_src = src_path
                if not scr_src.is_file():
                    raise KitLifecycleError("missing_file", f"Screen file '{rel}' was not found.")
                unit_files[rel] = _safe_read_source_bytes(scr_src)

            elif ukind == "tool":
                from ..core import pathcase
                from .script_tools import (
                    _sidecar_path_for,
                    custom_tools_dir,
                    inspect_script,
                    is_link_or_junction,
                    reload_custom_script_tools,
                )

                if kind == "script_tool":
                    script_src_raw = str(src_path)
                elif x_src is not None and x_src.is_file():
                    script_src_raw = str(x_src)
                elif kind == "project_plugin" and rel in unit_sources:
                    script_src_raw = str(_safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel]))
                elif kind == "kit_manifest":
                    direct = _safe_bundle_path(bundle_root_resolved, rel)
                    fb = _fallback_unit_source(rel)
                    if fb is not None and fb.is_file():
                        script_src_raw = str(fb)
                    elif direct.is_file() and direct.suffix.lower() != ".json":
                        script_src_raw = str(direct)
                    else:
                        raise KitLifecycleError(
                            "missing_file",
                            f"Script source for tool '{uname}' was not found.",
                        )
                else:
                    raise KitLifecycleError(
                        "missing_file",
                        f"Script source for tool '{uname}' was not found.",
                    )
                # Static inspection FIRST (checks UNC/SMB/NUL, symlinks/junctions, grants, secrets BEFORE touching disk).
                insp = inspect_script(script_src_raw)
                if not insp.get("ok"):
                    reason = "; ".join(insp.get("refusals") or []) or "Script failed static validation."
                    raise KitLifecycleError("invalid_script", reason)
                script_src = Path(insp["path"])

                ct_root = custom_tools_dir(home)
                ct_root.mkdir(parents=True, exist_ok=True)
                dest_dir = ct_root / str(manifest["id"])
                if is_link_or_junction(dest_dir):
                    raise KitLifecycleError("symlink_refused", "Custom script destination cannot be a symbolic link or junction.")
                dest_dir_resolved = dest_dir.resolve()
                if not pathcase.within(dest_dir_resolved, ct_root.resolve()):
                    raise KitLifecycleError("path_traversal", "Custom script tool destination escaped custom-tools.")
                existed_before = dest_dir.exists()
                dest_dir.mkdir(parents=True, exist_ok=True)

                # Disambiguate colliding basenames across multiple scripts in one project_plugin.
                dest_name = script_src.name
                dest_script = dest_dir / dest_name
                if is_link_or_junction(dest_script):
                    raise KitLifecycleError(
                        "symlink_refused",
                        "Custom script file destination cannot be a symbolic link or junction.",
                    )
                if dest_script.exists():
                    idx_n = 2
                    while (
                        (dest_dir / f"{script_src.stem}_{idx_n}{script_src.suffix}").exists()
                        or is_link_or_junction(dest_dir / f"{script_src.stem}_{idx_n}{script_src.suffix}")
                    ):
                        idx_n += 1
                    dest_name = f"{script_src.stem}_{idx_n}{script_src.suffix}"
                    dest_script = dest_dir / dest_name
                if is_link_or_junction(dest_script):
                    raise KitLifecycleError(
                        "symlink_refused",
                        "Custom script file destination cannot be a symbolic link or junction.",
                    )
                dest_script.write_bytes(_read_bounded_kit_bytes(script_src))
                copied_files = [str(dest_script)]
                sidecar_src = _sidecar_path_for(script_src)
                if sidecar_src is not None and not is_link_or_junction(sidecar_src) and sidecar_src.is_file():
                    dest_sidecar = dest_script.with_suffix(".tool.json")
                    if is_link_or_junction(dest_sidecar):
                        raise KitLifecycleError(
                            "symlink_refused",
                            "Custom script sidecar destination cannot be a symbolic link or junction.",
                        )
                    dest_sidecar.write_bytes(_read_bounded_kit_bytes(sidecar_src))
                    copied_files.append(str(dest_sidecar))

                tool_meta = {
                    "id": str(manifest["id"]),
                    "name": uname,
                    "script": dest_name,
                    "runtime": insp["runtime"],
                    "fingerprint": insp["fingerprint"],
                    "tools": insp["tools"],
                }
                unit_files[rel] = (json.dumps(tool_meta, indent=2) + "\n").encode("utf-8")
                for t_spec in insp.get("tools") or []:
                    expected_custom_tool_names.append(str(t_spec["name"]))

                dir_key = str(dest_dir)
                if dir_key in custom_tool_effect_by_dir:
                    custom_tool_effect_by_dir[dir_key]["files"].extend(copied_files)
                else:
                    eff_entry = {
                        "kind": "custom_tool",
                        "id": str(manifest["id"]),
                        "dir": dir_key,
                        "files": copied_files,
                        "created_dir": not existed_before,
                    }
                    custom_tool_effect_by_dir[dir_key] = eff_entry
                    side_effects.append(eff_entry)

                reload_res = reload_custom_script_tools(platform)
                reg = getattr(platform, "registry", None)
                kit_script_id = str(manifest["id"]).replace("-", "_")
                matching_errs = [
                    e for e in (reload_res.get("errors") or [])
                    if str(e.get("script_id") or "") in (str(manifest["id"]), kit_script_id)
                ]
                if matching_errs:
                    ref_text = "; ".join(
                        r for err in matching_errs for r in (err.get("refusals") or [])
                    )
                    raise KitLifecycleError(
                        "tool_collision",
                        ref_text or f"Could not register custom script tool(s) from '{dest_name}'.",
                    )
                if reg is not None:
                    missing_reg = [
                        tname for tname in expected_custom_tool_names
                        if getattr(reg.get(tname), "script_path", None) is None
                        or not pathcase.within(Path(reg.get(tname).script_path).resolve(), dest_dir_resolved)
                    ]
                    if missing_reg:
                        raise KitLifecycleError(
                            "tool_collision",
                            f"Could not register custom script tool(s): {', '.join(missing_reg)}.",
                        )

            elif ukind == "skill":
                if x_src is not None:
                    skill_src = (
                        x_src
                        if x_src.is_file()
                        else _safe_existing_bundle_path(bundle_root_resolved, x_src / "SKILL.md")
                    )
                elif kind == "kit_manifest":
                    direct = _safe_bundle_path(bundle_root_resolved, f"{rel}/SKILL.md")
                    fb = _fallback_unit_source(rel)
                    skill_src = direct if direct.is_file() else (fb if fb is not None else direct)
                elif kind == "project_plugin" and rel in unit_sources:
                    skill_src = _safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel])
                else:
                    skill_src = src_path if src_path.is_file() else (src_path / "SKILL.md")
                if not skill_src.is_file() and not skill_src.is_symlink():
                    raise KitLifecycleError("missing_file", f"Skill file for '{uname}' was not found.")
                raw_bytes = _safe_read_source_bytes(skill_src)
                unit_files[f"{rel}/SKILL.md"] = raw_bytes
                from ..skills.loader import SKILL_FILE, read_skill_md, save_skill, slugify as _skill_slugify

                from .script_tools import has_link_or_junction_ancestor, is_link_or_junction

                skill_name = uname if (kind in ("kit_manifest", "project_plugin") and uname) else report["name"]
                skill_slug = _skill_slugify(skill_name)
                if skill_slug in seen_skill_slugs:
                    raise KitLifecycleError(
                        "skill_collision",
                        f"This kit defines more than one skill with the same name '{skill_slug}'.",
                    )
                seen_skill_slugs.add(skill_slug)
                target_skill_dir = home / "skills" / skill_slug
                if is_link_or_junction(target_skill_dir) or has_link_or_junction_ancestor(
                    target_skill_dir, stop_at=home / "skills"
                ):
                    raise KitLifecycleError(
                        "symlink_refused",
                        f"Existing skill folder '{target_skill_dir.name}' cannot be a symbolic link or junction.",
                    )
                existed_before = target_skill_dir.exists()
                backup_dir = ""
                if existed_before:
                    if (target_skill_dir / SKILL_FILE).is_file():
                        try:
                            existing_meta, _ = read_skill_md(target_skill_dir)
                            existing_by = str(existing_meta.get("created_by") or "").strip().lower()
                        except Exception:  # noqa: BLE001 — fail closed on unreadable skill
                            existing_by = "user"
                        if existing_by != "plugin":
                            raise KitLifecycleError(
                                "skill_collision",
                                f"A skill named '{skill_name}' already exists in your skills folder, "
                                "so this kit did not overwrite it.",
                            )
                    # C17-A8: Reject any symlink or Windows NTFS junction inside
                    # target_skill_dir BEFORE shutil.copytree copies it.
                    for walk_root, walk_dirs, walk_files in os.walk(target_skill_dir, followlinks=False):
                        wr = Path(walk_root)
                        for entry_name in (*walk_dirs, *walk_files):
                            if is_link_or_junction(wr / entry_name):
                                raise KitLifecycleError(
                                    "symlink_refused",
                                    f"Existing skill folder '{target_skill_dir.name}' contains a symbolic link or junction.",
                                )
                    tmp_bdir = Path(tempfile.mkdtemp(prefix="ij-kit-skill-bak-"))
                    shutil.copytree(target_skill_dir, tmp_bdir / "skill")
                    backup_dir = str(tmp_bdir / "skill")

                raw_skill = raw_bytes.decode("utf-8", errors="replace")
                try:
                    saved_path = save_skill(
                        home / "skills",
                        skill_name,
                        manifest.get("description") or uname,
                        raw_skill,
                        created_by="plugin",
                    )
                except Exception:
                    if backup_dir:
                        bpath = Path(backup_dir)
                        if bpath.is_dir():
                            if target_skill_dir.is_dir():
                                shutil.rmtree(target_skill_dir, ignore_errors=True)
                            shutil.copytree(bpath, target_skill_dir, dirs_exist_ok=True)
                            shutil.rmtree(bpath.parent, ignore_errors=True)
                    raise
                if hasattr(getattr(platform, "skills", None), "repopulate"):
                    platform.skills.repopulate(home)
                saved_dir = saved_path.parent if saved_path.is_file() else saved_path
                eff_skill: dict[str, Any] = {
                    "kind": "skill",
                    "name": skill_name,
                    "dir": str(saved_dir),
                    "slug": saved_dir.name,
                }
                if existed_before:
                    eff_skill["_existed_before"] = True
                if backup_dir:
                    eff_skill["_backup_dir"] = backup_dir
                side_effects.append(eff_skill)

            elif ukind == "workflow":
                if x_src is not None and x_src.is_file():
                    wf_src = x_src
                elif kind == "kit_manifest":
                    wf_src = _safe_bundle_path(bundle_root_resolved, rel)
                else:
                    wf_src = src_path
                if not wf_src.is_file() and not wf_src.is_symlink():
                    raise KitLifecycleError("missing_file", f"Workflow file '{rel}' was not found.")
                raw_wf = _safe_read_source_bytes(wf_src)
                unit_files[rel] = raw_wf
                wf_name, wf_desc, wf_steps = _parse_workflow_payload(raw_wf, uname, wf_src.suffix.lower())
                from ..workflows.checks import step_problem

                wf_prob = step_problem(wf_steps, platform)
                if wf_prob:
                    raise KitLifecycleError(
                        "invalid_workflow",
                        f"Workflow '{wf_name}' has an invalid step: {wf_prob}",
                    )
                if getattr(platform, "engine", None) is not None:
                    from ..workflows.store import WorkflowStore

                    WorkflowStore(platform.engine).save(wf_name, wf_steps, description=wf_desc)
                    side_effects.append({
                        "kind": "workflow",
                        "name": wf_name,
                        "description": wf_desc,
                        "steps": wf_steps,
                    })

            elif ukind == "web_service":
                openapi_meta = dict(report.get("openapi") or {})
                svc_name = report["name"]
                oa_path: Path | None = None
                if x_src is not None and x_src.is_file():
                    oa_path = x_src
                elif kind == "project_plugin" and rel in unit_sources:
                    oa_path = _safe_existing_bundle_path(bundle_root_resolved, unit_sources[rel])
                elif kind == "kit_manifest":
                    direct = _safe_bundle_path(bundle_root_resolved, rel)
                    fb = _fallback_unit_source(rel)
                    if direct.is_file():
                        oa_path = direct
                    elif fb is not None and fb.is_file():
                        oa_path = fb
                if oa_path is not None and (oa_path.is_file() or oa_path.is_symlink()):
                    raw_svc = _safe_read_source_bytes(oa_path)
                    parsed_svc: Any = None
                    try:
                        text_svc = raw_svc.decode("utf-8", errors="replace")
                        parsed_svc = (
                            json.loads(text_svc)
                            if oa_path.suffix.lower() == ".json"
                            else yaml.safe_load(text_svc)
                        )
                    except Exception:  # noqa: BLE001
                        parsed_svc = None
                    if isinstance(parsed_svc, dict) and (parsed_svc.get("openapi") or parsed_svc.get("swagger")):
                        from .inspect import inspect_openapi_spec

                        oa_report = inspect_openapi_spec(raw_svc, str(oa_path))
                        openapi_meta = dict(oa_report.get("openapi") or {})
                        svc_name = str(oa_report.get("name") or uname)
                    elif isinstance(parsed_svc, dict):
                        if isinstance(parsed_svc.get("openapi"), dict):
                            openapi_meta = dict(parsed_svc["openapi"])
                        if parsed_svc.get("base_url") and not openapi_meta.get("base_url"):
                            openapi_meta["base_url"] = str(parsed_svc["base_url"])
                        if parsed_svc.get("name"):
                            svc_name = str(parsed_svc["name"])
                base_url = str(openapi_meta.get("base_url") or "").strip()
                if not base_url:
                    raise KitLifecycleError(
                        "missing_base_url",
                        f"'{svc_name}' does not declare a server URL (servers[0].url), so it cannot be registered as a web service yet.",
                    )
                _validate_web_service_base_url(base_url, svc_name)
                svc_payload = {
                    "id": report["id"],
                    "name": svc_name,
                    "openapi": openapi_meta,
                }
                unit_files[rel] = (json.dumps(svc_payload, indent=2) + "\n").encode("utf-8")
                from ..integrations.hookups import add_hookup

                iid = add_hookup(
                    platform,
                    name=svc_name,
                    base_url=base_url,
                    description=str(manifest.get("description") or report["what_it_is"]),
                )
                side_effects.append({
                    "kind": "web_service",
                    "id": iid,
                    "name": svc_name,
                    "base_url": base_url,
                    "description": str(manifest.get("description") or report["what_it_is"]),
                })

            elif ukind == "memory_base":
                folder_target = x_src if (x_src is not None and x_src.is_dir()) else bundle_root_resolved
                folder_abs = _validate_memory_folder_target(folder_target, platform)
                meta = {"id": report["id"], "name": report["name"], "path": folder_abs}
                unit_files[rel] = (json.dumps(meta, indent=2) + "\n").encode("utf-8")
                if getattr(platform, "engine", None) is not None and getattr(platform, "ltm", None) is not None:
                    src_name = _register_memory_folder(platform, report["id"], folder_abs)
                    side_effects.append({
                        "kind": "memory_base",
                        "name": src_name,
                        "path": folder_abs,
                    })

            elif ukind == "extension":
                from ..mcp.pack_door import PackDoorError, add_pack

                if kind == "kit_manifest":
                    ext_src = _safe_bundle_path(bundle_root_resolved, rel)
                    if ext_src.is_file() or ext_src.is_symlink():
                        raw_ext = _safe_read_source_bytes(ext_src)
                        unit_files[rel] = raw_ext
                        ext_cfg = json.loads(raw_ext.decode("utf-8", errors="replace"))
                        pack_name = str(ext_cfg.get("name") or uname)
                        transport = str(ext_cfg.get("transport") or "stdio")
                        body = _make_mcp_body(
                            name=pack_name,
                            transport=transport,
                            url=str(ext_cfg.get("url") or ""),
                            command=str(ext_cfg.get("command") or ""),
                            args=[str(a) for a in (ext_cfg.get("args") or [])],
                            cwd=str(ext_cfg.get("cwd") or ""),
                        )
                    else:
                        # Local project folder manifest (written by scaffold with x-command/x-args or source.kind == "folder").
                        x_cmd = str(unit.get("x-command") or "").strip() if isinstance(unit, dict) else ""
                        x_args = [str(a) for a in (unit.get("x-args") or [])] if isinstance(unit, dict) else []
                        x_url = str(unit.get("x-url") or "").strip() if isinstance(unit, dict) else ""
                        x_transport = str(unit.get("x-transport") or ("http" if x_url else "stdio")).strip() if isinstance(unit, dict) else "stdio"
                        if not x_cmd and not x_url:
                            mcp_entries = list((_lazy_scaffold().get("detected") or {}).get("mcp") or [])
                            match_mcp = next(
                                (m for m in mcp_entries if str(m.get("name") or "") == uname),
                                mcp_entries[0] if mcp_entries else None,
                            )
                            if isinstance(match_mcp, dict):
                                x_cmd = str(match_mcp.get("command") or "").strip()
                                x_args = [str(a) for a in (match_mcp.get("args") or [])]
                                x_url = str(match_mcp.get("url") or "").strip()
                                x_transport = str(match_mcp.get("transport") or ("http" if x_url else "stdio")).strip()
                        if not x_cmd and not x_url:
                            raise KitLifecycleError("missing_file", f"Extension file '{rel}' was not found.")
                        from ..mcp.import_config import safe_name as _safe_pack_name

                        pack_name = _safe_pack_name(uname) or str(report["id"])
                        ext_meta = {
                            "id": pack_name,
                            "name": pack_name,
                            "transport": x_transport,
                            "command": x_cmd,
                            "args": x_args,
                            "url": x_url,
                            "cwd": str(bundle_root_resolved),
                        }
                        unit_files[rel] = (json.dumps(ext_meta, indent=2) + "\n").encode("utf-8")
                        body = _make_mcp_body(
                            name=pack_name,
                            transport=x_transport,
                            url=x_url,
                            command=x_cmd,
                            args=x_args,
                            cwd=ext_meta["cwd"],
                        )
                    # Imported bundle extensions start switched off so the user can review/fill any keys first.
                    try:
                        add_pack(platform, body, enabled=False)
                    except PackDoorError as exc:
                        raise KitLifecycleError("pack_error", exc.detail) from exc
                    side_effects.append({"kind": "extension", "name": pack_name})
                elif kind == "project_plugin":
                    mcp_entries = list((scaffold_data.get("detected") or {}).get("mcp") or [])
                    match_mcp = next(
                        (m for m in mcp_entries if str(m.get("name") or "") == uname),
                        mcp_entries[0] if mcp_entries else None,
                    )
                    x_cmd = str(match_mcp.get("command") or "").strip() if isinstance(match_mcp, dict) else ""
                    x_url = str(match_mcp.get("url") or "").strip() if isinstance(match_mcp, dict) else ""
                    x_transport = (
                        str(match_mcp.get("transport") or ("http" if x_url else "stdio")).strip().lower()
                        if isinstance(match_mcp, dict)
                        else "stdio"
                    )
                    if isinstance(match_mcp, dict) and x_url and x_transport == "http":
                        # scaffold.py normalizes URL entries to "http"; preserve
                        # explicit "sse" from the source config (or /sse suffix).
                        src_cfg_raw = str(match_mcp.get("source_file") or "").strip()
                        if src_cfg_raw:
                            try:
                                cfg_p = _safe_existing_bundle_path(bundle_root_resolved, src_cfg_raw)
                                if cfg_p.is_file():
                                    raw_cfg = json.loads(
                                        _read_bounded_kit_bytes(cfg_p).decode("utf-8", errors="replace")
                                    )
                                    srv_map = raw_cfg.get("mcpServers") or raw_cfg.get("servers") or {}
                                    raw_entry = srv_map.get(str(match_mcp.get("name") or uname)) if isinstance(srv_map, dict) else None
                                    if isinstance(raw_entry, dict):
                                        declared = str(raw_entry.get("transport") or raw_entry.get("type") or "").strip().lower()
                                        if declared == "sse":
                                            x_transport = "sse"
                            except (OSError, ValueError):
                                pass
                        if x_transport == "http" and x_url.lower().rstrip("/").endswith("/sse"):
                            x_transport = "sse"
                    is_remote = x_transport in ("http", "sse") and bool(x_url)
                    if not isinstance(match_mcp, dict) or (not x_cmd and not is_remote):
                        raise KitLifecycleError(
                            "no_start_command",
                            f"Could not work out how to start extension '{uname}'.",
                        )
                    from ..mcp.import_config import safe_name as _safe_pack_name

                    pack_name = _safe_pack_name(str(match_mcp.get("name") or uname)) or str(report["id"])
                    ext_meta = {
                        "id": pack_name,
                        "name": pack_name,
                        "transport": x_transport,
                        "command": x_cmd,
                        "args": [str(a) for a in (match_mcp.get("args") or [])],
                        "url": x_url,
                        "cwd": str(src_path.resolve()),
                    }
                    unit_files[rel] = (json.dumps(ext_meta, indent=2) + "\n").encode("utf-8")
                    body = _make_mcp_body(
                        name=pack_name,
                        transport=ext_meta["transport"],
                        url=x_url,
                        command=ext_meta["command"],
                        args=ext_meta["args"],
                        cwd=ext_meta["cwd"],
                    )
                    try:
                        add_pack(platform, body, enabled=False)
                    except PackDoorError as exc:
                        raise KitLifecycleError("pack_error", exc.detail) from exc
                    side_effects.append({"kind": "extension", "name": pack_name})
                else:
                    start_cmd = list(report.get("start_command") or [])
                    if not start_cmd:
                        raise KitLifecycleError("no_start_command", f"Could not work out how to start '{report['name']}'.")
                    entrypoint_ready = bool(report.get("entrypoint_ready", True))
                    ext_meta = {
                        "id": report["id"],
                        "name": report["name"],
                        "command": start_cmd[0],
                        "args": start_cmd[1:],
                        "cwd": str(src_path.resolve()),
                    }
                    unit_files[rel] = (json.dumps(ext_meta, indent=2) + "\n").encode("utf-8")
                    body = _make_mcp_body(
                        name=report["id"],
                        transport="stdio",
                        command=str(start_cmd[0]),
                        args=[str(a) for a in start_cmd[1:]],
                        cwd=str(src_path.resolve()),
                    )
                    try:
                        add_pack(platform, body, enabled=entrypoint_ready)
                    except PackDoorError as exc:
                        raise KitLifecycleError("pack_error", exc.detail) from exc
                    side_effects.append({"kind": "extension", "name": report["id"]})

            elif ukind == "program":
                prog_payload = {"name": report["name"], "program_path": str(src_path)}
                unit_files[rel] = (json.dumps(prog_payload, indent=2) + "\n").encode("utf-8")
                if getattr(platform, "desktop_programs", None) is not None:
                    platform.desktop_programs.register_off(str(src_path), name=report["name"])
                    side_effects.append({"kind": "program", "path": str(src_path), "name": report["name"]})

            else:
                raise KitLifecycleError(
                    "unsupported_unit",
                    f"Component kind '{ukind}' cannot be wired automatically yet.",
                )

        persisted_effects = [
            {k: v for k, v in eff.items() if not str(k).startswith("_")}
            for eff in side_effects
        ]
        rec = install_kit(
            home,
            manifest,
            files=unit_files,
            enabled=True,
            source_path=str(src_path.resolve()) if src_path.exists() else "",
            side_effects=persisted_effects,
        )
        for eff in side_effects:
            braw = str(eff.get("_backup_dir") or "")
            if braw:
                bpath = Path(braw)
                shutil.rmtree(bpath.parent if bpath.name == "skill" else bpath, ignore_errors=True)

        # Record initial reach policy (most closed level that works) on kit AND its extension/web_service units.
        reach_info = report.get("reach") or {}
        level = str(reach_info.get("level") or "sealed")
        hosts = list(reach_info.get("hosts") or [])
        if level == "may_reach" and not hosts:
            level = "sealed"
        bound_folder = str(src_path.resolve()) if src_path.is_dir() else ""
        set_reach(home, "kit", rec["id"], level, hosts=hosts, folder=bound_folder, approved=True)
        for eff in side_effects:
            if eff.get("kind") == "extension" and eff.get("name"):
                set_reach(home, "extension", str(eff["name"]), level, hosts=hosts, folder=bound_folder, approved=True)
            elif eff.get("kind") == "web_service" and eff.get("id"):
                set_reach(home, "web_service", str(eff["id"]), level, hosts=hosts, folder="", approved=True)

        return {
            "added": True,
            "kind": "kit",
            "id": rec["id"],
            "name": rec["name"],
            "version": rec["version"],
            "kit": rec,
        }
    except Exception:
        _rollback_side_effects(platform, home, side_effects)
        raise


def remove_and_stage_undo(platform: Any, kit_id: str) -> dict[str, Any]:
    """Remove an installed kit via reversible move, archiving all registered
    side-effects so Undo puts every part back byte-for-byte."""
    from .lifecycle import _safe_kit_dir, get_installed_kit
    from .script_tools import is_link_or_junction

    home = Path(platform.config.home)
    installed = get_installed_kit(home, kit_id)
    effects: list[dict[str, Any]] = list((installed or {}).get("side_effects") or [])

    # C4-A7: For legacy pre-v1.809.0 installs whose custom_tool side_effect
    # lacks `files`, collect kit-owned script filenames from `<kit_dir>/tools/*.json`
    # BEFORE `remove_kit` moves `kit_dir` to trash so removal cleanly removes
    # and deregisters kit tools while preserving handwritten user scripts.
    legacy_custom_tool_names: set[str] = set()
    try:
        kit_dir_pre = _safe_kit_dir(home, kit_id)
        tools_meta_dir = kit_dir_pre / "tools"
        if tools_meta_dir.is_dir() and not is_link_or_junction(tools_meta_dir):
            for mf in tools_meta_dir.glob("*.json"):
                if is_link_or_junction(mf) or not mf.is_file():
                    continue
                try:
                    mdata = json.loads(mf.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(mdata, dict) and isinstance(mdata.get("script"), str) and mdata["script"].strip():
                    sname = Path(mdata["script"].strip()).name
                    if sname:
                        legacy_custom_tool_names.add(sname)
                        legacy_custom_tool_names.add(Path(sname).with_suffix(".tool.json").name)
    except KitLifecycleError:
        pass

    # C2-09: snapshot extension configs (preserving original `enabled` state
    # BEFORE remove_kit disables platform components!) and per-unit reach
    # records BEFORE mutating anything.
    pre_servers = list(getattr(platform.config, "mcp_servers", None) or [])
    pre_mcp_cfgs: dict[str, dict[str, Any]] = {}
    pre_unit_reaches: dict[tuple[str, str], dict[str, Any]] = {}
    for eff in effects:
        ekind = eff.get("kind")
        if ekind == "extension":
            ename = str(eff.get("name") or "")
            if ename:
                found = next(
                    (json.loads(json.dumps(s)) for s in pre_servers if isinstance(s, dict) and s.get("name") == ename),
                    None,
                )
                if found is not None:
                    pre_mcp_cfgs[ename] = found
                rrec = get_reach(home, "extension", ename)
                if isinstance(rrec, dict):
                    pre_unit_reaches[("extension", ename)] = dict(rrec)
        elif ekind == "web_service":
            sid = str(eff.get("id") or "")
            if sid:
                rrec = get_reach(home, "web_service", sid)
                if isinstance(rrec, dict):
                    pre_unit_reaches[("web_service", sid)] = dict(rrec)
    prev_kit_reach = get_reach(home, "kit", kit_id)

    out = remove_kit(home, kit_id, platform=platform)
    undo_id = str(out["undo_id"])
    trash_entry = home / KITS_DIR / TRASH_DIR / undo_id
    staged_effects: list[dict[str, Any]] = []

    for idx, eff in enumerate(effects):
        ekind = eff.get("kind")
        snap = dict(eff)
        try:
            if ekind == "skill":
                from ..core import pathcase
                from .script_tools import (
                    has_link_or_junction_ancestor,
                    is_link_or_junction,
                    is_unsafe_path_spelling,
                )

                raw_sdir = str(eff.get("dir") or "").strip()
                skills_root = home / "skills"
                skills_root_res = skills_root.resolve()
                if raw_sdir and not is_unsafe_path_spelling(raw_sdir):
                    sdir = Path(raw_sdir)
                    # C17-A8: Refuse symlinks/junctions and any path outside
                    # <home>/skills/ BEFORE moving anything into kit trash.
                    if not (
                        is_link_or_junction(sdir)
                        or has_link_or_junction_ancestor(sdir, stop_at=skills_root)
                    ):
                        sdir_res = sdir.resolve()
                        # Guard against legacy installs where dir pointed to <home>/skills itself.
                        if sdir.exists() and sdir_res == skills_root_res and eff.get("name"):
                            from ..skills.loader import slugify as _slugify

                            sdir = skills_root / _slugify(str(eff["name"]))
                            snap["dir"] = str(sdir)
                            snap["slug"] = sdir.name
                            if not (
                                is_link_or_junction(sdir)
                                or has_link_or_junction_ancestor(sdir, stop_at=skills_root)
                            ):
                                sdir_res = sdir.resolve()
                            else:
                                sdir_res = skills_root_res
                        if (
                            sdir.is_dir()
                            and not is_link_or_junction(sdir)
                            and not has_link_or_junction_ancestor(sdir, stop_at=skills_root)
                            and sdir_res != skills_root_res
                            and pathcase.within(sdir_res, skills_root_res)
                        ):
                            dest = trash_entry / "side_effects" / f"skill_{idx}"
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(sdir), str(dest))
                            snap["trashed_dir"] = str(dest)
                            if hasattr(getattr(platform, "skills", None), "repopulate"):
                                platform.skills.repopulate(home)
            elif ekind == "workflow" and getattr(platform, "engine", None) is not None:
                from ..workflows.store import WorkflowStore

                wstore = WorkflowStore(platform.engine)
                wname = str(eff.get("name") or "")
                existing = wstore.get(wname)
                if existing is not None:
                    snap["description"] = existing.description or ""
                    try:
                        snap["steps"] = json.loads(existing.steps_json or "[]")
                    except ValueError:
                        pass
                    wstore.remove(wname)
            elif ekind == "memory_base" and getattr(platform, "engine", None) is not None:
                _unregister_memory_folder(platform, str(eff.get("name") or ""))
            elif ekind == "web_service":
                from ..integrations.hookups import remove_hookup

                sid = str(eff.get("id") or "")
                saved_r = pre_unit_reaches.get(("web_service", sid))
                if saved_r is not None:
                    snap["reach"] = saved_r
                try:
                    remove_hookup(platform, sid)
                except KeyError:
                    pass
                clear_all_scopes_for_item(home, "web_service", sid)
                clear_reach(home, "web_service", sid)
            elif ekind == "extension":
                from ..mcp.pack_door import PackDoorError, remove_pack

                ename = str(eff.get("name") or "")
                saved_r = pre_unit_reaches.get(("extension", ename))
                if saved_r is not None:
                    snap["reach"] = saved_r
                prev_cfg = pre_mcp_cfgs.get(ename)
                if prev_cfg is None:
                    servers = list(getattr(platform.config, "mcp_servers", None) or [])
                    prev_cfg = next(
                        (dict(s) for s in servers if isinstance(s, dict) and s.get("name") == ename),
                        None,
                    )
                if prev_cfg is not None:
                    snap["mcp_cfg"] = prev_cfg
                    try:
                        remove_pack(platform, ename)
                    except PackDoorError:
                        pass
                clear_all_scopes_for_item(home, "extension", ename)
                clear_reach(home, "extension", ename)
            elif ekind == "custom_tool":
                from ..core import pathcase
                from .script_tools import is_link_or_junction, reload_custom_script_tools

                cdir = Path(str(eff.get("dir") or ""))
                owned_files = [Path(str(f)) for f in (eff.get("files") or []) if str(f).strip()]
                if not owned_files and legacy_custom_tool_names:
                    owned_files = [cdir / fname for fname in sorted(legacy_custom_tool_names)]
                created_dir = bool(eff.get("created_dir", False))
                if cdir.is_dir() and not is_link_or_junction(cdir):
                    dest = trash_entry / "side_effects" / f"custom_tool_{idx}"
                    cdir_resolved = cdir.resolve()
                    if owned_files:
                        # C4-A7 (P1): Move ONLY files owned by the kit, leaving
                        # pre-existing handwritten user scripts untouched, and
                        # remove cdir only if empty AND created_dir was true.
                        trashed_files: list[dict[str, str]] = []
                        for fpath in owned_files:
                            try:
                                if is_link_or_junction(fpath) or not fpath.is_file():
                                    continue
                                if not pathcase.within(fpath.resolve(), cdir_resolved):
                                    continue
                            except OSError:
                                continue
                            dest.mkdir(parents=True, exist_ok=True)
                            target_f = dest / fpath.name
                            shutil.move(str(fpath), str(target_f))
                            trashed_files.append({"src": str(fpath), "trashed": str(target_f)})
                        if trashed_files:
                            snap["trashed_files"] = trashed_files
                            snap["trashed_dir"] = str(dest)
                        if created_dir:
                            try:
                                if not any(cdir.iterdir()):
                                    cdir.rmdir()
                            except OSError:
                                pass
                    elif created_dir:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(cdir), str(dest))
                        snap["trashed_dir"] = str(dest)
                reload_custom_script_tools(platform)
            elif ekind == "program" and getattr(platform, "engine", None) is not None:
                from sqlmodel import select

                from ..core.db import session_scope
                from ..desktop.programs import DesktopApp, clean_path

                p_key = clean_path(eff.get("path") or "")
                with session_scope(platform.engine) as db:
                    row = db.exec(select(DesktopApp).where(DesktopApp.program_path == p_key)).first()
                    if row is not None:
                        snap["prev_access"] = row.access
                        db.delete(row)
                        db.commit()
        except Exception:  # noqa: BLE001
            pass
        staged_effects.append(snap)

    if staged_effects or prev_kit_reach:
        meta_path = trash_entry / UNDO_META_FILE
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if staged_effects:
                meta["side_effects"] = staged_effects
            if prev_kit_reach:
                meta["kit_reach"] = prev_kit_reach
            meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    clear_all_scopes_for_item(home, "extension", kit_id)
    clear_reach(home, "kit", kit_id)
    return out


def undo_remove(platform: Any, undo_id: str) -> dict[str, Any]:
    """Restore a previously removed kit and all its registered side-effects byte-for-byte."""
    from ..core import pathcase
    from .lifecycle import (
        _read_installed,
        _safe_kit_dir,
        _toggle_platform_components,
        _validate_kit_id,
        _validate_undo_id,
    )
    from .script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    clean_undo = _validate_undo_id(undo_id)
    home = Path(platform.config.home)
    kits_root = home / KITS_DIR
    raw_trash_root = kits_root / TRASH_DIR
    raw_trash_entry = raw_trash_root / clean_undo
    if (
        is_link_or_junction(home)
        or has_link_or_junction_ancestor(home)
        or is_link_or_junction(kits_root)
        or is_link_or_junction(raw_trash_root)
        or is_link_or_junction(raw_trash_entry)
        or has_link_or_junction_ancestor(raw_trash_entry)
    ):
        raise KitLifecycleError(
            "symlink_refused",
            "Kit restore trash directory cannot be or traverse a symbolic link or junction.",
        )
    trash_root = raw_trash_root.resolve()
    trash_entry = raw_trash_entry.resolve()
    if trash_entry == trash_root or not pathcase.within(trash_entry, trash_root):
        raise KitLifecycleError("invalid_undo", "Invalid undo identifier.")
    # C2-09 / C21-A1: validate trash entry, target destination, and ALL sidecar
    # sources/destinations, then revalidate & restore the kit BEFORE moving any
    # side-effect directories out of `.trash`.
    if not raw_trash_entry.is_dir():
        raise KitLifecycleError("not_found", f"Nothing found to restore for '{clean_undo}'.")
    meta_path = raw_trash_entry / UNDO_META_FILE
    staged_kit = raw_trash_entry / "kit"
    if is_link_or_junction(meta_path) or is_link_or_junction(staged_kit):
        raise KitLifecycleError(
            "symlink_refused",
            "Restore snapshot metadata or kit folder cannot be a symbolic link or junction.",
        )
    if not meta_path.is_file() or not staged_kit.is_dir():
        raise KitLifecycleError("corrupt_undo", "Saved restore snapshot is incomplete.")
    if not pathcase.within(meta_path.resolve(), trash_entry) or not pathcase.within(
        staged_kit.resolve(), trash_entry
    ):
        raise KitLifecycleError("path_traversal", "Restore snapshot escaped its trash entry.")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KitLifecycleError("corrupt_undo", "Saved restore snapshot is incomplete.") from exc
    if not isinstance(meta, dict):
        raise KitLifecycleError("corrupt_undo", "Saved restore snapshot is incomplete.")
    kit_id = _validate_kit_id(meta.get("id"))
    dest_dir = _safe_kit_dir(home, kit_id)
    if dest_dir.exists():
        raise KitLifecycleError("already_exists", f"'{kit_id}' is already installed.")

    staged_effects = list(meta.get("side_effects") or [])
    saved_kit_reach = dict(meta["kit_reach"]) if isinstance(meta.get("kit_reach"), dict) else None

    skills_root = home / "skills"
    custom_tools_root = home / "custom-tools"
    if (
        is_link_or_junction(skills_root)
        or has_link_or_junction_ancestor(skills_root)
        or is_link_or_junction(custom_tools_root)
        or has_link_or_junction_ancestor(custom_tools_root)
    ):
        raise KitLifecycleError(
            "symlink_refused",
            "Kit restore destination root cannot be or traverse a symbolic link or junction.",
        )
    skills_root_res = skills_root.resolve()
    custom_tools_root_res = custom_tools_root.resolve()
    home_trash_root = home / "trash"
    home_trash_res = home_trash_root.resolve()

    def _validate_sidecar_src(raw_src: str, label: str, *, walk_tree: bool = False) -> Path:
        text = str(raw_src or "").strip()
        if not text or is_unsafe_path_spelling(text):
            raise KitLifecycleError("path_traversal", f"{label} source path is invalid.")
        p = Path(text)
        if is_link_or_junction(p) or has_link_or_junction_ancestor(p):
            raise KitLifecycleError(
                "symlink_refused",
                f"{label} source cannot be or traverse a symbolic link or junction.",
            )
        p_res = p.resolve()
        in_entry = p_res != trash_entry and pathcase.within(p_res, trash_entry)
        in_home_trash = (
            not is_link_or_junction(home_trash_root)
            and not has_link_or_junction_ancestor(home_trash_root)
            and p_res != home_trash_res
            and pathcase.within(p_res, home_trash_res)
        )
        if not (in_entry or in_home_trash):
            raise KitLifecycleError(
                "path_traversal",
                f"{label} source path escaped the kit trash directory.",
            )
        if walk_tree and p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
                dp = Path(dirpath)
                if is_link_or_junction(dp):
                    raise KitLifecycleError(
                        "symlink_refused",
                        f"{label} source contains a symbolic link or junction.",
                    )
                for entry_name in (*dirnames, *filenames):
                    ep = dp / entry_name
                    if is_link_or_junction(ep):
                        raise KitLifecycleError(
                            "symlink_refused",
                            f"{label} source contains a symbolic link or junction ('{entry_name}').",
                        )
                    try:
                        ep_res = ep.resolve()
                    except OSError as exc:
                        raise KitLifecycleError(
                            "path_traversal",
                            f"{label} source path could not be verified.",
                        ) from exc
                    if not pathcase.within(ep_res, p_res):
                        raise KitLifecycleError(
                            "path_traversal",
                            f"{label} source contains a path escaping its staged folder.",
                        )
        return p

    def _validate_sidecar_dest(
        raw_dest: str,
        allowed_res: Path,
        label: str,
        *,
        forbid_root_equal: bool = True,
    ) -> Path:
        text = str(raw_dest or "").strip()
        if not text or is_unsafe_path_spelling(text):
            raise KitLifecycleError("path_traversal", f"{label} destination path is invalid.")
        p = Path(text)
        if (
            is_link_or_junction(p)
            or is_link_or_junction(p.parent)
            or has_link_or_junction_ancestor(p.parent)
            or has_link_or_junction_ancestor(p)
        ):
            raise KitLifecycleError(
                "symlink_refused",
                f"{label} destination cannot be or traverse a symbolic link or junction.",
            )
        p_res = p.resolve()
        if (forbid_root_equal and p_res == allowed_res) or not pathcase.within(p_res, allowed_res):
            raise KitLifecycleError(
                "path_traversal",
                f"{label} destination escaped its allowed directory.",
            )
        return p

    # Pre-validate ALL sidecar sources and destinations BEFORE mutating anything (C21-A1).
    planned_file_moves: list[tuple[Path, Path]] = []
    planned_dir_moves: list[tuple[Path, Path]] = []
    for eff in staged_effects:
        if not isinstance(eff, dict):
            continue
        if eff.get("kind") == "custom_tool" and isinstance(eff.get("trashed_files"), list):
            for entry in eff["trashed_files"]:
                if not isinstance(entry, dict):
                    continue
                raw_dest = str(entry.get("src") or "").strip()
                raw_src = str(entry.get("trashed") or "").strip()
                if not raw_dest and not raw_src:
                    continue
                dest_f = _validate_sidecar_dest(
                    raw_dest,
                    custom_tools_root_res,
                    "Custom script restore",
                    forbid_root_equal=True,
                )
                src_f = _validate_sidecar_src(raw_src, "Custom script restore")
                planned_file_moves.append((src_f, dest_f))
        elif eff.get("kind") == "custom_tool" and eff.get("trashed_dir") and eff.get("dir"):
            dest_ct = _validate_sidecar_dest(
                str(eff["dir"]),
                custom_tools_root_res,
                "Custom script restore",
                forbid_root_equal=True,
            )
            src_ct = _validate_sidecar_src(
                str(eff["trashed_dir"]), "Custom script restore", walk_tree=True
            )
            planned_dir_moves.append((src_ct, dest_ct))
        elif eff.get("kind") == "skill" and eff.get("trashed_dir") and eff.get("dir"):
            dest_sk = _validate_sidecar_dest(
                str(eff["dir"]),
                skills_root_res,
                "Skill restore",
                forbid_root_equal=True,
            )
            src_sk = _validate_sidecar_src(
                str(eff["trashed_dir"]), "Skill restore", walk_tree=True
            )
            planned_dir_moves.append((src_sk, dest_sk))

    # C21-A1: Revalidate and restore the kit FIRST (preserving trash entry and
    # deferring platform component toggles until all sidecar moves succeed, so
    # any failure rolls back cleanly without leaving platform state mutated).
    out = restore_kit(
        home,
        clean_undo,
        platform=None,
        cleanup_entry=False,
        toggle_components=False,
    )

    moved_back: list[tuple[Path, Path]] = []
    try:
        for src_f, dest_f in planned_file_moves:
            if src_f.is_file() and not dest_f.exists() and not is_link_or_junction(dest_f):
                dest_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_f), str(dest_f))
                moved_back.append((src_f, dest_f))
        for src_d, dest_d in planned_dir_moves:
            if src_d.is_dir() and not dest_d.exists() and not is_link_or_junction(dest_d):
                dest_d.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_d), str(dest_d))
                moved_back.append((src_d, dest_d))
    except Exception:
        for src_orig, dest_placed in reversed(moved_back):
            try:
                if dest_placed.exists() and not src_orig.exists():
                    src_orig.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dest_placed), str(src_orig))
            except OSError:
                pass
        if dest_dir.exists() and not staged_kit.exists():
            try:
                shutil.move(str(dest_dir), str(staged_kit))
            except OSError:
                pass
        raise

    shutil.rmtree(trash_entry, ignore_errors=True)

    if saved_kit_reach and out.get("id"):
        try:
            set_reach(
                home,
                "kit",
                str(out["id"]),
                str(saved_kit_reach.get("level") or "sealed"),
                hosts=list(saved_kit_reach.get("hosts") or []),
                folder=str(saved_kit_reach.get("folder") or ""),
                approved=True,
            )
        except ValueError:
            pass

    # Restore non-filesystem side-effects (skills registry, workflows, LTM, hookups, MCP packs, programs).
    for eff in staged_effects:
        ekind = eff.get("kind")
        try:
            if ekind == "skill":
                if hasattr(getattr(platform, "skills", None), "repopulate"):
                    platform.skills.repopulate(home)
            elif ekind == "workflow" and getattr(platform, "engine", None) is not None:
                from ..workflows.store import WorkflowStore

                WorkflowStore(platform.engine).save(
                    str(eff.get("name") or ""),
                    list(eff.get("steps") or []),
                    description=str(eff.get("description") or ""),
                )
            elif ekind == "memory_base" and getattr(platform, "engine", None) is not None and eff.get("path"):
                _register_memory_folder(platform, str(eff.get("name") or ""), str(eff["path"]))
            elif ekind == "web_service" and eff.get("base_url"):
                from ..integrations.hookups import add_hookup

                restored_id = add_hookup(
                    platform,
                    name=str(eff.get("name") or ""),
                    base_url=str(eff["base_url"]),
                    description=str(eff.get("description") or ""),
                )
                unit_reach = eff.get("reach")
                if isinstance(unit_reach, dict):
                    reach_target = str(restored_id or eff.get("id") or "")
                    if reach_target:
                        try:
                            set_reach(
                                home,
                                "web_service",
                                reach_target,
                                str(unit_reach.get("level") or "sealed"),
                                hosts=list(unit_reach.get("hosts") or []),
                                folder=str(unit_reach.get("folder") or ""),
                                approved=True,
                            )
                        except ValueError:
                            pass
            elif ekind == "extension" and isinstance(eff.get("mcp_cfg"), dict):
                from ..mcp.pack_door import install_config
                from ..mcp.tools import pack_enabled

                restored_cfg = dict(eff["mcp_cfg"])
                install_config(platform, restored_cfg, load=pack_enabled(restored_cfg))
                unit_reach = eff.get("reach")
                ename = str(eff.get("name") or restored_cfg.get("name") or "")
                if isinstance(unit_reach, dict) and ename:
                    try:
                        set_reach(
                            home,
                            "extension",
                            ename,
                            str(unit_reach.get("level") or "sealed"),
                            hosts=list(unit_reach.get("hosts") or []),
                            folder=str(unit_reach.get("folder") or ""),
                            approved=True,
                        )
                    except ValueError:
                        pass
            elif ekind == "custom_tool":
                from .script_tools import reload_custom_script_tools

                reload_custom_script_tools(platform)
            elif ekind == "program" and getattr(platform, "desktop_programs", None) is not None and eff.get("path"):
                platform.desktop_programs.register_off(str(eff["path"]), name=str(eff.get("name") or ""))
                prev_access = str(eff.get("prev_access") or "off")
                if prev_access != "off":
                    platform.desktop_programs.set_access(str(eff["path"]), prev_access)
        except Exception:  # noqa: BLE001
            pass

    # Deferred platform component toggling after all sidecar restores succeed (C21-A1).
    if meta.get("was_enabled") and platform is not None:
        try:
            _, restored_manifest, _ = _read_installed(home, kit_id, revalidate=True)
            out["toggled_units"] = _toggle_platform_components(
                platform, restored_manifest, enabled=True
            )
        except Exception:  # noqa: BLE001
            pass

    return out


__all__ = [
    "add_from_target",
    "remove_and_stage_undo",
    "undo_remove",
]
