"""A paired computer's models in your model menu (next leaps 42-a, R3.30).

With "Use my models" on for the laptop at the desk (41-a's switch, the desk's
own card), the laptop's model menu lists the desk's models ("qwen3-coder · on
desk"); a chat that picks one is answered on the desk's model server, through
the desk.

TWO SWITCHES, ONE ON EACH SIDE. The desk's switch says what the laptop may
use; the laptop's user picks a desk model by name. Nothing here ever moves
work to the other computer by itself: a server a paired computer shares is
never a failover candidate (``ProviderManager.runtime_provider_names``) and a
failure on it is refused by name whatever the local policy says
(``ModelRouter._refuses_failover``).

THE DESK (this module's first half; both routes behind 41-a's peer door,
``peers/door.peer_for`` with "Use my models", exempt from the install bearer
for exactly these shapes in ``daemon/auth``):

* ``GET /peer/v1/models`` (:func:`offered`): the desk's own model servers and
  the models on each whose place ON THE DESK is this PC or its network
  (``egress.model_place``). A model the desk's own proxy passes on to a cloud
  service is never offered, and nothing that is not one of the user's own
  servers is (no cloud API, no subscription, no account): the desk never
  spends its own accounts or keys for another computer.
* ``POST /peer/v1/models/<server>/v1/chat/completions`` (:func:`relay`): the
  request, judged again at the call (the model must be one :func:`offered`
  lists and still stay on the desk's network), rebuilt from a list of known
  chat fields (:data:`BODY_KEYS`; a picture must be in the request itself,
  never a web address the desk's server would fetch), sent to that server
  with the server's OWN key read from the desk's vault, and its answer
  streamed back with that key taken out of every byte (:class:`_Masker`): the
  key never leaves the desk. Bounded: a body cap, a connect, read and total
  time limit, off the event loop for every read of the vault or the
  database.

D-42.1, THE DESK'S OWN WORK GOES FIRST: a relayed request waits while a call
of the desk's own runs on that server, and one request at a time per paired
computer (``providers/own_work``). A streamed request that waits SAYS SO: the
relay starts its answer with ``data: {"iron_jarvis_wait": ...}`` lines (an
OpenAI client skips them: no ``choices``, no ``error``), which the laptop's
adapter (:class:`PeerRelayAdapter`) turns into the live line's
``provider_wait`` frame ("desk is busy with its own work. This message waits
for a free slot."). A wait past its limit is refused in words.

COUNTED ONCE ON EACH SIDE, WITH WHERE IT RAN: the desk writes one usage row
per relayed call that reached its server ("For laptop, a paired computer: ran
on this PC", provider ``fleet-<server>``, the server's own token counts; a
call refused before that has no row, review round 2) and one
``peer.model_call`` event (also for a call it turned away: "recorded", with
no ``place``); the laptop counts the call on its chat, as any model call,
under the desk's server.

THE LAPTOP (second half): :func:`sync` asks each paired computer for its list,
whatever its last word said (a tell missed while this computer slept must not
hide the models until a Check; the answer decides, and the card's cached word
follows it), with the pairing's own token (one bounded request), and hands the registry
one ``FleetNode(source="peer")`` per shared server
(``FleetRegistry.set_peer_nodes``): its address is the pairing's, so Local
only judges it with the SAME predicate as any server (a pairing at a public
address reads cloud and Local only refuses it by name). Run on a Check, when
the other computer says its switches changed, and once at start; never on a
timer. What was last read is kept in ``<home>/peer-models.json`` (never a
token), so a restart lists the desk's models at once, marked as not checked
until the desk answers.

"USE MY MODELS" GOING OFF (or Remove, on either side) stops the relays still
running for that computer (:func:`cut_off`): one waiting for a slot hears it
at once, one not streamed is stopped at once (its request to the server is
closed), a streamed one at its next chunk. Each is refused in words.

A STREAM CUT WHEN THE DESK SLEEPS is refused by name: the relay ends a broken
upstream with an ``error`` chunk (the laptop's adapter raises it, never reads
a cut answer as finished), and a dropped connection is a transport failure the
router refuses for a local primary.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import Request

from ..core.logging import get_logger
from ..fleet.adapter import FleetAdapter
from ..fleet.models import FleetNode
from ..fleet.registry import PEER_SAID_LEAD
from . import allows as A

log = get_logger(__name__)

#: The wire's version, sent both ways.
PROTOCOL = 1

#: A shared server's id here: "peer-" and ten hex digits of the pairing and
#: the desk's server id (``fleet/registry.PEER_NODE_RX``).
PEER_NODE_PREFIX = "peer-"
#: The desk's server ids on the wire (a fleet node id's shape).
SERVER_ID_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
#: What the laptop keeps of the last lists it read.
SAVED_FILE = "peer-models.json"

# -- the desk's bounds --------------------------------------------------------
#: The most one relayed request may carry (a long chat with pictures).
MAX_BODY_BYTES = 16 * 1024 * 1024
#: How long to wait to reach the desk's own server.
CONNECT_S = 10.0
#: How long the server may go silent (``reply_budget.LOCAL_STREAM_READ_S``:
#: a local model may buffer a long tool call for minutes).
READ_S = 600.0
#: The most one relayed call may take in all.
TOTAL_S = 3600.0
#: How long a STREAMED request waits for a free slot (it says so meanwhile).
STREAM_WAIT_MAX_S = 300.0
#: How long a request that is NOT streamed waits (it cannot say so, and the
#: laptop's own read gives up after a minute).
PLAIN_WAIT_MAX_S = 40.0
#: A waiting stream says it again this often (it also keeps the line open).
WAIT_TICK_S = 10.0
#: The most of an error answer read from the server.
ERROR_BODY_MAX = 16 * 1024
#: The most of an answer that is not streamed.
ANSWER_MAX_BYTES = 32 * 1024 * 1024
#: What a key in an answer is replaced with.
HIDDEN = "[hidden]"
#: A key shorter than this is not looked for in an ANSWER (it would match
#: ordinary text and change the model's words).
MIN_SECRET = 8
#: A server's error words are searched for keys down to this length (review
#: round 3: an error that echoes a short key, "sk-1234", never reaches the
#: other computer).
MIN_ERROR_SECRET = 4

# -- the laptop's bounds ------------------------------------------------------
#: One ask for the other computer's list. Its first answer may build its
#: model menu (a few seconds on a busy PC), and the ask runs in the
#: background, so it is given room.
LIST_TIMEOUT_S = 20.0
MAX_SERVERS = 16
MAX_MODELS = 200
NAME_CHARS = 120

#: The key of a "waiting for a free slot" line on the relay's stream.
WAIT_KEY = "iron_jarvis_wait"
WAITING, TRYING = "waiting", "trying"

#: The usage row's session (``eval.call_ledger.STEP_SESSION``: a model call
#: that is no chat's and no run's).
USAGE_SESSION = "tool-use"

#: The chat-completions fields a relayed request may carry. Anything else is
#: dropped: a proxy may read a request's ``api_base`` / ``api_key`` and send
#: it somewhere the desk never chose.
BODY_KEYS = frozenset({
    "model", "messages", "tools", "tool_choice", "stream", "stream_options",
    "max_tokens", "max_completion_tokens", "temperature", "top_p", "top_k", "min_p",
    "stop", "response_format", "reasoning_effort", "seed", "n",
    "presence_penalty", "frequency_penalty", "repetition_penalty", "parallel_tool_calls",
    "guided_json", "guided_grammar", "guided_regex", "guided_choice", "grammar",
    "chat_template_kwargs",
})

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


# --------------------------------------------------------------------------- #
# words
# --------------------------------------------------------------------------- #


def peer_node_id(peer_id: str, server_id: str) -> str:
    """The id a shared server gets here: stable for the pairing and server."""
    digest = hashlib.sha256(f"{peer_id}:{server_id}".encode("utf-8")).hexdigest()
    return PEER_NODE_PREFIX + digest[:10]


def _clean(text: Any, limit: int = NAME_CHARS) -> str:
    """Outside text for a name: control characters gone, spaces folded, cut."""
    return " ".join(_CONTROL.sub(" ", str(text or "")).split())[:limit]


def waiting_words(computer: str) -> str:
    """The live line while a request waits on the other computer (D-42.1)."""
    who = computer or "The other computer"
    return f"{who} is busy with its own work. This message waits for a free slot there."


def _span(seconds: float) -> str:
    """"40 seconds", "5 minutes": a wait as long as it really was (under a
    minute is said in seconds, never rounded up to a minute)."""
    whole = max(1, int(round(float(seconds))))
    if whole < 60:
        return f"{whole} second" + ("" if whole == 1 else "s")
    minutes = max(1, int(round(whole / 60.0)))
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


def busy_words(computer: str, seconds: float) -> str:
    """The refusal when the wait ran out: nothing reached the model."""
    return (
        f"{computer} was busy with its own work for {_span(seconds)}, so nothing was sent to its "
        "model. Try again in a moment."
    )


def not_shared_words(computer: str, model: str) -> str:
    return f"{computer} does not share “{_clean(model, 80)}” with this computer."


def cloud_words(computer: str, model: str) -> str:
    return (
        f"{computer} does not share “{_clean(model, 80)}”: its model server passes it on to a cloud "
        f"service, and {computer} never uses its own accounts for another computer."
    )


def server_not_answering_words(computer: str, label: str) -> str:
    return f"{computer}'s model server {label} is not answering right now."


def server_refused_key_words(computer: str, label: str) -> str:
    return f"{computer}'s model server {label} turned away {computer}'s own key. Check that server on {computer}."


#: Where the relay's own sentence ends and the words its model server sent
#: begin, in an error it passes on (review round 4). The other computer's
#: chat cuts there: the sentence is its headline, the server's words go to
#: the detail and the hover only (``failure_words.classify``: a title never
#: carries a server's own text).
SAID_LEAD = PEER_SAID_LEAD
#: The relay's mark on an ``error`` it writes into a stream itself: one
#: without it is the model server's own, and the other computer's adapter
#: words it as this relay would (:meth:`PeerRelayAdapter._consume_chat_stream`).
RELAY_KEY = "iron_jarvis_relay"


def server_error_words(computer: str, label: str = "") -> str:
    """The relay's sentence for an error its model server sent: the same
    headline the laptop's own server would get ("... answered with an
    error"), never the server's words."""
    server = f"{computer}'s model server {label}" if label else f"{computer}'s model server"
    return f"{server} answered with an error."


