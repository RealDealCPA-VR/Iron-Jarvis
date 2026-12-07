"""Next leaps 41-c: the door a paired computer hands this one a whole chat by.

Two routes behind the peer door (``peers/door.peer_for`` with "Hand me a
whole chat", ``allows.HAND_OVER``, checked at EVERY call):

* ``POST /peer/v1/hand-over`` (``daemon/auth.PEER_HAND_OVER_PATH``): the
  chat's text parts and its files' names, sizes and hashes, read no further
  than :data:`BODY_BYTES`. Refused before any file travels: Emergency stop on,
  or a Local only chat this computer would answer with a model off its
  network. Answers ``{id, upload: [{n, size, received}], started}``.
* ``PUT /peer/v1/hand-over/<id>/files/<n>?at=<byte>`` (``auth.
  is_peer_hand_over_piece``): one piece, at most ``hand_over.PIECE_BYTES``,
  with its SHA-256 in ``X-Piece-Sha256``. A piece that does not start where
  the file stands is 409 with ``received`` (the sender resumes there); one
  whose hash does not match is 422 with ``received`` (sent again); a file
  whose whole hash does not match when it is complete starts over from 0
  (422). Nothing starts until EVERY file arrived whole; then the last piece's
  answer says ``started`` (``agents/hand_over.start_here``).

Every state change of an incoming hand-over is checked and written under ONE
lock (:data:`_LOCK`): the piece's place, its hash, the write, the file's whole
hash and the one start. A hand-over is that pairing's only (any other
caller's id is the same 404), at most :data:`PER_PEER` arrive at once per
computer, and one that has not finished within :data:`KEPT_FOR_S` is removed
when the next one opens (nothing wakes on a timer).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets as _secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from ..core.logging import get_logger
from . import allows as A

log = get_logger(__name__)

#: The text parts' body, at most (a 60,000-character history and its JSON).
BODY_BYTES = 2 * 1024 * 1024
#: Messages one hand-over may carry, and characters each.
HISTORY_ROWS = 600
ROW_CHARS = 20_000
#: Incoming hand-overs at once from one computer.
PER_PEER = 2
#: An incoming hand-over not finished within this long is removed.
KEPT_FOR_S = 3600.0
_SHA_RX = re.compile(r"^[a-f0-9]{64}$")

#: The clock the staging reads (tests replace it).
CLOCK: Callable[[], float] = time.monotonic

_LOCK = threading.Lock()


@dataclass
class Incoming:
    id: str
    peer_id: str
    peer_name: str
    address: str
    source: str
    dir: str
    body: dict[str, Any]
    at: float
    received: list[int] = field(default_factory=list)
    done: list[bool] = field(default_factory=list)
    started: bool = False


_INCOMING: dict[str, Incoming] = {}


def _reset_for_tests() -> None:
    with _LOCK:
        _INCOMING.clear()


# --------------------------------------------------------------------------- #
# words
# --------------------------------------------------------------------------- #

OLD_VERSION = "Update Iron Jarvis on both computers to the newest version, then try again."
BAD_BODY = "That hand-over could not be read. Nothing was taken."
GONE = "This computer has no such hand-over waiting (it ended, or it was never started here)."
TOO_MANY = "This computer is already taking two chats from that computer. Wait for them to arrive, then try again."
BROKEN_PIECE = "That piece did not arrive whole. Send it again."
BROKEN_FILE = "That file did not arrive whole. Send it again from the start."
WRONG_PLACE = "That piece does not continue the file where it stands here."
NOT_KEPT = "This computer could not keep that file just now. Nothing was started."


def too_much_words() -> str:
    from ..agents.hand_over import FILE_BYTES, FILES_MAX, TOTAL_BYTES, _mb

    return (
        f"One hand-over carries at most {FILES_MAX} files and {_mb(TOTAL_BYTES)} in all, each file at most "
        f"{_mb(FILE_BYTES)}. Nothing was taken."
    )


# --------------------------------------------------------------------------- #
# the body
# --------------------------------------------------------------------------- #


def validate(body: Any) -> tuple[dict[str, Any] | None, str]:
    """The hand-over's text parts, read defensively: ``(clean, "")`` or
    ``(None, words)``. Pure."""
    from ..agents import task_door as td
    from ..agents.hand_over import FILE_BYTES, FILES_MAX, TITLE_CHARS, TOTAL_BYTES
    from ..agents.remote_files import safe_filename
    from .link import PROTOCOL

    if not isinstance(body, dict) or body.get("protocol") != PROTOCOL:
        return None, OLD_VERSION
    history = body.get("history")
    files = body.get("files")
    if not isinstance(history, list) or not history or len(history) > HISTORY_ROWS:
        return None, BAD_BODY
    if not isinstance(files, list):
        return None, BAD_BODY
    rows: list[dict[str, str]] = []
    for r in history:
        if not isinstance(r, dict) or r.get("role") not in ("user", "assistant"):
            return None, BAD_BODY
        content = r.get("content")
        if not isinstance(content, str):
            return None, BAD_BODY
        rows.append({"role": str(r["role"]), "content": content[:ROW_CHARS]})
    if len(files) > FILES_MAX:
        return None, too_much_words()
    clean_files: list[dict[str, Any]] = []
    total = 0
    for i, f in enumerate(files):
        if not isinstance(f, dict):
            return None, BAD_BODY
        size, sha = f.get("size"), f.get("sha256")
        if (not isinstance(size, int) or isinstance(size, bool) or size < 0
                or not isinstance(sha, str) or not _SHA_RX.match(sha) or f.get("n") != i):
            return None, BAD_BODY
        if size > FILE_BYTES:
            return None, too_much_words()
        total += size
        clean_files.append({"n": i, "name": safe_filename(f.get("name"), fallback=f"file-{i}"),
                            "size": size, "sha256": sha})
    if total > TOTAL_BYTES:
        return None, too_much_words()
    reply_to = str(body.get("reply_to") or "").strip()
    if reply_to and not td.valid_reply_to(reply_to):
        return None, BAD_BODY
    left_out = body.get("left_out")
    title = " ".join(str(body.get("title") or "").split())[:TITLE_CHARS] or "a chat"
    clean = {
        "title": title,
        "history": rows,
        "left_out": left_out if isinstance(left_out, int) and not isinstance(left_out, bool)
        and 0 <= left_out <= 1_000_000 else 0,
        "local_only": body.get("local_only") is True,
        "origin_ref": str(body.get("origin_ref") or "")[:120],
        "conversation_id": str(body.get("conversation_id") or "")[:200],
        "reply_to": reply_to,
        "reply_token": str(body.get("reply_token") or "")[:400],
        "ask_back": body.get("ask_back") is True,
        "files": clean_files,
    }
    if body.get("code") is not None:
        # 41-d: a coding session: its kind, its commit and branch, and
        # exactly two files, the bundle and the patch.
        from ..agents.hand_over_code import validate_code

        code = validate_code(body.get("code"), clean_files)
        if code is None:
            return None, BAD_BODY
        clean["code"] = code
        # A coding session draws no question card on the computer that sent
        # it, so its run here never asks back, whatever the body says (the
        # sender never sets it for one: ``hand_over._send_claimed``).
        clean["ask_back"] = False
    return clean, ""


# --------------------------------------------------------------------------- #
# the staging (one lock)
# --------------------------------------------------------------------------- #


def _staging_root(home: Any) -> Path:
    from ..agents.hand_over import HANDED_DIR, INCOMING_DIR

    return Path(home) / HANDED_DIR / INCOMING_DIR


def open_incoming(home: Any, peer: Any, body: dict[str, Any], *, address: str, source: str) -> Incoming | None:
    """Register a new incoming hand-over from ``peer``; None when that
    computer already has :data:`PER_PEER` arriving. Removes those past
    :data:`KEPT_FOR_S` first. BLOCKING; under :data:`_LOCK`."""
    root = _staging_root(home)
    with _LOCK:
        now = CLOCK()
        for hid in [k for k, v in _INCOMING.items() if not v.started and now - v.at > KEPT_FOR_S]:
            old = _INCOMING.pop(hid)
            shutil.rmtree(old.dir, ignore_errors=True)
        busy = sum(1 for v in _INCOMING.values() if v.peer_id == str(peer.id) and not v.started)
        if busy >= PER_PEER:
            return None
        hid = "hin_" + _secrets.token_hex(12)
        folder = root / hid
        folder.mkdir(parents=True, exist_ok=False)
        for i, _f in enumerate(body["files"]):
            (folder / f"{i}.part").write_bytes(b"")
        inc = Incoming(
            id=hid, peer_id=str(peer.id), peer_name=str(peer.name), address=address, source=source,
            dir=str(folder), body=body, at=now,
            received=[0] * len(body["files"]), done=[False] * len(body["files"]),
        )
        inc.started = not body["files"]
        _INCOMING[hid] = inc
        return inc


def _whole_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def take_piece(peer_id: str, hid: str, n: int, at: int, data: bytes, sha: str) -> tuple[int, dict[str, Any], Incoming | None]:
    """One piece of file ``n``. ``(status, answer, incoming to start)``: the
    third is the hand-over exactly once, when this piece made the last file
    whole. Checked and written under :data:`_LOCK`. BLOCKING."""
    with _LOCK:
        inc = _INCOMING.get(hid)
        if inc is None or inc.peer_id != str(peer_id) or inc.started:
            return 404, {"detail": GONE}, None
        files = inc.body["files"]
        if not (0 <= n < len(files)):
            return 404, {"detail": GONE}, None
        size = int(files[n]["size"])
        have = inc.received[n]
        if inc.done[n]:
            return 200, {"received": have, "done": True, "started": False}, None
        if at != have:
            return 409, {"detail": WRONG_PLACE, "received": have}, None
        if hashlib.sha256(data).hexdigest() != sha:
            return 422, {"detail": BROKEN_PIECE, "received": have}, None
        if have + len(data) > size or (not data and size):
            return 422, {"detail": BROKEN_PIECE, "received": have}, None
        part = Path(inc.dir) / f"{n}.part"
        try:
            with open(part, "r+b") as fh:
                fh.seek(have)
                fh.write(data)
                fh.truncate(have + len(data))
        except OSError:
            log.warning("hand-over: a piece could not be written", exc_info=True)
            return 503, {"detail": NOT_KEPT, "received": have}, None
        have += len(data)
        inc.received[n] = have
        if have == size:
            if _whole_hash(part) != files[n]["sha256"]:
                inc.received[n] = 0
                with open(part, "r+b") as fh:
                    fh.truncate(0)
                return 422, {"detail": BROKEN_FILE, "received": 0}, None
            inc.done[n] = True
        start = None
        if all(inc.done):
            inc.started = True
            start = inc
        return 200, {"received": have, "done": inc.done[n], "started": start is not None}, start


def forget(hid: str) -> None:
    with _LOCK:
        _INCOMING.pop(hid, None)


def waiting() -> list[str]:
    with _LOCK:
        return sorted(_INCOMING)


# --------------------------------------------------------------------------- #
# the routes
# --------------------------------------------------------------------------- #


async def _read_capped(request: Request, cap: int, words: str) -> bytes:
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > cap:
        raise HTTPException(status_code=413, detail=words)
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > cap:
            raise HTTPException(status_code=413, detail=words)
    return bytes(raw)


def register(app: FastAPI, d: Any) -> None:
    """Install the two routes (called from ``daemon/routes/peers.register``)."""
    from ..agents import hand_over as HO
    from ..daemon.auth import PEER_HAND_OVER_PATH
    from .door import _source, peer_for
    from .store import store_for

    async def _start(inc: Incoming) -> dict[str, Any]:
        try:
            out = await HO.start_here(d.platform, inc, d)
        except Exception:  # noqa: BLE001 — in words, never the exception's text
            log.warning("hand-over: a chat could not be started", exc_info=True)
            out = {"ok": False, "words": NOT_KEPT}
        finally:
            forget(inc.id)
        if not out.get("ok"):
            await asyncio.to_thread(shutil.rmtree, inc.dir, True)
        return out

    @app.post(PEER_HAND_OVER_PATH)
    async def hand_over_in(request: Request) -> dict[str, Any]:
        """A paired computer hands this one a whole chat (its text parts;
        the files follow in pieces). Its own token and its "Hand me a whole
        chat" switch, then the body, then the refusals that need no file."""
        from ..agents.orchestrator import EMERGENCY_STOP_REFUSAL, emergency_stop_on
        from ..providers import egress as _egress

        peer = await peer_for(d.platform, request, A.HAND_OVER)
        raw = await _read_capped(request, BODY_BYTES, "That chat is too large to take.")
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail=BAD_BODY) from None
        body, why = validate(parsed)
        if body is None:
            raise HTTPException(status_code=413 if why == too_much_words() else 400, detail=why)
        cfg = d.platform.config
        if emergency_stop_on(cfg):
            return JSONResponse(  # type: ignore[return-value]
                status_code=409, content={"detail": EMERGENCY_STOP_REFUSAL, "code": "emergency_stop"}
            )
        manager = getattr(d.platform, "providers", None)
        # A model a paired computer no longer shares is not a Local only
        # question (nothing can be sent to it): the run's first call is
        # refused saying so, by that computer's name, as at the run door
        # (``Orchestrator.create_session``, 42-a review round 6).
        if body["local_only"] and not _egress.stays_on_this_network(
            cfg.default_provider, manager, cfg, str(cfg.default_model or "")
        ) and not _egress.peer_gone(cfg.default_provider, manager):
            return JSONResponse(  # type: ignore[return-value]
                status_code=409, content={"detail": HO.local_only_here_words(), "code": "local_only"}
            )
        source = _source(request)
        inc = await asyncio.to_thread(
            open_incoming, d.platform.config.home, peer, body, address=str(peer.address or ""), source=source
        )
        if inc is None:
            raise HTTPException(status_code=429, detail=TOO_MANY)
        try:
            await asyncio.to_thread(lambda: store_for(d.platform).note_heard(peer.id, source))
        except Exception:  # noqa: BLE001 — bookkeeping only
            pass
        started = False
        if inc.started:
            out = await _start(inc)
            if not out.get("ok"):
                return JSONResponse(  # type: ignore[return-value]
                    status_code=409, content={"detail": out.get("words") or NOT_KEPT}
                )
            started = True
        return {
            "ok": True,
            "id": inc.id,
            "upload": [{"n": f["n"], "size": f["size"], "received": 0} for f in body["files"]],
            "started": started,
        }

    @app.put(PEER_HAND_OVER_PATH + "/{hid}/files/{n}")
    async def hand_over_piece(hid: str, n: int, request: Request) -> Any:
        """One piece of one file of a hand-over this computer is taking."""
        from ..agents.hand_over import PIECE_BYTES

        peer = await peer_for(d.platform, request, A.HAND_OVER)
        try:
            at = int(request.query_params.get("at") or "")
        except ValueError:
            raise HTTPException(status_code=400, detail=BAD_BODY) from None
        sha = str(request.headers.get("x-piece-sha256") or "").strip().lower()
        if at < 0 or not _SHA_RX.match(sha):
            raise HTTPException(status_code=400, detail=BAD_BODY)
        data = await _read_capped(request, PIECE_BYTES, "That piece is too large.")
        status, answer, start = await asyncio.to_thread(take_piece, str(peer.id), hid, int(n), at, data, sha)
        if start is not None:
            out = await _start(start)
            if not out.get("ok"):
                return JSONResponse(status_code=409, content={"detail": out.get("words") or NOT_KEPT})
            answer["started"] = True
        if status != 200:
            return JSONResponse(status_code=status, content=answer)
        return answer


__all__ = ["BODY_BYTES", "Incoming", "open_incoming", "register", "take_piece", "validate", "waiting"]
