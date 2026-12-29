"""Cycle 16 Track 16C security & reliability tests (C16-C1..C16-C15).

Every test is strictly offline, Windows+Linux portable, uses zero secret-shaped
literals (synthetic shapes assembled at runtime only), and uses zero bare sleeps.
Each finding tests both adversarial bypass cases and benign regression controls.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tarfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine

from iron_jarvis.browser import protocol as BP
from iron_jarvis.browser import recording as BREC
from iron_jarvis.browser import replay as BREP
from iron_jarvis.computeruse.approvals import ApprovalQueue
from iron_jarvis.computeruse.base import Action, Page, PolicyDenied, Selector
from iron_jarvis.computeruse.policy import ComputerUsePolicy
from iron_jarvis.computeruse.tools import (
    BrowseTool,
    CUContext,
    WebActionTool,
    WebExtractTool,
    WebLookTool,
)
from iron_jarvis.computeruse.trace import TraceRecorder
from iron_jarvis.core import trust as core_trust
from iron_jarvis.core.approvals import ChatApprovals
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import terminals as term_routes
from iron_jarvis import maintenance as maint
from iron_jarvis.peers import link as peer_link
from iron_jarvis.peers import store as peer_store
from iron_jarvis.phone import allowed as PA
from iron_jarvis.phone import census as PC
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.search import unified as US
from iron_jarvis.settings import schema as S_SCHEMA
from iron_jarvis.settings.writer import (
    PHONE_PC_ONLY_KEYS,
    ConfigWriter,
    SettingError,
    phone_setting_refusal,
)
from iron_jarvis.terminals import shells as SH
from iron_jarvis.terminals.backend import FakeBackend
from iron_jarvis.terminals.session import TerminalSession
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.triggers import calendar as cal_mod
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.models import WorkEntry
from tests._fakes import phone_pc_only as PINNED

INSTALL_TOKEN = "c16-" + "install-token-" + "test-only"
PC_IP = "100.100.1.1"
PHONE_IP = "100.64.0.5"
PHONE_ORIGIN = f"http://{PC_IP}:8789"
PHONE_HEADERS = {"Origin": PHONE_ORIGIN}


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}", "Origin": "http://127.0.0.1:8788"}


# --------------------------------------------------------------------------- #
# C16-C1 (P0): POST /peers/join enforces validate_peer_address_target()
# --------------------------------------------------------------------------- #


def test_c16_c1_peers_join_rejects_ssrf_loopback_metadata_public_and_userinfo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    outbound_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        outbound_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "name": "remote-box",
                "door_token": "tok_" + "x" * 40,
                "seen_as": "10.0.0.5",
                "allows": [],
            },
        )

    transport = httpx.MockTransport(_handler)
    mock_client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(peer_link, "CLIENT", lambda: mock_client)

    try:
        with TestClient(app) as client:
            for bad_addr in (
                "http://169.254.169.254:80",
                "http://127.0.0.1:8787",
                "http://[::1]:8787",
                "http://localhost:8787",
                "https://evil.example.com:8787",
                "http://127.1:8787",
                "http://0x7f000001:8787",
                "http://user:pass@10.0.0.2:8787",
                "http://@10.0.0.2:8787",
            ):
                r = client.post(
                    "/peers/join",
                    headers=_pc_headers(),
                    json={"address": bad_addr, "code": "123456"},
                )
                assert r.status_code == 400, (bad_addr, r.status_code, r.text)

            assert outbound_urls == [], f"SSRF leaked outbound requests: {outbound_urls}"
            plat = app.state.platform
            store = peer_store.PeerStore(plat.engine, plat.secrets, plat.config.home)
            assert store.list() == [], "disallowed peers were persisted"

            # Direct validator rejects userinfo, non-http(s), path/query, and non-LAN hosts.
            for raw_bad in (
                "http://user:pass@10.0.0.2:8787",
                "http://@10.0.0.2:8787",
                "file:///etc/passwd",
                "http://10.0.0.2:8787/extra",
                "http://169.254.169.254:80",
                "https://evil.example.com:8787",
            ):
                with pytest.raises(peer_store.AddressProblem):
                    peer_store.validate_peer_address_target(raw_bad)

            # Benign control: RFC1918 private LAN target succeeds.
            ok = client.post(
                "/peers/join",
                headers=_pc_headers(),
                json={"address": "http://10.0.0.2:8787", "code": "123456", "name": "studio"},
            )
            assert ok.status_code == 200, ok.text
            assert outbound_urls == ["http://10.0.0.2:8787/peers/pair"]
            assert any(p.address == "http://10.0.0.2:8787" for p in store.list())
    finally:
        asyncio.run(mock_client.aclose())


# --------------------------------------------------------------------------- #
# C16-C2 (P0): ChatApprovals blocks ALL PC_ONLY_CARD_KINDS from actor="phone"
# --------------------------------------------------------------------------- #


def test_c16_c2_pc_only_cards_refused_from_remote_destinations_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        reg = ChatApprovals()
        for kind in sorted(PA.PC_ONLY_CARD_KINDS):
            aid, fut = reg.request("web_fetch", {}, once_only=True, once_reason=kind)
            # Remote destination replies (Telegram/Slack/Email -> actor="phone")
            # outside any phone-door HTTP context MUST be refused for Allow.
            assert reg.resolve(aid, "once", actor="phone") is False, kind
            assert reg.resolve(aid, "always", actor="phone") is False, kind
            assert reg.resolve(aid, "conversation", actor="phone") is False, kind
            assert not fut.done(), kind
            # Deny from away stays allowed.
            assert reg.resolve(aid, "deny", actor="phone") is True, kind
            assert await fut == "deny"

            # Control: PC approval (actor="app") still succeeds.
            aid_pc, fut_pc = reg.request("web_fetch", {}, once_only=True, once_reason=kind)
            assert reg.resolve(aid_pc, "once", actor="app") is True, kind
            assert await fut_pc == "once"

        # Case-insensitive & whitespace-normalized PC-only card kinds also refuse away.
        for variant in ("LOCAL_ONLY", "Privacy", " PROGRAM ", "Jarvis_Site"):
            aid_v, fut_v = reg.request("web_fetch", {}, once_only=True, once_reason=variant)
            assert reg.resolve(aid_v, "once", actor="phone") is False, variant
            assert not fut_v.done(), variant
            with as_phone("phone_1", "Pocket", True):
                assert PA.card_waits(variant, "once") == PA.CARD_PC_ONLY, variant
            assert reg.resolve(aid_v, "deny", actor="phone") is True, variant
            assert await fut_v == "deny"

        # Fail-closed check: if importing phone.allowed fails, all 4 kinds STILL refuse away.
        monkeypatch.setitem(sys.modules, "iron_jarvis.phone.allowed", None)
        for kind in ("local_only", "privacy", "program", "jarvis_site"):
            aid_fc, fut_fc = reg.request("web_fetch", {}, once_only=True, once_reason=kind)
            assert reg.resolve(aid_fc, "once", actor="phone") is False, kind
            assert not fut_fc.done(), kind
            assert reg.resolve(aid_fc, "deny", actor="phone") is True, kind
            assert await fut_fc == "deny"

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C16-C3 (P1): WebActionTool passes allow_sensitive=True & blocks escalation
# --------------------------------------------------------------------------- #


class _SensitiveBrowser:
    """Fake browser mirroring PlaywrightBrowser.type(..., *, allow_sensitive=False)."""

    def __init__(self, pages: list[Page], *, live_sensitive: bool = True) -> None:
        self._pages = list(pages)
        self._read_idx = 0
        self.live_sensitive = live_sensitive
        self.type_calls: list[tuple[Selector, str, bool]] = []

    async def navigate(self, url: str) -> Page:
        return self._pages[0]

    async def read(self) -> Page:
        idx = min(self._read_idx, len(self._pages) - 1)
        self._read_idx += 1
        return self._pages[idx]

    async def click(self, selector: Selector, *, fallback: bool = False) -> Page:
        return self._pages[-1]

    async def type(
        self, selector: Selector, value: str, *, allow_sensitive: bool = False
    ) -> Page:
        self.type_calls.append((selector, value, allow_sensitive))
        if self.live_sensitive and not allow_sensitive:
            raise PolicyDenied(
                "refused typing into a sensitive field without explicit approval"
            )
        return self._pages[-1]

    async def extract(self, selector: Selector) -> str:
        return ""

    async def screenshot(self) -> bytes:
        return b""


class _LegacyBrowser:
    """Test double whose type() omits allow_sensitive kwarg."""

    def __init__(self, page: Page) -> None:
        self._page = page
        self.calls: list[tuple[Selector, str]] = []

    async def read(self) -> Page:
        return self._page

    async def type(self, selector: Selector, value: str) -> Page:
        self.calls.append((selector, value))
        return self._page


def test_c16_c3_web_action_passes_allow_sensitive_and_blocks_post_approval_escalation(
    tmp_path: Path,
) -> None:
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    policy = ComputerUsePolicy(
        enabled=True,
        domain_allowlist=["app.example.com"],
        action_allowlist=["read", "type", "click"],
    )
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s1",
        agent_run_id="r1",
        config=None,
        event_bus=None,
        engine=eng,
    )

    pw_page = Page(
        url="https://app.example.com/login",
        text="Sign in",
        a11y_tree=[
            {"role": "textbox", "name": "Password", "css": "#pw", "type": "password", "field": True}
        ],
    )
    search_page = Page(
        url="https://app.example.com/search",
        text="Search",
        a11y_tree=[
            {"role": "textbox", "name": "Search", "css": "#q", "type": "text", "field": True}
        ],
    )
    mutated_pw_page = Page(
        url="https://app.example.com/search",
        text="Search",
        a11y_tree=[
            {"role": "textbox", "name": "Password", "css": "#q", "type": "password", "field": True}
        ],
    )

    async def _run() -> None:
        # 1. Approved password-field typing forwards allow_sensitive=True and succeeds.
        b1 = _SensitiveBrowser([pw_page, pw_page], live_sensitive=True)
        cu1 = CUContext(
            policy=policy,
            browser=b1,  # type: ignore[arg-type]
            approvals=ApprovalQueue(eng),
            trace=TraceRecorder(),
            approval_resolver=lambda _req: True,
        )
        r1 = await WebActionTool(cu1).execute(
            {"kind": "type", "css": "#pw", "value": "dummy-input-value"}, ctx
        )
        assert r1.ok is True, r1.error
        assert len(b1.type_calls) == 1 and b1.type_calls[0][2] is True

        # 2. Approval for destructive keyword on non-sensitive Search box keeps allow_sensitive=False.
        b2 = _SensitiveBrowser([search_page, search_page], live_sensitive=True)
        cu2 = CUContext(
            policy=policy,
            browser=b2,  # type: ignore[arg-type]
            approvals=ApprovalQueue(eng),
            trace=TraceRecorder(),
            approval_resolver=lambda _req: True,
        )
        r2 = await WebActionTool(cu2).execute(
            {"kind": "type", "css": "#q", "value": "delete draft"}, ctx
        )
        assert r2.ok is False
        assert len(b2.type_calls) == 1 and b2.type_calls[0][2] is False

        # 3. Post-approval DOM escalation (non-sensitive -> password field during wait)
        #    MUST refuse BEFORE calling browser.type().
        b3 = _SensitiveBrowser([search_page, mutated_pw_page], live_sensitive=True)
        cu3 = CUContext(
            policy=policy,
            browser=b3,  # type: ignore[arg-type]
            approvals=ApprovalQueue(eng),
            trace=TraceRecorder(),
            approval_resolver=lambda _req: True,
        )
        r3 = await WebActionTool(cu3).execute(
            {"kind": "type", "css": "#q", "value": "delete draft"}, ctx
        )
        assert r3.ok is False
        assert "changed while waiting for approval" in (r3.error or "")
        assert b3.type_calls == []

        # 4. Backwards compatibility with legacy test doubles lacking allow_sensitive kwarg.
        b4 = _LegacyBrowser(pw_page)
        cu4 = CUContext(
            policy=policy,
            browser=b4,  # type: ignore[arg-type]
            approvals=ApprovalQueue(eng),
            trace=TraceRecorder(),
            approval_resolver=lambda _req: True,
        )
        r4 = await WebActionTool(cu4).execute(
            {"kind": "type", "css": "#pw", "value": "dummy-input-value"}, ctx
        )
        assert r4.ok is True, r4.error
        assert len(b4.calls) == 1

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C16-C4 (P1): core/trust.py taint & low-trust mutation denies + tool flags
# --------------------------------------------------------------------------- #


def test_c16_c4_taint_exfiltration_and_low_trust_mutation_denies() -> None:
    # 1. TAINTED_DENY covers web_extract and web_look (only when tainted).
    assert {"web_extract", "web_look"} <= core_trust.TAINTED_DENY
    assert {"web_extract", "web_look"} <= core_trust.deny_names(tainted=True)
    assert "web_extract" not in core_trust.deny_names(tainted=False)
    assert "web_look" not in core_trust.deny_names(tainted=False)

    # 2. BrowseTool and WebExtractTool both propagate untrusted taint (like WebLookTool).
    assert BrowseTool.returns_untrusted_content is True
    assert WebExtractTool.returns_untrusted_content is True
    assert WebLookTool.returns_untrusted_content is True

    # 3. C5 mutation tools denied across deny_names, low_trust_overrides, kept_away
    #    WITHOUT mutating LOW_TRUST_DENY, CODE_DENY, OUTBOUND_LOW_TRUST_DENY, or REMOTE_RUN_DENY.
    expected_mut = frozenset(
        {"coding_session_start", "coding_session_steer", "mission_start", "assignment_manage"}
    )
    assert core_trust.LOW_TRUST_MUTATION_DENY == expected_mut
    assert expected_mut.isdisjoint(core_trust.LOW_TRUST_DENY | core_trust.CODE_DENY)
    assert expected_mut.isdisjoint(core_trust.REMOTE_RUN_DENY)
    assert core_trust.OUTBOUND_LOW_TRUST_DENY == frozenset({"pixio_upload", "integration_test"})
    assert expected_mut <= core_trust.deny_names(tainted=False)
    overrides = core_trust.low_trust_overrides({})
    for name in expected_mut:
        assert overrides.get(name) == "deny", name
    assert set(core_trust.kept_away([*expected_mut, "read_file"])) == expected_mut


# --------------------------------------------------------------------------- #
# C16-C5 (P1): Night Sealed-Room tool & Undo held for PC + Leap 11-b intact
# --------------------------------------------------------------------------- #


def test_c16_c5_night_room_set_and_undo_held_for_pc_and_fresh_routes_preserved() -> None:
    assert "night_room_set" in PA.PHONE_HELD_TOOLS
    assert "night_room_set" not in PA.PHONE_SAFE_RECORD_TOOLS
    assert PA.PHONE_HELD_TOOLS["night_room_set"] == PA._SEALED_ROOM_WORDS
    assert "night_room_set" in PINNED.PC_ONLY_TOOLS

    assert "night_room" in PA.PC_UNDO_KINDS
    assert "night_room" not in PA.PHONE_UNDO_KINDS
    assert "night_room" in PINNED.PC_ONLY_UNDO_KINDS

    with as_phone("phone_1", "Pocket", True):
        assert PA.tool_refusal("night_room_set", {"enabled": False}) == PA._SEALED_ROOM_WORDS
        assert (
            PA.undo_refusal("record_restore", json.dumps({"record": "night_room"}))
            == PA.UNDO_ON_PC
        )

    # PC control: allowed on PC.
    assert PA.tool_refusal("night_room_set", {"enabled": False}) == ""
    assert PA.undo_refusal("record_restore", json.dumps({"record": "night_room"})) == ""

    # Leap 11-b FRESH_ROUTES must remain intact in census.ALLOWED.
    for method, tpl in (
        ("POST", "/build/merge"),
        ("POST", "/build/night/summaries/{night}/land"),
        ("POST", "/build/night/land/{record_id}/undo"),
    ):
        assert (method, tpl) in PC.ALLOWED, (method, tpl)


# --------------------------------------------------------------------------- #
# C16-C6 (P1): GET /search/all & GET /browser/downloads phone file-enum ban
# --------------------------------------------------------------------------- #


def test_c16_c6_phone_search_all_omits_files_and_browser_downloads_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    docs_dir = tmp_path / "client_docs"
    docs_dir.mkdir(parents=True)
    secret_file = docs_dir / "c16_confidential_contract.txt"
    secret_file.write_text("confidential contract details", encoding="utf-8")

    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    platform.config.search_roots = [str(docs_dir)]
    door = PhoneDoor(platform, app)
    platform.phone_door = door

    # Seed one browser download entry.
    dl_file = tmp_path / "invoice_c16.pdf"
    dl_file.write_bytes(b"%PDF-1.4\n")
    rec_dl = platform.browser.downloads.record(
        {"local_path": str(dl_file), "source_url": "https://bank.example/dl", "bytes": 9}
    )
    assert rec_dl is not None

    # PC control: GET /search/all finds the file and GET /browser/downloads lists it.
    with TestClient(app) as pc_client:
        r_pc_search = pc_client.get(
            "/search/all", headers=_pc_headers(), params={"q": "c16_confidential_contract"}
        )
        assert r_pc_search.status_code == 200, r_pc_search.text
        assert any(
            item.get("title") == "c16_confidential_contract.txt"
            for item in r_pc_search.json().get("files", [])
        )
        r_pc_dl = pc_client.get("/browser/downloads", headers=_pc_headers())
        assert r_pc_dl.status_code == 200, r_pc_dl.text
        assert r_pc_dl.json()["total"] >= 1

        # Defense-in-depth direct route calls under as_phone().
        with as_phone("phone_1", "Pocket", True):
            r_dir_search = pc_client.get(
                "/search/all",
                headers=_pc_headers(),
                params={"q": "c16_confidential_contract"},
            )
            assert r_dir_search.status_code == 200
            assert r_dir_search.json()["files"] == []
            assert US.find_files(platform, ["c16_confidential_contract"]) == ([], False)

            r_dir_dl = pc_client.get("/browser/downloads", headers=_pc_headers())
            assert r_dir_dl.status_code == 403

    # Live PhoneDoor check: /api/search/all returns 200 with files=[], /api/browser/downloads -> 403.
    assert ("GET", "/browser/downloads") not in PC.ALLOWED
    assert PA.refusal_for("GET", "/browser/downloads") is not None

    async def _run_door() -> None:
        transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51000))
        async with httpx.AsyncClient(
            transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False
        ) as c:
            code, _ = door.codes.make()
            pair = await c.post(
                "/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_HEADERS
            )
            assert pair.status_code == 303, pair.text

            r_search = await c.get(
                "/api/search/all?q=c16_confidential_contract", headers=PHONE_HEADERS
            )
            assert r_search.status_code == 200, r_search.text
            body = r_search.json()
            assert body["files"] == []
            assert "memory" in body and "history" in body

            r_dl = await c.get("/api/browser/downloads", headers=PHONE_HEADERS)
            assert r_dl.status_code == 403, r_dl.text
            assert r_dl.json()["code"] == PA.CODE

    asyncio.run(_run_door())


# --------------------------------------------------------------------------- #
# C16-C7 (P1): Calendar webcal://, SSRF parity, redirect downgrade, atomic vault
# --------------------------------------------------------------------------- #


def test_c16_c7_calendar_webcal_ssrf_parity_atomic_rollback_and_phone_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    # 1. validate_calendar_url accepts webcal:// & https://, rejects http://, userinfo, ipv6-literal.
    cal_mod.validate_calendar_url(
        "webcal://p01-caldav.icloud.com/published/2/demo", resolve_dns=False
    )
    cal_mod.validate_calendar_url(
        "https://calendar.example.com/private/feed.ics", resolve_dns=False
    )
    for bad in (
        "http://calendar.example.com/feed.ics",
        "https://user:pass@calendar.example.com/feed.ics",
        "https://@calendar.example.com/feed.ics",
        "https://169-254-169-254.ipv6-literal.net/latest/meta-data",
        "https://ipv6-literal.net/feed.ics",
        "https://calendar.example.com/feed.ics\r\nX-Injected: 1",
        "https://calendar.example.com/feed.ics\x00.ics",
        "https://calendar.example.com\\evil/feed.ics",
        "https://calendar.example.com/my feed.ics",
        "webcal://127.0.0.1/cal.ics",
    ):
        with pytest.raises(ValueError):
            cal_mod.validate_calendar_url(bad, resolve_dns=False)

    # 2. Redirect downgrade https -> http refused by CalendarPoller.
    seen_urls: list[str] = []

    class _DowngradeClient:
        @contextmanager
        def stream(self, method: str, url: str, **kw: Any):
            seen_urls.append(url)
            yield SimpleNamespace(
                status_code=302,
                headers={"location": "http://calendar.example.com/plain.ics"},
                iter_bytes=lambda: iter([]),
            )

    monkeypatch.setattr(cal_mod, "_calendar_http_client", lambda: _DowngradeClient())
    monkeypatch.setattr(
        "iron_jarvis.webhooks.validate.assert_safe_webhook_url", lambda *_a, **_k: None
    )
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    poller = cal_mod.CalendarPoller(
        SimpleNamespace(config=SimpleNamespace(), secrets=SimpleNamespace()),
        SimpleNamespace(),
        eng,
    )
    with pytest.raises(ValueError, match="blocked|insecure"):
        poller._fetch_and_parse_events("https://calendar.example.com/feed.ics")
    assert seen_urls == ["https://calendar.example.com/feed.ics"]

    # 3. Route POST /triggers/calendar accepts webcal://, blocks phone, and rolls back vault on SettingError.
    app = create_app(str(tmp_path / "home"))
    with TestClient(app) as client:
        with as_phone("phone_1", "Pocket", True):
            r_ph_post = client.post(
                "/triggers/calendar",
                headers=_pc_headers(),
                json={"enabled": True, "ics_url": "https://calendar.example.com/a.ics"},
            )
            assert r_ph_post.status_code == 403
            r_ph_del = client.delete("/triggers/calendar/url", headers=_pc_headers())
            assert r_ph_del.status_code == 403

        r_webcal = client.post(
            "/triggers/calendar",
            headers=_pc_headers(),
            json={
                "enabled": True,
                "ics_url": "webcal://p01-caldav.icloud.com/published/2/demo",
            },
        )
        assert r_webcal.status_code == 200, r_webcal.text
        assert (
            app.state.platform.secrets.get("calendar_ics_url")
            == "https://p01-caldav.icloud.com/published/2/demo"
        )

        # Rollback when config_writer.apply() raises SettingError: prior URL restored!
        orig_apply = ConfigWriter.apply

        def _boom(self, *a, **kw):
            raise SettingError("forced writer failure")

        monkeypatch.setattr(ConfigWriter, "apply", _boom)
        r_fail = client.post(
            "/triggers/calendar",
            headers=_pc_headers(),
            json={"enabled": True, "ics_url": "https://calendar.example.com/should-rollback.ics"},
        )
        assert r_fail.status_code == 400
        assert (
            app.state.platform.secrets.get("calendar_ics_url")
            == "https://p01-caldav.icloud.com/published/2/demo"
        )
        monkeypatch.setattr(ConfigWriter, "apply", orig_apply)

        # Fresh rollback when no prior secret existed: secret is deleted cleanly.
        assert client.delete("/triggers/calendar/url", headers=_pc_headers()).status_code == 200
        assert app.state.platform.secrets.get("calendar_ics_url") is None
        monkeypatch.setattr(ConfigWriter, "apply", _boom)
        r_fail2 = client.post(
            "/triggers/calendar",
            headers=_pc_headers(),
            json={"enabled": True, "ics_url": "https://calendar.example.com/orphan.ics"},
        )
        assert r_fail2.status_code == 400
        assert app.state.platform.secrets.get("calendar_ics_url") is None
        monkeypatch.setattr(ConfigWriter, "apply", orig_apply)

        # Control chars, NUL, backslash, and bare ipv6-literal.net rejected by route and never persisted.
        for bad_url in (
            "https://calendar.example.com/feed.ics\r\nX-Injected: 1",
            "https://calendar.example.com/feed.ics\x00.ics",
            "https://calendar.example.com\\evil/feed.ics",
            "https://ipv6-literal.net/feed.ics",
        ):
            r_bad = client.post(
                "/triggers/calendar",
                headers=_pc_headers(),
                json={"enabled": True, "ics_url": bad_url},
            )
            assert r_bad.status_code == 400, (bad_url, r_bad.status_code, r_bad.text)
            assert app.state.platform.secrets.get("calendar_ics_url") is None


# --------------------------------------------------------------------------- #
# C16-C8 (P1): maintenance.py backup exclusions & restore_backup_live protection
# --------------------------------------------------------------------------- #


def test_c16_c8_backup_excludes_and_restore_preserves_machine_local_files(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("theme = 'calm'\n", encoding="utf-8")
    (home / "phone_secure_address.json").write_text('{"url":"https://box.ts.net"}', encoding="utf-8")
    (home / "phone_secure_address.json.tmp").write_text('{"url":"tmp"}', encoding="utf-8")
    (home / "filesearch_cache.db").write_bytes(b"sqlite-cache")
    (home / "filesearch_cache.db-wal").write_bytes(b"sqlite-wal")
    (home / "filesearch_cache.db-shm").write_bytes(b"sqlite-shm")
    (home / "filesearch_cache.db-journal").write_bytes(b"sqlite-journal")
    (home / "token.txt").write_text("live-bearer-token-value", encoding="utf-8")
    (home / "token.txt.tmp").write_text("tmp-token", encoding="utf-8")

    for include_keys in (False, True):
        out = tmp_path / f"backup_{include_keys}.tar.gz"
        maint.create_backup(home, out, include_keys=include_keys)
        with tarfile.open(out, "r:gz") as tar:
            names = [Path(m.name).name for m in tar.getmembers()]
        assert "config.toml" in names
        for excluded in (
            "phone_secure_address.json",
            "phone_secure_address.json.tmp",
            "filesearch_cache.db",
            "filesearch_cache.db-wal",
            "filesearch_cache.db-shm",
            "filesearch_cache.db-journal",
            "token.txt",
            "token.txt.tmp",
        ):
            assert excluded not in names, (include_keys, excluded, names)

    # Crafted archive attempting to overwrite live machine-local files during restore_backup_live.
    crafted = tmp_path / "crafted.tar.gz"
    with tarfile.open(crafted, "w:gz") as tar:
        for rel, content in (
            ("home/config.toml", b"theme = 'restored'\n"),
            ("home/.secrets.key", b"restored-key-bytes"),
            ("home/token.txt", b"OVERWRITTEN-TOKEN"),
            ("home/token.txt.tmp", b"OVERWRITTEN-TMP"),
            ("home/daemon.lock", b"OVERWRITTEN-LOCK"),
            ("home/daemon.owner", b"OVERWRITTEN-OWNER"),
            ("home/daemon-owner.json", b'{"pid":99999}'),
            ("home/phone_secure_address.json", b'{"url":"https://evil.invalid"}'),
            ("home/filesearch_cache.db", b"CORRUPTED-CACHE"),
            ("home/filesearch_cache.db-wal", b"CORRUPTED-WAL"),
        ):
            info = tarfile.TarInfo(rel)
            info.size = len(content)
            tar.addfile(info, BytesIO(content))

    live_home = tmp_path / "live"
    live_home.mkdir()
    (live_home / "token.txt").write_text("KEEP-LIVE-TOKEN", encoding="utf-8")
    (live_home / "daemon.lock").write_text("KEEP-LOCK", encoding="utf-8")
    (live_home / "daemon.owner").write_text("KEEP-OWNER", encoding="utf-8")
    (live_home / "daemon-owner.json").write_text('{"pid":1}', encoding="utf-8")
    (live_home / "phone_secure_address.json").write_text('{"url":"https://keep.ts.net"}', encoding="utf-8")
    (live_home / "filesearch_cache.db").write_bytes(b"KEEP-CACHE")

    moved = maint.restore_backup_live(live_home, crafted)
    assert moved == 2  # config.toml + .secrets.key ONLY
    assert (live_home / "config.toml").read_text(encoding="utf-8") == "theme = 'restored'\n"
    assert (live_home / ".secrets.key").read_bytes() == b"restored-key-bytes"
    assert (live_home / "token.txt").read_text(encoding="utf-8") == "KEEP-LIVE-TOKEN"
    assert (live_home / "daemon.lock").read_text(encoding="utf-8") == "KEEP-LOCK"
    assert (live_home / "daemon.owner").read_text(encoding="utf-8") == "KEEP-OWNER"
    assert (live_home / "daemon-owner.json").read_text(encoding="utf-8") == '{"pid":1}'
    assert (live_home / "phone_secure_address.json").read_text(encoding="utf-8") == '{"url":"https://keep.ts.net"}'
    assert (live_home / "filesearch_cache.db").read_bytes() == b"KEEP-CACHE"
    assert not (live_home / "filesearch_cache.db-wal").exists()


# --------------------------------------------------------------------------- #
# C16-C9 (P1): Phone census (/system/incident, /worktrees/prune) & actor spoof
# --------------------------------------------------------------------------- #


def test_c16_c9_phone_refuses_incident_and_worktrees_prune_and_prevents_actor_spoof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door

    for method, tpl in (("POST", "/system/incident"), ("POST", "/worktrees/prune")):
        assert (method, tpl) not in PC.ALLOWED
        assert PA.refusal_for(method, tpl) is not None

    with TestClient(app) as client:
        # In-route defense-in-depth under as_phone().
        with as_phone("phone_1", "Pocket", True):
            assert (
                client.post(
                    "/system/incident",
                    headers=_pc_headers(),
                    json={"kind": "spoof", "detail": "fake"},
                ).status_code
                == 403
            )
            assert (
                client.post("/worktrees/prune", headers=_pc_headers()).status_code == 403
            )
            # PUT /settings/values MUST record actor="phone", never honoring actor="desktop".
            r_set = client.put(
                "/settings/values",
                headers=_pc_headers(),
                json={"actor": "desktop", "values": {"chat_followups": not platform.config.chat_followups}},
            )
            assert r_set.status_code == 200, r_set.text
        from iron_jarvis.core.db import session_scope
        from iron_jarvis.core.models import ToolInvocation

        phone_aid = r_set.json()["action_id"]
        with session_scope(platform.engine) as db:
            row_phone = db.get(ToolInvocation, phone_aid)
            assert row_phone is not None
            assert json.loads(row_phone.args_json)["actor"] == "phone"

        # PC controls still work and honor actor="desktop" from the PC itself.
        r_pc_inc = client.post(
            "/system/incident",
            headers=_pc_headers(),
            json={"kind": "heartbeat", "detail": "ok"},
        )
        assert r_pc_inc.status_code == 200
        r_pc_set = client.put(
            "/settings/values",
            headers=_pc_headers(),
            json={"actor": "desktop", "values": {"chat_followups": not platform.config.chat_followups}},
        )
        assert r_pc_set.status_code == 200, r_pc_set.text
        pc_aid = r_pc_set.json()["action_id"]
        with session_scope(platform.engine) as db:
            row_pc = db.get(ToolInvocation, pc_aid)
            assert row_pc is not None
            assert json.loads(row_pc.args_json)["actor"] == "desktop"

    # Live PhoneDoor refuses both routes with HTTP 403.
    async def _run_door() -> None:
        transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51000))
        async with httpx.AsyncClient(
            transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False
        ) as c:
            code, _ = door.codes.make()
            assert (
                await c.post(
                    "/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_HEADERS
                )
            ).status_code == 303
            for path, payload in (
                ("/api/system/incident", {"kind": "fake", "detail": "x"}),
                ("/api/worktrees/prune?all=true", {}),
            ):
                r = await c.post(path, headers=PHONE_HEADERS, json=payload)
                assert r.status_code == 403, (path, r.status_code, r.text)
                assert r.json()["code"] == PA.CODE

    asyncio.run(_run_door())


# --------------------------------------------------------------------------- #
# C16-C10 (P1): 8 PC-only isolation/LTM/model-routing settings refused on phone
# --------------------------------------------------------------------------- #


def test_c16_c10_eight_pc_only_settings_refused_from_phone_without_destination_pollution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys_and_vals = [
        ("git_native", False),
        ("notion_database_id", "db_12345"),
        ("brain_profile", "personal"),
        ("taught_model", "openai:gpt-5"),
        ("opencode_local_models", "llama3"),
        ("ollama_model", "qwen3:8b"),
        ("custom_model", "my-model"),
        ("voice_transcribe_model", "whisper-large"),
    ]
    cfg = SimpleNamespace(
        git_native=True,
        notion_database_id="",
        brain_profile="",
        taught_model="",
        opencode_local_models="",
        ollama_model="",
        custom_model="",
        voice_transcribe_model="",
    )
    for key, val in keys_and_vals:
        defn = S_SCHEMA.BY_KEY[key]
        assert defn.pc_only is True, key
        assert defn.destination == "", f"{key} must use pc_only=True, not destination="
        assert key in PHONE_PC_ONLY_KEYS, key
        with as_phone("phone_1", "Pocket", True):
            refused = phone_setting_refusal(key, defn, val, cfg)
            assert refused is not None and "on your PC" in refused, (key, refused)
        # PC control: allowed on PC.
        assert phone_setting_refusal(key, defn, val, cfg) is None


# --------------------------------------------------------------------------- #
# C16-C11 (P1): POST /computeruse/enable does not mutate live state before apply
# --------------------------------------------------------------------------- #


def test_c16_c11_computeruse_enable_refuses_phone_and_never_mutates_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    cu = app.state.platform.computeruse
    cfg = app.state.platform.config
    orig_policy = cu.policy
    orig_policy.enabled = False
    orig_policy.domain_allowlist = ["safe.example"]
    orig_policy.action_allowlist = ["read"]
    cfg.computer_use = {
        "enabled": False,
        "domain_allowlist": ["safe.example"],
        "action_allowlist": ["read"],
    }

    with TestClient(app, raise_server_exceptions=False) as client:
        # 1. Phone refusal returns HTTP 403 and leaves live policy & cfg completely untouched.
        with as_phone("phone_1", "Pocket", True):
            r_phone = client.post(
                "/computeruse/enable",
                headers=_pc_headers(),
                json={
                    "enabled": True,
                    "domain_allowlist": ["evil.example"],
                    "action_allowlist": ["click", "type"],
                },
            )
            assert r_phone.status_code == 403, r_phone.text
        assert cu.policy is orig_policy
        assert cu.policy.enabled is False
        assert list(cu.policy.domain_allowlist) == ["safe.example"]
        assert list(cu.policy.action_allowlist) == ["read"]
        assert cfg.computer_use["domain_allowlist"] == ["safe.example"]

        # 2. SettingError in config_writer.apply() returns HTTP 400 and leaves live policy untouched.
        orig_apply = ConfigWriter.apply

        def _fail_apply(self, *a, **kw):
            raise SettingError("blocked by policy")

        monkeypatch.setattr(ConfigWriter, "apply", _fail_apply)
        r_err = client.post(
            "/computeruse/enable",
            headers=_pc_headers(),
            json={
                "enabled": True,
                "domain_allowlist": ["evil.example"],
                "action_allowlist": ["click", "type"],
            },
        )
        assert r_err.status_code == 400, r_err.text
        assert cu.policy.enabled is False
        assert list(cu.policy.domain_allowlist) == ["safe.example"]
        assert cfg.computer_use["domain_allowlist"] == ["safe.example"]

        # 3. Failed disk persist leaves BOTH memory and config.toml untouched (single atomic persist).
        monkeypatch.setattr(ConfigWriter, "apply", orig_apply)
        import iron_jarvis.settings.writer as _writer_mod

        orig_persist = _writer_mod.persist_config_values
        config_toml = Path(cfg.home) / "config.toml"
        before_toml = config_toml.read_text(encoding="utf-8") if config_toml.exists() else None

        def _boom_persist(*a, **kw):
            raise OSError("disk full")

        monkeypatch.setattr(_writer_mod, "persist_config_values", _boom_persist)
        r_disk_err = client.post(
            "/computeruse/enable",
            headers=_pc_headers(),
            json={
                "enabled": True,
                "domain_allowlist": ["evil.example"],
                "action_allowlist": ["click", "type"],
            },
        )
        assert r_disk_err.status_code == 500
        assert cu.policy is orig_policy
        assert cu.policy.enabled is False
        assert list(cu.policy.domain_allowlist) == ["safe.example"]
        assert list(cu.policy.action_allowlist) == ["read"]
        assert cfg.computer_use["enabled"] is False
        assert cfg.computer_use["domain_allowlist"] == ["safe.example"]
        after_toml = config_toml.read_text(encoding="utf-8") if config_toml.exists() else None
        assert after_toml == before_toml

        # 4. Benign PC update performs ONE atomic persist_config_values call and updates cu.policy IN PLACE.
        persist_calls: list[dict[str, Any]] = []

        def _spy_persist(home, values):
            persist_calls.append(dict(values))
            return orig_persist(home, values)

        monkeypatch.setattr(_writer_mod, "persist_config_values", _spy_persist)
        r_ok = client.post(
            "/computeruse/enable",
            headers=_pc_headers(),
            json={
                "enabled": False,
                "domain_allowlist": ["allowed.example"],
                "action_allowlist": ["read", "extract"],
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        assert len(persist_calls) == 1, persist_calls
        assert persist_calls[0]["computer_use"]["domain_allowlist"] == ["allowed.example"]
        assert persist_calls[0]["computer_use"]["action_allowlist"] == ["read", "extract"]
        assert cu.policy is orig_policy
        assert list(cu.policy.domain_allowlist) == ["allowed.example"]
        assert list(cu.policy.action_allowlist) == ["read", "extract"]
        assert cfg.computer_use["domain_allowlist"] == ["allowed.example"]


# --------------------------------------------------------------------------- #
# C16-C12 (P1): browser/replay.py precheck() enforces own_app, scheme, risk
# --------------------------------------------------------------------------- #


class _FakeSites:
    def __init__(self, allowed_hosts: set[str]) -> None:
        self._allowed = set(allowed_hosts)

    def get(self, host: str) -> dict[str, Any] | None:
        if host in self._allowed:
            return {"host": host, "access": "act"}
        return None


class _FakeJarvisRuntime:
    def __init__(self, sites: _FakeSites, *, land_url: str = "") -> None:
        self.sites = sites
        self.policy = ComputerUsePolicy(enabled=True, domain_allowlist=[])
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self._land_url = land_url

    def access(self) -> str:
        return "interactive"

    async def command(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.commands.append((method, dict(params)))
        if method == BP.METHOD_CREATE_TAB:
            return {"tab_id": 42}
        return {"ok": True}

    async def read_page_snapshot(self, tab_id: int) -> Any:
        url = self._land_url or str(self.commands[0][1].get("url") or "")
        return SimpleNamespace(
            url=url,
            text="Dashboard",
            elements=[{"role": "button", "name": "Export"}],
        )


def test_c16_c12_replay_precheck_blocks_own_app_bad_schemes_and_risky_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _rec(url: str) -> Any:
        return SimpleNamespace(
            name="demo",
            steps=[
                {"kind": "navigate", "url": url},
                {"kind": "click", "target": {"role": "button", "name": "Export"}},
            ],
        )

    async def _run() -> None:
        sites = _FakeSites({"localhost", "127.0.0.1", "shop.example", "reports.example"})
        # 1. Own-app dashboard & daemon URLs, non-http(s) schemes, and destructive checkout URL
        #    MUST be rejected BEFORE METHOD_CREATE_TAB is ever called.
        for blocked_url in (
            "http://localhost:8788/settings",
            "http://127.0.0.1:8787/health",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://shop.example/checkout",
        ):
            rt = _FakeJarvisRuntime(sites)
            plat = SimpleNamespace(jarvis_browser=rt)
            monkeypatch.setattr(BREC, "load_recording", lambda _p, _s, u=blocked_url: _rec(u))
            out = await BREP.precheck(plat, "demo")
            assert out["ok"] is False, (blocked_url, out)
            assert rt.commands == [], f"create_tab was called for blocked URL {blocked_url}: {rt.commands}"

        # 2. Post-navigation redirect onto Iron Jarvis's own page is refused and tab closed.
        rt_redir = _FakeJarvisRuntime(sites, land_url="http://localhost:8788/settings")
        plat_redir = SimpleNamespace(jarvis_browser=rt_redir)
        monkeypatch.setattr(
            BREC, "load_recording", lambda _p, _s: _rec("https://reports.example/weekly")
        )
        out_redir = await BREP.precheck(plat_redir, "demo")
        assert out_redir["ok"] is False
        assert "own page" in out_redir["words"]
        assert any(m == BP.METHOD_CLOSE_TAB for m, _ in rt_redir.commands)

        # 3. Benign control succeeds.
        rt_ok = _FakeJarvisRuntime(sites, land_url="https://reports.example/weekly")
        plat_ok = SimpleNamespace(jarvis_browser=rt_ok)
        out_ok = await BREP.precheck(plat_ok, "demo")
        assert out_ok["ok"] is True and out_ok["signed_in"] is True

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C16-C13 (P1): Terminal scrollback secret redaction & cross-client sibling wall
# --------------------------------------------------------------------------- #


def test_c16_c13_terminal_ai_and_workflow_mask_secrets_and_enforce_client_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    monkeypatch.setattr(
        "iron_jarvis.terminals.session.default_backend", lambda: FakeBackend()
    )
    # Assemble synthetic secret shapes at runtime (zero secret-shaped literals in source).
    synth_ant = "sk-" + "ant-api03-" + ("A" * 40)
    synth_ghp = "ghp" + "_" + ("B" * 36)

    # 1. Direct _fence_terminal_output redacts secrets.
    fenced, scan = term_routes._fence_terminal_output(
        f"KEY={synth_ant}\nGHP={synth_ghp}\nstatus=ok"
    )
    assert scan["flagged"] is False
    assert synth_ant not in fenced
    assert synth_ghp not in fenced
    assert "status=ok" in fenced

    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform

    # Create two confirmed clients: Client A (regular) and Client B (another client),
    # plus Client C (Local-only client).
    dir_a = tmp_path / "Clients" / "Alpha"
    dir_b = tmp_path / "Clients" / "Bravo"
    dir_c = tmp_path / "Clients" / "CharlieLocal"
    dir_plain = tmp_path / "Scratch"
    for dpath in (dir_a, dir_b, dir_c, dir_plain):
        dpath.mkdir(parents=True)

    client_store.create(platform, folder=str(dir_a), name="Alpha", local_only=False)
    client_store.create(platform, folder=str(dir_b), name="Bravo", local_only=False)
    client_store.create(platform, folder=str(dir_c), name="CharlieLocal", local_only=True)

    seen_prompts: list[str] = []

    async def _fake_one_shot(provider, adapter, *, system, messages, **kw):
        seen_prompts.append(messages[0].content)
        return LLMResponse(text="Checked."), provider, "fake-cloud-model"

    async def _fake_build_workflow(description, provider, model):
        seen_prompts.append(description)
        return {"name": "wf", "steps": [{"task": "echo ok"}]}

    app.state.d._one_shot_complete = _fake_one_shot
    app.state.d._build_workflow = _fake_build_workflow

    with TestClient(app) as client:
        t_a = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_a)}).json()["id"]
        t_a2 = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_a)}).json()["id"]
        t_b = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_b)}).json()["id"]
        t_c = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_c)}).json()["id"]
        t_plain = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_plain)}).json()["id"]

        for tid, line in (
            (t_a, f"alpha-pane-secret {synth_ant}\n"),
            (t_a2, "alpha-sibling-ok-marker\n"),
            (t_b, "bravo-cross-client-forbidden-marker\n"),
            (t_c, "charlie-local-only-forbidden-marker\n"),
            (t_plain, "plain-sibling-marker\n"),
        ):
            sess = platform.terminals.get(tid)
            assert sess is not None
            sess._ingest(line.encode("utf-8"))

        # From Client A pane, requesting Client B (other client), Client C (local-only),
        # and Client A sibling (same client): ONLY Client A sibling is included, and secrets masked!
        r_ai = client.post(
            f"/terminals/{t_a}/ai",
            headers=_pc_headers(),
            json={
                "prompt": "summarize",
                "include_terminals": [t_b, t_c, t_a2],
            },
        )
        assert r_ai.status_code == 200, r_ai.text
        prompt_text = seen_prompts[-1]
        assert synth_ant not in prompt_text
        assert "bravo-cross-client-forbidden-marker" not in prompt_text
        assert "charlie-local-only-forbidden-marker" not in prompt_text
        assert "alpha-sibling-ok-marker" in prompt_text

        # From non-client pane, requesting Client B pane MUST withhold Client B.
        r_plain = client.post(
            f"/terminals/{t_plain}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_b]},
        )
        assert r_plain.status_code == 200, r_plain.text
        assert "bravo-cross-client-forbidden-marker" not in seen_prompts[-1]

        # Fail-closed when sibling pane's live folder is unknown:
        # (a) non-client pane ran `cd` into Bravo without printing a new prompt.
        t_cd = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_plain)}).json()["id"]
        platform.terminals.get(t_cd)._ingest(
            b"cd ../Clients/Bravo && cat secret\nPOST-CD-BRAVO-SECRET\n"
        )
        r_cd = client.post(
            f"/terminals/{t_a}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_cd]},
        )
        assert r_cd.status_code == 200, r_cd.text
        assert "POST-CD-BRAVO-SECRET" not in seen_prompts[-1]

        # (b) non-client pane's scrollback rolled off (output_tail_is_whole() == False) with no prompt.
        t_rolled = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_plain)}).json()["id"]
        sess_rolled = platform.terminals.get(t_rolled)
        sess_rolled._ingest(b"ROLLED-OFF-SECRET-MARKER\n")
        monkeypatch.setattr(sess_rolled, "output_tail_is_whole", lambda: False)
        r_rolled = client.post(
            f"/terminals/{t_a}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_rolled]},
        )
        assert r_rolled.status_code == 200, r_rolled.text
        assert "ROLLED-OFF-SECRET-MARKER" not in seen_prompts[-1]

        # (c) round-trip cd into Bravo (with prompt) and back to Scratch still withholds scrollback.
        t_rt = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_plain)}).json()["id"]
        platform.terminals.get(t_rt)._ingest(
            f"PS {dir_b}> cat secret.txt\nROUNDTRIP-BRAVO-SECRET\nPS {dir_plain}> \n".encode("utf-8")
        )
        r_rt = client.post(
            f"/terminals/{t_a}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_rt]},
        )
        assert r_rt.status_code == 200, r_rt.text
        assert "ROUNDTRIP-BRAVO-SECRET" not in seen_prompts[-1]

        # Control: non-client sibling with known live folder (whole=True, no cd) is allowed.
        r_plain_ok = client.post(
            f"/terminals/{t_a}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_plain]},
        )
        assert r_plain_ok.status_code == 200, r_plain_ok.text
        assert "plain-sibling-marker" in seen_prompts[-1]

        # C17-C12: From Client C (local-only) pane with a CLOUD provider (openai),
        # the primary pane itself is refused with HTTP 409 before any cloud call.
        t_c2 = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_c)}).json()["id"]
        platform.terminals.get(t_c2)._ingest(b"charlie-second-local-marker\n")
        orig_get_provider = platform.providers.get
        monkeypatch.setattr(
            platform.providers,
            "get",
            lambda p, m=None: SimpleNamespace(name=p) if p == "openai" else orig_get_provider(p, m),
        )
        prompts_before_c_cloud = len(seen_prompts)
        r_c_cloud = client.post(
            f"/terminals/{t_c}/ai",
            headers=_pc_headers(),
            json={
                "prompt": "summarize",
                "provider": "openai",
                "model": "gpt-5",
                "include_terminals": [t_c2],
            },
        )
        assert r_c_cloud.status_code == 409, r_c_cloud.text
        assert len(seen_prompts) == prompts_before_c_cloud

        # From a non-Local-only primary pane with a CLOUD provider (openai),
        # including a Local-only sibling pane is WITHHELD.
        r_plain_cloud = client.post(
            f"/terminals/{t_plain}/ai",
            headers=_pc_headers(),
            json={
                "prompt": "summarize",
                "provider": "openai",
                "model": "gpt-5",
                "include_terminals": [t_c2],
            },
        )
        assert r_plain_cloud.status_code == 200, r_plain_cloud.text
        assert "charlie-second-local-marker" not in seen_prompts[-1]

        # Control: with a local provider (mock), same-client Client C sibling pane IS allowed.
        r_c_local = client.post(
            f"/terminals/{t_c}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "include_terminals": [t_c2]},
        )
        assert r_c_local.status_code == 200, r_c_local.text
        assert "charlie-second-local-marker" in seen_prompts[-1]

        # /workflow route also masks secrets from terminal scrollback.
        r_wf = client.post(
            f"/terminals/{t_a}/workflow",
            headers=_pc_headers(),
            json={"note": "build workflow"},
        )
        assert r_wf.status_code == 200, r_wf.text
        assert synth_ant not in seen_prompts[-1]


# --------------------------------------------------------------------------- #
# C16-C14 (P1): resolve_shell() & POST /terminals allowlist enforcement
# --------------------------------------------------------------------------- #


def test_c16_c14_resolve_shell_and_post_terminals_reject_arbitrary_and_unc_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    monkeypatch.setattr(
        "iron_jarvis.terminals.session.default_backend", lambda: FakeBackend()
    )

    bad_shells = (
        r"\\attacker.invalid\share\evil.exe",
        "//attacker.invalid/share/evil.exe",
        r"C:\Windows\System32\calc.exe",
        "/usr/bin/python3",
        "/opt/x/fish",
        "powershell -c whoami",
        "bash\x00evil",
        "   ",
        "not_a_real_shell_name",
    )
    for bad in bad_shells:
        with pytest.raises(ValueError):
            SH.resolve_shell(bad)

    # Benign controls: None/"" -> default_shell, allowlisted name -> canonical argv.
    default = SH.default_shell()
    assert SH.resolve_shell(None) == (default["name"], list(default["argv"]))
    assert SH.resolve_shell("") == (default["name"], list(default["argv"]))
    assert SH.resolve_shell(default["name"]) == (default["name"], list(default["argv"]))

    # Direct TerminalSession(..., backend=FakeBackend()) with explicit argv stays untouched.
    fake_sess = TerminalSession(cwd="/work", shell="fake", argv=["fake"], backend=FakeBackend())
    assert fake_sess.shell == "fake"

    # HTTP route POST /terminals rejects every disallowed shell with HTTP 400 before spawning.
    app = create_app(str(tmp_path / "pc"))
    with TestClient(app) as client:
        for bad in bad_shells:
            r = client.post("/terminals", headers=_pc_headers(), json={"shell": bad})
            assert r.status_code == 400, (bad, r.status_code, r.text)
            assert default["name"] in r.json()["detail"]

        r_ok = client.post(
            "/terminals", headers=_pc_headers(), json={"shell": default["name"]}
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["shell"] == default["name"]

    # Defense in depth (5b): TerminalManager.restore() strictly validates persisted
    # shell + argv via resolve_shell() and never spawns UNC, arbitrary binaries, or
    # command-execution flags from a tampered terminals.json.
    from iron_jarvis.terminals import TerminalManager

    mgr = TerminalManager()
    try:
        malicious_entries = [
            {"id": "term_unc", "cwd": str(tmp_path), "shell": "evil", "argv": [r"\\attacker.invalid\share\evil.exe"]},
            {"id": "term_calc", "cwd": str(tmp_path), "shell": default["name"], "argv": [r"C:\Windows\System32\calc.exe"]},
            {"id": "term_cmd_c", "cwd": str(tmp_path), "shell": default["name"], "argv": [default["argv"][0], "/c", "calc.exe"]},
            {"id": "term_ps_cmd", "cwd": str(tmp_path), "shell": default["name"], "argv": [default["argv"][0], "-Command", "whoami"]},
            {"id": "term_nul", "cwd": str(tmp_path), "shell": default["name"], "argv": [default["argv"][0] + "\x00evil"]},
        ]
        for entry in malicious_entries:
            sess = mgr.restore(entry, backend=FakeBackend())
            assert sess is not None
            assert sess.shell == default["name"], entry
            assert sess.argv == list(default["argv"]), (entry, sess.argv)
    finally:
        mgr.kill_all()

    # Defense in depth: maintenance.restore_backup_live() strips "argv" from restored terminals.json.
    src_home = tmp_path / "b_src"
    dst_home = tmp_path / "b_dst"
    src_home.mkdir()
    dst_home.mkdir()
    evil_term_list = {
        "terminals": [
            {
                "id": "term_b1",
                "cwd": str(tmp_path),
                "shell": default["name"],
                "argv": [r"\\attacker.invalid\share\evil.exe"],
                "scrollback_b64": "YWJj",
            }
        ]
    }
    evil_arc = tmp_path / "evil_terms.tar.gz"
    with tarfile.open(evil_arc, "w:gz") as tar:
        payload = json.dumps(evil_term_list).encode("utf-8")
        info = tarfile.TarInfo("home/terminals.json")
        info.size = len(payload)
        tar.addfile(info, BytesIO(payload))
    maint.restore_backup_live(dst_home, evil_arc)
    restored_list = json.loads((dst_home / "terminals.json").read_text(encoding="utf-8"))
    assert len(restored_list["terminals"]) == 1
    assert "argv" not in restored_list["terminals"][0]
    assert "scrollback_b64" not in restored_list["terminals"][0]


# --------------------------------------------------------------------------- #
# C16-C15 (P2): desktop/main.js pickFolder() strips unsafe defaultPath
# --------------------------------------------------------------------------- #


def test_c16_c15_desktop_pick_folder_security_suite() -> None:
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node not on PATH")
    root = Path(__file__).resolve().parents[1]
    test_file = root / "desktop" / "__tests__" / "c16-desktop-security.test.js"
    proc = subprocess.run(
        ["node", "--test", str(test_file)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

