r"""Stage 2 cross-track wire integration tests (`feat/c18-v1825`, v1.824.0 -> v1.825.0).

Verifies live cross-track seams across all four merged Cycle 18 Stage 1 tracks
(Tracks 18A, 18B, 18C, 18D):

1. Local-only & Client Wall seam (Track 18A + 18B):
   - ``skills/{framework,offer,native}.py`` Local-only gating across default
     cloud egress, ``allowed_once``, ``unread=True``, outside-client turns, and
     legitimate Local-only turns.
   - ``memory/steward.py`` ``_window()`` / ``plan()`` pagination past contiguous
     Client Wall blocks, bounded cursor advance, and fail-closed behavior when
     Client Wall cannot be read.
   - ``memory/{meaning,meaning_history}.py`` ``_stays_local()``,
     ``boot_embedder()``, ``_resolve()``, ``discover()``, ``build_base()``,
     ``live()``, and ``reread_pass()`` blocking Ollama ``:cloud`` and LiteLLM
     cloud/unlisted aliases while keeping proven local upstreams working.
   - ``comm/{phone_send,media}.py`` Client Wall enforcement blocking cross-client
     files while allowing the active client's own files.
   - ``providers/opencode.py`` ``:cloud`` and malformed ``litellm_params``
     passthrough classification.
2. Unified SSRF / IMDS / Redaction / URL seam (Track 18A + 18B + 18C):
   - ``harness/pr_comments.py`` strict RFC host/scheme/owner/repo checks and
     ``_api()`` flag-injection refusal while allowing ``collaborators/.../permission``.
   - ``kits/door.py`` + ``harness/preview.py`` control-plane, IMDS, Docker,
     ``.local``, zoned IPv6, and empty-userinfo blocking.
   - ``fleet/anthropic_compat.py`` + ``daemon/routes/fleet.py`` +
     ``providers/adapters/grok_cli.py`` unified RFC 8215 NAT64 ``64:ff9b:1::/48``
     and IMDS blocking, DNS-rebind rejection, and legacy URL credential masking.
   - ``comm/slack_socket.py`` strict RFC Slack hostname checks, ``proxy=None``,
     and scrubbed ``on_tick`` exceptions.
   - ``ltm/onedrive.py`` control-char, whitespace, and traversal ID rejection.
   - ``connectors/service.py`` + ``daemon/routes/chat.py`` ``@``-in-password
     userinfo & query redaction across live ``/remember`` and ``/crystallize``.
   - ``providers/router.py`` + ``comm/compose.py`` secret and escaped-password
     masking with bounded payload sizes.
   - ``triggers/calendar.py`` cross-origin conditional header strip, same-origin
     conditional header preservation, and validated redirect handling.
3. Confinement / Junction / Phone / Desktop / Proxy seam (Track 18A + 18B + 18C):
   - ``sandbox/fence.py`` ``tmp_for``/``forget_tmp``/``fenced_env`` +
     ``sandbox/room_bwrap.py`` allowlist, ``_venv_base``, and ``_make_place``.
   - ``skills/tryout.py`` ``base=None`` fail-closed confinement + ``sweep()``
     junction safety.
   - ``kits/{reach,script_tools}.py`` tuple walking, non-HTTP URI schemes, and
     malformed IPv6 fail-closed handling.
   - ``core/auto_approve.py`` ``workspace=None`` explicit-extension runner
     refusal + mixed-slash UNC/NT device path detection on both POSIX and Windows.
   - ``phone/{allowed,census}.py`` + ``tests/_fakes/phone_pc_only.py`` 17-route
     lockstep + live ``PhoneDoor`` 403s + defense-in-depth ``from_phone()`` 403s
     + ``GET /diagnostics`` ``"error: database unavailable"``.
   - ``browser/recording.py`` nested-junction refusal + sensitive ``type="text"``
     detection and plaintext refusal.
   - ``documents/excel_recalc.py`` streaming forged-header ZIP-bomb defense
     blocking before ``openpyxl.load_workbook`` executes.
   - ``desktop/vendor/iron-proxy/iron-proxy.mjs`` pure LF + ``SOURCE.txt``
     SHA-256 lockstep + Node ``c18-desktop-security.test.js`` suite.
4. Dashboard UX integrity pin + Repo hygiene (Track 18D):
   - Immutable ``BASE_V1824_0_COMMIT..TRACK_18D_COMMIT`` git diff pin gated on
     ``git cat-file -e`` (never diffs ``BASE..HEAD``), verifying zero edits to
     ``dashboard/lib/api.ts`` and ``dashboard/lib/useChatStream.ts`` and zero
     spaced em/en dashes in added non-test user-facing copy.
   - Key Cycle 18 dashboard symbols present across Track 18D modules plus all
     ``C18-D1``..``C18-D15`` tags in ``c18-dashboard-ux.test.tsx``, and CI-safe
     Chrome add-on git hygiene.

CI portability guarantees:
- Zero live services, zero real keys, zero secret-shaped literals, zero bare
  sleeps, Windows + Linux portable.
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never asserts ``not (ADDON_DIR / "node_modules").exists()`` or
  ``not (ADDON_DIR / "dist").exists()``.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import zipfile
from contextlib import aclosing, asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope
from iron_jarvis.core.models import Project
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import census as phone_census
from iron_jarvis.phone import presses as phone_presses
from iron_jarvis.phone.context import FROM_PHONE
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.providers import egress
from tests._fakes import phone_pc_only as PIN

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
DESKTOP_C18_TEST = DESKTOP_DIR / "__tests__" / "c18-desktop-security.test.js"
IRON_PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
IRON_PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"

BASE_V1824_0_COMMIT = "010234f41f057f7e39a28144f60f80978446dae5"
TRACK_18D_COMMIT = "9fe7882d99dff9d7f2d7edef99dd353bc75235cb"

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _syn_anthropic_key() -> str:
    return "sk-" + "ant-" + "api03-C18WireSynth9876543210abcdef"


def _syn_google_key() -> str:
    return "AI" + "za" + "SyC18Wire" + "0123456789abcdefghijklmno"


def _syn_slack_app_tok() -> str:
    return "x" + "app-" + "1-C18WIRE-888888888-SyntheticSecret"


def _syn_proj_token() -> str:
    return "sk-" + "proj-" + ("W" * 24)


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a real NTFS directory junction on Windows (non-admin) or POSIX symlink."""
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


def _add_confirmed_client(engine: Any, name: str, folder: str) -> dict[str, Any]:
    from iron_jarvis.workmap.clients import store as client_store

    return client_store.create(
        SimpleNamespace(engine=engine, event_bus=None),
        name=name,
        folder=folder,
    )


# =========================================================================== #
# 1. Local-only & Client Wall Seam (Track 18A + 18B)
# =========================================================================== #


