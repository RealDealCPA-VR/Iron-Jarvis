"""Comm routes: vault/secrets, integrations, channels, webhooks.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio as _asyncio
import json
import math
import re
import time as _time_mod

from fastapi import FastAPI, HTTPException, Request
from typing import Any

from ..schemas import (
    ChannelCreate,
    ChatBody,
    CommThreadSendBody,
)
# Referenced as a module-global at call time so tests can monkeypatch
# ``iron_jarvis.daemon.routes.comm.run_chat_turn`` (same idiom as chat.py);
# production normally rides d.inbound_poller.chat_turn (the injected seam).
from ...core.db import session_scope
from ..chat_turn import run_chat_turn
from . import comm_email_notify as _comm_email_notify
from . import comm_integrations as _comm_integrations
from .comm_integrations import (  # noqa: F401 - re-exported for callers & tests
    KEPT_INTEGRATION_KEYS,
    PLAIN_BOX_HOLDS_KEY,
    _plain_box_holds_a_key,
    merged_integration_config,
    shown_integration_config,
)


#: C10-B5: Hard body and rate limits for auth-exempt ``POST /comm/slack/events/{name}``.
SLACK_EVENTS_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MB
SLACK_EVENTS_RATE_WINDOW_S = 60.0
SLACK_EVENTS_RATE_LIMIT_PER_IP = 120
SLACK_EVENTS_RATE_LIMIT_GLOBAL = 600


def _channel_config_problem(ctype: str, config: dict) -> str | None:
    """A human, actionable message when a channel has no working delivery method
    yet, or ``None`` when it is good to go. Catches a misconfigured channel at
    ADD time (with a tip) instead of silently saving one that only fails later at
    test time. ``config`` is the post-processing dict (secret fields already
    resolved to ``<key>_secret``)."""
    if ctype == "slack":
        raw_hook = config.get("webhook_url")
        if raw_hook:
            from ...comm.base import validate_channel_webhook_url

            hook_err = validate_channel_webhook_url("slack", str(raw_hook), resolve_dns=False)
            if hook_err:
                return hook_err
        if (
            config.get("webhook_url_secret")
            or raw_hook
            or (config.get("token_secret") and config.get("channel"))
        ):
            return None
        return (
            "Slack has no way to deliver messages yet. Add ONE of these: an "
            "Incoming Webhook URL (simplest — Slack app → Incoming Webhooks → Add "
            "New Webhook), OR a Bot token plus a channel (e.g. #general). Tip: use "
            "the one-paste app manifest above to create the app in seconds."
        )
    if ctype == "discord":
        raw_hook = config.get("webhook_url")
        if raw_hook:
            from ...comm.base import validate_channel_webhook_url

            hook_err = validate_channel_webhook_url("discord", str(raw_hook), resolve_dns=False)
            if hook_err:
                return hook_err
        if config.get("webhook_url_secret") or raw_hook:
            return None
        return (
            "Discord needs an Incoming Webhook URL — in Discord: the channel → "
            "Edit Channel → Integrations → Webhooks → New Webhook, then Copy URL."
        )
    if ctype == "telegram":
        if config.get("token_secret") and config.get("chat_id"):
            return None
        return (
            "Telegram needs a Bot token (from @BotFather) and your Chat ID "
            "(message @userinfobot to find it)."
        )
    if ctype == "email":
        if not (config.get("host") and config.get("from_addr") and config.get("to_addr")):
            return "Email needs at least an SMTP host, a From address, and a Send-to address."
        # C16-B3 (P0): Validate SMTP and IMAP hosts & ports against SSRF, cloud
        # IMDS, loopback/daemon ports, private ranges, and invalid port numbers.
        from ...comm.channels import validate_mail_host_port

        raw_port = config.get("port")
        raw_port = 587 if raw_port in (None, "") else raw_port
        try:
            validate_mail_host_port(config.get("host"), raw_port, resolve_dns=False)
        except ValueError as exc:
            return f"Email SMTP settings are not valid: {exc}."
        imap_host = str(config.get("imap_host") or "").strip()
        raw_iport = config.get("imap_port")
        if imap_host or raw_iport not in (None, ""):
            try:
                validate_mail_host_port(
                    imap_host or config.get("host"),
                    993 if raw_iport in (None, "") else raw_iport,
                    resolve_dns=False,
                )
            except ValueError as exc:
                return f"Email IMAP settings are not valid: {exc}."
        # Two-way (inbound) email READS a mailbox over IMAP, which SMTP settings
        # alone can't do — require an IMAP host + a mailbox password, fail-closed
        # like the other per-type checks. Outbound-only email is unaffected.
        if config.get("inbound_enabled") and not (
            config.get("imap_host") and config.get("password_secret")
        ):
            return (
                "Email two-way (inbound) needs an IMAP host and a mailbox "
                "password. Add an IMAP host (e.g. imap.gmail.com) and a password "
                "so Iron Jarvis can read the inbox, or turn two-way off."
            )
        return None
    return None


def two_way_note(ctype: str, config: dict) -> str | None:
    """v1.427.6: why a destination with two-way ON still cannot hear the user,
    in one sentence — ``None`` when two-way is off or can work. The save keeps
    such a destination (its outbound alerts still work); the Notifications row
    and the save's answer say this sentence instead of "added ✓" alone. The
    user's own report: a Slack destination that sent alerts fine and never
    heard a reply — its allowlist was empty, so the Socket Mode pump never
    even dialled (``SlackSocketMode.candidates``)."""
    if not config.get("inbound_enabled") or ctype not in ("slack", "telegram", "email"):
        return None
    if ctype == "email":
        # v1.446.0: the page now has the email two-way boxes; an empty list
        # lets nobody in (EmailChannel.is_authorized fails closed).
        if not config.get("allowed_senders"):
            return (
                "Listening for incoming mail is on, but no one is on the allowed senders "
                "list, so Jarvis won't act on any mail. Add the email addresses that may "
                "write to Jarvis."
            )
        return None
    if not config.get("allowed_senders"):
        if ctype == "slack":
            return (
                "Two-way is on, but no one is on the allowlist, so Jarvis isn't "
                "listening. Add your Slack member ID: in Slack, click your profile "
                "picture → Profile → ⋯ → Copy member ID."
            )
        return (
            "Two-way is on, but no one is on the allowed senders list, so Jarvis "
            "isn't listening. Add your Telegram user ID (message @userinfobot to find it)."
        )
    if ctype == "slack":
        if not config.get("app_token_secret") and not config.get("signing_secret_secret"):
            return (
                "Two-way is on, but Jarvis has no way to hear Slack: add the App-level "
                "token (xapp-…, from Basic Information → App-Level Tokens, with the "
                "connections:write scope)."
            )
        if not config.get("token_secret"):
            return (
                "Two-way is on, but Jarvis can't answer you in Slack: add the Bot "
                "token (xoxb-…, from OAuth & Permissions)."
            )
    return None


#: v1.444.0: the words for a two-way Slack destination that is connected and
#: has heard nothing yet. Slack only sends what the app subscribes to, and an
#: app made from the older manifest got direct messages only.
NOTHING_HEARD_WORDS = (
    "Connected to Slack, but Slack hasn't sent Jarvis any message yet. If you "
    "wrote to Jarvis and got no answer, your Slack app needs the newer setup: "
    "open it at api.slack.com/apps → App Manifest, paste the manifest from "
    "Add a destination → Slack, Save, then reinstall the app when Slack asks."
)
#: ...and once it has heard: where Jarvis answers.
LISTENING_WORDS = (
    "Listening. Jarvis answers your direct messages, your messages in {channel} "
    "(in a thread; anyone in that channel can read it), and an @mention "
    "anywhere else privately, in your direct messages."
)
LISTENING_DM_ONLY_WORDS = (
    "Listening. Jarvis answers your direct messages (Apps → Iron Jarvis in Slack)."
)
#: 10-a: said after the listening words when Slack told the pump (auth.test)
#: that the bot token has no files:read: a file sent in Slack cannot be taken.
FILES_SCOPE_WORDS = (
    "Files you send in Slack can't reach Jarvis yet: the Slack app is missing "
    "the files:read permission. Update it from the manifest (api.slack.com/apps "
    "→ App Manifest, paste the manifest from Add a destination → Slack, Save, "
    "then reinstall the app)."
)


def listening_status(name: str, ctype: str, config: dict) -> dict[str, Any] | None:
    """v1.444.0: what a two-way Slack destination's pump has HEARD, for the
    Notifications row. ``None`` for anything else or when two-way is off; the
    times are what the pump recorded in this daemon (in memory, so a restart
    starts fresh). ``tone`` is ``warn`` when Jarvis cannot hear the user in
    the channel or Slack has sent nothing since it connected."""
    if ctype != "slack" or not config.get("inbound_enabled"):
        return None
    try:
        from ...comm.slack_socket import LISTENING
    except Exception:  # noqa: BLE001 — a row never fails over its status line
        return None
    st = dict(LISTENING.get(name) or {})
    connected = st.get("connected_at")
    note = str(st.get("channel_note") or "")
    channel = str(config.get("channel") or "").strip()
    if channel and not channel.startswith("#") and not channel[:1].isupper():
        channel = f"#{channel}"
    if not connected:
        words, tone = "", "quiet"
    elif note:
        words, tone = note, "warn"
    elif not st.get("last_event_at"):
        words, tone = NOTHING_HEARD_WORDS, "warn"
    elif st.get("own_channel") and channel:
        words, tone = LISTENING_WORDS.format(channel=channel), "quiet"
    else:
        words, tone = LISTENING_DM_ONLY_WORDS, "quiet"
    scopes = st.get("scopes")
    if connected and tone == "quiet" and isinstance(scopes, str) and (
        "files:read" not in {s.strip() for s in scopes.split(",")}
    ):
        # 10-a: an app made from the older manifest cannot hand Jarvis a file.
        words, tone = f"{words} {FILES_SCOPE_WORDS}", "warn"
    return {
        "connected_at": connected,
        "last_event_at": st.get("last_event_at"),
        "last_message_at": st.get("last_message_at"),
        "channel_found": bool(st.get("own_channel")) if connected else None,
        "words": words,
        "tone": tone,
    }


#: v1.446.0 (ease-of-use review item 13): the flag the Notifications page's
#: Add puts in ``config`` so a name already in use is refused, not replaced.
#: Edit and older callers send no flag and keep the replace-on-same-name rule.
NEW_FLAG = "new_destination"
NAME_RULE_REFUSAL = (
    "That name won't work. Use letters, numbers, - and _, starting with a letter "
    "(up to 40 characters), for example team-alerts."
)
NAME_IN_USE = "You already have “{name}”. Pick another name, or press Edit on it."
NAME_BUILT_IN = "“{name}” is the name of a built-in destination. Pick another name."
#: Stored keys an edit never carries over by itself: the type is the body's,
#: events have their own keep rule, and the last test result belonged to the
#: settings before the edit.
_NOT_CARRIED = frozenset({"type", "events", "last_test_ok", "last_test_at"})
#: The same server-name rule chat's channel_connect uses (settings/records.py).
_MAIL_SERVER_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
IMAP_HOST_RULE = (
    "The reading mail server must be a server name such as imap.gmail.com: letters, "
    "digits, dots and dashes only, with the port in its own box. A password never goes in it."
)
IMAP_PORT_RULE = "The reading port must be a number, such as 993."


def _is_true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


#: Plain fields whose stored VALUE the edit form is never handed back: a
#: webhook URL is itself a credential, and the allowlist's ids stay in the
#: daemon (only their count leaves it, as since v1.136.0). The form still
#: learns they are SAVED, so a blank box keeps them.
HIDDEN_VALUES = frozenset({"webhook_url", "allowed_senders"})


def saved_fields(fields: list[dict], spec: dict) -> tuple[list[str], dict[str, str]]:
    """``(saved, values)`` for one stored destination: the field keys that hold
    something (secrets by their vault reference — never the secret), and the
    plain values the edit form may show (everything but :data:`HIDDEN_VALUES`,
    the two switches and lists)."""
    saved: list[str] = []
    values: dict[str, str] = {}
    for f in fields:
        key = str(f.get("key") or "")
        if not key:
            continue
        if f.get("secret"):
            if spec.get(f"{key}_secret") or (key in HIDDEN_VALUES and spec.get(key)):
                saved.append(key)
            continue
        val = spec.get(key)
        if val is None or val == "" or val == []:
            continue
        saved.append(key)
        if key not in HIDDEN_VALUES and not isinstance(val, (bool, list, dict)):
            values[key] = str(val)
    return saved, values


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    _comm_integrations.register_secrets_and_integrations(app, d)

    @app.get("/comm/channels")
    def comm_channels() -> dict[str, Any]:
        # Cross-reference the live channels with their configured type so the UI
        # can label + delete them (built-in mock/console have no config row).
        configured = (d.platform.config.comm or {}).get("channels") or {}
        out = []
        for name in d.platform.notifier.channels():
            spec = configured.get(name) or {}
            # Built-ins have no config row; their TYPE identity lives on the
            # live channel instance (this-pc -> "desktop"), not in config.
            live = d.platform.notifier.get(name)
            # v1.136.0 — two-way/chat badging, read from the LIVE channel so
            # the verdict is the one the poller actually uses. Only the COUNT
            # of allowlisted senders leaves the daemon, never the ids.
            try:
                inbound_on = bool(live is not None and live.inbound_enabled())
                chat_on = bool(live is not None and live.chat_enabled())
                allowed_count = len(live.allowed_senders()) if live is not None else 0
            except Exception:  # noqa: BLE001 — a config quirk never breaks the list
                inbound_on, chat_on, allowed_count = False, False, 0
            poller = getattr(d, "inbound_poller", None)
            poll_err = (getattr(poller, "poll_errors", None) or {}).get(name) or {}
            # v1.427.6: what the edit form keeps when a box is left blank.
            stype = str(spec.get("type") or "")
            saved, values = saved_fields(d._CHANNEL_TYPE_FIELDS.get(stype, []), spec)
            out.append(
                {
                    "name": name,
                    "type": spec.get("type") or getattr(live, "name", None) or name,
                    # v1.118.0 — the row's honesty surface: built-ins need no
                    # config; configured rows carry their LAST REAL test result
                    # so "green" provably means "worked", not "saved".
                    "builtin": name not in configured,
                    "last_test_ok": spec.get("last_test_ok"),
                    "last_test_at": spec.get("last_test_at"),
                    "events": spec.get("events") or [],
                    "inbound_enabled": inbound_on,
                    "chat_enabled": chat_on,
                    "allowed_senders_count": allowed_count,
                    # v1.231.0 (audit AE8): the LAST failed poll of this
                    # channel (a revoked bot token, a refused IMAP login),
                    # cleared by the next poll that comes back — so a dead
                    # phone reads "failing" here, not "working, tested
                    # three days ago".
                    "last_poll_error": poll_err.get("detail"),
                    "last_poll_error_at": poll_err.get("at"),
                    # Bounded diagnostic when an allowlisted email sender failed
                    # DKIM/DMARC/SPF verification on inbound poll.
                    "last_unverified_at": getattr(live, "last_unverified_at", None),
                    "unverified_note": getattr(live, "unverified_note", None),
                    # v1.427.6: field keys that hold something (names only),
                    # the plain values the edit form may show, and why
                    # two-way cannot hear the user yet ("" = it can, or off).
                    "saved_fields": saved,
                    "values": values,
                    "two_way_note": two_way_note(stype, spec) if spec else None,
                    # v1.444.0: what a two-way Slack pump has heard (None else).
                    "listening": listening_status(name, stype, spec) if spec else None,
                }
            )
        # Remote (the composer's switch beside the model): whether asks for
        # the user's OK go to these destinations (``config.remote_asks``).
        return {
            "channels": out,
            "remote_asks": bool(getattr(d.platform.config, "remote_asks", False)),
        }

    @app.get("/comm/channel-types")
    def comm_channel_types() -> dict[str, Any]:
        return {
            "types": [
                {
                    "type": t,
                    "fields": fields,
                    "manifest": d._CHANNEL_MANIFESTS.get(t),
                    "manifest_help": (
                        "Create the Slack app in one paste: api.slack.com/apps → "
                        "Create New App → From an app manifest → paste this JSON, "
                        "then install it to your workspace. Copy the Bot token "
                        "(OAuth & Permissions, xoxb-…) and pick a channel for "
                        "alerts. To message Jarvis back: make an App-level token "
                        "with the connections:write scope (Basic Information → "
                        "App-Level Tokens, xapp-…), turn on two-way, and add your "
                        "Slack member ID to the allowlist — no public address "
                        "needed. Jarvis then answers your direct messages, your "
                        "messages in the alerts channel (in a thread), and an "
                        "@mention anywhere else privately. An app made from an "
                        "older manifest only sends direct messages: open it → App "
                        "Manifest, paste this JSON, Save, and reinstall it when "
                        "Slack asks (that also turns on App Home → Messages Tab, "
                        "so you can write to Jarvis directly)."
                        if t == "slack"
                        else None
                    ),
                }
                for t, fields in d._CHANNEL_TYPE_FIELDS.items()
            ]
        }

    def _rearm_slack_socket() -> None:
        """v1.292.0 (platform-04): a Slack channel added, re-tokened or removed
        here re-arms the Socket Mode pump NOW instead of at the next restart.
        This sync route runs in a threadpool, so hop onto the daemon loop (the
        calendar trigger's pattern). Guarded — the lifespan wires it — and a
        re-arm hiccup never fails the write (the config is already persisted)."""
        rearm = getattr(d, "_live_rearm", {}) or {}
        loop = rearm.get("loop")
        fn = rearm.get("slack")
        if loop is not None and fn is not None:
            try:
                loop.call_soon_threadsafe(fn)
            except Exception:  # noqa: BLE001 — a re-arm hiccup must not fail the write
                pass

    @app.post("/comm/channels")
    def add_comm_channel(body: ChannelCreate) -> dict[str, Any]:
        """Add a comm channel (Slack/Discord/Telegram/email).

        Secret fields go to the ENCRYPTED vault (referenced by ``<field>_secret``
        in the channel config); non-secret fields live in config.comm. The
        channel is added LIVE (so a Send-test works at once) and persisted so it
        survives restart.
        """
        from ...comm import CHANNEL_TYPES, httpx_get, httpx_get_bytes, httpx_post, httpx_post_file

        ctype = (body.type or "").strip().lower()
        if ctype not in d._CHANNEL_TYPE_FIELDS or ctype not in CHANNEL_TYPES:
            raise HTTPException(status_code=400, detail=f"unknown channel type '{ctype}'")
        import re as _re

        name = (body.name or "").strip()
        if not _re.match(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$", name):
            raise HTTPException(status_code=400, detail=NAME_RULE_REFUSAL)
        body_cfg: dict[str, Any] = dict(body.config or {})
        # v1.446.0 (ease-of-use review item 13): the page's Add says it is
        # making a NEW destination, so a name already in use is refused in
        # words instead of quietly replacing that destination. Edit (and any
        # older caller with no flag) re-submits through here as before. The
        # flag is never stored.
        is_new = _is_true(body_cfg.pop(NEW_FLAG, None))

        # BLANK KEEPS (v1.427.6, the user's report: "when i go back in to
        # edit, i need to re-enter the tokens because they are cleared"). Edit
        # re-submits here, and the form never holds a saved secret, so a blank
        # box used to DROP the saved token, the allowlist and every other
        # field the form could not show. Now, for an existing destination of
        # the SAME type, a blank field keeps what is stored; a key named in
        # ``clear`` is removed; a typed value replaces. (The v1.164.0
        # remote-agent rule: replace / keep / clear are three intents.)
        configured_now = (d.platform.config.comm or {}).get("channels") or {}
        if is_new:
            if name in configured_now:
                raise HTTPException(status_code=409, detail=NAME_IN_USE.format(name=name))
            if name in set(d.platform.notifier.channels()):
                raise HTTPException(status_code=409, detail=NAME_BUILT_IN.format(name=name))
        prior = configured_now.get(name)
        if is_new or not isinstance(prior, dict) or prior.get("type") != ctype:
            prior = None  # a new destination, or another type: nothing carries
        raw_clear = body_cfg.get("clear")
        clear = {str(k) for k in raw_clear} if isinstance(raw_clear, list) else set()
        # Secrets are written only once the whole save is valid: a refused
        # edit must never swap the token a working destination is using.
        pending_secrets: dict[str, str] = {}
        drop_secrets: list[str] = []

        config: dict[str, Any] = {"type": ctype}
        for field in d._CHANNEL_TYPE_FIELDS[ctype]:
            key = field["key"]
            value = body_cfg.get(key)
            if value in (None, ""):
                if prior is None:
                    continue
                if key in clear:
                    old_ref = prior.get(f"{key}_secret")
                    if field.get("secret") and isinstance(old_ref, str) and old_ref:
                        drop_secrets.append(old_ref)
                    continue
                if field.get("secret"):
                    old_ref = prior.get(f"{key}_secret")
                    if isinstance(old_ref, str) and old_ref:
                        config[f"{key}_secret"] = old_ref
                    elif key in HIDDEN_VALUES and prior.get(key):
                        # Transparently migrate a legacy plaintext webhook URL into the encrypted vault on save.
                        secret_name = f"channel_{name}_{key}"
                        pending_secrets[secret_name] = str(prior[key])
                        config[f"{key}_secret"] = secret_name
                elif key in prior and prior[key] not in (None, ""):
                    config[key] = prior[key]
                continue
            if field.get("secret"):
                secret_name = f"channel_{name}_{key}"
                pending_secrets[secret_name] = str(value)
                config[f"{key}_secret"] = secret_name
                old_ref = (prior or {}).get(f"{key}_secret")
                if isinstance(old_ref, str) and old_ref and old_ref != secret_name:
                    drop_secrets.append(old_ref)
            elif key == "allowed_senders":
                # C15-B10: accept either a JSON list/tuple or a comma-separated string.
                if isinstance(value, (list, tuple)):
                    config[key] = [
                        str(s).strip()
                        for s in value
                        if isinstance(s, (str, int))
                        and not isinstance(s, bool)
                        and str(s).strip()
                    ]
                else:
                    config[key] = [s.strip() for s in str(value).split(",") if s.strip()]
            elif key in ("inbound_enabled", "chat_enabled", "use_tls", "use_ssl"):
                config[key] = _is_true(value)
            else:
                config[key] = value

        # AN EDIT ONLY CHANGES WHAT YOU CHANGED (v1.446.0, ease-of-use review
        # item 13): a destination chat made two-way keeps settings the form
        # has no box for (an email destination's reading server and port,
        # its mailbox, a chat switch). Every stored key the form did not send
        # is carried over, unless the user cleared it. The last test result
        # is not carried: the settings changed, so the old verdict is not
        # this destination's any more (the page tests it right after).
        if prior is not None:
            field_keys = {f["key"] for f in d._CHANNEL_TYPE_FIELDS[ctype]}
            owned = field_keys | {
                f"{f['key']}_secret" for f in d._CHANNEL_TYPE_FIELDS[ctype] if f.get("secret")
            }
            for key, val in prior.items():
                if key in config or key in owned or key in clear or key in _NOT_CARRIED:
                    continue
                config[key] = val
            # Listening turned off by the user's own box ends a chat switch
            # the form has no box for (chat implies listening, below, would
            # otherwise turn listening straight back on).
            if (
                "chat_enabled" not in field_keys
                and str(body_cfg.get("inbound_enabled") or "").strip().lower()
                in ("0", "false", "no", "off")
            ):
                config["chat_enabled"] = False

        # C15-B10: normalize carried-over or explicit use_tls/use_ssl strings to real bools
        # (including when passed in body_cfg for email channels even if absent from _CHANNEL_TYPE_FIELDS).
        for bkey in ("use_tls", "use_ssl"):
            if ctype == "email" and bkey in body_cfg and body_cfg[bkey] not in (None, ""):
                config[bkey] = _is_true(body_cfg[bkey])
            elif bkey in config:
                config[bkey] = _is_true(config[bkey])

        # A reading mail server is a server NAME, never a "user:password@"
        # (it is stored in plain settings). Refused without echoing it.
        imap = str(config.get("imap_host") or "").strip()
        if ctype == "email" and imap and not _MAIL_SERVER_RX.fullmatch(imap):
            raise HTTPException(status_code=400, detail=IMAP_HOST_RULE)
        iport = config.get("imap_port")
        if ctype == "email" and iport not in (None, ""):
            try:
                if isinstance(iport, bool):
                    raise ValueError
                parsed_iport = int(str(iport).strip())
                if not (1 <= parsed_iport <= 65535):
                    raise ValueError
            except ValueError:
                raise HTTPException(status_code=400, detail=IMAP_PORT_RULE) from None

        # CHAT IMPLIES LISTENING: normalize at save time so stored config and
        # the effective verdict can never disagree. Without this, chat=true +
        # two-way=false would be stored as-is, GET /comm/channels (which reads
        # the EFFECTIVE state off the live channel) would report chat OFF, and
        # the edit form — seeded from GET — would silently persist chat=false
        # on the next save (the v1.127 "control that reads as a setting must
        # BE the setting" bug class).
        if config.get("chat_enabled") is True:
            config["inbound_enabled"] = True

        # C11-B5: validate any supplied or migrated Slack/Discord webhook URL
        # BEFORE writing to the vault or config.
        if ctype in ("slack", "discord"):
            hook_ref = config.get("webhook_url_secret")
            raw_hook_val = pending_secrets.get(hook_ref) if isinstance(hook_ref, str) else None
            if raw_hook_val is None and config.get("webhook_url"):
                raw_hook_val = str(config["webhook_url"])
            if raw_hook_val is not None:
                from ...comm.base import validate_channel_webhook_url

                hook_err = validate_channel_webhook_url(ctype, raw_hook_val, resolve_dns=False)
                if hook_err:
                    raise HTTPException(status_code=400, detail=hook_err)

        # Reject a channel with no working delivery method up front, with a tip —
        # far better than silently saving one that only fails at test time. (Edit
        # re-submits here, so this also guards a fix that is still incomplete.)
        problem = _channel_config_problem(ctype, config)
        if problem:
            raise HTTPException(status_code=400, detail=problem)

        # Per-destination event routing (v1.118.0): an optional list of event
        # types this destination receives; absent/empty = everything (the old
        # behaviour). Validated against the alert set so a typo can't silently
        # subscribe a destination to nothing.
        # v1.446.0: an EDIT that sends no `events` keeps the saved choice (it
        # used to reset a narrowed list to everything, approval asks the
        # user had turned off included). An explicit empty list still means
        # everything; a new destination with none gets everything.
        if "events" not in body_cfg:
            if prior is not None and isinstance(prior.get("events"), list) and prior["events"]:
                config["events"] = list(prior["events"])
        raw_events = body_cfg.get("events")
        if raw_events:
            from ...comm.notifier import DEFAULT_ALERT_EVENTS

            allowed_events = DEFAULT_ALERT_EVENTS | {"walkaway"}
            wanted = [str(e).strip() for e in raw_events if str(e).strip()]
            unknown = [e for e in wanted if e not in allowed_events]
            if unknown:
                raise HTTPException(
                    status_code=400,
                    detail=f"unknown alert event(s): {', '.join(unknown)} — "
                           f"valid: {', '.join(sorted(allowed_events))}",
                )
            config["events"] = wanted

        for secret_name, secret_value in pending_secrets.items():
            d.platform.secrets.set(secret_name, secret_value, kind="token")

        # Persist to config.comm.channels (survives restart) + atomic write.
        comm = dict(d.platform.config.comm or {})
        channels = dict(comm.get("channels") or {})
        channels[name] = config
        comm["channels"] = channels
        d.platform.config.comm = comm
        d._persist_config(["comm"])

        # Add it LIVE so a test message works immediately (no restart needed).
        channel = CHANNEL_TYPES[ctype](
            config,
            http_post=httpx_post,
            http_get=httpx_get,
            secret_resolver=d.platform.secrets.get,
            http_get_bytes=httpx_get_bytes,  # 10-a: files from the phone
            http_post_file=httpx_post_file,  # 10-b: files back to the phone
        )
        d.platform.notifier.add_channel(name, channel)
        # A secret the user removed (or replaced under another name) leaves
        # the vault once nothing refers to it any more.
        for old_ref in drop_secrets:
            if old_ref in pending_secrets:
                continue
            try:
                d.platform.secrets.delete(old_ref)
            except Exception:  # noqa: BLE001 — a leftover vault row is not a failed save
                pass
        # Two-way Slack (Socket Mode) dials out from a background pump that
        # used to be armed only at boot — connect (or re-token) it now.
        if ctype == "slack":
            _rearm_slack_socket()
        return {
            "name": name,
            "type": ctype,
            "added": True,
            # v1.427.6: why two-way still cannot hear the user ("" when it can).
            "two_way_note": two_way_note(ctype, config) or "",
        }

    @app.delete("/comm/channels/{name}")
    def delete_comm_channel(name: str) -> dict[str, Any]:
        # v1.435.0 (Wave 3 group H): THE removal, shared with the chat's
        # channel_remove (settings/records_apps.remove_destination): the live
        # destination, its persisted settings, every vault row they name, and
        # a two-way Slack listener (re-armed off the settings change).
        from ...settings.records_apps import remove_destination

        removed, cfg = remove_destination(d.platform, name)
        return {"name": name, "removed": removed or cfg is not None}

    @app.post("/comm/threads/{thread_id}/send")
    async def comm_thread_send(thread_id: str, body: CommThreadSendBody) -> dict[str, Any]:
        """Desktop reply fan-out (v1.136.0): the dashboard composer for a
        DAEMON-owned comm thread posts here instead of autosaving via PUT.

        Runs EXACTLY the inbound free-form pipeline (append user → history →
        chat turn → append reply) and ALSO sends the reply out the thread's
        bound destination, chunked to its size cap — a desktop reply in a
        phone conversation lands on the phone too. ``escalate: true`` acks
        immediately and runs the supervised session in the BACKGROUND (the
        HTTP request never blocks on an agent); the summary arrives on the
        thread via chat.thread_updated. Response: the chat-turn dict +
        ``{"sent": bool}``.
        """
        from ...comm.inbound import ESCALATE_ACK, RATE_LIMIT_REPLY
        from ...core.models import ChatThreadRecord

        store = d.comm_thread_store
        poller = d.inbound_poller
        text = (body.text or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="text is required")
        def _load_thread_and_binding():
            with session_scope(d.platform.engine) as db:
                row = db.get(ChatThreadRecord, thread_id)
                # Migrated rows read owner as NULL — that's "user" (coalesced).
                own = (row.owner or "user") if row is not None else ""
                proj_id = str(getattr(row, "project_id", "") or "") if row is not None else ""
            bind = store.thread_channel(thread_id) if row is not None and own == "daemon" else None
            return row is not None, own, proj_id, bind

        # DC-P0-6: keep SQLite reads/writes and secret lookups off the event loop.
        found_rec, owner, rec_project_id, binding = await _asyncio.to_thread(_load_thread_and_binding)
        if not found_rec:
            raise HTTPException(status_code=404, detail="no such chat thread")
        if owner != "daemon":
            raise HTTPException(
                status_code=409,
                detail="this thread is not managed by a messaging destination — "
                "save it from the chat page like any other thread",
            )
        if binding is None:
            raise HTTPException(
                status_code=409,
                detail="This conversation is no longer linked to a destination.",
            )
        channel_name, sender_id = binding
        ch = d.platform.notifier.get(channel_name)
        if ch is None:
            raise HTTPException(
                status_code=409,
                detail=f"the destination '{channel_name}' no longer exists — "
                "this conversation has nowhere to deliver",
            )
        if not await _asyncio.to_thread(ch.has_credentials):
            raise HTTPException(
                status_code=409,
                detail=f"the destination '{channel_name}' has no working "
                "credentials — fix it on the Channels page first",
            )
        # SHARED per-identity flood guard (same counter the poller uses).
        if not poller.rate_ok(channel_name, sender_id):
            raise HTTPException(status_code=429, detail=RATE_LIMIT_REPLY)

        def _append_and_history():
            store.append(thread_id, "user", text)
            return store.history_body(thread_id) or [{"role": "user", "content": text}]

        try:
            # v1.506.0 (north-star 6.8): the whole stored thread; the chat turn's
            # planner fits it to the model's window (never a fixed slice here).
            history = await _asyncio.to_thread(_append_and_history)
        except ValueError:
            # Vanished between the read above and the append (dashboard
            # delete racing this request) — honest 404, nothing half-done.
            raise HTTPException(status_code=404, detail="no such chat thread")
        # The injected seam when wired (production: run_chat_turn; tests may
        # swap either the poller's callable or this module's global).
        turn = poller.chat_turn or run_chat_turn
        personas = poller.personas or d._PERSONAS

        async def _append_reply(content: str) -> None:
            try:
                await _asyncio.to_thread(store.append, thread_id, "assistant", content)
            except Exception:  # noqa: BLE001 — the reply must still deliver
                pass

        from ...comm.inbound import _failure_words_for_phone
        from ...providers.failure_words import phone_surface

        # v1.515.0 (second review L1, L2): the same body the phone door builds
        # (``comm/inbound._handle_chat``): the chat's project, so a reply typed
        # here is grounded in it exactly as one sent from the phone, and the
        # chat's id, so the turn bills, runs and keeps its notes as this chat.
        # Trust is NOT lowered here: ``docs/rules/tools.md`` keeps this door
        # full trust on purpose (the owner typed the message).
        desk_body = ChatBody(
            messages=history,
            auto_tools=True,
            project_id=rec_project_id,
            thread_id=thread_id,
        )
        # NEXT LEAPS 14-d: the ONE folder on record this message names, for
        # the turn's work record only, exactly as the phone door reads it
        # (``comm/inbound.InboundPoller._named_folder``). This door gives the
        # turn no working folder, so the chat's own folder is none here.
        from ...workmap import phone_folder

        named_folder = await poller._named_folder(
            text, project_id=desk_body.project_id, own_folder="",
        )
        try:
            # v1.378.0 review: the reply goes to the PHONE — worded for it.
            with phone_surface(), phone_folder.scope(named_folder):
                result = await turn(d.platform, personas, desk_body)
        except HTTPException as exc:
            # Mirror the inbound pipeline: the honest error IS the reply —
            # appended to the thread, delivered to the phone, rendered by the
            # dashboard like a normal turn (not surfaced as a raw 4xx/5xx).
            # v1.378.0 review: the chat's plain sentence (`words`) like the
            # inbound pipeline, never the vendor's raw `detail` on a phone.
            # v1.510.0 (second review, L4): a turn that failed after its steps
            # ran says what it kept (the sentence rides the words above) and
            # names the steps here, never an empty list after one ran.
            reply = f"I hit a problem: {_failure_words_for_phone(exc)}"
            await _append_reply(reply)
            sent = await poller.send_chunked(ch, reply, chat_id=sender_id)
            _ran = (getattr(exc, "words", None) or {}).get("tools_used")
            return {
                "reply": reply,
                "provider": "",
                "model": "",
                "tools_used": [str(t) for t in _ran] if isinstance(_ran, list) else [],
                "escalate": False,
                "error": str(exc.detail),
                "sent": sent,
            }

        # EMERGENCY STOP (v1.351.0, G13): the hand-off below starts an agent
        # stamped ``comm:<channel>`` (it may ask back through the phone), which
        # the switch refuses. Say so as the reply — same words the phone door
        # sends — before any "On it" ack, never a 500 after it.
        _stop_why = (
            poller._emergency_stop_reason(channel_name) if result.get("escalate") else ""
        )
        if _stop_why:
            await _append_reply(_stop_why)
            sent = await poller.send_chunked(ch, _stop_why, chat_id=sender_id)
            return {**result, "escalate": False, "reply": _stop_why, "sent": sent}

        if result.get("escalate"):
            await _append_reply(ESCALATE_ACK)
            sent = await poller.send_chunked(ch, ESCALATE_ACK, chat_id=sender_id)
            task = poller.recap_task(history, text)
            # v1.139.0 informed delegation — MIRRORS comm/inbound.py's escalate
            # path: a turn that NAMED who should take it (``escalate_agent``,
            # re-validated through the roster by ``_escalate_plan``) overrides
            # the hard-coded supervisor default; builtin + dynamic targets are
            # honored (a dynamic record's pinned provider/model included),
            # remote targets keep the supervisor default for the same rationale
            # (a remote ask returns bare text, not a supervised session), and
            # None keeps the default byte-for-byte.
            agent_type, dyn_def, esc_provider, esc_model = poller._escalate_plan(result)
            _spawn_kwargs: dict[str, Any] = {}
            if esc_provider:
                _spawn_kwargs["provider"] = esc_provider
            if esc_model:
                _spawn_kwargs["model"] = esc_model
            # v1.231.0 (audit N3/AE17): the escalated session carries the
            # thread's project tag exactly as ``comm/inbound.py`` does — this
            # door used to drop it, so the run lost the project's folder,
            # brief and knowledge — and is stamped ``comm:<channel>`` so the
            # runtime may pause it on an ask-tier tool (bell + phone).
            # C9-B6: preserve the phone chat's Local-only setting fail-closed
            # on both create_session and run_session.
            from contextlib import nullcontext as _nullcontext

            from ...providers import egress as _egress_comm

            _esc_local_only = False
            _comm_engine = getattr(d, "engine", None) or getattr(d.platform, "engine", None)
            if thread_id and _comm_engine is not None:
                try:
                    _esc_local_only = bool(
                        await _asyncio.to_thread(
                            _egress_comm.thread_local_only_or_unread,
                            _comm_engine,
                            thread_id,
                        )
                    )
                except Exception:  # noqa: BLE001 — fail closed
                    _esc_local_only = True
            if _esc_local_only:
                _spawn_kwargs["options"] = {
                    **dict(_spawn_kwargs.get("options") or {}),
                    "local_only": True,
                }
            with _egress_comm.local_only_scope(True) if _esc_local_only else _nullcontext():
                session = await d.orchestrator.create_session(
                    task,
                    agent_type,
                    project_id=rec_project_id or None,
                    origin=f"comm:{channel_name}",
                    **_spawn_kwargs,
                )

            async def _finish() -> None:
                try:
                    with (
                        _egress_comm.local_only_scope(True)
                        if _esc_local_only
                        else _nullcontext()
                    ):
                        if dyn_def is not None:
                            s = await poller._run_dynamic_session(session, dyn_def)
                        else:
                            s = await d.orchestrator.run_session(session.id)
                    summary = (s.summary or "(no result)").strip()
                except Exception as exc:  # noqa: BLE001 — deliver, don't vanish
                    # v1.378.0 review: a refusal in words (comm.inbound).
                    # Readiness 12A review (G28): every failure, by the run's
                    # one rule — the provider named as the run's summary does.
                    from ...comm.inbound import _run_problem

                    summary = "I hit a problem: " + _run_problem(
                        exc,
                        manager=getattr(d.platform, "providers", None),
                        provider=str(getattr(session, "provider", "") or ""),
                    )
                await _append_reply(summary)
                await poller.send_chunked(ch, summary, chat_id=sender_id)

            # BACKGROUND: the HTTP request returns the ack-shaped response now;
            # the session summary lands via chat.thread_updated when done.
            d._spawn_bg(session.id, _finish())
            return {**result, "reply": ESCALATE_ACK, "session_id": session.id, "sent": sent}

        reply = str(result.get("reply") or "").strip() or "(no reply)"
        await _append_reply(reply)
        # v1.549.0 (idea 30-a): the chat keeps a figure's link to where it
        # was read; the phone gets the words only (as comm/inbound does).
        from ...documents.sources import without_figure_links

        sent = await poller.send_chunked(ch, without_figure_links(reply), chat_id=sender_id)
        return {**result, "sent": sent}

    # Slack redelivers an event on any non-2xx reply or network blip. This bounded
    # per-process ring dedups by Slack's `event_id` so a redelivery can NOT
    # double-fire an autonomous action. (Calendar/email use durable at-most-once
    # cursors; Slack's retry window is short, so an in-memory ring is sufficient.)
    from collections import deque as _deque

    _slack_seen_order: _deque = _deque()
    _slack_seen: set[str] = set()

    def _slack_event_is_new(event_id: str) -> bool:
        if not event_id:
            return True  # can't dedup without an id — process (rare)
        if event_id in _slack_seen:
            return False
        _slack_seen.add(event_id)
        _slack_seen_order.append(event_id)
        while len(_slack_seen_order) > 2048:
            _slack_seen.discard(_slack_seen_order.popleft())
        return True

    # C10-B5: per-app sliding-window rate limiter for auth-exempt Slack events.
    _slack_rate_global: _deque = _deque()
    _slack_rate_by_ip: dict[str, _deque] = {}

    def _take_slack_event_slot(client_ip: str) -> bool:
        now = _time_mod.monotonic()
        cutoff = now - SLACK_EVENTS_RATE_WINDOW_S
        while _slack_rate_global and _slack_rate_global[0] <= cutoff:
            _slack_rate_global.popleft()
        if len(_slack_rate_global) >= SLACK_EVENTS_RATE_LIMIT_GLOBAL:
            return False
        bucket = _slack_rate_by_ip.get(client_ip)
        if bucket is None:
            if len(_slack_rate_by_ip) >= 1024:
                stale_ips = [
                    ip
                    for ip, dq in _slack_rate_by_ip.items()
                    if not dq or dq[-1] <= cutoff
                ]
                for ip in stale_ips:
                    del _slack_rate_by_ip[ip]
            bucket = _deque()
            _slack_rate_by_ip[client_ip] = bucket
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= SLACK_EVENTS_RATE_LIMIT_PER_IP:
            return False
        _slack_rate_global.append(now)
        bucket.append(now)
        return True

    @app.post("/comm/slack/events/{name}")
    async def slack_events(name: str, request: Request) -> dict[str, Any]:
        """Slack Events API receiver for channel ``name``.

        The path is token-exempt because Slack cannot carry our bearer — the
        SLACK SIGNATURE is the auth: fail-closed on the channel's stored
        signing secret (v0 HMAC-SHA256 over "v0:{ts}:{body}", ±5 min replay
        window). Handles Slack's url_verification challenge, then publishes
        real events onto the event bus for the rest of the platform to react.
        """
        import hashlib
        import hmac as _hmac
        import time as _time

        client_obj = getattr(request, "client", None)
        client_ip = str(getattr(client_obj, "host", "") or "unknown")
        if not _take_slack_event_slot(client_ip):
            raise HTTPException(
                status_code=429, detail="Too many Slack event requests. Try again shortly."
            )

        # C10-B5: check Content-Length, channel existence, signing secret, and
        # timestamp freshness BEFORE reading any request body bytes.
        try:
            declared = int(request.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > SLACK_EVENTS_MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Slack event payload is too large.")

        cfg = (((d.platform.config.comm or {}).get("channels")) or {}).get(name) or {}
        if cfg.get("type") != "slack":
            raise HTTPException(status_code=404, detail="no such slack channel")
        secret_name = cfg.get("signing_secret_secret")
        signing = (
            await _asyncio.to_thread(d.platform.secrets.get, secret_name)
            if secret_name
            else None
        )
        if not signing:
            raise HTTPException(
                status_code=403,
                detail="this channel has no signing secret configured — add it "
                "on the Channels page before enabling Event Subscriptions",
            )
        ts = request.headers.get("X-Slack-Request-Timestamp") or ""
        sig = request.headers.get("X-Slack-Signature") or ""
        try:
            ts_val = float(ts)
        except ValueError:
            raise HTTPException(status_code=403, detail="bad slack timestamp") from None
        if not math.isfinite(ts_val):
            raise HTTPException(status_code=403, detail="bad slack timestamp")
        if abs(_time.time() - ts_val) > 300:
            raise HTTPException(status_code=403, detail="stale slack timestamp")

        # Stream incrementally up to SLACK_EVENTS_MAX_BODY_BYTES so chunked or
        # misreported bodies can never buffer up to the global 256 MB ceiling.
        buf = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > SLACK_EVENTS_MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="Slack event payload is too large.")
        raw = bytes(buf)

        def _verify_and_decode() -> tuple[bool, Any, bool]:
            base = f"v0:{ts}:".encode() + raw
            expected = "v0=" + _hmac.new(signing.encode(), base, hashlib.sha256).hexdigest()
            # Compare BYTES, never str (see daemon/auth.py:token_matches).
            if not _hmac.compare_digest(expected.encode("utf-8"), sig.encode("utf-8")):
                return False, None, False
            try:
                parsed = json.loads(raw or b"{}")
            except (ValueError, json.JSONDecodeError):
                return True, None, False
            if not isinstance(parsed, dict):
                return True, None, False
            return True, parsed, True

        sig_ok, body, json_ok = await _asyncio.to_thread(_verify_and_decode)
        if not sig_ok:
            raise HTTPException(status_code=403, detail="invalid slack signature")
        if not json_ok:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        if body.get("type") == "url_verification":
            return {"challenge": body.get("challenge", "")}
        # C15-B6: honor inbound_enabled before publishing events, dispatching DMs,
        # or signaling reflex rules.
        ch_live = d.platform.notifier.get(name)
        inbound_on = (
            bool(ch_live.inbound_enabled())
            if ch_live is not None
            else _is_true(cfg.get("inbound_enabled"))
        )
        if not inbound_on:
            return {"ok": True, "ignored": "inbound_disabled"}
        raw_event = body.get("event")
        event = raw_event if isinstance(raw_event, dict) else {}

        # CX-05 — turn a real inbound Slack event into agent work. A plain user
        # message (``message`` with no subtype) or an ``@mention`` becomes a
        # trigger; edits/joins/bot chatter are a no-op ack. Ignore bot messages
        # (loop protection: never react to our own posts). We ACK Slack FAST
        # ({"ok": True}) and never raise a 500 here — a 500 makes Slack retry-storm.
        from ...comm import InboundMessage
        from ...core.events import EventType
        from ...core.logging import get_logger
        from ...detections.redact import mask as _redact_mask

        _log = get_logger("comm.slack")
        etype = str(event.get("type") or "")
        user = str(event.get("user") or "")
        # 10-a: a message with files (``file_share``) in a DM is the person
        # talking too (R0.3 left this path dropping it without a word). In a
        # channel it stays out, as before: no file is taken from there.
        file_dm = (
            event.get("subtype") == "file_share"
            and str(event.get("channel_type") or "") == "im"
        )
        if (
            body.get("type") == "event_callback"
            and etype in ("message", "app_mention")
            and (not event.get("subtype") or file_dm)
            and user
            and not event.get("bot_id")
            # Idempotency: a Slack redelivery of an already-processed event_id must
            # not fire the action twice (duplicate autonomous work breaks trust).
            and _slack_event_is_new(str(body.get("event_id") or ""))
        ):
            channel_type = str(event.get("channel_type") or "")
            slack_channel = str(event.get("channel") or "")
            ch = d.platform.notifier.get(name)
            # C18-B14 (P1): Publish ``slack.event`` ONLY after dedup, bot/subtype
            # filtering, and fail-closed sender allowlist check, with masked text.
            if ch is not None and ch.is_authorized(user):
                masked_text = str(_redact_mask(str(event.get("text") or "")))[:2000]
                await d.platform.event_bus.publish(
                    "slack.event",
                    {
                        "channel_name": name,
                        "event_type": etype,
                        "text": masked_text,
                        "user": user,
                        "slack_channel": slack_channel,
                    },
                )
            from ...comm.slack_socket import slack_files

            files, not_opened = slack_files(event) if channel_type == "im" else ([], 0)
            msg = InboundMessage(
                sender_id=user,
                text=str(event.get("text") or ""),
                update_id=None,
                reply_to=(user if channel_type == "im" else slack_channel),
                is_bot=bool(event.get("bot_id")),
                files=files,
                files_not_read=not_opened,
            )
            if ch is not None and channel_type == "im":
                # DM: reuse the FULL inbound pipeline (fail-closed allowlist +
                # command / reflex / session + reply). It may run a whole agent
                # session, so run it in the BACKGROUND and ack Slack immediately
                # (3s deadline) rather than block this request.
                async def _run_dm() -> None:
                    try:
                        await d.inbound_poller._handle(name, ch, msg)
                    except Exception:  # noqa: BLE001 — never surface as a 500 to Slack
                        _log.exception("slack DM handling failed on %r", name)

                d._spawn_bg(f"slack-events-{name}", _run_dm())
            elif ch is not None and ch.is_authorized(user):
                # Channel message / @mention from an AUTHORIZED sender: fire the
                # "slack" reflex rules only — NO auto-reply into a shared channel
                # (that would broadcast agent output to non-allowlisted members).
                # on_slack is bounded (it creates records + backgrounds the run),
                # so awaiting it keeps well within Slack's ack window.
                await d.platform.event_bus.publish(
                    EventType.COMM_RECEIVED,
                    {
                        "channel": name,
                        "sender": user,
                        "slack_channel": slack_channel,
                        "text": str(_redact_mask(msg.text))[:2000],
                    },
                )
                try:
                    # Leap 05-a: through the start hub, which calls on_slack
                    # exactly as before.
                    from ...triggers.starts import hub_for as _hub_for

                    await _hub_for(app.state.reflex_router).signal(
                        "slack", fields={"text": msg.text, "channel": slack_channel, "sender": user}
                    )
                except Exception:  # noqa: BLE001 — a bad rule never 500s Slack
                    _log.exception("slack channel reflex failed on %r", name)
        return {"ok": True}

    _comm_email_notify.register(app, d)
    _comm_integrations.register_webhooks(app, d)