def cut_words(computer: str) -> str:
    return f"{computer}'s model server stopped in the middle of the answer, so the rest never arrived."


def switched_off_words(computer: str) -> str:
    return f"“Use my models” was turned off for this computer on {computer}, so the answer stopped."


def result_words(computer: str, place: str) -> str:
    """The desk's usage row's words: whose call, and where it ran."""
    where = "this PC" if place == "this_pc" else "your network"
    return f"For {computer}, a paired computer: ran on {where}"


# --------------------------------------------------------------------------- #
# the key never leaves the desk
# --------------------------------------------------------------------------- #


class _Masker:
    """Takes the desk's keys out of a byte stream, across chunk ends: a tail
    that could be the start of a key is held until the next chunk."""

    def __init__(self, secrets: "list[str]") -> None:
        self.secrets = sorted(
            {s.encode("utf-8") for s in secrets if isinstance(s, str) and len(s) >= MIN_SECRET},
            key=len, reverse=True,
        )
        #: Keys too short to look for in an answer, looked for in error words.
        self.short = sorted(
            {s for s in secrets if isinstance(s, str) and MIN_ERROR_SECRET <= len(s) < MIN_SECRET},
            key=len, reverse=True,
        )
        self.buf = b""

    def _scrub(self, data: bytes) -> bytes:
        for s in self.secrets:
            data = data.replace(s, HIDDEN.encode())
        return data

    def _held(self, data: bytes) -> int:
        best = 0
        for s in self.secrets:
            for k in range(min(len(s) - 1, len(data)), 0, -1):
                if k > best and data.endswith(s[:k]):
                    best = k
                    break
        return best

    def feed(self, chunk: bytes) -> bytes:
        if not self.secrets:
            return chunk
        data = self._scrub(self.buf + chunk)
        keep = self._held(data)
        self.buf = data[len(data) - keep:] if keep else b""
        return data[: len(data) - keep] if keep else data

    def flush(self) -> bytes:
        data, self.buf = self._scrub(self.buf), b""
        return data

    def text(self, value: str) -> str:
        out = value
        for s in self.secrets:
            out = out.replace(s.decode("utf-8", "replace"), HIDDEN)
        return out

    def words(self, value: str) -> str:
        """:meth:`text` for a server's ERROR words: short keys too."""
        out = self.text(value)
        for s in self.short:
            out = out.replace(s, HIDDEN)
        return out


# --------------------------------------------------------------------------- #
# THE DESK: what it shares
# --------------------------------------------------------------------------- #


def _fleet(d: Any) -> Any:
    return getattr(d, "fleet", None) or getattr(getattr(d, "platform", None), "fleet", None)


def shareable(node: Any) -> bool:
    """A server of the desk's OWN that may be shared: switched on, in the
    model menu, top-level (never a proxy's backend), not itself shared by
    another computer (no chain of computers), speaking the OpenAI protocol
    (the relay forwards that shape), with an id the relay's path can carry."""
    try:
        return (
            bool(node.enabled) and bool(node.routable) and not node.parent_id
            and getattr(node, "source", "") != "peer"
            and (getattr(node, "protocol", "openai") or "openai") == "openai"
            and bool(SERVER_ID_RX.match(str(node.id or "")))
        )
    except Exception:  # noqa: BLE001
        return False


def offered(d: Any) -> list[dict[str, Any]]:
    """What this computer shares with a paired one that may use its models:
    ``[{id, label, models: [{model, place, tool_use, vision}]}]``. Read from
    the model menu's own rows (``routes/connections.selectable_models``, the
    cached catalog) and judged per MODEL by the one predicate
    (``egress.model_place``): only this PC or this network. BLOCKING. Never
    raises (nothing shared)."""
    try:
        from ..daemon.routes.connections import selectable_models
        from ..providers.egress import PLACE_NETWORK, PLACE_THIS_PC, model_place

        fleet = _fleet(d)
        pm = d.platform.providers
        cfg = d.platform.config
        nodes = {n.id: n for n in fleet.routable_nodes() if shareable(n)}
        if not nodes:
            return []
        out: dict[str, dict[str, Any]] = {}
        for row in selectable_models(d):
            prov = str(row.get("provider") or "")
            if not prov.startswith("fleet-"):
                continue
            node = nodes.get(prov[len("fleet-"):])
            model = str(row.get("model") or "").strip()
            if node is None or not model or row.get("available") is False:
                continue
            if row.get("on_this_network") is not True:
                continue
            place = model_place(prov, pm, cfg, model)
            if place not in (PLACE_THIS_PC, PLACE_NETWORK):
                continue
            entry = out.setdefault(node.id, {"id": node.id, "label": _clean(node.label or node.id), "models": []})
            if any(m["model"] == model for m in entry["models"]) or len(entry["models"]) >= MAX_MODELS:
                continue
            entry["models"].append({
                "model": model,
                "place": place,
                "tool_use": row.get("tool_use") if isinstance(row.get("tool_use"), bool) else None,
                "vision": row.get("vision") if isinstance(row.get("vision"), bool) else None,
            })
        return [e for e in out.values() if e["models"]][:MAX_SERVERS]
    except Exception:  # noqa: BLE001 — shares nothing rather than something wrong
        log.warning("paired computers: what this computer shares could not be read", exc_info=True)
        return []


class _Verdict:
    __slots__ = ("node", "place", "status", "words", "label")

    def __init__(self, node: Any = None, place: str = "", status: int = 0, words: str = "", label: str = "") -> None:
        self.node = node
        self.place = place
        self.status = status
        self.words = words
        self.label = label


def judge(d: Any, server_id: str, model: str, computer: str) -> _Verdict:
    """May ``model`` on this computer's server ``server_id`` be used for a
    paired computer, NOW? Judged again at every call (the list it read may be
    old). BLOCKING. Never raises."""
    from ..providers.egress import PLACE_NETWORK, PLACE_THIS_PC, model_place, stays_on_this_network

    try:
        fleet = _fleet(d)
        node = fleet.get(server_id)
        if node is None or not shareable(node):
            return _Verdict(status=404, words=f"{computer} shares no model server by that name.")
        label = _clean(node.label or node.id)
        prov = f"fleet-{node.id}"
        pm = d.platform.providers
        cfg = d.platform.config
        if not stays_on_this_network(prov, pm, cfg, model):
            return _Verdict(status=403, words=cloud_words(computer, model), label=label)
        try:
            up = bool(pm.available(prov))
        except Exception:  # noqa: BLE001
            up = False
        if not up:
            return _Verdict(status=503, words=server_not_answering_words(computer, label), label=label)
        shared = next((s for s in offered(d) if s["id"] == node.id), None)
        names = {m["model"] for m in (shared or {}).get("models", [])}
        if model not in names:
            return _Verdict(status=404, words=not_shared_words(computer, model), label=label)
        place = model_place(prov, pm, cfg, model)
        if place not in (PLACE_THIS_PC, PLACE_NETWORK):
            return _Verdict(status=403, words=cloud_words(computer, model), label=label)
        return _Verdict(node=node, place=place, label=label)
    except Exception:  # noqa: BLE001 — refused, never let through on a fault
        log.warning("paired computers: a shared model could not be judged", exc_info=True)
        return _Verdict(status=503, words=f"{computer} could not check that model just now. Try again.")


class BodyRefused(Exception):
    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


#: URL-bearing keys that must carry only inline ``data:`` URIs in relayed
#: multimodal parts (C10-B13).
_RELAY_URL_KEYS = frozenset({
    "url",
    "uri",
    "file_url",
    "image_url",
    "video_url",
    "audio_url",
    "input_image",
    "source",
    "href",
    "path",
    "file",
})
#: Inline media payload keys (Ollama ``images``, multimodal ``image``/``audio``/
#: ``video``/``attachments``/``data``) that must carry ONLY inline ``data:`` URIs
#: or strict raw base64 payloads, never local/UNC filesystem paths or URLs (C19-C12).
_RELAY_INLINE_MEDIA_KEYS = frozenset({
    "images",
    "image",
    "audio",
    "video",
    "attachments",
    "data",
})
_RELAY_INLINE_MEDIA_META_KEYS = frozenset({
    "type",
    "format",
    "mime_type",
    "media_type",
    "detail",
    "name",
    "filename",
})
_RELAY_ANY_SCHEME_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9+.\-]*):", re.IGNORECASE)
_RELAY_LOCAL_OR_UNC_PATH_RE = re.compile(r"^\s*(?:[\\/]|[A-Za-z]:[\\/])")
_RELAY_CTL_RE = re.compile(r"[\x00-\x1f\x7f]")
_RELAY_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_RELAY_MAX_PART_DEPTH = 16
_RELAY_REMOTE_REF_MSG = (
    "A picture or file must be sent inside the message, never as a web address."
)


def _is_strict_base64_media(value: str) -> bool:
    """True only for raw base64 payloads (such as Ollama ``images: [...]``),
    never local/UNC paths, relative filenames, or URI schemes (C19-C12)."""
    if _RELAY_CTL_RE.search(value):
        return False
    s = value.strip()
    if len(s) < 8 or len(s) % 4 != 0:
        return False
    if not _RELAY_BASE64_RE.fullmatch(s):
        return False
    # Leading `/` is only permitted for genuine JPEG base64 (`/9j/...`), never
    # POSIX paths such as `/etc/passwd` or `//host/share`.
    if s.startswith("/") and not s.startswith("/9j/"):
        return False
    try:
        base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def _is_safe_inline_media_str(value: str) -> bool:
    if _RELAY_CTL_RE.search(value):
        return False
    s = value.strip()
    if not s:
        return True
    if s.lower().startswith("data:"):
        return True
    return _is_strict_base64_media(s)


