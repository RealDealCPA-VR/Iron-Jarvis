"""Next leaps 43-c (build-out plan R4.18): the model library for a model
server on another computer.

Two computers paired (41-a). On the DESK (the computer the model servers are
on), "See and manage my models" (``allows.MANAGE_MODELS``) is on for the
LAPTOP. Then the laptop's library lists the desk's own servers ("desk ·
Ollama"), shows the desk's memory, graphics memory and free disk as the desk's
own Iron Jarvis reads them, and offers every press the server's kind can do:
Download, Load, Unload, Remove. Off, or never paired (a plain address), the
laptop says "Free space: not known" and why, and offers no press it cannot
back.

THE DESK answers through the peer door (``door.peer_for``: the pairing's own
token, its "See and manage my models" switch, the per-address budget for
calls). Each request runs the desk's OWN library call (``fleet/library``,
``fleet/pulls``) under ``library.ASKING``: only this computer's own servers,
named "<desk> · <server>", every sentence saying "<desk>" for "this PC". The
desk records every action as asked by that computer (the download's row:
``asked_by``; the events: ``by="computer"`` and ``asked_by``), so its own
Activity says who asked. Switching the switch off, or removing the pairing,
stops the downloads that computer asked for (:func:`stop_downloads_of`).

  GET  /peer/v1/hardware                          its servers, each with the numbers for its drive
  GET  /peer/v1/library/downloads                 its downloads (which ones that computer asked for)
  POST /peer/v1/library/downloads/<id>/cancel     cancel one that computer asked for
  GET  /peer/v1/library/<server>?q=               its library for one server
  POST /peer/v1/library/<server>/<press>          size | download | load | unload | remove-card | remove

THE LAPTOP keeps the desk's last answer to ``/peer/v1/hardware`` in memory
(``d.peer_libraries``; asked at start, on Check and when the desk says its
switches changed, through ``model_relay.sync``: never on a timer), so the
server menu lists the desk's servers with no request. Showing one asks the
desk for its library; each press asks the desk to do it. Download and Remove
still ask HERE first: the Download press itself, or the chat card (every
time); Remove's card, whose own press sends ``confirm`` (the desk refuses
without it too). What the desk says is DATA: control characters gone, masked,
cut to size, and a press is never shown that the server's kind cannot do.

Never a fall-back: a desk that does not answer is said by name, and nothing
is moved to another server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from ..fleet import library as L
from . import allows as A

log = logging.getLogger("iron_jarvis.peers.library_door")

PROTOCOL = 1
HARDWARE_PATH = "/peer/v1/hardware"
LIBRARY_PATH = "/peer/v1/library"
DOWNLOADS_PATH = LIBRARY_PATH + "/downloads"
#: The presses a paired computer may ask for, by their path segment.
PRESSES = ("size", "download", "load", "unload", "remove-card", "remove")
#: A press's body (``{"model", "confirm"}``) is never larger than this.
MAX_BODY_BYTES = 8 * 1024
#: The most of one answer the laptop reads (a library with a search's rows).
MAX_ANSWER_BYTES = 2 * 1024 * 1024
HARDWARE_TIMEOUT_S = 15.0
#: A typed search reaches Hugging Face from the desk (8 s) after its reads.
VIEW_TIMEOUT_S = 40.0
DOWNLOADS_TIMEOUT_S = 8.0
CANCEL_TIMEOUT_S = 20.0
PRESS_TIMEOUT_S: dict[str, float] = {
    "size": 30.0,
    "download": 40.0,
    "load": L.LOAD_TIMEOUT_S + 30.0,
    "unload": L.UNLOAD_TIMEOUT_S + 30.0,
    "remove-card": 30.0,
    "remove": L.REMOVE_TIMEOUT_S + L.UNLOAD_TIMEOUT_S + 30.0,
}
#: A download on another computer is listed here as ``<server id>~<its id>``.
REMOTE_SEP = "~"
_ROW_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

NO_SUCH_DOWNLOAD = "There is no such download."
GONE_WORDS = "That computer is no longer paired with this one."
NO_TOKEN_WORDS = "This computer lost its token for that one. Remove it and pair again."


# =========================================================================== #
# THE DESK
# =========================================================================== #
def _this_name(d: Any) -> str:
    from .model_relay import _this_name as name_of

    return name_of(d)


#: 43-c (review): held while an action a paired computer asked for is checked
#: again and started (a download's row is written under it: ``pulls.
#: start_download`` through ``library.still_asked``), and while the downloads
#: a paired computer asked for are listed to be stopped
#: (:func:`stop_downloads_of`). Turning "See and manage my models" off and
#: removing the pairing write the switch first, then list under this lock, so
#: a download that started before is listed and stopped, and one that would
#: start after reads the switch off and never starts. Held only for a read of
#: the pairings and a row's write, never for a request to a model server.
_STILL_LOCK = threading.Lock()


def no_longer_paired_words(here: str) -> str:
    """43-c (review): the desk's refusal of an action asked for by a computer
    whose pairing was removed while the desk was getting it ready (shown on
    that computer, so "this computer" there is the one that asked)."""
    return f"This computer is no longer paired with {here or 'that computer'}, so nothing was done there."


def _refusal_now(d: Any, peer: Any, here: str) -> str:
    """Why *peer* may no longer have an action done here, read from the
    pairings NOW ("" = it may). BLOCKING; never raises (a pairing that
    cannot be read lets nothing start)."""
    from .model_relay import _fresh_peer

    now = _fresh_peer(d, peer)
    if now is None:
        return no_longer_paired_words(here)
    if not A.may(now, A.MANAGE_MODELS):
        return A.switch_off_words(A.MANAGE_MODELS, here, str(getattr(peer, "name", "") or "that computer"))
    return ""


def _still(d: Any, peer: Any, here: str) -> Any:
    """``library.Asking.still`` for *peer*: holds :data:`_STILL_LOCK` and
    yields the refusal read under it."""

    @contextlib.contextmanager
    def held() -> Iterator[str]:
        with _STILL_LOCK:
            yield _refusal_now(d, peer, here)

    return held


async def _as_desk(d: Any, peer: Any, fn: Any, *args: Any, **kw: Any) -> Any:
    """Run one blocking library call off the loop, answering *peer*:
    ``library.ASKING`` is set for it (``asyncio.to_thread`` copies it)."""
    here = await asyncio.to_thread(_this_name, d)
    token = L.ASKING.set(L.Asking(here=here, caller=str(getattr(peer, "name", "") or "")[:80],
                                  peer_id=str(getattr(peer, "id", "") or ""), still=_still(d, peer, here)))
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    finally:
        L.ASKING.reset(token)


def hardware_answer(d: Any) -> dict[str, Any]:
    """This computer's own servers, as a paired computer's menu lists them,
    each with what it can do and the numbers for its drive. BLOCKING."""
    asking = L.asking()
    servers: list[dict[str, Any]] = []
    for t in L.targets(d)[: L.MAX_PAIRED_SERVERS]:
        row = L.target_view(t)
        row["hardware"] = L.hardware_for(t).view()
        servers.append(row)
    return {"protocol": PROTOCOL, "computer": asking.here if asking else "", "servers": servers}


def downloads_answer(d: Any, peer_id: str) -> dict[str, Any]:
    """The newest downloads into this computer's own servers; ``yours`` says
    which ones the computer asking asked for. BLOCKING."""
    from ..fleet import pulls as P

    mine = {t.id for t in L.targets(d)}
    mgr = P.manager_for(d)
    rows: list[dict[str, Any]] = []
    for row in mgr.list():
        if row.get("node_id") not in mine:
            continue
        rows.append({**row, "yours": mgr.row_peer(str(row.get("id"))) == peer_id})
    return {"protocol": PROTOCOL, "downloads": rows}


def cancel_answer(d: Any, peer_id: str, row_id: str) -> dict[str, Any]:
    """Cancel a download the computer asking asked for (none other). BLOCKING."""
    from ..fleet import pulls as P

    mgr = P.manager_for(d)
    if not peer_id or mgr.row_peer(row_id) != peer_id:
        raise P.PullRefused(NO_SUCH_DOWNLOAD, status=404)
    return {"download": mgr.cancel(row_id)}


def view_answer(d: Any, server_id: str, q: str) -> dict[str, Any]:
    """One of this computer's own servers' library (404 in words for any
    other id: the library would show the first one). BLOCKING."""
    L.target_for(d, server_id)
    return L.library_view(d, server_id, q)


def press_answer(d: Any, peer: Any, server_id: str, press: str, model: str, confirm: bool,
                 loop: Any) -> dict[str, Any]:
    """The desk's own library call for one press. BLOCKING."""
    from ..fleet import pulls as P

    if press == "size":
        return L.preview(d, server_id, model)
    if press == "download":
        return P.start_download(
            d, server_id, model, loop=loop, started_by="computer",
            asked_by=str(getattr(peer, "name", "") or ""), asked_by_peer=str(getattr(peer, "id", "") or ""),
        )
    if press == "load":
        return L.load(d, server_id, model)
    if press == "unload":
        return L.unload(d, server_id, model)
    if press == "remove-card":
        return L.remove_preview(d, server_id, model)
    if press == "remove":
        # Refused without the card's own press, sent by the computer asking.
        return L.remove(d, server_id, model, confirmed=confirm is True)
    raise L.LibraryProblem("That is not something a model library does.", status=404)


