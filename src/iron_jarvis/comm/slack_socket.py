"""Slack SOCKET MODE — two-way Slack with ZERO internet exposure.

Instead of Slack calling us (which needs a public URL), the daemon dials OUT:
``apps.connections.open`` (app-level ``xapp-`` token) returns a ``wss://`` URL,
we connect, Slack streams event envelopes down the socket we initiated, and we
ACK each envelope. No inbound port, no tunnel, no exposure — the same
outbound-only posture as Telegram polling, but real-time.

Safety mirrors the inbound poller exactly (it REUSES ``InboundPoller._handle``):
bot-loop protection, FAIL-CLOSED sender allowlist, bounded replies. Transports
are injectable so the test suite runs fully offline.

WHERE JARVIS ANSWERS (v1.444.0, a user report: "me sending IJ a message from
Slack goes into the void"). The pump used to answer DIRECT MESSAGES only, and
the manifest subscribed to ``message.im`` alone, so a message written in the
destination's own channel (#iron-jarvis, where the alerts land) never even
reached Iron Jarvis. Now, for an allowlisted sender:

* a DM runs the full pipeline and is answered in the DM (unchanged);
* a message in the destination's OWN channel (the ``channel`` it posts alerts
  to, resolved to Slack's id once per connect) runs the same pipeline and is
  answered in a THREAD under that message: the user chose that channel as
  Jarvis's place, and the alerts already land there;
* an ``@Iron Jarvis`` mention in ANY OTHER channel is answered PRIVATELY, in a
  DM, so a shared channel never sees the answer;
* any other channel message still fires the channel's ``slack`` reflex rules
  only (no reply).

Slack sends a mention in a subscribed channel twice (``message`` and
``app_mention``, in no fixed order); the second copy is dropped by its
``(channel, ts)``. In any channel but the destination's own, the ``message``
copy of a mention is left to the ``app_mention`` copy before that check, so a
mention there is always answered (R0.3 review).
:data:`LISTENING` keeps, per destination, when the socket connected and when
Slack last sent anything, so the Notifications row can say "connected, but
Slack has sent nothing" instead of leaving the user to guess.

FILES (10-a): a message with files (``file_share``, or an ``app_mention``
with ``files``) carries them as :class:`InboundFile` (:func:`slack_files`);
the pipeline downloads them only after its guards, from Slack's own file
host (``SlackChannel.fetch_file``). The bot token's permissions, as auth.test
reports them, are kept in :data:`LISTENING` (``scopes``), so the row can say
when the app lacks ``files:read``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict, deque
from datetime import datetime, timezone
from typing import Any, Callable

from .base import InboundFile, InboundMessage, Press

log = logging.getLogger(__name__)

_OPEN_URL = "https://slack.com/api/apps.connections.open"
_API_URL = "https://slack.com/api/"

#: A Slack conversation id as Slack writes it (C... public, G... private/old).
_CHANNEL_ID_RX = re.compile(r"[CG][A-Z0-9]{6,}")
#: ``<@U123>`` / ``<@U123|name>`` mention tokens Slack puts in message text.
_MENTION_RX = re.compile(r"<@[A-Z0-9]+(?:\|[^>]*)?>")
#: How many ``(channel, ts)`` pairs are remembered to drop Slack's second copy.
_SEEN_MAX = 256
#: How many envelope keys (Slack's ``event_id``, else the message's own
#: ``(type, channel, ts)``) the pump remembers to drop a REDELIVERY: the same
#: bound as the Events API route's ring (``routes/comm._slack_event_is_new``).
_DELIVERED_MAX = 2048
#: When the pump is told to stop (not cancelled), how long it lets envelopes it
#: already acked finish before it cancels them.
_DRAIN_S = 30.0
#: When the pump ends, how long it waits for the work it cancelled to unwind.
_UNWIND_S = 10.0
#: R0.3: the one message subtype that is still the person talking — a
#: message with files. Every other subtype (an edit, a join, a bot's post)
#: is still dropped.
FILE_SHARE = "file_share"

#: What each destination's pump has heard, in memory: ``connected_at``,
#: ``last_event_at`` (anything Slack sent), ``last_message_at`` (a message from
#: an allowlisted person that Jarvis acted on), ``own_channel`` (Slack's id for
#: the destination's channel, or None) and ``channel_note`` (why it could not be
#: found or joined, or ""). Read by ``daemon/routes/comm.listening_status``.
LISTENING: dict[str, dict[str, Any]] = {}

#: Sent once to the person, in the DM, before the answer to a mention elsewhere.
MENTION_ELSEWHERE_NOTE = (
    "You mentioned me in a channel. I answer here, in our private chat, so "
    "others in that channel don't see it."
)


#: 10-a: a Slack file that is only a link or was hidden has no download. A
#: snippet has one (it is taken as a text file: ``slack_files``).
_NO_DOWNLOAD_MODES = frozenset({"external", "tombstone", "hidden_by_limit", "post"})


def slack_files(event: dict) -> "tuple[list[InboundFile], int]":
    """The files a Slack message carries (10-a), and how many of them have no
    download (a link to a Google Doc, a file Slack hid): ``(files, count)``.

    Read from ``event.files`` (``url_private_download``, else
    ``url_private``). Nothing is downloaded here; ``SlackChannel.fetch_file``
    fetches only from Slack's own file host. A ``file_share`` with no
    ``files`` list counts one file with no download (R0.3). Shared by the
    Socket Mode pump and the Events API webhook. Never raises."""
    from .media import TAKEN, extension_for, file_name, kind_of

    out: list[InboundFile] = []
    missing = 0
    raw = event.get("files")
    if not isinstance(raw, list):
        return [], (1 if event.get("subtype") == FILE_SHARE else 0)
    for item in raw:
        try:
            if not isinstance(item, dict):
                missing += 1
                continue
            url = str(item.get("url_private_download") or item.get("url_private") or "")
            if not url or str(item.get("mode") or "") in _NO_DOWNLOAD_MODES:
                missing += 1
                continue
            mime = str(item.get("mimetype") or "")
            name = file_name(str(item.get("name") or item.get("title") or ""), mime, "file")
            if str(item.get("mode") or "") == "snippet" and extension_for(name) not in TAKEN:
                # A snippet is text (code, a log) whatever its name says.
                name, mime = f"{name}.txt", "text/plain"
            size = item.get("size")
            out.append(InboundFile(
                kind=kind_of(name, mime), name=name, mime=mime,
                size=int(size) if isinstance(size, int) else None, ref=url,
            ))
        except Exception:  # noqa: BLE001 — one odd entry is one file not opened
            missing += 1
    return out, missing


def not_handled_words(texts: "list[str]") -> str:
    """What a person hears when Jarvis stopped listening to Slack before it
    started on what they sent (``SlackSocketMode._say_not_handled``)."""
    if len(texts) > 1:
        return (f"I stopped listening to Slack before I could answer your last "
                f"{len(texts)} messages. Send them again if you still want them.")
    words = " ".join((texts[0] if texts else "").split())
    if not words:
        return ("I stopped listening to Slack before I could answer your last "
                "message. Send it again if you still want it.")
    if len(words) > 80:
        words = words[:79].rstrip() + "…"
    return (f"I stopped listening to Slack before I could answer '{words}'. "
            "Send it again if you still want it.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _note(name: str, **fields: Any) -> None:
    LISTENING.setdefault(name, {}).update(fields)


def _default_slack_api(method: str, token: str, params: dict[str, Any]) -> dict[str, Any]:
    """Blocking: one Slack Web API call with the bot token in the header."""
    import httpx

    from .base import _comm_http_client

    post_fn = (
        httpx.post
        if getattr(httpx.post, "__module__", "") != "httpx"
        else _comm_http_client().post
    )
    resp = post_fn(
        _API_URL + method,
        headers={"Authorization": f"Bearer {token}"},
        data={k: str(v) for k, v in params.items() if v is not None},
        timeout=20,
    )
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - a non-JSON answer is an error answer
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "bad answer"}
    # 10-a: Slack says which permissions the bot token holds in a header (not
    # the body); the Notifications row reads it to say when files need the
    # newer manifest.
    scopes = resp.headers.get("x-oauth-scopes")
    if scopes is not None:
        data["_scopes"] = str(scopes)
    return data


_SLACK_ERR_QUERY_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth|ticket|app_token)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _scrub_slack_error_text(text: str, *, limit: int = 300) -> str:
    """Mask Slack/bot/API credentials and query secrets before storing in
    ``LISTENING[name]["channel_note"]`` (C22-B9)."""
    raw = str(text or "")
    try:
        from ..detections.redact import mask as _redact_mask

        cleaned = str(_redact_mask(raw))
    except Exception:  # noqa: BLE001
        cleaned = ""
    cleaned = _SLACK_ERR_QUERY_RE.sub(r"\1***", cleaned)
    return cleaned[:limit]


def own_channel_words(channel: str, error: str) -> str:
    """Why Jarvis cannot answer in the destination's own channel, in words."""
    where = channel if channel.startswith("#") else f"#{channel}"
    if error == "missing_scope":
        return (
            f"Jarvis can't tell which Slack channel is {where}: the Slack app is "
            "missing the channels:read permission. Update the app from the "
            "manifest (App Manifest, paste, Save, then reinstall the app). Until "
            "then, message Jarvis directly in Slack (Apps, Iron Jarvis)."
        )
    if error == "not_found":
        return (
            f"Jarvis can't find a Slack channel named {where}. Check the channel "
            "name on this destination."
        )
    if error == "not_in_channel":
        return (
            f"Jarvis isn't a member of {where}, so Slack doesn't send it what you "
            f"write there. In {where}, type /invite @Iron Jarvis. Until then, "
            "message Jarvis directly in Slack."
        )
    safe_error = _scrub_slack_error_text(error)
    return (
        f"Jarvis couldn't look up {where} in Slack ({safe_error}). Message Jarvis "
        "directly in Slack (Apps, Iron Jarvis) in the meantime."
    )


