"""The desk's own work on its model servers goes first (next leaps 42-a, D-42.1).

A paired computer may use this computer's models ("Use my models", 42-a): its
requests reach a model server here through the relay
(``peers/model_relay``). The owner's settled choice D-42.1: the desk's OWN
work goes first, and a request from another computer waits for a free slot
and says so.

This module is the one place that knows what is "the desk's own work right
now": every model call this daemon makes to a model server of the user's own
(an OpenAI-compatible adapter with a reply budget: the ``custom`` and
``ollama`` slots and every ``fleet-*`` node) holds :func:`own_call` for as
long as it runs (``OpenAIAdapter.complete`` / ``stream``). The relay never
goes through an adapter, so it is never counted as the desk's own.

A server is named by its address ROOT (scheme, host and port: the path is
not part of it), so the ``custom`` slot and a fleet node at the same address
are one server. A "free slot" for a request from another computer is: no
call of the desk's own in flight on that server, and no other request from
that same computer running (one at a time per paired computer). Waiting is
event-driven (no polling): every release wakes the waiters, on their own
loops.

Pure memory, thread-safe, never raises into a model call.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from typing import Callable, Iterator
from urllib.parse import urlsplit

_LOCK = threading.Lock()
#: server root -> the desk's own calls in flight there.
_OWN: dict[str, int] = {}
#: server root (or "*" when unscoped) -> active interactive local coding turns.
_INTERACTIVE: dict[str, int] = {}
#: (server root, paired computer id) pairs with a relayed request running.
_PEERS: set[str] = set()
#: Waiters to wake on any release: (their loop, their event).
_WAITERS: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []


def server_root(url: str) -> str:
    """``scheme://host:port`` of *url*, lower-cased ("" when unreadable).
    The default port is written out, so ``http://box`` and ``http://box:80``
    are one server. Never raises."""
    try:
        raw = str(url or "").strip()
        if not raw:
            return ""
        if "://" not in raw:
            raw = "http://" + raw
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower().rstrip(".")
        if not host:
            return ""
        scheme = (parts.scheme or "http").lower()
        port = parts.port or (443 if scheme == "https" else 80)
        shown = f"[{host}]" if ":" in host else host
        return f"{scheme}://{shown}:{port}"
    except Exception:  # noqa: BLE001 — unreadable: no server
        return ""


def _wake() -> None:
    """Wake every waiter (each on its own loop). Called under no lock."""
    with _LOCK:
        waiters = list(_WAITERS)
    for loop, event in waiters:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # that loop is closed: nothing waits there any more
            pass


@contextlib.contextmanager
def own_call(url: str) -> Iterator[None]:
    """Hold "the desk's own work is running on this server" around one model
    call to *url*. Never raises on its own account."""
    root = server_root(url)
    if root:
        with _LOCK:
            _OWN[root] = _OWN.get(root, 0) + 1
    try:
        yield
    finally:
        if root:
            with _LOCK:
                left = _OWN.get(root, 0) - 1
                if left > 0:
                    _OWN[root] = left
                else:
                    _OWN.pop(root, None)
            if left <= 0:
                _wake()


def wake_all() -> None:
    """Wake every waiter so it looks again (a paired computer's switch went
    off: its waiting request must hear it now, not at its next tick)."""
    _wake()


def own_calls(url: str) -> int:
    """How many calls of the desk's own run on *url*'s server now."""
    root = server_root(url)
    with _LOCK:
        return _OWN.get(root, 0) if root else 0


@contextlib.contextmanager
def interactive_local_turn(url: str = "") -> Iterator[None]:
    """Mark an interactive local coding turn as actively using the GPU on
    *url*'s server (or globally via ``"*"`` when *url* is empty). Low-priority
    background utility calls consult :func:`interactive_local_busy` or
    :func:`yield_to_interactive` so they wait briefly or defer instead of
    contending for local VRAM / KV slots. Event-driven wakeup on release;
    never raises on its own account."""
    key = server_root(url) or "*"
    with _LOCK:
        _INTERACTIVE[key] = _INTERACTIVE.get(key, 0) + 1
    try:
        yield
    finally:
        with _LOCK:
            left = _INTERACTIVE.get(key, 0) - 1
            if left > 0:
                _INTERACTIVE[key] = left
            else:
                _INTERACTIVE.pop(key, None)
        if left <= 0:
            _wake()


def interactive_local_busy(url: str = "") -> bool:
    """True while an interactive local coding turn is active on *url*'s server
    (or on any local server when *url* is empty). Never raises."""
    root = server_root(url)
    with _LOCK:
        if not root:
            return any(count > 0 for count in _INTERACTIVE.values())
        return _INTERACTIVE.get(root, 0) > 0 or _INTERACTIVE.get("*", 0) > 0


async def yield_to_interactive(
    url: str = "",
    timeout_s: float = 2.0,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait (event-driven, zero polling) for an active interactive local coding
    turn on *url* (or any server when *url* is empty) to finish, up to
    *timeout_s* seconds.

    Returns ``True`` when the interactive lane is clear and the background
    utility call may proceed, or ``False`` if an interactive turn is still
    holding the GPU after *timeout_s* (caller should defer/skip)."""
    if not interactive_local_busy(url):
        return True
    budget = max(0.0, float(timeout_s))
    if budget <= 0.0:
        return not interactive_local_busy(url)
    deadline = clock() + budget
    while interactive_local_busy(url):
        remaining = deadline - clock()
        if remaining <= 0.0:
            return False
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        entry = (loop, event)
        with _LOCK:
            # Re-check under the lock so a release racing registration is never missed.
            if not (
                any(c > 0 for c in _INTERACTIVE.values())
                if not server_root(url)
                else (_INTERACTIVE.get(server_root(url), 0) > 0 or _INTERACTIVE.get("*", 0) > 0)
            ):
                return True
            _WAITERS.append(entry)
        try:
            await asyncio.wait_for(event.wait(), timeout=remaining)
        except (asyncio.TimeoutError, TimeoutError):
            return not interactive_local_busy(url)
        finally:
            with _LOCK:
                try:
                    _WAITERS.remove(entry)
                except ValueError:
                    pass
    return True


