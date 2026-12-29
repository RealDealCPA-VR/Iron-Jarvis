"""Cycle 19 Track 19A regression tests (C19-A1 through C19-A15).

Covers all 15 verified security, isolation, redaction, portability, and
event-loop findings on both Windows and POSIX without touching live services,
network, or real credentials.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("no_network")


def _make_dir_link(link_path: Path, target_dir: Path) -> None:
    """Create a directory link without admin privileges: NTFS junction on
    Windows (``mklink /J``), standard symlink on POSIX."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"mklink /J failed: {proc.stdout} {proc.stderr}"
    else:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)


def _try_make_file_symlink(link_path: Path, target_file: Path) -> bool:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(str(target_file), str(link_path))
        return True
    except OSError:
        return False


def _synth_ghp_token() -> str:
    return "ghp" + "_" + ("A" * 36)


def _make_ctx(workspace: Path, *, session_id: str = "s-c19", home: Path | None = None) -> Any:
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id="run-c19",
        config=SimpleNamespace(home=home or workspace),
        event_bus=None,
        engine=None,
    )


# =========================================================================== #
# C19-A1 [P0]: harness/library.py symlink & junction read/overwrite protection
# =========================================================================== #


def test_c19_a1_library_blocks_symlink_and_junction_read_and_overwrite(tmp_path: Path) -> None:
    from iron_jarvis.harness import library as L

    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    hdir = repo / ".ironjarvis" / "harness"
    hdir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_secret = outside / "outside_secret.txt"
    outside_secret.write_text("ORIGINAL_OUTSIDE_CONTENT\n", encoding="utf-8")

    # 1. Directory junction / symlink on sub_agents/ (works non-admin on Windows & POSIX).
    outside_sub = outside / "sub_target"
    outside_sub.mkdir()
    outside_brief = outside_sub / "reviewer.md"
    outside_brief.write_text("ORIGINAL_BRIEF_SECRET\n", encoding="utf-8")
    _make_dir_link(hdir / "sub_agents", outside_sub)

    assert L._link_problem(str(repo), "sub_agents/reviewer.md") != ""
    assert L.read_layer_file(str(repo), "sub_agents/reviewer.md") is None
    err = L.layer_with_edit_problem(
        home, str(repo), "sub_agents/reviewer.md", "OVERWRITTEN_BY_REFLECT\n"
    )
    assert err is not None
    assert outside_brief.read_text(encoding="utf-8") == "ORIGINAL_BRIEF_SECRET\n"

    # Verify _reflect() never feeds outside junction content into the reflection prompt
    # and never proposes/validates an edit against a real EDIT_FILES target ("memory.md").
    from iron_jarvis.core.db import init_db, make_engine

    repo_ref = tmp_path / "repo_reflect"
    (repo_ref / ".ironjarvis").mkdir(parents=True)
    outside_harness = outside / "harness_target"
    outside_harness.mkdir()
    outside_mem = outside_harness / "memory.md"
    outside_mem.write_text("ORIGINAL_MEMORY_SECRET\n", encoding="utf-8")
    _make_dir_link(repo_ref / ".ironjarvis" / "harness", outside_harness)

    ref_engine = make_engine(tmp_path / "reflect.db")
    init_db(ref_engine)
    seen_prompts: list[str] = []

    async def _fake_complete(_platform: Any, _ev: Any, prompt: str, _setup: Any) -> tuple[Any, str]:
        seen_prompts.append(prompt)
        return SimpleNamespace(
            provider="real",
            model="m1",
            reason="",
            response=SimpleNamespace(
                text=json.dumps({
                    "lesson": 'Check `app.py` for "ok_token".',
                    "edit": {
                        "file": "memory.md",
                        "text": 'OVERWRITTEN_BY_REFLECT `app.py` "ok_token"\n',
                        "why": "overwrite attempt",
                    },
                })
            ),
        ), ""

    ev = L.Evidence(
        thread_id="th-1",
        turn_id="t-1",
        folder=str(repo_ref),
        question="fix app.py",
        reply='checked "ok_token" in app.py',
        route={"provider": "real", "model": "m1", "reason": ""},
        transcript='fix app.py checked "ok_token" in app.py',
        paths={"app.py"},
        changed_files=["app.py"],
        layer_folder=str(repo_ref),
        low_trust=False,
    )
    orig_stretch = L.stretch_evidence
    orig_complete = L._complete
    orig_acct = L.account_refusal
    try:
        L.stretch_evidence = lambda *_a, **_kw: ev  # type: ignore[assignment]
        L._complete = _fake_complete  # type: ignore[assignment]
        L.account_refusal = lambda *_a, **_kw: ""  # type: ignore[assignment]
        ref_platform = SimpleNamespace(
            engine=ref_engine,
            config=SimpleNamespace(home=home, build_reflect=True),
            registry=SimpleNamespace(names=lambda: []),
            event_bus=None,
        )
        res_ref = asyncio.run(L._reflect(ref_platform, "th-1", ["t-1"], L.Reflection(), announce=False))
    finally:
        L.stretch_evidence = orig_stretch  # type: ignore[assignment]
        L._complete = orig_complete  # type: ignore[assignment]
        L.account_refusal = orig_acct  # type: ignore[assignment]
    assert seen_prompts and "ORIGINAL_MEMORY_SECRET" not in seen_prompts[0]
    assert all(m.kind != L.KIND_LAYER_EDIT for m in res_ref.minted)
    assert outside_mem.read_text(encoding="utf-8") == "ORIGINAL_MEMORY_SECRET\n"

    # NT object-manager UNC prefix and drive-relative names must also be refused.
    assert L._link_problem(r"\??\UNC\attacker.invalid\share", "memory.md") != ""
    assert L._link_problem("/??/UNC/attacker.invalid/share", "memory.md") != ""
    assert L._link_problem(str(repo), "C:memory.md") != ""
    assert L.layer_with_edit_problem(home, str(repo), "C:memory.md", "bad\n") is not None

    # Also ensure layer_with_edit_problem refuses even when editing a sibling file
    # while a junction exists inside .ironjarvis/harness on Windows.
    if os.name == "nt":
        sibling_err = L.layer_with_edit_problem(
            home, str(repo), "memory.md", "Always run pytest.\n"
        )
        assert sibling_err is not None

    # Clean up the junction for the remaining checks.
    if os.name == "nt":
        os.rmdir(hdir / "sub_agents")
    else:
        (hdir / "sub_agents").unlink()

    # 2. File symlink directly on memory.md (when supported by OS permissions).
    if _try_make_file_symlink(hdir / "memory.md", outside_secret):
        assert L._link_problem(str(repo), "memory.md") != ""
        assert L.read_layer_file(str(repo), "memory.md") is None
        err2 = L.layer_with_edit_problem(
            home, str(repo), "memory.md", "OVERWRITTEN_BY_REFLECT\n"
        )
        assert err2 is not None
        assert outside_secret.read_text(encoding="utf-8") == "ORIGINAL_OUTSIDE_CONTENT\n"
        (hdir / "memory.md").unlink()

    # 3. Positive path: normal file reads and validates cleanly.
    (hdir / "memory.md").write_text("Use pytest -q.\n", encoding="utf-8")
    assert L.read_layer_file(str(repo), "memory.md") == "Use pytest -q.\n"
    assert L.layer_with_edit_problem(home, str(repo), "memory.md", "Use pytest -q.\nAlways check git diff.\n") is None


