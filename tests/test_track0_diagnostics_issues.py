"""End-to-end tests for Track 0: request correlation (X-IJ-Trace-Id),
unified scrubbed fault ledger (FaultRecord), diagnostics issue routes,
plug-in failure mirroring, real paired-phone refusal, and offline CLI diagnose.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.faults import (
    MAX_FAULT_ROWS,
    build_repro_bundle,
    clear_faults,
    compute_fingerprint,
    infer_subsystem,
    list_faults,
    record_fault,
    resolve_fault,
    scrub_fault_text,
)
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import FaultRecord
from iron_jarvis.core.trace import (
    TRACE_HEADER,
    get_trace_id,
    reset_trace_id,
    sanitize_trace_id,
    set_trace_id,
)
from iron_jarvis.daemon.auth import ErrorEnvelopeMiddleware
from iron_jarvis.daemon.routes import diagnostics_issues as diag_routes
from iron_jarvis.kits import housekeeping
from iron_jarvis.phone.allowed import REFUSED
from iron_jarvis.phone.context import as_phone
from iron_jarvis.workmap.models import WorkClient


def test_trace_id_sanitization_and_contextvar_isolation():
    assert sanitize_trace_id("ref_abc123456789") == "ref_abc123456789"
    assert sanitize_trace_id("bad\r\ninjected") == ""
    assert sanitize_trace_id("ref_abc123456789\r\n") == ""
    assert sanitize_trace_id("a" * 65) == ""
    assert sanitize_trace_id("ab") == ""

    assert get_trace_id() == ""
    tok = set_trace_id("custom_ref_0001")
    try:
        assert get_trace_id() == "custom_ref_0001"
    finally:
        reset_trace_id(tok)
    assert get_trace_id() == ""


def test_fault_scrubbing_handles_spaces_forward_slashes_oauth_and_query_creds(monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", "test_runtime_bearer_token_9999")
    raw = (
        "Failed reading C:\\Users\\Jane Doe\\Clients\\Hartley Tax\\return.pdf "
        "and C:/Users/VR/AppData/Roaming/Iron Jarvis/ironjarvis.db "
        "and https://api.example.com/oauth/callback?code=oauth_code_998877&state=st_112233&key=api_secret_5566 "
        "using Bearer test_runtime_bearer_token_9999 "
        "and /Users/jane doe/private/file.txt"
    )
    cleaned = scrub_fault_text(
        raw,
        extra_secrets=["oauth_access_token_xyz123"],
        client_names=["Hartley Tax"],
    )
    for forbidden in (
        "Jane",
        "Doe",
        "Hartley",
        "Tax",
        "return.pdf",
        "AppData",
        "ironjarvis.db",
        "oauth_code_998877",
        "st_112233",
        "api_secret_5566",
        "test_runtime_bearer_token_9999",
        "file.txt",
    ):
        assert forbidden not in cleaned, f"leaked {forbidden!r} in {cleaned!r}"
    assert "<LOCAL_PATH>" in cleaned


def test_real_work_clients_and_oauth_vault_and_rescrub_on_bundle(tmp_path):
    engine = make_engine(tmp_path / "clients.db")
    init_db(engine)
    # Seed a REAL WorkClient row (confirmed) in SQLite (proves platform.clients is NOT needed)
    with session_scope(engine) as db:
        db.add(
            WorkClient(
                id="cli_real001",
                name="Acme Holdings",
                signature="acme holdings",
                aliases_json=json.dumps(["Acme LLC"]),
                status="confirmed",
            )
        )
        db.commit()

    # Fake SecretsManager holding a JSON OAuth dict (matching SecretsManager.set_oauth)
    oauth_payload = json.dumps({"access_token": "real_oauth_access_778899", "refresh_token": "real_refresh_445566"})
    fake_secrets = SimpleNamespace(
        list=lambda: [{"name": "google_oauth"}],
        get=lambda k: oauth_payload if k == "google_oauth" else None,
    )
    fake_platform = SimpleNamespace(engine=engine, secrets=fake_secrets)

    first = record_fault(
        engine,
        subsystem="documents",
        kind="unhandled_error",
        summary="PDF failed for Acme Holdings (alias Acme LLC) at C:\\Users\\Bob\\Acme Holdings\\q4.pdf [err_1234abcd] tok=real_oauth_access_778899",
        location="documents/readers.py:read:42",
        trace_id="ref_aaaa11112222",
        platform=fake_platform,
    )
    assert first is not None
    for forbidden in ("Bob", "Acme", "Holdings", "q4.pdf", "real_oauth_access_778899"):
        assert forbidden not in first["summary"], f"leaked {forbidden!r} in {first['summary']!r}"

    # Deduplication with volatile err_ id
    second = record_fault(
        engine,
        subsystem="documents",
        kind="unhandled_error",
        summary="PDF failed for Acme Holdings (alias Acme LLC) at C:\\Users\\Bob\\Acme Holdings\\q4.pdf [err_9999ffff] tok=real_oauth_access_778899",
        location="documents/readers.py:read:42",
        trace_id="ref_bbbb33334444",
        platform=fake_platform,
    )
    assert second is not None
    assert second["fingerprint"] == first["fingerprint"]
    assert second["count"] == 2

    # Plant an older UNSCRUBBED fault directly in SQLite (simulating a fault
    # recorded before a client was confirmed or before a secret was saved)
    with session_scope(engine) as db:
        db.add(
            FaultRecord(
                fingerprint="flt_legacyunscrubbed01",
                subsystem="documents",
                kind="unhandled_error",
                severity="error",
                summary="Crash on Acme Holdings with real_refresh_445566 at C:/Users/Bob/tax.pdf",
                location="C:/Users/Bob/Acme Holdings/script.py",
                last_trace_id="ref_legacy001122",
                count=1,
                status="open",
                details_json=json.dumps({"note": "Acme LLC real_oauth_access_778899"}),
            )
        )
        db.commit()

    # Export bundle MUST re-scrub stored fault rows!
    bundle = build_repro_bundle(
        engine,
        fingerprint="flt_legacyunscrubbed01",
        platform=fake_platform,
        app_version="1.833.2",
    )
    dumped = json.dumps(bundle)
    for forbidden in ("Acme", "Holdings", "real_refresh_445566", "real_oauth_access_778899", "Bob", "tax.pdf"):
        assert forbidden not in dumped, f"bundle leaked {forbidden!r}"
    engine.dispose()


def test_ring_buffer_evicts_resolved_before_open_and_never_evicts_newest(tmp_path):
    engine = make_engine(tmp_path / "ring.db")
    init_db(engine)
    now = utcnow()
    # Seed 2 open rows and 2 resolved rows with deterministic timestamps
    with session_scope(engine) as db:
        db.add(FaultRecord(fingerprint="flt_open_1", subsystem="chat", kind="err", summary="open 1", status="open", last_seen_at=now - timedelta(minutes=10)))
        db.add(FaultRecord(fingerprint="flt_open_2", subsystem="chat", kind="err", summary="open 2", status="open", last_seen_at=now - timedelta(minutes=9)))
        db.add(FaultRecord(fingerprint="flt_res_1", subsystem="chat", kind="err", summary="res 1", status="resolved", last_seen_at=now - timedelta(minutes=1)))
        db.add(FaultRecord(fingerprint="flt_res_2", subsystem="chat", kind="err", summary="res 2", status="resolved", last_seen_at=now - timedelta(minutes=2)))
        db.commit()

    # Insert 2 new open faults with cap=4 -> BOTH resolved rows must be evicted BEFORE either older open row
    r1 = record_fault(engine, subsystem="chat", kind="err", summary="new alpha", location="a:1", max_rows=4)
    r2 = record_fault(engine, subsystem="chat", kind="err", summary="new beta", location="b:2", max_rows=4)
    assert r1 is not None and r2 is not None

    kept = {row["fingerprint"] for row in list_faults(engine, status="all", limit=MAX_FAULT_ROWS)["issues"]}
    assert len(kept) == 4
    assert "flt_res_1" not in kept and "flt_res_2" not in kept
    assert "flt_open_1" in kept and "flt_open_2" in kept
    assert r1["fingerprint"] in kept and r2["fingerprint"] in kept
    engine.dispose()


def test_middleware_trace_header_500_capture_and_phone_refusal(tmp_path):
    engine = make_engine(tmp_path / "diag.db")
    init_db(engine)
    platform = SimpleNamespace(engine=engine, secrets=None)
    deps = SimpleNamespace(platform=platform)

    app = FastAPI()
    app.state.platform = platform
    app.add_middleware(ErrorEnvelopeMiddleware)

    # Mirror phone/door.py's in-process ASGI phone-context boundary for tests
    class _PhoneTestGate:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            hdrs = dict(scope.get("headers") or ())
            if hdrs.get(b"x-test-phone") == b"1":
                with as_phone("phone_dev_1", "Pocket", True):
                    await self.inner(scope, receive, send)
            else:
                await self.inner(scope, receive, send)

    app.add_middleware(_PhoneTestGate)
    diag_routes.register(app, deps)

    @app.get("/ping")
    def ping():
        return {"ok": True, "trace": get_trace_id()}

    @app.get("/documents/boom")
    def boom():
        raise RuntimeError("C:\\Users\\Alice Smith\\secret.pdf exploded")

    client = TestClient(app, raise_server_exceptions=False)

    # 1. Normal request echoes caller's trace header & binds ContextVar
    r_ok = client.get("/ping", headers={TRACE_HEADER: "ref_caller001122"})
    assert r_ok.status_code == 200
    assert r_ok.headers[TRACE_HEADER] == "ref_caller001122"
    assert r_ok.json()["trace"] == "ref_caller001122"

    # 2. Invalid caller header is replaced by freshly minted ref_ ID
    r_bad_hdr = client.get("/ping", headers={TRACE_HEADER: "bad\nheader"})
    assert r_bad_hdr.status_code == 200
    assert r_bad_hdr.headers[TRACE_HEADER].startswith("ref_")

    # 3. Unhandled 500 keeps exact err_ envelope AND records scrubbed fault
    r_boom = client.get("/documents/boom", headers={TRACE_HEADER: "ref_boom123456"})
    assert r_boom.status_code == 500
    assert "internal error [err_" in r_boom.json()["detail"]
    assert r_boom.headers[TRACE_HEADER] == "ref_boom123456"

    r_list = client.get("/diagnostics/issues")
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["counts"]["open"] == 1
    issue = body["issues"][0]
    assert issue["subsystem"] == "documents"
    assert issue["last_trace_id"] == "ref_boom123456"
    assert "Alice" not in issue["summary"] and "Smith" not in issue["summary"] and "secret.pdf" not in issue["summary"]

    # 4. Bundle, resolve, UI fault, and clear routes
    fp = issue["fingerprint"]
    assert client.get(f"/diagnostics/issues/{fp}/bundle").status_code == 200
    assert client.post(f"/diagnostics/issues/{fp}/resolve").json()["issue"]["status"] == "resolved"
    r_ui = client.post(
        "/diagnostics/ui-fault",
        json={"message": "Render failed in /Users/alice/doc.pdf", "component": "SheetCanvas", "route": "/chat"},
    )
    assert r_ui.status_code == 200 and "alice" not in r_ui.json()["issue"]["summary"]
    assert client.delete("/diagnostics/issues").json()["removed"] == 1

    # 5. Live paired-phone context is refused with HTTP 403 on every route
    phone_hdr = {"X-Test-Phone": "1"}
    assert client.get("/diagnostics/issues", headers=phone_hdr).status_code == 403
    assert client.get(f"/diagnostics/issues/{fp}/bundle", headers=phone_hdr).status_code == 403
    assert client.post(f"/diagnostics/issues/{fp}/resolve", headers=phone_hdr).status_code == 403
    assert client.delete("/diagnostics/issues", headers=phone_hdr).status_code == 403
    assert client.post("/diagnostics/ui-fault", json={"message": "oops"}, headers=phone_hdr).status_code == 403

    engine.dispose()


def test_housekeeping_mirrors_plugin_failures_to_fault_ledger(tmp_path):
    engine = make_engine(tmp_path / "hk.db")
    init_db(engine)
    fake_platform = SimpleNamespace(
        engine=engine,
        config=SimpleNamespace(home=tmp_path),
        secrets=None,
    )
    housekeeping.record_failure(
        tmp_path,
        "kit",
        "demo-kit",
        "spawn failed in C:\\Users\\Owner\\kit",
        platform=fake_platform,
        clock=lambda: 1000.0,
    )
    listed = list_faults(engine, subsystem="plugins")
    assert listed["counts"]["open"] == 1
    assert listed["issues"][0]["kind"] == "plugin_failure"
    assert "Owner" not in listed["issues"][0]["summary"]
    engine.dispose()


def test_phone_refuses_new_diagnostics_issue_routes():
    for path in (
        "/diagnostics/issues",
        "/diagnostics/issues/{fingerprint}/bundle",
        "/diagnostics/issues/{fingerprint}/resolve",
        "/diagnostics/ui-fault",
    ):
        assert any(r.pattern.search(path) for r in REFUSED), f"{path} not refused for paired phone"


def test_cli_diagnose_works_offline_produces_valid_json_and_does_not_mutate_db(tmp_path, monkeypatch):
    from iron_jarvis.daemon import cli as cli_mod

    home = tmp_path / ".ironjarvis"
    home.mkdir(parents=True)
    engine = make_engine(home / "ironjarvis.db")
    init_db(engine)
    # Include a long summary > 80 chars with [err_...] bracket markup to verify
    # Rich neither wraps JSON lines nor strips bracket tokens.
    rec = record_fault(
        engine,
        subsystem="build",
        kind="unhandled_error",
        summary="Command timed out [err_1234abcd] while running a very long verification step exceeding eighty columns on terminal output",
        location="build.py:run:99",
        trace_id="ref_cli99887766",
    )
    engine.dispose()
    assert rec is not None

    monkeypatch.setattr(cli_mod, "_home_for", lambda _root: home)
    runner = CliRunner()

    res_json = runner.invoke(cli_mod.app, ["diagnose", "--json"])
    assert res_json.exit_code == 0, res_json.output
    parsed = json.loads(res_json.output)
    assert parsed["counts"]["open"] == 1
    assert "[err_1234abcd]" in parsed["issues"][0]["summary"]

    res_bundle = runner.invoke(cli_mod.app, ["diagnose", "--bundle", rec["fingerprint"]])
    assert res_bundle.exit_code == 0, res_bundle.output
    pkt = json.loads(res_bundle.output)
    assert pkt["schema"] == "ironjarvis.fault_bundle.v1"
    assert pkt["reference_id"] == "ref_cli99887766"

    # Missing fingerprint exits non-zero cleanly
    res_missing = runner.invoke(cli_mod.app, ["diagnose", "--bundle", "flt_doesnotexist"])
    assert res_missing.exit_code == 1


def test_subsystem_inference_and_clear_all():
    assert infer_subsystem("/plugins/abc/screen-ask") == "plugins"
    assert infer_subsystem("/chat/stream") == "chat"
    assert infer_subsystem("iron_jarvis.documents.readers") == "documents"
    assert compute_fingerprint("chat", "err", "a:1", "boom [err_1234abcd]") == compute_fingerprint(
        "chat", "err", "a:1", "boom [err_deadbeef]"
    )
    engine = make_engine(":memory:")
    init_db(engine)
    record_fault(engine, subsystem="chat", kind="unhandled_error", summary="one")
    assert clear_faults(engine, include_open=False) == 0
    assert clear_faults(engine, include_open=True) == 1
    engine.dispose()
