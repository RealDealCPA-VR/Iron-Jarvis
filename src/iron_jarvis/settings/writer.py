"""THE ONE SETTINGS WRITER (calm UI redesign S2).

Before this, eleven routes changed configuration, and only ``PUT /settings``
left a ledger row with an Undo; the rest called ``_persist_config`` and left
no trace (Iron-Proxy on/off, profile sharing, routing, the kill switch, the
calendar trigger, skill learning, fleet code routing, the default provider
from Connections, MCP auto-approve). Their side effects were copied by hand
and had drifted: undoing a calendar, fleet or browser setting did not re-arm
its loop, so the undo took effect only at the next restart.

Now every change — the Settings page, those routes, Undo, and chat's
``config_set`` — goes through :meth:`ConfigWriter.apply`:

1. resolve every key in the ONE schema (``settings.schema``) — an unknown key
   is refused, a secret is never a setting (it has its own card);
2. validate everything on a throwaway copy before anything changes (one bad
   value must not half-apply), plus the schema's own checks;
3. apply — plain config fields are assigned and persisted together; keys with
   a side effect of their own use that service's own setter (Iron-Proxy,
   profile sharing, the agent browser, per-tool permissions); profile and
   device keys go to their stores;
4. run the live side effects ONCE, the same for a save and an undo (re-point
   local endpoints, re-arm the autonomy / sentinels / calendar / fleet /
   browser loops, refresh the OpenCode cache, retire a backup-copy loop);
5. journal — a ``ToolInvocation`` (``update_settings``) and a
   ``setting_restore`` ``UndoJournal`` row holding the PRIOR values of what
   actually changed (never a secret-looking key), and a ``config.changed``
   event. Undo applies that prior through this same writer (``journal=False``;
   the undo route records the undo itself).

The writer is blocking (it may start a process, write files, probe a folder):
call it from a worker thread, never on the event loop.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ..core.config import is_secret_config_key, persist_config_values
from . import schema
from ..phone.context import UNREADABLE as _PHONE_UNREADABLE, from_phone
from .device import DevicePrefs, valid_device_id

log = logging.getLogger("ironjarvis.settings")


# ---------------------------------------------------------------------------
# NEXT LEAPS 40-b REVIEW: an Undo never writes over a setting changed since.
# A ``setting_restore`` row keeps, beside the ``prior`` values, the values the
# change LEFT (``after``, the same keys: never a secret-looking one). The Undo
# (``restore``) refuses, by the setting's name, when the setting now holds
# something else; ``routes/undo`` also refuses when a LATER recorded change to
# it is still in effect (a change made since that set it back to the same
# value is still a change made since). A row written before the review has no
# ``after``: only the ledger part judges it.
# ---------------------------------------------------------------------------


def plain_value(value: Any) -> Any:
    """*value* as a ``setting_restore`` row keeps it (JSON, ``default=str``),
    so a value read now compares equal to the one the row kept. Pure."""
    return json.loads(json.dumps(value, default=str))


def changed_since_words(labels: list[str]) -> str:
    """The Undo's refusal, by name ("…was changed since…": the words
    ``records_day.plain_skip`` reads as "changed again since"). Pure."""
    names = sorted(dict.fromkeys(str(x) for x in labels if str(x or "").strip())) or ["This setting"]
    one = len(names) == 1
    who = names[0] if one else ", ".join(names[:-1]) + " and " + names[-1]
    return (
        f"{who} {'was' if one else 'were'} changed since, so this Undo would undo that too: "
        f"change {'it' if one else 'them'} in Settings."
    )


#: The descriptor a settings tool's ``capture_undo`` returned, held for ITS
#: OWN ``execute`` (the same arguments object the registry hands both), so
#: the values the change left join the row before the registry writes it.
_HELD_UNDO: ContextVar["tuple[Any, dict[str, Any]] | None"] = ContextVar("ij_setting_held_undo", default=None)


def hold_undo(args: Any, desc: "dict[str, Any] | None") -> "dict[str, Any] | None":
    """Keep *desc* for the ``execute`` of these very *args*; returns *desc*.
    ``None`` clears what an earlier call held."""
    _HELD_UNDO.set((args, desc) if desc is not None else None)
    return desc


def take_held_undo(args: Any) -> "dict[str, Any] | None":
    """The descriptor held for these very *args* (``None`` for any other
    call's), taken once."""
    held = _HELD_UNDO.get()
    _HELD_UNDO.set(None)
    if held is None or held[0] is not args:
        return None
    return held[1]


def settle_after(desc: "dict[str, Any] | None", left: "dict[str, Any]") -> None:
    """Add to *desc*'s envelope the values the change LEFT (*left*,
    ``ChangeSet.after``) for its own ``prior`` keys, in place: the registry
    writes the row from this very dict. Pure; never raises."""
    if not desc:
        return
    try:
        meta = json.loads(desc.get("pre_inline") or "{}")
        prior = meta.get("prior") if isinstance(meta, dict) else None
        if not isinstance(prior, dict):
            return
        meta["after"] = {
            k: plain_value(left[k]) for k in prior if k in left and not is_secret_config_key(str(k))
        }
        desc["pre_inline"] = json.dumps(meta, default=str)
    except Exception:  # noqa: BLE001 — no after: the ledger part still judges the Undo
        log.debug("the values a settings change left could not be kept", exc_info=True)


class SettingChangedSince(ValueError):
    """An Undo refused: a setting it would put back was changed since.
    ``str()`` is :func:`changed_since_words`."""

#: Loops that re-arm live when a key with this prefix changes.
_REARM_GROUPS = ("autonomy", "sentinels", "calendar", "fleet", "browser", "phone")
#: Next leaps 11-a + v1.806.0: the settings a paired phone may never change
#: (who may reach this PC, and opt-in MCP passthrough to Build › Code tools).
#: ``phone/allowed`` lists the routes; this is the one writer.
PHONE_REFUSED_KEYS = frozenset({
    "lan_access",
    "phone_access",
    "phone_port",
    "mcp_passthrough_to_harnesses",
})
PHONE_REFUSED_WORDS = "“{label}” is changed on your PC, not from your phone. Open this on your PC: Settings › Connections."
#: Second review (11-a): a setting that sets WHERE data goes
#: (``SettingDef.destination``: a model server's address, the backup copy
#: folder) is changed on the PC: from a lost phone it would send chats, a key
#: or the whole home to a new place.
PHONE_PLACE_WORDS = (
    "“{label}” sets where your data goes, so it is changed on your PC, not from your phone. Open this on "
    "your PC: Settings."
)
PHONE_STOP_WORDS = (
    "Emergency stop is turned off on your PC, not from your phone. Open this on your PC: Autonomy."
)
#: C8-C1 + C14-C6 + C15-C3: settings that widen PC-only security posture
#: (filesystem roots, sandbox runtime, self-dev, extra/default skill paths,
#: MCP auto-approve, coding/default/routing model configuration, unsealed
#: nightly test folders, cloud voice/recording egress, background triggers,
#: autonomy caps/timeouts, device auto-tools) — never mutated from a paired phone.
PHONE_PC_ONLY_KEYS = frozenset({
    "readable_folders",
    "sandbox_runtime",
    "self_dev_enabled",
    "self_dev_root",
    "extra_skill_paths",
    "mcp_auto_approve",
    "search_roots",
    "obsidian_vault",
    "chat_files_root",
    "pi_sessions_dir",
    "opencode_data_dir",
    "voice_vosk_model_path",
    "fleet_code_route_enabled",
    "fleet_code_task_classes",
    "default_model",
    "routing_model",
    "routing_tiers_json",
    "model_roles",
    "routing_local_ladder",
    "device.auto_tools",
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
    # C16-C10: git worktree isolation, Notion LTM routing, durable memory
    # profile, taught-skill model routing, and local/custom/voice model selection.
    "git_native",
    "notion_database_id",
    "brain_profile",
    "taught_model",
    "opencode_local_models",
    "ollama_model",
    "custom_model",
    "voice_transcribe_model",
    # C17-C11: cloud voice-note consent, media spend/provider, file size cap,
    # local-preference routing, and PC background/power/queue/steward/backup-media switches.
    "prefer_local_when_capable",
    "phone_voice_service",
    "phone_file_max_mb",
    "media_provider",
    "media_ask_when_free",
    "assignments_enabled",
    "build_auto_resume",
    "memory_steward_enabled",
    "backup_mirror_media",
    "keep_awake",
    "keep_running_in_background",
    # C19-C8: PC-impacting folder-rule/browser prompt injection, night-shift
    # window/concurrency, session/step budgets, paid media models, CI review,
    # and background poller cadence settings stay PC-only.
    "chat_folder_rules",
    "browsing_preferences",
    "night_window_start",
    "night_window_end",
    "night_max_at_once",
    "night_task_minutes",
    "max_concurrent_sessions",
    "max_concurrent_children",
    "max_agent_steps",
    "attended_run_steps",
    "build_round_budget",
    "media_default_models",
    "ci_reviewer",
    "autonomy_tick_seconds",
    "sentinels_tick_seconds",
    "calendar_lead_minutes",
    # C20-C5: external coding-tool transcript ingestion, local-vs-cloud quality
    # thresholds, calendar/fleet poller cadence, host code editor, and OCR stay PC-only.
    "other_tools_in_memory",
    "work_recaps_coding_tools",
    "local_quality_bar",
    "local_quality_min_samples",
    "calendar_tick_seconds",
    "fleet_sampling_enabled",
    "fleet_sampling_seconds",
    "code_editor",
    "ocr_enabled",
    # C21-C14: headless-browser reply snapshots, compaction/context windows,
    # task decomposition, background skill curator/recaps/reflect/review LLM spend,
    # unattended approval window, and OCR/media resource budgets stay PC-only.
    "reply_pictures",
    "model_context_windows",
    "context_compaction",
    "decompose_all_tasks",
    "decompose_local_tasks",
    "curator_enabled",
    "curator_min_age_days",
    "curator_stale_after_days",
    "curator_interval_hours",
    "build_reflect",
    "work_recaps",
    "work_recaps_runs",
    "night_review_requests",
    "night_card_wait_minutes",
    "ocr_max_pages",
    "media_inline_wait_s",
    "media_job_max_s",
})
PHONE_SECURITY_WORDS = (
    "“{label}” is changed on your PC, not from your phone. Open this on your PC: Settings."
)


def phone_device_id(phone_id: str) -> str:
    """Deterministic per-phone ``device_prefs`` namespace (C19-C9).

    Returns ``""`` when *phone_id* is missing or unreadable (fail closed).
    """
    pid = str(phone_id or "").strip()
    if not pid or pid == _PHONE_UNREADABLE:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,58}", pid):
        cand = f"phone_{pid}"
        if valid_device_id(cand):
            return cand
    digest = hashlib.sha256(pid.encode("utf-8")).hexdigest()[:24]
    return f"phone_{digest}"


