"""THE SETTINGS SCHEMA — every setting, declared once (calm UI redesign S1).

Before this, a setting lived in three hand-kept places that drifted: the
dashboard's ``FIELDS`` list (labels, hints, sections), the daemon's
``_SETTINGS_KEYS`` whitelist (what ``PUT /settings`` accepts), and nothing at
all for chat. The drift was real: ``comm_trust`` was rendered and PUT by the
page and silently dropped by the whitelist (fixed in v1.320.2).

Now this module is the one declaration, and everything else is generated
from it:

* ``GET /settings/schema`` → the dashboard Settings page (groups, sections,
  labels, help, options, restart notes);
* :func:`daemon_keys` → the ``PUT /settings`` whitelist;
* the chat config tools (``config_list`` / ``config_get`` / ``config_set``)
  and their per-key permission tiers (``config_set:<key>``);
* secrets (:data:`SECRETS`) → the credential card, never a value in chat.

STORES. ``config`` = a field on ``core.config.Config`` (config.toml, validated
by the Config model on a trial copy); ``profile`` = a field of the one
``UserProfileRecord`` (``profile.store``); ``device`` = a per-device
preference the daemon keeps per device id (``settings.device``) and the
dashboard mirrors locally (theme, approval default…).

TIERS (AUDIT §6, approved): ``allow`` applies at once (then a "changed" card
with Undo); ``ask`` asks first with one press (a standing "always" grant may
lift it later); ``ask-floor`` asks every time and is never lifted by a grant.
``floor_when`` names VALUES that raise a key to ``ask-floor`` (turning a
safety off is not the same act as turning it on).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from . import theme_colors as _theme_colors

GROUPS: tuple[tuple[str, str, str], ...] = (
    ("models", "Models", "Which AI answers, and how."),
    ("connections", "Connections", "Accounts, keys, apps and where alerts go."),
    ("automation", "Agents & automation", "Limits for agent runs and the work that runs by itself."),
    ("memory", "Memory & you", "Who you are, how you like answers, and what is shared."),
    ("permissions", "Permissions & ledger", "What may run without asking, and the record of changes."),
    ("appearance", "Appearance", "How Iron Jarvis looks on this device."),
    ("system", "System", "Updates, backups, storage and power-user options."),
)
GROUP_IDS = tuple(g[0] for g in GROUPS)

TIERS = ("allow", "ask", "ask-floor")
TYPES = ("bool", "enum", "string", "number", "list", "dict")
STORES = ("config", "profile", "device")


@dataclass(frozen=True)
class SettingDef:
    key: str
    label: str
    group: str
    type: str
    help: str = ""
    section: str = ""
    options: tuple[tuple[str, str], ...] = ()
    tier: str = "ask"
    #: Values that raise this key's tier to ``ask-floor``.
    floor_when: tuple[Any, ...] = ()
    restart: bool = False
    #: Folded under "▸ <section>" in its group.
    advanced: bool = False
    aliases: tuple[str, ...] = ()
    store: str = "config"
    placeholder: str = ""
    #: The attribute / field the value lives in (defaults to ``key``).
    attr: str = ""
    #: Extra validation beyond the store's own (raises ValueError).
    check: Callable[[Any], None] | None = field(default=None, compare=False, repr=False)
    #: A family of keys: ``key`` ends in ``.{name}`` (e.g. ``permissions.{tool}``).
    pattern: bool = False
    #: False = not accepted by the generic ``PUT /settings``: the key has its
    #: own route with its own side effect (Iron-Proxy start/stop, writing the
    #: CLI's instruction file, clearing per-pack flags), as it always had.
    #: Chat's ``config_set`` still changes it — through the writer, which runs
    #: that same side effect.
    put: bool = True
    #: v1.438.0 (Wave 4 group C): the value may be "not set" (``None``) — a
    #: row that was never chosen here, such as the desktop app's own switches
    #: (the tray decides until one is). An Undo back to "not set" removes the
    #: value again.
    unset_ok: bool = False
    #: v1.438.0: when a change takes effect, said after it in chat ("The
    #: desktop app picks this up within about 15 seconds."), for a row the
    #: daemon does not act on itself. "" = at once (or ``restart``).
    applies: str = ""
    #: v1.442.0 (Wave 7 group C): checks the value AND returns its one stored
    #: form (raises ValueError with words, like ``check``). For a value with
    #: a shape of its own (``device.theme_colors``).
    normalize: Callable[[Any], Any] | None = field(default=None, compare=False, repr=False)
    #: Fourth fix plan PG1 (D3 option B): this row sets WHERE Iron Jarvis's
    #: data goes; plain words for what goes there ("your chats when your model
    #: server answers them"). Chat's change of it to a new place off this PC
    #: asks every time, Allow once only (``settings/tools._ConfigChangeBase.
    #: spend_check``); the tier, and so the Settings page, is unchanged.
    #: ``tools/destinations.py`` lists every such row.
    destination: str = ""
    #: C13-C1: True for routing/provider settings that a paired phone may never
    #: mutate (refused in ``settings/writer.phone_setting_refusal``), without
    #: marking them as URL/folder ``destination`` rows in ``access_summary``.
    pc_only: bool = False

    @property
    def field_name(self) -> str:
        return self.attr or self.key

    def tier_for(self, value: Any) -> str:
        """The tier for setting THIS value (a floor value raises it)."""
        if self.floor_when and value in self.floor_when:
            return "ask-floor"
        return self.tier

    def public(self) -> dict[str, Any]:
        """The shape ``GET /settings/schema`` serves (no callables)."""
        return {
            "key": self.key,
            "label": self.label,
            "group": self.group,
            "section": self.section,
            "type": self.type,
            "help": self.help,
            "options": [{"value": v, "label": lbl} for v, lbl in self.options],
            "tier": self.tier,
            "floor_when": list(self.floor_when),
            "restart": self.restart,
            "advanced": self.advanced,
            "aliases": list(self.aliases),
            "store": self.store,
            "placeholder": self.placeholder,
            "secret": False,
            "pattern": self.pattern,
            **({"unset_ok": True} if self.unset_ok else {}),
            # Wave D review: the value a fresh install holds, so the Settings
            # page can say a folded expert row was CHANGED from it (absent =
            # not known: a device or profile row, a pattern row).
            **({"default": dflt} if (dflt := config_default(self)) is not _NO_DEFAULT else {}),
        }


_NO_DEFAULT = object()


def config_default(d: "SettingDef") -> Any:
    """The Config field's own default for a config-store row, else
    ``_NO_DEFAULT``. JSON-native values only; never raises."""
    if d.store != "config" or d.pattern:
        return _NO_DEFAULT
    try:
        import json

        from ..core.config import Config

        outer, _, inner = d.field_name.partition(".")
        field = Config.model_fields.get(outer)
        if field is None or field.is_required():
            return _NO_DEFAULT
        value = field.get_default(call_default_factory=True)
        if inner:
            if not isinstance(value, dict) or inner not in value:
                return _NO_DEFAULT
            value = value[inner]
        json.dumps(value)
        return value
    except Exception:
        return _NO_DEFAULT


@dataclass(frozen=True)
class SecretDef:
    """A credential. Set only through the credential card (never config_set),
    stored in the encrypted vault, never echoed back."""

    name: str
    label: str
    group: str
    help: str = ""
    #: Vault key; ``{x}`` is filled from the request (a provider, a channel).
    vault_key: str = ""
    pattern: bool = False
    aliases: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        return {
            "key": self.name,
            "label": self.label,
            "group": self.group,
            "help": self.help,
            "secret": True,
            "pattern": self.pattern,
            "tier": "ask-floor",
            "aliases": list(self.aliases),
        }


def _phone_port(value: Any) -> None:
    """Next leaps 11-a: the phone's door never takes Iron Jarvis's own ports."""
    from ..phone.door import port_problem

    problem = port_problem(value)
    if problem:
        raise ValueError(problem)


def _range(lo: float, hi: float | None = None) -> Callable[[Any], None]:
    def check(v: Any) -> None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("must be a number")
        if v < lo or (hi is not None and v > hi):
            raise ValueError(f"must be between {lo} and {hi}" if hi is not None else f"must be at least {lo}")

    return check


def _night_time(v: Any) -> None:
    """v1.398.0: a night-window time ("23:00")."""
    from ..harness.night_window import check_time

    check_time(v)


def _is_unc_or_device_path(raw: Any) -> bool:
    """True when *raw* carries a NUL byte or spells a UNC network share or
    Windows device/NT namespace path (``\\\\host\\share``, ``//host/share``,
    ``\\/host\\share``, ``/\\host/share``, ``\\\\?\\...``, ``\\\\.\\...``,
    ``\\??\\...``, ``/??/...``). Pure lexical check (zero SMB/NTLM I/O; C20-C12)."""
    text = str(raw or "")
    if "\x00" in text:
        return True
    norm = text.strip().strip("\"'").strip().replace("/", "\\")
    if norm.startswith(("\\\\", "\\??\\")):
        return True
    from ..core import fs_policy

    return fs_policy._network_text(text)


def _check_local_path(value: Any) -> None:
    """Refuse UNC network share, device/NT namespace, and NUL-byte paths on
    local folder/path settings (C20-C12)."""
    if value is None or value == "":
        return
    if _is_unc_or_device_path(value):
        raise ValueError("must be a local folder on this PC, not a network share or device path")


def _check_local_path_list(value: Any) -> None:
    """Refuse UNC network share, device/NT namespace, and NUL-byte entries in
    local folder list settings (C20-C12)."""
    if value is None:
        return
    if isinstance(value, str):
        items: list[Any] = value.splitlines()
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return
    for item in items:
        if not str(item or "").strip():
            continue
        if _is_unc_or_device_path(item):
            raise ValueError("must list local folders on this PC, not network shares or device paths")


_LOCAL_PATH_CHECKS = (_check_local_path, _check_local_path_list)


def _nightly_folders(v: Any) -> list[str]:
    """28-c: the nightly test's folders, one full location each, kept once."""
    _check_local_path_list(v)
    from ..harness_bench.replay_folders import clean

    return clean(v)


#: v1.393.0: the Group choice's own words (the Iron-Proxy card says them too —
#: dashboard/lib/ironProxy.ts ``GROUP_HELP``, pinned equal).
ACCOUNT_GROUPS_HELP = (
    "Accounts in the same group can take over from each other when one reaches its limit. "
    "Work and personal accounts should be in different groups."
)
#: The most groups, and accounts in one group, a save may hold.
ACCOUNT_GROUPS_MAX = 20
ACCOUNT_GROUP_SIZE_MAX = 20


def _brain_profile_shape(value: Any) -> None:
    """A Brain Profile id or "" (v1.406.0). Whether the id still exists is
    the brain routes' business; ``brain.profiles.resolve`` reads a stale id
    as no profile."""
    import re as _re

    if not isinstance(value, str) or (value and not _re.fullmatch(r"bp_[A-Za-z0-9_-]{1,64}", value)):
        raise ValueError("must be one of the profiles in Settings › Memory & you")


def _browsing_preferences_text(value: Any) -> None:
    """v1.454.0 / C22-C9: the browsing preferences reach every browser turn's
    prompt, and from chat a model writes them, so they are capped in words and
    strict-scanned fail-closed for an instruction planted for the assistant."""
    from ..core.config import BROWSING_PREFERENCES_MAX

    text = str(value or "")
    if len(text) > BROWSING_PREFERENCES_MAX:
        raise ValueError(f"must be at most {BROWSING_PREFERENCES_MAX} characters (these are {len(text)})")
    if text.strip():
        from ..core.promptguard import scan_context

        try:
            blocked = bool(
                scan_context(text, source="browsing preferences", cap=None, strict=True).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so they were not saved; "
                "write them in your own words"
            )


def _persona_setting_text(value: Any) -> None:
    """C22-C9: cap and strict-promptguard-scan ``default_persona`` and
    ``device.chat_persona`` fail-closed (free-text values are injected verbatim
    as the system prompt via ``personas.store.resolve_prompt``)."""
    from ..core.promptguard import scan_context
    from .records_self import PERSONA_TEXT_MAX

    text = str("" if value is None else value)
    if len(text) > PERSONA_TEXT_MAX:
        raise ValueError(
            f"must be at most {PERSONA_TEXT_MAX} characters (these are {len(text)})"
        )
    cleaned = text.strip()
    if not cleaned:
        return
    if re.fullmatch(r"[a-z0-9_-]{1,64}", cleaned):
        return
    try:
        blocked = bool(
            scan_context(cleaned, source="persona", cap=None, strict=True).blocked
        )
    except Exception:  # noqa: BLE001 — fail closed on scan error
        blocked = True
    if blocked:
        raise ValueError(
            "read like an instruction planted for the assistant, so it was not saved; "
            "write it in your own words"
        )


def _profile_about_text(value: Any) -> None:
    """C18-C6: cap and strict-promptguard-scan ``profile.about`` (injected into
    every system prompt under '# Who you are working with'), fail-closed."""
    from ..core.promptguard import scan_context
    from ..profile.store import _LIMITS

    text = str("" if value is None else value)
    cap = _LIMITS["about"]
    if len(text) > cap:
        raise ValueError(f"must be at most {cap} characters (these are {len(text)})")
    if text.strip():
        try:
            blocked = bool(
                scan_context(text, source="profile about", cap=None, strict=True).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so they were not saved; "
                "write them in your own words"
            )


def _profile_preset_or_text(field: str, source_label: str, preset_attr: str):
    """C18-C6: cap and strict-promptguard-scan profile style/tone fields that
    accept either a known preset key or short custom text (rendered verbatim in
    every system prompt via ``profile.presets.instruction``)."""

    def _check(value: Any) -> None:
        from ..core.promptguard import scan_context
        from ..profile import presets as _presets
        from ..profile.store import _LIMITS

        text = str("" if value is None else value)
        cap = _LIMITS[field]
        if len(text) > cap:
            raise ValueError(f"must be at most {cap} characters (these are {len(text)})")
        cleaned = text.strip()
        if not cleaned:
            return
        known = getattr(_presets, preset_attr, {})
        if cleaned in known:
            return
        try:
            blocked = bool(
                scan_context(cleaned, source=source_label, cap=None, strict=True).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so they were not saved; "
                "write them in your own words"
            )

    return _check


def _profile_accessibility_value(value: Any) -> None:
    """C18-C6: allow empty string or a known accessibility preset key."""
    from ..profile.presets import ACCESSIBILITY
    from ..profile.store import _LIMITS

    text = str("" if value is None else value)
    cap = _LIMITS["accessibility"]
    if len(text) > cap:
        raise ValueError(f"must be at most {cap} characters (these are {len(text)})")
    cleaned = text.strip()
    if cleaned and cleaned not in ACCESSIBILITY:
        allowed = ", ".join(sorted(ACCESSIBILITY))
        raise ValueError(f"must be empty or one of: {allowed}")


def _profile_rules_text(value: Any) -> None:
    """v1.438.0 / C22-C9 (Wave 4 group C): "Formatting rules" reach EVERY
    prompt (the profile block), and from chat a model writes them — so they
    are capped in words (the store would cut them silently) and strict-scanned
    fail-closed for an instruction planted for the assistant."""
    from ..profile.store import _LIMITS

    text = str(value or "")
    cap = _LIMITS["formatting_rules"]
    if len(text) > cap:
        raise ValueError(f"must be at most {cap} characters (these are {len(text)})")
    if text.strip():
        from ..core.promptguard import scan_context

        try:
            blocked = bool(
                scan_context(text, source="formatting rules", cap=None, strict=True).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so they were not saved; "
                "write them in your own words"
            )


