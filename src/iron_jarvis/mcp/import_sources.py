"""The config files other apps keep their MCP servers in (v1.343.0, lane I).

``GET /mcp/import/sources`` lists what Claude Code, Claude Desktop, Codex,
Cursor and VS Code already have, read-only, so the user can pick packs
instead of retyping them. Every path comes from the environment and the
known folders (``CLAUDE_CONFIG_DIR``, ``CODEX_HOME``, ``APPDATA``,
``USERPROFILE``/``HOME`` through :func:`pathlib.Path.home`) or from the
platform (the active project's root); nothing here takes a path from a
request, so a browser can never make the daemon read an arbitrary file.

v1.354.0 (G50): the files current tools really use — VS Code's
``User/mcp.json`` and a project's ``.vscode/mcp.json`` (VS Code moved its
servers out of ``settings.json``), a project's ``.cursor/mcp.json``,
Windsurf's ``~/.codeium/windsurf/mcp_config.json``, Gemini CLI's
``~/.gemini/settings.json`` and the servers of the Claude Code PLUGINS the
user installed (``<Claude config>/plugins/installed_plugins.json`` → each
plugin's ``.mcp.json`` and its manifest's ``mcpServers``). A project-only
source is listed only while a project is active — since v1.455.0 (readiness
Wave H item 29), with no project active, for the LAST WORKING FOLDER (the
newest coding session's folder, :func:`last_working_folder`; a folder-first
user has no project), labelled by that folder's name. A server an app has
switched off arrives with ``disabled`` set (see ``PackSpec.disabled``).

Wave C (item 30): the four coding tools Build › Code drives too, each file
VERIFIED on the real program (names only, placeholders honoured, the same
``PackSpec`` path): OpenCode's global ``opencode.json(c)`` / ``config.json``
(``providers.opencode.opencode_config_paths``, the folder the hosted driver
reads; a project's own ``opencode.json(c)`` / ``.opencode/``), Grok's
``~/.grok/config.toml`` (``hosted.grok.default_home``: ``IRONJARVIS_GROK_HOME``
→ ``GROK_HOME`` → ``~/.grok``; a project's ``.grok/config.toml``),
Antigravity's ``~/.gemini/config/mcp_config.json`` (agy's own doc: "Global
Configuration"; a sibling of the ``antigravity-cli`` home the driver reads, so
the isolated home's PARENT is the root) and Pi's ``<agent dir>/mcp.json``
(``PI_CODING_AGENT_DIR`` → ``IRONJARVIS_PI_AGENT_DIR`` → ``~/.pi/agent``, the
driver's rule plus an import-only isolation the suite sets; a project's
``.pi/mcp.json``).

:func:`scan` reads each file through :func:`mcp.import_config.parse_file`
(``open(..., "rb")`` only, size-capped, never raises) and answers the
contract rows with NO values: a missing file is ``readable: False`` with an
empty note; a malformed one is ``readable: False`` with a one-line note that
names the file and never its contents. Iron Jarvis's own server entries are
dropped by the parser. The specs ride the scan in memory for the route to
turn into preview rows; :func:`read_source` is the apply door's half.
"""

from __future__ import annotations

import contextvars
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .import_config import FILE_CAP_BYTES, PackSpec, parse_file, safe_name, unique_names

#: Marks of Iron Jarvis's own server, repeated here only for the doc reader;
#: the parser (``import_config._OWN_SERVER_MARKS``) is what drops them.
OWN_SERVER_MARKS: tuple[str, ...] = ("ironjarvis", "mcp-stdio", "claude-inert-mcp")


# --------------------------------------------------------------------------- #
# Where things live
# --------------------------------------------------------------------------- #
def _home() -> Path | None:
    """The user's home (``USERPROFILE`` on Windows, ``HOME`` elsewhere —
    :func:`Path.home` reads the right one), or None when there is none."""
    try:
        return Path.home()
    except (RuntimeError, KeyError, OSError):
        return None


def _env_dir(name: str) -> Path | None:
    raw = (os.environ.get(name) or "").strip()
    return Path(raw) if raw else None


def claude_config_dir() -> Path | None:
    """``CLAUDE_CONFIG_DIR`` when set, else ``~/.claude``."""
    override = _env_dir("CLAUDE_CONFIG_DIR")
    if override is not None:
        return override
    home = _home()
    return home / ".claude" if home is not None else None


def claude_json_path() -> Path | None:
    """Claude Code's user file: ``~/.claude.json``, or
    ``$CLAUDE_CONFIG_DIR/.claude.json`` when the override is set (measured
    in v1.302.0: with the override set, Claude Code reads the file INSIDE
    that folder, not the real home's)."""
    override = _env_dir("CLAUDE_CONFIG_DIR")
    if override is not None:
        return override / ".claude.json"
    home = _home()
    return home / ".claude.json" if home is not None else None


def codex_home() -> Path | None:
    """``CODEX_HOME`` when set, else ``~/.codex``."""
    override = _env_dir("CODEX_HOME")
    if override is not None:
        return override
    home = _home()
    return home / ".codex" if home is not None else None