_SLACK_WS_ALLOWED_SUFFIXES = (".slack.com", ".slack-msgs.com")
_SLACK_WS_ALLOWED_HOSTS = frozenset({"slack.com", "slack-msgs.com"})
_SLACK_HOST_LABEL_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_SLACK_WS_SECRET_RE = re.compile(
    r"([?&](?:ticket|token|app_token)=)[^&\s'\"]+|(xapp-)[A-Za-z0-9_-]+",
    re.IGNORECASE,
)


def _validate_slack_ws_url(url: Any) -> str:
    """Validate a Slack Socket Mode WebSocket URL before connecting (C18-B9).

    Requires ``wss://`` on ``*.slack.com`` or ``*.slack-msgs.com``, with no
    control chars, whitespace, backslashes, URL credentials, or IP/IMDS targets.
    Never echoes the raw URL (which carries a secret ``?ticket=``) in errors.
    """
    import ipaddress
    from urllib.parse import urlsplit

    raw = str(url or "").strip()
    if (
        not raw
        or "\\" in raw
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw)
    ):
        raise ValueError("Slack Socket Mode returned an invalid WebSocket URL")
    try:
        parts = urlsplit(raw)
        has_creds = parts.username is not None or parts.password is not None
        _ = parts.port
        host = (parts.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        raise ValueError("Slack Socket Mode returned an invalid WebSocket URL") from None
    if parts.scheme.lower() != "wss" or not host or has_creds or "@" in parts.netloc:
        raise ValueError("Slack Socket Mode requires a credential-free wss:// URL")
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ipaddress.ip_address(bare)
        raise ValueError("Slack Socket Mode URL cannot target a raw IP address")
    except ValueError as exc:
        if "cannot target" in str(exc):
            raise
    if (
        len(host) > 253
        or not _SLACK_HOST_LABEL_RX.fullmatch(host)
        or (host not in _SLACK_WS_ALLOWED_HOSTS and not host.endswith(_SLACK_WS_ALLOWED_SUFFIXES))
    ):
        raise ValueError("Slack Socket Mode URL must point to a Slack host")
    return raw


def _scrub_socket_error(exc: BaseException) -> str:
    """Mask Socket Mode tickets/tokens and general secrets before logging (C18-B9)."""
    raw = str(exc or "")
    cleaned = _SLACK_WS_SECRET_RE.sub(
        lambda m: f"{m.group(1)}***" if m.group(1) else f"{m.group(2)}***",
        raw,
    )
    try:
        from ..detections.redact import mask as _redact_mask

        cleaned = str(_redact_mask(cleaned))
    except Exception:  # noqa: BLE001
        pass
    return cleaned[:300]


def _scrub_socket_exc(exc: BaseException) -> BaseException:
    """Return a scrubbed copy of *exc* for health/diagnostic callbacks (C18-B9)."""
    safe = _scrub_socket_error(exc)
    if safe == str(exc or ""):
        return exc
    try:
        return type(exc)(safe)
    except Exception:  # noqa: BLE001 — non-1-arg exception subclass
        return RuntimeError(f"{type(exc).__name__}: {safe}")


def _default_open_ws(app_token: str) -> str:
    """Blocking: ask Slack for a fresh Socket Mode wss:// URL."""
    import httpx

    from .base import _comm_http_client

    post_fn = (
        httpx.post
        if getattr(httpx.post, "__module__", "") != "httpx"
        else _comm_http_client().post
    )
    resp = post_fn(
        _OPEN_URL,
        headers={"Authorization": f"Bearer {app_token}"},
        timeout=20,
    )
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"apps.connections.open failed: {data.get('error')}")
    return _validate_slack_ws_url(data.get("url"))