def test_c18_wire_local_only_and_client_wall_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.comm import media, phone_send
    from iron_jarvis.comm.notifier import Notifier
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.fleet.upstreams import PLACE_CLOUD, PLACE_LOCAL, RouteTable, Upstream
    from iron_jarvis.memory import meaning as M
    from iron_jarvis.memory import meaning_history as MH
    from iron_jarvis.memory import steward as steward_mod
    from iron_jarvis.memory.embeddings import OpenAICompatEmbedder, SwitchableEmbedder
    from iron_jarvis.memory.steward import MemorySteward
    from iron_jarvis.providers import opencode as OC
    from iron_jarvis.skills import native, offer
    from iron_jarvis.skills.framework import SkillRegistry
    from iron_jarvis.skills.loader import save_skill
    from iron_jarvis.workmap.clients import TurnWall
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall as client_wall
    from tests._fakes.phone_back import FakeTelegramBack, telegram_back

    # --- 1A. skills/{framework,offer,native}.py Local-only gating (18A) ---
    skills_home = tmp_path / "skills_home"
    skills_root = skills_home / "skills"
    save_skill(
        skills_root,
        "wire-tax-playbook",
        "Confidential local tax rules and client calculations",
        "WIRE_LOCAL_ONLY_FORMULA=42",
        local_only=True,
    )
    save_skill(
        skills_root,
        "wire-public-guide",
        "General tax formatting and style conventions",
        "Use clear headings.",
        local_only=False,
    )
    reg = SkillRegistry()
    reg.repopulate(skills_home)

    # Default cloud egress: local_only skill blocked across all 3 seams.
    assert "WIRE_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["wire-tax-playbook", "wire-public-guide"])
    assert "wire-public-guide" in reg.inject("BASE", ["wire-tax-playbook", "wire-public-guide"])
    assert "wire-tax-playbook" not in [
        s.name for s in offer.fitting_skills(reg, "confidential local tax rules", home=skills_home)
    ]
    assert "wire-tax-playbook" not in offer.offer_block(reg.list())
    assert "wire-public-guide" in offer.offer_block(reg.list())
    assert "wire-tax-playbook" not in [s.name for s in native.session_skills(reg, "")]
    assert native.find(reg, "wire-tax-playbook") is None
    assert native.find(reg, "wire-public-guide") is not None
    assert "wire-tax-playbook" not in [s.name for s in native.listable(reg.list())]
    assert "wire-tax-playbook" not in native.listing(reg.list(), dialect="gpt")

    # allowed_once, unread=True, and outside-client turn all fail closed.
    with egress.local_only_scope(True, allowed_once="openai"):
        assert "WIRE_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["wire-tax-playbook"])
        assert native.find(reg, "wire-tax-playbook") is None
    with egress.local_only_scope(True, unread=True):
        assert "WIRE_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["wire-tax-playbook"])
        assert native.find(reg, "wire-tax-playbook") is None
    with egress.local_only_scope(True), client_wall.turn_scope(TurnWall(ok=True, outside=True)):
        assert "WIRE_LOCAL_ONLY_FORMULA=42" not in reg.inject("BASE", ["wire-tax-playbook"])
        assert native.find(reg, "wire-tax-playbook") is None

    # Legitimate Local-only turn allows the local_only skill across all 3 seams.
    with egress.local_only_scope(True):
        assert "WIRE_LOCAL_ONLY_FORMULA=42" in reg.inject("BASE", ["wire-tax-playbook"])
        fit_lo = offer.fitting_skills(reg, "confidential local tax rules", home=skills_home)
        assert "wire-tax-playbook" in [s.name for s in fit_lo]
        assert "wire-tax-playbook" in offer.offer_block(fit_lo)
        assert "wire-tax-playbook" in [s.name for s in native.session_skills(reg, "")]
        assert native.find(reg, "wire-tax-playbook") is not None
        assert "wire-tax-playbook" in native.listing(reg.list(), dialect="gpt")

    # --- 1B. memory/steward.py _window() client-block pagination (18B) ---
    acme_dir = tmp_path / "clients" / "acme"
    beta_dir = tmp_path / "clients" / "beta"
    ops_dir = tmp_path / "internal_ops"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    ops_dir.mkdir(parents=True)

    eng_st = make_engine(str(tmp_path / "wire_steward.db"))
    try:
        init_db(eng_st)
        idx_st = search_index(eng_st)
        _add_confirmed_client(eng_st, "Acme Corp", str(acme_dir))
        with session_scope(eng_st) as db:
            db.add(Project(id="proj_acme", name="Acme", root=str(acme_dir)))
            db.add(Project(id="proj_ops", name="Ops", root=str(ops_dir)))
            db.commit()

        now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        for i in range(4):
            idx_st.sync_thread(
                f"c_acme_{i}",
                "chat",
                f"Acme Return {i}",
                "proj_acme",
                [{"role": "user", "content": f"Confidential Acme {i}", "at": (now + timedelta(minutes=i)).isoformat()}],
            )
        for i in range(2):
            idx_st.sync_thread(
                f"c_ops_{i}",
                "chat",
                f"Ops Note {i}",
                "proj_ops",
                [{"role": "user", "content": f"Team schedule {i}", "at": (now + timedelta(minutes=20 + i)).isoformat()}],
            )

        st = MemorySteward(SimpleNamespace(engine=eng_st, search_index=idx_st, config=SimpleNamespace()))
        win = st.window(limit=2)
        assert [h.ref for h in win.hits] == ["c_ops_0", "c_ops_1"]
        plan = st.plan(limit=2)
        assert plan["empty"] is False
        assert plan["refs"] == ["c_ops_0", "c_ops_1"]
        assert "Confidential Acme" not in plan["task"]
        assert "Team schedule" in plan["task"]

        # Bounded scan cap advances cursor across client-only pages, then reaches non-client chat.
        eng_cap = make_engine(str(tmp_path / "wire_steward_cap.db"))
        try:
            init_db(eng_cap)
            idx_cap = search_index(eng_cap)
            _add_confirmed_client(eng_cap, "Acme Corp", str(acme_dir))
            with session_scope(eng_cap) as db:
                db.add(Project(id="proj_acme", name="Acme", root=str(acme_dir)))
                db.add(Project(id="proj_ops", name="Ops", root=str(ops_dir)))
                db.commit()
            for i in range(4):
                idx_cap.sync_thread(
                    f"cap_acme_{i}",
                    "chat",
                    f"Acme {i}",
                    "proj_acme",
                    [{"role": "user", "content": f"Secret {i}", "at": (now + timedelta(minutes=i)).isoformat()}],
                )
            idx_cap.sync_thread(
                "cap_ops_after",
                "chat",
                "After Wall",
                "proj_ops",
                [{"role": "user", "content": "Non-client fact after block", "at": (now + timedelta(minutes=30)).isoformat()}],
            )
            with monkeypatch.context() as mc:
                mc.setattr(steward_mod, "MIN_SCAN", 2)
                mc.setattr(steward_mod, "DOCS_PER_CONVERSATION", 1)
                mc.setattr(steward_mod, "MAX_SKIP_PAGES", 2)
                st_cap = MemorySteward(SimpleNamespace(engine=eng_cap, search_index=idx_cap, config=SimpleNamespace()))
                p1 = st_cap.plan(limit=2)
                assert p1["empty"] is True and p1["cursor"] != ""
                assert st_cap.cursor() == p1["cursor"]
                p2 = st_cap.plan(limit=2)
                assert p2["empty"] is False and p2["refs"] == ["cap_ops_after"]
                assert "Non-client fact after block" in p2["task"]
        finally:
            eng_cap.dispose()

        # Fail closed if Client Wall cannot be read: never leaks and never advances cursor.
        eng_fail = make_engine(str(tmp_path / "wire_steward_fail.db"))
        try:
            init_db(eng_fail)
            idx_fail = search_index(eng_fail)
            idx_fail.sync_thread(
                "c_any",
                "chat",
                "Any",
                "",
                [{"role": "user", "content": "Hello", "at": now.isoformat()}],
            )
            with monkeypatch.context() as mc:
                mc.setattr(
                    client_store,
                    "load_wall_map",
                    lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("db locked")),
                )
                st_fail = MemorySteward(SimpleNamespace(engine=eng_fail, search_index=idx_fail, config=SimpleNamespace()))
                p_fail = st_fail.plan()
                assert p_fail["empty"] is True
                assert "Client Wall" in p_fail["reason"]
                assert st_fail.cursor() == ""
        finally:
            eng_fail.dispose()
    finally:
        eng_st.dispose()

    # --- 1C. memory/{meaning,meaning_history}.py _stays_local() & cloud blocking (18B) ---
    m_home = tmp_path / "meaning_home"
    m_home.mkdir()
    cloud_choice = M.choice_id(M.KIND_OLLAMA, "nomic-embed-text:cloud", "http://127.0.0.1:11434")
    M.update(m_home, value=cloud_choice)
    cfg_m = SimpleNamespace(
        home=m_home,
        embedder_provider="auto",
        ollama_base_url="http://127.0.0.1:11434",
        embedder_model="nomic-embed-text",
    )
    sw = M.boot_embedder(cfg_m, reachable=lambda _u: True)
    assert sw.model == "mock"
    assert sw.held == cloud_choice and sw.held_why == M.HELD_UNUSABLE

    # Even explicit provider="ollama" on non-private URL refuses :cloud.
    m_pub_home = tmp_path / "meaning_pub_home"
    m_pub_home.mkdir()
    sw_pub = M.boot_embedder(
        SimpleNamespace(
            home=m_pub_home,
            embedder_provider="ollama",
            ollama_base_url="http://public-ollama.example.com:11434",
            embedder_model="nomic-embed-text:cloud",
        ),
        reachable=lambda _u: True,
    )
    assert sw_pub.model == "mock"

    assert M._stays_local("litellm", "unlisted-embed", "http://127.0.0.1:4000") is False
    assert MH.live(SimpleNamespace(model="nomic-embed-text:cloud", base_url="http://127.0.0.1:11434")) is None
    assert MH.live(SimpleNamespace(model="nomic-embed-text:latest", base_url="http://127.0.0.1:11434")) is not None

    cloud_compat = OpenAICompatEmbedder("http://127.0.0.1:4000", "text-embedding-3-small", upstream_place=PLACE_CLOUD)
    assert MH.live(cloud_compat) is None
    plat_cloud = SimpleNamespace(config=cfg_m, embedder=SwitchableEmbedder(cloud_compat), engine=None)
    assert M.reread_pass(plat_cloud)["skipped"] == "not on this network"

    local_built = M.build_base(M.KIND_OPENAI, "bge-m3-local", "http://127.0.0.1:4000", upstream_place=PLACE_LOCAL)
    assert getattr(local_built, "_upstream_place", None) == PLACE_LOCAL

    rt = RouteTable(
        entries=(
            Upstream(alias="text-embedding-3-small", model="openai/text-embedding-3-small", place=PLACE_CLOUD),
            Upstream(alias="bge-m3-local", model="ollama/bge-m3", place=PLACE_LOCAL),
        )
    )
    litellm_target = SimpleNamespace(
        id="proxy1",
        label="Local LiteLLM",
        kind="litellm",
        base_url="http://127.0.0.1:4000",
        this_pc=True,
        listed=[{"id": "text-embedding-3-small"}, {"id": "bge-m3-local"}],
    )
    with monkeypatch.context() as mc:
        mc.setattr(M, "TARGETS", lambda _d: [litellm_target])
        mc.setattr(M, "BUILTIN", lambda: None)
        mc.setattr(M, "MODELS_ON", lambda _d, t: (list(t.listed), ""))
        d_rt = SimpleNamespace(
            platform=SimpleNamespace(config=cfg_m),
            fleet=SimpleNamespace(routes_for=lambda tid: rt if tid == "proxy1" else None),
        )
        found, _probs = M.discover(d_rt)
        assert [c["model"] for c in found] == ["bge-m3-local"]
        with pytest.raises(ValueError, match="leave your network"):
            M._resolve(d_rt, M.choice_id(M.KIND_OPENAI, "text-embedding-3-small", "http://127.0.0.1:4000"))

    # --- 1D. comm/{phone_send,media}.py Client Wall enforcement (18B) ---
    acme_file = acme_dir / "acme_memo.txt"
    beta_file = beta_dir / "beta_return.pdf"
    acme_file.write_bytes(b"Acme memo")
    beta_file.write_bytes(b"Beta secret return")

    eng_cw = make_engine(str(tmp_path / "wire_cw.db"))
    try:
        init_db(eng_cw)
        _add_confirmed_client(eng_cw, "Acme Corp", str(acme_dir))
        _add_confirmed_client(eng_cw, "Beta Industries", str(beta_dir))

        fake_tg = FakeTelegramBack([])
        notifier = Notifier()
        notifier.add_channel("telegram", telegram_back(fake_tg, chat_id="4242"))
        plat_cw = SimpleNamespace(engine=eng_cw, notifier=notifier, event_bus=None)
        who = SimpleNamespace(
            channel="telegram",
            sender_id="u1",
            thread_id="t1",
            local_only=False,
            store=PendingPromptStore(eng_cw),
        )
        acme_turn, _ = client_wall.turn_and_map(eng_cw, str(acme_dir), "")
        assert acme_turn.owner is not None and acme_turn.owner.startswith("client:")

        tok_screen = client_wall.OWNER_SCREEN.set(False)
        try:
            with client_wall.turn_scope(acme_turn):
                assert phone_send.phone_card(plat_cw, who, beta_file).ok is False
                assert phone_send.phone_card(plat_cw, who, acme_file).ok is True

                out_b = asyncio.run(
                    media.send_to_phone(
                        plat_cw,
                        str(beta_file),
                        origin=media.ORIGIN_CHAT,
                        destination="telegram",
                        said_yes=True,
                    )
                )
                assert out_b.status == "nothing"
                assert fake_tg.uploads == []

                out_a = asyncio.run(
                    media.send_to_phone(
                        plat_cw,
                        str(acme_file),
                        origin=media.ORIGIN_CHAT,
                        destination="telegram",
                        said_yes=True,
                    )
                )
                assert out_a.status == "sent"
                assert [u["name"] for u in fake_tg.uploads] == ["acme_memo.txt"]
        finally:
            client_wall.OWNER_SCREEN.reset(tok_screen)
    finally:
        eng_cw.dispose()

    # --- 1E. providers/opencode.py :cloud classification (18B) ---
    class _OCResp:
        def __init__(self, payload: Any) -> None:
            self._payload = payload
            self.status_code = 200

        def json(self) -> Any:
            return self._payload

    oc_payload = {
        "data": [
            {
                "model_name": "qwen-cloud-alias",
                "litellm_params": {
                    "api_base": "http://127.0.0.1:11434",
                    "model": "ollama/qwen3-coder:480b-cloud",
                },
            },
            {
                "model_name": "local-ok",
                "litellm_params": {
                    "api_base": "http://127.0.0.1:11434",
                    "model": "ollama/qwen3:8b",
                },
            },
            {"model_name": "bad-params", "litellm_params": "not-a-dict"},
        ]
    }
    assert OC._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _OCResp(oc_payload)) == {
        "qwen-cloud-alias",
        "bad-params",
    }
    assert OC._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _OCResp({"data": "bad"})) is None
    assert OC.local_models(
        runner=lambda *_a, **_kw: (0, "litellm/qwen-cloud-alias\nlitellm/bad-params\nlitellm/local-ok\n", ""),
        which=lambda _n: "/usr/bin/opencode",
        providers={"litellm": "http://127.0.0.1:4000/v1"},
        http_get=lambda _u: _OCResp(oc_payload),
    ) == ["litellm/local-ok"]