def app_data_dir() -> Path | None:
    """Where per-user app configs live: ``%APPDATA%`` on Windows; on macOS
    ``~/Library/Application Support``; elsewhere ``$XDG_CONFIG_HOME`` or
    ``~/.config``. Claude Desktop and VS Code both keep their files there."""
    appdata = _env_dir("APPDATA")
    if appdata is not None:
        return appdata
    home = _home()
    if home is None:
        return None
    if sys.platform == "win32":
        return home / "AppData" / "Roaming"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    xdg = _env_dir("XDG_CONFIG_HOME")
    return xdg if xdg is not None else home / ".config"


def _project_is_local_only(engine: Any, project_id: str, *, row_local_only: bool = False) -> bool:
    """Return True when the active project is Local-only (explicit flag, or
    all its non-archived chat/coding sessions stay local). Fails closed on
    store errors (C17-A3)."""
    if row_local_only:
        return True
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord
        from ..projects.coding_sessions import for_project
        from ..providers.egress import setup_local_only_or_unread

        pid = str(project_id or "")
        if not pid or engine is None:
            return False
        has_any = False
        has_non_local = False
        with session_scope(engine) as db:
            stmt = (
                select(ChatThreadRecord.setup_json)
                .where(ChatThreadRecord.project_id == pid)
                .where(ChatThreadRecord.archived_at.is_(None))  # type: ignore[union-attr]
            )
            for setup_json in db.exec(stmt):
                has_any = True
                if not setup_local_only_or_unread(setup_json or ""):
                    has_non_local = True
                    break
        if has_any and not has_non_local:
            return True
        if not has_non_local:
            rows = for_project(engine, pid, scan=10, limit=10, with_state=False)
            if rows and all(r.get("local_only") or r.get("_may_stay_local") for r in rows):
                return True
        return False
    except Exception:  # noqa: BLE001 — fail closed when Local-only status cannot be read
        return True


def _wall_allows_root(root_str: str, *, engine: Any) -> bool:
    """Enforce Client Wall on BOTH the lexical path and its resolved target so
    an NTFS junction or symlink from a neutral folder into a client folder
    cannot bypass the wall (C17-A3). Fails closed on OS errors."""
    from ..projects.folder_rules import _wall_allows_path

    p = Path(root_str)
    if not _wall_allows_path(p, engine=engine):
        return False
    try:
        resolved = p.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if _network_spelling(str(resolved)):
        return False
    if str(resolved) != str(p) and not _wall_allows_path(resolved, engine=engine):
        return False
    return True


def _active_project_root_state(platform: Any, *, for_model: bool = False) -> tuple[str, bool]:
    """Return ``(root, withheld)`` for the active project (C17-A3).

    ``withheld`` is True when an active project exists with a root folder that
    was rejected (UNC/SMB network spelling or link, Client Wall refusal, or
    Local-only withholding for a model turn), or when an active project is
    configured and checking it errors, so :func:`working_root` does not fall
    back to an older unrelated folder.
    """
    project_id = ""
    try:
        config = getattr(platform, "config", None)
        project_id = str(getattr(config, "active_project_id", "") or "").strip()
        engine = getattr(platform, "engine", None)
        if not project_id or engine is None:
            return "", False
        from ..core.db import session_scope
        from ..core.models import Project

        with session_scope(engine) as db:
            row = db.get(Project, project_id)
            if row is None:
                return "", False
            if (getattr(row, "status", "active") or "active") == "archived":
                return "", False
            root = str(getattr(row, "root", "") or "").strip()
            pid = str(getattr(row, "id", "") or project_id)
            row_local_only = bool(getattr(row, "local_only", False))
        if not root:
            return "", False
        # Always check network/device spelling BEFORE touching the disk or Path.
        if _network_spelling(root) or _link_targets_network(root):
            return "", True
        if for_model:
            from ..providers.egress import may_recall_local_only_chats

            if not _wall_allows_root(root, engine=engine):
                return "", True
            if not may_recall_local_only_chats() and _project_is_local_only(
                engine, pid, row_local_only=row_local_only
            ):
                return "", True
        return root, False
    except Exception:  # noqa: BLE001 — fail closed when an active project is configured
        return "", bool(project_id)


def active_project_root(platform: Any, *, for_model: bool = False) -> str:
    """The active project's folder (``config.active_project_id`` → the
    Project row's ``root``), or ``""``. Rejects network/device paths and link
    targets reaching network paths for all callers, and enforces the Client
    Wall and Local-only withholding when ``for_model=True`` (C17-A3). Never
    raises."""
    return _active_project_root_state(platform, for_model=for_model)[0]


# (v1.455.0 review: the share check :func:`last_working_folder` calls is the
# module's ONE ``_network_spelling`` further down — a second copy here was
# shadowed by it and never ran.)


