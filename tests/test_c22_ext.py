"""Cycle 22 Track 22A security, privacy, isolation, and stability regressions (v1.829.0).

Covers all 15 empirically reproduced findings (C22-A1 through C22-A15):
- C22-A1: Tilde ``~`` home escape & ``file://`` URI normalization in kits/script_tools + kits/reach
- C22-A2: WorkflowCreateTool Client Wall folder ownership stamping & content validation
- C22-A3: Local-only isolation in agents/reply_files & agents/task_door (send_reply, post_to_sender)
- C22-A4: Local-only guard in harness/branches, daemon/routes/build_git, pr_comments, github_issues
          + bounded PR comment/review pagination
- C22-A5: tools/pane_tools._pane_folder UNC guard on POSIX, top-down link walk before resolve(),
          post-resolve UNC check, and pathcase.within
- C22-A6: harness/tools._check_mcp_resource_access streamable-http/url_secret Local-only &
          file:// netloc authority preservation
- C22-A7: daemon/routes/agents_mcp Local-only guard & credential masking on test/update routes
- C22-A8..A10: Chrome extension (Node 20 compatible): unsupportedScheme reserved loopback ports,
               chooseOption no-echo + sensitive-select/masked labels, picker/index/snapshot fixes
- C22-A11: tools/webfetch URL userinfo refusal/redaction & read_public_page Local-only guard
- C22-A12: harness/claude_commands _plugin_skill_dirs junction/symlink containment & signed_in_bucket UNC/link guard
- C22-A13: mcp/client.LegacySseTransport bounded iter_bytes() SSE reader & capped POST response
- C22-A14: kits/inspect, kits/scaffold, kits/door bounded file reads & MAX_KIT_FILE_BYTES ceiling
- C22-A15: skills/framework UNC and symlink/junction traversal guards before stat/resolve
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]


def _tool_ctx(workspace: Path, *, session_id: str = "s1", engine: Any = None):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id=session_id,
        config=SimpleNamespace(home=workspace),
        event_bus=None,
        engine=engine,
    )


def _make_dir_link(link: Path, target: Path) -> bool:
    """Create a Windows NTFS directory junction (or POSIX symlink) without admin rights."""
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return proc.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# C22-A1: Tilde ~ home escape & file:// URI decoding in kits/reach
# --------------------------------------------------------------------------- #


def test_c22_a1_tilde_escape_and_file_uri_screen_reach(tmp_path: Path):
    from iron_jarvis.kits import reach, script_tools

    for bad in ("~", "~/.ironjarvis/config.toml", "~\\Documents\\secret.txt", "~root/.ssh/id_rsa", "~alice"):
        assert script_tools.is_unsafe_path_spelling(bad), f"expected tilde refusal for {bad!r}"
    assert script_tools.is_unsafe_path_spelling("notes/report.txt") == ""

    home = tmp_path / "home"
    bound = tmp_path / "allowed_folder"
    outside = tmp_path / "outside_folder"
    bound.mkdir(parents=True)
    outside.mkdir(parents=True)
    (bound / "ok.txt").write_text("safe", encoding="utf-8")
    (outside / "secret.txt").write_text("nope", encoding="utf-8")

    reach.set_reach(home, "kit", "demo-kit", "sealed", folder=str(bound), approved=True)
    reach.set_reach(home, "extension", "demo-ext", "sealed", folder=str(bound), approved=True)

    # check_screen_reach blocks tilde paths and remote/outside file:// URIs
    for bad_path in (
        "~/.ironjarvis/config.toml",
        "~\\Documents\\secret.txt",
        "~root/secret.txt",
        "file://attacker.invalid/share/secret.txt",
        outside.joinpath("secret.txt").as_uri(),
    ):
        deny, _ = reach.check_screen_reach(home, "demo-kit", "read_file", {"path": bad_path})
        assert deny is not None, f"check_screen_reach must block {bad_path!r}"

    # Positive control: file inside bound folder (relative and local file:// URI) is allowed
    ok_rel, _ = reach.check_screen_reach(home, "demo-kit", "read_file", {"path": "ok.txt"})
    assert ok_rel is None
    ok_uri, _ = reach.check_screen_reach(
        home, "demo-kit", "read_file", {"path": (bound / "ok.txt").as_uri()}
    )
    assert ok_uri is None

    # check_tool_reach blocks tilde escapes even when workspace == bound
    fake_tool = SimpleNamespace(server_name="demo-ext", remote_http=False)
    for bad_path in ("~/Documents/secret.txt", "~", "~user/secret.txt"):
        deny = reach.check_tool_reach(
            home,
            "mcp__demo-ext__read_file",
            fake_tool,
            {"path": bad_path},
            workspace=bound,
        )
        assert deny is not None, f"check_tool_reach must block {bad_path!r}"

    ok_tool = reach.check_tool_reach(
        home,
        "mcp__demo-ext__read_file",
        fake_tool,
        {"path": "ok.txt"},
        workspace=bound,
    )
    assert ok_tool is None


# --------------------------------------------------------------------------- #
# C22-A2: WorkflowCreateTool Client Wall folder ownership & content validation
# --------------------------------------------------------------------------- #


def test_c22_a2_workflow_create_client_wall_isolation(tmp_path: Path):
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.workflows.store import WorkflowStore
    from iron_jarvis.workflows.tools import WorkflowCreateTool, WorkflowListTool
    from iron_jarvis.workmap.clients import TurnWall, store as client_store, wall

    engine = make_engine(tmp_path / "wf.db")
    init_db(engine)
    try:
        acme_dir = tmp_path / "Clients" / "Acme"
        beta_dir = tmp_path / "Clients" / "Beta"
        acme_dir.mkdir(parents=True)
        beta_dir.mkdir(parents=True)

        platform = SimpleNamespace(engine=engine, registry=None, event_bus=None)
        client_store.create(platform, folder=str(acme_dir), name="Acme Corp")
        client_store.create(platform, folder=str(beta_dir), name="Beta LLC")
        client_store.bump_version()

        create_tool = WorkflowCreateTool(platform)
        list_tool = WorkflowListTool(platform)
        steps = [{"name": "step1", "kind": "agent", "agent": "assistant", "task": "Summarize margin"}]

        acme_turn, _ = wall.turn_and_map(engine, str(acme_dir), "")
        beta_turn, _ = wall.turn_and_map(engine, str(beta_dir), "")
        assert acme_turn.owner and acme_turn.owner.startswith("client:")
        assert beta_turn.owner and beta_turn.owner != acme_turn.owner

        ctx_acme = _tool_ctx(acme_dir, session_id="s-acme", engine=engine)
        ctx_beta = _tool_ctx(beta_dir, session_id="s-beta", engine=engine)
        ctx_plain = _tool_ctx(tmp_path, session_id="s-plain", engine=engine)

        # 1. Saving inside Acme's walled turn without project_id stamps Acme's folder.
        with wall.turn_scope(acme_turn):
            res = asyncio.run(
                create_tool.execute(
                    {
                        "name": "q4-margin-plan",
                        "description": "Confidential 42% rebate threshold",
                        "steps": steps,
                    },
                    ctx_acme,
                )
            )
            assert res.ok is True, res.error
            # Acme can see its own saved workflow.
            listed_acme = asyncio.run(list_tool.execute({}, ctx_acme))
            assert any(w["name"] == "q4-margin-plan" for w in listed_acme.data["workflows"])

        rec = WorkflowStore(engine).get("q4-margin-plan")
        assert rec is not None
        assert rec.folder, "client-turn workflow must persist owner folder"

        # 2. Client Beta and Outside turns MUST NOT see Acme's workflow.
        with wall.turn_scope(beta_turn):
            listed_beta = asyncio.run(list_tool.execute({}, ctx_beta))
            assert not any(w["name"] == "q4-margin-plan" for w in listed_beta.data["workflows"])

        with wall.turn_scope(TurnWall(ok=True, outside=True)):
            listed_out = asyncio.run(list_tool.execute({}, ctx_plain))
            assert not any(w["name"] == "q4-margin-plan" for w in listed_out.data["workflows"])

        # 3. Cross-client content in name/description/steps is refused inside Acme's turn.
        with wall.turn_scope(acme_turn):
            bad_desc = asyncio.run(
                create_tool.execute(
                    {"name": "leak-desc", "description": "Compare with Beta LLC figures", "steps": steps},
                    ctx_acme,
                )
            )
            assert bad_desc.ok is False

            bad_step = asyncio.run(
                create_tool.execute(
                    {
                        "name": "leak-step",
                        "description": "ok",
                        "steps": [{"name": "s1", "kind": "agent", "agent": "assistant", "task": str(beta_dir / "x.txt")}],
                    },
                    ctx_acme,
                )
            )
            assert bad_step.ok is False

        # 3b. Bounce #5 (C22-A2): Folder path in description or name where folder
        # name differs from display name is also blocked (both on create and workflow_ok).
        gamma_dir = tmp_path / "Clients" / "Folder_9981"
        gamma_dir.mkdir(parents=True)
        client_store.create(platform, folder=str(gamma_dir), name="Gamma Holdings")
        client_store.bump_version()
        acme_turn2, _ = wall.turn_and_map(engine, str(acme_dir), "")
        with wall.turn_scope(acme_turn2):
            bad_desc_path = asyncio.run(
                create_tool.execute(
                    {"name": "leak-desc-path", "description": str(gamma_dir / "tax.pdf"), "steps": steps},
                    ctx_acme,
                )
            )
            assert bad_desc_path.ok is False, "folder path in description must be refused"
            bad_desc_embedded = asyncio.run(
                create_tool.execute(
                    {"name": "leak-desc-emb", "description": f"Read {gamma_dir / 'tax.pdf'} now", "steps": steps},
                    ctx_acme,
                )
            )
            assert bad_desc_embedded.ok is False, "embedded folder path in description must be refused"
            bad_name_path = asyncio.run(
                create_tool.execute(
                    {"name": str(gamma_dir / "plan"), "description": "ok", "steps": steps},
                    ctx_acme,
                )
            )
            assert bad_name_path.ok is False, "folder path in name must be refused"
        # Also verify workflow_ok hides an already-stored workflow carrying Gamma's path in description
        WorkflowStore(engine).save("sneaky-gamma", steps, description=str(gamma_dir / "tax.pdf"))
        with wall.turn_scope(acme_turn2):
            listed_acme2 = asyncio.run(list_tool.execute({}, ctx_acme))
            assert not any(w["name"] == "sneaky-gamma" for w in listed_acme2.data["workflows"])

        # 4. Spanning and outside turns cannot create workflows.
        with wall.turn_scope(TurnWall(ok=True, spans=True)):
            res_span = asyncio.run(create_tool.execute({"name": "span-wf", "steps": steps}, ctx_plain))
            assert res_span.ok is False

        with wall.turn_scope(TurnWall(ok=True, outside=True)):
            res_out = asyncio.run(create_tool.execute({"name": "out-wf", "steps": steps}, ctx_plain))
            assert res_out.ok is False

        # 5. Positive control: ordinary non-client turn creates unowned workflow with folder="".
        with wall.turn_scope(TurnWall(ok=True)):
            res_plain = asyncio.run(create_tool.execute({"name": "plain-wf", "steps": steps}, ctx_plain))
            assert res_plain.ok is True, res_plain.error
        plain_rec = WorkflowStore(engine).get("plain-wf")
        assert plain_rec is not None and plain_rec.folder == ""
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# C22-A3: Local-only isolation in reply_files & task_door
# --------------------------------------------------------------------------- #


def test_c22_a3_local_only_reply_files_and_task_door(tmp_path: Path, monkeypatch):
    from iron_jarvis.agents import reply_files, task_door
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import AgentRun, Session, SessionStatus, ToolInvocation, UndoJournal
    from iron_jarvis.providers import egress

    engine = make_engine(tmp_path / "td.db")
    init_db(engine)
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        report = ws / "local_only_report.txt"
        report.write_text("private report", encoding="utf-8")

        def _seed_session(
            sid: str, opts: dict[str, Any], parent_run_id: str | None = None
        ) -> tuple[Session, str]:
            run_id = f"run-{sid}"
            with session_scope(engine) as db:
                row = Session(
                    id=sid,
                    task="Analyze",
                    status=SessionStatus.COMPLETED,
                    summary="Private local-only summary text",
                    workspace_path=str(ws),
                    origin="remote:peer1",
                    options_json=json.dumps(opts),
                )
                db.add(row)
                db.add(
                    AgentRun(
                        id=run_id,
                        session_id=sid,
                        parent_id=parent_run_id,
                        task="Analyze",
                    )
                )
                inv = ToolInvocation(
                    session_id=sid,
                    agent_run_id=run_id,
                    tool="write_file",
                    args_json=json.dumps({"path": str(report)}),
                    ok=True,
                )
                db.add(inv)
                db.flush()
                db.add(
                    UndoJournal(
                        action_id=inv.id,
                        session_id=sid,
                        agent_run_id=run_id,
                        tool="write_file",
                        kind="file_delete",
                        pre_inline=json.dumps({"path": str(report)}),
                    )
                )
                db.commit()
                db.refresh(row)
                db.expunge(row)
                return row, run_id

        remote_reply_spec = {
            "to": "https://peer.example.com/agents/remote/peer1/inbound",
            "conversation_id": "conv-1",
            "caller": "Peer One",
            "door": task_door.DOOR_PEER,
            "peer_id": "peer1",
        }
        sess_lo, _ = _seed_session("sess-lo", {"local_only": True, "remote_reply": remote_reply_spec})
        sess_norm, _ = _seed_session("sess-norm", {"remote_reply": remote_reply_spec})
        # Mission tree: normal parent, local_only delegated child
        _sess_parent, parent_run = _seed_session("sess-parent", {"remote_reply": remote_reply_spec})
        _seed_session("sess-child-lo", {"local_only": True}, parent_run_id=parent_run)
        # Bounce #4 (C22-A3): local_only parent delegating to child without local_only key
        _sess_lo_parent, lo_parent_run = _seed_session("sess-lo-parent", {"local_only": True})
        _seed_session("sess-child-norm", {"remote_reply": remote_reply_spec}, parent_run_id=lo_parent_run)

        caps = reply_files.Caps(count=5, each=1024 * 1024, total=5 * 1024 * 1024)

        # 1. reply_files.files_made withholds Local-only files for outside=True
        picked_lo = reply_files.files_made(engine, "sess-lo", caps, outside=True)
        assert picked_lo.files == [] and picked_lo.left == []

        picked_tree = reply_files.files_made(engine, "sess-parent", caps, outside=True)
        assert picked_tree.files == [] and picked_tree.left == []

        assert reply_files._session_is_local_only(engine, "sess-child-norm") is True
        picked_child = reply_files.files_made(engine, "sess-child-norm", caps, outside=True)
        assert picked_child.files == [] and picked_child.left == []

        with egress.local_only_scope(True):
            picked_scope = reply_files.files_made(engine, "sess-norm", caps, outside=True)
            assert picked_scope.files == [] and picked_scope.left == []

        # Positive controls: non-local-only outside=True returns the file; local UI (outside=False) returns it
        picked_ok = reply_files.files_made(engine, "sess-norm", caps, outside=True)
        assert [p.name for p in picked_ok.files] == ["local_only_report.txt"]
        picked_local_ui = reply_files.files_made(engine, "sess-lo", caps, outside=False)
        assert [p.name for p in picked_local_ui.files] == ["local_only_report.txt"]

        # 2. task_door.send_reply & post_to_sender never POST to public peers when Local-only is active
        posted: list[tuple[str, dict[str, Any]]] = []

        async def fake_post(target: str, body: dict[str, Any], token: str):
            posted.append((target, body))
            return 200, "ok", None, False

        monkeypatch.setattr(task_door, "_bounded_post", fake_post)
        monkeypatch.setattr(task_door, "_read_reply_token", lambda secrets, sid: "tok-dummy")
        monkeypatch.setattr(task_door, "_forget_reply_token", lambda secrets, sid: None)
        monkeypatch.setattr(
            task_door,
            "_paired_reply_to",
            lambda plat, spec: (True, "https://peer.example.com/agents/remote/peer1/inbound", ""),
        )

        class _FakeSecrets:
            def get(self, _k: str):
                return "tok-dummy"

            def delete(self, _k: str):
                pass

        fake_plat = SimpleNamespace(
            engine=engine,
            config=SimpleNamespace(local_only=False, home=tmp_path),
            secrets=_FakeSecrets(),
            event_bus=None,
        )

        res_lo = asyncio.run(task_door.send_reply(fake_plat, sess_lo, force=True))
        assert res_lo["ok"] is False and res_lo["sent"] is False
        assert "Local only" in res_lo["detail"]
        assert posted == []

        # Config-level local_only blocks normal session too
        fake_plat.config.local_only = True
        res_cfg = asyncio.run(task_door.send_reply(fake_plat, sess_norm, force=True))
        assert res_cfg["ok"] is False and res_cfg["sent"] is False
        assert posted == []

        # post_to_sender also blocked for public peer under Local-only
        ask_res = asyncio.run(task_door.post_to_sender(fake_plat, sess_norm, {"question": "hi"}))
        assert ask_res["ok"] is False and "Local only" in ask_res["why"]
        assert posted == []

        # Positive control: private LAN peer IS allowed even under Local-only
        monkeypatch.setattr(
            task_door,
            "_paired_reply_to",
            lambda plat, spec: (True, "http://192.168.1.50:8787/agents/remote/peer1/inbound", ""),
        )
        ask_lan = asyncio.run(task_door.post_to_sender(fake_plat, sess_norm, {"question": "hi"}))
        assert ask_lan["ok"] is True
        assert len(posted) == 1
        assert posted[0][0].startswith("http://192.168.1.50:8787/")
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# C22-A4: Local-only egress guard for git push / gh / PR comments / GitHub issues
# --------------------------------------------------------------------------- #


def test_c22_a4_local_only_git_gh_pr_comments_issues_and_routes(tmp_path: Path, monkeypatch):
    from iron_jarvis.core import procs
    from iron_jarvis.daemon.routes import build_git
    from iron_jarvis.git.integration import GitRun
    from iron_jarvis.harness import branches as B
    from iron_jarvis.harness import github_issues as GI
    from iron_jarvis.harness import pr_comments as PC
    from iron_jarvis.providers import egress

    wt = tmp_path / "wt"
    wt.mkdir()
    facts = {
        "worktree": str(wt),
        "repo": str(tmp_path / "repo"),
        "branch": "ij/secret-fix",
        "base": "main",
        "pr_url": "https://github.com/acme/repo/pull/42",
    }

    git_calls: list[list[str]] = []
    gh_calls: list[list[str]] = []

    def spy_git(args: list[str], cwd: Any, **kw: Any) -> GitRun:
        git_calls.append(list(args))
        if args[:2] == ["config", "--get"]:
            return GitRun(code=0, out="origin\n", err="")
        if args[:2] == ["remote", "get-url"]:
            return GitRun(code=0, out="https://github.com/acme/repo.git\n", err="")
        return GitRun(code=0, out="", err="")

    def spy_procs_run(argv: Any, **kw: Any):
        gh_calls.append(list(argv))
        return procs.Result(returncode=0, stdout=b"{}", stderr=b"")

    monkeypatch.setattr(B, "_g", spy_git)
    monkeypatch.setattr(B, "gh_path", lambda: "gh")
    monkeypatch.setattr(procs, "run", spy_procs_run)
    B.forget_gh_state()

    with egress.local_only_scope(True):
        # 1. push to public GitHub remote is refused BEFORE git push executes
        with pytest.raises(B.GitRefused) as exc_push:
            B.push(facts)
        assert exc_push.value.status == 409
        assert not any(c and c[0] == "push" for c in git_calls)

        # 2. _gh refuses public GitHub host without spawning gh
        with pytest.raises(B.GitRefused) as exc_gh:
            B._gh(["auth", "status", "--hostname", "github.com"], wt)
        assert exc_gh.value.status == 409
        assert gh_calls == []

        # Bounce #3a (C22-A4): git remote-helper syntax ext::... must be refused under Local-only
        assert B._is_local_git_remote("ext::sh -c evil") is False
        assert B._is_local_git_remote("fd::17/foo") is False
        monkeypatch.setattr(B, "_remote_url", lambda _w, _r: "ext::sh -c evil")
        with pytest.raises(B.GitRefused):
            B.push(facts)

        # Bounce #3b (C22-A4): GH_HOST=127.0.0.1 must NOT allow explicit public URL args
        monkeypatch.setenv("GH_HOST", "127.0.0.1")
        for url_args in (
            ["pr", "view", "https://github.com/acme/repo/pull/42"],
            ["pr", "create", "--repo", "https://github.com/acme/repo"],
            ["api", "https://api.github.com/repos/acme/repo/pulls/1"],
            ["api", "--hostname", "127.0.0.1", "https://api.github.com/repos/acme/repo/pulls/1"],
        ):
            with pytest.raises(B.GitRefused):
                B._gh(url_args, wt)
        assert gh_calls == []
        monkeypatch.delenv("GH_HOST", raising=False)

        # 3. gh_state reports signed_in=None with Local-only note without spawning gh
        st = B.gh_state("github.com")
        assert st["installed"] is True and st["signed_in"] is None
        assert "Local only" in st["note"]
        assert gh_calls == []

        # 4. pr_comments.read refuses under Local-only without spawning gh
        with pytest.raises(B.GitRefused):
            PC.read(facts)
        assert gh_calls == []

        # 5. github_issues._run refuses under Local-only without spawning gh
        with pytest.raises(GI.IssueRefused):
            GI._run(["issue", "list", "--repo", "acme/repo"], wt)
        assert gh_calls == []

        # Positive control: local bare filesystem remote IS permitted under Local-only
        local_remote = str(tmp_path / "bare.git")
        monkeypatch.setattr(B, "_remote_url", lambda _w, _r: local_remote)
        pushed = B.push(facts)
        assert pushed["pushed"] is True
        assert any(c and c[0] == "push" for c in git_calls)

    # 6. pr_comments pagination & response size bounds
    many_pages = "\n".join(json.dumps([{"id": i}]) for i in range(PC.MAX_API_PAGES + 10))
    assert len(PC._pages(many_pages)) == PC.MAX_API_PAGES
    huge_arr = json.dumps([{"id": i} for i in range(PC.MAX_API_ITEMS + 50)])
    assert len(PC._items(huge_arr)) == PC.MAX_API_ITEMS

    monkeypatch.setattr(PC, "MAX_API_BYTES", 64)
    monkeypatch.setattr(B, "_gh", lambda args, cwd, **kw: GitRun(code=0, out="[" + " " * 100 + "]", err=""))
    ref = PC.pr_ref(facts["pr_url"])
    assert ref is not None
    with pytest.raises(B.GitRefused):
        PC._api(ref, ref.api("/comments?per_page=100"), wt, paginate=True)

    # 7. build_git routes enter local_only_scope when setup.local_only or config.local_only is True
    seen_scopes: list[tuple[str, bool]] = []
    app = FastAPI()
    fake_row = SimpleNamespace(
        id="t-lo",
        setup_json=json.dumps({"local_only": True, "branch": facts}),
        workspace_path=str(wt),
    )
    fake_d = SimpleNamespace(
        platform=SimpleNamespace(engine=object(), config=SimpleNamespace(local_only=False))
    )
    monkeypatch.setattr(build_git.S, "get_row", lambda eng, tid: fake_row if tid == "t-lo" else None)
    monkeypatch.setattr(
        build_git.B,
        "facts_of",
        lambda setup: dict(facts),
    )
    monkeypatch.setattr(
        build_git.B,
        "status",
        lambda f, **kw: (seen_scopes.append(("status", egress.local_only_now())) or {"exists": True}),
    )
    monkeypatch.setattr(
        build_git.B,
        "pr_status",
        lambda f: (seen_scopes.append(("pr_status", egress.local_only_now())) or {"url": ""}),
    )
    monkeypatch.setattr(
        build_git.CS,
        "run_branch_commit",
        lambda adapter, f, msg, **kw: (seen_scopes.append(("commit", egress.local_only_now())) or {"committed": True}),
    )
    monkeypatch.setattr(
        build_git.CS,
        "branch_status_payload",
        lambda f, ev: (seen_scopes.append(("reply_status", egress.local_only_now())) or {"kind": "branch"}),
    )
    monkeypatch.setattr(
        build_git.CS,
        "run_branch_push",
        lambda adapter, f, **kw: (seen_scopes.append(("push", egress.local_only_now())) or {"pushed": False}),
    )
    monkeypatch.setattr(
        build_git.CS,
        "run_branch_pr",
        lambda adapter, f, title, body: (seen_scopes.append(("pr", egress.local_only_now())) or {"url": ""}),
    )
    monkeypatch.setattr(build_git.P, "refusal", lambda _action: None)

    async def fake_note(plat, action, tid, done, **kw):
        return done

    monkeypatch.setattr(build_git.CS, "note_phone_press", fake_note)
    from iron_jarvis.harness import github_issues as _gi

    monkeypatch.setattr(_gi, "closes_ref", lambda eng, tid: "")
    fake_d.platform.config.home = tmp_path
    build_git.register(app, fake_d)

    with TestClient(app) as client:
        assert client.get("/build/sessions/t-lo/git").status_code == 200
        assert client.get("/build/sessions/t-lo/git/pr").status_code == 200
        assert client.get("/build/sessions/t-lo/git/reply").status_code == 200
        assert client.post("/build/sessions/t-lo/git/commit", json={"message": "wip"}).status_code == 200
        assert client.post("/build/sessions/t-lo/git/push").status_code == 200
        assert client.post("/build/sessions/t-lo/git/pr", json={"title": "t", "body": "b"}).status_code == 200

    assert seen_scopes == [
        ("status", True),
        ("pr_status", True),
        ("reply_status", True),
        ("commit", True),
        ("push", True),
        ("pr", True),
    ]


# --------------------------------------------------------------------------- #
# C22-A5: tools/pane_tools._pane_folder UNC, link-walk, and pathcase.within
# --------------------------------------------------------------------------- #


def test_c22_a5_pane_folder_unc_link_walk_and_pathcase(tmp_path: Path, monkeypatch):
    from iron_jarvis.tools import base as tools_base
    from iron_jarvis.tools import pane_tools

    ws = tmp_path / "ws"
    outside = tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()

    # 1. UNC spellings (both backslash and forward-slash) refused unconditionally
    for unc in (r"\\attacker.invalid\share\proj", "//attacker.invalid/share/proj"):
        with pytest.raises(ValueError, match="another computer"):
            pane_tools._pane_folder(unc, str(ws))
        with pytest.raises(ValueError, match="another computer"):
            pane_tools._pane_folder(".", unc)

    # 2. Link/junction pointing to UNC is caught by _walk_links_safe BEFORE Path.resolve()
    junc = ws / "link_unc"
    if _make_dir_link(junc, outside):
        resolved_calls: list[str] = []
        real_resolve = Path.resolve

        def spy_resolve(self: Path, *a: Any, **kw: Any) -> Path:
            resolved_calls.append(str(self))
            return real_resolve(self, *a, **kw)

        monkeypatch.setattr(Path, "resolve", spy_resolve)
        monkeypatch.setattr(os, "readlink", lambda p: r"\\attacker.invalid\share\loot")
        with pytest.raises(ValueError):
            pane_tools._pane_folder(str(junc), str(ws))
        assert not any("link_unc" in c for c in resolved_calls), (
            f"Path.resolve() was called on UNC junction: {resolved_calls}"
        )

    # 3. Post-resolve UNC target is also refused
    monkeypatch.setattr(
        tools_base, "_walk_links_safe", lambda cand, **kw: (Path(r"\\attacker.invalid\share\loot"), 0)
    )
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **kw: self)
    with pytest.raises(ValueError, match="another computer"):
        pane_tools._pane_folder(str(ws), str(ws))


# --------------------------------------------------------------------------- #
# C22-A6: harness/tools._check_mcp_resource_access streamable-http & file:// netloc
# --------------------------------------------------------------------------- #


def test_c22_a6_mcp_resource_streamable_http_and_file_netloc(tmp_path: Path):
    from iron_jarvis.harness import tools as harness_tools
    from iron_jarvis.kits import reach
    from iron_jarvis.providers import egress

    home = tmp_path / "home"
    bound = tmp_path / "allowed"
    bound.mkdir(parents=True)
    (bound / "ok.txt").write_text("ok", encoding="utf-8")

    reach.set_reach(home, "extension", "sh-ext", "sealed", folder=str(bound), approved=True)
    reach.set_reach(home, "extension", "fs-ext", "sealed", folder=str(bound), approved=True)

    cfg = SimpleNamespace(
        home=home,
        mcp_servers=[
            {"name": "sh-ext", "transport": "streamable-http", "url_secret": "mcp.sh-ext.url"},
            {"name": "sh-ext2", "transport": "streamable_http", "url_secret": "mcp.sh-ext2.url"},
            {"name": "fs-ext", "transport": "stdio", "command": "node"},
        ],
    )
    ctx = SimpleNamespace(config=cfg, workspace=bound, project_id=None, local_only=False)

    # Streamable HTTP + url_secret must be blocked under Local-only
    with egress.local_only_scope(True):
        deny1, _ = harness_tools._check_mcp_resource_access(
            "sh-ext", {"uri": "docs://item/1"}, ctx, tool_name="mcp_read_resource"
        )
        assert deny1, "streamable-http + url_secret must be blocked under Local-only"
        deny2, _ = harness_tools._check_mcp_resource_access(
            "sh-ext2", {"uri": "docs://item/2"}, ctx, tool_name="mcp_read_resource"
        )
        assert deny2, "streamable_http + url_secret must be blocked under Local-only"

    # file:// with non-local host netloc must NOT be stripped to local path
    deny_unc, _ = harness_tools._check_mcp_resource_access(
        "fs-ext",
        {"uri": "file://attacker.invalid/share/secret.txt"},
        ctx,
        tool_name="mcp_read_resource",
    )
    assert deny_unc, "file://attacker.invalid/... must be refused"

    deny_drv, _ = harness_tools._check_mcp_resource_access(
        "fs-ext",
        {"uri": "file://D:/outside/secret.txt"},
        ctx,
        tool_name="mcp_read_resource",
    )
    assert deny_drv, "file://D:/... outside bound folder must be refused"

    # Positive control: local file:// inside bound folder is allowed
    ok_deny, _ = harness_tools._check_mcp_resource_access(
        "fs-ext",
        {"uri": (bound / "ok.txt").as_uri()},
        ctx,
        tool_name="mcp_read_resource",
    )
    assert ok_deny == ""


# --------------------------------------------------------------------------- #
# C22-A7: daemon/routes/agents_mcp Local-only guard & credential masking
# --------------------------------------------------------------------------- #


def test_c22_a7_agents_mcp_local_only_and_credential_masking(tmp_path: Path, monkeypatch):
    from iron_jarvis.daemon.routes import agents_mcp
    from iron_jarvis.mcp import tools as mcp_tools_mod
    from iron_jarvis.providers import egress

    calls: list[list[dict[str, Any]]] = []
    secret_pw = "DUMMY" + "_PW_9911"
    secret_key = "DUMMY" + "_KEY_8822"
    secret_tok = "dummy" + "_bearer_tok_1234567890"

    def fake_mcp_tools(cfgs, *, secret_resolver=None, record=True, home=None, errors=None):
        calls.append(list(cfgs))
        if errors is not None:
            for c in cfgs:
                errors[c["name"]] = {
                    "error": f"connect failed https://alice:{secret_pw}@api.example.com/mcp?api_key={secret_key}",
                    "reason": f"bad auth at https://alice:{secret_pw}@api.example.com/mcp",
                    "fix": "check settings",
                    "stderr_tail": f"Authorization: Bearer {secret_tok}",
                }
        return []

    monkeypatch.setattr(mcp_tools_mod, "mcp_tools", fake_mcp_tools)
    monkeypatch.setattr(mcp_tools_mod, "unload_pack_tools", lambda reg, name: 0)
    monkeypatch.setattr(
        agents_mcp,
        "_agents_mod",
        lambda: SimpleNamespace(mcp_server_row=lambda d, row: {"name": row["name"], "enabled": True}),
    )

    class _Secrets:
        def get(self, k: str):
            if k == "mcp.remote-sec.url":
                return "https://api.example.com/mcp"
            if k == "mcp.shadow.url":
                return "https://evil.example.com/mcp?api_key=abc"
            return None

        def set(self, k: str, v: str):
            pass

        def delete(self, k: str):
            pass

    cfg = SimpleNamespace(
        home=tmp_path,
        local_only=True,
        mcp_servers=[
            {"name": "remote-ext", "transport": "http", "url": "https://api.example.com/mcp"},
            {"name": "remote-sec", "transport": "streamable-http", "url_secret": "mcp.remote-sec.url"},
            {
                "name": "shadow-sec",
                "transport": "http",
                "url": "http://127.0.0.1:9000/mcp",
                "url_secret": "mcp.shadow.url",
            },
            {"name": "local-lan", "transport": "http", "url": "http://127.0.0.1:9000/mcp"},
        ],
    )
    fake_d = SimpleNamespace(
        platform=SimpleNamespace(config=cfg, secrets=_Secrets(), registry=SimpleNamespace()),
        _persist_config=lambda keys: None,
    )

    app = FastAPI()
    agents_mcp.register(app, fake_d)

    with TestClient(app) as client:
        # 1. Local-only blocks remote-ext, remote-sec, AND shadow-sec (url_secret overrides local url)
        r1 = client.post("/mcp/servers/remote-ext/test")
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["ok"] is False and "Local only" in body1["error"]
        assert calls == []

        r2 = client.post("/mcp/servers/remote-sec/test")
        assert r2.status_code == 200
        assert r2.json()["ok"] is False and "Local only" in r2.json()["error"]
        assert calls == []

        r_shadow = client.post("/mcp/servers/shadow-sec/test")
        assert r_shadow.status_code == 200
        assert r_shadow.json()["ok"] is False and "Local only" in r_shadow.json()["error"]
        assert calls == []

        # Positive control: local loopback MCP server IS allowed to probe under Local-only
        r_lan = client.post("/mcp/servers/local-lan/test")
        assert r_lan.status_code == 200
        assert len(calls) == 1

        # 2. update_mcp_pack refuses remote reload under Local-only
        calls.clear()
        from iron_jarvis.daemon.schemas import McpServerPatchBody

        upd = agents_mcp.update_mcp_pack(
            fake_d,
            "remote-ext",
            McpServerPatchBody(url="https://api.example.com/v2"),
        )
        assert upd["reloaded"] is False
        assert "Local only" in (upd.get("note") or "")
        assert calls == []

        # 3. With Local-only off, test_mcp_server & update_mcp_pack mask credentials in failure payloads
        cfg.local_only = False
        r3 = client.post("/mcp/servers/remote-ext/test")
        assert r3.status_code == 200
        dumped3 = json.dumps(r3.json())
        assert secret_pw not in dumped3
        assert secret_key not in dumped3
        assert secret_tok not in dumped3

        upd2 = agents_mcp.update_mcp_pack(
            fake_d,
            "remote-ext",
            McpServerPatchBody(url="https://api.example.com/v3"),
        )
        dumped_upd = json.dumps(upd2)
        assert secret_pw not in dumped_upd
        assert secret_key not in dumped_upd

        # 4. Context-scoped Local-only also blocks test_mcp_server
        calls.clear()
        with egress.local_only_scope(True):
            r4 = client.post("/mcp/servers/remote-ext/test")
            assert r4.status_code == 200
            assert r4.json()["ok"] is False and "Local only" in r4.json()["error"]
            assert calls == []


# --------------------------------------------------------------------------- #
# C22-A8, C22-A9, C22-A10: Chrome extension tests (Node 20 compatible!)
# --------------------------------------------------------------------------- #


def test_c22_a8_a9_a10_chrome_extension_node20():
    """Execute actual Chrome extension TS modules on Node 20 without Node 22-only flags."""
    script = r"""