def _is_forbidden_ref_str(value: str) -> bool:
    """True when *value* carries ASCII control characters or looks like any
    non-``data:`` URI scheme, UNC/NT share, Windows drive path, or root path
    (except valid JPEG base64)."""
    if _RELAY_CTL_RE.search(value):
        return True
    s = value.lstrip()
    if not s:
        return False
    m = _RELAY_ANY_SCHEME_RE.match(s)
    if m and m.group(1).lower() != "data":
        return True
    if _RELAY_LOCAL_OR_UNC_PATH_RE.match(s):
        if s.startswith("/9j/") and _is_strict_base64_media(s):
            return False
        return True
    return False


def _check_inline_media_value(obj: Any, *, depth: int = 0) -> None:
    """Strictly validate strings inside inline-media fields (``images``,
    ``image``, ``audio``, ``video``, ``attachments``, ``data``) (C19-C12)."""
    if depth > _RELAY_MAX_PART_DEPTH:
        raise BodyRefused(_RELAY_REMOTE_REF_MSG)
    if isinstance(obj, str):
        if not _is_safe_inline_media_str(obj):
            raise BodyRefused(_RELAY_REMOTE_REF_MSG)
    elif isinstance(obj, list):
        for item in obj:
            _check_inline_media_value(item, depth=depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if key_low in _RELAY_URL_KEYS:
                _check_url_key_value(v, depth=depth + 1)
                continue
            if key_low in _RELAY_INLINE_MEDIA_META_KEYS and isinstance(v, str):
                if _is_forbidden_ref_str(v):
                    raise BodyRefused(_RELAY_REMOTE_REF_MSG)
                if key_low in ("filename", "name") and ("/" in v or "\\" in v or ".." in v):
                    raise BodyRefused(_RELAY_REMOTE_REF_MSG)
                continue
            _check_inline_media_value(v, depth=depth + 1)


def _check_url_key_value(obj: Any, *, depth: int = 0) -> None:
    """Validate scalar or nested values under a ``_RELAY_URL_KEYS`` field so
    only inline ``data:`` URIs are accepted for string URLs (C10-B13, C19-C12)."""
    if depth > _RELAY_MAX_PART_DEPTH:
        raise BodyRefused(_RELAY_REMOTE_REF_MSG)
    if isinstance(obj, str):
        if _RELAY_CTL_RE.search(obj):
            raise BodyRefused(_RELAY_REMOTE_REF_MSG)
        stripped = obj.lstrip()
        if stripped and not stripped.lower().startswith("data:"):
            raise BodyRefused(_RELAY_REMOTE_REF_MSG)
    elif isinstance(obj, list):
        for item in obj:
            _check_url_key_value(item, depth=depth + 1)
    else:
        _check_part_for_remote_refs(obj, is_text_part=False, depth=depth + 1)


def _check_part_for_remote_refs(obj: Any, *, is_text_part: bool, depth: int = 0) -> None:
    """Recursively reject remote URL/file references inside multimodal parts
    (allowing only inline ``data:`` URIs, strict raw base64 media, and plain
    prose inside a top-level ``{"type": "text", "text": "..."}`` field;
    C10-B13, C19-C12)."""
    if depth > _RELAY_MAX_PART_DEPTH:
        raise BodyRefused(_RELAY_REMOTE_REF_MSG)
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if depth == 0 and is_text_part and key_low == "text" and isinstance(v, str):
                continue
            if key_low in _RELAY_URL_KEYS:
                _check_url_key_value(v, depth=depth + 1)
                continue
            if key_low in _RELAY_INLINE_MEDIA_KEYS:
                _check_inline_media_value(v, depth=depth + 1)
                continue
            _check_part_for_remote_refs(v, is_text_part=False, depth=depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _check_part_for_remote_refs(item, is_text_part=False, depth=depth + 1)
    elif isinstance(obj, str):
        if _is_forbidden_ref_str(obj):
            raise BodyRefused(_RELAY_REMOTE_REF_MSG)


_RELAY_SAFE_MSG_KEYS = frozenset({
    "role",
    "content",
    "name",
    "tool_call_id",
    "tool_calls",
    "reasoning",
    "reasoning_content",
    "refusal",
})


def clean_body(body: dict[str, Any]) -> dict[str, Any]:
    """The request rebuilt from :data:`BODY_KEYS` only. A picture must be in
    the request itself (``data:``), never an address the desk's server would
    go and fetch. Raises :class:`BodyRefused` in words."""
    out = {k: v for k, v in body.items() if k in BODY_KEYS}
    messages = out.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BodyRefused("The request has no messages.")
    for msg in messages:
        if not isinstance(msg, dict):
            raise BodyRefused("The request's messages are not in the expected shape.")
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    part_type = str(part.get("type") or "").strip().lower()
                    _check_part_for_remote_refs(
                        part, is_text_part=(part_type == "text"), depth=0
                    )
                else:
                    _check_part_for_remote_refs(part, is_text_part=False, depth=0)
        elif isinstance(content, dict):
            part_type = str(content.get("type") or "").strip().lower()
            _check_part_for_remote_refs(
                content, is_text_part=(part_type == "text"), depth=0
            )
        elif content is not None and not isinstance(content, str):
            _check_part_for_remote_refs(content, is_text_part=False, depth=0)
        # Inspect any extra message keys (e.g. images, image_url, attachments)
        # outside safe prose/control fields (C10-B13, C19-C12).
        for mk, mv in msg.items():
            mk_low = str(mk).strip().lower()
            if mk_low in _RELAY_SAFE_MSG_KEYS:
                continue
            if mk_low in _RELAY_URL_KEYS:
                _check_url_key_value(mv, depth=0)
                continue
            if mk_low in _RELAY_INLINE_MEDIA_KEYS:
                _check_inline_media_value(mv, depth=0)
                continue
            _check_part_for_remote_refs(mv, is_text_part=False, depth=0)
    return out


# --------------------------------------------------------------------------- #
# THE DESK: the relay
# --------------------------------------------------------------------------- #

#: Tests replace this with ``lambda **kw: httpx.AsyncClient(transport=..., **kw)``.
CLIENT: "Callable[..., Any] | None" = None


def _client() -> Any:
    import httpx

    timeout = httpx.Timeout(READ_S, connect=CONNECT_S, write=60.0, pool=CONNECT_S)
    if CLIENT is not None:
        return CLIENT(timeout=timeout, follow_redirects=False)
    from ..core import http as _http

    return _http.async_client(
        timeout=timeout, follow_redirects=False, trust_env=False
    )


#: peer id -> how many times "Use my models" went off for it (a running relay
#: compares the number it started with and stops when it moved).
_OFF_GEN: dict[str, int] = {}
_OFF_LOCK = threading.Lock()
#: peer id -> the relays watching for its switch to go off: (their loop,
#: their event), registered under :data:`_OFF_LOCK` with the number read, so
#: a switch turned off between the read and the wait is never missed.
_OFF_WATCH: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}


def cut_off(peer_id: str) -> None:
    """"Use my models" went off for ``peer_id`` (or the pairing ended): its
    relayed answers stop. A request still waiting for a slot hears it at
    once; an answer not streamed is stopped at once (its request to the
    server is closed); a streamed answer stops at its next chunk."""
    if not peer_id:
        return
    with _OFF_LOCK:
        _OFF_GEN[peer_id] = _OFF_GEN.get(peer_id, 0) + 1
        watching = list(_OFF_WATCH.get(peer_id, ()))
    for loop, event in watching:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # that loop is closed: nothing watches there any more
            pass
    from ..providers import own_work

    own_work.wake_all()  # a request still waiting hears it now


def _gen(peer_id: str) -> int:
    with _OFF_LOCK:
        return _OFF_GEN.get(peer_id, 0)


async def _switched_off(peer_id: str, gen: int) -> None:
    """Returns once "Use my models" went off for ``peer_id`` since ``gen``
    (at once when it already has). Event-driven, never a poll."""
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    entry = (loop, event)
    with _OFF_LOCK:
        if _OFF_GEN.get(peer_id, 0) != gen:
            return
        _OFF_WATCH.setdefault(peer_id, []).append(entry)
    try:
        await event.wait()
    finally:
        with _OFF_LOCK:
            left = [e for e in _OFF_WATCH.get(peer_id, ()) if e is not entry]
            if left:
                _OFF_WATCH[peer_id] = left
            else:
                _OFF_WATCH.pop(peer_id, None)


class _SwitchedOff(Exception):
    """"Use my models" went off while an answer was on its way."""


async def _unless_switched_off(coro: Any, peer_id: str, gen: int) -> Any:
    """``coro``'s result, unless "Use my models" goes off for ``peer_id``
    first: then ``coro`` is cancelled (its request to the server is closed by
    the lease) and :class:`_SwitchedOff` is raised."""
    work = asyncio.ensure_future(coro)
    off = asyncio.ensure_future(_switched_off(peer_id, gen))
    try:
        await asyncio.wait({work, off}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:  # the caller went away: nothing is left running
        work.cancel()
        off.cancel()
        raise
    if work.done():
        off.cancel()
        return work.result()
    work.cancel()
    await asyncio.wait({work})
    raise _SwitchedOff()


def _this_name(d: Any) -> str:
    from .store import store_for

    try:
        return store_for(d.platform).this_name()
    except Exception:  # noqa: BLE001
        return "This computer"


def _fresh_peer(d: Any, peer: Any) -> Any:
    """The pairing ``peer`` as the store holds it NOW, or None when it is
    gone (or is another pairing by the same name). BLOCKING; never raises
    (a store that cannot be read lets nobody in, as the door does)."""
    from .store import store_for

    try:
        now = store_for(d.platform).get(peer.name)
    except Exception:  # noqa: BLE001
        log.warning("paired computers: a pairing could not be read again", exc_info=True)
        return None
    return now if now is not None and str(now.id) == str(peer.id) else None


async def _publish(d: Any, payload: dict[str, Any]) -> None:
    from ..core.events import EventType

    try:
        await d.platform.event_bus.publish(EventType.PEER_MODEL_CALL, payload)
    except Exception:  # noqa: BLE001 — the call stands either way
        log.warning("could not publish %s", EventType.PEER_MODEL_CALL, exc_info=True)


def _write_usage(engine: Any, row: dict[str, Any]) -> None:
    """The desk's one usage row for one relayed call. BLOCKING; never raises."""
    try:
        from ..core.db import session_scope
        from ..core.ids import new_id, utcnow
        from ..core.models import AgentRun, AgentState, AgentType

        with session_scope(engine) as db:
            db.add(AgentRun(
                id=new_id("run"), session_id=USAGE_SESSION, agent_type=AgentType.BUILDER,
                provider=row["provider"], model=row["model"],
                state=AgentState.COMPLETED if row["ok"] else AgentState.FAILED,
                steps=1, input_tokens=int(row["input"]), output_tokens=int(row["output"]),
                cost_usd=0.0, result=row["result"], created_at=row["started"], finished_at=utcnow(),
            ))
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("paired computers: a relayed model call could not be counted", exc_info=True)


class _Usage:
    """The token counts an answer reports (the stream's ``usage`` chunk)."""

    def __init__(self) -> None:
        self.input = 0
        self.output = 0
        self._line = b""

    def take(self, data: Any) -> None:
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict):
            for attr, key in (("input", "prompt_tokens"), ("output", "completion_tokens")):
                try:
                    setattr(self, attr, max(0, int(usage.get(key) or 0)))
                except (TypeError, ValueError):
                    pass

    def feed(self, chunk: bytes) -> None:
        self._line += chunk
        if len(self._line) > 1024 * 1024:  # a line this long is no usage line
            self._line = self._line[-4096:]
        *lines, self._line = self._line.split(b"\n")
        for line in lines:
            s = line.strip()
            if s.startswith(b"data:") and b"usage" in s:
                try:
                    self.take(json.loads(s[5:].strip() or b"null"))
                except ValueError:
                    pass


def _sse(data: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(data, separators=(",", ":")).encode() + b"\n\n"


def _error_chunk(words: str, status: int) -> bytes:
    """An ``error`` this relay writes into a stream, with its mark (one the
    model server sent itself carries none)."""
    return _sse({"error": {"message": words, "code": int(status), RELAY_KEY: True}})


async def _read_body(request: Any) -> dict[str, Any]:
    from fastapi import HTTPException

    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="That request is too large to take.")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="That request is too large to take.")
    try:
        # Up to 16 MB (a chat with pictures): read off the event loop.
        body = await asyncio.to_thread(json.loads, bytes(raw) or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    return body


async def _upstream_error(resp: Any, masker: _Masker) -> str:
    """The server's own words for a refusal, read no further than the cap,
    the key taken out."""
    from ..core import http as _http

    raw = b""
    try:
        raw, _, _ = await _http.aread_bounded_bytes(
            resp, ERROR_BODY_MAX, truncate=True, allow_non_streaming=True
        )
    except Exception:  # noqa: BLE001 — what was read is what is said
        pass
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    # Every key taken out of what is said, short ones too (review round 3);
    # the words are read first, so a short key never spoils the reading.
    if isinstance(parsed, dict):
        err = parsed.get("error")
        said = err.get("message") if isinstance(err, dict) else (err or parsed.get("detail"))
        if isinstance(said, str) and said.strip():
            return masker.words(" ".join(said.split()))[:500]
    return masker.words(" ".join(text.split()))[:500]


async def list_route(d: Any, request: Any) -> dict[str, Any]:
    """``GET /peer/v1/models``: what this computer shares with the caller."""
    from .door import peer_for

    # ``calls``: asked before a call as often as the laptop's chats run
    # (review round 2), so never from the budget that stops token guessing.
    await peer_for(d.platform, request, A.USE_MODELS, calls=True)
    servers = await asyncio.to_thread(offered, d)
    return {"protocol": PROTOCOL, "servers": servers}


#: Clean-up tasks started from a relay (kept until they end; tests drain them).
_BG: "set[asyncio.Task]" = set()
#: A streamed answer whose body never started (the other computer went away
#: before the first byte) gives its slot back after this long.
START_GRACE_S = 30.0


def _spawn(coro: Any) -> None:
    """Run ``coro`` as its own task: a clean-up started inside a cancelled
    request (the other computer went away) still runs to its end."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _BG.add(task)
    task.add_done_callback(_BG.discard)


async def drain_background(timeout: float = 10.0) -> None:
    """Wait for the relays' clean-up (their usage rows and events). Tests."""
    going = [t for t in list(_BG) if not t.done()]
    if going:
        await asyncio.wait(going, timeout=timeout)
    await asyncio.sleep(0)


class _Lease:
    """One relayed call's hold on its slot and its open connection to the
    server, given back exactly once (:meth:`end`), from wherever the call
    ends: its answer's end, a refusal, the other computer going away, or
    (for an answer that never started) a timer."""

    def __init__(self, url: str, peer_id: str, finish: Callable[[], Any]) -> None:
        from ..providers import own_work

        self._own_work = own_work
        self.url = url
        self.peer_id = peer_id
        self.finish = finish
        self.held = False
        self.done = False
        self.started = False
        #: The request reached the server (its answer opened): only then is
        #: the call counted as one that ran (review round 2).
        self.sent = False
        self.client: Any = None
        self.resp: Any = None

    def take(self) -> bool:
        if not self.held and self._own_work.try_take(self.url, self.peer_id):
            self.held = True
        return self.held

    def opened(self, client: Any, resp: Any) -> None:
        self.client, self.resp = client, resp
        self.sent = True

    def end(self) -> None:
        """Give everything back. Never awaits (safe in a cancelled task);
        idempotent."""
        if self.done:
            return
        self.done = True
        if self.held:
            self.held = False
            self._own_work.give_back(self.url, self.peer_id)
        if self.client is not None:
            _spawn(_close(self.client, self.resp))
            self.client = self.resp = None
        _spawn(self.finish())

    def guard_start(self) -> None:
        """An answer body that never starts still ends this lease."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_later(START_GRACE_S, lambda: None if self.started else self.end())


async def relay(d: Any, request: Any, server_id: str) -> Any:
    """``POST /peer/v1/models/<server>/v1/chat/completions`` (see the module
    doc). Refusals are words (and a ``peer.model_call`` event); nothing is
    sent to a server for a refused call."""
    from fastapi import HTTPException
    from fastapi.responses import Response, StreamingResponse

    from ..core.ids import utcnow
    from ..providers import own_work
    from ..providers.manager import _normalize_ollama_url
    from .door import peer_for, refuse_unless

    peer = await peer_for(d.platform, request, calls=True)
    peer_id = str(peer.id)
    # The number is read BEFORE the switch is read again (fresh, off the
    # loop): a switch turned off at any moment from here on is seen, either
    # by that read or by the number moving.
    started_gen = _gen(peer_id)
    computer = await asyncio.to_thread(_this_name, d)
    caller = str(getattr(peer, "name", "") or "a paired computer")
    try:
        fresh = await asyncio.to_thread(_fresh_peer, d, peer)
        if fresh is None:
            from .door import UNKNOWN_TOKEN

            raise HTTPException(status_code=401, detail=UNKNOWN_TOKEN)
        await refuse_unless(d.platform, fresh, A.USE_MODELS)
    except HTTPException as exc:
        # Turned away and RECORDED: the desk's own record says a paired
        # computer asked while its switch was off.
        await _publish(d, {"name": caller, "server": server_id, "model": "", "ok": False,
                           "refused": True, "said": str(exc.detail)})
        raise
    body = await _read_body(request)
    model = body.get("model")
    if not isinstance(model, str) or not model.strip() or len(model) > 300:
        raise HTTPException(status_code=400, detail="Say which model.")
    model = model.strip()
    verdict = await asyncio.to_thread(judge, d, server_id, model, computer)
    if verdict.node is None:
        await _publish(d, {"name": caller, "server": verdict.label or server_id, "model": _clean(model, 80),
                           "ok": False, "refused": True, "said": verdict.words})
        raise HTTPException(status_code=verdict.status or 403, detail=verdict.words)
    try:
        clean = clean_body(body)
    except BodyRefused as exc:
        raise HTTPException(status_code=400, detail=exc.words) from None
    clean["model"] = model
    node = verdict.node
    fleet = _fleet(d)
    url = _normalize_ollama_url(node.base_url) or ""
    headers = dict(await asyncio.to_thread(fleet.headers_for, node) or {})
    secret = await asyncio.to_thread(fleet.key_for, node)
    masker = _Masker([secret] if secret else [])
    headers["Content-Type"] = "application/json"
    streamed = clean.get("stream") is True
    if streamed:
        headers["Accept"] = "text/event-stream"
    # Written once, off the event loop (up to 16 MB with pictures).
    content = await asyncio.to_thread(lambda: json.dumps(clean).encode("utf-8"))
    loop = asyncio.get_running_loop()
    started_at = utcnow()
    t0 = loop.time()
    usage = _Usage()
    state: dict[str, Any] = {"ok": False, "waited": 0.0, "said": ""}

    async def _finish() -> None:
        # Review round 2: a usage row says a model call RAN, so it is
        # written only when the request reached the server (its answer
        # opened). A refusal before that (a wait that ran out, the switch
        # going off, an answer that never started, a server that did not
        # answer) is recorded by its event alone, in its own words, with no
        # "ran on".
        sent = lease.sent
        if sent:
            row = {
                "provider": f"fleet-{node.id}", "model": model, "ok": state["ok"],
                "input": usage.input, "output": usage.output,
                "result": result_words(caller, verdict.place), "started": started_at,
            }
            try:
                await asyncio.wait_for(asyncio.to_thread(_write_usage, d.platform.engine, row), timeout=10.0)
            except Exception:  # noqa: BLE001 — said in the log, never a failure here
                log.warning("paired computers: counting a relayed call took too long", exc_info=True)
        payload: dict[str, Any] = {
            "name": caller, "server": verdict.label, "model": _clean(model, 80), "ok": state["ok"],
            "waited_s": round(state["waited"], 1),
        }
        if sent:
            payload["place"] = verdict.place
        if state["said"]:
            payload["said"] = masker.words(state["said"])[:300]
        await _publish(d, payload)

    lease = _Lease(url, peer_id, _finish)
    lease.take()

    if not streamed:
        # Not streamed (this computer's own adapter always streams through
        # here; another client may not): it cannot say it waits, so it waits
        # less. "Use my models" going off (or Remove) is heard while it
        # waits, and stops an answer already under way at once.
        try:
            deadline = t0 + PLAIN_WAIT_MAX_S
            while not lease.take():
                left = deadline - loop.time()
                if left <= 0:
                    state["said"] = busy_words(computer, PLAIN_WAIT_MAX_S)
                    raise HTTPException(status_code=503, detail=state["said"])
                await own_work.wait_change(min(left, WAIT_TICK_S))
                if _gen(peer_id) != started_gen:
                    break
            if _gen(peer_id) != started_gen:
                state["said"] = switched_off_words(computer)
                raise HTTPException(status_code=403, detail=state["said"])
            state["waited"] = loop.time() - t0
            try:
                return await _unless_switched_off(
                    _relay_plain(lease, url, headers, content, masker, usage, state, computer, verdict.label),
                    peer_id, started_gen,
                )
            except _SwitchedOff:
                state["ok"] = False
                state["said"] = switched_off_words(computer)
                raise HTTPException(status_code=403, detail=state["said"]) from None
        finally:
            lease.end()

    if lease.held:
        # Free at once: the server's own status and refusal reach the laptop
        # as they are (the laptop's adapter retries a 400 it can fix).
        try:
            opened = await _open_stream(url, headers, content)
            if isinstance(opened, Exception):
                state["said"] = server_not_answering_words(computer, verdict.label)
                raise HTTPException(status_code=502, detail=state["said"])
            client, resp = opened
            lease.opened(client, resp)
            if resp.status_code >= 400:
                said = await _upstream_error(resp, masker)
                status, words = _refusal_of(resp.status_code, said, computer, verdict.label)
                state["said"] = words
                lease.end()
                return Response(
                    content=json.dumps({"error": {"message": words, "code": status}}),
                    status_code=status, media_type="application/json",
                )
        except BaseException:
            lease.end()
            raise

        async def _held() -> AsyncIterator[bytes]:
            lease.started = True
            try:
                async for piece in _pump(resp, masker, usage, state, computer, peer_id=peer_id, gen=started_gen):
                    yield piece
            finally:
                lease.end()

        lease.guard_start()
        return StreamingResponse(_held(), status_code=200, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    async def _waits() -> AsyncIterator[bytes]:
        lease.started = True
        try:
            yield _sse({WAIT_KEY: {"state": WAITING, "wait_max_s": STREAM_WAIT_MAX_S}})
            deadline = t0 + STREAM_WAIT_MAX_S
            while not lease.take():
                left = deadline - loop.time()
                if left <= 0:
                    state["said"] = busy_words(computer, STREAM_WAIT_MAX_S)
                    yield _error_chunk(state["said"], 503)
                    return
                await own_work.wait_change(min(left, WAIT_TICK_S))
                if _gen(peer_id) != started_gen:
                    state["said"] = switched_off_words(computer)
                    yield _error_chunk(state["said"], 403)
                    return
                yield b": waiting\n\n"
            state["waited"] = loop.time() - t0
            if _gen(peer_id) != started_gen:
                state["said"] = switched_off_words(computer)
                yield _error_chunk(state["said"], 403)
                return
            yield _sse({WAIT_KEY: {"state": TRYING}})
            async for piece in _relay_stream(lease, url, headers, content, masker, usage, state, computer,
                                             verdict.label, peer_id=peer_id, gen=started_gen):
                yield piece
        finally:
            lease.end()

    lease.guard_start()
    return StreamingResponse(_waits(), status_code=200, media_type="text/event-stream",
                             headers={"Cache-Control": "no-store"})


def _refusal_of(status: int, said: str, computer: str, label: str) -> tuple[int, str]:
    """What the laptop is told for the server's own refusal. The server
    refusing the DESK's key is said as that (502): a 401/403 here would read
    on the laptop as its pairing being gone."""
    if status in (401, 403):
        return 502, server_refused_key_words(computer, label)
    # Review round 4: this relay's sentence first (the other computer's
    # headline), the server's own words only after the lead (its detail and
    # hover), never as the sentence itself.
    words = server_error_words(computer, label)
    return status, (words + SAID_LEAD + said) if said else words


async def _close(client: Any, resp: Any) -> None:
    try:
        if resp is not None:
            await resp.aclose()
    except Exception:  # noqa: BLE001
        pass
    try:
        await client.aclose()
    except Exception:  # noqa: BLE001
        pass


async def _open_stream(url: str, headers: dict[str, str], content: bytes) -> Any:
    """``(client, response)`` with the server's answer open, or the
    exception that kept it from answering. ``content`` is the request's JSON,
    already written (off the loop)."""
    client = _client()
    try:
        req = client.build_request("POST", url, content=content, headers=headers)
        resp = await asyncio.wait_for(client.send(req, stream=True), timeout=READ_S + CONNECT_S)
        return client, resp
    except Exception as exc:  # noqa: BLE001 — said in words by the caller
        _spawn(_close(client, None))
        return exc
    except BaseException:  # cancelled (the switch went off, the caller left)
        _spawn(_close(client, None))
        raise


async def _pump(resp: Any, masker: _Masker, usage: _Usage, state: dict[str, Any],
                computer: str, *, peer_id: str, gen: int) -> AsyncIterator[bytes]:
    """The server's streamed answer, the key taken out, under the total time
    limit. A break is ended with an ``error`` chunk (never a quiet end the
    laptop could read as a finished answer). The caller's lease closes it."""
    deadline = asyncio.get_running_loop().time() + TOTAL_S
    finished = False
    try:
        it = resp.aiter_bytes()
        while True:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                state["said"] = f"{computer}'s model server took longer than an hour, so the answer was stopped."
                yield masker.flush() + b"\n\n" + _error_chunk(state["said"], 504)
                return
            try:
                chunk = await asyncio.wait_for(it.__anext__(), timeout=left)
            except StopAsyncIteration:
                finished = True
                break
            except asyncio.TimeoutError:
                continue
            if _gen(peer_id) != gen:
                state["said"] = switched_off_words(computer)
                yield masker.flush() + b"\n\n" + _error_chunk(state["said"], 403)
                return
            usage.feed(chunk)
            out = masker.feed(chunk)
            if out:
                yield out
        tail = masker.flush()
        if tail:
            yield tail
        state["ok"] = True
    except Exception:  # noqa: BLE001 — the server went away mid-answer
        if not finished:
            state["said"] = cut_words(computer)
            yield masker.flush() + b"\n\n" + _error_chunk(state["said"], 502)


async def _relay_stream(lease: _Lease, url: str, headers: dict[str, str], content: bytes,
                        masker: _Masker, usage: _Usage, state: dict[str, Any], computer: str, label: str, *,
                        peer_id: str, gen: int) -> AsyncIterator[bytes]:
    """After a wait: open the server's answer and pump it; a refusal is an
    ``error`` chunk now (the answer already started)."""
    opened = await _open_stream(url, headers, content)
    if isinstance(opened, Exception):
        state["said"] = server_not_answering_words(computer, label)
        yield _error_chunk(state["said"], 502)
        return
    client, resp = opened
    lease.opened(client, resp)
    if resp.status_code >= 400:
        said = await _upstream_error(resp, masker)
        status, words = _refusal_of(resp.status_code, said, computer, label)
        state["said"] = words
        yield _error_chunk(words, status)
        return
    async for piece in _pump(resp, masker, usage, state, computer, peer_id=peer_id, gen=gen):
        yield piece


def _plain_answer(raw: bytes, masker: _Masker, usage: _Usage) -> str:
    """A whole answer's token counts read and the key taken out. Up to 32 MB:
    BLOCKING (run off the loop)."""
    try:
        usage.take(json.loads(raw or b"null"))
    except ValueError:
        pass
    return masker.text(raw.decode("utf-8", "replace"))


async def _relay_plain(lease: _Lease, url: str, headers: dict[str, str], content: bytes,
                       masker: _Masker, usage: _Usage, state: dict[str, Any], computer: str, label: str) -> Any:
    """A request that is not streamed: the whole answer, the key taken out."""
    from fastapi import HTTPException
    from fastapi.responses import Response

    opened = await _open_stream(url, headers, content)
    if isinstance(opened, Exception):
        state["said"] = server_not_answering_words(computer, label)
        raise HTTPException(status_code=502, detail=state["said"])
    client, resp = opened
    lease.opened(client, resp)
    if resp.status_code >= 400:
        said = await _upstream_error(resp, masker)
        status, words = _refusal_of(resp.status_code, said, computer, label)
        state["said"] = words
        return Response(content=json.dumps({"error": {"message": words, "code": status}}),
                        status_code=status, media_type="application/json")
    raw = bytearray()
    try:
        async with asyncio.timeout(TOTAL_S):
            async for chunk in resp.aiter_bytes():
                raw += chunk
                if len(raw) > ANSWER_MAX_BYTES:
                    state["said"] = f"{computer}'s model server sent an answer too large to pass on."
                    raise HTTPException(status_code=502, detail=state["said"])
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — cut, or past the total time
        state["said"] = cut_words(computer)
        raise HTTPException(status_code=502, detail=state["said"]) from None
    answer = await asyncio.to_thread(_plain_answer, bytes(raw), masker, usage)
    state["ok"] = True
    return Response(content=answer, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type") or "application/json")


def refusal_response(exc: Any) -> Any:
    """A refusal of the two model routes, in words both readers take: the
    OpenAI error shape (``{"error": {"message"}}``, what the other
    computer's adapter reads, so ITS chat says this computer's sentence, never
    a status code and a dict) and FastAPI's ``detail`` beside it (review
    round 3)."""
    from fastapi.responses import JSONResponse

    words = str(getattr(exc, "detail", "") or "That request was refused.")
    status = int(getattr(exc, "status_code", 0) or 400)
    return JSONResponse(
        {"detail": words, "error": {"message": words, "code": status}},
        status_code=status, headers=getattr(exc, "headers", None),
    )


def register(app: Any, d: Any) -> None:
    """Install the two peer-door routes of "Use my models"."""
    from fastapi import HTTPException

    from ..daemon.auth import PEER_MODELS_PATH

    @app.get(PEER_MODELS_PATH)
    async def peer_models_list(request: Request) -> Any:
        """The models this computer shares with the paired computer asking
        (its own token, "Use my models" on; next leaps 42-a)."""
        try:
            return await list_route(d, request)
        except HTTPException as exc:
            return refusal_response(exc)

    @app.post(PEER_MODELS_PATH + "/{server_id}/v1/chat/completions")
    async def peer_models_relay(server_id: str, request: Request) -> Any:
        """One chat request from a paired computer to a model server here
        (next leaps 42-a; see ``peers/model_relay``)."""
        try:
            return await relay(d, request, server_id)
        except HTTPException as exc:
            return refusal_response(exc)

    # Next leaps 43-c: "See and manage my models", behind the same door.
    from . import library_door as LD

    LD.register(app, d)

    # The other computer's adapter tells this one (the laptop side) when a
    # relayed call was turned away, so what that computer shares is asked
    # again and a stale row leaves the model menu (review round 3).
    fleet = _fleet(d)
    if fleet is not None:
        try:
            fleet.peer_refused = lambda _peer_id: sync_later(d)
        except Exception:  # noqa: BLE001 — a double without the hook
            pass


# --------------------------------------------------------------------------- #
# THE LAPTOP: the adapter for a server another computer shares
# --------------------------------------------------------------------------- #


def _wait_state(line: str) -> "str | None":
    """``waiting`` / ``trying`` for the relay's own lines, ``""`` for a line
    that carries nothing (blank, a comment), None for the answer's own."""
    s = (line or "").strip()
    if not s or s.startswith(":"):
        return ""
    if not s.startswith("data:"):
        return None
    payload = s[len("data:"):].strip()
    if WAIT_KEY not in payload:
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get(WAIT_KEY), dict):
        return None
    st = data[WAIT_KEY].get("state")
    return st if st in (WAITING, TRYING) else ""


def _server_error_line(line: str, computer: str) -> str:
    """An ``error`` the other computer's MODEL SERVER wrote into its answer
    (the relay passes an answer on as it comes, the key taken out), worded
    as the relay words an error it passes on: its sentence first, the
    server's own words after :data:`SAID_LEAD` (review round 4), so the chat's
    headline is never the server's text. The relay's own errors (its mark)
    and every other line are returned as they are."""
    s = (line or "").strip()
    if not s.startswith("data:") or '"error"' not in s:
        return line
    try:
        data = json.loads(s[len("data:"):].strip())
    except ValueError:
        return line
    if not isinstance(data, dict) or data.get("choices") or not data.get("error"):
        return line
    err = data["error"]
    if isinstance(err, dict) and err.get(RELAY_KEY) is True:
        return line
    said, code = err, 502
    if isinstance(err, dict):
        said = err.get("message") or err.get("type") or err
        try:
            code = int(str(err.get("code") or err.get("status") or "").strip())
        except (TypeError, ValueError):
            code = 0
        if not 400 <= code <= 599:
            code = 502
    said = _clean(said if isinstance(said, str) else json.dumps(said, default=str), 500)
    words = server_error_words(computer) + (SAID_LEAD + said if said else "")
    return "data: " + json.dumps({"error": {"message": words, "code": code, RELAY_KEY: True}})


class _Replay:
    """A response whose lines start with one already read."""

    def __init__(self, resp: Any, first: "str | None", rest: Any) -> None:
        self._resp = resp
        self._first = first
        self._rest = rest

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resp, name)

    async def aiter_lines(self) -> AsyncIterator[str]:
        if self._first is not None:
            yield self._first
        async for line in self._rest:
            yield line