def last_working_folder(platform: Any, *, for_model: bool = False) -> str:
    """v1.455.0 (readiness Wave H item 29): the folder the user last WORKED in,
    as far as the daemon knows — the folder of the newest coding session
    (Chat › Code or Build › Code, not archived; ``projects.coding_sessions``,
    the rows each view's own list reads). The dashboard's own "last folder"
    (Build's ``ij.build.folder``, the chat's sticky workspace) lives in the
    browser and never reaches the daemon, so the coding sessions are the one
    record the daemon has of where a folder-first user works. A session with
    no folder of its own (a Chat › Code session started with none) is
    skipped; a network or device spelling answers ``""`` by its text. Never
    raises; ``""`` when there is none.

    v1.455.0 review: ``for_model`` — the reading goes to a MODEL (the chat's
    ``app_import`` / its list of other apps' servers). A Local only coding
    session, or a Build › Code session on a tool that may answer on this
    network (Pi, OpenCode), is then withheld unless the turn itself stays on
    this network (``egress.may_recall_local_only_chats`` — the recent-activity
    rule): its folder's name and servers are a client's, and the model may be
    a cloud one. A withheld newest session answers ``""`` (never an older
    folder in its place). The dashboard's own screen (nothing leaves this PC)
    passes nothing and reads every session."""
    try:
        engine = getattr(platform, "engine", None)
        if engine is None:
            return ""
        from ..projects.coding_sessions import read_rows

        _projects, rows = read_rows(engine, scan=5)
        newest = None
        for row in rows:
            folder = str(row.get("folder") or "").strip()
            if not folder:
                continue
            stamp = row.get("updated")
            if newest is None or (stamp is not None and (newest[0] is None or stamp > newest[0])):
                newest = (stamp, folder, row)
        if newest is None or _network_spelling(newest[1]) or _link_targets_network(newest[1]):
            return ""
        if for_model and (newest[2].get("local_only") or newest[2].get("_may_stay_local")):
            from ..providers.egress import may_recall_local_only_chats

            if not may_recall_local_only_chats():
                return ""
        if for_model:
            # C14-A15 + C17-A3: Enforce the Client Wall on both lexical and
            # resolved folder paths before exposing the newest coding folder
            # (and its project MCP configs) to a model turn.
            if not _wall_allows_root(newest[1], engine=engine):
                return ""
        return newest[1]
    except Exception:  # noqa: BLE001 — a scan never raises
        return ""


def working_root(platform: Any, *, for_model: bool = False) -> tuple[str, str]:
    """``(folder, kind)`` for the "this project" sources: the active project's
    folder (kind ``"project"``, unchanged since v1.354.0), else the last
    working folder (kind ``"folder"``, :func:`last_working_folder`), else
    ``("", "")``. Never raises. Inside one :func:`scan` the answer is read
    ONCE (``_SCAN_ROOT``) — every project source asks."""
    held = _SCAN_ROOT.get()
    if held is not None:
        return held
    root, withheld = _active_project_root_state(platform, for_model=for_model)
    if root:
        return root, "project"
    if withheld:
        return "", ""
    folder = last_working_folder(platform, for_model=for_model)
    return (folder, "folder") if folder else ("", "")


#: One scan's working root, read once (set by :func:`scan` / :func:`read_source`).
_SCAN_ROOT: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "import_scan_root", default=None
)


#: The label suffix of a project source read from the last working folder
#: instead of an active project ("Cursor (this project)" → "Cursor (folder
#: ClosePilot)"), so the row names the folder it read.
PROJECT_SUFFIX = " (this project)"


def _folder_label(label: str, folder: str) -> str:
    name = Path(folder).name or folder
    if label.endswith(PROJECT_SUFFIX):
        return f"{label[: -len(PROJECT_SUFFIX)]} (folder {name})"
    return f"{label} (folder {name})"


# --------------------------------------------------------------------------- #
# The sources
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SourceDef:
    """One known config file: a UNIQUE ``source`` key (the dashboard keys
    its groups and posts it back on apply), the dialect the parser reads it
    as (``PackSpec.source``), a label in plain words, and a resolver that
    answers the path (``None`` when the environment has no such place).

    v1.354.0 (G50): ``project`` marks a file inside the active project's
    folder — with no project active there is no file to name, so the row is
    left out of the scan. ``read`` replaces :func:`parse_file` for a source
    that is more than one file (the Claude Code plugins): it is handed the
    resolved path and answers ``(specs, readable, note)``, never raising."""

    source: str
    dialect: str
    label: str
    resolve: Callable[[Any], Path | None]
    project: bool = False
    read: Callable[[Path], tuple[list[PackSpec], bool, str]] | None = None


def _p(path: Path | None, *parts: str) -> Path | None:
    return path.joinpath(*parts) if path is not None else None


def _in_project(*parts: str) -> Callable[[Any], Path | None]:
    """A resolver for a file inside the active project's folder — else, with
    no project active, the last working folder (v1.455.0, :func:`working_root`)."""

    def _resolve(platform: Any) -> Path | None:
        root, _kind = working_root(platform)
        return Path(root).joinpath(*parts) if root else None

    return _resolve


