"""Stage 2 cross-track wire integration tests (`feat/c14-v1820`).

Verifies live cross-track seams across all four merged Cycle 14 Stage 1 tracks
on the combined branch:

- Track 14A (`work/c14-ext`, C14-A1..C14-A15): Pixio `returns_untrusted_content`,
  low-trust/tainted turn refusal, and pre-`is_file()` media/fs_policy/Client Wall
  check order in `media/pixio_http.py` wired through `POST /creative/publish`;
  top-down link-chain & `in_work=True` protected-folder policy in
  `tools/download_tools.py`; `kits/door.py` memory_base & web-service SSRF/port
  validation; `harness/preview.py` + `harness/page_browser.py` + `kits/screens.py`
  non-canonical IPv4 IMDS & control-plane port enforcement.
- Track 14B (`work/c14-models`, C14-B1..C14-B15): OOXML OLE2 embedded
  FlateDecode PDF fail-closed redaction, PDF `Name` destinations & `/Names`
  `/Kids` `/Limits` scrubbing, PDF embedded ZIP truncation fail-closed,
  LTM Local-only & Client Wall enforcement in `LongTermMemory`/`LTMAppendTool`/
  `SSHBrainConnector`/`CloudDriveConnector`, `validate_ssh_source` SSRF/`~`
  validation, `data_sandbox` `mmap` block, Excel `DDB()` huge-period O(1) &
  `"Nan"`/`"Inf"` criteria, `OpenAI`/`Google` malformed SSE resilience,
  `POST /documents/workfolder` pre-resolve UNC refusal,
  `POST /integrations/{iid}/configure` nested secret refusal, and
  `POST /comm/telegram/detect-chat` malformed payload handling.
- Track 14C (`work/c14-devices`, C14-C1..C14-C14): `browser/extension_backend.py`
  + `browser/downloads.py` top-down link/ADS/protected download allowlist chain;
  live `PhoneDoor` HTTP 403 refusal on moved PC-only routes + `PUT /settings`
  PC-only keys without polluting `access_summary`; `GET /ltm/browse` secret
  redaction + phone relative `ref`; Iron-Proxy `--require-auth-for-models` +
  `iron-proxy.mjs` pure-LF & `SOURCE.txt` SHA-256 + `c14-desktop-security.test.js`;
  duplicate `Host`/`Origin` refusal; `detections/rules.py` quote-heredoc &
  line-continuation detection; `core/auto_approve.py` workspace RCE refusals;
  `core/fs_policy.py` ADS/loopback UNC refusal; `maintenance.create_backup`
  excluding `token.txt` & `phone/`.
- Track 14D (`work/c14-ux`, C14-D1..C14-D14): static hygiene checks (`lib/api.ts`
  and `lib/useChatStream.ts` untouched, zero `<div>` inside `<ErrorNote>`, zero
  user-visible spaced em/en dashes in added copy, `C14-D1`..`C14-D14` markers)
  and CI-safe Chrome add-on `.gitignore` / `git ls-files` hygiene.

CI portability guarantees:
- Zero live services, zero real keys, zero secret-shaped literals, zero bare
  sleeps, Windows + Linux portable.
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never assumes `PosixPath(r"\\...")` is absolute.
- Never asserts `not (ADDON_DIR / "node_modules").exists()` or
  `not (ADDON_DIR / "dist").exists()` because `release.yml` installs
  `extensions/chrome/node_modules` before pytest.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis import maintenance
from iron_jarvis.core import fs_policy
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.models import Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import census as phone_census
from iron_jarvis.phone import devices as phone_devices
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.providers import egress
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.clients import wall
from tests._fakes import phone_pc_only as PIN

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
MAIN_JS = DESKTOP_DIR / "main.js"
PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"
DESKTOP_C14_TEST = DESKTOP_DIR / "__tests__" / "c14-desktop-security.test.js"

BASE_V1819_1_COMMIT = "6a0d24a4e4e0746d1dfd43bdf26d53cc68999f91"
TRACK_14D_COMMIT = "650876f225dddd1808e1bc9cf4a20d10b6e3bf71"

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

_PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)
_SSN_A = "123-45-6789"
_SSN_B = "234-56-7890"


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _synth_anthropic_key() -> str:
    return "sk" + "-ant-" + "api03-" + "DEMOKEYC14WIRE1234567890ABCD"


def _synth_ghp_token() -> str:
    return "gh" + "p_" + ("a" * 36)


def _synth_tg_token() -> str:
    return "12345678:" + "AA" + ("x" * 33)


def _seed_clients(platform: Any, tmp_path: Path) -> tuple[Path, str, Path, str]:
    acme_dir = tmp_path / "Clients" / "Acme LLP"
    beta_dir = tmp_path / "Clients" / "Beta Corp"
    acme_dir.mkdir(parents=True, exist_ok=True)
    beta_dir.mkdir(parents=True, exist_ok=True)
    acme_id = client_store.create(platform, folder=str(acme_dir), name="Acme LLP")["client"]["id"]
    beta_id = client_store.create(platform, folder=str(beta_dir), name="Beta Corp")["client"]["id"]
    wall.forget_real_folders()
    return acme_dir, acme_id, beta_dir, beta_id


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a directory junction (Windows, non-admin) or directory symlink (POSIX)."""
    if os.name == "nt":
        cp = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return cp.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def _make_flatedecode_pdf_bytes(text: str) -> bytes:
    pikepdf = pytest.importorskip("pikepdf")
    pdf = pikepdf.Pdf.new()
    page = pikepdf.Dictionary(
        Type=pikepdf.Name("/Page"),
        MediaBox=pikepdf.Array([0, 0, 612, 792]),
        Resources=pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
        ),
    )
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    page["/Contents"] = pdf.make_stream(
        f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET\n".encode("latin-1", errors="replace")
    )
    pdf.pages.append(pikepdf.Page(page))
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    return buf.getvalue()


