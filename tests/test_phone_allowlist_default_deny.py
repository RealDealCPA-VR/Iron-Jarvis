"""Permanent paired-phone true default-deny invariants (Pattern 3).

Locks in default-deny isolation on both paired-phone boundaries:

1. **Routes (`phone/census.ALLOWED` + `phone/door.PhoneDoor`)**:
   - A newly added synthetic FastAPI route defaults to HTTP 403 ``NOT_YET``
     from a paired phone until explicitly added to ``phone/census.ALLOWED``,
     while the PC still receives 200.
   - Pruned PC-only routes fail closed with 403 ``NOT_YET`` live through
     ``PhoneDoor``.
   - Tight ceiling: ``len(census.ALLOWED) <= 410``.
   - All 335 pinned ``PC_ONLY_ROUTES`` keep their exact refusal class and
     stay outside ``census.ALLOWED``; all 10 Leap 11-b ``FRESH_ROUTES`` stay
     in ``census.ALLOWED`` and outside ``REFUSED``.

2. **Settings (`settings/writer.PHONE_ALLOWED_SETTINGS` + `phone_setting_refusal`)**:
   - A newly added synthetic ``SettingDef`` (even with ``tier="allow"``,
     ``put=True``, ``pc_only=False``, ``destination=""``) defaults to refused
     from a paired phone unless explicitly added to ``PHONE_ALLOWED_SETTINGS``.
   - ``PHONE_PC_ONLY_KEYS`` is derived dynamically from ``schema.SETTINGS``
     so future settings are automatically PC-only with zero census drift.
   - Tight ceiling: ``len(PHONE_ALLOWED_SETTINGS) <= 30``.
   - Narrowing-only switches, ``PHONE_REFUSED_KEYS`` copy, ``d.destination``
     copy & no-op parity, and mutation-only no-op parity remain intact.
"""

from __future__ import annotations

from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.routing import Route, WebSocketRoute

from iron_jarvis.core.config import Config
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import census
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.phone.presses import FRESH_ROUTES
from iron_jarvis.settings import schema
from iron_jarvis.settings import writer as W
from tests._fakes.phone_pc_only import PC_ONLY_ROUTES

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

INSTALL = "install-word-for-default-deny-phone-tests"
PC_IP = "100.100.1.9"
PHONE_IP = "100.64.0.9"
ORIGIN = f"http://{PC_IP}:8789"
SAME = {"Origin": ORIGIN}


def _app_routes(app) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for r in app.routes:
        if isinstance(r, WebSocketRoute):
            out.add(("WS", r.path))
        elif isinstance(r, Route):
            out |= {(m, r.path) for m in (r.methods or []) if m != "HEAD"}
    return out


async def _paired_client(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51009))
    c = httpx.AsyncClient(transport=transport, base_url=ORIGIN, follow_redirects=False)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
    assert r.status_code == 303, r.text
    return c


# --------------------------------------------------------------------------- #
# 1. Ceilings & lockstep route invariants
# --------------------------------------------------------------------------- #


def test_allowlist_ceilings_prevent_creep():
    assert len(W.PHONE_ALLOWED_SETTINGS) <= 30, (
        f"PHONE_ALLOWED_SETTINGS grew to {len(W.PHONE_ALLOWED_SETTINGS)} (> 30 ceiling)"
    )
    assert len(census.ALLOWED) <= 410, (
        f"phone/census.ALLOWED grew to {len(census.ALLOWED)} (> 410 ceiling)"
    )


def test_phone_allowed_settings_keys_are_valid_and_disjoint():
    schema_keys = set(schema.BY_KEY)
    stale = sorted(W.PHONE_ALLOWED_SETTINGS - schema_keys)
    assert not stale, f"PHONE_ALLOWED_SETTINGS contains unknown schema keys: {stale}"
    assert W.PHONE_ALLOWED_SETTINGS.isdisjoint(W.PHONE_REFUSED_KEYS)
    assert W.PHONE_ALLOWED_SETTINGS.isdisjoint(W.PHONE_PC_ONLY_KEYS)
    assert W.PHONE_REFUSED_KEYS.isdisjoint(W.PHONE_PC_ONLY_KEYS)