def _peer_key(url: str, peer_id: str) -> str:
    return f"{server_root(url)}|{peer_id}"


def try_take(url: str, peer_id: str) -> bool:
    """Take the slot for one request from the paired computer *peer_id* on
    *url*'s server, when it is free (see the module doc). True when taken;
    the caller then MUST :func:`give_back`."""
    root = server_root(url)
    key = _peer_key(url, peer_id)
    with _LOCK:
        if (root and _OWN.get(root, 0) > 0) or key in _PEERS:
            return False
        _PEERS.add(key)
        return True


def give_back(url: str, peer_id: str) -> None:
    """Free the slot :func:`try_take` took."""
    with _LOCK:
        _PEERS.discard(_peer_key(url, peer_id))
    _wake()


async def wait_change(seconds: float) -> None:
    """Wait until something is released (or *seconds* pass). Never raises
    a timeout; a cancel is a cancel."""
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    entry = (loop, event)
    with _LOCK:
        _WAITERS.append(entry)
    try:
        await asyncio.wait_for(event.wait(), timeout=max(0.0, float(seconds)))
    except (asyncio.TimeoutError, TimeoutError):
        pass
    finally:
        with _LOCK:
            try:
                _WAITERS.remove(entry)
            except ValueError:
                pass


def reset_for_tests() -> None:
    """Forget everything (tests only)."""
    with _LOCK:
        _OWN.clear()
        _INTERACTIVE.clear()
        _PEERS.clear()
        _WAITERS.clear()


__all__ = [
    "give_back",
    "interactive_local_busy",
    "interactive_local_turn",
    "own_call",
    "own_calls",
    "reset_for_tests",
    "server_root",
    "try_take",
    "wait_change",
    "wake_all",
    "yield_to_interactive",
]