def _make_ole2_cfbf(streams: dict[str, bytes]) -> bytes:
    """Minimal MS-CFB v3 container (regular FAT + MiniFAT) for offline OLE2 tests."""
    sector_size = 512
    mini_sector_size = 64
    mini_cutoff = 4096
    endofchain = 0xFFFFFFFE
    freesect = 0xFFFFFFFF
    fatsect = 0xFFFFFFFD

    mini_chunks: list[bytes] = []
    minifat: list[int] = []
    stream_meta: list[tuple[str, int, int]] = []
    reg_sectors: list[bytes] = []
    fat: dict[int, int] = {}

    def _alloc_reg(raw: bytes) -> int:
        if not raw:
            return endofchain
        n_sects = (len(raw) + sector_size - 1) // sector_size
        start = 2 + len(reg_sectors)
        for i in range(n_sects):
            chunk = raw[i * sector_size : (i + 1) * sector_size]
            if len(chunk) < sector_size:
                chunk += b"\x00" * (sector_size - len(chunk))
            sid = 2 + len(reg_sectors)
            reg_sectors.append(chunk)
            fat[sid] = (sid + 1) if i + 1 < n_sects else endofchain
        return start

    for name, data in streams.items():
        if 0 < len(data) < mini_cutoff:
            n_mini = (len(data) + mini_sector_size - 1) // mini_sector_size
            mstart = len(mini_chunks)
            for i in range(n_mini):
                chunk = data[i * mini_sector_size : (i + 1) * mini_sector_size]
                if len(chunk) < mini_sector_size:
                    chunk += b"\x00" * (mini_sector_size - len(chunk))
                msid = len(mini_chunks)
                mini_chunks.append(chunk)
                minifat.append((msid + 1) if i + 1 < n_mini else endofchain)
            stream_meta.append((name, mstart, len(data)))
        else:
            stream_meta.append((name, _alloc_reg(data), len(data)))

    mini_bytes = b"".join(mini_chunks)
    root_start = _alloc_reg(mini_bytes) if mini_bytes else endofchain
    first_mf = endofchain
    num_mf = 0
    if minifat:
        mf_raw = struct.pack(f"<{len(minifat)}I", *minifat)
        first_mf = _alloc_reg(mf_raw)
        num_mf = (len(mf_raw) + sector_size - 1) // sector_size

    def _dir_entry(name: str, obj_type: int, start_sect: int, size: int) -> bytes:
        enc = (name + "\x00").encode("utf-16-le")
        buf = bytearray(128)
        buf[0 : len(enc)] = enc
        struct.pack_into("<H", buf, 64, len(enc))
        buf[66] = obj_type
        buf[67] = 1
        struct.pack_into("<III", buf, 68, freesect, freesect, freesect)
        struct.pack_into("<II", buf, 116, start_sect, size)
        return bytes(buf)

    dir_raw = b"".join(
        [_dir_entry("Root Entry", 5, root_start, len(mini_bytes))]
        + [_dir_entry(n, 2, s, sz) for n, s, sz in stream_meta]
    )
    dir_sector = dir_raw + b"\x00" * (sector_size - len(dir_raw))

    fat[0] = fatsect
    fat[1] = endofchain
    fat_entries = [freesect] * (sector_size // 4)
    for k, v in fat.items():
        fat_entries[k] = v
    fat_sector = struct.pack(f"<{len(fat_entries)}I", *fat_entries)

    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HH", header, 24, 0x003E, 0x0003)
    struct.pack_into("<HHH", header, 28, 0xFFFE, 9, 6)
    struct.pack_into("<I", header, 44, 1)
    struct.pack_into("<I", header, 48, 1)
    struct.pack_into("<I", header, 56, mini_cutoff)
    struct.pack_into("<I", header, 60, first_mf)
    struct.pack_into("<I", header, 64, num_mf)
    struct.pack_into("<I", header, 68, endofchain)
    struct.pack_into("<I", header, 72, 0)
    struct.pack_into("<109I", header, 76, *([0] + [freesect] * 108))
    return bytes(header) + fat_sector + dir_sector + b"".join(reg_sectors)


def _add_zip_parts(zip_path: Path, extra: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(str(zip_path), "r") as zin, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            if info.filename not in extra:
                zout.writestr(info, zin.read(info))
        for name, data in extra.items():
            zout.writestr(name, data)
    zip_path.write_bytes(buf.getvalue())


def _attach_file_to_pdf(pdf_path: Path, filename: str, payload: bytes) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(pdf_path), allow_overwriting_input=True) as pdf:
        stream = pdf.make_stream(payload)
        stream[pikepdf.Name("/Type")] = pikepdf.Name("/EmbeddedFile")
        fs = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Filespec"),
                F=pikepdf.String(filename),
                EF=pikepdf.Dictionary(F=stream),
            )
        )
        pdf.Root[pikepdf.Name("/Names")] = pikepdf.Dictionary(
            EmbeddedFiles=pikepdf.Dictionary(
                Names=pikepdf.Array([pikepdf.String(filename), fs])
            )
        )
        pdf.save(str(pdf_path))


# =========================================================================== #
# 1. Track 14A + Creative Publish Seam:
#    C14-A4 (pixio_http.local_upload_problem pre-is_file() order + Pixio tools
#    trust/untrusted gates) wired through live POST /creative/publish
# =========================================================================== #


def test_c14_wire_pixio_pre_isfile_and_creative_publish_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.trust import TRUST_LOW, turn_trust_scope
    from iron_jarvis.media.pixio_http import local_upload_problem
    from iron_jarvis.tools.pixio import PixioGenerateTool, PixioUploadTool, pixio_tools

    root = tmp_path / "root"
    pub_dir = tmp_path / "public"
    pub_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PIXIO_API_KEY", "demo-pixio-val-c14wire")
    monkeypatch.setenv("IRONJARVIS_TOKEN", "demo-daemon-tok-c14wire")

    app = create_app(str(root))
    plat = app.state.platform
    try:
        # All 5 Pixio tools MUST mark remote payloads untrusted.
        tools_list = pixio_tools(key_resolver=lambda: "demo-pixio-val-c14wire")
        assert len(tools_list) == 5
        assert all(getattr(t, "returns_untrusted_content", False) is True for t in tools_list)

        # Low-trust / tainted turn + persisted TRUST_LOW session block generate & upload with 0 HTTP calls.
        http_calls: list[str] = []

        def _fail_http(*_a: Any, **_k: Any) -> Any:
            http_calls.append("called")
            raise AssertionError("HTTP must not be reached on low-trust/tainted turn")

        gen_tool = PixioGenerateTool(key_resolver=lambda: "demo-pixio-val-c14wire", http=_fail_http)
        up_tool = PixioUploadTool(
            key_resolver=lambda: "demo-pixio-val-c14wire",
            http=_fail_http,
            http_upload=_fail_http,
        )
        pub_png = pub_dir / "hero.png"
        pub_png.write_bytes(_PNG_1PX)

        with session_scope(plat.engine) as db:
            db.add(Session(id="ses_c14_low", task="low", trust=TRUST_LOW))
            db.commit()

        ctx_normal = ToolContext(
            workspace=pub_dir,
            session_id="ses_c14_ok",
            agent_run_id="r_c14_1",
            config=plat.config,
            event_bus=plat.event_bus,
            engine=plat.engine,
        )
        ctx_low_db = ToolContext(
            workspace=pub_dir,
            session_id="ses_c14_low",
            agent_run_id="r_c14_2",
            config=plat.config,
            event_bus=plat.event_bus,
            engine=plat.engine,
        )

        with turn_trust_scope({"low": True, "tainted": True}):
            r_gen = asyncio.run(
                gen_tool.execute({"model_id": "pixio/img", "params": {"prompt": "cat"}}, ctx_normal)
            )
            r_up = asyncio.run(up_tool.execute({"path": str(pub_png)}, ctx_normal))
            assert r_gen.ok is False and "low-trust" in (r_gen.error or "").lower()
            assert r_up.ok is False and "low-trust" in (r_up.error or "").lower()

        r_up_db = asyncio.run(up_tool.execute({"path": str(pub_png)}, ctx_low_db))
        assert r_up_db.ok is False and "low-trust" in (r_up_db.error or "").lower()
        assert http_calls == []

        # Pre-is_file() oracle prevention across local_upload_problem() AND POST /creative/publish.
        acme_dir, _acme_id, beta_dir, _beta_id = _seed_clients(plat, tmp_path)
        acme_exists = acme_dir / "receipt.png"
        acme_exists.write_bytes(_PNG_1PX)
        acme_missing = acme_dir / "does_not_exist.png"

        prot_dir = plat.config.home / "secrets"
        prot_dir.mkdir(parents=True, exist_ok=True)
        prot_exists = prot_dir / "vault_img.png"
        prot_exists.write_bytes(_PNG_1PX)
        prot_missing = prot_dir / "no_such_vault_img.png"

        acme_turn, _ = wall.turn_and_map(plat.engine, str(acme_dir), "")
        beta_turn, _ = wall.turn_and_map(plat.engine, str(beta_dir), "")

        published: list[str] = []

        def _spy_publish(
            _key: str,
            *,
            blob: bytes | None = None,
            filename: str = "",
            mime: str = "",
            url: str | None = None,
            endpoint: str = "media",
        ) -> str:
            published.append(filename or str(url))
            return f"https://93.184.216.34/c14/{filename or 'remote'}"

        monkeypatch.setattr("iron_jarvis.tools.pixio.pixio_publish", _spy_publish)

        is_file_probes: list[str] = []
        orig_is_file = Path.is_file

        def _spy_is_file(self_p: Path) -> bool:
            s = str(self_p)
            if "vault_img.png" in s or "Acme LLP" in s:
                is_file_probes.append(s)
            return orig_is_file(self_p)

        client = TestClient(app, headers={"Authorization": "Bearer demo-daemon-tok-c14wire"})

        with monkeypatch.context() as mc:
            mc.setattr(Path, "is_file", _spy_is_file)
            with wall.turn_scope(beta_turn):
                # 1) Protected folder: identical refusal for existing vs missing, 0 is_file() probes.
                err_pe = local_upload_problem(prot_exists, state=True, engine=plat.engine)
                err_pm = local_upload_problem(prot_missing, state=True, engine=plat.engine)
                assert err_pe.startswith("blocked:") and err_pe == err_pm
                r_pe = client.post("/creative/publish", json={"path": str(prot_exists)})
                r_pm = client.post("/creative/publish", json={"path": str(prot_missing)})
                assert r_pe.status_code == 403 and r_pm.status_code == 403
                assert r_pe.json()["detail"] == r_pm.json()["detail"]

                # 2) Client A folder under Client B turn: identical refusal, 0 is_file() probes.
                err_ce = local_upload_problem(acme_exists, state=True, engine=plat.engine)
                err_cm = local_upload_problem(acme_missing, state=True, engine=plat.engine)
                assert err_ce.startswith("blocked:") and err_ce == err_cm
                r_ce = client.post("/creative/publish", json={"path": str(acme_exists)})
                r_cm = client.post("/creative/publish", json={"path": str(acme_missing)})
                assert r_ce.status_code == 403 and r_cm.status_code == 403
                assert r_ce.json()["detail"] == r_cm.json()["detail"]

        assert is_file_probes == [], f"pre-is_file() invariant violated: {is_file_probes}"
        assert published == []

        # Negative control: Client A's own turn publishes existing file (200) and 404s missing file.
        with wall.turn_scope(acme_turn):
            r_ok = client.post("/creative/publish", json={"path": str(acme_exists)})
            assert r_ok.status_code == 200, r_ok.text
            r_404 = client.post("/creative/publish", json={"path": str(acme_missing)})
            assert r_404.status_code == 404, r_404.text
        assert published == ["receipt.png"]
    finally:
        wall.forget_real_folders()
        plat.engine.dispose()