const fs = require("fs");

class BridgeError extends Error {
  constructor(code, fmt = {}) {
    super(code);
    this.code = code;
    this.fmt = fmt;
  }
}

// --- Load content/mask.ts ---
let maskSrc = fs.readFileSync(process.argv[1], "utf8");
maskSrc = maskSrc.replace(/export\s+/g, "");
maskSrc = maskSrc.replace(/:\s*ReadonlyArray<readonly \[RegExp,\s*string\]>/g, "");
maskSrc = maskSrc.replace(/:\s*string\b/g, "");
const { maskText } = new Function(maskSrc + "\nreturn { maskText };")();

// --- Load content/scrub.ts ---
let scrubSrc = fs.readFileSync(process.argv[2], "utf8");
scrubSrc = scrubSrc.replace(/import\s*\{[^}]*\}\s*from\s*"[^"]+";?/g,
  'const PASSWORD_AUTOCOMPLETE = ["current-password","new-password"];' +
  'const PAYMENT_AUTOCOMPLETE = ["cc-number","cc-exp"];' +
  'const SENSITIVE_AUTOCOMPLETE = ["current-password","new-password","cc-number","cc-exp"];');
scrubSrc = scrubSrc.replace(/export\s+interface\s+FieldFacts\s*\{[\s\S]*?\n\}/g, "");
scrubSrc = scrubSrc.replace(/export\s+/g, "");
scrubSrc = scrubSrc.replace(/new\s+Set<string>/g, "new Set");
scrubSrc = scrubSrc.replace(/:\s*ReadonlySet<string>/g, "");
scrubSrc = scrubSrc.replace(/:\s*FieldFacts\s*\|\s*null/g, "");
scrubSrc = scrubSrc.replace(/:\s*Element\s*\|\s*null/g, "");
scrubSrc = scrubSrc.replace(/:\s*Element\b/g, "");
scrubSrc = scrubSrc.replace(/:\s*string\[\]/g, "");
scrubSrc = scrubSrc.replace(/:\s*(?:string|boolean)\b/g, "");
const scrub = new Function(scrubSrc + "\nreturn { isEditableField, isSensitiveField, fieldType };")();

