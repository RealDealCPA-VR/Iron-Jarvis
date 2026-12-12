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
* Next leaps 11-c, the secure address (``phone/secure``): ``GET
  /phone/secure`` (whether the ``tailscale`` program is here, this PC's name
  on the Tailscale network, whether the door already has its https address; read only
  while the door is open), ``POST /phone/secure {confirm}`` (ASKS FIRST:
  without ``confirm`` it answers 409 with the ask and runs nothing; a
  Tailscale that is missing, stopped or without HTTPS certificates is refused
  in words), ``POST /phone/secure/off``.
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
from ...phone import secure as S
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


class SecureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The card's ask was answered yes ("Use it"). Without it nothing runs.
    confirm: bool = False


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
    door_port = state.get("port") or port
    pair_urls = [N.pair_address(a, door_port) for a in addresses]
    # 11-c: with its secure address the door is opened there, and the code
    # and its QR lead there (the record; GET /phone/secure puts it right).
    secure_name = S.recorded_name(d.platform, door_port) if addresses and state.get("running") else ""
    if secure_name:
        addresses, pair_urls = [secure_name], [S.pair_url(secure_name)]
    # H-24: which destinations' alerts end with the link and why each other
    # one does not: the same lines chat's phone_status says.
    from ...phone import links as L

    link_lines = L.link_lines(d.platform)
    return {
        "on": on,
        "running": bool(state.get("running")),
        "port": door_port,
        "error": state.get("error") or "",
        "addresses": addresses,
        "pair_urls": pair_urls,
        "secure_address": f"https://{secure_name}" if secure_name else "",
        "code": code,
        "phones": phones,
        "tailscale": bool(addresses),
        "words": "" if addresses or not on else NO_TAILSCALE,
        "link_lines": link_lines,
        "alert_links": bool(link_lines) and L.any_link_destination(getattr(d.platform, "notifier", None)),
    }


async def _secure_changed(d: Any, on: bool) -> None:
    await publish(d, "phone.secure_address", {"on": bool(on)})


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
        door = door_of(d)
        port = (door.port if door is not None and door.port else None) or int(
            getattr(d.platform.config, "phone_port", 8789) or 8789
        )
        secure_name = await asyncio.to_thread(S.recorded_name, d.platform, port)
        if address and secure_name and address == secure_name:
            # 11-c: the secure address's own pairing page.
            svg = await asyncio.to_thread(_qr_svg, S.pair_url(secure_name))
            return Response(content=svg, media_type="image/svg+xml", headers={"cache-control": "no-store"})
        if address not in ours:
            raise HTTPException(status_code=400, detail=NOT_AN_ADDRESS)
        svg = await asyncio.to_thread(_qr_svg, N.pair_address(address, port))
        return Response(content=svg, media_type="image/svg+xml", headers={"cache-control": "no-store"})

    # ---------------------------------------------------------- 11-c
    @app.get("/phone/secure")
    async def phone_secure(request: Request) -> dict[str, Any]:
        """The secure address, as Tailscale tells it (bounded reads, off
        the loop); nothing is asked of Tailscale while the door is closed."""
        _refuse_phone(request)
        return await asyncio.to_thread(S.offer, d.platform)

    @app.post("/phone/secure")
    async def phone_secure_on(request: Request, body: SecureBody) -> dict[str, Any]:
        _refuse_phone(request)

        def _check() -> str:
            door = door_of(d)
            if not bool(getattr(d.platform.config, "phone_access", False)) or door is None or not door.running:
                return S.NO_DOOR
            return ""

        try:
            # Without ``confirm`` this answers the ask (409, its words) and
            # runs nothing (``secure.AskFirst``).
            got = await asyncio.to_thread(lambda: S.turn_on(d.platform, confirmed=body.confirm, run_check=_check))
        except S.SecureError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        # Written only when THIS press changed the record (``changed`` is
        # decided under the press lock): an address the card's read already
        # adopted, or a second press, writes no second row.
        if got.get("changed"):
            await _secure_changed(d, True)
        view_now = await asyncio.to_thread(S.offer, d.platform)
        return {**view_now, "said": got["said"]}

    @app.post("/phone/secure/off")
    async def phone_secure_off(request: Request) -> dict[str, Any]:
        _refuse_phone(request)
        try:
            got = await asyncio.to_thread(S.turn_off, d.platform)
        except S.SecureError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        if got.get("changed"):
            await _secure_changed(d, False)
        view_now = await asyncio.to_thread(S.offer, d.platform)
        return {**view_now, "said": got["said"]}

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