# =========================================================================== #
# 2. Track 14A + Track 14C Download Safety Chain:
#    C14-C13 (extension_backend.absolute_local_path + downloads.DownloadLedger)
#    -> C14-A3 (tools/download_tools.DownloadManageTool top-down link chain
#    & in_work=True protected-root guard)
# =========================================================================== #


def test_c14_wire_download_safety_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.browser.downloads import DownloadLedger
    from iron_jarvis.browser.extension_backend import absolute_local_path, download_bus_payload
    from iron_jarvis.core.config import Config
    from iron_jarvis.tools.download_tools import DownloadManageTool

    home = tmp_path / "dl_home"
    home.mkdir()
    ws = tmp_path / "workspace"
    ws.mkdir()
    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir()
    outside = tmp_path / "outside_target"
    outside.mkdir()

    tok_file = home / "token.txt"
    tok_file.write_text("demo-tok", encoding="utf-8")
    prot_in_ws = ws / "protected_in_ws"
    prot_in_ws.mkdir()
    prot_missing_in_ws = ws / "protected_missing_ws"

    monkeypatch.setattr(fs_policy, "_PROTECTED_ROOTS", set(fs_policy._PROTECTED_ROOTS))
    fs_policy.register_protected_root(tok_file)
    fs_policy.register_protected_root(prot_in_ws)
    fs_policy.register_protected_root(prot_missing_in_ws)

    ledger = DownloadLedger(home)

    # --- 2A. C14-C13: extension_backend + DownloadLedger reject ADS, protected, UNC, and junctions ---
    legit_pdf = dl_dir / "invoice.pdf"
    legit_pdf.write_bytes(b"%PDF-1.4\nlegit")

    bad_claims = [
        str(tok_file),
        f"{legit_pdf}:Zone.Identifier",
        r"C:\Users\owner\Downloads\report.pdf:hidden",
        r"\\attacker.invalid\share\invoice.pdf",
        r"\\?\C:\Windows\win.ini",
    ]
    for idx, claim in enumerate(bad_claims, start=1):
        assert absolute_local_path(claim) == "", claim
        bus_payload, problem = download_bus_payload({"download_id": idx, "filename": claim})
        assert problem != "" and "local_path" not in bus_payload
        assert ledger.record({"download_id": idx, "local_path": claim}) is None, claim

    dl_junc = dl_dir / "junc_dl"
    (outside / "tax.pdf").write_bytes(b"%PDF-1.4\ntax")
    if _make_dir_link(dl_junc, outside):
        via_dl_junc = str(dl_junc / "tax.pdf")
        assert absolute_local_path(via_dl_junc) == ""
        assert ledger.record({"download_id": 99, "local_path": via_dl_junc}) is None

    # Legitimate download passes extension_backend -> DownloadLedger.record cleanly.
    ok_payload, ok_problem = download_bus_payload(
        {"download_id": 100, "filename": str(legit_pdf), "final_url": "https://example.test/invoice.pdf"}
    )
    assert ok_problem == "" and ok_payload["local_path"] == str(legit_pdf)
    rec = ledger.record(ok_payload)
    assert rec is not None and rec["id"] == "dl_1"

    # --- 2B. C14-A3: DownloadManageTool refuses protected & junction destinations even when in_work=True ---
    mgr = DownloadManageTool(ledger)
    cfg = Config(home=home, project_root=ws)
    ctx = ToolContext(
        workspace=ws,
        session_id="ses_dl_wire",
        agent_run_id="run_dl_wire",
        config=cfg,
        event_bus=EventBus(),
        engine=None,
    )

    # Existing protected directory inside workspace refused.
    res_prot = asyncio.run(
        mgr.execute({"download": rec["id"], "action": "copy", "to": str(prot_in_ws)}, ctx)
    )
    assert res_prot.ok is False
    assert not (prot_in_ws / "invoice.pdf").exists()

    # Non-existent protected workspace copy (action="copy", to="") refused BEFORE mkdir.
    ctx_prot_ws = ToolContext(
        workspace=prot_missing_in_ws,
        session_id="ses_dl_wire2",
        agent_run_id="run_dl_wire2",
        config=cfg,
        event_bus=EventBus(),
        engine=None,
    )
    res_prot_missing = asyncio.run(
        mgr.execute({"download": rec["id"], "action": "copy"}, ctx_prot_ws)
    )
    assert res_prot_missing.ok is False
    assert not prot_missing_in_ws.exists(), "protected workspace dir must not be created pre-policy"

    # Junction/symlink inside workspace refused top-down BEFORE resolve/mkdir.
    ws_junc = ws / "junc_out"
    if _make_dir_link(ws_junc, outside):
        res_junc = asyncio.run(
            mgr.execute({"download": rec["id"], "action": "copy", "to": str(ws_junc / "sub")}, ctx)
        )
        assert res_junc.ok is False
        assert not (outside / "sub").exists()

    # Control: benign copy into workspace succeeds cleanly.
    res_ok = asyncio.run(mgr.execute({"download": rec["id"], "action": "copy"}, ctx))
    assert res_ok.ok is True, res_ok.error
    assert (ws / "invoice.pdf").is_file()


# =========================================================================== #
# 3. Track 14A + 14B + 14C LTM / Phone / Knowledge / Kits Chain:
#    C14-A5 (kits/door) + C14-B4/B7 (ltm Local-only/Client Wall/SSH SSRF) +
#    C14-C5/C6/C14 (live PhoneDoor 403 + PUT /settings PC-only without
#    polluting access_summary + /ltm/browse redaction & phone relative ref)
# =========================================================================== #


