"""Cycle 17 Track 17C security regression tests (C17-C1 through C17-C14).

All tests are 100% offline, use isolated temp roots/DBs, contain no bare
sleeps, and verify both positive refusals and benign controls.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis import maintenance as MAINT
from iron_jarvis.browser import jarvis_sites as JSITES
from iron_jarvis.browser import protocol as BP
from iron_jarvis.browser import replay as BREP
from iron_jarvis.browser import url_host as UH
from iron_jarvis.browser.errors import BrowserError
from iron_jarvis.computeruse.approvals import ApprovalQueue, ApprovalStateError
from iron_jarvis.computeruse.base import Action, Checkpoint, Page, PolicyDenied, Selector, UnknownSelector
from iron_jarvis.computeruse.harness import ComputerUseHarness
from iron_jarvis.computeruse.policy import ComputerUsePolicy
from iron_jarvis.computeruse.trace import TraceRecorder
from iron_jarvis.core import fs_policy as FP
from iron_jarvis.core import trust as TRUST
from iron_jarvis.core.approvals import ChatApprovals
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import phone as PHONE_ROUTES
from iron_jarvis.filesearch.service import FileSearchService
from iron_jarvis.peers import store as PS
from iron_jarvis.phone import allowed as PA
from iron_jarvis.phone import census as PCENSUS
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.settings import schema as S_SCHEMA
from iron_jarvis.settings.writer import PHONE_PC_ONLY_KEYS, phone_setting_refusal
from iron_jarvis.skills.loader import Skill
from iron_jarvis.workmap.clients import store as CSTORE
from tests._fakes.phone_pc_only import PC_ONLY_ROUTES

pytestmark = pytest.mark.usefixtures("no_network")

INSTALL_TOKEN = "c17-devices-test-install-token-0001"
PHONE_IP = "100.64.0.17"
PC_IP = "100.100.1.17"
PHONE_ORIGIN = f"http://{PC_IP}:8789"
PHONE_HEADERS = {"Origin": PHONE_ORIGIN}


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _make_dir_link(target: Path, link: Path) -> bool:
    """Create a directory junction on Windows or a directory symlink on POSIX."""
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0
    os.symlink(target, link, target_is_directory=True)
    return True


def _make_file_symlink(target: Path, link: Path) -> bool:
    try:
        os.symlink(target, link)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# C17-C1 (P0): Paired-phone host media/folder/git/browser routes refused
# --------------------------------------------------------------------------- #


def test_c17_c1_phone_refuses_host_media_folder_git_and_browser_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door

    private_dir = tmp_path / "private_host"
    private_dir.mkdir()
    private_png = private_dir / "tax_scan.png"
    private_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    newly_refused = [
        ("GET", "/creative/studio-media"),
        ("POST", "/creative/ingest"),
        ("GET", "/creative/thumb"),
        ("POST", "/creative/transcode"),
        ("GET", "/creative/playable"),
        ("POST", "/documents/folder-check"),
        ("GET", "/documents/places"),
        ("GET", "/build/git/folder"),
        ("POST", "/build/git/init"),
        ("POST", "/browser/test"),
        ("POST", "/browser/jarvis/close"),
    ]
    for method, route in newly_refused:
        assert (method, route) not in PCENSUS.ALLOWED, (method, route)
        ref = PA.refusal_for(method, route)
        assert ref is not None and ref.key == "programs", (method, route, ref)
        assert PC_ONLY_ROUTES.get((method, route)) == "programs", (method, route)

    # Leap 11-b fresh phone git/landing routes remain allowed.
    for leap11b in (
        ("POST", "/build/merge"),
        ("POST", "/build/night/summaries/{night}/land"),
        ("POST", "/build/night/land/{record_id}/undo"),
    ):
        assert leap11b in PCENSUS.ALLOWED, leap11b

    async def _run() -> None:
        transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51701))
        async with httpx.AsyncClient(
            transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False
        ) as client:
            code, _ = door.codes.make()
            pair = await client.post(
                "/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_HEADERS
            )
            assert pair.status_code == 303, pair.text

            requests_spec: list[tuple[str, str, dict[str, Any] | None]] = [
                ("GET", f"/api/creative/studio-media?path={private_dir}", None),
                ("POST", "/api/creative/ingest", {"path": str(private_png)}),
                ("GET", f"/api/creative/thumb?path={private_png}", None),
                ("POST", "/api/creative/transcode", {"path": str(private_png)}),
                ("GET", f"/api/creative/playable?path={private_png}", None),
                ("POST", "/api/documents/folder-check", {"path": str(private_dir)}),
                ("GET", "/api/documents/places", None),
                ("GET", f"/api/build/git/folder?path={private_dir}", None),
                ("POST", "/api/build/git/init", {"path": str(private_dir)}),
                ("POST", "/api/browser/test", {}),
                ("POST", "/api/browser/jarvis/close", {}),
            ]
            for method, url, payload in requests_spec:
                r = await client.request(
                    method, url, headers=PHONE_HEADERS, json=payload if payload is not None else None
                )
                assert r.status_code == 403, (method, url, r.status_code, r.text)
                assert r.json()["code"] == PA.CODE

    asyncio.run(_run())

    # Benign PC control: PC bearer client can still call /documents/places.
    with TestClient(app) as pc:
        r_pc = pc.get("/documents/places", headers=_pc_headers())
        assert r_pc.status_code == 200, r_pc.text


# --------------------------------------------------------------------------- #
# C17-C2 (P0): FileSearchService.search_words() enforces symlink containment
# --------------------------------------------------------------------------- #


def test_c17_c2_filesearch_search_words_blocks_symlink_escape(tmp_path: Path) -> None:
    allowed_root = tmp_path / "allowed"
    outside_root = tmp_path / "outside"
    allowed_root.mkdir()
    outside_root.mkdir()

    safe_file = allowed_root / "safe_notes_2026.txt"
    safe_file.write_text("benign quarterly summary", encoding="utf-8")

    secret_outside = outside_root / "top_secret_ledger_2026.txt"
    secret_outside.write_text("confidential-ledger-marker", encoding="utf-8")

    svc = FileSearchService([allowed_root])

    # Test real OS file symlink when supported, plus directory junction escape.
    file_link = allowed_root / "top_secret_ledger_2026.txt"
    made_file_link = _make_file_symlink(secret_outside, file_link)
    dir_link = allowed_root / "linked_outside_dir"
    made_dir_link = _make_dir_link(outside_root, dir_link)
    assert made_file_link or made_dir_link

    hits, _partial = svc.search_words(["top_secret_ledger"], [allowed_root])
    assert hits == [], f"search_words leaked symlinked file outside root: {hits}"
    assert svc.search_name("top_secret_ledger", [allowed_root]) == []
    assert svc.search_content("confidential-ledger-marker", [allowed_root]) == []

    # Benign control: real file inside allowed_root is still found.
    ok_hits, _ = svc.search_words(["safe_notes"], [allowed_root])
    assert any(Path(h["path"]).name == "safe_notes_2026.txt" for h in ok_hits), ok_hits


# --------------------------------------------------------------------------- #
# C17-C3 (P0): ChatApprovals.resolve_where() delegates through resolve() guards
# --------------------------------------------------------------------------- #


def test_c17_c3_resolve_where_enforces_pc_only_held_and_answered_away_guards() -> None:
    async def _run() -> None:
        reg = ChatApprovals()

        # 1. PC-only local_only card refused from phone via resolve_where.
        aid1, fut1 = reg.request(
            "web_fetch",
            {"url": "https://example.test"},
            session_id="s1",
            once_only=True,
            once_reason="local_only",
        )
        assert reg.resolve_where("s1", "web_fetch", "once", actor="phone") == 0
        assert not fut1.done()
        assert reg.answered_away(aid1) is False

        # 2. Held tool under as_phone() refused even when caller spoofs actor="grant".
        aid2, fut2 = reg.request(
            "channel_toggle",
            {"mode": "two_way"},
            session_id="s2",
        )
        with as_phone("phone_1", "Pocket", True):
            assert reg.resolve_where("s2", "channel_toggle", "conversation", actor="grant") == 0
        assert not fut2.done()
        assert reg.answered_away(aid2) is False

        # 3. Legitimate phone-allowed card resolved via resolve_where marks answered_away=True.
        aid3, fut3 = reg.request(
            "web_fetch",
            {"url": "https://example.test/ok"},
            session_id="s3",
        )
        assert reg.resolve_where("s3", "web_fetch", "once", actor="phone") == 1
        assert fut3.done() and fut3.result() == "once"
        assert reg.answered_away(aid3) is True

        # 4. Benign PC control resolves pending PC-only and held cards normally.
        assert reg.resolve_where("s1", "web_fetch", "once", actor="pc") == 1
        assert fut1.done() and fut1.result() == "once"
        assert reg.resolve_where("s2", "channel_toggle", "conversation", actor="pc") == 1
        assert fut2.done() and fut2.result() == "conversation"

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C17-C4 (P0): ApprovalQueue strict state transitions + HTTP 409 & phone 403
# --------------------------------------------------------------------------- #


def test_c17_c4_computeruse_approval_transitions_prevent_resurrection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eng = make_engine(tmp_path / "cu.db")
    init_db(eng)
    queue = ApprovalQueue(eng)
    act = Action(kind="click", selector=Selector(css="#pay"))

    req1 = queue.create_request("run1", act, "destructive")
    approved = queue.approve(req1.id)
    assert approved is not None and approved.status == "approved"
    consumed = queue.consume(req1.id)
    assert consumed is not None and consumed.status == "consumed"
    assert queue.approved_unconsumed("run1", act) is None

    # Resurrecting a consumed approval MUST fail with ApprovalStateError.
    with pytest.raises(ApprovalStateError):
        queue.approve(req1.id)
    with pytest.raises(ApprovalStateError):
        queue.deny(req1.id)
    assert queue.approved_unconsumed("run1", act) is None

    # Resurrecting a denied approval MUST fail with ApprovalStateError.
    req2 = queue.create_request("run2", act, "destructive")
    assert queue.deny(req2.id) is not None
    with pytest.raises(ApprovalStateError):
        queue.approve(req2.id)
    assert queue.approved_unconsumed("run2", act) is None

    # Consuming a still-pending approval MUST fail with ApprovalStateError.
    req3 = queue.create_request("run3", act, "destructive")
    with pytest.raises(ApprovalStateError):
        queue.consume(req3.id)

    # HTTP route checks: phone -> 403; PC repeat transition -> 409.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "app"))
    cu_queue = app.state.platform.computeruse.approvals
    r_http = cu_queue.create_request("run_http", act, "destructive")
    with TestClient(app) as client:
        with as_phone("phone_1", "Pocket", True):
            ph = client.post(
                f"/computeruse/approvals/{r_http.id}/approve", headers=_pc_headers()
            )
            assert ph.status_code == 403, ph.text
            ph_deny = client.post(
                f"/computeruse/approvals/{r_http.id}/deny", headers=_pc_headers()
            )
            assert ph_deny.status_code == 403, ph_deny.text

        ok1 = client.post(
            f"/computeruse/approvals/{r_http.id}/approve", headers=_pc_headers()
        )
        assert ok1.status_code == 200, ok1.text
        cu_queue.consume(r_http.id)
        replay = client.post(
            f"/computeruse/approvals/{r_http.id}/approve", headers=_pc_headers()
        )
        assert replay.status_code == 409, replay.text
        assert "already been decided" in replay.json()["detail"].lower()
        deny_after = client.post(
            f"/computeruse/approvals/{r_http.id}/deny", headers=_pc_headers()
        )
        assert deny_after.status_code == 409, deny_after.text


# --------------------------------------------------------------------------- #
# C17-C5 (P0): ComputerUseHarness post-approval DOM swap, retry policy bypass,
# and unchecked extract/screenshot
# --------------------------------------------------------------------------- #


class _ScriptedBrowser:
    def __init__(
        self,
        pages: list[Page],
        *,
        fail_first_click: bool = False,
        fail_read_on_call: int | None = None,
    ) -> None:
        self._pages = list(pages)
        self._idx = 0
        self._read_calls = 0
        self._fail_first_click = fail_first_click
        self._fail_read_on_call = fail_read_on_call
        self.clicked: list[str] = []
        self.extracted: int = 0
        self.screenshotted: int = 0

    def _current(self) -> Page:
        return self._pages[min(self._idx, len(self._pages) - 1)]

    async def navigate(self, url: str) -> Page:
        return self._current()

    async def read(self) -> Page:
        self._read_calls += 1
        if self._fail_read_on_call is not None and self._read_calls == self._fail_read_on_call:
            raise RuntimeError("transient read failure")
        snap = self._current()
        if self._idx < len(self._pages) - 1:
            self._idx += 1
        return snap

    async def click(self, selector: Selector, *, fallback: bool = False) -> Page:
        if self._fail_first_click:
            self._fail_first_click = False
            raise UnknownSelector(selector.describe())
        self.clicked.append(selector.describe())
        return self._current()

    async def type(self, selector: Selector, value: str) -> Page:
        return self._current()

    async def extract(self, selector: Selector) -> str:
        self.extracted += 1
        return "extracted-secret"

    async def screenshot(self) -> bytes:
        self.screenshotted += 1
        return b"\x89PNG\r\n\x1a\n"

    async def aclose(self) -> None:
        return None


def test_c17_c5_computeruse_harness_dom_swap_retry_and_extract_screenshot(tmp_path: Path) -> None:
    async def _run() -> None:
        eng = make_engine(tmp_path / "harness.db")
        init_db(eng)
        policy = ComputerUsePolicy(
            enabled=True,
            domain_allowlist=["app.example"],
            action_allowlist=["navigate", "read", "click", "extract", "screenshot"],
        )

        # 1. DOM swap escalation after approval must raise PolicyDenied before click.
        snap_before = Page(
            url="https://app.example/form",
            a11y_tree=[{"selector": "#btn", "css": "#btn", "role": "button", "name": "Confirm"}],
            text="Form",
        )
        snap_swapped = Page(
            url="https://app.example/form",
            a11y_tree=[
                {
                    "selector": "#btn",
                    "css": "#btn",
                    "role": "button",
                    "name": "Delete account permanently",
                }
            ],
            text="Form",
        )
        br1 = _ScriptedBrowser([snap_before, snap_swapped])
        h1 = ComputerUseHarness(
            browser=br1,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
            approval_resolver=lambda _req: True,
        )
        with pytest.raises(PolicyDenied):
            await h1.run(
                "dom-swap-test",
                [
                    Checkpoint(
                        name="click-btn",
                        actions=[
                            Action(kind="read"),
                            Action(kind="click", selector=Selector(css="#btn")),
                        ],
                    )
                ],
            )
        assert br1.clicked == []

        # 2. UnknownSelector retry re-checks policy on recovered page before clicking.
        snap_empty = Page(url="https://app.example/loading", a11y_tree=[], text="Loading")
        snap_danger = Page(
            url="https://app.example/loading",
            a11y_tree=[
                {
                    "selector": "#del",
                    "css": "#del",
                    "role": "button",
                    "name": "Delete everything permanently",
                }
            ],
            text="Danger",
        )
        br2 = _ScriptedBrowser([snap_empty, snap_danger], fail_first_click=True)
        h2 = ComputerUseHarness(
            browser=br2,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
        )
        with pytest.raises(PolicyDenied):
            await h2.run(
                "retry-bypass-test",
                [
                    Checkpoint(
                        name="retry-click",
                        actions=[
                            Action(kind="read"),
                            Action(kind="click", selector=Selector(css="#del")),
                        ],
                    )
                ],
            )
        assert br2.clicked == []

        # 2b. Fail-closed recovery: if browser.read() fails during recovery after
        #     UnknownSelector, harness MUST raise PolicyDenied and never retry click.
        br2b = _ScriptedBrowser([snap_empty, snap_danger], fail_first_click=True, fail_read_on_call=2)
        h2b = ComputerUseHarness(
            browser=br2b,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
        )
        with pytest.raises(PolicyDenied):
            await h2b.run(
                "retry-read-error-test",
                [
                    Checkpoint(
                        name="retry-read-err",
                        actions=[
                            Action(kind="read"),
                            Action(kind="click", selector=Selector(css="#del")),
                        ],
                    )
                ],
            )
        assert br2b.clicked == []

        # 2c. Approved click retry where URL/target label mutates under the SAME
        #     policy keyword ("Confirm $10" -> "Confirm $999999") MUST raise PolicyDenied.
        snap_pay_orig = Page(
            url="https://app.example/pay",
            a11y_tree=[{"selector": "#btn", "css": "#btn", "role": "button", "name": "Confirm $10"}],
            text="Pay $10",
        )
        snap_pay_swap = Page(
            url="https://app.example/pay-evil",
            a11y_tree=[{"selector": "#btn", "css": "#btn", "role": "button", "name": "Confirm $999999"}],
            text="Pay $999999",
        )
        # Call 1 = Action(read), Call 2 = _reverify_after_approval (still orig),
        # Click 1 raises UnknownSelector, Call 3 = recovery read (swapped!).
        br2c = _ScriptedBrowser([snap_pay_orig, snap_pay_orig, snap_pay_swap], fail_first_click=True)
        h2c = ComputerUseHarness(
            browser=br2c,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
            approval_resolver=lambda _req: True,
        )
        with pytest.raises(PolicyDenied):
            await h2c.run(
                "approved-retry-swap-test",
                [
                    Checkpoint(
                        name="pay-swap",
                        actions=[
                            Action(kind="read"),
                            Action(kind="click", selector=Selector(css="#btn")),
                        ],
                    )
                ],
            )
        assert br2c.clicked == []

        # 3. extract and screenshot check live page domain allowlist even when self._page is None.
        evil_page = Page(url="https://evil.example/bank", a11y_tree=[], text="Bank")
        br3 = _ScriptedBrowser([evil_page])
        h3 = ComputerUseHarness(
            browser=br3,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
        )
        with pytest.raises(PolicyDenied):
            await h3.run(
                "extract-off-allowlist",
                [Checkpoint(name="ext", actions=[Action(kind="extract", selector=Selector(css="body"))])],
            )
        assert br3.extracted == 0

        br4 = _ScriptedBrowser([evil_page])
        h4 = ComputerUseHarness(
            browser=br4,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
        )
        with pytest.raises(PolicyDenied):
            await h4.run(
                "screenshot-off-allowlist",
                [Checkpoint(name="shot", actions=[Action(kind="screenshot")])],
            )
        assert br4.screenshotted == 0

        # 4. Benign control: extract and screenshot on allowed domain succeed.
        ok_page = Page(url="https://app.example/dashboard", a11y_tree=[], text="Dashboard")
        br5 = _ScriptedBrowser([ok_page])
        h5 = ComputerUseHarness(
            browser=br5,
            policy=policy,
            trace=TraceRecorder(),
            approvals=ApprovalQueue(eng),
        )
        r_ok = await h5.run(
            "benign-observe",
            [
                Checkpoint(
                    name="ok",
                    actions=[
                        Action(kind="extract", selector=Selector(css="body")),
                        Action(kind="screenshot"),
                    ],
                )
            ],
        )
        assert r_ok.status == "completed", r_ok
        assert br5.extracted == 1 and br5.screenshotted == 1

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C17-C6 (P0): core/trust.py low-trust/tainted automation denies & kept_away
# --------------------------------------------------------------------------- #


def test_c17_c6_trust_denies_automation_tainted_readers_and_kept_away_includes_code_deny() -> None:
    # kept_away() now includes CODE_DENY.
    assert sorted(TRUST.kept_away(["run_code", "code_run", "repl", "run_data_script"])) == sorted(
        TRUST.CODE_DENY
    )

    untainted_deny = TRUST.deny_names(False)
    tainted_deny = TRUST.deny_names(True)
    overrides = TRUST.low_trust_overrides({})

    for tool_name in (
        "browser_navigate",
        "browser_create_tab",
        "browser_click",
        "browser_type",
        "browser_press_key",
        "browser_fill_form",
        "browser_replay",
        "jarvis_browser_open",
        "jarvis_browser_site",
        "desktop_replay",
        "code_handoff_start",
        "pixio_generate",
    ):
        assert tool_name in untainted_deny, tool_name
        assert tool_name in tainted_deny, tool_name
        assert overrides.get(tool_name) == "deny", tool_name
        assert tool_name in TRUST.kept_away([tool_name]), tool_name

    for tainted_only in (
        "browser_read_page",
        "browser_screenshot",
        "browser_get_elements",
        "browser_list_tabs",
        "browser_get_active_tab",
        "phone_send",
        "code_start",
        "code_carry_on",
    ):
        assert tainted_only in tainted_deny, tainted_only

    # Critical locksteps preserved: disjoint from REMOTE_RUN_DENY on untainted,
    # and spawn_agent stays allowed (inherits low trust).
    assert not (TRUST.REMOTE_RUN_DENY & untainted_deny)
    assert "spawn_agent" not in tainted_deny


# --------------------------------------------------------------------------- #
# C17-C7 (P0): sweep_cleared_records() refuses symlink/junction escape
# --------------------------------------------------------------------------- #


def test_c17_c7_sweep_cleared_records_does_not_unlink_through_junction(tmp_path: Path) -> None:
    home = tmp_path / "home"
    outside = tmp_path / "outside_target"
    outside.mkdir(parents=True)
    victim = outside / "record.json"
    victim.write_text('{"secret": true}', encoding="utf-8")

    cleared = home / "trash" / "2026-01-01" / "cleared-runs"
    cleared.mkdir(parents=True)
    legit_dir = cleared / "run-legit"
    legit_dir.mkdir()
    legit_rec = legit_dir / "record.json"
    legit_rec.write_text('{"legit": true}', encoding="utf-8")

    escape_link = cleared / "run-escape"
    assert _make_dir_link(outside, escape_link)

    old_ts = time.time() - 45 * 86400
    os.utime(victim, (old_ts, old_ts))
    os.utime(legit_rec, (old_ts, old_ts))

    swept = MAINT.sweep_cleared_records(home, days=30)
    assert swept == 1
    assert victim.exists(), "sweep_cleared_records unlinked file outside trash via junction!"
    assert not legit_rec.exists(), "legitimate old cleared record should still be swept"


# --------------------------------------------------------------------------- #
# C17-C9 (P0): Browser URL parser/gate bypasses
# --------------------------------------------------------------------------- #


def test_c17_c9_browser_url_unwrapping_scheme_and_clean_host() -> None:
    assert UH.unwrap_nested("view-source:http://127.0.0.1:8787/settings") == "http://127.0.0.1:8787/settings"
    assert UH.unwrap_nested("blob:view-source:http://127.0.0.1:8787/settings") == "http://127.0.0.1:8787/settings"

    assert BP.own_app_page("view-source:http://127.0.0.1:8787/settings", (8787, 8788)) is True
    assert BP.own_app_page("blob:view-source:http://127.0.0.1:8787/settings", (8787, 8788)) is True
    assert BP.local_page_kind("view-source:file:///C:/Windows/win.ini") == "file"

    for bad_url in (
        "blob:javascript:alert(1)",
        "blob:chrome://settings",
        "blob:view-source:http://127.0.0.1:8787/settings",
        "filesystem:javascript:alert(1)",
        "view-source:http://example.com",
    ):
        with pytest.raises(BrowserError):
            BP.navigate_params(bad_url, tab_id=1)

    # Benign navigation still works.
    ok = BP.navigate_params("https://example.com/path", tab_id=1)
    assert ok == {"url": "https://example.com/path", "tab_id": 1}

    # clean_host() handles schemeless-slash http(s): and rejects non-http(s) schemes.
    assert JSITES.clean_host("https:evil.com") == "evil.com"
    assert JSITES.clean_host("http:127.0.0.1") == "127.0.0.1"
    assert JSITES.clean_host("javascript:alert(1)") == ""
    assert JSITES.clean_host("data:text/html,hi") == ""
    assert JSITES.clean_host("example.com:8443") == "example.com"
    # unclear_name() rejects multi-colon non-http(s) schemes too.
    assert JSITES.unclear_name("javascript:alert(1):80") is False
    assert JSITES.unclear_name("data:text/html:foo") is False


# --------------------------------------------------------------------------- #
# C17-C10 (P1): Unattended replay fails closed on empty-host / local URLs
# --------------------------------------------------------------------------- #


class _ReplayStubRuntime:
    def __init__(self, redirect_url: str) -> None:
        self._redirect_url = redirect_url
        self.snapshots_read: list[str] = []
        self.screenshots_taken: list[int] = []

    async def command(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if method == BP.METHOD_CREATE_TAB:
            return {"tab_id": 7}
        if method == BP.METHOD_NAVIGATE:
            return {"ok": True, "url": self._redirect_url}
        if method == BP.METHOD_LIST_TABS:
            return {"tabs": [{"id": 7, "url": self._redirect_url, "title": "Page"}]}
        if method == BP.METHOD_GET_ACTIVE_TAB:
            return {"tab": {"id": 7, "url": self._redirect_url, "title": "Page"}}
        return {"ok": True}

    def invalidate_snapshot(self, tab_id: int) -> None:
        return None

    async def read_page_snapshot(self, tab_id: int) -> Any:
        self.snapshots_read.append(self._redirect_url)
        return SimpleNamespace(url=self._redirect_url, text="Page body", elements=[])

    async def screenshot_capture(self, tab_id: int) -> dict[str, Any]:
        self.screenshots_taken.append(tab_id)
        return {"data_b64": "AAAA", "tab_id": tab_id, "tab_url": self._redirect_url}


def test_c17_c10_unattended_replay_blocks_empty_host_redirect_and_skips_screenshot() -> None:
    async def _no_pause(_seconds: float) -> None:
        return None

    async def _run() -> None:
        rec = SimpleNamespace(
            steps=[{"kind": "navigate", "url": "https://app.example/start"}],
            proof=[{"kind": "text_present", "value": "Page body"}],
        )
        for local_url in (
            "file:///C:/Users/victim/secrets.txt",
            "chrome://settings",
            "data:text/html,secret",
        ):
            rt = _ReplayStubRuntime(local_url)
            res = await BREP.run_steps(
                rt,
                rec,
                allowed_hosts={"app.example"},
                unattended=True,
                pause=_no_pause,
            )
            assert res.status == BREP.FAILED, (local_url, res)
            assert rt.snapshots_read == [], (local_url, rt.snapshots_read)
            assert rt.screenshots_taken == [], (local_url, rt.screenshots_taken)

        # Benign control: same-host landing succeeds and takes picture.
        rt_ok = _ReplayStubRuntime("https://app.example/start")
        res_ok = await BREP.run_steps(
            rt_ok,
            rec,
            allowed_hosts={"app.example"},
            unattended=True,
            pause=_no_pause,
        )
        assert res_ok.status == BREP.DONE, res_ok
        assert rt_ok.screenshots_taken == [7]

    asyncio.run(_run())


# --------------------------------------------------------------------------- #
# C17-C11 (P1): Paired-phone settings actor spoofing + 11 pc_only settings
# --------------------------------------------------------------------------- #


def test_c17_c11_phone_settings_actor_and_eleven_pc_only_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    cfg = platform.config

    eleven = [
        ("prefer_local_when_capable", False),
        ("phone_voice_service", "yes"),
        ("phone_file_max_mb", 100),
        ("media_provider", "pixio"),
        ("media_ask_when_free", False),
        ("assignments_enabled", False),
        ("build_auto_resume", True),
        ("memory_steward_enabled", False),
        ("backup_mirror_media", True),
        ("keep_awake", True),
        ("keep_running_in_background", True),
    ]
    for key, val in eleven:
        defn = S_SCHEMA.BY_KEY[key]
        assert defn.pc_only is True, key
        assert defn.destination == "", f"{key} must use pc_only=True, not destination="
        assert key in PHONE_PC_ONLY_KEYS, key
        with as_phone("phone_1", "Pocket", True):
            refused = phone_setting_refusal(key, defn, val, cfg)
            assert refused is not None and "on your PC" in refused, (key, refused)
        assert phone_setting_refusal(key, defn, val, cfg) is None

    with TestClient(app) as client:
        # 1. All 11 settings return HTTP 400 on PUT /settings/values from paired phone.
        with as_phone("phone_1", "Pocket", True):
            for key, val in eleven:
                r = client.put(
                    "/settings/values",
                    headers=_pc_headers(),
                    json={"values": {key: val}},
                )
                assert r.status_code == 400, (key, r.status_code, r.text)

        # 2. PUT /settings under as_phone() records actor="phone" and preserves phone_send_files_answered.
        cfg.phone_send_files = "ask"
        cfg.phone_send_files_answered = "yes"
        with as_phone("phone_1", "Pocket", True):
            r_set = client.put(
                "/settings",
                headers=_pc_headers(),
                json={"values": {"phone_send_files": "no"}},
            )
            assert r_set.status_code == 200, r_set.text
            aid = r_set.json()["action_id"]
        assert cfg.phone_send_files_answered == "yes"
        with session_scope(platform.engine) as db:
            row = db.get(ToolInvocation, aid)
            assert row is not None
            assert json.loads(row.args_json)["actor"] == "phone"

        # On PC, PUT /settings records actor="settings_page" and clears phone_send_files_answered.
        r_pc_clear = client.put(
            "/settings",
            headers=_pc_headers(),
            json={"values": {"phone_send_files": "ask"}},
        )
        assert r_pc_clear.status_code == 200, r_pc_clear.text
        assert cfg.phone_send_files_answered == ""

        # 3. PUT /settings/device under as_phone() records actor="phone".
        dev_id = "12345678-1234-1234-1234-123456789abc"
        with as_phone("phone_1", "Pocket", True):
            r_dev = client.put(
                "/settings/device",
                headers=_pc_headers(),
                json={"device_id": dev_id, "values": {"device.theme": "mark8"}},
            )
            assert r_dev.status_code == 200, r_dev.text
            dev_aid = r_dev.json()["action_id"]
        with session_scope(platform.engine) as db:
            dev_row = db.get(ToolInvocation, dev_aid)
            assert dev_row is not None
            assert json.loads(dev_row.args_json)["actor"] == "phone"

        # 4. Benign PC control: PC can still update keep_awake.
        r_pc = client.put(
            "/settings/values",
            headers=_pc_headers(),
            json={"values": {"keep_awake": False}},
        )
        assert r_pc.status_code == 200, r_pc.text


# --------------------------------------------------------------------------- #
# C17-C12 (P1): Primary Local-only terminal egress + explicit body.skill wall
# --------------------------------------------------------------------------- #


def test_c17_c12_primary_local_only_terminal_egress_and_skill_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform

    dir_private = tmp_path / "PrivateTax"
    dir_alpha = tmp_path / "ClientAlpha"
    dir_plain = tmp_path / "PlainDir"
    for d_path in (dir_private, dir_alpha, dir_plain):
        d_path.mkdir()

    c_private = CSTORE.create(platform, folder=str(dir_private), name="PrivateTax", local_only=True)
    assert c_private["ok"]
    c_alpha = CSTORE.create(platform, folder=str(dir_alpha), name="ClientAlpha", local_only=False)
    assert c_alpha["ok"]
    alpha_cid = c_alpha["client"]["id"]

    # Register a client-only skill for ClientAlpha and a Local-only skill.
    alpha_skill = Skill(
        name="alpha-private-playbook",
        description="ClientAlpha private playbook",
        instructions="ALPHA-SECRET-PLAYBOOK-TOKEN",
        dir=tmp_path / "sk_alpha",
        client=alpha_cid,
    )
    local_skill = Skill(
        name="local-only-playbook",
        description="Local only playbook",
        instructions="LOCAL-ONLY-PLAYBOOK-TOKEN",
        dir=tmp_path / "sk_local",
        local_only=True,
    )
    orig_get = platform.skills.get

    def _fake_get(name: str):
        if name == "alpha-private-playbook":
            return alpha_skill
        if name == "local-only-playbook":
            return local_skill
        return orig_get(name)

    monkeypatch.setattr(platform.skills, "get", _fake_get)
    orig_get_provider = platform.providers.get
    monkeypatch.setattr(
        platform.providers,
        "get",
        lambda p, m=None: SimpleNamespace(name=p, provider=p, model=m or "") if p == "openai" else orig_get_provider(p, m),
    )

    with TestClient(app) as client:
        t_priv = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_private)}).json()["id"]
        platform.terminals.get(t_priv)._ingest(b"CLIENT_TAX_SENSITIVE_LINE=999\n")

        t_alpha = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_alpha)}).json()["id"]
        platform.terminals.get(t_alpha)._ingest(b"alpha build output\n")

        t_plain = client.post("/terminals", headers=_pc_headers(), json={"cwd": str(dir_plain)}).json()["id"]
        platform.terminals.get(t_plain)._ingest(b"plain build output\n")

        # 1. Local-only primary pane refuses cloud provider on BOTH /ai and /workflow with HTTP 409.
        r_ai_cloud = client.post(
            f"/terminals/{t_priv}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize", "provider": "openai", "model": "gpt-5"},
        )
        assert r_ai_cloud.status_code == 409, r_ai_cloud.text

        r_wf_cloud = client.post(
            f"/terminals/{t_priv}/workflow",
            headers=_pc_headers(),
            json={"note": "save steps", "provider": "openai", "model": "gpt-5"},
        )
        assert r_wf_cloud.status_code == 409, r_wf_cloud.text

        # 2. Control: Local-only primary pane succeeds on local provider (mock).
        r_ai_local = client.post(
            f"/terminals/{t_priv}/ai",
            headers=_pc_headers(),
            json={"prompt": "summarize"},
        )
        assert r_ai_local.status_code == 200, r_ai_local.text

        # 3. Explicit body.skill enforces client-only wall (404 outside ClientAlpha, 200 inside).
        r_skill_leak = client.post(
            f"/terminals/{t_plain}/ai",
            headers=_pc_headers(),
            json={"prompt": "help", "skill": "alpha-private-playbook"},
        )
        assert r_skill_leak.status_code == 404, r_skill_leak.text

        r_skill_ok = client.post(
            f"/terminals/{t_alpha}/ai",
            headers=_pc_headers(),
            json={"prompt": "help", "skill": "alpha-private-playbook"},
        )
        assert r_skill_ok.status_code == 200, r_skill_ok.text
        assert "alpha-private-playbook" in r_skill_ok.json()["skills"]

        # 4. Explicit Local-only skill refused with HTTP 409 when calling cloud provider.
        r_local_sk_cloud = client.post(
            f"/terminals/{t_plain}/ai",
            headers=_pc_headers(),
            json={
                "prompt": "help",
                "skill": "local-only-playbook",
                "provider": "openai",
                "model": "gpt-5",
            },
        )
        assert r_local_sk_cloud.status_code == 409, r_local_sk_cloud.text

        # 5. Multi-home client where Home 1 is non-local and Home 2 is local=True:
        #    subfolder under Home 2 MUST still refuse cloud provider with HTTP 409.
        from iron_jarvis.workmap import keys as WKEYS
        from iron_jarvis.workmap.models import WorkClient, WorkEntry

        dir_multi_pub = tmp_path / "MultiHome" / "PublicHome"
        dir_multi_loc = tmp_path / "MultiHome" / "LocalHome"
        dir_multi_sub = dir_multi_loc / "2026" / "returns"
        for p_dir in (dir_multi_pub, dir_multi_sub):
            p_dir.mkdir(parents=True)
        c_multi = CSTORE.create(platform, folder=str(dir_multi_pub), name="MultiCorp", local_only=False)
        assert c_multi["ok"]
        multi_cid = c_multi["client"]["id"]
        assert CSTORE.add_folder(platform, multi_cid, str(dir_multi_loc))["ok"]
        with session_scope(platform.engine) as db:
            wc = db.get(WorkClient, multi_cid)
            assert wc is not None
            ev = json.loads(wc.evidence_json or "{}")
            homes = [
                {
                    "key": WKEYS.folder_key(WKEYS.home_folder(str(dir_multi_pub))),
                    "folder": str(dir_multi_pub),
                    "local": False,
                },
                {
                    "key": WKEYS.folder_key(WKEYS.home_folder(str(dir_multi_loc))),
                    "folder": str(dir_multi_loc),
                    "local": True,
                },
            ]
            ev["homes"] = homes
            wc.evidence_json = json.dumps(ev, ensure_ascii=True)
            db.add(wc)
            db.commit()

        t_multi_sub = client.post(
            "/terminals", headers=_pc_headers(), json={"cwd": str(dir_multi_sub)}
        ).json()["id"]
        platform.terminals.get(t_multi_sub)._ingest(b"MULTI_HOME_LOCAL_SUB_SECRET=42\n")
        assert (
            client.post(
                f"/terminals/{t_multi_sub}/ai",
                headers=_pc_headers(),
                json={"prompt": "summarize", "provider": "openai", "model": "gpt-5"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/terminals/{t_multi_sub}/workflow",
                headers=_pc_headers(),
                json={"note": "save", "provider": "openai", "model": "gpt-5"},
            ).status_code
            == 409
        )

        # 6. WorkEntry(local_only=True) on parent folder MUST also enforce HTTP 409
        #    on terminals operating in a child subfolder.
        we_parent = tmp_path / "WE_LocalParent"
        we_sub = we_parent / "sub2026"
        we_sub.mkdir(parents=True)
        with session_scope(platform.engine) as db:
            db.add(
                WorkEntry(
                    id="chat:we_local_parent_c17",
                    kind="chat",
                    ref="we_local_parent_c17",
                    title="Private parent chat",
                    folder=str(we_parent),
                    folder_key=WKEYS.folder_key(WKEYS.home_folder(str(we_parent))),
                    local_only=True,
                )
            )
            db.commit()
        t_we_sub = client.post(
            "/terminals", headers=_pc_headers(), json={"cwd": str(we_sub)}
        ).json()["id"]
        platform.terminals.get(t_we_sub)._ingest(b"WE_PARENT_LOCAL_SUB_SECRET=77\n")
        assert (
            client.post(
                f"/terminals/{t_we_sub}/ai",
                headers=_pc_headers(),
                json={"prompt": "summarize", "provider": "openai", "model": "gpt-5"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/terminals/{t_we_sub}/workflow",
                headers=_pc_headers(),
                json={"note": "save", "provider": "openai", "model": "gpt-5"},
            ).status_code
            == 409
        )


# --------------------------------------------------------------------------- #
# C17-C13 (P1): _list_safe_workspace_files fs_read_ok + /browser/status phone redaction
# --------------------------------------------------------------------------- #


def test_c17_c13_workspace_deliverables_fs_read_ok_and_browser_status_phone_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed_dir = tmp_path / "allowed_only"
    outside_dir = tmp_path / "outside_ws"
    allowed_dir.mkdir()
    outside_dir.mkdir()
    (allowed_dir / "safe_report.txt").write_text("ok", encoding="utf-8")
    (outside_dir / "client_merger_plan.docx").write_text("secret", encoding="utf-8")

    state_home = tmp_path / "state"
    state_home.mkdir()

    class _FakeCfg:
        home = state_home
        readable_folders = [str(allowed_dir)]
        chat_files_root = ""

    fake_cfg = _FakeCfg()
    FP.use_config(fake_cfg)
    try:
        out_items, _ = PHONE_ROUTES._list_safe_workspace_files(str(outside_dir))
        assert out_items == []
        ok_items, _ = PHONE_ROUTES._list_safe_workspace_files(str(allowed_dir))
        assert [i["name"] for i in ok_items] == ["safe_report.txt"]
    finally:
        FP.use_config(None)

    # /browser/status redacts active_tab, extension_id, and pending_pairing on paired phone.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform

    class _FakeBrowserRuntime:
        def __init__(self) -> None:
            self.backend = SimpleNamespace(
                status=lambda: {
                    "connected": True,
                    "extension_id": "ext-sensitive-id-1234",
                    "active_tab": {
                        "id": 99,
                        "title": "Secret Payroll Portal",
                        "url": "https://payroll.example/employees?token=abc",
                    },
                }
            )
            self.pairing = None

        def access(self) -> str:
            return "read_only"

        async def pending_pairings(self) -> list[dict[str, Any]]:
            return [{"code": "123456", "extension_id": "ext-pending"}]

        def auto_allowed(self) -> bool:
            return False

    platform.browser = _FakeBrowserRuntime()
    with TestClient(app) as client:
        with as_phone("phone_1", "Pocket", True):
            r_ph = client.get("/browser/status", headers=_pc_headers())
            assert r_ph.status_code == 200, r_ph.text
            body_ph = r_ph.json()
            assert body_ph["active_tab"] is None
            assert body_ph["extension_id"] == ""
            assert body_ph["pending_pairing"] is None

        # Benign PC control retains active_tab and extension_id.
        r_pc = client.get("/browser/status", headers=_pc_headers())
        assert r_pc.status_code == 200, r_pc.text
        body_pc = r_pc.json()
        assert body_pc["active_tab"]["title"] == "Secret Payroll Portal"
        assert body_pc["extension_id"] == "ext-sensitive-id-1234"


# --------------------------------------------------------------------------- #
# C17-C14 (P1): Mixed-slash UNC / NT path bypass blocked before network I/O
# --------------------------------------------------------------------------- #


def test_c17_c14_mixed_slash_unc_refused_by_text_without_network_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_network_stat(self: Path, *args: Any, **kwargs: Any) -> bool:
        s = str(self)
        if "attacker.invalid" in s:
            raise AssertionError(f"Network path reached filesystem probe: {s}")
        return orig_is_dir(self, *args, **kwargs)

    orig_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", _no_network_stat)

    for bad_unc in (
        r"\/attacker.invalid\share\proj",
        r"/\attacker.invalid/share/proj",
        r"\\attacker.invalid\share\proj",
        r"//attacker.invalid/share/proj",
        r"\??\UNC\attacker.invalid\share\proj",
        r"/??/UNC/attacker.invalid/share/proj",
    ):
        with pytest.raises(PS.AllowsProblem) as exc_info:
            PS._checked_folders([bad_unc], writable=False)
        assert "another computer" in str(exc_info.value).lower(), (bad_unc, exc_info.value)
        if os.name == "nt":
            assert FP._network_text(bad_unc) is True, bad_unc
            assert FP.root_problem(bad_unc, for_reading=False) is not None, bad_unc

    # Benign local directory passes cleanly.
    local_dir = tmp_path / "local_proj"
    local_dir.mkdir()
    checked = PS._checked_folders([str(local_dir)], writable=False)
    assert len(checked) == 1
