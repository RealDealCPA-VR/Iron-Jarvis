"""Cycle 20 Track 20C security regression tests (C20-C1..C20-C15).

Offline, deterministic, zero bare sleeps, zero live-service touches, zero
secret-shaped literals, CRLF-normalized readers, and Windows+Linux portable
coverage.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PROXY_MJS = ROOT / "desktop" / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = ROOT / "desktop" / "vendor" / "iron-proxy" / "SOURCE.txt"
C20_JS_TEST = ROOT / "desktop" / "__tests__" / "c20-desktop-security.test.js"

pytestmark = [pytest.mark.timeout(120)]

INSTALL_TOKEN = "c20-devices-unit-test-install-token"


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a Windows NTFS junction (no admin needed) or POSIX dir symlink."""
    if sys.platform == "win32":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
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


# --------------------------------------------------------------------------- #
# C20-C1, C20-C2, C20-C6, C20-C7, C20-C8, C20-C15: desktop / iron-proxy / wake
# --------------------------------------------------------------------------- #


def test_c20_c1_c2_c6_iron_proxy_pure_lf_and_source_sha256() -> None:
    raw = PROXY_MJS.read_bytes()
    assert b"\r" not in raw, "iron-proxy.mjs must remain pure LF (0 CR bytes)"
    digest = hashlib.sha256(raw).hexdigest()
    src = PROXY_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.search(r"^sha256:\s*([0-9a-f]{64})$", src, re.M)
    assert m is not None and m.group(1) == digest
    assert b'if (sub === "adopt" && method === "POST")' in raw, "POST /iron/adopt must remain preserved"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_c20_desktop_security_js_suite() -> None:
    res = subprocess.run(
        ["node", "--test", str(C20_JS_TEST)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


# --------------------------------------------------------------------------- #
# C20-C3: browser/protocol.py own_app_page & local_page_kind block
#         IPv4-compatible, SIIT, NAT64, and Zone-ID IPv6 loopback URLs
# --------------------------------------------------------------------------- #


def test_c20_c3_browser_protocol_blocks_embedded_ipv4_and_zone_id_ipv6_loopback() -> None:
    from iron_jarvis.browser import protocol as P

    ports = {8787, 8788, 8789}
    hostile_urls = [
        "http://[::127.0.0.1]:8787/settings",
        "http://[::ffff:0:127.0.0.1]:8787/settings",
        "http://[64:ff9b::127.0.0.1]:8787/settings",
        "http://[64:ff9b:1::127.0.0.1]:8787/settings",
        "http://[64:ff9b:1:abcd::127.0.0.1]:8787/settings",
        "http://[::1%25lo]:8787/settings",
        "http://[::1%lo]:8787/settings",
        "http://[::ffff:0:0.0.0.0]:8787/settings",
        "view-source:http://[::1%25lo]:8787/settings",
        "http://[::ffff:0:127.0.0.1%25eth0]:8788/chat",
    ]
    for url in hostile_urls:
        assert P.own_app_page(url, ports) is True, f"own_app_page bypassed by {url}"
        assert P.local_page_kind(url) == "loopback", f"local_page_kind bypassed by {url}"

    # Direct helper checks.
    for host in (
        "::127.0.0.1",
        "::ffff:0:127.0.0.1",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::127.0.0.1",
        "::1%25lo",
        "::1%lo",
        "::ffff:0:0.0.0.0",
    ):
        assert P._loopback_host(host) is True, host

    # Positive controls: public IPv6 and public embedded IPv4 remain non-local.
    for public_url in (
        "https://example.com/settings",
        "http://[2001:db8::1]:8787/settings",
        "http://[64:ff9b::93.184.216.34]:8787/settings",
        "http://[::ffff:0:93.184.216.34]:8787/settings",
    ):
        assert P.own_app_page(public_url, ports) is False, public_url
        assert P.local_page_kind(public_url) == "", public_url


# --------------------------------------------------------------------------- #
# C20-C4: Paired-phone route census & refusal lockstep for 6 drifted routes
# --------------------------------------------------------------------------- #


async def test_c20_c4_paired_phone_blocks_6_drifted_routes_and_preserves_fresh_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.phone import allowed as A
    from iron_jarvis.phone import census
    from iron_jarvis.phone import presses as P
    from iron_jarvis.phone.door import PhoneDoor
    from tests._fakes import phone_pc_only as PIN

    refused_routes = [
        ("GET", "/build/sessions/{thread_id}/browser", "/api/build/sessions/th1/browser", None, "programs"),
        ("GET", "/build/sessions/{thread_id}/browser/shot", "/api/build/sessions/th1/browser/shot", None, "programs"),
        ("POST", "/mcp/servers/{name}/reload", "/api/mcp/servers/demo/reload", {}, "apps"),
        ("POST", "/mcp/servers/{name}/test", "/api/mcp/servers/demo/test", {}, "apps"),
        ("POST", "/mcp/import/preview", "/api/mcp/import/preview", {}, "apps"),
        ("POST", "/problem-reports/{fp}/send", "/api/problem-reports/fp1/send", {}, "programs"),
    ]
    for method, tpl, _api_path, _body, expected_cls in refused_routes:
        assert (method, tpl) not in census.ALLOWED, (method, tpl)
        ref = A.refusal_for(method, tpl)
        assert ref is not None and ref.key == expected_cls, (method, tpl, ref)
        assert "on your PC" in ref.words
        assert "brain" not in ref.words.lower()
        assert " — " not in ref.words and " – " not in ref.words
        assert PIN.PC_ONLY_ROUTES.get((method, tpl)) == expected_cls

    # Leap 11-b FRESH_ROUTES stay allowed.
    for rt in P.FRESH_ROUTES:
        assert rt in census.ALLOWED, rt
        assert A.refusal_for(*rt) is None, rt

    # Live PhoneDoor ASGI rejects all 6 with 403 phone_refused.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    door = PhoneDoor(app.state.platform, app)
    app.state.platform.phone_door = door
    transport = httpx.ASGITransport(app=door, client=("100.64.0.20", 51200))
    headers = {"Origin": "http://100.100.1.2:8789"}
    async with aclosing(
        httpx.AsyncClient(transport=transport, base_url="http://100.100.1.2:8789", follow_redirects=False)
    ) as client:
        code, _ = door.codes.make()
        pair = await client.post("/pair", data={"code": code, "name": "Pocket"}, headers=headers)
        assert pair.status_code == 303
        for method, _tpl, api_path, body, _cls in refused_routes:
            r = await client.request(method, api_path, headers=headers, json=body)
            assert r.status_code == 403, (method, api_path, r.status_code, r.text)
            assert r.json()["code"] == A.CODE


# --------------------------------------------------------------------------- #
# C20-C5: Paired-phone settings isolation for 9 PC-only keys
# --------------------------------------------------------------------------- #


def test_c20_c5_paired_phone_blocks_9_pc_only_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.phone.context import as_phone
    from iron_jarvis.settings import schema
    from iron_jarvis.settings.writer import PHONE_PC_ONLY_KEYS, phone_setting_refusal

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    plat = app.state.platform

    cases: list[tuple[str, Any]] = [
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

    with TestClient(app) as client:
        with as_phone("phone_c20_5", "Pocket", True):
            for key, val in cases:
                assert key in PHONE_PC_ONLY_KEYS, key
                defn = schema.get(key)
                # Guardrail: never attach destination= to non-URL/non-folder settings.
                assert defn.destination == "", key
                ref = phone_setting_refusal(key, defn, val, plat.config)
                assert ref is not None and "on your PC" in ref, (key, ref)
                r = client.put(
                    "/settings/values",
                    headers=_pc_headers(),
                    json={"values": {key: val}},
                )
                assert r.status_code == 400, (key, r.status_code, r.text)

        # Positive PC control: PC can still update ocr_enabled cleanly.
        r_pc = client.put(
            "/settings/values",
            headers=_pc_headers(),
            json={"values": {"ocr_enabled": False}},
        )
        assert r_pc.status_code == 200, r_pc.text


# --------------------------------------------------------------------------- #
# C20-C8: core/fs_policy.py blocks IPv4-compatible, SIIT, and NAT64 loopback
#         admin-share UNC paths
# --------------------------------------------------------------------------- #


def test_c20_c8_fs_policy_blocks_compat_siit_nat64_loopback_admin_shares() -> None:
    from iron_jarvis.core import fs_policy

    loopback_hosts = [
        "127.0.0.1",
        "::127.0.0.1",
        "0-0-0-0-0-0-7f00-0001.ipv6-literal.net",
        "::ffff:0:127.0.0.1",
        "0-0-0-0-ffff-0-7f00-0001.ipv6-literal.net",
        "::ffff:0:0.0.0.0",
        "0-0-0-0-ffff-0-0-0.ipv6-literal.net",
        "64:ff9b::127.0.0.1",
        "64-ff9b--7f00-1.ipv6-literal.net",
        "64:ff9b:1::127.0.0.1",
        "64-ff9b-1--7f00-1.ipv6-literal.net",
        "64:ff9b:1:abcd::127.0.0.1",
    ]
    for host in loopback_hosts:
        assert fs_policy._is_loopback_or_unspecified_host(host) is True, host
        unc = f"\\\\{host}\\C$\\Users\\test\\.ironjarvis\\secrets\\vault.db"
        if os.name == "nt":
            assert fs_policy._share_kind(unc) == "this_pc", (host, unc)
            assert fs_policy.is_protected_path(unc) is True, (host, unc)

    # Non-loopback controls stay False.
    for remote in (
        "::8.8.8.8",
        "::ffff:0:8.8.8.8",
        "64:ff9b::8.8.8.8",
        "64-ff9b--0808-0808.ipv6-literal.net",
        "2001:db8::1",
    ):
        assert fs_policy._is_loopback_or_unspecified_host(remote) is False, remote


# --------------------------------------------------------------------------- #
# C20-C9: computeruse/policy.py domain_allowed trailing-dot & blank entries
# --------------------------------------------------------------------------- #


def test_c20_c9_computeruse_domain_allowed_trailing_dot_and_blank_entries() -> None:
    from iron_jarvis.computeruse.policy import ComputerUsePolicy

    for bad_list in ([""], ["."], ["..."], [" . "], ["", "."]):
        pol = ComputerUsePolicy(domain_allowlist=bad_list)
        assert pol.domain_allowed("https://evil.com./phish") is False, bad_list
        assert pol.domain_allowed("https://evil.com/phish") is False, bad_list

    pol_ok = ComputerUsePolicy(domain_allowlist=["example.com"])
    assert pol_ok.domain_allowed("https://example.com./ok") is True
    assert pol_ok.domain_allowed("https://sub.example.com./ok") is True
    assert pol_ok.domain_allowed("https://notexample.com./no") is False

    pol_dotted = ComputerUsePolicy(domain_allowlist=[".example.com."])
    assert pol_dotted.domain_allowed("https://example.com/ok") is True
    assert pol_dotted.domain_allowed("https://sub.example.com./ok") is True


# --------------------------------------------------------------------------- #
# C20-C10: computeruse/browser.py fails closed on probe errors & reads
#          <label>, aria-labelledby, and title
# --------------------------------------------------------------------------- #


def test_c20_c10_computeruse_browser_type_fails_closed_and_reads_labels() -> None:
    from iron_jarvis.computeruse.base import PolicyDenied, Selector
    from iron_jarvis.computeruse.browser import (
        _FIELD_NODES_JS,
        _LIVE_FIELD_ATTRS_JS,
        PlaywrightBrowser,
    )

    filled: list[str] = []

    class _RaisingLocator:
        async def evaluate(self, _js: str) -> Any:
            raise RuntimeError("detached or cross-origin frame")

        async def fill(self, val: str) -> None:
            filled.append(val)

    class _NonDictLocator:
        async def evaluate(self, _js: str) -> Any:
            return None

        async def fill(self, val: str) -> None:
            filled.append(val)

    class _NoEvalLocator:
        async def fill(self, val: str) -> None:
            filled.append(val)

    class _AttrLocator:
        def __init__(self, attrs: dict[str, Any]) -> None:
            self._attrs = attrs

        async def evaluate(self, _js: str) -> dict[str, Any]:
            return dict(self._attrs)

        async def fill(self, val: str) -> None:
            filled.append(val)

    class _FakePage:
        url = "https://example.com/login"

        def __init__(self, loc: Any) -> None:
            self._loc = loc

        def locator(self, _css: str) -> Any:
            return self._loc

        async def inner_text(self, _sel: str) -> str:
            return ""

        async def evaluate(self, _js: str) -> list[dict[str, Any]]:
            return []

        @property
        def accessibility(self) -> Any:
            async def snapshot() -> dict[str, Any]:
                return {}

            return SimpleNamespace(snapshot=snapshot)

    browser = PlaywrightBrowser()

    # 1. Fail closed when evaluate raises, returns non-dict, or is absent.
    for bad_loc in (_RaisingLocator(), _NonDictLocator(), _NoEvalLocator()):
        browser._page = _FakePage(bad_loc)
        with pytest.raises(PolicyDenied):
            asyncio.run(browser.type(Selector(css="#pwd"), "test-input-val", allow_sensitive=False))
    assert filled == []

    # 2. Sensitive label / title attributes are detected and blocked.
    assert PlaywrightBrowser._attrs_sensitive({"type": "text", "label": "Password"}) is True
    assert PlaywrightBrowser._attrs_sensitive({"type": "text", "title": "Credit Card Number"}) is True
    assert PlaywrightBrowser._attrs_sensitive({"type": "text", "label": "Search query"}) is False

    for sens_attrs in (
        {"type": "text", "label": "Password"},
        {"type": "text", "title": "Social Security Number"},
    ):
        browser._page = _FakePage(_AttrLocator(sens_attrs))
        with pytest.raises(PolicyDenied):
            asyncio.run(browser.type(Selector(css="#f1"), "test-input-val", allow_sensitive=False))
    assert filled == []

    # 3. Positive controls: benign probed field fills; explicit allow_sensitive=True bypasses probe block.
    browser._page = _FakePage(_AttrLocator({"type": "text", "label": "City"}))
    asyncio.run(browser.type(Selector(css="#city"), "Austin", allow_sensitive=False))
    assert filled == ["Austin"]

    browser._page = _FakePage(_RaisingLocator())
    asyncio.run(browser.type(Selector(css="#pwd"), "approved-val", allow_sensitive=True))
    assert filled == ["Austin", "approved-val"]

    # 4. ComputerUsePolicy.classify(), check(), and escalate_browser() flag neutral aria-label
    #    when snapshot node carries sensitive `label` or `title` (from _FIELD_NODES_JS).
    from iron_jarvis.computeruse.base import Action, Page
    from iron_jarvis.computeruse.policy import ComputerUsePolicy, escalate_browser
    from iron_jarvis.tools.base import RiskClass

    pol = ComputerUsePolicy(enabled=True, domain_allowlist=["example.com"], action_allowlist=["type"])
    for field_row in (
        {"role": "textbox", "name": "Enter here", "type": "text", "label": "Password", "title": "", "css": "#f1", "field": True},
        {"role": "textbox", "name": "Enter here", "type": "text", "label": "", "title": "Credit_Card", "css": "#f1", "field": True},
        {"role": "textbox", "name": "Enter here", "type": "text", "label": "", "title": "Social Security Number", "css": "#f1", "field": True},
    ):
        pg = Page(url="https://example.com/form", a11y_tree=[field_row])
        act = Action(kind="type", selector=Selector(css="#f1"), value="abc")
        verdict = pol.classify(act, pg)
        assert verdict["sensitive"] is True, (field_row, verdict)
        dec = pol.check(act, pg)
        assert dec.allowed is True and dec.requires_approval is True, (field_row, dec)
        esc = escalate_browser(RiskClass.PAGE_ACTION, act, pg, target_label="Enter here", policy=pol)
        assert esc.requires_approval is True, (field_row, esc)

    benign_pg = Page(
        url="https://example.com/form",
        a11y_tree=[
            {"role": "textbox", "name": "Enter here", "type": "text", "label": "City", "title": "Home city", "css": "#city", "field": True}
        ],
    )
    benign_act = Action(kind="type", selector=Selector(css="#city"), value="Austin")
    assert pol.classify(benign_act, benign_pg)["sensitive"] is False
    benign_dec = pol.check(benign_act, benign_pg)
    assert benign_dec.allowed is True and benign_dec.requires_approval is False

    # 5. Verify _LIVE_FIELD_ATTRS_JS and _FIELD_NODES_JS actually extract <label>, closest('label'),
    #    aria-labelledby, and title under Node.
    if shutil.which("node") is not None:
        probe_js = (
            f"const liveFn = {_LIVE_FIELD_ATTRS_JS};\n"
            f"const nodesFn = {_FIELD_NODES_JS};\n"
            "global.document = {\n"
            "  getElementById(id) { return id === 'lbl1' ? { innerText: 'Bank PIN' } : null; },\n"
            "  querySelectorAll() { return [el]; },\n"
            "};\n"
            "const el = {\n"
            "  labels: [{ innerText: 'Account Password' }],\n"
            "  closest(s) { return s === 'label' ? { innerText: 'Wrapper Label' } : null; },\n"
            "  getAttribute(k) {\n"
            "    const m = { type: 'text', id: 'f_in', 'aria-labelledby': 'lbl1', title: 'Secret Title' };\n"
            "    return m[k] || '';\n"
            "  },\n"
            "};\n"
            "console.log(JSON.stringify({ live: liveFn(el), nodes: nodesFn() }));\n"
        )
        res = subprocess.run(["node", "-e", probe_js], capture_output=True, text=True, timeout=30)
        assert res.returncode == 0, res.stderr
        parsed = json.loads(res.stdout)
        assert "Account Password" in parsed["live"]["label"]
        assert "Wrapper Label" in parsed["live"]["label"]
        assert "Bank PIN" in parsed["live"]["label"]
        assert parsed["live"]["title"] == "Secret Title"
        assert "Account Password" in parsed["nodes"][0]["label"]
        assert parsed["nodes"][0]["title"] == "Secret Title"


# --------------------------------------------------------------------------- #
# C20-C11: browser/downloads.py moved() validation & entries() junction guard
# --------------------------------------------------------------------------- #


def test_c20_c11_download_ledger_moved_and_entries_security(tmp_path: Path) -> None:
    from iron_jarvis.browser.downloads import DownloadLedger
    from iron_jarvis.core import fs_policy

    home = tmp_path / ".ironjarvis"
    secrets_dir = home / "secrets"
    secrets_dir.mkdir(parents=True)
    fs_policy.register_protected_root(secrets_dir)

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    doc = dl_dir / "report.pdf"
    doc.write_bytes(b"%PDF-1.4 test")

    ledger = DownloadLedger(home)
    rec = ledger.record({"local_path": str(doc), "final_url": "https://example.test/report.pdf"})
    assert rec is not None
    dl_id = rec["id"]

    # 1. moved() refuses UNC, device, protected secrets, ADS, and relative paths.
    unsafe_targets = [
        r"\\198.51.100.1\share\evil.exe",
        r"\/198.51.100.1\share\evil.exe",
        r"\??\UNC\198.51.100.1\share\evil.exe",
        str(secrets_dir / "vault.key"),
        str(dl_dir / "report.pdf:hidden"),
        "relative/report.pdf",
    ]
    for bad in unsafe_targets:
        with pytest.raises(ValueError):
            ledger.moved(dl_id, bad)
    assert ledger.entries()[0]["path"] == str(doc)

    # 2. Replacing a recorded download folder with a junction/symlink makes entries() report exists=False.
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "report.pdf").write_bytes(b"outside-secret")
    shutil.rmtree(dl_dir)
    if _make_dir_link(dl_dir, outside):
        try:
            rows = ledger.entries()
            assert rows[0]["exists"] is False, "entries() must not follow junction/symlink"
            # moved() also refuses moving into the junctioned directory.
            with pytest.raises(ValueError):
                ledger.moved(dl_id, str(dl_dir / "other.pdf"))
        finally:
            _remove_dir_link(dl_dir)

    # 3. Positive control: moving to a genuine local folder succeeds and reports exists=True.
    dest_dir = tmp_path / "moved_ok"
    dest_dir.mkdir()
    dest_file = dest_dir / "renamed.pdf"
    dest_file.write_bytes(b"%PDF-1.4 moved")
    ledger.moved(dl_id, str(dest_file))
    rows_ok = ledger.entries()
    assert rows_ok[0]["path"] == str(dest_file)
    assert rows_ok[0]["exists"] is True


# --------------------------------------------------------------------------- #
# C20-C12: settings/writer.py & settings/schema.py reject UNC/device/NUL paths
#          across 9 path settings without triggering Path.resolve() SMB probes
# --------------------------------------------------------------------------- #


def test_c20_c12_settings_reject_unc_device_paths_without_resolve_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.settings.writer import SettingError

    app = create_app(str(tmp_path / "home"))
    writer = app.state.platform.config_writer

    resolved_targets: list[str] = []
    real_resolve = Path.resolve

    def spy_resolve(self: Path, strict: bool = False) -> Path:
        resolved_targets.append(str(self))
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", spy_resolve)

    hostile_unc_paths = [
        r"\\198.51.100.9\share\repo",
        r"\/198.51.100.9\share\repo",
        "//198.51.100.9/share/repo",
        r"\??\UNC\198.51.100.9\share\repo",
        r"\\?\UNC\198.51.100.9\share\repo",
        "/??/198.51.100.9/share/repo",
        "C:\\ok\x00evil",
    ]
    string_keys = (
        "self_dev_root",
        "obsidian_vault",
        "chat_files_root",
        "pi_sessions_dir",
        "opencode_data_dir",
        "voice_vosk_model_path",
    )
    list_keys = (
        "extra_skill_paths",
        "nightly_test_folders",
        "search_roots",
    )

    for bad in hostile_unc_paths:
        for k in string_keys:
            with pytest.raises(SettingError):
                writer._validate({k: bad}, device_id="", restoring=False)
        for k in list_keys:
            with pytest.raises(SettingError):
                writer._validate({k: [bad]}, device_id="", restoring=False)

    # Zero Path.resolve() calls may touch any hostile UNC/device path!
    bad_resolves = [p for p in resolved_targets if "198.51.100.9" in p or p.startswith(("\\\\", "//", "\\??\\", "/??/"))]
    assert bad_resolves == [], f"Path.resolve() probed UNC/device paths: {bad_resolves}"

    # Legacy preservation: restoring=True or unchanged prior value does not crash old configs.
    app.state.platform.config.obsidian_vault = r"\\198.51.100.9\legacy"
    unchanged = writer._validate({"obsidian_vault": r"\\198.51.100.9\legacy"}, device_id="", restoring=False)
    assert unchanged["obsidian_vault"] == r"\\198.51.100.9\legacy"
    restored = writer._validate({"obsidian_vault": r"\\198.51.100.9\old"}, device_id="", restoring=True)
    assert restored["obsidian_vault"] == r"\\198.51.100.9\old"

    # Positive control: genuine local folders validate cleanly.
    local_dir = tmp_path / "local_vault"
    local_dir.mkdir()
    ok = writer._validate(
        {"obsidian_vault": str(local_dir), "search_roots": [str(local_dir)]},
        device_id="",
        restoring=False,
    )
    assert ok["obsidian_vault"] == str(local_dir)
    assert ok["search_roots"] == [str(local_dir)]


# --------------------------------------------------------------------------- #
# C20-C13: maintenance.py _walk_dir / _walk_rest / mirror_status ignore
#          junctions and symlinks
# --------------------------------------------------------------------------- #


def test_c20_c13_maintenance_walk_and_mirror_status_ignore_junctions_and_symlinks(
    tmp_path: Path,
) -> None:
    from iron_jarvis import maintenance as M

    home = tmp_path / "home"
    backups = home / M.BACKUP_DIRNAME
    backups.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "huge.bin"
    outside_file.write_bytes(b"X" * 4096)

    # Real local file in backups and in top-level "rest" dir (positive control).
    real_backup = backups / "ok.tar.gz"
    real_backup.write_bytes(b"B" * 128)
    real_misc = home / "misc"
    real_misc.mkdir()
    (real_misc / "note.txt").write_bytes(b"N" * 64)

    escape_backup = backups / "escape_junc"
    escape_rest = home / "escape_rest_junc"
    mirror_junc = tmp_path / "mirror_junc"

    linked_backup = _make_dir_link(escape_backup, outside)
    linked_rest = _make_dir_link(escape_rest, outside)
    linked_mirror = _make_dir_link(mirror_junc, outside)
    try:
        # 1. _walk_dir ignores junctioned/symlinked subdirectory.
        b_files, b_bytes, _ = M._walk_dir(backups)
        assert (b_files, b_bytes) == (1, 128), (b_files, b_bytes)

        # Also when root itself is a junction/symlink.
        if linked_backup:
            assert M._walk_dir(escape_backup) == (0, 0, 0.0)

        # 2. _walk_rest ignores junctioned/symlinked subdirectory under home.
        skip = {d for _, d in M._REPORT_DIRS}
        r_files, r_bytes, _ = M._walk_rest(home, skip)
        assert (r_files, r_bytes) == (1, 64), (r_files, r_bytes)

        # 3. File symlink inside backups is ignored (POSIX or Windows with symlink privs).
        file_link = backups / "file_link.bin"
        try:
            os.symlink(outside_file, file_link)
            has_file_link = True
        except OSError:
            has_file_link = False
        if has_file_link:
            try:
                assert M._walk_dir(backups)[:2] == (1, 128)
            finally:
                file_link.unlink(missing_ok=True)

        # 4. mirror_status reports missing=True for junctioned/symlinked mirror dir.
        if linked_mirror:
            cfg = SimpleNamespace(backup_mirror_dir=str(mirror_junc), backup_mirror_media=True)
            st = M.mirror_status(home, cfg)
            assert st["configured"] is True
            assert st["missing"] is True, st

        # Positive control: genuine local mirror dir reports missing=False.
        good_mirror = tmp_path / "real_mirror"
        good_mirror.mkdir()
        st_ok = M.mirror_status(home, SimpleNamespace(backup_mirror_dir=str(good_mirror), backup_mirror_media=True))
        assert st_ok["missing"] is False
    finally:
        if linked_backup:
            _remove_dir_link(escape_backup)
        if linked_rest:
            _remove_dir_link(escape_rest)
        if linked_mirror:
            _remove_dir_link(mirror_junc)


# --------------------------------------------------------------------------- #
# C20-C14: ai_clis.launch_line blocks CWD hijack / UNC probing and
#          shells._pwsh_candidates rejects drive-relative PATH entries
# --------------------------------------------------------------------------- #


def test_c20_c14_ai_clis_launch_line_and_shells_pwsh_candidates_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.providers import cli_detect
    from iron_jarvis.terminals import ai_clis, shells

    # 1. ai_clis.launch_line must NOT resolve CWD decoy `ollama.cmd` or UNC PATH.
    untrusted_cwd = tmp_path / "untrusted_cwd"
    untrusted_cwd.mkdir()
    if os.name == "nt":
        (untrusted_cwd / "ollama.cmd").write_text("@echo off\r\necho HIJACKED\r\n", encoding="utf-8")
    else:
        decoy = untrusted_cwd / "ollama"
        decoy.write_text("#!/bin/sh\necho HIJACKED\n", encoding="utf-8")
        decoy.chmod(0o755)

    monkeypatch.chdir(untrusted_cwd)
    monkeypatch.setattr(ai_clis, "_extra_bin_dirs", lambda: [])
    # Never join Windows C: entries into PATH when os.pathsep == ":" (Linux portability).
    if os.name == "nt":
        nonexistent_path = os.pathsep.join([str(tmp_path / "missing_dir"), r"\\192.0.2.99\share", "."])
    else:
        nonexistent_path = os.pathsep.join([str(tmp_path / "missing_dir"), ".", "rel/bin"])
    monkeypatch.setenv("PATH", nonexistent_path)

    installed_ollama = str(tmp_path / "installed_ollama" / ("ollama.exe" if os.name == "nt" else "ollama"))
    monkeypatch.setattr(cli_detect, "_ollama_binary", lambda: installed_ollama)

    starter = ai_clis.launch_entry("ollama-starter")
    assert starter is not None
    line = ai_clis.launch_line(starter, "pwsh")
    assert installed_ollama in line, f"launch_line fell for CWD decoy instead of _installed_program: {line}"

    # Positive control: explicit absolute local PATH dir resolves bare command cleanly.
    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()
    if os.name == "nt":
        (safe_bin / "ollama.exe").write_bytes(b"MZ")
    else:
        ok_bin = safe_bin / "ollama"
        ok_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        ok_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(safe_bin))
    assert ai_clis.launch_line(starter, "pwsh") == starter["command"]

    # 2. shells._pwsh_candidates rejects drive-relative PATH and ProgramFiles entries on Windows.
    pwsh_dir = tmp_path / "pwsh_bin"
    pwsh_dir.mkdir()
    (pwsh_dir / "pwsh.exe").write_bytes(b"MZ")
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramW6432", raising=False)

    if os.name == "nt":
        # Strip drive letter `X:` to form a drive-relative path `\Users\...\pwsh_bin`.
        drive_rel = "\\" + str(pwsh_dir.relative_to(pwsh_dir.anchor))
        assert os.path.isabs(drive_rel) is True  # Python 3.12 quirk that caused C20-C14
        monkeypatch.setenv("PATH", drive_rel)
        assert shells._pwsh_candidates() == [], f"Drive-relative PATH must be rejected: {drive_rel}"

        # Drive-relative ProgramFiles also rejected.
        pf_root = tmp_path / "pf"
        (pf_root / "PowerShell" / "7").mkdir(parents=True)
        (pf_root / "PowerShell" / "7" / "pwsh.exe").write_bytes(b"MZ")
        pf_drive_rel = "\\" + str(pf_root.relative_to(pf_root.anchor))
        monkeypatch.setenv("PATH", "")
        monkeypatch.setenv("ProgramFiles", pf_drive_rel)
        assert shells._pwsh_candidates() == []

        # Positive control: explicit drive-anchored PATH finds pwsh.exe cleanly.
        monkeypatch.delenv("ProgramFiles", raising=False)
        monkeypatch.setenv("PATH", str(pwsh_dir))
        assert shells._pwsh_candidates() == [str(pwsh_dir / "pwsh.exe")]
    else:
        # On POSIX, relative & UNC entries are rejected while absolute POSIX dir passes.
        monkeypatch.setenv("PATH", os.pathsep.join([".", "rel/bin", r"\\192.0.2.99\share"]))
        assert shells._pwsh_candidates() == []
        monkeypatch.setenv("PATH", str(pwsh_dir))
        assert shells._pwsh_candidates() == [str(pwsh_dir / "pwsh.exe")]