def _profile_voice_card_text(value: Any) -> None:
    """Cap and strict-promptguard-scan ``profile.voice_card`` fail-closed
    (reaches every prompt, C22-C9)."""
    from ..profile.store import _LIMITS

    text = str(value or "")
    cap = _LIMITS["voice_card"]
    if len(text) > cap:
        raise ValueError(f"must be at most {cap} characters (these are {len(text)})")
    if text.strip():
        from ..core.promptguard import scan_context

        try:
            blocked = bool(
                scan_context(text, source="voice card", cap=None, strict=True).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so it was not saved; "
                "write it in your own words"
            )


def _profile_voice_source_text(value: Any) -> None:
    """Cap ``profile.voice_source`` to the profile store's own limit."""
    from ..profile.store import _LIMITS

    text = str(value or "")
    cap = _LIMITS["voice_source"]
    if len(text) > cap:
        raise ValueError(f"must be at most {cap} characters (these are {len(text)})")


def _normalize_profile_office_style(value: Any) -> str:
    """Mask secrets BEFORE clipping to ``_LIMITS['office_style']`` (1,200 chars),
    then strict-promptguard-scan fail-closed. Returns the normalized string or
    raises ``ValueError`` in plain words."""
    from ..core.promptguard import scan_context
    from ..detections.redact import mask as _mask_secret
    from ..profile.store import _LIMITS

    raw = str("" if value is None else value)
    masked = str(_mask_secret(raw) or "") if raw.strip() else ""
    cap = _LIMITS["office_style"]
    cleaned = masked.strip()[:cap]
    if cleaned:
        try:
            blocked = bool(
                scan_context(
                    cleaned,
                    source="office preferences",
                    cap=None,
                    strict=True,
                ).blocked
            )
        except Exception:  # noqa: BLE001 — fail closed on scan error
            blocked = True
        if blocked:
            raise ValueError(
                "read like an instruction planted for the assistant, so they were not saved; "
                "write them in your own words"
            )
    return cleaned


def _language_options() -> tuple[tuple[str, str], ...]:
    """The answer languages the profile knows (``profile.language.LANGUAGES``),
    with "any" first — the value "" (no constraint, today's behaviour)."""
    from ..profile.language import LANGUAGES

    return (("", "Any language (the one you write in)"),) + tuple(
        (code, spec[0]) for code, spec in LANGUAGES.items()
    )


def _account_groups_shape(v: Any) -> None:
    """THE shape of ``account_groups`` (v1.393.0), refused in words before
    anything is saved: ``{name: [account ids]}``, a name of 1–40 characters,
    each account in ONE group. Whether each id is an Iron-Proxy account is
    the writer's check (it reads the cached snapshot)."""
    from ..core.config import ACCOUNT_GROUP_NAME_MAX

    if not isinstance(v, dict):
        raise ValueError("must be a set of group names, each with its accounts")
    if len(v) > ACCOUNT_GROUPS_MAX:
        raise ValueError(f"must hold at most {ACCOUNT_GROUPS_MAX} groups")
    seen: dict[str, str] = {}
    names: set[str] = set()
    for raw_name, ids in v.items():
        name = " ".join(str(raw_name).split()) if isinstance(raw_name, str) else ""
        if not name:
            raise ValueError("must give every group a name")
        if len(name) > ACCOUNT_GROUP_NAME_MAX:
            raise ValueError(f"must have names of at most {ACCOUNT_GROUP_NAME_MAX} characters")
        if name.casefold() in names:
            raise ValueError(f"must have different names (two are called “{name}”)")
        names.add(name.casefold())
        if not isinstance(ids, list) or not all(isinstance(i, str) and i.strip() for i in ids):
            raise ValueError(f"must list the accounts of “{name}”")
        if len(ids) > ACCOUNT_GROUP_SIZE_MAX:
            raise ValueError(f"must hold at most {ACCOUNT_GROUP_SIZE_MAX} accounts in one group")
        for raw in ids:
            pid = raw.strip()
            if pid in seen and seen[pid] != name:
                raise ValueError(
                    f"must put each account in one group only (one is in “{seen[pid]}” and “{name}”)"
                )
            seen[pid] = name



def _double_check_value(value: Any) -> None:
    """5b: the row holds "" (no) or a whole choice; a yes is turned into the
    choice by ``checks/second.value_for`` before it is written."""
    if value is None or value == "":
        return
    parts = value.split("|") if isinstance(value, str) else []
    if len(parts) != 3 or not all(p.strip() for p in parts):
        raise ValueError(
            "is turned on with a yes on its card, in Settings › Models, or by asking in chat, and keeps "
            "the model and account that yes named"
        )


def _taught_model_check(value: Any) -> None:
    """Release D3: "" or "service:model" (raises ValueError in words)."""
    text = str(value or "").strip()
    if not text:
        return
    provider, sep, model = text.partition(":")
    if not sep or not provider.strip() or not model.strip():
        raise ValueError("write it as service:model, for example ollama:qwen3:8b, or leave it empty")


S = SettingDef