def test_all_335_pc_only_routes_and_all_10_fresh_routes_stay_green(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc_lockstep"))
    try:
        routes = _app_routes(app)
        assert len(PC_ONLY_ROUTES) == 335
        for (method, template), expected_cls in PC_ONLY_ROUTES.items():
            assert (method, template) in routes, f"stale PC_ONLY_ROUTES row: {(method, template)}"
            assert (method, template) not in census.ALLOWED, (
                f"PC-only route leaked into census.ALLOWED: {(method, template)}"
            )
            got = A.refusal_for(method, template)
            assert got is not None and got.key == expected_cls, (
                f"PC-only route {(method, template)} got {got!r}, expected {expected_cls!r}"
            )

        assert len(FRESH_ROUTES) == 10
        for method, template in FRESH_ROUTES:
            assert (method, template) in routes, f"stale FRESH_ROUTES row: {(method, template)}"
            assert (method, template) in census.ALLOWED, (
                f"Leap 11-b FRESH_ROUTE missing from census.ALLOWED: {(method, template)}"
            )
            assert A.refusal_for(method, template) is None, (
                f"Leap 11-b FRESH_ROUTE unexpectedly refused: {(method, template)}"
            )

        assert census.ALLOWED <= routes, f"stale census.ALLOWED rows: {sorted(census.ALLOWED - routes)}"
        refused = {rt for rt in routes if A.refusal_for(*rt) is not None}
        assert (census.ALLOWED & refused) == set()
    finally:
        app.state.platform.engine.dispose()


def test_live_phone_shell_and_chat_project_routes_remain_allowlisted():
    """Live ``/`` & ``/chat`` shell routes (``NotificationBell`` polled status
    counts, ``KnowledgePanel`` CRUD, and ``ProjectTasks`` deliverable/task/plan
    actions mounted directly on ``/chat``) stay in ``census.ALLOWED`` and
    outside ``phone/allowed.REFUSED``."""
    required_live_ui = (
        ("GET", "/computeruse"),
        ("GET", "/diagnostics"),
        ("GET", "/projects/{project_id}/deliverable"),
        ("GET", "/projects/{project_id}/knowledge/{knowledge_id}"),
        ("PATCH", "/projects/{project_id}/knowledge/{knowledge_id}"),
        ("DELETE", "/projects/{project_id}/knowledge/{knowledge_id}"),
        ("POST", "/projects/{project_id}/task"),
        ("POST", "/projects/{project_id}/task/plan"),
    )
    for rt in required_live_ui:
        assert rt in census.ALLOWED, f"live phone UI route accidentally pruned: {rt}"
        assert A.refusal_for(*rt) is None, f"live phone UI route unexpectedly refused: {rt}"


# --------------------------------------------------------------------------- #
# 2. Live synthetic FastAPI route defaults to 403 from paired phone
# --------------------------------------------------------------------------- #


async def test_synthetic_fastapi_route_defaults_to_403_from_phone(tmp_path: Path, monkeypatch):
    """A brand-new route registered on the FastAPI app without touching
    ``phone/census.ALLOWED`` or ``phone/allowed.REFUSED`` automatically returns
    HTTP 403 ``NOT_YET`` from a paired phone, while succeeding on the PC."""
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc_synth_route"))

    @app.get("/_synthetic_default_deny_probe")
    async def _synthetic_probe():
        return {"ok": True, "route": "synthetic_probe"}

    @app.post("/_synthetic_default_deny_write")
    async def _synthetic_write():
        return {"ok": True, "route": "synthetic_write"}

    door = PhoneDoor(app.state.platform, app)
    app.state.platform.phone_door = door
    try:
        # PC control: both synthetic routes succeed with HTTP 200.
        pc_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51010))
        async with httpx.AsyncClient(
            transport=pc_transport,
            base_url="http://127.0.0.1:8787",
            headers={"Authorization": f"Bearer {INSTALL}"},
        ) as pc:
            assert (await pc.get("/_synthetic_default_deny_probe")).status_code == 200
            assert (await pc.post("/_synthetic_default_deny_write")).status_code == 200

        # Paired phone: both default to HTTP 403 NOT_YET (true default-deny).
        assert ("GET", "/_synthetic_default_deny_probe") not in census.ALLOWED
        assert ("POST", "/_synthetic_default_deny_write") not in census.ALLOWED
        assert A.refusal_for("GET", "/_synthetic_default_deny_probe") is None
        assert A.refusal_for("POST", "/_synthetic_default_deny_write") is None

        c = await _paired_client(door)
        async with aclosing(c):
            for method, path in (
                ("GET", "/api/_synthetic_default_deny_probe"),
                ("POST", "/api/_synthetic_default_deny_write"),
            ):
                r = await c.request(method, path, headers=SAME, json={} if method == "POST" else None)
                assert r.status_code == 403, (method, path, r.status_code, r.text)
                body = r.json()
                assert body["code"] == A.CODE
                assert body["detail"] == A.NOT_YET
                assert body["place"] == A.ON_YOUR_PC

            # Explicit allowlist opt-in flips the route to 200 (proves the gate is real).
            monkeypatch.setattr(
                census,
                "ALLOWED",
                census.ALLOWED | {("GET", "/_synthetic_default_deny_probe")},
            )
            ok = await c.get("/api/_synthetic_default_deny_probe", headers=SAME)
            assert ok.status_code == 200 and ok.json()["ok"] is True
            still_denied = await c.post("/api/_synthetic_default_deny_write", headers=SAME, json={})
            assert still_denied.status_code == 403 and still_denied.json()["detail"] == A.NOT_YET
    finally:
        app.state.platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 3. Synthetic SettingDef defaults to refused from paired phone