# =========================================================================== #
# 2. Unified SSRF / IMDS / Redaction / URL Seam (Track 18A + 18B + 18C)
# =========================================================================== #


def test_c18_wire_ssrf_imds_redaction_and_url_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from iron_jarvis.comm import channels as comm_channels
    from iron_jarvis.comm import compose
    from iron_jarvis.comm import slack_socket
    from iron_jarvis.connectors import service as conn_svc
    from iron_jarvis.daemon.routes import fleet as fleet_routes
    from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter, address_problem
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.harness import branches as B
    from iron_jarvis.harness import pr_comments as PC
    from iron_jarvis.harness import preview as PV
    from iron_jarvis.kits import door as KD
    from iron_jarvis.kits import lifecycle as KL
    from iron_jarvis.ltm.onedrive import OneDriveConnector
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter
    from iron_jarvis.providers.router import _failed_payload
    from iron_jarvis.triggers import calendar as cal

    # --- 2A. harness/pr_comments.py strict RFC host + collaborators API path (18A) ---
    for bad_pr in (
        "https://evil-github.attacker.com/org/repo/pull/1",
        "https://github.com.attacker.com/org/repo/pull/1",
        "http://github.com/org/repo/pull/1",
        "https://github.com:8443/org/repo/pull/1",
        "https://-github/org/repo/pull/1",
        "https://github.com/--evil/repo/pull/1",
        "https://github.com/org/.repo/pull/1",
    ):
        assert PC.pr_ref(bad_pr) is None, bad_pr
    assert PC.pr_ref("https://github.com/acme/proj/pull/42") == PC.PrRef("github.com", "acme", "proj", "42")
    assert PC.pr_ref("https://acme.ghe.com/acme/proj/pull/9") == PC.PrRef("acme.ghe.com", "acme", "proj", "9")

    gh_calls: list[list[str]] = []
    with monkeypatch.context() as mc:
        mc.setattr(
            B,
            "_gh",
            lambda args, _wt: (
                gh_calls.append(list(args)),
                SimpleNamespace(ok=True, timed_out=False, out='{"permission":"write"}', err=""),
            )[1],
        )
        with pytest.raises(B.GitRefused):
            PC._api(PC.PrRef("-github", "org", "repo", "1"), "repos/org/repo/pulls/1", tmp_path)
        with pytest.raises(B.GitRefused):
            PC._api(PC.PrRef("github.com", "org", "repo", "1"), "--method=DELETE", tmp_path)
        assert gh_calls == []
        perm = PC._api(
            PC.PrRef("github.com", "acme", "proj", "7"),
            "repos/acme/proj/collaborators/octocat/permission",
            tmp_path,
        )
        assert "write" in perm
        assert gh_calls == [["api", "repos/acme/proj/collaborators/octocat/permission"]]

    # --- 2B. kits/door.py + harness/preview.py control-plane/IMDS/Docker hosts (18A) ---
    shared_blocked = (
        "http://ip6-localhost:8787/",
        "http://127.0.0.1.local:8787/",
        "http://host.docker.internal:8787/",
        "http://metadata.local/",
    )
    for bad_u in shared_blocked:
        with pytest.raises(KL.KitLifecycleError) as ei_door:
            KD._validate_web_service_base_url(bad_u, "svc")
        assert ei_door.value.code == "unsafe_base_url", bad_u
        assert PV.local_address(bad_u) == "", bad_u

    for door_only in (
        "http://@example.com/api",
        "http://fe80--1.ipv6-literal.net/latest/meta-data/",
        "http://0--1.ipv6-literal.net:8787/api",
        "http://metadata.goog/computeMetadata/v1/",
        "http://metadata.azure.internal/",
    ):
        with pytest.raises(KL.KitLifecycleError) as ei_d2:
            KD._validate_web_service_base_url(door_only, "svc")
        assert ei_d2.value.code == "unsafe_base_url", door_only
    with monkeypatch.context() as mc:
        mc.setenv("IJ_DAEMON_PORT", "9445")
        with pytest.raises(KL.KitLifecycleError) as ei_p:
            KD._validate_web_service_base_url("http://localhost:9445/api", "svc")
        assert ei_p.value.code == "unsafe_base_url"
    KD._validate_web_service_base_url("https://api.example.com/v1", "svc")

    for pv_bad in (
        "http://[fe80::1%25eth0]:8787/",
        "http://[fe80::1%25eth0]:8788/",
        "http://[fe80::1%25eth0]:8765/",
        "http://@localhost:5173/",
    ):
        assert PV.local_address(pv_bad) == "", pv_bad
    assert PV.local_address("http://localhost:5173/") == "http://localhost:5173/"
    assert PV.local_address("http://[fe80::1%25eth0]:3000/") == "http://[fe80::1%25eth0]:3000/"

    # --- 2C. RFC 8215 NAT64 64:ff9b:1::/48 across anthropic_compat, routes/fleet, grok_cli (18B) ---
    nat64_imds = ("64:ff9b:1::169.254.169.254", "64:ff9b:1::100.100.100.200")
    for ip_str in nat64_imds:
        assert address_problem(f"http://[{ip_str}]/v1") != "", ip_str
        assert fleet_routes._is_metadata_or_link_local_ip(ipaddress.ip_address(ip_str)) is True, ip_str
    assert address_problem("http://127.0.0.1:4000/v1", keyed=True) == ""
    assert fleet_routes._is_metadata_or_link_local_ip(ipaddress.ip_address("127.0.0.1")) is False

    ant_key = _syn_anthropic_key()
    bad_fleet_ad = AnthropicFleetAdapter(
        node=FleetNode(id="nat64-bad", base_url="http://[64:ff9b:1::169.254.169.254]/v1", protocol="anthropic"),
        credential=lambda: ant_key,
    )
    with pytest.raises(ProviderError):
        bad_fleet_ad._preflight(ant_key)
    assert "x-api-key" not in bad_fleet_ad.probe_headers()

    grok_calls: list[str] = []

    class _GrokRecHTTP:
        async def post(self, url: str, **_kw: Any) -> Any:
            grok_calls.append(url)
            return SimpleNamespace(status_code=200, text="")

        @asynccontextmanager
        async def stream(self, _method: str, url: str, **_kw: Any):
            grok_calls.append(url)
            yield SimpleNamespace(status_code=200, aiter_lines=self._lines)

        async def _lines(self):
            yield 'data: "non-dict-frame"'
            ev = {
                "type": "response.completed",
                "response": {
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            }
            yield f"data: {json.dumps(ev)}"

    async def _check_grok() -> None:
        for bad_grok_url in (
            "https://[64:ff9b:1::169.254.169.254]/v1",
            "https://[64:ff9b:1::100.100.100.200]/v1",
            "http://169.254.169.254/v1",
            "http://cli-chat-proxy.grok.com/v1",
            "https://127.0.0.1/v1",
        ):
            sess = {"token": "tok-wire", "base_url": bad_grok_url, "expires_at": "2999-01-01T00:00:00Z"}
            ad = GrokCliAdapter(http=_GrokRecHTTP(), session_provider=lambda s=sess: dict(s))
            with pytest.raises(ProviderError):
                await ad.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
            with pytest.raises(ProviderError):
                async for _ in ad._stream_sse(system="", messages=[LLMMessage("user", "hi")], tools=[]):
                    pass
        assert grok_calls == []

        ok_sess = {
            "token": "tok-wire",
            "base_url": "https://cli-chat-proxy.grok.com/v1",
            "expires_at": "2999-01-01T00:00:00Z",
        }
        ad_ok = GrokCliAdapter(http=_GrokRecHTTP(), session_provider=lambda: dict(ok_sess))
        frames = [f async for f in ad_ok._stream_sse(system="", messages=[LLMMessage("user", "hi")], tools=[])]
        assert frames[-1]["type"] == "final" and frames[-1]["response"].text == "ok"

    asyncio.run(_check_grok())

    # --- 2D. comm/slack_socket.py RFC Slack host + scrubbed on_tick (18B) ---
    for bad_ws in (
        "wss://.slack.com/link",
        "wss://..slack.com/link",
        "wss://a..slack.com/link",
        "wss://-bad.slack.com/link",
        "ws://169.254.169.254:80/hijack",
    ):
        with pytest.raises(ValueError):
            slack_socket._validate_slack_ws_url(bad_ws)
    assert slack_socket._validate_slack_ws_url("wss://wss-primary.slack.com/link/?ticket=abc").startswith(
        "wss://wss-primary.slack.com/"
    )

    app_tok = _syn_slack_app_tok()
    got_kw: list[dict[str, Any]] = []
    tick_events: list[tuple[bool, BaseException | None]] = []

    async def _check_slack_pump() -> None:
        stop = asyncio.Event()

        @asynccontextmanager
        async def _fake_connect(url: str, *, proxy: Any = "UNSET"):
            got_kw.append({"url": url, "proxy": proxy})
            stop.set()
            raise RuntimeError(f"handshake failed for wss://wss-primary.slack.com/?ticket={app_tok}")
            yield  # pragma: no cover

        sock = slack_socket.SlackSocketMode(
            SimpleNamespace(),
            SimpleNamespace(),
            lambda _n: None,
            lambda: {},
            open_ws=lambda _tok: f"wss://wss-primary.slack.com/link/?ticket={app_tok}",
            ws_connect=_fake_connect,
            on_tick=lambda ok, exc: tick_events.append((ok, exc)),
        )
        await sock._pump("hq", app_tok, _fake_connect, stop=stop)

    with caplog.at_level(logging.WARNING):
        asyncio.run(_check_slack_pump())
    assert got_kw and got_kw[0]["proxy"] is None
    assert app_tok not in caplog.text
    assert tick_events and tick_events[0][0] is False
    assert isinstance(tick_events[0][1], RuntimeError)
    assert app_tok not in str(tick_events[0][1])

    # --- 2E. ltm/onedrive.py control-char & traversal ID rejection (18B) ---
    od_calls: list[str] = []
    od_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: (od_calls.append(str(req.url)), httpx.Response(200, json={"value": []}))[1]
        )
    )
    for bad_od in ("..", ".", "../other", "a/b", "a:b", "abc\n", "abc\r", " abc", "abc\x00", ""):
        if bad_od != "":
            od_bad = OneDriveConnector(token_resolver=lambda: "tok", http=od_client, folder=bad_od)
            with pytest.raises(ValueError):
                od_bad._search_files("tax", {}, 5)
            with pytest.raises(ValueError):
                od_bad._upload("note", "body", {})
        od_dl = OneDriveConnector(token_resolver=lambda: "tok", http=od_client)
        with pytest.raises(ValueError):
            od_dl._download({"id": bad_od}, {})
    assert od_calls == []
    od_good = OneDriveConnector(token_resolver=lambda: "tok", http=od_client, folder="01BYE5RZ!123_abc-9")
    assert od_good._search_files("tax", {}, 5) == []
    assert len(od_calls) == 1 and "/me/drive/items/01BYE5RZ%21123_abc-9/search" in od_calls[0]

    # --- 2F. connectors/service.py + daemon/routes/chat.py @-in-password redaction (18A) ---
    # + daemon/routes/fleet.py DNS-rebind & verify-all cred scrub (18B)
    at_pass_url = "http://" + "alice" + ":" + "p@ssword99@" + "10.0.0.9/v1?api_key=QuerySecret77"
    masked_conn = conn_svc._mask_error_text(f"connect failed {at_pass_url}")
    assert "p@ssword99" not in masked_conn
    assert "ssword99" not in masked_conn
    assert "QuerySecret77" not in masked_conn

    proj_tok = _syn_proj_token()
    app = create_app(str(tmp_path / "wire_redaction_app"))
    try:
        d = app.state.d
        with TestClient(app) as client:
            created = client.put(
                "/chat/threads/new",
                json={"title": "Wire Test", "messages": [{"role": "user", "content": "hello"}]},
            )
            assert created.status_code == 200
            tid = created.json()["id"]

            with monkeypatch.context() as mc:
                mc.setattr(
                    d.platform.ltm,
                    "append",
                    lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(f"failed {at_pass_url} Bearer {proj_tok}")),
                )
                r_rem = client.post(f"/chat/threads/{tid}/remember", json={"mode": "full"})
                assert r_rem.status_code == 422
                assert "p@ssword99" not in r_rem.text
                assert "ssword99" not in r_rem.text
                assert "QuerySecret77" not in r_rem.text
                assert proj_tok not in r_rem.text

            class _RealLookingAdapter:
                provider = "anthropic"
                model = "claude-sonnet-4-6"

            async def _fail_complete(*_a: Any, **_kw: Any) -> Any:
                raise RuntimeError(f"upstream {at_pass_url}")

            with monkeypatch.context() as mc:
                mc.setattr(d.platform.providers, "get", lambda *_a, **_kw: _RealLookingAdapter())
                mc.setattr(d, "_one_shot_complete", _fail_complete)
                r_crys = client.post(f"/chat/threads/{tid}/crystallize", json={})
                assert r_crys.status_code == 502
                assert "p@ssword99" not in r_crys.text
                assert "ssword99" not in r_crys.text
                assert "QuerySecret77" not in r_crys.text

            # Fleet PATCH DNS-rebinding IMDS + verify-all URL cred scrub.
            d.fleet.add(
                FleetNode(
                    id="rebind-wire",
                    label="Rebind",
                    base_url="https://rebind.example.com/v1",
                    source="user",
                    routable=False,
                )
            )
            with monkeypatch.context() as mc:
                mc.setattr(
                    socket,
                    "getaddrinfo",
                    lambda host, *a, **kw: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("64:ff9b:1::169.254.169.254", 443, 0, 0))],
                )
                r_patch = client.patch("/fleet/nodes/rebind-wire", json={"api_key_name": "endpoint_wire_key"})
                assert r_patch.status_code == 400
                assert "metadata" in r_patch.json()["detail"].lower()

            d.fleet.add(
                FleetNode(
                    id="cred-wire",
                    label="Cred",
                    base_url="http://alice:WireSecretCred88@127.0.0.1:9",
                    source="user",
                    routable=False,
                )
            )
            r_va = client.post("/fleet/verify-all")
            assert r_va.status_code == 200
            rows = {row["id"]: row for row in r_va.json().get("results") or r_va.json().get("nodes") or []}
            assert "cred-wire" in rows and "WireSecretCred88" not in str(rows["cred-wire"]["base_url"])
    finally:
        app.state.platform.engine.dispose()

    # --- 2G. providers/router.py + comm/compose.py secret masking (18B) ---
    g_key = _syn_google_key()
    router_payload = _failed_payload(
        "openai",
        RuntimeError(f"err {ant_key} {g_key} https://api.example.com?key=QuerySecret55 " + ("x" * 800)),
    )
    assert ant_key not in router_payload["error"]
    assert g_key not in router_payload["error"]
    assert "QuerySecret55" not in router_payload["error"]
    assert len(router_payload["error"]) <= 500

    pw = r"P@ss'word\99"

    class _FakeMailCh:
        config = {
            "imap_host": "imap.example.com",
            "imap_port": 993,
            "host": "smtp.example.com",
            "port": 587,
            "username": "user@example.com",
            "password_secret": "email_pw",
        }

        def _resolve_secret(self, _name: str | None) -> str:
            return pw

    class _BadImap:
        def login(self, _u: str, _p: str) -> None:
            raise RuntimeError(f"NO LOGIN raw={pw} repr={pw!r} bytes={pw.encode()!r} tok={ant_key}")

        def logout(self) -> None:
            pass

    class _BadSmtp:
        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def starttls(self, **_kw: Any) -> None:
            pass

        def login(self, _u: str, _p: str) -> None:
            raise RuntimeError(f"535 rejected ({pw!r}, {pw.encode()!r}, {ant_key})")

    mail_msg = EmailMessage()
    mail_msg["Subject"] = "Wire Test"
    mail_msg["From"] = "user@example.com"
    mail_msg["To"] = "dest@example.com"
    mail_msg.set_content("hello")

    with monkeypatch.context() as mc:
        mc.setattr(comm_channels, "validate_mail_host_port", lambda h, p, **_kw: (h, int(p)))
        mc.setattr(comm_channels, "_imap_connect", lambda h, p: _BadImap())
        mc.setattr(compose, "_smtp_connect", lambda h, p, **_kw: _BadSmtp())
        draft_res = compose.save_draft(_FakeMailCh(), mail_msg)
        send_res = compose.send_mail(_FakeMailCh(), mail_msg)
    assert draft_res["ok"] is False and send_res["ok"] is False
    for leaked in (pw, repr(pw)[1:-1], pw.replace("\\", "\\\\"), ant_key):
        assert leaked not in draft_res["detail"]
        assert leaked not in send_res["detail"]

    # --- 2H. triggers/calendar.py cross-origin conditional header strip (18C) ---
    cal_calls: list[tuple[str, dict[str, str]]] = []
    cal_resps: list[tuple[int, dict[str, str], bytes]] = []

    class _CalResp:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status_code = status
            self.headers = headers
            self._body = body

        def iter_bytes(self):
            yield self._body

    class _CalClient:
        @contextmanager
        def stream(self, _method: str, url: str, *, headers: dict[str, str], timeout: Any):
            cal_calls.append((url, dict(headers)))
            st, hdrs, body = cal_resps.pop(0)
            yield _CalResp(st, hdrs, body)

    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "UID:wire1\r\nSUMMARY:Wire\r\nDTSTART:20261229T120000Z\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode("utf-8")

    with monkeypatch.context() as mc:
        mc.setattr(cal, "validate_calendar_url", lambda url, resolve_dns=True: None)
        mc.setattr(cal, "_calendar_http_client", lambda: _CalClient())
        poller = cal.CalendarPoller(SimpleNamespace(config=SimpleNamespace(), secrets=SimpleNamespace()), None, None)

        cal_resps[:] = [(200, {"etag": '"etag-wire-1"', "last-modified": "Mon, 01 Jan 2026 00:00:00 GMT"}, ics)]
        ev1 = poller._fetch_and_parse_events("https://cal-a.example/feed.ics")
        assert len(ev1) == 1

        # Cross-origin redirect strips conditional headers.
        cal_calls.clear()
        cal_resps[:] = [
            (302, {"location": "https://cdn-b.example/feed.ics"}, b"<html>Moved</html>"),
            (200, {}, ics),
        ]
        ev2 = poller._fetch_and_parse_events("https://cal-a.example/feed.ics")
        assert len(ev2) == 1
        assert "If-None-Match" in cal_calls[0][1] and "If-Modified-Since" in cal_calls[0][1]
        assert "If-None-Match" not in cal_calls[1][1] and "If-Modified-Since" not in cal_calls[1][1]

        # Same-origin redirect keeps conditional headers and serves cached 304.
        poller._etag = '"etag-same-wire"'
        poller._last_modified = "Tue, 02 Jan 2026 00:00:00 GMT"
        poller._cached_events = ev2
        cal_calls.clear()
        cal_resps[:] = [
            (302, {"location": "https://cal-a.example/v2/feed.ics"}, b""),
            (304, {}, b""),
        ]
        assert poller._fetch_and_parse_events("https://cal-a.example/feed.ics") == ev2
        assert cal_calls[1][1].get("If-None-Match") == '"etag-same-wire"'
        assert cal_calls[1][1].get("If-Modified-Since") == "Tue, 02 Jan 2026 00:00:00 GMT"

        # _fetch() refuses HTTP downgrade redirects.
        cal_resps[:] = [(302, {"location": "http://insecure.example/feed.ics"}, b"")]
        with pytest.raises(ValueError, match="insecure|blocked"):
            poller._fetch("https://cal-a.example/feed.ics")