def stop_downloads_of(d: Any, peer: Any) -> int:
    """The downloads *peer* asked for that still run here stop, with words
    (its "See and manage my models" went off, or the pairing was removed).
    Called AFTER the switch or the pairing is written; listed under
    :data:`_STILL_LOCK`, so a download being started for *peer* right now is
    either listed here or refused (43-c review). BLOCKING; never raises."""
    try:
        from ..fleet import pulls as P

        mgr = P.manager_for(d)
        with _STILL_LOCK:
            ids = mgr.asked_by_peer(str(getattr(peer, "id", "") or ""))
    except Exception:  # noqa: BLE001
        log.warning("model library: downloads a paired computer asked for could not be read", exc_info=True)
        return 0
    words = P.switched_off_words(str(getattr(peer, "name", "") or ""))
    n = 0
    for rid in ids:
        try:
            mgr.cancel(rid, words=words)
            n += 1
        except Exception:  # noqa: BLE001 — the next one still stops
            log.warning("model library: a download could not be stopped", exc_info=True)
    return n


async def _read_body(request: Request) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="That request is too large.")
    try:
        body = json.loads(bytes(raw) or b"{}")
    except ValueError:
        body = {}
    return body if isinstance(body, dict) else {}


def register(app: Any, d: Any) -> None:
    """Install the desk's doors (all behind "See and manage my models")."""
    from ..fleet import pulls as P
    from .model_relay import SERVER_ID_RX, refusal_response

    async def _door(request: Request) -> Any:
        from .door import peer_for

        return await peer_for(d.platform, request, A.MANAGE_MODELS, calls=True)

    def _said(status: int, words: str) -> JSONResponse:
        return JSONResponse({"detail": words}, status_code=status)

    @app.get(HARDWARE_PATH)
    async def peer_library_hardware(request: Request) -> Any:
        """This computer's servers and their room, for a paired computer
        that may see and manage its models (next leaps 43-c)."""
        try:
            peer = await _door(request)
        except HTTPException as exc:
            return refusal_response(exc)
        return await _as_desk(d, peer, hardware_answer, d)

    @app.get(DOWNLOADS_PATH)
    async def peer_library_downloads(request: Request) -> Any:
        """The downloads into this computer's servers (next leaps 43-c)."""
        try:
            peer = await _door(request)
        except HTTPException as exc:
            return refusal_response(exc)
        return await _as_desk(d, peer, downloads_answer, d, str(peer.id))

    @app.post(DOWNLOADS_PATH + "/{download_id}/cancel")
    async def peer_library_cancel(download_id: str, request: Request) -> Any:
        """Cancel a download the paired computer asked for (next leaps 43-c)."""
        try:
            peer = await _door(request)
        except HTTPException as exc:
            return refusal_response(exc)
        if not _ROW_ID.match(download_id):
            return _said(404, NO_SUCH_DOWNLOAD)
        try:
            return await _as_desk(d, peer, cancel_answer, d, str(peer.id), download_id)
        except P.PullRefused as exc:
            return _said(exc.status, exc.words)

    @app.get(LIBRARY_PATH + "/{server_id}")
    async def peer_library_view(server_id: str, request: Request, q: str = "") -> Any:
        """One of this computer's servers' library (next leaps 43-c)."""
        try:
            peer = await _door(request)
        except HTTPException as exc:
            return refusal_response(exc)
        if not SERVER_ID_RX.match(server_id):
            return _said(404, "That model server is not one of yours.")
        try:
            return await _as_desk(d, peer, view_answer, d, server_id, L.clean_search_words(q))
        except L.LibraryProblem as exc:
            return _said(exc.status, exc.words)

    @app.post(LIBRARY_PATH + "/{server_id}/{press}")
    async def peer_library_press(server_id: str, press: str, request: Request) -> Any:
        """One press on one of this computer's servers, asked by a paired
        computer; recorded as asked by it (next leaps 43-c)."""
        try:
            peer = await _door(request)
        except HTTPException as exc:
            return refusal_response(exc)
        if press not in PRESSES or not SERVER_ID_RX.match(server_id):
            return _said(404, "That is not something a model library does.")
        try:
            body = await _read_body(request)
        except HTTPException as exc:
            return refusal_response(exc)
        model = " ".join(str(body.get("model") or "").split())[:200]
        loop = asyncio.get_running_loop()
        try:
            out = await _as_desk(d, peer, press_answer, d, peer, server_id, press, model,
                                 body.get("confirm") is True, loop)
        except (L.LibraryProblem, P.PullRefused) as exc:
            return _said(exc.status, exc.words)
        action = {"load": L.LOAD, "unload": L.UNLOAD, "remove": L.REMOVE}.get(press)
        if action:
            await L.announce(d, action, out, by="computer", asked_by=str(peer.name or ""))
        return out