def _project_mcp_json(platform: Any) -> Path | None:
    return _in_project(".mcp.json")(platform)


# --------------------------------------------------------------------------- #
# Wave C (item 30): the coding tools' own files
# --------------------------------------------------------------------------- #
#: Pi's config folder for THIS module only, read when ``PI_CODING_AGENT_DIR``
#: is unset: the test suite points it at a scratch folder so no test reads the
#: developer's real ``~/.pi`` (the hosted driver knows only Pi's own variable).
PI_IMPORT_DIR_ENV = "IRONJARVIS_PI_AGENT_DIR"


def grok_home() -> Path | None:
    """Grok's folder, the way the Code view reads it (``hosted.grok.
    default_home``: ``IRONJARVIS_GROK_HOME`` → ``GROK_HOME`` → ``~/.grok``)."""
    try:
        from ..hosted.grok import default_home

        return Path(default_home())
    except Exception:  # noqa: BLE001 — no home is "no such place"
        return None


def pi_agent_dir() -> Path | None:
    """Pi's config folder: Pi's own ``PI_CODING_AGENT_DIR`` first (the hosted
    driver's rule, ``hosted.pi.agent_dir``), else :data:`PI_IMPORT_DIR_ENV`,
    else ``~/.pi/agent``."""
    own = _env_dir("PI_CODING_AGENT_DIR")
    if own is not None:
        return Path(os.path.expanduser(str(own)))
    isolated = _env_dir(PI_IMPORT_DIR_ENV)
    if isolated is not None:
        return isolated
    home = _home()
    return home / ".pi" / "agent" if home is not None else None


def antigravity_config_dir() -> Path | None:
    """Where ``agy mcp add`` writes: ``~/.gemini/config`` (agy 1.5.3's own
    embedded doc names ``~/.gemini/config/mcp_config.json``). The Code view's
    isolated Antigravity home (``hosted.antigravity.default_home``, a scratch
    ``…/antigravity-cli`` in the suite) is its SIBLING, so the home's parent
    is the ``.gemini`` root."""
    try:
        from ..hosted.antigravity import HOME_ENV, default_home

        if (os.environ.get(HOME_ENV) or "").strip():
            return Path(default_home()).parent / "config"
    except Exception:  # noqa: BLE001
        pass
    home = _home()
    return home / ".gemini" / "config" if home is not None else None


def _opencode_global_files() -> list[Path]:
    """The global files OpenCode merges, in its order (the hosted driver's
    ``config_files`` minus the project and admin places): ``opencode.jsonc``
    / ``opencode.json`` in the config folder, the ``config.json`` beside
    them, and ``~/.opencode`` when no override names the folder."""
    try:
        from ..providers.opencode import CONFIG_DIR_ENV, opencode_config_paths

        out = list(opencode_config_paths())
        out += [p.with_name("config.json") for p in list(out) if p.name == "opencode.json"]
        if not (os.environ.get(CONFIG_DIR_ENV) or "").strip():
            home = _home()
            if home is not None:
                out += [home / ".opencode" / "opencode.jsonc", home / ".opencode" / "opencode.json"]
        return out
    except Exception:  # noqa: BLE001
        return []


def _first_existing(paths: list[Path]) -> Path | None:
    first_safe: Path | None = None
    for p in paths:
        if _network_spelling(str(p)) or _link_targets_network(p):
            continue
        if first_safe is None:
            first_safe = p
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return first_safe


def _opencode_global(platform: Any) -> Path | None:
    return _first_existing(_opencode_global_files())


def _opencode_project_files(root: Path) -> list[Path]:
    return [root / "opencode.jsonc", root / "opencode.json",
            root / ".opencode" / "opencode.jsonc", root / ".opencode" / "opencode.json"]


def _opencode_project(platform: Any) -> Path | None:
    root, _kind = working_root(platform)
    return _first_existing(_opencode_project_files(Path(root))) if root else None


def read_opencode(path: Path, *, project: bool = False) -> tuple[list[PackSpec], bool, str]:
    """OpenCode merges several files in one place; the row names the first
    that exists and this reads it AND the siblings OpenCode itself merges
    (``hosted.opencode.config_files``), one spec per server name. Never
    raises.

    GLOBAL (``project=False``): ``opencode.jsonc`` / ``opencode.json`` and
    the ``config.json`` beside them in the config folder.

    PROJECT (``project=True``): ``opencode.jsonc`` / ``opencode.json`` in the
    project's root and ``.opencode/opencode.jsonc`` / ``.opencode/opencode.json``
    under it — NEVER a ``config.json``: OpenCode reads that name only in its
    global folder, so a project's own ``config.json`` is some other program's
    file (the review found a project's unrelated ``config.json`` listed under
    "OpenCode (this project)")."""
    folder = path.parent
    if project:
        root = folder.parent if folder.name == ".opencode" else folder
        siblings = _opencode_project_files(root)
    else:
        siblings = [folder / "opencode.jsonc", folder / "opencode.json", folder / "config.json"]
    specs: list[PackSpec] = []
    readable = False
    note = ""
    seen: set[str] = set()
    for f in [path, *siblings]:
        key = str(f).lower()
        if key in seen:
            continue
        seen.add(key)
        found, ok, why = parse_file(f, source="opencode")
        readable = readable or ok
        if why and not note:
            note = why
        specs.extend(found)
    return (unique_names(specs), readable, "" if readable else note)


