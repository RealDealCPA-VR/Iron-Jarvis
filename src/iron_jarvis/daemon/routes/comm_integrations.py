"""Secrets, web-service integrations, and webhook routes (split flat from :mod:`daemon.routes.comm`)."""

from __future__ import annotations

import asyncio
from collections import deque
import ipaddress
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlmodel import select

from ...core.db import session_scope
from ...core.failures import plain_failure
from ..schemas import (
    IntegrationConfigBody,
    IntegrationCreate,
    IntegrationEnableBody,
    SecretSet,
    WebhookCreate,
)


def _comm_mod() -> Any:
    """Resolve the ``daemon.routes.comm`` facade at call time so monkeypatches propagate."""
    from . import comm as _comm

    return _comm

#: v1.455.0 review: a web service's Username / Header box holding its key.
PLAIN_BOX_HOLDS_KEY = (
    "That looks like the key itself, and the username or header name is saved in plain text. "
    "Paste the key only in the Key box, and give the username or the header's name (for example "
    "X-API-Key) in the other one."
)


def _plain_box_holds_a_key(value: str, key: str) -> bool:
    """True when a box saved in plain text holds the key (or a piece of it at
    least 6 characters long) or anything shaped like a credential."""
    v = str(value or "").strip()
    k = str(key or "").strip()
    if not v:
        return False
    if k and len(k) >= 6 and (k in v or (len(v) >= 6 and v in k)):
        return True
    try:
        from ...settings.records_tools import _looks_like_a_secret

        return bool(_looks_like_a_secret(v))
    except Exception:  # noqa: BLE001 — unsure: refuse rather than store a key in the clear
        return True


#: v1.459.0: how a saved web service signs in — kept by a Configure save that
#: does not name them, so editing the address never drops the key's way of
#: travelling (or the key's vault row, or the "on this network" allowance).
#: A key named with ``null`` in the box is removed.
KEPT_INTEGRATION_KEYS = ("auth_secret", "auth_kind", "auth_header", "auth_user", "allow_internal")

#: C15-B3 (P0): Plain refusals for integration auth-secret scoping and SSRF guards.
AUTH_SECRET_NOT_ALLOWED = (
    "That secret name does not belong to this web service. Save its key through "
    "the web service's own Key box instead."
)
ALLOW_INTERNAL_ESCALATION_REFUSED = (
    "Allowing internal network addresses cannot be turned on through configure. "
    "Add the local web service through its own setup card instead."
)
INTEGRATION_URL_INVALID = (
    "That web service address is not valid. Use a full http:// or https:// address."
)
INTEGRATION_URL_BLOCKED = (
    "That web service address points to a blocked internal or cloud metadata host."
)

_INTEGRATION_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_METADATA_HOSTNAMES = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})
_IMDS_V6 = ipaddress.IPv6Address("fd00:ec2::254")
_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")
_CGNAT_NET_V4 = ipaddress.IPv4Network("100.64.0.0/10")
#: C19-B2 (P0): Iron Jarvis daemon / dashboard / proxy loopback control ports
#: that integrations may never target even when ``allow_internal=True``.
_DAEMON_LOOPBACK_PORTS: frozenset[int] = frozenset({8787, 8788, 8765})