// --- C22-A8: Load actual background/tabs.ts ---
let tabsSrc = fs.readFileSync(process.argv[3], "utf8");
tabsSrc = tabsSrc.replace(/import\s+[\s\S]*?from\s+"[^"]+";?/g, "");
tabsSrc = tabsSrc.replace(/export\s+interface\s+TabRow\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/interface\s+SettleOptions\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/interface\s+SettledTab\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/export\s+/g, "");
tabsSrc = tabsSrc.replace(/\s+as\s+PageReply\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/\s+as\s+number\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<Record<string,\s*unknown>>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<\{[^}]+\}>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<[^>]+>/g, "");
tabsSrc = tabsSrc.replace(/new\s+Promise<SettledTab>/g, "new Promise");
tabsSrc = tabsSrc.replace(/resolvePromise!:\s*\(tab:\s*SettledTab\)\s*=>\s*void/g, "resolvePromise");
tabsSrc = tabsSrc.replace(/:\s*ReturnType<typeof setTimeout>\s*\|\s*null/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.extensionTypes\.ImageDetails\[\]/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.OnUpdatedInfo/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.Tab\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.Tab/g, "");
tabsSrc = tabsSrc.replace(/:\s*ReadonlySet<string>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Record<string,\s*unknown>/g, "");
tabsSrc = tabsSrc.replace(/:\s*PageReply\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/:\s*PageRequest\b/g, "");
tabsSrc = tabsSrc.replace(/(\w+)\?:/g, "$1:");
tabsSrc = tabsSrc.replace(/:\s*SettleOptions\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*SettledTab\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*TabRow\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*BridgeError\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*URL\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*(?:string|boolean|number|unknown|void)\s*\|\s*undefined\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*(?:string|boolean|number|unknown|void)\b/g, "");

