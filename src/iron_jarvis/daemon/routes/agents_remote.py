"""Remote-agent and task-door routes (split flat from :mod:`daemon.routes.agents`)."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request

from ...agents.remote import RemoteAgentRegistry
from ...core.events import EventType
from ...core.logging import get_logger
from ...core.models import AgentType
from ..schemas import (
    RemoteAgentCreate,
    RemoteAgentPatch,
    RemoteInboundEnable,
    TaskDoorEnable,
)

log = get_logger("daemon.routes.agents")


def _agents_mod() -> Any:
    """Resolve the ``daemon.routes.agents`` facade at call time so monkeypatches propagate."""
    from . import agents as _ag

    return _ag


#: Max request body size for ``POST /agents/remote/{name}/inbound`` (~20 files
#: x 25 MB base64 ceiling). Module-level so tests can shrink it cleanly.
_INBOUND_MAX_BODY_BYTES = 96 * 1024 * 1024


async def _read_capped_body(request: Request, max_bytes: int, detail: str) -> bytes:
    """Stream *request* incrementally up to *max_bytes*, aborting immediately
    with HTTP 413 when declared ``Content-Length`` or cumulative streamed bytes
    exceed the cap (C12-B10)."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > max_bytes:
        raise HTTPException(status_code=413, detail=detail)
    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            raise HTTPException(status_code=413, detail=detail)
        buf.extend(chunk)
    return bytes(buf)

#: v1.358.0 (G61): the setting that lets another computer reach this one —
#: its key (settings/schema.py, the Config field, desktop/main.js
#: LAN_ACCESS_KEY and dashboard/lib/anotherJarvis.ts, pinned equal) and where
#: a person finds it. The reachability sentence names THIS, never a command
#: line or an environment variable (the desktop app offers neither).
LAN_ACCESS_KEY = "lan_access"
LAN_ACCESS_PLACE = "Settings › Connections"

#: v1.497.0: a remote agent a pairing made is changed or removed only where
#: the pairing lives.
PAIRED_REMOTE_REFUSAL = (
    "This is a paired computer. Remove it, or pair it again, in Settings › Connections › Your other "
    "computers."
)


def _lan_access_label() -> str:
    """The setting's own label, read from the ONE schema (never retyped)."""
    from ...settings import schema

    return schema.get(LAN_ACCESS_KEY).label


#: v1.455.0 (readiness Wave H item 31): the step Windows itself adds once
#: the setting is on — its firewall asks the first time Iron Jarvis listens
#: on the network, and a dismissed prompt blocks other computers silently
#: (the Host guard says "allowed" and nothing arrives). Said in every note a
#: door gives while it is not reachable yet; the dashboard's twin is
#: ``lib/anotherJarvis.FIREWALL_PLACE``.
FIREWALL_PLACE = "Windows Security › Firewall & network protection › Allow an app through firewall"
FIREWALL_NOTE = (
    "The first time Iron Jarvis starts with the setting on, Windows may ask whether it may use your "
    "network: choose Allow. If that question was dismissed, allow Iron Jarvis in "
    f"{FIREWALL_PLACE}."
)


def reachability(url: str, *, who: str, instead: str, lan_access: bool = False) -> dict[str, Any]:
    """Whether THIS Iron Jarvis would even accept a request addressed to
    ``url``'s host, and what it takes if not — ``{host_allowed, note}``.

    ONE sentence for every door another machine posts to (v1.285.0's remote
    inbound door, v1.357.0's task door): the packaged app listens on
    127.0.0.1 and the Host guard (``auth._host_ok``, the SAME check, read
    here) admits loopback only unless ``IRONJARVIS_HOST_ALLOWLIST`` names the
    host — said in the same answer as the token, never discovered as a bare
    refusal in the other machine's logs. Nothing here opens a bind or writes
    the allowlist. ``who`` names the other side ("a remote on another
    machine"); ``instead`` says where a tunnel's address goes.

    v1.358.0 (G61): the way in is a SETTING the user turns on ON PURPOSE
    ("Let other computers on my network reach this Iron Jarvis", key
    ``lan_access``, read by the desktop shell at every daemon spawn), so the
    note names that setting — never ``ironjarvis serve --host`` or an
    environment variable, which the desktop app cannot do. ``lan_access`` is
    the SAVED value: on but not yet allowing this address means it takes
    effect when Iron Jarvis restarts (or this computer has no such address);
    the verdict itself is still the Host guard's own answer."""
    from urllib.parse import urlparse

    from ..auth import _host_ok

    try:
        host = urlparse(url).netloc or ""
    except Exception:  # noqa: BLE001
        host = ""
    allowed = bool(host) and _host_ok(host)
    note = ""
    if not allowed:
        setting = f"“{_agents_mod()._lan_access_label()}” in {LAN_ACCESS_PLACE}"
        tunnel = (
            f"Or point a tunnel or reverse proxy at 127.0.0.1:8787 and {instead}. "
            "Nothing opens on its own."
        )
        if lan_access:
            note = (
                f"Iron Jarvis on this computer still accepts requests from this computer "
                f"only, so {who} cannot reach it yet. The setting {setting} is on and "
                # v1.358.0 review: the tray offers "Restart Iron Jarvis" only
                # once something is stuck, so the sentence names the press
                # that is always there (Settings › System › Maintenance) and
                # the plain quit-and-reopen.
                f"takes effect when Iron Jarvis restarts: press “Restart Iron Jarvis” in "
                f"Settings › System › Maintenance, or quit Iron Jarvis and open it again. "
                f"{FIREWALL_NOTE} If it still cannot be reached after that, this computer has "
                f"no address on your network that the setting can use. {tunnel}"
            )
        else:
            note = (
                f"Iron Jarvis on this computer accepts requests from this computer only, "
                f"so {who} cannot reach it yet. To allow it, turn on {setting} and restart "
                f"Iron Jarvis. {FIREWALL_NOTE} Every request still needs its token. {tunnel}"
            )
    return {"host_allowed": allowed, "note": note}