def effective_device_id(device_id: str) -> str:
    """Scope device preferences strictly to the authenticated phone when
    ``from_phone()`` is active so a paired phone can never read or modify
    the PC's or another phone's ``device.*`` settings (C19-C9)."""
    pid = from_phone()
    if pid:
        return phone_device_id(pid)
    return str(device_id or "")


def phone_setting_refusal(key: str, d: schema.SettingDef, value: Any, cfg: Any) -> str | None:
    """Why a paired phone may not apply ``key=value``, or ``None`` when allowed (C8-C1).

    Refuses:
    - ``PHONE_REFUSED_KEYS`` (LAN/phone door exposure, MCP passthrough)
    - ``d.destination`` mutations (where user data goes; unchanged no-ops stay allowed)
    - turning ``autonomy_kill_switch`` off
    - widening ``browser_access`` / ``jarvis_browser_access`` (only ``"off"`` allowed)
      or ``voice_speak_backend`` (only ``"this_pc"`` / ``"system"`` allowed)
    - every ``ask-floor`` setting, every ``floor_when`` widening value
      (``d.tier_for(value) == "ask-floor"``), every ``not d.put`` setting,
      ``PHONE_PC_ONLY_KEYS``, and ``sandbox.*`` / ``permissions.*`` keys.
    """
    if not from_phone():
        return None
    if key in PHONE_REFUSED_KEYS:
        return PHONE_REFUSED_WORDS.format(label=_label(key))
    if d.destination or getattr(d, "pc_only", False):
        cur = getattr(cfg, d.field_name, None)
        if value != cur and not (d.type == "string" and (value or "") == (cur or "")):
            words = PHONE_PLACE_WORDS if d.destination else PHONE_SECURITY_WORDS
            return words.format(label=_label(key))
    if key == "autonomy_kill_switch" and not value:
        return PHONE_STOP_WORDS
    if key == "device.approval_mode" and str(value or "").strip().lower() == "accept_edits":
        return PHONE_SECURITY_WORDS.format(label=_label(key))
    if key in ("browser_access", "jarvis_browser_access") and str(value or "").strip().lower() != "off":
        return PHONE_SECURITY_WORDS.format(label=_label(key))
    if key == "voice_speak_backend" and str(value or "").strip().lower() not in ("this_pc", "system"):
        return PHONE_SECURITY_WORDS.format(label=_label(key))
    if (
        d.tier == "ask-floor"
        or d.tier_for(value) == "ask-floor"
        or not d.put
        or key in PHONE_PC_ONLY_KEYS
        or key.startswith(("sandbox.", "permissions."))
    ):
        return PHONE_SECURITY_WORDS.format(label=_label(key))
    return None