class SlackSocketMode:
    """One outbound WebSocket per inbound-enabled Slack channel."""

    def __init__(
        self,
        poller: Any,  # InboundPoller — we reuse its _handle pipeline verbatim
        notifier: Any,
        secret_resolver: Callable[[str], str | None],
        comm_config: Callable[[], dict],
        *,
        open_ws: Callable[[str], str] | None = None,
        ws_connect: Any = None,  # async ctx factory (url) -> websocket; test seam
        on_tick: Callable[[bool, BaseException | None], None] | None = None,
        slack_api: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.poller = poller
        self.notifier = notifier
        self.secrets = secret_resolver
        self.comm_config = comm_config
        self._open_ws = open_ws or _default_open_ws
        self._ws_connect = ws_connect
        #: v1.444.0: Web API calls for finding/joining the destination's own
        #: channel and the bot's own user id (test seam; never a model call).
        self._slack_api = slack_api or _default_slack_api
        #: destination name -> Slack id of its own channel (None = unknown).
        self._own: dict[str, str | None] = {}
        #: destination name -> the bot's own Slack user id ("" = unknown).
        self._bot_user: dict[str, str] = {}
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        #: Envelope keys already handed on (``_first_delivery``): Slack
        #: redelivers an envelope it thinks was not acked in time, with
        #: ``retry_attempt`` > 0, and a redelivery must never run a turn twice.
        self._delivered: OrderedDict[tuple[str, str], None] = OrderedDict()
        #: Per conversation ``(destination, Slack channel, sender)``: the
        #: envelopes waiting, in arrival order, and the ONE task working them.
        #: The pump only reads and acks; each conversation's turns run here,
        #: one at a time, so a long turn never holds up Slack's 3 s ack.
        self._lanes: dict[tuple[str, str, str], deque[dict]] = {}
        self._lane_tasks: dict[tuple[str, str, str], asyncio.Task] = {}
        #: v1.229.0: loop-health seam — ``(True, None)`` on a real connect,
        #: ``(False, exc)`` on every drop/refused dial. The daemon used to
        #: record ``slack_socket`` healthy when it ARMED this pump, and the
        #: pump reconnects internally, so a socket that never once connected
        #: read ok forever (docs/TODO.md carried it since v1.226.0).
        self._on_tick = on_tick

    def _tick(self, ok: bool, exc: BaseException | None = None) -> None:
        if self._on_tick is None:
            return
        try:
            self._on_tick(ok, exc)
        except Exception:  # noqa: BLE001 — health bookkeeping never kills the pump
            log.debug("slack socket: on_tick raised", exc_info=True)

    # -- discovery -----------------------------------------------------------
    def candidates(self) -> list[tuple[str, str]]:
        """``(channel_name, app_token)`` for every Slack channel that opted in:
        type slack + inbound_enabled + a NON-EMPTY allowlist + an app token."""
        out: list[tuple[str, str]] = []
        channels = (self.comm_config() or {}).get("channels") or {}
        for name, cfg in channels.items():
            if (cfg or {}).get("type") != "slack":
                continue
            ch = self.notifier.get(name)
            if ch is None or not ch.inbound_enabled() or not ch.allowed_senders():
                continue
            secret_name = cfg.get("app_token_secret")
            token = self.secrets(secret_name) if secret_name else None
            if token:
                out.append((name, token))
        return out

    def enabled(self) -> bool:
        return bool(self.candidates())

    # -- the destination's own channel ---------------------------------------
    def resolve_own_channel(self, name: str) -> str | None:
        """BLOCKING: find (and join) the destination's own channel; Slack's id.

        The destination posts to ``channel`` (``#iron-jarvis`` or an id). An id
        is used as it is; a name is looked up with ``conversations.list`` (needs
        ``channels:read``, ``groups:read`` for a private one). A public channel
        the bot is not in is joined (``channels:join``): Slack only sends a
        channel's messages to a member. Every failure is a sentence in
        :data:`LISTENING` and ``None``; the DM path keeps working regardless.
        Also learns the bot's own user id (``auth.test``, no scope) so a reply
        Jarvis posted is never read back as the user's message.
        """
        cfg = ((self.comm_config() or {}).get("channels") or {}).get(name) or {}
        target = str(cfg.get("channel") or "").strip()
        secret_name = cfg.get("token_secret")
        token = self.secrets(secret_name) if secret_name else None
        if not token:
            _note(name, own_channel=None, channel_note="")
            return None
        try:
            who = self._slack_api("auth.test", token, {})
            if who.get("ok"):
                self._bot_user[name] = str(who.get("user_id") or "")
                if "_scopes" in who:
                    # 10-a: what the token may do (files:read for a file).
                    _note(name, scopes=str(who.get("_scopes") or ""))
        except Exception:  # noqa: BLE001 - the bot id only sharpens loop protection
            log.debug("slack auth.test failed for %r", name, exc_info=True)
        if not target:
            _note(name, own_channel=None, channel_note="")
            return None
        if _CHANNEL_ID_RX.fullmatch(target):
            _note(name, own_channel=target, channel_note="")
            return target
        wanted = target.lstrip("#").strip().lower()
        found: dict[str, Any] | None = None
        cursor: str | None = None
        try:
            for _page in range(20):
                data = self._slack_api(
                    "conversations.list",
                    token,
                    {
                        "types": "public_channel,private_channel",
                        "exclude_archived": "true",
                        "limit": 200,
                        "cursor": cursor,
                    },
                )
                if not data.get("ok"):
                    words = own_channel_words(target, str(data.get("error") or "error"))
                    _note(name, own_channel=None, channel_note=words)
                    return None
                for conv in data.get("channels") or []:
                    if str(conv.get("name") or "").lower() == wanted:
                        found = conv
                        break
                cursor = ((data.get("response_metadata") or {}).get("next_cursor")) or None
                if found is not None or not cursor:
                    break
        except Exception as exc:  # noqa: BLE001 - a failed look-up is a sentence
            _note(
                name,
                own_channel=None,
                channel_note=own_channel_words(target, _scrub_slack_error_text(str(exc))),
            )
            return None
        if found is None:
            _note(name, own_channel=None, channel_note=own_channel_words(target, "not_found"))
            return None
        cid = str(found.get("id") or "") or None
        note = ""
        if cid and not found.get("is_member"):
            joined: dict[str, Any] = {"ok": False, "error": "not_in_channel"}
            if not found.get("is_private"):
                try:
                    joined = self._slack_api("conversations.join", token, {"channel": cid})
                except Exception:  # noqa: BLE001
                    joined = {"ok": False, "error": "not_in_channel"}
            if not joined.get("ok"):
                note = own_channel_words(target, "not_in_channel")
        _note(name, own_channel=cid, channel_note=note)
        return cid

    def _first_copy(self, channel: str, ts: str) -> bool:
        """True the first time ``(channel, ts)`` is seen; Slack sends a
        mention in a subscribed channel as two events."""
        if not ts:
            return True
        key = (channel, ts)
        if key in self._seen:
            return False
        self._seen[key] = None
        while len(self._seen) > _SEEN_MAX:
            self._seen.popitem(last=False)
        return True

    # -- redeliveries and conversations (the pump's two keys) -----------------
    @staticmethod
    def _delivery_key(envelope: dict) -> str:
        """What makes an envelope the SAME delivery when Slack sends it again:
        Slack's ``event_id`` (one per event, kept on every retry), else the
        message's own ``(type, subtype, channel, ts)``, else a press's
        ``action_ts``. Never ``(channel, ts)`` alone: a mention arrives as a
        ``message`` AND an ``app_mention`` with one ts, two events that
        ``process_envelope`` tells apart itself (``_first_copy``). "" when
        nothing identifies it (it is then never dropped here)."""
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return ""
        if envelope.get("type") == "interactive":
            actions = payload.get("actions") or []
            action = actions[0] if isinstance(actions, list) and actions else {}
            action_ts = str((action or {}).get("action_ts") or "") if isinstance(action, dict) else ""
            if not action_ts:
                return ""
            user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
            return f"press:{user.get('id') or ''}:{action_ts}"
        event_id = str(payload.get("event_id") or "")
        if event_id:
            return f"event:{event_id}"
        event = payload.get("event")
        if not isinstance(event, dict) or not event.get("ts"):
            return ""
        return (
            f"message:{event.get('type') or ''}:{event.get('subtype') or ''}:"
            f"{event.get('channel') or ''}:{event.get('ts')}"
        )

    def _first_delivery(self, name: str, envelope: dict) -> bool:
        """True the first time this envelope's delivery key is seen on
        destination ``name``; a redelivery (``retry_attempt`` > 0 of an event
        already handed on) is False. Bounded, like the Events API's ring."""
        key = self._delivery_key(envelope)
        if not key:
            return True
        seen = (name, key)
        if seen in self._delivered:
            return False
        self._delivered[seen] = None
        while len(self._delivered) > _DELIVERED_MAX:
            self._delivered.popitem(last=False)
        return True

    @staticmethod
    def _conversation(envelope: dict) -> tuple[str, str]:
        """``(Slack channel, sender)`` an envelope belongs to: its turns run in
        arrival order, one at a time, as the poller's own per-sender lock
        (``InboundPoller._identity_lock``) would run them."""
        try:
            payload = envelope.get("payload") or {}
            if envelope.get("type") == "interactive":
                return (
                    str(((payload.get("channel") or {}).get("id")) or ""),
                    str(((payload.get("user") or {}).get("id")) or ""),
                )
            event = payload.get("event") or {}
            return (str(event.get("channel") or ""), str(event.get("user") or ""))
        except Exception:  # noqa: BLE001 - an odd envelope still gets a lane
            return ("", "")

    def _hand_on(self, name: str, envelope: dict) -> None:
        """Queue ``envelope`` on its conversation's lane and make sure one task
        is working that lane. Never awaits: the pump goes straight back to
        reading (and acking) the socket."""
        key = (name, *self._conversation(envelope))
        lane = self._lanes.get(key)
        if lane is None:
            lane = self._lanes[key] = deque()
        lane.append(envelope)
        if key not in self._lane_tasks:
            # Held in ``_lane_tasks`` until it ends (never garbage-collected
            # mid-turn); its own ``finally`` takes it out.
            self._lane_tasks[key] = asyncio.create_task(
                self._work_lane(key), name=f"slack-socket-lane-{name}"
            )

    async def _work_lane(self, key: tuple[str, str, str]) -> None:
        """Handle one conversation's envelopes in arrival order until none are
        left. A turn that raises is logged and the next one still runs; a
        cancel (the pump ended) is :meth:`_cut_lanes`'s, which has already
        taken what was waiting."""
        name = key[0]
        lane = self._lanes.get(key) or deque()
        try:
            while lane:
                envelope = lane.popleft()
                try:
                    await self.process_envelope(name, envelope)
                except Exception:  # noqa: BLE001 — one bad turn ≠ a dead pump
                    log.exception("slack socket event failed on %r", name)
        finally:
            # No await between the empty check and here: an envelope queued
            # meanwhile would have found this task still in ``_lane_tasks``.
            # Only this lane's own entries: once cut, a new envelope for the
            # same conversation has started a lane of its own.
            if self._lane_tasks.get(key) is asyncio.current_task():
                del self._lane_tasks[key]
            if self._lanes.get(key) is lane:
                del self._lanes[key]

    def _lanes_of(self, name: str) -> list[asyncio.Task]:
        return [t for k, t in self._lane_tasks.items() if k[0] == name and not t.done()]

    def _cut_lanes(self, name: str) -> tuple[list[asyncio.Task], list[dict]]:
        """Take every lane of destination ``name`` out at once, cancel its
        task, and return the tasks and the envelopes that never started. Never
        awaits, so nothing can join a lane that is being cancelled: an
        envelope that arrives after this starts a fresh lane."""
        dropped: list[dict] = []
        for key in [k for k in self._lanes if k[0] == name]:
            lane = self._lanes.pop(key)
            dropped.extend(lane)
            lane.clear()
        tasks: list[asyncio.Task] = []
        for key in [k for k in self._lane_tasks if k[0] == name]:
            task = self._lane_tasks.pop(key)
            if not task.done():
                task.cancel()
                tasks.append(task)
        return tasks, dropped

    async def _end_lanes(self, name: str, *, drain: bool) -> None:
        """The pump for ``name`` is ending: with ``drain`` (told to stop, not
        cancelled) let what was already acked finish for up to
        :data:`_DRAIN_S`. Then, ALWAYS (a cancel during that wait included),
        cut every lane (:meth:`_cut_lanes`), wait up to :data:`_UNWIND_S` for
        the cancelled turns to unwind, so the next pump never starts beside
        this one's turns, and tell each person whose acked message never
        started that it was not answered (:meth:`_say_not_handled`)."""
        try:
            if drain:
                live = self._lanes_of(name)
                if live:
                    await asyncio.wait(live, timeout=_DRAIN_S)
        finally:
            tasks, dropped = self._cut_lanes(name)
            if tasks:
                await asyncio.wait(tasks, timeout=_UNWIND_S)
            if dropped:
                log.warning(
                    "slack socket on %r stopped with %d message(s) not handled",
                    name, len(dropped),
                )
                await self._say_not_handled(name, dropped)

    def _answer_to(self, name: str, ch: Any, envelope: dict) -> "tuple[str, str] | None":
        """Where an envelope's answer would have gone, and its words:
        ``(chat_id, text)``, or None when it would not have been answered (a
        bot, a sender the allowlist refuses, a channel message that only fires
        rules, the ``message`` copy of a mention elsewhere). The same routing
        as :meth:`process_envelope` and :meth:`process_press`, read without
        running anything, so a stranger is never written to."""
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return None
        own = self._own.get(name)
        if envelope.get("type") == "interactive":
            if payload.get("type") != "block_actions":
                return None
            user = str(((payload.get("user") or {}).get("id")) or "")
            channel = str(((payload.get("channel") or {}).get("id")) or "")
            if not user or not ch.is_authorized(user):
                return None
            if channel.startswith("D"):
                return user, ""
            if own and channel == own:
                message = payload.get("message") or {}
                container = payload.get("container") or {}
                thread = str(message.get("thread_ts") or container.get("thread_ts")
                             or container.get("message_ts") or message.get("ts") or "")
                return (f"{channel}|{thread}", "") if thread else None
            return None
        if envelope.get("type") != "events_api":
            return None
        event = payload.get("event")
        if not isinstance(event, dict):
            return None
        etype = event.get("type")
        subtype = event.get("subtype")
        if etype not in ("message", "app_mention") or (subtype and subtype != FILE_SHARE):
            return None
        user = str(event.get("user") or "")
        if not user or event.get("bot_id") or user == self._bot_user.get(name, ""):
            return None
        if not ch.is_authorized(user):
            return None
        text = self._clean(str(event.get("text") or ""))
        if event.get("channel_type") == "im":
            return user, text
        channel = str(event.get("channel") or "")
        if own and channel == own:
            return f"{channel}|{event.get('thread_ts') or event.get('ts') or ''}", text
        if etype == "app_mention":
            return user, text
        return None

    async def _say_not_handled(self, name: str, dropped: list[dict]) -> None:
        """One short message per conversation whose acked message(s) never
        started because the pump ended (an app update, a restart, a Slack
        setting changed): Slack will not send them again, since they were
        acked, so the person is told to send them again rather than hear
        nothing. Through the destination's own ``send``, where the answer
        would have gone; bounded by :data:`_UNWIND_S`; never raises."""
        ch = self.notifier.get(name)
        if ch is None:
            return
        notices: dict[str, list[str]] = {}
        for envelope in dropped:
            try:
                where = self._answer_to(name, ch, envelope)
            except Exception:  # noqa: BLE001 - an odd envelope is one notice fewer
                where = None
            if where is not None:
                notices.setdefault(where[0], []).append(where[1])
        if not notices:
            return
        prefix = str(getattr(self.poller, "reply_prefix", "") or "")

        async def _send_all() -> None:
            for chat_id, texts in notices.items():
                try:
                    await asyncio.to_thread(ch.send, prefix + not_handled_words(texts),
                                            chat_id=chat_id)
                except Exception:  # noqa: BLE001 - the log line below still lands
                    log.warning("slack socket on %r: could not say a message was "
                                "not answered", name, exc_info=True)

        sender = asyncio.create_task(_send_all(), name=f"slack-socket-notice-{name}")
        await asyncio.wait({sender}, timeout=_UNWIND_S)

    @staticmethod
    def _clean(text: str) -> str:
        return _MENTION_RX.sub("", text or "").strip()

    def _mentions_bot(self, name: str, text: str) -> bool:
        """True when ``text`` tags this destination's bot (``<@UBOT>`` or
        ``<@UBOT|name>``). False when the bot's id is not known (auth.test
        failed at connect): then nothing can be told apart, as before."""
        bot = self._bot_user.get(name, "")
        return bool(bot) and (f"<@{bot}>" in text or f"<@{bot}|" in text)

    # -- envelope processing (pure-ish; unit-testable) -------------------------
    async def process_envelope(self, name: str, envelope: dict) -> dict[str, Any] | None:
        """Handle ONE Socket Mode envelope; returns the handler result or None.

        Where the answer goes is in the module docstring: a DM is answered in
        the DM, the destination's own channel in a thread, a mention elsewhere
        privately in a DM, and any other channel message fires the ``slack``
        reflex rules only. Plain messages/mentions with no subtype, and
        (R0.3) a message with files (``file_share``) in the DM or the own
        channel, whose files ride the message (10-a: taken by the pipeline
        after its guards) and whose words run as any message's would; a bot's
        message (Jarvis's own replies included) is never acted on. In another channel the ``message`` copy
        of a mention (and any ``file_share``) is left to the ``app_mention``
        copy, so it can never use up the key that copy answers with.
        """
        if envelope.get("type") == "interactive":
            _note(name, last_event_at=_now())
            return await self.process_press(name, (envelope.get("payload") or {}))
        if envelope.get("type") != "events_api":
            return None
        _note(name, last_event_at=_now())
        event = ((envelope.get("payload") or {}).get("event")) or {}
        etype = event.get("type")
        subtype = event.get("subtype")
        if etype not in ("message", "app_mention") or (subtype and subtype != FILE_SHARE):
            return None
        ch = self.notifier.get(name)
        if ch is None:
            return None
        # 10-a: the files themselves (fetched later, after the guards), and
        # how many have no download (R0.3's count).
        files, not_opened = slack_files(event)
        user = str(event.get("user") or "")
        is_bot = bool(event.get("bot_id")) or (
            bool(user) and user == self._bot_user.get(name, "")
        )
        if event.get("channel_type") == "im":
            # DM: the FULL supervised pipeline. ``_handle`` carries ``is_bot`` and
            # applies its OWN loop protection + fail-closed allowlist, so a bot's
            # own message is passed through and dropped there (unchanged).
            msg = InboundMessage(
                sender_id=user,
                text=str(event.get("text") or ""),
                update_id=None,
                is_bot=is_bot,
                # Reply to the USER id: chat.postMessage(channel=U...) opens the
                # DM, and it satisfies the poller's private-chat guard (reply_to
                # == sender_id), mirroring Telegram's private-chat semantics.
                reply_to=user,
                files=files, files_not_read=not_opened,
            )
            if not is_bot and ch.is_authorized(user):
                _note(name, last_message_at=_now())
            return await self.poller._handle(name, ch, msg)  # noqa: SLF001 - by design
        # Channel message / @mention. Loop protection first: a bot's message
        # (Jarvis's own threaded answers included) is never acted on.
        if is_bot or not user:
            return None
        channel = str(event.get("channel") or "")
        ts = str(event.get("ts") or "")
        own = self._own.get(name)
        if etype == "message" and not (own and channel == own):
            # Another channel. Slack sends a mention there twice, as
            # ``message`` and ``app_mention``, same ts, in no fixed order, and
            # only the app_mention copy answers (in the DM). So the message
            # copy must never reach the duplicate check first: it used to take
            # the (channel, ts) key, and the mention was then dropped as a
            # duplicate and never answered (R0.3 review).
            if subtype == FILE_SHARE:
                # As before R0.3: a file in someone else's channel is not for
                # Jarvis, and a mention's files ride on its app_mention copy.
                return None
            if self._mentions_bot(name, str(event.get("text") or "")):
                return None  # the app_mention copy answers and fires the rules
        if not self._first_copy(channel, ts):
            return {"channel": name, "status": "duplicate", "sender": user}
        if not ch.is_authorized(user):
            return None
        # Every channel message from an allowlisted person fires the channel's
        # "slack" reflex rules, as before; WHETHER Jarvis also answers depends on
        # where it was written (module docstring).
        router = getattr(self.poller, "reflex_router", None)
        if router is not None:
            # Leap 05-a: through the start hub, which calls on_slack as before.
            from ..triggers.starts import hub_for as _hub_for

            await _hub_for(router).signal(
                "slack", fields={"text": str(event.get("text") or ""), "channel": channel, "sender": user}
            )
        text = self._clean(str(event.get("text") or ""))
        if own and channel == own:
            # The destination's own channel: answered in a thread under the
            # message (a reply inside a thread stays in that thread).
            _note(name, last_message_at=_now())
            msg = InboundMessage(
                sender_id=user,
                text=text,
                update_id=None,
                is_bot=False,
                reply_to=f"{channel}|{event.get('thread_ts') or ts}",
                own_channel=True,
                files=files, files_not_read=not_opened,
            )
            return await self.poller._handle(name, ch, msg)  # noqa: SLF001 - by design
        if etype == "app_mention":
            # A mention in a shared channel: answered privately, in the DM, so
            # a shared channel never sees the answer.
            _note(name, last_message_at=_now())
            try:
                await asyncio.to_thread(ch.send, MENTION_ELSEWHERE_NOTE, chat_id=user)
            except Exception:  # noqa: BLE001 - the note never blocks the answer
                log.debug("slack mention note failed on %r", name, exc_info=True)
            msg = InboundMessage(
                sender_id=user, text=text, update_id=None, is_bot=False, reply_to=user,
                files=files, files_not_read=not_opened,
            )
            return await self.poller._handle(name, ch, msg)  # noqa: SLF001 - by design
        # Any other channel message: the reflex rules only; no reply.
        if router is None:
            return None
        return {"channel": name, "status": "reflex", "sender": user}

    async def process_press(self, name: str, payload: dict) -> dict[str, Any] | None:
        """A button pressed under one of Jarvis's messages (10-b, a Socket
        Mode ``interactive`` envelope of type ``block_actions``; the pump
        acked it first). It reaches the SAME pipeline as a message, as a
        press with no words: the allowlist and the private-chat guard decide
        before anything is answered. A press in a DM answers in the DM; one
        in the destination's own channel answers in the thread under that
        message; a press anywhere else is not Jarvis's to take."""
        if not isinstance(payload, dict) or payload.get("type") != "block_actions":
            return None
        ch = self.notifier.get(name)
        if ch is None:
            return None
        user = str(((payload.get("user") or {}).get("id")) or "")
        channel = str(((payload.get("channel") or {}).get("id")) or "")
        container = payload.get("container") or {}
        message = payload.get("message") or {}
        ts = str(container.get("message_ts") or message.get("ts") or "")
        actions = payload.get("actions") or []
        action = actions[0] if actions and isinstance(actions[0], dict) else {}
        data = str(action.get("value") or "")
        if not user or not channel or not ts or not data.startswith("ij:"):
            return None
        press = Press(data=data[:200], ref="", chat=channel, message=ts,
                      text=str(message.get("text") or "")[:3000])
        own = self._own.get(name)
        if channel.startswith("D"):
            msg = InboundMessage(sender_id=user, text="", update_id=None, is_bot=False,
                                 reply_to=user, press=press)
        elif own and channel == own:
            thread = str(message.get("thread_ts") or container.get("thread_ts") or ts)
            msg = InboundMessage(sender_id=user, text="", update_id=None, is_bot=False,
                                 reply_to=f"{channel}|{thread}", own_channel=True, press=press)
        else:
            return None
        return await self.poller._handle(name, ch, msg)  # noqa: SLF001 - by design

    # -- the pump --------------------------------------------------------------
    async def run_channel(self, name: str, app_token: str, *, stop: asyncio.Event) -> None:
        """Connect + pump envelopes for one channel; reconnects with backoff.

        The pump only READS and ACKS: each envelope is acked at once, a
        redelivery of one already handed on is dropped (``_first_delivery``),
        and the rest go to their conversation's lane (``_hand_on``), where the
        turns run one at a time in arrival order. A long turn used to be
        awaited right here, so nothing else was acked within Slack's 3 s,
        Slack sent it again, and a second DM ran twice. Lanes outlive a
        reconnect; when the pump ends they are drained (told to stop) or
        cancelled (cancelled)."""
        try:
            import websockets
        except Exception as exc:  # pragma: no cover — bundled via uvicorn[standard]
            log.error("slack socket mode needs the 'websockets' package")
            self._tick(False, exc)
            return
        connect = self._ws_connect or websockets.connect
        drain = False
        try:
            await self._pump(name, app_token, connect, stop=stop)
            drain = True
        finally:
            await self._end_lanes(name, drain=drain)

    async def _pump(self, name: str, app_token: str, connect: Any, *, stop: asyncio.Event) -> None:
        import inspect

        connect_kw: dict[str, Any] = {}
        try:
            if "proxy" in inspect.signature(connect).parameters:
                # C18-B9: do not route Socket Mode WebSockets through ambient proxy env vars.
                connect_kw["proxy"] = None
        except (TypeError, ValueError):
            pass

        delay = 2.0
        while not stop.is_set():
            try:
                url = _validate_slack_ws_url(
                    await asyncio.to_thread(self._open_ws, app_token)
                )
                async with connect(url, **connect_kw) as ws:
                    delay = 2.0  # healthy connection resets the backoff
                    log.info("slack socket mode connected for channel %r", name)
                    self._tick(True)
                    _note(name, connected_at=_now())
                    # Find (and join) the channel the destination posts to, once
                    # per connect, off the loop; a failure is a sentence and the
                    # DM path keeps working.
                    try:
                        self._own[name] = await asyncio.to_thread(
                            self.resolve_own_channel, name
                        )
                    except Exception:  # noqa: BLE001 - never lose the socket over it
                        log.debug("slack own-channel look-up failed", exc_info=True)
                    async for raw in ws:
                        if stop.is_set():
                            break
                        try:
                            envelope = json.loads(raw)
                        except Exception:  # noqa: BLE001
                            continue
                        if not isinstance(envelope, dict):
                            continue
                        etype = envelope.get("type")
                        if etype == "disconnect":
                            break  # Slack is rotating the socket — reconnect
                        env_id = envelope.get("envelope_id")
                        if env_id:  # ACK FIRST (3s deadline), then hand on
                            await ws.send(json.dumps({"envelope_id": env_id}))
                        if not self._first_delivery(name, envelope):
                            # Slack sent it again (``retry_attempt``): acked
                            # above so it stops, never run a second time.
                            _note(name, last_event_at=_now())
                            log.info(
                                "slack socket on %r dropped a redelivery (retry %s, %s)",
                                name, envelope.get("retry_attempt"),
                                envelope.get("retry_reason") or "no reason",
                            )
                            continue
                        self._hand_on(name, envelope)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — reconnect with backoff
                log.warning("slack socket for %r dropped: %s", name, _scrub_socket_error(exc))
                self._tick(False, _scrub_socket_exc(exc))
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 300.0)

    async def run(self, *, stop: asyncio.Event) -> None:
        """Run one pump per candidate channel until ``stop`` is set."""
        tasks = [
            asyncio.create_task(self.run_channel(name, token, stop=stop))
            for name, token in self.candidates()
        ]
        if not tasks:
            return
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for t in tasks:
                t.cancel()
            raise
