r"""Stage 2 cross-track wire integration tests (`feat/c20-v1827`, v1.826.0 -> v1.827.0).

Verifies live cross-track seams across all four merged Cycle 20 Stage 1 tracks
(Tracks 20A, 20B, 20C, 20D):

1. Local-only + Phone Isolation + Secrets/Redaction seam (Track 20A + 20B + 20C):
   - Local-only mode refusing ``agents_files`` Pixio avatar generation (+ link
     escape on ``<home>/avatars``), ``agents_remote /test`` (+ ``base_url``
     validation), ``skills/github_import`` ``preview`` & ``load``,
     ``mcp/sign_in`` (route ``start``/``finish`` + ``begin``/``discover``/
     ``complete``/``_renew``), ``connectors/service`` (remote HTTP MCP, cloud
     API-key, OAuth), and ``MemoryFabric._chats()`` ``kind="comm"`` / ``"chat"``
     / bound ``"round"`` cloud recall (plus fail-closed on unreadable IDs).
   - ``phone/allowed.py`` + ``phone/census.py`` + ``tests/_fakes/phone_pc_only.py``
     + ``settings/writer.py`` 6-route & 9-key settings lockstep, live
     ``PhoneDoor`` ASGI 403 ``phone_refused``, and ``PUT /settings/values`` 400.
   - ``detections/redact.py`` (``xapp-``, ``ntn_``, non-HTTP auth-bearing
     userinfo-only URLs, ``len(_RULES) == 15`` untouched in lockstep with
     ``dashboard/lib/stepDetail.ts``, ``postgres://alice@localhost/app``
     preserved) + ``comm/base.py`` username-only scrubbing + ``fleet/pulls.py``
     credential scrubbing and O(1) layer cap.
2. Cross-layer SSRF / Loopback / Path / Client Wall seam (Track 20A + 20B + 20C):
   - ``kits/reach.py`` backslash, multi-``@``, NUL, tab, and CRLF authority /
     scheme smuggling blocked across ``_extract_hosts``, ``check_screen_reach``,
     and ``check_tool_reach``.
   - ``webhooks/validate.py`` RFC 8215 NAT64 ``64:ff9b:1::/48`` & reserved IP
     blocking (literal and DNS rebind, ``"non-public"`` wording) even under
     ``allow_internal=True``, with zero ``socket.getaddrinfo`` calls on
     ``http://127.0.0.1/`` under ``allow_internal=True``.
   - ``browser/protocol.py`` & ``core/fs_policy.py`` parity across IPv4-compat,
     SIIT, NAT64 (well-known & RFC 8215), and IPv6 zone-ID loopback spellings.
   - ``sandbox/room.py`` + ``documents/data_sandbox.py`` + ``maintenance.py``
     UNC / raw-volume / drive-relative / junction / Client Wall parity (using
     ``client_store.load_wall_map`` and guarded
     ``getattr(os.path, "isjunction", None)``).
3. Desktop / Iron-Proxy / Extension / Dashboard Static Contract seam
   (Track 20A + 20C + 20D):
   - ``desktop/vendor/iron-proxy/iron-proxy.mjs`` pure LF (0 CR bytes) matching
     ``SOURCE.txt`` SHA-256 + ``POST /iron/adopt`` preserved + Node
     ``c20-desktop-security.test.js`` suite.
   - ``extensions/chrome/src/content/scrub.ts`` ``isField`` / ``isEditableHost``
     / ``isEditableField`` / ``FIELD_CHILD_TAGS`` / ``fieldType`` static and
     live Node checks.
   - Immutable ``BASE_V1826_0_COMMIT..TRACK_20D_COMMIT`` git diff pin gated on
     ``git cat-file -e`` (never diffs ``BASE..HEAD``), verifying
     ``dashboard/lib/{api,useChatStream,stepDetail}.ts`` untouched, zero net
     added spaced em/en dashes in non-test dashboard files, all
     ``C20-D1``..``C20-D15`` tags and key Track 20D symbols present, and
     CI-safe Chrome add-on git hygiene.

CI portability guarantees:
- Zero live services, zero real keys, zero secret-shaped literals, zero waits
  or polling delays, Windows + Linux portable (never mutates global ``os.name``).
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never asserts ``not (ADDON_DIR / "node_modules").exists()`` or
  ``not (ADDON_DIR / "dist").exists()``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import zlib
from collections import Counter
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import census as phone_census
from iron_jarvis.phone import presses as phone_presses
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from tests._fakes import phone_pc_only as PIN

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
DESKTOP_C20_TEST = DESKTOP_DIR / "__tests__" / "c20-desktop-security.test.js"
IRON_PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
IRON_PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"
CHROME_SCRUB_TS = ADDON_DIR / "src" / "content" / "scrub.ts"

BASE_V1826_0_COMMIT = "3d94b2a04bece1aee7203fda1fb120503437dbb5"
TRACK_20D_COMMIT = "de092206c912c656fe4d4e1c7e39c6ae2e75215a"

INSTALL_TOKEN = "c20-wire-integration-install-token-0001"

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _tiny_png_bytes() -> bytes:
    """Build a valid 1x1 RGBA PNG without external fixtures."""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00\xff")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _is_link_or_junction(path: Path) -> bool:
    if os.path.islink(path):
        return True
    isj = getattr(os.path, "isjunction", None)
    if callable(isj):
        try:
            return bool(isj(path))
        except OSError:
            return False
    return False


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create an NTFS directory junction on Windows (non-admin) or POSIX symlink."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0 and link_path.exists()
    try:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, check=False)
    else:
        try:
            link_path.unlink(missing_ok=True)
        except OSError:
            pass


# =========================================================================== #
# 1. Local-only + Phone Isolation + Secrets/Redaction Seam (20A + 20B + 20C)
# =========================================================================== #


def test_c20_wire_local_only_phone_isolation_and_secrets_redaction_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.agents import remote as remote_mod
    from iron_jarvis.agents.threads import AgentThreadRecord
    from iron_jarvis.comm.base import _scrub_post_detail
    from iron_jarvis.connectors import catalog as conn_catalog
    from iron_jarvis.connectors import service as conn_service
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.daemon.routes import agents_files, agents_remote, mcp_sign_in
    from iron_jarvis.detections import redact as det_redact
    from iron_jarvis.fleet import pulls as fleet_pulls
    from iron_jarvis.mcp import sign_in as mcp_sign_in_core
    from iron_jarvis.memory.fabric import MemoryFabric
    from iron_jarvis.providers import egress
    from iron_jarvis.search.models import SearchHit
    from iron_jarvis.settings import schema as settings_schema
    from iron_jarvis.settings.writer import PHONE_PC_ONLY_KEYS, phone_setting_refusal
    from iron_jarvis.skills import github_import as gh_import

    # --- 1A. agents_files Pixio avatar Local-only + junction escape (20A) ---
    av_home = tmp_path / "av_home"
    av_home.mkdir()
    av_outside = tmp_path / "av_outside"
    av_outside.mkdir()
    outside_png = av_outside / "alice.png"
    outside_png.write_bytes(_tiny_png_bytes())

    gen_calls: list[tuple[str, str]] = []
    av_cfg = SimpleNamespace(home=av_home, local_only=True)
    av_d = SimpleNamespace(
        platform=SimpleNamespace(
            config=av_cfg,
            secrets=SimpleNamespace(get=lambda _k: "wire-placeholder-img-key"),
            agents_registry=SimpleNamespace(get=lambda _n: SimpleNamespace(description="ClientTaxMatter")),
        )
    )
    app_av = FastAPI()
    agents_files.register(app_av, av_d)
    av_link = av_home / "avatars"
    try:
        with monkeypatch.context() as mc:
            mc.setattr(
                agents_files,
                "_agents_mod",
                lambda: SimpleNamespace(
                    _generate_avatar_bytes=lambda k, p: (gen_calls.append((k, p)), _tiny_png_bytes())[1]
                ),
            )
            with TestClient(app_av) as client:
                r_av1 = client.post("/agents/bob/avatar", json={"generate": True})
                assert r_av1.status_code == 409, r_av1.text
                assert gen_calls == []

                av_cfg.local_only = False
                with egress.local_only_scope(True):
                    r_av2 = client.post("/agents/bob/avatar", json={"generate": True})
                assert r_av2.status_code == 409, r_av2.text
                assert gen_calls == []

                assert _make_dir_link(av_link, av_outside)
                assert client.get("/agents/alice/avatar").status_code == 400
                assert client.delete("/agents/alice/avatar").status_code == 400
                assert (
                    client.post(
                        "/agents/alice/avatar",
                        json={"image_b64": base64.b64encode(_tiny_png_bytes()).decode("ascii")},
                    ).status_code
                    == 400
                )
                assert outside_png.is_file()
    finally:
        _remove_dir_link(av_link)

    # --- 1B. agents_remote base_url validation + /test Local-only (20A) ---
    eng_rem = make_engine(tmp_path / "wire_remote.db")
    init_db(eng_rem)
    tested_urls: list[str] = []
    secret_reads: list[str] = []

    async def _spy_remote_test(self: Any, rec: Any, _secret_lookup: Any) -> dict[str, Any]:
        tested_urls.append(str(rec.base_url))
        return {"ok": True, "detail": "ok"}

    rem_cfg = SimpleNamespace(home=tmp_path, local_only=True)
    rem_d = SimpleNamespace(
        platform=SimpleNamespace(
            engine=eng_rem,
            config=rem_cfg,
            secrets=SimpleNamespace(
                get=lambda k: (secret_reads.append(k), None)[1],
                set=lambda *_a, **_kw: None,
                delete=lambda *_a, **_kw: None,
            ),
        )
    )
    app_rem = FastAPI()
    agents_remote.register(app_rem, rem_d)
    try:
        with monkeypatch.context() as mc:
            mc.setattr(remote_mod.RemoteAgentRegistry, "test", _spy_remote_test)
            with TestClient(app_rem) as client:
                for bad_u in (
                    "file:///etc/passwd",
                    "ftp://peer.example/a2a",
                    r"https://evil.example\@allowed.example/a2a",
                    "https://a@b@peer.example/a2a",
                ):
                    rb = client.post(
                        "/agents/remote",
                        json={"name": "badpeer", "kind": "http-task", "base_url": bad_u},
                    )
                    assert rb.status_code == 400, (bad_u, rb.status_code, rb.text)

                assert (
                    client.post(
                        "/agents/remote",
                        json={"name": "pubpeer", "kind": "http-task", "base_url": "https://peer.example/a2a"},
                    ).status_code
                    == 200
                )
                assert (
                    client.post(
                        "/agents/remote",
                        json={"name": "locpeer", "kind": "http-task", "base_url": "http://127.0.0.1:9001/a2a"},
                    ).status_code
                    == 200
                )

                assert client.post("/agents/remote/pubpeer/test").status_code == 409
                assert tested_urls == [] and secret_reads == []

                rem_cfg.local_only = False
                with egress.local_only_scope(True):
                    assert client.post("/agents/remote/pubpeer/test").status_code == 409
                assert tested_urls == []

                rem_cfg.local_only = True
                assert client.post("/agents/remote/locpeer/test").status_code == 200
                assert tested_urls == ["http://127.0.0.1:9001/a2a"]
    finally:
        eng_rem.dispose()

    # --- 1C. skills/github_import Local-only refusal (20A) ---
    gh_calls: list[str] = []
    with monkeypatch.context() as mc:
        mc.setattr(gh_import, "HTTP_GET", lambda url, accept="", **_kw: (gh_calls.append(url), (200, b"{}"))[1])
        commit_sha = "b" * 40
        with egress.local_only_scope(True):
            with pytest.raises(gh_import.ImportRefused, match="Local only"):
                gh_import.preview("https://github.com/octocat/demo", tmp_path)
            with pytest.raises(gh_import.ImportRefused, match="Local only"):
                gh_import.load("https://github.com/octocat/demo", commit_sha, ["demo/SKILL.md"], tmp_path, confirm=True)
        with pytest.raises(gh_import.ImportRefused, match="Local only"):
            gh_import.preview("https://github.com/octocat/demo", tmp_path, local_only=True)
        with pytest.raises(gh_import.ImportRefused, match="Local only"):
            gh_import.load(
                "https://github.com/octocat/demo",
                commit_sha,
                ["demo/SKILL.md"],
                tmp_path,
                confirm=True,
                local_only=True,
            )
    assert gh_calls == []

    # --- 1D. mcp/sign_in route + core Local-only refusal (20A) ---
    mcp_sign_in_core._reset_for_tests()
    mcp_fetches: list[tuple[str, str]] = []
    remote_row = {"name": "notion", "transport": "http", "url": "https://mcp.notion.com/mcp", "enabled": True}

    class _FakeVault:
        def __init__(self) -> None:
            self._s: dict[str, dict[str, Any]] = {}

        def get_oauth(self, k: str) -> dict[str, Any] | None:
            return self._s.get(k)

        def set_oauth(self, k: str, v: dict[str, Any], description: str = "") -> None:
            self._s[k] = dict(v)

        def delete(self, k: str) -> bool:
            return self._s.pop(k, None) is not None

    vault_mcp = _FakeVault()
    mcp_d = SimpleNamespace(
        platform=SimpleNamespace(
            config=SimpleNamespace(mcp_servers=[remote_row], local_only=True),
            secrets=vault_mcp,
        )
    )
    try:
        with monkeypatch.context() as mc:
            mc.setattr(
                mcp_sign_in_core,
                "_fetch",
                lambda m, u, **_kw: (mcp_fetches.append((m, u)), (404, {}))[1],
            )
            with pytest.raises(HTTPException) as exc_start:
                mcp_sign_in.start(mcp_d, "notion", 8787)
            assert exc_start.value.status_code == 409

            with pytest.raises(mcp_sign_in_core.SignInError) as exc_fin:
                mcp_sign_in.finish(mcp_d, "notion", code="abc", state="st-wire")
            assert exc_fin.value.status == 409

            with egress.local_only_scope(True):
                with pytest.raises(mcp_sign_in_core.SignInError) as e_beg:
                    mcp_sign_in_core.begin(vault_mcp, remote_row, port=8787)
                assert e_beg.value.status == 409
                with pytest.raises(mcp_sign_in_core.SignInError) as e_dis:
                    mcp_sign_in_core.discover("https://mcp.notion.com/mcp")
                assert e_dis.value.status == 409
                vault_mcp.set_oauth(
                    mcp_sign_in_core.client_name("notion"),
                    {
                        "client_id": "cid",
                        "token_endpoint": "https://auth.notion.com/token",
                        "server_url": "https://mcp.notion.com/mcp",
                        "resource": "https://mcp.notion.com/mcp",
                    },
                )
                with mcp_sign_in_core._LOCK:
                    mcp_sign_in_core._PENDING["st-wire-2"] = {
                        "name": "notion",
                        "verifier": "v",
                        "redirect": "http://127.0.0.1:8787/oauth/mcp-notion/callback",
                        "company": "Notion",
                        "at": mcp_sign_in_core._clock(),
                    }
                with pytest.raises(mcp_sign_in_core.SignInError) as e_cmp:
                    mcp_sign_in_core.complete(vault_mcp, "notion", state="st-wire-2", code="abc")
                assert e_cmp.value.status == 409
                with pytest.raises(mcp_sign_in_core.SignInNeeded):
                    mcp_sign_in_core._renew(
                        vault_mcp,
                        "notion",
                        {"access_token": "old", "refresh_token": "ref", "expires_at": 0.0},
                        "extension 'notion'",
                    )
        assert mcp_fetches == []
    finally:
        mcp_sign_in_core._reset_for_tests()

    # --- 1E. connectors/service Local-only refusal (20A) ---
    probed_mcp: list[str] = []
    tested_provs: list[str] = []
    oauth_starts: list[str] = []
    saved_keys: list[tuple[str, str]] = []
    remote_mcp = {"name": "remote_ext", "transport": "http", "url": "https://mcp.remote.example/mcp"}
    local_mcp = {"name": "local_ext", "transport": "http", "url": "http://127.0.0.1:9123/mcp"}
    conn_plat = SimpleNamespace(
        config=SimpleNamespace(home=tmp_path, local_only=True, mcp_servers=[remote_mcp, local_mcp]),
        secrets=SimpleNamespace(get=lambda _k: None),
        connections=SimpleNamespace(
            test=lambda p: (tested_provs.append(p), {"ok": True, "detail": "ok"})[1],
            set_api_key=lambda p, v: saved_keys.append((p, v)),
            start_oauth=lambda p: (oauth_starts.append(p), {"url": "https://oauth.example"})[1],
        ),
        ltm=SimpleNamespace(get=lambda _k: None),
        engine=None,
    )
    with monkeypatch.context() as mc:
        mc.setattr(
            conn_service,
            "mcp_tools",
            lambda cfgs, **_kw: [
                (probed_mcp.append(str(c.get("url") or "")), SimpleNamespace(name="mcp__ext__ping"))[1]
                for c in cfgs
            ],
        )
        mc.setattr(conn_service, "note_key_check", lambda *_a, **_kw: None)

        r_rmcp = conn_service.test(conn_plat, "remote_ext")
        assert r_rmcp["ok"] is False and "Local only" in (r_rmcp.get("error") or "")
        taxdome = conn_catalog.get_connector("taxdome")
        assert taxdome is not None
        assert conn_service.test(conn_plat, "taxdome")["ok"] is False
        r_save = conn_service._connect_api_key(conn_plat, taxdome, {"key": "wire-placeholder-key"})
        assert r_save["ok"] is True and r_save["test"]["ok"] is False and "Local only" in r_save["test"]["detail"]
        assert len(saved_keys) == 1
        gdrive = conn_catalog.get_connector("google_drive")
        assert gdrive is not None
        with pytest.raises(ValueError, match="Local only"):
            conn_service._connect_oauth(conn_plat, gdrive)
        assert probed_mcp == [] and tested_provs == [] and oauth_starts == []

        conn_plat.config.local_only = False
        with egress.local_only_scope(True):
            assert conn_service.test(conn_plat, "remote_ext")["ok"] is False
            assert conn_service.test(conn_plat, "taxdome")["ok"] is False
        assert probed_mcp == [] and tested_provs == []

        conn_plat.config.local_only = True
        assert conn_service.test(conn_plat, "local_ext")["ok"] is True
        assert probed_mcp == ["http://127.0.0.1:9123/mcp"]

    # --- 1F. MemoryFabric._chats() kind="comm" / "chat" / bound "round" cloud isolation (20B) ---
    eng_mem = make_engine(tmp_path / "wire_mem.db")
    init_db(eng_mem)
    try:
        with session_scope(eng_mem) as db:
            db.add(ChatThreadRecord(id="comm-priv-w", title="Phone Secret", setup_json='{"local_only": true}'))
            db.add(ChatThreadRecord(id="desk-priv-w", title="Desk Secret", setup_json='{"local_only": true}'))
            db.add(ChatThreadRecord(id="comm-pub-w", title="Phone Public", setup_json="{}"))
            db.add(AgentThreadRecord(id="round-priv-w", title="Priv Panel", chat_thread_id="comm-priv-w"))
            db.add(AgentThreadRecord(id="round-pub-w", title="Pub Panel", chat_thread_id="comm-pub-w"))
            db.commit()

        hits = [
            SearchHit(kind="comm", ref="comm:comm-priv-w#1", thread_id="comm-priv-w", title="Phone", snippet="SECRET comm wire20", score=10.0),
            SearchHit(kind="chat", ref="chat:desk-priv-w#1", thread_id="desk-priv-w", title="Desk", snippet="SECRET desk wire20", score=9.0),
            SearchHit(kind="round", ref="round:round-priv-w#1", thread_id="round-priv-w", title="Panel", snippet="SECRET round wire20", score=8.5),
            SearchHit(kind="comm", ref="comm:comm-pub-w#1", thread_id="comm-pub-w", title="PhonePub", snippet="PUBLIC comm wire20", score=8.0),
            SearchHit(kind="round", ref="round:round-pub-w#1", thread_id="round-pub-w", title="PubPanel", snippet="PUBLIC round wire20", score=7.0),
        ]

        class _StubIdx:
            mode = "fts"

            def search(self, _q: str, **_kw: Any) -> list[SearchHit]:
                return list(hits)

        fabric = MemoryFabric(engine=eng_mem)
        fabric._search = _StubIdx()

        with egress.local_only_scope(False):
            refs_cloud = [h.ref for h in fabric._chats("wire20", k=10)]
        assert "comm:comm-priv-w#1" not in refs_cloud
        assert "chat:desk-priv-w#1" not in refs_cloud
        assert "round:round-priv-w#1" not in refs_cloud
        assert "comm:comm-pub-w#1" in refs_cloud and "round:round-pub-w#1" in refs_cloud

        with egress.local_only_scope(True):
            refs_local = [h.ref for h in fabric._chats("wire20", k=10)]
        assert {"comm:comm-priv-w#1", "chat:desk-priv-w#1", "round:round-priv-w#1"}.issubset(set(refs_local))

        with monkeypatch.context() as mc:
            mc.setattr(egress, "local_only_thread_ids", lambda _e: None)
            with egress.local_only_scope(False):
                assert fabric._chats("wire20", k=10) == []
    finally:
        eng_mem.dispose()

    # --- 1G. Phone Isolation: 6-route & 9-key settings lockstep + live PhoneDoor 403 (20C) ---
    c20_routes = [
        ("GET", "/build/sessions/{thread_id}/browser", "/api/build/sessions/th1/browser", None, "programs"),
        ("GET", "/build/sessions/{thread_id}/browser/shot", "/api/build/sessions/th1/browser/shot", None, "programs"),
        ("POST", "/mcp/servers/{name}/reload", "/api/mcp/servers/demo/reload", {}, "apps"),
        ("POST", "/mcp/servers/{name}/test", "/api/mcp/servers/demo/test", {}, "apps"),
        ("POST", "/mcp/import/preview", "/api/mcp/import/preview", {}, "apps"),
        ("POST", "/problem-reports/{fp}/send", "/api/problem-reports/fp1/send", {}, "programs"),
    ]
    assert len(c20_routes) == 6
    for method, tpl, _api, _body, want_cls in c20_routes:
        assert (method, tpl) not in phone_census.ALLOWED, (method, tpl)
        ref = phone_allowed.refusal_for(method, tpl)
        assert ref is not None and ref.key == want_cls, (method, tpl, ref)
        assert "on your PC" in ref.words
        assert "brain" not in ref.words.lower()
        assert " \u2014 " not in ref.words and " \u2013 " not in ref.words
        assert PIN.PC_ONLY_ROUTES.get((method, tpl)) == want_cls
    for fresh_rt in phone_presses.FRESH_ROUTES:
        assert fresh_rt in phone_census.ALLOWED and phone_allowed.refusal_for(*fresh_rt) is None

    c20_settings_9: list[tuple[str, Any]] = [
        ("other_tools_in_memory", "all"),
        ("work_recaps_coding_tools", True),
        ("local_quality_bar", 1.0),
        ("local_quality_min_samples", 50),
        ("calendar_tick_seconds", 60),
        ("fleet_sampling_enabled", False),
        ("fleet_sampling_seconds", 30),
        ("code_editor", "vscode"),
        ("ocr_enabled", False),
    ]
    assert len(c20_settings_9) == 9

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app_ph = create_app(str(tmp_path / "wire_phone_app"))
    plat_ph = app_ph.state.platform
    try:
        with TestClient(app_ph) as client:
            with as_phone("phone_wire_c20", "Pocket C20", True):
                for key, val in c20_settings_9:
                    assert key in PHONE_PC_ONLY_KEYS, key
                    defn = settings_schema.get(key)
                    assert defn.destination == "", key
                    ref_s = phone_setting_refusal(key, defn, val, plat_ph.config)
                    assert ref_s is not None and "on your PC" in ref_s, (key, ref_s)
                    r_set = client.put("/settings/values", headers=_pc_headers(), json={"values": {key: val}})
                    assert r_set.status_code == 400, (key, r_set.status_code, r_set.text)
            assert (
                client.put("/settings/values", headers=_pc_headers(), json={"values": {"ocr_enabled": False}}).status_code
                == 200
            )

        door = PhoneDoor(plat_ph, app_ph)
        plat_ph.phone_door = door

        async def _drive_phone_door() -> None:
            transport = httpx.ASGITransport(app=door, client=("100.64.0.20", 51240))
            origin = "http://100.100.1.20:8789"
            hdrs = {"Origin": origin}
            async with aclosing(
                httpx.AsyncClient(transport=transport, base_url=origin, follow_redirects=False)
            ) as ph:
                code, _ = door.codes.make()
                pair = await ph.post("/pair", data={"code": code, "name": "C20WirePhone"}, headers=hdrs)
                assert pair.status_code == 303
                for method, _tpl, api_path, body, _cls in c20_routes:
                    r = await ph.request(method, api_path, headers=hdrs, json=body)
                    assert r.status_code == 403 and r.json()["code"] == phone_allowed.CODE, (method, api_path, r.status_code)

        asyncio.run(_drive_phone_door())
    finally:
        plat_ph.engine.dispose()

    # --- 1H. Secrets & Redaction: detections/redact + comm/base + fleet/pulls (20B) ---
    assert len(det_redact._RULES) == 15
    step_detail_src = _read_lf(DASHBOARD_DIR / "lib" / "stepDetail.ts")
    assert "PRIVATE KEY-----" in step_detail_src

    xapp_tok = "xapp" + "-1-A012345" + "-WireSynth987654321"
    ntn_tok = "ntn" + "_WireSynth" + "Token0123456789"
    url_tok = "cacheWire" + "Synth998877"

    m_xapp = det_redact.mask(f"socket {xapp_tok} ok")
    assert m_xapp == "socket xapp-*** ok" and det_redact.mask(m_xapp) == m_xapp
    m_ntn = det_redact.mask(f"notion {ntn_tok} ok")
    assert m_ntn == "notion ntn_*** ok" and det_redact.mask(m_ntn) == m_ntn

    for scheme in ("redis", "rediss", "amqp", "amqps", "mongodb", "mongodb+srv", "ftp", "ftps", "sftp", "ws", "wss"):
        raw_u = f"{scheme}://{url_tok}@svc.internal:6379/0"
        masked_u = det_redact.mask(raw_u)
        assert masked_u == f"{scheme}://***@svc.internal:6379/0", (scheme, masked_u)
        assert url_tok not in masked_u and det_redact.mask(masked_u) == masked_u

    assert det_redact.mask("postgres://alice@localhost/app") == "postgres://alice@localhost/app"
    assert (
        det_redact.mask("postgres://alice@corp.test:p@ss@word@db.internal:5432/app")
        == "postgres://alice@corp.test:***@db.internal:5432/app"
    )
    assert det_redact.mask("the xapp- prefix and ntn_ prefix") == "the xapp- prefix and ntn_ prefix"

    hook_tok = "hookUser" + "WireSecret4455"
    hook_url = f"https://{hook_tok}@hooks.example.com/notify"
    scrubbed_comm = _scrub_post_detail(f"ConnectError to {hook_url} (user {hook_tok})", url=hook_url)
    assert hook_tok not in scrubbed_comm and "***" in scrubbed_comm

    pull_tok = "PullAuth" + "WireSecret7766"
    pull_req = httpx.Request("POST", "http://127.0.0.1:11434/api/pull", headers={"Authorization": f"Bearer {pull_tok}"})
    pull_resp = httpx.Response(401, request=pull_req, json={"error": f"denied for {pull_tok}"})
    cleaned_pull = fleet_pulls.server_words(f"denied for {pull_tok}", resp=pull_resp)
    assert pull_tok not in cleaned_pull and "[key hidden]" in cleaned_pull

    live = fleet_pulls._Live("dl-wire", "node-wire", None)
    for idx in range(fleet_pulls._MAX_PULL_LAYERS + 200):
        live.record_layer(f"sha256:{idx:064x}", 100, 40)
    assert len(live.layers) == fleet_pulls._MAX_PULL_LAYERS
    assert live.total == fleet_pulls._MAX_PULL_LAYERS * 100
    assert live.done == fleet_pulls._MAX_PULL_LAYERS * 40


# =========================================================================== #
# 2. Cross-layer SSRF / Loopback / Path / Client Wall Seam (20A + 20B + 20C)
# =========================================================================== #


def test_c20_wire_ssrf_loopback_path_and_client_wall_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis import maintenance as M
    from iron_jarvis.browser import protocol as BP
    from iron_jarvis.core import fs_policy
    from iron_jarvis.documents import data_sandbox
    from iron_jarvis.kits import reach
    from iron_jarvis.sandbox import room
    from iron_jarvis.webhooks.validate import assert_safe_webhook_url
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall
    from tests.test_clients_wall_v1499 import make_map

    # --- 2A. kits/reach.py backslash / tab / CRLF authority smuggling (20A) ---
    r_home = tmp_path / "reach_home"
    r_bound = tmp_path / "reach_bound"
    r_home.mkdir()
    r_bound.mkdir()
    reach.set_reach(r_home, "kit", "k-wire", "may_reach", hosts=["allowed.example"], folder=str(r_bound), approved=True)
    reach.set_reach(r_home, "extension", "ext-wire", "may_reach", hosts=["allowed.example"], folder=str(r_bound), approved=True)
    fake_ext_tool = SimpleNamespace(server_name="ext-wire", remote_http=False)

    for smuggled in (
        r"https://evil.example\@allowed.example/pwn",
        r"http://169.254.169.254\@allowed.example/latest/meta-data/",
        "https://a@b@allowed.example/pwn",
        "https://evil.example\x00@allowed.example/pwn",
        "https://allowed.example\t@evil.example/pwn",
        "https://allowed.example\t.evil.example/pwn",
        "https://\t169.254.169.254/latest/meta-data/",
        "ht\ttps://evil.example/pwn",
        "https://allowed.example\n@evil.example/pwn",
        "See https://allowed.example\t@evil.example/pwn in prose",
    ):
        assert reach._INVALID_URL_HOST in reach._extract_hosts({"url": smuggled}), smuggled
        ref_scr, _ = reach.check_screen_reach(r_home, "k-wire", "web_fetch", {"url": smuggled})
        assert ref_scr is not None, smuggled
        assert reach.check_tool_reach(r_home, "mcp__ext-wire__fetch", fake_ext_tool, {"url": smuggled}) is not None, smuggled

    assert reach._extract_hosts({"text": "https://allowed.example\nhttps://allowed.example/2"}) == [
        "allowed.example",
        "allowed.example",
    ]
    assert reach.check_screen_reach(r_home, "k-wire", "web_fetch", {"url": "https://allowed.example/ok"})[0] is None
    assert reach.check_tool_reach(r_home, "mcp__ext-wire__fetch", fake_ext_tool, {"url": "https://allowed.example/ok"}) is None

    # --- 2B. webhooks/validate.py RFC 8215 NAT64 64:ff9b:1::/48 + zero getaddrinfo on 127.0.0.1 (20B) ---
    for blocked_wh in (
        "http://[64:ff9b::169.254.169.254]/latest/meta-data/",
        "http://[64:ff9b:1::169.254.169.254]/latest/meta-data/",
        "http://[64:ff9b:1::100.100.100.200]/latest/meta-data/",
        "http://[64:ff9b:1::10.0.0.1]/hook",
        "http://240.0.0.1/reserved",
    ):
        with pytest.raises(ValueError, match="non-public"):
            assert_safe_webhook_url(blocked_wh, allow_internal=True)
        with pytest.raises(ValueError, match="non-public"):
            assert_safe_webhook_url(blocked_wh, allow_internal=False)

    def _rebind_nat64(_h: Any, port: Any, *_a: Any, **_kw: Any) -> list[Any]:
        return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("64:ff9b:1::169.254.169.254", port or 80, 0, 0))]

    with monkeypatch.context() as mc:
        mc.setattr(socket, "getaddrinfo", _rebind_nat64)
        with pytest.raises(ValueError, match="non-public"):
            assert_safe_webhook_url("http://rebind.example/hook", allow_internal=True)

    gai_calls: list[Any] = []

    def _boom_gai(*a: Any, **kw: Any) -> list[Any]:
        gai_calls.append((a, kw))
        raise AssertionError("socket.getaddrinfo must not run for literal 127.0.0.1 under allow_internal=True")

    with monkeypatch.context() as mc:
        mc.setattr(socket, "getaddrinfo", _boom_gai)
        for ok_wh in ("http://127.0.0.1/", "http://10.0.0.5/hook", "http://[fd12::1]/hook"):
            assert_safe_webhook_url(ok_wh, allow_internal=True)
    assert gai_calls == []

    # --- 2C. browser/protocol.py & core/fs_policy.py SIIT/NAT64/zone-ID loopback parity (20C) ---
    ports = {8787, 8788, 8789}
    shared_loopback_hosts = (
        "::127.0.0.1",
        "::ffff:0:127.0.0.1",
        "::ffff:0:0.0.0.0",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::127.0.0.1",
        "64:ff9b:1:abcd::127.0.0.1",
        "::1%25lo",
        "::1%lo",
        "::ffff:0:127.0.0.1%25eth0",
    )
    for host in shared_loopback_hosts:
        assert BP._loopback_host(host) is True, host
        assert fs_policy._is_loopback_or_unspecified_host(host) is True, host
        url = f"http://[{host}]:8787/settings"
        assert BP.own_app_page(url, ports) is True, url
        assert BP.local_page_kind(url) == "loopback", url

    assert BP.own_app_page("view-source:http://[::1%25lo]:8787/settings", ports) is True
    assert BP.local_page_kind("view-source:http://[::1%25lo]:8787/settings") == "loopback"

    for lit_host in (
        "0-0-0-0-0-0-7f00-0001.ipv6-literal.net",
        "0-0-0-0-ffff-0-7f00-0001.ipv6-literal.net",
        "64-ff9b--7f00-1.ipv6-literal.net",
        "64-ff9b-1--7f00-1.ipv6-literal.net",
    ):
        assert fs_policy._is_loopback_or_unspecified_host(lit_host) is True, lit_host
        if os.name == "nt":
            unc = f"\\\\{lit_host}\\C$\\Users\\test\\.ironjarvis\\secrets\\vault.db"
            assert fs_policy._share_kind(unc) == "this_pc", unc
            assert fs_policy.is_protected_path(unc) is True, unc

    for public_host in ("2001:db8::1", "64:ff9b::93.184.216.34", "::ffff:0:93.184.216.34"):
        assert BP._loopback_host(public_host) is False, public_host
        assert fs_policy._is_loopback_or_unspecified_host(public_host) is False, public_host
        pub_url = f"http://[{public_host}]:8787/settings"
        assert BP.own_app_page(pub_url, ports) is False, pub_url
        assert BP.local_page_kind(pub_url) == "", pub_url

    # --- 2D. sandbox/room.py UNC / raw-volume / drive-relative / clone separator (20A) ---
    realpath_targets: list[str] = []
    real_realpath = os.path.realpath
    fake_home = tmp_path / "room_home"
    fake_home.mkdir()
    with monkeypatch.context() as mc:
        mc.setattr(os.path, "realpath", lambda p, **kw: (realpath_targets.append(str(p)), real_realpath(p, **kw))[1])
        for bad_ws in (
            r"\\192.0.2.1\share\repo",
            r"\\?\UNC\192.0.2.1\share\repo",
            "//192.0.2.1/share/repo",
            r"\\.\pipe\evil",
            r"\\?\C:",
            r"\\.\C:",
            r"\??\C:",
            "C:",
            "C:relpath",
        ):
            with pytest.raises(room.RoomRefused):
                room.check_workspace(bad_ws, user_home=fake_home)
            if bad_ws not in ("C:", "C:relpath"):
                assert room.fenced_copy(bad_ws) is False
                assert room.in_sealed_copy(bad_ws) is False
        assert not any("192.0.2.1" in t or "pipe" in t for t in realpath_targets), realpath_targets

        if os.name == "nt":
            for win_blocked in (
                "\\\\?\\" + str(fake_home),
                r"\\?\C:\Windows",
                r"\\localhost\C$" + "\\",
            ):
                with pytest.raises(room.RoomRefused):
                    room.check_workspace(win_blocked, user_home=fake_home)

        seen_git: list[list[str]] = []
        mc.setattr(room, "_run_git", lambda args, cwd, *_a, **_kw: (seen_git.append(list(args)), SimpleNamespace(ok=True, err=""))[1])
        wt = tmp_path / "-dash-wt"
        wt.mkdir()
        rm = room.Room("t-wire", home=tmp_path / "rm_state", worktree=str(wt), branch="main", image="alpine:3.20", deps=[])
        rm._clone()
        assert "--" in seen_git[0] and seen_git[0][seen_git[0].index("--") + 1] == str(wt)

    # --- 2E. documents/data_sandbox.py Client Wall preflight via load_wall_map + junction (20B) ---
    beta_dir = tmp_path / "Clients" / "BetaCorp"
    beta_dir.mkdir(parents=True)
    ws_ds = tmp_path / "WorkPlain"
    (ws_ds / ".hidden" / "Clients" / "AcmeProv").mkdir(parents=True)
    (ws_ds / "dist" / "Clients" / "AcmeProv").mkdir(parents=True)
    (ws_ds / "d1" / "d2" / "d3" / "d4" / "d5" / "d6" / "Clients" / "AcmeProv").mkdir(parents=True)
    safe_sub = ws_ds / "notes"
    safe_sub.mkdir()
    ext_acme = tmp_path / "external" / "Clients" / "AcmeProv"
    ext_acme.mkdir(parents=True)
    ds_link = ws_ds / "safe_alias"

    cmap = make_map(confirmed=[("c_beta", "BetaCorp", [str(beta_dir)])])
    turn = wall.TurnWall(ok=True, owner="c_beta", folder_key=str(beta_dir), spans=False)
    try:
        with monkeypatch.context() as mc:
            mc.setattr(client_store, "load_wall_map", lambda _eng: cmap)
            mc.setattr(wall, "current", lambda: turn)

            ok1, extra_deny, err1, _t1, _c1 = data_sandbox._sandbox_wall_preflight(ws_ds, ws_ds.resolve(), engine=None)
            assert ok1 is True, err1
            deny_norm = {os.path.normcase(os.path.abspath(d)) for d in extra_deny}
            assert os.path.normcase(str((ws_ds / ".hidden").resolve())) in deny_norm
            assert os.path.normcase(str((ws_ds / "dist").resolve())) in deny_norm
            assert os.path.normcase(str((ws_ds / "d1" / "d2" / "d3" / "d4" / "d5" / "d6").resolve())) in deny_norm
            assert os.path.normcase(str(safe_sub.resolve())) not in deny_norm

            assert _make_dir_link(ds_link, ext_acme)
            assert _is_link_or_junction(ds_link) is True
            ok2, _deny2, err2, _t2, _c2 = data_sandbox._sandbox_wall_preflight(ws_ds, ws_ds.resolve(), engine=None)
            assert ok2 is False and "linked client folder" in err2.lower()
    finally:
        _remove_dir_link(ds_link)

    # --- 2F. maintenance.py _walk_dir / _walk_rest / mirror_status junction + UNC parity (20C) ---
    m_home = tmp_path / "maint_wire"
    backups_dir = m_home / M.BACKUP_DIRNAME
    backups_dir.mkdir(parents=True)
    (backups_dir / "real.tar.gz").write_bytes(b"B" * 128)
    (m_home / "misc").mkdir()
    (m_home / "misc" / "note.txt").write_bytes(b"N" * 64)
    m_outside = tmp_path / "maint_outside"
    m_outside.mkdir()
    (m_outside / "huge.bin").write_bytes(b"X" * 4096)
    esc_bak = backups_dir / "esc_bak"
    esc_rest = m_home / "esc_rest"
    esc_mir = tmp_path / "esc_mir"
    good_mir = tmp_path / "good_mir"
    good_mir.mkdir()

    linked_bak = _make_dir_link(esc_bak, m_outside)
    linked_rest = _make_dir_link(esc_rest, m_outside)
    linked_mir = _make_dir_link(esc_mir, m_outside)
    try:
        assert M._walk_dir(backups_dir)[:2] == (1, 128)
        if linked_bak:
            assert _is_link_or_junction(esc_bak) is True
            assert M._walk_dir(esc_bak) == (0, 0, 0.0)
        skip_dirs = {d for _, d in M._REPORT_DIRS}
        assert M._walk_rest(m_home, skip_dirs)[:2] == (1, 64)
        if linked_mir:
            st_junc = M.mirror_status(m_home, SimpleNamespace(backup_mirror_dir=str(esc_mir), backup_mirror_media=True))
            assert st_junc["configured"] is True and st_junc["missing"] is True
        st_ok = M.mirror_status(m_home, SimpleNamespace(backup_mirror_dir=str(good_mir), backup_mirror_media=True))
        assert st_ok["missing"] is False

        probed_unc: list[str] = []
        real_isdir = Path.is_dir
        with monkeypatch.context() as mc:
            mc.setattr(Path, "is_dir", lambda self: (probed_unc.append(str(self)), real_isdir(self))[1])
            st_unc = M.mirror_status(
                m_home, SimpleNamespace(backup_mirror_dir=r"\\192.0.2.99\share", backup_mirror_media=False)
            )
            assert st_unc["missing"] is False
        assert [p for p in probed_unc if "192.0.2.99" in p] == []
    finally:
        if linked_bak:
            _remove_dir_link(esc_bak)
        if linked_rest:
            _remove_dir_link(esc_rest)
        if linked_mir:
            _remove_dir_link(esc_mir)


# =========================================================================== #
# 3. Desktop / Iron-Proxy / Extension / Dashboard Static Contract (20A+C+D)
# =========================================================================== #


def test_c20_wire_desktop_iron_proxy_extension_and_dashboard_contract_seam() -> None:
    # --- 3A. desktop/vendor/iron-proxy/iron-proxy.mjs pure LF + SOURCE.txt + POST /iron/adopt (20C) ---
    raw_proxy = IRON_PROXY_MJS.read_bytes()
    assert b"\r" not in raw_proxy, "iron-proxy.mjs must remain pure LF (0 CR bytes)"
    actual_sha = hashlib.sha256(raw_proxy).hexdigest()
    source_txt = _read_lf(IRON_PROXY_SOURCE)
    m_sha = re.search(r"^sha256:\s*([0-9a-f]{64})\s*$", source_txt, re.MULTILINE)
    assert m_sha is not None and actual_sha == m_sha.group(1), (actual_sha, m_sha)
    assert b'if (sub === "adopt" && method === "POST")' in raw_proxy, "POST /iron/adopt must remain preserved"
    assert b"function isSafePathDirC20(" in raw_proxy
    assert b"validateApiKeyBaseUrlC18(" in raw_proxy

    node = shutil.which("node")
    if node:
        cp_desk = subprocess.run(
            [node, "--test", str(DESKTOP_C20_TEST)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
        assert cp_desk.returncode == 0, f"{cp_desk.stdout}\n{cp_desk.stderr}"

    # --- 3B. extensions/chrome/src/content/scrub.ts isField / isEditableHost / isEditableField (20A) ---
    scrub_src = _read_lf(CHROME_SCRUB_TS)
    for marker in (
        "export function isField(",
        "export function isEditableHost(",
        "export function isEditableField(",
        "const FIELD_CHILD_TAGS",
        'if (tag === "SELECT" || FIELD_CHILD_TAGS.has(tag))',
        'if (tag !== "INPUT" && (isEditableHost(el) || isEditableField(el)))',
    ):
        assert marker in scrub_src, f"missing marker {marker!r} in scrub.ts"

    if node:
        node_probe = r"""