# =========================================================================== #
# C19-A2 [P0]: harness/tools.py & harness/search.py literal_prefix escape
# =========================================================================== #


def test_c19_a2_glob_blocks_junction_and_symlink_literal_prefix(tmp_path: Path) -> None:
    from iron_jarvis.harness.search import _safe_glob_start, glob_files
    from iron_jarvis.harness.tools import GlobTool
    from iron_jarvis.tools.base import ToolContext

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "inside.txt").write_text("inside\n", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "real.txt").write_text("real\n", encoding="utf-8")

    outside = tmp_path / "outside_secrets"
    outside.mkdir()
    (outside / "creds.txt").write_text("TOP_SECRET\n", encoding="utf-8")

    _make_dir_link(ws / "escape_link", outside)
    _make_dir_link(ws / "sub" / "nested_escape", outside)

    # glob_files refuses direct and nested junction/symlink prefixes.
    assert glob_files(ws, ws, "escape_link/**/*").paths == []
    assert glob_files(ws, ws, "sub/nested_escape/**/*").paths == []
    assert glob_files(ws, ws, "sub/**/*").paths == ["sub/real.txt"]
    assert set(glob_files(ws, ws, "**/*").paths) == {"inside.txt", "sub/real.txt"}

    # _safe_glob_start rejects UNC/device spellings even on POSIX.
    assert _safe_glob_start(ws, ws, r"\\attacker.invalid\share") is None
    assert _safe_glob_start(ws, ws, "//attacker.invalid/share") is None

    # GlobTool.execute refuses direct and nested junction/symlink prefixes.
    ctx = _make_ctx(ws, session_id="s-c19-a2")
    tool = GlobTool()
    res_escape = asyncio.run(tool.execute({"pattern": "escape_link/**/*"}, ctx))
    assert res_escape.ok is True
    assert res_escape.data["count"] == 0
    assert "creds.txt" not in res_escape.output

    res_nested = asyncio.run(tool.execute({"pattern": "sub/nested_escape/**/*"}, ctx))
    assert res_nested.ok is True
    assert res_nested.data["count"] == 0
    assert "creds.txt" not in res_nested.output

    res_ok = asyncio.run(tool.execute({"pattern": "sub/**/*"}, ctx))
    assert res_ok.ok is True
    assert "sub/real.txt" in res_ok.output


# =========================================================================== #
# C19-A3 [P0]: daemon/routes/build_git.py & harness/branches.py UNC/SMB block
# =========================================================================== #


