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
from ...phone.context import FROM_PHONE, UNREADABLE, from_phone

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

    @app.get("/phone/sessions/{thread_id}/deliverables")
    async def phone_session_deliverables(request: Request, thread_id: str) -> dict[str, Any]:
        """v1.806.0: read-only deliverable & check receipts + safe workspace
        filenames for a conversation/session.

        Enforces daemon auth (via ``TokenAuthMiddleware``) and verifies paired
        phone device status off-loop whenever the request carries a paired-phone
        mark (fail-closed on unknown, unreadable, or switched-off devices). All
        SQLite and disk reads run off the event loop via ``asyncio.to_thread``.
        Never returns raw file contents, secrets, or paths escaping the
        workspace.
        """
        if from_phone(request.scope):
            phone_id = str(request.scope.get("ij_phone") or FROM_PHONE.get() or "").strip()
            if not phone_id or phone_id == UNREADABLE:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)
            active = await asyncio.to_thread(_phone_device_active, d.platform, phone_id)
            if not active:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)

        payload = await asyncio.to_thread(_read_session_deliverables, d.platform, thread_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="That session could not be found.")
        return payload


_DELIVERABLES_MAX_FILES = 50
_DELIVERABLES_MAX_VISITED = 500
_DELIVERABLES_MAX_DEPTH = 3
_DELIVERABLES_PRUNE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".next", "dist", "build",
    "secrets", ".ironjarvis", ".ssh", ".gnupg", ".aws",
})
_SECRET_FILE_EXTS = frozenset({
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".env",
})
_SECRET_FILE_NAMES = frozenset({
    ".env", "token.txt", "credentials.json", "secrets.json", "secrets.yaml",
    "secrets.yml", "secrets.toml", "id_rsa", "id_ed25519", "id_ecdsa",
    "id_dsa", ".npmrc", ".pypirc", ".netrc", "ironjarvis.db",
})


def _phone_device_active(platform: Any, phone_id: str) -> bool:
    """True iff *phone_id* is a currently active paired phone. BLOCKING."""
    try:
        for item in D.store_for(platform).list():
            if str(item.get("id") or "") == phone_id:
                return bool(item.get("on"))
        return False
    except Exception:  # noqa: BLE001 — fail closed
        return False