def _ip_candidates(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return *ip* plus any embedded IPv4 address carried in IPv6-transition
    formats (mapped, 6to4, Teredo, IPv4-compatible ``::/96``, SIIT
    ``::ffff:0:0/96``, NAT64 ``64:ff9b::/96``)."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _IPV4_COMPAT_NET and ip not in (_UNSPEC_V6, _LOOPBACK_V6))
            or ip in _SIIT_NET
            or ip in _NAT64_WK_NET
            or ip in _NAT64_LOCAL_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return candidates


def _is_noncanonical_ipv4(host: str) -> bool:
    """True for hex, octal, integer, or shorthand IPv4 spellings like ``0x7f000001``
    or ``2852039166`` that bypass dotted-quad IP parsing."""
    if not host or ":" in host:
        return False
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for p in parts:
        if not p:
            return False
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", p):
            continue
        if p.isdigit():
            continue
        return False
    if len(parts) != 4:
        return True
    return any(
        p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0"))
        for p in parts
    )


def _is_allowed_integration_secret(iid: str, name: Any, stored_secret: str = "") -> bool:
    """True only when *name* is empty, matches the integration's existing stored
    ``auth_secret``, or is scoped to *iid* (``integration_<iid>_*``)."""
    if name is None:
        return True
    if not isinstance(name, str):
        return False
    s = name.strip()
    if not s:
        return True
    if stored_secret and s == stored_secret:
        return True
    if not _INTEGRATION_SECRET_NAME_RE.match(s):
        return False
    prefix = f"integration_{iid}_"
    return s.startswith(prefix) and len(s) > len(prefix)


def _is_always_blocked_host(host: str) -> bool:
    """True for cloud metadata, link-local, unspecified, multicast,
    Windows ``.ipv6-literal.net``, or non-canonical IPv4 hosts blocked even
    when ``allow_internal=True``."""
    h = host.strip().rstrip(".").lower()
    if not h:
        return True
    if (
        h in _METADATA_HOSTNAMES
        or h == "ipv6-literal.net"
        or h.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
    ):
        return True
    if _is_noncanonical_ipv4(h):
        return True
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    for cand in _ip_candidates(ip):
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or (cand.is_reserved and not cand.is_loopback)
            or cand == _IMDS_V6
            or cand == _ALIBABA_IMDS_V4
            or (isinstance(cand, ipaddress.IPv6Address) and cand in _NAT64_LOCAL_NET)
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _THIS_NET_V4)
        ):
            return True
    return False


def _is_loopback_host(host: str) -> bool:
    h = host.strip().rstrip(".").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    return any(cand.is_loopback for cand in _ip_candidates(ip))


def _integration_base_url_problem(
    base_url: Any,
    *,
    allow_internal: bool,
    blocked_loopback_ports: frozenset[int] | set[int] = _DAEMON_LOOPBACK_PORTS,
) -> str:
    """Validate an integration's ``base_url`` syntactically and against SSRF /
    cloud metadata hosts without making live DNS queries at save time."""
    if not isinstance(base_url, str):
        return INTEGRATION_URL_INVALID
    raw = base_url.strip()
    if not raw or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        return INTEGRATION_URL_INVALID
    try:
        parts = urlsplit(raw)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return INTEGRATION_URL_INVALID
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https") or not host:
        return INTEGRATION_URL_INVALID
    if parts.username is not None or parts.password is not None or "@" in (parts.netloc or ""):
        return INTEGRATION_URL_INVALID
    h = host.strip().rstrip(".").lower()
    if _is_always_blocked_host(h):
        return INTEGRATION_URL_BLOCKED
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    if _is_loopback_host(h) and eff_port in blocked_loopback_ports:
        return INTEGRATION_URL_BLOCKED
    if allow_internal:
        return ""
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal")):
        return INTEGRATION_URL_BLOCKED
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return ""
    for cand in _ip_candidates(ip):
        if (
            not cand.is_global
            or cand.is_private
            or cand.is_loopback
            or cand.is_reserved
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _CGNAT_NET_V4)
        ):
            return INTEGRATION_URL_BLOCKED
    return ""