_LOCAL_ENDPOINT_KEYS = ("ollama_base_url", "ollama_model", "custom_base_url", "custom_model")
#: Keys applied by their own service's setter (they persist themselves).
#: v1.433.0 (Wave 1, A2): ``mcp_auto_approve`` joined them — turning it OFF
#: also clears every app's own "run without asking" flag (``_mcp_auto_approve``).
_HOOK_KEYS = frozenset(
    {"iron_proxy_enabled", "profile_share_claude_code", "profile_share_codex",
     "profile_share_pi", "profile_share_opencode", "profile_share_grok", "profile_share_antigravity",
     "agent_browser_enabled",
     "mcp_auto_approve",
     # Next leaps 16-a: search by meaning lives in memory/meaning.py, not in
     # config.toml (``_MEANING`` below).
     "meaning_search"}
)
#: Next leaps 16-a: the row whose value lives in ``memory/meaning`` (its one
#: state holder): read, checked (one probe of the search model) and applied
#: there, so the switch takes effect at once with no restart.
_MEANING = "meaning_search"


#: 10-b review (build-out R2.4): plain config records a PERSON's change of a
#: row (the Settings page, chat: any actor but the phone's own answer and an
#: Undo) sets beside it. ``phone_send_files_answered`` cleared means the
#: phone's earlier per-destination answers no longer decide: every
#: destination is asked again (``comm/files_back.consent``). The answers
#: themselves stay, so an Undo of the change never reads them as wider.
_PERSON_CHANGE_RECORDS: dict[str, dict[str, Any]] = {
    "phone_send_files": {"phone_send_files_answered": ""},
}
_NOT_A_PERSON = frozenset({"phone", "undo"})

#: Next leaps 43-d's release (the 43-b Undo gap): the windows setting the
#: model library's Load writes. A write of it by anyone else (the Settings
#: page, chat, an Undo) makes the keys it changed the user's own again
#: (``fleet.library.forget_load_windows``), under this writer's lock.
_WINDOWS = "model_context_windows"


def _load_actor() -> str:
    from ..fleet.library import LOAD_ACTOR

    return LOAD_ACTOR


def _forget_load_windows(cfg: Any, before: Any, after: Any) -> None:
    try:
        from ..fleet.library import forget_load_windows

        forget_load_windows(getattr(cfg, "home", None), before, after)
    except Exception:  # noqa: BLE001 — a record not forgotten reads as before
        log.debug("could not forget a window Load wrote", exc_info=True)


#: v1.414.0: each "Share my profile with <tool>" setting and its CLI id
#: (``profile/share.CLIS`` — pinned equal).
_SHARE_KEYS: dict[str, str] = {
    "profile_share_claude_code": "claude-code",
    "profile_share_codex": "codex",
    "profile_share_pi": "pi",
    "profile_share_opencode": "opencode",
    "profile_share_grok": "grok",
    "profile_share_antigravity": "antigravity",
}


class SettingError(ValueError):
    """A change was refused; ``str()`` is one plain sentence naming the key."""


#: v1.515.0: the provider whose key belongs to the "your own model server"
#: slot (``custom_base_url``; vault ``custom_api_key``).
SLOT_PROVIDER = "custom"


def slot_key_problem(platform: Any, provider: str) -> str:
    """Why a key for *provider* cannot be saved now, in the Model servers
    page's sentence, or "" (v1.515.0, second review: the slot group 9 left
    open). Only the slot's own key is judged: while ``custom_base_url`` is a
    plain http address off this network the key would travel unencrypted
    (``routes/fleet.key_would_travel_unencrypted``). Every door that saves the
    slot's key asks this BEFORE the key is tested or stored (the test itself
    would send it). Never raises."""
    if str(provider or "").strip().lower() != SLOT_PROVIDER:
        return ""
    try:
        from ..daemon.routes.fleet import KEY_WOULD_TRAVEL_UNENCRYPTED, key_would_travel_unencrypted

        base = str(getattr(getattr(platform, "config", None), "custom_base_url", "") or "")
        return KEY_WOULD_TRAVEL_UNENCRYPTED if key_would_travel_unencrypted(base) else ""
    except Exception:  # noqa: BLE001 — a reading fault never blocks a save
        return ""


@dataclass
class ChangeSet:
    updated: list[str] = field(default_factory=list)
    changed: list[dict[str, Any]] = field(default_factory=list)
    action_id: str = ""
    #: v1.433.0 (Wave 1, A2): the apps whose OWN "run without asking" flag a
    #: change of ``mcp_auto_approve`` to off cleared (names only). Not in
    #: :meth:`as_dict` — the answers every route gives keep their shape; the
    #: chat tool says it in words.
    cleared_auto_approve: list[str] = field(default_factory=list)
    #: v1.449.0 (readiness Wave C, item 24 review): the keys an Undo could NOT
    #: put back, each with the writer's own sentence. Not in :meth:`as_dict`.
    skipped: dict[str, str] = field(default_factory=dict)
    #: 40-b review: what each key of the change holds once it is made (read
    #: under the writer's lock), for its Undo row's ``after``. Not in
    #: :meth:`as_dict`.
    after: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"updated": self.updated, "changed": self.changed, "action_id": self.action_id}


def _label(key: str) -> str:
    try:
        d = schema.get(key)
    except KeyError:
        return key
    if d.pattern:
        return f"{d.label}: {schema.pattern_arg(d, key)}"
    return d.label