def _is_secret_filename(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or low.startswith(".env"):
        return True
    if low in _SECRET_FILE_NAMES:
        return True
    for ext in _SECRET_FILE_EXTS:
        if low.endswith(ext):
            return True
    if "secret" in low or "credential" in low or "private_key" in low or "private-key" in low:
        return True
    if low.endswith(".db") or low.endswith(".db-wal") or low.endswith(".db-shm"):
        return True
    return False


def _is_unc_path(raw: str) -> bool:
    s = str(raw or "").strip()
    return s.startswith("\\\\") or s.startswith("//")


def _safe_rel_inside_workspace(candidate: Any, workspace_root: Any) -> str:
    """Return a clean POSIX relative path ONLY when *candidate* resolves inside
    *workspace_root* and is not a secret filename; else ``""``."""
    from pathlib import Path

    if workspace_root is None:
        return ""
    ws_raw = str(workspace_root or "").strip()
    raw = str(candidate or "").strip()
    if not ws_raw or not raw or _is_unc_path(ws_raw) or _is_unc_path(raw):
        return ""
    try:
        ws = Path(ws_raw).resolve(strict=False)
        p = Path(raw)
        if not p.is_absolute():
            p = ws / p
        resolved = p.resolve(strict=False)
        rel = resolved.relative_to(ws)
    except (ValueError, OSError):
        return ""
    parts = rel.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return ""
    if any(part.lower() in _DELIVERABLES_PRUNE_DIRS or part.startswith(".") for part in parts):
        return ""
    if _is_secret_filename(parts[-1]):
        return ""
    return "/".join(parts)


def _list_safe_workspace_files(workspace_dir: str) -> tuple[list[dict[str, Any]], bool]:
    """Bounded walk of *workspace_dir* returning safe metadata (never contents,
    never secret files, never UNC paths, never symlink escapes). BLOCKING."""
    import os
    from datetime import datetime, timezone
    from pathlib import Path

    if not workspace_dir or _is_unc_path(workspace_dir):
        return [], False
    try:
        ws = Path(workspace_dir).resolve(strict=False)
        if not ws.is_dir():
            return [], False
    except OSError:
        return [], False

    found: list[tuple[float, dict[str, Any]]] = []
    visited = 0
    truncated = False
    base_depth = len(ws.parts)

    for root, dirs, files in os.walk(ws, followlinks=False):
        root_path = Path(root)
        depth = len(root_path.parts) - base_depth
        if depth >= _DELIVERABLES_MAX_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = sorted(
                d for d in dirs
                if d.lower() not in _DELIVERABLES_PRUNE_DIRS
                and not d.startswith(".")
                and not os.path.islink(root_path / d)
            )
        for fname in sorted(files):
            visited += 1
            if visited > _DELIVERABLES_MAX_VISITED:
                truncated = True
                break
            if fname.startswith(".") or _is_secret_filename(fname):
                continue
            full = root_path / fname
            if os.path.islink(full):
                continue
            rel_posix = _safe_rel_inside_workspace(full, ws)
            if not rel_posix:
                continue
            try:
                st = full.stat()
                if not os.path.isfile(full):
                    continue
                found.append(
                    (
                        float(st.st_mtime),
                        {
                            "name": fname[:200],
                            "rel_path": rel_posix[:400],
                            "size": int(st.st_size),
                            "modified_at": datetime.fromtimestamp(
                                st.st_mtime, tz=timezone.utc
                            ).isoformat(),
                            "ext": full.suffix.lower()[:20],
                        },
                    )
                )
            except OSError:
                continue
        if truncated:
            break

    found.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
    if len(found) > _DELIVERABLES_MAX_FILES:
        truncated = True
        found = found[:_DELIVERABLES_MAX_FILES]
    return [entry for _mtime, entry in found], truncated


def _read_session_deliverables(platform: Any, thread_id: str) -> dict[str, Any] | None:
    """Read recorded check receipts, deliverable records, and safe workspace
    filenames for *thread_id*. Returns ``None`` when unknown. BLOCKING."""
    import json

    from ...checks import record as CR
    from ...core.db import session_scope
    from ...core.models import ChatThreadRecord, Project, Session
    from ...detections.redact import mask
    from ...providers.egress import setup_local_only_read
    from ...scheduling.knobs import session_options

    tid = str(thread_id or "").strip()
    if not tid:
        return None

    workspace_dir = ""
    title = ""
    local_only = False
    linked_sessions: list[str] = []
    recorded_deliverables: list[dict[str, Any]] = []
    seen_deliverables: set[str] = set()

    with session_scope(platform.engine) as db:
        thread = db.get(ChatThreadRecord, tid)
        sess = db.get(Session, tid)
        if thread is None and sess is None:
            return None

        if thread is not None:
            title = str(thread.title or "").strip()
            lo_read = setup_local_only_read(thread.setup_json)
            local_only = lo_read is not False
            try:
                setup = json.loads(thread.setup_json or "{}")
                if not isinstance(setup, dict):
                    setup = {}
            except (TypeError, ValueError):
                setup = {}
            workspace_dir = str(setup.get("workspace_dir") or "").strip()
            if not workspace_dir and thread.project_id:
                proj = db.get(Project, thread.project_id)
                if proj is not None:
                    workspace_dir = str(getattr(proj, "root", "") or "").strip()

            try:
                msgs = json.loads(thread.messages_json or "[]")
            except (TypeError, ValueError):
                msgs = []
            if isinstance(msgs, list):
                for msg in reversed(msgs):
                    if not isinstance(msg, dict):
                        continue
                    for sid_key in ("sessionId", "fromSession"):
                        sid = str(msg.get(sid_key) or "").strip()
                        if sid and sid != "chat" and sid not in linked_sessions:
                            linked_sessions.append(sid)
                    docs = msg.get("documents")
                    if isinstance(docs, list):
                        for doc in docs:
                            if not isinstance(doc, dict):
                                continue
                            raw_path = str(doc.get("path") or doc.get("file") or doc.get("name") or "").strip()
                            if ".." in raw_path.replace("\\", "/").split("/"):
                                continue
                            rel = _safe_rel_inside_workspace(raw_path, workspace_dir) if workspace_dir else ""
                            base = CR.file_name(raw_path)
                            if not base or _is_secret_filename(base):
                                continue
                            # If a workspace is set and an absolute path escapes it, skip!
                            if workspace_dir and raw_path and not rel:
                                from pathlib import Path as _P

                                if _P(raw_path).is_absolute():
                                    continue
                            key = rel or base
                            if key in seen_deliverables:
                                continue
                            seen_deliverables.add(key)
                            recorded_deliverables.append(
                                {
                                    "name": str(mask(base) or "")[:200],
                                    "rel_path": rel[:400] if rel else "",
                                    "kind": str(doc.get("kind") or doc.get("type") or "")[:40],
                                    "turn_id": str(msg.get("turnId") or msg.get("turn_id") or "")[:80],
                                }
                            )
                    checked = msg.get("checked")
                    if isinstance(checked, dict):
                        items = checked.get("items") or checked.get("rows")
                        if isinstance(items, list):
                            for it in items:
                                if not isinstance(it, dict):
                                    continue
                                fname = CR.file_name(it.get("file") or "")
                                if not fname or _is_secret_filename(fname) or fname in seen_deliverables:
                                    continue
                                seen_deliverables.add(fname)
                                recorded_deliverables.append(
                                    {
                                        "name": str(mask(fname) or "")[:200],
                                        "rel_path": _safe_rel_inside_workspace(fname, workspace_dir) if workspace_dir else "",
                                        "kind": str(it.get("check") or "")[:40],
                                        "result": str(it.get("result") or "")[:30],
                                        "turn_id": str(msg.get("turnId") or msg.get("turn_id") or "")[:80],
                                    }
                                )

        if sess is not None:
            if not title:
                title = str(sess.task or "").strip()
            if not workspace_dir:
                workspace_dir = str(sess.workspace_path or "").strip()
            if session_options(sess).get("local_only") is True:
                local_only = True
            if tid not in linked_sessions:
                linked_sessions.append(tid)

    # Read CheckRecord rows for the thread and any linked sessions.
    check_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in CR.for_thread(platform.engine, tid, limit=60):
        rid = str(row.get("id") or "")
        if rid and rid not in seen_ids:
            seen_ids.add(rid)
            check_rows.append(row)
    for sid in linked_sessions[:10]:
        for row in CR.for_session(platform.engine, sid, limit=60):
            rid = str(row.get("id") or "")
            if rid and rid not in seen_ids:
                seen_ids.add(rid)
                check_rows.append(row)

    summary_line, summary_tone = CR.line_for(check_rows)
    clean_checks: list[dict[str, Any]] = []
    for row in check_rows[:60]:
        fname = CR.file_name(row.get("file") or "")
        if fname and _is_secret_filename(fname):
            continue
        clean_checks.append(
            {
                "id": str(row.get("id") or ""),
                "check": str(row.get("check") or ""),
                "file": str(mask(fname) or "")[:200],
                "folder": str(mask(CR.file_name(row.get("folder") or "")) or "")[:60],
                "result": str(row.get("result") or ""),
                "detail": str(mask(str(row.get("detail") or "")) or "")[:300],
                "by": CR.who_words(row.get("by")),
                "at": str(row.get("at") or ""),
                "turn_id": str(row.get("turn_id") or ""),
            }
        )
        if fname and fname not in seen_deliverables:
            seen_deliverables.add(fname)
            recorded_deliverables.append(
                {
                    "name": str(mask(fname) or "")[:200],
                    "rel_path": _safe_rel_inside_workspace(fname, workspace_dir) if workspace_dir else "",
                    "kind": str(row.get("check") or "")[:40],
                    "result": str(row.get("result") or "")[:30],
                    "turn_id": str(row.get("turn_id") or ""),
                }
            )

    workspace_files, truncated = _list_safe_workspace_files(workspace_dir)
    clean_title = " ".join(str(mask(title) or "").split())[:120]

    return {
        "thread_id": tid,
        "title": clean_title,
        "local_only": bool(local_only),
        "summary_line": str(mask(summary_line) or ""),
        "summary_tone": summary_tone,
        "checks": clean_checks,
        "deliverables": recorded_deliverables[:_DELIVERABLES_MAX_FILES],
        "workspace_files": workspace_files,
        "truncated": bool(truncated),
    }


def _qr_svg(text: str) -> bytes:
    """A QR code of ``text`` as SVG (``segno``, pure Python). BLOCKING."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=6, border=2, dark="#000000", light="#ffffff",
                                    xmldecl=False, svgns=True, title="Pair your phone")
    return out.getvalue()