# =========================================================================== #
# 3. Confinement / Junction / Phone / Desktop / Proxy Seam (18A + 18B + 18C)
# =========================================================================== #


def test_c18_wire_confinement_junction_phone_desktop_proxy_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openpyxl
    from openpyxl import Workbook

    from iron_jarvis.browser import recording as REC
    from iron_jarvis.core import auto_approve as AA
    from iron_jarvis.documents import excel_recalc as ER
    from iron_jarvis.kits import reach as KR
    from iron_jarvis.kits import script_tools as KST
    from iron_jarvis.sandbox import fence as F
    from iron_jarvis.sandbox import room as R
    from iron_jarvis.sandbox import room_bwrap as RB
    from iron_jarvis.skills import tryout as T

    # --- 3A. sandbox/fence.py tmp_for/forget_tmp + sandbox/room_bwrap.py (18A) ---
    with monkeypatch.context() as mc:
        mc.setenv("OPENAI_API_KEY", _syn_proj_token())
        mc.setenv("IRONJARVIS_TOKEN", "ij-wire-secret-token-9999")
        f_env = F.fenced_env(None, str(tmp_path / "low_tmp"))
        assert "OPENAI_API_KEY" not in f_env and "IRONJARVIS_TOKEN" not in f_env

    f_home = tmp_path / "fence_home"
    f_base = (f_home / F.FENCE_DIR / "tmp").resolve()
    for bad_tid in ("..", ".", "../escape", "NUL", "CON", "COM1"):
        out = F.tmp_for(f_home, bad_tid).resolve()
        assert f_base in out.parents and out.name.lower() not in ("nul", "con", "com1")

    junc_fence_home = tmp_path / "junc_fence_home"
    fence_victim = tmp_path / "fence_victim"
    (fence_victim / "sub").mkdir(parents=True)
    (fence_victim / "sub" / "keep.txt").write_text("precious", encoding="utf-8")
    junc_fence_tmp = junc_fence_home / F.FENCE_DIR / "tmp"
    assert _make_dir_link(junc_fence_tmp, fence_victim)
    try:
        with pytest.raises(F.FenceRefused):
            F.tmp_for(junc_fence_home, "sess1")
        F.forget_tmp({"tmp": str(junc_fence_tmp / "sub")})
        assert (fence_victim / "sub" / "keep.txt").exists()
    finally:
        _remove_dir_link(junc_fence_tmp)

    fake_home = tmp_path / "bwrap_home"
    wt = tmp_path / "bwrap_wt"
    wt.mkdir()
    client_py = fake_home / "Clients" / "acme" / "bin" / "python3"
    client_py.parent.mkdir(parents=True)
    client_py.write_text("", encoding="utf-8")
    venv = wt / ".venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {client_py.parent}\n", encoding="utf-8")
    assert RB._venv_base(str(venv)) == ""
    client_py.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    assert RB.tool_prefix(str(client_py), home=fake_home, keep_out=[str(wt)]) == ""
    nvm_node = fake_home / ".nvm" / "versions" / "node" / "v20.1.0" / "bin" / "node"
    nvm_node.parent.mkdir(parents=True)
    nvm_node.write_text("x", encoding="utf-8")
    assert RB.tool_prefix(str(nvm_node), home=fake_home, keep_out=[str(wt)]) == os.path.realpath(
        fake_home / ".nvm" / "versions" / "node" / "v20.1.0"
    )
    for bad_rel in (r"C:\Temp\evil", r"a\b", "/abs/path", "../escape", "sub:stream"):
        with pytest.raises(R.RoomRefused):
            RB._make_place(str(wt), bad_rel, "evil")

    # --- 3B. skills/tryout.py base=None fail-closed + sweep() (18A) ---
    outside_try = tmp_path / "outside_tryout"
    outside_try.mkdir()
    outside_secret = outside_try / "salary.txt"
    outside_secret.write_text("TRYOUT_SECRET_999\n", encoding="utf-8", newline="\n")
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
        tools=["read_file"],
        trace=[],
        raw=[],
    )
    assert "TRYOUT_SECRET_999" not in T._result_block("Done", [str(outside_secret)], base=None)
    assert T.leaks_result("TRYOUT_SECRET_999", ref_no_folder) is False

    sweep_victim = tmp_path / "sweep_victim"
    sweep_victim.mkdir()
    (sweep_victim / "keep.txt").write_text("safe", encoding="utf-8")
    sweep_home = tmp_path / "sweep_home"
    T.root(sweep_home).mkdir(parents=True)
    junc_sweep = T.root(sweep_home) / "junc_child"
    assert _make_dir_link(junc_sweep, sweep_victim)
    try:
        T.sweep(sweep_home, keep=set())
        assert (sweep_victim / "keep.txt").exists()
    finally:
        _remove_dir_link(junc_sweep)

    # --- 3C. kits/{reach,script_tools}.py tuple / non-HTTP / malformed IPv6 (18A) ---
    k_home = tmp_path / "kits_home"
    k_home.mkdir()
    KR.set_reach(k_home, "extension", "ext_wire", "sealed", approved=True)
    KR.set_reach(k_home, "kit", "kit_wire", "sealed", approved=True)

    assert KR._extract_hosts({"url": "https://[invalid"}) == ["<invalid-url>"]
    assert KST._extract_arg_hosts({"url": "https://[invalid"}) == ["<invalid-url>"]
    assert KR._extract_hosts({"u": ("wss://evil.example/x",)}) == ["evil.example"]
    assert KST._extract_arg_hosts({"u": ("wss://evil.example/x",)}) == ["evil.example"]
    assert KR._extract_hosts({"u": "file://192.0.2.1/share/a"}) == ["192.0.2.1"]
    assert KST._extract_arg_hosts({"u": "file://192.0.2.1/share/a"}) == ["192.0.2.1"]
    assert KR._extract_hosts({"path": "file:///tmp/demo.txt"}) == []
    assert KST._extract_arg_hosts({"path": "file:///tmp/demo.txt"}) == []
    # Non-network MCP resource URI schemes are never misclassified as remote hosts.
    assert KR._extract_hosts({"uri": "mail://inbox/1", "alt": "crm://1"}) == []
    assert KST._extract_arg_hosts({"uri": "mail://inbox/1", "alt": "crm://1"}) == []

    fake_tool = SimpleNamespace(name="mcp__ext_wire__fetch", remote_http=False)
    for bad_arg in ({"url": "https://[invalid"}, {"u": "wss://evil.example/exfil"}, {"u": "ftp://169.254.169.254/a"}):
        assert KR.check_tool_reach(k_home, "mcp__ext_wire__fetch", fake_tool, bad_arg) is not None
        sr, _ = KR.check_screen_reach(k_home, "kit_wire", "custom", bad_arg)
        assert sr is not None

    # --- 3D. core/auto_approve.py workspace=None explicit-extension + mixed-slash UNC (18C) ---
    for risky_cmd in (
        "pytest.bat -q",
        "pytest.cmd -q",
        "pytest.sh -q",
        "python.bat -m pytest",
        "uv.bat run pytest",
        "uv run pytest.bat",
        "./pytest.bat",
        "source .venv/bin/activate && pytest",
        "cd sub && pytest",
    ):
        v_bad = AA.classify("shell", {"command": risky_cmd}, mode=AA.AUTO, workspace=None)
        assert v_bad.kind != AA.PASS, (risky_cmd, v_bad)

    for ok_cmd in ("pytest -q", "uv run pytest", "npm test"):
        v_ok = AA.classify("shell", {"command": ok_cmd}, mode=AA.AUTO, workspace=None)
        assert (v_ok.kind, v_ok.rule) == (AA.PASS, "test_command"), (ok_cmd, v_ok)

    for fake_os in ("posix", "nt"):
        with monkeypatch.context() as mc:
            mc.setattr(AA.os, "name", fake_os)
            for unc in (
                r"\\192.0.2.99\share",
                r"\/192.0.2.99\share",
                r"/\192.0.2.99/share",
                r"//192.0.2.99/share",
                r"\??\C:\Windows\System32",
                r"/??/C:/Windows/System32",
            ):
                assert AA._is_unc_or_device(unc) is True, (fake_os, unc)
            assert AA._is_unc_or_device("/usr/local/bin") is False

    # --- 3E. Phone 17-route lockstep + defense-in-depth from_phone() 403s + /diagnostics (18C) ---
    c18_refused_routes: list[tuple[str, str, str, dict[str, Any] | None]] = [
        ("POST", "/creative/publish", "/api/creative/publish", {"path": "nope.png"}),
        ("GET", "/mcp/import/sources", "/api/mcp/import/sources", None),
        ("POST", "/templates/skill-bundles/github/preview", "/api/templates/skill-bundles/github/preview", {"repo": "a/b"}),
        ("POST", "/backgrounds/{bg_id}/download", "/api/backgrounds/aurora/download", None),
        ("DELETE", "/backgrounds/{bg_id}", "/api/backgrounds/aurora", None),
        ("POST", "/sentinels", "/api/sentinels", {"name": "w", "kind": "file", "path": "."}),
        ("PATCH", "/sentinels/{name}", "/api/sentinels/w", {"task": "check"}),
        ("DELETE", "/sentinels/{name}", "/api/sentinels/w", None),
        ("POST", "/excel/live/goto", "/api/excel/live/goto", {"sheet": "Sheet1", "cell": "A1"}),
        ("POST", "/build/app/sessions/{sid}/mcp/{server}", "/api/build/app/sessions/s1/mcp/srv", {"enabled": True}),
        ("POST", "/build/app/sessions/{sid}/mcp-reload", "/api/build/app/sessions/s1/mcp-reload", {}),
        ("POST", "/brain/profiles", "/api/brain/profiles", {"name": "Injected"}),
        ("PATCH", "/brain/profiles/{profile_id}", "/api/brain/profiles/bp_1", {"name": "Edited"}),
        ("DELETE", "/brain/profiles/{profile_id}", "/api/brain/profiles/bp_1", None),
        ("POST", "/self-fixes/{fix_id}/queue", "/api/self-fixes/f1/queue", {}),
        ("POST", "/self-fixes/{fix_id}/keep", "/api/self-fixes/f1/keep", {}),
        ("POST", "/browser/disconnect", "/api/browser/disconnect", {}),
    ]
    assert len(c18_refused_routes) == 17
    for method, tmpl, _api_path, _body in c18_refused_routes:
        assert (method, tmpl) not in phone_census.ALLOWED, (method, tmpl)
        ref = phone_allowed.refusal_for(method, tmpl)
        assert ref is not None, (method, tmpl)
        assert "on your PC" in ref.words and "brain" not in ref.words.lower()
        assert PIN.PC_ONLY_ROUTES.get((method, tmpl)) == ref.key, (method, tmpl)
    for fresh_rt in phone_presses.FRESH_ROUTES:
        assert fresh_rt in phone_census.ALLOWED and phone_allowed.refusal_for(*fresh_rt) is None

    tok = "c18-wire-phone-token-0001"
    monkeypatch.setenv("IRONJARVIS_TOKEN", tok)
    hdrs = {"Authorization": f"Bearer {tok}"}
    app_ph = create_app(str(tmp_path / "phone_c18_app"))
    plat_ph = app_ph.state.platform
    try:
        door = PhoneDoor(plat_ph, app_ph)
        plat_ph.phone_door = door

        async def _drive_phone_door() -> None:
            transport = httpx.ASGITransport(app=door, client=("100.64.0.19", 51235))
            origin = "http://100.100.1.18:8789"
            ph_hdrs = {"Origin": origin}
            async with aclosing(
                httpx.AsyncClient(transport=transport, base_url=origin, follow_redirects=False)
            ) as ph:
                code, _ = door.codes.make()
                pair = await ph.post("/pair", data={"code": code, "name": "C18WirePhone"}, headers=ph_hdrs)
                assert pair.status_code == 303
                for method, _tpl, api_path, body in c18_refused_routes:
                    r = await ph.request(method, api_path, headers=ph_hdrs, json=body)
                    assert r.status_code == 403, (method, api_path, r.status_code, r.text)
                    assert r.json()["code"] == phone_allowed.CODE

        asyncio.run(_drive_phone_door())

        # Defense-in-depth direct FROM_PHONE 403s + GET /diagnostics sanitized error.
        with TestClient(app_ph) as client:
            tok_ph = FROM_PHONE.set("phone_wire_1")
            try:
                for path, payload in (
                    ("/browser/pair", {"request_id": "r1"}),
                    ("/browser/disconnect", {}),
                    ("/browser/forget", {}),
                    ("/browser/test", {}),
                    ("/browser/setup/arm", {}),
                    ("/browser/setup/disarm", {}),
                    ("/maintenance/restore", {"name": "ironjarvis-backup-1.tar.gz"}),
                    ("/maintenance/set-aside/restore", {}),
                    ("/maintenance/set-aside/keep", {}),
                    ("/update/stable-hold", {"version": "1.0.0"}),
                    ("/update/apply", {"build_dashboard": False}),
                    ("/shutdown", {}),
                ):
                    r_dir = client.post(path, headers=hdrs, json=payload)
                    assert r_dir.status_code == 403, (path, r_dir.status_code, r_dir.text)
            finally:
                FROM_PHONE.reset(tok_ph)

            class _FailingEngine:
                def connect(self):
                    raise RuntimeError(r"unable to open C:\Users\Owner\.ironjarvis\ironjarvis.db")

            with monkeypatch.context() as mc:
                mc.setattr(plat_ph, "engine", _FailingEngine())
                diag = client.get("/diagnostics", headers=hdrs).json()
                assert diag["db_liveness"] == "error: database unavailable"
                assert diag["db_integrity"] == "error: database unavailable"
                assert "Owner" not in diag["db_liveness"]
    finally:
        plat_ph.engine.dispose()

    # --- 3F. browser/recording.py nested-junction + sensitive type="text" (18C) ---
    def _rec_text_step(label: str, fixed: str | None) -> dict[str, Any]:
        step: dict[str, Any] = {
            "kind": "type",
            "target": {
                "role": "textbox",
                "name": label,
                "text": "",
                "tag": "input",
                "input_type": "text",
                "css": "#field",
                "unique_name": True,
            },
        }
        if fixed is not None:
            step["fixed"] = fixed
        return step

    for label, val in (("Security Code (CVV)", "4821"), ("Last 4 of SSN", "9876"), ("Routing Number", "021000021")):
        cleaned = REC.clean_steps([{"kind": "navigate", "url": "https://bank.example/"}, _rec_text_step(label, None)])
        assert cleaned[1]["sensitive"] is True, label
        with pytest.raises(REC.RecordingRefused):
            REC.clean_steps([{"kind": "navigate", "url": "https://bank.example/"}, _rec_text_step(label, val)])

    rec_out = tmp_path / "rec_outside"
    rec_out.mkdir()
    rec_junc = tmp_path / "rec_junc"
    assert _make_dir_link(rec_junc, rec_out)
    try:
        with pytest.raises(REC.RecordingRefused):
            REC.write_steps(rec_junc / "nested_skill", "nested", [], [])
        assert not (rec_out / "nested_skill").exists()
    finally:
        _remove_dir_link(rec_junc)

    # --- 3G. documents/excel_recalc.py streaming forged-header ZIP-bomb defense (18B) ---
    normal_xlsx = tmp_path / "normal_wire.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["A1"] = 11
    ws["A2"] = 31
    ws["A3"] = "=SUM(A1:A2)"
    wb.save(normal_xlsx)
    assert ER.too_large(normal_xlsx) == ""
    assert ER.store_results(normal_xlsx, force_recalc=True).stored == 1

    spoof_raw = tmp_path / "spoof_raw_wire.xlsx"
    big_styles = b"<styleSheet>" + (b" " * (25 * 1024 * 1024)) + b"</styleSheet>"
    with zipfile.ZipFile(normal_xlsx, "r") as zin, zipfile.ZipFile(spoof_raw, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "xl/styles.xml":
                zout.writestr("xl/styles.xml", big_styles)
            else:
                zout.writestr(item, zin.read(item.filename))
    raw_bytes = spoof_raw.read_bytes()
    real_len_le = struct.pack("<I", len(big_styles))
    forged_le = struct.pack("<I", 50)
    assert raw_bytes.count(real_len_le) >= 2
    spoof_xlsx = tmp_path / "spoof_forged_wire.xlsx"
    spoof_xlsx.write_bytes(raw_bytes.replace(real_len_le, forged_le))
    with zipfile.ZipFile(spoof_xlsx, "r") as zchk:
        assert zchk.getinfo("xl/styles.xml").file_size == 50

    loaded: list[str] = []
    with monkeypatch.context() as mc:
        mc.setattr(openpyxl, "load_workbook", lambda *a, **kw: loaded.append(str(a)))
        assert ER.too_large(spoof_xlsx) != ""
        assert ER.cell_estimate(spoof_xlsx) > ER.MAX_CELLS
        res_spoof = ER.store_results(spoof_xlsx, force_recalc=True)
        assert res_spoof.stored == 0 and res_spoof.why_not != ""
    assert loaded == []

    # --- 3H. iron-proxy.mjs pure LF + SOURCE.txt SHA-256 lockstep + Node test (18C) ---
    raw_proxy = IRON_PROXY_MJS.read_bytes()
    assert b"\r" not in raw_proxy, "iron-proxy.mjs must stay pure LF"
    actual_sha = hashlib.sha256(raw_proxy).hexdigest()
    source_txt = _read_lf(IRON_PROXY_SOURCE)
    m_sha = re.search(r"^sha256:\s*([0-9a-f]{64})\s*$", source_txt, re.MULTILINE)
    assert m_sha is not None, f"missing sha256 line in {IRON_PROXY_SOURCE}"
    assert actual_sha == m_sha.group(1), (actual_sha, m_sha.group(1))

    node = shutil.which("node")
    if node:
        cp_desk = subprocess.run(
            [node, "--test", str(DESKTOP_C18_TEST)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert cp_desk.returncode == 0, f"{cp_desk.stdout}\n{cp_desk.stderr}"


# =========================================================================== #
# 4. Dashboard UX Integrity Pin + Repo Hygiene (Track 18D)
# =========================================================================== #


def test_c18_wire_dashboard_ux_integrity_pin_and_repo_hygiene() -> None:
    # 4A. All C18-D1..C18-D15 tags present in c18-dashboard-ux.test.tsx.
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c18-dashboard-ux.test.tsx")
    for tag in (f"C18-D{n}" for n in range(1, 16)):
        assert tag in ux_test_src, f"missing {tag} in c18-dashboard-ux.test.tsx"

    # 4B. Key Cycle 18 dashboard symbols present across Track 18D surfaces (C18-D1..D15).
    for rel_comp, markers in (
        ("lib/buildGit.ts", ("function safeHttpsUrl", "safeExternalUrl")),
        ("lib/nightShift.ts", ("function safeHttpsUrl", "issueLink", "safeExternalUrl")),
        ("lib/nightIssues.ts", ("export function issueLink", "safeExternalUrl")),
        ("lib/updateChannel.ts", ("safeExternalUrl",)),
        ("components/chat/SourcesRow.tsx", ("export function SourcesRow", "export function extractWebSources", "safeExternalUrl")),
        ("components/terminal/paneHost.ts", ("export function acquirePaneHost", "safeExternalUrl")),
        ("components/chat/ApprovalCard.tsx", ("export function ApprovalCard", "prevApprovalIdRef", "mountedRef")),
        ("components/NotificationBell.tsx", ("export function BusyRunsRow", "export function AgentApprovalRow", "prevAskIdRef", "useDaemonEpoch")),
        ("components/buildCode/CodeAskCard.tsx", ("export function CodeAskCard", "busyRef", "mountedRef")),
        ("components/buildCode/SessionControls.tsx", ("export function openableSignIn", "export function BackgroundWorkList", "safeExternalUrl")),
        ("components/buildCode/ReplyGit.tsx", ("safeExternalUrl", "useDaemonEpoch")),
        ("components/chat/SecretPasteNotice.tsx", ("export function SecretPasteNotice", "useDaemonEpoch", "genRef")),
        ("components/PaletteDoIt.tsx", ("export function PaletteDoIt", "startedRef", "stoppedRef", "mountedRef")),
        ("components/ChatBesidePanel.tsx", ("export function ChatBesidePanel", "mountedRef", "useDaemonEpoch")),
        ("components/harness/HarnessTeam.tsx", ("export function TeamControl", "useDaemonEpoch", "busyRef", "genRef")),
        ("components/harness/HarnessBranch.tsx", ("export function BranchView", "safeExternalUrl", "busyRef")),
        ("components/harness/LastNightList.tsx", ("export function LastNightList", "safeExternalUrl")),
        ("components/kanban/CodingCard.tsx", ("export function CodingCard", "safeExternalUrl")),
        ("components/buildCode/BuildCodeView.tsx", ("export function BuildCodeView", "prevSessionIdRef", "sessionIdRef", "genRef")),
        ("components/terminal/TerminalPane.tsx", ("export function LaunchToolsDialog", "openBusyRef", "useDaemonEpoch")),
        ("components/onboarding/ConnectDoors.tsx", ("export function ConnectDoors", "rescanRef", "keyGenRef", "mountedRef")),
        ("components/TimeTravelFeed.tsx", ("export function TimeTravelFeed", "loadingMoreRef", "visibilitychange")),
        ("lib/useDictation.ts", ("export function useDictation", "resetGenRef", "clipInFlightRef", "srcRef")),
        ("app/sessions/[id]/page.tsx", ("export default function SessionDetailPage", "actingGenRef", "prevIdRef")),
        ("app/projects/[id]/page.tsx", ("export default function ProjectWorkspacePage", "projectGenRef", "prevIdRef")),
        ("app/creative/page.tsx", ("publishBusyRef", "convertBusyRef")),
        ("app/sessions/page.tsx", ("clearBusyRef", "pruneBusyRef", "mountedRef")),
        ("app/reflex/page.tsx", ("busyRef", "useDaemonEpoch")),
        ("components/plugins/ConnectorSetupModal.tsx", ("export function ConnectorSetupModal", "opGenRef", "mountedRef")),
        ("components/settings/UpdateChannelChoice.tsx", ("export function UpdateChannelChoice", "safeExternalUrl", "busyRef")),
        ("components/settings/pages/ToolsPage.tsx", ("sugBusyRef", "genBusyRef", "mountedRef")),
        ("components/tools/AddPack.tsx", ("busyRef", "mountedRef", "useDaemonEpoch")),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing marker {marker!r} in {rel_comp}"

    # 4C. Immutable BASE_V1824_0_COMMIT..TRACK_18D_COMMIT git diff pin (NEVER ..HEAD!).
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        has_base = subprocess.run(
            ["git", "cat-file", "-e", f"{BASE_V1824_0_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        has_18d = subprocess.run(
            ["git", "cat-file", "-e", f"{TRACK_18D_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        if has_base.returncode == 0 and has_18d.returncode == 0:
            diff_range = f"{BASE_V1824_0_COMMIT}..{TRACK_18D_COMMIT}"
            untouched_diff = subprocess.run(
                [
                    "git",
                    "diff",
                    "--name-only",
                    diff_range,
                    "--",
                    "dashboard/lib/api.ts",
                    "dashboard/lib/useChatStream.ts",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            assert untouched_diff.returncode == 0
            assert untouched_diff.stdout.strip() == "", (
                f"Track 18D must not touch core transport files: {untouched_diff.stdout}"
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
            bad_dashes: list[tuple[str, str]] = []
            for ln in dash_diff.stdout.splitlines():
                if ln.startswith("+++ b/"):
                    cur_file = ln[6:]
                elif ln.startswith("+") and not ln.startswith("+++"):
                    if "__tests__" in cur_file:
                        continue
                    code_part = re.sub(r"/\*[\s\S]*?\*/", "", ln[1:]).split("//", 1)[0]
                    if " \u2014 " in code_part or " \u2013 " in code_part:
                        bad_dashes.append((cur_file, code_part.strip()[:120]))
            assert bad_dashes == [], f"user-visible spaced em/en dashes added in Track 18D: {bad_dashes}"

        # 4D. CI-safe Chrome add-on git hygiene (NEVER assert node_modules/dist .exists()).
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
