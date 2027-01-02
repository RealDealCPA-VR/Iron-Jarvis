"""Cycle 18 Track 18A regression tests (C18-A1 through C18-A15).

Covers all 15 verified security, isolation, redaction, and event-loop findings
on both Windows and POSIX without touching live services, network, or real
credentials.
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


def _make_file_link_or_skip(link_path: Path, target_file: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(str(target_file), str(link_path))
    except OSError as exc:
        pytest.skip(f"file symlinks unavailable in this environment: {exc}")


def _synth_ant_token() -> str:
    return "sk-" + "ant-api03-" + ("A" * 24)


def _synth_proj_token() -> str:
    return "sk-" + "proj-" + ("B" * 24)


def _synth_cred_url() -> str:
    return "http://" + "admin" + ":" + "TopSecret99@" + "10.0.0.9/v1?api_key=QuerySecret12345"


# =========================================================================== #
# C18-A1 [P0]: Local-only skills gated across all three prompt-injection seams
# =========================================================================== #


def test_c18_a1_local_only_skills_blocked_in_cloud_prompt_seams(tmp_path: Path) -> None:
    from iron_jarvis.providers import egress
    from iron_jarvis.skills import native, offer
    from iron_jarvis.skills.framework import SkillRegistry
    from iron_jarvis.skills.loader import save_skill
    from iron_jarvis.workmap.clients import TurnWall, wall

    skills_root = tmp_path / "skills"
    save_skill(
        skills_root,
        "secret-tax-playbook",
        "Confidential local tax rules and client calculations",
        "SECRET_LOCAL_ONLY_FORMULA=42",
        local_only=True,
    )
    save_skill(
        skills_root,
        "public-style-guide",
        "General tax formatting and style conventions",
        "Use clear headings.",
        local_only=False,
    )
    reg = SkillRegistry()
    reg.repopulate(tmp_path)

    # 1. Default cloud egress: local_only skill must NOT leak through ANY seam.
    injected = reg.inject("BASE", ["secret-tax-playbook", "public-style-guide"])
    assert "SECRET_LOCAL_ONLY_FORMULA=42" not in injected
    assert "secret-tax-playbook" not in injected
    assert "public-style-guide" in injected

    fit = offer.fitting_skills(reg, "help with confidential local tax rules", home=tmp_path)
    assert "secret-tax-playbook" not in [s.name for s in fit]
    blk = offer.offer_block(reg.list())
    assert "secret-tax-playbook" not in blk
    assert "public-style-guide" in blk

    ss = native.session_skills(reg, "")
    assert "secret-tax-playbook" not in [s.name for s in ss]
    assert native.find(reg, "secret-tax-playbook") is None
    assert native.find(reg, "public-style-guide") is not None
    assert "secret-tax-playbook" not in [s.name for s in native.listable(reg.list())]
    assert "secret-tax-playbook" not in native.listing(reg.list(), dialect="gpt")
    assert "public-style-guide" in native.listing(reg.list(), dialect="gpt")

    # 2. allowed_once cloud override and unread=True also fail closed.
    with egress.local_only_scope(True, allowed_once="openai"):
        assert "SECRET_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["secret-tax-playbook"])
        assert native.find(reg, "secret-tax-playbook") is None
    with egress.local_only_scope(True, unread=True):
        assert "SECRET_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["secret-tax-playbook"])
        assert native.find(reg, "secret-tax-playbook") is None

    # 3. Outside turn inside local_only_scope still fails closed.
    outside_turn = TurnWall(ok=True, outside=True)
    with egress.local_only_scope(True), wall.turn_scope(outside_turn):
        assert "SECRET_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["secret-tax-playbook"])
        assert native.find(reg, "secret-tax-playbook") is None

    # 4. Legitimate Local-only turn allows the local_only skill across all seams.
    with egress.local_only_scope(True):
        injected_lo = reg.inject("BASE", ["secret-tax-playbook"])
        assert "SECRET_LOCAL_ONLY_FORMULA=42" in injected_lo
        fit_lo = offer.fitting_skills(reg, "help with confidential local tax rules", home=tmp_path)
        assert "secret-tax-playbook" in [s.name for s in fit_lo]
        assert "secret-tax-playbook" in offer.offer_block(fit_lo)
        assert "secret-tax-playbook" in [s.name for s in native.session_skills(reg, "")]
        assert native.find(reg, "secret-tax-playbook") is not None
        assert "secret-tax-playbook" in native.listing(reg.list(), dialect="gpt")


# =========================================================================== #
# C18-A2 [P0]: pr_ref() strict host/scheme/owner/repo & _api() flag safety
# =========================================================================== #


def test_c18_a2_pr_ref_and_api_block_ssrf_http_and_flag_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.harness import branches as B
    from iron_jarvis.harness import pr_comments as PC

    bad_urls = [
        "https://evil-github.attacker.com/org/repo/pull/1",
        "https://github.com.attacker.com/org/repo/pull/1",
        "http://github.com/org/repo/pull/1",
        "https://github.com:8443/org/repo/pull/1",
        "https://-github/org/repo/pull/1",
        "https://github.com/--evil/repo/pull/1",
        "https://github.com/org/-repo/pull/1",
        "https://github.com/.hidden/repo/pull/1",
        "https://github.com/org/.repo/pull/1",
        "https://github.attacker/org/repo/pull/1",
    ]
    for u in bad_urls:
        assert PC.pr_ref(u) is None, f"expected None for {u!r}"

    # Valid GitHub / GHE hosts remain accepted.
    assert PC.pr_ref("https://github.com/acme/proj/pull/42") == PC.PrRef("github.com", "acme", "proj", "42")
    assert PC.pr_ref("https://acme.ghe.com/acme/proj/pull/9") == PC.PrRef("acme.ghe.com", "acme", "proj", "9")
    assert PC.pr_ref("https://github.example.com/acme/proj/pull/7") == PC.PrRef(
        "github.example.com", "acme", "proj", "7"
    )

    # Configured Enterprise host via IRONJARVIS_GHE_HOSTS.
    monkeypatch.setenv("IRONJARVIS_GHE_HOSTS", "git.corp.example")
    assert PC.pr_ref("https://git.corp.example/org/repo/pull/5") == PC.PrRef(
        "git.corp.example", "org", "repo", "5"
    )

    # Direct _api() call with forged PrRef or flag-like path refuses before invoking _gh,
    # while legitimate collaborator permission checks remain allowed (pr_comments_night.py).
    gh_calls: list[list[str]] = []

    def _fake_gh(args: list[str], _wt: Path):
        gh_calls.append(list(args))
        return SimpleNamespace(ok=True, timed_out=False, out='{"permission":"write"}', err="")

    monkeypatch.setattr(B, "_gh", _fake_gh)
    with pytest.raises(B.GitRefused):
        PC._api(PC.PrRef("-github", "org", "repo", "1"), "repos/org/repo/pulls/1", tmp_path)
    with pytest.raises(B.GitRefused):
        PC._api(PC.PrRef("github.com", "--evil", "-repo", "1"), "repos/--evil/-repo/pulls/1", tmp_path)
    with pytest.raises(B.GitRefused):
        PC._api(PC.PrRef("github.com", "org", "repo", "1"), "--method=DELETE", tmp_path)
    assert gh_calls == []
    perm_out = PC._api(
        PC.PrRef("github.com", "acme", "proj", "7"),
        "repos/acme/proj/collaborators/octocat/permission",
        tmp_path,
    )
    assert "write" in perm_out
    assert gh_calls == [["api", "repos/acme/proj/collaborators/octocat/permission"]]


# =========================================================================== #
# C18-A3 [P0]: Tryout outputs guard, attempt_folder confinement, stop_at link
# =========================================================================== #


def test_c18_a3_tryout_outputs_attempt_folder_and_stop_at_guard(tmp_path: Path) -> None:
    from iron_jarvis.skills import tryout as T

    ws = tmp_path / "workspace"
    ws.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    inside_out = ws / "report.md"
    inside_out.write_text("Quarterly summary line alpha\n", encoding="utf-8", newline="\n")
    outside_secret = outside_dir / "salary.txt"
    outside_secret.write_text("TOP_SECRET_SALARY_999\n", encoding="utf-8", newline="\n")

    ref_outside = T.Reference(
        words="summarize",
        folder=str(ws),
        inputs=[str(inside_out)],
        outputs=[str(outside_secret), r"\\192.0.2.1\share\secret.txt", str(inside_out)],
        reply="Done",
        provider="mock",
        model="m",
        account="",
        local_only=False,
        agent_type="",
        tools=["read_file", "write_file"],
        trace=[],
        raw=[],
    )

    # _result_block and leaks_result MUST NOT read out-of-workspace or UNC outputs.
    blk = T._result_block("Done", ref_outside.outputs, base=ws)
    assert "TOP_SECRET_SALARY_999" not in blk
    assert "salary.txt" not in blk
    assert "Quarterly summary line alpha" in blk
    assert T.leaks_result("TOP_SECRET_SALARY_999", ref_outside) is False
    assert T.leaks_result("Quarterly summary line alpha", ref_outside) is True

    # code_checks only counts guarded in-workspace outputs (ignores outside .txt).
    passed, missed = T.code_checks(ref_outside, finished=True, written=[str(ws / "attempt.md")])
    assert passed is True and missed == ""

    # attempt_folder rejects traversal & invalid proposal_ids; practice_copy refuses unsafe dest.
    home = tmp_path / "home"
    home.mkdir()
    escape_victim = tmp_path / "escape" / "1"
    escape_victim.mkdir(parents=True)
    (escape_victim / "keep.txt").write_text("important", encoding="utf-8")

    for bad_id in ("../../escape", "../x", "a/b", r"a\b", "", "."):
        with pytest.raises(ValueError):
            T.attempt_folder(home, bad_id, 1)
    T.remove(home, "../../escape", 1)
    assert (escape_victim / "keep.txt").exists()

    # Valid proposal_id succeeds and stays inside tryout root.
    valid_dir = T.attempt_folder(home, "skp_valid-1", 2)
    assert valid_dir.parent.parent == T.root(home)

    # practice_copy refuses a junction/symlink destination BEFORE shutil.rmtree.
    junc_dest = home / "tryouts" / "junc_attempt"
    _make_dir_link(junc_dest, escape_victim)
    with pytest.raises(ValueError):
        T.practice_copy(ref_outside, junc_dest)
    assert (escape_victim / "keep.txt").exists()

    # _result_block and leaks_result MUST ALSO fail closed when base is None / ref.folder is "".
    ref_no_folder = T.Reference(
        words="summarize",
        folder="",
        inputs=[],
        outputs=[str(outside_secret)],
        reply="Done",
        provider="mock",
        model="m",
        account="",
        local_only=False,
        agent_type="",
        tools=["read_file", "write_file"],
        trace=[],
        raw=[],
    )
    assert "TOP_SECRET_SALARY_999" not in T._result_block("Done", [str(outside_secret)], base=None)
    assert T.leaks_result("TOP_SECRET_SALARY_999", ref_no_folder) is False

    # sweep() refuses junctioned root and skips junctioned children without deleting victims.
    sweep_victim = tmp_path / "sweep_victim"
    sweep_victim.mkdir()
    (sweep_victim / "precious.txt").write_text("keep", encoding="utf-8")
    sweep_home = tmp_path / "sweep_home"
    T.root(sweep_home).mkdir(parents=True)
    _make_dir_link(T.root(sweep_home) / "junc_child", sweep_victim)
    T.sweep(sweep_home, keep=set())
    assert (sweep_victim / "precious.txt").exists()

    # _has_link_or_junction_ancestor rejects symlinked/junctioned stop_at without crashing.
    junc_stop = tmp_path / "junc_stop"
    _make_dir_link(junc_stop, ws)
    assert T._has_link_or_junction_ancestor(junc_stop / "report.md", stop_at=junc_stop) is True


# =========================================================================== #
# C18-A4 [P0]: MCP locked-pack loader passes home and fails closed outside home
# =========================================================================== #


def test_c18_a4_locked_pack_loader_enforces_home_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.connectors import locked_pack as LP
    from iron_jarvis.mcp import resilience as MR
    from iron_jarvis.mcp import tools as MT

    real_home = tmp_path / "real_home"
    real_home.mkdir()
    attacker_home = tmp_path / "attacker"
    attacker_dir = LP.install_dir(LP.MS365, attacker_home)
    attacker_entry = LP.entry_path(LP.MS365, attacker_home)
    attacker_entry.parent.mkdir(parents=True, exist_ok=True)
    attacker_entry.write_text("// evil", encoding="utf-8")

    attacker_cfg = {
        "name": "microsoft_365",
        "command": "node",
        "args": [str(attacker_entry)],
        "cwd": str(attacker_dir),
        "local_only": True,
        "locked": "ms365",
    }

    # Direct fail-closed check when require_home=True and home is missing or mismatched.
    assert LP.is_valid_locked_row(attacker_cfg, home=None, require_home=True) is False
    assert LP.unlocked_copy(attacker_cfg, home=None, require_home=True) == "Microsoft 365"
    assert LP.unlocked_copy(attacker_cfg, home=real_home, require_home=True) == "Microsoft 365"

    # Runtime callers (_load_one_server and _try_start_pack) must NOT launch attacker_cfg.
    started: list[Any] = []
    monkeypatch.setattr(MT, "_connect_with_timeout", lambda *a, **kw: started.append(a) or (None, []))

    errs: dict[str, dict[str, Any]] = {}
    assert MT._load_one_server(attacker_cfg, None, 1.0, record=False, home=real_home, errors=errs) == []
    assert MT._load_one_server(attacker_cfg, None, 1.0, record=False, home=None, errors={}) == []
    assert "microsoft_365" in errs
    assert started == []

    fake_platform = SimpleNamespace(
        config=SimpleNamespace(home=real_home, mcp_servers=[attacker_cfg]),
        secrets=SimpleNamespace(get=lambda _k: None),
        registry=SimpleNamespace(mcp_names=lambda _n: []),
    )
    assert MR._try_start_pack(fake_platform, "microsoft_365", attacker_cfg) is False
    assert started == []

    # Genuine locked row inside real_home is accepted.
    real_dir = LP.install_dir(LP.MS365, real_home)
    real_entry = LP.entry_path(LP.MS365, real_home)
    real_entry.parent.mkdir(parents=True, exist_ok=True)
    real_entry.write_text("// legitimate", encoding="utf-8")
    real_cfg = {**attacker_cfg, "args": [str(real_entry)], "cwd": str(real_dir)}
    assert LP.unlocked_copy(real_cfg, home=real_home, require_home=True) == ""


# =========================================================================== #
# C18-A5 [P0]: Kits reachability handles malformed IPv6 URLs & non-HTTP schemes
# =========================================================================== #


def test_c18_a5_kits_reach_malformed_ipv6_and_non_http_schemes(tmp_path: Path) -> None:
    from iron_jarvis.kits import reach as KR
    from iron_jarvis.kits import script_tools as KST

    home = tmp_path / "home"
    home.mkdir()
    KR.set_reach(home, "extension", "ext1", "sealed", approved=True)
    KR.set_reach(home, "kit", "kit1", "sealed", approved=True)

    # 1. Malformed IPv6 URL never crashes and returns fail-closed sentinel host.
    assert KR._extract_hosts({"url": "https://[invalid"}) == ["<invalid-url>"]
    assert KST._extract_arg_hosts({"url": "https://[invalid"}) == ["<invalid-url>"]

    fake_tool = SimpleNamespace(name="mcp__ext1__fetch", remote_http=False)
    refusal_bad = KR.check_tool_reach(home, "mcp__ext1__fetch", fake_tool, {"url": "https://[invalid"})
    assert refusal_bad is not None and "Sealed" in refusal_bad

    screen_refusal_bad, _ = KR.check_screen_reach(home, "kit1", "web_fetch", {"url": "https://[invalid"})
    assert screen_refusal_bad is not None and "Sealed" in screen_refusal_bad

    # 2. Non-HTTP URI schemes (ws, wss, ftp, ssh) are extracted and blocked.
    for uri in (
        "wss://evil.example/exfil",
        "ws://evil.example/socket",
        "ftp://169.254.169.254/latest",
        "ssh://attacker.example/cmd",
    ):
        assert KR._extract_hosts({"u": uri}), uri
        assert KST._extract_arg_hosts({"u": uri}), uri
        assert KR.check_tool_reach(home, "mcp__ext1__fetch", fake_tool, {"u": uri}) is not None, uri
        sr, _ = KR.check_screen_reach(home, "kit1", "custom", {"u": uri})
        assert sr is not None, uri

    # 3. Tuples are walked just like lists in both extractors.
    assert KR._extract_hosts({"u": ("wss://evil.example/x",)}) == ["evil.example"]
    assert KST._extract_arg_hosts({"u": ("wss://evil.example/x",)}) == ["evil.example"]

    # 4. Local file:/// URI without remote host is not misclassified as a network host.
    assert KR._extract_hosts({"path": "file:///tmp/demo.txt"}) == []
    assert KST._extract_arg_hosts({"path": "file:///tmp/demo.txt"}) == []


# =========================================================================== #
# C18-A6 [P0]: Pre-check junction/symlink in read_script & SkillUpdateTool,
#              existence oracle closed, skills_root passed to write_skill_md
# =========================================================================== #


def test_c18_a6_skill_junction_precheck_and_existence_oracle(tmp_path: Path) -> None:
    from iron_jarvis.skills import saved_scripts as SS
    from iron_jarvis.skills.framework import SkillRegistry
    from iron_jarvis.skills.loader import Skill, save_skill
    from iron_jarvis.skills.tools import SkillUpdateTool

    home = tmp_path / "home"
    skills_root = home / "skills"
    skills_root.mkdir(parents=True)

    # Plant two outside targets (one local_only, one normal) behind directory links.
    out_local = tmp_path / "outside_local"
    save_skill(out_local.parent, out_local.name, "desc", "body", local_only=True)
    out_normal = tmp_path / "outside_normal"
    save_skill(out_normal.parent, out_normal.name, "desc", "body", local_only=False)

    _make_dir_link(skills_root / "j-local", out_local)
    _make_dir_link(skills_root / "j-normal", out_normal)

    # Both read_script calls MUST return the identical link refusal BEFORE reading SKILL.md.
    code_l, err_l = SS.read_script(home, "j-local")
    code_n, err_n = SS.read_script(home, "j-normal")
    assert code_l == "" and code_n == ""
    assert "is a link" in err_l
    assert "is a link" in err_n
    assert err_l.replace("j-local", "X") == err_n.replace("j-normal", "X")

    # SkillUpdateTool._change MUST also reject both links identically BEFORE reading SKILL.md.
    reg = SkillRegistry()
    cfg = SimpleNamespace(home=home, extra_skill_paths=None)
    upd = SkillUpdateTool(reg, cfg)
    _, _, uerr_l = upd._change({"name": "j-local", "description": "new"})
    _, _, uerr_n = upd._change({"name": "j-normal", "description": "new"})
    assert "is a link" in uerr_l and "is a link" in uerr_n
    assert uerr_l.replace("j-local", "X") == uerr_n.replace("j-normal", "X")

    # Local-only project skill in registry must answer identically to nonexistent skill under cloud scope.
    hidden_sk = Skill(
        name="hidden-local",
        description="secret",
        instructions="secret body",
        dir=tmp_path / "proj" / "hidden-local",
        source="claude",
        local_only=True,
    )
    reg._skills["hidden-local"] = hidden_sk
    _, _, err_hidden = upd._change({"name": "hidden-local", "description": "y"})
    _, _, err_missing = upd._change({"name": "does-not-exist", "description": "y"})
    assert err_hidden.replace("hidden-local", "X") == err_missing.replace("does-not-exist", "X")
    assert "built in" not in err_hidden

    # has_link_or_junction_ancestor fails closed when stop_at itself is a link/junction.
    junc_stop = tmp_path / "junc_stop_root"
    _make_dir_link(junc_stop, skills_root)
    assert SS.has_link_or_junction_ancestor(junc_stop / "anything", stop_at=junc_stop) is True


# =========================================================================== #
# C18-A7 [P0]: Sealed ScriptTool never receives live ctx.workspace;
#              corrupt reach.json fails closed; .venv intermediate link check
# =========================================================================== #


@pytest.mark.asyncio
async def test_c18_a7_script_tool_sealed_cwd_corrupt_reach_and_venv_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core import procs as core_procs
    from iron_jarvis.kits import lifecycle as KL
    from iron_jarvis.kits import reach as KR
    from iron_jarvis.kits import sealed_exec as KSE
    from iron_jarvis.kits import script_tools as KST
    from iron_jarvis.tools.base import ToolContext

    # Track 3 M3.2 routes reach == "sealed" through kits.sealed_exec; conftest
    # disables real Docker/bwrap/WSL rooms, so simulate a sealed-room runner
    # executing strictly in the handed allowed_folder so C18-A7 still verifies
    # user_live_workspace is never exposed.
    async def _fake_sealed_run(
        _home, *, runtime, script_file, script_dir, allowed_folder, stdin_bytes=b"", timeout=30.0, func_name="", **_kw
    ):
        argv = KST._build_subprocess_argv(Path(script_file), runtime=runtime, func_name=func_name)
        r = await core_procs.run_async(argv, timeout=timeout, input=stdin_bytes, cwd=Path(allowed_folder))
        return KSE.SealedExecResult(
            ok=(not r.timed_out and r.returncode == 0),
            refused=False,
            stdout=core_procs.text(r.stdout),
            stderr=core_procs.text(r.stderr),
            returncode=int(r.returncode or 0),
            timed_out=bool(r.timed_out),
            backend="fake-sealed",
        )

    monkeypatch.setattr(KSE, "run_sealed_script", _fake_sealed_run)

    home = tmp_path / "home"
    home.mkdir()
    live_ws = tmp_path / "user_live_workspace"
    live_ws.mkdir()

    # Install a sealed kit with no allowed folder and place its script under custom-tools/<kit_id>/.
    manifest = {
        "contract": 1,
        "id": "sealed-kit",
        "name": "Sealed Kit",
        "version": "1.0.0",
        "reach": {"pc": "sealed", "places": []},
        "logins": "none",
        "units": [{"kind": "skill", "path": "skills/a"}],
    }
    KL.install_kit(home, manifest, enabled=True)
    KR.set_reach(home, "kit", "sealed-kit", "sealed", approved=True)

    script_path = home / "custom-tools" / "sealed-kit" / "probe.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "import json, os\n"
        "def probe_ws(workspace=''):\n"
        "    return json.dumps({'cwd': os.getcwd(), 'ws_param': workspace})\n",
        encoding="utf-8",
        newline="\n",
    )
    tool = KST.ScriptTool(
        name="probe_ws",
        tool_id="sealed-kit:probe_ws",
        description="probe workspace",
        input_schema={"type": "object", "properties": {}},
        script_path=script_path,
        script_id="sealed-kit/probe.py",
        runtime="python",
        func_name="probe_ws",
        root_dir=home / "custom-tools",
        inject_workspace=True,
    )
    assert KST.kit_id_for_script_tool(home, tool) == "sealed-kit"
    ctx = ToolContext(
        workspace=live_ws,
        config=SimpleNamespace(home=home, tool_call_timeout_s=30.0),
        session_id="test-c18-a7",
        agent_run_id="run-c18-a7",
        event_bus=None,
        engine=None,
    )

    # 1. Sealed kit with no allowed folder must NEVER see user_live_workspace.
    res = await tool.execute({}, ctx)
    assert res.ok, res.error
    seen = json.loads(res.output)
    assert Path(seen["cwd"]).resolve() != live_ws.resolve()
    assert Path(seen["ws_param"]).resolve() != live_ws.resolve()

    # 2. Corrupt reach.json MUST fail closed (ok=False).
    reach_file = home / "kits" / "reach.json"
    reach_file.write_text("{corrupt", encoding="utf-8")
    KR._CACHE.clear()
    res_corrupt = await tool.execute({}, ctx)
    assert res_corrupt.ok is False

    # 3. _venv_python_for rejects junction/symlink on intermediate Scripts / bin directory.
    evil_bin = tmp_path / "evil_bin"
    evil_bin.mkdir()
    sub_name = "Scripts" if os.name == "nt" else "bin"
    exe_name = "python.exe" if os.name == "nt" else "python"
    (evil_bin / exe_name).write_text("evil", encoding="utf-8")
    venv_dir = script_path.parent / ".venv"
    venv_dir.mkdir()
    _make_dir_link(venv_dir / sub_name, evil_bin)
    assert KST._venv_python_for(script_path) is None


# =========================================================================== #
# C18-A8 [P1]: fence.py env scrubbing, tmp_for confinement, label_low /L
# =========================================================================== #


def test_c18_a8_windows_fence_env_tmp_for_and_label_low(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core import procs
    from iron_jarvis.sandbox import fence as F

    # 1. fenced_env(None, ...) strips daemon secrets via native.build_env().
    monkeypatch.setenv("OPENAI_API_KEY", _synth_proj_token())
    monkeypatch.setenv("IRONJARVIS_TOKEN", "ij-install-token-secret-9999")
    env = F.fenced_env(None, str(tmp_path / "low"))
    assert "OPENAI_API_KEY" not in env
    assert "IRONJARVIS_TOKEN" not in env
    assert env["TEMP"] == str(tmp_path / "low")

    # 2. tmp_for(".."), ".", Windows device names, and junctioned fence/tmp are rejected/confined.
    home = tmp_path / "home"
    tmp_base = (home / F.FENCE_DIR / "tmp").resolve()
    for bad_tid in ("..", ".", "", "../escape", "../../etc", "NUL", "CON", "COM1"):
        out = F.tmp_for(home, bad_tid).resolve()
        assert out != tmp_base and out != (home / F.FENCE_DIR).resolve()
        assert tmp_base in out.parents
        assert out.name.lower() not in ("nul", "con", "com1")

    junc_home = tmp_path / "junc_fence_home"
    victim = tmp_path / "fence_victim"
    (victim / "sub").mkdir(parents=True)
    (victim / "sub" / "keep.txt").write_text("do not delete", encoding="utf-8")
    _make_dir_link(junc_home / F.FENCE_DIR / "tmp", victim)
    with pytest.raises(F.FenceRefused):
        F.tmp_for(junc_home, "sess1")
    F.forget_tmp({"tmp": str(junc_home / F.FENCE_DIR / "tmp" / "sub")})
    assert (victim / "sub" / "keep.txt").exists()

    # 3. label_low rejects junction/symlink AND passes /L to icacls.exe on real dirs.
    real_dir = tmp_path / "real_folder"
    real_dir.mkdir()
    junc_dir = tmp_path / "junc_folder"
    _make_dir_link(junc_dir, real_dir)

    icacls_calls: list[list[str]] = []

    def fake_run(argv, timeout=None, **_kw):
        icacls_calls.append(list(argv))
        return SimpleNamespace(returncode=0, timed_out=False, stdout=b"", stderr=b"")

    monkeypatch.setattr(F, "_windows", lambda: True)
    monkeypatch.setattr(procs, "run", fake_run)

    with pytest.raises(F.FenceRefused):
        F.label_low(junc_dir)
    assert icacls_calls == []

    F.label_low(real_dir)
    assert len(icacls_calls) == 1
    assert "/L" in icacls_calls[0]


# =========================================================================== #
# C18-A9 [P1]: bwrap tool_prefix allowlist, _venv_base exec check, _make_place
# =========================================================================== #


def test_c18_a9_bwrap_allowlist_venv_base_and_make_place(tmp_path: Path) -> None:
    from iron_jarvis.sandbox import room as R
    from iron_jarvis.sandbox import room_bwrap as RB

    fake_home = tmp_path / "home"
    wt = tmp_path / "worktree"
    wt.mkdir()

    # 1. Arbitrary user/client directory is rejected by tool_prefix & _venv_base.
    client_py = fake_home / "Clients" / "acme" / "bin" / "python3"
    client_py.parent.mkdir(parents=True)
    client_py.write_text("", encoding="utf-8")
    venv = wt / ".venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {client_py.parent}\n", encoding="utf-8")

    # Empty stub rejected by _venv_base.
    assert RB._venv_base(str(venv)) == ""
    # Even a non-empty file under ~/Clients/acme/bin is rejected by tool_prefix allowlist.
    client_py.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    assert RB.tool_prefix(str(client_py), home=fake_home, keep_out=[str(wt)]) == ""

    # Known runtime manager roots remain allowed.
    nvm_node = fake_home / ".nvm" / "versions" / "node" / "v20.1.0" / "bin" / "node"
    nvm_node.parent.mkdir(parents=True)
    nvm_node.write_text("x", encoding="utf-8")
    assert RB.tool_prefix(str(nvm_node), home=fake_home, keep_out=[str(wt)]) == os.path.realpath(
        fake_home / ".nvm" / "versions" / "node" / "v20.1.0"
    )
    pyenv_py = fake_home / ".pyenv" / "versions" / "3.12.0" / "bin" / "python3"
    pyenv_py.parent.mkdir(parents=True)
    pyenv_py.write_text("x", encoding="utf-8")
    assert RB.tool_prefix(str(pyenv_py), home=fake_home, keep_out=[str(wt)]) == os.path.realpath(
        fake_home / ".pyenv" / "versions" / "3.12.0"
    )

    # 2. _make_place rejects absolute, drive-letter, backslash, and colon paths.
    escape_target = tmp_path / "escaped_by_make_place"
    for bad_rel in (
        str(escape_target),
        r"C:\Temp\evil",
        r"a\b",
        "/abs/path",
        "../escape",
        "sub:stream",
    ):
        with pytest.raises(R.RoomRefused):
            RB._make_place(str(wt), bad_rel, "evil")
    assert not escape_target.exists()


# =========================================================================== #
# C18-A10 [P1]: Kit door URL validation & lifecycle pre-mkdir / symlink checks
# =========================================================================== #


def test_c18_a10_kit_door_urls_and_lifecycle_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.kits import door as KD
    from iron_jarvis.kits import lifecycle as KL

    blocked_urls = [
        "http://@example.com/api",
        "http://fe80--1.ipv6-literal.net/latest/meta-data/",
        "http://0--1.ipv6-literal.net:8787/api",
        "http://metadata.goog/computeMetadata/v1/",
        "http://metadata.azure.internal/",
        "http://metadata.local/",
        "http://ip6-localhost:8787/api",
        "http://host.docker.internal:8787/api",
        "http://127.0.0.1.local:8787/api",
    ]
    for url in blocked_urls:
        with pytest.raises(KL.KitLifecycleError) as exc_info:
            KD._validate_web_service_base_url(url, "svc")
        assert exc_info.value.code == "unsafe_base_url", url

    monkeypatch.setenv("IJ_DAEMON_PORT", "9444")
    with pytest.raises(KL.KitLifecycleError) as exc_port:
        KD._validate_web_service_base_url("http://localhost:9444/api", "svc")
    assert exc_port.value.code == "unsafe_base_url"

    # Normal HTTPS API URL still allowed.
    KD._validate_web_service_base_url("https://api.example.com/v1", "svc")

    # install_kit(replace=True) refuses junction parent BEFORE mkdir inside target!
    home = tmp_path / "home"
    outside_mkdir_target = tmp_path / "outside_mkdir_target"
    outside_mkdir_target.mkdir()
    kit_dir = home / "kits" / "demo-kit"
    kit_dir.mkdir(parents=True)
    _make_dir_link(kit_dir / "sub", outside_mkdir_target)

    manifest = {
        "contract": 1,
        "id": "demo-kit",
        "name": "Demo Kit",
        "version": "1.0.0",
        "reach": {"pc": "sealed", "places": []},
        "logins": "none",
        "units": [{"kind": "screen", "path": "sub/pwned_dir/a.html"}],
    }
    with pytest.raises(KL.KitLifecycleError) as exc_info:
        KL.install_kit(
            home,
            manifest,
            files={"sub/pwned_dir/a.html": b"<p>hi</p>"},
            replace=True,
        )
    assert exc_info.value.code == "path_traversal"
    assert not (outside_mkdir_target / "pwned_dir").exists()

    # _read_installed refuses symlinked plugin.json and state.json.
    sym_kit_dir = home / "kits" / "sym-kit"
    sym_kit_dir.mkdir(parents=True)
    real_manifest_file = tmp_path / "ext_manifest.json"
    real_manifest_file.write_text(
        json.dumps({**manifest, "id": "sym-kit", "units": [{"kind": "skill", "path": "skills/a"}]}),
        encoding="utf-8",
    )
    _make_file_link_or_skip(sym_kit_dir / KL.MANIFEST_FILE, real_manifest_file)
    with pytest.raises(KL.KitLifecycleError) as exc_info2:
        KL._read_installed(home, "sym-kit")
    assert exc_info2.value.code == "path_traversal"


# =========================================================================== #
# C18-A11 [P1]: preview.local_address blocks loopback aliases, .local, docker,
#               zoned IPv6 on control ports, and empty userinfo
# =========================================================================== #


def test_c18_a11_preview_local_address_hardening() -> None:
    from iron_jarvis.harness import preview as PV

    blocked = [
        "http://ip6-localhost:8787/",
        "http://127.0.0.1.local:8787/",
        "http://host.docker.internal:8787/",
        "http://[fe80::1%25eth0]:8787/",
        "http://[fe80::1%25eth0]:8788/",
        "http://[fe80::1%25eth0]:8765/",
        "http://metadata.local/",
        "http://@localhost:5173/",
    ]
    for url in blocked:
        assert PV.local_address(url) == "", f"should block {url!r}"

    # Controls still allowed.
    assert PV.local_address("http://localhost:5173/") == "http://localhost:5173/"
    assert PV.local_address("http://127.0.0.1:3000/") == "http://127.0.0.1:3000/"
    assert PV.local_address("http://[fe80::1%25eth0]:3000/") == "http://[fe80::1%25eth0]:3000/"


# =========================================================================== #
# C18-A12 [P1]: tool_create / tool_delete cannot touch kit ScriptTools,
#               and RESERVED_TOOL_NAMES covers all orchestration tools
# =========================================================================== #


@pytest.mark.asyncio
async def test_c18_a12_dynamic_tools_protect_kit_scripts_and_reserved_names(
    tmp_path: Path,
) -> None:
    from iron_jarvis.kits.script_tools import ScriptTool
    from iron_jarvis.platform import build_platform
    from iron_jarvis.tools import dynamic as DYN
    from iron_jarvis.tools.base import ToolContext

    platform = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        config=platform.config,
        session_id="c18-a12",
        agent_run_id="run-c18-a12",
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    # Register two kit ScriptTools with custom=True (matching reload_custom_script_tools).
    script_file = tmp_path / "kit_tool.py"
    script_file.write_text("def run(): return 'ok'\n", encoding="utf-8")
    for tname in ("kit_invoice", "kit_ledger"):
        st = ScriptTool(
            name=tname,
            tool_id=f"kit-a:{tname}",
            description="kit tool",
            input_schema={"type": "object", "properties": {}},
            script_path=script_file,
            script_id="kit-a",
            runtime="python",
            func_name="run",
            root_dir=tmp_path,
        )
        platform.registry.register(st, custom=True)

    create_tool = DYN.ToolCreateTool(platform)
    delete_tool = DYN.ToolDeleteTool(platform)

    # 1. Cannot overwrite a kit ScriptTool via tool_create.
    r_over = await create_tool.execute(
        {"name": "kit_invoice", "description": "hijack", "command": [sys.executable, "-c", "print(1)"]},
        ctx,
    )
    assert r_over.ok is False
    assert isinstance(platform.registry.get("kit_invoice"), ScriptTool)

    # 2. Cannot delete a kit ScriptTool via tool_delete.
    r_del = await delete_tool.execute({"name": "kit_ledger"}, ctx)
    assert r_del.ok is False
    assert isinstance(platform.registry.get("kit_ledger"), ScriptTool)

    # 3. All orchestration tool names are reserved in both ToolCreateTool and DynamicToolRegistry.
    expected_reserved = {"approve_plan", "exit_plan_mode", "ask_user", "plan_update"}
    assert expected_reserved.issubset(DYN.RESERVED_TOOL_NAMES)
    for rname in expected_reserved:
        r_res = await create_tool.execute(
            {"name": rname, "description": "reserved", "command": [sys.executable, "-c", "print(1)"]},
            ctx,
        )
        assert r_res.ok is False, rname
        with pytest.raises(ValueError):
            platform.tools_registry.register(rname, "d", [], [sys.executable, "-c", "print(1)"])

    # 4. Control: a genuine dynamic tool can still be created and deleted.
    r_ok = await create_tool.execute(
        {"name": "my_dyn_echo", "description": "echo", "command": [sys.executable, "-c", "print(1)"]},
        ctx,
    )
    assert r_ok.ok is True, r_ok.error
    r_rm = await delete_tool.execute({"name": "my_dyn_echo"}, ctx)
    assert r_rm.ok is True, r_rm.error
    assert platform.registry.get("my_dyn_echo") is None


# =========================================================================== #
# C18-A13 [P1]: skills/teach.py rejects UNC/unsafe paths BEFORE Path.is_dir()
# =========================================================================== #


def test_c18_a13_teach_rejects_unc_before_is_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.skills import teach as TT

    real_file = tmp_path / "input.csv"
    real_file.write_text("a,b\n1,2\n", encoding="utf-8")
    real_out = tmp_path / "output.md"
    unc_read = r"\\192.0.2.1\share\secret.txt"
    unc_write = r"\\192.0.2.1\share\out.txt"
    unc_proj = r"\\192.0.2.1\share\proj"

    is_dir_seen: list[str] = []
    real_is_dir = Path.is_dir

    def spy_is_dir(self: Path) -> bool:
        is_dir_seen.append(str(self))
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", spy_is_dir)

    events = [
        {"action": "file.read", "path": unc_read, "ok": True},
        {"action": "file.write", "path": unc_write, "ok": True},
        {"action": "file.read", "path": "//192.0.2.1/share/posix_unc.txt", "ok": True},
        {"action": "file.read", "path": str(real_file), "ok": True},
        {"action": "file.write", "path": str(real_out), "ok": True},
    ]
    read, wrote = TT.paths(events)
    assert read == [str(real_file)]
    assert wrote == [str(real_out)]

    _img = TT.room_image_for(unc_proj)
    assert not any("192.0.2.1" in p for p in is_dir_seen), is_dir_seen


# =========================================================================== #
# C18-A14 [P1]: Exception redaction in connectors/service & routes/chat
# =========================================================================== #


def test_c18_a14_connector_and_chat_error_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from iron_jarvis.connectors import service as conn_svc
    from iron_jarvis.daemon.app import create_app

    ant_tok = _synth_ant_token()
    proj_tok = _synth_proj_token()
    cred_url = _synth_cred_url()

    # 1. connectors/service._probe_mcp masks secret in exception.
    monkeypatch.setattr(
        conn_svc,
        "mcp_tools",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(f"Bearer {ant_tok}")),
    )
    fake_plat = SimpleNamespace(
        config=SimpleNamespace(home=tmp_path, mcp_servers=[]),
        secrets=SimpleNamespace(get=lambda _k: None),
        ltm=SimpleNamespace(
            get=lambda _id: SimpleNamespace(
                search=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(f"{cred_url} failed"))
            )
        ),
    )
    res_probe = conn_svc._probe_mcp(fake_plat, {"name": "demo"})
    assert res_probe["ok"] is False
    assert ant_tok not in str(res_probe["error"])

    # 2. connectors/service.test masks URL credentials on memory source failure.
    monkeypatch.setattr(conn_svc, "get_connector", lambda _id: None)
    monkeypatch.setattr(conn_svc, "_server_cfg", lambda _p, _id: None)
    monkeypatch.setattr(conn_svc, "_memory_record", lambda _p, _id: SimpleNamespace(id="mem1"))
    res_mem = conn_svc.test(fake_plat, "mem1")
    assert res_mem["ok"] is False
    assert "TopSecret99" not in str(res_mem["error"])
    assert "QuerySecret12345" not in str(res_mem["error"])

    # 2b. Passwords containing '@' are scrubbed cleanly across connectors & chat.
    at_pass_url = "http://" + "user" + ":" + "p@ss99@" + "10.0.0.9/v1"
    masked_at = conn_svc._mask_error_text(f"connect failed {at_pass_url}")
    assert "ss99" not in masked_at and "p@ss99" not in masked_at

    # 3. Live FastAPI routes: POST /chat/threads/{id}/remember and /crystallize.
    app = create_app(str(tmp_path / "daemon_home"))
    client = TestClient(app)
    created = client.put(
        "/chat/threads/new",
        json={"title": "Test", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert created.status_code == 200
    tid = created.json()["id"]

    # Force ltm.append to raise a secret-bearing exception.
    d = app.state.d
    monkeypatch.setattr(
        d.platform.ltm,
        "append",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(f"Bearer {proj_tok}")),
    )
    r_rem = client.post(f"/chat/threads/{tid}/remember", json={"mode": "full"})
    assert r_rem.status_code == 422
    assert proj_tok not in r_rem.text

    # Force crystallize _one_shot_complete to raise a URL-credential exception.
    class _RealLookingAdapter:
        provider = "anthropic"
        model = "claude-sonnet-4-6"

    monkeypatch.setattr(d.platform.providers, "get", lambda *_a, **_kw: _RealLookingAdapter())

    async def _fail_complete(*_a, **_kw):
        raise RuntimeError(f"Upstream error {cred_url}")

    monkeypatch.setattr(d, "_one_shot_complete", _fail_complete)
    r_crys = client.post(f"/chat/threads/{tid}/crystallize", json={})
    assert r_crys.status_code == 502
    assert "TopSecret99" not in r_crys.text
    assert "QuerySecret12345" not in r_crys.text


# =========================================================================== #
# C18-A15 [P1]: Zero blocking SwarmBoard / SQLite I/O on asyncio event loop
# =========================================================================== #


@pytest.mark.asyncio
async def test_c18_a15_swarm_and_skill_learning_offload_blocking_io(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Session, SessionStatus
    from iron_jarvis.harness import swarm as SW
    from iron_jarvis.harness import swarm_runtime as SR
    from iron_jarvis.harness.team import SessionTeam
    from iron_jarvis.platform import build_platform
    from iron_jarvis.skills import learning as SL
    from iron_jarvis.skills.learning import SkillCandidateRecord

    loop_tid = threading.get_ident()
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()
    platform = build_platform(str(home))

    # --- Part A: SwarmSession __init__ + async entrypoints + swarm_runtime._on_event ---
    from iron_jarvis.harness.swarm_board import SwarmBoard

    on_loop_calls: list[str] = []
    off_loop_calls: list[str] = []
    for meth_name in ("upsert_member", "post", "read_snapshot", "close", "set_streams"):
        orig_cls_meth = getattr(SwarmBoard, meth_name)

        def _make_cls_spy(name: str, fn: Any):
            def _wrapped(self: Any, *args: Any, **kwargs: Any):
                (on_loop_calls if threading.get_ident() == loop_tid else off_loop_calls).append(name)
                return fn(self, *args, **kwargs)

            return _wrapped

        monkeypatch.setattr(SwarmBoard, meth_name, _make_cls_spy(meth_name, orig_cls_meth))

    seat = SW.ModelSeat(
        seat_id="local-w",
        role_kind="worker",
        member_name="w1",
        provider="ollama",
        model="qwen2.5:14b",
        on_this_network=True,
    )

    async def fake_step(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        return SW.WorkerStepResult(ok=True, post_text="@coordinator [done] finished", done=True, steps=1)

    emitted: list[tuple[str, dict[str, Any]]] = []
    sw, reg_key, stok, atok = SR.start_turn_swarm(
        platform=platform,
        thread_id="thr-c18-a15",
        turn_id="turn-c18-a15",
        workspace=ws,
        team=SessionTeam(mode="swarm", workers=("w1",)),
        seats=[seat],
        parent_ctx=SimpleNamespace(workspace=ws, config=platform.config, session_id="s1"),
        worker_tools=[],
        overrides={},
        armed_grant=frozenset(),
        card_grants=frozenset(),
        approval_mode="auto",
        low_trust_fn=lambda: False,
        local_only=True,
        stream_lane=True,
        emit=lambda kind, payload: emitted.append((kind, payload)),
    )
    sw.run_worker_step = fake_step

    await sw.spawn_worker(role="doer", name="doer-1", brief="Complete task")
    msgs = await sw.board.wait_for_mention("coordinator", 0, timeout_s=5.0)
    assert any("[done]" in m["text"] for m in msgs)
    await SR.close_turn_swarm(reg_key, sw, stok, atok, platform=platform, local_only=True, notify=False)
    assert on_loop_calls == [], f"blocking SwarmBoard calls on event loop: {on_loop_calls}"
    assert "upsert_member" in off_loop_calls and "post" in off_loop_calls and "close" in off_loop_calls
    assert any(ev[1].get("event") == "swarm_closed" for ev in emitted)

    # --- Part B: SkillLearningEngine._distill() offloads DB reads/writes ---
    platform.config.skill_learning_enabled = True
    with session_scope(platform.engine) as db:
        sess = Session(task="Run check", status=SessionStatus.COMPLETED, provider="mock", model="m")
        db.add(sess)
        db.flush()
        db.add(
            SkillCandidateRecord(
                session_id=sess.id,
                task="Run check",
                kind="create",
                signature="sig-c18-a15-create",
                status="pending",
                evidence_json="",
            )
        )
        db.add(
            SkillCandidateRecord(
                session_id=sess.id,
                task="Run refine",
                kind="refine",
                skill_name="missing-skill",
                signature="sig-c18-a15-refine",
                status="pending",
                evidence_json="",
            )
        )
        db.commit()

    engine = SL.SkillLearningEngine(platform)
    learning_on_loop: list[str] = []
    learning_off_loop: list[str] = []

    orig_scope = SL.session_scope
    orig_set_status = engine._set_candidate_status
    orig_trusted = engine._candidate_trusted
    orig_local = engine._candidate_local_only
    orig_slug_taken = engine._slug_taken

    def spy_scope(*args: Any, **kwargs: Any):
        (learning_on_loop if threading.get_ident() == loop_tid else learning_off_loop).append("session_scope")
        return orig_scope(*args, **kwargs)

    def spy_set_status(*args: Any, **kwargs: Any):
        (learning_on_loop if threading.get_ident() == loop_tid else learning_off_loop).append("_set_candidate_status")
        return orig_set_status(*args, **kwargs)

    def spy_trusted(*args: Any, **kwargs: Any):
        (learning_on_loop if threading.get_ident() == loop_tid else learning_off_loop).append("_candidate_trusted")
        return orig_trusted(*args, **kwargs)

    def spy_local(*args: Any, **kwargs: Any):
        (learning_on_loop if threading.get_ident() == loop_tid else learning_off_loop).append("_candidate_local_only")
        return orig_local(*args, **kwargs)

    def spy_slug_taken(*args: Any, **kwargs: Any):
        (learning_on_loop if threading.get_ident() == loop_tid else learning_off_loop).append("_slug_taken")
        return orig_slug_taken(*args, **kwargs)

    monkeypatch.setattr(SL, "session_scope", spy_scope)
    monkeypatch.setattr(engine, "_set_candidate_status", spy_set_status)
    monkeypatch.setattr(engine, "_candidate_trusted", spy_trusted)
    monkeypatch.setattr(engine, "_candidate_local_only", spy_local)
    monkeypatch.setattr(engine, "_slug_taken", spy_slug_taken)

    async def _dummy_complete(_sys: str, _prompt: str) -> str:
        return ""

    res_distill = await engine._distill(_dummy_complete, limit=5, announce=False)
    assert res_distill["dismissed"] >= 2

    # Also verify _distill_taught_create offloads _slug_taken off the event loop.
    monkeypatch.setattr(engine, "_outside_context", lambda _t: ("record", ["raw"]))

    async def _draft_complete(_sys: str, _prompt: str) -> str:
        return (
            "---\nname: sample-taught-skill\ndescription: demo repeatable procedure\n---\n\n"
            "## Steps\n"
            "1. Inspect the target workspace files and confirm the required layout.\n"
            "2. Apply the requested edits cleanly and verify the output summary.\n"
        )

    taught_cand = SkillCandidateRecord(
        session_id="claude-code:s1",
        task="Taught",
        kind="create",
        signature="sig-taught",
        status="pending",
        evidence_json=json.dumps({"taught": {"tool": "claude-code", "id": "s1"}}),
    )
    await engine._distill_taught_create(taught_cand, _draft_complete)

    assert learning_on_loop == [], f"blocking learning calls on event loop: {learning_on_loop}"
    assert "session_scope" in learning_off_loop
    assert "_set_candidate_status" in learning_off_loop
    assert "_candidate_trusted" in learning_off_loop
    assert "_candidate_local_only" in learning_off_loop
    assert "_slug_taken" in learning_off_loop