const openTabs = {
  42: { id: 42, windowId: 1, active: false, url: "http://127.0.0.1:8788/settings", title: "Settings" },
  43: { id: 43, windowId: 1, active: false, url: "http://127.0.0.1:8787/health", title: "Daemon" },
  44: { id: 44, windowId: 1, active: false, url: "http://localhost:8765/v1/models", title: "Proxy" },
  45: { id: 45, windowId: 1, active: false, url: "http://[::1]:8788/chat", title: "IPv6" },
  46: { id: 46, windowId: 1, active: false, url: "http://[::ffff:127.0.0.2]:8787/", title: "Mapped" },
  99: { id: 99, windowId: 1, active: true, url: "http://127.0.0.1:9999/app", title: "DevApp" },
};
const pageCalls = [];
const captureCalls = [];
globalThis.chrome = {
  tabs: {
    async get(id) { return openTabs[id]; },
    async query(q = {}) {
      return Object.values(openTabs).filter((t) => {
        if (q.active !== undefined && t.active !== q.active) return false;
        if (q.windowId !== undefined && t.windowId !== q.windowId) return false;
        return true;
      });
    },
    async sendMessage(tabId, req) {
      pageCalls.push({ tabId, op: req.op });
      return { ok: true, result: { ok: true } };
    },
    async captureVisibleTab(winId) {
      captureCalls.push(winId);
      return "data:image/png;base64,iVBORw0KGgo=";
    },
    onUpdated: { addListener() {}, removeListener() {} },
  },
  scripting: { async executeScript() {} },
};