# =========================================================================== #
# THE LAPTOP
# =========================================================================== #
_LOCK = threading.Lock()


def _libs(d: Any) -> dict[str, Any]:
    libs = getattr(d, "peer_libraries", None)
    if not isinstance(libs, dict):
        libs = {}
        try:
            d.peer_libraries = libs
        except Exception:  # noqa: BLE001 — a double without attributes
            pass
    return libs


def forget(d: Any, peer_id: str) -> None:
    """The pairing is gone: what its computer said about its library is
    dropped, and its servers leave the menu."""
    with _LOCK:
        _libs(d).pop(str(peer_id), None)
        _kept(d).pop(str(peer_id), None)
        _marks(d).pop(str(peer_id), None)


def _marks(d: Any) -> dict[str, Any]:
    """43-c (fourth review): what the last ask of each paired computer's
    library (:func:`refresh`) came to, ``{pairing id: (READ_*, when[,
    status])}``: ``refused`` (it said no for good; fifth review: with the
    status it answered, 401, 403 or 404), ``unpaired`` (this computer lost
    its token for it), ``unanswered``, ``unsent``, or ``""`` (it could not
    be asked from here). Read only while this computer does not hold that
    computer's library (:func:`downloads_read`, :func:`manage_state_in`).
    Under :data:`_LOCK`."""
    marks = getattr(d, "peer_library_marks", None)
    if not isinstance(marks, dict):
        marks = {}
        try:
            d.peer_library_marks = marks
        except Exception:  # noqa: BLE001 — a double without attributes
            pass
    return marks


#: 43-c (fourth review): the clock the marks are stamped by (tests set it).
_now = time.monotonic

#: 43-c (fourth review): a paired computer whose library this computer does
#: not hold (the last ask did not reach it, or none since this computer
#: started) and that did not say no is asked for it again by a downloads
#: read, at most this often. Below chat's card pace (``NOT_READ_POLL_MS``,
#: 30 s), so each of the card's reads finds it asked since the last one.
RETRY_S = 25.0


def _mark(d: Any, peer_id: str, how: str) -> None:
    with _LOCK:
        _marks(d)[str(peer_id)] = (how, _now())


def _said_no(d: Any, peer_id: str, how: str, status: "int | None" = None, state: str = "") -> None:
    """It said no for good (or cannot be asked: *how*; *status*, what it
    answered; *state*, what that answer says of its switch,
    :func:`refused_state`): its library and kept rows go, and the mark says
    why, in one step under :data:`_LOCK`."""
    with _LOCK:
        _libs(d).pop(str(peer_id), None)
        _kept(d).pop(str(peer_id), None)
        _marks(d)[str(peer_id)] = (how, _now(), status, state)


def _claim_retry(d: Any, peer_id: str) -> bool:
    """43-c (fourth review): may a downloads read ask *peer_id* for its
    library now? Only while this computer does not hold it, it did not say no
    (``refused``) and its token is not lost here (``unpaired``), and nothing
    asked it in the last :data:`RETRY_S`. Checked and stamped under one lock,
    so reads at the same time ask it once."""
    pid = str(peer_id)
    now = _now()
    with _LOCK:
        if pid in _libs(d):
            return False
        mark = tuple(_marks(d).get(pid, ("", None)))
        how, at = mark[0], mark[1]
        if how in (READ_REFUSED, READ_UNPAIRED):
            return False
        if at is not None and now - at < RETRY_S:
            return False
        _marks(d)[pid] = (how, now, *mark[2:])
        return True


def _mark_of(d: Any, peer_id: str) -> str:
    with _LOCK:
        return str(_marks(d).get(str(peer_id), ("", None))[0])


def held(d: Any) -> "tuple[dict[str, Any], dict[str, Any]]":
    """43-c (fifth review): the paired computers' libraries this computer
    holds and what each last ask came to (:func:`_marks`), copied under one
    :data:`_LOCK` (read together by ``library._paired_targets``)."""
    with _LOCK:
        return dict(_libs(d)), dict(_marks(d))


#: 43-c (sixth review): a 403 that is not the switch: the desk's own guard
#: refused the request's host or address (``daemon/auth``
#: ``HostOriginGuardMiddleware``) before any door read it.
NOT_THE_SWITCH = frozenset({"host not allowed", "address not allowed"})


