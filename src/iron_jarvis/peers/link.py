"""Calls to the other computer: pair, check, unpair (v1.497.0).

Each call is ONE request with a total deadline (``asyncio.timeout``: httpx's
own timeout is per phase), no redirects followed, and an answer read up to a
small cap. Every failure comes back as plain words for the screen; a token is
never in them.

:data:`CLIENT` is the one seam: the tests hand it a client wired to a second
Iron Jarvis in the same process; the app leaves it None and a fresh
``httpx.AsyncClient`` is made per call.
"""

from __future__ import annotations

import asyncio
import errno
import json
import socket
import ssl
from typing import Any, Callable

from ..core.logging import get_logger
from ..daemon.auth import PEER_PAIR_PATH as PAIR_PATH
from ..daemon.auth import PEER_UNPAIR_PATH as UNPAIR_PATH

log = get_logger(__name__)

#: The pairing protocol's version, sent both ways.
PROTOCOL = 1

__all__ = [
    "PAIR_PATH", "UNPAIR_PATH", "PROTOCOL", "LinkFailed", "pair", "check", "they_allow", "tell_allows",
    "answer", "unpair", "load", "hand_over", "hand_over_piece", "code_folders", "code",
]

#: What the Host guard answers for an address this computer does not answer
#: to (``daemon/auth``: ``_reject(..., "host not allowed")``).
HOST_REFUSED = "host not allowed"

#: Total deadlines.
PAIR_TIMEOUT_S = 15.0
CHECK_TIMEOUT_S = 6.0
UNPAIR_TIMEOUT_S = 8.0
TELL_TIMEOUT_S = 6.0
LOAD_TIMEOUT_S = 6.0
ANSWER_TIMEOUT_S = 10.0
#: Next leaps 41-c: a hand-over's text parts (up to 2 MB) and one piece of a
#: file (4 MB) each get this long in all.
HAND_OVER_TIMEOUT_S = 60.0

#: The most of an answer read.
MAX_ANSWER_BYTES = 64 * 1024

#: Tests replace this with ``lambda: httpx.AsyncClient(transport=...)``.
CLIENT: Callable[[], Any] | None = None


def _client() -> Any:
    import httpx

    if CLIENT is not None:
        return CLIENT()
    return httpx.AsyncClient(
        timeout=PAIR_TIMEOUT_S, follow_redirects=False, trust_env=False
    )


class LinkFailed(Exception):
    """The other computer could not be asked, or said no. ``words`` is the
    plain sentence for the screen; ``status`` the HTTP status (0 = none)."""

    def __init__(
        self, words: str, status: int = 0, *, timed_out: bool = False, kind: str = ""
    ) -> None:
        super().__init__(words)
        self.words = words
        self.status = status
        #: H-30: the request went and no answer came in time, so whether the
        #: other computer acted on it is not known (else it was never reached
        #: or it answered with a refusal).
        self.timed_out = timed_out
        #: P1-10: transport failure class (``connect_timeout``, ``timeout``,
        #: ``refused``, ``dns``, ``tls``, ``unreached``, or ``""``).
        self.kind = kind


def _detail(text: str) -> str:
    """The other computer's own ``detail`` sentence, masked and short."""
    from ..detections.redact import mask

    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None
    detail = parsed.get("detail") if isinstance(parsed, dict) else ""
    if not isinstance(detail, str):
        return ""
    return " ".join(str(mask(detail)).split())[:240]