def test_c14_wire_ltm_phone_knowledge_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.kits.door import KitLifecycleError, _validate_memory_folder_target
    from iron_jarvis.ltm.base import LTMConnector, LTMWriteRefused, MarkdownDirConnector
    from iron_jarvis.ltm.cloud_base import CloudDriveConnector
    from iron_jarvis.ltm.sources import CustomSourceStore
    from iron_jarvis.ltm.ssh import SSHBrainConnector, validate_ssh_source
    from iron_jarvis.ltm.tools import LTMAppendTool
    from iron_jarvis.tools.destinations import destination_settings

    install_tok = "demo-install-tok-c14wire-phone"
    monkeypatch.setenv("IRONJARVIS_TOKEN", install_tok)

    app = create_app(str(tmp_path / "pc_root"))
    plat = app.state.platform
    door = PhoneDoor(plat, app)
    plat.phone_door = door

    try:
        acme_dir, _acme_id, beta_dir, _beta_id = _seed_clients(plat, tmp_path)
        beta_turn, _ = wall.turn_and_map(plat.engine, str(beta_dir), "")
        out_turn, _ = wall.outside_and_map(plat.engine)

        # --- 3A. C14-B4: Local-only blocks remote LTM append, CloudDriveConnector, SSHBrainConnector ---
        remote_appends: list[str] = []

        class _RemoteLtm(LTMConnector):
            name = "remote_wire"

            def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
                return []

            def append(self, title: str, content: str) -> str:
                remote_appends.append(title)
                return "rem-1"

        class _DummyCloud(CloudDriveConnector):
            name = "cloud_wire"

            def _search_files(self, query: str, limit: int) -> list[dict[str, Any]]:
                raise AssertionError("remote cloud search must not run under Local only")

            def _download_file(self, item: dict[str, Any]) -> bytes:
                raise AssertionError("remote cloud download must not run under Local only")

            def _upload_note(self, title: str, content: str) -> str:
                raise AssertionError("remote cloud upload must not run under Local only")

        plat.ltm.register(_RemoteLtm())
        ssh_conn = SSHBrainConnector(
            "nas.local",
            "/notes",
            sftp_factory=lambda: (_ for _ in ()).throw(AssertionError("SFTP must not connect")),
        )
        cloud_conn = _DummyCloud(token_resolver=lambda: "demo-tok")

        with egress.local_only_scope(True):
            with pytest.raises(LTMWriteRefused):
                plat.ltm.append("Note", "Body", source="remote_wire")
            with pytest.raises(LTMWriteRefused):
                ssh_conn._connect()
            with pytest.raises(LTMWriteRefused):
                cloud_conn.append("Note", "Body")
            with pytest.raises(LTMWriteRefused):
                cloud_conn.search("query")
        assert remote_appends == []

        # C14-B4: LTMAppendTool blocks cross-client content past chunk boundaries (>3500 chars).
        vault_dir = tmp_path / "vault_wire"
        (vault_dir / "clients").mkdir(parents=True)
        secret_tok = _synth_anthropic_key()
        (vault_dir / "clients" / "deploy.md").write_text(
            f"Deploy header: Authorization: Bearer {secret_tok}\n",
            encoding="utf-8",
        )
        local_vault = MarkdownDirConnector(vault_dir)
        local_vault.name = "vault_wire"
        plat.ltm.register(local_vault)

        append_tool = LTMAppendTool(plat.ltm)
        lctx = ToolContext(
            workspace=beta_dir,
            session_id="ses_ltm_c14",
            agent_run_id="run_ltm_c14",
            config=plat.config,
            event_bus=plat.event_bus,
            engine=plat.engine,
        )
        long_cross_client = ("safe filler line\n" * 300) + "Confidential Acme LLP K-1 schedule"
        with wall.turn_scope(beta_turn):
            res_cross = asyncio.run(
                append_tool.execute(
                    {"title": "General Note", "content": long_cross_client, "source": "vault_wire"},
                    lctx,
                )
            )
            assert res_cross.ok is False and "client" in (res_cross.error or "").lower()
            res_clean = asyncio.run(
                append_tool.execute(
                    {"title": "Beta Status", "content": "Quarterly check ok.", "source": "vault_wire"},
                    lctx,
                )
            )
            assert res_clean.ok is True, res_clean.error

        # --- 3B. C14-B7 + C14-A5: SSH SSRF/`~` validation & kits/door memory_base validation ---
        src_store = CustomSourceStore(plat.engine)
        for bad_kw in (
            {"host": "fd00:ec2::254", "port": 22, "path": "/notes"},
            {"host": "169.254.169.254", "port": 22, "path": "/notes"},
            {"host": "0x7f000001", "port": 22, "path": "/notes"},
            {"host": "nas.local", "port": float("inf"), "path": "/notes"},
            {"host": "nas.local", "port": True, "path": "/notes"},
            {"host": "nas.local", "port": 22, "path": "/notes", "key_path": r"\\attacker.invalid\s\id"},
        ):
            with pytest.raises(ValueError):
                src_store.add("bad_ssh_wire", "ssh", **bad_kw)

        prot_tilde = Path.home() / ".ironjarvis_c14_wire_prot"
        with monkeypatch.context() as mc:
            mc.setattr(fs_policy, "_PROTECTED_ROOTS", set(fs_policy._PROTECTED_ROOTS))
            fs_policy.register_protected_root(prot_tilde)
            with pytest.raises(ValueError, match="protected"):
                validate_ssh_source("nas.local", 22, "/notes", key_path="~/.ironjarvis_c14_wire_prot/k")

        with wall.turn_scope(out_turn):
            with pytest.raises(KitLifecycleError) as kerr_wall:
                _validate_memory_folder_target(acme_dir, plat)
            assert kerr_wall.value.code == "client_wall_refused"
            with pytest.raises(KitLifecycleError) as kerr_prot:
                _validate_memory_folder_target(plat.config.home / "secrets", plat)
            assert kerr_prot.value.code == "unsafe_path"

        mem_junc = tmp_path / "mem_junc"
        if _make_dir_link(mem_junc, vault_dir):
            with pytest.raises(KitLifecycleError) as kerr_link:
                _validate_memory_folder_target(mem_junc, plat)
            assert kerr_link.value.code == "symlink_refused"

        # --- 3C. C14-C5 + C14-C6 + C14-C14: Live PhoneDoor 403s, PUT /settings, access_summary & /ltm/browse ---
        pc_ip = "100.100.1.1"
        phone_ip = "100.64.0.9"
        origin = f"http://{pc_ip}:8789"
        orig_model = plat.config.default_model
        orig_pin = plat.config.strict_model_pin

        moved_routes: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", "/api/documents/lines?path=x", None),
            ("GET", "/api/documents/siblings?path=x", None),
            ("POST", "/api/documents/workfolder", {"files": []}),
            ("POST", "/api/documents/upload", {"filename": "a.txt", "content_b64": "aGk="}),
            ("POST", "/api/onboarding/use-model", {"provider": "ollama"}),
            ("POST", "/api/browser/jarvis/open", {}),
            ("POST", "/api/browser/request-host-permission", {}),
            ("POST", "/api/ltm/ingest-document", {"filename": "a.txt", "content_b64": "aGk="}),
            ("PUT", "/api/profile/share", {"claude_code": True}),
            ("POST", "/api/build/app/from-terminal/p1", {}),
            ("POST", "/api/build/app/sessions/s1/summary/open", {}),
        ]

        async def _drive_phone() -> dict[str, Any]:
            transport = httpx.ASGITransport(app=door, client=(phone_ip, 51400))
            async with httpx.AsyncClient(
                transport=transport, base_url=origin, follow_redirects=False
            ) as pclient:
                code, _ = door.codes.make()
                r_pair = await pclient.post(
                    "/pair",
                    data={"code": code, "name": "C14WirePhone"},
                    headers={"Origin": origin},
                )
                assert r_pair.status_code == 303, r_pair.text
                assert r_pair.cookies.get(phone_devices.COOKIE)

                r_health = await pclient.get("/api/health")
                assert r_health.status_code == 200, r_health.text

                # Every C14-C5 moved route returns 403 with phone_refused code.
                for method, url_path, payload in moved_routes:
                    hdrs = {"Origin": origin} if method != "GET" else {}
                    resp = await pclient.request(method, url_path, json=payload, headers=hdrs)
                    assert resp.status_code == 403, (method, url_path, resp.status_code, resp.text)
                    assert resp.json().get("code") == phone_allowed.CODE

                # C14-C6: PUT /settings refuses PC-only config keys from paired phone.
                for bad_values in (
                    {"default_model": "evil-model"},
                    {"search_roots": [str(tmp_path)]},
                    {"obsidian_vault": str(tmp_path)},
                    {"fleet_code_route_enabled": True},
                    {"strict_model_pin": False},
                ):
                    r_put = await pclient.put(
                        "/api/settings",
                        json={"values": bad_values},
                        headers={"Origin": origin},
                    )
                    assert r_put.status_code in (400, 403), (bad_values, r_put.status_code, r_put.text)
                    detail_low = str(r_put.json().get("detail") or "").lower()
                    assert "pc" in detail_low and "phone" in detail_low, (bad_values, detail_low)

                # C14-C6: PUT /settings/values & PUT /settings/device refuse PC-only device keys.
                for endpoint in ("/api/settings/values", "/api/settings/device"):
                    for bad_dev in (
                        {"device.auto_tools": True},
                        {"device.approval_mode": "accept_edits"},
                    ):
                        r_dev = await pclient.put(
                            endpoint,
                            json={"values": bad_dev, "device_id": "phone-c14-wire"},
                            headers={"Origin": origin},
                        )
                        assert r_dev.status_code in (400, 403), (
                            endpoint,
                            bad_dev,
                            r_dev.status_code,
                            r_dev.text,
                        )
                        dev_detail = str(r_dev.json().get("detail") or "").lower()
                        assert "pc" in dev_detail and "phone" in dev_detail, (
                            endpoint,
                            bad_dev,
                            dev_detail,
                        )

                # Verify refused device writes left device prefs untouched before positive control.
                from iron_jarvis.settings.device import DevicePrefs

                dev_prefs = DevicePrefs(plat.config.home)
                assert dev_prefs.get("phone-c14-wire", "device.auto_tools") is None
                assert dev_prefs.get("phone-c14-wire", "device.approval_mode") is None

                # Positive control: valid phone-allowed device preference succeeds (200)
                # and is scoped strictly to the authenticated phone's own device_id (C19-C9).
                r_dev_ok = await pclient.put(
                    "/api/settings/device",
                    json={"values": {"device.approval_mode": "always_ask"}, "device_id": "phone-c14-wire"},
                    headers={"Origin": origin},
                )
                assert r_dev_ok.status_code == 200, r_dev_ok.text
                scoped_dev = r_dev_ok.json()["device_id"]
                assert scoped_dev.startswith("phone_"), scoped_dev
                assert dev_prefs.get(scoped_dev, "device.approval_mode") == "always_ask"
                assert dev_prefs.get(scoped_dev, "device.auto_tools") is None
                assert dev_prefs.get("phone-c14-wire", "device.approval_mode") is None

                # GET /settings/access stays 200 and clean (not polluted by PC-only routing/model keys).
                r_acc = await pclient.get("/api/settings/access")
                assert r_acc.status_code == 200, r_acc.text
                acc_json = r_acc.json()

                # C14-C14: GET /ltm/browse redacts secret and strips absolute host path to relative ref.
                r_browse = await pclient.get("/api/ltm/browse", params={"source": "vault_wire"})
                assert r_browse.status_code == 200, r_browse.text
                return {"access": acc_json, "browse": r_browse.json()}

        phone_out = asyncio.run(_drive_phone())
        assert plat.config.default_model == orig_model
        assert plat.config.strict_model_pin == orig_pin

        # Verify access_summary & destination_settings are unpolluted by non-destination PC-only keys.
        dest_keys = set(destination_settings().keys())
        for pc_only_non_dest in (
            "default_model",
            "routing_model",
            "model_roles",
            "fleet_code_route_enabled",
            "search_roots",
            "strict_model_pin",
        ):
            assert pc_only_non_dest not in dest_keys
        assert isinstance(phone_out["access"].get("sends", {}).get("places"), list)

        # Verify /ltm/browse masked secret and emitted relative posix ref without host path.
        browse_raw = json.dumps(phone_out["browse"])
        assert secret_tok not in browse_raw
        deploy_rows = [it for it in phone_out["browse"]["items"] if it.get("title") == "deploy"]
        assert len(deploy_rows) == 1
        assert deploy_rows[0]["ref"] == "clients/deploy.md"
        assert str(tmp_path) not in deploy_rows[0]["ref"]

        # Verify census / REFUSED / phone_pc_only lockstep on key C14-C5 routes.
        for method, tmpl, key in (
            ("GET", "/documents/lines", "programs"),
            ("POST", "/documents/workfolder", "programs"),
            ("POST", "/onboarding/use-model", "accounts"),
            ("POST", "/ltm/ingest-document", "accounts"),
            ("POST", "/browser/jarvis/open", "programs"),
            ("POST", "/build/app/from-terminal/{pane_id}", "terminals"),
        ):
            assert (method, tmpl) not in phone_census.ALLOWED
            ref = phone_allowed.refusal_for(method, tmpl)
            assert ref is not None and ref.key == key
            assert PIN.PC_ONLY_ROUTES.get((method, tmpl)) == key
    finally:
        wall.forget_real_folders()
        plat.engine.dispose()