class ConfigWriter:
    def __init__(self, d: Any) -> None:
        self.d = d
        self.platform = d.platform
        self.devices = DevicePrefs(self.platform.config.home)
        self._lock = threading.RLock()
        #: 16-a: what ``_validate`` checked for search by meaning, kept for
        #: ``apply`` in the SAME thread (an Undo's pre-check in another
        #: thread can never hand one apply another's model).
        self._meaning_tls = threading.local()

    @property
    def _meaning_ready(self) -> Any:
        return getattr(self._meaning_tls, "ready", None)

    @_meaning_ready.setter
    def _meaning_ready(self, value: Any) -> None:
        self._meaning_tls.ready = value

    # ------------------------------------------------------------------ read
    def current(self, key: str, *, device_id: str = "") -> Any:
        d = schema.get(key)
        cfg = self.platform.config
        if d.store == "device":
            eff_device_id = effective_device_id(device_id)
            if not eff_device_id:
                return None
            return self.devices.get(eff_device_id, key)
        if d.store == "profile":
            from ..profile.store import ProfileStore

            return getattr(ProfileStore(self.platform.engine).get(), d.field_name, None)
        if key == _MEANING:
            from ..memory import meaning

            return meaning.setting_value(self.platform)
        if d.pattern and key.startswith("permissions."):
            tool = schema.pattern_arg(d, key)
            mode = (getattr(cfg, "permissions", {}) or {}).get(tool)
            if tool in schema.WEB_READER_TOOLS and mode == "ask":
                # PG5 (third fix plan): an "ask" an older version stored for
                # web search / web fetch runs them unasked (the gate's rule),
                # so it is shown as what it does — never as "Ask first".
                return "allow"
            return mode
        if "." in d.field_name:
            outer, inner = d.field_name.split(".", 1)
            mapping = getattr(cfg, outer, {}) or {}
            if inner in mapping:
                return mapping[inner]
            dflt = schema.config_default(d)
            return None if dflt is schema._NO_DEFAULT else dflt
        return getattr(cfg, d.field_name, None)

    def linked_keys(self, values: dict[str, Any], *, device_id: str = "") -> list[str]:
        """v1.442.0 (Wave 7 group C): the rows this change also CLEARS.
        ``device.theme`` and ``device.theme_colors`` name the same thing (the
        theme on this device) two ways: a value for one clears the other, so
        the one set last is what the screen shows, and an Undo (which
        snapshots both — ``settings.tools`` ``capture_undo``) puts both back.
        Only a partner that holds a value and is not itself in ``values``."""
        from .theme_colors import LINKED

        out: list[str] = []
        for key, value in values.items():
            partner = LINKED.get(key)
            if partner is None or value is None or partner in values or partner in out:
                continue
            try:
                held = self.current(partner, device_id=device_id)
            except Exception:  # noqa: BLE001 — an unreadable partner is left alone
                continue
            if held is not None:
                out.append(partner)
        return out

    # ------------------------------------------------------------- validate
    def _validate(
        self,
        values: dict[str, Any],
        *,
        restoring: bool = False,
        device_id: str = "",
    ) -> dict[str, Any]:
        """Every value checked before anything changes; returns the cleaned set.

        ``restoring`` (an Undo) relaxes ONE check: a folder in "Folders Jarvis
        may read" that has gone missing since it was saved does not refuse the
        restore — putting a reading limit back is the safe direction, and
        refusing it would leave reads unlimited. Protected folders and the
        installation's own limit are still refused."""
        from ..core.config import Config  # noqa: F401 — the trial copy's type

        cfg = self.platform.config
        trial = cfg.model_copy(deep=True)
        clean: dict[str, Any] = {}
        needs_device = False
        for key, value in values.items():
            try:
                d = schema.get(key)
            except KeyError:
                raise SettingError(f"There is no setting called {key!r}.") from None
            if d.store == "device":
                needs_device = True
            refusal = phone_setting_refusal(key, d, value, cfg)
            if refusal is not None:
                # Next leaps 11-a + C8-C1: PC-only security posture settings are
                # changed on the PC, never from a paired phone (PUT /settings,
                # PUT /settings/values, Undo, or chat's config_set from phone).
                raise SettingError(refusal)
            if value is None and (
                d.store == "device" or d.unset_ok or (d.pattern and key.startswith("permissions."))
            ):
                # "Not set" — a device preference never chosen, a tool with no
                # rule of its own, a desktop-app switch never chosen here
                # (v1.438.0, ``unset_ok``). Restoring it removes the entry.
                clean[key] = None
                continue
            if (
                d.pattern and key.startswith("permissions.")
                and schema.pattern_arg(d, key) in schema.WEB_READER_TOOLS
                and str(value).strip().lower() in ("ask", "ask first")
            ):
                # PG5 (third fix plan): web search / web fetch are Allow or
                # Never run. "Ask first" (or its words) is refused in words —
                # the same sentence chat relays. An Undo that puts back an
                # "ask" an older version stored restores what it did: allow.
                if restoring and value == "ask":
                    value = "allow"
                else:
                    raise SettingError(schema.WEB_READERS_ASK_REFUSAL)
            if d.type == "bool":
                if not isinstance(value, bool):
                    raise SettingError(f"{d.label} must be on or off.")
            elif d.type == "enum":
                allowed = [v for v, _ in d.options]
                if value not in allowed:
                    raise SettingError(f"{d.label} must be one of: {', '.join(map(str, allowed))}.")
            elif d.type == "number":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise SettingError(f"{d.label} must be a number.")
            elif d.type == "string":
                if value is None:
                    value = ""
                if not isinstance(value, str):
                    raise SettingError(f"{d.label} must be text.")
                value = value.strip()
            elif d.type == "list" and not isinstance(value, list):
                raise SettingError(f"{d.label} must be a list.")
            elif d.type == "dict" and not isinstance(value, dict):
                raise SettingError(f"{d.label} must be a set of name: value pairs.")
            if d.check is not None:
                skip_legacy_path = (
                    d.check in schema._LOCAL_PATH_CHECKS
                    and (restoring or value == self.current(key))
                )
                if not skip_legacy_path:
                    try:
                        d.check(value)
                    except ValueError as exc:
                        raise SettingError(f"{d.label} {exc}.") from None
            if d.normalize is not None:
                if key == "nightly_test_folders" and (restoring or value == self.current(key)):
                    pass
                else:
                    try:
                        value = d.normalize(value)
                    except ValueError as exc:
                        raise SettingError(f"{d.label} {exc}.") from None
            refusal_after = phone_setting_refusal(key, d, value, cfg)
            if refusal_after is not None:
                raise SettingError(refusal_after)
            if d.pattern and key.startswith("permissions."):
                self._check_permission(schema.pattern_arg(d, key), value)
            elif key == _MEANING:
                pass  # checked below, by memory/meaning (it is not a config field)
            elif d.store == "config" and "." in d.field_name:
                outer, inner = d.field_name.split(".", 1)
                cur_map = dict(getattr(trial, outer, {}) or {})
                cur_map[inner] = value
                try:
                    setattr(trial, outer, cur_map)
                except Exception:  # noqa: BLE001 — pydantic validate_assignment
                    raise SettingError(f"That is not a valid value for {d.label}.") from None
                value = (getattr(trial, outer, {}) or {}).get(inner, value)
            elif d.store == "config" and "." not in d.field_name:
                try:
                    setattr(trial, d.field_name, value)
                except Exception:  # noqa: BLE001 — pydantic validate_assignment
                    raise SettingError(f"That is not a valid value for {d.label}.") from None
                value = getattr(trial, d.field_name)
            clean[key] = value
        eff_device_id = effective_device_id(device_id)
        if needs_device and not valid_device_id(eff_device_id):
            raise SettingError("a device setting needs this device's id")
        if all(clean.get(k) is not None for k in ("device.theme", "device.theme_colors")):
            # v1.442.0 review: the two rows name ONE theme (settings/
            # theme_colors.LINKED); a value for both in one write has no
            # "set last" and left both stored, contradicting each other.
            raise SettingError(
                f"Pick one theme: {_label('device.theme')} or {_label('device.theme_colors')}, not both."
            )
        if _MEANING in clean:
            # Next leaps 16-a: "on", a model's name or a choice becomes one
            # choice on this network that answered one probe (its sentence when
            # not); the base it built is applied by ``apply`` (no second probe).
            from ..memory import meaning

            try:
                ready = meaning.prepare(self.d, clean[_MEANING], restoring=restoring)
            except ValueError as exc:
                raise SettingError(f"{_label(_MEANING)}: {exc}") from None
            clean[_MEANING] = ready.value
            self._meaning_ready = ready
        if "backup_mirror_dir" in clean and clean["backup_mirror_dir"]:
            from ..maintenance import mirror_dir_problem

            problem = mirror_dir_problem(cfg.home, clean["backup_mirror_dir"])
            if problem:
                raise SettingError(f"backup copy folder: {problem}")
        if (clean.get("self_dev_root") and not restoring
                and clean["self_dev_root"] != self.current("self_dev_root")):
            # Next leaps 21-a: the source folder must hold a copy of Iron
            # Jarvis's source (``core/self_dev._is_iron_jarvis_repo``), said
            # when it is saved, never found out later. Only a CHANGE is judged
            # (a full Settings save sends it back unchanged); an Undo puts back
            # what was there. Blocking (it stats two files): off the loop.
            from pathlib import Path

            from ..core.self_dev import _is_iron_jarvis_repo

            if schema._is_unc_or_device_path(clean["self_dev_root"]):
                raise SettingError(
                    f"{_label('self_dev_root')} must be a local folder on this PC, "
                    "not a network share or device path."
                )
            try:
                ok = _is_iron_jarvis_repo(Path(str(clean["self_dev_root"])).expanduser().resolve())
            except Exception:  # noqa: BLE001 — a folder that cannot be read is not the source
                ok = False
            if not ok:
                raise SettingError(f"{_label('self_dev_root')}: that folder does not hold a copy of Iron "
                                   "Jarvis's source code.")
        if clean.get("custom_base_url") and clean["custom_base_url"] != self.current("custom_base_url"):
            # v1.515.0 (second review, the slot group 9 left open): the "your
            # own model server" slot refuses what the Model servers page
            # refuses, in its words (``routes/fleet.model_server_address_
            # problem``): a name, password, ``?`` or ``#`` in the address, and
            # — while a key is saved for the slot — a plain http address off
            # this network, where the key would travel unencrypted. Only a
            # CHANGE is judged: an address saved before is not re-judged (a
            # full Settings save sends it back unchanged), nor at start-up.
            from ..daemon.routes.fleet import model_server_address_problem

            problem = model_server_address_problem(
                str(clean["custom_base_url"]), keyed=self._slot_keyed()
            )
            if problem:
                raise SettingError(f"{_label('custom_base_url')}: {problem}")
        if clean.get("readable_folders"):
            # v1.356.0 (G81): every folder through the file policy's own door
            # (fs_policy.read_root_problem = root_problem for READING), at
            # write time only — never at load. Blocking (it stats each
            # folder): the writer always runs off the event loop.
            from ..core.fs_policy import read_root_problem

            for folder in clean["readable_folders"]:
                problem = read_root_problem(folder, must_exist=not restoring)
                if problem:
                    raise SettingError(f"{_label('readable_folders')}: {problem}.")
        if clean.get("active_project_id") and clean["active_project_id"] != self.current("active_project_id"):
            # v1.433.0 (Wave 1, A3): the focused project must be a real, active
            # project — the activate route's own rule and words
            # (routes/projects.activate_project). A dangling id tags every new
            # chat and run into a project that is not there (daemon/app's boot
            # check clears one). "" (none) is always allowed; a value equal to
            # the one already set changes nothing, so it is not re-read (a full
            # Settings save must not fail on a project archived since). An Undo
            # back to a project archived or deleted since is refused and skipped.
            problem = self._project_problem(str(clean["active_project_id"]))
            if problem:
                raise SettingError(f"{_label('active_project_id')}: {problem}.")
        if clean.get("default_provider") and clean["default_provider"] != self.current("default_provider"):
            # v1.449.0 (readiness Wave C, item 24 review): the default model's
            # provider must be one this daemon has NOW - a registered provider
            # or Auto. Before this the key was free text, and the Undo of the
            # move a removal makes ("the default moved off the server you
            # removed") put the default straight back on the server that was
            # gone - the state the move exists to prevent. The same rule
            # ``_use_model_refusal`` applies to "use <name> for answers". A
            # value equal to the one already set is not re-checked (a full
            # Settings save must not fail on a name that went away since).
            problem = self._provider_problem(str(clean["default_provider"]))
            if problem:
                raise SettingError(f"{_label('default_provider')}: {problem}")
        if clean.get("account_groups") and not restoring:
            # v1.393.0 (the long-jobs plan's Phase 4): every account a group
            # ADDS is one Iron-Proxy lists now (its CACHED snapshot — never a
            # call), checked at save time only, never at load. An Undo puts
            # back what was saved, so it is not re-checked (an account removed
            # since must not block the restore; it can never take over).
            from ..harness.build_accounts import group_problem

            problem = group_problem(
                getattr(self.platform, "iron_proxy", None), clean["account_groups"],
                kept=getattr(cfg, "account_groups", None),
            )
            if problem:
                raise SettingError(f"{_label('account_groups')}: {problem}.")
        for cli_key, cli in _SHARE_KEYS.items():
            if clean.get(cli_key) is True:
                share = getattr(self.platform, "profile_share", None)
                if share is not None and not share.available(cli):
                    raise SettingError(
                        f"{_label(cli_key).replace('Share my profile with ', '')} is not installed on this PC, "
                        "so there is nothing to share with."
                    )
        return clean

    def _slot_keyed(self) -> bool:
        """Is a key saved for the "your own model server" slot? A vault that
        cannot be read counts as keyed (the stricter rule). Blocking."""
        conns = getattr(self.platform, "connections", None)
        has = getattr(conns, "has_credential", None)
        if not callable(has):
            return False
        try:
            return bool(has(SLOT_PROVIDER))
        except Exception:  # noqa: BLE001 — unreadable: judge as keyed
            return True

    def _project_problem(self, project_id: str) -> str:
        """Why ``project_id`` cannot be the focused project, in the activate
        route's words, or "" when it can. Blocking (one database read)."""
        from ..core.db import session_scope
        from ..core.models import Project

        with session_scope(self.platform.engine) as db:
            project = db.get(Project, project_id)
        if project is None:
            return "no such project"
        if project.status != "active":
            return "unarchive the project first"
        return ""

    @staticmethod
    def _check_permission(tool: str, mode: Any) -> None:
        from ..tools.permissions import DENY_FLOOR_TOOLS

        if mode == "allow" and tool in DENY_FLOOR_TOOLS:
            raise SettingError(
                f"{tool} touches your PC directly, so it can never run without asking."
            )

    # ----------------------------------------------------------------- apply
    def apply(
        self,
        values: dict[str, Any],
        *,
        actor: str,
        device_id: str = "",
        journal: bool = True,
        session_id: str = "settings",
        restoring: bool = False,
    ) -> ChangeSet:
        """Validate, apply, run side effects once, journal. Blocking.
        ``restoring`` is :meth:`restore`'s (see :meth:`_validate`)."""
        with self._lock:
            device_id = effective_device_id(device_id)
            clean = self._validate(values, restoring=restoring, device_id=device_id)
            for partner in self.linked_keys(clean, device_id=device_id):
                clean[partner] = None
            prior = {k: self.current(k, device_id=device_id) for k in clean}
            out = ChangeSet()
            plain: dict[str, Any] = {}
            profile: dict[str, Any] = {}
            device: dict[str, Any] = {}
            cfg = self.platform.config
            for key, value in clean.items():
                d = schema.get(key)
                if d.store == "device":
                    device[key] = value
                elif d.store == "profile":
                    profile[d.field_name] = value
                elif key == "iron_proxy_enabled":
                    self._iron_proxy(bool(value))
                elif key in _SHARE_KEYS:
                    self.platform.profile_share.set_on(_SHARE_KEYS[key], bool(value))
                elif key == "agent_browser_enabled":
                    self._agent_browser(bool(value))
                elif key == "mcp_auto_approve":
                    out.cleared_auto_approve = self._mcp_auto_approve(bool(value))
                elif key == _MEANING:
                    from ..memory import meaning

                    ready = self._meaning_ready
                    if ready is None or ready.value != value:
                        ready = meaning.prepare(self.d, value, restoring=restoring)
                    meaning.commit(self.d, ready, actor=actor)
                    self._meaning_ready = None
                elif d.pattern and key.startswith("permissions."):
                    self._permission(schema.pattern_arg(d, key), "" if value is None else str(value))
                elif "." in d.field_name:
                    outer, inner = d.field_name.split(".", 1)
                    base = plain[outer] if outer in plain else (getattr(cfg, outer, {}) or {})
                    merged = dict(base)
                    merged[inner] = value
                    plain[outer] = merged
                else:
                    plain[d.field_name] = value
                out.updated.append(key)
            if plain:
                # C7-C2: persist BEFORE mutating in-memory cfg so a failed save
                # never leaves live Config diverged from disk.
                persist_config_values(cfg.home, plain)
                for field_name, val in plain.items():
                    setattr(cfg, field_name, val)
            if profile:
                from ..profile.store import ProfileStore

                ProfileStore(self.platform.engine).save(profile)
            if device:
                self.devices.set_many(device_id, device)
            self._side_effects(out.updated)
            now = {k: self.current(k, device_id=device_id) for k in clean}
            out.after = dict(now)
            if _WINDOWS in clean and actor != _load_actor():
                _forget_load_windows(cfg, prior.get(_WINDOWS), now.get(_WINDOWS))
            if actor not in _NOT_A_PERSON:
                records = {f: v for k in clean if prior[k] != now[k]
                           for f, v in _PERSON_CHANGE_RECORDS.get(k, {}).items()}
                if records:
                    persist_config_values(cfg.home, records)
                    for f, v in records.items():
                        setattr(cfg, f, v)
            changed_prior = {k: prior[k] for k in clean if prior[k] != now[k] and not is_secret_config_key(k)}
            out.changed = [
                {"key": k, "label": _label(k), "old": prior[k], "new": now[k]} for k in clean if prior[k] != now[k]
            ]
            if journal and changed_prior:
                out.action_id = self._journal(
                    changed_prior, actor=actor, device_id=device_id, session_id=session_id,
                    after={k: now[k] for k in changed_prior},
                )
            if out.changed:
                self._publish(out, actor)
            return out

    def _provider_problem(self, name: str) -> str:
        """One sentence when *name* is not a provider this daemon has (a
        registered factory, or Auto), else "". A platform with no readable
        provider list (a test double) refuses nothing - the old behaviour."""
        if name in ("auto", "mock"):
            return ""
        pm = getattr(self.platform, "providers", None)
        factories = getattr(pm, "_factories", None)
        try:
            known = set(factories or ())
        except TypeError:
            known = set()
        if not known or name in known:
            return ""
        return (
            f"\u201c{name}\u201d is not a model server or account Iron Jarvis has right now, "
            "so the default was not pointed at it. Connect it first, or pick another from the model menu."
        )

    #: Keys an Undo restores TOGETHER or not at all: a default model put back
    #: without its provider pairs a model with the wrong server.
    _PAIRED_RESTORE: dict[str, tuple[str, ...]] = {"default_provider": ("default_model",)}

    def restore(
        self,
        prior: dict[str, Any],
        *,
        device_id: str = "",
        restore_fn: Any = None,
        after: "dict[str, Any] | None" = None,
    ) -> ChangeSet:
        """Undo: apply the prior values unjournaled (the undo route records the
        reversal). A key that no longer exists or no longer validates is
        skipped, never fatal - and named on ``ChangeSet.skipped`` with the
        reason (v1.449.0), its paired keys (``_PAIRED_RESTORE``) skipped with
        it. ``restore_fn`` (``core.config.restore_config_values``, handed in
        by the undo route) restores the plain config fields in one write;
        everything else - hooked keys, profile, device - goes through
        :meth:`apply`. Side effects run once.

        ``after`` (40-b review: the values the change LEFT, from its row):
        when a setting holds something else now, NOTHING is put back and
        :class:`SettingChangedSince` names it — an Undo never writes over a
        change made since. Checked under the writer's lock, with the
        restore."""
        with self._lock:
            pid = from_phone()
            if pid:
                own_id = phone_device_id(pid)
                has_device_key = any(str(k).startswith("device.") for k in prior)
                if has_device_key and (not own_id or (device_id and device_id != own_id)):
                    raise SettingError(
                        "Device settings for another screen are changed on your PC, not from your phone."
                    )
                if has_device_key:
                    device_id = own_id
            if after:
                moved = self.changed_since(after, device_id=device_id)
                if moved:
                    raise SettingChangedSince(changed_since_words(moved))
            return self._restore(prior, device_id=device_id, restore_fn=restore_fn)

    def changed_since(self, after: "dict[str, Any]", *, device_id: str = "") -> list[str]:
        """40-b review: the names of the settings in *after* that hold
        something else now. A setting that no longer exists is not judged
        (its Undo skips it anyway). Blocking."""
        moved: list[str] = []
        for k, left in after.items():
            try:
                now = plain_value(self.current(str(k), device_id=device_id))
            except Exception:  # noqa: BLE001 — unknown now: its Undo skips it
                continue
            if now != left:
                moved.append(_label(str(k)))
        return moved

    def _restore(self, prior: dict[str, Any], *, device_id: str, restore_fn: Any) -> ChangeSet:
        ok: dict[str, Any] = {}
        skipped: dict[str, str] = {}
        for k, v in prior.items():
            try:
                ok.update(self._validate({k: v}, restoring=True, device_id=device_id))
            except SettingError as exc:
                skipped[k] = str(exc)
        for k, partners in self._PAIRED_RESTORE.items():
            if k in skipped:
                for partner in partners:
                    if partner in ok:
                        ok.pop(partner)
                        skipped[partner] = f"{_label(partner)} travels with {_label(k)}, which could not be restored."
        if restore_fn is None:
            out = self.apply(ok, actor="undo", device_id=device_id, journal=False, restoring=True)
            out.skipped = skipped
            return out

        def _plain(k: str) -> bool:
            d = schema.get(k)
            return d.store == "config" and not d.pattern and "." not in d.field_name and k not in _HOOK_KEYS

        plain = {k: v for k, v in ok.items() if _plain(k)}
        rest = {k: v for k, v in ok.items() if k not in plain}
        with self._lock:
            windows_before = self.current(_WINDOWS) if _WINDOWS in plain else None
            restored = (
                list(restore_fn(self.platform.config, {schema.get(k).field_name: v for k, v in plain.items()}))
                if plain
                else []
            )
            if _WINDOWS in plain:
                # 43-d's release: an Undo's window is no longer Load's.
                _forget_load_windows(self.platform.config, windows_before, self.current(_WINDOWS))
            out = self.apply(rest, actor="undo", device_id=device_id, journal=False, restoring=True)
            self._side_effects(restored)
            out.updated = restored + out.updated
            out.skipped = skipped
            return out

    # ---------------------------------------------------------- side effects
    def _iron_proxy(self, on: bool) -> None:
        svc = getattr(self.platform, "iron_proxy", None)
        if svc is None:
            persist_config_values(self.platform.config.home, {"iron_proxy_enabled": on})
            self.platform.config.iron_proxy_enabled = on
            return
        cfg = self.platform.config
        prev = getattr(cfg, "iron_proxy_enabled", None)
        try:
            svc.set_enabled(on)
        except BaseException:
            if prev is not None:
                cfg.iron_proxy_enabled = prev
            raise
        try:
            svc.start() if on else svc.stop()
        except Exception:  # noqa: BLE001 — the switch is saved; the card shows status.error
            log.debug("iron-proxy start/stop after a settings change failed", exc_info=True)

    def _mcp_auto_approve(self, on: bool) -> list[str]:
        """The global "Run app tools without asking" switch. OFF also clears
        every app's OWN ``auto_approve`` flag: ``mcp_call`` is ONE shared
        permission key, so any flag left behind keeps the blanket grant alive
        at the next start (platform.py, ``mcp.tools.pack_grants_auto``) while
        the switch reads off. This was the Tools page route's own step
        (v1.127.0); chat's ``config_change_protected`` came through here and
        skipped it (v1.433.0, Wave 1 A2). Runs on every OFF, changed or not,
        as the route always did. Returns the names of the apps whose flag
        really let their tools run unasked (``pack_grants_auto`` — the boot
        resolver's own rule): a row holding ``auto_approve = false``, or a
        switched-off app's flag, ran nothing unasked, so it is not counted
        (v1.433.0 review), though its key is taken away all the same."""
        from ..mcp.tools import pack_grants_auto

        cfg = self.platform.config
        values: dict[str, Any] = {"mcp_auto_approve": on}
        cleared: list[str] = []
        new_servers: list[Any] | None = None
        if not on:
            orig_servers = list(getattr(cfg, "mcp_servers", None) or [])
            copied_servers: list[Any] = []
            popped = False
            for s in orig_servers:
                if isinstance(s, dict) and "auto_approve" in s:
                    if pack_grants_auto(s):
                        cleared.append(str(s.get("name") or ""))
                    s_copy = dict(s)
                    s_copy.pop("auto_approve", None)  # absent == off, the add doors' shape
                    copied_servers.append(s_copy)
                    popped = True
                else:
                    copied_servers.append(s)
            if popped:
                new_servers = copied_servers
                values["mcp_servers"] = new_servers
        persist_config_values(cfg.home, values)
        cfg.mcp_auto_approve = on
        if new_servers is not None:
            cfg.mcp_servers = new_servers
        return cleared

    def _agent_browser(self, on: bool) -> None:
        cfg = self.platform.config
        cu_cfg = dict(getattr(cfg, "computer_use", {}) or {})
        cu_cfg["enabled"] = on
        persist_config_values(cfg.home, {"computer_use": cu_cfg})
        cfg.computer_use = cu_cfg
        cu = getattr(self.platform, "computeruse", None)
        if cu is not None:
            cu.policy.enabled = on  # updated IN PLACE: every holder sees it (v1.235.0)

    def persist_collection(self, keys: list[str], *, actor: str = "system") -> None:
        """Persist structured collection config keys (e.g. ``mcp_servers``,
        ``comm``, ``custom_integrations``) under the writer's lock and publish
        ``config.changed`` so every dashboard stays in sync."""
        if not keys:
            return
        with self._lock:
            cfg = self.platform.config
            persist_config_values(cfg.home, {k: getattr(cfg, k, None) for k in keys})
            try:
                from ..daemon.routes.connections import invalidate_model_catalog

                invalidate_model_catalog()
            except Exception:  # noqa: BLE001 — catalog expiry still applies
                pass
            self._publish(ChangeSet(updated=list(keys)), actor)

    def _permission(self, tool: str, mode: str) -> None:
        from ..core.config import default_permissions

        cfg = self.platform.config
        perms = dict(getattr(cfg, "permissions", {}) or {})
        engine = getattr(self.platform, "permissions", None)
        reset_to_default = mode in ("", "None")
        default_mode = default_permissions().get(tool) if reset_to_default else None
        if reset_to_default:
            if default_mode is not None:
                perms[tool] = default_mode
            else:
                perms.pop(tool, None)
        else:
            perms[tool] = mode
        persist_config_values(cfg.home, {"permissions": perms})
        cfg.permissions = perms
        if engine is not None:
            if reset_to_default:
                if default_mode is not None:
                    engine._base[tool] = default_mode
                else:
                    engine._base.pop(tool, None)
            else:
                engine._base[tool] = mode  # the live gate reads this dict

    def _side_effects(self, updated: list[str]) -> None:
        d = self.d
        cfg = self.platform.config
        if "backup_mirror_dir" in updated and not getattr(cfg, "backup_mirror_dir", ""):
            getattr(d, "loop_health", {}).pop("backup_mirror", None)
        rearm = getattr(d, "_live_rearm", None) or {}
        loop = rearm.get("loop")
        if loop is not None:
            groups = [g for g in _REARM_GROUPS if any(k.startswith(g) for k in updated)]
            # v1.362.0: an endpoint URL is a fleet node too (the registry
            # seeds the ollama/custom slots). The sampler starts only when a
            # node exists, so the FIRST endpoint saved here used to leave it
            # off until a restart — and with it the proxy's routing table that
            # tells a cloud-routed name from a local one.
            if "fleet" not in groups and any(k in ("ollama_base_url", "custom_base_url") for k in updated):
                groups.append("fleet")
            for group in groups:
                fn = rearm.get(group)
                if fn is not None:
                    try:
                        loop.call_soon_threadsafe(fn)
                    except Exception:  # noqa: BLE001 — a closed loop (shutdown)
                        pass
        if any(k in _LOCAL_ENDPOINT_KEYS for k in updated):
            try:
                self.platform.providers.configure_local(
                    ollama_base_url=cfg.ollama_base_url,
                    ollama_model=cfg.ollama_model,
                    custom_base_url=cfg.custom_base_url,
                    custom_model=cfg.custom_model,
                )
            except Exception:  # noqa: BLE001 — the next boot picks it up
                pass
        if any(k.startswith("notice_") for k in updated):
            # Next leaps 03-a review: a kind of suggestion about the owner's
            # work switched off (or the whole of it) takes what waits of that
            # kind off the list at once, as its help text says.
            try:
                from ..motivation import notices

                notices.withdraw_switched_off(self.platform)
            except Exception:  # noqa: BLE001 — the list's own read skips them too
                log.warning("suggestions of a switched-off kind could not be taken off the list", exc_info=True)
        if any(k in ("ci_autofix", "ci_autofix_build_code") for k in updated):
            # 22-c: a yes to fixing failed checks by itself is acted on now,
            # not at the watch's next pass.
            try:
                from ..daemon.routes.ci_watch import wake_ci_loop

                wake_ci_loop()
            except Exception:  # noqa: BLE001 — the next pass picks it up
                pass
        if "opencode_local_models" in updated:
            try:
                self.platform.providers.refresh_opencode()
            except Exception:  # noqa: BLE001
                pass
        if updated:
            # v1.332.0: the model catalog is cached; a written setting (an
            # endpoint, a default, a key name) rebuilds it on the next read.
            # Called here, after the write, for apply AND restore alike.
            try:
                from ..daemon.routes.connections import invalidate_model_catalog

                invalidate_model_catalog()
            except Exception:  # noqa: BLE001 — the catalog's own expiry still applies
                pass

    # ---------------------------------------------------------------- record
    def _journal(
        self, prior: dict[str, Any], *, actor: str, device_id: str, session_id: str,
        after: "dict[str, Any] | None" = None,
    ) -> str:
        from ..core.db import session_scope
        from ..core.ids import new_id
        from ..core.models import PermissionMode, ToolInvocation, UndoJournal
        from ..tools.base import Reversibility

        inv_id = new_id("tool")
        keys = sorted(prior)
        try:
            with session_scope(self.platform.engine) as db:
                db.add(
                    ToolInvocation(
                        id=inv_id,
                        session_id=session_id,
                        agent_run_id="",
                        tool="update_settings",
                        args_json=json.dumps({"changed": keys, "actor": actor}),
                        verdict=PermissionMode.ALLOW,
                        ok=True,
                        output="changed " + ", ".join(keys),
                        reversibility=Reversibility.REVERSIBLE.value,
                    )
                )
                db.add(
                    UndoJournal(
                        action_id=inv_id,
                        session_id=session_id,
                        agent_run_id="",
                        tool="update_settings",
                        kind="setting_restore",
                        reversible=True,
                        # 40-b review: ``after``, the values the change left
                        # (the same keys as ``prior``), so its Undo refuses
                        # over a setting changed since (``restore``).
                        pre_inline=json.dumps(
                            {"prior": prior, "device_id": device_id, "after": dict(after or {})}, default=str
                        ),
                    )
                )
                db.commit()
        except Exception:  # noqa: BLE001 — journaling must never break the write
            log.warning("settings change was applied but could not be journaled", exc_info=True)
            return ""
        return inv_id

    def _publish(self, out: ChangeSet, actor: str) -> None:
        bus = getattr(self.platform, "event_bus", None)
        loop = (getattr(self.d, "_live_rearm", None) or {}).get("loop")
        if bus is None or loop is None:
            return
        payload = {
            "keys": out.updated,
            "actor": actor,
            "action_id": out.action_id,
        }
        try:
            import asyncio

            from ..core.events import EventType

            asyncio.run_coroutine_threadsafe(bus.publish(EventType.CONFIG_CHANGED, payload), loop)
        except Exception:  # noqa: BLE001 — an event is a courtesy, the change landed
            log.debug("config.changed publish failed", exc_info=True)