def _read_opencode_global(path: Path) -> tuple[list[PackSpec], bool, str]:
    return read_opencode(path, project=False)


def _read_opencode_project(path: Path) -> tuple[list[PackSpec], bool, str]:
    return read_opencode(path, project=True)


# --------------------------------------------------------------------------- #
# Claude Code plugins (v1.354.0, G50)
# --------------------------------------------------------------------------- #
#: At most this many installed plugins are read (each is a folder or two).
PLUGINS_MAX = 100


def claude_plugins_file() -> Path | None:
    """Claude Code's record of the plugins it installed:
    ``<Claude config>/plugins/installed_plugins.json`` — or
    ``$CLAUDE_CODE_PLUGIN_CACHE_DIR/installed_plugins.json`` when that
    override is set (read off claude 2.1.303: the plugins folder is the
    override, else ``<config dir>/plugins``)."""
    override = _env_dir("CLAUDE_CODE_PLUGIN_CACHE_DIR")
    if override is not None:
        return override / "installed_plugins.json"
    return _p(claude_config_dir(), "plugins", "installed_plugins.json")


def _read_json_object(path: Path) -> dict[str, Any] | None:
    """A small JSON object off the disk (read-only, size-capped), or None."""
    if _network_spelling(str(path)) or _link_targets_network(path):
        return None
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as fh:
            data = fh.read(FILE_CAP_BYTES + 1)
    except OSError:
        return None
    if len(data) > FILE_CAP_BYTES:
        return None
    try:
        from ..core.jsonish import loads_object

        obj = loads_object(data.decode("utf-8", errors="replace").lstrip("﻿"))
    except Exception:  # noqa: BLE001
        return None
    return obj if isinstance(obj, dict) else None


def _enabled_plugins() -> dict[str, bool]:
    """``enabledPlugins`` from Claude Code's user ``settings.json``: plugin
    id → on/off. A plugin the map does not name is left ON (installed)."""
    path = _p(claude_config_dir(), "settings.json")
    obj = _read_json_object(path) if path is not None else None
    raw = obj.get("enabledPlugins") if isinstance(obj, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, bool)}


def _install_root(records: Any) -> Path | None:
    """The plugin's folder from its installed record: the v1 shape is one
    dict, the v2 shape a list of per-scope dicts (the first with a path)."""
    for rec in records if isinstance(records, list) else [records]:
        if isinstance(rec, dict) and isinstance(rec.get("installPath"), str) and rec["installPath"].strip():
            return Path(rec["installPath"].strip())
    return None


def _network_spelling(path: Any) -> bool:
    """A network share or device path (``\\\\host\\share``, ``//host/share``,
    ``\\\\?\\UNC\\…``, ``\\\\.\\…``, ``\\??\\…``), judged on the TEXT before
    anything touches the disk (matching ``tools.base._network_spelling``,
    C14-A15). Only a local drive behind a prefix (``\\\\?\\C:\\…``) passes."""
    from ..tools.base import _network_spelling as _base_network_spelling

    return _base_network_spelling(str(path or ""))


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    try:
        return bool(path.is_symlink() or is_junction(path))
    except OSError:
        return True


def _strip_local_win_prefix(text: str) -> str:
    if len(text) >= 6 and text[:4] in ("\\\\?\\", "\\??\\") and text[4].isalpha() and text[5] == ":":
        return text[4:]
    return text


def _link_targets_network(path: Path | str, *, _hops: int = 16) -> bool:
    """Walk components strictly top-down and follow up to 16 link/junction hops
    checking each target's text for UNC/SMB/device paths BEFORE any
    ``resolve()`` or child ``lstat()`` (C14-A15)."""
    raw = str(path or "").strip()
    if not raw:
        return False
    if _network_spelling(raw):
        return True
    p = Path(raw)
    if not p.is_absolute():
        try:
            p = Path(os.path.abspath(raw)) if ".." not in p.parts else (Path(os.getcwd()) / p)
        except OSError:
            return True
    parts = p.parts
    if not parts:
        return False
    cur = Path(parts[0])
    if _network_spelling(str(cur)):
        return True
    for idx in range(1, len(parts)):
        part = parts[idx]
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if _network_spelling(str(cur)):
            return True
        if _is_link_or_junction(cur):
            if _hops <= 0:
                return True
            try:
                raw_target = os.readlink(cur)
            except OSError:
                return True
            if _network_spelling(raw_target):
                return True
            clean = _strip_local_win_prefix(raw_target)
            nxt = Path(clean)
            if not nxt.is_absolute():
                nxt = cur.parent / nxt
            rest = parts[idx + 1 :]
            next_full = nxt.joinpath(*rest) if rest else nxt
            return _link_targets_network(next_full, _hops=_hops - 1)
    return False