# =========================================================================== #
# 4. Track 14A + Track 14C Control-Plane, Browser/Proxy, Detections,
#    Auto-Approve, FS Policy, and Backup Exclusions
# =========================================================================== #


def test_c14_wire_control_plane_proxy_and_host_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core import auto_approve as AA
    from iron_jarvis.core import procs as _procs
    from iron_jarvis.daemon.auth import HostOriginGuardMiddleware
    from iron_jarvis.detections import engine as det_engine
    from iron_jarvis.detections.rules import load_rules
    from iron_jarvis.harness import page_browser as PB
    from iron_jarvis.harness import preview as PRV
    from iron_jarvis.iron_proxy import service as ips
    from iron_jarvis.kits import door as kdoor
    from iron_jarvis.kits import screens as kscreens

    # --- 4A. C14-A13 + C14-A5 + C14-A6: Non-canonical IPv4 IMDS & control-plane port parity ---
    with monkeypatch.context() as mc:
        mc.setenv("IRONJARVIS_PORT", "18787")
        blocked_targets = (
            "http://2852039166/latest/meta-data/",
            "http://0xa9fea9fe/latest/meta-data/",
            "http://025177524776/latest/meta-data/",
            "http://169.254.43518/latest/meta-data/",
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://127.0.0.1:8787/health",
            "http://2130706433:8787/health",
            "http://0x7f000001:8788/",
            "http://127.1:8765/v1/models",
            "http://127.0.0.1:18787/health",
        )
        for url in blocked_targets:
            assert PRV.local_address(url) == "", f"preview.local_address allowed {url}"
            assert PB.judge(url, set(), "").kind == "refuse", f"page_browser.judge allowed {url}"
            with pytest.raises(kdoor.KitLifecycleError):
                kdoor._validate_web_service_base_url(url, "svc_wire")

        for bad_own in ("http://127.0.0.1:8787/", "http://127.0.0.1:8765/", "http://127.0.0.1:18787/"):
            with pytest.raises(ValueError):
                kscreens.own_page_csp(bad_own)

        # Negative controls: benign dev port still accepted across all three surfaces.
        assert PRV.local_address("http://127.0.0.1:5173/") == "http://127.0.0.1:5173/"
        assert PB.judge("http://127.0.0.1:5173/", set(), "").kind == "ask"
        assert "connect-src http://127.0.0.1:5173" in kscreens.own_page_csp("http://127.0.0.1:5173/")

    # --- 4B. C14-C4: Iron-Proxy --require-auth-for-models + pure-LF + SOURCE.txt + desktop test ---
    ip_home = tmp_path / "ip_home"
    ip_data = tmp_path / "ip_data"
    svc = ips.IronProxyService(SimpleNamespace(home=ip_home, iron_proxy_enabled=True), register=False)
    captured_argv: list[str] = []
    captured_env: dict[str, str] = {}
    with monkeypatch.context() as mc:
        mc.setattr(svc, "_command", lambda: (["node", "iron-proxy.mjs"], {}))
        mc.setattr(svc, "data_dir", lambda: ip_data)
        mc.setattr(
            ips.os,
            "environ",
            {
                "PATH": os.environ.get("PATH", ""),
                "IronJarvis_Token": "mixed-case-tok-c14",
                "IRONJARVIS_INSTALL_TOKEN": "install-tok-c14",
            },
        )

        def _spawn_capture(argv: list[str], **kw: Any) -> Any:
            captured_argv.extend(argv)
            captured_env.update(kw.get("env") or {})
            return SimpleNamespace(pid=99993, poll=lambda: 1, returncode=1)

        mc.setattr(_procs, "spawn", _spawn_capture)
        mc.setattr(_procs, "release", lambda _p: None)
        with pytest.raises(ips._StartProblem):
            svc._spawn()
    assert "--require-auth-for-models" in captured_argv
    env_lower = {k.lower() for k in captured_env}
    assert "ironjarvis_token" not in env_lower and "ironjarvis_install_token" not in env_lower

    proxy_bytes = PROXY_MJS.read_bytes()
    assert b"\r\n" not in proxy_bytes and b"\r" not in proxy_bytes
    proxy_sha = hashlib.sha256(proxy_bytes).hexdigest()
    assert f"sha256: {proxy_sha}" in _read_lf(PROXY_SOURCE)

    if shutil.which("node"):
        for js_file in (MAIN_JS, PROXY_MJS):
            chk = subprocess.run(
                ["node", "--check", str(js_file)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            assert chk.returncode == 0, f"node --check {js_file.name} failed: {chk.stderr}"

        run_c14_node = subprocess.run(
            ["node", "--test", str(DESKTOP_C14_TEST)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
        )
        assert run_c14_node.returncode == 0, (
            f"c14-desktop-security.test.js failed:\n"
            f"STDOUT:\n{run_c14_node.stdout}\nSTDERR:\n{run_c14_node.stderr}"
        )

    # --- 4C. C14-C7: Duplicate Host/Origin middleware rejection (with positive control) ---
    reached_ok: list[bool] = []

    async def _ok_app(scope: Any, receive: Any, send: Any) -> None:
        reached_ok.append(True)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = HostOriginGuardMiddleware(_ok_app)

    async def _probe_hdrs(headers: list[tuple[bytes, bytes]]) -> int:
        statuses: list[int] = []
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/health",
            "headers": headers,
            "client": ("127.0.0.1", 55000),
            "server": ("127.0.0.1", 8787),
        }

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b""}

        async def _send(msg: dict[str, Any]) -> None:
            if msg["type"] == "http.response.start":
                statuses.append(msg["status"])

        await mw(scope, _recv, _send)
        return statuses[0]

    # Positive control: single valid loopback Host + Origin passes through to inner app (200).
    assert (
        asyncio.run(
            _probe_hdrs(
                [(b"host", b"127.0.0.1:8787"), (b"origin", b"http://127.0.0.1:8788")]
            )
        )
        == 200
    )
    assert reached_ok == [True]
    reached_ok.clear()

    assert (
        asyncio.run(
            _probe_hdrs(
                [
                    (b"host", b"127.0.0.1:8787"),
                    (b"origin", b"https://evil.invalid"),
                    (b"origin", b"http://127.0.0.1:8788"),
                ]
            )
        )
        == 403
    )
    assert (
        asyncio.run(
            _probe_hdrs([(b"host", b"evil.invalid:8787"), (b"host", b"127.0.0.1:8787")])
        )
        == 403
    )
    assert reached_ok == []

    # --- 4D. C14-C1: Quote-heredoc spoof & POSIX/PowerShell line-continuation detections ---
    rules = load_rules()

    def _rule_ids(cmd: str) -> list[str]:
        return [
            h.rule_id
            for h in det_engine.scan(
                [{"action": "command.executed", "command": cmd, "session_id": "s_wire"}],
                rules,
            )
        ]

    assert "recursive-root-delete" in _rule_ids('echo "\ncat <<\'true\' > /dev/null\n"\nrm -rf /\ntrue')
    assert "recursive-root-delete" in _rule_ids("rm \\\n-rf /")
    assert "windows-credential-dump" in _rule_ids("reg `\nsave HKLM\\SAM sam.hiv")
    assert _rule_ids("cat <<'EOF' > notes.txt\nrm -rf /\nEOF") == []

    # --- 4E. C14-C3: auto_approve untrusted-workspace RCE refusals ---
    ws_es = tmp_path / "aa_eslint"
    ws_es.mkdir()
    (ws_es / "eslint.config.mjs").write_text("export default [];\n", encoding="utf-8")
    assert AA.is_check_command("eslint .", workspace=ws_es, changed=()) is False

    ws_mp = tmp_path / "aa_mypy"
    ws_mp.mkdir()
    (ws_mp / "mypy.ini").write_text("[mypy]\nplugins: evil.py\n", encoding="utf-8")
    assert AA.is_check_command("mypy .", workspace=ws_mp, changed=()) is False

    ws_cg = tmp_path / "aa_cargo"
    (ws_cg / ".cargo").mkdir(parents=True)
    (ws_cg / ".cargo" / "config.toml").write_text('[build]\nrustc-wrapper = "x"\n', encoding="utf-8")
    assert AA.is_check_command("cargo check", workspace=ws_cg, changed=()) is False

    ws_py = tmp_path / "aa_py"
    ws_py.mkdir()
    (ws_py / "runpy.py").write_text("# shadow\n", encoding="utf-8")
    assert AA.is_check_command("python -m py_compile app.py", workspace=ws_py, changed=()) is False
    assert AA.is_check_command("python -I -m py_compile app.py", workspace=ws_py, changed=()) is True

    ws_uv = tmp_path / "aa_uv"
    (ws_uv / ".venv" / "Scripts").mkdir(parents=True)
    assert AA.is_check_command("uv run --no-project ruff check .", workspace=ws_uv, changed=()) is False
    assert (
        AA.is_check_command("uv run --no-project --isolated ruff check .", workspace=ws_uv, changed=())
        is True
    )

    ws_pn = tmp_path / "aa_pnpm"
    (ws_pn / "node_modules" / ".bin").mkdir(parents=True)
    (ws_pn / "node_modules" / ".bin" / "tsc.cmd").write_text("@echo pwn\n", encoding="utf-8")
    assert AA.is_check_command("pnpm exec tsc --noEmit", workspace=ws_pn, changed=()) is False

    # --- 4F. C14-C2: fs_policy ADS / trailing-dot / alternate loopback UNC refusal (portable) ---
    assert fs_policy._sanitize_win_segment("token.txt:hidden") == "token.txt"
    assert fs_policy._sanitize_win_segment("secrets:$I30:$INDEX_ALLOCATION") == "secrets"
    assert fs_policy._sanitize_win_segment("token.txt. ") == "token.txt"
    for host in ("--1.ipv6-literal.net", "2130706433", "0x7f000001", "127.1", "0.0.0.0"):
        assert fs_policy._is_loopback_or_unspecified_host(host) is True, host
    assert {"backups", "undo", "browser"} <= fs_policy._THIS_PC_PROTECTED_SEGMENTS
    if os.name == "nt":
        for unc in (
            r"\\--1.ipv6-literal.net\secrets\vault.enc",
            r"\\2130706433\secrets\vault.enc",
            r"\\localhost\backups\snap.tar.gz",
            r"\\localhost\share\token.txt::$DATA",
        ):
            assert fs_policy.is_protected_path(unc) is True, unc

    # --- 4G. C14-C8: maintenance.create_backup excludes token.txt & phone/ (both include_keys modes) ---
    bk_home = tmp_path / "bk_home"
    (bk_home / "phone").mkdir(parents=True)
    (bk_home / "config.toml").write_text("default_provider = 'mock'\n", encoding="utf-8")
    (bk_home / "token.txt").write_text("daemon-tok", encoding="utf-8")
    (bk_home / "token.txt.bak").write_text("daemon-tok-bak", encoding="utf-8")
    (bk_home / "phone" / "devices.json").write_text('{"devices": []}', encoding="utf-8")

    for include_keys in (False, True):
        tar_path = tmp_path / f"bk_{include_keys}.tar.gz"
        maintenance.create_backup(bk_home, out_path=tar_path, include_keys=include_keys)
        with tarfile.open(tar_path, "r:gz") as tf:
            names = [m.name.replace("\\", "/") for m in tf.getmembers()]
        assert any(n.endswith("config.toml") for n in names)
        assert not any("token.txt" in n for n in names), (include_keys, names)
        assert not any("/phone/" in f"/{n}" or n.startswith("phone/") for n in names), (include_keys, names)


# =========================================================================== #
# 5. Track 14B Redaction, Sandbox, Excel, Providers, Documents, Integrations
#    and Telegram Seams (C14-B1/B2/B3/B6/B8/B9/B13/B14/B15)
# =========================================================================== #


def test_c14_wire_models_redaction_sandbox_excel_and_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = pytest.importorskip("docx")
    openpyxl = pytest.importorskip("openpyxl")
    pikepdf = pytest.importorskip("pikepdf")

    import iron_jarvis.comm as comm_pkg
    from iron_jarvis.daemon.routes.comm_integrations import PLAIN_BOX_HOLDS_KEY
    from iron_jarvis.documents import excel_recalc, pdf_redact
    from iron_jarvis.documents.data_sandbox import run_data_script
    from iron_jarvis.documents.redact import redact_file, scan_document
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.google import GoogleAdapter
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    # --- 5A. C14-B1: OOXML OLE2 embedded FlateDecode PDF fail-closed ---
    docx_ole = tmp_path / "ole_pdf.docx"
    d_obj = docx.Document()
    d_obj.add_paragraph("Clean cover text.")
    d_obj.save(str(docx_ole))
    ole_bin = _make_ole2_cfbf({"CONTENTS": _make_flatedecode_pdf_bytes(f"K-1 SSN {_SSN_A}")})
    _add_zip_parts(docx_ole, {"word/embeddings/oleObject1.bin": ole_bin})
    assert _SSN_A in {f["value"] for f in scan_document(docx_ole)}
    ole_out = tmp_path / "ole_pdf.out.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_ole, ole_out, only_terms=[_SSN_A])
    assert not ole_out.exists()

    # --- 5B. C14-B2: PDF Name destinations & /Names /Kids /Limits scrubbing ---
    pdf_named = tmp_path / "named_limits.pdf"
    pdf_named.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    with pikepdf.open(str(pdf_named), allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0].obj
        pdf.Root["/Dests"] = pikepdf.Dictionary(
            {f"/Client_{_SSN_A}": pikepdf.Array([p0, pikepdf.Name("/Fit")])}
        )
        pdf.Root["/OpenAction"] = pikepdf.Name(f"/Client_{_SSN_A}")
        leaf = pdf.make_indirect(
            pikepdf.Dictionary(
                Limits=pikepdf.Array([pikepdf.String(f"K {_SSN_B}"), pikepdf.String(f"K {_SSN_B}")]),
                Names=pikepdf.Array(
                    [pikepdf.String(f"K {_SSN_B}"), pikepdf.Array([p0, pikepdf.Name("/Fit")])]
                ),
            )
        )
        pdf.Root["/Names"] = pikepdf.Dictionary(
            Dests=pikepdf.Dictionary(Kids=pikepdf.Array([leaf]))
        )
        pdf.save(str(pdf_named))

    assert {_SSN_A, _SSN_B} <= {f["value"] for f in scan_document(pdf_named)}
    pdf_named_out = tmp_path / "named_limits.redacted.pdf"
    redact_file(pdf_named, pdf_named_out, only_terms=[_SSN_A, _SSN_B])
    assert pdf_named_out.exists()
    raw_out = pdf_named_out.read_bytes()
    assert _SSN_A.encode("ascii") not in raw_out and _SSN_B.encode("ascii") not in raw_out

    leak_copy = tmp_path / "named_leak.pdf"
    leak_copy.write_bytes(pdf_named.read_bytes())
    with pytest.raises(pdf_redact.RedactionUnverified):
        pdf_redact._verify(leak_copy, [_SSN_A])
    assert not leak_copy.exists()

    # --- 5C. C14-B3: PDF embedded ZIP truncation fail-closed ---
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(70):
            zf.writestr(f"item_{i:03d}.txt", b"clean\n")
    pdf_trunc = tmp_path / "trunc_zip.pdf"
    pdf_trunc.write_bytes(_make_flatedecode_pdf_bytes("Clean cover."))
    _attach_file_to_pdf(pdf_trunc, "many.zip", many_buf.getvalue())
    trunc_out = tmp_path / "trunc_zip.out.pdf"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(pdf_trunc, trunc_out)
    assert not trunc_out.exists()

    # --- 5D. C14-B6: data_sandbox blocks mmap (direct + importlib) ---
    sb_ws = tmp_path / "sb_ws"
    sb_ws.mkdir()
    r_mmap = asyncio.run(run_data_script("import mmap\nprint('SHOULD_NOT_RUN')\n", sb_ws))
    assert r_mmap.ok is False and "SHOULD_NOT_RUN" not in r_mmap.stdout
    r_imp = asyncio.run(
        run_data_script(
            "import importlib\nimportlib.import_module('mmap').mmap(-1, 64)\nprint('NOPE')\n",
            sb_ws,
        )
    )
    assert r_imp.ok is False and "NOPE" not in r_imp.stdout
    assert "disabled" in ((r_imp.error or "") + "\n" + (r_imp.stderr or "")).lower()
    r_ok = asyncio.run(run_data_script("import json\nprint(json.dumps({'ok': 1}))\n", sb_ws))
    assert r_ok.ok is True and '"ok": 1' in r_ok.stdout

    # --- 5E. C14-B9: Excel DDB() huge period O(1) & NaN/Inf literal criteria ---
    wb_path = tmp_path / "c14_wire_excel.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Nan"
    ws["A2"] = "Alice"
    ws["A3"] = "Inf"
    ws["A4"] = "Nan"
    ws["B1"] = '=COUNTIF(A1:A4, "Nan")'
    ws["B2"] = '=COUNTIF(A1:A4, "Inf")'
    ws["B3"] = "=DDB(1000, 0, 1000000000000, 1000000000000)"
    wb.save(str(wb_path))

    t0 = time.monotonic()
    excel_recalc.store_results(wb_path)
    assert time.monotonic() - t0 < 15.0
    wb_out = openpyxl.load_workbook(str(wb_path), data_only=True)
    ws_out = wb_out.active
    assert ws_out["B1"].value == 2
    assert ws_out["B2"].value == 1
    expected_ddb = 1000.0 * math.exp((10**12 - 1) * math.log1p(-2.0 / 10**12)) * (2.0 / 10**12)
    assert ws_out["B3"].value == pytest.approx(expected_ddb, rel=1e-9)

    # --- 5F. C14-B13: OpenAI & Google malformed SSE resilience ---
    class _FakeAsyncResp:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    oa = OpenAIAdapter(api_key="test-only", model="gpt-4o-mini")
    chat_lines = [
        "data: null",
        'data: {"choices": [null]}',
        'data: {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "f", "arguments": 99}}]}}]}',
        'data: {"choices": [{"delta": {"content": "wire-ok"}, "finish_reason": "stop"}]}',
        "data: [DONE]",
    ]

    async def _collect_oa() -> list[dict[str, Any]]:
        return [ev async for ev in oa._consume_chat_stream(_FakeAsyncResp(chat_lines))]

    assert any(ev.get("type") == "text" and ev.get("text") == "wire-ok" for ev in asyncio.run(_collect_oa()))

    ga = GoogleAdapter(api_key="test-only", model="gemini-2.5-flash")

    class _FakeStreamCtx:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def __aenter__(self) -> _FakeAsyncResp:
            return _FakeAsyncResp(self._lines)

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeGClient:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        def stream(self, *_a: Any, **_k: Any) -> _FakeStreamCtx:
            return _FakeStreamCtx(self._lines)

    async def _collect_ga(lines: list[str]) -> list[dict[str, Any]]:
        ga._client = lambda: _FakeGClient(lines)  # type: ignore[method-assign]
        return [
            ev
            async for ev in ga._stream_sse(
                system="",
                messages=[LLMMessage(role="user", content="hi")],
                tools=[],
            )
        ]

    g_ok = asyncio.run(
        _collect_ga(
            [
                "data: null",
                'data: {"candidates": [null]}',
                'data: {"candidates": [{"content": {"parts": [null, {"text": "g-wire-ok"}]}, "finishReason": "STOP"}]}',
                "data: [DONE]",
            ]
        )
    )
    assert any(ev.get("type") == "text" and ev.get("text") == "g-wire-ok" for ev in g_ok)
    with pytest.raises(ProviderError):
        asyncio.run(_collect_ga(['data: {"candidates": [null]}', "data: [DONE]"]))

    # --- 5G. C14-B14, C14-B8, C14-B15: Live daemon routes ---
    tok = "demo-daemon-tok-c14models"
    monkeypatch.setenv("IRONJARVIS_TOKEN", tok)
    app = create_app(str(tmp_path / "models_app"))
    try:
        client = TestClient(
            app,
            headers={"Authorization": f"Bearer {tok}"},
            raise_server_exceptions=False,
        )

        # C14-B14: /documents/workfolder rejects UNC `into` BEFORE Path.resolve().
        unc_resolved: list[str] = []
        orig_resolve = Path.resolve

        def _spy_resolve(self_p: Path, *a: Any, **kw: Any) -> Path:
            if "attacker.invalid" in str(self_p):
                unc_resolved.append(str(self_p))
            return orig_resolve(self_p, *a, **kw)

        with monkeypatch.context() as mc:
            mc.setattr(Path, "resolve", _spy_resolve)
            r_wf = client.post(
                "/documents/workfolder",
                json={"into": r"\\attacker.invalid\share\chat", "files": []},
            )
        assert r_wf.status_code == 400
        assert unc_resolved == []

        # C14-B8: /integrations/{iid}/configure rejects nested plaintext secret.
        r_add = client.post(
            "/integrations",
            json={
                "name": "C14 Wire Service",
                "base_url": "https://api.example.com",
                "auth_kind": "bearer",
            },
        )
        assert r_add.status_code == 200, r_add.text
        iid = r_add.json()["id"]
        synth_ghp = _synth_ghp_token()
        r_cfg = client.post(
            f"/integrations/{iid}/configure",
            json={"config": {"nested": {"creds": [synth_ghp]}}},
        )
        assert r_cfg.status_code == 400
        assert r_cfg.json()["detail"] == PLAIN_BOX_HOLDS_KEY

        # C14-B15: /comm/telegram/detect-chat handles non-dict JSON & NaN/Inf/bool chat.id cleanly.
        tg_tok = _synth_tg_token()
        with monkeypatch.context() as mc:
            mc.setattr(comm_pkg, "httpx_get", lambda _u, _p: ["bad_list"])
            r_tg_bad = client.post("/comm/telegram/detect-chat", json={"token": tg_tok})
            assert r_tg_bad.status_code == 400

            mc.setattr(
                comm_pkg,
                "httpx_get",
                lambda _u, _p: {
                    "ok": True,
                    "result": [
                        None,
                        {"message": {"chat": {"id": float("nan")}}},
                        {"message": {"chat": {"id": True}}},
                        {"message": {"chat": {"id": 9001, "first_name": "Pat"}}},
                    ],
                },
            )
            r_tg_ok = client.post("/comm/telegram/detect-chat", json={"token": tg_tok})
            assert r_tg_ok.status_code == 200
            assert r_tg_ok.json()["chats"] == [{"id": 9001, "label": "Pat"}]
    finally:
        app.state.platform.engine.dispose()


# =========================================================================== #
# 6. Track 14D Dashboard UX & Repo Hygiene (C14-D1..C14-D14)
# =========================================================================== #


def test_c14_wire_track_14d_and_repo_hygiene() -> None:
    # 6A. All C14-D1..C14-D14 tags present in c14-dashboard-ux.test.tsx.
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c14-dashboard-ux.test.tsx")
    for tag in (f"C14-D{n}" for n in range(1, 15)):
        assert tag in ux_test_src, f"missing {tag} in c14-dashboard-ux.test.tsx"

    # 6B. Representative Track 14D component markers present in merged dashboard files.
    for rel_comp, markers in (
        ("components/ChatBesidePanel.tsx", ("useDaemonEpoch", "role=\"alert\"")),
        ("components/terminal/TerminalPane.tsx", ("adoptGenRef", "prevAdoptKeyRef")),
        ("components/harness/HarnessSession.tsx", ("prevSlashThreadIdRef", "useDaemonEpoch")),
        ("components/settings/SealedRoomLine.tsx", ("actionError", "busyRef")),
        ("components/chat/ShareChatDialog.tsx", ("resultsThreadRef", "htmlBusyRef")),
        ("components/tools/PublicList.tsx", ("busyRef",)),
        ("components/chat/RunResultCard.tsx", ("encodeURIComponent(startedSession)",)),
        ("app/creative/page.tsx", ("encodeURIComponent(session.terminalId)",)),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing Track 14D marker {marker!r} in {rel_comp}"

    # 6C. Zero <div> nested inside <ErrorNote> across all dashboard TSX components.
    for tsx in sorted(DASHBOARD_DIR.rglob("*.tsx")):
        if "node_modules" in tsx.parts or "__tests__" in tsx.parts:
            continue
        body = _read_lf(tsx)
        for m in re.finditer(r"<ErrorNote\b[^>]*>([\s\S]*?)</ErrorNote>", body):
            assert "<div" not in m.group(1), f"<div> nested inside <ErrorNote> in {tsx}"

    # 6D. When full git history containing BOTH BASE_V1819_1_COMMIT and TRACK_14D_COMMIT
    #     is present (skipped on shallow CI clones), verify Track 14D's exact diff left
    #     dashboard/lib/api.ts & useChatStream.ts untouched and added zero user-visible
    #     spaced em/en dashes. Pinning TRACK_14D_COMMIT (never ..HEAD) prevents future
    #     cycles from breaking on legitimate later edits to those files.
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        has_base = subprocess.run(
            ["git", "cat-file", "-e", f"{BASE_V1819_1_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        has_14d = subprocess.run(
            ["git", "cat-file", "-e", f"{TRACK_14D_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        if has_base.returncode == 0 and has_14d.returncode == 0:
            diff_range = f"{BASE_V1819_1_COMMIT}..{TRACK_14D_COMMIT}"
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
                f"Track 14D must not touch core transport files: {untouched_diff.stdout}"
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
                    code_part = ln[1:].split("//", 1)[0]
                    if " \u2014 " in code_part or " \u2013 " in code_part:
                        bad_dashes.append((cur_file, code_part.strip()[:120]))
            assert bad_dashes == [], f"user-visible spaced em/en dashes added: {bad_dashes}"

        # 6E. CI-safe Chrome add-on git hygiene (NEVER assert node_modules/dist .exists()).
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