SETTINGS: tuple[SettingDef, ...] = (
    # ---------------------------------------------------------------- models
    # Wave D item 33: the first row of Models read "Default provider" — the
    # engine room's word. The old words stay searchable as aliases (and keep
    # the chat trigger's phrases: "default ai" was one already).
    S("default_provider", "Default AI", "models", "string",
      "The AI service used when a chat doesn't pick one. Manage accounts and keys under Connections. "
      "One chat can pick its own model from the model menu above the message box without changing this.",
      tier="ask", aliases=("ai provider", "which ai", "default ai", "default provider"), placeholder="anthropic",
      pc_only=True),
    S("default_model", "Default model", "models", "string",
      "The model that answers by default. One chat can pick its own model from the model menu above "
      "the message box without changing this.", tier="allow",
      aliases=("model", "default model", "which model", "use model"), placeholder="claude-opus-4-8",
      pc_only=True),
    # v1.358.0 (lane 8E, readiness M): the label in plain words; the help
    # names the word the chat's own menu uses ("Persona"). Key unchanged.
    S("default_persona", "How the assistant talks by default", "models", "string",
      "The persona (the assistant's voice and manner) used whenever a chat doesn't pick one, "
      "including from your phone. A chat can change it from its ⋯ menu.", tier="allow",
      aliases=("persona", "default persona", "assistant style"),
      check=_persona_setting_text),
    S("chat_followups", "Suggest follow-up questions", "models", "bool",
      "Show up to three short questions you might ask next under a reply. "
      "This makes one extra short call to the same model after each reply.",
      tier="allow", aliases=("follow-up questions", "suggested questions", "follow ups",
               "follow-up suggestions")),
    # Capability search plan, Phase 1: the model may look up what Iron Jarvis
    # can do (``find_capability``) when the words of a request brought no
    # fitting tool. It only answers in this phase, so it is off by default.
    # The label is deliberately NOT a plain sentence: the settings trigger
    # turns every label into a phrase, and "let Jarvis look up ..." armed the
    # settings writers for ordinary messages (found in review).
    S("capability_search", "Feature lookup", "models", "bool",
      "When your request does not bring the right tool, Jarvis can search a list of "
      "everything Iron Jarvis can do and tell you what it found: the tool, the setting, "
      "the page, or that it is not offered. The lookup only reads; it changes nothing.",
      tier="allow", aliases=("capability search", "capability lookup")),
    # v1.480.0: the look-first check. Its own switch because it costs one
    # more model call on every reply that ends without a tool. The label is
    # NOT a plain sentence, for the reason above.
    S("capability_look_first", "Feature lookup check", "models", "bool",
      "Needs Feature lookup. When a reply is about to end and Jarvis has looked nothing "
      "up and changed nothing, it is asked once whether it should look your request up "
      "first, so it does not answer \"done\" or \"I can't\" for something Iron Jarvis "
      "has a tool for. It finds more of what you ask for, and every such reply finishes "
      "a few seconds later (about 3.5 seconds on a Claude plan), ordinary questions "
      "included.",
      # No everyday alias: "look first check" matched "look first, check the
      # invoice…" and armed the settings tools (found in review).
      tier="allow", aliases=("capability lookup check",)),
    # v1.489.0: Iron Jarvis looks the message up itself, before the reply.
    # Its own switch: one more small model call on EVERY chat message. The
    # label is NOT a plain sentence, for the reason above.
    S("capability_route", "Feature lookup first", "models", "bool",
      "Needs Feature lookup. Before Jarvis answers a chat message, Iron Jarvis itself looks "
      "up which of its tools and settings the message needs, with one small extra call to "
      "the same model, and hands them to Jarvis. Jarvis finds the right tool far more often "
      "and more steadily; every chat reply starts a little later (about 2 to 4 seconds on a "
      "Claude plan), ordinary questions included. A tool that changes something still shows "
      "its approval card.",
      tier="allow", aliases=("capability lookup first",)),
    # The intelligence plan, 5b (``checks/second``): a second model account
    # double-checks finished work. Its value is the EXACT model and account
    # the yes was for (``<account id>|<provider>|<model>``), "" for no, unset
    # = not answered (offered once, under a reply that made a file). Its one
    # control is its own section on the Models page (never a text box) with
    # its own routes (/checks/double-check), so the generic PUT /settings
    # skips it. Chat changes it through the writer; turning it on asks on a
    # card that names the model and the account. The label is NOT a plain
    # request ("double-check my work" must not arm the settings tools).
    S("double_check", "Second model double-check", "models", "string",
      "Only when you have more than one model account. After a reply or a task that made or "
      "changed a file, one small request to the model you said yes to, on the account named with "
      "it, reads what was asked, the reply and the files' text, and says whether it found anything "
      "wrong (and how many of the files it read in full). Its answer is shown under that model's name, never as Iron Jarvis's own. Only that "
      "model and that account are used; when the account is gone, turned off or at its limit, "
      "nothing is sent and the line says so. Nothing is sent from a Local only chat, or for work a model "
      "on this PC or your network did. Off: Iron "
      "Jarvis's own checks only. Not set: Iron Jarvis offers it once.",
      tier="ask", unset_ok=True, put=False, check=_double_check_value,
      aliases=("second model check", "double-check with a second model",
               "second opinion on finished work", "double check with another model")),
    # v1.435.0 (chat-first plan, Wave 3 group I, D3): the starting point for a
    # NEW chat's Local only switch (the chat page reads it). Turning it off is
    # ask-floor: it widens what new chats may send off this network.
    S("chat_new_local_only", "Start new chats local only", "models", "bool",
      "New chats on the Chat page start with Local only on: nothing in them goes to a model "
      "off this PC or your own network without asking you first. You can still turn it off "
      "in one chat.",
      tier="allow", floor_when=(False,),
      aliases=("new chats local only", "local only for new chats", "local only by default",
               "keep new chats on this pc", "new chats start in local only")),
    S("strict_model_pin", "Strict model pin", "models", "bool",
      "When on, a chat that explicitly picks a model must be answered by THAT model — never silently substituted. Applies only to explicit picks.",
      tier="ask", floor_when=(False,), advanced=True, section="Routing"),
    S("local_primary_policy", "If my local model answers with an error", "models", "enum",
      "When the model on your own machine replies with an error: stop (the chat stays on this PC), or let another connected model answer.",
      options=(("refuse", "Stop and tell me (default)"), ("failover", "Let another model answer")),
      tier="ask", floor_when=("failover",), section="Routing", advanced=True,
      aliases=("local failover", "fall back")),
    S("routing_model", "Auto-routing classifier model", "models", "string",
      "The model Auto uses to decide which model answers. Empty = the built-in rules.",
      tier="ask", section="Routing", advanced=True, pc_only=True),
    S("routing_tiers_json", "Auto-routing tiers", "models", "string",
      "JSON overrides for Auto's quality tiers. Leave empty for the defaults.",
      tier="ask", section="Routing", advanced=True, pc_only=True),
    S("model_roles", "Model roles", "models", "dict",
      "Which model plays each role (e.g. a cheap model for summaries).",
      tier="ask", section="Routing", advanced=True, pc_only=True),
    S("routing_local_ladder", "Local model ladder", "models", "list",
      "Local models to try in order before a cloud model.",
      tier="ask", section="Routing", advanced=True, pc_only=True),
    S("model_context_windows", "Context windows", "models", "dict",
      "Your own context-window size per model (tokens), when the detected one is wrong.",
      tier="ask", section="Context windows", advanced=True),
    S("context_compaction", "Conversation compaction", "models", "dict",
      "When a long conversation is summarized to fit (thresholds).",
      tier="ask", section="Context windows", advanced=True),
    S("ollama_base_url", "Ollama server URL", "models", "string",
      "Point at a local Ollama server. Leave blank to turn local models off.",
      tier="ask", section="Local and custom models", advanced=True,
      aliases=("ollama", "local model server"), placeholder="http://127.0.0.1:11434",
      destination="your chats when Ollama answers them"),
    S("ollama_model", "Ollama model", "models", "string",
      "Default model on that Ollama server.", tier="allow",
      section="Local and custom models", advanced=True, placeholder="llama3.1", pc_only=True),
    S("custom_base_url", "Your model server's address", "models", "string",
      "Any OpenAI-compatible model server, such as LM Studio, vLLM or a private gateway. Add its key under Connections.",
      tier="ask", section="Local and custom models", advanced=True, placeholder="https://…/v1",
      # v1.434.0 (chat-first plan, Wave 2 group E): the words people use for
      # one ("add my LM Studio server at 192.168.1.20:1234").
      aliases=("lm studio", "vllm", "custom endpoint", "model server", "openai compatible",
               "custom endpoint url"),
      destination="your chats when your model server answers them"),
    S("custom_model", "Your model server's model", "models", "string",
      "The model that server uses by default.", tier="allow",
      section="Local and custom models", advanced=True, aliases=("custom endpoint model",), pc_only=True),
    S("prefer_local_when_capable", "Prefer my own hardware", "models", "bool",
      "Route work to your own machines first, and use a cloud model only when a local one can't do it.",
      tier="allow", section="Local and custom models", advanced=True, aliases=("prefer local", "local model", "local models"),
      pc_only=True),
    S("local_quality_bar", "Quality bar for local models", "models", "number",
      "0–1. Average score a local model must reach on a kind of work before it is preferred for it.",
      tier="allow", section="Local and custom models", advanced=True, check=_range(0, 1)),
    S("local_quality_min_samples", "Evidence needed first", "models", "number",
      "How many scored sessions a local model needs before its average is trusted.",
      tier="allow", section="Local and custom models", advanced=True, check=_range(0)),
    S("decompose_local_tasks", "Break big tasks into steps for local models", "models", "bool",
      "Split a multi-step task into plan → do → check for a smaller local model.",
      tier="allow", section="Local and custom models", advanced=True),
    S("decompose_all_tasks", "Break big tasks into steps for every model", "models", "bool",
      "Like the above, for cloud models too.", tier="ask", section="Local and custom models", advanced=True),
    S("opencode_local_models", "OpenCode local models", "models", "string",
      "Comma-separated OpenCode models to offer as local.", tier="ask",
      section="Local and custom models", advanced=True, pc_only=True),
    S("fleet_code_route_enabled", "Send coding work to a model server", "models", "bool",
      "Send coding tasks to one of your model servers.", tier="ask", section="Model servers", advanced=True,
      aliases=("send coding work to the fleet",), pc_only=True),
    S("fleet_code_target", "Model server for coding work", "models", "string",
      "The model that takes coding work, written provider:model.", tier="ask", section="Model servers",
      advanced=True, aliases=("fleet coding target",),
      pc_only=True),
    S("fleet_code_task_classes", "Kinds of coding work it takes", "models", "string",
      "Comma-separated kinds of work; empty = the built-in set.", tier="ask", section="Model servers",
      advanced=True, aliases=("fleet coding task classes",), pc_only=True),
    S("fleet_sampling_enabled", "Check model servers in the background", "models", "bool",
      "Read each model server's numbers in the background for the Model servers page.", tier="allow",
      section="Model servers", advanced=True, aliases=("fleet telemetry",)),
    S("fleet_sampling_seconds", "Check model servers every (seconds)", "models", "number",
      "How often they are read while nothing is running.", tier="allow", section="Model servers",
      advanced=True, check=_range(5, 3600), aliases=("fleet telemetry every",)),
    S("fleet_savings_baseline", "Savings baseline model", "models", "string",
      "The cloud model local runs are compared against on Usage.", tier="allow",
      section="Model servers", advanced=True),
    # v1.395.0 (the long-jobs plan's Phase 6, decision 8): the model team's
    # pay-per-use members only under a monthly cap the user sets — 0 (the
    # default) = never. Raising it spends money, so from chat it asks every
    # time (no grant lifts it). Read live by the team router.
    S("team_paid_cap_usd", "Pay-per-use limit for your model team ($ a month)", "models", "number",
      "The most your model team's pay-per-use members may spend in a calendar month, in "
      "dollars. Iron Jarvis and its agents hand work to a pay-per-use member, or ask it a "
      "question, only while this month's spend is under this limit. 0 means never. Work you "
      "start yourself (on the Agents page, a schedule, a task you queue) is not stopped by "
      "it, but what it spends counts. Members on your own hardware and on your Claude Code "
      "or Codex plan are not counted.",
      tier="ask-floor", section="Model team", check=_range(0, 100000),
      aliases=("team pay cap", "pay per use limit", "pay per use cap", "model team budget")),
    # v1.400.0 (TEAM-FIRST): what a coding session's planner is TOLD about
    # the team (agents/model_team.team_section). Turning it ON moves work and
    # usage onto other models and accounts, so from chat it asks every time
    # (no grant lifts it); turning it off applies at once. Read live.
    # v1.401.0: it also makes Iron Jarvis ITSELF hand each coding reply that
    # changed files to the team's reviewer at the finish (harness/finish).
    S("team_first", "Hand work to my team first", "models", "bool",
      "When this is on, a coding session is asked to hand reading, test runs, first drafts and "
      "reviews to your model team by role, and to keep the planning and the final check on its own "
      "model. Iron Jarvis also hands each coding reply that changed files to the team member with "
      "the Review role before the reply ends: the reviewer reads the change on the model you set "
      "for it, cannot change files, and the session answers what it found. A review adds up to "
      "ten minutes to the reply. "
      "Members on your Claude Code or Codex plans use those plans. Off, a coding session is "
      "shown your team and decides for itself whether to use it.",
      tier="allow", floor_when=(True,), section="Model team",
      aliases=("team first", "team-first", "hand work to my team", "use my team first",
               "model team first")),
    # v1.423.0 (Team notes, Phase 2): a member with confirmed findings from
    # its reviewers gets WORKING HABITS suggested (agents/team_notes) — each
    # one waits for your Accept on the agent's coach card, and the accepted
    # ones are shown only to that member's team pieces. ON by default (the
    # owner's decision); off = no distilling and no habit shown to a model
    # (the accepted ones are kept). Read live.
    S("team_notes", "Learn working habits from reviews", "models", "bool",
      "When this is on, a team member whose reviewers' findings were confirmed fixed at least "
      "4 times across 2 coding sessions gets up to 3 working habits suggested, each citing the "
      "findings it comes from. The suggestion is written once a session has been idle, at most "
      "once a day per member, by the model of the reviewer that made most of those findings. "
      "Nothing is used until you accept it on the agent's card; accepted habits are shown only "
      "to that member when it works on a piece for a coding session or an objective. Off, no "
      "habits are suggested or shown (the accepted ones are kept).",
      tier="allow", section="Model team",
      aliases=("team notes", "working habits", "habits from reviews", "learn from reviewers",
               "member habits")),
    # v1.502.0 (north-star 2.12, D9): an OpenAI key added for chat no longer
    # sends dictation to OpenAI; that is this choice, off until it is made.
    S("voice_backend", "Voice: where dictation is turned into words", "models", "enum",
      "On this PC uses the offline speech model that comes with Iron Jarvis, or a speech server "
      "you set below; your voice stays on your network. OpenAI sends each dictated clip to "
      "OpenAI's audio service with your OpenAI key, which is billed per use. A Local only chat "
      "never sends dictation off your network, whatever is chosen here.",
      tier="ask", section="Voice",
      options=(("this_pc", "On this PC (default)"), ("openai", "OpenAI")),
      aliases=("dictation", "speech to text", "voice typing", "whisper")),
    # Next leaps 37-a: how replies are read aloud. The first two stay on this
    # PC (no cost, nothing sent): allow tier, a ledger row with Undo like
    # every row. 37-d: OpenAI's voice sends each sentence to OpenAI and is
    # billed per use: chat's change to it asks every time (floor_when), and
    # Settings offers it only once an OpenAI key is on Connections.
    S("voice_speak_backend", "Voice: how replies are read", "models", "enum",
      "The natural voice runs on this PC and reads replies once it is downloaded (Settings, Voice: Download "
      "the natural voice); until then this computer's own voice reads them, and if the natural voice cannot "
      "start, this computer's own voice reads that reply and says why. With either, no words are sent "
      "anywhere to be read. OpenAI's voice, offered once an OpenAI key is on Connections, sends each "
      "sentence of a reply to OpenAI with that key, billed per use; a Local only chat's replies are still "
      "read on this PC, and if OpenAI cannot read one, this PC reads it and says why.",
      tier="allow", floor_when=("openai",), section="Voice",
      options=(("this_pc", "Natural voice on this PC (default)"), ("system", "This computer's own voice"),
               ("openai", "OpenAI voice (billed per use)")),
      aliases=("natural voice", "read aloud voice", "spoken replies voice", "text to speech", "tts",
               "openai voice", "read replies with openai")),
    S("voice_speak_voice", "Voice: the natural voice to use", "models", "enum",
      "Which natural voice reads replies when they are read on this PC.",
      tier="allow", section="Voice",
      options=(("af_heart", "Heart, American (default)"), ("af_bella", "Bella, American"),
               ("am_michael", "Michael, American"), ("am_fenrir", "Fenrir, American"),
               ("bf_emma", "Emma, British"), ("bm_george", "George, British")),
      aliases=("which voice reads", "reading voice", "voice for replies")),
    # Next leaps 37-c (R5.30, D-37.3): the wake word, OFF until you turn it
    # on (turning it on from chat asks every time: the microphone stays
    # open; off applies at once). The desktop shell reads it
    # (readVoiceSwitches) and keeps one hidden listening window while it is
    # on; /voice/wake refuses while it is off and under Emergency stop.
    S("wake_word", 'Voice: listen for "Hey Jarvis"', "models", "bool",
      'On: the microphone stays open on this PC and listens only for "Hey Jarvis"; saying it opens '
      "Quick Ask listening, as the talk key does. While it listens, the Iron Jarvis icon in the tray "
      'turns into a microphone and says Listening for "Hey Jarvis". It pauses under Emergency stop, '
      "while the PC is locked and on battery below 20%. On Linux it is not available yet: the desktop "
      "app cannot tell there when the PC is locked, so it never listens. What it hears is turned into "
      "words on this PC only and nothing is kept.",
      tier="allow", floor_when=(True,), section="Voice",
      applies="The desktop app on this PC picks this up within about 15 seconds (or when it next starts).",
      aliases=("hey jarvis", "wake word", "listen for hey jarvis", "always listening",
               "start listening when i say hey jarvis")),
    S("voice_transcribe_base_url", "Voice: speech-to-text server address", "models", "string",
      "Optional dedicated whisper server for dictation. Its key is set under Connections.",
      tier="ask", section="Voice", advanced=True, aliases=("speech-to-text endpoint",),
      destination="what you dictate"),
    S("voice_transcribe_model", "Voice: speech-to-text model", "models", "string",
      "The transcription model that server serves. Empty = auto-discover.",
      tier="allow", section="Voice", advanced=True, pc_only=True),
    # v1.358.0 (lane 8E, G76 scan): a SPEECH model that works offline, said
    # so — "offline model" is the demo model's retired name.
    S("voice_vosk_model_path", "Voice: offline speech model folder", "models", "string",
      "Folder of an offline Vosk speech model.", tier="ask", section="Voice", advanced=True,
      check=_check_local_path, pc_only=True),
    # 10-a (decision D-10.1): the choice above was made for dictation. A voice
    # note from the phone goes to that service only after a yes, asked once on
    # the phone; the answer is kept here, and changing it has Undo.
    S("phone_voice_service", "Voice notes from your phone", "models", "enum",
      "A voice note you send Jarvis from your phone is turned into words by the offline speech "
      "model on this PC. When that model is missing or hears nothing, Jarvis can use the speech "
      "service chosen above instead; it asks you once on your phone first. A Local only chat "
      "never sends a voice note off your network.",
      tier="ask", section="Voice",
      options=(("ask", "Ask me first (default)"), ("yes", "Use the speech service chosen above"),
               ("no", "Only on this PC")),
      aliases=("phone voice notes", "voice messages from my phone", "transcribe voice notes"),
      pc_only=True),
    # Idea 33-a: a recording handed to a chat (a meeting, a voice memo) is
    # turned into text by this choice, local first; changing it has Undo.
    S("recording_transcriber", "Recordings: who turns speech into text", "models", "enum",
      "A recording you hand Jarvis in a chat becomes a transcript and notes. By default it is turned "
      "into text by your speech server when it is on your network, else by the offline speech model on "
      "this PC. \"The speech service chosen for voice\" sends the recording to that service wherever it "
      "is; OpenAI bills per minute. A Local only chat never sends a recording off your network.",
      tier="ask", section="Voice",
      options=(("same_as_voice", "This PC or your speech server on your network (default)"),
               ("this_pc", "Only the offline speech model on this PC"),
               ("voice_service", "The speech service chosen for voice")),
      # Not "voice memos": "use my voice memo app to record the meeting" is
      # no request to change a setting (test_wave7_review_v14420).
      aliases=("recordings", "meeting recordings", "transcribe recordings", "transcript of a meeting")),
    # ------------------------------------------------------------ connections
    S("iron_proxy_enabled", "Use several accounts", "connections", "bool",
      "Pick which of your signed-in Claude, Codex or Grok accounts each request uses. "
      "Add the accounts under Connections, Several accounts (Iron-Proxy).",
      tier="ask", put=False, aliases=("iron proxy", "iron-proxy", "shared accounts", "accounts switcher")),
    # v1.393.0 (the long-jobs plan's Phase 4, decision 4): account groups.
    # Made on the Iron-Proxy card's Group choice (the same writer); which
    # account ids exist is the writer's check at save time. "ask-floor" in
    # chat (v1.393.0 review; the doer had "ask", which a yolo chat runs with
    # no card and a standing grant may lift): which accounts may take over
    # each other's conversations is the user's privacy decision (work and
    # personal never mix), so every change from chat is carded, every time.
    S("account_groups", "Account groups", "connections", "dict",
      ACCOUNT_GROUPS_HELP,
      tier="ask-floor", section="Several accounts", advanced=True, check=_account_groups_shape,
      aliases=("account group", "account groups", "work accounts", "take over at a limit")),
    # v1.424.0 (audit D4): a second Claude account starts with the owner's
    # Claude Code setup (iron_proxy/claude_setup.py). Read live at every start.
    # v1.424.0 review: ON from chat asks EVERY time (``floor_when=(True,)``, the
    # team_first / account_groups rule): what the owner's MCP servers can read
    # (a QuickBooks server opens a client's books) then reaches a Claude account
    # that may be another organization's — a privacy decision, never a grant.
    # OFF applies at once. Default on (the owner's wish for this wave).
    S("accounts_share_claude_setup", "Use my Claude Code setup on my other accounts", "connections", "bool",
      "Claude Code on an account other than this PC's own login starts with your MCP servers, "
      "skills, commands, agents, hooks and installed plugins. They show with “my:” in front "
      "(/my:<name>). What your MCP servers can read (a QuickBooks server's books, say), your "
      "skills and commands, and what your hooks print then reach the Claude account that session "
      "is signed in to, which may belong to another organization. Your keys stay in the "
      "program's environment, never in a new file; nothing is written in the other account's "
      "folder. Off: those accounts start with only their own.",
      tier="allow", floor_when=(True,), section="Several accounts",
      aliases=("other accounts", "my setup", "mcp servers on other accounts", "skills on other accounts")),
    S("browser_access", "Your browser", "connections", "enum",
      "What Jarvis may do in your own browser through the add-on.",
      options=(("off", "Off"), ("read_only", "Read pages only"), ("interactive", "Read and act (each action asks)")),
      tier="ask", floor_when=("interactive",), aliases=("browser", "chrome", "edge")),
    # 07-a (next leaps): the Jarvis browser, Iron Jarvis's own Edge with the
    # sign-ins you make in it. Off by default; turning it to act asks.
    S("jarvis_browser_access", "Jarvis browser", "connections", "enum",
      "What Jarvis may do in the Jarvis browser, its own Edge on this PC with the sign-ins "
      "you make in it. Each site is asked about once, by name, the first time a task opens it.",
      options=(("off", "Off"), ("read_only", "Read pages only"), ("interactive", "Read and act (each action asks)")),
      tier="ask", floor_when=("interactive",), section="Browser",
      aliases=("jarvis browser", "jarvis's browser", "own browser", "signed in browser")),
    # v1.454.0: the owner's "a preference of interaction on a page". Added to
    # every turn that has a browser tool (the sidebar's and the chat page's),
    # before the history planner, scanned and capped. Controlled on the Your
    # browser section's card (SettingsHome CONTROLLED_IN_SECTION).
    S("browsing_preferences", "How Jarvis works on web pages", "connections", "string",
      "Your own standing instructions for when Jarvis reads or acts on web pages, one per line "
      "(for example \"Look for primary sources\" or \"Answer concisely, only what I need to know\"). "
      "They are added to every browser task's instructions. Empty adds nothing.",
      tier="allow", section="Browser", check=_browsing_preferences_text,
      placeholder="Look for primary sources\nAnswer concisely, only what I need to know",
      aliases=("browsing preferences", "browser preferences", "web page preferences")),
    # 10-a (decision D-10.2): a photo, a file or a voice note sent to a
    # two-way destination is kept on this PC up to this size.
    S("phone_file_max_mb", "Largest file taken from your phone (MB)", "connections", "number",
      "Photos, files and voice notes you send Jarvis in Telegram, Slack or email are kept in "
      "Documents › Iron Jarvis, up to this size each and five a message. A larger file is named "
      "in the answer and not taken.",
      tier="ask", section="Phone", check=_range(1, 100),
      aliases=("phone file size", "attachment size from phone", "file limit from telegram"),
      pc_only=True),
    # 10-b (build-out R2.4): a file Jarvis made for a message from the phone
    # goes back with the answer only after a yes, asked the first time on
    # each destination ("1 spreadsheet, 48 KB, to Telegram"); each answer is
    # kept for its destination (comm/files_back.consent), and this row
    # follows them, with Undo. A yes from chat always asks (it sends files
    # off the PC). A Local only chat asks every time, never naming a file.
    S("phone_send_files", "Send finished files to your phone", "connections", "enum",
      "When Jarvis makes a file for a message you sent from Telegram, Slack or email, it can send "
      "it back there with the answer (up to five files of 20 MB each). Each destination is asked "
      "the first time, with how many files and their size, and keeps its answer; the others are "
      "still asked first. After a destination has answered, a new choice here asks every "
      "destination again, Send them included. Keep them on this PC keeps every file here. A "
      "Local only chat asks every time and never names the file.",
      tier="ask", floor_when=("yes",), section="Phone",
      # The words fit the row's select at 390 px and at desktop width.
      options=(("ask", "Ask each destination first (default)"),
               ("yes", "Send them"), ("no", "Keep them on this PC")),
      aliases=("files back to my phone", "send files to telegram", "send the spreadsheet to my phone")),
    S("calendar_trigger_enabled", "Calendar reminders", "connections", "bool",
      "Start work when a calendar event is about to begin. Add your calendar link on the Rules page.",
      tier="ask", section="Calendar", aliases=("calendar",)),
    S("calendar_lead_minutes", "Calendar lead time (minutes)", "connections", "number",
      "How long before an event to fire.", tier="allow", section="Calendar", check=_range(0, 1440)),
    S("calendar_tick_seconds", "Calendar check every (seconds)", "connections", "number",
      "How often the calendar is polled.", tier="ask", section="Calendar", advanced=True,
      check=_range(30, 86400)),
    S("agent_browser_enabled", "Agent browser", "connections", "bool",
      "Let agents drive their own separate browser (never your logged-in one).",
      tier="ask", floor_when=(True,), attr="computer_use.enabled", section="Browser",
      aliases=("computer use", "agent browser")),
    # v1.358.0 (G61): ANOTHER COMPUTER can reach this one only when the user
    # turns this on. Off by default; asks every time from chat (a model must
    # never widen who can reach this PC); takes effect when Iron Jarvis
    # restarts, because the DESKTOP SHELL reads it from config.toml at every
    # daemon spawn (desktop/main.js readDaemonNetwork) and only then listens
    # on the network with the host allowlist set to this PC's own private
    # addresses. Every request still needs a token. The doors' reachability
    # sentence (routes/agents.reachability) names THIS row.
    S("lan_access", "Let other computers on my network reach this Iron Jarvis", "connections", "bool",
      "Off unless you turn it on. When on, Iron Jarvis also listens on this PC's address on your "
      "network after it restarts, so another computer running Iron Jarvis can pair with it and "
      "hand it tasks (Settings, Connections, Your other computers). Every request still needs "
      "its own token. The link between the two computers is not encrypted, so use it only on a "
      "network you trust (your own, or Tailscale). Windows may ask once whether to allow Iron "
      "Jarvis on your network.",
      tier="ask-floor", restart=True, section="Another computer",
      aliases=("lan access", "network access", "another computer", "other computers",
               "reach from another computer", "local network")),
    # Next leaps 11-a: a paired phone opens the real app, through Tailscale
    # only (D-11.1). Off until the user turns it on; turning it ON from chat
    # asks every time (it opens this PC to a phone), OFF applies at once. The
    # phone's door starts and stops with it (settings/writer re-arms
    # ``phone``), no restart. Never changed from the phone itself.
    S("phone_access", "Let a paired phone reach this PC", "connections", "bool",
      "Off unless you turn it on. When on, a phone you pair in Settings, Connections, Your phone can open "
      "Iron Jarvis through Tailscale (it is encrypted and works away from home). Each phone has its own key "
      "that you switch off in one press. Windows may ask once whether to allow Iron Jarvis on your network.",
      tier="allow", floor_when=(True,), section="Your phone",
      aliases=("phone access", "phone app", "your phone", "paired phone", "reach from my phone",
               "use iron jarvis on my phone")),
    S("phone_port", "Port for your phone", "connections", "number",
      "The port your phone reaches Iron Jarvis on (8789 unless another program uses it).",
      tier="ask", section="Your phone", advanced=True, check=_phone_port),
    # Media in chat (v1.346.0): which service makes images/video/audio, and
    # when a generation asks before spending. The rows are config fields;
    # the Settings page draws them from here.
    S("media_provider", "Media service", "connections", "enum",
      "Which service makes images, video and audio from chat. Auto = the only one connected; "
      "when two are connected, pick one here.",
      options=(("auto", "Auto (the only connected one)"), ("pixio", "Pixio"),
               ("openai_images", "OpenAI Images")),
      tier="ask", section="Media", aliases=("media provider", "image service", "pixio", "media generation"),
      pc_only=True),
    S("media_ask_when_free", "Ask even when a generation is free", "connections", "bool",
      "A generation the service says is free (a daily allowance, a plan-covered model) runs "
      "without asking. Turn this on to be asked every time. A paid or unknown price always asks.",
      tier="allow", section="Media", aliases=("ask before free generation",), pc_only=True),
    S("media_inline_wait_s", "Wait in chat up to (seconds)", "connections", "number",
      "A quick generation (an image) is waited for in the chat. Longer work finishes in the "
      "background and the bell tells you when it is ready.",
      tier="allow", section="Media", advanced=True, check=_range(0, 600)),
    S("media_job_max_s", "Give up on a generation after (seconds)", "connections", "number",
      "How long a background generation may take before it is marked failed.",
      tier="allow", section="Media", advanced=True, check=_range(60, 86400)),
    S("media_default_models", "Default media models", "connections", "dict",
      "The model to use per kind (image, video, audio, music). Empty = the service's cheapest model of that kind.",
      tier="ask", section="Media", advanced=True),
    S("mcp_auto_approve", "Run app tools without asking", "permissions", "bool",
      "Let every tool from your connected apps and extensions run without asking you first. "
      "Not recommended.",
      tier="ask-floor", restart=True, put=False, aliases=("mcp auto approve",)),
    S("mcp_passthrough_to_harnesses", "Share enabled extensions with Build › Code tools", "permissions", "bool",
      "Pass your enabled, project-scoped extensions to coding tools started in Build › Code "
      "(without copying saved keys or breaching Local only). Off by default.",
      tier="ask", floor_when=(True,), advanced=True,
      aliases=("share extensions with build code", "mcp passthrough")),
    # -------------------------------------------------------------- automation
    S("max_agent_steps", "Max steps per run", "automation", "number",
      "Safety ceiling on how many steps one agent run may take on a pay-per-use model. Runs "
      "you start and watch (from chat, the Agents page, a project) use “Steps for runs you "
      "start” instead. On a model of your own or on your plan a run has no fixed number of steps.",
      tier="ask", check=_range(1, 1000),
      # v1.434.0 (Wave 2 group E): "change the max steps setting to 30".
      aliases=("max steps",)),
    # v1.402.0: a run a person started and is watching gets its own, larger
    # budget, and carries on ONCE by itself when it spends it.
    S("attended_run_steps", "Steps for runs you start", "automation", "number",
      "How many steps an agent run you start and watch (from chat, the Agents page, a project "
      "task) may take on a pay-per-use model when nothing else says. If it uses them all before "
      "finishing, it carries on once by itself with the same number again, then stops and offers "
      "Keep going. On a model of your own or on your plan a run has no fixed number of steps.",
      tier="allow", check=_range(12, 200),
      aliases=("attended steps", "steps for my runs", "agent step budget")),
    S("tool_call_timeout_s", "Time limit for one step (seconds)", "automation", "number",
      "How long one step of a run (reading a file, running a command, using an app) may take "
      "before it is stopped and recorded as failed. 0 = no limit.",
      tier="ask", check=_range(0, 86400), aliases=("tool call deadline", "tool timeout", "step time limit")),
    S("max_concurrent_sessions", "Runs at once", "automation", "number",
      "How many agent runs may work at the same time. 0 = no cap.", tier="ask", check=_range(0, 64)),
    S("busy_runs_notice_at", "Busy notice after", "automation", "number",
      "When there is no cap and more than this many background runs are going at once, "
      "the bell asks whether to queue the extras. 0 = never ask.",
      tier="allow", check=_range(0, 64), aliases=("busy notice", "busy runs")),
    # v1.433.0 (Wave 1, A12): read at every hand-out
    # (agents/orchestrator.max_concurrent_children); it was a name the code
    # read and the Config model dropped, so nothing could set it.
    S("max_concurrent_children", "Helpers one agent may run at once", "automation", "number",
      "When an agent hands pieces of its work to helper agents, how many of them may work at "
      "the same time. The others wait their turn.",
      tier="ask", check=_range(1, 16),
      aliases=("helpers at once", "parallel helpers", "child agents", "helper agents")),
    # v1.433.0 (Wave 1, A12): the queue of tasks for named agents is started
    # at boot only while this is on (daemon/app.py), so it needs a restart.
    S("assignments_enabled", "Start tasks queued for agents", "automation", "bool",
      "Start the tasks queued for a named agent (from the Agents page, a project, or another "
      "agent), one at a time, when that agent is free. Off: queued tasks wait.",
      tier="allow", restart=True, advanced=True,
      aliases=("queued tasks", "task queue", "assignments", "agent inbox"), pc_only=True),
    # v1.367.0 (IJ harness Phase 4): one Build session turn's tool rounds.
    # v1.384.0: 0 = no limit, the default (like Claude Code); a number is
    # still honoured. The safety stop is harness.mode.BUILD_SAFETY_ROUNDS.
    S("build_round_budget", "Steps per coding reply", "automation", "number",
      "How many steps (tool rounds) one reply in a coding session may take. 0 = no limit "
      "(the default): it works until it is done or you press Stop, with a safety stop at "
      "1,000 steps so a reply stuck in a loop cannot run for days. A reply that reaches its "
      "limit says what it got done, and Keep going carries on from there. The work stays "
      "in the session; nothing is handed to an agent.",
      tier="allow", check=_range(0, 1000),
      aliases=("build round budget", "build steps", "build step limit",
               "steps per build session reply")),
    # v1.393.0 (the long-jobs plan's Phase 4, decision 4): a coding reply cut
    # off by its account's limit waits for the reset and carries on by itself
    # (today's "Resume when ready", with no press). Read live.
    S("build_auto_resume", "Carry on by itself after an account's limit", "automation", "bool",
      "When a coding session's Claude Code or Codex account reaches its limit, the reply waits "
      "for the reset and then carries on by itself, the way Resume when ready does; if the "
      "account is in an account group, another account of that group may carry it on first. "
      "Cancel or Choose account on the limit card still work. Off: nothing carries on by "
      "itself; the card waits for you to press Resume when ready.",
      tier="allow",
      aliases=("resume when ready", "auto resume", "account limit", "carry on after a limit"),
      pc_only=True),
    # R2.15 (27-a, decision D-27.1, harness/evidence): before and after
    # pictures under a coding reply, by themselves. Not set (off) until
    # chosen; Show me offers it once. Asking always works. Read live.
    S("reply_pictures", "Take before and after pictures by themselves", "automation", "bool",
      "In a coding session (Chat › Code) with a page open in the Browser, or in Build › Code in a "
      "folder whose page you named, a reply that changes a "
      "screen file gets two pictures of that page under it: before the change and after it. Each "
      "reply with the page open then starts an invisible browser on this PC once as it begins, "
      "and twice when it changes a screen file. Off: pictures are taken only when "
      "you ask, by pressing Show me under the reply or by saying \"show me it works\" in your "
      "message. Not set: Show me offers this once. The pictures stay with the session (its newest "
      "40 replies) and go to the trash when you delete it; they are never sent to a model.",
      tier="allow", unset_ok=True,
      aliases=("before and after pictures", "show me it works", "pictures of my page",
               "screenshots after a change", "before and after screenshots", "reply pictures")),
    # v1.406.0 part 3 (daemon/routes/ci_watch): a coding session's pull
    # request — its failing checks fixed by the session itself, a cloud
    # reviewer's approval before Iron Jarvis pushes. Turning it ON from chat
    # is carded every time (floor_when): a push with no card is the user's
    # decision. Off applies at once.
    S("ci_autofix", "Fix my pull requests' failing checks", "automation", "bool",
      "When a coding session has opened a pull request, Iron Jarvis watches its checks. When one "
      "fails, the session fixes it by itself (its own model, account and approval setting), Claude "
      "Code or Codex reviews the fix, and only an approved fix is pushed to the pull request's own "
      "branch, never its base and never with force. A fix the reviewer does not approve is kept on a "
      "side branch and worked on again, at most 3 rounds; then Iron Jarvis stops and tells you. A Local "
      "only session is never reviewed in the cloud, so its fix waits for you. Merging stays yours. "
      "Off: the checks are only shown.",
      tier="allow", floor_when=(True,),
      aliases=("fix failing checks", "ci autofix", "auto fix ci", "fix ci", "pull request checks",
               "watch my pull requests")),
    # 22-c (R4.10, hosted/ci_fix_app): Build › Code's pull requests too. Not
    # set until chosen: the first failed check on a Build › Code session's own
    # branch asks ONCE on its line. ON from chat is carded every time (it
    # pushes with no card); off applies at once.
    S("ci_autofix_build_code", "Fix failed checks in Build › Code too", "automation", "bool",
      "When a Build › Code session works on its own branch and its pull request has a failed check, "
      "Iron Jarvis sends the failure to that session's own coding tool as a message, which uses your "
      "plan. Claude Code or Codex reviews the fix, and "
      "only an approved fix is pushed to the pull request's own branch, at most 3 rounds, never with "
      "force. A session that works in your folder directly is never pushed: its line offers Fix it. "
      "Off: the failed checks are shown with Fix it, which sends them to the tool as your own "
      "message. Not set: the first failed check asks once. Needs \"Fix my pull requests' failing "
      "checks\" on.",
      tier="allow", unset_ok=True, floor_when=(True,),
      aliases=("fix failed checks in build code", "build code pull request checks",
               "fix checks with codex", "fix checks with claude code", "ci autofix build code")),
    S("ci_reviewer", "Who reviews a check fix", "automation", "enum",
      "The cloud model that reviews a fix of a pull request's failing checks before Iron Jarvis "
      "pushes it. Automatic: Claude Code or Codex, whichever is connected, the one that did not write "
      "the fix first. Neither connected: the fix waits for you.",
      options=(("auto", "Automatic"), ("claude-cli", "Claude Code"), ("codex-cli", "Codex")),
      tier="ask", aliases=("ci reviewer", "check fix reviewer", "pull request reviewer")),
    # v1.405.0: the editor a coding session's "Open in …" presses open
    # (harness/code_editor). Read live by GET /editor/options.
    S("code_editor", "Code editor", "automation", "enum",
      "The editor a coding session opens a file in, at the line you pressed. Automatic: "
      "VS Code when it is installed, else Cursor.",
      options=(("auto", "Automatic"), ("vscode", "VS Code"), ("cursor", "Cursor")),
      tier="allow", aliases=("editor", "vs code", "vscode", "cursor", "open in editor")),
    # v1.398.0 (night shift N1, harness/night): the queue in Coding sessions ›
    # Tonight is the opt-in; these say WHEN and HOW MUCH. Review: WHEN and
    # HOW MUCH work runs with nobody watching is the user's to change — from
    # chat they ask (the "Runs at once" rule, ``max_concurrent_sessions``),
    # so a model cannot widen the window or the limits by itself. The card
    # wait only decides how long a question waits: allow.
    S("night_window_start", "Night tasks start at", "automation", "string",
      "Tasks in Coding sessions › Tonight start from this time (24-hour, like 23:00), each on its own "
      "branch. A task not started before the window ends waits for the next night.",
      tier="ask", section="Night shift", advanced=True, check=_night_time, placeholder="23:00",
      aliases=("night window", "night shift start", "tonight starts")),
    S("night_window_end", "Night tasks stop starting at", "automation", "string",
      "No new night task starts after this time (24-hour, like 07:00). A task already running "
      "finishes under its own time limit; one waiting for its account's limit to reset is stopped.",
      tier="ask", section="Night shift", advanced=True, check=_night_time, placeholder="07:00",
      aliases=("night window end", "night shift end")),
    S("night_max_at_once", "Night tasks at once", "automation", "number",
      "How many night replies may run at the same time; a task tried on several models runs that "
      "many of its models at a time. Never two tasks in the same folder.",
      tier="ask", section="Night shift", advanced=True, check=_range(1, 8),
      aliases=("night tasks at once", "night shift at once")),
    S("night_task_minutes", "Time limit per night task (minutes)", "automation", "number",
      "A night task stops after this many minutes and says what it got done.",
      tier="ask", section="Night shift", advanced=True, check=_range(5, 1440),
      aliases=("night task limit", "night time limit")),
    S("night_card_wait_minutes", "Wait for an answer at night (minutes)", "automation", "number",
      "When a night task needs your OK, it waits this long (your phone gets the question, if a phone "
      "channel is set up). Then that one step is skipped, the task carries on with the rest, and the "
      "step is listed as needing you.",
      tier="allow", section="Night shift", advanced=True, check=_range(1, 240),
      aliases=("night card wait", "night question wait")),
    # 29-a (R3.9, D-29.1): the sealed room for night tasks. ON by default (it
    # only takes effect on a PC where a room works and for a folder whose room
    # the user set up on its card); turning it OFF from chat asks every time.
    S("night_sealed", "Night tasks in a sealed room", "automation", "bool",
      "On a PC with Docker or Podman, each night task runs its commands in a sealed room that holds only "
      "its own copy of the folder, with no network and none of your other files; the first night task in "
      "a folder asks once to set its room up. On Linux with bubblewrap instead, the room holds the task's "
      "own copy of the folder and shows, read-only, this PC's system folders (/usr, /etc, /opt), your main "
      "folder's .venv and node_modules, and the folder of the Python or Node its commands use when that is "
      "installed elsewhere (in your home folder, say); it has no network, and there is nothing to set up "
      "and nothing is asked. On Windows with neither, the room is Iron Jarvis's own small Linux, set up once "
      "after you press Set up the sealed room here (it names its download first); it holds the task's own "
      "copy of the folder and a shell and git, with no network and no Windows programs, and nothing is "
      "asked per folder. Off, or where no sealed room is available: night tasks run as before and "
      "their record says not sealed. On Windows, a night task the sealed room cannot hold is fenced "
      "instead once its folder's own check passes fenced: its commands cannot change other folders, "
      "except the few left open to fenced programs, but can still read them and use the network, and "
      "other programs they reach through it can still act for them (Iron Jarvis and the helper that runs "
      "its coding tools do not).",
      tier="allow", floor_when=(False,), section="Night shift", advanced=True,
      aliases=("sealed room", "night sealed room", "seal night tasks", "night tasks sealed", "fence",
               "fenced night tasks")),
    # 28-c (R5.19, D-28.3): the nightly test, per folder, OFF (empty) until
    # the user turns it on. It uses plan accounts at night, so turning it on
    # from chat asks.
    S("nightly_test_folders", "Test models on this folder's past changes at night", "automation", "list",
      "For each folder here, each night while your PC has nothing else to do, Iron Jarvis gives a "
      "change you kept in it, from before that change, to the Chat › Code models in the folder's record, then "
      "runs the folder's own check with the tests that change added. The next morning This folder's "
      "record shows a second line per model, for example Nightly test: passed 4 of 6, apart from your "
      "real work. At most 4 tests a night, each at most 40 requests to the model; this cap is its "
      "own, apart from the night review's. Only models on this PC, on your own network or on a plan "
      "with room are used, never one that bills per use, and only while each account is under 70% of "
      "its limits. The model's code runs on this PC, not in a sealed room. One folder per line. "
      "Empty: nothing is tested.",
      tier="ask", section="Night shift", advanced=True,
      normalize=_nightly_folders,
      aliases=("nightly test", "nightly tests", "test models at night", "test models on past changes",
               "night test of models"),
      placeholder="One folder per line"),
    # v1.350.0: an agent's plan, shown before any step runs. Turning it OFF
    # from chat asks every time (a model must not quietly drop the check).
    S("plan_approval", "Ask me to approve an agent's plan before it starts", "automation", "bool",
      "When an agent splits a task into steps, it shows you the plan and does nothing until "
      "you press Approve. Only runs started from chat or the Agents page wait; schedules, "
      "goals and other background runs never do. Off: the plan shows as a checklist and "
      "the work starts at once.",
      tier="allow", floor_when=(False,), aliases=("plan approval", "approve the plan", "approve plans")),
    S("autonomy_enabled", "Work on my goals by itself", "automation", "bool",
      "Let Iron Jarvis think about your goals in the background and suggest next steps "
      "(or, within the limits below, take them).",
      tier="ask-floor", section="Autonomy", aliases=("autonomy", "the pulse")),
    S("autonomy_level", "How far it may act on its own", "automation", "enum",
      "How far it may go on its own. High-risk steps are never done automatically.",
      options=(("suggest", "Suggest only"), ("act_low", "Act on low-risk steps"),
               ("act_all", "Act on low- and medium-risk steps")),
      tier="ask-floor", section="Autonomy", aliases=("autonomy ceiling",)),
    S("autonomy_dry_run", "Only suggest, never act", "automation", "bool",
      "Say what it WOULD do without doing any of it.",
      tier="allow", floor_when=(False,), section="Autonomy", aliases=("dry-run mode",)),
    # v1.351.0 (readiness audit G13): the promise is now enforced at
    # ``Orchestrator.create_session`` (every unattended door) and engaging it
    # stops what those doors have running — so the words name what it stops.
    # H-33: on THIS computer; coding work it sent to a paired computer is
    # sent a stop there (``harness/peer_code.ask_to_stop``), and the Autonomy
    # page says what each computer answered, never "stopped" without it.
    S("autonomy_kill_switch", "Emergency stop", "automation", "bool",
      "Immediately blocks every self-initiated action on this computer: schedules, goals, rules, "
      "phone tasks, queued tasks, tasks from another computer and Autonomy do not start, and what "
      "they have running here is stopped. "
      "Coding work this computer sent to your other computers is asked to stop there; the "
      "Autonomy page says what each one answered, and work on one that did not answer may "
      "still be running there. "
      "Chat and work you start keep going.",
      tier="allow", floor_when=(False,), section="Autonomy", aliases=("kill switch", "stop everything")),
    S("autonomy_tick_seconds", "Think every (seconds)", "automation", "number",
      "How often the background loop wakes up.", tier="ask", section="Autonomy", check=_range(10, 86400)),
    S("autonomy_max_actions_per_day", "Most actions it may take in a day", "automation", "number",
      "How many actions work it started by itself may take in any 24 hours.", tier="ask",
      section="Autonomy", check=_range(0), aliases=("max actions per day",)),
    S("autonomy_max_tokens_per_day", "Most model use in a day (tokens)", "automation", "number",
      "How much model text work it started by itself may use in any 24 hours, counted in "
      "tokens (a token is about three quarters of a word).", tier="ask", section="Autonomy",
      check=_range(0), aliases=("max tokens per day", "token budget")),
    S("sentinels_enabled", "Folder watchers", "automation", "bool",
      "Watchers that notice changes and suggest work (they never act on their own).",
      tier="ask", section="Watchers", aliases=("sentinels", "watchers", "folder watchers (sentinels)")),
    S("sentinels_tick_seconds", "Watch every (seconds)", "automation", "number",
      "How often the watchers check.", tier="ask", section="Watchers", check=_range(10, 86400)),
    # Next leaps 03-a (build-out plan R3.1, idea 03; D-03.1): suggestions
    # from Iron Jarvis's own record (motivation/notices). On from the start,
    # at most 3 a day: no model, nothing sent, nothing started. "Stop
    # suggesting this kind" on a suggestion turns its kind's row off here.
    S("notice_work", "Suggestions about your work", "automation", "bool",
      "Every few hours Iron Jarvis looks at its own record of your work and suggests what you may "
      "want to pick up: an open item that has waited, work that did not finish, new files a watcher "
      "saw. Each suggestion shows the facts it is based on and waits on Improvements, with a quiet "
      "row in the bell. It calls no model, sends nothing anywhere and starts nothing until you say "
      "yes. Off: no suggestions about your work, and the ones waiting are taken off the list.",
      tier="allow", section="Suggestions about your work",
      aliases=("work suggestions", "noticed in your work", "things iron jarvis noticed")),
    S("notice_open_items", "Suggest open items that have waited", "automation", "bool",
      "Suggest picking up an open item in a folder that has been open for 5 days or more, when there "
      "has been no work in that folder for 3 days.",
      tier="allow", section="Suggestions about your work",
      aliases=("open item suggestions",)),
    S("notice_stalled_work", "Suggest work that did not finish", "automation", "bool",
      "Suggest looking again at work that failed, needs you or partly failed, when nothing newer "
      "happened in its folder for 2 days (work up to 30 days old).",
      tier="allow", section="Suggestions about your work",
      aliases=("failed work suggestions", "unfinished work suggestions")),
    S("notice_new_files", "Suggest new files in your folders", "automation", "bool",
      "When one of your folder watchers sees new or changed files, suggest the work it was set up "
      "for, with the file names beside it. In a folder you worked in during the last 30 days that "
      "has no watcher, suggest a look when files arrive after your last work there: only the names "
      "and dates at the top of that folder are read, on this PC, and no file is opened. Off: "
      "watchers still watch, and nothing is suggested.",
      tier="allow", section="Suggestions about your work",
      aliases=("watcher suggestions", "new file suggestions", "new files in my folders")),
    # Next leaps 03-c (build-out plan R5.1; D-03.4, G10): one switch per
    # connection, the mail's and the calendar's. Each reads past the PC's own
    # record, so it starts NOT SET (off) and is offered once on Improvements
    # ("reads subjects and dates only, no message text"); turning it on from
    # chat asks every time. No model; the words stay on this PC.
    S("notice_mail", "Suggest follow-ups from your mail", "automation", "bool",
      "Every few hours Iron Jarvis looks at the mailbox of your email destination and suggests a "
      "follow-up when something you sent has had no reply for 3 days (up to 30 days back). It reads "
      "subjects and dates only, no message text, calls no model, sends nothing and marks nothing as "
      "read. The suggestion stays on this PC and your own network: it is never sent to your phone, and "
      "in chat only a Local only chat's model is told its words. A Yes "
      "opens a new chat with the request in the box; nothing is sent until you send it. Not set: "
      "Iron Jarvis asks you once on Improvements.",
      tier="allow", floor_when=(True,), section="Suggestions about your work", unset_ok=True,
      aliases=("mail suggestions", "suggest follow ups", "mail waiting for a reply", "unanswered email")),
    S("notice_calendar", "Suggest meetings coming up", "automation", "bool",
      "Every few hours Iron Jarvis reads your calendar link and, when a meeting in the next 3 days "
      "names a folder that still has open items, suggests a look at them first. It reads titles and "
      "dates only, never an event's notes, place or people, calls no model and sends nothing. The "
      "suggestion stays on this PC and your own network: it is never sent to your phone, and in chat "
      "only a Local only chat's model is told its words. Not set: Iron Jarvis asks you once on "
      "Improvements.",
      tier="allow", floor_when=(True,), section="Suggestions about your work", unset_ok=True,
      aliases=("calendar suggestions", "meeting suggestions", "meetings coming up")),
    S("notice_max_per_day", "Suggestions about your work: most in a day", "automation", "number",
      "The most new suggestions about your work in any 24 hours (0 to 10). 0 makes none.",
      tier="allow", section="Suggestions about your work", check=_range(0, 10),
      aliases=("suggestion limit", "suggestions a day")),
    # Next leaps 03-b (D-03.2): a NEW suggestion about your work, once, to
    # the two-way destinations you talk to Iron Jarvis from, answered with a
    # number. It sends something off the PC, so it starts OFF and turning it
    # on from chat asks every time. The Settings page names the service
    # ("Send suggestions to Slack", ``GET /settings/schema`` through
    # ``motivation/notice_phone.setting_label``); never a Local only
    # suggestion or one about a client's folder.
    S("notice_to_destination", "Send suggestions to my two-way destination", "automation", "bool",
      "Each new suggestion about your work is also sent, once, to the two-way destinations you talk to "
      "Iron Jarvis from: its one sentence, never its facts. Answer with a number: 1 Yes (only for work it "
      "can start there), 2 No, 3 Stop suggesting this kind. Never for Local only work, a client's "
      "folder, or a suggestion from your mail or calendar. Off until you turn it on.",
      tier="allow", floor_when=(True,), section="Suggestions about your work",
      aliases=("send suggestions to slack", "suggestions on telegram", "work suggestions to my phone",
               "text me suggestions")),
    S("skill_learning_enabled", "Learn new skills from my work", "automation", "bool",
      "Propose reusable skills from finished work (you approve each).", tier="ask", section="Skills"),
    S("skill_learning_auto_approve", "Approve learned skills automatically", "automation", "bool",
      "Keep proposed skills without asking.", tier="ask-floor", section="Skills"),
    # v1.433.0 (Wave 1, A12): the skill curator (skills/curator.py) reads
    # these on every pass; they were names the Config model dropped.
    S("curator_enabled", "Tidy away unused skills", "automation", "bool",
      "Once a day, skills an agent made that nobody has used are moved to the skills archive, "
      "never deleted. Skills you wrote and skills you pinned are never moved. Off: nothing is "
      "moved by itself; you can still tidy from the Skills page.",
      tier="allow", section="Skills", advanced=True,
      aliases=("skill curator", "curator", "archive unused skills", "tidy skills")),
    S("curator_min_age_days", "Leave new skills alone for (days)", "automation", "number",
      "A skill an agent made is never moved to the archive before it is this many days old.",
      tier="allow", section="Skills", advanced=True, check=_range(1, 365)),
    S("curator_stale_after_days", "Archive skills unused for (days)", "automation", "number",
      "A skill an agent made that nobody has used for this many days is moved to the archive.",
      tier="allow", section="Skills", advanced=True, check=_range(1, 3650)),
    S("curator_interval_hours", "Tidy skills every (hours)", "automation", "number",
      "How often the tidy runs. A change applies from the next tidy.",
      tier="allow", section="Skills", advanced=True, check=_range(1, 720)),
    S("default_skills", "Skills always loaded", "automation", "list",
      "Skills injected into every run.", tier="ask", section="Skills", advanced=True),
    S("extra_skill_paths", "Extra skill folders", "automation", "list",
      "More folders to find skills in.", tier="ask", section="Skills", advanced=True,
      check=_check_local_path_list),
    # ------------------------------------------------------------------ memory
    S("profile.about", "About you", "memory", "string",
      "A few lines every model reads about you.", tier="allow", store="profile", attr="about",
      section="Profile", check=_profile_about_text, aliases=("about me", "my profile")),
    S("profile.tone", "Tone", "memory", "string", "How answers should sound.", tier="allow",
      store="profile", attr="tone", section="Profile",
      check=_profile_preset_or_text("tone", "profile tone", "TONES")),
    S("profile.writing_style", "Writing style", "memory", "string", "Your own writing style.",
      tier="allow", store="profile", attr="writing_style", section="Profile",
      check=_profile_preset_or_text("writing_style", "profile writing style", "WRITING_STYLES")),
    S("profile.formatting", "Formatting", "memory", "string", "Lists, headings, tables…", tier="allow",
      store="profile", attr="formatting", section="Profile",
      check=_profile_preset_or_text("formatting", "profile formatting", "FORMATTING")),
    # v1.438.0 (chat-first plan Wave 4 group C): the profile's language and
    # formatting rules were on the profile page only, so "answer me in
    # Spanish from now on" had no setting to reach. Each reaches every prompt
    # through the profile block (profile.block.render).
    S("profile.formatting_rules", "Formatting rules", "memory", "string",
      "Your own rules for how answers look, one per line (for example \"Put the answer first\"). "
      "They are added to every answer's instructions.",
      tier="allow", store="profile", attr="formatting_rules", section="Profile",
      check=_profile_rules_text,
      aliases=("formatting rules", "my formatting rules", "rules for answers")),
    S("profile.language", "Answer in this language", "memory", "enum",
      "Every answer is written in this language, whatever language you write in. "
      "Any language: the answer follows the language you write in.",
      options=_language_options(),
      tier="allow", store="profile", attr="language", section="Profile",
      aliases=("answer language", "reply language", "response language", "language of your answers",
               "language of the answers")),
    S("profile.enforce_language", "Stick to that language", "memory", "bool",
      "When a language is chosen above, each reply is checked, and a reply that slips into "
      "another writing system (for example Chinese characters in a Spanish answer) is "
      "rewritten once. Off: the language is still asked for, but not checked.",
      tier="allow", store="profile", attr="enforce_language", section="Profile",
      aliases=("stick to the language", "stick to that language", "enforce language",
               "keep to that language")),
    S("profile.reading_level", "Reading level", "memory", "string", "How plain the words should be.",
      tier="allow", store="profile", attr="reading_level", section="Profile",
      check=_profile_preset_or_text("reading_level", "profile reading level", "READING_LEVELS")),
    S("profile.response_length", "Answer length", "memory", "string", "Short, medium or detailed.",
      tier="allow", store="profile", attr="response_length", section="Profile",
      check=_profile_preset_or_text("response_length", "profile answer length", "RESPONSE_LENGTHS"),
      aliases=("shorter answers", "longer answers")),
    S("profile.accessibility", "Accessibility", "memory", "string", "Anything that makes answers easier for you.",
      tier="allow", store="profile", attr="accessibility", section="Profile",
      check=_profile_accessibility_value),
    S("profile.enabled", "Use my profile", "memory", "bool", "Send the profile with every prompt.",
      tier="allow", store="profile", attr="enabled", section="Profile"),
    S("profile.voice_card", "Writing voice summary", "memory", "string",
      "Short notes on how your writing sounds, added to every answer when set.",
      tier="allow", store="profile", attr="voice_card", section="Profile",
      check=_profile_voice_card_text,
      aliases=("voice card", "writing voice summary")),
    S("profile.voice_source", "Writing voice source", "memory", "string",
      "Where your writing voice summary came from (for example, how many writing samples).",
      tier="allow", store="profile", attr="voice_source", section="Profile",
      check=_profile_voice_source_text,
      aliases=("voice source", "writing voice source")),
    S("profile.office_style", "Office deliverable style", "memory", "string",
      "Your standing preferences for spreadsheets, Word documents, slides and PDFs "
      "(fonts, colours, number formats, headers, currency and layout conventions).",
      tier="allow", store="profile", attr="office_style", section="Profile",
      normalize=_normalize_profile_office_style,
      aliases=("office style", "spreadsheet formatting", "deliverable")),
    S("profile_share_claude_code", "Share my profile with Claude Code", "memory", "bool",
      "Write your profile into Claude Code's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    S("profile_share_codex", "Share my profile with Codex", "memory", "bool",
      "Write your profile into Codex's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    # v1.414.0: Pi and OpenCode (profile/share.CLIS).
    S("profile_share_pi", "Share my profile with Pi", "memory", "bool",
      "Write your profile into Pi's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    S("profile_share_opencode", "Share my profile with OpenCode", "memory", "bool",
      "Write your profile into OpenCode's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    # v1.441.0: Grok.
    S("profile_share_grok", "Share my profile with Grok", "memory", "bool",
      "Write your profile into Grok's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    # v1.447.0: Antigravity.
    S("profile_share_antigravity", "Share my profile with Antigravity", "memory", "bool",
      "Write your profile into Antigravity's own instructions file on this PC.",
      tier="ask", put=False, section="Share with Build"),
    # v1.370.0 (IJ harness Phase 7): the Build experience library.
    S("build_reflect", "Learn from coding sessions", "memory", "bool",
      "When a coding session has been idle for 10 minutes after replies that changed files or ran "
      "commands, Iron Jarvis may suggest one lesson for that folder, and sometimes a small edit to "
      "the folder's coding-session instructions. It sends one request, cut to a fixed size, to the session's own "
      "model on the session's own account, so on a Claude Code or Codex plan it counts toward that "
      "plan's limits. It waits while that account is at or near its limit. Nothing is kept until "
      "you accept it.",
      tier="allow", aliases=("build library", "build lessons", "learn from build",
                            "learn from build sessions")),
    # v1.492.0 (vision plan leap 3, Phase 2): recaps of finished work.
    S("work_recaps", "Work recaps", "memory", "bool",
      "When a chat or a coding session that has a folder has been quiet for 10 minutes, Iron "
      "Jarvis writes a short recap of it: what was done, what was decided and what is still "
      "open. Later chats in that same folder are told the recap, and the Memory page shows it. "
      "It sends one request to the conversation's own model on its own account, so on a Claude "
      "Code or Codex plan it counts toward that plan's limits. A model that bills per use "
      "writes no recap, and a Local only conversation is recapped only by a model on this PC "
      "or your own network. Every line is checked against the conversation before it is kept. "
      "At most 30 a day, and never for work from before this was last switched on.",
      tier="allow", aliases=("recaps of finished work",)),
    # Next leaps 14-b (D-14.1): agent runs too, offered once on Improvements.
    S("work_recaps_runs", "Work recaps: agent runs", "memory", "bool",
      "When an agent run in a folder finishes, Iron Jarvis writes a short recap of it too: what "
      "was done, what was decided and what is still open. It sends one request to the model the "
      "run used, on the run's own account, so on a Claude Code or Codex plan it counts toward "
      "that plan's limits. A model that bills per use writes none, a run that read flagged "
      "content gets none, and a schedule that repeats the same result is asked about once. It "
      "is part of Work recaps and its limit of 30 a day, and only runs that finish after you "
      "turn it on are recapped. Not set: Iron Jarvis asks you once on Improvements.",
      tier="allow", unset_ok=True,
      aliases=("recaps of agent runs", "agent run recaps")),
    # Next leaps 14-c (D-14.1): your own coding tools, their own switch, off.
    S("work_recaps_coding_tools", "Work recaps: coding tools", "memory", "bool",
      "When a Claude Code or Codex session in Build › Code has been quiet for 10 minutes, Iron "
      "Jarvis writes a short recap of it too: what was done, what was decided and what is still "
      "open, read from that session's own record. It sends one request to the session's own "
      "model on the session's own account, so it counts toward that plan's limits. A model that "
      "bills per use writes none. It is part of Work recaps and its limit of 30 a day, and only "
      "sessions that change after you turn it on are recapped. Off until you turn it on.",
      tier="allow",
      aliases=("recaps of coding sessions", "coding tool recaps", "recaps of claude code and codex")),
    # v1.499.0 (vision plan leap 3, Phase 3): clients noticed in folder names.
    S("notice_clients", "Notice clients in your folders", "memory", "bool",
      "Iron Jarvis looks at the names of the folders your work is in, and when a name keeps coming "
      "back (for example under a Clients folder) it asks you once whether it is a client: under one "
      "reply, in Improvements and on the Clients page. It calls no model and opens no file to "
      "notice them, and nothing is sent anywhere. Off: nothing new is noticed or asked. Clients you "
      "already said yes to keep working, and their folders stay apart from other clients' chats.",
      tier="allow", aliases=("noticing clients", "client suggestions")),
    # v1.518.0: chats the owner had in Claude Code / Codex, in the work record.
    S("other_tools_in_memory", "Remember chats from other coding tools", "memory", "enum",
      "Claude Code and Codex keep each chat you have in them as a file on this PC. Iron Jarvis can "
      "add those chats to your work record: the chat's first words, its folder and its date. A later "
      "chat in the same folder is then told that work was done there, whichever tool did it. It "
      "reads the start and end of each file, calls no model, and changes nothing in those tools. "
      "The first words of a chat from one tool can reach the model of another, the same way the "
      "title of an Iron Jarvis chat can. Chats a program started, and chats in temporary folders, "
      "are left out. Claude desktop's Chat tab counts too once Claude is connected: what Claude "
      "records about each chat, and its Cowork sessions on this PC. Neither: nothing from those "
      "tools is kept or told; the list in the sidebar still shows them to you.",
      tier="allow", aliases=("chats from other tools", "Claude Code and Codex chats in memory"),
      options=(("all", "Claude and Codex (default)"), ("claude-code", "Claude only (its Code and Chat tabs)"),
               ("codex", "Codex only"), ("none", "Neither")),
      ),
    # 17-a (build-out plan R1.8, idea 17): the night review. It spends plan
    # usage every night, so it starts NOT SET and is offered once on
    # Improvements (D-17.1); turning it on from chat asks every time.
    S("night_review", "Night review", "memory", "bool",
      "Each night, while your PC has nothing else to do, Iron Jarvis looks at what went wrong during "
      "the day and leaves suggestions in Improvements for you to accept or decline. It sends up to "
      "the number of requests below each night, only to a model on your plan, on this PC or on your "
      "own network, never to one that bills per use, and only while each account is under 70% of its "
      "limits. Work you kept Local only is reviewed only by a model on this PC or your network. "
      "Nothing changes until you accept a suggestion. Not set: Iron Jarvis asks you once on "
      "Improvements.",
      tier="allow", floor_when=(True,), section="Night review", unset_ok=True,
      aliases=("night review", "nightly review", "review at night", "review what went wrong")),
    S("night_review_requests", "Night review: requests a night", "memory", "number",
      "The most model requests the night review may send in one night (1 to 20). Each counts toward "
      "your plan's limits.",
      tier="ask", section="Night review", check=_range(1, 20),
      aliases=("night review limit", "night review requests")),
    # The skill tryouts plan, release D3: where a skill taught from one chat
    # is tried and moves to (it can name a model that is not on this PC, so
    # changing it from chat asks).
    S("taught_model", "Move taught work to", "memory", "string",
      "The model a skill you taught (Teach this to Iron Jarvis) is tried on, and moves to when you say "
      "yes: write it as service:model, for example ollama:qwen3:8b. Empty: your own model on this PC "
      "or your network when one is connected, otherwise the subscription the chat came from. Work you "
      "kept Local only never moves to a model off your network.",
      tier="ask", section="Night review", check=_taught_model_check,
      aliases=("move taught work to", "taught skills model", "where taught skills run"),
      placeholder="ollama:qwen3:8b", pc_only=True),
    # Next leaps 19-c: the repeat line under a chat reply, once per kind of
    # task; "Stop noticing repeats" under the line turns this off (the one
    # writer, with Undo). Free, local, suggest-only: on by default (G10).
    S("repeat_notice", "Point out a task I keep repeating", "memory", "bool",
      "One line under a chat reply when you finish, on a third day, a kind of task you did on two "
      "other days in the last five weeks: \"This is the third time you've done this. I can draft a "
      "skill for this in tonight's review.\" Once for each kind of task, only while the night review "
      "is on. Off: no line; the night review still drafts skills from repeats into Improvements.",
      tier="allow", section="Night review",
      aliases=("stop noticing repeats", "repeat notice", "the third time line", "notice repeats")),
    # Its "stop this kind" answer is a Notifications row (the build-out
    # plan's table of notices): Settings › Connections › Notifications, where
    # the card's "In the bell" switch is its one control (dashboard
    # settings/BellNotices, SettingsHome CONTROLLED_IN_SECTION). Its words
    # are pinned equal to this row's (bell-notices-17a.test.tsx).
    S("night_review_notice", "Tell me in the bell what the night review found", "connections", "bool",
      "One row in the bell the morning after the night review made suggestions or found a change you "
      "accepted that may be making things worse, and one line under your next chat reply about its "
      "suggestions until you read either. Off: they still wait in Improvements, and nothing rings.",
      tier="allow", section="Notifications",
      aliases=("night review notice", "night review bell", "stop telling me about the night review")),
    # 17-b (D-17.3): the night review's ONE message a night to the phone, the
    # count only. It sends something off the PC, so it starts OFF and turning
    # it on from chat asks every time. Drawn on the same Notifications card
    # (settings/BellNotices), its one control.
    S("night_review_phone", "Send the night review's count to my phone", "connections", "bool",
      "One message the morning after the night review made suggestions or found a change you accepted "
      "that may be making things worse: how many of each, never what they say or which change. It goes "
      "to each of your destinations except This PC and any you limited to chosen alerts; the "
      "Notifications card names them. Off until you turn it on.",
      tier="allow", floor_when=(True,), section="Notifications",
      aliases=("night review on my phone", "night review phone message", "text me the night review")),
    # Remote: the coding composers' switch beside the model name. OFF until turned
    # on; while it is off an ask for your OK waits in Iron Jarvis and goes to
    # no destination. Turning it on from chat asks every time.
    S("remote_asks", "Remote: send asks for my OK to my phone", "connections", "bool",
      "On: when a chat, a coding session or any other work needs your OK, the ask also goes to your "
      "destinations (Slack, Telegram, email), and you can answer it there. Off: asks wait in Iron "
      "Jarvis only, and nothing about them is sent. Asks that must be read where they are answered "
      "(a push, a spend, a page click that pays or sends) never go, on or off. Off until you turn it on. "
      "The Remote switch beside the model name in a coding session changes the same setting.",
      tier="allow", floor_when=(True,), section="Notifications",
      aliases=("remote", "remote approvals", "send approvals to slack", "approve from my phone",
               "permission requests to my phone")),
    # Next leaps 36-c (R4.42, the master plan's table of notices: "Quick Ask
    # is ready", once per unseen answer, dot only; this row for the notice
    # and the flash). The DOT is the default and needs no row; this adds a
    # notice and a taskbar flash. It stays on this PC and costs nothing, but
    # it is louder, so it starts OFF. Read by the DESKTOP SHELL at the
    # answer's end (desktop/main.js readQuickAskNotice); the daemon never acts
    # on it. Drawn on the Notifications card (settings/BellNotices, "On this
    # PC"), its one control; its words are pinned equal to this row's.
    S("quick_ask_notice", "Tell me when a quick answer is ready", "connections", "bool",
      "When a Quick Ask answer finishes while its window is closed, the desktop app shows a notice, "
      "“Your quick answer is ready”, and flashes the main window's taskbar button while that window is "
      "open: once for each answer, and the notice holds no words from the chat. Off: only the small dot "
      "on the tray icon (and on the main window's taskbar button) says so, and the Quick Ask key opens "
      "the answer. Off until you turn it on.",
      tier="allow", section="Notifications",
      aliases=("quick answer notice", "quick ask notice", "tell me when quick ask is done",
               "flash the taskbar when a quick answer is ready", "stop telling me about quick answers")),
    # v1.807.0: walk-away phone summaries + quiet hours (drawn on BellNotices).
    S("walkaway_notices", "Tell me on my phone when a Swarm or Office file finishes", "connections", "bool",
      "Sends a short summary to your phone destinations when a Swarm run or audited Office file finishes. "
      "Respects Local only and quiet hours below.",
      tier="allow", section="Notifications",
      aliases=("walkaway notices", "walk-away notices", "swarm finish notice", "office finish notice")),
    S("walkaway_local_ping", "Send a bare ping when a Local only task finishes", "connections", "bool",
      "When on, finished Local only work sends only a generic ping to your phone destinations "
      "(no title, file names, or details). Off by default so Local only work sends nothing off this PC.",
      tier="allow", floor_when=(True,), section="Notifications", advanced=True,
      aliases=("walkaway local ping", "local only finish ping", "generic local ping")),
    S("quiet_hours_enabled", "Quiet hours", "connections", "bool",
      "Pause walk-away phone summaries during your local quiet hours window.",
      tier="allow", section="Notifications",
      aliases=("quiet hours", "do not disturb hours", "pause phone summaries")),
    S("quiet_hours_start", "Quiet hours start", "connections", "string",
      "Local start time for quiet hours (24-hour HH:MM, for example 22:00).",
      tier="allow", section="Notifications", check=_night_time, placeholder="22:00",
      aliases=("quiet hours start", "quiet hours from")),
    S("quiet_hours_end", "Quiet hours end", "connections", "string",
      "Local end time for quiet hours (24-hour HH:MM, for example 07:00).",
      tier="allow", section="Notifications", check=_night_time, placeholder="07:00",
      aliases=("quiet hours end", "quiet hours until")),
    # Next leaps 15-a (master plan R2.7, decision D-15.1): the "From memory"
    # pop-up under a chat reply — by itself and fading (the owner's note), or
    # press-only. Read by the chat page when a reply ends.
    S("memory_used_popup", "Show what memory gave a reply", "memory", "enum",
      "After a chat reply that used what Iron Jarvis remembers (your preferences, earlier work, "
      "notes, earlier chats), a small \"From memory\" box beside the reply lists what it was given, "
      "and fades after about eight seconds. It shows by itself only on the newest reply, only when "
      "the reply uses words from those memories, and never twice for the same ones in a chat. "
      "\"From memory: 3\" under the reply opens it again, and That's wrong on a preference lets "
      "you fix it. Only when I press: the box never shows by itself.",
      tier="allow",
      aliases=("from memory", "what did you remember", "memory pop-up", "what memory was used"),
      options=(("auto", "Show briefly after a reply (default)"), ("press", "Only when I press")),
      ),
    # Next leaps 16-a (master plan R2.11, idea 16): the search model that
    # finds things by meaning. Its value lives in memory/meaning.py (the one
    # state holder): not set = never answered (offered once on Improvements
    # and under one reply), empty = off, else "<kind>:<model> @ <address>".
    # Its ONE control on this page is its own section (CONTROLLED_IN_SECTION,
    # the plain row with the models found and what each costs here); it has
    # its own routes (/memory/meaning/*), so the generic PUT /settings skips
    # it, and every change goes through the writer (Undo).
    S("meaning_search", "Search by meaning", "memory", "string",
      "Finds notes, files, memories, past chats and past work by what they are about, not only by "
      "their words, with a "
      "search model on this PC or your own network (never one outside it). Before you choose one, "
      "Iron Jarvis measures what it costs here: the memory it uses while it works and the disk it "
      "takes. Turning it on, off or to another search model takes effect at once. Off: searches "
      "match words. Not set: Iron Jarvis offers it once.",
      tier="ask", unset_ok=True, put=False,
      aliases=("search by meaning", "meaning search", "search model", "find things by meaning",
               "find files by meaning")),
    # v1.406.0 (brain/): which Brain Profile chat and agent runs use, app-wide.
    # Its own control in Settings › Memory & you (CONTROLLED_IN_SECTION); a
    # project may choose its own (Project.brain_profile). Choosing where
    # Jarvis SAVES what it learns (a cloud brain, a work vs personal one) is a
    # privacy decision, so from chat it asks first.
    S("brain_profile", "Memory profile", "memory", "string",
      "Which memory base holds your durable memory, and how Jarvis treats it: searched before "
      "it answers, where new knowledge is saved, and the operating guide it follows. Empty = "
      "none (memory is still used as before).",
      tier="ask", check=_brain_profile_shape,
      aliases=("brain profile", "brain", "durable brain", "primary brain", "notion brain",
               "second brain", "operating guide"), pc_only=True),
    S("chat_folder_rules", "Follow a project folder's own instructions in chat", "memory", "bool",
      "When a chat is in a project that has a folder, it reads the instruction files kept in "
      "that folder (AGENTS.md, CLAUDE.md and their .local versions) and follows them.",
      tier="allow", aliases=("agents.md", "claude.md", "folder rules", "project instructions")),
    S("memory_steward_enabled", "Memory steward", "memory", "bool",
      "Tidy and de-duplicate long-term memory in the background.", tier="ask", advanced=True,
      pc_only=True),
    S("chat_files_root", "Chat files folder", "memory", "string",
      "Where files you hand to chat are kept. Empty = Documents\\Iron Jarvis.", tier="ask", advanced=True,
      check=_check_local_path, pc_only=True),
    S("search_roots", "Extra folders for file search", "memory", "list",
      "More folders File Search looks in, besides the Iron Jarvis chat files folder and your "
      "projects' folders (it never looks in the app's own data folder). Searching by meaning "
      "looks only in these, and chat may recall short passages from them. You can also add "
      "and remove them on the File Search page; a change applies to the next search.",
      tier="ask", advanced=True, check=_check_local_path_list, pc_only=True),
    # Wave C (item 28): these two are read at BOOT only (platform.build_platform
    # registers the connectors), so a change applies after a restart — said on
    # the row — and the Memory page's "Add a memory base" is the door that
    # works at once (one door, not two).
    S("obsidian_vault", "Obsidian vault", "memory", "string",
      "A vault folder used as long-term memory, read when Iron Jarvis starts. Applies after a restart; "
      "the Memory page's \"Add a memory base\" adds a folder at once, with no restart.",
      tier="ask", restart=True, advanced=True, section="Memory bases",
      check=_check_local_path, pc_only=True),
    S("notion_database_id", "Notion database", "memory", "string",
      "A Notion database used as long-term memory, read when Iron Jarvis starts (with the notion_token "
      "secret). Applies after a restart; the Memory page's \"Add a memory base\" adds Notion at once, "
      "with no restart.",
      tier="ask", restart=True, advanced=True, section="Memory bases", pc_only=True),
    S("active_project_id", "Focused project", "memory", "string",
      "The project new chats are grounded in. Empty = none.", tier="allow",
      aliases=("focus project", "active project")),
    S("ocr_enabled", "Read scanned pages", "memory", "bool",
      "Read text out of scanned PDFs and pictures you attach or open.",
      tier="allow", section="Scanned documents", advanced=True,
      aliases=("ocr", "scanned pdf", "scan reading")),
    S("ocr_local", "Read scans on this PC first", "memory", "bool",
      "Use built-in text reading on this PC before asking an AI model to look at scanned pages.",
      tier="allow", floor_when=(False,), section="Scanned documents", advanced=True,
      aliases=("local ocr", "offline ocr")),
    S("ocr_max_pages", "Most scanned pages read per document", "memory", "number",
      "How many scanned pages of one document to read at once (1 to 50).",
      tier="allow", section="Scanned documents", advanced=True, check=_range(1, 50),
      aliases=("ocr pages", "scan page limit")),
    # ------------------------------------------------------------- permissions
    S("comm_trust", "Work started by your messages", "permissions", "enum",
      "A message from your phone, Slack or email starts a run. Low trust may read and answer but not change memory, settings, agents or skills.",
      options=(("low", "Low trust (default)"), ("full", "Full trust")),
      tier="ask", floor_when=("full",), aliases=("phone trust", "inbound trust",
                                           "runs started from inbound messages")),
    # v1.356.0 (G81): what chat and agents may read is a setting, not an
    # environment variable. Read LIVE by core/fs_policy; every folder is
    # checked when it is saved (settings/writer -> fs_policy.read_root_problem).
    # Changing it from chat asks every time — a model must never widen (or
    # quietly move) what it may read.
    S("readable_folders", "Folders Jarvis may read", "permissions", "list",
      "Chat and agents read files only inside these folders, plus Jarvis's own working folders. "
      "One folder per line. Leave it empty to let them read any file on this PC, except the "
      "folders that hold Jarvis's keys and records.",
      tier="ask-floor",
      aliases=("readable folders", "read folders", "allowed folders", "limit reading",
               "folders jarvis can read", "which folders"),
      placeholder="One folder per line, for example C:\\Users\\you\\Documents\\Clients"),
    S("permissions.{tool}", "Approval for one tool", "permissions", "enum",
      "Whether a tool may run without asking (allow), asks first (ask), or never runs (deny). Tools that touch your PC can never be set to allow. Web search and reading a web page are either allowed or never run.",
      options=(("allow", "Run without asking"), ("ask", "Ask first"), ("deny", "Never run")),
      tier="ask-floor", pattern=True, aliases=("tool permission", "always allow", "never allow")),
    # v1.433.0 (Wave 1, A14): lowering it deletes the ledger, the run records
    # and the Undo journal past the new limit (core/db.prune_events), so from
    # chat it asks EVERY time — no grant lifts it. Re-read by the daily sweep
    # (daemon/app._event_prune_loop), so no restart.
    # v1.504.0 (north-star plan 4.9, D8): the words say exactly what goes. A
    # run's final answer is kept (core/db.prune_events no longer deletes the
    # run's row), and an aged run's page says its details were removed.
    S("event_retention_days", "Keep activity history (days)", "permissions", "number",
      "How many days the details of each run are kept: its steps, the tools it used and "
      "what they returned, and the Undo for changes made then. Older details are removed "
      "once a day and those changes can no longer be undone. Each run's final answer is "
      "kept. 0 = keep everything.", tier="ask-floor", advanced=True,
      check=_range(0, 36500)),
    S("sandbox.filesystem", "Where commands may change files", "permissions", "enum",
      "Keep tool commands inside the current working folder, or allow access to other folders.",
      options=(("workspace_only", "Working folder only (default)"), ("allow", "Any allowed folder")),
      tier="ask", floor_when=("allow",), attr="sandbox.filesystem", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox filesystem", "command folder limit")),
    S("sandbox.internet", "Commands reaching the internet", "permissions", "enum",
      "Whether commands run by tools may reach the internet.",
      options=(("deny", "Never allow"), ("ask", "Ask first (default)"), ("allow", "Allow")),
      tier="ask", floor_when=("allow",), attr="sandbox.internet", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox internet", "command network access")),
    S("sandbox.process_spawn", "Commands starting other programs", "permissions", "enum",
      "Whether commands run by tools may start child programs.",
      options=(("deny", "Never allow"), ("ask", "Ask first"), ("allow", "Allow (default)")),
      tier="ask", floor_when=("allow",), attr="sandbox.process_spawn", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox process spawn", "command child programs")),
    S("sandbox.delete_files", "Commands deleting files", "permissions", "enum",
      "Whether commands run by tools may delete files.",
      options=(("deny", "Never allow"), ("ask", "Ask first (default)"), ("allow", "Allow")),
      tier="ask", floor_when=("allow",), attr="sandbox.delete_files", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox delete files", "command file deletion")),
    S("sandbox.modify_env", "Commands changing environment variables", "permissions", "enum",
      "Whether commands run by tools may change environment variables.",
      options=(("deny", "Never allow (default)"), ("allow", "Allow")),
      tier="ask", floor_when=("allow",), attr="sandbox.modify_env", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox modify env", "command environment variables")),
    S("sandbox.host_access", "Commands reaching the host system", "permissions", "enum",
      "Whether commands run by tools may reach outside their folder into the host system.",
      options=(("deny", "Never allow (default)"), ("allow", "Allow")),
      tier="ask", floor_when=("allow",), attr="sandbox.host_access", put=False,
      section="Sandbox limits", advanced=True,
      aliases=("sandbox host access", "command host access")),
    # ---------------------------------------------------------------- system
    S("git_native", "Git-native workspaces", "system", "bool",
      "Run each session on its own git worktree.", tier="ask", advanced=True, pc_only=True),
    S("sandbox_runtime", "Sandbox runtime", "system", "enum",
      "How tool execution is isolated.",
      options=(("native", "On this PC (no container)"), ("docker", "Inside Docker")),
      tier="ask-floor", restart=True, advanced=True),
    S("self_dev_enabled", "Self-development", "system", "bool",
      "Let Iron Jarvis edit its own source code (always review-gated).", tier="ask-floor",
      restart=True, advanced=True, section="Self-development"),
    # Next leaps 21-a: "source folder" (VOCABULARY.md). Read live by
    # ``improve/self_fix`` and ``core/self_dev`` (no restart); a folder that
    # does not hold a copy of Iron Jarvis's source is refused when it is saved
    # (``settings/writer``), and the Settings row picks it with the folder
    # picker (dashboard ``SettingRow``).
    S("self_dev_root", "Iron Jarvis source folder", "system", "string",
      "The folder that holds a copy of Iron Jarvis's own source code, for fixes to Iron Jarvis itself. "
      "It takes effect at once.", tier="ask-floor", advanced=True,
      section="Self-development", check=_check_local_path,
      aliases=("Self-development repo folder", "source folder")),
    S("backup_mirror_dir", "Backup copy folder", "system", "string",
      "Also copy every backup to this folder (another drive, a synced folder).", tier="ask",
      section="Backups", aliases=("backup folder",),
      # Fourth fix plan (D3 option B, widened): a backup is the whole home,
      # database and vault included (maintenance.py), so a new folder asks.
      destination="Iron Jarvis's whole folder, database included"),
    S("backup_mirror_media", "Copy media with backups", "system", "bool",
      "Include generated media in the backup copy.", tier="allow", section="Backups", pc_only=True),
    # v1.405.0: THE UPDATE CHANNEL. The desktop shell reads it from
    # config.toml at every update check (desktop/main.js updateChannelOf), so
    # a change applies at the next check. Moving to Fresh WIDENS what reaches
    # this PC (every release, the moment it is published), so from chat it
    # asks every time; moving to Stable only narrows it, so it applies at once.
    # The Updates page's own Stable / Fresh choice saves this same row.
    S("update_channel", "Update channel", "system", "enum",
      "Stable gets a release once it has been out for a day with every test passing, unless "
      "you held it back. Fresh gets every release as soon as it is published. A PC on Stable "
      "never goes back to an older version: it stays on its version until Stable passes it.",
      options=(("fresh", "Fresh (every release)"), ("stable", "Stable (out for a day first)")),
      tier="allow", floor_when=("fresh",), section="Updates",
      aliases=("update channel", "stable channel", "fresh channel", "stable updates",
               "release channel", "updates")),
    # v1.391.0 (long jobs, Phase 2, decision 1): the desktop app holds off
    # sleep while work runs. Read LIVE by the desktop through /system/activity
    # (no restart); never keeps the screen on.
    S("keep_awake", "Keep this PC awake while work runs", "system", "bool",
      "While a reply, an agent run, a workflow or a coding tool in a Build terminal is working, "
      "the desktop app keeps Windows from going to sleep, so the work can finish. The screen can "
      "still turn off. Work waiting for your answer does not keep it awake. When nothing is "
      "working, the PC sleeps as usual.",
      tier="allow", section="Power",
      aliases=("keep awake", "prevent sleep", "stay awake", "sleep", "power"), pc_only=True),
    # v1.438.0 (chat-first plan Wave 4 group C, decision D5): the desktop
    # app's own two switches, read from config.toml by the DESKTOP SHELL
    # (desktop/main.js readDesktopAppSettings) at start and about every 15
    # seconds after — the daemon never acts on them. Not set = never chosen
    # here: the tray's checkboxes and the close question decide, as before.
    # A value is applied only when it changed since the shell last saw it,
    # and a tray press writes back here (actor "desktop"), so the two never
    # disagree for long. Starting with Windows widens what runs by itself
    # after a restart (schedules, messages, tasks), so turning it ON from
    # chat asks every time; off applies at once.
    S("start_with_windows", "Start Iron Jarvis with Windows", "system", "bool",
      "Iron Jarvis starts by itself, quietly in the tray, when you sign in to Windows, so "
      "schedules, messages and tasks waiting for you keep working after Windows restarts. "
      "Only the installed desktop app on this PC reads this. The tray's Start at login is "
      "the same switch.",
      tier="allow", floor_when=(True,), section="Desktop app", unset_ok=True,
      applies="The desktop app on this PC picks this up within about 15 seconds (or when it next starts).",
      aliases=("start with windows", "start at login", "open at login", "start when windows starts",
               "launch at startup", "start on startup", "start when i log in",
               "start when i sign in to windows")),
    S("keep_running_in_background", "Keep running in the background when I close the window",
      "system", "bool",
      "On: closing the window keeps Iron Jarvis running in the tray, so schedules, rules and "
      "webhooks stay active. Off: closing the window quits Iron Jarvis. Not set: it asks when "
      "you close the window. The tray's Keep running in background is the same switch.",
      tier="allow", section="Desktop app", unset_ok=True,
      applies="The desktop app on this PC picks this up within about 15 seconds (or when it next starts).",
      aliases=("keep running in the background", "keep running when i close", "close to the tray",
               "minimize to the tray", "stay in the tray", "quit when i close the window",
               "running in the background when i close the window"), pc_only=True),
    # Next leaps 37-b (R4.9, D-37.2): THE TALK KEY. Pressed in any program it
    # opens Quick Ask listening; a pause or a second press sends. A global
    # key takes that key from every other program, so it is OFFERED ONCE
    # (Ctrl+Alt+Space suggested) and never registered until the user says
    # yes: not set registers nothing, and turning it on from chat asks every
    # time; off applies at once. Read by the DESKTOP SHELL
    # (desktop/main.js readTalkKeySetting); the daemon never acts on it.
    S("talk_shortcut", "Talk key: talk to Iron Jarvis from any program", "system", "enum",
      "Press this key in any program and Quick Ask opens listening, with a red dot, a microphone "
      "and the word listening, and the Iron Jarvis icon in the tray turns into a microphone that "
      "says Listening. Stop talking for a moment, or press the "
      "key again, and what you said is sent; that answer is read aloud. The microphone is open "
      "only between your press and the send. While it is on, other programs no longer get this "
      "key. Not set: Iron Jarvis offers it once and holds no key.",
      options=(("off", "Off"), ("ctrl+alt+space", "Ctrl+Alt+Space (suggested)"),
               ("ctrl+shift+alt+space", "Ctrl+Shift+Alt+Space"), ("ctrl+alt+enter", "Ctrl+Alt+Enter")),
      tier="allow", floor_when=("ctrl+alt+space", "ctrl+shift+alt+space", "ctrl+alt+enter"),
      section="Desktop app", unset_ok=True,
      applies="The desktop app on this PC picks this up within about 15 seconds (or when it next starts).",
      aliases=("talk key", "push to talk", "talk to iron jarvis from any program", "voice hotkey",
               "hotkey to talk", "talk from any program")),
    # Next leaps 37-c (R5.30): HOLD TO TALK. Key UP needs a keyboard hook,
    # which the desktop shell loads ONLY while this is on (desktop/main.js
    # startKeyHook): it reports the talk key's down and up and nothing else.
    # Off by default; turning it on from chat asks every time (the hook sees
    # the keyboard), off applies at once. Read by the desktop shell
    # (readVoiceSwitches); the daemon never acts on it.
    S("talk_hold", "Hold to talk", "system", "bool",
      "On: hold the talk key, talk while it is down, and let go to send what you said; pressing "
      "the key twice still works. While this is on, Iron Jarvis watches the keyboard for the talk "
      "key only: no other key is read or kept. It needs the talk key above. If it cannot start on "
      "this PC (or on a Linux desktop that runs Wayland, where a held key cannot be heard), the line "
      "under this section says why, and pressing the key twice keeps working.",
      tier="allow", floor_when=(True,), section="Desktop app",
      applies="The desktop app on this PC picks this up within about 15 seconds (or when it next starts).",
      aliases=("hold to talk", "hold the talk key", "talk while holding the key", "let go to send")),
    S("pi_sessions_dir", "Pi sessions folder", "system", "string", "Where Pi coding sessions are read from.",
      tier="ask", advanced=True, check=_check_local_path, pc_only=True),
    S("opencode_data_dir", "OpenCode data folder", "system", "string", "Where OpenCode keeps its data.",
      tier="ask", advanced=True, check=_check_local_path, pc_only=True),
    # ----------------------------------------------------- device preferences
    # v1.433.0 (Wave 1 B, decision D1): the screen applies this row live
    # (dashboard/lib/deviceSettings.ts) and the theme switcher saves it. Its
    # options are the BUILT-IN themes of dashboard/lib/theme.ts THEMES, id and
    # name, pinned equal by tests/test_wave1_device_theme_v14330.py. A theme
    # the user made is kept on that screen only, so the row says "not set".
    S("device.theme", "Theme", "appearance", "enum",
      "The theme on this device. A theme you made yourself is picked on the screen only, "
      "so this shows as not set while one is on. For colours of your own (green, purple…) use "
      "Your own theme colours (device.theme_colors).",
      options=(("mark1", "Daylight"), ("mark2", "Arc Cyan"), ("mark8", "Liquid Glass"),
               ("mark23", "Gold & Red"), ("mark29", "Silver & Red")),
      tier="allow", store="device",
      aliases=("theme", "colors", "dark mode", "light mode")),
    # v1.442.0 (Wave 7 group C): a theme of the user's OWN colours, from chat
    # ("change the theme to something green and calm"). The theme maker's
    # picks; the screen builds the theme with the theme maker's own generator
    # (dashboard/lib/deviceSettings.ts). Setting it clears device.theme and
    # setting a built-in theme clears it (settings/theme_colors.LINKED, in the
    # writer), so the last one set is what the screen shows.
    S("device.theme_colors", "Your own theme colours", "appearance", "dict",
      "A theme of your own colours on this device: a main colour (accent, #RRGGBB), an "
      "optional second colour for background glows (second), a background feel (surface: "
      "neutral, cool, warm or tinted), dark, light or following Windows (mode), and a name. "
      "Every text colour is kept readable. Setting it replaces the built-in theme.",
      tier="allow", store="device", normalize=_theme_colors.normalize,
      # Every alias is also a TRIGGER phrase (settings/trigger.py): only
      # words that name this app's theme ("a custom theme for my blog" must
      # arm nothing). The request shapes ("make the app purple", "use a dark
      # blue theme") are the trigger's own patterns.
      aliases=("theme colors", "theme colours", "theme color", "theme colour",
               "own theme colours", "own theme colors")),
    # v1.406.0 part 2: five levels (Ask before every action / Ask first /
    # Accept edits / Auto / Don't ask) — the chip's words, pinned equal.
    # v1.352.0 (G24): the chat chip's OWN words for the three levels
    # (dashboard/lib/permissionLevels.ts PERMISSION_LEVELS), so Settings, the
    # composer's chip and an agent's setup name a level the same way — and
    # "Don't ask" typed in chat finds `yolo` (the settings tools match a
    # label as well as a value). Pinned equal: tests/test_approval_words_v13520.py.
    S("device.approval_mode", "Approvals in chat", "permissions", "enum",
      # v1.442.0 (Wave 7 live run): Claude could not find what makes test
      # runs stop asking, so the help says which level does
      # (core/auto_approve: only Auto passes `test_command`; Accept edits
      # passes file edits only). Pinned by test_wave7_approvals_help_v14420.
      "How chat asks before acting, on this device. Ask before commands asks before every "
      "command, a test run included. Accept edits lets file edits in the folder through "
      "without asking, and still asks before commands. Auto also runs the project's own "
      "test commands and other low-risk steps without asking, after its own safety check, "
      "and still asks before anything risky.",
      # v1.420.0 (fix plan C1.8, decision D3): named by what each does, the
      # same words as the chat chip (dashboard/lib/permissionLevels.ts; a pin
      # holds the two equal). Older words: settings/tools._RETIRED_OPTION_WORDS.
      # v1.430.0: "Auto (its own safety check)" is "Auto" again (the menu shows
      # names only; the safety check is in what the level does).
      options=(("always_ask", "Ask before every action"), ("approve_for_me", "Ask before commands"),
               ("accept_edits", "Accept edits"), ("auto", "Auto"), ("yolo", "Don't ask")),
      # v1.406.0 part 2: Auto lets calls through with no card, so turning it
      # on from chat is ask-floor like Don't ask; Accept edits is allow.
      tier="allow", floor_when=("yolo", "auto"), store="device",
      aliases=("approvals", "approval mode", "permission mode",
               # v1.434.0 (Wave 2 group E): "approve tests without asking",
               # "stop asking me before…". Review: never the bare "stop
               # asking" / "without asking" — "stop asking clarifying
               # questions" is about the conversation, and config_set can
               # lower this posture with no card.
               "approve without asking", "stop asking before", "stop asking for permission",
               "stop asking for approval")),
    # v1.456.0 (the owner: "change font sizes across the app in settings"):
    # how big everything looks in the desktop app on this PC. The desktop app
    # applies it as the window's own zoom (desktop/main.js `setTextSize`), so
    # text, icons and spacing grow together and nothing is cut off; Ctrl + =,
    # Ctrl + - and Ctrl + 0 step it and save it here. Options are pinned equal
    # to desktop/main.js TEXT_SIZES and dashboard/lib/textSize.ts.
    S("device.text_size", "Text size", "appearance", "enum",
      "How big text and everything else looks in the desktop app on this PC. "
      "Ctrl + = makes it larger, Ctrl + - smaller and Ctrl + 0 puts it back to normal. "
      "In a browser tab, use the browser's own zoom instead.",
      options=(("90", "Smaller (90%)"), ("100", "Normal (100%)"), ("110", "Large (110%)"),
               ("125", "Larger (125%)"), ("150", "Largest (150%)")),
      tier="allow", store="device",
      aliases=("text size", "font size", "font sizes", "size of the text", "bigger text",
               "larger text", "smaller text", "text bigger", "text larger", "text smaller")),
    S("device.chat_persona", "Chat persona", "appearance", "string",
      "The persona new chats start with on this device.", tier="allow", store="device",
      check=_persona_setting_text),
    S("device.auto_tools", "Auto tools in chat", "permissions", "bool",
      "Let chat arm the tools a message needs.", tier="allow", store="device"),
    S("device.read_aloud", "Read replies aloud", "appearance", "bool",
      "Speak each reply on this device.", tier="allow", store="device",
      # v1.434.0 review: "stop reading your replies out loud".
      aliases=("text to speech", "read out loud")),
)

SECRETS: tuple[SecretDef, ...] = (
    SecretDef("connection.{provider}", "API key for a model provider", "connections",
              "Stored encrypted; used to reach that provider.", vault_key="{provider}_api_key",
              pattern=True, aliases=("api key", "openai key", "anthropic key")),
    SecretDef("channel.{name}", "A notification channel's token", "connections",
              "Telegram bot token, Slack token, Discord webhook URL, email password.",
              vault_key="channel_{name}",
              pattern=True, aliases=("telegram token", "slack token", "discord webhook")),
    SecretDef("voice_transcribe_key", "Voice: speech-to-text key", "models",
              "Key for the speech-to-text endpoint.", vault_key="voice_transcribe_key"),
    SecretDef("calendar_ics_url", "Calendar link", "connections",
              "Your private calendar (.ics) link.", vault_key="calendar_ics_url"),
    SecretDef("app.{name}", "An app's token", "connections",
              "A token for a connected app (Notion, GitHub…).", vault_key="mcp_{name}_token",
              pattern=True, aliases=("connect notion", "connect github")),
    SecretDef("secret.{name}", "A named secret", "connections",
              "Any secret in the vault.", vault_key="{name}", pattern=True),
    # v1.438.0 (chat-first plan Wave 4 group B, settings/records_connections):
    # a model server's key and a Notion memory base's token, under the vault
    # names the Fleet page and the Memory page already use
    # (``endpoint_<id>_key``, ``ltm_<name>_notion``) — so the key a card saves
    # is the key the server or base is read with, at once, with no restart.
    SecretDef("model_server.{name}", "A model server's key", "models",
              "The key of a model server you added (LM Studio, vLLM, a gateway).",
              vault_key="endpoint_{name}_key", pattern=True),
    SecretDef("memory.{name}", "A memory base's token", "memory",
              "The Notion integration token of a memory base you added.",
              vault_key="ltm_{name}_notion", pattern=True),
    # v1.448.0 (Wave A item 4, settings/records_tools): a tool server's key
    # (``tool_server.<pack>__<slot>`` → the vault name the pack door launches
    # with, resolved by ``credentials._resolve_tool_server``) and a web
    # service's bearer token, under the name the Connections page gives it.
    SecretDef("tool_server.{name}", "An extension's key", "connections",
              "A key, token or password an extension you are adding needs.",
              vault_key="mcp.{name}", pattern=True),
    SecretDef("web_service.{name}", "A web service's key", "connections",
              "The bearer token of a web service you saved.",
              vault_key="integration_{name}_token", pattern=True),
)

BY_KEY: dict[str, SettingDef] = {d.key: d for d in SETTINGS}
_PATTERNS: tuple[SettingDef, ...] = tuple(d for d in SETTINGS if d.pattern)
_NAME = re.compile(r"^[A-Za-z0-9_:.\-]{1,80}$")

#: WEB SEARCH AND WEB FETCH (third fix plan, PG5 / decision K5 as settled):
#: these two only READ the web and always run without asking, so work that
#: runs while the user is away can still search (``tools/permissions.
#: READ_ONLY_WEB_TOOLS``: the gate turns an "ask" for them into "allow").
#: Settings used to offer "Ask first" for them, saved it, showed it, and then
#: ran them unasked. Now their choices are Allow or Never run, "Ask first" is
#: refused in these words (the writer, and so chat), and a stored "ask" from
#: an older version is SHOWN as Allow (what it does). Spelled here so this
#: module imports nothing from the tool layer (pinned equal by
#: ``tests/test_third_plan_g17_gate.py``).
WEB_READER_TOOLS: tuple[str, ...] = ("web_search", "web_fetch")
WEB_READERS_ASK_REFUSAL = (
    "Web search and reading a web page always run without asking, so work that "
    "runs while you are away can still search. They cannot be set to ask first: "
    "choose Never run to switch one off."
)
_WEB_READER_PERMISSION = replace(
    BY_KEY["permissions.{tool}"],
    help=(
        "Web search and reading a web page only read the web, and always run "
        "without asking, so work that runs while you are away can still search. "
        "Choose Never run to switch one off."
    ),
    options=(("allow", "Run without asking"), ("deny", "Never run")),
)


def get(key: str) -> SettingDef:
    """The definition for ``key`` — a plain key, or one of a family
    (``permissions.shell`` → the ``permissions.{tool}`` definition).
    ``permissions.web_search`` / ``permissions.web_fetch`` get the family's
    definition with their own two choices (:data:`WEB_READER_TOOLS`)."""
    if key in BY_KEY and not BY_KEY[key].pattern:
        return BY_KEY[key]
    if key in {f"permissions.{t}" for t in WEB_READER_TOOLS}:
        return _WEB_READER_PERMISSION
    for d in _PATTERNS:
        prefix = d.key.split("{", 1)[0]
        if key.startswith(prefix) and _NAME.match(key[len(prefix):]):
            return d
    raise KeyError(f"unknown setting: {key}")


def pattern_arg(d: SettingDef, key: str) -> str:
    """``permissions.shell`` → ``shell`` for a family definition."""
    return key[len(d.key.split("{", 1)[0]):] if d.pattern else ""


def daemon_keys() -> list[str]:
    """Plain config-field keys — the ``PUT /settings`` whitelist (dotted and
    family keys go through the writer's own hooks)."""
    return [
        d.key
        for d in SETTINGS
        if d.store == "config" and d.put and not d.pattern and "." not in d.field_name
    ]


def public_schema() -> dict[str, Any]:
    return {
        "groups": [{"id": g, "label": lbl, "description": desc} for g, lbl, desc in GROUPS],
        "settings": [d.public() for d in SETTINGS],
        "secrets": [s.public() for s in SECRETS],
    }


def _self_check() -> None:
    for d in SETTINGS:
        assert d.group in GROUP_IDS, d.key
        assert d.type in TYPES, d.key
        assert d.tier in TIERS, d.key
        assert d.store in STORES, d.key
        if d.type == "enum":
            assert d.options, d.key
    assert len(BY_KEY) == len(SETTINGS), "duplicate setting key"


_self_check()