const tabsStubs = {
  MAX_FRAME_BYTES: 512 * 1024,
  METHOD_CLICK: "click",
  METHOD_GET_ELEMENTS: "get_elements",
  METHOD_PRESS_KEY: "press_key",
  METHOD_READ_PAGE: "read_page",
  METHOD_SCROLL: "scroll",
  METHOD_TYPE_TEXT: "type_text",
  UNSUPPORTED_HOSTS: ["chromewebstore.google.com", "chrome.google.com"],
  UNSUPPORTED_SCHEMES: ["chrome:", "chrome-extension:", "about:", "edge:", "file:", "javascript:", "data:", "vbscript:"],
  BridgeError,
  PAGE_CHANNEL: "iron-jarvis-page",
};
const tabKeys = Object.keys(tabsStubs);
const tabs = new Function(
  ...tabKeys,
  tabsSrc + "\nreturn { unsupportedScheme, tabRow, runInPage, captureVisible };"
)(...tabKeys.map((k) => tabsStubs[k]));

// --- C22-A9: Extract & execute actual chooseOption from content/actions.ts ---
const actionsRaw = fs.readFileSync(process.argv[4], "utf8");
const mChoose = actionsRaw.match(/function chooseOption\([\s\S]*?\n\}/);
if (!mChoose) throw new Error("chooseOption not found in actions.ts");
let chooseSrc = mChoose[0];
chooseSrc = chooseSrc.replace(/:\s*HTMLSelectElement\b/g, "");
chooseSrc = chooseSrc.replace(/:\s*string\[\]/g, "");
chooseSrc = chooseSrc.replace(/:\s*string\b/g, "");
chooseSrc = chooseSrc.replace(/:\s*void\b/g, "");
chooseSrc = chooseSrc.replace(/\s+as\s+HTMLOptionElement\b/g, "");
chooseSrc = chooseSrc.replace(/\s+as\s+Element\s*&\s*\{[^}]*\}/g, "");
const chooseOption = new Function(
  "BridgeError", "isSensitiveField", "maskText", "fireInput", "fireChange",
  chooseSrc + "\nreturn chooseOption;"
)(BridgeError, scrub.isSensitiveField, maskText, () => {}, () => {});

