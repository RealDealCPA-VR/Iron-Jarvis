"""Falsifiable unit & integration tests for Track 3 M3.3 (Build › Code Per-Project Scope Parity)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import Project
from iron_jarvis.hosted import jarvis_tools as JT
from iron_jarvis.hosted.project_scope import (
    filter_hosted_servers_for_session,
    resolve_session_project_scope,
)
from iron_jarvis.kits.scope import set_project_scope
from iron_jarvis.mcpserver import server as mcp_srv

pytestmark = pytest.mark.usefixtures("no_network")


def _make_platform_with_projects(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    proj_x_dir = tmp_path / "projects" / "project_x"
    proj_y_dir = tmp_path / "projects" / "project_y"
    outside_dir = tmp_path / "scratch"
    worktree_x = tmp_path / "worktrees" / "wt_x"
    for d in (proj_x_dir, proj_y_dir, outside_dir, worktree_x):
        d.mkdir(parents=True)

    engine = make_engine(tmp_path / "track3_m33.db")
    init_db(engine)
    with session_scope(engine) as db:
        px = Project(id="proj_x", name="Project X", root=str(proj_x_dir))
        py = Project(id="proj_y", name="Project Y", root=str(proj_y_dir))
        db.add(px)
        db.add(py)
        db.commit()

    mcp_servers = [
        {"name": "acme_ext", "transport": "stdio", "command": "npx", "args": ["-y", "acme-mcp"]},
        {"name": "shared_ext", "transport": "stdio", "command": "npx", "args": ["-y", "shared-mcp"]},
    ]
    cfg = SimpleNamespace(
        home=home,
        active_project_id="proj_y",  # Intentionally points at Project Y while we test Project X!
        mcp_passthrough_to_harnesses=True,
        mcp_servers=mcp_servers,
    )
    platform = SimpleNamespace(config=cfg, engine=engine)
    return platform, home, proj_x_dir, proj_y_dir, outside_dir, worktree_x, engine


def test_resolve_session_project_scope_ignores_unrelated_active_project_and_handles_worktrees(
    tmp_path: Path,
) -> None:
    platform, _home, proj_x_dir, proj_y_dir, outside_dir, worktree_x, engine = (
        _make_platform_with_projects(tmp_path)
    )
    try:
        # 1. Folder inside Project X resolves to proj_x even though global active_project_id is proj_y.
        pid_x, folder_x = resolve_session_project_scope(platform, str(proj_x_dir))
        assert pid_x == "proj_x"
        assert Path(folder_x).resolve() == proj_x_dir.resolve()

        # 2. Folder inside Project Y resolves to proj_y.
        pid_y, _ = resolve_session_project_scope(platform, str(proj_y_dir))
        assert pid_y == "proj_y"

        # 3. Git worktree outside proj_x_dir resolves back to proj_x via git_json checkout.
        git_json = json.dumps(
            {
                "repo": str(proj_x_dir),
                "checkout": str(proj_x_dir),
                "worktree": str(worktree_x),
                "branch": "ij/feat-x",
            }
        )
        pid_wt, folder_wt = resolve_session_project_scope(platform, str(worktree_x), git_json)
        assert pid_wt == "proj_x"
        assert Path(folder_wt).resolve() == proj_x_dir.resolve()

        # 4. Non-project folder must NOT inherit unrelated config.active_project_id ("proj_y").
        pid_out, _ = resolve_session_project_scope(platform, str(outside_dir))
        assert pid_out is None

        # 5. Folderless session falls back to config.active_project_id.
        pid_none, folder_none = resolve_session_project_scope(platform, "")
        assert pid_none == "proj_y"
        assert folder_none == ""
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "harness",
    ["claude-code", "codex", "opencode", "antigravity", "grok", "pi"],
)
def test_build_code_per_project_scope_parity_across_all_harnesses(
    tmp_path: Path, harness: str
) -> None:
    platform, home, proj_x_dir, proj_y_dir, _outside, worktree_x, engine = (
        _make_platform_with_projects(tmp_path)
    )
    try:
        # Switch off acme_ext for Project X only; leave Project Y on.
        set_project_scope(home, "extension", "acme_ext", "proj_x", False)

        # Project X session (even with global active_project_id == "proj_y") omits acme_ext.
        pid_x, scope_x = resolve_session_project_scope(platform, str(proj_x_dir))
        srv_x = JT.passthrough_mcp_servers(
            platform,
            folder=scope_x,
            project_id=pid_x,
            local_only=False,
            enabled=True,
            harness=harness,
        )
        names_x = [s["name"] for s in srv_x]
        assert "acme_ext" not in names_x

        # Project Y session keeps acme_ext (when harness supports stdio passthrough).
        pid_y, scope_y = resolve_session_project_scope(platform, str(proj_y_dir))
        srv_y = JT.passthrough_mcp_servers(
            platform,
            folder=scope_y,
            project_id=pid_y,
            local_only=False,
            enabled=True,
            harness=harness,
        )
        names_y = [s["name"] for s in srv_y]
        assert "acme_ext" in names_y
        assert "shared_ext" in names_y
        assert "shared_ext" in names_x

        # Worktree branch session for Project X ALSO omits acme_ext.
        git_json = json.dumps(
            {
                "repo": str(proj_x_dir),
                "checkout": str(proj_x_dir),
                "worktree": str(worktree_x),
                "branch": "ij/feat-wt",
            }
        )
        pid_wt, scope_wt = resolve_session_project_scope(platform, str(worktree_x), git_json)
        srv_wt = JT.passthrough_mcp_servers(
            platform,
            folder=scope_wt,
            project_id=pid_wt,
            local_only=False,
            enabled=True,
            harness=harness,
        )
        assert "acme_ext" not in [s["name"] for s in srv_wt]
    finally:
        engine.dispose()


def test_filter_hosted_servers_for_session_re_applies_scope_for_fork_and_acp(
    tmp_path: Path,
) -> None:
    platform, home, proj_x_dir, proj_y_dir, _outside, worktree_x, engine = (
        _make_platform_with_projects(tmp_path)
    )
    try:
        # Initially both servers are in the running driver's ACP server list.
        cached_acp_servers: list[dict[str, Any]] = [
            {"name": JT.SERVER_NAME, "type": "http", "url": "http://127.0.0.1:8787/mcp"},
            {"name": "acme_ext", "type": "stdio", "command": "npx", "args": ["-y", "acme-mcp"]},
            {"name": "shared_ext", "type": "stdio", "command": "npx", "args": ["-y", "shared-mcp"]},
        ]
        # User later toggles acme_ext OFF for Project X.
        set_project_scope(home, "extension", "acme_ext", "proj_x", False)

        git_json = json.dumps(
            {
                "repo": str(proj_x_dir),
                "checkout": str(proj_x_dir),
                "worktree": str(worktree_x),
                "branch": "ij/feat-fork",
            }
        )
        fork_x = filter_hosted_servers_for_session(
            platform,
            cached_acp_servers,
            folder=str(worktree_x),
            git_json=git_json,
        )
        fork_y = filter_hosted_servers_for_session(
            platform,
            cached_acp_servers,
            folder=str(proj_y_dir),
        )
        assert [s["name"] for s in fork_x] == [JT.SERVER_NAME, "shared_ext"]
        assert [s["name"] for s in fork_y] == [JT.SERVER_NAME, "acme_ext", "shared_ext"]
    finally:
        engine.dispose()


def test_mcpserver_code_project_resolves_worktree_session_to_project_x(tmp_path: Path) -> None:
    platform, _home, proj_x_dir, _proj_y_dir, _outside, worktree_x, engine = (
        _make_platform_with_projects(tmp_path)
    )
    try:
        live = SimpleNamespace(folder=str(worktree_x), scope_folder=str(proj_x_dir), project_id=None)
        platform.hosted = SimpleNamespace(live={"app_123": live})
        deps = SimpleNamespace(platform=platform)

        # Build › Code grant id carries "code:<session_id>".
        pid = mcp_srv._code_project(deps, JT.grant_id("app_123"), worktree_x)
        assert pid == "proj_x"
    finally:
        engine.dispose()