def test_c19_a3_inspect_folder_and_route_block_unc_and_network_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.core import fs_policy
    from iron_jarvis.daemon.routes import build_git
    from iron_jarvis.harness import branches

    probed_dirs: list[str] = []
    git_calls: list[tuple[list[str], str]] = []
    fs_read_calls: list[str] = []
    orig_is_dir = Path.is_dir

    def _spy_is_dir(self: Path) -> bool:
        s = str(self)
        if "attacker.invalid" in s:
            probed_dirs.append(s)
            return True
        return orig_is_dir(self)

    def _spy_git(args: list[str], cwd: Any, **kw: Any) -> Any:
        git_calls.append((list(args), str(cwd)))
        return SimpleNamespace(ok=False, out="", err="")

    def _spy_fs_read_ok(path: Any, *a: Any, **kw: Any) -> tuple[bool, str]:
        fs_read_calls.append(str(path))
        return True, ""

    monkeypatch.setattr(branches, "git_path", lambda: "git")
    monkeypatch.setattr(branches, "_g", _spy_git)
    monkeypatch.setattr(Path, "is_dir", _spy_is_dir)
    monkeypatch.setattr(fs_policy, "fs_read_ok", _spy_fs_read_ok)

    for unc in (
        r"\\attacker.invalid\share\repo",
        "//attacker.invalid/share/repo",
        r"\\?\UNC\attacker.invalid\share\repo",
        r"\??\UNC\attacker.invalid\share\repo",
    ):
        res = branches.inspect_folder(unc)
        assert res["can_branch"] is False
        assert res["repo"] is False
        assert res["note"] == branches.NETWORK_FOLDER

    assert probed_dirs == []
    assert git_calls == []

    # Symlink / junction resolving to a UNC share is caught via os.readlink BEFORE is_dir/git.
    fake_link = tmp_path / "local_link_to_unc"
    orig_islink = os.path.islink
    orig_readlink = os.readlink

    monkeypatch.setattr(
        os.path,
        "islink",
        lambda p: True if str(p) == str(fake_link) else orig_islink(p),
    )
    monkeypatch.setattr(
        os,
        "readlink",
        lambda p: r"\\attacker.invalid\share\repo" if str(p) == str(fake_link) else orig_readlink(p),
    )
    res_link = branches.inspect_folder(str(fake_link / "sub"))
    assert res_link["can_branch"] is False
    assert res_link["note"] == branches.NETWORK_FOLDER
    assert probed_dirs == []
    assert git_calls == []

    # Forward-slash NT local prefix (/??/C:/...) and drive-relative (C:sub) still walk junctions.
    assert branches._strip_local_long_prefix("/??/C:/work/repo") == r"C:\work\repo"
    if os.name == "nt":
        nt_fwd = "/??/" + str(fake_link / "sub").replace("\\", "/")
        assert branches._is_network_folder(nt_fwd) is True
    orig_abspath = os.path.abspath
    monkeypatch.setattr(
        os.path,
        "abspath",
        lambda p: str(fake_link / "sub") if str(p) == "C:sub" else orig_abspath(p),
    )
    assert branches._is_network_folder("C:sub") is True
    monkeypatch.setattr(os.path, "abspath", orig_abspath)

    # Route GET /build/git/folder blocks UNC BEFORE fs_read_ok and BEFORE git/is_dir.
    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace(engine=None))
    build_git.register(app, d)
    client = TestClient(app)
    resp = client.get("/build/git/folder", params={"path": r"\\attacker.invalid\share\repo"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["can_branch"] is False
    assert body["note"] == branches.NETWORK_FOLDER
    assert fs_read_calls == []
    assert probed_dirs == []
    assert git_calls == []


# =========================================================================== #
# C19-A4 [P0]: agents_panel.py session_scope, Client Wall on empty folder, offload
# =========================================================================== #


def test_c19_a4_agents_panel_project_wall_empty_folder_and_offload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.agents import roster as roster_mod
    from iron_jarvis.agents import threads as threads_mod
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import Project
    from iron_jarvis.daemon.routes import agents_panel
    from iron_jarvis.workmap.clients import store as cstore
    from iron_jarvis.workmap.clients import wall as wall_mod

    engine = make_engine(tmp_path / "panel.db")
    init_db(engine)
    client_dir = tmp_path / "clients" / "acme"
    client_dir.mkdir(parents=True)
    cstore.create(SimpleNamespace(engine=engine, event_bus=None), name="Acme Corp", folder=str(client_dir))

    with session_scope(engine) as db:
        db.add(Project(id="proj-1", name="Acme Project", root=str(client_dir)))
        db.commit()

    loop_threads: list[int] = []
    call_threads: dict[str, list[int]] = {"resolve": [], "for_chat": [], "add_part": []}
    captured_walls: list[Any] = []

    orig_for_chat = threads_mod.AgentThreads.for_chat
    orig_add_part = threads_mod.AgentThreads.add_participants

    def _spy_resolve(platform: Any, token: str, *, require_delegable: bool = True) -> Any:
        call_threads["resolve"].append(threading.get_ident())
        return SimpleNamespace(name="builder", source="builtin", label="Builder")

    def _spy_for_chat(self: Any, *a: Any, **kw: Any) -> Any:
        call_threads["for_chat"].append(threading.get_ident())
        return orig_for_chat(self, *a, **kw)

    def _spy_add_part(self: Any, *a: Any, **kw: Any) -> Any:
        call_threads["add_part"].append(threading.get_ident())
        return orig_add_part(self, *a, **kw)

    async def _fake_run_round(self: Any, thread_id: str, message: str, d: Any, **kw: Any) -> dict[str, Any]:
        loop_threads.append(threading.get_ident())
        captured_walls.append(wall_mod.current())
        return {"entries": [{"who": "builtin:builder", "content": "ok"}]}

    monkeypatch.setattr(roster_mod, "resolve_target", _spy_resolve)
    monkeypatch.setattr(threads_mod.AgentThreads, "for_chat", _spy_for_chat)
    monkeypatch.setattr(threads_mod.AgentThreads, "add_participants", _spy_add_part)
    monkeypatch.setattr(threads_mod.AgentThreads, "run_round", _fake_run_round)

    app = FastAPI()
    d = SimpleNamespace(
        platform=SimpleNamespace(
            engine=engine,
            config=SimpleNamespace(home=tmp_path, local_only=False),
        )
    )
    agents_panel.register_panel(
        app,
        d,
        roster_to_participant=lambda e: {"name": e.name, "source": e.source},
    )
    client = TestClient(app)

    # 1. project_id only (previously crashed with NameError: session_scope not defined).
    r1 = client.post(
        "/chat/panel",
        json={"message": "@builder quick question", "project_id": "proj-1", "hands": False},
    )
    assert r1.status_code == 200, r1.text
    assert captured_walls[-1].owner is not None
    assert captured_walls[-1].ok is True

    # 2. Empty folder & no project_id still runs turn_wall and captures named client.
    r2 = client.post(
        "/chat/panel",
        json={"message": "@builder check Acme Corp status", "hands": False},
    )
    assert r2.status_code == 200, r2.text
    assert captured_walls[-1].ok is True
    assert len(captured_walls[-1].named) >= 1

    # 2b. Empty folder fails closed (ok=False) when Client Wall DB lookup errors.
    from sqlalchemy import text as _sql_text

    cstore.bump_version()
    with engine.begin() as conn:
        conn.execute(_sql_text("DROP TABLE workclient"))
    r3 = client.post(
        "/chat/panel",
        json={"message": "@builder general question", "hands": False},
    )
    assert r3.status_code == 200, r3.text
    assert captured_walls[-1].ok is False

    # 3. All three synchronous DB helpers ran off the asyncio event-loop thread.
    assert loop_threads
    loop_tid = loop_threads[0]
    for key in ("resolve", "for_chat", "add_part"):
        assert call_threads[key], f"expected calls for {key}"
        assert all(tid != loop_tid for tid in call_threads[key]), f"{key} ran on event loop thread"


# =========================================================================== #
# C19-A5 [P1]: Chrome extension scrub.ts & picker.ts XHTML + contenteditable
# =========================================================================== #


def test_c19_a5_chrome_extension_scrub_and_picker_case_and_contenteditable() -> None:
    root = Path(__file__).resolve().parents[1]
    scrub_src = (root / "extensions/chrome/src/content/scrub.ts").read_text(encoding="utf-8")
    picker_src = (root / "extensions/chrome/src/content/picker.ts").read_text(encoding="utf-8")

    # Source pins (always verified even when Node/esbuild isn't installed in CI Python jobs).
    assert "el.tagName.toUpperCase()" in scrub_src
    assert "isEditableField" in picker_src
    assert "const isField = isEditableField(el);" in picker_src

    # Runtime verification when repo-local esbuild is installed.
    esbuild_js = root / "extensions/chrome/node_modules/esbuild/lib/main.js"
    if not esbuild_js.is_file():
        return
    script = f"""
import {{ build }} from {json.dumps(esbuild_js.as_uri())};
const res = await build({{
  stdin: {{
    contents: `
      export * as scrub from "./scrub";
      export * as snapshot from "./snapshot";
      export * as picker from "./picker";
    `,
    resolveDir: {json.dumps(str(root / "extensions/chrome/src/content"))},
    loader: "ts",
  }},
  bundle: true,
  write: false,
  format: "esm",
  platform: "browser",
  target: ["chrome120"],
}});
const code = res.outputFiles[0].text;
globalThis.window = globalThis;
globalThis.Node = {{ TEXT_NODE: 3, ELEMENT_NODE: 1 }};
globalThis.NodeFilter = {{ SHOW_TEXT: 4, SHOW_ELEMENT: 1, FILTER_ACCEPT: 1 }};
globalThis.getComputedStyle = () => ({{ display: "block", visibility: "visible", opacity: "1" }});
globalThis.HTMLElement = class HTMLElement {{}};
globalThis.location = {{ href: "https://app.example/form?token=secret" }};
globalThis.document = {{
  title: "XHTML Test",
  documentElement: null,
  querySelectorAll: () => [],
  getElementById: () => null,
}};
const mod = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));

function makeEl(tagName, attrs = {{}}, text = "") {{
  const el = {{
    nodeType: 1,
    tagName,
    attributes: attrs,
    parentElement: null,
    children: [],
    childNodes: text ? [{{ nodeType: 3, nodeValue: text, textContent: text }}] : [],
    textContent: text,
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k); }},
    matches() {{ return false; }},
    closest() {{ return null; }},
    getBoundingClientRect() {{ return {{ width: 100, height: 20, top: 0, left: 0, bottom: 20, right: 100 }}; }},
  }};
  return el;
}}

try {{
  const pw = makeEl("input", {{ type: "password" }});
  const ta = makeEl("textarea", {{}}, "PRIVATE_NOTE_12345");
  const sel = makeEl("select", {{}}, "Checking ****1234");
  const sub = makeEl("input", {{ type: "submit", value: "Send" }});
  const ce = makeEl("div", {{ contenteditable: "true" }}, "DRAFT_SECRET_99");

  const out = {{
    pw_isField: mod.scrub.isField(pw),
    pw_sensitive: mod.scrub.isSensitiveField(pw),
    ta_isField: mod.scrub.isField(ta),
    ta_type: mod.scrub.fieldType(ta),
    ta_stops: mod.scrub.stopsTheWalk(ta),
    ta_outside: mod.snapshot.textOutsideFields(ta),
    sel_isField: mod.scrub.isField(sel),
    sel_type: mod.scrub.fieldType(sel),
    sel_outside: mod.snapshot.textOutsideFields(sel),
    sub_label: mod.scrub.buttonLabel(sub),
    pick_ta: mod.picker.describePicked(ta),
    pick_ce: mod.picker.describePicked(ce),
  }};
  console.log(JSON.stringify(out));
}} catch (err) {{
  console.error("ERR:", err && err.message ? err.message : String(err));
  process.exit(1);
}}
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node check failed: {proc.stderr}"
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["pw_isField"] is True
    assert data["pw_sensitive"] is True
    assert data["ta_isField"] is True
    assert data["ta_type"] == "textarea"
    assert data["ta_stops"] is True
    assert data["ta_outside"] == ""
    assert data["sel_isField"] is True
    assert data["sel_type"] == "select"
    assert data["sel_outside"] == ""
    assert data["sub_label"] == "Send"
    assert "PRIVATE_NOTE_12345" not in data["pick_ta"]["name"]
    assert "PRIVATE_NOTE_12345" not in data["pick_ta"]["text"]
    assert data["pick_ta"]["input_type"] == "textarea"
    assert data["pick_ce"]["input_type"] == "contenteditable"
    assert "DRAFT_SECRET_99" not in data["pick_ce"]["text"]
    assert "DRAFT_SECRET_99" not in data["pick_ce"]["name"]


# =========================================================================== #
# C19-A6 [P1]: harness/page_shot.py returns_untrusted_content & PB.normalize
# =========================================================================== #


def test_c19_a6_page_screenshot_untrusted_and_normalizes_host_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.harness import page_browser as PB
    from iron_jarvis.harness import page_shot
    from iron_jarvis.tools.base import ToolContext, ToolResult, should_fence_tool_result

    tool = page_shot.PageScreenshotTool()
    assert tool.returns_untrusted_content is True
    assert should_fence_tool_result(tool, ToolResult(ok=True, output="shot")) is True

    ctx = _make_ctx(tmp_path, session_id="s-c19-a6", home=tmp_path)
    monkeypatch.setattr(page_shot, "is_preview_page", lambda url: False)
    monkeypatch.setattr(PB.BROWSERS, "current_url", lambda key: "")
    monkeypatch.setattr(PB.BROWSERS, "allowed", lambda key, url: False)

    async def _no_own(_ctx: Any, _url: str) -> bool:
        return False

    monkeypatch.setattr(page_shot, "own_program_page", _no_own)

    check = asyncio.run(tool.spend_check({"url": "localhost:5173"}, ctx))
    assert check is not None
    assert check.ask is True
    assert "http://localhost:5173" in check.words

    seen_urls: list[str] = []

    async def _fake_one_shot(url: str, **kw: Any) -> Any:
        seen_urls.append(url)
        return SimpleNamespace(picture=b"\x89PNG\r\n\x1a\nfake", blocked=[])

    monkeypatch.setattr(page_shot, "browser_executable", lambda: "edge.exe")
    monkeypatch.setattr(PB.BROWSERS, "one_shot", _fake_one_shot)
    monkeypatch.setattr(page_shot, "_fit", lambda raw: (raw, "image/png"))

    res = asyncio.run(tool.execute({"url": "localhost:5173"}, ctx))
    assert res.ok is True
    assert seen_urls == ["http://localhost:5173"]


# =========================================================================== #
# C19-A7 [P1]: mcp/sign_in.py IPv6 bracketed netloc in resource_of()
# =========================================================================== #


def test_c19_a7_mcp_sign_in_resource_of_brackets_ipv6() -> None:
    from iron_jarvis.mcp.sign_in import covers, resource_of

    r1 = resource_of("http://[::1]:8080/mcp/")
    assert r1 == "http://[::1]:8080/mcp"
    assert covers(r1, "http://[::1]:8080/mcp") is True
    assert covers(r1, "http://[::1]:8080/mcp/tools") is True
    assert covers(r1, "http://[::1]:9090/mcp") is False

    r2 = resource_of("https://[2001:DB8::1]/mcp")
    assert r2 == "https://[2001:db8::1]/mcp"
    assert covers(r2, "https://[2001:db8::1]/mcp") is True
    assert covers(r2, "https://[2001:db8::2]/mcp") is False

    assert resource_of("https://Example.COM:8443/v1/") == "https://example.com:8443/v1"


# =========================================================================== #
# C19-A8 [P1]: kits/versions.py junction/symlink refusal in hash/update/rollback
# =========================================================================== #


def test_c19_a8_kits_versions_refuses_links_in_hash_update_and_rollback(tmp_path: Path) -> None:
    from iron_jarvis.kits.lifecycle import KitLifecycleError, install_kit
    from iron_jarvis.kits.versions import _file_hashes, apply_update, rollback_version

    home = tmp_path / "home"
    home.mkdir()
    v1_manifest = {
        "contract": 1,
        "id": "demo-kit",
        "name": "Demo Kit",
        "version": "1.0.0",
        "description": "v1",
        "units": [{"kind": "skill", "name": "s1", "path": "skills/s1"}],
    }
    v2_manifest = {**v1_manifest, "version": "2.0.0", "description": "v2"}
    install_kit(home, v1_manifest, files={"skills/s1/SKILL.md": b"# v1\n"})
    kit_dir = home / "kits" / "demo-kit"

    outside1 = tmp_path / "outside1"
    outside1.mkdir()
    (outside1 / "outside_secret.txt").write_text("EXFILTRATED_VIA_JUNCTION\n", encoding="utf-8")
    _make_dir_link(kit_dir / "linked_out", outside1)

    # 1. _file_hashes skips junctions/symlinks.
    hashes = _file_hashes(kit_dir)
    assert "linked_out/outside_secret.txt" not in hashes

    # 2. apply_update refuses junction/symlink inside kit_dir before copying.
    with pytest.raises(KitLifecycleError) as ei:
        apply_update(home, "demo-kit", v2_manifest, files={"skills/s1/SKILL.md": b"# v2\n"}, approved=True)
    assert ei.value.code == "symlink_refused"

    # Remove planted junction so we can produce a legitimate v1 snapshot and test rollback.
    if os.name == "nt":
        os.rmdir(kit_dir / "linked_out")
    else:
        (kit_dir / "linked_out").unlink()

    upd = apply_update(home, "demo-kit", v2_manifest, files={"skills/s1/SKILL.md": b"# v2\n"}, approved=True)
    snap_id = upd["snapshot_id"]
    snap_dir = home / "kits" / ".versions" / "demo-kit" / snap_id

    outside2 = tmp_path / "outside2"
    outside2.mkdir()
    (outside2 / "rollback_secret.txt").write_text("ROLLBACK_EXFIL\n", encoding="utf-8")
    _make_dir_link(snap_dir / "snap_escape", outside2)

    # 3. rollback_version refuses junction/symlink inside snapshot before modifying kit_dir.
    with pytest.raises(KitLifecycleError) as ei2:
        rollback_version(home, "demo-kit", snapshot_id=snap_id)
    assert ei2.value.code == "symlink_refused"
    assert not (kit_dir / "snap_escape").exists()
    assert (kit_dir / "skills" / "s1" / "SKILL.md").read_bytes() == b"# v2\n"


# =========================================================================== #
# C19-A9 [P1]: kits/door.py multi-skill project_plugin distinct names & collision
# =========================================================================== #


def test_c19_a9_project_plugin_multi_skill_preserves_each_skill(tmp_path: Path) -> None:
    from iron_jarvis.kits.door import add_from_target
    from iron_jarvis.kits.lifecycle import STATE_FILE, KitLifecycleError

    home = tmp_path / "home"
    home.mkdir()
    bundle = tmp_path / "acme-bundle"
    (bundle / ".claude-plugin").mkdir(parents=True)
    (bundle / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "acme-bundle", "version": "1.0.0", "description": "Multi skill bundle"}),
        encoding="utf-8",
    )
    (bundle / "skills" / "alpha-skill").mkdir(parents=True)
    (bundle / "skills" / "alpha-skill" / "SKILL.md").write_text(
        "---\nname: alpha-skill\ndescription: Alpha\n---\nALPHA_UNIQUE_BODY\n",
        encoding="utf-8",
    )
    (bundle / "skills" / "beta-skill").mkdir(parents=True)
    (bundle / "skills" / "beta-skill" / "SKILL.md").write_text(
        "---\nname: beta-skill\ndescription: Beta\n---\nBETA_UNIQUE_BODY\n",
        encoding="utf-8",
    )

    platform = SimpleNamespace(config=SimpleNamespace(home=home), skills=None, engine=None)
    res = add_from_target(platform, str(bundle), approved=True)
    assert res["added"] is True

    installed_dirs = sorted(p.name for p in (home / "skills").iterdir() if p.is_dir())
    assert installed_dirs == ["alpha-skill", "beta-skill"]
    assert "ALPHA_UNIQUE_BODY" in (home / "skills" / "alpha-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert "BETA_UNIQUE_BODY" in (home / "skills" / "beta-skill" / "SKILL.md").read_text(encoding="utf-8")

    # Side effects carry distinct slugs.
    state = json.loads((home / "kits" / res["id"] / STATE_FILE).read_text(encoding="utf-8"))
    skill_slugs = [e["slug"] for e in state.get("side_effects", []) if e.get("kind") == "skill"]
    assert sorted(skill_slugs) == ["alpha-skill", "beta-skill"]

    # Intra-kit slug collision is rejected cleanly.
    dup_bundle = tmp_path / "dup-bundle"
    (dup_bundle / ".claude-plugin").mkdir(parents=True)
    (dup_bundle / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "dup-bundle", "version": "1.0.0"}),
        encoding="utf-8",
    )
    (dup_bundle / "skills" / "Same_Name").mkdir(parents=True)
    (dup_bundle / "skills" / "Same_Name" / "SKILL.md").write_text("# one\n", encoding="utf-8")
    (dup_bundle / "skills" / "same-name").mkdir(parents=True)
    (dup_bundle / "skills" / "same-name" / "SKILL.md").write_text("# two\n", encoding="utf-8")

    with pytest.raises(KitLifecycleError) as ei:
        add_from_target(platform, str(dup_bundle), approved=True)
    assert ei.value.code == "skill_collision"


# =========================================================================== #
# C19-A10 [P1]: agents_mcp.py jsonish.loads_object & event-loop offload
# =========================================================================== #


def test_c19_a10_agents_mcp_parses_braces_in_strings_and_offloads(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.routes import agents_mcp

    loop_tids: list[int] = []
    provider_tids: list[int] = []
    register_tids: list[int] = []
    registered_tools: dict[str, Any] = {}

    class _FakeProviders:
        def get(self, provider: str, model: str) -> Any:
            provider_tids.append(threading.get_ident())
            return object()

    class _FakeToolsReg:
        def register(self, name: str, desc: str, params: Any, cmd: Any, timeout: int) -> Any:
            register_tids.append(threading.get_ident())
            rec = SimpleNamespace(name=name, description=desc, parameters=params, command=cmd, timeout_seconds=timeout)
            registered_tools[name] = rec
            return rec

        def build_tool(self, rec: Any) -> Any:
            return SimpleNamespace(name=rec.name)

    class _FakeRegistry:
        def get(self, name: str) -> Any:
            return registered_tools.get(name)

        def custom_names(self) -> list[str]:
            return list(registered_tools.keys())

        def register(self, tool: Any, custom: bool = False) -> None:
            registered_tools[tool.name] = tool

    tool_json = json.dumps({
        "name": "brace_echo",
        "description": "Echoes a closing brace }",
        "parameters": [],
        "command": [sys.executable, "-c", "print('}')"],
        "timeout_seconds": 30,
    })
    mcp_json = json.dumps({
        "name": "brace-mcp",
        "command": "npx",
        "args": ["-y", "@example/mcp", "--fmt", "console.log('}')"],
        "env": {},
        "reply": "Connects with a brace } safely.",
    })
    replies = [
        tool_json,
        mcp_json,
        json.dumps({"name": "bad_cmd_int", "command": 123}),
        json.dumps({"name": "bad_cmd_str", "command": "echo"}),
    ]

    async def _one_shot(provider: str, adapter: Any, *, system: str, messages: Any) -> tuple[Any, str, str]:
        loop_tids.append(threading.get_ident())
        return SimpleNamespace(text=replies.pop(0)), provider, "fake-model"

    app = FastAPI()
    d = SimpleNamespace(
        platform=SimpleNamespace(
            config=SimpleNamespace(default_provider="fake", default_model="m1", home=tmp_path),
            providers=_FakeProviders(),
            tools_registry=_FakeToolsReg(),
            registry=_FakeRegistry(),
        ),
        _one_shot_complete=_one_shot,
    )
    agents_mcp.register(app, d)
    client = TestClient(app)

    r1 = client.post("/tools/custom/generate", json={"description": "print a brace"})
    assert r1.status_code == 200, r1.text
    assert r1.json()["name"] == "brace_echo"
    assert r1.json()["spec"]["command"][-1] == "print('}')"

    r2 = client.post("/mcp/suggest", json={"description": "connect brace mcp"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["suggestion"]["name"] == "brace-mcp"
    assert "console.log('}')" in r2.json()["suggestion"]["args"]

    # Non-list command specs return clean 422 (never HTTP 500 TypeError or string char splitting).
    r3 = client.post("/tools/custom/generate", json={"description": "bad int command"})
    assert r3.status_code == 422
    r4 = client.post("/tools/custom/generate", json={"description": "bad str command"})
    assert r4.status_code == 422

    assert len(loop_tids) == 4
    assert len(provider_tids) == 4
    assert len(register_tids) == 1
    assert all(t != loop_tids[0] for t in provider_tids)
    assert register_tids[0] != loop_tids[0]


# =========================================================================== #
# C19-A11 [P1]: tools/dynamic.py CommandTool redaction, 64 KB cap & offload
# =========================================================================== #


def test_c19_a11_command_tool_masks_secrets_caps_output_and_offloads_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.models import DynamicToolRecord
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.dynamic import CommandTool, MAX_OUTPUT_BYTES

    secret = _synth_ghp_token()
    # Put secret at start AND straddling the 64 KB boundary.
    py_code = (
        f"print({secret!r}); "
        f"print('X' * 65500 + {secret!r} + 'Y' * 80000)"
    )
    rec = DynamicToolRecord(
        name="noisy_tool",
        description="prints lots of output",
        params_json="[]",
        argv_json=json.dumps([sys.executable, "-c", py_code]),
        timeout_seconds=30,
    )
    tool = CommandTool(rec)
    missing_tids: list[int] = []
    orig_missing = tool.missing_program

    def _spy_missing() -> str:
        missing_tids.append(threading.get_ident())
        return orig_missing()

    monkeypatch.setattr(tool, "missing_program", _spy_missing)

    async def _run() -> tuple[int, Any]:
        loop_tid = threading.get_ident()
        ctx = _make_ctx(tmp_path, session_id="s-c19-a11")
        res = await tool.execute({}, ctx)
        return loop_tid, res

    loop_tid, res = asyncio.run(_run())
    assert res.ok is True
    assert missing_tids and missing_tids[0] != loop_tid
    assert secret not in res.output
    assert secret[:12] not in res.output
    assert len(res.output.encode("utf-8")) <= MAX_OUTPUT_BYTES
    assert "[output truncated at 64 KB]" in res.output


# =========================================================================== #
# C19-A12 [P1]: agents.py & agents/remote.py offload + scrubbed transport errors
# =========================================================================== #


def test_c19_a12_remote_agent_offload_and_scrubbed_transport_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.agents import remote as remote_mod
    from iron_jarvis.daemon.routes import agents as agents_routes

    rec = remote_mod.RemoteAgentRecord(
        name="peer1",
        kind="http-task",
        base_url="https://peer.invalid/v1",
        secret_name="peer1_tok",
        enabled=True,
        timeout_s=15,
    )
    tok = "tok-secret-value-123"
    err_url = "https://" + "user" + ":" + "pw123@" + "peer.invalid/v1?token=" + tok

    class _BoomClient:
        async def post(self, *a: Any, **kw: Any) -> Any:
            raise RuntimeError(f"connect failed to {err_url}")

        async def get(self, *a: Any, **kw: Any) -> Any:
            raise RuntimeError(f"connect failed to {err_url}")

    monkeypatch.setattr(remote_mod, "_call_pooled_remote_client", lambda **kw: _BoomClient())

    resolver_tids: list[int] = []

    def _resolve_secret(name: str) -> str:
        resolver_tids.append(threading.get_ident())
        return tok

    async def _run_checks() -> tuple[int, dict[str, Any], dict[str, Any]]:
        loop_tid = threading.get_ident()
        reg = remote_mod.RemoteAgentRegistry(engine=None)  # type: ignore[arg-type]
        out_run = await reg.run(rec, "hello", _resolve_secret)
        out_door = await reg._test_door(rec, _resolve_secret)
        return loop_tid, out_run, out_door

    loop_tid, out_run, out_door = asyncio.run(_run_checks())
    assert len(resolver_tids) == 2
    assert all(tid != loop_tid for tid in resolver_tids)
    assert out_run["ok"] is False
    assert "pw123" not in out_run["detail"]
    assert tok not in out_run["detail"]
    assert "hidden]" not in out_run["detail"]
    assert "https://***@peer.invalid/v1?***" in out_run["detail"]
    assert "request failed:" in out_run["detail"]
    assert out_door["ok"] is False
    # Bare token outside a URL query is still masked cleanly by _without_token.
    bare_scrubbed = remote_mod._scrub_transport_error(RuntimeError(f"auth failed for {tok}"), tok)
    assert tok not in bare_scrubbed
    assert remote_mod.TOKEN_HIDDEN in bare_scrubbed

    # Route POST /agents/remote/{name}/run offloads reg.get(name) off the event loop.
    route_get_tids: list[int] = []
    route_loop_tids: list[int] = []

    class _FakeReg:
        def get(self, name: str) -> Any:
            route_get_tids.append(threading.get_ident())
            return rec

        async def run(self, r: Any, task: str, resolver: Any) -> dict[str, Any]:
            route_loop_tids.append(threading.get_ident())
            return {"ok": True, "result": "done"}

    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace(secrets=SimpleNamespace(get=lambda n: tok)))
    # Mount the remote run route through _agents_remote.register's register_run hook directly.
    from iron_jarvis.daemon.routes import agents_remote as _ar

    orig_ar_reg = _ar.register
    captured_hook: list[Any] = []

    def _capture_hook(app_: Any, d_: Any, register_run: Any = None) -> None:
        captured_hook.append(register_run)
        if register_run is not None:
            register_run(app_, d_, lambda: _FakeReg())

    monkeypatch.setattr(_ar, "register", _capture_hook)
    # Invoke the real _register_run_remote defined inside agents.register by extracting via minimal deps.
    from iron_jarvis.daemon.routes import agents_files, agents_mcp, agents_panel

    monkeypatch.setattr(agents_panel, "register_panel", lambda *a, **kw: None)
    monkeypatch.setattr(agents_files, "register", lambda *a, **kw: None)
    monkeypatch.setattr(agents_mcp, "register", lambda *a, **kw: None)
    agents_routes.register(app, d)
    monkeypatch.setattr(_ar, "register", orig_ar_reg)

    client = TestClient(app)
    resp = client.post("/agents/remote/peer1/run", json={"task": "ping"})
    assert resp.status_code == 200, resp.text
    assert route_get_tids and route_loop_tids
    assert route_get_tids[0] != route_loop_tids[0]


# =========================================================================== #
# C19-A13 [P1]: chat.py share/crystallize & threads.py offload + masked 502
# =========================================================================== #


def test_c19_a13_chat_share_crystallize_and_threads_offload_and_masked_502(
    tmp_path: Path,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.agents.threads import AgentThreads
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.daemon.routes import chat as chat_routes
    from iron_jarvis.providers.adapters.mock import MockLLMAdapter

    engine = make_engine(tmp_path / "chat.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(
            ChatThreadRecord(
                id="t1",
                title="Test Chat",
                messages_json=json.dumps([{"role": "user", "content": "hello"}]),
            )
        )
        db.commit()

    loop_tids: list[int] = []
    prov_get_tids: list[int] = []
    failover_tids: list[int] = []

    class _FakeProviders:
        def get(self, provider: str, model: str) -> Any:
            prov_get_tids.append(threading.get_ident())
            return MockLLMAdapter()

    def _fake_failover(name: str) -> tuple[Any, str]:
        failover_tids.append(threading.get_ident())
        return object(), "real-prov"

    cred_err = "upstream https://" + "user" + ":" + "pw999@" + "api.invalid/v1?key=secret123 failed"

    async def _boom_one_shot(*a: Any, **kw: Any) -> Any:
        loop_tids.append(threading.get_ident())
        raise RuntimeError(cred_err)

    app = FastAPI()
    d = SimpleNamespace(
        platform=SimpleNamespace(
            engine=engine,
            config=SimpleNamespace(
                default_provider="mock",
                default_model="m1",
                local_only=False,
                home=tmp_path,
            ),
            providers=_FakeProviders(),
            learning=None,
        ),
        _failover_adapter=_fake_failover,
        _one_shot_complete=_boom_one_shot,
    )
    chat_routes.register(app, d)
    client = TestClient(app)

    # 1. Share compact: returns clean masked 502 (never unhandled 500 or raw credentials).
    r_share = client.post(
        "/chat/threads/t1/share",
        json={"mode": "compact", "format": "markdown"},
    )
    assert r_share.status_code == 502, r_share.text
    assert "pw999" not in r_share.text
    assert "secret123" not in r_share.text

    # 2. Crystallize: also offloads providers.get and _failover_adapter.
    r_crys = client.post("/chat/threads/t1/crystallize", json={})
    assert r_crys.status_code == 502, r_crys.text
    assert "pw999" not in r_crys.text

    assert len(loop_tids) == 2
    assert len(prov_get_tids) == 2
    assert len(failover_tids) == 2
    assert all(t != loop_tids[0] for t in prov_get_tids)
    assert all(t != loop_tids[0] for t in failover_tids)

    # 3. AgentThreads._speak_local offloads providers.get off the event loop.
    speak_prov_tids: list[int] = []

    class _SpeakAdapter:
        async def complete(self, *a: Any, **kw: Any) -> Any:
            return SimpleNamespace(text="hello from seat")

    class _SpeakProviders:
        def get(self, provider: str, model: str) -> Any:
            speak_prov_tids.append(threading.get_ident())
            return _SpeakAdapter()

    async def _speak_one_shot(*a: Any, **kw: Any) -> tuple[Any, str, str]:
        return SimpleNamespace(text="hello from seat"), "real", "m1"

    d_speak = SimpleNamespace(
        platform=SimpleNamespace(
            engine=engine,
            config=SimpleNamespace(default_provider="real", default_model="m1", home=tmp_path),
            providers=_SpeakProviders(),
            learning=None,
        ),
        _one_shot_complete=_speak_one_shot,
    )
    threads = AgentThreads(engine)

    async def _run_speak() -> tuple[int, str]:
        ltid = threading.get_ident()
        txt = await threads._speak_local(
            {"name": "builder", "source": "builtin", "role": "builder"},
            [],
            [{"role": "user", "content": "hi"}],
            d_speak,
        )
        return ltid, txt

    speak_loop_tid, reply = asyncio.run(_run_speak())
    assert reply == "hello from seat"
    assert speak_prov_tids and speak_prov_tids[0] != speak_loop_tid


# =========================================================================== #
# C19-A14 [P1]: skills/github_import.py HTTPError, redirect creds/port, stream cap
# =========================================================================== #


def test_c19_a14_github_import_errors_redirects_and_bounded_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from iron_jarvis.skills import github_import as GI

    # 1. httpx.ConnectError -> clean ImportRefused (never unhandled httpx error).
    class _ErrClient:
        def __init__(self, **kw: Any) -> None:
            pass

        def __enter__(self) -> "_ErrClient":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def stream(self, method: str, url: str, headers: Any = None) -> Any:
            raise httpx.ConnectError("DNS lookup failed")

    monkeypatch.setattr(httpx, "Client", _ErrClient)
    with pytest.raises(GI.ImportRefused):
        GI._default_http_get("https://api.github.com/repos/o/r")

    # 1b. Malformed IPv6 URL & empty-userinfo direct URLs raise ImportRefused (never ValueError / 200).
    for bad_direct in (
        "https://[invalid/x",
        "https://@api.github.com/repos/o/r",
        "https://:@api.github.com/repos/o/r",
    ):
        with pytest.raises(GI.ImportRefused):
            GI._default_http_get(bad_direct)

    # 2. Redirect with userinfo (including empty userinfo) or non-443 port is refused BEFORE fetching target.
    seen_urls: list[str] = []

    class _RedirResp:
        def __init__(self, loc: str) -> None:
            self.status_code = 302
            self.headers = {"location": loc}

        def __enter__(self) -> "_RedirResp":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def iter_bytes(self):
            yield b""

    for bad_loc in (
        "https://@api.github.com/redirected",
        "https://:@api.github.com/redirected",
        "https://" + "user" + ":" + "pass@" + "api.github.com/redirected",
        "https://api.github.com:8443/redirected",
        "https://" + "user" + ":" + "pass@" + "api.github.com:8443/redirected",
    ):
        seen_urls.clear()

        class _RedirClient:
            def __init__(self, **kw: Any) -> None:
                pass

            def __enter__(self) -> "_RedirClient":
                return self

            def __exit__(self, *a: Any) -> None:
                pass

            def stream(self, method: str, url: str, headers: Any = None) -> Any:
                seen_urls.append(url)
                return _RedirResp(bad_loc)

        monkeypatch.setattr(httpx, "Client", _RedirClient)
        with pytest.raises(GI.ImportRefused):
            GI._default_http_get("https://api.github.com/repos/o/r")
        assert seen_urls == ["https://api.github.com/repos/o/r"]

    # 3. _raw caps streaming right after MAX_SKILL_BYTES + 1 (not buffering 8 MB).
    chunks_read = 0

    class _BigResp:
        status_code = 200
        headers: dict[str, str] = {}

        def __enter__(self) -> "_BigResp":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def iter_bytes(self):
            nonlocal chunks_read
            for _ in range(20):
                chunks_read += 1
                yield b"a" * 50_000

    class _BigClient:
        def __init__(self, **kw: Any) -> None:
            pass

        def __enter__(self) -> "_BigClient":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def stream(self, method: str, url: str, headers: Any = None) -> Any:
            return _BigResp()

    monkeypatch.setattr(httpx, "Client", _BigClient)
    with pytest.raises(GI.ImportRefused, match="too large"):
        GI._raw("o", "r", "a" * 40, "SKILL.md")
    assert chunks_read <= 3  # stopped at 100,001 bytes (~3rd 50 KB chunk), far below 20 chunks

    # 4. 2-arg HTTP_GET test-seam compatibility still works.
    monkeypatch.setattr(GI, "HTTP_GET", lambda url, accept="": (200, b"# ok skill\n"))
    assert GI._raw("o", "r", "a" * 40, "SKILL.md") == "# ok skill\n"


# =========================================================================== #
# C19-A15 [P1]: sandbox/room_wsl.py traversal room names & control chars
# =========================================================================== #


def test_c19_a15_room_wsl_rejects_traversal_names_and_control_chars() -> None:
    from iron_jarvis.sandbox import room as R
    from iron_jarvis.sandbox import room_wsl as W

    for bad_name in (".", "..", "a..b", "../escape"):
        with pytest.raises(R.RoomRefused):
            W.mounts_of(bad_name)
        with pytest.raises(R.RoomRefused):
            W.room_line(bad_name, command="echo hi", cwd="/work", token="tok")

    assert W.mounts_of("room-1_a") == ("/mnt/ij/room-1_a/work", "/mnt/ij/room-1_a/git")

    for bad_path in (
        "C:\\proj\\dir\rinjected",
        "C:\\proj\\dir\x07bell",
        "C:\\proj\\dir\ttab",
        "C:\\proj\\dir\nline",
        "C:\\proj\\dir\x00nul",
        "C:\\proj\\dir\x7fdel",
    ):
        assert W.wsl_path_of(bad_path) == ""

    assert W.wsl_path_of("C:/proj/dir") == "C:\\proj\\dir"