def said_words(text: str) -> str:
    """43-c (sixth review): the ``detail`` sentence of a paired computer's
    answer, spaces folded and cut, NOT masked: only ever compared with the
    words its guards and door say (:func:`refused_state`,
    :func:`_why_not_read`), never shown, logged or kept. ``link._detail``
    masks it for showing, and the mask turns the door's own 401 ("... that
    token: it is not paired ...") into other words."""
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None
    detail = parsed.get("detail") if isinstance(parsed, dict) else ""
    return " ".join(detail.split())[:240] if isinstance(detail, str) else ""


def refused_state(status: "int | None", detail: str) -> str:
    """43-c (sixth review): what a paired computer's 401, 403 or 404 to
    ``GET /peer/v1/hardware`` says of its "See and manage my models" for
    this one (``library.MANAGE_*``), by the status AND the words it sent
    (*detail*, :func:`said_words`); "" when it says nothing of it (a 403 from
    its host guard, :data:`NOT_THE_SWITCH`: asked again like any other
    answer without its library).

    ONLY the door's own 401 (``door.UNKNOWN_TOKEN``) means it no longer
    knows this pairing. Any other 401 ("missing or invalid token",
    ``auth.NO_TOKEN_FROM_NETWORK``, none) comes from an Iron Jarvis whose
    install token guard does not know this door: one older than 43-c, which
    still carries "Use my models" for the same pairing. A 404 is no such
    door either. Either way: older."""
    from .door import UNKNOWN_TOKEN

    said = " ".join(str(detail or "").split())
    if status == 403:
        return "" if said in NOT_THE_SWITCH else L.MANAGE_OFF
    if status == 401:
        return L.MANAGE_FORGOT if said == " ".join(UNKNOWN_TOKEN.split()) else L.MANAGE_OLDER
    if status == 404:
        return L.MANAGE_OLDER
    return ""


def manage_state_in(libs: dict[str, Any], marks: dict[str, Any], peer_id: str) -> str:
    """43-c (fifth review): what this computer knows of *peer_id*'s "See and
    manage my models" for it (``library.MANAGE_*``), from :func:`held`. On
    while it holds that computer's library; a refusal by what
    :func:`refused_state` read from it when it came (sixth review: the
    state kept in the mark, never the status alone: off ONLY for the
    switch's own 403, forgot ONLY for the door's own 401); this computer's
    token lost; any other mark (unanswered, unsent, "", a refusal that
    kept no state) or none: not known."""
    pid = str(peer_id)
    lib = libs.get(pid)
    if isinstance(lib, dict) and lib.get("manage"):
        return L.MANAGE_ON
    mark = tuple(marks.get(pid) or ("", None))
    how = mark[0] if mark else ""
    if how == READ_REFUSED:
        state = mark[3] if len(mark) > 3 else ""
        return str(state) if state in L.MANAGE_STATES and state != L.MANAGE_ON else L.MANAGE_NOT_KNOWN
    if how == READ_UNPAIRED:
        return L.MANAGE_NO_TOKEN
    return L.MANAGE_NOT_KNOWN


#: 43-c (review): a paired computer that misses a read of its downloads keeps
#: its last rows listed, each saying why, for this many reads in a row (the
#: Models tab reads every 3 s while one runs there), so one miss neither drops
#: a running download from the list nor stops it being read. After that they
#: go. A computer that says no (:data:`REFUSED`) keeps none.
MISSES_KEPT = 5

#: 43-c (second review): what a paired computer answers when it says no for
#: good: it no longer knows this computer's pairing (401), its "See and manage
#: my models" is off for this one (403), or it has no such door (404). Its
#: rows go at once; they are never kept saying it did not answer.
REFUSED = frozenset({401, 403, 404})


class PeerProblem(L.LibraryProblem):
    """43-c (second review): a request to a paired computer that went wrong.
    ``said`` is the status it answered with; 0 when nothing answered (asleep,
    off, too slow). Only then is it said not to have answered."""

    def __init__(self, words: str, *, status: int, said: int, detail: str = "") -> None:
        super().__init__(words, status=status)
        self.said = said
        #: Sixth review: the words it answered with, unmasked, for
        #: comparing only (:func:`said_words`); never shown.
        self.said_words = detail


def unanswered_words(computer: str) -> str:
    """43-c (review): said on a download row kept from a paired computer's
    last answer while it does not answer."""
    return f"{computer or 'That computer'} did not answer just now; this is what it said last."


def unlisted_words(computer: str) -> str:
    """43-c (second review): said on a download row kept from a paired
    computer's last answer when it answered, but not with its downloads (it
    was busy, it failed, or its answer could not be read)."""
    return f"{computer or 'That computer'} did not send its downloads just now; this is what it said last."


def _kept(d: Any) -> dict[str, Any]:
    kept = getattr(d, "peer_download_rows", None)
    if not isinstance(kept, dict):
        kept = {}
        try:
            d.peer_download_rows = kept
        except Exception:  # noqa: BLE001 — a double without attributes
            pass
    return kept


def _keep_rows(d: Any, peer_id: str, rows: list[dict[str, Any]]) -> None:
    with _LOCK:
        _kept(d)[str(peer_id)] = (list(rows), 0)


def _missed(d: Any, peer_id: str, words: str) -> list[dict[str, Any]]:
    """The rows kept from *peer_id*'s last answer, each carrying *words* (why
    they are its last word), while it has missed no more than
    :data:`MISSES_KEPT` reads in a row (checked and counted under one lock);
    ``[]`` after that."""
    with _LOCK:
        kept = _kept(d)
        rows, misses = kept.get(str(peer_id), ([], 0))
        misses += 1
        if not rows or misses > MISSES_KEPT:
            kept.pop(str(peer_id), None)
            return []
        kept[str(peer_id)] = (rows, misses)
    return [{**r, "unanswered": words} for r in rows]


#: 43-c (third review): what reading a paired computer's downloads came to,
#: told to the page by each of its servers' ids (``downloads(read=)``), so a
#: card whose download is missing from the list says why: it sent its
#: downloads, nothing answered, it answered without them, it said no for good.
READ_ANSWERED, READ_UNANSWERED, READ_UNSENT, READ_REFUSED = "answered", "unanswered", "unsent", "refused"
#: 43-c (fourth review): it cannot be asked from here: the pairing is gone,
#: or this computer lost its token for it (the pairing has to be made again).
READ_UNPAIRED = "unpaired"