def _parse_bool(val: Any) -> bool:
    """Strict boolean parser so string ``"false"`` / ``"0"`` never evaluates
    truthy via ``bool(val)`` (C16-B10)."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def merged_integration_config(stored: dict[str, Any], sent: dict[str, Any]) -> dict[str, Any]:
    """The config a Configure save stores: what was sent, plus the sign-in
    keys (``KEPT_INTEGRATION_KEYS``) it did not name; a key sent as ``null``
    is removed. ``allow_internal`` is normalized to a strict ``bool`` so string
    ``"false"`` / ``"0"`` disables internal access instead of remaining truthy
    (C16-B10). Never raises."""
    out = {k: stored[k] for k in KEPT_INTEGRATION_KEYS if isinstance(stored, dict) and k in stored}
    for k, v in (sent or {}).items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    if "allow_internal" in out and out["allow_internal"] is not None:
        out["allow_internal"] = _parse_bool(out["allow_internal"])
    return out


def shown_integration_config(config: dict[str, Any]) -> dict[str, Any]:
    """A saved config as the page may show it: plain values only, each string
    masked (``detections.redact.mask``). Never raises."""
    from ...detections.redact import mask

    out: dict[str, Any] = {}
    for k, v in (config or {}).items():
        if isinstance(v, str):
            out[str(k)] = mask(v)
        elif isinstance(v, (bool, int, float)) or v is None:
            out[str(k)] = v
    return out


def register_secrets_and_integrations(app: FastAPI, d) -> None:
    """Register ``/secrets*`` and ``/integrations*`` routes in original ``routes/comm.py`` order."""

    @app.get("/secrets")
    def list_secrets() -> dict[str, Any]:
        return {"secrets": d.platform.secrets.list()}

    @app.post("/secrets")
    def set_secret(body: SecretSet) -> dict[str, Any]:
        from ...settings import page_records as _pr
        from .settings import credential_store

        rec, replaced = credential_store(d).store_raw(
            body.name, body.value, kind=body.kind, description=body.description, actor="secrets_page"
        )
        out: dict[str, Any] = {"name": rec.name, "kind": rec.kind}
        if replaced:
            out["action_id"] = _pr.journal_secret_change(d.platform, rec.name, "replaced")
            out["undo"] = "The value it replaced can't be undone."
        return out

    @app.delete("/secrets/{name}")
    def delete_secret(name: str) -> dict[str, Any]:
        from ...settings import page_records as _pr
        from .settings import credential_store

        deleted = credential_store(d).remove_raw(name, actor="secrets_page")
        out: dict[str, Any] = {"deleted": deleted}
        if deleted:
            out["action_id"] = _pr.journal_secret_change(d.platform, name, "removed")
            out["undo"] = "A removed key can't be undone: save it again to bring it back."
        return out

    @app.get("/integrations")
    def list_integrations() -> dict[str, Any]:
        rows = d.platform.integrations.list_status()
        for row in rows:
            row["config"] = _comm_mod().shown_integration_config(
                d.platform.integrations.stored_config(row["id"])
            )
        return {"integrations": rows}

    @app.post("/integrations")
    def add_integration(body: IntegrationCreate) -> dict[str, Any]:
        from ...integrations.builtin import auth_problem
        from ...integrations.hookups import (
            ADDRESS_REQUIRED,
            NAME_IN_USE,
            NAME_REQUIRED,
            add_hookup,
            hookup_id,
        )

        iid = hookup_id(body.name)
        if not iid:
            raise HTTPException(status_code=400, detail=NAME_REQUIRED)
        if not (body.base_url or "").strip():
            raise HTTPException(status_code=400, detail=ADDRESS_REQUIRED)
        daemon_port = getattr(getattr(d.platform, "config", None), "port", None)
        blocked_ports = (
            _DAEMON_LOOPBACK_PORTS | {int(daemon_port)}
            if isinstance(daemon_port, int) and daemon_port > 0
            else _DAEMON_LOOPBACK_PORTS
        )
        url_problem = _integration_base_url_problem(
            body.base_url,
            allow_internal=True,
            blocked_loopback_ports=blocked_ports,
        )
        if url_problem:
            raise HTTPException(status_code=400, detail=url_problem)
        problem = auth_problem(body.auth_kind, body.auth_header, body.auth_user)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        kind = str(body.auth_kind or "bearer").strip().lower()
        plain = (body.auth_user if kind == "basic" else body.auth_header if kind == "header" else "") or ""
        if plain.strip() and _comm_mod()._plain_box_holds_a_key(plain, body.auth_token or ""):
            raise HTTPException(status_code=400, detail=PLAIN_BOX_HOLDS_KEY)
        if d.platform.integrations.get_spec(iid) is not None:
            raise HTTPException(status_code=400, detail=NAME_IN_USE.format(name=body.name.strip() or iid))
        sname = ""
        if (body.auth_token or "").strip():
            sname = f"integration_{iid}_token"
            d.platform.secrets.set(sname, body.auth_token.strip(), kind="token")
        try:
            add_hookup(
                d.platform,
                name=body.name,
                base_url=body.base_url,
                description=body.description or "",
                auth_secret=sname,
                persist=d._persist_config,
                auth_kind=body.auth_kind,
                auth_header=body.auth_header,
                auth_user=body.auth_user,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That connection could not be added.", exc))
        return {"id": iid, "added": True}

    @app.post("/integrations/{iid}/enable")
    def enable_integration(iid: str, body: IntegrationEnableBody) -> dict[str, Any]:
        if d.platform.integrations.get_spec(iid) is None:
            raise HTTPException(status_code=404, detail="unknown integration")
        d.platform.integrations.enable(iid, body.enabled)
        return {"id": iid, "enabled": body.enabled}

    @app.post("/integrations/{iid}/configure")
    def configure_integration(iid: str, body: IntegrationConfigBody) -> dict[str, Any]:
        if d.platform.integrations.get_spec(iid) is None:
            raise HTTPException(status_code=404, detail="unknown integration")
        stored = d.platform.integrations.stored_config(iid) or {}
        sent = dict(body.config) if isinstance(body.config, dict) else {}
        stored_secret = str(stored.get("auth_secret") or "").strip()
        stored_allow_internal = _parse_bool(stored.get("allow_internal"))

        # C15-B3 (P0): Restrict auth_secret to this integration's own vault key
        # scope (or its existing stored secret) so /configure + /test cannot
        # exfiltrate unrelated vault secrets (e.g. anthropic_api_key).
        if "auth_secret" in sent and not _is_allowed_integration_secret(
            iid, sent.get("auth_secret"), stored_secret=stored_secret
        ):
            raise HTTPException(status_code=400, detail=AUTH_SECRET_NOT_ALLOWED)

        # C15-B3 (P0) / C16-B10 (P1): Refuse allow_internal escalation via
        # /configure when not already enabled, and coerce string booleans
        # ("false", "0") to real Python bools before merging/persisting.
        if "allow_internal" in sent:
            raw_ai = sent.get("allow_internal")
            wants_internal = _parse_bool(raw_ai) if raw_ai is not None else False
            if raw_ai is not None:
                sent["allow_internal"] = wants_internal
            if wants_internal and not stored_allow_internal:
                raise HTTPException(status_code=400, detail=ALLOW_INTERNAL_ESCALATION_REFUSED)

        merged = _comm_mod().merged_integration_config(stored, sent)
        if "allow_internal" in merged and merged.get("allow_internal") is not None:
            merged["allow_internal"] = _parse_bool(merged.get("allow_internal"))
        if "auth_secret" in merged and not _is_allowed_integration_secret(
            iid, merged.get("auth_secret"), stored_secret=stored_secret
        ):
            raise HTTPException(status_code=400, detail=AUTH_SECRET_NOT_ALLOWED)
        if _parse_bool(merged.get("allow_internal")) and not stored_allow_internal:
            raise HTTPException(status_code=400, detail=ALLOW_INTERNAL_ESCALATION_REFUSED)
        if "base_url" in sent or "base_url" in merged:
            if not ("base_url" in sent and sent.get("base_url") is None and "base_url" not in merged):
                daemon_port = getattr(getattr(d.platform, "config", None), "port", None)
                blocked_ports = (
                    _DAEMON_LOOPBACK_PORTS | {int(daemon_port)}
                    if isinstance(daemon_port, int) and daemon_port > 0
                    else _DAEMON_LOOPBACK_PORTS
                )
                url_problem = _integration_base_url_problem(
                    merged.get("base_url"),
                    allow_internal=_parse_bool(merged.get("allow_internal")),
                    blocked_loopback_ports=blocked_ports,
                )
                if url_problem:
                    raise HTTPException(status_code=400, detail=url_problem)
        from ...integrations.builtin import auth_problem

        problem = auth_problem(
            str(merged.get("auth_kind") or "bearer"),
            str(merged.get("auth_header") or ""),
            str(merged.get("auth_user") or ""),
        )
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        # C14-B8 (P1): Enforce the same plaintext-key guard as POST /integrations
        # across auth_user, auth_header, and recursively through nested config dicts/lists.
        kind = str(merged.get("auth_kind") or "bearer").strip().lower()
        plain = (
            str(merged.get("auth_user") or "")
            if kind == "basic"
            else str(merged.get("auth_header") or "")
            if kind == "header"
            else ""
        )
        if plain.strip() and _comm_mod()._plain_box_holds_a_key(plain, ""):
            raise HTTPException(status_code=400, detail=PLAIN_BOX_HOLDS_KEY)

        def _has_plaintext_key(obj: Any, depth: int = 0) -> bool:
            if depth > 16:
                return True
            if isinstance(obj, str):
                return bool(obj.strip()) and _comm_mod()._plain_box_holds_a_key(obj, "")
            if isinstance(obj, dict):
                return any(_has_plaintext_key(v, depth + 1) for v in obj.values())
            if isinstance(obj, (list, tuple, set)):
                return any(_has_plaintext_key(v, depth + 1) for v in obj)
            return False

        if _has_plaintext_key(merged):
            raise HTTPException(status_code=400, detail=PLAIN_BOX_HOLDS_KEY)
        d.platform.integrations.configure(iid, merged)
        return {"id": iid, "configured": True}

    @app.post("/integrations/{iid}/test")
    def test_integration(iid: str) -> dict[str, Any]:
        if d.platform.integrations.get_spec(iid) is None:
            raise HTTPException(status_code=404, detail="unknown integration")
        stored = d.platform.integrations.stored_config(iid) or {}
        stored_auth_secret = stored.get("auth_secret")
        if stored_auth_secret is not None and (
            not isinstance(stored_auth_secret, str)
            or (
                stored_auth_secret.strip()
                and not _is_allowed_integration_secret(iid, stored_auth_secret)
            )
        ):
            return {"ok": False, "detail": AUTH_SECRET_NOT_ALLOWED}
        if stored.get("base_url"):
            daemon_port = getattr(getattr(d.platform, "config", None), "port", None)
            blocked_ports = (
                _DAEMON_LOOPBACK_PORTS | {int(daemon_port)}
                if isinstance(daemon_port, int) and daemon_port > 0
                else _DAEMON_LOOPBACK_PORTS
            )
            url_problem = _integration_base_url_problem(
                stored.get("base_url"),
                allow_internal=_parse_bool(stored.get("allow_internal")),
                blocked_loopback_ports=blocked_ports,
            )
            if url_problem:
                return {"ok": False, "detail": url_problem}
        return d.platform.integrations.test(iid, d.platform.secrets.get)


#: C9-B10: Hard body and rate limits for auth-exempt ``POST /webhooks/{slug}``.
WEBHOOK_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MB
WEBHOOK_RATE_WINDOW_S = 60.0
WEBHOOK_RATE_LIMIT_PER_IP = 120
WEBHOOK_RATE_LIMIT_GLOBAL = 600


def _parse_webhook_json(raw: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or b"{}")
    except Exception:  # noqa: BLE001
        return {}
    return parsed if isinstance(parsed, dict) else {}


def register_webhooks(app: FastAPI, d) -> None:
    """Register ``/webhooks*`` routes in original ``routes/comm.py`` order."""

    @app.get("/webhooks")
    def list_webhooks() -> dict[str, Any]:
        from ...webhooks.models import WebhookRecord

        with session_scope(d.platform.engine) as db:
            rows = list(db.exec(select(WebhookRecord)))
        outbound = getattr(d.platform, "outbound_webhooks", None)
        statuses = (
            outbound.delivery_statuses()
            if outbound is not None and hasattr(outbound, "delivery_statuses")
            else {}
        )
        out_rows: list[dict[str, Any]] = []
        for r in rows:
            item = r.model_dump()
            if r.direction == "outbound" and r.slug in statuses:
                item["last_delivery"] = statuses[r.slug]
            out_rows.append(item)
        return {"webhooks": out_rows}

    @app.post("/webhooks")
    def create_webhook(body: WebhookCreate) -> dict[str, Any]:
        from ...webhooks.models import WebhookRecord

        # C4-A12 (P2): Refuse direction collision on an existing slug so
        # overwriting an inbound webhook with an outbound one never leaves a
        # stale live handler in inbound_webhooks._handlers (or vice versa).
        with session_scope(d.platform.engine) as db:
            existing = db.exec(select(WebhookRecord).where(WebhookRecord.slug == body.slug)).first()
        if existing is not None and existing.direction != body.direction:
            existing_kind = "send" if existing.direction == "outbound" else "receive"
            raise HTTPException(
                status_code=409,
                detail=(
                    f"A {existing_kind} webhook named '{body.slug}' already exists. "
                    "Remove it first or choose a different name."
                ),
            )
        # C16-B2 (P0): Restrict newly supplied/changed secret_name to webhook-
        # scoped vault keys (preserving any already-persisted secret_name on
        # updates of the same slug).
        from ...webhooks.validate import (
            WEBHOOK_SECRET_NAME_REFUSED,
            is_allowed_webhook_secret_name,
        )

        existing_secret = (
            str(getattr(existing, "secret_name", "") or "").strip()
            if existing is not None
            else ""
        )
        if body.secret_name and not is_allowed_webhook_secret_name(
            body.secret_name, existing=existing_secret
        ):
            raise HTTPException(status_code=400, detail=WEBHOOK_SECRET_NAME_REFUSED)
        secret = d.platform.secrets.get(body.secret_name) if body.secret_name else None
        if body.direction == "outbound":
            if not body.target_url:
                raise HTTPException(status_code=400, detail="outbound needs target_url")
            try:
                d.platform.outbound_webhooks.register(
                    body.slug,
                    body.target_url,
                    body.event_types,
                    secret=secret,
                    secret_name=body.secret_name or None,
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=plain_failure("That webhook could not be saved.", exc)
                ) from exc
        else:
            async def _handler(payload: dict, _slug: str = body.slug) -> dict[str, Any]:
                await d.platform.event_bus.publish(
                    "webhook.received", {"slug": _slug, "body": payload}
                )
                fired: list[Any] = []
                try:
                    router = getattr(app.state, "reflex_router", None)
                    if router is not None:
                        from ...triggers.starts import hub_for as _hub_for

                        fired = await _hub_for(router).signal(
                            "webhook", fields={"slug": _slug, "body": payload}
                        )
                except Exception:  # noqa: BLE001 — a reflex failure never breaks the ack
                    from ...core.logging import get_logger

                    get_logger("webhooks").exception(
                        "reflex on_webhook failed for %r", _slug
                    )
                from ...reflex.router import summarize_fires

                return {"ok": True, "slug": _slug, **summarize_fires(fired)}

            d.platform.inbound_webhooks.register(
                body.slug, _handler, secret=secret, secret_name=body.secret_name or None
            )
        return {"slug": body.slug, "direction": body.direction}

    @app.delete("/webhooks/{slug}")
    def delete_webhook(slug: str) -> dict[str, Any]:
        from ...settings import page_records as _pr
        from ...webhooks.models import WebhookRecord

        with session_scope(d.platform.engine) as db:
            row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first()
            direction = row.direction if row is not None else None
        if direction is None:
            raise HTTPException(status_code=404, detail=f"no webhook named '{slug}'")
        prior = _pr.snapshot(d.platform, "webhook", slug)
        if direction == "outbound":
            d.platform.outbound_webhooks.unregister(slug)
        else:
            d.platform.inbound_webhooks.unregister(slug)
        action_id = ""
        if prior is not None:
            action_id = _pr.journal_removal(
                d.platform,
                tool="webhook_delete",
                record="webhook",
                name=slug,
                prior=prior,
                summary=f"Removed the webhook '{slug}'.",
            )
        return {"ok": True, "slug": slug, "direction": direction, "action_id": action_id}

    @app.post("/webhooks/{slug}/test")
    async def test_webhook(slug: str) -> dict[str, Any]:
        """Trigger a safe synthetic test delivery for an outbound webhook (or
        readiness check for an inbound webhook)."""
        from ...detections.redact import mask as redact_mask
        from ...webhooks.models import WebhookRecord

        def _lookup() -> WebhookRecord | None:
            with session_scope(d.platform.engine) as db:
                return db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first()

        row = await asyncio.to_thread(_lookup)
        if row is None:
            raise HTTPException(status_code=404, detail=f"no webhook named '{slug}'")

        if row.direction == "outbound":
            try:
                delivery = await asyncio.to_thread(d.platform.outbound_webhooks.test_delivery, slug)
            except KeyError:
                raise HTTPException(status_code=404, detail=f"no outbound webhook named '{slug}'")
            return {
                "ok": bool(delivery.get("ok")),
                "slug": slug,
                "direction": "outbound",
                "signed": bool(delivery.get("signed")),
                "blocked": bool(delivery.get("blocked", False)),
                "status_code": delivery.get("status_code"),
                "error": redact_mask(str(delivery.get("error") or "")),
            }

        secret_expected, live_secret = await asyncio.to_thread(
            d.platform.inbound_webhooks._resolve_secret, slug
        )
        handler_active = slug in getattr(d.platform.inbound_webhooks, "_handlers", {})
        enabled = bool(row.enabled)
        if secret_expected and not live_secret:
            return {
                "ok": False,
                "slug": slug,
                "direction": "inbound",
                "enabled": enabled,
                "handler_active": handler_active,
                "has_secret": False,
                "secret_missing": True,
                "error": f"Stored secret '{row.secret_name}' was not found in Vault.",
                "endpoint": f"/webhooks/{slug}",
            }
        # C4-A12 (P2): Report honest readiness — disabled or inactive inbound
        # webhooks cannot receive requests and must return ok=False with error.
        error = ""
        if not enabled:
            error = f"Inbound webhook '{slug}' is disabled."
        elif not handler_active:
            error = f"Inbound webhook '{slug}' has no active handler registered."
        ok = bool(enabled and handler_active)
        payload: dict[str, Any] = {
            "ok": ok,
            "slug": slug,
            "direction": "inbound",
            "enabled": enabled,
            "handler_active": handler_active,
            "has_secret": bool(secret_expected),
            "secret_missing": False,
            "endpoint": f"/webhooks/{slug}",
        }
        if error:
            payload["error"] = error
        return payload

    # C9-B10: per-app sliding-window rate limiter (never holds platform at module scope).
    _rate_global: deque[float] = deque()
    _rate_by_ip: dict[str, deque[float]] = {}

    def _take_webhook_slot(client_ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - WEBHOOK_RATE_WINDOW_S
        while _rate_global and _rate_global[0] <= cutoff:
            _rate_global.popleft()
        if len(_rate_global) >= WEBHOOK_RATE_LIMIT_GLOBAL:
            return False
        bucket = _rate_by_ip.get(client_ip)
        if bucket is None:
            if len(_rate_by_ip) >= 1024:
                stale_ips = [
                    ip
                    for ip, dq in _rate_by_ip.items()
                    if not dq or dq[-1] <= cutoff
                ]
                for ip in stale_ips:
                    del _rate_by_ip[ip]
            bucket = deque()
            _rate_by_ip[client_ip] = bucket
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= WEBHOOK_RATE_LIMIT_PER_IP:
            return False
        _rate_global.append(now)
        bucket.append(now)
        return True

    @app.post("/webhooks/{slug}")
    async def inbound_webhook(slug: str, request: Request) -> Any:
        from ..auth import _configured_token, _from_another_computer, auth_enabled, token_matches
        from ...webhooks.security import normalize_signature, verify, verify_signed

        client_obj = getattr(request, "client", None)
        client_ip = str(getattr(client_obj, "host", "") or "unknown")
        if not _take_webhook_slot(client_ip):
            return JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "error": "Too many webhook requests. Try again shortly.",
                    "rejected": "rate_limited",
                },
            )

        # C9-B10: pre-check Content-Length BEFORE reading or parsing anything.
        try:
            declared = int(request.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > WEBHOOK_MAX_BODY_BYTES:
            return JSONResponse(
                status_code=413,
                content={
                    "ok": False,
                    "error": "Webhook payload is too large.",
                    "rejected": "payload_too_large",
                },
            )

        iw = d.platform.inbound_webhooks
        handlers = getattr(iw, "_handlers", None)
        if isinstance(handlers, dict) and slug not in handlers:
            result = {
                "ok": False,
                "error": f"unknown webhook: {slug}",
                "rejected": "unknown_slug",
            }
            try:
                await d.platform.event_bus.publish(
                    "webhook.rejected", {"slug": slug, "reason": "unknown_slug"}
                )
            except Exception:  # noqa: BLE001 — the bus must never mask the refusal
                pass
            return JSONResponse(status_code=404, content=result)

        # Stream incrementally up to WEBHOOK_MAX_BODY_BYTES so chunked or
        # misreported bodies can never buffer up to the global 256 MB ceiling.
        buf = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > WEBHOOK_MAX_BODY_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={
                        "ok": False,
                        "error": "Webhook payload is too large.",
                        "rejected": "payload_too_large",
                    },
                )
        raw = bytes(buf)

        sig = request.headers.get("X-IronJarvis-Signature") or request.headers.get(
            "X-Signature"
        )
        ts = request.headers.get("X-IronJarvis-Timestamp") or request.headers.get(
            "X-Timestamp"
        )

        # P0-8 + north-star 2.15: When daemon auth is enabled, fail closed (401)
        # on webhooks with no configured HMAC secret unless a valid master bearer
        # token is presented. When daemon auth is disabled (local dev), loopback
        # callers remain allowed while any remote network peer still fails closed
        # on unsigned webhooks (401 unsigned_rejected).
        if auth_enabled():
            auth_hdr = request.headers.get("authorization") or ""
            cand = auth_hdr[7:].strip() if auth_hdr[:7].lower() == "bearer " else ""
            if not cand:
                cand = (request.query_params.get("token") or "").strip()
            has_master_token = bool(cand) and token_matches(cand, _configured_token())
            require_secret = not has_master_token
        else:
            require_secret = _from_another_computer(request)

        # C9-B10: verify webhook state and HMAC BEFORE parsing JSON (and parse
        # JSON off-loop when verified so unauthenticated/invalid requests never
        # stall the event loop with JSON decoding).
        should_parse_json = True
        lookup_fn = getattr(iw, "_lookup_dispatch_state", None)
        if callable(lookup_fn):
            enabled, secret_expected, secret = await asyncio.to_thread(lookup_fn, slug)
            if not enabled:
                should_parse_json = False
            elif secret:
                if ts is not None:
                    norm_sig = normalize_signature(sig)
                    if not verify_signed(ts, raw, secret, norm_sig):
                        should_parse_json = False
                elif not verify(raw, secret, sig):
                    should_parse_json = False
            elif secret_expected or require_secret:
                should_parse_json = False

        if should_parse_json:
            body = await asyncio.to_thread(_parse_webhook_json, raw)
        else:
            body = {}

        result = await iw.dispatch(
            slug,
            body,
            raw=raw,
            signature=sig,
            timestamp=ts,
            require_secret=require_secret,
        )
        rejected = result.get("rejected") if isinstance(result, dict) else None
        if rejected:
            try:
                await d.platform.event_bus.publish(
                    "webhook.rejected", {"slug": slug, "reason": str(rejected)}
                )
            except Exception:  # noqa: BLE001 — the bus must never mask the refusal
                pass
            status = 404 if rejected == "unknown_slug" else 401
            return JSONResponse(status_code=status, content=result)
        return result


def register(app: FastAPI, d) -> None:
    """Register all secrets, integrations, and webhooks routes."""
    register_secrets_and_integrations(app, d)
    register_webhooks(app, d)