def _exc_chain(exc: BaseException | None) -> list[BaseException]:
    """Walk ``exc`` plus its ``__cause__`` / ``__context__`` chain (bounded)."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen and len(chain) < 12:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def _unreached(address: str, exc: BaseException | None, timed_out: bool, seconds: float) -> LinkFailed:
    """P1-10: classify transport failures into actionable plain-English diagnostics:
    ConnectTimeout (Windows Firewall / packet drop), general timeout,
    ConnectionRefusedError (app closed / lan_access off), DNS resolution
    failure, TLS/SSL handshake failure, or generic unreachable."""
    chain = _exc_chain(exc)
    cls_names = {type(e).__name__ for e in chain}
    low_msgs = " | ".join(str(e).lower() for e in chain)

    # 1. ConnectTimeout (firewall silent drop / unreachable port).
    if "ConnectTimeout" in cls_names:
        return LinkFailed(
            f"Connecting to {address} timed out after {int(seconds)} seconds — a firewall "
            "(such as Windows Firewall) may be blocking the port, or the address may be wrong. "
            "Check that Iron Jarvis is allowed through the firewall on that computer and that "
            "the address is right.",
            timed_out=True,
            kind="connect_timeout",
        )

    # 2. Other timeout (request deadline / read timeout).
    if timed_out or any(name.endswith("Timeout") or name == "TimeoutException" for name in cls_names):
        return LinkFailed(
            f"The computer at {address} did not answer within {int(seconds)} seconds. Check that "
            "Iron Jarvis is open there, that it lets other computers reach it, and that the address is right.",
            timed_out=True,
            kind="timeout",
        )

    # 3. TLS / SSL error (certificate mismatch, plain HTTP on HTTPS port, etc.).
    if any(isinstance(e, ssl.SSLError) for e in chain) or any(
        k in low_msgs for k in ("certificate verify failed", "ssl:", "wrong version number", "tls")
    ):
        return LinkFailed(
            f"Could not establish a secure (TLS) connection to {address}. Check the https address "
            "and certificate on that computer (for example, Tailscale HTTPS), or try http:// on your "
            "local network.",
            kind="tls",
        )

    # 4. DNS lookup failure (unknown hostname / MagicDNS off).
    if any(isinstance(e, socket.gaierror) for e in chain) or any(
        k in low_msgs
        for k in (
            "getaddrinfo failed",
            "name or service not known",
            "nodename nor servname",
            "temporary failure in name resolution",
            "no address associated with hostname",
        )
    ):
        return LinkFailed(
            f"Could not find a computer named {address} (name lookup failed). Check the spelling, "
            "that both computers are on the same network or Tailscale, or try its IP address.",
            kind="dns",
        )

    # 5. ConnectionRefusedError (app closed or lan_access off / listening loopback only).
    refused_errnos = {errno.ECONNREFUSED, 10061}
    if any(
        isinstance(e, ConnectionRefusedError)
        or (isinstance(e, OSError) and getattr(e, "errno", None) in refused_errnos)
        for e in chain
    ) or any(k in low_msgs for k in ("connection refused", "actively refused", "winerror 10061")):
        return LinkFailed(
            f"The computer at {address} refused the connection. Iron Jarvis may be closed there, "
            "or “Let other computers on my network reach this Iron Jarvis” may be turned off "
            "(Settings › Connections › Your other computers on that computer).",
            kind="refused",
        )

    # 6. Generic unreachable fallback.
    return LinkFailed(
        f"No computer answered at {address}. Check the address, that Iron Jarvis is open there, and that "
        "it lets other computers reach it (Settings › Connections › Your other computers on that computer).",
        kind="unreached",
    )


async def _request(method: str, url: str, *, address: str, token: str = "", body: Any = None,
                   seconds: float, max_bytes: int = MAX_ANSWER_BYTES) -> tuple[int, str]:
    """One bounded request. Returns ``(status, text)``; raises LinkFailed when
    nothing answered. At most *max_bytes* of the answer are read (next leaps
    43-c: a library view is larger than a pairing's answers)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    deadline = asyncio.timeout(seconds)
    exc: BaseException | None = None
    try:
        async with deadline:
            async with _client() as client:
                async with client.stream(method, url, json=body, headers=headers) as resp:
                    raw = bytearray()
                    async for chunk in resp.aiter_bytes():
                        raw += chunk
                        if len(raw) >= max_bytes:
                            break
                    return int(resp.status_code), bytes(raw[:max_bytes]).decode(
                        "utf-8", errors="replace"
                    )
    except TimeoutError as err:
        exc = err
        if deadline.expired():
            raise _unreached(address, exc, True, seconds) from None
    except LinkFailed:
        raise
    except Exception as err:  # noqa: BLE001 — refused / no route / DNS / anything
        exc = err
    log.info("paired computer at %s not reached (%s)", address, type(exc).__name__ if exc else "?")
    raise _unreached(address, exc, False, seconds) from None


def _refused(status: int, text: str, address: str) -> LinkFailed:
    """The other computer answered with a refusal: its own words where it
    gave them, else what the status means."""
    said = _detail(text)
    if status == 403 and said == HOST_REFUSED:
        return LinkFailed(
            f"The computer at {address} did not accept that address. Type one of the addresses its pairing "
            "screen shows, exactly as shown.", status
        )
    if status == 400 and not said:
        return LinkFailed(
            f"The computer at {address} did not accept that address. Type one of the addresses its pairing "
            "screen shows, exactly as shown.", status
        )
    if status in (403, 401) and said:
        return LinkFailed(said, status)
    if status == 404:
        return LinkFailed(
            f"The computer at {address} answered, but it cannot pair. Update Iron Jarvis there to the "
            "newest version, then try again.", status
        )
    if status == 429:
        return LinkFailed(said or "That computer is taking too many pairing tries. Wait a minute and try again.",
                          status)
    if said:
        return LinkFailed(said, status)
    return LinkFailed(f"The computer at {address} turned the pairing away (it answered {status}).", status)


async def pair(address: str, *, code: str, name: str, port: int, door_token: str,
               guess: str) -> dict[str, Any]:
    """Ask the computer at ``address`` to pair with this one. Returns its
    answer ``{name, door_token, seen_as, allows}``; raises LinkFailed in words.
    ``allows`` (next leaps 41-a) is what it lets this computer do, or None
    from an Iron Jarvis before the switches (it takes this one's tasks)."""
    from .allows import wire_allows
    from .store import valid_token

    body = {
        "protocol": PROTOCOL,
        "code": code,
        "name": name,
        "port": int(port),
        "address": guess,
        "door_token": door_token,
    }
    status, text = await _request("POST", address.rstrip("/") + PAIR_PATH, address=address,
                                  body=body, seconds=PAIR_TIMEOUT_S)
    if status // 100 != 2:
        raise _refused(status, text, address)
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or not valid_token(answer.get("door_token")):
        raise LinkFailed(
            f"The computer at {address} answered, but not as Iron Jarvis does. Check the address.", status
        )
    return {
        "name": str(answer.get("name") or ""),
        "door_token": str(answer["door_token"]),
        "seen_as": str(answer.get("seen_as") or ""),
        "allows": wire_allows(answer["allows"]) if isinstance(answer.get("allows"), list) else None,
    }


def they_allow(text: str) -> dict[str, Any]:
    """What the other computer's task door said it lets this one do (next
    leaps 41-a): ``{allows: [switch keys], older: bool}``. An Iron Jarvis from
    before the switches answers no ``allows``: it takes this one's tasks
    (``takes_tasks``) and says nothing else (``older``). Only shown, never a
    permission here."""
    from .allows import SEND_TASKS, wire_allows

    try:
        answer = json.loads(text) if text else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return {"allows": [], "older": True}
    if "allows" not in answer:
        return {"allows": [SEND_TASKS] if answer.get("takes_tasks") is True else [], "older": True}
    return {"allows": wire_allows(answer.get("allows")), "older": False}


async def check(address: str, token: str) -> dict[str, Any]:
    """Does the paired computer at ``address`` still answer, and still know
    this computer's token? Returns what it lets this computer do
    (:func:`they_allow`); raises LinkFailed in words when it does not answer."""
    from .store import door_url

    status, text = await _request("GET", door_url(address), address=address, token=token,
                                  seconds=CHECK_TIMEOUT_S)
    if status == 200:
        return they_allow(text)
    # 401 (it does not know the token) or the door's own 403 (it takes no
    # tasks from this computer): either way the pairing is gone there.
    if status == 401 or (status == 403 and _detail(text) != HOST_REFUSED):
        raise LinkFailed(
            "That computer no longer knows this one: the pairing was removed there. Remove it here and pair "
            "again.", status
        )
    if status == 403:
        # Its Host guard turned away the address it was paired at. At pairing
        # time that means "type another address"; here nothing is being typed
        # (review, v1.497.0), so say what it means now.
        raise LinkFailed(
            f"The computer at {address} answered, but it no longer answers to that address. On that computer, "
            "Settings › Connections › Your other computers lists the addresses it answers to now: remove it "
            "here and pair again with one of them.", status
        )
    raise _refused(status, text, address)


async def tell_allows(address: str, token: str, allows: list[str]) -> bool:
    """Tell the paired computer at ``address`` what this one now lets it do
    (next leaps 41-a), so its card's line is true without a Check: the
    switch keys only, nothing else. True when it took it; an older Iron Jarvis
    (no such door: its install guard answers 401) or a computer that is off is
    False, and its next Check reads the same from the task door. Never
    raises."""
    from ..daemon.auth import PEER_ALLOWS_PATH

    try:
        status, _text = await _request("POST", address.rstrip("/") + PEER_ALLOWS_PATH, address=address,
                                       token=token, body={"protocol": PROTOCOL, "allows": list(allows)},
                                       seconds=TELL_TIMEOUT_S)
    except LinkFailed:
        return False
    return status // 100 == 2


async def answer(address: str, token: str, session_id: str, question_id: str, text: str) -> tuple[int, str]:
    """Next leaps 41-b: send the person's answer to a question a task asked on
    the paired computer at ``address`` (its ``POST /peer/v1/answer``, with the
    token it made for this one). ``(status, its own sentence)``; raises
    LinkFailed (in words) when nothing answered."""
    from ..daemon.auth import PEER_ANSWER_PATH

    status, text_back = await _request(
        "POST", address.rstrip("/") + PEER_ANSWER_PATH, address=address, token=token,
        body={"protocol": PROTOCOL, "session_id": session_id, "question_id": question_id, "text": text},
        seconds=ANSWER_TIMEOUT_S,
    )
    return status, _detail(text_back)


async def load(address: str, token: str) -> dict[str, int]:
    """Next leaps 42-b: how busy the paired computer at ``address`` is (its
    ``GET /peer/v1/load``, with the token it made for this one): ``{slots_free,
    running, queued}``, each a whole number from 0. Raises LinkFailed (with
    the status) when it did not answer or said no."""
    from ..daemon.auth import PEER_LOAD_PATH

    status, text = await _request("GET", address.rstrip("/") + PEER_LOAD_PATH, address=address, token=token,
                                  seconds=LOAD_TIMEOUT_S)
    if status != 200:
        raise LinkFailed(_detail(text) or f"The computer at {address} answered {status}.", status)
    try:
        answer = json.loads(text) if text else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise LinkFailed(f"The computer at {address} answered, but not as Iron Jarvis does.", status)
    out: dict[str, int] = {}
    for key in ("slots_free", "running", "queued"):
        raw = answer.get(key)
        value = raw if isinstance(raw, int) and not isinstance(raw, bool) else 0
        out[key] = max(0, min(int(value), 10_000))
    return out


def _json_of(text: str) -> dict[str, Any]:
    try:
        got = json.loads(text) if text else {}
    except ValueError:
        return {}
    if not isinstance(got, dict):
        return {}
    if isinstance(got.get("detail"), str):
        got["detail"] = _detail(text)
    return got


async def _send_bytes(method: str, url: str, *, address: str, token: str, content: bytes,
                      headers: dict[str, str], seconds: float) -> tuple[int, str]:
    """One bounded request whose body is ``content`` as it is (a piece of a
    file). Returns ``(status, text)``; raises LinkFailed when nothing
    answered."""
    sent = {"Authorization": f"Bearer {token}", **headers}
    deadline = asyncio.timeout(seconds)
    exc: BaseException | None = None
    try:
        async with deadline:
            async with _client() as client:
                async with client.stream(method, url, content=content, headers=sent) as resp:
                    raw = bytearray()
                    async for chunk in resp.aiter_bytes():
                        raw += chunk
                        if len(raw) >= MAX_ANSWER_BYTES:
                            break
                    return int(resp.status_code), bytes(raw[:MAX_ANSWER_BYTES]).decode(
                        "utf-8", errors="replace"
                    )
    except TimeoutError as err:
        exc = err
        if deadline.expired():
            raise _unreached(address, exc, True, seconds) from None
    except Exception as err:  # noqa: BLE001
        exc = err
    log.info("paired computer at %s not reached (%s)", address, type(exc).__name__ if exc else "?")
    raise _unreached(address, exc, False, seconds) from None


async def hand_over(address: str, token: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Next leaps 41-c: hand the paired computer at ``address`` a whole chat's
    text parts (its ``POST /peer/v1/hand-over``). ``(status, its answer)``,
    the answer's ``detail`` masked; raises LinkFailed (in words) when nothing
    answered."""
    from ..daemon.auth import PEER_HAND_OVER_PATH

    status, text = await _request(
        "POST", address.rstrip("/") + PEER_HAND_OVER_PATH, address=address, token=token,
        body=body, seconds=HAND_OVER_TIMEOUT_S,
    )
    return status, _json_of(text)


async def hand_over_piece(address: str, token: str, hid: str, n: int, at: int, data: bytes,
                          sha256: str) -> tuple[int, dict[str, Any]]:
    """Next leaps 41-c: one piece of file ``n`` of hand-over ``hid``, from
    byte ``at``, with its hash."""
    from urllib.parse import quote

    from ..daemon.auth import PEER_HAND_OVER_PATH

    url = f"{address.rstrip('/')}{PEER_HAND_OVER_PATH}/{quote(hid, safe='')}/files/{int(n)}?at={int(at)}"
    status, text = await _send_bytes(
        "PUT", url, address=address, token=token, content=data,
        headers={"Content-Type": "application/octet-stream", "X-Piece-Sha256": sha256},
        seconds=HAND_OVER_TIMEOUT_S,
    )
    return status, _json_of(text)


#: Next leaps 12-c: asking a paired computer for its folders, a card's facts,
#: or to start coding work, gets this long in all.
CODE_TIMEOUT_S = 15.0


async def code_folders(address: str, token: str) -> tuple[int, dict[str, Any]]:
    """Next leaps 12-c: the folders the paired computer at ``address`` lets
    this one start coding work in (its ``GET /peer/v1/code/folders``).
    ``(status, its answer)``, ``detail`` masked; raises LinkFailed (in words)
    when nothing answered."""
    from ..daemon.auth import PEER_CODE_FOLDERS_PATH

    status, text = await _request("GET", address.rstrip("/") + PEER_CODE_FOLDERS_PATH, address=address,
                                  token=token, seconds=CODE_TIMEOUT_S)
    return status, _json_of(text)


async def code(address: str, token: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Next leaps 12-c: one card's facts (``check``) or the start of coding
    work on the paired computer at ``address`` (its ``POST /peer/v1/code``).
    ``(status, its answer)``, ``detail`` masked; raises LinkFailed (in words)
    when nothing answered."""
    from ..daemon.auth import PEER_CODE_PATH

    status, text = await _request("POST", address.rstrip("/") + PEER_CODE_PATH, address=address,
                                  token=token, body=body, seconds=CODE_TIMEOUT_S)
    return status, _json_of(text)


async def unpair(address: str, token: str) -> bool:
    """Tell the paired computer at ``address`` that this one removed the
    pairing, so it removes its side too. True when it did. Never raises."""
    try:
        status, _text = await _request("POST", address.rstrip("/") + UNPAIR_PATH, address=address,
                                       token=token, body={"protocol": PROTOCOL},
                                       seconds=UNPAIR_TIMEOUT_S)
    except LinkFailed:
        return False
    return status // 100 == 2