class PeerRelayAdapter(FleetAdapter):
    """A model server another computer shares (``FleetNode(source="peer")``):
    the OpenAI shape through that computer's relay, with the pairing's own
    token. Its one difference: the relay's "waiting for a free slot" lines
    become the live line's wait (a ``patience`` frame, the shape the chat's
    live line already shows), never words of the answer.

    When the other computer turns a call away (401/403/404: the pairing is
    gone there, "Use my models" is off, or it no longer shares that model),
    ``on_refused`` (``FleetRegistry.note_peer_refused``) asks it again what
    it shares, so a row it took back leaves the model menu (review round 3)."""

    def __init__(self, *, on_refused: "Callable[[str], Any] | None" = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._on_refused = on_refused

    async def stream(self, **kw: Any) -> AsyncIterator[dict[str, Any]]:
        from ..providers.adapters.base import ProviderError

        try:
            async with contextlib.aclosing(super().stream(**kw)) as frames:
                async for frame in frames:
                    yield frame
        except ProviderError as exc:
            if getattr(exc, "status_code", None) in (401, 403, 404) and self._on_refused is not None:
                try:
                    self._on_refused(str(getattr(self.node, "peer_id", "") or ""))
                except Exception:  # noqa: BLE001 — the refusal still stands
                    log.debug("paired computers: a refusal could not ask again", exc_info=True)
            raise

    def _computer(self) -> str:
        label = str(getattr(self.node, "label", "") or "").strip()
        return label.split(" · ")[0] if label else "The other computer"

    def _own_work(self) -> Any:
        """A call to ANOTHER computer is not this computer's own work on its
        own model servers (D-42.1 counts only those)."""
        return contextlib.nullcontext()

    def liveness_url(self) -> str:
        """What the router's liveness probe asks before a call: the other
        computer's list of what it shares (a peer-door route, with the
        pairing's token), never a path its door would turn away."""
        from ..daemon.auth import PEER_MODELS_PATH

        base = str(getattr(self.node, "base_url", "") or "").rstrip("/")
        cut = base.rfind(PEER_MODELS_PATH)
        return base[:cut] + PEER_MODELS_PATH if cut > 0 else ""

    async def complete(
        self,
        *,
        system: str,
        messages: list[Any],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> Any:
        """Through the relay's STREAMED answer, folded into one. One path on
        the other computer for every call: its wait is said in lines that
        keep the connection open (so it may wait as long as a streamed reply,
        never a silent 40 seconds), and "Use my models" going off stops it
        at its next chunk. A caller with a live line hears the wait through
        :meth:`stream`; this caller gets the answer, or the refusal in words."""
        from ..providers.adapters.base import ProviderError

        final = None
        async with contextlib.aclosing(self.stream(
            system=system, messages=messages, tools=tools, response_format=response_format,
            tool_choice=tool_choice, extra_body=extra_body, reasoning=reasoning,
        )) as frames:
            async for frame in frames:
                if isinstance(frame, dict) and frame.get("type") == "final":
                    final = frame.get("response")
        if final is None:
            raise ProviderError(f"{self.provider}: {cut_words(self._computer())}", status_code=502)
        return final

    async def _consume_chat_stream(self, resp: Any) -> AsyncIterator[dict[str, Any]]:
        lines = resp.aiter_lines()
        first: "str | None" = None
        waited = False
        async for line in lines:
            st = _wait_state(line)
            if st is None:
                first = line
                break
            if st == WAITING and not waited:
                waited = True
                yield {
                    "type": "patience", "state": "waiting", "words": waiting_words(self._computer()),
                    "attempt": 1, "of": 1, "wait_s": STREAM_WAIT_MAX_S, "why": "busy",
                    "provider": self.provider,
                }
            elif st == TRYING and waited:
                yield {"type": "patience", "state": "trying", "attempt": 1, "of": 1}
        computer = self._computer()

        async def _rest() -> AsyncIterator[str]:
            async for line in lines:
                yield _server_error_line(line, computer)

        first = _server_error_line(first, computer) if first is not None else None
        async for frame in super()._consume_chat_stream(_Replay(resp, first, _rest())):
            yield frame


# --------------------------------------------------------------------------- #
# THE LAPTOP: what the other computers share
# --------------------------------------------------------------------------- #


def _servers_of(raw: Any) -> list[dict[str, Any]]:
    """The other computer's list, read as outside data: known shapes only,
    names cleaned and capped."""
    servers = raw.get("servers") if isinstance(raw, dict) else None
    out: list[dict[str, Any]] = []
    if not isinstance(servers, list):
        return out
    for s in servers[: MAX_SERVERS * 2]:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or "")
        if not SERVER_ID_RX.match(sid) or any(x["id"] == sid for x in out):
            continue
        models: list[dict[str, Any]] = []
        for m in (s.get("models") or [])[: MAX_MODELS * 2]:
            if not isinstance(m, dict):
                continue
            name = m.get("model")
            if not isinstance(name, str) or not name.strip() or len(name) > 200 or _CONTROL.search(name):
                continue
            if any(x["model"] == name for x in models):
                continue
            place = m.get("place") if m.get("place") in ("this_pc", "network") else "network"
            models.append({
                "model": name,
                "place": place,
                "tool_use": m.get("tool_use") if isinstance(m.get("tool_use"), bool) else None,
                "vision": m.get("vision") if isinstance(m.get("vision"), bool) else None,
            })
            if len(models) >= MAX_MODELS:
                break
        if models:
            out.append({"id": sid, "label": _clean(s.get("label") or sid, 60), "models": models})
        if len(out) >= MAX_SERVERS:
            break
    return out


def nodes_for(peer: Any, servers: list[dict[str, Any]]) -> tuple[list[FleetNode], dict[str, list[str]]]:
    """One ``FleetNode(source="peer")`` per shared server: the pairing's
    address and token, the server's models and what each can do (as the
    other computer knows it)."""
    nodes: list[FleetNode] = []
    models: dict[str, list[str]] = {}
    address = str(getattr(peer, "address", "") or "").rstrip("/")
    name = str(getattr(peer, "name", "") or "")
    for s in servers:
        names = [m["model"] for m in s["models"]]
        caps = {
            m["model"]: {k: m[k] for k in ("tool_use", "vision") if isinstance(m.get(k), bool)}
            for m in s["models"]
        }
        caps = {k: v for k, v in caps.items() if v}
        first = s["models"][0]
        label = name if len(servers) == 1 else f"{name} · {s['label']}"
        node = FleetNode(
            id=peer_node_id(str(peer.id), s["id"]),
            label=label,
            base_url=f"{address}/peer/v1/models/{s['id']}",
            kind="openai-compat",
            source="peer",
            peer_id=str(peer.id),
            api_key_name=str(getattr(peer, "out_secret", "") or ""),
            routable=True,
            enabled=True,
            default_model=names[0],
            tool_use=first.get("tool_use") if isinstance(first.get("tool_use"), bool) else None,
            vision=first.get("vision") if isinstance(first.get("vision"), bool) else None,
            protocol="openai",
            model_caps=caps,
        )
        nodes.append(node)
        models[node.id] = names
    return nodes, models


def _saved_path(d: Any) -> "Path | None":
    try:
        return Path(d.platform.config.home) / SAVED_FILE
    except Exception:  # noqa: BLE001
        return None


_SAVE_LOCK = threading.Lock()


def _save(d: Any, peer_id: str, servers: "list[dict[str, Any]] | None") -> None:
    """Keep (or, with None, forget) what ``peer_id`` last shared. Never a
    token. BLOCKING; never raises."""
    path = _saved_path(d)
    if path is None:
        return
    with _SAVE_LOCK:
        try:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            if servers is None:
                if peer_id not in data:
                    return
                data.pop(peer_id, None)
            else:
                data[peer_id] = {"servers": servers, "at": time.time()}
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 — the list in memory still answers
            log.debug("paired computers: the shared models could not be kept", exc_info=True)


#: 42-a review round 5: the names of the servers paired computers shared,
#: kept after they go and across a restart (never a token or an address),
#: so a chat or a default that still names one is refused by its computer's
#: name, never by its id (``FleetRegistry.peer_name``).
NAMES_FILE = "peer-model-names.json"


def _names_path(d: Any) -> "Path | None":
    try:
        return Path(d.platform.config.home) / NAMES_FILE
    except Exception:  # noqa: BLE001
        return None


def _read_names(path: "Path | None") -> dict[str, str]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): _clean(v, 120) for k, v in data.items() if isinstance(v, str) and v.strip()}