def _why_not_read(said: "int | None", detail: str = "") -> str:
    """43-c (third review): why a paired computer's downloads could not be
    read, by what it answered (*said*, :class:`PeerProblem`): nothing
    answered (0), it said no for good (:data:`REFUSED`), anything else it
    answered (busy, failed, unreadable). Fourth review: the request never
    left this computer (no pairing or no token here: *said* is None):
    :data:`READ_UNPAIRED`. Sixth review: a 403 from its host guard
    (*detail* in :data:`NOT_THE_SWITCH`) is no refusal of this computer:
    :data:`READ_UNSENT`, asked again."""
    if said == 0:
        return READ_UNANSWERED
    if said is None:
        return READ_UNPAIRED
    if said == 403 and " ".join(str(detail or "").split()) in NOT_THE_SWITCH:
        return READ_UNSENT
    return READ_REFUSED if said in REFUSED else READ_UNSENT


def _not_listed(d: Any, peer_id: str, computer: str, said: "int | None", detail: str = "") -> list[dict[str, Any]]:
    """43-c (second review): the rows for a paired computer whose downloads
    could not be read this time, by what it answered (*said*,
    :class:`PeerProblem`, read by :func:`_why_not_read`). Nothing answered:
    its last rows, saying it did not answer. It said no for good
    (:data:`REFUSED`), or the request never left this computer: none, and
    nothing is kept. Anything else it answered (busy, failed, unreadable): its
    last rows, saying it did not send its downloads."""
    why = _why_not_read(said, detail)
    if why == READ_UNANSWERED:
        return _missed(d, peer_id, unanswered_words(computer))
    if why == READ_UNSENT:
        return _missed(d, peer_id, unlisted_words(computer))
    with _LOCK:
        _kept(d).pop(str(peer_id), None)
    return []


def _keep(d: Any, peer_id: str, entry: dict[str, Any]) -> None:
    with _LOCK:
        _libs(d)[str(peer_id)] = entry
        _marks(d).pop(str(peer_id), None)


def _txt(value: Any, limit: int = 200) -> str:
    """Another computer's words, as data: control characters gone, spaces
    folded, masked, cut."""
    from .model_relay import _clean

    text = _clean(value, limit * 2)
    try:
        from ..detections.redact import mask

        text = str(mask(text))
    except Exception:  # noqa: BLE001
        pass
    return text[:limit]


def _int(value: Any) -> "int | None":
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _data(value: Any, depth: int = 0) -> Any:
    """Any JSON value from another computer, bounded and cleaned."""
    if depth > 6 or value is None or isinstance(value, bool):
        return None if depth > 6 else value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _txt(value, 600)
    if isinstance(value, list):
        return [_data(x, depth + 1) for x in value[:200]]
    if isinstance(value, dict):
        return {str(k)[:60]: _data(x, depth + 1) for k, x in list(value.items())[:80]}
    return None


def hardware_of(raw: Any, computer: str) -> dict[str, Any]:
    """Another computer's numbers, as ``Hardware.view`` gives them: whole
    numbers only; one it did not send stays ``None`` (not known, never 0)."""
    r = raw if isinstance(raw, dict) else {}
    gpus = None
    if isinstance(r.get("gpus"), list):
        gpus = [
            {"name": _txt(g.get("name"), 80), "total": _int(g.get("total")), "free": _int(g.get("free"))}
            for g in r["gpus"][:8]
            if isinstance(g, dict)
        ]
    return {
        "this_pc": False,
        "computer": computer,
        "total_ram": _int(r.get("total_ram")),
        "free_ram": _int(r.get("free_ram")),
        "gpus": gpus,
        "model_dir": _txt(r.get("model_dir"), 200),
        "model_disk_free": _int(r.get("model_disk_free")),
        "model_disk_total": _int(r.get("model_disk_total")),
    }


def server_of(raw: Any) -> "dict[str, Any] | None":
    """One server from another computer's answer, its presses held to what
    its kind can do (``library.ABILITIES``)."""
    from .model_relay import SERVER_ID_RX

    if not isinstance(raw, dict):
        return None
    sid = str(raw.get("id") or "")
    if not SERVER_ID_RX.match(sid):
        return None
    kind = str(raw.get("kind") or "unknown")
    if kind not in L.ABILITIES:
        kind = "unknown"
    ab = L.ABILITIES[kind]
    said = raw.get("actions") if isinstance(raw.get("actions"), dict) else {}
    actions: dict[str, Any] = {a: said.get(a) is True and ab.get(a) in (True, "router") for a in L.ACTIONS}
    actions["why"] = _txt(said.get("why"), 400)
    return {
        "id": sid,
        "label": _txt(raw.get("label"), 120) or sid,
        "kind": kind,
        "downloads": raw.get("downloads") is True and ab.get("download") is True,
        "download_why": _txt(raw.get("download_why"), 400),
        "actions": actions,
        "hardware": hardware_of(raw.get("hardware"), ""),
    }


def _note(store: Any, peer: Any, on: bool) -> None:
    from .model_relay import _note_word

    _note_word(store, peer, on, A.MANAGE_MODELS)


async def refresh(d: Any, peer: Any, *, seconds: float = HARDWARE_TIMEOUT_S) -> str:
    """Ask one paired computer which of its servers this one may see and
    manage. ``shared`` / ``refused`` / ``unreached`` / ``off``. One bounded
    request; never raises. Fourth review: what it came to is marked
    (:func:`_marks`), so a downloads read says it of that computer while
    this one does not hold its library."""
    from . import link as LK
    from .store import store_for

    pid = str(getattr(peer, "id", "") or "")
    try:
        store = await asyncio.to_thread(store_for, d.platform)
        token = await asyncio.to_thread(store.out_token, peer)
    except Exception:  # noqa: BLE001
        _mark(d, pid, "")
        return "unreached"
    if not token:
        _said_no(d, pid, READ_UNPAIRED)
        return "off"
    address = str(peer.address).rstrip("/")
    try:
        status, text = await LK._request(  # noqa: SLF001 — the pairing's one bounded request
            "GET", address + HARDWARE_PATH, address=address, token=token, seconds=seconds,
            max_bytes=MAX_ANSWER_BYTES,
        )
    except LK.LinkFailed:
        _mark(d, pid, READ_UNANSWERED)
        return "unreached"  # its last answer stays; showing a server says it did not answer
    if status in REFUSED:
        # Sixth review: what the refusal says is read from its words too: an
        # older desk's install token guard answers 401 to this door, and a
        # host guard 403; neither is this pairing forgotten or the switch off.
        state = refused_state(status, said_words(text))
        if not state:
            _mark(d, pid, READ_UNSENT)
            return "unreached"
        _said_no(d, pid, READ_REFUSED, status, state)
        if state == L.MANAGE_OFF:
            await asyncio.to_thread(_note, store, peer, False)
        return "refused"
    if status != 200:
        _mark(d, pid, READ_UNSENT)
        return "unreached"
    try:
        raw = json.loads(text)
    except ValueError:
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    servers = [s for s in (server_of(x) for x in list(raw.get("servers") or [])[: L.MAX_PAIRED_SERVERS]) if s]
    _keep(d, pid, {"name": str(getattr(peer, "name", "") or ""), "manage": True, "servers": servers})
    await asyncio.to_thread(_note, store, peer, True)
    return "shared"


