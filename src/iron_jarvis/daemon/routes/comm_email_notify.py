"""Telegram detect-chat, channel test, notify, and email compose routes (split flat from :mod:`daemon.routes.comm`)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, HTTPException

from ...core.failures import plain_failure
from ..schemas import NotifyBody

#: Strict Telegram bot token shape (``<bot_id>:<secret>``) so ``/``, ``?``,
#: ``#``, ``.``, or whitespace can never hijack the Bot API method or query
#: string in ``POST /comm/telegram/detect-chat`` (C10-B14).
_TELEGRAM_TOKEN_RE = re.compile(r"^[0-9]{1,20}:[A-Za-z0-9_-]{1,128}$")


def register(app: FastAPI, d) -> None:
    """Attach Telegram detect-chat, channel test, notify, and email compose routes to *app*."""

    @app.post("/comm/telegram/detect-chat")
    def telegram_detect_chat(body: dict) -> dict[str, Any]:
        from ...comm import httpx_get

        token = str((body or {}).get("token") or "").strip()
        if not token:
            raise HTTPException(status_code=400, detail="bot token required")
        if not _TELEGRAM_TOKEN_RE.fullmatch(token):
            raise HTTPException(
                status_code=400,
                detail="Invalid Telegram bot token format. Copy the token directly from @BotFather.",
            )
        try:
            resp = httpx_get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                {"timeout": 0, "limit": 20},
            )
        except Exception as exc:  # noqa: BLE001 — offline is an answer, not a 500
            # C17-B5 (P0): Scrub the live bot token from the exception text
            # before handing it to plain_failure() so it never reaches logs.
            safe_msg = str(exc).replace(token, "***")
            if ":" in token:
                tail = token.split(":", 1)[1]
                if tail:
                    safe_msg = safe_msg.replace(tail, "***")
            raise HTTPException(
                status_code=502,
                detail=plain_failure(
                    "Telegram could not be reached. Check the connection and try again.",
                    RuntimeError(safe_msg),
                ),
            )
        data: Any = resp if isinstance(resp, dict) else {}
        if hasattr(resp, "json"):
            try:
                data = resp.json()
            except Exception:  # noqa: BLE001
                data = {}
        if not isinstance(data, dict):
            data = {}
        if not data.get("ok"):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Telegram rejected that token — check it against @BotFather "
                    f"({(data.get('description') or 'no detail')})"
                ),
            )
        chats: dict[int, str] = {}
        raw_result = data.get("result")
        updates = raw_result if isinstance(raw_result, list) else []
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            raw_msg = upd.get("message")
            if not isinstance(raw_msg, dict):
                raw_msg = upd.get("edited_message")
            if not isinstance(raw_msg, dict):
                continue
            chat = raw_msg.get("chat")
            if not isinstance(chat, dict):
                continue
            cid = chat.get("id")
            if cid is None or isinstance(cid, bool):
                continue
            try:
                cid_int = int(cid)
            except (TypeError, ValueError, OverflowError):
                continue
            label = (
                chat.get("title")
                or " ".join(
                    str(x) for x in (chat.get("first_name"), chat.get("last_name")) if x
                )
                or chat.get("username")
                or str(cid_int)
            )
            chats[cid_int] = str(label)
        return {
            "chats": [{"id": cid, "label": label} for cid, label in chats.items()],
        }

    @app.post("/comm/channels/{name}/test")
    def test_comm_channel(name: str) -> dict[str, Any]:
        if d.platform.notifier.get(name) is None:
            raise HTTPException(status_code=404, detail=f"no channel named '{name}'")
        results = d.platform.notifier.notify(
            "✅ Iron Jarvis test — this channel is wired up and working.", [name]
        )
        r = results.get(name) or {"ok": False, "detail": "channel produced no result"}
        comm = dict(d.platform.config.comm or {})
        channels = dict(comm.get("channels") or {})
        if name in channels:
            from ...core.ids import utcnow as _now

            row = dict(channels[name])
            row["last_test_ok"] = bool(r.get("ok"))
            row["last_test_at"] = _now().isoformat()
            channels[name] = row
            comm["channels"] = channels
            d.platform.config.comm = comm
            d._persist_config(["comm"])
        return {"name": name, **r}

    @app.post("/comm/notify")
    def comm_notify(body: NotifyBody) -> dict[str, Any]:
        return d.platform.notifier.notify(body.message, body.channels)

    @app.post("/comm/email/compose")
    async def compose_email(body: dict[str, Any]) -> dict[str, Any]:
        import asyncio

        from ...comm import compose as _compose

        found = _compose.find_email_channel(d.platform.notifier)
        if found is None:
            raise HTTPException(status_code=409, detail=_compose.NO_EMAIL_CHANNEL)
        name, channel = found
        cfg = getattr(channel, "config", None) or {}
        from_addr = str(cfg.get("from_addr") or cfg.get("username") or "").strip()
        if not from_addr:
            raise HTTPException(
                status_code=409,
                detail="This email account has no From address yet — set one "
                "in Channels, then try again.",
            )
        try:
            plan = await asyncio.to_thread(_compose.prepare, body)
        except _compose.ComposeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    _compose.run_compose, channel, plan, from_addr=from_addr
                ),
                timeout=_compose.COMPOSE_DEADLINE_S,
            )
        except asyncio.TimeoutError:
            result = {
                "ok": False,
                "timed_out": True,
                "detail": f"the mail server did not answer within "
                f"{int(_compose.COMPOSE_DEADLINE_S)} s — check your Drafts or "
                "Sent folder before trying again",
            }
        await d.platform.event_bus.publish(
            _compose.EMAIL_COMPOSED, _compose.ledger_payload(name, plan, result)
        )
        if not result.get("ok"):
            from ...detections.redact import mask as _redact_mask

            safe_detail = str(
                _redact_mask(str(result.get("detail") or "the mail server refused"))
            )[:300]
            raise HTTPException(
                status_code=502,
                detail=safe_detail,
            )
        return {
            "ok": True,
            "mode": plan.mode,
            "channel": name,
            "detail": result.get("detail"),
            "folder": result.get("folder"),
            "refused": result.get("refused") or [],
            "attachments": [p.name for p in plan.attachments],
        }