def _inside(root: Path, rel: str) -> Path | None:
    """``root/rel`` when it stays inside ``root`` (a manifest names files
    RELATIVE to its plugin; a path or symlink/junction that climbs out or
    points to a network share is refused BEFORE resolving/reading, C14-A15)."""
    from ..core import pathcase

    if (
        _network_spelling(str(root))
        or _network_spelling(rel)
        or Path(rel).is_absolute()
        or Path(rel).drive
        or str(rel).startswith(("\\", "/"))
    ):
        return None
    if _link_targets_network(root):
        return None
    try:
        base = root.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if _network_spelling(str(base)):
        return None
    # Walk ``rel`` strictly top-down from ``root`` BEFORE touching any child
    # segment so a symlink/junction targeting UNC or outside ``root`` is refused
    # before ``lstat``/``resolve`` ever descends into it.
    cur = root
    for part in Path(rel).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if os.path.normcase(str(cur)) == os.path.normcase(str(root)):
                return None
            cur = cur.parent
            continue
        cur = cur / part
        if _network_spelling(str(cur)):
            return None
        if _is_link_or_junction(cur):
            if _link_targets_network(cur):
                return None
            try:
                cur_real = cur.resolve()
            except (OSError, RuntimeError, ValueError):
                return None
            if _network_spelling(str(cur_real)) or not pathcase.within(cur_real, base):
                return None
            cur = cur_real
    try:
        target = cur.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if _network_spelling(str(target)) or not pathcase.within(target, base):
        return None
    return target


_PLUGIN_ROOT_MARKS: tuple[str, ...] = ("${CLAUDE_PLUGIN_ROOT}", "$CLAUDE_PLUGIN_ROOT")


def _with_plugin_root(spec: PackSpec, root: Path) -> PackSpec:
    """Claude Code expands ``${CLAUDE_PLUGIN_ROOT}`` to the plugin's folder
    when it starts a plugin's server; an imported pack starts from here,
    so the folder is written in."""
    folder = str(root)

    def _sub(text: str) -> str:
        for mark in _PLUGIN_ROOT_MARKS:
            text = text.replace(mark, folder)
        return text

    spec.command = _sub(spec.command)
    spec.args = [_sub(a) for a in spec.args]
    spec.cwd = _sub(spec.cwd)
    spec.env = {k: _sub(v) for k, v in spec.env.items()}
    # v1.355.0 integrate: a value with a placeholder the user is asked for is
    # filled from its TEMPLATE (mcp/import_config.fill_placeholders), so the
    # folder is written into the template too.
    for fill in getattr(spec, "fills", None) or []:
        fill["template"] = _sub(str(fill.get("template") or ""))
    return spec


def _plugin_specs(root: Path) -> list[PackSpec]:
    """Every server one plugin ships: its ``.mcp.json`` plus the manifest's
    ``mcpServers`` (an inline map, a relative path to a JSON file, or a list
    of those — a bundle file is not read)."""
    from .import_config import _parse_text

    if _network_spelling(str(root)) or _link_targets_network(root):
        return []
    specs: list[PackSpec] = []
    seen: set[str] = set()

    def _add_file(path: Path | None) -> None:
        if path is None:
            return
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        found, _readable, _note = parse_file(path, source="claude-code")
        specs.extend(found)

    _add_file(_inside(root, ".mcp.json"))
    manifest_path = _inside(root, ".claude-plugin/plugin.json")
    manifest = _read_json_object(manifest_path) if manifest_path is not None else None
    declared = manifest.get("mcpServers") if isinstance(manifest, dict) else None
    for item in declared if isinstance(declared, list) else [declared]:
        if isinstance(item, str) and item.strip().lower().endswith(".json"):
            _add_file(_inside(root, item.strip()))
        elif isinstance(item, dict) and item:
            import json as _json

            inline, _ok = _parse_text(
                _json.dumps({"mcpServers": item}),
                source="claude-code",
                origin=str(manifest_path or (root / ".claude-plugin" / "plugin.json")),
                kind_hint="json",
            )
            specs.extend(inline)
    return [_with_plugin_root(s, root) for s in specs]


#: v1.354.0 (G50, re-review): Claude Desktop never writes ``"disabled"`` on a
#: server's entry. Its own on/off switches ("Search and tools") are saved as
#: DISABLED TOOL keys in this file beside its config, shaped
#: ``{"v": 3, "owners": {<account>: ["local:<server>:<tool>", ...]}}``
#: (Claude Desktop 2.42304's persistDisabledToolKeys; read on the user's own
#: PC: quickbooks-desktop had all 150 of its tools listed).
CLAUDE_DESKTOP_TOGGLES = "mcp-user-tool-toggles.json"