# --------------------------------------------------------------------------- #


def test_synthetic_setting_def_defaults_to_refused_from_phone(tmp_path: Path, monkeypatch):
    """A newly added ``SettingDef`` (even with ``tier="allow"``, ``put=True``,
    ``pc_only=False``, ``destination=""``) is refused from a paired phone by
    default unless explicitly added to ``PHONE_ALLOWED_SETTINGS``."""
    syn_key = "synthetic_future_pc_knob"
    syn_def = schema.SettingDef(
        key=syn_key,
        label="Synthetic future PC knob",
        group="general",
        type="bool",
        tier="allow",
        put=True,
        pc_only=False,
        destination="",
    )
    cfg = SimpleNamespace(synthetic_future_pc_knob=False)

    # PC control: always allowed outside phone context.
    assert W.phone_setting_refusal(syn_key, syn_def, True, cfg) is None
    assert W.phone_setting_refusal(syn_key, syn_def, False, cfg) is None

    # Paired phone: both mutation AND unchanged no-op are refused by default.
    with as_phone("phone_dd_1", "Pocket", True):
        for probe in (True, False):
            ref = W.phone_setting_refusal(syn_key, syn_def, probe, cfg)
            assert ref is not None and "on your PC, not from your phone" in ref, (probe, ref)

    # Live ConfigWriter._validate enforces default-deny when registered in schema.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc_synth_setting"))
    try:
        monkeypatch.setitem(schema.BY_KEY, syn_key, syn_def)
        writer = app.state.platform.config_writer
        with as_phone("phone_dd_1", "Pocket", True):
            with pytest.raises(W.SettingError, match="on your PC, not from your phone"):
                writer.apply({syn_key: True}, actor="phone", journal=False)

        # Explicit allowlist opt-in permits the synthetic setting from phone.
        monkeypatch.setattr(W, "PHONE_ALLOWED_SETTINGS", W.PHONE_ALLOWED_SETTINGS | {syn_key})
        with as_phone("phone_dd_1", "Pocket", True):
            assert W.phone_setting_refusal(syn_key, syn_def, True, cfg) is None
    finally:
        app.state.platform.engine.dispose()


