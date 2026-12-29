"""Your other computers: pair two PCs running Iron Jarvis in one step (v1.497.0).

The vision plan's leap 7, Phase 1. One computer shows a six-digit code
(``POST /peers/code``); on the other the user types that computer's address and
the code (``POST /peers/join``), which asks the first one to pair
(``POST /peers/pair``, the door the OTHER computer calls). Each side then holds:

* a token it made for the other (checked at its task door and its unpair door),
* the token the other made for it,
* a remote agent named for the other computer (its task door, message-back on),
  so "@desk do X" in chat hands the other computer the task and the answer
  comes back to that chat through the code that already does it.

``/peers/pair`` and ``/peers/unpair`` are exempt from the install token
(``auth._is_exempt``): the other computer never holds this one's install token.
``/peers/pair`` is checked by the code (one at a time, ten minutes, works once,
five wrong tries end it, ten tries a minute from anyone); ``/peers/unpair`` by
the token this computer made for that peer. Every other route here needs the
install token as usual.

Tasks a paired computer sends run exactly as the task door runs them: low
trust, on their own, nobody here answers their asks, Emergency stop refuses
them (``routes/agents.task_door_task``).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import secrets as _secrets
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...core.events import EventType
from ...core.logging import get_logger
from ...peers import allows as A
from ...peers import codes as C
from ...peers import library_door as LD
from ...peers import link as L
from ...peers import model_relay as MR
from ...peers import store as S

log = get_logger("daemon.routes.peers")
_CODES_LOCK = threading.Lock()

#: The most a pairing request may carry (it holds a code, two names, a port
#: and a token).
PAIR_MAX_BODY_BYTES = 16 * 1024

#: The other computer's refusals, read on the screen of the one typing the
#: code ("that computer" is this one, seen from there).
NOT_SHOWING = (
    "That computer is not showing a pairing code. On it, open Settings › Connections › Your other "
    "computers and press Show a pairing code, then type the new code here."
)
CODE_EXPIRED = (
    f"That code has run out (a code works for {C.CODE_TTL_S // 60} minutes). Show a new one on that "
    "computer and type it here."
)
CODE_WRONG = "That code is not right. Check the six digits shown on that computer."
CODE_USED_UP = (
    "That code was typed wrong too many times and no longer works. Show a new one on that computer."
)
TOO_MANY_TRIES = "That computer is taking too many pairing tries. Wait a minute and try again."
OLD_VERSION = (
    "The two computers run different versions of Iron Jarvis and cannot pair. Update both to the "
    "newest version, then try again."
)
NO_ADDRESS = (
    "That computer could not tell where this pairing request came from, so it did not pair and kept "
    "nothing. Try again, typing its address as its pairing screen shows it."
)
UNKNOWN_TOKEN = "This computer does not know that token."
#: The unpair door could not read or change its list just now (review,
#: v1.497.0): the other computer's Remove then says it could not tell this one.
UNPAIR_FAILED = "This computer could not end the pairing just now. Try again."
#: The computer showing the code could not keep the pairing (review,
#: v1.497.0): said to the one typing it, in place of an internal error.
KEEP_FAILED = (
    "That computer could not keep the pairing, so nothing was kept on either computer. Show a new "
    "code on it and try again."
)


#: How long the door that took the code may spend keeping the pairing before
#: it answers "nothing was kept" (v1.499.1 review). Well under the joining
#: side's whole wait (``link.PAIR_TIMEOUT_S``), so the two never disagree.
KEEP_MAX_S = 10.0

#: Keeps that finished after the door gave up: each is taken back when it
#: lands (tests wait on these).
_LATE_KEEPS: set[asyncio.Task] = set()


def join_failed_words(name: str, told: bool) -> str:
    """THIS computer could not keep a pairing the other one already kept: it
    was told to drop its side (or could not be)."""
    if told:
        return (
            f"This computer could not keep the pairing, so nothing was kept on either computer: {name} "
            "dropped its side too. Show a new code there and try again."
        )
    return (
        f"This computer could not keep the pairing, and {name} could not be told to drop its side. "
        "Remove this computer there (Settings › Connections › Your other computers on that computer), "
        "then show a new code there and try again."
    )

#: What this computer's screen says after a pairing it made. ``takes_tasks``:
#: the other computer said at pairing that it takes this one's tasks already
#: (an Iron Jarvis from before the switches). Otherwise every switch there
#: starts off (next leaps 41-a), so the words name the one step it takes.
def paired_words(name: str, takes_tasks: bool = False) -> str:
    if takes_tasks:
        return f"Paired with {name}. In chat, write “@{name}” and a task to hand it to that computer."
    return (
        f"Paired with {name}. To hand it tasks, turn on “Send me tasks” for this computer on {name} "
        f"(Settings › Connections › Your other computers there). Then, in chat, write “@{name}” and a task."
    )


def removed_words(name: str, told: bool, stopped: int = 0) -> str:
    if told:
        said = f"Removed. {name} removed this computer from its list too."
    else:
        said = (
            f"Removed here. {name} could not be told, so remove this computer there too (Settings › "
            "Connections › Your other computers on that computer). It cannot reach this one any more "
            "either way."
        )
    return said + stopped_words(name, stopped)


def stopped_words(name: str, stopped: int) -> str:
    """v1.509.0 (second review F5): what Remove did to the tasks that
    computer had sent and that were still running here ("" for none)."""
    if stopped <= 0:
        return ""
    if stopped == 1:
        return f" The task {name} sent that was still running here was stopped."
    return f" The {stopped} tasks {name} sent that were still running here were stopped."


#: The summary a run that Remove stopped is left with (v1.509.0, F5).
def removed_stop_summary(name: str) -> str:
    return f"Stopped: {name} was removed from your other computers."


#: Next leaps 41-a: the summary a run is left with when "Send me tasks" was
#: turned off for the computer that sent it.
def tasks_off_stop_summary(name: str) -> str:
    return f"Stopped: “Send me tasks” was turned off for {name}."


#: How much of the other computer's "what I let you do" is read.
ALLOWS_MAX_BODY_BYTES = 4 * 1024
#: The peer door could not keep what the other computer said (it can try again).
ALLOWS_NOT_KEPT = "This computer could not note that just now. Try again."

#: Next leaps 41-b: the answer to a question a task asked (``POST
#: /peer/v1/answer``): a small body, read no further than this.
ANSWER_MAX_BODY_BYTES = 16 * 1024
#: One answer for every question that is not waiting for THIS computer's
#: answer (the task ended, the wait ran out, it was answered, or it is not
#: a task this computer sent): a caller cannot learn which questions exist.
QUESTION_GONE = (
    "That question is no longer waiting for an answer: the task ended, the wait ran out, "
    "or it was already answered."
)
NO_SUCH_PEER = "No paired computer has that name."

#: The name every tell to the other computer runs under, so a drain finds the
#: tells of ITS OWN event loop (``asyncio.all_tasks``) with no list kept at
#: module level (Z-1).
TELL_TASK_NAME = "peer-tell"
#: How long :func:`drain_tells` waits before it fails loudly: a tell is one
#: bounded try (``link.TELL_TIMEOUT_S``) after one vault read.
DRAIN_TELLS_MAX_S = 30.0


def tells_still_going_words(count: int, seconds: float) -> str:
    return f"{count} tell(s) to a paired computer still on their way after {seconds:g} s."


def _tells_of(d: Any) -> set[asyncio.Task]:
    """This app's tells still on their way (the strong reference that keeps
    each task alive until it ends). Kept on the app's own state (``d``),
    never in a module-level set (Z-1): two apps in one process never share
    them, nothing here outlives the app, and a drain never reads it (it finds
    its own loop's tells by name)."""
    tells = getattr(d, "peer_tells", None)
    if tells is None:
        tells = set()
        d.peer_tells = tells
    return tells


async def drain_tells(timeout: float = DRAIN_TELLS_MAX_S) -> None:
    """Wait for the tells still on their way on THIS event loop (tests).

    Only tells not yet ``done()`` are awaited, through ``asyncio.wait``, which
    always yields: ``while tells: await asyncio.gather(*tells)`` spins forever
    when every listed tell has finished but its removal callback has not run
    yet (``docs/rules/daemon.md``, v1.388.2; the v1.555.0 Linux release hung
    300 s on exactly that). The loop gets one turn at the end, so those
    removals run before this returns. Another loop's tells are never touched.
    Raises :class:`TimeoutError` in words after ``timeout`` seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(float(timeout), 0.0)
    while True:
        going = [
            t for t in asyncio.all_tasks(loop)
            if t.get_name() == TELL_TASK_NAME and not t.done()
        ]
        if not going:
            break
        left = deadline - loop.time()
        if left <= 0:
            raise TimeoutError(tells_still_going_words(len(going), timeout))
        await asyncio.wait(going, timeout=left)
    await asyncio.sleep(0)


class AllowsRefused(Exception):
    """A change to what a paired computer may do was refused: ``status`` and
    the words for the screen."""

    def __init__(self, status: int, words: str) -> None:
        super().__init__(words)
        self.status = status
        self.words = words


def stop_runs_of(d: Any, peer: Any, summary: str, *, limit: int = 500) -> list[str]:
    """Stop every live run a task from ``peer`` started here
    (``options["remote_peer"]`` is its id, written at the task door),
    through the orchestrator's one stop path (``cancel_session``, cross-loop
    safe, the way Emergency stop's ``stop_unattended`` reaches a run), its
    summary saying why. BLOCKING; returns the ids stopped; never raises.
    (v1.509.0, F5: Remove; next leaps 41-a: "Send me tasks" turned off.)"""
    from sqlmodel import select

    from ...agents.task_door import REMOTE_PEER_OPTION, REMOTE_TASK_ORIGIN
    from ...core.db import session_scope
    from ...core.models import Session, SessionStatus

    orch = getattr(d, "orchestrator", None)
    if orch is None or not getattr(peer, "id", ""):
        return []
    try:
        with session_scope(d.platform.engine) as db:
            rows = db.exec(
                select(Session.id, Session.options_json)
                .where(
                    Session.status.in_(  # type: ignore[attr-defined]
                        [SessionStatus.ACTIVE, SessionStatus.QUEUED]
                    )
                )
                .where(Session.origin.startswith(f"{REMOTE_TASK_ORIGIN}:"))  # type: ignore[union-attr]
                .limit(max(int(limit), 1))
            ).all()
    except Exception:  # noqa: BLE001
        log.warning("pairing: the runs of a paired computer could not be read", exc_info=True)
        return []
    stopped: list[str] = []
    for sid, options_json in rows:
        try:
            opts = json.loads(options_json) if isinstance(options_json, str) else options_json
        except (TypeError, ValueError):
            continue
        if not isinstance(opts, dict) or opts.get(REMOTE_PEER_OPTION) != peer.id:
            continue
        if orch.stop_with_reason(sid, summary):
            stopped.append(sid)
    return stopped


def _tell_later(d: Any, store: S.PeerStore, peer: Any, allows: list[str]) -> None:
    """Tell the other computer what it may do now, without holding the
    answer up (one bounded try; its next Check reads the same anyway). The
    task is kept on this app's own list until it ends (:func:`_tells_of`);
    the daemon's shutdown cancels one still on its way with the loop's other
    tasks, and nothing waits on it."""

    async def _tell() -> None:
        try:
            token = await asyncio.to_thread(store.out_token, peer)
            if token:
                await L.tell_allows(peer.address, token, allows)
        except Exception:  # noqa: BLE001 — a tell is a courtesy, never a failure
            log.warning("pairing: could not tell a paired computer what it may do", exc_info=True)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # no loop (a thread's caller): its next Check says it
        return
    tells = _tells_of(d)
    task = loop.create_task(_tell(), name=TELL_TASK_NAME)
    tells.add(task)
    task.add_done_callback(tells.discard)


async def tell_current(d: Any, name: str) -> None:
    """Tell the paired computer ``name`` what it may do here NOW (one
    bounded courtesy tell, in the background), after a change that did not
    come through :func:`change_allows`: a person's Undo of chat's
    ``peer_allow_off`` (next leaps 42-a review: the other computer's model
    menu hears "Use my models" came back on). Never raises."""
    try:
        store = await asyncio.to_thread(S.store_for, d.platform)
        peer = await asyncio.to_thread(store.get, name)
        if peer is not None:
            _tell_later(d, store, peer, A.on_keys(A.allows_of(peer)))
    except Exception:  # noqa: BLE001 — a tell is a courtesy, never a failure
        log.warning("pairing: could not tell a paired computer what it may do", exc_info=True)


async def change_allows(d: Any, name: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Change what the paired computer ``name`` may do here: THE body of
    ``PATCH /peers/{name}/allows`` (the card) and of chat's ``peer_allow_off``
    (which only ever sends switches set to False, D-41.2). The switch is
    written first, so a task arriving after it is refused; then, when "Send
    me tasks" went off, the tasks that computer sent that still run here are
    stopped, the way Remove stops them. One ``peer.allows_changed`` event, and
    one bounded tell to the other computer so its card's line is true.
    Raises :class:`AllowsRefused` in words."""
    from ...core.events import EventType

    store = await asyncio.to_thread(S.store_for, d.platform)
    peer = await asyncio.to_thread(store.get, name)
    if peer is None:
        raise AllowsRefused(404, NO_SUCH_PEER)
    try:
        before, after = await asyncio.to_thread(store.set_allows, peer.id, changes)
    except S.AllowsProblem as exc:
        raise AllowsRefused(409, str(exc)) from None
    except LookupError:
        raise AllowsRefused(404, NO_SUCH_PEER) from None
    stopped: list[str] = []
    if before.get(A.SEND_TASKS) and not after.get(A.SEND_TASKS):
        stopped = await asyncio.to_thread(stop_runs_of, d, peer, tasks_off_stop_summary(peer.name))
    if before.get(A.USE_MODELS) and not after.get(A.USE_MODELS):
        # Next leaps 42-a: its answers still coming from a model here stop.
        from ...peers.model_relay import cut_off

        cut_off(str(peer.id))
    if before.get(A.MANAGE_MODELS) and not after.get(A.MANAGE_MODELS):
        # Next leaps 43-c: the downloads it asked for here stop, with words.
        from ...peers.library_door import stop_downloads_of

        await asyncio.to_thread(stop_downloads_of, d, peer)
    if before.get(A.CODE) and not after.get(A.CODE):
        # Next leaps 12-c: the coding work it started here that has not
        # ended stops (its ending still goes home: "Stopped").
        from ...harness.peer_code import stop_work_of

        stopped += await asyncio.to_thread(stop_work_of, d, peer)
    fresh = await asyncio.to_thread(store.get, name) or peer
    if before != after:
        try:
            await d.platform.event_bus.publish(
                EventType.PEER_ALLOWS_CHANGED, {"name": peer.name, "by": "here"}
            )
        except Exception:  # noqa: BLE001 — the change stands either way
            log.warning("could not publish %s", EventType.PEER_ALLOWS_CHANGED, exc_info=True)
    if A.on_keys(before) != A.on_keys(after):
        _tell_later(d, store, fresh, A.on_keys(after))
    return {
        "peer": S.peer_view(fresh),
        "before": before,
        "after": after,
        "stopped": len(stopped),
        "said": A.may_line(peer.name, after) + stopped_words(peer.name, len(stopped)),
    }


def send_queued_words(name: str, on: bool) -> str:
    """Next leaps 42-b: what the card and chat say after the switch moved."""
    from ...assignments.pool import SEND_QUEUED_LABEL

    if on:
        return (
            f"“{SEND_QUEUED_LABEL}” is on for {name}: a queued task that may run on {name} or any of "
            f"your computers goes there while this PC is busy and {name} is free."
        )
    return (
        f"“{SEND_QUEUED_LABEL}” is off for {name}: queued tasks wait for this PC. Tasks already sent "
        f"to {name} finish there."
    )


async def change_send_queued(d: Any, name: str, on: bool) -> dict[str, Any]:
    """Next leaps 42-b: THE body of ``PATCH /peers/{name}/send-queued`` (the
    card's press) and of chat's ``peer_allow_off`` for this switch (which
    only ever turns it off). Written under the store's lock; one
    ``peer.allows_changed``; the dispatcher is woken when it went on.
    Raises :class:`AllowsRefused` in words."""
    from ...core.events import EventType

    store = await asyncio.to_thread(S.store_for, d.platform)
    peer = await asyncio.to_thread(store.get, name)
    if peer is None:
        raise AllowsRefused(404, NO_SUCH_PEER)
    try:
        before, after = await asyncio.to_thread(store.set_send_queued, peer.id, on)
    except S.AllowsProblem as exc:
        raise AllowsRefused(400, str(exc)) from None
    except LookupError:
        raise AllowsRefused(404, NO_SUCH_PEER) from None
    if before != after:
        try:
            await d.platform.event_bus.publish(
                EventType.PEER_ALLOWS_CHANGED, {"name": peer.name, "by": "here", "send_queued": after}
            )
        except Exception:  # noqa: BLE001 — the change stands either way
            log.warning("could not publish %s", EventType.PEER_ALLOWS_CHANGED, exc_info=True)
        if after:
            disp = getattr(d.platform, "assignment_dispatcher", None)
            wake = getattr(disp, "wake", None)
            if callable(wake):
                try:
                    wake()
                except Exception:  # noqa: BLE001
                    pass
    fresh = await asyncio.to_thread(store.get, name) or peer
    return {
        "peer": S.peer_view(fresh),
        "before": before,
        "after": after,
        "said": send_queued_words(peer.name, after),
    }


class SendQueuedBody(BaseModel):
    """``PATCH /peers/{name}/send-queued`` (next leaps 42-b): this computer's
    own "Send it my queued tasks when it is free", on or off."""

    model_config = ConfigDict(extra="forbid")

    on: StrictBool


class AddressUpdateBody(BaseModel):
    """``PATCH /peers/{name}/address`` (P0-11): update a paired computer's
    network address after proving its existing ``out_token`` there."""

    model_config = ConfigDict(extra="forbid")

    address: str


class SyncBody(BaseModel):
    """``POST /peers/sync`` (P1-10): wake/on-demand peer re-sync."""

    model_config = ConfigDict(extra="forbid")

    force: StrictBool = False


class CodeBody(BaseModel):
    #: What this computer calls itself when it pairs (empty = keep it).
    this_name: str = ""


class JoinBody(BaseModel):
    #: The other computer's address, as its pairing screen shows it.
    address: str = ""
    #: The six digits that computer shows.
    code: str = ""
    #: What to call that computer here (empty = the name it gives itself).
    name: str = ""
    #: What this computer calls itself (empty = keep it).
    this_name: str = ""


class AllowsBody(BaseModel):
    """``PATCH /peers/{name}/allows`` (next leaps 41-a): only what is given
    changes. Switches are true or false (never a word); a folder list is
    absolute folders on this PC; ``seen_note`` takes the once-note away."""

    model_config = ConfigDict(extra="forbid")

    may_send_tasks: StrictBool | None = None
    may_read_record: StrictBool | None = None
    may_ask_back: StrictBool | None = None
    may_hand_over: StrictBool | None = None
    may_code: StrictBool | None = None
    may_use_models: StrictBool | None = None
    may_manage_models: StrictBool | None = None
    record_folders: list[str] | None = None
    code_folders: list[str] | None = None
    seen_note: StrictBool | None = None


class AnswerBody(BaseModel):
    """``POST /peers/{name}/answer`` (next leaps 41-b): the person's answer to
    a question that paired computer asked in the chat ``thread_id``."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    question_id: str
    text: str


class HandOverBody(BaseModel):
    """Next leaps 41-c: the chat's "Send to <computer>" press."""

    model_config = ConfigDict(extra="forbid")
    thread_id: str
    #: H-11: the mark of the coding-session card the user answered
    #: (``view["code"]["seen"]``); Send refuses when the session changed
    #: since. "" = an older page (H-16: a coding session is then refused,
    #: ``OLDER_PAGE``), or not a coding session (not checked).
    seen: str = Field(default="", max_length=64)


def _ip(text: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(str(text or "").strip().strip("[]"))
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _own_port(request: Request) -> int:
    """The port this Iron Jarvis answers on (8787 in the desktop app)."""
    port = request.url.port
    if not port:
        server = request.scope.get("server")
        if isinstance(server, (tuple, list)) and len(server) == 2 and isinstance(server[1], int):
            port = server[1]
    return int(port or S.DEFAULT_PORT)


def _lan_guess() -> str:
    """This PC's address on its network, best effort (a UDP 'connect' picks
    the route; nothing is sent). "" when there is none."""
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


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def register(app: FastAPI, d: Any) -> None:
    """Install the /peers routes."""
    from ..auth import PEER_PAIR_PATH, PEER_UNPAIR_PATH

    def _store() -> S.PeerStore:
        return S.store_for(d.platform)

    def _codes() -> C.PairingCodes:
        # Made once, under a lock: ``_view`` reaches this from a worker thread
        # while a handler on the loop may make a code, and two holders made at
        # once would lose the code shown.
        with _CODES_LOCK:
            codes = getattr(d.platform, "_pairing_codes", None)
            if not isinstance(codes, C.PairingCodes):
                codes = C.PairingCodes()
                try:
                    setattr(d.platform, "_pairing_codes", codes)
                except Exception:  # noqa: BLE001
                    pass
            return codes

    async def _publish(kind: str, payload: dict[str, Any]) -> None:
        try:
            await d.platform.event_bus.publish(kind, payload)
        except Exception:  # noqa: BLE001 — the pairing stands either way
            log.warning("could not publish %s", kind, exc_info=True)

    def _network(request: Request) -> dict[str, Any]:
        port = _own_port(request)
        addresses = S.this_computers_addresses(port)
        try:
            saved = bool(getattr(d.platform.config, "lan_access", False))
        except Exception:  # noqa: BLE001
            saved = False
        return {"saved": saved, "applied": bool(addresses), "addresses": addresses}

    def _view(request: Request) -> dict[str, Any]:
        store = _store()
        active = _codes().active()
        code = (
            {"code": active[0], "shown": C.shown(active[0]), "expires_at": active[1].isoformat()}
            if active
            else None
        )
        from ...peers.allows import table as _switch_table

        return {
            "this_name": store.this_name(),
            "peers": [S.peer_view(p) for p in store.list()],
            "code": code,
            "network": _network(request),
            # Next leaps 41-a: the switches, in order, and which of them
            # this version can turn on (the card draws from this one table).
            "switches": _switch_table(),
        }

    @app.get("/peers")
    def list_peers(request: Request) -> dict[str, Any]:
        """The paired computers, this computer's own name, the pairing code
        being shown (if any) and whether other computers can reach this one.
        Never a token."""
        return _view(request)

    @app.post("/peers/code")
    def make_code(request: Request, body: CodeBody | None = None) -> dict[str, Any]:
        """Show a pairing code (a new one replaces the old). The other
        computer types it with this computer's address."""
        if body is not None and body.this_name.strip():
            _store().set_this_name(body.this_name)
        _codes().make()
        return _view(request)

    @app.post("/peers/code/cancel")
    def cancel_code(request: Request) -> dict[str, Any]:
        _codes().cancel()
        return _view(request)

    @app.post("/peers/join")
    async def join(request: Request, body: JoinBody) -> dict[str, Any]:
        """Pair with the computer at ``address`` using the code it shows."""
        store = await asyncio.to_thread(_store)
        try:
            address = S.normalize_address(body.address)
            S.validate_peer_address_target(address)
        except S.AddressProblem as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        code = C.normalize(body.code)
        if not code:
            raise HTTPException(
                status_code=400, detail="The code is the six digits shown on the other computer."
            )
        if body.this_name.strip():
            this_name = await asyncio.to_thread(store.set_this_name, body.this_name)
        else:
            this_name = await asyncio.to_thread(store.this_name)
        port = _own_port(request)
        guess = await asyncio.to_thread(_lan_guess)
        in_token = _secrets.token_urlsafe(32)
        try:
            answer = await L.pair(
                address, code=code, name=this_name, port=port, door_token=in_token, guess=guess
            )
        except L.LinkFailed as exc:
            raise HTTPException(status_code=409, detail=exc.words) from None
        their_name = answer["name"]
        wanted = body.name.strip() or their_name or S.FALLBACK_NAME
        # Where the other computer reaches THIS one: the address it saw this
        # request come from (that route is proven), else this PC's own guess.
        seen = _ip(answer.get("seen_as")) or _ip(guess)
        my_address = S.address_from(str(seen), port) if seen else S.address_from("127.0.0.1", port)

        def _keep() -> tuple[Any, Any]:
            name, replaces = store.free_name(wanted, address=address)
            added = store.add(
                name=name,
                their_name=their_name,
                address=address,
                in_token=in_token,
                out_token=answer["door_token"],
                my_address=my_address,
                replaces=replaces,
            )
            return added, replaces

        try:
            peer, replaces = await asyncio.to_thread(_keep)
        except Exception:  # noqa: BLE001 — said in words below, never the exception's text
            # All or nothing (review, v1.497.0): the other computer has
            # already kept its side, holding a token for a pairing this one
            # never kept. Tell it to drop that side with the token it gave
            # this one (its unpair door checks exactly that token).
            log.warning("pairing: this computer could not keep the pairing", exc_info=True)
            told = await L.unpair(address, answer["door_token"])
            raise HTTPException(
                status_code=500,
                detail=join_failed_words(S.peer_name(their_name) if their_name else address, told),
            ) from None
        # C19-C11: re-pairing resets switches to OFF, so tear down the replaced
        # peer's active tasks, model relays, FleetRegistry nodes, and downloads.
        if replaces is not None:
            await _teardown_peer(replaces)
        # Next leaps 41-a: what the other computer said it lets this one do
        # (nothing, for a new pairing; an Iron Jarvis from before the switches
        # says nothing and takes tasks), kept for the card's line and said.
        they = answer.get("allows")
        older = they is None
        await asyncio.to_thread(
            store.note_they_allow, peer.id, [A.SEND_TASKS] if older else list(they), older=older
        )
        peer = await asyncio.to_thread(store.get, peer.name) or peer
        await _publish(EventType.PEER_PAIRED, {"name": peer.name})
        return {
            "peer": S.peer_view(peer),
            "said": paired_words(peer.name, takes_tasks=older or A.SEND_TASKS in they),
            **(await asyncio.to_thread(_view, request)),
        }

    @app.post(PEER_PAIR_PATH)
    async def pair_here(request: Request) -> dict[str, Any]:
        """The OTHER computer asks to pair, with the code this one shows.

        Exempt from the install token; checked by the code. In order: ten
        tries a minute from anyone (429), a small body read no further than
        its cap (413), the protocol, the token's shape and where the request
        came from (400), then the code (403 none / run out / used up, 401
        wrong). Only then is anything kept, all or nothing (500 in words)."""
        codes = _codes()
        if not codes.take_try():
            raise HTTPException(status_code=429, detail=TOO_MANY_TRIES)
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > PAIR_MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="That pairing request is too large.")
        # Read up to the cap and stop (review, v1.497.0): anyone on the network
        # reaches this door, and a body with no length (chunked) used to be
        # held in memory WHOLE, up to the app's 256 MB ceiling, before its size
        # was looked at.
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > PAIR_MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="That pairing request is too large.")
        try:
            body = json.loads(bytes(raw) or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be a JSON object")
        if body.get("protocol") != L.PROTOCOL:
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        their_token = body.get("door_token")
        if not S.valid_token(their_token):
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        port = body.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        # Where the other computer is: the address its request CAME FROM, and
        # nothing it says (review, v1.497.0: the first cut fell back to the
        # body's "address", so a sender that could not be placed chose where
        # this computer would later send its token and its tasks). Where THIS
        # computer is, as the other one reaches it: the address it dialed (the
        # Host guard already accepted it). Both are read BEFORE the code, so a
        # request that cannot be placed never uses the code up.
        client = getattr(request, "client", None)
        seen = _ip(getattr(client, "host", "") if client else "")
        host = (request.headers.get("host") or "").strip()
        my_address = f"{request.url.scheme or 'http'}://{host}" if host else ""
        if seen is None or not my_address:
            raise HTTPException(status_code=400, detail=NO_ADDRESS)
        their_address = S.address_from(str(seen), port)
        verdict = codes.check(body.get("code"))
        if verdict == C.NO_CODE:
            raise HTTPException(status_code=403, detail=NOT_SHOWING)
        if verdict == C.EXPIRED:
            raise HTTPException(status_code=403, detail=CODE_EXPIRED)
        if verdict == C.USED_UP:
            # The screen showing the code is told it ended (review, v1.497.0):
            # it would otherwise keep a dead code up for the rest of its ten
            # minutes.
            await _publish(EventType.PEER_CODE_ENDED, {"why": "wrong_tries"})
            raise HTTPException(status_code=403, detail=CODE_USED_UP)
        if verdict != C.OK:
            raise HTTPException(status_code=401, detail=CODE_WRONG)
        # The code was right (and is now used up).
        their_name = S.peer_name(body.get("name"))
        in_token = _secrets.token_urlsafe(32)

        def _keep() -> tuple[Any, str, Any]:
            store = _store()
            name, replaces = store.free_name(their_name, address=their_address)
            peer = store.add(
                name=name,
                their_name=their_name,
                address=their_address,
                in_token=in_token,
                out_token=str(their_token),
                my_address=my_address,
                replaces=replaces,
            )
            return peer, store.this_name(), replaces

        keeping = asyncio.ensure_future(asyncio.to_thread(_keep))
        try:
            peer, this_name, replaces = await asyncio.wait_for(asyncio.shield(keeping), timeout=KEEP_MAX_S)
        except asyncio.TimeoutError:
            # The joining side would give up soon and keep nothing: say so
            # now, and take this side back whenever the slow keep lands, so a
            # pairing is never left on one computer only.
            log.warning("pairing: keeping the pairing took longer than %.0f s; it is taken back", KEEP_MAX_S)
            late = asyncio.ensure_future(_take_back_late(keeping))
            _LATE_KEEPS.add(late)
            late.add_done_callback(_LATE_KEEPS.discard)
            raise HTTPException(status_code=503, detail=KEEP_FAILED) from None
        except Exception:  # noqa: BLE001 — never the exception's text to the other computer
            # ``add`` took back whatever it had written. The app's own 500
            # envelope would have sent this door's caller — anyone on the
            # network who had the code — the exception class and message.
            log.warning("pairing: could not keep the pairing", exc_info=True)
            raise HTTPException(status_code=500, detail=KEEP_FAILED) from None
        # C19-C11: tear down replaced peer's active tasks, model relays,
        # FleetRegistry nodes, and library downloads when re-pairing in place.
        if replaces is not None:
            await _teardown_peer(replaces)
        await _publish(EventType.PEER_PAIRED, {"name": peer.name})
        return {
            "protocol": L.PROTOCOL,
            "name": this_name,
            "door_token": in_token,
            "seen_as": str(seen),
            # Next leaps 41-a: what this computer lets the other one do (a new
            # pairing: nothing), so its screen names the step and its card's
            # line is right from the start.
            "allows": A.on_keys(A.allows_of(peer)),
        }

    async def _take_back_late(keeping: "asyncio.Future[tuple[Any, str, Any]]") -> None:
        """A keep the door already answered "nothing was kept" for: once it
        finishes, remove what it kept (its record, tokens and remote agent).
        Never raises."""
        try:
            peer, _name, _replaces = await keeping
        except Exception:  # noqa: BLE001 — it failed: ``add`` already took itself back
            return
        try:
            await asyncio.to_thread(_store().remove, peer.name)
        except Exception:  # noqa: BLE001
            log.warning("pairing: could not take back a pairing kept too late", exc_info=True)

    async def _teardown_peer(peer: Any) -> list[str]:
        """Stop a removed or replaced peer's tasks, model relays, FleetRegistry
        nodes, and library downloads (C19-C11)."""
        stopped = await asyncio.to_thread(_stop_runs_of, peer)
        MR.cut_off(str(peer.id))
        await asyncio.to_thread(MR.forget, d, str(peer.id))
        await asyncio.to_thread(LD.stop_downloads_of, d, peer)
        LD.forget(d, str(peer.id))
        return stopped

    @app.post(PEER_UNPAIR_PATH)
    async def unpair_here(request: Request) -> dict[str, Any]:
        """The OTHER computer removed its pairing with this one: remove this
        side too. Checked by the token this computer made for that peer."""
        if not _codes().take_try():
            raise HTTPException(status_code=429, detail=TOO_MANY_TRIES)
        token = _bearer(request)

        def _end() -> Any:
            store = _store()
            peer = store.verify(token)
            if peer is not None:
                store.remove(peer.name)
            return peer

        try:
            peer = await asyncio.to_thread(_end)
        except Exception:  # noqa: BLE001 — fail closed, in words, never the exception's text
            # This door takes no install token: the app's own 500 envelope
            # would have handed its caller the exception's class and message.
            log.warning("pairing: could not end a pairing the other computer ended", exc_info=True)
            raise HTTPException(status_code=503, detail=UNPAIR_FAILED) from None
        if peer is None:
            raise HTTPException(status_code=401, detail=UNKNOWN_TOKEN)
        # v1.509.0 (F5): its tasks still running here stop too.
        await asyncio.to_thread(_stop_runs_of, peer)
        # Next leaps 42-a: its answers from a model here stop, and the models
        # it shared with this computer leave the model menu.
        MR.cut_off(str(peer.id))
        await asyncio.to_thread(MR.forget, d, str(peer.id))
        # Next leaps 43-c: the downloads it asked for here stop, and its
        # servers leave this computer's library.
        await asyncio.to_thread(LD.stop_downloads_of, d, peer)
        LD.forget(d, str(peer.id))
        await _publish(EventType.PEER_REMOVED, {"name": peer.name, "by": "them"})
        return {"removed": True}

    async def _check_one(peer: Any) -> dict[str, Any]:
        store = await asyncio.to_thread(_store)
        token = await asyncio.to_thread(store.out_token, peer)
        ok = False
        try:
            if not token:
                raise L.LinkFailed("This computer lost its token for that one. Remove it and pair again.")
            they = await L.check(peer.address, token)
            await asyncio.to_thread(store.note_ok, peer.id)
            # Next leaps 41-a: what it lets THIS computer do, for the card's
            # line (a cache only, never a permission here).
            await asyncio.to_thread(
                store.note_they_allow, peer.id, list(they.get("allows") or []), older=bool(they.get("older"))
            )
            ok = True
        except L.LinkFailed as exc:
            await asyncio.to_thread(store.note_error, peer.id, exc.words)
            # Next leaps 42-a: the models it shares stay listed, as not
            # answering (no second request).
            try:
                MR._fleet(d).note_peer_answer(str(peer.id), False, exc.words)  # noqa: SLF001
            except Exception:  # noqa: BLE001 — wording only
                pass
        if ok:
            # Next leaps 42-a: what it shares with this computer is read again
            # (one bounded request, in the background).
            MR.sync_later(d, peer.name)
        if ok:
            # v1.510.0 (second review F3): it answered at the pairing's own
            # address, so the answers this computer still owes it go now (the
            # other computer, hearing this Check at its door, does the same).
            from ...agents.task_door import retry_owed_soon

            try:
                retry_owed_soon(d.platform, peer_id=str(peer.id), pressed=True)
            except Exception:  # noqa: BLE001 — bookkeeping only
                log.warning("pairing: the owed answers could not be started", exc_info=True)
        fresh = await asyncio.to_thread(store.get, peer.name)
        return {"ok": ok, "peer": S.peer_view(fresh or peer)}

    @app.post("/peers/check")
    async def check_all(request: Request) -> dict[str, Any]:
        """Ask every paired computer whether it still answers (all at once,
        each bounded)."""
        peers = await asyncio.to_thread(lambda: _store().list())
        if peers:
            await asyncio.gather(*(_check_one(p) for p in peers))
        return await asyncio.to_thread(_view, request)

    @app.post("/peers/sync")
    async def sync_peers(body: SyncBody | None = None) -> dict[str, Any]:
        """P1-10 / P2-5: debounced wake/on-demand re-sync of paired computers'
        shared models + re-validation of the phone door's secure address."""
        force = bool(body.force) if body is not None else False
        synced = await MR.sync_on_wake(d, force=force)
        phone_door = getattr(d.platform, "phone_door", None)
        if phone_door is not None and hasattr(phone_door, "revalidate_secure"):
            try:
                await phone_door.revalidate_secure()
            except Exception:  # noqa: BLE001 — best effort on wake
                log.debug("phone door secure revalidation on wake failed", exc_info=True)
        return {"ok": True, "synced": synced}

    @app.post("/peers/{name}/check")
    async def check_one(name: str) -> dict[str, Any]:
        peer = await asyncio.to_thread(lambda: _store().get(name))
        if peer is None:
            raise HTTPException(status_code=404, detail="No paired computer has that name.")
        return await _check_one(peer)

    @app.patch("/peers/{name}/address")
    async def update_peer_address(name: str, body: AddressUpdateBody) -> dict[str, Any]:
        """P0-11: update a paired computer's address (LAN HTTP or Tailscale
        ``.ts.net`` HTTPS) ONLY after proving this computer's existing
        ``out_token`` at the new address via ``L.check``. Preserves all
        switches, folders, tokens, and remote-agent settings intact."""
        try:
            new_address = S.normalize_address(body.address)
            S.validate_peer_address_target(new_address)
        except S.AddressProblem as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        store = await asyncio.to_thread(_store)
        peer = await asyncio.to_thread(store.get, name)
        if peer is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_PEER)
        token = await asyncio.to_thread(store.out_token, peer)
        if not token:
            raise HTTPException(
                status_code=409,
                detail="This computer lost its token for that one. Remove it and pair again.",
            )
        # Proof first: the existing out_token MUST be accepted at new_address.
        try:
            they = await L.check(new_address, token)
        except L.LinkFailed as exc:
            raise HTTPException(status_code=409, detail=exc.words) from None
        try:
            updated = await asyncio.to_thread(store.update_address, name, new_address)
        except LookupError:
            raise HTTPException(status_code=404, detail=NO_SUCH_PEER) from None
        await asyncio.to_thread(
            store.note_they_allow,
            updated.id,
            list(they.get("allows") or []),
            older=bool(they.get("older")),
        )
        MR.sync_later(d, updated.name)
        from ...agents.task_door import retry_owed_soon

        try:
            retry_owed_soon(d.platform, peer_id=str(updated.id), pressed=True)
        except Exception:  # noqa: BLE001 — bookkeeping only
            log.warning("pairing: the owed answers could not be started", exc_info=True)
        await _publish(EventType.PEER_ALLOWS_CHANGED, {"name": updated.name, "by": "address"})
        fresh = await asyncio.to_thread(store.get, updated.name) or updated
        return {
            "ok": True,
            "peer": S.peer_view(fresh),
            "said": f"Updated {updated.name}'s address to {new_address}.",
        }

    @app.delete("/peers/{name}")
    async def remove_peer(name: str) -> dict[str, Any]:
        """End a pairing: tell the other computer (one bounded try), then
        remove it here whatever it answered."""
        store = await asyncio.to_thread(_store)
        peer = await asyncio.to_thread(store.get, name)
        if peer is None:
            raise HTTPException(status_code=404, detail="No paired computer has that name.")
        token = await asyncio.to_thread(store.out_token, peer)
        told = await L.unpair(peer.address, token) if token else False
        await asyncio.to_thread(store.remove, name)
        # v1.509.0 (F5): the tasks it sent that still run here stop, after
        # the pairing is gone (so their answer is never sent: the reply finds
        # no pairing and records why).
        stopped = await asyncio.to_thread(_stop_runs_of, peer)
        # Next leaps 42-a: its answers from a model here stop, and what it
        # shared with this computer leaves the model menu.
        MR.cut_off(str(peer.id))
        await asyncio.to_thread(MR.forget, d, str(peer.id))
        # Next leaps 43-c: the downloads it asked for here stop, and its
        # servers leave this computer's library.
        await asyncio.to_thread(LD.stop_downloads_of, d, peer)
        LD.forget(d, str(peer.id))
        await _publish(EventType.PEER_REMOVED, {"name": name, "by": "here"})
        return {
            "removed": True,
            "told": told,
            "stopped": len(stopped),
            "said": removed_words(name, told, len(stopped)),
        }

    def _stop_runs_of(peer: Any, *, limit: int = 500) -> list[str]:
        """Remove's stop (v1.509.0, F5): :func:`stop_runs_of` with its
        summary; next leaps 12-c: and the coding work it started here.
        BLOCKING; never raises."""
        from ...harness.peer_code import stop_work_of

        stopped = stop_runs_of(d, peer, removed_stop_summary(peer.name), limit=limit)
        return stopped + stop_work_of(d, peer)

    # --- what a paired computer may do here (next leaps 41-a) ---------------

    @app.patch("/peers/{name}/allows")
    async def set_peer_allows(name: str, body: AllowsBody) -> dict[str, Any]:
        """The card's switches for one paired computer (install bearer: the
        card is the only caller; a paired computer's own token never opens
        it). Only what is given changes. A switch whose thing is not in this
        version cannot be turned on (409 in words); a folder that cannot be
        used is refused in words. Turning "Send me tasks" off stops that
        computer's tasks still running here, the way Remove does."""
        changes = body.model_dump(exclude_none=True)
        if not changes:
            raise HTTPException(status_code=400, detail="Say which switch to change.")
        try:
            return await change_allows(d, name, changes)
        except AllowsRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    @app.patch("/peers/{name}/send-queued")
    async def set_peer_send_queued(name: str, body: SendQueuedBody) -> dict[str, Any]:
        """Next leaps 42-b: the card's "Send it my queued tasks when it is
        free" for one paired computer (install bearer: the card is the only
        caller; a paired computer's own token never opens it). Off for every
        pairing until this press."""
        try:
            return await change_send_queued(d, name, body.on)
        except AllowsRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    from ..auth import PEER_LOAD_PATH

    @app.get(PEER_LOAD_PATH)
    async def peer_asks_load(request: Request) -> dict[str, Any]:
        """Next leaps 42-b: a paired computer asks how busy this one is,
        because a queued task of its own may run here (``assignments/pool``,
        at most every few minutes and only while such a task waits). Its own
        token only, behind "Send me tasks" for it (``peer_for``). Answers
        ``{slots_free, running, queued}``: this computer's own work goes
        first (``pool.load_here``). Nothing is started."""
        from ...assignments.pool import load_here
        from ...peers.door import peer_for

        await peer_for(d.platform, request, A.SEND_TASKS)
        return await asyncio.to_thread(load_here, d.platform)

    from ..auth import PEER_ALLOWS_PATH

    @app.post(PEER_ALLOWS_PATH)
    async def peer_says_allows(request: Request) -> dict[str, Any]:
        """THE PEER DOOR's first route: the OTHER computer says what it now
        lets this one do (its card's switches changed), so this card's line
        is true without a Check. Its own token only (``peers/door.peer_for``;
        exempt from the install bearer for exactly this path). Kept as a
        cache for the card, never a permission here. A small body, read no
        further than its cap; a failure in words, never the 500 envelope."""
        from ...core.events import EventType
        from ...peers.door import _source, peer_for

        peer = await peer_for(d.platform, request)
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > ALLOWS_MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="That is too large to take.")
        try:
            body = json.loads(bytes(raw) or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict) or body.get("protocol") != L.PROTOCOL:
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        allows = body.get("allows")
        if not isinstance(allows, list):
            raise HTTPException(status_code=400, detail=OLD_VERSION)

        def _keep() -> None:
            store = _store()
            store.note_they_allow(peer.id, allows)
            store.note_heard(peer.id, _source(request))

        try:
            await asyncio.to_thread(_keep)
        except Exception:  # noqa: BLE001 — in words, never the exception's text
            log.warning("pairing: could not note what a paired computer allows", exc_info=True)
            raise HTTPException(status_code=503, detail=ALLOWS_NOT_KEPT) from None
        await _publish(EventType.PEER_ALLOWS_CHANGED, {"name": peer.name, "by": "them"})
        # Next leaps 42-a: what it shares with this computer is read again
        # (or dropped, when "Use my models" went off there).
        MR.sync_later(d, peer.name)
        return {"ok": True}

    @app.post("/peers/{name}/answer")
    async def answer_peer_question(name: str, body: AnswerBody) -> dict[str, Any]:
        """Next leaps 41-b: the question card's Send (install bearer: the
        chat page is its caller). The question is claimed on its chat line
        under the conversation lock, sent to that computer, and settled
        (``peers/ask_back.answer``): answered, gone for good (410, its
        words), answered or being sent already from another press (409, its
        words: the line says how it stands, the card never ends it) or open
        again (502, why). One answer per question, whoever presses."""
        from ...peers import ask_back as AB

        out = await AB.answer(d.platform, name, body.thread_id, body.question_id, body.text)
        if out["ok"]:
            return out
        status = {AB.GONE: 410, AB.ANSWERED: 409, AB.SENDING: 409}.get(out["state"], 502)
        if out["said"] in (AB.NO_SUCH_PEER, AB.NO_SUCH_QUESTION):
            status = 404
        elif out["said"] in (AB.EMPTY, AB.TOO_LONG):
            status = 400
        raise HTTPException(status_code=status, detail=out["said"])

    from ..auth import PEER_ANSWER_PATH

    @app.post(PEER_ANSWER_PATH)
    async def peer_answers_question(request: Request) -> dict[str, Any]:
        """Next leaps 41-b: the OTHER computer's person answers a question a
        task it sent asked while it runs here (``agents/remote_ask``). Its
        own token only, behind "Send me tasks" for it (``peer_for``); then
        the question must be waiting, be that run's, and that run's task must
        have come from THIS caller (``remote_ask.take_answer``, checked and
        written under one lock: the first answer is the answer). Anything
        else is one 404 in words. The answer is data for the run, never an
        OK for anything that needs one here."""
        from ...agents import remote_ask as RA
        from ...peers.door import _source, peer_for

        peer = await peer_for(d.platform, request, A.SEND_TASKS)
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > ANSWER_MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="That answer is too long to take.")
        try:
            body = json.loads(bytes(raw) or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict) or body.get("protocol") != L.PROTOCOL:
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        sid, qid, text = body.get("session_id"), body.get("question_id"), body.get("text")
        if not RA.valid_id(sid) or not RA.valid_id(qid) or not isinstance(text, str):
            raise HTTPException(status_code=400, detail=OLD_VERSION)
        text = text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Write an answer first.")
        if len(text) > RA.ANSWER_CHARS:
            raise HTTPException(
                status_code=413, detail=f"An answer can be up to {RA.ANSWER_CHARS} characters."
            )
        if RA.take_answer(str(peer.id), sid, qid, text) != RA.TAKEN:
            raise HTTPException(status_code=404, detail=QUESTION_GONE)
        try:
            await asyncio.to_thread(lambda: _store().note_heard(peer.id, _source(request)))
        except Exception:  # noqa: BLE001 — bookkeeping only
            pass
        return {"ok": True}

    # Next leaps 41-c: "Send this chat to my desk". The chat's card reads
    # what would go (GET) and sends it (POST); both are this PC's page's
    # (install bearer). The other computer's door is ``peers/hand_over_door``.
    @app.get("/peers/{name}/hand-over")
    async def hand_over_preview(name: str, thread_id: str = "") -> dict[str, Any]:
        """What "Send to <name>" would send from the saved chat
        ``thread_id``: its messages (and how many are left out), its files
        with their sizes, the folder's name, whether it is Local only, the
        line about the unencrypted link, and ``refusal`` (words) when it may
        not go. Nothing is sent."""
        from ...agents import hand_over as HO

        return await HO.preview(d.platform, thread_id, name)

    @app.post("/peers/{name}/hand-over")
    async def hand_over_send(name: str, body: HandOverBody) -> dict[str, Any]:
        """Send the saved chat to the paired computer ``name``
        (``agents/hand_over.send_chat``): refused in words before anything is
        sent, or sent whole and started there."""
        from ...agents import hand_over as HO

        out = await HO.send_chat(d.platform, body.thread_id, name, seen=body.seen)
        if not out.get("ok"):
            raise HTTPException(status_code=int(out.get("status") or 502), detail=out.get("words") or "")
        return out

    @app.get("/peers/asks/{ask_id}/names")
    async def hand_over_ask_names(ask_id: str) -> dict[str, Any]:
        """H-11: the files a coding session's Send card in chat names, on
        this PC's own screen only (``tools/base.pc_detail_of``: the same list
        the card's count and Send come from). The phone's door refuses every
        ``/peers`` path, so the names never reach it. 404 when this card
        holds none (not a coding session, or an old card)."""
        from ...tools.base import pc_detail_of

        got = pc_detail_of(ask_id)
        if got is None:
            raise HTTPException(status_code=404, detail="This card names no files.")
        return got

    from ...peers import hand_over_door as HD

    HD.register(app, d)

    # Next leaps 12-c: "Start coding work here" — the folders this computer
    # lets that one use, the card's facts, and the start (``peers/code_door``).
    from ...peers import code_door as CD

    CD.register(app, d)

    # Next leaps 42-a: "Use my models" — the list this computer shares and
    # its relay (``peers/model_relay``), behind the same peer door.
    MR.register(app, d)