# --- the calls the routes and chat make: here, or on the other computer --- #
def _target(d: Any, node_id: str) -> "L.Target | None":
    want = str(node_id or "").strip()
    return next((t for t in L.targets(d, paired=True) if t.id == want), None)


def _shown(d: Any, node_id: str) -> "L.Target | None":
    """The server ``library_view`` would show for *node_id*."""
    all_targets = L.targets(d, paired=True)
    want = str(node_id or "").strip()
    found = next((t for t in all_targets if t.id == want), None) if want else None
    return found or (all_targets[0] if all_targets else None)


def _need_manage(t: "L.Target") -> None:
    if t.manage is not True:
        raise L.LibraryProblem(L.not_managed_words(t), status=403)


async def _ask(d: Any, t: "L.Target", method: str, path: str, *, body: Any = None, seconds: float) -> dict[str, Any]:
    """One bounded request to the paired computer *t* is on; its JSON answer,
    or :class:`library.LibraryProblem` in words (its own refusal when it
    gave one): a :class:`PeerProblem` saying what it answered once the
    request left this computer."""
    from . import link as LK
    from .model_relay import sync_later
    from .store import store_for

    store = await asyncio.to_thread(store_for, d.platform)
    peer = await asyncio.to_thread(lambda: next((p for p in store.list() if str(p.id) == t.peer_id), None))
    if peer is None:
        raise L.LibraryProblem(GONE_WORDS, status=404)
    token = await asyncio.to_thread(store.out_token, peer)
    if not token:
        raise L.LibraryProblem(NO_TOKEN_WORDS, status=409)
    address = str(peer.address).rstrip("/")
    try:
        status, text = await LK._request(  # noqa: SLF001
            method, address + path, address=address, token=token, body=body, seconds=seconds,
            max_bytes=MAX_ANSWER_BYTES,
        )
    except LK.LinkFailed as exc:
        tail = f" Nothing was changed on {t.computer}." if method == "POST" else ""
        raise PeerProblem(exc.words + tail, status=502, said=0) from None
    if status // 100 != 2:
        words = LK._detail(text) or LK._refused(status, text, address).words  # noqa: SLF001
        if status == 403:
            sync_later(d, peer.name)  # its switch went off there: the menu follows its word
        raise PeerProblem(words, status=status if status in (400, 403, 404, 409, 413, 429) else 502, said=status,
                          detail=said_words(text))
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise PeerProblem(f"{t.computer} answered, but its answer could not be read.", status=502, said=status)
    return data


def _mapped(out: Any, t: "L.Target") -> dict[str, Any]:
    """Another computer's answer to a press, as this computer's: cleaned, its
    server named by this computer's id for it."""
    got = _data(out) if isinstance(out, dict) else {}
    if "node_id" in got:
        got["node_id"] = t.id
    if isinstance(got.get("server"), dict):
        got["server"] = L.target_view(t)
    elif "server" in got:
        got["server"] = t.label
    return got


def _remote_row(raw: Any, t: "L.Target", *, yours: "bool | None" = None) -> "dict[str, Any] | None":
    """A download on another computer, as this computer's list shows it."""
    if not isinstance(raw, dict):
        return None
    row = _data(raw)
    rid = str(row.get("id") or "")
    if not _ROW_ID.match(rid):
        return None
    mine = row.get("yours") is True if yours is None else yours
    state = row.get("state") if row.get("state") in ("downloading", "done", "stopped", "failed") else "failed"
    row.update(
        id=f"{t.id}{REMOTE_SEP}{rid}",
        node_id=t.id,
        state=state,
        remote=True,
        computer=t.computer,
        server=t.label,
        # Its models reach this computer's menu only through "Use my models".
        in_menu=False,
        menu_step="",
        yours=mine,
        can_cancel=state == "downloading" and mine,
    )
    row.pop("yours_peer", None)
    row.pop("unanswered", None)  # said by this computer only (``_missed``)
    return row


async def view(d: Any, node_id: str = "", q: str = "") -> dict[str, Any]:
    """``GET /fleet/library``: here, or the paired computer's own answer."""
    t = await asyncio.to_thread(_shown, d, node_id)
    if t is None or not t.computer:
        return await asyncio.to_thread(L.library_view, d, node_id, q)
    base = await asyncio.to_thread(L.library_view, d, t.id, "" if t.manage else q)
    if t.manage is not True:
        return base
    path = f"{LIBRARY_PATH}/{t.remote_id}"
    words = L.clean_search_words(q)
    if words:
        path += "?" + urlencode({"q": words})
    try:
        got = await _ask(d, t, "GET", path, seconds=VIEW_TIMEOUT_S)
    except L.LibraryProblem as exc:
        # 43-c (second review): "did not answer" only when nothing answered;
        # a computer that answered (no, busy, failed) is said in its words.
        if getattr(exc, "said", None) == 0:
            base["summary"] = L.unreached_words(t.computer, exc.words)
        else:
            base["summary"] = "Free space: not known. " + exc.words
        base["server"] = {**base["server"], "actions": {a: False for a in L.ACTIONS} | {"why": exc.words},
                          "downloads": False}
        base["models"] = [{**r, "can_download": False} for r in base["models"]]
        base["installed_models"] = [
            {**r, "can_load": False, "can_unload": False, "can_remove": False} for r in base["installed_models"]
        ]
        return base
    return _overlay(base, t, got)