def test_previously_open_pc_settings_are_now_default_denied(tmp_path: Path):
    """Settings never used on the phone UI (e.g. ``default_persona``,
    ``capability_search``, ``fleet_savings_baseline``, ``profile.tone``,
    ``notice_work``, ``quiet_hours_enabled``) are now dynamically derived into
    ``PHONE_PC_ONLY_KEYS`` and refused from a paired phone."""
    cfg = Config(home=tmp_path / "home", project_root=tmp_path)
    newly_closed = [
        ("default_persona", "concise"),
        ("capability_search", False),
        ("capability_look_first", False),
        ("capability_route", False),
        ("fleet_savings_baseline", "gpt-5"),
        ("team_notes", False),
        ("notice_work", False),
        ("quiet_hours_enabled", True),
        ("profile.tone", "terse"),
        ("profile.writing_style", "bullets"),
        ("profile.office_style", "custom"),
        ("update_channel", "stable"),
        ("start_with_windows", False),
        ("talk_shortcut", "off"),
    ]
    with as_phone("phone_dd_2", "Pocket", True):
        for key, val in newly_closed:
            assert key not in W.PHONE_ALLOWED_SETTINGS, key
            assert key in W.PHONE_PC_ONLY_KEYS, key
            d = schema.get(key)
            ref = W.phone_setting_refusal(key, d, val, cfg)
            assert ref is not None and "on your PC, not from your phone" in ref, (key, ref)


def test_pinned_refusal_copy_narrowing_and_noop_parity_preserved(tmp_path: Path):
    """Exact refusal copy for ``PHONE_REFUSED_KEYS``, ``d.destination``,
    ``autonomy_kill_switch``, narrowing switches, and mutation-only no-op
    keys stays intact under the default-deny allowlist."""
    cfg = Config(home=tmp_path / "home", project_root=tmp_path)

    with as_phone("phone_dd_3", "Pocket", True):
        # PHONE_REFUSED_KEYS keep Connections copy.
        for key, val in (
            ("lan_access", True),
            ("phone_access", False),
            ("phone_port", 8790),
            ("mcp_passthrough_to_harnesses", True),
        ):
            ref = W.phone_setting_refusal(key, schema.get(key), val, cfg)
            assert ref is not None and "Settings › Connections." in ref, (key, ref)

        # d.destination keeps "sets where your data goes" on mutation and allows no-op.
        d_custom = schema.get("custom_base_url")
        ref_dest = W.phone_setting_refusal("custom_base_url", d_custom, "http://example.invalid/v1", cfg)
        assert ref_dest is not None and "sets where your data goes" in ref_dest
        assert W.phone_setting_refusal("custom_base_url", d_custom, cfg.custom_base_url, cfg) is None

        # Mutation-only PC keys refuse changes while keeping no-op parity.
        d_prov = schema.get("default_provider")
        ref_prov = W.phone_setting_refusal("default_provider", d_prov, "different_provider", cfg)
        assert ref_prov is not None and "on your PC, not from your phone" in ref_prov
        assert W.phone_setting_refusal("default_provider", d_prov, cfg.default_provider, cfg) is None

        # Narrowing-only switches allow narrowing and refuse widening.
        assert W.phone_setting_refusal("autonomy_kill_switch", schema.get("autonomy_kill_switch"), True, cfg) is None
        stop_ref = W.phone_setting_refusal("autonomy_kill_switch", schema.get("autonomy_kill_switch"), False, cfg)
        assert stop_ref == W.PHONE_STOP_WORDS

        assert W.phone_setting_refusal("device.approval_mode", schema.get("device.approval_mode"), "always_ask", cfg) is None
        assert W.phone_setting_refusal("device.approval_mode", schema.get("device.approval_mode"), "accept_edits", cfg) is not None
        assert W.phone_setting_refusal("browser_access", schema.get("browser_access"), "off", cfg) is None
        assert W.phone_setting_refusal("browser_access", schema.get("browser_access"), "read_only", cfg) is not None
        assert W.phone_setting_refusal("jarvis_browser_access", schema.get("jarvis_browser_access"), "off", cfg) is None
        assert W.phone_setting_refusal("jarvis_browser_access", schema.get("jarvis_browser_access"), "interactive", cfg) is not None
        assert W.phone_setting_refusal("voice_speak_backend", schema.get("voice_speak_backend"), "this_pc", cfg) is None
        assert W.phone_setting_refusal("voice_speak_backend", schema.get("voice_speak_backend"), "openai", cfg) is not None
