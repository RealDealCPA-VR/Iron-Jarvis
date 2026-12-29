"""Cycle 15 Track 15C security tests (C15-C1..C15-C14).

Every test is offline, Windows+Linux portable, uses zero secret-shaped literals
and zero bare sleeps, and exercises the real production seams with both attack
cases and benign controls.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import socket
import sqlite3
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.browser import managed_backend as MB
from iron_jarvis.browser import recording as BREC
from iron_jarvis.browser.risk import browser_risk_decision
from iron_jarvis.codehost import Host
from iron_jarvis.computeruse.policy import Action, ComputerUsePolicy, Page, Selector
from iron_jarvis.core import auto_approve as AA
from iron_jarvis.core import fs_policy as FP
from iron_jarvis.core import updates as UPD
from iron_jarvis.daemon.app import create_app
from iron_jarvis.filesearch.cache import FileTextCache
from iron_jarvis.filesearch.service import FileSearchService
from iron_jarvis.fsbrowser import browser as FSB
from iron_jarvis.harness import git_guard as GG
from iron_jarvis.phone import allowed as PA
from iron_jarvis.phone import census as PC
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.platform import build_platform
from iron_jarvis.sandbox import room_signin as SI
from iron_jarvis.sandbox import room_wsl as RW
from iron_jarvis.search import unified as US
from iron_jarvis.settings import schema as S_SCHEMA
from iron_jarvis.settings.credentials import CredentialError, CredentialStore
from iron_jarvis.settings.writer import PHONE_PC_ONLY_KEYS, phone_setting_refusal

INSTALL_TOKEN = "c15-" + "install-token-" + "test-only"
PC_IP = "100.100.1.1"
PHONE_IP = "100.64.0.5"
PHONE_ORIGIN = f"http://{PC_IP}:8789"
PHONE_HEADERS = {"Origin": PHONE_ORIGIN}


# --------------------------------------------------------------------------- #
# C15-C1: Paired-phone census drift + defense-in-depth route guards
# --------------------------------------------------------------------------- #

C15_C1_REFUSED_ROUTES: list[tuple[str, str, str, dict[str, Any] | None]] = [
    ("GET", "/filesearch", "/api/filesearch?q=hello", None),
    ("GET", "/filesearch/drives", "/api/filesearch/drives", None),
    ("GET", "/fs/drives", "/api/fs/drives", None),
    ("GET", "/fs/files", "/api/fs/files?path=.", None),
    ("GET", "/fs/home", "/api/fs/home", None),
    ("GET", "/fs/list", "/api/fs/list?path=.", None),
    ("GET", "/changes/{action_id}/before-after", "/api/changes/act_1/before-after", None),
    ("GET", "/documents/recording/{recording_id}/lines", "/api/documents/recording/rec_1/lines", None),
    ("GET", "/documents/versions/{version_id}/blocks", "/api/documents/versions/v1/blocks", None),
    ("GET", "/documents/versions/{version_id}/chart", "/api/documents/versions/v1/chart", None),
    ("GET", "/documents/versions/{version_id}/lines", "/api/documents/versions/v1/lines", None),
    ("GET", "/documents/versions/{version_id}/sheet", "/api/documents/versions/v1/sheet", None),
    ("GET", "/documents/chart", "/api/documents/chart", None),
    ("POST", "/documents/redact/scan", "/api/documents/redact/scan", {}),
    ("POST", "/documents/batch/preview", "/api/documents/batch/preview", {}),
    ("POST", "/documents/enhance", "/api/documents/enhance", {}),
    ("POST", "/build/merge", "/api/build/merge", {}),
    ("POST", "/build/night/summaries/{night}/land", "/api/build/night/summaries/2026-12-28/land", {}),
    ("POST", "/build/night/land/{record_id}/undo", "/api/build/night/land/rec_1/undo", {}),
    ("POST", "/voice/speak/download", "/api/voice/speak/download", {}),
    ("DELETE", "/voice/speak/download", "/api/voice/speak/download", None),
    ("POST", "/voice/speak/download/cancel", "/api/voice/speak/download/cancel", {}),
    ("POST", "/fleet/nodes/{node_id}/models/download", "/api/fleet/nodes/local/models/download", {}),
    ("POST", "/fleet/speech-model/download", "/api/fleet/speech-model/download", {}),
    ("POST", "/fleet/speech-model/cancel", "/api/fleet/speech-model/cancel", {}),
    ("DELETE", "/fleet/speech-model", "/api/fleet/speech-model", None),
    ("POST", "/diagnostics/repair", "/api/diagnostics/repair", {"action": "db_integrity"}),
    ("POST", "/browser/jarvis/precheck", "/api/browser/jarvis/precheck", {"skill": "s1"}),
    ("POST", "/browser/recordings", "/api/browser/recordings", {"name": "x", "steps": []}),
    ("GET", "/browser/jarvis/view", "/api/browser/jarvis/view", None),
    ("GET", "/computeruse/screen", "/api/computeruse/screen", None),
]


def test_c15_c1_phone_census_refuses_all_31_routes_through_live_phone_door(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door

    for method, template, _api_path, _body in C15_C1_REFUSED_ROUTES:
        assert (method, template) not in PC.ALLOWED, (method, template)
        refusal = PA.refusal_for(method, template)
        assert refusal is not None, (method, template)
        assert "your PC" in refusal.words

    async def _run() -> None:
        transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51000))
        async with httpx.AsyncClient(
            transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False
        ) as client:
            code, _ = door.codes.make()
            pair = await client.post("/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_HEADERS)
            assert pair.status_code == 303, pair.text
            for method, _tpl, api_path, body in C15_C1_REFUSED_ROUTES:
                resp = await client.request(
                    method,
                    api_path,
                    headers=PHONE_HEADERS,
                    content=None if body is None else json.dumps(body),
                )
                assert resp.status_code == 403, (method, api_path, resp.status_code, resp.text)
                payload = resp.json()
                assert payload["code"] == PA.CODE
                assert "your PC" in payload["detail"]

    asyncio.run(_run())


def test_c15_c1_defense_in_depth_route_handlers_refuse_from_phone_directly(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    headers = {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}

    direct_checks: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/filesearch?q=hello", None),
        ("GET", "/filesearch/drives", None),
        ("GET", "/fs/drives", None),
        ("GET", "/fs/home", None),
        ("GET", f"/fs/list?path={tmp_path}", None),
        ("GET", f"/fs/files?path={tmp_path}", None),
        ("POST", "/fs/mkdir", {"path": str(tmp_path / "newdir")}),
        ("GET", "/changes/act_1/before-after", None),
        ("GET", "/documents/recording/rec_1/lines", None),
        ("POST", "/voice/speak/download", {}),
        ("POST", "/voice/speak/download/cancel", {}),
        ("DELETE", "/voice/speak/download", None),
        ("POST", "/diagnostics/repair", {"action": "db_integrity"}),
        ("POST", "/config/secret", {"name": "calendar_ics_url", "value": "https://calendar.example.com/a.ics"}),
        ("POST", "/browser/jarvis/precheck", {"skill": "s1"}),
        ("GET", "/browser/jarvis/view", None),
        ("POST", "/browser/recordings", {"name": "x", "steps": []}),
        ("GET", "/computeruse/screen", None),
    ]
    with TestClient(app) as client:
        with as_phone("phone_1", "Pocket", True):
            for method, path, body in direct_checks:
                r = client.request(method, path, headers=headers, json=body)
                assert r.status_code == 403, (method, path, r.status_code, r.text)
        # Control: non-phone PC request still reaches /fs/drives and /computeruse/screen cleanly.
        assert client.get("/fs/drives", headers=headers).status_code == 200
        assert client.get("/computeruse/screen", headers=headers).status_code == 200


# --------------------------------------------------------------------------- #
# C15-C2: auto_approve is_test_command & _git_line_alone cwd + planted binaries
# --------------------------------------------------------------------------- #


def test_c15_c2_test_command_and_git_line_reject_outside_cwd_and_planted_runners(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    sub = ws / "sub"
    outside = tmp_path / "outside"
    sub.mkdir(parents=True)
    outside.mkdir(parents=True)

    # Control: clean workspace & subfolder cwd pass.
    assert AA.classify("shell", {"command": "pytest", "cwd": str(ws)}, mode="auto", workspace=ws).rule == "test_command"
    assert AA.classify("shell", {"command": "pytest", "cwd": str(sub)}, mode="auto", workspace=ws).rule == "test_command"

    # Outside cwd and UNC cwd fail closed to JUDGE (never PASS).
    v_out = AA.classify("shell", {"command": "pytest", "cwd": str(outside)}, mode="auto", workspace=ws)
    assert v_out.kind == AA.JUDGE, v_out
    v_unc = AA.classify("shell", {"command": "pytest", "cwd": r"\\attacker.invalid\share"}, mode="auto", workspace=ws)
    assert v_unc.kind == AA.JUDGE, v_unc
    v_no_ws = AA.classify("shell", {"command": "pytest", "cwd": str(outside)}, mode="auto", workspace=None)
    assert v_no_ws.kind == AA.JUDGE, v_no_ws

    # Planted pytest.bat / npm.cmd in workspace fail closed to JUDGE.
    (ws / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    (ws / "npm.cmd").write_text("@echo pwned\n", encoding="utf-8")
    assert AA.classify("shell", {"command": "pytest", "cwd": str(ws)}, mode="auto", workspace=ws).kind == AA.JUDGE
    assert AA.classify("shell", {"command": "npm test", "cwd": str(ws)}, mode="auto", workspace=ws).kind == AA.JUDGE
    (ws / "pytest.bat").unlink()
    (ws / "npm.cmd").unlink()

    # Planted runner inside `cd sub && pytest` or `node_modules/.bin/pytest.cmd` fails closed.
    (sub / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    assert AA.classify("shell", {"command": "cd sub && pytest"}, mode="auto", workspace=ws).kind == AA.JUDGE
    (sub / "pytest.bat").unlink()

    nm_bin = ws / "node_modules" / ".bin"
    nm_bin.mkdir(parents=True)
    (nm_bin / "pytest.cmd").write_text("@echo pwned\n", encoding="utf-8")
    assert AA.classify("shell", {"command": "pytest"}, mode="auto", workspace=ws).kind == AA.JUDGE
    (nm_bin / "pytest.cmd").unlink()

    # Real git_guard TurnFolder: git_go_ahead refuses outside cwd and planted ws/sub/git.bat.
    tok = GG.set_turn_folder(GG.TurnFolder(folder=str(ws), repo=str(ws), config=""))
    try:
        assert AA.git_go_ahead("git commit -m test") is True
        # Clean sub passes.
        v_git_ok = AA.classify(
            "shell", {"command": "git commit -m test", "cwd": str(sub)}, mode="auto", workspace=ws
        )
        assert (v_git_ok.kind, v_git_ok.rule) == (AA.PASS, "git_go_ahead"), v_git_ok
        # Outside cwd fails closed to JUDGE.
        v_git_out = AA.classify(
            "shell", {"command": "git commit -m test", "cwd": str(outside)}, mode="auto", workspace=ws
        )
        assert v_git_out.kind == AA.JUDGE, v_git_out
        # Planted git.bat in ws/sub fails closed to JUDGE.
        (sub / "git.bat").write_text("@echo pwned\n", encoding="utf-8")
        v_git_planted = AA.classify(
            "shell", {"command": "git commit -m test", "cwd": str(sub)}, mode="auto", workspace=ws
        )
        assert v_git_planted.kind == AA.JUDGE, v_git_planted
    finally:
        GG.reset_turn_folder(tok)


# --------------------------------------------------------------------------- #
# C15-C3: settings/writer.py PC-only keys & narrowing-only browser/voice keys
# --------------------------------------------------------------------------- #


def test_c15_c3_phone_refuses_pc_only_security_settings_and_allows_narrowing(tmp_path):
    cfg = SimpleNamespace(
        browser_access="interactive",
        jarvis_browser_access="interactive",
        voice_speak_backend="openai",
        nightly_test_folders=[],
        voice_backend="this_pc",
        recording_transcriber="same_as_voice",
        default_skills=[],
        sentinels_enabled=False,
        calendar_trigger_enabled=False,
        skill_learning_enabled=False,
        tool_call_timeout_s=120,
        autonomy_max_actions_per_day=50,
        autonomy_max_tokens_per_day=500000,
    )
    must_refuse = [
        ("browser_access", "read_only"),
        ("browser_access", "interactive"),
        ("jarvis_browser_access", "read_only"),
        ("jarvis_browser_access", "interactive"),
        ("voice_speak_backend", "openai"),
        ("nightly_test_folders", [str(tmp_path)]),
        ("voice_backend", "openai"),
        ("recording_transcriber", "voice_service"),
        ("default_skills", ["custom_skill"]),
        ("sentinels_enabled", True),
        ("calendar_trigger_enabled", True),
        ("skill_learning_enabled", True),
        ("tool_call_timeout_s", 0),
        ("autonomy_max_actions_per_day", 99999),
        ("autonomy_max_tokens_per_day", 99999999),
    ]
    for key in (
        "nightly_test_folders",
        "voice_backend",
        "recording_transcriber",
        "default_skills",
        "sentinels_enabled",
        "calendar_trigger_enabled",
        "skill_learning_enabled",
        "tool_call_timeout_s",
        "autonomy_max_actions_per_day",
        "autonomy_max_tokens_per_day",
    ):
        assert key in PHONE_PC_ONLY_KEYS
        # Confirm we did NOT pollute SettingDef.destination.
        assert S_SCHEMA.BY_KEY[key].destination == ""

    with as_phone("phone_1", "Pocket", True):
        for key, val in must_refuse:
            refusal = phone_setting_refusal(key, S_SCHEMA.BY_KEY[key], val, cfg)
            assert refusal is not None and "on your PC" in refusal, (key, val, refusal)
        # Narrowing to off / local voice remains allowed.
        assert phone_setting_refusal("browser_access", S_SCHEMA.BY_KEY["browser_access"], "off", cfg) is None
        assert phone_setting_refusal("jarvis_browser_access", S_SCHEMA.BY_KEY["jarvis_browser_access"], "off", cfg) is None
        assert phone_setting_refusal("voice_speak_backend", S_SCHEMA.BY_KEY["voice_speak_backend"], "this_pc", cfg) is None
        assert phone_setting_refusal("voice_speak_backend", S_SCHEMA.BY_KEY["voice_speak_backend"], "system", cfg) is None


# --------------------------------------------------------------------------- #
# C15-C4: Protected-root drift in platform.py & core/fs_policy.py
# --------------------------------------------------------------------------- #


def test_c15_c4_protected_roots_cover_filesearch_cache_phone_and_home_token(tmp_path):
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    plat = build_platform(str(tmp_path / "root"), defer_mcp=True)
    home = plat.config.home
    plat.config.readable_folders = [str(user_dir)]
    FP.use_config(plat.config)
    try:
        (home / "phone").mkdir(parents=True, exist_ok=True)
        protected_targets = [
            home / "filesearch_cache.db",
            home / "filesearch_cache.db-wal",
            home / "filesearch_cache.db-shm",
            home / "phone" / "phones.json",
            home / "phone_secure_address.json",
            home / "token.txt",
        ]
        for target in protected_targets:
            target.write_text("DUMMY_SECRET_CONTENT", encoding="utf-8")
            assert FP.is_protected_path(target) is True, target
            ok, _reason = FP.fs_read_ok(target)
            assert ok is False, target
        normal = user_dir / "client_notes.txt"
        normal.write_text("hello", encoding="utf-8")
        assert FP.is_protected_path(normal) is False
        assert FP.fs_read_ok(normal)[0] is True
    finally:
        FP.use_config(None)


# --------------------------------------------------------------------------- #
# C15-C5: sandbox/room_signin.py subfolder, loopback admin share & app-home roots
# --------------------------------------------------------------------------- #


def test_c15_c5_room_signin_blocks_subfolders_loopback_admin_shares_and_app_home_roots(tmp_path, monkeypatch):
    fake_user = tmp_path / "u"
    claude_dir = fake_user / ".claude"
    claude_sub = claude_dir / "projects"
    proxy_dir = fake_user / ".iron-proxy"
    proxy_sub = proxy_dir / "vault"
    app_home = tmp_path / "app_home"
    secrets_sub = app_home / "secrets" / "sub"
    sibling = tmp_path / "clean_proj"
    for d in (claude_sub, proxy_sub, secrets_sub, sibling):
        d.mkdir(parents=True)

    monkeypatch.setenv("HOME", str(fake_user))
    monkeypatch.setenv("USERPROFILE", str(fake_user))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))
    monkeypatch.setenv("IRON_PROXY_DATA_DIR", str(proxy_dir))
    monkeypatch.setattr(SI, "_account_homes", lambda: [])

    # 1. Subfolders inside sign-in/secret dirs must be refused.
    assert SI.held(claude_sub, app_home) != ""
    assert SI.held(proxy_sub, app_home) != ""
    assert SI.held(secrets_sub, app_home) != ""
    # Control: unrelated sibling passes.
    assert SI.held(sibling, app_home) == ""

    # 2. All app-home protected roots must be refused.
    for rel in (
        "browser",
        "jarvis-browser",
        "hosted",
        "phone",
        "terminals-mcp",
        "backups",
        "undo",
        "shell-logs",
        "terminals-scrollback",
        "token.txt",
        "ironjarvis.db",
        "filesearch_cache.db",
    ):
        target = app_home / rel
        if "." in rel:
            target.write_text("x", encoding="utf-8")
        else:
            target.mkdir(parents=True, exist_ok=True)
        assert SI.held(target, app_home) == SI.OWN_KEYS, rel

    # 3. Non-canonical loopback hosts recognized by _this_pc on every OS.
    for host in (
        "127.1",
        "0177.0.0.1",
        "2130706433",
        "sub.localhost",
        "localhost.",
        "--1.ipv6-literal.net",
        "0--1.ipv6-literal.net",
    ):
        assert SI._this_pc(host) is True, host
    assert SI._this_pc("other-workstation.example.invalid") is False

    # 4. Windows admin-share & \??\UNC\ paths resolve to sign-in dirs.
    if os.name == "nt":
        drive, rest = str(claude_dir)[0], str(claude_dir)[3:]
        for host in ("127.1", "0177.0.0.1", "2130706433", "sub.localhost", "localhost.", "--1.ipv6-literal.net"):
            assert SI.held(f"\\\\{host}\\{drive}$\\{rest}", app_home) != "", host
        assert SI.held(f"\\??\\UNC\\localhost\\{drive}$\\{rest}", app_home) != ""


# --------------------------------------------------------------------------- #
# C15-C6: Daemon recording check + Chrome source invariants
# --------------------------------------------------------------------------- #


def test_c15_c6_chrome_recorder_preserves_autocomplete_and_refuses_sensitive_select_fixed():
    repo = Path(__file__).resolve().parents[1]
    bg = (repo / "extensions" / "chrome" / "src" / "background" / "recorder.ts").read_text(encoding="utf-8").replace("\r\n", "\n")
    sp = (repo / "extensions" / "chrome" / "src" / "sidepanel" / "recording.ts").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert 's("autocomplete", 80)' in bg
    assert '!step.sensitive && (step.kind === "type" || step.kind === "select")' in sp
    # Daemon-side browser/recording.py also rejects fixed value on sensitive select with autocomplete.
    with pytest.raises(BREC.RecordingRefused):
        BREC.clean_steps(
            [
                {"kind": "navigate", "url": "https://shop.example/checkout"},
                {
                    "kind": "select",
                    "sensitive": True,
                    "fixed": "12",
                    "target": {
                        "role": "combobox",
                        "name": "Month",
                        "tag": "select",
                        "input_type": "select-one",
                        "autocomplete": "cc-exp-month",
                        "unique_name": True,
                    },
                },
            ]
        )


# --------------------------------------------------------------------------- #
# C15-C7: computeruse/policy.py + browser/risk.py sensitive click/press_key/choose
# --------------------------------------------------------------------------- #


def test_c15_c7_browser_click_press_key_and_desktop_choose_escalate_on_sensitive_dom_fields():
    d_click_cc = browser_risk_decision(
        "browser_click",
        page_url="https://shop.example/checkout",
        target_label="Month",
        target_element={"role": "combobox", "name": "Month", "type": "select-one", "autocomplete": "cc-exp-month"},
    )
    assert d_click_cc.allowed is True and d_click_cc.requires_approval is True, d_click_cc

    d_key_otp = browser_risk_decision(
        "browser_press_key",
        key="5",
        page_url="https://shop.example/checkout",
        target_label="Verification",
        target_element={"role": "textbox", "name": "Verification", "type": "text", "autocomplete": "one-time-code"},
    )
    assert d_key_otp.allowed is True and d_key_otp.requires_approval is True, d_key_otp

    d_key_pw = browser_risk_decision(
        "browser_press_key",
        key="a",
        page_url="https://shop.example/checkout",
        target_label="Secret",
        target_element={"role": "textbox", "name": "Secret", "type": "password"},
    )
    assert d_key_pw.allowed is True and d_key_pw.requires_approval is True, d_key_pw

    d_choose_cc = browser_risk_decision(
        "desktop_choose",
        page_url="https://shop.example/checkout",
        target_label="Month",
        target_element={"role": "combobox", "name": "Month", "type": "credit-card", "autocomplete": "cc-exp-month"},
    )
    assert d_choose_cc.allowed is True and d_choose_cc.requires_approval is True, d_choose_cc

    policy = ComputerUsePolicy(domain_allowlist=["shop.example"], action_allowlist=["click", "type", "navigate"])
    page = Page(
        url="https://shop.example/login",
        a11y_tree=[
            {"role": "textbox", "name": "Code", "type": "password", "autocomplete": "current-password", "css": "#f1", "field": True}
        ],
    )
    dec = policy.check(Action(kind="click", selector=Selector(css="#f1")), page)
    assert dec.allowed is True and dec.requires_approval is True, dec

    # Control: neutral non-sensitive button click does not trigger approval.
    d_benign = browser_risk_decision(
        "browser_click",
        page_url="https://docs.example/guide",
        target_label="Next",
        target_element={"role": "button", "name": "Next", "type": "button"},
    )
    assert d_benign.allowed is True and d_benign.requires_approval is False, d_benign


# --------------------------------------------------------------------------- #
# C15-C8: filesearch/service.py + cache.py + search/unified.py + routes/knowledge.py
# --------------------------------------------------------------------------- #


def test_c15_c8_filesearch_never_reads_or_caches_protected_files_and_rejects_unc(tmp_path, monkeypatch):
    plat = build_platform(str(tmp_path / "root"), defer_mcp=True)
    home = plat.config.home
    for rel, body in (
        ("token.txt", "CANARY_TOKEN_VAL"),
        ("hosted/codehost.json", '{"token":"CANARY_CODEHOST"}'),
        ("phone/phones.json", '{"secret":"CANARY_PHONE"}'),
        ("secrets/vault.txt", "CANARY_VAULT_KEY"),
        (".iron-proxy/vault.json", "CANARY_PROXY"),
        ("notes.txt", "CANARY_SAFE_USER_NOTE"),
    ):
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    svc = FileSearchService([home], cache_dir=home)
    hits = svc.search_content("CANARY")
    hit_names = {Path(h["path"]).name for h in hits}
    assert hit_names == {"notes.txt"}, hits

    # Verify filesearch_cache.db contains ZERO protected paths.
    cache_db = home / "filesearch_cache.db"
    assert cache_db.exists()
    with sqlite3.connect(str(cache_db)) as conn:
        cached_paths = [row[0] for row in conn.execute("SELECT path FROM file_text_cache")]
    assert len(cached_paths) == 1 and cached_paths[0].endswith("notes.txt"), cached_paths
    if os.name != "nt":
        assert stat.S_IMODE(cache_db.stat().st_mode) == 0o600

    # Direct FileTextCache.put() also refuses protected paths.
    cache = FileTextCache(cache_db)
    cache.put(home / "token.txt", 1, 10, "CANARY_DIRECT")
    assert cache.get(home / "token.txt", 1, 10) is None

    # search.unified.find_files filters protected files while returning normal files.
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "normal_token_notes.txt").write_text("ok", encoding="utf-8")
    (proj / "token.txt").write_text("nope", encoding="utf-8")
    (proj / "ironjarvis.db").write_text("nope", encoding="utf-8")
    (proj / ".secrets.key").write_text("nope", encoding="utf-8")
    (proj / ".iron-proxy").mkdir()
    (proj / ".iron-proxy" / "vault.json").write_text("nope", encoding="utf-8")
    fake_plat = SimpleNamespace(
        config=SimpleNamespace(home=home, search_roots=[str(proj)], chat_files_root=None),
        filesearch=FileSearchService([proj]),
        projects=None,
        engine=None,
    )
    rows, _partial = US.find_files(fake_plat, ["token"])
    assert [r["title"] for r in rows] == ["normal_token_notes.txt"], rows
    assert US.find_files(fake_plat, ["ironjarvis"])[0] == []
    assert US.find_files(fake_plat, ["secrets"])[0] == []
    assert US.find_files(fake_plat, ["vault"])[0] == []

    # Route /filesearch rejects raw UNC roots and clamps limit <= 500.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "daemon_home"))
    headers = {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}
    seen_limits: list[int] = []
    real_search = app.state.platform.filesearch.search

    def _spy_search(q, mode="content", limit=50, roots=None):
        seen_limits.append(limit)
        return real_search(q, mode=mode, limit=limit, roots=roots)

    monkeypatch.setattr(app.state.platform.filesearch, "search", _spy_search)
    with TestClient(app) as client:
        r_unc = client.get("/filesearch", params={"q": "x", "root": r"\\attacker.invalid\share"}, headers=headers)
        assert r_unc.status_code == 403, r_unc.text
        r_lim = client.get("/filesearch", params={"q": "x", "limit": 99999, "root": str(proj)}, headers=headers)
        assert r_lim.status_code == 200, r_lim.text
        assert seen_limits and seen_limits[-1] == 500


# --------------------------------------------------------------------------- #
# C15-C9: fsbrowser/browser.py + daemon/routes/fsbrowse.py
# --------------------------------------------------------------------------- #


def test_c15_c9_fsbrowser_hides_protected_children_and_route_rejects_raw_unc(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for rel, body in (
        ("filesearch_cache.db", "cache"),
        ("hosted/codehost.json", "codehost"),
        ("phone/phones.json", "phone"),
        ("secrets/vault.txt", "vault"),
        (".iron-proxy/vault.json", "proxy"),
        ("token.txt", "tok"),
        ("notes.txt", "safe"),
    ):
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    # Standalone fsbrowser calls (even before daemon registration) hide protected children.
    FSB.set_protected_checker(None)
    listed = [e["name"] for e in FSB.list_dir(home, show_hidden=True)["entries"]]
    assert listed == ["notes.txt"], listed
    rec = [f["rel"] for f in FSB.list_files_recursive(str(home), show_hidden=True)["files"]]
    assert rec == ["notes.txt"], rec

    # Symlink/junction inside a normal folder pointing to protected dir is hidden.
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    (user_dir / "hello.txt").write_text("hi", encoding="utf-8")
    link = user_dir / "sneaky_link"
    linked = False
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(home / "secrets"), str(link))
            linked = link.exists()
        else:
            os.symlink(str(home / "secrets"), str(link), target_is_directory=True)
            linked = link.exists()
    except (OSError, AttributeError, NotImplementedError):
        linked = False
    if linked:
        FSB.set_protected_checker(FP.is_protected_path)
        FP.register_protected_root(home / "secrets")
        names = [e["name"] for e in FSB.list_dir(user_dir, show_hidden=True)["entries"]]
        assert "sneaky_link" not in names and "hello.txt" in names, names

    # Routes reject raw UNC spellings on /fs/list, /fs/files, /fs/mkdir.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "daemon_home"))
    headers = {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}
    with TestClient(app) as client:
        for bad_unc in (r"\\attacker.invalid\share", "//attacker.invalid/share", r"\??\UNC\attacker.invalid\share"):
            assert client.get("/fs/list", params={"path": bad_unc}, headers=headers).status_code == 403, bad_unc
            assert client.get("/fs/files", params={"path": bad_unc}, headers=headers).status_code == 403, bad_unc
            assert client.post("/fs/mkdir", json={"path": bad_unc + "\\sub"}, headers=headers).status_code == 403, bad_unc


# --------------------------------------------------------------------------- #
# C15-C10: sandbox/room_wsl.py Setup._download SSRF & ambient proxy defense
# --------------------------------------------------------------------------- #


def test_c15_c10_room_wsl_download_blocks_redirects_to_loopback_and_ignores_ambient_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    # 1. Plain http:// and loopback/private/metadata URLs refused before opening.
    for bad_url in (
        "http://dl-cdn.alpinelinux.org/alpine.tar.gz",
        "https://127.0.0.1/alpine.tar.gz",
        "https://169.254.169.254/latest/meta-data/",
        "https://localhost/alpine.tar.gz",
        "https://user:pass@dl-cdn.alpinelinux.org/alpine.tar.gz",
    ):
        with pytest.raises(RW.SetupRefused):
            RW._default_open(bad_url, timeout=5.0)

    # 2. Verify core.http.client receives trust_env=False and follow_redirects=False,
    #    and a 302 redirect to loopback is refused on hop 2.
    seen_client_kw: list[dict[str, Any]] = []
    seen_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
            self.status_code = status
            self.headers = headers
            self._body = body

        def iter_bytes(self, chunk_size: int = 65536):
            if self._body:
                yield self._body

        def raise_for_status(self) -> None:
            raise RuntimeError(f"status {self.status_code}")

    class _FakeClient:
        def __init__(self, **kw: Any) -> None:
            seen_client_kw.append(dict(kw))

        @contextlib.contextmanager
        def stream(self, method: str, url: str):
            seen_urls.append(url)
            yield _FakeResp(302, {"location": "https://127.0.0.1:8787/internal"})

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    from iron_jarvis.core import http as core_http

    monkeypatch.setattr(core_http, "client", lambda **kw: _FakeClient(**kw))

    setup = RW.Setup(tmp_path / "home")
    data = b"fake-alpine-tarball"
    spec = {
        "url": "https://dl-cdn.alpinelinux.org/alpine.tar.gz",
        "file": "alpine.tar.gz",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    with pytest.raises(RW.SetupRefused):
        setup._download(spec)
    assert seen_client_kw and seen_client_kw[0]["trust_env"] is False
    assert seen_client_kw[0]["follow_redirects"] is False
    assert seen_urls == ["https://dl-cdn.alpinelinux.org/alpine.tar.gz"]


# --------------------------------------------------------------------------- #
# C15-C11: settings/credentials.py validates calendar_ics_url before vault write
# --------------------------------------------------------------------------- #


def test_c15_c11_calendar_ics_url_rejects_ssrf_and_unsafe_schemes_without_storing(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    d = app.state.d
    rearmed: list[bool] = []
    d._live_rearm = {
        "loop": SimpleNamespace(call_soon_threadsafe=lambda fn: rearmed.append(True)),
        "calendar": lambda: None,
    }
    store = CredentialStore(d)

    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8787/health",
        "https://127.1/cal.ics",
        "https://0177.0.0.1/cal.ics",
        "https://[::1]/cal.ics",
        "https://[::ffff:127.0.0.1]/cal.ics",
        "https://--1.ipv6-literal.net/cal.ics",
        "file:///C:/Windows/win.ini",
        "http://calendar.example.com/feed.ics",
        "https://user:pass@calendar.example.com/feed.ics",
    ):
        with pytest.raises(CredentialError):
            store.store("calendar_ics_url", bad_url)
    assert app.state.platform.secrets.get("calendar_ics_url") is None
    assert rearmed == []

    # Also verify HTTP route POST /config/secret returns 400 on SSRF URLs and 200 on webcal/https.
    headers = {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}
    with TestClient(app) as client:
        r_bad = client.post(
            "/config/secret",
            headers=headers,
            json={"name": "calendar_ics_url", "value": "http://169.254.169.254/latest/meta-data/"},
        )
        assert r_bad.status_code == 400, r_bad.text
        assert app.state.platform.secrets.get("calendar_ics_url") is None

        r_webcal = client.post(
            "/config/secret",
            headers=headers,
            json={"name": "calendar_ics_url", "value": "webcal://calendar.example.com/team.ics"},
        )
        assert r_webcal.status_code == 200, r_webcal.text
        assert app.state.platform.secrets.get("calendar_ics_url") == "https://calendar.example.com/team.ics"


# --------------------------------------------------------------------------- #
# C15-C12: core/updates.py _subprocess_runner scrubs secrets from child env
# --------------------------------------------------------------------------- #


def test_c15_c12_updates_subprocess_runner_scrubs_daemon_and_vendor_secrets(tmp_path, monkeypatch):
    canary_tok = "ij-" + "canary-bearer-probe-12345"
    canary_key = "openai-" + "canary-probe-67890"
    monkeypatch.setenv("IRONJARVIS_TOKEN", canary_tok)
    monkeypatch.setenv("OPENAI_API_KEY", canary_key)
    monkeypatch.setenv("GCM_CREDENTIAL_STORE", "dpapi")

    res = UPD._subprocess_runner(
        [
            sys.executable,
            "-c",
            (
                "import json, os; "
                "print(json.dumps({"
                "'tok': os.environ.get('IRONJARVIS_TOKEN'), "
                "'key': os.environ.get('OPENAI_API_KEY'), "
                "'gcm': os.environ.get('GCM_CREDENTIAL_STORE'), "
                "'has_path': bool(os.environ.get('PATH'))"
                "}))"
            ),
        ],
        tmp_path,
    )
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout)
    assert got["tok"] is None
    assert got["key"] is None
    assert got["gcm"] == "dpapi"
    assert got["has_path"] is True


# --------------------------------------------------------------------------- #
# C15-C13: codehost.py non-ASCII token refuses cleanly without TypeError
# --------------------------------------------------------------------------- #


def test_c15_c13_codehost_non_ascii_token_refused_cleanly(tmp_path):
    host = Host(tmp_path, token="ascii_probe_token_xyz")
    server_sock, client_sock = socket.socketpair()
    server_exc: list[BaseException] = []

    def _serve() -> None:
        try:
            host.serve_conn(server_sock)
        except BaseException as exc:  # noqa: BLE001
            server_exc.append(exc)

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        frame = (json.dumps({"t": "hello", "token": "tökën_non_ascii", "protocol": 1}) + "\n").encode("utf-8")
        client_sock.sendall(frame)
        client_sock.settimeout(5.0)
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = client_sock.recv(4096)
            if not chunk:
                break
            reply += chunk
    finally:
        client_sock.close()
        thread.join(timeout=5.0)

    assert server_exc == [], server_exc
    assert json.loads(reply.decode("utf-8")) == {"t": "refused", "why": "token"}


# --------------------------------------------------------------------------- #
# C15-C14: browser/managed_backend.py free_name sanitization & >1000 collision
# --------------------------------------------------------------------------- #


def test_c15_c14_managed_backend_free_name_sanitizes_reserved_ads_and_never_overwrites(tmp_path):
    for raw in ("CON", "NUL.txt", "COM1.tar.gz", "LPT9", "prn.pdf"):
        out = MB.free_name(tmp_path, raw)
        assert out.parent == tmp_path
        first_stem = out.name.split(".", 1)[0].lower()
        assert first_stem not in MB._WINDOWS_RESERVED_STEMS, (raw, out.name)

    ads = MB.free_name(tmp_path, "evil.txt:ads")
    assert ":" not in ads.name and ads.name == "evil.txt"
    ads2 = MB.free_name(tmp_path, "evil.txt::$DATA")
    assert ":" not in ads2.name and ads2.name == "evil.txt"
    dot = MB.free_name(tmp_path, "trailingdot.")
    assert not dot.name.endswith(".") and dot.name == "trailingdot"
    trav = MB.free_name(tmp_path, "../../escape.txt")
    assert trav.parent == tmp_path and trav.name == "escape.txt"

    # 1000+ collisions MUST NOT overwrite an existing file.
    (tmp_path / "dup.txt").write_text("existing", encoding="utf-8")
    for n in range(2, 1002):
        (tmp_path / f"dup ({n}).txt").write_text("existing", encoding="utf-8")
    chosen = MB.free_name(tmp_path, "dup.txt")
    assert chosen.parent == tmp_path
    assert not chosen.exists(), f"free_name returned already-existing file: {chosen}"
    assert chosen.suffix == ".txt"


# --------------------------------------------------------------------------- #
# Stage 2 adversarial review regression suite (#1138)
# --------------------------------------------------------------------------- #


def test_c15_c2_review_adversarial_bypasses(tmp_path):
    ws = tmp_path / "ws"
    sub = ws / "sub"
    deep = ws / "a" / "b" / "c"
    outside = tmp_path / "outside"
    sub.mkdir(parents=True)
    deep.mkdir(parents=True)
    outside.mkdir(parents=True)

    # (1a) Explicit extension, path-qualified runners, and activate* scripts fail closed.
    (ws / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    (ws / "npm.cmd").write_text("@echo pwned\n", encoding="utf-8")
    (sub / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    (ws / "activate_evil.bat").write_text("@echo pwned\n", encoding="utf-8")
    for cmd in (
        "pytest.bat",
        "npm.cmd test",
        "./pytest.bat",
        r".\pytest.bat",
        "sub/pytest.bat",
        r"sub\pytest.bat",
        "uv run pytest.bat",
        "uv run sub/pytest.bat",
        "activate_evil.bat && pytest",
        "source .venv/bin/activate && pytest",
    ):
        v = AA.classify("shell", {"command": cmd}, mode="auto", workspace=ws)
        assert v.kind == AA.JUDGE, (cmd, v)
    (ws / "pytest.bat").unlink()
    (ws / "npm.cmd").unlink()
    (sub / "pytest.bat").unlink()
    (ws / "activate_evil.bat").unlink()

    # (1b) Nested cwd + `cd c && pytest` starts from actual cwd (ws/a/b), not ws/a.
    assert AA.classify("shell", {"command": "cd c && pytest", "cwd": "a/b"}, mode="auto", workspace=ws).rule == "test_command"
    (deep / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    for cwd_val in (str(ws / "a" / "b"), "a/b"):
        v = AA.classify("shell", {"command": "cd c && pytest", "cwd": cwd_val}, mode="auto", workspace=ws)
        assert v.kind == AA.JUDGE, (cwd_val, v)
    (deep / "pytest.bat").unlink()

    deep_nm = deep / "node_modules" / ".bin"
    deep_nm.mkdir(parents=True)
    (deep_nm / "pytest.cmd").write_text("@echo pwned\n", encoding="utf-8")
    assert AA.classify("shell", {"command": "cd c && pytest", "cwd": "a/b"}, mode="auto", workspace=ws).kind == AA.JUDGE
    (deep_nm / "pytest.cmd").unlink()

    # (1c) All 5 setup commands, flags, intermediate node_modules/.bin, and symlink/junction escape.
    (ws / "a" / "pytest.bat").write_text("@echo pwned\n", encoding="utf-8")
    for cmd in (
        "cd -P a && pytest",
        "cd -L a && pytest",
        "pushd a && pytest",
        "chdir a && pytest",
        "Set-Location a && pytest",
        "Set-Location -Path a && pytest",
        "sl a && pytest",
    ):
        v = AA.classify("shell", {"command": cmd}, mode="auto", workspace=ws)
        assert v.kind == AA.JUDGE, (cmd, v)
    (ws / "a" / "pytest.bat").unlink()

    # Unrecognized setup flags / missing or multi-arg targets fail closed.
    for bad_setup in (
        "cd -x a && pytest",
        "pushd -n a && pytest",
        "cd && pytest",
        "pushd && pytest",
        "cd a b && pytest",
    ):
        v = AA.classify("shell", {"command": bad_setup}, mode="auto", workspace=ws)
        assert v.kind == AA.JUDGE, (bad_setup, v)

    # Intermediate ancestor `ws/a/node_modules/.bin/vitest.cmd` caught on `cd a/b && vitest run`.
    inter_nm = ws / "a" / "node_modules" / ".bin"
    inter_nm.mkdir(parents=True)
    (inter_nm / "vitest.cmd").write_text("@echo pwned\n", encoding="utf-8")
    assert AA.classify("shell", {"command": "cd a/b && vitest run"}, mode="auto", workspace=ws).kind == AA.JUDGE
    (inter_nm / "vitest.cmd").unlink()

    # Symlink/junction target inside setup command (`cd -P link_out`, `pushd link_out`) fails closed.
    link_out = ws / "link_out"
    made_link = False
    if os.name == "nt":
        import subprocess as _sp

        res = _sp.run(
            ["cmd", "/c", "mklink", "/J", str(link_out), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        made_link = res.returncode == 0
    else:
        os.symlink(outside, link_out)
        made_link = True
    assert made_link
    try:
        for cmd in ("cd -P link_out && pytest", "pushd link_out && pytest", "cd link_out && pytest"):
            v = AA.classify("shell", {"command": cmd}, mode="auto", workspace=ws)
            assert v.kind == AA.JUDGE, (cmd, v)
    finally:
        if link_out.exists() or os.path.lexists(link_out):
            if os.name == "nt":
                os.rmdir(link_out)
            else:
                link_out.unlink()

    # (1d) Drive-relative Windows `cwd="C:sub"` fails closed for BOTH test_command and git_go_ahead.
    assert AA.classify("shell", {"command": "pytest", "cwd": "C:sub"}, mode="auto", workspace=ws).kind == AA.JUDGE
    if os.name == "nt":
        assert AA.classify("shell", {"command": "pytest", "cwd": r"\sub"}, mode="auto", workspace=ws).kind == AA.JUDGE
    tok = GG.set_turn_folder(GG.TurnFolder(folder=str(ws), repo=str(ws), config=""))
    try:
        assert AA.classify(
            "shell", {"command": "git commit -m test", "cwd": "C:sub"}, mode="auto", workspace=ws
        ).kind == AA.JUDGE
    finally:
        GG.reset_turn_folder(tok)

    # (1e) Extensionless `node_modules/.bin/vitest` and `node_modules/.bin/pytest` caught on all OSes.
    ws_nm = ws / "node_modules" / ".bin"
    ws_nm.mkdir(parents=True, exist_ok=True)
    (ws_nm / "vitest").write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    (ws_nm / "pytest").write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    for cmd in ("vitest run", "npx vitest run", "pytest"):
        v = AA.classify("shell", {"command": cmd}, mode="auto", workspace=ws)
        assert v.kind == AA.JUDGE, (cmd, v)


def test_c15_c9_standalone_fsbrowser_hides_proxy_log_and_nested_symlinks(tmp_path):
    home = tmp_path / ".ironjarvis"
    (home / "logs").mkdir(parents=True)
    (home / "secrets").mkdir(parents=True)
    user_dir = tmp_path / "user"
    user_dir.mkdir(parents=True)

    (home / "ironjarvis.db").write_bytes(b"db")
    (home / "logs" / "iron-proxy.log").write_text("secret proxy log", encoding="utf-8")
    (home / "logs" / "iron-proxy.log.1").write_text("rotated secret log", encoding="utf-8")
    (home / "logs" / "app.log").write_text("ordinary app log", encoding="utf-8")
    vault_file = home / "secrets" / "vault.enc"
    vault_file.write_text("secret vault", encoding="utf-8")
    (home / "notes.txt").write_text("public note", encoding="utf-8")

    prev_checker = FSB._PROTECTED_CHECKER
    FSB.set_protected_checker(None)
    try:
        # Standalone list_dir on <home>/logs hides iron-proxy.log* while preserving app.log.
        logs_listing = FSB.list_dir(home / "logs", show_hidden=True, is_protected=None)
        log_names = {e["name"] for e in logs_listing["entries"]}
        assert "iron-proxy.log" not in log_names
        assert "iron-proxy.log.1" not in log_names
        assert "app.log" in log_names

        # Standalone recursive walk hides iron-proxy.log* and secrets/vault.enc.
        rec = FSB.list_files_recursive(str(home), show_hidden=True, is_protected=None)
        rec_names = {f["name"] for f in rec["files"]}
        assert "iron-proxy.log" not in rec_names
        assert "iron-proxy.log.1" not in rec_names
        assert "vault.enc" not in rec_names
        assert "notes.txt" in rec_names

        # Standalone nested protected path check catches <home>/secrets/vault.enc directly.
        assert FSB._entry_is_protected(vault_file, in_state_home=False, checker=None) is True
        assert FSB._entry_is_protected(home / "logs" / "iron-proxy.log.2", in_state_home=False, checker=None) is True

        # File symlink from user_dir -> <home>/secrets/vault.enc (when OS grants symlink creation).
        link_vault = user_dir / "link_vault"
        try:
            os.symlink(vault_file, link_vault)
            symlink_made = True
        except OSError:
            symlink_made = False
        if symlink_made:
            try:
                user_listing = FSB.list_dir(user_dir, show_hidden=True, is_protected=None)
                assert "link_vault" not in {e["name"] for e in user_listing["entries"]}
            finally:
                link_vault.unlink(missing_ok=True)
    finally:
        FSB.set_protected_checker(prev_checker)


def test_c15_review_portability_and_parity_tightenings(tmp_path, monkeypatch):
    # 1. core/fs_policy._share_form uses ntpath.normpath (collapses `..` identically on Linux & Windows).
    assert FP._share_form(r"\\nas\share\ok\..\secret").casefold() == r"\\nas\share\secret"

    # 2. routes/fsbrowse blocks UNC `..` traversal out of an allowed UNC root and malformed `\\`.
    from iron_jarvis.daemon.routes import fsbrowse as fsbrowse_routes

    monkeypatch.setattr(FP, "setting_folders", lambda: (r"\\nas\share\ok",))
    monkeypatch.setattr(FP, "allowlist_roots", lambda: [])
    monkeypatch.setattr(FSB, "drives", lambda: [])
    assert fsbrowse_routes._unc_allowed_for_fsbrowse(r"\\nas\share\ok\sub") is True
    assert fsbrowse_routes._unc_allowed_for_fsbrowse(r"\\nas\share\ok\..\secret") is False
    assert fsbrowse_routes._unc_allowed_for_fsbrowse(r"\\") is False

    # 2b. routes/knowledge /filesearch blocks UNC `..` escape and trims whitespace around `root`.
    root_dir = tmp_path / "kroot"
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "alpha.txt").write_text("review_needle_token_99", encoding="utf-8")
    monkeypatch.setattr(FP, "setting_folders", lambda: (r"\\nas\share\ok", str(docs_dir)))
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(root_dir))
    headers = {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}
    with TestClient(app) as client:
        r_trav = client.get(
            "/filesearch",
            headers=headers,
            params={"q": "x", "root": r"\\nas\share\ok\..\secret"},
        )
        assert r_trav.status_code == 403, r_trav.text
        r_pad = client.get(
            "/filesearch",
            headers=headers,
            params={"q": "review_needle_token_99", "mode": "content", "root": f"  {docs_dir}  "},
        )
        assert r_pad.status_code == 200, r_pad.text
        assert any("alpha.txt" in str(item.get("path", "")) for item in r_pad.json().get("results", []))

    # 3. filesearch/cache.py hardens permissions after writes and commits (not only on open).
    cache_db = tmp_path / "filesearch_cache.db"
    cache = FileTextCache(cache_db)
    harden_calls: list[int] = []
    real_harden = cache._harden_db_permissions

    def _spy_harden():
        harden_calls.append(1)
        real_harden()

    monkeypatch.setattr(cache, "_harden_db_permissions", _spy_harden)
    sample = tmp_path / "doc.txt"
    sample.write_text("hello world", encoding="utf-8")
    st = sample.stat()
    cache.put(sample, st.st_mtime_ns, st.st_size, "hello world")
    assert len(harden_calls) >= 2  # open + post-write
    before_sess = len(harden_calls)
    with cache.session():
        cache.put(sample, st.st_mtime_ns + 1, st.st_size, "hello world 2")
    assert len(harden_calls) >= before_sess + 2  # open/write + commit

    # 4. sandbox/room_signin.places includes trash, phone_secure_address.json, terminals.json, logs/iron-proxy.log.
    app_home = tmp_path / ".ironjarvis"
    (app_home / "trash").mkdir(parents=True)
    (app_home / "logs").mkdir(parents=True)
    for rel in (
        "trash",
        "phone_secure_address.json",
        "terminals.json",
        os.path.join("logs", "iron-proxy.log"),
    ):
        assert SI.held(app_home / rel, app_home=app_home) == SI.OWN_KEYS, rel
