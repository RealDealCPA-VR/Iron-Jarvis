"""Your phone, on the PC (next leaps 11-a): pair a phone, switch it off.

The card is ``dashboard/components/settings/YourPhone.tsx`` (Settings ›
Connections › Your phone). Every route here is refused to a paired phone
itself: at its door (``phone/allowed`` "phones") and again here, by the mark
the door puts on what it hands in (``phone.context.from_phone``).

* ``GET /phone``: the setting, whether the door is open (or why not), this
  PC's Tailscale addresses, the code being shown, the paired phones. Never a
  key or its hash.
* ``POST /phone/code`` / ``POST /phone/code/cancel``: show or drop the six
  digits (a new press replaces the old code).
* ``GET /phone/qr.svg?address=``: the QR code of ``http://<address>:<port>
  /pair`` for one of this PC's Tailscale addresses. The code is typed, never
  in the QR.
* ``PATCH /phone/devices/{id}`` (name), ``POST /phone/devices/{id}/off``
  (also closes that phone's open sockets at once), ``DELETE
  /phone/devices/{id}``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from ...peers import codes as C
from ...phone import devices as D
from ...phone import network as N
from ...phone.context import from_phone

log = logging.getLogger("iron_jarvis.daemon.phone")

NOT_FROM_PHONE = (
    "Paired phones are added and switched off on your PC. Open this on your PC: Settings › Connections › "
    "Your phone."
)
DOOR_OFF = (
    "Turn on “Let a paired phone reach this PC” first, then press Add your phone."
)
NO_TAILSCALE = (
    "Tailscale is not running on this PC. Install Tailscale on this PC and on your phone, sign in to both "
    "with the same account, then press Add your phone again."
)
NOT_RUNNING_YET = "The door for your phone is still opening. Try again in a moment."
NO_SUCH_PHONE = "That phone is not paired with this PC."
NOT_AN_ADDRESS = "That is not one of this PC's Tailscale addresses."
#: Where the card is.
HREF = "/settings?section=connections-phone"
PLACE = "Settings › Connections › Your phone"


class RenameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


def _refuse_phone(request: Request) -> None:
    if from_phone(request.scope):
        raise HTTPException(status_code=403, detail=NOT_FROM_PHONE)


def door_of(d: Any) -> Any:
    return getattr(d.platform, "phone_door", None)


def view(d: Any) -> dict[str, Any]:
    """The card's whole state. BLOCKING (the store's first read, the
    network cards)."""
    door = door_of(d)
    on = bool(getattr(d.platform.config, "phone_access", False))
    port = int(getattr(d.platform.config, "phone_port", 8789) or 8789)
    state = door.view() if door is not None else {"on": on, "running": False, "port": port, "error": ""}
    addresses = N.tailscale_addresses()
    code = None
    if door is not None:
        active = door.codes.active()
        if active:
            code = {"shown": C.shown(active[0]), "expires_at": active[1].isoformat()}
    phones = D.store_for(d.platform).list()
    return {
        "on": on,
        "running": bool(state.get("running")),
        "port": state.get("port") or port,
        "error": state.get("error") or "",
        "addresses": addresses,
        "pair_urls": [N.pair_address(a, state.get("port") or port) for a in addresses],
        "code": code,
        "phones": phones,
        "tailscale": bool(addresses),
        "words": "" if addresses or not on else NO_TAILSCALE,
    }


async def publish(d: Any, kind: str, payload: dict[str, Any]) -> None:
    try:
        await d.platform.event_bus.publish(kind, payload)
    except Exception:  # noqa: BLE001 — the change stands either way
        log.debug("could not publish %s", kind, exc_info=True)


async def switch_off(d: Any, phone_id: str) -> dict[str, Any]:
    """Switch one phone off (the card's press and chat's ``phone_switch_off``):
    its next request is refused and its open sockets close at once. Raises
    HTTPException(404) for no such phone."""
    door = door_of(d)
    if door is not None:
        got = await door.switch_off(phone_id)
    else:
        got, closers = await asyncio.to_thread(lambda: D.store_for(d.platform).switch_off(phone_id))
        D.close_all(closers)
    if got is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_PHONE)
    await publish(d, "phone.changed", {"phone_id": got["id"], "what": "off"})
    return got


def register(app: FastAPI, d: Any) -> None:
    """Install the /phone routes (the PC's side)."""

    @app.get("/phone")
    async def phone_state(request: Request) -> dict[str, Any]:
        _refuse_phone(request)
        return await asyncio.to_thread(view, d)

    @app.post("/phone/code")
    async def phone_code(request: Request) -> dict[str, Any]:
        _refuse_phone(request)
        door = door_of(d)
        if not bool(getattr(d.platform.config, "phone_access", False)) or door is None:
            raise HTTPException(status_code=409, detail=DOOR_OFF)
        if not door.running:
            raise HTTPException(status_code=409, detail=door.error or NOT_RUNNING_YET)
        if not await asyncio.to_thread(N.tailscale_addresses):
            raise HTTPException(status_code=409, detail=NO_TAILSCALE)
        door.codes.make()
        return await asyncio.to_thread(view, d)

    @app.post("/phone/code/cancel")
    async def phone_code_cancel(request: Request) -> dict[str, Any]:
        _refuse_phone(request)
        door = door_of(d)
        if door is not None:
            door.codes.cancel()
        return await asyncio.to_thread(view, d)

    @app.get("/phone/qr.svg")
    async def phone_qr(request: Request, address: str = "") -> Response:
        _refuse_phone(request)
        ours = await asyncio.to_thread(N.tailscale_addresses)
        if address not in ours:
            raise HTTPException(status_code=400, detail=NOT_AN_ADDRESS)
        door = door_of(d)
        port = (door.port if door is not None and door.port else None) or int(
            getattr(d.platform.config, "phone_port", 8789) or 8789
        )
        svg = await asyncio.to_thread(_qr_svg, N.pair_address(address, port))
        return Response(content=svg, media_type="image/svg+xml", headers={"cache-control": "no-store"})

    @app.patch("/phone/devices/{phone_id}")
    async def phone_rename(request: Request, phone_id: str, body: RenameBody) -> dict[str, Any]:
        _refuse_phone(request)
        got = await asyncio.to_thread(lambda: D.store_for(d.platform).rename(phone_id, body.name))
        if got is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_PHONE)
        await publish(d, "phone.changed", {"phone_id": got["id"], "what": "renamed"})
        return got

    @app.post("/phone/devices/{phone_id}/off")
    async def phone_off(request: Request, phone_id: str) -> dict[str, Any]:
        _refuse_phone(request)
        got = await switch_off(d, phone_id)
        return {**got, "said": f"{got['name']} is switched off. It can no longer open Iron Jarvis."}

    @app.delete("/phone/devices/{phone_id}")
    async def phone_remove(request: Request, phone_id: str) -> dict[str, Any]:
        _refuse_phone(request)
        door = door_of(d)
        if door is not None:
            got = await door.remove(phone_id)
        else:
            got, closers = await asyncio.to_thread(lambda: D.store_for(d.platform).remove(phone_id))
            D.close_all(closers)
        if got is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_PHONE)
        await publish(d, "phone.changed", {"phone_id": got["id"], "what": "removed"})
        return {"ok": True, "said": f"{got['name']} was removed from this PC."}


def _qr_svg(text: str) -> bytes:
    """A QR code of ``text`` as SVG (``segno``, pure Python). BLOCKING."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=6, border=2, dark="#000000", light="#ffffff",
                                    xmldecl=False, svgns=True, title="Pair your phone")
    return out.getvalue()