const fs = require("fs");
let src = fs.readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
src = src.replace(/import\s*\{[^}]*\}\s*from\s*"[^"]+";?/g,
  'const PASSWORD_AUTOCOMPLETE = ["current-password","new-password"];' +
  'const PAYMENT_AUTOCOMPLETE = ["cc-number"];' +
  'const SENSITIVE_AUTOCOMPLETE = ["current-password","new-password","cc-number"];');
src = src.replace(/export\s+interface\s+FieldFacts\s*\{[\s\S]*?\n\}/g, "");
src = src.replace(/export\s+/g, "");
src = src.replace(/new\s+Set<string>/g, "new Set");
src = src.replace(/:\s*ReadonlySet<string>/g, "");
src = src.replace(/:\s*FieldFacts\s*\|\s*null/g, "");
src = src.replace(/:\s*Element\s*\|\s*null/g, "");
src = src.replace(/:\s*Element\b/g, "");
src = src.replace(/:\s*string\[\]/g, "");
src = src.replace(/:\s*(?:string|boolean)\b/g, "");
const api = new Function(src + "\nreturn { isField, isEditableHost, isEditableField, fieldType };")();
function el(tag, attrs = {}, parent = null) {
  return {
    tagName: tag.toUpperCase(),
    parentElement: parent,
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
  };
}
const editor = el("div", { contenteditable: "true" });
const draftP = el("p", {}, editor);
const ceFalse = el("div", { contenteditable: "false" }, editor);
const btnSpan = el("span", {}, ceFalse);
const sel = el("select", {});
const opt = el("option", {}, el("optgroup", {}, sel));
const plainP = el("p", {}, el("div", {}));
console.log(JSON.stringify({
  isFieldSel: api.isField(sel),
  isHostEd: api.isEditableHost(editor),
  draftP: api.isEditableField(draftP),
  btnSpan: api.isEditableField(btnSpan),
  opt: api.isEditableField(opt),
  plainP: api.isEditableField(plainP),
  optType: api.fieldType(opt),
  draftPType: api.fieldType(draftP),
}));
"""
        cp_scrub = subprocess.run(
            [node, "-e", node_probe, str(CHROME_SCRUB_TS)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert cp_scrub.returncode == 0, f"{cp_scrub.stdout}\n{cp_scrub.stderr}"
        parsed = json.loads(cp_scrub.stdout.strip())
        assert parsed == {
            "isFieldSel": True,
            "isHostEd": True,
            "draftP": True,
            "btnSpan": False,
            "opt": True,
            "plainP": False,
            "optType": "select",
            "draftPType": "contenteditable",
        }

    # --- 3C. Track 20D immutable-commit hygiene + markers + Chrome add-on git hygiene (20D) ---
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c20-dashboard-ux.test.tsx")
    for tag in (f"C20-D{n}" for n in range(1, 16)):
        assert tag in ux_test_src, f"missing {tag} in c20-dashboard-ux.test.tsx"

    for rel_comp, markers in (
        ("lib/buildSessions.ts", ("export function isPreviewAddress", "BLOCKED_LOOPBACK_PORTS", "LOOPBACK_PREVIEW_HOSTS")),
        ("components/harness/BrowserPreview.tsx", ("function normalizePreviewAddress", "isPreviewAddress")),
        ("components/Markdown.tsx", ("function safeMarkdownHref", "CONTROL_CHARS_RE", "export function isTrustedMediaUrl")),
        ("lib/mediaLightbox.ts", ("CONTROL_CHARS_RE", "export function isLocalMediaRef", "safeExternalUrl")),
        ("lib/directoryLinks.ts", ("CONTROL_CHARS_RE", "export function isDownloadAddress")),
        ("app/creative/page.tsx", ("function safeInstallHref",)),
        ("app/help/page.tsx", ("img: MarkdownMedia", "mediaUrlTransform", "safeExternalUrl")),
        ("components/buildCode/BuildCodeView.tsx", ("stoppingRef", "prevTeamSessionIdRef")),
        ("components/settings/BrainProfiles.tsx", ("deletingIdsRef",)),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing marker {marker!r} in {rel_comp}"

    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        has_base = subprocess.run(
            ["git", "cat-file", "-e", f"{BASE_V1826_0_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        has_20d = subprocess.run(
            ["git", "cat-file", "-e", f"{TRACK_20D_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        if has_base.returncode == 0 and has_20d.returncode == 0:
            diff_range = f"{BASE_V1826_0_COMMIT}..{TRACK_20D_COMMIT}"
            untouched_diff = subprocess.run(
                [
                    "git",
                    "diff",
                    "--name-only",
                    diff_range,
                    "--",
                    "dashboard/lib/api.ts",
                    "dashboard/lib/useChatStream.ts",
                    "dashboard/lib/stepDetail.ts",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            assert untouched_diff.returncode == 0
            assert untouched_diff.stdout.strip() == "", (
                f"Track 20D must not touch core transport/redaction files: {untouched_diff.stdout}"
            )

            dash_diff = subprocess.run(
                ["git", "diff", diff_range, "--", "dashboard/"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            assert dash_diff.returncode == 0
            cur_file = ""
            added_dashes: Counter[str] = Counter()
            removed_dashes: Counter[str] = Counter()
            for ln in dash_diff.stdout.replace("\r\n", "\n").splitlines():
                if ln.startswith("+++ b/"):
                    cur_file = ln[6:]
                elif ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")):
                    if "__tests__" in cur_file:
                        continue
                    code_part = re.sub(r"/\*[\s\S]*?\*/", "", ln[1:]).split("//", 1)[0]
                    if " \u2014 " in code_part or " \u2013 " in code_part:
                        if ln[0] == "+":
                            added_dashes[cur_file] += 1
                        else:
                            removed_dashes[cur_file] += 1
            net_dashes = dict(added_dashes - removed_dashes)
            assert net_dashes == {}, f"net user-visible spaced em/en dashes added in Track 20D: {net_dashes}"

        tracked = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert tracked.returncode == 0
        assert tracked.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be tracked: {tracked.stdout}"
        )

    root_gitignore = {ln.strip() for ln in _read_lf(REPO_ROOT / ".gitignore").splitlines()}
    addon_gitignore = {ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()}
    assert "extensions/chrome/node_modules/" in root_gitignore
    assert "node_modules/" in addon_gitignore
    assert "dist/" in addon_gitignore
