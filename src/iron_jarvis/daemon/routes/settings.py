"""Settings, diagnostics, onboarding and doctor routes.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio

import threading

from fastapi import FastAPI, HTTPException, Request
from pathlib import Path
from pydantic import BaseModel, Field
from typing import Any

from ...core.failures import plain_failure
from .. import app as _app
from ..schemas import RepairBody, RestoreBody, SettingsBody, _SETTINGS_KEYS
from ...core.logging import get_logger

log = get_logger("daemon.maintenance")

#: v1.341.1: how a restore waits out a BRIEFLY held database. `Engine.dispose()`
#: closes only the connections checked IN; a background loop (the sampler, the
#: scheduler, the pane snapshot) holding one for a few milliseconds keeps the
#: `-wal` open, and on a slow CI runner that window failed the gate with
#: "[WinError 32] … ironjarvis.db-wal". The restore aborts BEFORE anything
#: moves on that error (the WAL unlink / DB replace is its first step), so a
#: retry is safe: dispose again and try once more, ~2 s in all. Still held
#: after that = truly in use, 409. H-1 (a Tests gate retry, 2026-12-02): the
#: held connection goes back into the pool it CAME FROM, which the dispose
#: had already replaced, and stays open there (that pool is freed only by a
#: full garbage collection), so a later dispose of the engine's new pool never
#: reached it. Every attempt now disposes each pool the loop replaced, too.
_RESTORE_ATTEMPTS = 20
_RESTORE_RETRY_S = 0.1


class UseModelBody(BaseModel):
    """``POST /onboarding/use-model`` (v1.310.0, W2-1)."""

    provider: str = Field(..., max_length=64)


#: v1.310.0 (W2-1): a subscription CLI is promoted to the INHERITED API name
#: the "Make default" path uses, so the quality dial (which knows anthropic /
#: openai model ids) keeps working; the router serves it through the CLI.
_CLI_INHERITS = {"claude-cli": "anthropic", "codex-cli": "openai"}

#: v1.445.0: the model saved when an answer will come THROUGH a sign-in
#: (Claude Code or Codex). The CLI reads it as "the plan's own default"
#: (``claude_models.native_model`` maps it to the live default row; Codex's
#: ``PLACEHOLDER_MODELS`` runs Codex's own default), never a fixed API id.
PLAN_DEFAULT_MODEL = "subscription"


def promote_model(d, provider: str) -> str:
    """The model to pair with ``provider`` when it becomes the default
    (v1.445.0). When the API name is served THROUGH a sign-in right now
    (``ProviderManager.inherited_from``: a keyless ``anthropic``/``openai``
    served by the logged-in ``claude``/``codex``), it is the plan's own
    default -- the fixed API ids of ``_PROMOTE_DEFAULT_MODEL`` (``gpt-4o-mini``,
    ``claude-opus-4-8``) are API models, and Codex refuses a model its plan
    does not offer, so the first answer after "Use ChatGPT for answers"
    failed. A real key keeps the table's model exactly as before. Never
    raises."""
    try:
        if d.platform.providers.inherited_from(provider):
            return PLAN_DEFAULT_MODEL
    except Exception:  # noqa: BLE001 — a probe fault keeps the old pairing
        pass
    return d._PROMOTE_DEFAULT_MODEL.get(provider, d.platform.config.default_model)


def _use_model_refusal(d, name: str) -> str | None:
    """One plain sentence saying why *name* can't answer right now, or None
    when it can. Reads cached availability only (no CLI is spawned)."""
    from ...onboarding.checklist import provider_label
    from ...onboarding.readiness import USE_MODEL_CLIS, USE_MODEL_LOCAL
    from ...providers.cli_auth import CLI_BINARIES, SIGN_IN_FIX
    from ...providers.manager import API_PROVIDERS

    pm = d.platform.providers
    cfg = d.platform.config
    known = set(API_PROVIDERS) | set(USE_MODEL_CLIS) | set(USE_MODEL_LOCAL)
    try:
        registered = name in pm._factories  # noqa: SLF001
    except Exception:  # noqa: BLE001 — be conservative: unknown
        registered = False
    if not registered:
        shown = name or "that"
        return (
            f"I don't know a model called “{shown}”, so nothing changed. "
            "Pick one from the Connections page."
        )
    if name not in known:
        # v1.310.0 (review): a REAL registered model this one press can't
        # choose (a Grok / OpenCode sign-in, a fleet node, the offline demo)
        # -- say so, and where it CAN be chosen; "I don't know it" was false.
        return (
            f"{provider_label(d.platform, name)} can't be chosen with this "
            "button, so nothing changed. Choose it on the Connections page."
        )
    try:
        if pm.available(name):
            return None
    except Exception:  # noqa: BLE001 — a probe fault reads as "not right now"
        pass
    label = provider_label(d.platform, name)
    if name in USE_MODEL_CLIS:
        binary = CLI_BINARIES[name]
        try:
            status = pm.cli_login_status(name)
        except Exception:  # noqa: BLE001
            status = {}
        if not status.get("installed"):
            tool = "Claude Code" if binary == "claude" else "Codex"
            return (
                f"{tool} isn't installed on this PC, so it can't answer for you "
                "yet. A subscription you use in the web or desktop app can't be "
                "shared with Iron Jarvis — only the command-line tool can."
            )
        return SIGN_IN_FIX[binary]
    if name == "ollama":
        if not (getattr(cfg, "ollama_base_url", None) or "").strip():
            # v1.353.0 (G34): reached only when Ollama is NOT answering on
            # this PC -- a running one is connected by the press itself
            # (``_adopt_local_ollama``), so "add its address" was the wrong
            # step to send anyone to.
            return (
                "Ollama isn't running on this PC, so nothing changed. Start "
                "Ollama (and download a model), then press again."
            )
        return "Ollama isn't answering right now. Make sure it's running, then try again."
    if name == "custom":
        if not (getattr(cfg, "custom_base_url", None) or "").strip():
            return (
                "Your own model server (custom) isn't set up yet. Add its address "
                "on the Connections page first."
            )
        return (
            "Your own model server (custom) isn't answering right now. Make sure "
            "it's running, then try again."
        )
    return f"{label} isn't connected yet. Add its key on the Connections page first."


#: v1.353.0 (G34): the address that connects the Ollama on THIS PC -- the
#: value the connect doors' Ollama press saves (lib/onboarding
#: OLLAMA_LOCAL_URL), so a press here and a press there save the same thing.
OLLAMA_LOCAL_URL = "http://localhost:11434"


def _adopt_local_ollama(d) -> bool:
    """The user pressed "Use Ollama for answers": when no Ollama address is
    saved yet and Ollama answers on this PC with a model, save this PC's
    address as PART OF THAT PRESS (v1.353.0, G34) -- through the one settings
    writer, so it is journaled with Undo and the provider is re-pointed live.

    Before this, a running Ollama was listed but refused ("Add its address on
    the Connections page first") and the one-press offer never named it.
    Never called on its own: only from the explicit press route. BLOCKING (a
    fresh probe, at most the probe's 1.5 s timeout): the route is a sync def
    on the threadpool. Returns True when it saved the address."""
    from ...providers import ollama_seen

    cfg = d.platform.config
    if (getattr(cfg, "ollama_base_url", None) or "").strip():
        return False  # the user's own address stands; never overwritten here
    if not ollama_seen.probe_now(None):
        return False
    import os

    # OLLAMA_HOST names where Ollama listens when it is not the default port;
    # detection probed THAT address, so it is the one to save.
    host = (os.environ.get("OLLAMA_HOST") or "").strip()
    if host:
        from ...providers.cli_detect import OLLAMA_API

        url = OLLAMA_API
    else:
        url = OLLAMA_LOCAL_URL
    try:
        config_writer(d).apply({"ollama_base_url": url}, actor="onboarding_press")
    except Exception:  # noqa: BLE001 — the refusal below then says why
        log.debug("saving the local Ollama address for the press failed", exc_info=True)
        return False
    log.info("Ollama on this PC connected by the user's press: %s", url)
    return True


def adopt_local_server(d, key: str) -> "tuple[str, str | None]":
    """The user pressed for LM Studio or llama.cpp on THIS PC (v1.358.0, lane
    8D): the ``_adopt_local_ollama`` rule for the two other model servers.
    Returns ``(model, refusal)`` — the model it will answer with, or one plain
    sentence saying why nothing changed.

    A FRESH probe first (``providers/local_servers_seen.probe_now`` — one
    read-only GET of its model list, ≤ 1.5 s; the routes that call this are
    sync, so it runs on the threadpool, never on the loop). Then, only when the
    one "your own model server" slot (``custom_base_url``) is EMPTY, its
    documented address and its first chat model are saved through the one
    settings writer (journaled with Undo, the provider re-pointed live). A
    slot already holding THIS address keeps the user's own model choice when
    the server still lists it; a slot holding ANOTHER address is never
    replaced (the refusal says where to add it instead). Nothing is ever
    chosen here: the caller decides whether the press also makes it the
    default."""
    from ...providers import local_servers_seen as lss

    server = lss.server_for(key)
    if server is None:
        return "", "I don't know that model server, so nothing changed."
    cfg = d.platform.config
    seen = lss.probe_now((key,)).get(key)
    if seen is None or not seen.answering:
        if lss.slot_state(cfg, server) == "taken":
            return "", (
                f"Your own model server is already set to {cfg.custom_base_url}, so "
                f"nothing changed. Add {server.name} on the Connections page instead "
                f"(Add an endpoint, then {server.name} on this PC)."
            )
        return "", (
            f"{server.name} isn't answering on this PC with a model to use, so "
            f"nothing changed. Start {server.name}'s server and load a model, then "
            "press again."
        )
    matched_url = seen.effective_base_url
    slot = lss.slot_state(cfg, server, base_url=matched_url)
    if slot == "taken":
        return "", (
            f"Your own model server is already set to {cfg.custom_base_url}, so "
            f"nothing changed. Add {server.name} on the Connections page instead "
            f"(Add an endpoint, then {server.name} on this PC)."
        )
    saved_model = str(getattr(cfg, "custom_model", "") or "").strip()
    model = saved_model if slot == "saved" and saved_model in seen.models else seen.models[0]
    if slot == "free":
        try:
            config_writer(d).apply(
                {"custom_base_url": matched_url, "custom_model": model},
                actor="onboarding_press",
            )
        except Exception:  # noqa: BLE001 — the refusal says it plainly
            log.debug("saving the local %s address for the press failed", server.name, exc_info=True)
            return "", f"I couldn't save {server.name}'s address, so nothing changed. Try again."
        log.info("%s on this PC connected by the user's press: %s", server.name, matched_url)
    return model, None


def _first_local_model(d, name: str) -> str:
    """The FIRST model a configured local endpoint lists ('' when none).

    Not ``config.ollama_model``: that defaults to 'llama3.1' while the wizard
    tells the user to ``ollama pull llama3.2`` -- promoting a model the
    server doesn't have would trade the demo for an error. Discovery is
    cached (~10 min) and may hit the endpoint once: the route is sync, so
    it runs on the threadpool, never on the event loop."""
    from ...providers.discovery import discover_models

    cfg = d.platform.config
    base = (cfg.ollama_base_url if name == "ollama" else cfg.custom_base_url) or ""
    try:
        live = discover_models(
            name,
            lambda: d.platform.providers._cred(name),  # noqa: SLF001
            base_url=base,
        )
    except Exception:  # noqa: BLE001 — discovery degrades to "nothing learned"
        live = []
    # v1.445.0: the model the user TYPED for their own server (the key door's
    # Model field) wins while the server lists it (or lists nothing) -- the
    # door now chooses the server after its Test passed, and the first listed
    # model is not the one the user asked for.
    typed = str(getattr(cfg, "custom_model", "") or "").strip() if name == "custom" else ""
    if typed and (not live or typed in {str(m) for m in live}):
        return typed
    if live:
        return str(live[0])
    return ""


def schema_label(key: str) -> str:
    from ...settings.writer import _label

    return _label(key)


def config_writer(d):
    """THE settings writer for this daemon (``platform.config_writer``),
    made on first use for an app built without one (a test's bare deps)."""
    from ...settings.writer import ConfigWriter

    w = getattr(d.platform, "config_writer", None)
    if w is None:
        w = ConfigWriter(d)
        d.platform.config_writer = w
    return w


def credential_store(d):
    """THE credential store for this daemon (``platform.credential_store``),
    sharing one lock across secure cards, Connections, Secrets and Undo."""
    from ...settings.credentials import CredentialStore

    s = getattr(d.platform, "credential_store", None)
    if s is None:
        s = CredentialStore(d)
        d.platform.credential_store = s
    return s


def diagnostics_snapshot(d_or_platform) -> dict[str, Any]:
    """The body of ``GET /diagnostics`` (never raises), lifted to module level
    in v1.344.0 so the ``app_health`` tool (``tools/selfcare.py``) and the
    route answer from ONE function.

    ``d_or_platform`` is the daemon's deps object (``d``, the route's case) or
    a bare platform: a platform has no ``loop_health`` / ``startup`` /
    orchestrator counters of its own, so those read empty there — the same
    keys, never a different shape.

    ``db_liveness`` (v1.229.0, audit OBS5) is what this really measures: a
    ``SELECT 1`` — the database file opens and answers. ``db_integrity``
    carries the SAME value and is kept for compatibility only; it OVERSTATES,
    because a real integrity check is ``PRAGMA integrity_check`` (a whole-DB
    page scan), which is on-demand via ``POST /diagnostics/repair {"action":
    "db_integrity"}`` and never runs on this polled route. Read ``db_liveness``.
    """
    from sqlalchemy import text

    d = d_or_platform
    platform = getattr(d, "platform", None)
    if platform is None:
        platform, d = d, None
    orchestrator = getattr(d, "orchestrator", None) or getattr(platform, "orchestrator", None)
    cfg = platform.config
    out: dict[str, Any] = {}
    try:
        with platform.engine.connect() as conn:
            # Cheap liveness probe only — a full PRAGMA integrity_check is a
            # whole-DB page scan (hundreds of ms on a large DB) and this endpoint
            # is polled ~every 15s app-wide (NotificationBell). Deep integrity is
            # on-demand via POST /diagnostics/repair {db_integrity}.
            conn.execute(text("SELECT 1")).scalar()
        out["db_liveness"] = "ok"
    except Exception as exc:  # noqa: BLE001
        log.warning("diagnostics db liveness probe failed (%s)", type(exc).__name__)
        out["db_liveness"] = "error: database unavailable"
    out["db_integrity"] = out["db_liveness"]  # compat alias; see docstring
    try:
        db_path = cfg.db_path
        out["db_bytes"] = db_path.stat().st_size if db_path.exists() else 0
        wal = Path(str(db_path) + "-wal")
        out["wal_bytes"] = wal.stat().st_size if wal.exists() else 0
    except Exception:  # noqa: BLE001
        pass
    out["secrets_key_present"] = (cfg.home / "secrets" / ".secrets.key").exists()
    # Real decryptability check (not mere file existence): catches a lost /
    # mismatched key (e.g. a key-less restore) that would silently break every
    # stored credential while still reading as "present".
    try:
        out["secrets_key_valid"] = platform.secrets.key_valid()
    except Exception:  # noqa: BLE001 — diagnostics must never raise
        out["secrets_key_valid"] = False
    out["running_sessions"] = len(getattr(orchestrator, "_running", None) or ())
    out["pending_reviews"] = len(getattr(orchestrator, "_reviews", None) or ())
    # silent-failure visibility
    out["background_loops"] = dict(getattr(d, "loop_health", None) or {})
    # v1.250.0 (S-01): WHERE THE BOOT'S SECONDS WENT — total plus per-phase
    # ms, so "the app takes 6-15 s to open" is a number on the install that
    # shows it instead of a guess on one that does not. The daemon logs the
    # same breakdown as ONE INFO line at startup; this is the copy nobody
    # has to grep a log for. Names and numbers only — the phase names are
    # code identifiers, never a path or a file name, because this blob gets
    # pasted into bug reports.
    try:
        _boot = getattr(d, "startup", None) or {}
        out["startup"] = {
            "total_ms": _boot.get("total_ms"),
            "at": _boot.get("at"),
            "steps_ms": dict(_boot.get("steps_ms") or {}),
        }
    except Exception:  # noqa: BLE001 — diagnostics must never raise
        out["startup"] = {"total_ms": None, "at": None, "steps_ms": {}}
    # v1.229.0 (audit U4): a configured MCP server that did not start, by
    # name with its reason — the Overview hero reads this so "All systems
    # nominal" cannot sit over a pack whose tools every agent is missing.
    try:
        from ...mcp.tools import STATE_OFF as _STATE_OFF
        from ...mcp.tools import load_status as _mcp_load_status
        from ...mcp.tools import pack_enabled as _pack_enabled

        out["mcp_servers"] = [
            {
                "name": str(s.get("name") or ""),
                # v1.311.0: "starting" while the daemon's background load
                # has not heard from the pack yet (boot no longer waits on
                # handshakes), then "ok" / "failed" / "failing" (v1.342.0;
                # "ok" was "ready"); None = never tried. v1.356.0 integrate
                # (G78): "off" for a pack the user switched off (it has no
                # load record by design — "never tried" would misread it).
                "state": _STATE_OFF
                if not _pack_enabled(s)
                else (_mcp_load_status(str(s.get("name") or "")) or {}).get("state"),
                "tools_loaded": len(platform.registry.mcp_names(str(s.get("name") or ""))),
                "last_error": (_mcp_load_status(str(s.get("name") or "")) or {}).get("last_error"),
                # v1.256.0 (R-02): the plain-words cause and the next action,
                # so the hero's "1 thing needs attention" can say WHAT to do.
                "reason": (_mcp_load_status(str(s.get("name") or "")) or {}).get("reason"),
                "fix": (_mcp_load_status(str(s.get("name") or "")) or {}).get("fix"),
            }
            for s in (getattr(cfg, "mcp_servers", None) or [])
            if isinstance(s, dict) and s.get("name")
        ]
    except Exception:  # noqa: BLE001 — diagnostics must never raise
        out["mcp_servers"] = []
    out["tracked_worktrees"] = len(getattr(orchestrator, "_git_sessions", None) or ())
    try:
        rows = [dict(r) for r in (platform.providers.health() or [])]
        fleet = getattr(platform, "fleet", None)
        sampler = getattr(platform, "fleet_sampler", None)
        if rows:
            from ...fleet.registry import FleetRegistry
            from ...fleet.windows import probed_entry_details, vram_spill_telemetry
            from ...harness.local_tuning import local_server_url
            from ...providers.local import is_local_provider
            from ...providers.reply_budget import vram_telemetry

            for row in rows:
                prov = str(row.get("provider") or "")
                if not prov or not is_local_provider(prov):
                    continue
                model_id = ""
                try:
                    model_id = str(platform.providers.default_model(prov) or "")
                except Exception:  # noqa: BLE001
                    model_id = ""
                spilled: "bool | None" = None
                ratio: "float | None" = None
                if fleet is not None and sampler is not None:
                    if model_id:
                        details = probed_entry_details(fleet, sampler, prov, model_id)
                        if details.get("vram_ratio") is not None or details.get("vram_spilled"):
                            spilled = bool(details.get("vram_spilled"))
                            ratio = details.get("vram_ratio")
                    if spilled is None and ratio is None:
                        # Fall back to any loaded model entry on this node's latest snapshot.
                        try:
                            nid = FleetRegistry._node_id_for(prov)
                            node = fleet.get(nid) if nid else None
                            snap = sampler.latest(node.id) if (node is not None and callable(getattr(sampler, "latest", None))) else None
                            for entry in (getattr(snap, "models", None) or ()):
                                if not getattr(entry, "loaded", False):
                                    continue
                                eratio = getattr(entry, "vram_ratio", None)
                                espilled = getattr(entry, "vram_spilled", None)
                                if isinstance(eratio, (int, float)) and not isinstance(eratio, bool):
                                    ratio = round(float(eratio), 4)
                                    spilled = bool(espilled) if isinstance(espilled, bool) else float(eratio) < 1.0
                                    break
                                s_sp, s_rat = vram_spill_telemetry(
                                    getattr(entry, "size_bytes", None),
                                    getattr(entry, "vram_bytes", None),
                                )
                                if s_rat is not None:
                                    spilled, ratio = s_sp, s_rat
                                    break
                        except Exception:  # noqa: BLE001
                            pass
                if spilled is None and ratio is None and model_id:
                    ep = local_server_url(platform, prov, model_id)
                    if ep:
                        rec = vram_telemetry(ep, model_id)
                        if rec is not None:
                            spilled, ratio = bool(rec[0]), rec[1]
                if spilled is not None or ratio is not None:
                    row["vram_spilled"] = bool(spilled)
                    row["vram_ratio"] = ratio
        out["providers"] = rows
    except Exception:  # noqa: BLE001
        out["providers"] = []
    return out


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.post("/config/secret")
    async def config_secret(request: Request) -> dict[str, Any]:
        """The secure credential card posts here (calm UI redesign S4).

        The value goes straight into the encrypted vault through the same
        paths the Connections / Secrets / Notifications pages use; the reply,
        the ledger and every log say only ``stored`` / ``replaced``. The body
        is read raw on purpose: a FastAPI validation error echoes the input,
        and this input is a secret.

        Next leaps 40-b: the card under a reply also sends that reply's
        ``turn_id`` and ``thread_id`` (names only), which the key's ledger
        row keeps, so the line under the reply lists it and its Undo all puts
        it back. A save without them (Connections, the chat box's paste
        guard) belongs to no reply, as before."""
        from ...phone.context import from_phone
        from ...settings.credentials import CredentialError, card_stamp

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Secrets and keys are typed on your PC only, on its secure card. Open this on your PC: Settings › Connections.",
            )

        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="send {name, value}")
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not isinstance(body.get("value"), str):
            raise HTTPException(status_code=400, detail="send {name, value}")
        stamp = card_stamp(body.get("turn_id"), body.get("thread_id"))
        try:
            return await asyncio.to_thread(credential_store(d).store, body["name"], body["value"], stamp=stamp)
        except CredentialError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/config/changes/{change_id}")
    def config_change_lookup(change_id: str) -> dict[str, Any]:
        """Which ledger action a chat card's change is, so its Undo can call
        ``POST /undo/{action_id}`` (the id is minted at capture time, before
        the registry writes the row)."""
        import re as _re

        from sqlmodel import select as _select

        from ...core.db import session_scope
        from ...core.models import ToolInvocation, UndoJournal

        if not _re.match(r"^[A-Za-z0-9_]{4,64}$", change_id):
            raise HTTPException(status_code=404, detail="no such change")
        with session_scope(d.platform.engine) as db:
            row = db.exec(
                _select(UndoJournal).where(
                    UndoJournal.kind.in_(("setting_restore", "secret_restore", "record_restore", "excel_live_restore", "office_live_restore")),  # type: ignore[attr-defined]
                    UndoJournal.pre_inline.contains(f'"change_id": "{change_id}"'),  # type: ignore[union-attr]
                )
            ).first()
            if row is None:
                raise HTTPException(status_code=404, detail="no such change")
            inv = db.get(ToolInvocation, row.action_id)
            undone = bool(getattr(inv, "undone_at", None)) if inv is not None else False
            return {"action_id": row.action_id, "undone": undone}

    @app.get("/settings/values")
    def get_settings_values(device_id: str = "") -> dict[str, Any]:
        """Every setting's current value, read through THE writer (calm UI
        redesign S10): config, this device's preferences and the profile —
        the one store the Settings page and the chat tools share. Family keys
        (per-tool permissions) and credentials are not values."""
        from ...settings import schema as _schema
        from ...settings.writer import effective_device_id

        device_id = effective_device_id(device_id)
        w = config_writer(d)
        out: dict[str, Any] = {}
        for s in _schema.SETTINGS:
            if s.pattern:
                continue
            try:
                out[s.key] = w.current(s.key, device_id=device_id)
            except Exception:  # noqa: BLE001 — an unreadable value reads as unset
                out[s.key] = None
        return {"device_id": device_id, "values": out}

    @app.put("/settings/values")
    def put_settings_values(body: dict[str, Any]) -> dict[str, Any]:
        """Save any settings — config, device, profile — through THE writer
        (redesign S10): validated all-or-nothing, side effects run, one ledger
        row with Undo. The same path a chat change takes, so a change made
        here is in the ledger panel beside the ones made in chat."""
        from ...phone.context import from_phone
        from ...settings import schema as _schema
        from ...settings.writer import PHONE_SECURITY_WORDS, SettingError, _label, effective_device_id

        values = body.get("values")
        if not isinstance(values, dict) or not values:
            raise HTTPException(status_code=400, detail="values must be an object of setting keys")
        unknown = []
        phone_disallowed: list[str] = []
        is_phone = bool(from_phone())
        for k in values:
            key_s = str(k)
            try:
                defn = _schema.get(key_s)
            except KeyError:
                unknown.append(key_s)
                continue
            if is_phone and not defn.put:
                phone_disallowed.append(key_s)
        if unknown:
            raise HTTPException(status_code=400, detail=f"unknown setting(s): {', '.join(sorted(unknown))}")
        if phone_disallowed:
            raise HTTPException(
                status_code=400,
                detail=PHONE_SECURITY_WORDS.format(label=_label(phone_disallowed[0])),
            )
        device_id = effective_device_id(str(body.get("device_id") or ""))
        # v1.438.0 (Wave 4 group C) / C16-C9: the desktop app writes its tray's
        # two switches back here, so the ledger says who changed them. Over a
        # paired phone door, record actor="phone" unconditionally so a phone can
        # never spoof actor="desktop" in the audit ledger.
        if is_phone:
            actor = "phone"
        else:
            actor = "desktop" if body.get("actor") == "desktop" else "settings_page"
        try:
            change = config_writer(d).apply(values, actor=actor, device_id=device_id)
        except SettingError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="a device setting needs a valid device id",
            )
        return change.as_dict()

    @app.post("/runs/busy/not-now")
    def runs_busy_not_now() -> dict[str, Any]:
        """The bell's "Not now" on the busy notice (v1.333.0): the daemon says
        nothing more about busy background runs for 24 hours. "Queue extras"
        is a plain ``PUT /settings/values`` of ``max_concurrent_sessions``."""
        quiet_s = d.orchestrator.snooze_busy_notice()
        return {"ok": True, "quiet_s": quiet_s}

    @app.get("/config/ledger")
    def config_ledger(limit: int = 30) -> dict[str, Any]:
        """The record of configuration changes, newest first (redesign S10,
        the Settings page's "Changed here or in chat" panel): settings,
        records and credentials, made on a page or in chat, each with its
        Undo when one is still possible. Names and summaries only — a
        credential's row never carries a value."""
        import json

        from sqlmodel import select as _select

        from ...core.db import session_scope
        from ...core.models import ToolInvocation, UndoJournal
        from ...settings.records import ledger_tools

        # v1.504.0: the ONE set (records.ledger_tools), which now also names
        # the page-only removals (settings/page_records.PAGE_ONLY_TOOLS).
        tools = set(ledger_tools())
        limit = max(1, min(int(limit or 30), 100))
        with session_scope(d.platform.engine) as db:
            rows = list(
                db.exec(
                    _select(ToolInvocation)
                    .where(ToolInvocation.tool.in_(tools))  # type: ignore[attr-defined]
                    .where(ToolInvocation.ok == True)  # noqa: E712
                    .where(ToolInvocation.undo_of == None)  # noqa: E711
                    .order_by(ToolInvocation.created_at.desc())  # type: ignore[attr-defined]
                    .limit(limit)
                )
            )
            ids = [r.id for r in rows]
            undoable = (
                {
                    j.action_id
                    for j in db.exec(_select(UndoJournal).where(UndoJournal.action_id.in_(ids)))  # type: ignore[attr-defined]
                    if j.reversible
                }
                if ids
                else set()
            )
            out = []
            for r in rows:
                actor = ""
                try:
                    actor = str((json.loads(r.args_json or "{}") or {}).get("actor") or "")
                except (TypeError, ValueError):
                    pass
                out.append(
                    {
                        "action_id": r.id,
                        "tool": r.tool,
                        "summary": (r.output or "")[:200],
                        "where": "chat" if r.session_id == "chat" or actor == "chat" else "here",
                        "at": r.created_at.isoformat() if r.created_at else None,
                        "undoable": r.id in undoable and not r.undone_at,
                        "undone": bool(r.undone_at),
                    }
                )
        return {"changes": out}

    @app.get("/settings/device")
    def get_device_settings(device_id: str = "") -> dict[str, Any]:
        """This device's preferences (theme, approvals, persona…), kept by the
        daemon so chat can set them too (AUDIT Q6)."""
        from ...phone.context import UNREADABLE as _PHONE_UNREADABLE, from_phone
        from ...settings import schema as _schema
        from ...settings.writer import effective_device_id

        if from_phone() == _PHONE_UNREADABLE:
            raise HTTPException(status_code=403, detail="Device settings could not be verified for this phone.")
        device_id = effective_device_id(device_id)
        w = config_writer(d)
        keys = [s.key for s in _schema.SETTINGS if s.store == "device"]
        return {"device_id": device_id, "values": {k: w.current(k, device_id=device_id) for k in keys}}

    @app.put("/settings/device")
    def put_device_settings(body: dict[str, Any]) -> dict[str, Any]:
        from ...phone.context import UNREADABLE as _PHONE_UNREADABLE, from_phone
        from ...settings import schema as _schema
        from ...settings.writer import SettingError, effective_device_id

        pid = from_phone()
        if pid == _PHONE_UNREADABLE:
            raise HTTPException(status_code=403, detail="Device settings could not be verified for this phone.")
        device_id = effective_device_id(str(body.get("device_id") or ""))
        values = body.get("values") if isinstance(body.get("values"), dict) else {}
        values = {k: v for k, v in values.items() if k.startswith("device.")}
        actor = "phone" if pid else "settings_page"
        try:
            change = config_writer(d).apply(values, actor=actor, device_id=device_id)
        except (SettingError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That setting could not be saved.", exc))
        keys = [s.key for s in _schema.SETTINGS if s.store == "device"]
        w = config_writer(d)
        return {
            "device_id": device_id,
            "values": {k: w.current(k, device_id=device_id) for k in keys},
            "changed": change.changed,
            "action_id": change.action_id,
        }

    @app.get("/settings/schema")
    def get_settings_schema() -> dict[str, Any]:
        """The ONE settings schema (calm UI redesign S1): groups, every setting
        (label, help, type, options, tier, restart) and the credential names.
        The Settings page renders from it; chat's config tools are generated
        from the same declaration (``iron_jarvis.settings.schema``)."""
        from ...settings.schema import public_schema

        out = public_schema()
        # Next leaps 03-b: "Send suggestions to Slack": the setting names the
        # service it sends to (the two-way destinations set up now), never a
        # phone. A sync route: the threadpool reads the destinations.
        from ...motivation import notice_phone as _np

        label = _np.setting_label(d.platform)
        for row in out.get("settings") or []:
            if row.get("key") == _np.SETTING:
                row["label"] = label
        return out

    @app.get("/settings")
    def get_settings() -> dict[str, Any]:
        cfg = d.platform.config
        return {"settings": {k: getattr(cfg, k, None) for k in _SETTINGS_KEYS}}

    @app.put("/settings")
    def put_settings(body: SettingsBody) -> dict[str, Any]:
        """Save settings through THE one writer (calm UI redesign S2):
        validated all-or-nothing on a throwaway copy, applied, persisted
        atomically, side effects run live (endpoints re-pointed, loops
        re-armed), journaled with Undo. Keys outside the schema's config
        whitelist are ignored, as they always were."""
        from ...phone.context import from_phone
        from ...settings import schema as _schema
        from ...settings.writer import PHONE_SECURITY_WORDS, SettingError, _label

        cfg = d.platform.config
        is_phone = bool(from_phone())
        candidates = {k: v for k, v in body.values.items() if k in _SETTINGS_KEYS}
        if is_phone:
            for key_s in candidates:
                try:
                    defn = _schema.get(key_s)
                except KeyError:
                    continue
                if not defn.put:
                    raise HTTPException(
                        status_code=400,
                        detail=PHONE_SECURITY_WORDS.format(label=_label(key_s)),
                    )
        actor = "phone" if is_phone else "settings_page"
        try:
            change = config_writer(d).apply(candidates, actor=actor)
        except SettingError as exc:
            message = str(exc)
            if message.startswith("backup copy folder"):
                raise HTTPException(status_code=400, detail=message)
            bad = next((k for k in candidates if k in message or schema_label(k) in message), "")
            raise HTTPException(status_code=400, detail=f"invalid value for {bad}: {message}" if bad else message)
        return {
            "settings": {k: getattr(cfg, k, None) for k in _SETTINGS_KEYS},
            "updated": change.updated,
            "changed": change.changed,
            "action_id": change.action_id,
        }

    @app.get("/diagnostics")
    def diagnostics() -> dict[str, Any]:
        """Read-only health of the running state (never raises).

        ``db_liveness`` (v1.229.0, audit OBS5) is what this endpoint really
        measures: a ``SELECT 1`` — the database file opens and answers.
        ``db_integrity`` carries the SAME value and is kept for compatibility
        only; it OVERSTATES, because a real integrity check is ``PRAGMA
        integrity_check`` (a whole-DB page scan), which is on-demand via
        ``POST /diagnostics/repair {"action": "db_integrity"}`` and never runs
        on this polled route. Read ``db_liveness``.

        v1.344.0: the body is :func:`diagnostics_snapshot` — the ``app_health``
        tool reads the same function, so the route and the tool are ONE truth.
        """
        return diagnostics_snapshot(d)

    @app.get("/diagnostics/errors")
    def diagnostics_errors(limit: int = 50) -> dict[str, Any]:
        """The last WARNING+ log records (v1.229.0, audit OBS5), oldest first:
        ``{ts, level, logger, message}`` from the in-memory ring buffer
        ``core/logging.RecentErrorsHandler`` keeps on the whole logger tree —
        the app's two names and the libraries. Memory only, so it costs
        nothing on the loop; "Copy diagnostics" on Settings → Maintenance
        includes it. Additive; never raises."""
        from ...core.logging import RECENT_ERRORS_CAPACITY, recent_errors

        return {"errors": recent_errors(limit), "capacity": RECENT_ERRORS_CAPACITY}

    @app.get("/maintenance/storage")
    def maintenance_storage(older_than_days: int = 30) -> dict[str, Any]:
        """What Iron Jarvis is keeping on disk, by category (v1.256.0, R-01).

        THE SILENT GROWTH THIS ANSWERS: measured on the live install, 783 MB of
        814 MB was generated media nothing pruned and no screen reported. This is
        that screen. ``candidates`` is the dry run for the clear — the same rules
        the move uses, so the count the user agrees to is the count that moves.

        Read-only. BLOCKING (it walks the media folders), hence a sync def so
        FastAPI runs it in the threadpool rather than on the event loop.
        """
        from ...maintenance import media_candidates, storage_report

        home = d.platform.config.home
        report = storage_report(home)
        report["candidates"] = media_candidates(home, older_than_days)
        report["older_than_days"] = max(0, int(older_than_days))
        return report

    @app.get("/maintenance/backups")
    def maintenance_backups() -> dict[str, Any]:
        """The archives under ``<home>/backups`` (v1.229.0, audit CL7), newest
        first, for Settings → Maintenance → Restore from backup."""
        from ...maintenance import BACKUP_DIRNAME, list_backups, mirror_status

        home = d.platform.config.home
        return {
            "dir": str(home / BACKUP_DIRNAME),
            "backups": list_backups(home),
            # v1.249.0 (R-05): the second-drive copy — folder, whether it is
            # there right now, and the last copy's outcome — for the card.
            "mirror": mirror_status(home, d.platform.config),
        }

    @app.post("/maintenance/restore")
    def maintenance_restore(body: RestoreBody) -> dict[str, Any]:
        """Restore one archive from ``GET /maintenance/backups`` over the live
        home and schedule a daemon stop (v1.229.0, audit CL7); the desktop
        app relaunches it within ~2 s and the process boots on the restored
        state. ``name`` is a file name from the listing, never a path.

        v1.446.0 (ease-of-use review, item 7):
        - BUSY is the update warning's reading (``activity_snapshot``'s
          ``busy``: chat and Chat › Code replies, Build › Code replies and the
          programs they started, working Build terminals, agent runs, workflow
          runs) plus running night tasks and the orchestrator's own live runs,
          refused (409) in plain words naming what runs.
        - A restore can be UNDONE: before anything moves, the current state is
          written as an ordinary backup (``write_safety_backup``) and named in
          the answer (``saved_as``). When that backup cannot be written the
          restore is refused and nothing changes.
        - A database held open is still retried, then refused (v1.341.1)."""
        import threading as _threading

        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="A backup is restored on your PC. Open this on your PC: Settings › System.",
            )

        from .system import _replies_running, activity_snapshot
        from ...maintenance import (
            BACKUP_DIRNAME,
            restore_backup_live,
            restore_busy_words,
            write_safety_backup,
        )

        name = (body.name or "").strip()
        home = d.platform.config.home
        backups_dir = (home / BACKUP_DIRNAME).resolve()
        if (
            not name
            or name != Path(name).name
            or not name.startswith("ironjarvis-backup-")
            or not name.endswith(".tar.gz")
        ):
            raise HTTPException(status_code=400, detail="name must be an archive from GET /maintenance/backups")
        archive = (backups_dir / name).resolve()
        if archive.parent != backups_dir or not archive.is_file():
            raise HTTPException(status_code=404, detail=f"no backup named {name!r}")
        act = activity_snapshot(d)

        def _int(value: Any) -> int:
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError):
                return 0

        try:
            running = len(d.orchestrator._running)
        except Exception:  # noqa: BLE001 — an unreadable registry counts as none
            running = 0
        try:
            from ...harness.night import RUNNING as _NIGHT_RUNNING, rows_in

            night = len(rows_in(d.platform.engine, _NIGHT_RUNNING))
        except Exception:  # noqa: BLE001 — no night table yet is none running
            night = 0
        # CHAT_INFLIGHT (``chat_replies``) counts chat AND Chat › Code replies;
        # the durable registry tells them apart. A night task's turn is a
        # Chat › Code reply, named once as the night task.
        build = _int(_replies_running(d).get("build"))
        counts = {
            "chat_replies": max(0, _int(act.get("chat_replies")) - build),
            "coding_sessions": max(0, build - night),
            "code_replies": _int(act.get("code_replies")),
            "code_serving": _int(act.get("code_serving")),
            "terminals": _int(act.get("busy_panes")),
            "night_tasks": night,
            "background_tasks": max(_int(act.get("active_sessions")), running),
            "workflow_runs": _int(act.get("running_workflow_runs")),
        }
        words = restore_busy_words(counts)
        if act.get("busy") or words:
            raise HTTPException(
                status_code=409,
                detail=words or "Something is still running. Wait for it to finish, or stop it, then restore.",
            )
        # Before anything moves: keep the state about to be replaced, so the
        # restore can be undone by restoring this archive.
        try:
            safety = write_safety_backup(home, engine=d.platform.engine)
        except Exception as exc:  # noqa: BLE001 — any failure means no undo: refuse
            log.warning("restore refused: could not back up the current state first: %s", exc)
            full = isinstance(exc, OSError) and getattr(exc, "errno", None) == 28  # ENOSPC
            raise HTTPException(
                status_code=409,
                detail=(
                    "Nothing was restored. Iron Jarvis couldn't save a backup of your "
                    "current state first, so the restore could not be undone. "
                    + ("The disk is full: free some space, then try again." if full else "Try again in a moment.")
                    # v1.506.0 (north-star 8.1): the raw text is in the log
                    # line above, never on screen.
                )[:600],
            ) from exc
        import time as _time

        held: PermissionError | None = None
        replaced_pools: list[Any] = []
        for attempt in range(_RESTORE_ATTEMPTS):
            # Before EVERY attempt: a connection a background tick had checked
            # out when a pool was disposed went back into THAT pool, not the
            # engine's new one; disposing every pool this loop replaced closes
            # it (a pool closes only connections checked in, never one in use).
            try:
                replaced_pools.append(d.platform.engine.pool)
            except Exception:  # noqa: BLE001 — an engine without a pool has none to close later
                pass
            try:
                d.platform.engine.dispose()
            except Exception:  # noqa: BLE001 — a pool that will not close still gets the replace attempt
                pass
            for pool in replaced_pools:
                try:
                    pool.dispose()
                except Exception:  # noqa: BLE001 — a pool that will not close still gets the replace attempt
                    pass
            try:
                moved = restore_backup_live(home, archive)
                break
            except PermissionError as exc:
                # Nothing moved (see _RESTORE_ATTEMPTS): wait a beat and retry.
                held = exc
                if attempt + 1 < _RESTORE_ATTEMPTS:
                    _time.sleep(_RESTORE_RETRY_S)
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=plain_failure("Nothing was restored: that backup could not be read.", exc)) from exc
        else:
            log.warning("restore refused: the database stayed held open: %s", held)
            raise HTTPException(
                status_code=409,
                detail=(
                    "Nothing was restored: the database is still held open by Iron Jarvis. "
                    "Wait a moment and try again. "
                    f"(Your current state was saved as {safety.name} anyway.)"
                ),
            ) from held
        log.warning(
            "restored %d file(s) from backup %s (the state before it is %s); restarting",
            moved, name, safety.name,
        )
        _threading.Timer(0.5, _app._graceful_stop).start()
        return {
            "ok": True,
            "restored_from": name,
            "files": moved,
            "restart": "scheduled",
            # v1.446.0: the backup of the state this restore replaced.
            "saved_as": safety.name,
            "undo": f"Your previous state was saved as {safety.name}. Restore it to undo this.",
        }

    # v1.504.0 (north-star plan 4.3): a database found damaged at start was
    # set aside and the app started EMPTY, saying so only in the log. The
    # marker it now leaves (core/db.write_set_aside_marker) is read here for
    # Everything › Status and Settings › Maintenance; ONE press restores the
    # newest backup made before it, through the restore above (same busy
    # check, same backup of the current state first, same restart).

    @app.get("/maintenance/set-aside")
    def maintenance_set_aside() -> dict[str, Any]:
        """``{set_aside, latest_good}``: the unanswered marker (which file,
        when, why) and the backup one press would restore, or nulls.
        Sync def: it reads the disk."""
        from ...maintenance import set_aside_status

        return set_aside_status(d.platform.config.home)

    @app.post("/maintenance/set-aside/restore")
    def maintenance_set_aside_restore() -> dict[str, Any]:
        """Restore the newest backup made before the database was set aside,
        then mark the marker answered. Refused (409) in words when there is
        nothing set aside or no backup that old; any refusal of the restore
        itself leaves the marker unanswered."""
        from ...core.db import answer_set_aside_marker
        from ...maintenance import set_aside_status
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="A backup is restored on your PC. Open this on your PC: Settings › System.",
            )

        home = d.platform.config.home
        status = set_aside_status(home)
        if status["set_aside"] is None:
            raise HTTPException(status_code=409, detail="No database was set aside, so there is nothing to restore.")
        good = status["latest_good"]
        if good is None:
            raise HTTPException(
                status_code=409,
                detail="There is no backup from before the database was set aside, so there is nothing to restore.",
            )
        out = maintenance_restore(RestoreBody(name=good["name"]))
        answer_set_aside_marker(home, "restored", backup=good["name"])
        return out

    @app.post("/maintenance/set-aside/keep")
    def maintenance_set_aside_keep() -> dict[str, Any]:
        """The owner keeps the fresh start: the marker is answered (kept on
        disk with the answer) and backups are pruned as usual again."""
        from ...core.db import answer_set_aside_marker
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="A backup is restored on your PC. Open this on your PC: Settings › System.",
            )

        return {"answered": answer_set_aside_marker(d.platform.config.home, "kept_fresh")}

    @app.post("/diagnostics/repair")
    def diagnostics_repair(body: RepairBody) -> dict[str, Any]:
        """Gated, idempotent, in-app remediation — let the app FIX (not just report)
        the common infrastructure problems a daily driver hits, without dropping to
        a shell. Each action is logged and safe to re-run."""
        from sqlalchemy import text
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Database repair and maintenance run on your PC only. Open this on your PC: Settings › System.",
            )

        action = body.action
        if action in ("db_vacuum", "prune_events"):
            # v1.226.0: VACUUM holds an EXCLUSIVE lock for its whole duration;
            # every write a live session / workflow run makes meanwhile waits
            # up to busy_timeout (30s) and then FAILS the step. Refuse honestly
            # while anything is actually writing, naming what is running.
            from .system import activity_snapshot

            act = activity_snapshot(d)
            if act["active_sessions"] or act["writing_workflow_runs"]:
                what = []
                if act["active_sessions"]:
                    what.append(f"{act['active_sessions']} session(s) running")
                if act["writing_workflow_runs"]:
                    what.append(f"{act['writing_workflow_runs']} workflow run(s) running")
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"cannot {action} while work is in flight ({', '.join(what)}) — "
                        "it would lock the database out from under them; wait for "
                        "them to finish or cancel them, then retry"
                    ),
                )
        if action == "db_integrity":
            with d.platform.engine.connect() as conn:
                res = conn.execute(text("PRAGMA integrity_check")).scalar()
            return {"action": action, "ok": res == "ok", "result": res}
        if action == "db_vacuum":
            # Standalone VACUUM (compact/defragment) — run outside a transaction
            # via the raw DBAPI connection in autocommit, as the offline CLI does.
            # C6-C1: always restore `isolation_level` inside an inner `finally`
            # (and invalidate the pooled connection if restoration fails or on
            # error for file-backed pools) so a failed VACUUM never poisons a
            # pooled SQLite connection into permanent autocommit.
            raw = d.platform.engine.raw_connection()
            invalidated = False
            try:
                dbapi = getattr(raw, "dbapi_connection", None) or raw.connection
                old_iso = dbapi.isolation_level
                dbapi.isolation_level = None  # VACUUM cannot run inside a transaction
                try:
                    dbapi.execute("VACUUM")
                finally:
                    restored = False
                    try:
                        dbapi.isolation_level = old_iso
                        restored = dbapi.isolation_level == old_iso
                    except Exception:
                        restored = False
                    if not restored:
                        try:
                            raw.invalidate()
                            invalidated = True
                        except Exception:
                            pass
            except Exception:
                if not invalidated:
                    is_mem = getattr(getattr(d.platform.engine, "url", None), "database", None) in (
                        None,
                        "",
                        ":memory:",
                    )
                    if not is_mem:
                        try:
                            raw.invalidate()
                        except Exception:
                            pass
                raise
            finally:
                raw.close()
            return {"action": action, "ok": True, "result": "vacuumed"}
        if action == "prune_events":
            from ...core.db import prune_events

            n = prune_events(d.platform.engine, body.older_than_days, vacuum=True)
            return {"action": action, "ok": True, "result": f"pruned {n} event(s) + vacuumed"}
        if action == "backup_now":
            from ...maintenance import mirror_loop_health, mirror_status, run_auto_backup

            cfg = d.platform.config
            # v1.249.0 (R-05): a manual backup is copied to the second drive
            # too, and its outcome refreshes the loop entry — plugging the
            # drive back in and pressing Back up now clears a stale failure.
            p = run_auto_backup(cfg.home, engine=d.platform.engine, config=cfg)
            status = mirror_status(cfg.home, cfg)
            entry = mirror_loop_health(status)
            if entry is not None:
                d.loop_health["backup_mirror"] = entry
            return {"action": action, "ok": True, "result": str(p), "mirror": status}
        if action == "clear_media":
            # v1.256.0 (R-01): MOVES old generated media into <home>/trash/<stamp>/
            # and names what it moved. It does not delete: the undo journal's two
            # file kinds cannot reverse "remove bytes that already existed" (one
            # needs a pre-image of the very bytes being freed, the other inverts
            # to unlinking), so recoverability is the move itself and freeing the
            # disk is the separate `purge_trash` press.
            from ...maintenance import clear_media

            res = clear_media(d.platform.config.home, body.older_than_days)
            log.warning(
                "cleared %d media file(s) (%d bytes) to %s",
                res["moved"], res["bytes"], res["trash"] or "(nothing moved)",
            )
            return {"action": action, "ok": True, **res}
        if action == "purge_trash":
            # The deliberate second press: after this the cleared MEDIA is gone.
            # Only what clear_media put in the trash (its cleared-media folders);
            # files other features set aside there keep their way back. The
            # numbers are what actually left the disk; `failed` is what did not.
            from ...maintenance import purge_trash

            res = purge_trash(d.platform.config.home)
            log.warning(
                "deleted %d cleared media file(s) (%d bytes) for good; %d could not be deleted",
                res["deleted"], res["bytes"], res["failed"],
            )
            return {"action": action, **res, "ok": not res["failed"]}
        if action == "recheck":
            from ...onboarding import doctor as _doctor

            return {"action": action, "ok": True, "result": _doctor(d.platform)}
        raise HTTPException(
            status_code=400,
            detail=(
                f"unknown repair action '{action}' "
                "(db_integrity | db_vacuum | prune_events | backup_now | clear_media | "
                "purge_trash | recheck)"
            ),
        )

    @app.get("/onboarding")
    def onboarding() -> dict[str, Any]:
        from ...onboarding import readiness

        return readiness(d.platform)

    # Serialises the check-then-write below: two quick presses (wizard + the
    # Overview card) must not both read "still mock" and race the write.
    use_model_lock = threading.Lock()

    @app.post("/onboarding/use-model")
    def onboarding_use_model(body: UseModelBody) -> dict[str, Any]:
        """The ONE explicit "use this for answers" press (v1.310.0, W2-1).

        THE TRAP IT CLEARS: a signed-in Claude Code / Codex user (or a fresh
        Ollama) is "connected", so the wizard never opens -- but the default
        never left the offline ``mock``, and their first answer was the
        scripted "Done. Wrote RESULT.md". Boot and rescan must NOT promote
        silently (cloud-vs-local is the user's privacy decision), so the
        wizard doors, the Overview card and the chat empty state all call
        this one route when the user presses.

        It replaces ONLY the untouched ``mock`` (or blank) default -- a
        user's own choice is never overwritten: that answers 200 with
        ``promoted: null`` and a sentence naming the choice. Unknown or
        unusable -> 409 with one plain sentence. A success is persisted
        exactly like ``POST /connections/{p}/default`` (config.toml + the
        default_provider/default_model /health reports). Sync on purpose:
        a local endpoint's model listing may touch the network, and the
        threadpool keeps that off the event loop.
        """
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="The default AI service is changed on your PC. Open this on your PC: Settings › Connections.",
            )
        from ...onboarding.checklist import default_is_mock, provider_label

        def already_chose() -> dict[str, Any]:
            current = str(d.platform.config.default_provider)
            return {
                "promoted": None,
                "reason": (
                    f"You already chose {provider_label(d.platform, current)} "
                    "for answers, so nothing changed. You can switch any "
                    "time on the Connections page."
                ),
            }

        name = (body.provider or "").strip().lower()
        # v1.358.0 (lane 8D): LM Studio / llama.cpp answering on this PC are
        # chosen in one press like a detected Ollama: the press connects the
        # server into the "your own model server" slot (never replacing a
        # saved one) and then promotes it like any custom endpoint.
        from ...providers.local_servers_seen import KEYS as _LOCAL_SERVER_KEYS

        adopted_model = ""
        if name in _LOCAL_SERVER_KEYS:
            if not default_is_mock(d.platform):
                return already_chose()
            adopted_model, adopt_refusal = adopt_local_server(d, name)
            if adopt_refusal is not None:
                raise HTTPException(status_code=409, detail=adopt_refusal)
            name = "custom"
        if name == "ollama":
            # v1.353.0 integrate: a press that will change nothing (the user
            # already chose a model -- a second window's press) saves nothing
            # either: it says so BEFORE the address is touched, instead of
            # saving it and then answering "nothing changed".
            if not default_is_mock(d.platform):
                return already_chose()
            # v1.353.0 (G34): one press connects a running Ollama AND chooses
            # it -- the doors offer "Use Ollama (on this PC) for answers" as
            # soon as /health's cached probe sees it.
            _adopt_local_ollama(d)
        refusal = _use_model_refusal(d, name)
        if refusal is not None:
            raise HTTPException(status_code=409, detail=refusal)

        if name in _CLI_INHERITS:
            target = _CLI_INHERITS[name]
            # v1.310.0 (review): promote to the API name ONLY while that name
            # is SERVED THROUGH this sign-in. ``available(target)`` is also
            # true when the user has their own Anthropic/OpenAI key (env var
            # or vault) -- and a stored key always wins over the CLI, so the
            # door labelled "your Claude Code sign-in" would bill every answer
            # to the pay-per-use key. Otherwise (a key present, or inheritance
            # turned off) the CLI itself answers on its own subscription model
            # (the rescan rows' name).
            if d.platform.providers.inherited_from(target) == name:
                # v1.445.0: the plan's own default, never a fixed API id.
                model = PLAN_DEFAULT_MODEL
            else:
                target, model = name, "subscription"
        elif name in ("ollama", "custom"):
            target, model = name, (adopted_model or _first_local_model(d, name))
            if not model:
                # v1.449.0 (readiness Wave C, item 21): never a command to
                # type. The connect door has a "Download a starter model"
                # press, and Ollama's own window downloads models too.
                hint = (
                    " Press “Download a starter model” on the connect door, or add one in"
                    " Ollama's own window,"
                    if name == "ollama"
                    else " Add one,"
                )
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{provider_label(d.platform, name)} is running, but it has "
                        f"no model yet.{hint} then try again."
                    ),
                )
        else:
            target = name
            # v1.445.0: an API name served through a sign-in gets the plan's
            # default; a pasted key keeps the table's model.
            model = promote_model(d, name)

        with use_model_lock:
            if not default_is_mock(d.platform):
                return already_chose()
            config_writer(d).apply(
                {"default_provider": target, "default_model": model},
                actor="onboarding_press",
            )
        log.info("default model chosen by the user's press: %s/%s", target, model)
        return {"promoted": {"provider": target, "model": model}, "reason": ""}

    @app.get("/doctor")
    def doctor_ep() -> dict[str, Any]:
        from ...onboarding import doctor

        # Pass the live platform so doctor also runs RUNTIME checks (model
        # connected, secrets key valid, DB integrity) — the failures a daily
        # driver actually hits, not just machine prerequisites.
        return doctor(d.platform)