def claude_desktop_switched_off(config_path: Path) -> set[str]:
    """Server names Claude Desktop has tools switched OFF for, read-only from
    the toggles file next to its config (every account's list joined). The
    file names tools, not servers, so "some tools off" and "all tools off"
    look alike here: both are reported, and the import door leaves such a
    server UNTICKED with "turned off in Claude Desktop" — the user ticks it
    if they want it anyway. A missing, oversized or unreadable file is
    ``set()``. Never raises."""
    try:
        obj = _read_json_object(config_path.parent / CLAUDE_DESKTOP_TOGGLES)
    except Exception:  # noqa: BLE001
        return set()
    owners = obj.get("owners") if isinstance(obj, dict) else None
    if not isinstance(owners, dict):
        return set()
    off: set[str] = set()
    for keys in owners.values():
        if not isinstance(keys, list):
            continue
        for key in keys:
            parts = str(key or "").split(":", 2)
            if len(parts) == 3 and parts[0] == "local" and parts[1]:
                off.add(parts[1])
    return off


def read_claude_desktop(path: Path) -> tuple[list[PackSpec], bool, str]:
    """Claude Desktop's config (the ordinary parse) with its own switches
    applied: a server it has tools switched off for arrives ``disabled``."""
    specs, readable, note = parse_file(path, source="claude-desktop")
    if specs:
        off = claude_desktop_switched_off(path)
        if off:
            off_safe = {safe_name(n) for n in off}
            for spec in specs:
                if spec.name in off or safe_name(spec.name) in off_safe:
                    spec.disabled = True
    return specs, readable, note


def read_claude_plugins(path: Path) -> tuple[list[PackSpec], bool, str]:
    """The servers of every Claude Code plugin the user INSTALLED (never the
    whole marketplace catalogue the plugins folder also holds), each with
    its own file as ``origin``; a plugin switched off in ``enabledPlugins``
    gives disabled specs. A missing record is ``([], False, "")`` like any
    missing file; a broken one names the file. Never raises."""
    try:
        if not path.is_file():
            return ([], False, "")
    except OSError:
        return ([], False, "")
    doc = _read_json_object(path)
    if doc is None:
        return ([], False, f"{path.name} could not be read as a config file")
    plugins = doc.get("plugins")
    if not isinstance(plugins, dict):
        return ([], True, "")
    enabled = _enabled_plugins()
    specs: list[PackSpec] = []
    for count, (plugin_id, records) in enumerate(plugins.items()):
        if count >= PLUGINS_MAX:
            break
        root = _install_root(records)
        if root is None:
            continue
        if _network_spelling(root) and not _network_spelling(path):
            # v1.435.0 review: a plugin folder on a network share while the
            # record itself is on this PC is never touched (see
            # :func:`_network_spelling`) — a Claude Code that keeps its
            # whole folder on a share still reads its plugins there.
            continue
        try:
            found = _plugin_specs(root)
        except Exception:  # noqa: BLE001 — one broken plugin never hides the rest
            continue
        off = enabled.get(str(plugin_id)) is False
        for spec in found:
            if off:
                spec.disabled = True
            specs.append(spec)
    return (unique_names(specs), True, "")


KNOWN_SOURCES: tuple[SourceDef, ...] = (
    SourceDef("claude-code", "claude-code", "Claude Code", lambda _p_: claude_json_path()),
    SourceDef(
        "claude-code-settings",
        "claude-code",
        "Claude Code settings",
        lambda _p_: _p(claude_config_dir(), "settings.json"),
    ),
    SourceDef("claude-code-project", "claude-code", "Claude Code (this project)", _project_mcp_json, project=True),
    # v1.354.0 (G50): the plugins the user installed in Claude Code.
    SourceDef(
        "claude-code-plugins",
        "claude-code",
        "Claude Code plugins",
        lambda _p_: claude_plugins_file(),
        read=read_claude_plugins,
    ),
    SourceDef(
        "claude-desktop",
        "claude-desktop",
        "Claude Desktop",
        lambda _p_: _p(app_data_dir(), "Claude", "claude_desktop_config.json"),
        read=read_claude_desktop,
    ),
    SourceDef("codex", "codex", "Codex", lambda _p_: _p(codex_home(), "config.toml")),
    SourceDef("cursor", "cursor", "Cursor", lambda _p_: _p(_home(), ".cursor", "mcp.json")),
    SourceDef("cursor-project", "cursor", "Cursor (this project)", _in_project(".cursor", "mcp.json"), project=True),
    # v1.354.0 (G50): current VS Code keeps its servers in mcp.json (user
    # and per-project); settings.json is the older place, still read.
    SourceDef(
        "vscode-mcp",
        "vscode",
        "VS Code",
        lambda _p_: _p(app_data_dir(), "Code", "User", "mcp.json"),
    ),
    SourceDef("vscode-project", "vscode", "VS Code (this project)", _in_project(".vscode", "mcp.json"), project=True),
    SourceDef(
        "vscode",
        "vscode",
        "VS Code settings",
        lambda _p_: _p(app_data_dir(), "Code", "User", "settings.json"),
    ),
    SourceDef(
        "windsurf",
        "windsurf",
        "Windsurf",
        lambda _p_: _p(_home(), ".codeium", "windsurf", "mcp_config.json"),
    ),
    SourceDef("gemini-cli", "gemini-cli", "Gemini CLI", lambda _p_: _p(_home(), ".gemini", "settings.json")),
    # Wave C (item 30): the coding tools Build › Code drives.
    SourceDef("opencode", "opencode", "OpenCode", _opencode_global, read=_read_opencode_global),
    SourceDef("opencode-project", "opencode", "OpenCode (this project)", _opencode_project, project=True,
              read=_read_opencode_project),
    SourceDef("grok", "grok", "Grok", lambda _p_: _p(grok_home(), "config.toml")),
    SourceDef("grok-project", "grok", "Grok (this project)", _in_project(".grok", "config.toml"), project=True),
    SourceDef("antigravity", "antigravity", "Antigravity", lambda _p_: _p(antigravity_config_dir(), "mcp_config.json")),
    SourceDef("pi", "pi", "Pi", lambda _p_: _p(pi_agent_dir(), "mcp.json")),
    SourceDef("pi-project", "pi", "Pi (this project)", _in_project(".pi", "mcp.json"), project=True),
)