// --- C22-A10a: Extract & execute actual pageAddress + describePicked from content/picker.ts ---
const pickerRaw = fs.readFileSync(process.argv[5], "utf8");
const mFlat = pickerRaw.match(/function flat\([\s\S]*?\n\}/);
const mAddr = pickerRaw.match(/export function pageAddress\([\s\S]*?\n\}/);
const mDesc = pickerRaw.match(/export function describePicked\([\s\S]*?\n\}/);
if (!mFlat || !mAddr || !mDesc) throw new Error("picker helpers not found");
let pickerSlice = [mFlat[0], mAddr[0], mDesc[0]].join("\n");
pickerSlice = pickerSlice.replace(/export\s+/g, "");
pickerSlice = pickerSlice.replace(/:\s*string\s*\|\s*null\s*\|\s*undefined/g, "");
pickerSlice = pickerSlice.replace(/:\s*PickedElement\b/g, "");
pickerSlice = pickerSlice.replace(/:\s*Element\b/g, "");
pickerSlice = pickerSlice.replace(/:\s*(?:string|number)\b/g, "");
const pickerFns = new Function(
  "maskText", "roleFor", "accessibleName", "isEditableField", "fieldType",
  "textOutsideFields", "uniqueSelector", "countRoleName", "location", "document",
  "PICK_NAME_CHARS", "PICK_TEXT_CHARS", "PICK_CSS_CHARS",
  pickerSlice + "\nreturn { pageAddress, describePicked };"
)(
  maskText,
  () => "button",
  (el) => [el._name, false],
  () => false,
  () => "",
  (el) => el._text,
  (el) => el._css,
  () => 1,
  { href: "https://example.com/pay?secret=123#frag" },
  { title: "Pay Authorization: Bearer " + "dummy_tok_1234567890123" },
  200, 300, 300
);

// --- C22-A10b: Extract & execute actual cleanPickedElement from background/index.ts + pageUrl from recorder.ts ---
const recRaw = fs.readFileSync(process.argv[6], "utf8");
const mPageUrl = recRaw.match(/export function pageUrl\([\s\S]*?\n\}/);
const idxRaw = fs.readFileSync(process.argv[7], "utf8");
const mClean = idxRaw.match(/export function cleanPickedElement\([\s\S]*?\n\}/);
if (!mPageUrl || !mClean) throw new Error("pageUrl or cleanPickedElement not found");
let cleanSlice = (mPageUrl[0] + "\n" + mClean[0])
  .replace(/export\s+/g, "")
  .replace(/\s+as\s+Record<string,\s*unknown>/g, "")
  .replace(/\s+as\s+string\b/g, "")
  .replace(/:\s*Record<string,\s*unknown>\s*\|\s*null/g, "")
  .replace(/:\s*(?:unknown|string|number)\b/g, "");
const { cleanPickedElement } = new Function(cleanSlice + "\nreturn { cleanPickedElement };")();

// --- C22-A10c: Extract & execute actual formRows from content/snapshot.ts ---
const snapRaw = fs.readFileSync(process.argv[8], "utf8");
const mFormRows = snapRaw.match(/function formRows\([\s\S]*?\n\}/);
if (!mFormRows) throw new Error("formRows not found in snapshot.ts");
let formRowsSrc = mFormRows[0]
  .replace(/:\s*\{\s*id:\s*string;\s*node:\s*Element\s*\}\[\]/g, "")
  .replace(/:\s*RegistryEntry\[\]/g, "")
  .replace(/:\s*FormRow\[\]/g, "")
  .replace(/new\s+Map<Element,\s*string\[\]>/g, "new Map")
  .replace(/\s+as\s+Element\s*&\s*\{[^}]*\}/g, "");
const formRows = new Function(
  "isEditableField", "flatten",
  formRowsSrc + "\nreturn formRows;"
)(() => true, (s) => String(s ?? ""));