def _save_names(d: Any) -> None:
    """Keep the names the registry knows, when they changed. BLOCKING; never
    raises."""
    path = _names_path(d)
    if path is None:
        return
    with _SAVE_LOCK:
        try:
            names = _fleet(d).peer_names()
            if names == _read_names(path):
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(names, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 — the names in memory still answer
            log.debug("paired computers: the shared servers' names could not be kept", exc_info=True)


def _apply(d: Any, gone: list[str]) -> None:
    """The registry changed: the router serves what is shared now, and the
    model menu reads it again. BLOCKING; never raises."""
    fleet = _fleet(d)
    pm = d.platform.providers
    try:
        fleet.register_providers(pm)
    except Exception:  # noqa: BLE001
        log.debug("paired computers: shared servers could not be registered", exc_info=True)
    for nid in gone:
        try:
            pm.unregister(f"fleet-{nid}")
        except Exception:  # noqa: BLE001
            pass
    try:
        from ..daemon.routes.connections import invalidate_model_catalog

        invalidate_model_catalog()
    except Exception:  # noqa: BLE001
        pass


def forget(d: Any, peer_id: str) -> None:
    """The pairing ended, or its computer no longer shares: its servers go.
    BLOCKING; never raises."""
    try:
        fleet = _fleet(d)
        gone = fleet.set_peer_nodes(peer_id, [], {}, answered=None)
        _save(d, peer_id, None)
        _apply(d, gone)
    except Exception:  # noqa: BLE001
        log.debug("paired computers: shared servers could not be forgotten", exc_info=True)


def load_saved(d: Any) -> int:
    """At start: what each pairing last shared, listed at once (marked as not
    asked yet), for the pairings that still say they share. BLOCKING; never
    raises. Returns how many servers were listed."""
    from .store import store_for

    # 42-a review round 5: the names first, whatever each switch says now (a
    # default on a model the desk stopped sharing is refused by its name).
    try:
        _fleet(d).remember_peer_names(_read_names(_names_path(d)))
    except Exception:  # noqa: BLE001 — a name only
        log.debug("paired computers: the kept names could not be read", exc_info=True)
    path = _saved_path(d)
    if path is None:
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return 0
    if not isinstance(data, dict):
        return 0
    try:
        peers = {p.id: p for p in store_for(d.platform).list()}
    except Exception:  # noqa: BLE001
        return 0
    fleet = _fleet(d)
    count = 0
    for peer_id, kept in data.items():
        peer = peers.get(peer_id)
        if peer is None:
            continue
        they = A.they_allow_of(getattr(peer, "they_allow_json", None))
        if A.USE_MODELS not in they["allows"]:
            continue
        servers = _servers_of(kept if isinstance(kept, dict) else {})
        nodes, models = nodes_for(peer, servers)
        fleet.set_peer_nodes(peer.id, nodes, models, answered=None)
        count += len(nodes)
    if count:
        _apply(d, [])
    return count


async def _sync_one(d: Any, peer: Any) -> str:
    """Ask one paired computer what it shares. Returns what happened, in a
    word: ``off`` / ``shared`` / ``unreached`` / ``refused``."""
    from ..daemon.auth import PEER_MODELS_PATH
    from . import link as L
    from .store import store_for

    fleet = _fleet(d)
    # Asked WHATEVER its last word said (review): a tell the other computer
    # sent while this one slept, or never sent (an Undo there), must not
    # keep its models out of the menu until someone presses Check. Its
    # answer decides, and the card's cached word follows it.
    store = await asyncio.to_thread(store_for, d.platform)
    token = await asyncio.to_thread(store.out_token, peer)
    if not token:
        await asyncio.to_thread(forget, d, peer.id)
        return "off"
    try:
        status, text = await L._request(  # noqa: SLF001 — the pairing's one bounded request
            "GET", str(peer.address).rstrip("/") + PEER_MODELS_PATH, address=str(peer.address),
            token=token, seconds=LIST_TIMEOUT_S,
        )
    except L.LinkFailed as exc:
        if _lists(fleet, peer.id):  # its kept servers stay listed, as not answering
            fleet.note_peer_answer(peer.id, False, exc.words)
            await asyncio.to_thread(_apply, d, [])
        return "unreached"
    if status in (401, 403, 404):
        # It does not let this computer use its models (or the pairing is
        # gone there, or it is an Iron Jarvis from before them): nothing is
        # listed, whatever its last word said.
        await asyncio.to_thread(forget, d, peer.id)
        if status == 403:
            await asyncio.to_thread(_note_word, store, peer, False)
        return "refused"
    if status != 200:
        if _lists(fleet, peer.id):
            fleet.note_peer_answer(peer.id, False, L._refused(status, text, str(peer.address)).words)  # noqa: SLF001
            await asyncio.to_thread(_apply, d, [])
        return "unreached"
    try:
        servers = _servers_of(json.loads(text))
    except ValueError:
        servers = []
    nodes, models = nodes_for(peer, servers)
    gone = fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
    await asyncio.to_thread(_save, d, peer.id, servers)
    await asyncio.to_thread(_save_names, d)
    await asyncio.to_thread(_note_word, store, peer, True)
    await asyncio.to_thread(_apply, d, gone)
    return "shared"


def _lists(fleet: Any, peer_id: str) -> bool:
    """Does this computer list any server ``peer_id`` shares? (A pairing that
    shares nothing costs no menu rebuild when it does not answer.)"""
    try:
        return any(n.peer_id == peer_id for n in fleet.peer_nodes())
    except Exception:  # noqa: BLE001
        return True


#: One read-and-write of the card's cached word at a time (43-c: "Use my
#: models" and "See and manage my models" are both noted after one ask).
_NOTE_LOCK = threading.Lock()


def _note_word(store: Any, peer: Any, on: bool, key: str = A.USE_MODELS) -> None:
    """The card's cached word of what the other computer lets this one do
    (``they_allow_json``, a cache only, never a permission here) follows its
    answer about "Use my models" (or, 43-c, "See and manage my models"):
    its 200 says on, its 403 says off. Only that switch changes, and only
    when the word was wrong; read fresh, under one lock. BLOCKING; never
    raises."""
    try:
        with _NOTE_LOCK:
            fresh = store.get(peer.name) if getattr(peer, "name", None) else None
            if fresh is not None and str(fresh.id) != str(peer.id):
                fresh = None
            they = A.they_allow_of(getattr(fresh or peer, "they_allow_json", None))
            allows = list(they["allows"])
            if (key in allows) == on:
                return
            allows = allows + [key] if on else [k for k in allows if k != key]
            store.note_they_allow(peer.id, allows, older=bool(they.get("older")))
    except Exception:  # noqa: BLE001 — the card's line only
        log.debug("paired computers: the card's word could not be kept", exc_info=True)


async def sync(d: Any, peer_name: "str | None" = None) -> dict[str, str]:
    """Ask the paired computers (or the one named) what they share; servers
    of a pairing that is gone go too. ``{name: what happened}``. Bounded
    (one request each); never raises."""
    from .store import store_for

    out: dict[str, str] = {}
    try:
        peers = await asyncio.to_thread(lambda: store_for(d.platform).list())
    except Exception:  # noqa: BLE001
        return out
    live = {p.id for p in peers}
    fleet = _fleet(d)
    from . import library_door as LD

    for stale in {n.peer_id for n in fleet.peer_nodes()} - live:
        await asyncio.to_thread(forget, d, stale)
    held = set(getattr(d, "peer_libraries", None) or {}) | set(getattr(d, "peer_library_marks", None) or {})
    for stale in held - {str(i) for i in live}:
        LD.forget(d, stale)
    for peer in peers:
        if peer_name and peer.name != peer_name:
            continue
        try:
            out[peer.name] = await _sync_one(d, peer)
        except Exception:  # noqa: BLE001 — one pairing never stops the others
            log.warning("paired computers: what one shares could not be read", exc_info=True)
            out[peer.name] = "unreached"
        # Next leaps 43-c: which of its servers it lets this one see and
        # manage (the library's server menu), asked at the same moments.
        try:
            await LD.refresh(d, peer)
        except Exception:  # noqa: BLE001
            log.warning("paired computers: its model library could not be read", exc_info=True)
    # C4-4C-3: only a full-peer sync stamps the global freshness timestamp; a
    # single-peer sync must never suppress wake/lazy full resyncs for other peers.
    if peer_name is None:
        with _SYNC_LOCK:
            try:
                d._peer_models_last_sync_at = _sync_clock()  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
    return out


#: The name every sync task runs under (tests drain them by it).
SYNC_TASK_NAME = "peer-models-sync"
#: P1-10: debounce window for rapid OS wake / reconnect peer sync calls.
WAKE_DEBOUNCE_S = 5.0
#: P1-10: lazy re-probe TTL when checking peer models on demand.
LAZY_RESYNC_TTL_S = 60.0
#: Injectable monotonic clock for wake debounce and lazy re-probe (tests).
_sync_clock = time.monotonic
#: C3-C2: module-level lock guarding per-daemon ``peer_model_syncs``, pending
#: cross-thread schedules, and ``_peer_models_last_sync_at`` check-and-stamp.
#: Holds no references to any daemon/platform instance.
_SYNC_LOCK = threading.RLock()


def _tasks_set_locked(d: Any) -> set[asyncio.Task]:
    tasks = getattr(d, "peer_model_syncs", None)
    if tasks is None:
        tasks = set()
        try:
            d.peer_model_syncs = tasks
        except Exception:  # noqa: BLE001
            pass
    return tasks


def _prune_done_tasks_locked(d: Any) -> set[asyncio.Task] | None:
    tasks = getattr(d, "peer_model_syncs", None)
    if not tasks:
        return tasks
    for t in [t for t in tasks if t.done()]:
        tasks.discard(t)
    return tasks


def _discard_sync_task(d: Any, task: asyncio.Task) -> None:
    with _SYNC_LOCK:
        tasks = getattr(d, "peer_model_syncs", None)
        if tasks is not None:
            tasks.discard(task)


def _is_full_sync_task(task: asyncio.Task) -> bool:
    return bool(getattr(task, "_ij_full_sync", False))


def _active_full_sync_tasks_locked(d: Any) -> list[asyncio.Task]:
    tasks = _prune_done_tasks_locked(d)
    if not tasks:
        return []
    return [t for t in tasks if not t.done() and _is_full_sync_task(t)]


def _has_inflight_full_sync_locked(d: Any) -> bool:
    if int(getattr(d, "_peer_model_full_sync_pending", 0) or 0) > 0:
        return True
    return bool(_active_full_sync_tasks_locked(d))


def _has_inflight_full_sync(d: Any) -> bool:
    with _SYNC_LOCK:
        return _has_inflight_full_sync_locked(d)


def _has_inflight_sync_locked(d: Any) -> bool:
    if int(getattr(d, "_peer_model_sync_pending", 0) or 0) > 0:
        return True
    if int(getattr(d, "_peer_model_full_sync_pending", 0) or 0) > 0:
        return True
    tasks = _prune_done_tasks_locked(d)
    return bool(tasks)


def _has_inflight_sync(d: Any) -> bool:
    with _SYNC_LOCK:
        return _has_inflight_sync_locked(d)


async def sync_on_wake(d: Any, *, force: bool = False) -> dict[str, str]:
    """P1-10 / C3-C2 / C4-4C-3: debounced on-demand / OS-wake peer model re-sync.

    Avoids redundant storms when multiple wake signals arrive within
    :data:`WAKE_DEBOUNCE_S` (unless ``force=True``) and never overlaps an
    in-flight full-peer sync (registers its task in ``d.peer_model_syncs``
    tagged ``_ij_full_sync = True`` under :data:`_SYNC_LOCK` and coalesces
    overlapping ``force=True`` callers onto the single in-flight full-sync task).
    Single-peer syncs never block or hijack full syncs; a pending cross-thread
    full sync with no created task yet is started immediately on ``force=True``.
    Never raises."""
    loop = asyncio.get_running_loop()
    coalesce_task: asyncio.Task | None = None
    task: asyncio.Task | None = None
    with _SYNC_LOCK:
        now = _sync_clock()
        full_tasks = _active_full_sync_tasks_locked(d)
        if full_tasks:
            if not force:
                return {}
            for t in full_tasks:
                if t.get_loop() is loop:
                    coalesce_task = t
                    break
            if coalesce_task is None:
                return {}
        elif int(getattr(d, "_peer_model_full_sync_pending", 0) or 0) > 0 and not force:
            return {}
        else:
            last = getattr(d, "_peer_models_last_sync_at", None)
            if not force and isinstance(last, (int, float)) and (now - float(last)) < WAKE_DEBOUNCE_S:
                return {}
            try:
                d._peer_models_last_sync_at = now  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
            task = loop.create_task(sync(d), name=SYNC_TASK_NAME)
            setattr(task, "_ij_full_sync", True)
            _tasks_set_locked(d).add(task)
            task.add_done_callback(lambda t: _discard_sync_task(d, t))

    if coalesce_task is not None:
        try:
            res = await asyncio.shield(coalesce_task)
            return res if isinstance(res, dict) else {}
        except asyncio.CancelledError:
            if not coalesce_task.cancelled():
                raise
            return {}
        except Exception:  # noqa: BLE001
            return {}

    assert task is not None
    try:
        return await task
    finally:
        if task.done():
            _discard_sync_task(d, task)


def maybe_resync_later(d: Any, *, ttl_s: float = LAZY_RESYNC_TTL_S) -> bool:
    """P1-10 / C2-49 / C3-C2 / C4-4C-3: lazy 60 s re-probe helper (for model menu open / wake).

    Starts one background full-peer :func:`sync_later` call when the last full
    sync is absent or older than ``ttl_s`` and no full sync is already running
    or queued on ``d`` (single-peer syncs never suppress a full resync). Safe
    to call concurrently from multiple sync worker threads (guarded under
    :data:`_SYNC_LOCK`, hops onto ``d._live_rearm["loop"]``). Returns ``True``
    iff a new background sync was scheduled (never stamps
    ``_peer_models_last_sync_at`` when no running loop exists)."""
    with _SYNC_LOCK:
        now = _sync_clock()
        if _has_inflight_full_sync_locked(d):
            return False
        last = getattr(d, "_peer_models_last_sync_at", None)
        if isinstance(last, (int, float)) and (now - float(last)) < float(ttl_s):
            return False
        if sync_later(d) is False:
            return False
        try:
            d._peer_models_last_sync_at = now  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
        return True


def sync_later(d: Any, peer_name: "str | None" = None) -> bool:
    """:func:`sync` in the background (never holds up the caller). The task
    is kept on the app's own state until it ends. Safe to call either on the
    event loop or from a sync worker thread (hops onto ``d._live_rearm["loop"]``
    via ``call_soon_threadsafe``). Returns ``True`` iff a task was scheduled."""
    is_full = peer_name is None

    def _schedule(loop: asyncio.AbstractEventLoop, from_pending: bool = False) -> bool:
        with _SYNC_LOCK:
            if from_pending:
                try:
                    cur = int(getattr(d, "_peer_model_sync_pending", 0) or 0)
                    d._peer_model_sync_pending = max(0, cur - 1)  # noqa: SLF001
                except Exception:  # noqa: BLE001
                    pass
                if is_full:
                    try:
                        cur_f = int(getattr(d, "_peer_model_full_sync_pending", 0) or 0)
                        d._peer_model_full_sync_pending = max(0, cur_f - 1)  # noqa: SLF001
                    except Exception:  # noqa: BLE001
                        pass
            try:
                if not loop.is_running():
                    return False
                if is_full and _active_full_sync_tasks_locked(d):
                    return False
                task = loop.create_task(sync(d, peer_name), name=SYNC_TASK_NAME)
                setattr(task, "_ij_full_sync", is_full)
                _tasks_set_locked(d).add(task)
                task.add_done_callback(lambda t: _discard_sync_task(d, t))
                return True
            except RuntimeError:
                return False

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        rearm = getattr(d, "_live_rearm", None)
        loop = rearm.get("loop") if isinstance(rearm, dict) else None
        if loop is None or not loop.is_running():
            return False
        with _SYNC_LOCK:
            try:
                d._peer_model_sync_pending = int(getattr(d, "_peer_model_sync_pending", 0) or 0) + 1  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
            if is_full:
                try:
                    d._peer_model_full_sync_pending = int(getattr(d, "_peer_model_full_sync_pending", 0) or 0) + 1  # noqa: SLF001
                except Exception:  # noqa: BLE001
                    pass
            try:
                loop.call_soon_threadsafe(_schedule, loop, True)
            except RuntimeError:
                try:
                    cur = int(getattr(d, "_peer_model_sync_pending", 0) or 0)
                    d._peer_model_sync_pending = max(0, cur - 1)  # noqa: SLF001
                except Exception:  # noqa: BLE001
                    pass
                if is_full:
                    try:
                        cur_f = int(getattr(d, "_peer_model_full_sync_pending", 0) or 0)
                        d._peer_model_full_sync_pending = max(0, cur_f - 1)  # noqa: SLF001
                    except Exception:  # noqa: BLE001
                        pass
                return False
        return True
    return _schedule(loop, False)


async def drain_syncs(timeout: float = 30.0) -> None:
    """Wait for this loop's syncs still running (tests). Raises in words."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(float(timeout), 0.0)
    while True:
        going = [t for t in asyncio.all_tasks(loop) if t.get_name() == SYNC_TASK_NAME and not t.done()]
        if not going:
            break
        left = deadline - loop.time()
        if left <= 0:
            raise TimeoutError(f"{len(going)} model list read(s) from a paired computer still going.")
        await asyncio.wait(going, timeout=left)
    await asyncio.sleep(0)


async def start(d: Any) -> None:
    """At start: list what was kept at once, then ask each pairing once."""
    try:
        await asyncio.wait_for(asyncio.to_thread(load_saved, d), timeout=10.0)
    except Exception:  # noqa: BLE001 — the ask below fills it in
        log.debug("paired computers: the kept lists could not be read", exc_info=True)
    try:
        await asyncio.wait_for(sync(d), timeout=LIST_TIMEOUT_S * 4)
    except Exception:  # noqa: BLE001 — the next Check reads it
        log.debug("paired computers: the start-up ask did not finish", exc_info=True)


__all__ = [
    "BODY_KEYS", "LAZY_RESYNC_TTL_S", "PeerRelayAdapter", "PROTOCOL", "SAVED_FILE", "WAIT_KEY",
    "WAKE_DEBOUNCE_S", "clean_body", "cut_off", "drain_background", "drain_syncs", "forget", "judge",
    "list_route", "load_saved", "maybe_resync_later", "nodes_for", "offered", "peer_node_id", "register",
    "relay", "shareable", "start", "sync", "sync_later", "sync_on_wake", "waiting_words",
]
