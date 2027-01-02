"""Canonical per-project scope resolution for Build › Code sessions (Track 3 M3.3).

``HostedSessionRecord`` intentionally carries a folder (and optional worktree
``git_json``) rather than a stored ``project_id`` column so moving a folder
under a project or archiving a project takes effect immediately (matching
:mod:`iron_jarvis.projects.coding_sessions`).

All Build › Code entry points (session start in ``hosted/service.py``,
re-adoption in ``hosted/adopt.py``, session fork in ``hosted/branching.py``,
live ``/mcp`` callbacks in ``mcpserver/server.py``, and the passthrough preview
route) call :func:`resolve_session_project_scope` so per-project plug-in
switches in ``kits/scope.py`` apply strictly to THAT session's project and
never leak from a different ``config.active_project_id``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .session_git import checkout_from


def resolve_session_project_scope(
    platform: Any,
    folder: str | Path | None = "",
    git_json: str | None = "",
    *,
    explicit_project_id: str | None = None,
) -> tuple[str | None, str]:
    """Resolve ``(project_id, canonical_folder)`` for a Build › Code session.

    1. Maps any branch/worktree folder back to the user's picked checkout folder
       via :func:`hosted.session_git.checkout_from`.
    2. If ``explicit_project_id`` is provided, honors it directly.
    3. Otherwise resolves the most specific active project containing
       ``canonical_folder`` via :func:`projects.locate.project_for_path`.
       When ``canonical_folder`` is non-empty and belongs to no project, returns
       ``(None, canonical_folder)`` rather than leaking an unrelated global
       ``config.active_project_id``.
    4. Only when ``canonical_folder`` is empty (a folderless session) falls back
       to ``config.active_project_id``.

    BLOCKING when querying SQLite (call via ``asyncio.to_thread`` from async
    handlers). Never raises.
    """
    raw_folder = str(folder or "").strip()
    canonical_folder = checkout_from(raw_folder, git_json) if raw_folder else ""
    if not canonical_folder:
        canonical_folder = raw_folder

    clean_explicit = str(explicit_project_id or "").strip()
    if clean_explicit:
        return clean_explicit, canonical_folder

    if canonical_folder:
        engine = getattr(platform, "engine", None)
        if engine is not None:
            try:
                from ..projects.locate import project_for_path

                project = project_for_path(engine, canonical_folder)
                pid = str(getattr(project, "id", "") or "").strip() if project is not None else ""
                return (pid or None), canonical_folder
            except Exception:  # noqa: BLE001 — fail safe without leaking another project's id
                return None, canonical_folder

    cfg = getattr(platform, "config", None)
    fallback_pid = str(getattr(cfg, "active_project_id", "") or "").strip()
    return (fallback_pid or None), canonical_folder


def filter_hosted_servers_for_session(
    platform: Any,
    servers: list[dict[str, Any]],
    *,
    folder: str | Path | None = "",
    git_json: str | None = "",
    explicit_project_id: str | None = None,
) -> list[dict[str, Any]]:
    """Filter MCP/ACP server dicts against the session's resolved project scope.

    Preserves non-extension built-in servers (such as Iron Jarvis's own
    ``iron-jarvis-code`` server) while omitting any extension switched off for
    the session's project or folder in ``kits/scope.py``.
    """
    if not servers:
        return []
    home = getattr(getattr(platform, "config", None), "home", None)
    if not home:
        return list(servers)
    project_id, scope_folder = resolve_session_project_scope(
        platform,
        folder,
        git_json,
        explicit_project_id=explicit_project_id,
    )
    from ..kits.scope import filter_mcp_servers_for_context

    return filter_mcp_servers_for_context(
        home,
        list(servers),
        project_id=project_id,
        workspace=scope_folder or None,
    )


__all__ = [
    "filter_hosted_servers_for_session",
    "resolve_session_project_scope",
]