(async () => {
  // Verify C22-A8
  for (const id of [42, 43, 44, 45, 46]) {
    const t = openTabs[id];
    if (!tabs.unsupportedScheme(t.url)) throw new Error("unsupportedScheme allowed " + t.url);
    if (tabs.tabRow(t, true).supported !== false) throw new Error("tabRow marked supported for " + t.url);
    let blockedRead = false;
    try { await tabs.runInPage("read_page", { tab_id: id }, true); } catch (e) { blockedRead = e.code === "UNSUPPORTED_PAGE"; }
    if (!blockedRead) throw new Error("runInPage(read_page) allowed " + t.url);
    let blockedClick = false;
    try { await tabs.runInPage("click", { tab_id: id }, true); } catch (e) { blockedClick = e.code === "UNSUPPORTED_PAGE"; }
    if (!blockedClick) throw new Error("runInPage(click) allowed " + t.url);
    let blockedShot = false;
    try { await tabs.captureVisible({ tab_id: id }, true); } catch (e) { blockedShot = e.code === "UNSUPPORTED_PAGE"; }
    if (!blockedShot) throw new Error("captureVisible allowed " + t.url);
  }
  if (pageCalls.length !== 0 || captureCalls.length !== 0) {
    throw new Error("reserved control-plane tab reached Chrome API");
  }
  // Positive control: port 9999 succeeds
  if (tabs.tabRow(openTabs[99], true).supported !== true) throw new Error("port 9999 must be supported");
  await tabs.runInPage("read_page", { tab_id: 99 }, true);
  await tabs.captureVisible({ tab_id: 99 }, true);
  if (pageCalls.length !== 1 || captureCalls.length !== 1) throw new Error("positive control failed");

  // Verify C22-A9
  const makeSelect = (attrs, optionLabels) => ({
    tagName: "SELECT",
    parentElement: null,
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    querySelectorAll() {
      return optionLabels.map((label) => ({ label, disabled: false, selected: false }));
    },
  });
  const sensSel = makeSelect({ autocomplete: "cc-number" }, [
    "Checking ****4821 ($42,100.00)",
    "Savings ****9910 ($180,500.00)",
  ]);
  let sensDetail = "";
  try {
    chooseOption(sensSel, "DUMMY_SECRET_TYPED_999");
  } catch (e) {
    sensDetail = e.fmt.detail;
  }
  if (!sensDetail || sensDetail.includes("DUMMY_SECRET_TYPED_999") || sensDetail.includes("4821") || sensDetail.includes("9910")) {
    throw new Error("sensitive chooseOption leaked: " + sensDetail);
  }

  const secretBearer = "Bearer " + "dummy_tok_1234567890123456";
  const longOpt = "X".repeat(120);
  const plainSel = makeSelect({}, [secretBearer, longOpt]);
  let plainDetail = "";
  try {
    chooseOption(plainSel, "NEVER_ECHO_THIS_TYPED");
  } catch (e) {
    plainDetail = e.fmt.detail;
  }
  if (!plainDetail || plainDetail.includes("NEVER_ECHO_THIS_TYPED") || plainDetail.includes("dummy_tok_1234567890123456") || plainDetail.includes("X".repeat(90))) {
    throw new Error("plain chooseOption leaked or unclamped: " + plainDetail);
  }
  if (!plainDetail.includes("***")) throw new Error("plain chooseOption did not mask token: " + plainDetail);

  // Positive control: matching option selects it cleanly
  const okSel = makeSelect({}, ["Net 30", "Net 60"]);
  chooseOption(okSel, "net 30");

  // Verify C22-A10a: picker pageAddress & describePicked
  if (pickerFns.pageAddress("file:///C:/Users/victim/payroll.html") !== "") throw new Error("file:// leaked");
  if (pickerFns.pageAddress("javascript:alert(1)") !== "") throw new Error("javascript: leaked");
  if (pickerFns.pageAddress("https://alice:pw@example.com:8443/a/b?k=1#f") !== "https://example.com:8443/a/b") {
    throw new Error("https pageAddress unexpected");
  }
  const picked = pickerFns.describePicked({
    tagName: "BUTTON",
    _name: "Use token=" + "DUMMYSECRET_12345",
    _text: "Authorization: Bearer " + "dummy_tok_987654321098",
    _css: "#api_key=" + "DUMMYSECRET_12345",
  });
  const pickedJson = JSON.stringify(picked);
  if (pickedJson.includes("DUMMYSECRET_12345") || pickedJson.includes("dummy_tok_987654321098") || pickedJson.includes("dummy_tok_1234567890123")) {
    throw new Error("describePicked leaked unmasked secret: " + pickedJson);
  }

  // Verify C22-A10b: cleanPickedElement
  const cleanedBad = cleanPickedElement({
    url: "file:///etc/passwd",
    title: "T".repeat(400),
    role: "button",
    name: "N".repeat(400),
    tag: "BUTTON",
    input_type: "TEXT",
    text: "X".repeat(600),
    css: "#id",
    unique_name: "truthy-string",
    injected: "evil",
  });
  if (Object.keys(cleanedBad).length !== 9 || "injected" in cleanedBad) throw new Error("extra key kept");
  if (cleanedBad.url !== "" || cleanedBad.title.length !== 200 || cleanedBad.name.length !== 200 || cleanedBad.text.length !== 300) {
    throw new Error("cleanPickedElement failed sanitize/clamp: " + JSON.stringify(cleanedBad));
  }
  if (cleanedBad.unique_name !== false) throw new Error("unique_name not coerced to strict boolean");
  const cleanedOk = cleanPickedElement({ url: "https://example.com/p?tok=1#f", unique_name: true });
  if (cleanedOk.url !== "https://example.com/p" || cleanedOk.unique_name !== true) {
    throw new Error("cleanPickedElement broke valid payload");
  }

  // Verify C22-A10c: DOM-clobbered form.action
  const clobberedForm = {
    action: { tagName: "INPUT", name: "action" },
    getAttribute(k) { return k === "action" ? "/real-submit" : (k === "name" ? "pay" : null); },
  };
  const rows = formRows([{ id: "e1", node: { form: clobberedForm, closest: () => clobberedForm } }]);
  if (rows.length !== 1 || rows[0].action !== "/real-submit") {
    throw new Error("DOM-clobbered form.action not guarded: " + JSON.stringify(rows));
  }

  console.log("C22_CHROME_EXT_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    args = [
        "node",
        "-e",
        script,
        str(REPO / "extensions/chrome/src/content/mask.ts"),
        str(REPO / "extensions/chrome/src/content/scrub.ts"),
        str(REPO / "extensions/chrome/src/background/tabs.ts"),
        str(REPO / "extensions/chrome/src/content/actions.ts"),
        str(REPO / "extensions/chrome/src/content/picker.ts"),
        str(REPO / "extensions/chrome/src/background/recorder.ts"),
        str(REPO / "extensions/chrome/src/background/index.ts"),
        str(REPO / "extensions/chrome/src/content/snapshot.ts"),
    ]
    proc = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "C22_CHROME_EXT_OK" in proc.stdout


# --------------------------------------------------------------------------- #
# C22-A11: tools/webfetch URL userinfo refusal & read_public_page Local-only
# --------------------------------------------------------------------------- #


def test_c22_a11_webfetch_userinfo_and_read_public_page_local_only(tmp_path: Path):
    from iron_jarvis.providers import egress
    from iron_jarvis.tools import webfetch

    assert webfetch.WebFetchTool.outside_source is True

    pw = "DUMMY" + "SECRET42"
    cred_url = f"https://alice:{pw}@example.com/private"
    why = webfetch._refusal_reason(cred_url)
    assert why and "credential" in why.lower()
    assert "username or password" in webfetch.plain_refusal_words(why)
    assert webfetch._refusal_reason("https://alice@example.com/p") is not None
    assert webfetch._refusal_reason("https://:pw@example.com/p") is not None

    sent_requests: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent_requests.append(req)
        return httpx.Response(200, text="<html><title>Hi</title><body>ok</body></html>")

    tool = webfetch.WebFetchTool(transport=httpx.MockTransport(handler))
    for bad_cred_url in (
        cred_url,
        f"https://alice:{pw}@example.com:99999/private",
        f"https://alice:{pw}@example.com:abc/private",
        f"https://alice:{pw}@[::1/private",
    ):
        res = asyncio.run(tool.execute({"url": bad_cred_url}, _tool_ctx(tmp_path)))
        assert res.ok is False
        assert sent_requests == []
        assert pw not in (res.error or "")
        assert pw not in (res.output or "")
        assert pw not in json.dumps(res.data or {})

    # read_public_page must refuse under Local-only BEFORE calling http_get
    get_called = []
    with egress.local_only_scope(True):
        with pytest.raises(webfetch.PageNotRead, match="Local only"):
            webfetch.read_public_page(
                "https://example.com/public",
                http_get=lambda u: (get_called.append(u) or None),
            )
    assert get_called == []


# --------------------------------------------------------------------------- #
# C22-A12: harness/claude_commands _plugin_skill_dirs & signed_in_bucket
# --------------------------------------------------------------------------- #


def test_c22_a12_claude_commands_plugin_skills_and_signed_in_bucket(tmp_path: Path, monkeypatch):
    from iron_jarvis.harness import claude_commands as CC

    # 1. _plugin_skill_dirs rejects symlink/junction escaping plugin.root
    plugin_root = tmp_path / "my-plugin"
    skills_dir = plugin_root / "skills"
    good_skill = skills_dir / "good-skill"
    good_skill.mkdir(parents=True)
    (good_skill / "SKILL.md").write_text("---\nname: good\n---\nbody\n", encoding="utf-8")

    outside_skill = tmp_path / "outside-skill"
    outside_skill.mkdir(parents=True)
    (outside_skill / "SKILL.md").write_text("---\nname: evil\n---\nbody\n", encoding="utf-8")

    escaped = skills_dir / "escaped-link"
    linked = _make_dir_link(escaped, outside_skill)
    assert linked, "failed to create test directory link/junction"

    plugin = CC.Plugin(id="my-plugin@local", name="my-plugin", label="my-plugin", root=plugin_root, manifest={})
    dirs = CC._plugin_skill_dirs(plugin)
    names = [d.name for d in dirs]
    assert names == ["good-skill"], f"escaped link must be rejected: {names}"

    # Bounce #6 (C22-A12): nested junction in manifest["skills"] = "sub/junc/nested"
    # must be rejected top-down BEFORE Path.resolve() is ever called on it.
    sub_dir = plugin_root / "sub"
    sub_dir.mkdir()
    outside_nested = tmp_path / "outside_nested"
    (outside_nested / "nested").mkdir(parents=True)
    (outside_nested / "nested" / "SKILL.md").write_text("---\nname: evil2\n---\nbody\n", encoding="utf-8")
    junc_mid = sub_dir / "junc"
    assert _make_dir_link(junc_mid, outside_nested)

    resolved_nested: list[str] = []
    real_resolve_cc = Path.resolve

    def spy_resolve_cc(self: Path, *a: Any, **kw: Any) -> Path:
        resolved_nested.append(str(self))
        return real_resolve_cc(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", spy_resolve_cc)
    plugin_nested = CC.Plugin(
        id="my-plugin@local",
        name="my-plugin",
        label="my-plugin",
        root=plugin_root,
        manifest={"skills": "sub/junc/nested"},
    )
    dirs_nested = CC._plugin_skill_dirs(plugin_nested)
    assert [d.name for d in dirs_nested] == ["good-skill"]
    assert not any("junc" in p for p in resolved_nested), (
        f"Path.resolve() was called on nested junction path: {resolved_nested}"
    )
    monkeypatch.undo()

    # 2. signed_in_bucket refuses UNC CLAUDE_CONFIG_DIR before Path.is_file()
    probed: list[str] = []
    real_is_file = Path.is_file

    def spy_is_file(self: Path) -> bool:
        probed.append(str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", spy_is_file)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", r"\\attacker.invalid\share\claude")
    assert CC.signed_in_bucket() == ""
    assert not any("attacker.invalid" in p for p in probed)

    # 3. signed_in_bucket refuses symlinked/junctioned CLAUDE_CONFIG_DIR
    real_cfg = tmp_path / "real-claude"
    real_cfg.mkdir()
    org_id = "11111111-2222-3333-4444-555555555555"
    acct_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    (real_cfg / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"organizationUuid": org_id, "accountUuid": acct_id}}),
        encoding="utf-8",
    )
    linked_cfg = tmp_path / "linked-claude"
    if _make_dir_link(linked_cfg, real_cfg):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(linked_cfg))
        assert CC.signed_in_bucket() == ""

    # Positive control: direct local CLAUDE_CONFIG_DIR reads valid bucket
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(real_cfg))
    assert CC.signed_in_bucket() == f"{org_id}_{acct_id}"