@dataclass
class SourceScan:
    """One scanned file. ``specs`` carry values IN MEMORY for the apply door;
    :meth:`row` is what a route may answer (no values, no specs)."""

    source: str
    label: str
    origin: str
    readable: bool = False
    note: str = ""
    specs: list[PackSpec] = field(default_factory=list)

    def row(self, servers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {
            "source": self.source,
            "label": self.label,
            "origin": self.origin,
            "readable": bool(self.readable),
            "note": self.note or "",
            "servers": list(servers or []),
        }


def _resolve(defn: SourceDef, platform: Any) -> str:
    try:
        path = defn.resolve(platform)
    except Exception:  # noqa: BLE001 — a resolver fault is "no such place"
        return ""
    if path is None:
        return ""
    try:
        return str(path)
    except Exception:  # noqa: BLE001
        return ""


def _label(defn: SourceDef, platform: Any) -> str:
    """The row's words: a project source read from the last working folder
    (no project active) names that folder, never "this project"."""
    if not defn.project:
        return defn.label
    folder, kind = working_root(platform)
    return _folder_label(defn.label, folder) if kind == "folder" else defn.label


def _scan_one(defn: SourceDef, platform: Any) -> SourceScan:
    origin = _resolve(defn, platform)
    label = _label(defn, platform)
    if not origin:
        # No such place on this machine (no APPDATA, no home): an unreadable
        # row with nothing to say, like a missing file.
        return SourceScan(source=defn.source, label=label, origin="")
    try:
        if defn.read is not None:
            specs, readable, note = defn.read(Path(origin))
        else:
            specs, readable, note = parse_file(origin, source=defn.dialect)
    except Exception:  # noqa: BLE001 — parse_file never raises; belt and braces
        specs, readable, note = [], False, f"{Path(origin).name} could not be read"
    # The parser drops Iron Jarvis's own server entries; a config that
    # ONLY listed us reads as readable and empty, which is the truth.
    return SourceScan(
        source=defn.source,
        label=label,
        origin=origin,
        readable=bool(readable),
        note=str(note or "").splitlines()[0] if note else "",
        specs=list(specs),
    )


def scan(platform: Any, *, for_model: bool = False) -> list[SourceScan]:
    """Read every known source READ-ONLY. One :class:`SourceScan` per
    :data:`KNOWN_SOURCES` entry, in that order; a project row is left out
    when no project is active (there is no file to name). Never raises."""
    out: list[SourceScan] = []
    # ``for_model`` (v1.455.0 review): see :func:`last_working_folder`.
    token = _SCAN_ROOT.set(working_root(platform, for_model=for_model))
    try:
        return _scan_all(platform, out)
    finally:
        _SCAN_ROOT.reset(token)


def _scan_all(platform: Any, out: list[SourceScan]) -> list[SourceScan]:
    for defn in KNOWN_SOURCES:
        try:
            item = _scan_one(defn, platform)
        except Exception:  # noqa: BLE001
            item = SourceScan(source=defn.source, label=defn.label, origin="")
        if defn.project and not item.origin:
            continue
        out.append(item)
    return out


def read_source(platform: Any, source: str, *, for_model: bool = False) -> SourceScan | None:
    """The apply door's half: re-read ONE known source by its ``source`` key
    (the key a scan row carried). An unknown key answers ``None`` — a
    request can only name a file this module already knows how to find,
    never a path of its own."""
    key = str(source or "").strip()
    if not key:
        return None
    for defn in KNOWN_SOURCES:
        if defn.source == key:
            # One working root for the resolver AND the label (v1.455.0
            # review), withheld from a model as :func:`scan` does.
            token = _SCAN_ROOT.set(working_root(platform, for_model=for_model))
            try:
                return _scan_one(defn, platform)
            except Exception:  # noqa: BLE001
                return SourceScan(source=defn.source, label=defn.label, origin="")
            finally:
                _SCAN_ROOT.reset(token)
    return None
