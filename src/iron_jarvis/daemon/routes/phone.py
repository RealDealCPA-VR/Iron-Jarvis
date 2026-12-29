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
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.background import BackgroundTask

from ...peers import codes as C
from ...phone import devices as D
from ...phone import network as N
from ...phone import secure as S
from ...phone.context import UNREADABLE, from_phone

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
        phone_id = from_phone(request.scope)
        if phone_id:
            if phone_id == UNREADABLE:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)
            active = await asyncio.to_thread(_phone_device_active, d.platform, phone_id)
            if not active:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)

        payload = await asyncio.to_thread(_read_session_deliverables, d.platform, thread_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="That session could not be found.")
        return payload

    @app.get("/phone/sessions/{thread_id}/deliverables/file")
    async def phone_session_deliverable_file(
        request: Request, thread_id: str, rel_path: str = "", download: bool = False
    ) -> StreamingResponse:
        """P0-9: scoped, phone-safe download/preview stream for one workspace
        deliverable of ``thread_id``.

        Enforces:
        1. Re-verification of ``from_phone()`` + ``_phone_device_active`` (fail
           closed 403 on unknown, unreadable, or switched-off devices).
        2. Zero-stat lexical validation of ``rel_path`` BEFORE any DB/FS I/O
           (rejecting traversal, UNC, drive letters/ADS, NUL, dotfiles,
           ``.git``/pruned dirs, and secret filenames).
        3. ``Local only`` boundary (fail-closed 403 when Local only is on or
           the session's setup JSON cannot be parsed).
        4. Strict workspace confinement (rejecting symlinks, Windows NTFS
           junctions, reparse points, and non-regular files).
        5. Off-loop chunked streaming through ``StreamingResponse`` (never
           ``pathsend``/``FileResponse``) so ``PhoneDoor._Masker`` masks every
           byte and zero host paths are ever exposed in headers or errors.
        """
        phone_id = from_phone(request.scope)
        if phone_id:
            if phone_id == UNREADABLE:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)
            active = await asyncio.to_thread(_phone_device_active, d.platform, phone_id)
            if not active:
                raise HTTPException(status_code=403, detail=NO_SUCH_PHONE)

        # 1. Zero-stat lexical check FIRST (zero DB or filesystem I/O).
        clean_rel = _validate_deliverable_rel_path(rel_path)
        if not clean_rel:
            raise HTTPException(status_code=400, detail="That file path is not allowed.")

        # 2. Off-loop session/Local-only/workspace resolution + O_NOFOLLOW open
        #    (eliminates TOCTOU between path validation and file open).
        status_code, detail, opened_info = await asyncio.to_thread(
            _open_deliverable_file, d.platform, thread_id, clean_rel
        )
        if opened_info is None:
            raise HTTPException(status_code=status_code, detail=detail)

        fh, leaf_name, suffix, _size_bytes = opened_info
        # C3-C3: coordinate off-loop reads and event-loop close so disconnecting
        # mid-read never blocks the event loop on CPython's io.BufferedReader lock.
        fh_lock = threading.Lock()
        reading = False
        want_close = False
        closed = False

        def _do_close() -> None:
            try:
                if not getattr(fh, "closed", False):
                    fh.close()
            except (OSError, ValueError):
                pass

        def _close_fh() -> None:
            nonlocal want_close, closed
            should_close = False
            with fh_lock:
                want_close = True
                if not reading and not closed:
                    closed = True
                    should_close = True
            if should_close:
                _do_close()

        def _read_chunk(size: int) -> bytes:
            nonlocal reading, closed
            with fh_lock:
                if want_close or closed:
                    return b""
                reading = True
            should_close = False
            try:
                return fh.read(size)
            except (OSError, ValueError):
                with fh_lock:
                    if want_close or closed:
                        return b""
                raise
            finally:
                with fh_lock:
                    reading = False
                    if want_close and not closed:
                        closed = True
                        should_close = True
                if should_close:
                    _do_close()

        try:
            safe_inline = (not download) and (suffix in _DELIVERABLE_INLINE_MEDIA)
            media_type = _DELIVERABLE_INLINE_MEDIA[suffix] if safe_inline else "application/octet-stream"
            disposition_kind = "inline" if safe_inline else "attachment"
            # Omit hard-coded Content-Length on StreamingResponse so a file shrinking
            # mid-stream never raises an ASGI Content-Length protocol mismatch.
            headers = {
                "Content-Disposition": _safe_content_disposition(disposition_kind, leaf_name),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            }

            async def _stream_chunks():
                try:
                    remaining = _DELIVERABLE_MAX_DOWNLOAD_BYTES
                    while remaining > 0:
                        chunk = await asyncio.to_thread(_read_chunk, min(_DELIVERABLE_CHUNK_BYTES, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk
                finally:
                    # C2-22 / C3-C3: close immediately if idle, or defer to the
                    # active worker read's finally without stalling the loop.
                    _close_fh()

            return _ClosingStreamingResponse(
                _stream_chunks(),
                media_type=media_type,
                headers=headers,
                background=BackgroundTask(_close_fh),
                on_close=_close_fh,
            )
        except BaseException:
            _close_fh()
            raise


class _ClosingStreamingResponse(StreamingResponse):
    """StreamingResponse that also guarantees ``on_close`` runs on exit even if
    the client disconnects before iteration starts or ASGI 2.4 raises early."""

    def __init__(self, *args: Any, on_close: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if callable(self._on_close):
                self._on_close()


_DELIVERABLES_MAX_FILES = 50
_DELIVERABLES_MAX_VISITED = 500
_DELIVERABLES_MAX_DEPTH = 3
_DELIVERABLE_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_DELIVERABLE_CHUNK_BYTES = 64 * 1024
_DELIVERABLE_INLINE_MEDIA: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_LOCAL_ONLY_FILE_REFUSAL = (
    "Local only is on for this chat, so its files stay on your PC. Open this on your PC to view or download it."
)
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


def _is_unc_or_unsafe_raw(raw: Any) -> bool:
    """Pure string-level guard (ZERO filesystem I/O): catches UNC/SMB paths
    (including mixed slashes ``\\/`` and ``/\\``), NUL bytes, and NTFS
    alternate data streams (``:`` outside a leading Windows drive letter)."""
    s = str(raw or "").strip()
    if not s:
        return False
    if "\x00" in s:
        return True
    norm = s.replace("\\", "/")
    if norm.startswith("//"):
        return True
    parts = [p for p in norm.split("/") if p]
    for idx, part in enumerate(parts):
        if ":" in part:
            # Only a single leading Windows drive designator like "C:" is allowed.
            if not (idx == 0 and len(part) == 2 and part[0].isalpha() and part[1] == ":"):
                return True
    return False


def _is_reparse_or_link(path: Any) -> bool:
    """True for symlinks, Windows NTFS directory junctions, or any reparse
    point (fail-closed on OSError). BLOCKING (one lstat)."""
    import os
    import stat

    try:
        if os.path.islink(path):
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if getattr(st, "st_file_attributes", 0) & reparse_flag:
            return True
        return False
    except OSError:
        return True


def _raw_path_has_blocked_segment(raw: Any) -> bool:
    """Pure string check: rejects UNC/NUL/ADS, ``..``, hidden/dotfile segments
    (e.g. ``.env``, ``.bashrc``, ``.git/config``), pruned dirs, and secret
    filenames."""
    s = str(raw or "").strip()
    if not s or _is_unc_or_unsafe_raw(s):
        return True
    norm = s.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    start_idx = 1 if (len(parts[0]) == 2 and parts[0][0].isalpha() and parts[0][1] == ":") else 0
    rel_parts = parts[start_idx:]
    if not rel_parts:
        return True
    for part in rel_parts:
        if part in (".", ".."):
            return True
        if part.startswith(".") or part.lower() in _DELIVERABLES_PRUNE_DIRS:
            return True
    return _is_secret_filename(rel_parts[-1])


def _is_root_or_drive_relative(raw: Any) -> bool:
    s = str(raw or "").strip()
    if not s:
        return False
    norm = s.replace("\\", "/")
    if norm.startswith("/"):
        return True
    return len(norm) >= 2 and norm[0].isalpha() and norm[1] == ":"


def _safe_rel_inside_workspace(candidate: Any, workspace_root: Any) -> str:
    """Return a clean POSIX relative path ONLY when *candidate* resolves inside
    *workspace_root*, crosses no symlink/NTFS junction, and holds no blocked
    segment or secret filename; else ``""``."""
    from pathlib import Path

    if workspace_root is None:
        return ""
    ws_raw = str(workspace_root or "").strip()
    raw = str(candidate or "").strip()
    if not ws_raw or not raw or _is_unc_or_unsafe_raw(ws_raw) or _is_unc_or_unsafe_raw(raw):
        return ""
    if _raw_path_has_blocked_segment(raw):
        return ""
    try:
        ws_path = Path(ws_raw)
        if _is_reparse_or_link(ws_path):
            return ""
        ws = ws_path.resolve(strict=False)
        norm_raw = raw.replace("\\", "/")
        # Reject Windows root-relative paths like "/Windows/win.ini" (on Windows
        # Path("/Windows/win.ini").is_absolute() is False, yet it targets the drive root).
        if norm_raw.startswith("/") and not Path(raw).is_absolute():
            return ""
        p = Path(raw)
        if not p.is_absolute():
            p = ws / p
        # Reject symlinks/NTFS junctions on the candidate or any ancestor inside ws.
        try:
            unres_rel = p.relative_to(ws)
            cur = ws
            for seg in unres_rel.parts:
                cur = cur / seg
                if cur.exists() or cur.is_symlink():
                    if _is_reparse_or_link(cur):
                        return ""
        except ValueError:
            pass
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


def _validate_deliverable_rel_path(raw: Any) -> str:
    """Pure ZERO-STAT lexical guard for ``rel_path`` on deliverable download.

    Returns a clean POSIX relative path or ``""`` on any disallowed input
    (empty, too long, absolute/drive/UNC, NUL/control chars, ADS ``:``,
    ``..``/``.`` segments, dotfiles, pruned dirs, or secret filenames).
    Never touches the filesystem."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s or len(s) > 400:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        return ""
    if _is_unc_or_unsafe_raw(s) or _is_root_or_drive_relative(s):
        return ""
    if ":" in s:
        return ""
    norm = s.replace("\\", "/")
    if norm.startswith("/") or norm.endswith("/") or "//" in norm:
        return ""
    parts = norm.split("/")
    if not parts or len(parts) > _DELIVERABLES_MAX_DEPTH + 4:
        return ""
    for part in parts:
        if not part or part in (".", ".."):
            return ""
        # Reject leading/trailing whitespace or trailing dots so Windows path
        # normalization (e.g. "token.txt." or "credentials.json ") fails at the
        # zero-stat lexical gate before touching DB or disk.
        if part != part.strip() or part.endswith("."):
            return ""
        if part.startswith(".") or part.lower() in _DELIVERABLES_PRUNE_DIRS:
            return ""
    if _is_secret_filename(parts[-1]):
        return ""
    return "/".join(parts)


def _safe_content_disposition(kind: str, leaf_name: str) -> str:
    """Build a safe ``Content-Disposition`` header using ONLY the sanitized
    leaf filename (zero directory segments, zero CR/LF/quote injection)."""
    from urllib.parse import quote

    clean = "".join(ch for ch in str(leaf_name or "file") if 32 <= ord(ch) < 127 and ch not in '/\\";\r\n')
    clean = clean.strip() or "file"
    ascii_name = clean[:180]
    utf8_name = quote("".join(ch for ch in str(leaf_name or "file") if ord(ch) >= 32 and ch not in '/\\\r\n')[:180], safe="")
    return f'{kind}; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name or "file"}'


def _open_deliverable_nofollow(file_path: str):
    """Open a verified regular file read-only without following symlinks when
    the OS supports ``O_NOFOLLOW``. BLOCKING."""
    import os

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(file_path, flags)
    return os.fdopen(fd, "rb")


def _resolve_deliverable_file(
    platform: Any, thread_id: str, clean_rel: str
) -> tuple[int, str, tuple[str, str, str, int] | None]:
    """Resolve ``clean_rel`` strictly inside ``thread_id``'s workspace while
    enforcing Local only, link/junction rejection, and fs policy. BLOCKING.
    Returns ``(status, detail, (abs_path, leaf_name, suffix, size) | None)``
    with ZERO host paths in any error detail."""
    import json
    import os
    import stat
    from pathlib import Path

    from ...core.db import session_scope
    from ...core.fs_policy import fs_read_ok, is_protected_path
    from ...core.models import ChatThreadRecord, Project, Session
    from ...providers.egress import setup_local_only_read

    tid = str(thread_id or "").strip()
    if not tid:
        return 404, "That session could not be found.", None

    workspace_dir = ""
    local_only = False

    with session_scope(platform.engine) as db:
        thread = db.get(ChatThreadRecord, tid)
        sess = db.get(Session, tid)
        if thread is None and sess is None:
            return 404, "That session could not be found.", None

        if thread is not None:
            if setup_local_only_read(thread.setup_json) is not False:
                local_only = True
            try:
                setup = json.loads(thread.setup_json or "{}")
                if not isinstance(setup, dict):
                    setup = {}
            except (TypeError, ValueError):
                setup = {}
                local_only = True
            workspace_dir = str(setup.get("workspace_dir") or "").strip()
            if not workspace_dir and thread.project_id:
                proj = db.get(Project, thread.project_id)
                if proj is not None:
                    workspace_dir = str(getattr(proj, "root", "") or "").strip()

        if sess is not None:
            if setup_local_only_read(getattr(sess, "options_json", "")) is not False:
                local_only = True
            if not workspace_dir:
                workspace_dir = str(sess.workspace_path or "").strip()

    if local_only:
        return 403, _LOCAL_ONLY_FILE_REFUSAL, None

    if not workspace_dir or _is_unc_or_unsafe_raw(workspace_dir):
        return 404, "This session has no workspace folder.", None

    try:
        ws_raw = Path(workspace_dir)
        if _is_reparse_or_link(ws_raw):
            return 403, "That file path is not allowed.", None
        ws = ws_raw.resolve(strict=True)
        if not ws.is_dir():
            return 404, "This session has no workspace folder.", None
    except OSError:
        return 404, "This session has no workspace folder.", None

    # Walk every segment from workspace root down to the leaf, rejecting any
    # symlink, Windows NTFS junction, or reparse point at every hop.
    cur = ws
    for seg in clean_rel.split("/"):
        cur = cur / seg
        try:
            st_hop = os.lstat(cur)
        except FileNotFoundError:
            return 404, "That file could not be found.", None
        except OSError:
            return 403, "That file path is not allowed.", None
        if stat.S_ISLNK(st_hop.st_mode) or _is_reparse_or_link(cur):
            return 403, "That file path is not allowed.", None

    try:
        resolved = cur.resolve(strict=True)
        rel = resolved.relative_to(ws)
    except (ValueError, OSError):
        return 403, "That file path is not allowed.", None

    rel_posix = "/".join(rel.parts)
    if not _safe_rel_inside_workspace(resolved, ws) or (
        rel_posix.lower() != clean_rel.lower() if os.name == "nt" else rel_posix != clean_rel
    ):
        return 403, "That file path is not allowed.", None

    try:
        st_final = os.lstat(resolved)
    except OSError:
        return 404, "That file could not be found.", None

    if not stat.S_ISREG(st_final.st_mode) or _is_reparse_or_link(resolved):
        return 403, "That file path is not allowed.", None

    ok_read, _reason = fs_read_ok(str(resolved))
    if not ok_read or is_protected_path(str(resolved)):
        return 403, "That file path is not allowed.", None

    size_bytes = int(st_final.st_size)
    if size_bytes > _DELIVERABLE_MAX_DOWNLOAD_BYTES:
        return 413, "That file is too large to download on your phone. Open it on your PC.", None

    return 200, "", (str(resolved), resolved.name, resolved.suffix.lower(), size_bytes)


def _open_deliverable_file(
    platform: Any, thread_id: str, clean_rel: str
) -> tuple[int, str, tuple[Any, str, str, int] | None]:
    """Resolve and immediately open a deliverable file via ``O_NOFOLLOW``,
    verifying ``fstat`` on the opened descriptor before streaming. BLOCKING."""
    import os
    import stat

    status_code, detail, info = _resolve_deliverable_file(platform, thread_id, clean_rel)
    if info is None:
        return status_code, detail, None
    file_path, leaf_name, suffix, _size_bytes = info
    try:
        fh = _open_deliverable_nofollow(file_path)
    except FileNotFoundError:
        return 404, "That file could not be found.", None
    except OSError:
        return 403, "That file path is not allowed.", None
    try:
        st_fd = os.fstat(fh.fileno())
        if not stat.S_ISREG(st_fd.st_mode):
            fh.close()
            return 403, "That file path is not allowed.", None
        size_fd = int(st_fd.st_size)
        if size_fd > _DELIVERABLE_MAX_DOWNLOAD_BYTES:
            fh.close()
            return 413, "That file is too large to download on your phone. Open it on your PC.", None
        return 200, "", (fh, leaf_name, suffix, size_fd)
    except OSError:
        try:
            fh.close()
        except OSError:
            pass
        return 403, "That file path is not allowed.", None


def _list_safe_workspace_files(workspace_dir: str) -> tuple[list[dict[str, Any]], bool]:
    """Bounded walk of *workspace_dir* returning safe metadata (never contents,
    never secret files, never UNC paths, never symlink/NTFS-junction escapes).
    BLOCKING."""
    import os
    import stat
    from datetime import datetime, timezone
    from pathlib import Path

    from ...core.fs_policy import fs_read_ok, is_protected_path

    if not workspace_dir or _is_unc_or_unsafe_raw(workspace_dir):
        return [], False
    try:
        ws_raw = Path(workspace_dir)
        if _is_reparse_or_link(ws_raw):
            return [], False
        ws = ws_raw.resolve(strict=False)
        if not ws.is_dir():
            return [], False
    except OSError:
        return [], False

    # C17-C13: enforce the same fs_read_ok / is_protected_path gate as
    # _resolve_deliverable_file so paired phones never enumerate files outside
    # configured readable_folders or inside protected roots.
    ok_ws, _reason_ws = fs_read_ok(str(ws))
    if not ok_ws or is_protected_path(str(ws)):
        return [], False

    found: list[tuple[float, dict[str, Any]]] = []
    visited = 0
    truncated = False
    base_depth = len(ws.parts)

    for root, dirs, files in os.walk(ws, followlinks=False):
        root_path = Path(root)
        ok_root, _reason_root = fs_read_ok(str(root_path))
        if not ok_root or is_protected_path(str(root_path)):
            dirs[:] = []
            continue
        depth = len(root_path.parts) - base_depth
        if depth >= _DELIVERABLES_MAX_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = sorted(
                d for d in dirs
                if d.lower() not in _DELIVERABLES_PRUNE_DIRS
                and not d.startswith(".")
                and not _is_reparse_or_link(root_path / d)
                and not is_protected_path(str(root_path / d))
                and fs_read_ok(str(root_path / d))[0]
            )
        for fname in sorted(files):
            visited += 1
            if visited > _DELIVERABLES_MAX_VISITED:
                truncated = True
                break
            if fname.startswith(".") or _is_secret_filename(fname):
                continue
            full = root_path / fname
            if _is_reparse_or_link(full):
                continue
            rel_posix = _safe_rel_inside_workspace(full, ws)
            if not rel_posix:
                continue
            if is_protected_path(str(full)) or not fs_read_ok(str(full))[0]:
                continue
            try:
                st = os.lstat(full)
                if not stat.S_ISREG(st.st_mode):
                    continue
                found.append(
                    (
                        float(st.st_mtime),
                        {
                            "name": fname[:200],
                            "rel_path": rel_posix[:400],
                            "size": int(st.st_size),
                            "size_bytes": int(st.st_size),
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


def _check_row_is_safe(row: dict[str, Any]) -> bool:
    """True when a ``CheckRecord`` row references no secret/dotfile/hidden-dir
    or traversal path (checked BEFORE building ``summary_line``)."""
    raw_file = str(row.get("file") or "").strip()
    raw_folder = str(row.get("folder") or "").strip()
    if raw_file and _raw_path_has_blocked_segment(raw_file):
        return False
    if raw_folder and _raw_path_has_blocked_segment(raw_folder):
        return False
    return True


def _label_is_safe(raw_label: str) -> bool:
    """True when a human check label carries no NUL, traversal, dotfile, pruned
    directory segment, or secret filename (allows punctuation like ``:`` in
    plain text labels such as ``Excel check: Q4.xlsx``)."""
    s = str(raw_label or "").strip()
    if not s or "\x00" in s:
        return False
    norm = s.replace("\\", "/")
    if norm.startswith("//"):
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    for part in parts:
        if part in (".", ".."):
            return False
        if part.startswith(".") or part.lower() in _DELIVERABLES_PRUNE_DIRS:
            return False
    return not _is_secret_filename(parts[-1])


def _read_session_deliverables(platform: Any, thread_id: str) -> dict[str, Any] | None:
    """Read recorded check receipts, deliverable records, and safe workspace
    filenames for *thread_id*. Returns ``None`` when unknown. BLOCKING."""
    import json
    from pathlib import Path

    from ...checks import record as CR
    from ...core.db import session_scope
    from ...core.models import ChatThreadRecord, Project, Session
    from ...detections.redact import mask
    from ...providers.egress import setup_local_only_read

    tid = str(thread_id or "").strip()
    if not tid:
        return None

    workspace_dir = ""
    title = ""
    local_only = False
    linked_sessions: list[str] = []
    recorded_deliverables: list[dict[str, Any]] = []
    seen_deliverables: set[str] = set()
    msg_checks: list[dict[str, Any]] = []
    fallback_summary_line = ""
    fallback_summary_tone = "quiet"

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
                    turn_id = str(msg.get("turnId") or msg.get("turn_id") or "")[:80]
                    for sid_key in ("sessionId", "fromSession"):
                        sid = str(msg.get(sid_key) or "").strip()
                        if sid and sid != "chat" and sid not in linked_sessions:
                            linked_sessions.append(sid)
                    docs = msg.get("documents")
                    if isinstance(docs, list):
                        for doc in docs:
                            if isinstance(doc, str):
                                raw_path = doc.strip()
                                doc_kind = ""
                            elif isinstance(doc, dict):
                                raw_path = str(doc.get("path") or doc.get("file") or doc.get("name") or "").strip()
                                doc_kind = str(doc.get("kind") or doc.get("type") or "")[:40]
                            else:
                                continue
                            if not raw_path or _raw_path_has_blocked_segment(raw_path):
                                continue
                            if workspace_dir:
                                rel = _safe_rel_inside_workspace(raw_path, workspace_dir)
                                if not rel:
                                    continue
                                base = CR.file_name(rel)
                            else:
                                if _is_root_or_drive_relative(raw_path):
                                    continue
                                rel = ""
                                base = CR.file_name(raw_path)
                            if not base or _is_secret_filename(base):
                                continue
                            key = rel or base
                            if key in seen_deliverables:
                                continue
                            seen_deliverables.add(key)
                            recorded_deliverables.append(
                                {
                                    "name": str(mask(base) or "")[:200],
                                    "rel_path": rel[:400] if rel else "",
                                    "kind": doc_kind,
                                    "turn_id": turn_id,
                                }
                            )
                    checked = msg.get("checked")
                    if isinstance(checked, dict):
                        # C2-32: Chat saves `checked.checks` (label/said/who/result/check)
                        # via `checkedForSave()`, while older records may use `items`/`rows`.
                        items: list[Any] = []
                        for key_name in ("checks", "items", "rows"):
                            val = checked.get(key_name)
                            if isinstance(val, list):
                                items.extend(val)
                        block_had_unsafe = False
                        block_added_check = False
                        for it in items:
                            if not isinstance(it, dict):
                                continue
                            raw_file = str(it.get("file") or "").strip()
                            raw_label = str(it.get("label") or "").strip()
                            if raw_file:
                                if _raw_path_has_blocked_segment(raw_file):
                                    block_had_unsafe = True
                                    continue
                                raw_target = raw_file
                                from_file = True
                            elif raw_label:
                                if not _label_is_safe(raw_label):
                                    block_had_unsafe = True
                                    continue
                                raw_target = raw_label
                                from_file = False
                            else:
                                continue

                            fname = CR.file_name(raw_target) if from_file else (
                                CR.file_name(raw_target) if ("/" in raw_target or "\\" in raw_target) else raw_target
                            )
                            if not fname or _is_secret_filename(fname):
                                block_had_unsafe = True
                                continue

                            rel_it = ""
                            if workspace_dir:
                                if from_file:
                                    rel_it = _safe_rel_inside_workspace(raw_target, workspace_dir)
                                    if not rel_it and _is_root_or_drive_relative(raw_target):
                                        continue
                                elif not _raw_path_has_blocked_segment(raw_target):
                                    cand_rel = _safe_rel_inside_workspace(raw_target, workspace_dir)
                                    if cand_rel:
                                        try:
                                            if (Path(workspace_dir) / cand_rel).is_file():
                                                rel_it = cand_rel
                                        except OSError:
                                            rel_it = ""
                                    elif _is_root_or_drive_relative(raw_target):
                                        continue

                            check_code = str(it.get("check") or "")[:40]
                            result_code = str(it.get("result") or "")[:30]
                            detail_text = str(it.get("said") or it.get("detail") or "").strip()
                            who_text = str(it.get("who") or it.get("by") or "").strip()
                            masked_name = str(mask(fname) or "")[:200]
                            masked_detail = str(mask(detail_text) or "")[:300]

                            msg_checks.append(
                                {
                                    "id": str(it.get("id") or ""),
                                    "check": check_code,
                                    "file": masked_name,
                                    "folder": "",
                                    "result": result_code,
                                    "detail": masked_detail,
                                    "by": str(mask(who_text) or "")[:140],
                                    "at": str(it.get("at") or ""),
                                    "turn_id": turn_id,
                                }
                            )
                            block_added_check = True

                            dedupe_key = rel_it or fname
                            if dedupe_key not in seen_deliverables and fname not in seen_deliverables:
                                seen_deliverables.add(dedupe_key)
                                recorded_deliverables.append(
                                    {
                                        "name": masked_name,
                                        "rel_path": rel_it[:400] if rel_it else "",
                                        "kind": check_code,
                                        "result": result_code,
                                        "turn_id": turn_id,
                                    }
                                )
                        if not fallback_summary_line and block_added_check and not block_had_unsafe:
                            raw_line = str(checked.get("line") or "").strip()
                            if raw_line:
                                fallback_summary_line = str(mask(raw_line) or "")[:300]
                                raw_tone = str(checked.get("tone") or "").strip()
                                fallback_summary_tone = raw_tone if raw_tone in ("quiet", "warn") else "quiet"

        if sess is not None:
            if not title:
                from ...goals.goal_list import shown_task_of

                title = shown_task_of(sess).strip()
            if not workspace_dir:
                workspace_dir = str(sess.workspace_path or "").strip()
            if setup_local_only_read(getattr(sess, "options_json", "")) is not False:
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

    # Filter CheckRecord rows BEFORE building summary_line so secret/dotfile
    # rows never leak into either summary_line or checks.
    safe_check_rows = [row for row in check_rows if _check_row_is_safe(row)]
    summary_line, summary_tone = CR.line_for(safe_check_rows)
    clean_checks: list[dict[str, Any]] = []
    seen_check_sigs: set[tuple[str, str, str, str]] = set()
    for row in safe_check_rows[:60]:
        raw_file = str(row.get("file") or "").strip()
        fname = CR.file_name(raw_file)
        masked_fname = str(mask(fname) or "")[:200]
        check_code = str(row.get("check") or "")
        result_code = str(row.get("result") or "")
        turn_id = str(row.get("turn_id") or "")
        seen_check_sigs.add((turn_id, check_code, masked_fname, result_code))
        clean_checks.append(
            {
                "id": str(row.get("id") or ""),
                "check": check_code,
                "file": masked_fname,
                "folder": str(mask(CR.file_name(row.get("folder") or "")) or "")[:60],
                "result": result_code,
                "detail": str(mask(str(row.get("detail") or "")) or "")[:300],
                "by": CR.who_words(row.get("by")),
                "at": str(row.get("at") or ""),
                "turn_id": turn_id,
            }
        )
        # C3-C4: compute workspace-relative path from the raw recorded path so
        # subdirectory deliverables keep their subdir path, dedupe matches
        # docs/msg.checked, and out-of-workspace files never get a fabricated rel_path.
        if fname:
            rel_row = _safe_rel_inside_workspace(raw_file, workspace_dir) if (workspace_dir and raw_file) else ""
            dedupe_key = rel_row or fname
            if dedupe_key not in seen_deliverables:
                seen_deliverables.add(dedupe_key)
                recorded_deliverables.append(
                    {
                        "name": masked_fname,
                        "rel_path": rel_row[:400] if rel_row else "",
                        "kind": check_code[:40],
                        "result": result_code[:30],
                        "turn_id": turn_id,
                    }
                )
    for mc in msg_checks:
        if len(clean_checks) >= 60:
            break
        sig = (mc["turn_id"], mc["check"], mc["file"], mc["result"])
        if sig in seen_check_sigs:
            continue
        seen_check_sigs.add(sig)
        clean_checks.append(mc)
    if not summary_line and fallback_summary_line:
        summary_line = fallback_summary_line
        summary_tone = fallback_summary_tone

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