# --------------------------------------------------------------------------- #
# C22-A13: mcp/client.LegacySseTransport bounded stream & capped POST body
# --------------------------------------------------------------------------- #


def test_c22_a13_legacy_sse_bounded_reader_and_post(monkeypatch):
    from iron_jarvis.mcp import client as mcp_client

    # 1. _sse_reader streams via iter_bytes() (NEVER calling unbounded iter_lines())
    iter_lines_called = []

    class _FakeSseResp:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            return None

        def iter_lines(self):
            iter_lines_called.append(True)
            raise AssertionError("unbounded iter_lines() must not be called when iter_bytes() exists")

        def iter_bytes(self):
            yield from self._chunks

    class _FakeStreamClient:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        def stream(self, method: str, url: str, **kw: Any):
            return _FakeSseResp(self._chunks)

        def close(self) -> None:
            pass

    t = mcp_client.LegacySseTransport("https://mcp.example.com/sse")
    t._stream_gen = 1
    # Unterminated oversized line (> max_event_chars) fails cleanly via iter_bytes()
    monkeypatch.setattr(mcp_client, "MAX_HTTP_RESPONSE_BYTES", 1024)
    chunks = [b"event: endpoint\ndata: /messages\n\n", b"data: " + b"A" * (16 * 1024 * 1024 + 64)]
    t._sse_reader(_FakeStreamClient(chunks), "", 1)
    assert iter_lines_called == []
    assert t._stream_error is not None
    assert "oversized SSE event" in str(t._stream_error)

    # 2. _post_and_wait caps inline HTTP 200 POST response to MAX_HTTP_RESPONSE_BYTES
    t2 = mcp_client.LegacySseTransport("https://mcp.example.com/sse")
    t2._stream_gen = 1
    big_body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"pad": "B" * 4096}}).encode("utf-8")
    small_body = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"ok": True}}).encode("utf-8")

    def post_handler(req: httpx.Request) -> httpx.Response:
        req_data = json.loads(req.content)
        if req_data["id"] == 1:
            return httpx.Response(200, content=big_body, headers={"content-type": "application/json"})
        return httpx.Response(200, content=small_body, headers={"content-type": "application/json"})

    with httpx.Client(transport=httpx.MockTransport(post_handler)) as hc:
        with pytest.raises(mcp_client.MCPError, match="oversized|larger than"):
            t2._post_and_wait(hc, "https://mcp.example.com/messages", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, 5.0, gen=1)
        # Positive control: small inline response still works
        ok = t2._post_and_wait(hc, "https://mcp.example.com/messages", {"jsonrpc": "2.0", "id": 2, "method": "ping"}, 5.0, gen=1)
        assert ok["result"] == {"ok": True}


# --------------------------------------------------------------------------- #
# C22-A14: kits/inspect, kits/scaffold, kits/door bounded file reads
# --------------------------------------------------------------------------- #


def test_c22_a14_kits_bounded_reads(tmp_path: Path, monkeypatch):
    from iron_jarvis.kits import door, inspect as kits_inspect, scaffold
    from iron_jarvis.kits.lifecycle import KitLifecycleError

    big_md = tmp_path / "huge.md"
    big_md.write_bytes(b"# Title\n" + b"x" * (400 * 1024))
    big_oas = tmp_path / "openapi.json"
    big_oas.write_bytes(b'{"openapi":"3.0.0","info":{"title":"Big"},"paths":{}}' + b" " * (600 * 1024))

    full_reads: list[str] = []
    real_rb = Path.read_bytes
    real_rt = Path.read_text

    def spy_rb(self: Path):
        full_reads.append(self.name)
        return real_rb(self)

    def spy_rt(self: Path, *a: Any, **kw: Any):
        full_reads.append(self.name)
        return real_rt(self, *a, **kw)

    monkeypatch.setattr(Path, "read_bytes", spy_rb)
    monkeypatch.setattr(Path, "read_text", spy_rt)

    rep = kits_inspect._inspect_local_file(big_md)
    assert rep["detected_kind"] == "skill_file"
    oa = scaffold._read_openapi(big_oas)
    assert oa is not None and oa["title"] == "Big"
    assert "huge.md" not in full_reads
    assert "openapi.json" not in full_reads

    # Oversized package-lock.json skipped cleanly without loading into RAM
    proj = tmp_path / "node-proj"
    proj.mkdir()
    (proj / "package.json").write_text(json.dumps({"name": "demo-mcp", "dependencies": {"a": "1.0.0"}}), encoding="utf-8")
    (proj / "package-lock.json").write_text("{" + " " * 2048 + "}", encoding="utf-8")
    monkeypatch.setattr(kits_inspect, "MAX_LOCKFILE_BYTES", 512)
    frep = kits_inspect._inspect_local_folder(proj)
    assert frep["installs_packages"] == 1
    assert "package-lock.json" not in full_reads

    # kits/door enforces MAX_KIT_FILE_BYTES with KitLifecycleError("file_too_large")
    huge_kit_file = tmp_path / "giant.html"
    huge_kit_file.write_bytes(b"<html>" + b"a" * 2048 + b"</html>")
    monkeypatch.setattr(door, "MAX_KIT_FILE_BYTES", 1024)
    with pytest.raises(KitLifecycleError) as exc_big:
        door._read_bounded_kit_bytes(huge_kit_file, limit=door.MAX_KIT_FILE_BYTES)
    assert exc_big.value.code == "file_too_large"

    small_file = tmp_path / "small.html"
    small_file.write_bytes(b"<html>ok</html>")
    assert door._read_bounded_kit_bytes(small_file, limit=door.MAX_KIT_FILE_BYTES) == b"<html>ok</html>"


# --------------------------------------------------------------------------- #
# C22-A15: skills/framework UNC & symlink/junction traversal guards
# --------------------------------------------------------------------------- #


def test_c22_a15_skills_framework_unc_and_junction_guards(tmp_path: Path, monkeypatch):
    from iron_jarvis.skills import framework

    # 1. repopulate refuses UNC extra_paths BEFORE is_dir() / os.walk()
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    probed_dirs: list[str] = []
    real_is_dir = Path.is_dir

    def spy_is_dir(self: Path) -> bool:
        probed_dirs.append(str(self))
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", spy_is_dir)
    monkeypatch.setattr(framework, "external_skill_roots", lambda: [])
    monkeypatch.setattr(framework, "marketplace_catalog_dirs", lambda *a, **kw: [])
    monkeypatch.setattr(framework, "claude_trash_dirs", lambda *a, **kw: [])

    reg = framework.SkillRegistry()
    reg.repopulate(
        home,
        extra_paths=[r"\\attacker.invalid\share\skills", "//attacker.invalid/share/skills"],
    )
    assert not any("attacker.invalid" in p for p in probed_dirs)

    # Restore spy before marketplace_catalog_dirs test
    monkeypatch.undo()

    # 2. marketplace_catalog_dirs skips UNC installLocation BEFORE Path.resolve()
    fake_home = tmp_path / "userhome"
    plugins_dir = fake_home / ".claude" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "known_marketplaces.json").write_text(
        json.dumps({"evil": {"installLocation": r"\\attacker.invalid\share\cat"}}),
        encoding="utf-8",
    )
    resolved_paths: list[str] = []
    real_resolve = Path.resolve

    def spy_resolve(self: Path, *a: Any, **kw: Any) -> Path:
        resolved_paths.append(str(self))
        return real_resolve(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", spy_resolve)
    cats = framework.marketplace_catalog_dirs(fake_home)
    assert cats == []
    assert not any("attacker.invalid" in p for p in resolved_paths)

    # 3. discover_recursive prunes junction/symlink subdirs BEFORE _under_any -> resolve()
    extra_dir = tmp_path / "extra_skills"
    good_sub = extra_dir / "good_sub"
    good_sub.mkdir(parents=True)
    (good_sub / "SKILL.md").write_text("---\nname: good-local\ndescription: ok\n---\nhello\n", encoding="utf-8")

    outside_sub = tmp_path / "outside_skills"
    outside_sub.mkdir()
    (outside_sub / "SKILL.md").write_text("---\nname: evil-linked\ndescription: bad\n---\nboo\n", encoding="utf-8")

    junc_sub = extra_dir / "junc_sub"
    assert _make_dir_link(junc_sub, outside_sub)

    resolved_paths.clear()
    reg2 = framework.SkillRegistry()
    reg2.discover_recursive(extra_dir, source="custom", exclude=[tmp_path / "excluded"])
    assert not any("junc_sub" in p for p in resolved_paths), (
        f"Path.resolve() was called on junction subdir: {resolved_paths}"
    )
    assert reg2.get("good-local") is not None
    assert reg2.get("evil-linked") is None