def register(
    app: FastAPI,
    d,
    *,
    register_run: Callable[[FastAPI, Any, Callable[[], RemoteAgentRegistry]], None] | None = None,
) -> None:
    """Attach remote-agent and task-door routes in original ``routes/agents.py`` order."""
    # --- Remote agents (run elsewhere) ------------------------------------
    # Registered BEFORE the /agents/{name} routes below so the literal
    # /agents/remote path is never swallowed by the {name} param match.

    def _remote_reg() -> RemoteAgentRegistry:
        return _agents_mod().RemoteAgentRegistry(d.platform.engine)

    def _remote_view(r) -> dict[str, Any]:
        # STATUS only — never the token / secret value.
        return {
            "name": r.name,
            "base_url": r.base_url,
            "kind": r.kind,
            "model": r.model or "",
            "enabled": r.enabled,
            "timeout_s": r.timeout_s,
            "has_credential": bool(r.secret_name),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            # v1.285.0: whether the remote may message back, and where it posts.
            # The inbound TOKEN is never here — it was shown once, at enable.
            "inbound_enabled": bool(getattr(r, "inbound_enabled", False)),
            "inbound_url": str(getattr(r, "inbound_url", "") or ""),
            # v1.497.0: made by pairing with another computer (removed and
            # changed in Settings › Connections › Your other computers).
            "paired": _is_paired(r.name),
        }

    def _is_paired(name: str) -> bool:
        from ...peers.store import is_paired_remote

        return is_paired_remote(d.platform, name)

    @app.get("/agents/remote")
    def list_remote_agents() -> dict[str, Any]:
        return {"agents": [_remote_view(r) for r in _remote_reg().list()]}

    def _jarvis_reply_on(request: Request, rec) -> dict[str, Any]:
        """ANOTHER IRON JARVIS ANSWERS HOME (v1.357.0, G61). A remote whose
        address IS a task door (``task_door.is_task_door_url``) is another
        computer running Iron Jarvis, and its answer comes back through THIS
        computer's inbound door for it — so registering one turns message-back
        on (the token minted into the vault exactly as "Let it message back"
        does; it rides to that computer beside ``reply_to`` with each task, so
        the user never copies it). Nothing about the bind or the allowlist is
        touched: the answer carries the reachability sentence instead. ``{}``
        for any other remote, or one whose message-back is already on."""
        from ...agents.task_door import is_task_door_url

        if not is_task_door_url(getattr(rec, "base_url", "")):
            return {}
        if bool(getattr(rec, "inbound_enabled", False)):
            return {
                "another_jarvis": True,
                "reachable": _inbound_reachability(str(getattr(rec, "inbound_url", "") or "")),
            }
        out = _remote_reg().enable_inbound(
            rec.name, d.platform.secrets.set, url=_inbound_url_for(request, rec.name)
        )
        if out is None:
            return {}
        row, _token = out  # never returned: it travels with each task instead
        return {
            **_remote_view(row),
            "another_jarvis": True,
            "reachable": _inbound_reachability(row.inbound_url),
        }

    def _refuse_door_kind(base_url: str, kind: str) -> None:
        """Another Iron Jarvis's task door speaks ``http-task`` only — a chat
        body sent there could only be turned away, so say it at the form."""
        from ...agents.task_door import is_task_door_url

        if is_task_door_url(base_url) and kind != "http-task":
            raise HTTPException(
                status_code=400,
                detail=(
                    "This address is another computer running Iron Jarvis. Choose "
                    "http-task (task API) for it."
                ),
            )

    def _validate_base_url(raw: str, *, empty_detail: str) -> str:
        """C20-A10 (P1): Enforce ``http://`` or ``https://`` with a non-empty
        hostname on remote agent ``base_url`` (matching ``inbound_url``)."""
        from urllib.parse import urlsplit

        url = (raw or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail=empty_detail)
        if "\\" in url or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
            raise HTTPException(
                status_code=400,
                detail="base_url must be a valid http:// or https:// address",
            )
        try:
            parts = urlsplit(url)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="base_url must be a valid http:// or https:// address",
            ) from None
        if (
            parts.scheme.lower() not in ("http", "https")
            or not (parts.hostname or "").strip()
            or parts.netloc.count("@") > 1
        ):
            raise HTTPException(
                status_code=400,
                detail="base_url must start with http:// or https:// and include a host",
            )
        return url

    @app.post("/agents/remote")
    def add_remote_agent(body: RemoteAgentCreate, request: Request) -> dict[str, Any]:
        import re as _re

        from ...agents.remote import KINDS

        name = (body.name or "").strip()
        if not _re.match(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$", name):
            raise HTTPException(status_code=400, detail="invalid remote agent name")
        clean_base_url = _validate_base_url(body.base_url, empty_detail="base_url is required")
        if body.kind not in KINDS:
            raise HTTPException(
                status_code=400, detail=f"kind must be one of {', '.join(KINDS)}"
            )
        _refuse_door_kind(clean_base_url, body.kind)
        # v1.497.0 (review): a name a PAIRING holds, in any case, is refused
        # BEFORE the token is stored: ``upsert`` below would replace the
        # paired remote's address and credential (the same name), or make a
        # second "@desk" chat reads case-insensitively (another case).
        from ...peers.store import is_paired_name

        if is_paired_name(d.platform, name):
            raise HTTPException(status_code=409, detail=PAIRED_REMOTE_REFUSAL)
        secret_name: str | None = None
        if (body.token or "").strip():
            secret_name = "remote_agent_" + name
            d.platform.secrets.set(secret_name, body.token.strip(), kind="token")
        rec = _remote_reg().upsert(
            name,
            clean_base_url,
            body.kind,
            secret_name=secret_name,
            model=(body.model or "").strip() or None,
            enabled=body.enabled,
            # max(1, …) as PATCH does (v1.288.0): the value is now a TOTAL
            # deadline (asyncio.timeout), and a stored negative expires at once.
            timeout_s=max(1, int(body.timeout_s or 120)),
        )
        return {**_remote_view(rec), **_jarvis_reply_on(request, rec)}

    @app.patch("/agents/remote/{name}")
    def edit_remote_agent(name: str, body: RemoteAgentPatch, request: Request) -> dict[str, Any]:
        """Fix one thing about a registered remote agent (v1.164.0).

        Before this the only options were Test and Delete, so a mistyped base
        URL meant deleting and re-entering the whole record — including a
        bearer token the user may no longer have to hand.

        Deliberately NOT a re-POST of the create body: that path assigns every
        column, and the UI cannot prefill the token (stored encrypted, never
        returned), so an edit would send an empty token and silently drop a
        working credential. Here an omitted ``token`` keeps the stored one and
        only ``clear_token`` removes it.
        """
        from ...agents.remote import KINDS

        reg = _remote_reg()
        rec = reg.get(name)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such remote agent")

        fields: dict[str, Any] = {}
        if body.base_url is not None:
            fields["base_url"] = _validate_base_url(
                body.base_url, empty_detail="base_url cannot be empty"
            )
        if body.kind is not None:
            if body.kind not in KINDS:
                raise HTTPException(
                    status_code=400, detail=f"kind must be one of {', '.join(KINDS)}"
                )
            fields["kind"] = body.kind
        if body.model is not None:
            fields["model"] = body.model.strip() or None
        if body.enabled is not None:
            fields["enabled"] = bool(body.enabled)
        if body.timeout_s is not None:
            fields["timeout_s"] = max(1, int(body.timeout_s))
        if body.inbound_url is not None:
            inbound_url = body.inbound_url.strip()
            if not inbound_url.lower().startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=400, detail="inbound_url must start with http:// or https://"
                )
            fields["inbound_url"] = inbound_url

        # v1.497.0: a paired computer's address, kind and token belong to
        # the pairing (its timeout, model and on/off do not).
        if (
            body.base_url is not None
            or body.kind is not None
            or body.clear_token
            or (body.token or "").strip()
        ):
            _refuse_paired(name)
        # v1.357.0 (G61): refused BEFORE the credential is touched below, so
        # a refused edit can never have replaced the stored token.
        _refuse_door_kind(
            str(fields.get("base_url", rec.base_url) or ""),
            str(fields.get("kind", rec.kind) or ""),
        )

        # CREDENTIAL: three distinct intents, and conflating any two of them
        # loses a secret the user cannot retype.
        if body.clear_token:
            if rec.secret_name:
                try:
                    d.platform.secrets.delete(rec.secret_name)
                except Exception:  # noqa: BLE001 — an absent secret is fine
                    pass
            fields["secret_name"] = None
        elif (body.token or "").strip():
            secret_name = "remote_agent_" + name
            d.platform.secrets.set(secret_name, body.token.strip(), kind="token")
            fields["secret_name"] = secret_name
        # else: untouched. This is the whole reason the endpoint exists.

        if not fields:
            return _remote_view(rec)  # nothing asked for; not an error
        updated = reg.update(name, **fields)
        if updated is None:  # raced with a delete
            raise HTTPException(status_code=404, detail="no such remote agent")
        # v1.357.0 (G61): an address fixed to point at another Iron Jarvis's
        # task door turns its answer path on, exactly as registering one does.
        if "base_url" in fields:
            return {**_remote_view(updated), **_jarvis_reply_on(request, updated)}
        return _remote_view(updated)

    def _refuse_paired(name: str) -> None:
        """A remote agent a PAIRING made (v1.497.0) is changed or removed only
        by that pairing: removing it here would leave the other computer
        holding a token this one still honours. One place for it."""
        from ...peers.store import is_paired_remote

        if is_paired_remote(d.platform, name):
            raise HTTPException(status_code=409, detail=PAIRED_REMOTE_REFUSAL)

    @app.delete("/agents/remote/{name}")
    def delete_remote_agent(name: str) -> dict[str, Any]:
        reg = _remote_reg()
        rec = reg.get(name)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such remote agent")
        _refuse_paired(name)
        # Drop its vault secret too (best-effort — an absent secret is fine).
        if rec.secret_name:
            try:
                d.platform.secrets.delete(rec.secret_name)
            except Exception:  # noqa: BLE001
                pass
        reg.remove(name)
        return {"removed": name}

    @app.post("/agents/remote/{name}/test")
    async def test_remote_agent(name: str) -> dict[str, Any]:
        from ...providers import egress as _egress

        reg = _remote_reg()
        rec = await asyncio.to_thread(reg.get, name)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such remote agent")
        is_local_only = bool(
            getattr(getattr(d.platform, "config", None), "local_only", False)
        ) or _egress.local_only_now()
        if is_local_only and not _egress.private_host(str(rec.base_url or "")):
            raise HTTPException(
                status_code=409,
                detail="Local only is on, so Iron Jarvis cannot contact a remote agent outside this network.",
            )
        # C17-A15: Offload vault secret lookup off the event loop before reg.test().
        prefetched: dict[str, tuple[bool, Any]] = {}
        if rec.secret_name:
            try:
                val = await asyncio.to_thread(d.platform.secrets.get, rec.secret_name)
                prefetched[rec.secret_name] = (True, val)
            except Exception as exc:  # noqa: BLE001
                prefetched[rec.secret_name] = (False, exc)

        def _secret_lookup(key: str) -> str | None:
            if key in prefetched:
                ok, payload = prefetched[key]
                if ok:
                    return payload
                raise payload
            return d.platform.secrets.get(key)

        return await reg.test(rec, _secret_lookup)


    if register_run is not None:
        register_run(app, d, _remote_reg)

    # --- A remote agent messages back (v1.285.0) ----------------------------
    # The user's question: "what is stopping me from interacting with my
    # remote agents the way I can with Slack?" — nothing could come BACK. These
    # three routes are the way in: the user enables it (a token minted once,
    # shown once), the remote posts into the room it sits in with that token,
    # and the line lands where the user is — the room, the desktop chat that
    # mirrors it, and the phone when the room belongs to a phone conversation.

    #: Inbound posts per remote per minute before a 429 — a chatty remote is
    #: fine, a runaway one is not.
    _INBOUND_RATE_MAX = 60
    _INBOUND_RATE_WINDOW_S = 60.0
    #: Posts that CARRY FILES are rarer and heavier: a tighter per-minute cap and
    #: a per-agent, per-day byte budget for the inbox — nothing prunes it, so
    #: "60 posts × 60 MB a minute" must not be within the rules.
    _INBOUND_FILE_POSTS_MAX = 10
    _INBOUND_INBOX_DAILY_BYTES = 512 * 1024 * 1024
    #: Phone pushes per agent per 10 minutes — the room keeps every line; the
    #: phone does not have to buzz for each one.
    _INBOUND_PHONE_MAX = 20
    _INBOUND_PHONE_WINDOW_S = 600.0
    _inbound_hits: dict[str, deque] = {}
    _inbound_file_hits: dict[str, deque] = {}
    _inbound_phone_hits: dict[str, deque] = {}
    _inbound_inbox_bytes: dict[str, tuple[str, int]] = {}  # name -> (day, bytes)

    def _windowed_ok(table: dict[str, deque], name: str, limit: int, window_s: float) -> bool:
        now = time.monotonic()
        q = table.setdefault(name, deque())
        while q and now - q[0] > window_s:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True

    def _inbound_rate_ok(name: str) -> bool:
        return _windowed_ok(_inbound_hits, name, _INBOUND_RATE_MAX, _INBOUND_RATE_WINDOW_S)

    def _inbound_inbox_budget_ok(name: str, more: int) -> bool:
        """Charge ``more`` bytes to today's inbox budget for ``name``; False
        when it would overflow (nothing is charged then)."""
        day = time.strftime("%Y-%m-%d", time.gmtime())
        prev_day, used = _inbound_inbox_bytes.get(name, (day, 0))
        if prev_day != day:
            used = 0
        if used + more > _INBOUND_INBOX_DAILY_BYTES:
            return False
        _inbound_inbox_bytes[name] = (day, used + more)
        return True

    def _lan_address() -> str:
        """This machine's LAN IPv4, best-effort (a UDP socket 'connect' picks
        the route; nothing is sent). "" when there is none to find."""
        import socket

        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("10.255.255.255", 1))
                return str(s.getsockname()[0])
            finally:
                s.close()
        except Exception:  # noqa: BLE001 — offline / no route
            return ""

    def _lan_url_for(request: Request, path: str) -> str:
        """The address another machine is told to use for ``path`` here. The
        DASHBOARD reaches this daemon on 127.0.0.1 — an address no other
        machine can use — so a loopback request derives the LAN address of
        this machine instead, on the same port; a request that already came
        over a real host keeps it. (v1.357.0: shared by the remote inbound
        door and the task door — one rule for "this computer's address".)"""
        from ..auth import _host_label

        host = (request.headers.get("host") or "").strip()
        scheme = request.url.scheme or "http"
        if not host:
            return ""
        label = _host_label(host).lower()
        if label in ("127.0.0.1", "localhost", "::1", "[::1]", "testserver"):
            lan = _lan_address()
            if lan:
                port = host.rsplit(":", 1)[1] if host.count(":") == 1 else ""
                host = f"{lan}:{port}" if port else lan
        return f"{scheme}://{host}{path}"

    def _inbound_url_for(request: Request, name: str) -> str:
        """The address a remote is told to post to. Editable afterwards
        (PATCH inbound_url) for tunnels and proxies."""
        return _lan_url_for(request, f"/agents/remote/{quote(name, safe='')}/inbound")

    def _lan_access_saved() -> bool:
        """The SAVED "Let other computers on my network reach this Iron
        Jarvis" (v1.358.0, G61) — read off the live config object, the one
        the settings writer changes in place. Never raises."""
        try:
            return bool(getattr(d.platform.config, LAN_ACCESS_KEY, False))
        except Exception:  # noqa: BLE001 — wording only
            return False

    def _inbound_reachability(url: str) -> dict[str, Any]:
        """The remote inbound door's reachability verdict (v1.285.0) — the ONE
        sentence (:func:`reachability`, v1.357.0: "Iron Jarvis on this
        computer", never "this daemon"), with where a tunnel's address goes
        and the same-machine case spelled out."""
        return _agents_mod().reachability(
            url,
            who="a remote on another machine",
            instead=(
                "paste its address here (Edit → inbound URL). A remote running on "
                "THIS machine can post to http://127.0.0.1:8787 as is"
            ),
            lan_access=_lan_access_saved(),
        )

    def _bearer_of(request: Request) -> str:
        header = request.headers.get("authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def _home_from_turn(d, threads, room) -> str:
        """v1.459.0: the chat a handed-over job's room belongs to when the job
        came from a NEW chat (no id yet): the chat its turn was linked to —
        the live turn's link, else the turn's record — written onto the room
        as ``home_chat_id`` so the next report needs no lookup. "" when the
        room has no turn or the turn was never linked (a chat never saved).
        SYNC; never raises."""
        turn_id = str(getattr(room, "home_turn_id", "") or "").strip()
        if not turn_id:
            return ""
        found = ""
        platform = getattr(d, "platform", None)
        logs = getattr(platform, "turn_logs", None)
        if logs is not None:
            try:
                found = str(logs.thread_for(turn_id) or "")
            except Exception:  # noqa: BLE001 — an odd holder reads as unknown
                found = ""
        if not found:
            try:
                from ...core.db import session_scope
                from ...core.models import ChatTurnRecord

                with session_scope(threads.engine) as db:
                    rec = db.get(ChatTurnRecord, turn_id)
                    found = str(rec.thread_id or "") if rec is not None else ""
            except Exception:  # noqa: BLE001 — not known yet
                found = ""
        if found:
            try:
                from ...agents.threads import AgentThreadRecord
                from ...core.db import session_scope

                with session_scope(threads.engine) as db:
                    row = db.get(AgentThreadRecord, room.id)
                    if row is not None and not (row.home_chat_id or "").strip():
                        row.home_chat_id = found
                        db.add(row)
                        db.commit()
            except Exception:  # noqa: BLE001 — the lookup still serves this report
                log.warning("could not keep a job room's chat", exc_info=True)
        return found

    def _last_inbound_at(threads, room_id: str, who: str) -> str:
        """The ``at`` of the room's newest inbound entry by ``who`` — the key
        the page's ``mirrorRoomInbound`` dedupes on (v1.345.0). "" when the
        room cannot be read; never raises (a mirror must not fail the post)."""
        try:
            rec = threads.get(room_id)
            msgs = json.loads(rec.messages_json or "[]") if rec is not None else []
            for e in reversed(msgs if isinstance(msgs, list) else []):
                if isinstance(e, dict) and e.get("inbound") and e.get("who") == who:
                    return str(e.get("at") or "")
        except Exception:  # noqa: BLE001
            log.warning("remote inbound: could not read the room's last entry", exc_info=True)
        return ""

    @app.post("/agents/remote/{name}/inbound/enable")
    def enable_remote_inbound(
        name: str, request: Request, body: RemoteInboundEnable | None = None
    ) -> dict[str, Any]:
        """Turn inbound ON for a remote: mint (or ROTATE) its inbound token and
        return it ONCE — it lives in the vault afterwards and no listing ever
        carries it again. The remote sends it as ``Authorization: Bearer``."""
        reg = _remote_reg()
        rec = reg.get(name)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such remote agent")
        # v1.497.0 (review): a pairing chose where its answers come home (the
        # address the other computer reached this one at); rotating here would
        # replace it with this window's guess and leave every task in flight
        # holding a token that no longer works.
        _refuse_paired(name)
        url = ((body.url if body else "") or "").strip() or _inbound_url_for(request, name)
        if url and not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="url must start with http:// or https://")
        out = reg.enable_inbound(name, d.platform.secrets.set, url=url)
        if out is None:
            raise HTTPException(status_code=404, detail="no such remote agent")
        row, token = out
        return {
            **_remote_view(row),
            "token": token,
            "url": row.inbound_url,
            "reachable": _inbound_reachability(row.inbound_url),
        }

    @app.post("/agents/remote/{name}/inbound/disable")
    def disable_remote_inbound(name: str) -> dict[str, Any]:
        _refuse_paired(name)
        reg = _remote_reg()
        row = reg.disable_inbound(name, d.platform.secrets.delete)
        if row is None:
            raise HTTPException(status_code=404, detail="no such remote agent")
        return _remote_view(row)

    @app.post("/agents/remote/{name}/inbound")
    async def remote_inbound(name: str, request: Request) -> dict[str, Any]:
        """A remote agent posts INTO a conversation (v1.285.0).

        Token-exempt in the middleware (``auth._is_exempt``) because the remote
        holds its OWN inbound token, never the install bearer — verified here
        FAIL-CLOSED: inbound off / no vault entry → 403, wrong or missing
        token → 401. The remote may only post into a room it is a participant
        of (403 otherwise), so a token for one agent cannot write as another.
        Body: ``{conversation_id, message, kind?, files?}`` — ``kind`` one of
        message / progress / question / done; ``files`` in the v1.157.0 shape,
        landed under ``<home>/remote-inbox/<agent>/`` through the same trust
        boundary the delegate tool uses (names sanitised, sizes capped, URLs on
        the remote's own host only). The line lands in the room (an
        ``AGENT_THREAD_UPDATED`` like any round entry, plus ``REMOTE_MESSAGE``)
        and — when the room belongs to a PHONE conversation — on that thread
        and that phone, named.
        """
        from ...agents import remote_files as rf
        from ...agents.remote import INBOUND_KINDS, INBOUND_MESSAGE_CHARS
        from ...agents.threads import AgentThreads

        reg = _remote_reg()
        # v1.509.0 (second review F14): FIRST one try from the source address
        # (memory only), so junk tokens past the budget cost no database or
        # vault read — the pairing doors' ``take_try`` rule.
        _source = _source_of(request)
        if not _task_door().address_ok(_source, "inbound"):
            raise HTTPException(
                status_code=429, detail="too many tries from that address — wait a minute"
            )
        # DB + vault reads off the loop: a third party drives this route.
        rec = await asyncio.to_thread(reg.get, name)
        # A DISABLED remote is disabled in both directions: the user's one
        # switch must silence it, not leave it writing into conversations.
        if (
            rec is None
            or not bool(getattr(rec, "enabled", True))
            or not bool(getattr(rec, "inbound_enabled", False))
        ):
            raise HTTPException(
                status_code=403, detail="inbound is not enabled for this remote agent"
            )
        ok = await asyncio.to_thread(
            reg.verify_inbound, rec, _bearer_of(request), d.platform.secrets.get
        )
        if not ok:
            raise HTTPException(status_code=401, detail="invalid inbound token")
        # A paired computer's answer counts as hearing from it (v1.497.0);
        # v1.510.0 (F3): so what this computer still owes it goes now.
        try:
            from ...peers.store import store_for

            await asyncio.to_thread(store_for(d.platform).note_heard_by_remote, name, _source)
            _heard_peer = await asyncio.to_thread(store_for(d.platform).get, name)
            if _heard_peer is not None:
                _owed_go_home(_heard_peer, _source)
        except Exception:  # noqa: BLE001 — bookkeeping only
            pass
        if not _inbound_rate_ok(name):
            raise HTTPException(status_code=429, detail="too many inbound messages — slow down")
        # Refuse an oversized body incrementally BEFORE parsing it: 20 files × 25 MB
        # in base64 is the legitimate ceiling (~80 MB); streaming enforces the cap
        # even for chunked transfer encoding without Content-Length (C12-B10).
        raw = await _read_capped_body(request, _INBOUND_MAX_BODY_BYTES, "inbound body too large")
        try:
            body = json.loads(raw)
        except Exception:  # noqa: BLE001 — not JSON
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be a JSON object")
        conversation_id = str(body.get("conversation_id") or "").strip()
        message = str(body.get("message") or "").strip()
        kind = str(body.get("kind") or "message").strip().lower()
        if kind not in INBOUND_KINDS:
            raise HTTPException(
                status_code=400, detail=f"kind must be one of {', '.join(INBOUND_KINDS)}"
            )
        if not conversation_id:
            raise HTTPException(status_code=400, detail="conversation_id is required")
        raw_files = body.get("files")
        if not message and not raw_files:
            raise HTTPException(status_code=400, detail="message (or files) is required")
        if len(message) > INBOUND_MESSAGE_CHARS:
            raise HTTPException(
                status_code=413, detail=f"message longer than {INBOUND_MESSAGE_CHARS} characters"
            )
        threads = AgentThreads(d.platform.engine)
        room = await asyncio.to_thread(threads.get, conversation_id)
        who = f"remote:{name}"
        try:
            participants = json.loads(room.participants_json or "[]") if room is not None else []
        except Exception:  # noqa: BLE001
            participants = []
        # ONE answer for "no such room" and "not your room": a token holder
        # must not be able to enumerate which conversation ids exist.
        if room is None or not any(
            str(p.get("key") or "") == who for p in participants if isinstance(p, dict)
        ):
            raise HTTPException(
                status_code=403, detail="this remote agent is not a participant of that conversation"
            )
        # NEXT LEAPS 41-b: a QUESTION from a paired computer about a task this
        # one sent it (``peers/ask_back``). Its switch here ("Ask me questions
        # about tasks I send it") is read again now, for every question: off
        # is a 403 in words and nothing is written (the other computer's run
        # decides by itself). It needs a chat to wait in (409 in words when
        # the task was not sent from one). A remote agent that is not a
        # pairing posts a question as before: a line, no card.
        peer_question: dict[str, Any] | None = None
        if kind == "question":
            from ...peers import allows as _A
            from ...peers import ask_back as _AB
            from ...peers.store import store_for as _peer_store

            try:
                _asker = await asyncio.to_thread(lambda: _peer_store(d.platform).get(name))
            except Exception:  # noqa: BLE001 — cannot tell: refused, in words
                raise HTTPException(status_code=503, detail="This computer could not read its paired computers just now.")
            if _asker is not None:
                if not _A.may(_asker, _A.ASK_BACK):
                    try:
                        _here = await asyncio.to_thread(lambda: _peer_store(d.platform).this_name())
                    except Exception:  # noqa: BLE001 — the refusal stands; only the name is missing
                        _here = ""
                    raise HTTPException(
                        status_code=403, detail=_A.switch_off_words(_A.ASK_BACK, _here, name)
                    )
                peer_question = _AB.question_of(body, name)
                if peer_question is None:
                    raise HTTPException(status_code=400, detail=_AB.BAD_QUESTION)
                _asked_in = str(getattr(room, "chat_thread_id", "") or "") or str(
                    getattr(room, "home_chat_id", "") or ""
                ).strip()
                if not _asked_in:
                    _asked_in = await asyncio.to_thread(_home_from_turn, d, threads, room)
                if not _asked_in:
                    raise HTTPException(status_code=409, detail=_AB.NO_CHAT)
        # v1.510.0 (second review F3): another Iron Jarvis tries an answer
        # again until it hears a 2xx, so a try whose 2xx was lost arrives
        # twice. An answer this room already holds (same remote, same
        # ``answer_id``) is answered as taken and lands nowhere again —
        # checked here before any file is fetched, and again under the
        # append's lock (``AgentThreads.add_inbound_entry``).
        answer_id = str(body.get("answer_id") or "").strip()[:200]

        def _repeat_answer() -> dict[str, Any]:
            return {
                "ok": True, "thread_id": room.id, "entries": None, "kind": kind,
                "documents": [], "skipped": [], "phoned": False,
                "phone_rate_limited": False, "homed": False, "repeat": True,
            }

        if answer_id and await asyncio.to_thread(
            AgentThreads(d.platform.engine).has_answer, room.id, who, answer_id
        ):
            return _repeat_answer()

        # FILES — the same trust boundary the delegate tool uses; landed in a
        # per-agent inbox, never in a workspace the remote did not earn.
        documents: list[str] = []
        notes: list[str] = []
        files: list[tuple[str, bytes]] = []
        entries = rf.parse_files({"files": raw_files}) if raw_files else []
        if entries:
            if not _windowed_ok(
                _inbound_file_hits, name, _INBOUND_FILE_POSTS_MAX, _INBOUND_RATE_WINDOW_S
            ):
                raise HTTPException(
                    status_code=429, detail="too many file deliveries — slow down"
                )
            import httpx

            async def _fetch(url: str) -> bytes:
                # STREAMED, aborted past the cap under a total wall-clock
                # deadline (C8-A11) — never buffer an oversized or trickled body.
                from ...agents.remote import _make_async_client, _trust_env_for_remote

                file_timeout = min(rec.timeout_s or 120, 60)
                use_env = _trust_env_for_remote(url, rec.base_url or "")
                async with asyncio.timeout(file_timeout):
                    async with _make_async_client(
                        httpx, timeout=file_timeout, follow_redirects=False, trust_env=use_env
                    ) as c:
                        async with c.stream("GET", url) as r:
                            r.raise_for_status()
                            got = bytearray()
                            async for chunk in r.aiter_bytes():
                                got.extend(chunk)
                                if len(got) > rf.MAX_FILE_BYTES:
                                    raise ValueError("too large")
                            return bytes(got)

            files, notes = await rf.collect(entries, base_url=rec.base_url or "", fetch=_fetch)

        # v1.514.0 (second review F4): how another Iron Jarvis says its run
        # ended (``outcome`` beside ``kind: "done"``), validated and bounded
        # (a junk or missing outcome reads as an older peer: as before); the
        # line opens with it when it was not plain done and says who answered.
        from ...agents.chat_delivery import remote_report_text
        from ...agents.threads import report_ending

        ending = report_ending(body, kind)
        # H-34 part B (H-31's open item): an answer that comes home LATER is
        # scanned as a tool's result is (``agents/inbound_scan``), with the
        # words of its own that open and end the line (how its run ended,
        # the model and provider it names) and, H-34 review 3, the names it
        # gave its files and the notes on files not saved (they quote those
        # names and the addresses it gave): one that reads like an order is
        # held back everywhere it lands (the room, the chat, the phone, a
        # queued task's row) in Iron Jarvis's own plain line, its files saved
        # under plain names of Iron Jarvis's own and the notes only counted
        # (``held_back_files``), and ONE ``context.blocked`` is published
        # below, once the line is home.
        from ...agents.inbound_scan import held_back_files as _held_back_files
        from ...agents.inbound_scan import scan_answer as _scan_answer

        message, ending, _scanned = _scan_answer(
            message, ending, name, also=[n for n, _b in files] + list(notes)
        )
        if _scanned.get("flagged"):
            files, notes = _held_back_files(files, notes)
        if peer_question is not None:
            # H-35 (part I): a paired computer's question offers choices the
            # card shows and the phone reads out; each is scanned as the
            # question's words are (``ask_back.hold_back_choices``). One that
            # reads like an order is held back and the line says so (the
            # card and the phone both show the line); the one
            # ``context.blocked`` below is published for it.
            peer_question, _choice_words, _choice_verdict = _AB.hold_back_choices(
                peer_question, name, question_held=bool(_scanned.get("flagged"))
            )
            if _choice_words:
                message = (message + "\n\n" if message else "") + _choice_words
                if not _scanned.get("flagged") and _choice_verdict:
                    _scanned = _choice_verdict
        if files:
            from ...tools.base import safe_path

            total = sum(len(b) for _n, b in files)
            if not _inbound_inbox_budget_ok(name, total):
                notes.append(
                    f"{len(files)} file(s) not saved — {name} has used today's inbox "
                    f"budget ({_INBOUND_INBOX_DAILY_BYTES // (1024 * 1024)} MB)"
                )
                files = []
            inbox = d.platform.config.home / "remote-inbox" / rf.safe_filename(name, fallback="remote")

            def _land() -> list[str]:
                inbox.mkdir(parents=True, exist_ok=True)
                saved: list[str] = []
                for fname, blob in files:
                    try:
                        target = rf.unique_path(inbox, fname)
                        # The SECOND lock (v1.157.0's invariant): even a name
                        # that survived sanitising cannot resolve outside the
                        # inbox.
                        checked = safe_path(inbox, target.name)
                        checked.write_bytes(blob)
                        saved.append(str(checked.resolve()))
                    except Exception as exc:  # noqa: BLE001
                        notes.append(f"{fname}: could not be written ({type(exc).__name__})")
                return saved

            documents = await asyncio.to_thread(_land)

        text = remote_report_text(message, name, ending)
        if documents:
            listed = "\n".join(f"- {p}" for p in documents)
            text = (text + "\n\n" if text else "") + f"Files from {name}:\n{listed}"
        if notes:
            text += "\n\nNot saved:\n" + "\n".join(f"- {n}" for n in notes)

        from ...agents.threads import RepeatAnswer

        try:
            count = await threads.add_inbound_entry(
                room.id, who, text, d, kind=kind, documents=documents or None,
                answer_id=answer_id, ending=ending or None,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="no such conversation")
        except RepeatAnswer:
            return _repeat_answer()
        if kind == "done":
            # Next leaps 42-b: the answer to a queued task this computer sent
            # there (``assignments/pool``) finishes that task's row here, with
            # what came back and its files. Only the room's own computer
            # reached this line (checked above). Never raises.
            from ...assignments.pool import finish_from_answer

            await finish_from_answer(d.platform, room.id, name, kind, ending, message, documents)
            # Next leaps 12-c: the ending of coding work this computer asked
            # that computer to run reaches the phone chat that pressed Start,
            # once (``peer_code.ending_came_home``: only this room's row).
            from ...harness.peer_code import ending_came_home

            await ending_came_home(d, room.id, name, message, ending)
        # A PHONE conversation hears it too — on the thread and on the phone.
        phoned = False
        phone_rate_limited = False
        chat_thread_id = str(getattr(room, "chat_thread_id", "") or "")
        # Readiness 0j.5 item 10: a HANDED-OVER job's room (an agent run, or a
        # chat turn, gave a remote a task it accepted) carries the chat it
        # came from as ``home_chat_id`` — never as ``chat_thread_id``, which is
        # the chat's one @-panel room. Its report comes home to that chat.
        job_room = False
        if not chat_thread_id:
            chat_thread_id = str(getattr(room, "home_chat_id", "") or "").strip()
            if not chat_thread_id:
                # v1.459.0: a job handed over from a NEW chat (no id yet)
                # kept the chat turn instead; the chat that turn was linked
                # to is its home, written onto the room once found.
                chat_thread_id = await asyncio.to_thread(_home_from_turn, d, threads, room)
            job_room = bool(chat_thread_id)
        store = getattr(d, "comm_thread_store", None)
        poller = getattr(d, "inbound_poller", None)
        # Which kind of chat the room belongs to — NEVER both paths (v1.345.0):
        # a daemon-owned (phone) thread keeps the comm mirror below; any other
        # ChatThreadRecord is a chat the user asked from, and the line lands
        # there through the one chat writer (a remote that reports back later
        # comes home to the chat it was asked in).
        daemon_owned = bool(
            chat_thread_id
            and store is not None
            and await asyncio.to_thread(store.is_daemon_owned, chat_thread_id)
        )
        homed = False
        if chat_thread_id and not daemon_owned:
            # The room entry's ``at`` rides as ``panelAt`` — the page's
            # ``mirrorRoomInbound`` dedupes on it, so a line the daemon
            # appended and the page's live mirror never show twice.
            panel_at = await asyncio.to_thread(_last_inbound_at, threads, room.id, who)
            line: dict[str, Any] = {
                "role": "assistant",
                "content": text,
                "panelWho": who,
                "panelKind": kind,
            }
            if not job_room:
                # A job's room is never the chat's @-panel room: the page reads
                # the last ``panelThreadId`` as the room its next @-round
                # adopts, and a job room adopted there would replace it.
                line["panelThreadId"] = room.id
            if panel_at:
                line["panelAt"] = panel_at
            if documents:
                line["documents"] = list(documents)
            if peer_question is not None:
                # Next leaps 41-b: the question card's facts (ask_back.clean).
                line["peerQuestion"] = peer_question
            homed_out = await asyncio.to_thread(
                _agents_mod().append_to_chat_thread,
                d.platform.engine,
                chat_thread_id,
                [line],
                event_bus=d.platform.event_bus,
                who=who,
            )
            homed = bool(homed_out.get("ok")) and int(homed_out.get("appended") or 0) > 0
            if job_room and not homed and not daemon_owned:
                # Next leaps 41-d: a coding session sent to that computer
                # (Chat › Code or Build › Code) takes its answer through its
                # own writer (only the session whose hand-over opened this
                # room).
                from ...agents.hand_over_code import answer_home_any as _answer_home

                homed = await _answer_home(d.platform, room.id, chat_thread_id, line)
            if job_room and kind == "done":
                # Next leaps 41-c: a whole chat sent to that computer came
                # back: its row and its chat's "Sent to" line say when.
                from ...agents.hand_over import note_back as _note_back

                await asyncio.to_thread(
                    _note_back, d.platform, room.id, str((ending or {}).get("outcome") or "")
                )
        if daemon_owned:
            try:
                await asyncio.to_thread(
                    store.append,
                    chat_thread_id,
                    "assistant",
                    text,
                    extra={"panelWho": who, "panelKind": kind, "documents": documents or None,
                           # Next leaps 41-b: the question card's facts.
                           "peerQuestion": peer_question},
                )
            except Exception:  # noqa: BLE001 — the room already has it
                log.warning("remote inbound: comm thread append failed", exc_info=True)
            pair = await asyncio.to_thread(store.thread_channel, chat_thread_id)
            if pair and poller is not None:
                channel_name, sender_id = pair
                ch = next(
                    (c for n, c in poller.inbound_channels() if n == channel_name), None
                )
                if ch is not None and not _windowed_ok(
                    _inbound_phone_hits, name, _INBOUND_PHONE_MAX, _INBOUND_PHONE_WINDOW_S
                ):
                    # The thread keeps the line; the phone stops buzzing.
                    phone_rate_limited = True
                elif ch is not None:
                    try:
                        phoned = bool(
                            await poller.send_chunked(
                                ch,
                                # Next leaps 41-b: a question says its choices
                                # and where it is answered.
                                _AB.phone_text(text, peer_question) if peer_question else text,
                                chat_id=sender_id,
                                prefix=f"{name}: ",
                            )
                        )
                    except Exception:  # noqa: BLE001
                        log.warning("remote inbound: phone send failed", exc_info=True)
        # Published AFTER the line came home (readiness 0j.5 item 10), so the
        # bell's row can open the chat that holds it.
        event_payload: dict[str, Any] = {
            "agent": name, "thread_id": room.id, "kind": kind, "documents": documents,
        }
        if chat_thread_id and (homed or daemon_owned):
            event_payload["chat_thread_id"] = chat_thread_id
        if _scanned.get("flagged"):
            # H-34 part B (review): ONE context.blocked in the shape the bell
            # already shows, naming the chat the line came home to so its row
            # opens that chat (no chat home: the activity log). Never
            # trust.lowered: no turn's trust dropped.
            from ...agents.inbound_scan import publish_held_back as _publish_held_back

            await _publish_held_back(
                d.platform.event_bus, source=f"{name}'s answer", inj=_scanned,
                chat_thread_id=event_payload.get("chat_thread_id", ""), agent=name,
            )
        try:
            await d.platform.event_bus.publish(EventType.REMOTE_MESSAGE, event_payload)
        except Exception:  # noqa: BLE001 — an event must never fail the post
            pass
        return {
            "ok": True,
            "thread_id": room.id,
            "entries": count,
            "kind": kind,
            # Names only — the other machine has no business learning where
            # this user's home folder is.
            "documents": [Path(p).name for p in documents],
            "skipped": notes,
            "phoned": phoned,
            "phone_rate_limited": phone_rate_limited,
            # v1.345.0: the line also landed in the chat the room was asked from.
            "homed": homed,
        }

    # --- Another computer running Iron Jarvis (v1.357.0, G61) ----------------
    # The task door: another Iron Jarvis registers THIS one through its own
    # remote-agent form (http-task, this door's address, this door's token)
    # and "@desk do X" lands here as a run whose answer goes home. The whole
    # contract is ``agents/task_door.py``; these routes are its controls (the
    # install bearer guards them) and the door itself (exempt for exactly its
    # leaf, ``auth.TASK_DOOR_PATH``, and verified here, fail-closed).
    # Registered before the /agents/{name} catch-alls below.

    from ..auth import TASK_DOOR_PATH as _TASK_DOOR_PATH

    def _task_door():
        from ...agents.task_door import door_for

        return door_for(d.platform)

    def _door_reachability(url: str) -> dict[str, Any]:
        return _agents_mod().reachability(
            url,
            who="the other computer",
            instead=(
                "give the other computer that address instead. For answers to come "
                "back, the other computer needs the same done for itself"
            ),
            lan_access=_lan_access_saved(),
        )

    def _door_view(status: dict[str, Any]) -> dict[str, Any]:
        url = str(status.get("url") or "")
        return {
            **status,
            "reachable": _door_reachability(url) if (status.get("enabled") and url) else None,
        }

    @app.get("/agents/task-door")
    def task_door_status() -> dict[str, Any]:
        """Whether this computer takes tasks from another computer running
        Iron Jarvis, the address to give it, the reachability sentence, and
        what happened last. Never the token."""
        return _door_view(_task_door().status())

    @app.post("/agents/task-door/enable")
    def task_door_enable(request: Request, body: TaskDoorEnable | None = None) -> dict[str, Any]:
        """Turn the door ON: mint (or ROTATE) its token and return it ONCE —
        it lives in the vault afterwards and no answer ever carries it again.
        ``name`` is what to call the computer that sends tasks (its runs are
        stamped ``remote:<name>``); ``url`` overrides the address derived from
        this request (a tunnel or a proxy). Opens no bind, writes no
        allowlist: the answer SAYS what reaching it takes."""
        url = ((body.url if body else "") or "").strip() or _lan_url_for(request, _TASK_DOOR_PATH)
        if url and not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="url must start with http:// or https://")
        state, token = _task_door().enable(caller=(body.name if body else ""), url=url)
        return {**_door_view(_task_door().status()), "token": token}

    @app.post("/agents/task-door/disable")
    def task_door_disable() -> dict[str, Any]:
        """Turn the door OFF and forget its token (the sender's next task is
        refused at once). Tasks already running finish and still answer."""
        _task_door().disable()
        return _door_view(_task_door().status())

    def _door_bearer(request: Request) -> str:
        header = request.headers.get("authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def _source_of(request: Request) -> str:
        """The TCP client's host (never anything the request says)."""
        client = getattr(request, "client", None)
        return str(getattr(client, "host", "") or "") if client else ""

    def _owed_go_home(peer: Any, source: str) -> None:
        """v1.510.0 (second review F3): a computer was just heard from — a
        task, a probe or a Check press reached this door, or its answer came
        home — so the answers this computer still owes it are tried now
        (``task_door.retry_owed_soon``, on a tracked task, at most once a
        minute per computer). v1.509.0's rules hold: a paired computer heard
        from ANOTHER address than its pairing's proves nothing about that
        address, so it starts nothing; the answer still goes to the pairing,
        by id, at its stored address. ``peer`` None = the hand-made door.
        Never raises."""
        from ...agents import task_door as td

        try:
            if peer is None:
                td.retry_owed_soon(d.platform, door=td.DOOR_HAND)
            elif not td.came_from_elsewhere(source, getattr(peer, "address", "")):
                td.retry_owed_soon(d.platform, peer_id=str(peer.id))
        except Exception:  # noqa: BLE001 — bookkeeping only
            log.warning("task door: the owed answers could not be started", exc_info=True)

    async def _door_check(request: Request):
        """The door's locks, fail-closed and off the loop. A PAIRED computer
        (v1.497.0, ``peers/``) shows the token this computer made for it and
        is known whether or not the hand-made door is on; what it may then do
        is its switch's (next leaps 41-a: the task POST asks "Send me tasks",
        ``peers/door.refuse_unless``; the probe only says). Anyone else needs
        the hand-made door on (else 403, in words) and its token (else 401).
        Returns ``(door, peer)``; ``peer`` is None for the hand-made door.

        v1.509.0 (second review F14): FIRST one try from the request's source
        address (``TaskDoor.address_ok``, memory only): an address past its
        budget is refused (429) before any database or vault read."""
        from ...agents.task_door import DOOR_OFF
        from ...peers.store import store_for

        door = _task_door()
        if not door.address_ok(_source_of(request), "task"):
            raise HTTPException(
                status_code=429, detail="too many tries from that address — wait a minute"
            )
        token = _door_bearer(request)
        try:
            # The store is made in the worker too: making it settles older
            # pairings' switches (next leaps 41-a, ``PeerStore.settle_older``),
            # a write that must never run on the loop.
            peer = await asyncio.to_thread(lambda: store_for(d.platform).verify(token))
        except Exception:  # noqa: BLE001 — a store that cannot be read lets nobody in by it
            log.warning("task door: the paired computers could not be read", exc_info=True)
            peer = None
        if peer is not None:
            return door, peer
        if not await asyncio.to_thread(door.enabled):
            raise HTTPException(status_code=403, detail=DOOR_OFF)
        if not await asyncio.to_thread(door.verify, token):
            raise HTTPException(
                status_code=401,
                detail="this computer does not know that token — copy it again from its card",
            )
        return door, None

    @app.get(_TASK_DOOR_PATH)
    async def task_door_probe(request: Request) -> dict[str, Any]:
        """The other computer's Test: does this door take its tasks? Token
        checked; nothing is started. A paired computer's Check counts as
        hearing from it."""
        _door, peer = await _door_check(request)
        if peer is not None:
            from ...peers.store import store_for

            source = _source_of(request)
            await asyncio.to_thread(lambda: store_for(d.platform).note_heard(peer.id, source))
        # v1.510.0 (F3): it was heard from — what is still owed to it goes.
        _owed_go_home(peer, _source_of(request))
        if peer is None:
            return {"ok": True, "takes_tasks": True}
        # Next leaps 41-a: a paired computer is told what it may do here (its
        # card's line), and whether its tasks are taken — the probe is its
        # Check, so a switch that is off is a 200 that says so, never a 403
        # (which its Check reads as "the pairing is gone").
        from ...peers import allows as _A

        allowed = _A.on_keys(_A.allows_of(peer))
        return {"ok": True, "takes_tasks": _A.SEND_TASKS in allowed, "allows": allowed}

    @app.post(_TASK_DOOR_PATH, status_code=202)
    async def task_door_task(request: Request) -> dict[str, Any]:
        """A task from another computer running Iron Jarvis (v1.357.0, G61).

        Speaks exactly the ``http-task`` body its remote-agent registry sends:
        ``{task, conversation_id?, history?, history_held_back?, reply_to?,
        reply_token?}``.
        Fail-closed, in order: door off → 403; wrong / missing token → 401;
        a paired computer whose "Send me tasks" is off → 403 in words (next
        leaps 41-a); past ``TASK_RATE_MAX`` a minute → 429; a body past
        ``TASK_MAX_BODY_BYTES`` or a task past ``TASK_MAX_CHARS`` → 413;
        Emergency stop on → 409 in its own words. Then ONE session through
        ``create_session``: origin ``remote:<caller>`` (unattended — nobody
        here answers its asks), LOW trust, the reply address on the row and
        the reply key in the vault; started in the background and answered
        ``202 {"accepted": true}`` at once. The answer goes home when the run
        ends (``task_door.send_reply``)."""
        from ...agents import task_door as td

        door, peer = await _door_check(request)
        if peer is not None:
            # Next leaps 41-a (the build-out plan's Stage 0 fix): a paired
            # computer's token no longer gets a task in by itself — its "Send
            # me tasks" switch must be on (off for every new pairing; only the
            # card's press turns it on). Off: 403 in words naming this
            # computer, before anything is read, counted or kept.
            from ...peers.allows import SEND_TASKS
            from ...peers.door import refuse_unless

            await refuse_unless(d.platform, peer, SEND_TASKS)
        # A paired computer is called by the name this computer gave it; the
        # hand-made door by the one name its card set. The task window is
        # per caller (v1.509.0, F14): one computer cannot use up another's.
        caller = peer.name if peer is not None else await asyncio.to_thread(door.caller)
        source = _source_of(request)
        if not door.rate_ok(caller):
            raise HTTPException(
                status_code=429, detail="too many tasks this minute — try again shortly"
            )
        raw = await _read_capped_body(
            request, td.TASK_MAX_BODY_BYTES, "that task is too large to take"
        )
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be a JSON object")
        task = str(body.get("task") or "").strip()
        if not task:
            raise HTTPException(status_code=400, detail="task is required")
        if len(task) > td.TASK_MAX_CHARS:
            raise HTTPException(
                status_code=413, detail=f"task longer than {td.TASK_MAX_CHARS} characters"
            )
        reply_to = str(body.get("reply_to") or "").strip()
        if reply_to and not td.valid_reply_to(reply_to):
            raise HTTPException(
                status_code=400,
                detail="reply_to must be another Iron Jarvis's inbound address",
            )
        reply_token = str(body.get("reply_token") or "").strip()
        origin = td.remote_origin(caller)
        orchestrator = d.orchestrator
        # v1.509.0 (second review F1, decision E1): a task from another
        # computer runs with NONE of this computer's memory (the runtime also
        # reads the origin, ``runtime.run_is_remote``, for the profile, notes
        # and the cross-computer readers); stamped here so the row says so.
        options: dict[str, Any] = {"skip_memory": True}
        if peer is not None:
            # F5: the pairing it came from, so removing it stops this run.
            options[td.REMOTE_PEER_OPTION] = peer.id
        if reply_to:
            # F5 / F6: the pairing (by id), its address as it is now, and the
            # address the task came from decide where the answer goes.
            options[td.REPLY_OPTION] = td.reply_spec(
                reply_to=reply_to,
                conversation_id=str(body.get("conversation_id") or ""),
                caller=caller,
                peer_id=peer.id if peer is not None else "",
                address=peer.address if peer is not None else "",
                came_from=source if peer is not None else "",
            )
            # Next leaps 41-b: the sender lets this run ask it a question while
            # it works (its own switch for this computer). Only a PAIRED
            # computer's task with an answer address and key: the question
            # goes the answer's way (``task_door.post_to_sender``).
            if peer is not None and reply_token and body.get(td.ASK_BACK_FIELD) is True:
                options[td.ASK_BACK_OPTION] = True
        # LOCAL ONLY (v1.332.0) crosses the wire: the sender's chat is local
        # only, so this run is too — ``create_session`` refuses it when the
        # model here leaves this network, and the runtime scopes every call.
        if body.get("local_only") is True:
            options["local_only"] = True
        from ...agents.orchestrator import EmergencyStopOn
        from ...providers import egress as _egress

        # Build-out R0.1: the sender's conversation is PLANNED against the
        # window the run will be planned against, never cut to its last rows;
        # the rows the sender held back count as left out.
        # Off the loop: it measures every row of a body of up to 2 MB.
        task_text = await asyncio.to_thread(
            td.planned_task_text,
            d.platform,
            task,
            body.get("history"),
            caller,
            td.held_back_of(body.get(td.HISTORY_HELD_BACK_FIELD)),
        )
        try:
            session = await orchestrator.create_session(
                task_text,
                AgentType.SUPERVISOR,
                origin=origin,
                trust="low",
                trust_reason=f"a task sent by {caller}, another computer running Iron Jarvis",
                options=options,
            )
        except EmergencyStopOn as exc:
            # EMERGENCY STOP is ONE rule, in ``create_session``
            # (``emergency_stop_covers``: a ``remote:`` origin is unattended);
            # the sender hears the switch's own words, nothing was created.
            from fastapi.responses import JSONResponse

            return JSONResponse(  # type: ignore[return-value]
                status_code=409, content={"detail": str(exc), "code": "emergency_stop"}
            )
        except _egress.LocalOnlyRefused as exc:
            from fastapi.responses import JSONResponse

            where = _egress.friendly_name(exc.provider, getattr(d.platform, "providers", None))
            return JSONResponse(  # type: ignore[return-value]
                status_code=409,
                content={
                    "detail": (
                        f"the chat it came from is local only, and this computer would "
                        f"answer with {where}, which is off its network — so the task "
                        "was not run here. Choose a local model on this computer to "
                        "take such tasks."
                    ),
                    "code": "local_only",
                },
            )
        if peer is not None:
            # Next leaps 41-a: "Send me tasks" may have been turned off while
            # this task was being made (the card's stop pass reads only the
            # rows already there). Read it again now that the row exists:
            # off, the task is stopped before it starts and refused in words.
            from ...peers.allows import SEND_TASKS, may, tasks_off_words
            from ...peers.store import store_for

            try:
                now = await asyncio.to_thread(lambda: store_for(d.platform).get_by_id(peer.id))
            except Exception:  # noqa: BLE001 — a pairing that cannot be read takes no task
                now = None
            if not may(now, SEND_TASKS):
                from .peers import tasks_off_stop_summary

                await asyncio.to_thread(
                    orchestrator.stop_with_reason, session.id, tasks_off_stop_summary(caller)
                )
                try:
                    here = await asyncio.to_thread(lambda: store_for(d.platform).this_name())
                except Exception:  # noqa: BLE001 — the refusal stands; only the name is missing
                    here = ""
                raise HTTPException(status_code=403, detail=tasks_off_words(here, caller))
        if reply_to and reply_token:
            try:
                await asyncio.to_thread(
                    td.store_reply_token, d.platform.secrets, session.id, reply_token, caller
                )
            except Exception:  # noqa: BLE001 — the run still happens; its reply will say why
                log.warning("task door: could not keep the answer key for %s", session.id)
        if peer is not None:
            from ...peers.store import store_for

            await asyncio.to_thread(lambda: store_for(d.platform).note_heard(peer.id, source))
        else:
            await asyncio.to_thread(door.note_task, session.id)
        # v1.510.0 (F3): it was heard from — what is still owed to it goes.
        _owed_go_home(peer, source)
        d._spawn_bg(session.id, orchestrator.run_session(session.id))
        return {"accepted": True}