def _overlay(base: dict[str, Any], t: "L.Target", got: dict[str, Any]) -> dict[str, Any]:
    said = server_of({**(got.get("server") if isinstance(got.get("server"), dict) else {}), "id": t.remote_id})
    said = {**(said or {}), "id": t.remote_id, "label": t.label}
    there = L.remote_target(t.id, t.computer, True, said, node=t.node, peer_id=t.peer_id, listed=t.listed)
    server = L.target_view(there)
    acts = server["actions"]
    downloads = there.downloads

    def _models(raw: Any) -> list[dict[str, Any]]:
        out = []
        for r in (raw if isinstance(raw, list) else [])[:200]:
            if not isinstance(r, dict):
                continue
            row = _data(r)
            row["fit"] = row.get("fit") if row.get("fit") in L.FIT_MARKS else L.UNKNOWN
            row["can_download"] = row.get("can_download") is True and downloads
            out.append(row)
        return out

    installed_models = []
    for r in (got.get("installed_models") if isinstance(got.get("installed_models"), list) else [])[:200]:
        if not isinstance(r, dict):
            continue
        row = _data(r)
        row["can_load"] = row.get("can_load") is True and acts[L.LOAD]
        row["can_unload"] = row.get("can_unload") is True and acts[L.UNLOAD]
        row["can_remove"] = row.get("can_remove") is True and acts[L.REMOVE]
        installed_models.append(row)
    search = got.get("search") if isinstance(got.get("search"), dict) else {}
    base.update(
        server=server,
        servers=[server if s.get("id") == t.id else s for s in base.get("servers") or []],
        hardware=hardware_of(got.get("hardware"), t.computer),
        summary=_txt(got.get("summary"), 600),
        models=_models(got.get("models")),
        installed=[r for r in (_data(got.get("installed")) or []) if isinstance(r, dict)][:200],
        installed_why=_txt(got.get("installed_why"), 200),
        installed_models=installed_models,
        search={"words": _txt(search.get("words"), 80), "models": _models(search.get("models")),
                "why": _txt(search.get("why"), 400)},
        checked=_txt(got.get("checked"), 20) or base.get("checked"),
    )
    return base


async def preview(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """What a download would be, before it starts: here, or asked there."""
    t = await asyncio.to_thread(_target, d, node_id)
    if t is None or not t.computer:
        return await asyncio.to_thread(L.preview, d, node_id, model)
    _need_manage(t)
    out = await _ask(d, t, "POST", f"{LIBRARY_PATH}/{t.remote_id}/size", body={"model": model},
                     seconds=PRESS_TIMEOUT_S["size"])
    return _mapped(out, t)


async def download(d: Any, node_id: str, model: str, *, loop: Any, started_by: str) -> dict[str, Any]:
    """Start a download (the press, or chat's approved card): here, or asked
    there. ``{"download": row, "preview": what was shown}``."""
    from ..fleet import pulls as P

    t = await asyncio.to_thread(_target, d, node_id)
    if t is None or not t.computer:
        return await asyncio.to_thread(P.start_download, d, node_id, model, loop=loop, started_by=started_by)
    _need_manage(t)
    out = await _ask(d, t, "POST", f"{LIBRARY_PATH}/{t.remote_id}/download", body={"model": model},
                     seconds=PRESS_TIMEOUT_S["download"])
    row = _remote_row(out.get("download"), t, yours=True)
    if row is None:
        raise L.LibraryProblem(f"{t.computer} answered, but did not say the download started.", status=502)
    return {"download": row, "preview": _mapped(out.get("preview"), t)}


async def act(d: Any, action: str, node_id: str, model: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Load, Unload or Remove: here, or asked there (Remove only with its
    card's press, *confirmed*)."""
    fn = {L.LOAD: L.load, L.UNLOAD: L.unload, L.REMOVE: L.remove}[action]
    t = await asyncio.to_thread(_target, d, node_id)
    if t is None or not t.computer:
        kw = {"confirmed": confirmed is True} if action == L.REMOVE else {}
        return await asyncio.to_thread(fn, d, node_id, model, **kw)
    _need_manage(t)
    body: dict[str, Any] = {"model": model}
    if action == L.REMOVE:
        body["confirm"] = confirmed is True
    out = await _ask(d, t, "POST", f"{LIBRARY_PATH}/{t.remote_id}/{action}", body=body,
                     seconds=PRESS_TIMEOUT_S[action])
    return _mapped(out, t)


async def remove_card(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """The Remove card's words, before anything is removed."""
    t = await asyncio.to_thread(_target, d, node_id)
    if t is None or not t.computer:
        return await asyncio.to_thread(L.remove_preview, d, node_id, model)
    _need_manage(t)
    out = await _ask(d, t, "POST", f"{LIBRARY_PATH}/{t.remote_id}/remove-card", body={"model": model},
                     seconds=PRESS_TIMEOUT_S["remove-card"])
    return _mapped(out, t)


def _asking(d: Any, peer_id: str) -> "tuple[L.Target, list[L.Target]] | None":
    """43-c (fourth review): when this computer holds *peer_id*'s library,
    the server to name when asking it (its first this one may manage, or one
    standing for the computer when it lists none) and every server of it
    listed here; None when it does not. BLOCKING."""
    pid = str(peer_id)
    with _LOCK:
        lib = _libs(d).get(pid)
    if not isinstance(lib, dict) or not lib.get("manage"):
        return None
    theirs = [t for t in L.targets(d, paired=True) if t.computer and t.peer_id == pid]
    first = next((t for t in theirs if t.manage is True), None)
    if first is None:
        name = str(lib.get("name") or "")
        first = L.remote_target("", name, True, {"id": "", "label": name}, peer_id=pid)
    return first, theirs


async def downloads_read(d: Any) -> "tuple[list[dict[str, Any]], dict[str, str], dict[str, str] | None]":
    """This computer's downloads, and those on each paired computer that
    lets this one manage its models (one bounded request each, all at once,
    so one that sleeps holds up none of the others; one that does not answer
    adds none). With them, what asking each paired computer came to
    (``READ_*``, third and fourth review): ``read`` by each of its servers'
    ids, and ``paired`` by EVERY pairing this computer has (None when the
    pairings could not be read), so chat's card says why its download is
    missing whatever state that computer is in.

    Fourth review: a paired computer whose library this computer does not
    hold (it said no, or none of its answers reached this one since it
    started) is named by the mark its last ask left (:func:`_marks`); one
    that did not say no is asked for its library again here, at most every
    :data:`RETRY_S` (:func:`_claim_retry`), and its downloads at once when
    it answers, so a download still running there is listed again without a
    Check."""
    from ..fleet import pulls as P
    from .model_relay import peer_node_id
    from .store import store_for

    mgr = await asyncio.to_thread(P.manager_for, d)
    rows = await asyncio.to_thread(mgr.list)
    with _LOCK:
        known = [p for p, lib in _libs(d).items() if isinstance(lib, dict) and lib.get("manage")]
    try:
        peers: "list[Any] | None" = await asyncio.to_thread(lambda: list(store_for(d.platform).list()))
    except Exception:  # noqa: BLE001 — the pairings could not be read: those held are still asked
        peers = None
    read: dict[str, str] = {}
    said: dict[str, str] = {}

    def _came_to(peer_id: str, how: str, theirs: list[L.Target]) -> None:
        said[peer_id] = how
        if how:
            for each in theirs:
                read[each.id] = how

    def _server(raw: dict[str, Any], t: L.Target, by_id: dict[str, L.Target]) -> L.Target:
        node = _txt(raw.get("node_id"), 64)
        nid = peer_node_id(t.peer_id, str(raw.get("node_id") or ""))
        # A server of it this computer's copy of its library does not list
        # (added there since): named by its own id there, never as another.
        return by_id.get(nid) or L.remote_target(nid, t.computer, True, {"id": node, "label": f"{t.computer} · {node}"},
                                                 peer_id=t.peer_id)

    async def _theirs(peer_id: str, t: L.Target, theirs: list[L.Target]) -> list[dict[str, Any]]:
        try:
            got = await _ask(d, t, "GET", DOWNLOADS_PATH, seconds=DOWNLOADS_TIMEOUT_S)
        except L.LibraryProblem as exc:
            # 43-c (review): one miss keeps its last rows (bounded), so a
            # running download stays listed and is read again; a computer
            # that says no keeps none (second review: _not_listed).
            got_said = getattr(exc, "said", None)
            got_detail = str(getattr(exc, "said_words", "") or "")
            _came_to(peer_id, _why_not_read(got_said, got_detail), theirs)
            return _not_listed(d, peer_id, t.computer, got_said, got_detail)
        by_id = {x.id: x for x in theirs}
        out: list[dict[str, Any]] = []
        for raw in list(got.get("downloads") or [])[: P.LIST_LIMIT]:
            if not isinstance(raw, dict):
                continue
            row = _remote_row(raw, _server(raw, t, by_id))
            if row is not None:
                out.append(row)
        _keep_rows(d, peer_id, out)
        _came_to(peer_id, READ_ANSWERED, theirs)
        return out

    async def _held(peer_id: str) -> list[dict[str, Any]]:
        got = await asyncio.to_thread(_asking, d, peer_id)
        if got is None:  # dropped meanwhile (it said no, or the pairing went)
            _came_to(peer_id, await asyncio.to_thread(_mark_of, d, peer_id) or READ_UNPAIRED, [])
            return []
        return await _theirs(peer_id, *got)

    async def _not_held(peer: Any) -> list[dict[str, Any]]:
        pid = str(peer.id)
        if await asyncio.to_thread(_claim_retry, d, pid):
            try:
                await refresh(d, peer, seconds=DOWNLOADS_TIMEOUT_S)
            except Exception:  # noqa: BLE001 — never raises; marked as not asked
                log.warning("model library: a paired computer's library could not be asked", exc_info=True)
        got = await asyncio.to_thread(_asking, d, pid)
        if got is not None:
            return await _theirs(pid, *got)
        theirs = await asyncio.to_thread(
            lambda: [t for t in L.targets(d, paired=True) if t.computer and t.peer_id == pid])
        _came_to(pid, await asyncio.to_thread(_mark_of, d, pid), theirs)
        return []

    jobs = [_held(p) for p in known]
    if peers is not None:
        jobs += [_not_held(p) for p in peers if str(p.id) not in known]
    for theirs in await asyncio.gather(*jobs):
        rows.extend(theirs)
    rows.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
    paired = None if peers is None else {str(p.id): said.get(str(p.id), "") for p in peers}
    return rows, read, paired


async def downloads(d: Any, read: "dict[str, str] | None" = None) -> list[dict[str, Any]]:
    """:func:`downloads_read`'s rows; *read* (third review), when given, is
    filled with what asking each paired computer came to, by each of its
    servers' ids (``READ_*``)."""
    rows, said, _paired = await downloads_read(d)
    if read is not None:
        read.update(said)
    return rows


async def cancel(d: Any, download_id: str) -> dict[str, Any]:
    """Cancel: here, or on the paired computer the download runs on."""
    from ..fleet import pulls as P

    if REMOTE_SEP not in str(download_id):
        mgr = await asyncio.to_thread(P.manager_for, d)
        return await asyncio.to_thread(mgr.cancel, download_id)
    nid, rid = str(download_id).split(REMOTE_SEP, 1)
    t = await asyncio.to_thread(_target, d, nid)
    if t is None or not t.computer or not _ROW_ID.match(rid):
        raise P.PullRefused(NO_SUCH_DOWNLOAD, status=404)
    out = await _ask(d, t, "POST", f"{DOWNLOADS_PATH}/{rid}/cancel", body={}, seconds=CANCEL_TIMEOUT_S)
    row = _remote_row(out.get("download"), t, yours=True)
    if row is None:
        raise P.PullRefused(NO_SUCH_DOWNLOAD, status=404)
    return row


__all__ = [
    "HARDWARE_PATH", "LIBRARY_PATH", "DOWNLOADS_PATH", "PRESSES", "REMOTE_SEP",
    "register", "refresh", "forget", "stop_downloads_of",
    "view", "preview", "download", "act", "remove_card", "downloads", "downloads_read", "cancel",
]
