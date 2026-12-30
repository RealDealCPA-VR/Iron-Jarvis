"""Local fleet routes (/fleet/*) — the inference-hardware surface.

Reads the FleetSampler's LAST snapshot rather than probing inline: the
dashboard polls this hot, and a request that fans out to four hosts would
turn a slow node into a slow page. Only the explicitly user-driven routes
(add / detect / verify / probe / ?refresh=1) touch the network, and each of
those runs off the event loop.

The rule this module exists to protect: **a metric we could not read is
``null``, never ``0``.** A node bound to localhost on another host is not a
node running zero requests — it is a node we cannot see, and it says so
(``status="not-probeable"``, ``metrics=None``, a bind hint). Same for the
tool-use verification: an unreachable node is an UNKNOWN capability, not a
``False``. And the savings estimate always ships the baseline it was priced
against, so the UI can never render a bare "you saved $X".

``d`` is the create_app deps object: ``d.fleet`` (FleetRegistry),
``d.fleet_sampler`` (FleetSampler), ``d.platform`` (config / providers /
router / observability), ``d._persist_config`` (atomic config.toml write).
The ``fleet.*`` modules are imported lazily inside handlers so importing the
daemon never depends on them being present.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StrictBool
from ...core.failures import plain_failure

#: Priced against this when ``config.fleet_savings_baseline`` is unset. An
#: estimate is only honest when its BASIS is named — every /fleet/usage
#: response carries the comparison provider+model back to the UI.
_DEFAULT_BASELINE = "anthropic:claude-opus-4-8"

#: Agent types that count as "coding work" for code routing: ONE definition,
#: ``providers.router.CODE_TASK_CLASSES``, beside the decision the
#: orchestrator applies (v1.514.0, F2); read by ``_code_route_view``.

#: The tiny tool a /verify completion is asked to call. Deliberately trivial —
#: we are testing whether the server emits a tool call AT ALL, not reasoning.
_PING_TOOL = {
    "name": "ping",
    "description": "Reply that you are alive. Call this tool exactly once.",
    "input_schema": {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    },
}


def _vision_probe_image_b64() -> str:
    """A 96×96 solid-RED JPEG generated in-process — the vision-verify probe
    image (no bundled asset, no network)."""
    import base64
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (96, 96), (220, 30, 30)).save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FleetNodeBody(BaseModel):
    """Add a node. Only ``base_url`` is required; ``id`` is slugged from the
    host when omitted, ``api_key_name`` names a VAULT entry (never a token).
    ``routable`` + ``default_model`` let the Connections page add a custom
    endpoint as a ready-to-route provider in ONE call."""

    base_url: str
    label: str = ""
    id: str = ""
    api_key_name: str = ""
    routable: bool = False
    default_model: str = ""
    #: v1.329.0: the API the node chats in — "openai" (default) or
    #: "anthropic". A plain str checked in the handler, so a wrong value gets
    #: one plain sentence instead of a pydantic 422.
    protocol: str = "openai"
    #: v1.805.0: optional parallel stream concurrency limits (validated in the
    #: handler so invalid types or out-of-range values return a clean 400).
    max_streams: Any = None
    model_streams: Any = None


class FleetNodePatch(BaseModel):
    """Edit a node. Every field is optional — ``None`` means "leave alone", so
    a UI that only toggles ``routable`` can't blank the rest of the record
    (except ``max_streams: null``, which explicitly clears the limit back to
    auto when present in the request body)."""

    label: str | None = None
    base_url: str | None = None
    enabled: bool | None = None
    routable: bool | None = None
    tool_use: bool | None = None
    vision: bool | None = None
    api_key_name: str | None = None
    default_model: str | None = None
    protocol: str | None = None
    max_streams: Any = None
    model_streams: Any = None


def _protocol_or_400(value: str | None, base_url: str = "") -> str | None:
    """The protocol word, folded, or a 400 in plain words (v1.329.0). An
    Anthropic node must also have an http(s) address: its adapter calls
    ``<base>/v1/messages`` and will not guess a scheme."""
    if value is None:
        return None
    from ...fleet.models import NODE_PROTOCOLS

    word = value.strip().lower()
    if word not in NODE_PROTOCOLS:
        raise HTTPException(
            status_code=400,
            detail="The protocol must be openai or anthropic.",
        )
    if word == "anthropic" and base_url:
        from ...fleet.anthropic_compat import address_problem

        problem = address_problem(base_url)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
    return word


class FleetProbeBody(BaseModel):
    """Ad-hoc probe for the add-node form. Nothing is saved."""

    base_url: str
    api_key_name: str = ""


class FleetVerifyBody(BaseModel):
    """Live tool-capability check; ``model`` overrides the node default."""

    model: str = ""


class ModelDownloadBody(BaseModel):
    """Next leaps 43-a: the model to size or download (``qwen3:8b``, a name
    from the library's list, or ``hf.co/<user>/<repo>[:<file>]``)."""

    model: str = ""


class ModelRemoveBody(BaseModel):
    """Next leaps 43-b: the model to remove, and the card's own press
    (``confirm``); without it the route refuses (it cannot be undone)."""

    model: str = ""
    #: Strict: only a real ``true`` removes ("yes" or 1 is refused).
    confirm: StrictBool = False


class ModelTryBody(BaseModel):
    """Next leaps 43-d: the model to try on a chat's last questions: the
    model menu's ``provider`` and ``model``, or the library's server
    (``node``) and ``model``."""

    provider: str = ""
    node: str = ""
    model: str = ""


#: Next leaps 43-a: the library's sentence when it could not be read.
LIBRARY_READ_FAILED = "The model library could not be read just now. Press Refresh to try again."


class CodeRouteBody(BaseModel):
    """Configure code routing. ``target`` is "provider:model"; ``task_classes``
    is a CSV override ("" = the built-in set)."""

    enabled: bool | None = None
    target: str | None = None
    task_classes: str | None = None


def _dump(obj: Any) -> Any:
    """Serialize a fleet model to plain JSON-able data.

    The fleet models live in a sibling module written alongside this one, so we
    assume only "it can describe itself": pydantic v2 ``model_dump``, v1
    ``dict``, or an already-plain value.
    """
    if obj is None:
        return None
    for attr in ("model_dump", "dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                return fn()
            except TypeError:  # pragma: no cover - a stray non-model .dict
                pass
    return obj


def _model_names(row: dict[str, Any]) -> list[str]:
    """The model names a ``GET /fleet`` row speaks for, in the order the page
    lists them: what the server reported, then the node's default model —
    ALWAYS, as ``""`` when the node saved none (the name the Connections row
    reads it by; the node's own record is that model's answer) — then (a
    proxy's model) the name the proxy routes by. Never raises."""
    names: list[str] = []
    try:
        for entry in row.get("models") or []:
            if isinstance(entry, dict) and entry.get("id"):
                names.append(str(entry["id"]))
        node = row.get("node") or {}
        names.append(str(node.get("default_model") or "").strip())
        alias = str(node.get("alias") or "").strip()
        if alias:
            names.append(alias)
    except Exception:  # noqa: BLE001
        pass
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def _with_capabilities(row: Any, snap: Any, fleet: Any) -> Any:
    """v1.424.0 (D8): a ``GET /fleet`` row says what EACH model can do — the
    row gains ``model_capabilities`` (``{model: {tool_use, vision,
    tool_use_from, vision_from}}``, ``None`` / ``""`` = not known) and every
    entry in its ``models`` list carries its own ``tool_use`` / ``vision`` /
    ``*_from``. Before, the page read the node's ONE flag for every model
    behind a gateway. Read from the registry (``FleetRegistry.
    capability_rows``: a live check of that model, the server's own
    statement, the node's record for its default model). Never a network
    call; a row the registry cannot answer is returned as it was."""
    if not isinstance(row, dict) or fleet is None:
        return row
    fn = getattr(fleet, "capability_rows", None)
    node = getattr(snap, "node", None)
    if not callable(fn) or node is None:
        return row
    try:
        caps = fn(node, _model_names(row)) or {}
    except Exception:  # noqa: BLE001 — the page shows "not known"
        return row
    row["model_capabilities"] = caps
    for entry in row.get("models") or []:
        if isinstance(entry, dict):
            view = caps.get(str(entry.get("id") or ""))
            if view:
                entry.update(view)
    return row


def _is_local_node(node: Any) -> bool:
    """Whether *node* points at this PC or the local network (default True when
    unknown so automatic stream defaults stay safe at 1)."""
    base_url = str(getattr(node, "base_url", "") or "").strip()
    if not base_url:
        return True
    try:
        from ...providers.egress import private_host

        return bool(private_host(base_url))
    except Exception:  # noqa: BLE001 — fail safe to local default (1)
        return True


def _with_stream_fields(row: Any, snap: Any) -> Any:
    """Attach ``total_slots`` (if missing on a duck-typed snapshot) and
    resolved ``effective_max_streams`` / ``effective_max_streams_source`` onto
    a serialized fleet snapshot row. Never raises."""
    if not isinstance(row, dict):
        return row
    try:
        from ...fleet.registry import effective_max_streams

        node = getattr(snap, "node", None)
        if "total_slots" not in row:
            row["total_slots"] = getattr(snap, "total_slots", None)
        default_model = str(getattr(node, "default_model", "") or "").strip() if node is not None else ""
        cap, source = effective_max_streams(
            node,
            model=default_model,
            snapshot=snap,
            is_local=_is_local_node(node),
        )
        row["effective_max_streams"] = cap
        row["effective_max_streams_source"] = source
    except Exception:  # noqa: BLE001 — stream display never breaks fleet reads
        pass
    return row


def _node_rows(sampler: Any, fleet: Any = None) -> list[Any]:
    """The ``nodes`` list of ``GET /fleet``: every snapshot, each with
    ``checked`` (v1.329.0).

    ``checked: false`` marks a configured node no probe has looked at yet
    (the sampler's honest stand-in: status ``unknown``, no metrics). The page
    words it "not checked yet" and fills it in once a probe lands. Read in ONE
    pass (``listing``) so a node sampled between two reads can never be
    labelled with the other read's answer. A sampler without ``listing`` (an
    older stand-in) reports what it holds, all of it checked.
    """
    listing = getattr(sampler, "listing", None)
    if callable(listing):
        pairs = list(listing())
    else:
        pairs = [(snap, True) for snap in sampler.snapshots()]
    rows: list[Any] = []
    for snap, checked in pairs:
        row = _dump(snap)
        if isinstance(row, dict):
            row["checked"] = bool(checked)
            # Second review F7: a name and password saved in an address
            # before they were refused are never shown.
            if isinstance(row.get("node"), dict) and "base_url" in row["node"]:
                row["node"]["base_url"] = _shown_address(row["node"]["base_url"])
            # v1.424.0 (D8): each model's own capability.
            row = _with_capabilities(row, snap, fleet)
            # v1.805.0: resolved parallel stream concurrency cap + probed slots.
            row = _with_stream_fields(row, snap)
        rows.append(row)
    return rows


def _forget_readings(sampler: Any, node_ids: list[str]) -> None:
    """Drop the sampler's last reading, history and backoff for removed nodes
    (v1.330.0, the node delete route only).

    ``GET /fleet`` lists by the registry, so a removed node is already gone
    from the page; this keeps an old reading from greeting a node re-added
    under the same id (a proxy's children come back with the same ids) and
    stops the per-node state growing forever. Goes through the sampler's
    public ``forget`` (which holds the sampler's own lock); a sampler without
    one (a test stand-in) keeps what it holds. Best-effort: a removal never
    fails over its telemetry.
    """
    if sampler is None or not node_ids:
        return
    try:
        forget = getattr(sampler, "forget", None)
        if callable(forget):
            forget(list(node_ids))
    except Exception:  # noqa: BLE001 — telemetry never fails a removal
        pass


def _catalog_changed(node_id: str) -> None:
    """v1.332.0: an endpoint was added, edited or removed — the cached model
    catalog rebuilds on its next read, and that endpoint's live model list is
    asked again (its URL, key or protocol may have changed). Never raises."""
    try:
        from .connections import invalidate_model_catalog

        invalidate_model_catalog(discovery=True, provider=f"fleet-{node_id}")
        if node_id in ("ollama", "custom"):
            invalidate_model_catalog(discovery=True, provider=node_id)
    except Exception:  # noqa: BLE001 — the registry revision still moved
        pass


#: Second review F13 (decision E8): the page's sentences for a failure. The
#: program's own words ride ``error_detail`` beside them (:func:`_program_words`),
#: which the page folds under Details.
FLEET_READ_FAILED = "Your model servers could not be read just now. Press Refresh to try again."
PROBE_FAILED = "Nothing could be read at that address. Check the address and try again."
CHECK_FAILED = "The check did not work."
VISION_CHECK_FAILED = "The picture check did not work."


#: Lead's review: the page reads ``GET /fleet`` every two seconds, and
#: ``plain_failure`` logs the raw text each time it is asked. The SAME
#: failure is logged once per this many seconds, never 30 times a minute.
READ_FAILED_LOG_EVERY_S = 300.0
_READ_FAILED_LOGGED: dict[str, float] = {}


def _read_failed_words(exc: BaseException, *, clock=time.monotonic) -> str:
    """The polled read's sentence for *exc*: ``plain_failure`` (which logs the
    raw text, masked) the first time a failure is seen and then once per
    :data:`READ_FAILED_LOG_EVERY_S`; in between, the same words with nothing
    logged. Never raises."""
    try:
        from ...core.failures import own_sentence

        key = f"{type(exc).__name__}: {exc}"[:300]
        now = float(clock())
        last = _READ_FAILED_LOGGED.get(key)
        if last is not None and now - last < READ_FAILED_LOG_EVERY_S:
            return own_sentence(exc) or FLEET_READ_FAILED
        if len(_READ_FAILED_LOGGED) > 64:
            _READ_FAILED_LOGGED.clear()
        _READ_FAILED_LOGGED[key] = now
    except Exception:  # noqa: BLE001 — wording only
        pass
    return plain_failure(FLEET_READ_FAILED, exc)


def _program_words(exc: BaseException) -> str:
    """What the program itself said about *exc* (``ConnectError: ...``), for
    the Details fold only (second review F13, decision E8). Masked (a secret
    is never on screen) and bounded. Never raises."""
    try:
        from ...providers.failure_words import mask_failure_text

        return mask_failure_text(f"{type(exc).__name__}: {exc}")[:600]
    except Exception:  # noqa: BLE001 — the fold is never a new failure
        return type(exc).__name__


def _check_words(exc: BaseException) -> str:
    """One sentence for a live check that failed, from the router's one
    reading of a failure (``failure_reason``). Never raises."""
    try:
        from ...providers.router import failure_reason

        reason = failure_reason(exc)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 — wording only
        return CHECK_FAILED
    if reason == "unreachable":
        return "The model server could not be reached."
    if reason == "timeout":
        return "The model server did not answer in time."
    if reason == "interrupted":
        return "The model server stopped answering partway through."
    if reason.startswith("http "):
        return f"The model server answered with error {reason[5:]}."
    return CHECK_FAILED


def _history_rows(points: Any) -> list[dict[str, Any]]:
    """The sampler's ``(t, NodeMetrics)`` history as chart rows.

    Rates are DERIVED here rather than stored: the sampler retains raw counters
    and ``sampler.derive`` is the single place that knows a counter which went
    backwards means "the server restarted" (rates null + ``counter_reset``), not
    negative throughput. The first row has no window, so its rates are null —
    never zeros. ``t`` is the sampler's logical clock, not wall time.
    """
    try:
        from ...fleet.sampler import derive
    except Exception:  # noqa: BLE001 — a missing rate overlay beats a 500
        derive = None  # type: ignore[assignment]

    rows: list[dict[str, Any]] = []
    prev: tuple[Any, Any] | None = None
    for point in points or []:
        if not (isinstance(point, (tuple, list)) and len(point) == 2):
            continue  # unknown shape: skip the point rather than invent one
        raw_t, metrics = point
        cur = (raw_t, metrics)
        rates = None
        if prev is not None and derive is not None:
            try:
                rates = _dump(derive(prev, cur))
            except Exception:  # noqa: BLE001 — unknown rates, not zero rates
                rates = None
        rows.append(
            {
                "t": float(raw_t) if isinstance(raw_t, (int, float)) else None,
                "metrics": _dump(metrics),
                "rates": rates,
            }
        )
        prev = cur
    return rows


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _derive_id(registry, base_url: str, label: str) -> str:
    """A stable, readable node id from the label or the host:port, made unique
    against the nodes already registered (``spark-049d``, ``spark-049d-2``)."""
    from urllib.parse import urlparse

    base = _slug(label)
    if not base:
        parsed = urlparse(base_url if "//" in base_url else f"http://{base_url}")
        host = parsed.hostname or ""
        base = _slug(f"{host}-{parsed.port}" if parsed.port else host)
    base = base or "node"
    taken = {getattr(n, "id", "") for n in registry.nodes()}
    if base not in taken:
        return base
    for n in range(2, 100):
        if f"{base}-{n}" not in taken:
            return f"{base}-{n}"
    return f"{base}-{int(time.time())}"


def fleet_auth_kw(fleet: Any, node: Any) -> dict[str, Any]:
    """``{"headers": …}`` carrying *node*'s saved key for a probe or a
    detection (the gateway-key fix: ``FleetRegistry.headers_for``), or
    ``{}`` for a keyless node — the call is then exactly the old one.
    BLOCKING (a vault read): call it inside the worker thread. v1.438.0:
    lifted out of :func:`register` so chat's ``model_server_add`` probes the
    same way (``settings.records_connections``)."""
    lookup = getattr(fleet, "headers_for", None)
    if not callable(lookup):
        return {}
    try:
        headers = dict(lookup(node) or {})
    except Exception:  # noqa: BLE001 — probe without a key
        return {}
    return {"headers": headers} if headers else {}


#: Second review F7: the sentences a refused model server address gets.
ADDRESS_NOT_AN_ADDRESS = (
    "That is not a model server's address. Type it as it is shown, for example "
    "http://192.168.1.20:11434."
)
ADDRESS_HAS_A_NAME = (
    "Type the model server's address alone, with no name or password in it. "
    "Save its key separately."
)
ADDRESS_HAS_MORE = "Type the model server's address with nothing after it: no ? or # part."
KEY_WOULD_TRAVEL_UNENCRYPTED = (
    "This model server is outside your network and its address starts with "
    "http://, so its key would travel unencrypted. Use its https:// address "
    "to save a key for it."
)
ADDRESS_IS_METADATA = (
    "Cloud metadata and link-local addresses cannot be added or probed as model servers."
)
ADDRESS_IS_RESERVED_PORT = (
    "That local port is reserved by Iron Jarvis and cannot be used as a model server."
)
KEY_NAME_NOT_FOR_MODEL_SERVER = (
    "That secret name does not belong to a model server. Save the model server's "
    "key under an endpoint key name instead."
)

_FLEET_METADATA_HOSTS = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})


def _is_noncanonical_ipv4(host: str) -> bool:
    """True for hex/octal/integer/shorthand IPv4 spellings (C15-B4)."""
    if not host or ":" in host:
        return False
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for p in parts:
        if not p:
            return False
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", p) or p.isdigit():
            continue
        return False
    if len(parts) != 4:
        return True
    return any(
        p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0"))
        for p in parts
    )


def _is_metadata_or_link_local_ip(ip: Any) -> bool:
    import ipaddress

    imds_v6 = ipaddress.IPv6Address("fd00:ec2::254")
    alibaba_v4 = ipaddress.IPv4Address("100.100.100.200")
    unspec_v6 = ipaddress.IPv6Address("::")
    loopback_v6 = ipaddress.IPv6Address("::1")
    ipv4_compat = ipaddress.IPv6Network("::/96")
    siit_net = ipaddress.IPv6Network("::ffff:0:0:0/96")
    nat64_wk = ipaddress.IPv6Network("64:ff9b::/96")
    nat64_local = ipaddress.IPv6Network("64:ff9b:1::/48")
    this_net = ipaddress.IPv4Network("0.0.0.0/8")
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in ipv4_compat and ip not in (unspec_v6, loopback_v6))
            or ip in siit_net
            or ip in nat64_wk
            or ip in nat64_local
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for cand in candidates:
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or cand == imds_v6
            or cand == alibaba_v4
            or (isinstance(cand, ipaddress.IPv4Address) and cand in this_net)
        ):
            return True
    return False


def _is_metadata_or_link_local_host(host: str) -> bool:
    """True for cloud IMDS hosts, link-local ranges (``169.254.0.0/16``,
    ``fe80::/10``), ``fd00:ec2::254``, ``100.100.100.200``, Windows
    ``.ipv6-literal.net``, IPv6-transition encodings of link-local/IMDS/
    unspecified IPv4, unspecified/multicast, or non-canonical IPv4 literals
    (C15-B4, C17-B4)."""
    import ipaddress

    h = (host or "").strip().rstrip(".").lower()
    if not h:
        return True
    if (
        h in _FLEET_METADATA_HOSTS
        or h == "ipv6-literal.net"
        or h.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
    ):
        return True
    if _is_noncanonical_ipv4(h):
        return True
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    return _is_metadata_or_link_local_ip(ip)


def _resolves_to_metadata_or_link_local(host: str) -> bool:
    """DNS-rebinding IMDS guard for ``model_server_address_problem`` (C17-B4).
    Respects pytest's ``no_network`` DNS guard and skips literal/loopback
    spellings already checked offline."""
    import ipaddress
    import socket

    h = (host or "").strip().rstrip(".").lower()
    if not h or h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost"):
        return False
    bare = h.split("%", 1)[0] if ":" in h else h
    try:
        ipaddress.ip_address(bare)
        return False
    except ValueError:
        pass
    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    if mod.endswith(".no_network") or mod == "no_network":
        return False
    try:
        infos = socket.getaddrinfo(h, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return True
        if _is_metadata_or_link_local_ip(ip):
            return True
    return False


def _api_key_name_or_400(key_name: Any, *, existing: str = "") -> str:
    """Validate that a caller-supplied ``api_key_name`` belongs to model-server /
    fleet / peer key scope (C15-B4)."""
    from ...fleet.endpoint_auth import is_fleet_key_name

    raw = str(key_name or "").strip()
    if not raw:
        return ""
    if existing and raw == existing:
        return raw
    if not is_fleet_key_name(raw):
        raise HTTPException(status_code=400, detail=KEY_NAME_NOT_FOR_MODEL_SERVER)
    return raw


def model_server_address_problem(base_url: str, *, keyed: bool = False) -> str:
    """Why a model server address cannot be saved (or probed), in one plain
    sentence, or ``""`` (second review F7). The rules
    ``peers.store.normalize_address`` applies to a computer's address that
    also fit a model server's (whose address may carry a path such as
    ``/v1``): no backslash or control character, no name or password, no
    query string or fragment. With *keyed* (a key is saved for it), a plain
    http address must be on this network (``egress.private_host``): https to
    any host, and http on this network, are accepted as before. An address
    the parser cannot read is left to the probe's own answer, as before."""
    from urllib.parse import urlsplit

    text = (base_url or "").strip()
    if not text:
        return ADDRESS_NOT_AN_ADDRESS
    if "\\" in text or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in text):
        return ADDRESS_NOT_AN_ADDRESS
    if "://" not in text:
        # Reject non-http/https schemes without "://" (e.g. "file:/etc/passwd",
        # "javascript:alert(1)") while keeping bare "host:port[/path]" and IPv6
        # literals "[::1]:11434" valid.
        head = text.split("/", 1)[0]
        if ":" in head and not head.startswith("["):
            prefix, rest = head.split(":", 1)
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*$", prefix) and not rest.isdigit():
                return ADDRESS_NOT_AN_ADDRESS
    try:
        parts = urlsplit(text if "://" in text else f"http://{text}")
        has_name = parts.username is not None or parts.password is not None
    except ValueError:
        return ADDRESS_NOT_AN_ADDRESS
    if parts.scheme.lower() not in ("http", "https"):
        return ADDRESS_NOT_AN_ADDRESS
    if has_name or "@" in parts.netloc:
        return ADDRESS_HAS_A_NAME
    try:
        _ = parts.port
        host = parts.hostname
    except ValueError:
        return ADDRESS_NOT_AN_ADDRESS
    if not host:
        return ADDRESS_NOT_AN_ADDRESS
    if _is_metadata_or_link_local_host(host) or _resolves_to_metadata_or_link_local(host):
        return ADDRESS_IS_METADATA
    from ...fleet.probes import _is_reserved_control_target, _probe_dns_is_custom_stub

    if _is_reserved_control_target(text, resolve_dns=_probe_dns_is_custom_stub()):
        return ADDRESS_IS_RESERVED_PORT
    if parts.query or parts.fragment or "?" in text or "#" in text:
        return ADDRESS_HAS_MORE
    if keyed and key_would_travel_unencrypted(text):
        return KEY_WOULD_TRAVEL_UNENCRYPTED
    return ""


def key_would_travel_unencrypted(base_url: str) -> bool:
    """True when a key sent to *base_url* would cross a network that is not
    the user's own in clear text: a plain http address (or one typed with no
    scheme, which is read as http) whose host is not on this network
    (``egress.private_host``). Never raises; an unreadable address is not
    judged here."""
    from urllib.parse import urlsplit

    from ...providers.egress import private_host

    text = (base_url or "").strip()
    if not text:
        return False
    try:
        scheme = urlsplit(text if "://" in text else f"http://{text}").scheme.lower()
    except ValueError:
        return False
    return scheme == "http" and not private_host(text)


def _address_or_400(base_url: str, *, keyed: bool) -> None:
    problem = model_server_address_problem(base_url, keyed=keyed)
    if problem:
        raise HTTPException(status_code=400, detail=problem)


def _shown_address(url: Any) -> Any:
    """An address as ``GET /fleet`` shows it: a name and password a server
    saved before second review F7 carried are hidden (``http://***@host``).
    The saved address itself is never rewritten. Never raises."""
    if not isinstance(url, str) or "@" not in url:
        return url
    try:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(url)
        if "@" not in parts.netloc:
            return url
        host = parts.netloc.rsplit("@", 1)[1]
        return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))
    except Exception:  # noqa: BLE001 — hide it all rather than show a password
        return "***"


async def add_fleet_node(d: Any, body: "FleetNodeBody") -> dict[str, Any]:
    """Add a node: detect what it is, probe it once, persist it.

    A failed probe still SAVES the node — a box that happens to be asleep
    is still part of the fleet — and returns its honest snapshot.
    """
    from ...fleet.models import KIND_RULES, FleetNode
    from ...fleet.probes import detect_kind, probe_node
    from ...fleet.registry import validate_max_streams, validate_model_streams

    base_url = (body.base_url or "").strip()
    if not base_url:
        raise HTTPException(status_code=400, detail="base_url is required")
    # C15-B4: refuse arbitrary vault secret names before any probe/request.
    api_key_name = _api_key_name_or_400(body.api_key_name)
    # Second review F7 + C15-B4 + C17-B4: refused before anything is asked of the address
    # (offloaded so DNS-rebinding checks never block the async event loop).
    await asyncio.to_thread(_address_or_400, base_url, keyed=bool(api_key_name))
    protocol = _protocol_or_400(body.protocol or "openai", base_url) or "openai"
    try:
        max_streams = validate_max_streams(body.max_streams)
        model_streams = validate_model_streams(body.model_streams)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=plain_failure("That stream limit is not valid.", exc),
        ) from None

    # The gateway-key fix: detection is asked WITH the key the node is
    # being saved with, so a keyed gateway is read as what it is.
    unsaved = FleetNode(
        id="new",
        base_url=base_url,
        api_key_name=(body.api_key_name or "").strip(),
        protocol=protocol,
    )
    kind, _reason = await asyncio.to_thread(
        lambda: detect_kind(base_url, **fleet_auth_kw(d.fleet, unsaved))
    )
    node = FleetNode(
        id=(body.id or "").strip() or _derive_id(d.fleet, base_url, body.label),
        label=(body.label or "").strip(),
        base_url=base_url,
        kind=kind,
        kind_detected_at=time.time(),
        # 43-c (third review): asked under this version's rules, so the
        # background check does not ask it again.
        kind_rules=KIND_RULES,
        source="user",
        api_key_name=(body.api_key_name or "").strip(),
        routable=bool(body.routable),
        default_model=(body.default_model or "").strip(),
        protocol=protocol,
        max_streams=max_streams,
        model_streams=model_streams,
    )
    try:
        node = (await asyncio.to_thread(d.fleet.add, node)) or node
    except ValueError as exc:  # invalid/duplicate id — surface the reason
        raise HTTPException(status_code=400, detail=plain_failure("That model server could not be added.", exc))
    # A routable node becomes a provider NOW, not on the next boot —
    # register_providers is idempotent over the whole routable set.
    if node.routable:
        try:
            await asyncio.to_thread(d.fleet.register_providers, d.platform.providers)
        except Exception:  # noqa: BLE001 — registration can't fail the add
            pass
    _catalog_changed(node.id)

    snapshot, children = await asyncio.to_thread(
        lambda: probe_node(node, **fleet_auth_kw(d.fleet, node))
    )
    if children:
        # A LiteLLM proxy names its own backends; adopt them so the fleet
        # shows the real topology instead of one opaque box.
        try:
            await asyncio.to_thread(d.fleet.absorb_children, node.id, children)
        except Exception:  # noqa: BLE001 — a bad child can't fail the add
            pass
    # v1.329.0: that probe is a REAL reading, so the sampler keeps it and
    # GET /fleet shows the new node filled in at once (children were
    # adopted just above, so none are handed over twice). Then make sure
    # the loop runs: it is only started at boot when a node already
    # existed, so the first endpoint on a fresh install was never sampled
    # again. Both best-effort; neither can fail the add.
    record = getattr(getattr(d, "fleet_sampler", None), "record", None)
    if callable(record):
        try:
            record(node, snapshot, [])
        except Exception:  # noqa: BLE001 — telemetry never fails the add
            pass
    rearm = (getattr(d, "_live_rearm", None) or {}).get("fleet")
    if callable(rearm):
        try:
            rearm()
        except Exception:  # noqa: BLE001
            pass
    snap_dump = _with_stream_fields(_dump(snapshot), snapshot)
    return {
        "node": _dump(node),
        "snapshot": snap_dump,
        "children": [_dump(c) for c in children],
    }


def delete_fleet_node(d: Any, node_id: str) -> dict[str, Any]:
    """Remove an endpoint, including the two config-seeded slots (v1.100.0).

    Those two used to be refused with "managed in Settings", which pinned a
    dead endpoint to the page forever after moving off it (Ollama → vLLM).
    They're DERIVED from ``ollama_base_url`` / ``custom_base_url``, so
    clearing those keys is the removal — and the response reports exactly
    which keys were cleared rather than doing it silently, because it also
    retires the matching top-level provider.
    """
    if d.fleet.get(node_id) is None:
        raise HTTPException(status_code=404, detail="unknown node")
    # v1.330.0: what goes with it (a proxy's children), read BEFORE the
    # removal empties the registry's list.
    family = getattr(d.fleet, "family", None)
    gone = family(node_id) if callable(family) else [node_id]
    from ...fleet.registry import ChildNodeError
    from .. import default_replacement as _default

    # v1.449.0 (readiness Wave C, item 24): a server that holds the DEFAULT
    # model hands the default on BEFORE it goes — to another connected
    # model, else the demo with a warning — so no chat is left pointing at
    # a name that no longer answers. A child's refusal below comes first in
    # effect: nothing is re-pointed for a removal that will not happen.
    default_replaced = None
    child_refusal = getattr(d.fleet, "child_refusal", None)
    will_remove = not (callable(child_refusal) and child_refusal(d.fleet.get(node_id)))
    if will_remove:
        default_replaced = _default.apply(d, _default.names_for_node(d, node_id), actor="model_server_remove")

    try:
        cleared = d.fleet.remove(node_id)
    except ChildNodeError as exc:
        # A model a proxy reports comes back on the next sampling pass;
        # never answer ok for a removal that did not happen.
        raise HTTPException(status_code=409, detail=str(exc))
    _forget_readings(getattr(d, "fleet_sampler", None), gone)
    # No ghost providers: drop the factory too (reachable() also answers
    # False for deleted fleet ids — belt and suspenders).
    for name in (f"fleet-{node_id}", node_id if cleared else ""):
        if not name:
            continue
        try:
            d.platform.providers.unregister(name)
        except Exception:  # noqa: BLE001
            pass
    _catalog_changed(node_id)
    out: dict[str, Any] = {"ok": True, "cleared_settings": cleared}
    if default_replaced is not None:
        # Additive, and only when something moved: a removal that touched no
        # default answers exactly what it always did.
        out["default_replaced"] = default_replaced
    return out


def register(app: FastAPI, d) -> None:
    """Attach the /fleet routes to *app*; ``d`` is the create_app deps object."""

    @app.get("/fleet/default-after-removal")
    def fleet_default_after_removal(leaving: str = "") -> dict[str, Any]:
        """v1.449.0 (readiness Wave C, item 24): what removing the named
        providers (``leaving`` = a comma-separated list: ``fleet-<id>``, a
        slot's name, an account's provider) would do to the DEFAULT model —
        the words the dashboard's confirm shows BEFORE the press. A Fleet
        node id alone (``<id>``) counts as every name that node answers
        under. Reads cached answers only; never fails a page."""
        from .. import default_replacement as _default

        names: set[str] = set()
        for raw in (leaving or "").split(","):
            name = raw.strip()
            if not name:
                continue
            node_id = name[len("fleet-"):] if name.startswith("fleet-") else name
            if d.fleet.get(node_id) is not None:
                names |= _default.names_for_node(d, node_id)
            else:
                # An account's own name: it leaves only when nothing else
                # serves it (a keyless API name its CLI still serves stays).
                names |= _default.names_for_disconnect(d, name)
        return _default.preview(d, names)

    def _node_or_404(node_id: str):
        node = d.fleet.get(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail="unknown node")
        return node

    def _refuse_child(node) -> None:
        """409 for a model a proxy reports (v1.330.0), in the sentence the
        remove route uses. Asked BEFORE any probe or write: an edit, a
        re-detect or a verify result used to be saved as a top-level row, so
        ``GET /fleet`` listed the model twice and the copy outlived its proxy."""
        refusal_for = getattr(d.fleet, "child_refusal", None)
        refusal = refusal_for(node) if callable(refusal_for) else ""
        if refusal:
            raise HTTPException(status_code=409, detail=refusal)

    def _record_check(node_id: str, model: str, *, default: "bool | None", **flags: Any) -> None:
        """Save one live check (v1.424.0, D8) — per MODEL through the
        registry's ``record_check`` (the node's own flags too, only for its
        default model). A registry without it (an older stand-in) gets the
        node-wide write every check made before v1.424.0."""
        record = getattr(d.fleet, "record_check", None)
        if callable(record):
            record(node_id, model, at=time.time(), default=default, **flags)
        else:
            d.fleet.update(node_id, verified_at=time.time(), **flags)
        # v1.424.0 review: the check must reach the ROUTER. Every ``fleet-*``
        # factory closes over the node object it was registered with, so the
        # adapter a turn builds kept reading the node as it was BEFORE this
        # check (until a restart) — the page said "tools ✓" and turns still
        # ran text-only. Re-registering (idempotent, in memory, what an edit
        # of the node already does) hands the router the node as saved.
        try:
            d.fleet.register_providers(d.platform.providers)
        except Exception:  # noqa: BLE001 — the check is saved; routing catches up on the next edit
            pass

    def _target_tool_use(provider: str, model: str, node: Any) -> "bool | None":
        """The coding-route TARGET model's own tool answer (v1.424.0, D8);
        the node's one flag when the registry cannot answer per model."""
        fn = getattr(d.fleet, "model_capability", None)
        if callable(fn):
            try:
                return fn(provider, model).get("tool_use")
            except Exception:  # noqa: BLE001 — not known
                return None
        return getattr(node, "tool_use", None) if node is not None else None

    def _code_route_view() -> dict[str, Any]:
        """Code-routing config + what it RESOLVES to right now.

        ``why`` is plain English because this answers a user question ("is my
        coding work going to the local box?"), and every field it reports is
        read live — a target pointing at a deleted node says so instead of
        looking configured.

        v1.514.0 (second review F2): it says what the orchestrator DOES, from
        the same decision (``providers.router.code_route_target``) and the
        same kinds of work (``code_task_classes``): which agents with no
        model of their own go where, that a target which is not available
        refuses those runs, and, when the setting is on but cannot apply,
        that it is NOT in effect and why (``in_effect``).
        """
        from ...providers import egress as _egress
        from ...providers.router import (
            CODE_ROUTE_NONE,
            CODE_ROUTE_PLACE,
            CODE_ROUTE_REFUSE,
            code_route_target,
            code_task_classes,
        )

        cfg = d.platform.config
        mgr = getattr(d.platform, "providers", None)
        enabled = bool(getattr(cfg, "fleet_code_route_enabled", False))
        target = (getattr(cfg, "fleet_code_target", "") or "").strip()
        classes = code_task_classes(cfg)
        route = code_route_target(cfg, mgr)
        provider, model = route.provider, route.model

        available: bool | None = None
        circuit = "unknown"
        tool_use: bool | None = None
        in_effect = route.kind != CODE_ROUTE_NONE and bool(classes)
        if route.kind != CODE_ROUTE_NONE:
            available = route.kind != CODE_ROUTE_REFUSE
            health = getattr(getattr(d.platform, "router", None), "health", None)
            if health is not None:
                try:
                    circuit = "open" if health.is_open(provider) else "closed"
                except Exception:  # noqa: BLE001
                    circuit = "unknown"
            # v1.424.0 (D8): the TARGET MODEL's own answer (a live check of
            # it, its server's statement, the node record for its default
            # model) — the node's one flag spoke for every model behind it.
            node = _node_for_provider(provider)
            tool_use = _target_tool_use(provider, model, node) if node is not None else None

        name = _egress.friendly_name(provider, mgr) if provider else ""
        shown = f"{name} ({model})" if model else name
        who = _code_agents_words(classes)
        own = "so each run keeps its own model"
        if not enabled:
            why = "code routing is off"
        elif route.reason == "no_target":
            why = f"Not in effect: no model server is chosen for coding work, {own}."
        elif route.reason == "unparsed":
            why = f"Not in effect: {target} is not written as server:model, {own}."
        elif route.reason == "not_a_server":
            why = f"Not in effect: {provider} is not one of your model servers, {own}."
        elif not classes:
            why = (
                "Not in effect: none of the kinds of coding work listed is a kind"
                f" of agent, {own}."
            )
        elif route.kind == CODE_ROUTE_REFUSE:
            why = (
                f"{who} with no model of their own are set to use {shown}, which"
                " is not currently available, so those runs are refused until it"
                f" is back. Change this in {CODE_ROUTE_PLACE}."
            )
        else:
            why = f"{who} with no model of their own use {shown}."
            if circuit == "open":
                why += (
                    " It failed several times in a row, so those runs are refused"
                    " until it recovers."
                )
            elif tool_use is False:
                why += f" {model or name} can't call tools, so coding work would fail."
            elif tool_use is None:
                why += (
                    f" Its tool use is unverified for {model}."
                    if model else " Its tool use is unverified."
                )

        return {
            "enabled": enabled,
            "target": target,
            "task_classes": classes,
            "in_effect": bool(enabled and in_effect),
            "effective": {
                "provider": provider,
                "model": model,
                "available": available,
                "circuit": circuit,
                "tool_use": tool_use,
                "why": why,
            },
        }

    def _code_agents_words(classes: list[str]) -> str:
        """"Builder, maintainer and reviewer agents": the kinds of work the
        setting takes, as a sentence's subject."""
        names = [c.strip() for c in classes if c.strip()]
        if not names:
            return "Coding agents"
        text = names[0] if len(names) == 1 else (
            ", ".join(names[:-1]) + " and " + names[-1]
        )
        return text[:1].upper() + text[1:] + " agents"

    def _auth_kw(node) -> dict[str, Any]:
        return fleet_auth_kw(d.fleet, node)

    def _node_for_provider(provider: str):
        """The routable node a provider name refers to (``fleet-<id>``, or the
        bare id). ``None`` when nothing routable matches."""
        want = (provider or "").strip()
        if not want:
            return None
        for node in d.fleet.routable_nodes():
            nid = getattr(node, "id", "")
            if want in (f"fleet-{nid}", nid):
                return node
        return None

    # --- read: served from the sampler, no network ------------------------

    @app.get("/fleet")
    def fleet_overview() -> dict[str, Any]:
        """Every node's LAST snapshot + sampler state + code routing.

        Zero network in the handler — ``touch()`` just tells the sampler a
        human is watching so it speeds up to the active cadence. THIS ROUTE
        NEVER RAISES: the dashboard polls it continuously, so a fault anywhere
        in the fleet stack degrades to an empty list plus one plain sentence
        (``error``) and the program's own words (``error_detail``, under
        Details; second review F13) rather than breaking the page.
        """
        try:
            sampler = d.fleet_sampler
            sampler.touch()
            return {
                "nodes": _node_rows(sampler, getattr(d, "fleet", None)),
                "sampling": sampler.status(),
                "code_route": _code_route_view(),
                "error": "",
                "error_detail": "",
            }
        except Exception as exc:  # noqa: BLE001 — a fleet fault can't break polling
            return {
                "nodes": [],
                "sampling": {},
                "code_route": {},
                "error": _read_failed_words(exc),
                "error_detail": _program_words(exc),
            }

    @app.get("/fleet/snapshot")
    async def fleet_snapshot(refresh: int = 0) -> dict[str, Any]:
        """Same shape as ``GET /fleet``; ``refresh=1`` forces ONE synchronous
        sampling pass first (in a thread — probing four hosts must never block
        the event loop). Also never raises.

        Second review F8: the pass is FORCED (``sample_once(force=True)``),
        so a server serving a backoff penalty (up to ten minutes) is asked
        again: the Refresh button means what it says, and a server that came
        back is usable at once."""
        try:
            sampler = d.fleet_sampler
            if refresh:
                await asyncio.to_thread(sampler.sample_once, force=True)
            sampler.touch()
            return {
                "nodes": _node_rows(sampler, getattr(d, "fleet", None)),
                "sampling": sampler.status(),
                "code_route": _code_route_view(),
                "error": "",
                "error_detail": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "nodes": [],
                "sampling": {},
                "code_route": {},
                "error": _read_failed_words(exc),
                "error_detail": _program_words(exc),
            }

    @app.get("/fleet/nodes/{node_id}/history")
    def fleet_history(node_id: str, limit: int = 240) -> dict[str, Any]:
        """The retained telemetry series for one node (sparklines).

        ``truncated`` is honest about the window being clipped, so a chart can
        say "last 240 samples" instead of implying it has the whole history.
        Rows are built over the FULL series and clipped afterwards, so the
        oldest row in the window keeps the rates derived from the point before
        it instead of starting the chart with a null.
        """
        _node_or_404(node_id)
        try:
            limit = max(1, min(int(limit), 5000))
        except (TypeError, ValueError):
            limit = 240
        rows = _history_rows(d.fleet_sampler.series(node_id))
        truncated = len(rows) > limit
        return {
            "node_id": node_id,
            "samples": rows[-limit:],
            "truncated": truncated,
        }

    # --- write: explicit user actions, network allowed --------------------

    @app.post("/fleet/nodes")
    async def fleet_add_node(body: FleetNodeBody) -> dict[str, Any]:
        """Add a node (:func:`add_fleet_node` — chat's ``model_server_add``
        calls the same body)."""
        return await add_fleet_node(d, body)

    @app.patch("/fleet/nodes/{node_id}")
    def fleet_patch_node(node_id: str, body: FleetNodePatch) -> dict[str, Any]:
        """Edit a node. Only the fields actually sent are written. A model a
        proxy reports is refused (409): it is the proxy's, not ours to edit."""
        from ...fleet.registry import (
            effective_max_streams,
            validate_max_streams,
            validate_model_streams,
        )

        current = _node_or_404(node_id)
        _refuse_child(current)
        fields = {k: v for k, v in body.model_dump().items() if v is not None}
        provided = getattr(body, "model_fields_set", set()) or set()
        if "max_streams" in provided:
            try:
                fields["max_streams"] = validate_max_streams(body.max_streams)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=plain_failure("That stream limit is not valid.", exc),
                ) from None
        if "model_streams" in provided:
            try:
                fields["model_streams"] = validate_model_streams(body.model_streams)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=plain_failure("Those per-model stream limits are not valid.", exc),
                ) from None
        url_changed = False
        if "base_url" in fields:
            new_url = str(fields["base_url"]).strip()
            if not new_url:
                raise HTTPException(status_code=400, detail="base_url is required")
            effective_key = (
                fields["api_key_name"]
                if "api_key_name" in fields
                else (getattr(current, "api_key_name", "") or "")
            )
            _address_or_400(new_url, keyed=bool(str(effective_key).strip()))
            fields["base_url"] = new_url
            url_changed = new_url != (getattr(current, "base_url", "") or "").strip()
        effective_url = (
            str(fields["base_url"])
            if "base_url" in fields
            else (getattr(current, "base_url", "") or "")
        )
        if "protocol" in fields:
            fields["protocol"] = _protocol_or_400(fields["protocol"], effective_url)
        elif url_changed and getattr(current, "protocol", "openai") == "anthropic":
            _protocol_or_400("anthropic", effective_url)
        if "api_key_name" in fields:
            fields["api_key_name"] = _api_key_name_or_400(
                fields["api_key_name"],
                existing=str(getattr(current, "api_key_name", "") or "").strip(),
            )
        if str(fields.get("api_key_name") or "").strip():
            # Second review F7: a key saved for a plain http server outside
            # this network would travel unencrypted. Only the key rule: the
            # saved address itself is not re-judged by an edit (except IMDS).
            if key_would_travel_unencrypted(effective_url):
                raise HTTPException(status_code=400, detail=KEY_WOULD_TRAVEL_UNENCRYPTED)
            from urllib.parse import urlsplit

            try:
                eff_host = urlsplit(
                    effective_url if "://" in effective_url else f"http://{effective_url}"
                ).hostname or ""
            except ValueError:
                eff_host = ""
            if eff_host and (
                _is_metadata_or_link_local_host(eff_host)
                or _resolves_to_metadata_or_link_local(eff_host)
            ):
                raise HTTPException(status_code=400, detail=ADDRESS_IS_METADATA)

        def _patch_response(node_obj: Any) -> dict[str, Any]:
            sampler = getattr(d, "fleet_sampler", None)
            latest_fn = getattr(sampler, "latest", None)
            snap = latest_fn(node_id) if callable(latest_fn) else None
            default_model = str(getattr(node_obj, "default_model", "") or "").strip() if node_obj is not None else ""
            cap, source = effective_max_streams(
                node_obj,
                model=default_model,
                snapshot=snap,
                is_local=_is_local_node(node_obj),
            )
            return {
                "node": _dump(node_obj),
                "effective_max_streams": cap,
                "effective_max_streams_source": source,
            }

        if not fields:
            return _patch_response(d.fleet.get(node_id))
        family_fn = getattr(d.fleet, "family", None)
        gone = family_fn(node_id) if (url_changed and callable(family_fn)) else [node_id]
        if url_changed:
            fields["kind_detected_at"] = 0.0
            fields["kind_rules"] = 0
            if node_id != "ollama":
                fields["kind"] = "unknown"
        seed_keys = getattr(d.fleet, "_SEED_KEYS", {})
        seed_url_key = (
            seed_keys[node_id][0]
            if (url_changed and getattr(current, "source", "") == "config" and node_id in seed_keys)
            else ""
        )
        if seed_url_key:
            # Persist config-seeded URL edits through THE one settings writer
            # so they record a ledger/Undo entry, emit config.changed, hold
            # ConfigWriter._lock, rearm fleet, and update local providers.
            from ...settings.writer import SettingError
            from .settings import config_writer

            try:
                config_writer(d).apply({seed_url_key: fields["base_url"]}, actor="model_server_edit")
            except SettingError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        from ...fleet.registry import ChildNodeError

        try:
            node = d.fleet.update(node_id, **fields)
        except ChildNodeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That model server could not be changed.", exc))
        # Keep the provider registry in step LIVE: a node flipped routable gets
        # its factory now; one flipped off is unregistered so the router can't
        # pick it again this session.
        final = node or d.fleet.get(node_id)
        if url_changed and final is not None:
            children_map = getattr(d.fleet, "_children", None)
            popped_kids = children_map.pop(node_id, []) if isinstance(children_map, dict) else []
            reachable_map = getattr(d.fleet, "_reachable", None)
            if isinstance(reachable_map, dict):
                for kid in popped_kids:
                    reachable_map.pop(getattr(kid, "id", ""), None)
                for gid in gone:
                    reachable_map.pop(gid, None)
                reachable_map.pop(node_id, None)
            if popped_kids and hasattr(d.fleet, "_revision"):
                d.fleet._revision += 1
            forget_metrics = getattr(getattr(d, "fleet_sampler", None), "forget_metrics", None)
            if callable(forget_metrics):
                try:
                    forget_metrics(final)
                except Exception:  # noqa: BLE001
                    pass
            _forget_readings(getattr(d, "fleet_sampler", None), gone)
            if getattr(final, "source", "") == "config" and not seed_url_key:
                try:
                    cfg = d.platform.config
                    d.platform.providers.configure_local(
                        ollama_base_url=cfg.ollama_base_url,
                        ollama_model=cfg.ollama_model,
                        custom_base_url=cfg.custom_base_url,
                        custom_model=cfg.custom_model,
                    )
                except Exception:  # noqa: BLE001 — registry sync can't fail the edit
                    pass
        try:
            if final is not None and final.routable:
                d.fleet.register_providers(d.platform.providers)
            elif final is not None and "routable" in fields:
                d.platform.providers.unregister(f"fleet-{node_id}")
        except Exception:  # noqa: BLE001 — registry sync can't fail the edit
            pass
        _catalog_changed(node_id)
        return _patch_response(final)

    @app.delete("/fleet/nodes/{node_id}")
    def fleet_delete_node(node_id: str) -> dict[str, Any]:
        """Remove an endpoint (:func:`delete_fleet_node` — chat's
        ``model_server_remove`` calls the same body)."""
        return delete_fleet_node(d, node_id)

    @app.post("/fleet/nodes/{node_id}/detect")
    async def fleet_detect_node(node_id: str) -> dict[str, Any]:
        """Re-run kind detection (a box that changed from Ollama to vLLM, or
        one that was asleep when it was added). Refused (409) for a model a
        proxy reports, before anything is probed."""
        node = _node_or_404(node_id)
        _refuse_child(node)
        from ...fleet.models import KIND_RULES
        from ...fleet.probes import detect_kind

        kind, reason = await asyncio.to_thread(
            lambda: detect_kind(node.base_url, **_auth_kw(node))
        )
        updated = await asyncio.to_thread(
            lambda: d.fleet.update(
                node_id, kind=kind, kind_detected_at=time.time(), kind_rules=KIND_RULES
            )
        )
        # The gateway-key review: a remembered "/metrics is not there" is
        # asked again after a Re-detect.
        forget = getattr(getattr(d, "fleet_sampler", None), "forget_metrics", None)
        if callable(forget):
            try:
                forget(node)
            except Exception:  # noqa: BLE001 — a memo is never worth a failed detect
                pass
        return {
            "node": _dump(updated or d.fleet.get(node_id)),
            "kind": kind,
            "reason": reason,
        }

    @app.post("/fleet/nodes/{node_id}/verify")
    async def fleet_verify_node(
        node_id: str, body: FleetVerifyBody | None = None
    ) -> dict[str, Any]:
        """LIVE tool-capability check: one tiny completion with a trivial tool.

        Servers advertise an OpenAI-compatible API and then silently drop
        ``tools`` — the only trustworthy answer is to ask. On a provider error
        we return ``tool_use: null`` and the verbatim error and record NOTHING:
        an unreachable node is an UNKNOWN capability, not a node that can't
        call tools. Recording a False here would permanently demote a box that
        was merely asleep.

        Refused (409) for a model a proxy reports, before anything is asked:
        its result would be saved as a top-level copy of the model (v1.330.0).
        """
        _refuse_child(_node_or_404(node_id))
        from ...providers.adapters.base import LLMMessage

        model = ((body.model if body else "") or "").strip()
        provider = f"fleet-{node_id}"
        try:
            adapter = d.platform.providers.get(provider, model or None)
            if getattr(adapter, "provider", "") == "mock":
                # The mock calls any tool it is offered, flawlessly. Recording
                # True off it would be a fabricated claim about real hardware.
                return {
                    "node": _dump(d.fleet.get(node_id)),
                    "tool_use": None,
                    "model": model,
                    "error": (
                        f"{provider} resolved to the demo model, so "
                        "nothing was actually asked of this node"
                    ),
                    "hint": "turn on Routable for this node so it registers as a provider",
                }
            resp = await adapter.complete(
                system="You are a connectivity check. Call the ping tool.",
                messages=[LLMMessage(role="user", content="Call the ping tool.")],
                tools=[_PING_TOOL],
            )
        except Exception as exc:  # noqa: BLE001 — unknown capability, not False
            hint = ""
            node = d.fleet.get(node_id)
            if node is not None and not getattr(node, "routable", False):
                hint = "turn on Routable for this node so it registers as a provider"
            # v1.355.0 integrate: did the SERVER answer (with an HTTP error —
            # a wrong model name, a refused key) or was it never reached?
            # The router's one reading of a failure (failure_reason) decides,
            # so the save note never says "could not reach" a server that
            # answered.
            from ...providers.router import failure_reason

            try:
                answered = failure_reason(exc).startswith("http ")
            except Exception:  # noqa: BLE001 — wording only
                answered = False
            return {
                "node": _dump(node),
                "tool_use": None,
                "model": model,
                # Second review F13 (E8): a sentence; the program's words
                # under Details.
                "error": plain_failure(_check_words(exc), exc),
                "error_detail": _program_words(exc),
                "hint": hint,
                "answered": answered,
            }

        # A response object with NO tool_calls attribute at all means we learned
        # nothing (an adapter shape we don't understand) — that is UNKNOWN, not
        # "cannot use tools". Persisting a hard False there would permanently
        # bar a capable node from tool work on the strength of a non-answer.
        if not hasattr(resp, "tool_calls"):
            return {
                "node": _dump(d.fleet.get(node_id)),
                "tool_use": None,
                "model": model,
                "error": "the reply carried no tool_calls field — capability unknown",
                "hint": "",
            }
        tool_use = bool(getattr(resp, "tool_calls", None))
        # v1.424.0 (D8): the answer is THIS model's (``model_caps``); it is
        # also the node's own flag only when this is the node's default
        # model — one model's check no longer speaks for every model behind
        # a gateway.
        asked = model or str(getattr(adapter, "model", "") or "")
        await asyncio.to_thread(
            lambda: _record_check(
                node_id, asked, default=None if model else True, tool_use=tool_use
            )
        )
        # The completion above proves the endpoint is REACHABLE right now —
        # record it, so availability agrees with what verify just observed.
        # (Previously a green "tools ✓" could still read unavailable until the
        # sampler's next pass — the two signals were decoupled.)
        try:
            await asyncio.to_thread(d.fleet.set_reachable, node_id, True)
        except Exception:  # noqa: BLE001 — telemetry sync never fails verify
            pass

        # VISION probe: a generated solid-red square + "name the dominant
        # color". Correct answer → vision True; wrong/empty → False (the model
        # answered but didn't SEE it); an ERROR → unknown, nothing recorded —
        # many text-only servers reject image content outright, but a
        # transport fault must not permanently brand a multimodal node blind.
        vision: bool | None = None
        vision_error = ""
        vision_error_detail = ""
        try:
            vresp = await adapter.complete(
                system="You are a vision connectivity check.",
                messages=[
                    LLMMessage(
                        role="user",
                        content=(
                            "Answer with ONE word: the dominant color of this image."
                        ),
                        images=[
                            {
                                "data_b64": _vision_probe_image_b64(),
                                "media_type": "image/jpeg",
                            }
                        ],
                    )
                ],
                tools=[],
            )
            answer = (getattr(vresp, "text", "") or "").strip().lower()
            vision = "red" in answer
        except Exception as exc:  # noqa: BLE001 — unknown capability, not False
            vision_error = plain_failure(VISION_CHECK_FAILED, exc)
            vision_error_detail = _program_words(exc)
        if vision is not None:
            await asyncio.to_thread(
                lambda: _record_check(
                    node_id, asked, default=None if model else True, vision=vision
                )
            )
        return {
            "node": _dump(d.fleet.get(node_id)),
            "tool_use": tool_use,
            "vision": vision,
            "vision_error": vision_error,
            "vision_error_detail": vision_error_detail,
            "model": asked,
            "error": "",
            "hint": "",
        }

    @app.post("/fleet/verify-all")
    async def fleet_verify_all() -> dict[str, Any]:
        """Probe EVERY local endpoint (user-added + the config ollama/custom
        slots) for tool + vision capability in one sweep — the Settings
        "verify all" button. Per-node results are honest and independent: an
        asleep box reports its error without hiding the others. Capabilities
        are recorded on the node records exactly as the single verify does."""
        from ...providers.adapters.base import LLMMessage

        sem = asyncio.Semaphore(4)

        async def probe(node) -> dict[str, Any]:
            provider = f"fleet-{node.id}"
            out: dict[str, Any] = {
                "id": node.id,
                "label": node.label or node.id,
                "provider": provider,
                "base_url": _shown_address(node.base_url),
                "routable": bool(node.routable),
                "tool_use": None,
                "vision": None,
                "error": "",
                "error_detail": "",
            }
            if not node.routable:
                out["error"] = "not routable — enable Routable to register it as a provider"
                return out
            async with sem:
                try:
                    adapter = d.platform.providers.get(provider, node.default_model or None)
                    if getattr(adapter, "provider", "") == "mock":
                        out["error"] = "resolved to the demo model — nothing was asked of this node"
                        return out
                    # Tool probe (same contract as the single verify).
                    tresp = await asyncio.wait_for(
                        adapter.complete(
                            system="You are a connectivity check. Call the ping tool.",
                            messages=[LLMMessage(role="user", content="Call the ping tool.")],
                            tools=[_PING_TOOL],
                        ),
                        timeout=90,
                    )
                    # v1.424.0 (D8): recorded for the model it asked.
                    asked = str(node.default_model or getattr(adapter, "model", "") or "")
                    out["model"] = asked
                    if hasattr(tresp, "tool_calls"):
                        out["tool_use"] = bool(tresp.tool_calls)
                        # It asked the node's DEFAULT model (none named).
                        await asyncio.to_thread(
                            lambda: _record_check(
                                node.id, asked, default=True, tool_use=out["tool_use"]
                            )
                        )
                    await asyncio.to_thread(d.fleet.set_reachable, node.id, True)
                    # Vision probe — same red-square contract as the single verify.
                    try:
                        vresp = await asyncio.wait_for(
                            adapter.complete(
                                system="You are a vision connectivity check.",
                                messages=[
                                    LLMMessage(
                                        role="user",
                                        content=(
                                            "Answer with ONE word: the dominant "
                                            "color of this image."
                                        ),
                                        images=[
                                            {
                                                "data_b64": _vision_probe_image_b64(),
                                                "media_type": "image/jpeg",
                                            }
                                        ],
                                    )
                                ],
                                tools=[],
                            ),
                            timeout=90,
                        )
                        answer = (getattr(vresp, "text", "") or "").strip().lower()
                        out["vision"] = "red" in answer
                        await asyncio.to_thread(
                            lambda: _record_check(
                                node.id, asked, default=True, vision=out["vision"]
                            )
                        )
                    except Exception:  # noqa: BLE001 — vision unknown, tools stand
                        pass
                except Exception as exc:  # noqa: BLE001 — this node only
                    out["error"] = plain_failure(_check_words(exc), exc)
                    out["error_detail"] = _program_words(exc)
            return out

        # Next leaps 42-a: a server a paired computer shares is checked on
        # that computer, never from here (it would spend that computer's time).
        nodes = [n for n in d.fleet.nodes() if getattr(n, "source", "") != "peer"]
        results = await asyncio.gather(*(probe(n) for n in nodes))
        return {"results": list(results)}

    @app.post("/fleet/probe")
    async def fleet_probe(body: FleetProbeBody) -> dict[str, Any]:
        """Detect + probe an UNSAVED base_url for the add-node form.

        Probe-only: nothing is persisted. Always 200 (mirroring
        ``/connections/endpoints/models``) — an unreachable endpoint returns its
        honest snapshot with the error so the form can show it and still let
        the user save the node.
        """
        base_url = (body.base_url or "").strip()
        if not base_url:
            raise HTTPException(status_code=400, detail="base_url is required")
        # C15-B4: refuse arbitrary vault secret names before any probe/request.
        api_key_name = _api_key_name_or_400(body.api_key_name)
        # Second review F7 + C15-B4 + C17-B4: the add route's refusals, before the form's key
        # (``api_key_name``) is sent anywhere (offloaded so DNS never blocks the loop).
        await asyncio.to_thread(_address_or_400, base_url, keyed=bool(api_key_name))
        try:
            from ...fleet.models import FleetNode
            from ...fleet.probes import detect_kind, probe_node

            # The gateway-key fix: an unsaved address is asked with the key
            # the form names (api_key_name), the same lookup a saved node uses.
            unsaved = FleetNode(
                id="probe", base_url=base_url, api_key_name=(body.api_key_name or "").strip()
            )
            kind, reason = await asyncio.to_thread(
                lambda: detect_kind(base_url, **_auth_kw(unsaved))
            )
            node = unsaved.model_copy(update={"kind": kind})
            snapshot, children = await asyncio.to_thread(
                lambda: probe_node(node, **_auth_kw(node))
            )
        except Exception as exc:  # noqa: BLE001 — an odd server can't 500 the form
            return {
                "kind": "unknown",
                "reason": "",
                "snapshot": None,
                "children": [],
                "error": plain_failure(PROBE_FAILED, exc),
                "error_detail": _program_words(exc),
            }
        return {
            "kind": kind,
            "reason": reason,
            "snapshot": _dump(snapshot),
            "children": [_dump(c) for c in children],
            "error": "",
            "error_detail": "",
        }

    # --- attribution + savings --------------------------------------------

    @app.get("/fleet/usage")
    def fleet_usage(days: int = 30) -> dict[str, Any]:
        """Local-vs-cloud token attribution and an ESTIMATED avoided spend.

        Rides the existing usage rollup (no new store): ``by_model`` rows whose
        provider is a fleet node (or the two legacy local slots) are LOCAL and
        cost nothing; everything else is cloud. Since v1.514.0 (second review
        F9) each row is judged per MODEL (``usage_view.usage_row_is_local``):
        a name the user's own proxy passes on to a cloud service is cloud,
        adds nothing to the avoided spend, and is counted in
        ``cloud_cost_unknown_tokens`` when no price is known. The saving is what those local
        tokens WOULD have cost on a named baseline model — the response always
        carries ``comparison_provider``/``comparison_model``/``basis`` so the
        UI can never present a bare, unattributed savings number.
        """
        from ...eval.pricing import cost_for
        from ...providers.routing import parse_pm

        try:
            days = max(1, min(int(days), 3650))
        except (TypeError, ValueError):
            days = 30

        cfg = d.platform.config
        baseline = (getattr(cfg, "fleet_savings_baseline", "") or "").strip()
        pm = parse_pm(baseline) if baseline else None
        if not pm or not pm[1]:
            # A provider with no model prices at $0 — that would read as "you
            # saved nothing" rather than "your baseline is misconfigured".
            pm = parse_pm(_DEFAULT_BASELINE)
        comparison_provider, comparison_model = pm

        # The MERGED view, not the raw rollup (v1.102.0). This route used to call
        # usage_summary() directly and so never saw the OpenCode sessions /usage
        # has folded in since v1.94.0 — measured live, it reported 141,623 local
        # tokens against a true 53,994,582, which reads as "my hardware is idle"
        # when it is doing almost all the work.
        from ...eval import usage_view as _usage_view
        from ...eval.usage_view import is_local_provider

        summary = _usage_view.merged_usage(d.platform, days) or {}
        labels = {getattr(n, "id", ""): getattr(n, "label", "") for n in d.fleet.nodes()}
        live_ids = set(labels)
        manager = getattr(d.platform, "providers", None)

        by_node: dict[str, dict[str, Any]] = {}
        local_tokens = cloud_tokens = cloud_cost_unknown_tokens = 0
        cloud_cost_usd = est_avoided_usd = 0.0
        for row in summary.get("by_model") or []:
            provider = str(row.get("provider") or "")
            in_tok = int(row.get("input_tokens") or 0)
            out_tok = int(row.get("output_tokens") or 0)
            # v1.514.0 (second review F9): judged per MODEL. A name the
            # user's own model proxy passes on to a cloud service was billed:
            # cloud, never "local", never avoided spend.
            is_local = _usage_view.usage_row_is_local(
                provider, str(row.get("model") or ""), manager
            )
            if not is_local:
                cloud_tokens += in_tok + out_tok
                cost = float(row.get("cost_usd") or 0.0)
                # v1.300.0: a subscription's list-price EQUIVALENT (the row
                # carries `list_price_equivalent`) is not cloud SPEND — the
                # tokens count, the dollars do not.
                if not row.get("list_price_equivalent"):
                    cloud_cost_usd += cost
                # Sent on by one of the user's own servers at a price nobody
                # knows: said as not known, never as $0.
                if is_local_provider(provider) and cost <= 0.0:
                    cloud_cost_unknown_tokens += in_tok + out_tok
                continue
            local_tokens += in_tok + out_tok
            avoided = cost_for(comparison_provider, comparison_model, in_tok, out_tok)
            est_avoided_usd += avoided
            node_id = provider[len("fleet-"):] if provider.startswith("fleet-") else provider
            # THREE kinds of row, and conflating them misleads:
            #   1. a live fleet node          -> its registry label
            #   2. an endpoint the user REMOVED, whose usage history outlives it
            #      -> say "(removed)"; it used to render with an EMPTY label,
            #         i.e. a nameless endpoint they had already deleted
            #   3. an EXTERNAL source that was never a fleet node at all
            #      (opencode/*, pi/*) -> name it for what it is. Marking this
            #         "removed" would invent a deletion that never happened.
            external = node_id.startswith(("opencode/", "pi/"))
            retired = not external and node_id not in live_ids
            if external:
                src_name = "OpenCode" if node_id.startswith("opencode/") else "Pi"
                label = f"{src_name} · {node_id.split('/', 1)[1]}"
            else:
                label = labels.get(node_id) or (
                    f"{node_id} (removed)" if retired else node_id
                )
            entry = by_node.setdefault(
                node_id,
                {
                    "node_id": node_id,
                    "label": label,
                    "retired": retired,
                    "external": external,
                    "provider": provider,
                    "models": [],
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "runs": 0,
                    "est_avoided_usd": 0.0,
                },
            )
            # Historical: models this endpoint HAS run, not what it serves now.
            # The live catalogue comes from probing (snapshot.models); conflating
            # the two is why a one-off gemma run looked like a current model.
            model = str(row.get("model") or "")
            if model and model not in entry["models"]:
                entry["models"].append(model)
            entry["input_tokens"] += in_tok
            entry["output_tokens"] += out_tok
            entry["runs"] += int(row.get("runs") or 0)
            entry["est_avoided_usd"] += avoided

        # Is the baseline actually PRICED? cost_for returns 0.0 for a model it
        # doesn't know, so an unpriced baseline would render "$0.00 avoided" —
        # indistinguishable from "your local hardware saved you nothing". Probe
        # it once with a fixed nonzero token count; unpriced => report null and
        # say why, never a fabricated zero.
        baseline_priced = (
            cost_for(comparison_provider, comparison_model, 1_000_000, 1_000_000) > 0
        )
        return {
            "days": days,
            "by_node": sorted(
                by_node.values(), key=lambda e: e["est_avoided_usd"], reverse=True
            ),
            "local_tokens": local_tokens,
            "cloud_tokens": cloud_tokens,
            "cloud_cost_usd": round(cloud_cost_usd, 6),
            # v1.514.0 (F9): cloud tokens one of the user's own model servers
            # passed on, with no known price (their cost is not in the sum).
            "cloud_cost_unknown_tokens": cloud_cost_unknown_tokens,
            "est_avoided_usd": round(est_avoided_usd, 6) if baseline_priced else None,
            "baseline_priced": baseline_priced,
            "comparison_provider": comparison_provider,
            "comparison_model": comparison_model,
            "basis": (
                "estimate: what the local tokens would have cost on "
                f"{comparison_provider}:{comparison_model} at list price"
            )
            if baseline_priced
            else (
                f"no list price on file for {comparison_provider}:{comparison_model} — "
                "set fleet_savings_baseline to a priced model to see an estimate"
            ),
        }

    # --- code routing ------------------------------------------------------

    @app.get("/fleet/code-route")
    def fleet_code_route() -> dict[str, Any]:
        return _code_route_view()

    @app.put("/fleet/code-route")
    def fleet_set_code_route(body: CodeRouteBody) -> dict[str, Any]:
        """Point coding work at a local node. Validated BEFORE it's persisted:
        a target that doesn't parse, or names a node that isn't routable, is
        rejected rather than silently saved and quietly ignored at runtime."""
        from ...providers.routing import parse_pm

        cfg = d.platform.config
        if body.target is not None:
            target = body.target.strip()
            if target:
                pm = parse_pm(target)
                if not pm or not pm[0] or not pm[1]:
                    raise HTTPException(
                        status_code=400,
                        detail="target must look like provider:model",
                    )
                if _node_for_provider(pm[0]) is None:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"{pm[0]} isn't a routable fleet node — turn on "
                            "Routable for the node you want coding work to use"
                        ),
                    )
        values: dict[str, Any] = {}
        if body.target is not None:
            values["fleet_code_target"] = target
        if body.enabled is not None:
            effective_target = values.get("fleet_code_target", cfg.fleet_code_target)
            if body.enabled and not (effective_target or "").strip():
                raise HTTPException(
                    status_code=400,
                    detail="set a target model before turning code routing on",
                )
            values["fleet_code_route_enabled"] = bool(body.enabled)
        if body.task_classes is not None:
            values["fleet_code_task_classes"] = body.task_classes.strip()
        # Redesign S2: the one writer (ledger + Undo, fleet loop re-armed).
        from .settings import config_writer

        if values:
            config_writer(d).apply(values, actor="fleet_page")
        return _code_route_view()

    # --- the model library (next leaps 43-a): browse, what fits, download ---
    # Every handler hands its blocking work (a disk read, nvidia-smi, one
    # bounded GET to the server, the registry or Hugging Face) to a worker
    # thread. Only a typed search reaches Hugging Face (D-43.1).

    @app.get("/fleet/library")
    async def fleet_library(node: str = "", q: str = "") -> dict[str, Any]:
        """The library for one server (``node``; the first that can download
        when empty): this PC's memory and the model drive's room, the shipped
        list marked Fits / Tight / Too big, what is installed, and Hugging
        Face's answer for ``q`` (only when it has words). Never raises.
        A paired computer's server (43-c): that computer's own answer."""
        from ...peers import library_door as _door

        try:
            return await _door.view(d, node, q)
        except Exception as exc:  # noqa: BLE001 — the tab shows a sentence, never a 500
            return {
                "servers": [], "server": None, "hardware": None, "summary": "", "models": [],
                "installed": [], "installed_why": "", "search": {"words": "", "models": [], "why": ""},
                "error": plain_failure(LIBRARY_READ_FAILED, exc), "error_detail": _program_words(exc),
            }

    @app.post("/fleet/nodes/{node_id}/models/size")
    async def fleet_model_size(node_id: str, body: ModelDownloadBody) -> dict[str, Any]:
        """What a download would be BEFORE it starts: the exact size from the
        registry (``measured``) or the list's (``about``), the free space after
        it, and the refusal sentence when it may not start (D-43.2)."""
        from ...fleet import library as _lib
        from ...peers import library_door as _door

        try:
            return await _door.preview(d, node_id, body.model)
        except _lib.LibraryProblem as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    @app.post("/fleet/nodes/{node_id}/models/download")
    async def fleet_model_download(node_id: str, body: ModelDownloadBody) -> dict[str, Any]:
        """Start a download (the Download press): the size is read and the
        free-space floor checked again first; nothing reaches the server when
        it is refused. Progress: ``model.download.progress`` / ``.ended``."""
        from ...fleet import library as _lib
        from ...fleet import pulls as _pulls
        from ...peers import library_door as _door

        loop = asyncio.get_running_loop()
        try:
            # 43-c: into a paired computer's server, that computer starts it.
            return await _door.download(d, node_id, body.model, loop=loop, started_by="page")
        except _lib.LibraryProblem as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None
        except _pulls.PullRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    @app.get("/fleet/downloads")
    async def fleet_downloads() -> dict[str, Any]:
        """The newest downloads, running ones with their live progress; 43-c:
        those on a paired computer that lets this one manage its models too
        (``remote``, read from it). ``read`` (third review): what asking each
        such computer came to, by its servers' ids, so chat's card for a
        download missing from the list says why; ``paired`` (fourth review):
        the same by every pairing's id (null when the pairings could not be
        read; a pairing not in it is gone)."""
        from ...peers import library_door as _door

        rows, read, paired = await _door.downloads_read(d)
        return {"downloads": rows, "read": read, "paired": paired}

    @app.post("/fleet/downloads/{download_id}/cancel")
    async def fleet_download_cancel(download_id: str) -> dict[str, Any]:
        """Cancel: the connection is shut down and the row ends ``stopped``;
        Ollama keeps the part already downloaded."""
        from ...fleet import library as _lib
        from ...fleet import pulls as _pulls
        from ...peers import library_door as _door

        try:
            return {"download": await _door.cancel(d, download_id)}
        except (_pulls.PullRefused, _lib.LibraryProblem) as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    # --- the model library's speech model (idea 33-c, D-33.2) --------------
    # The large offline speech model for recordings: one pinned download from
    # its publisher (size and checksum), checked whole before it is used.
    # Every handler hands its disk and network work to a thread.

    def _speech_home() -> Any:
        return d.platform.config.home

    @app.get("/fleet/speech-model")
    async def fleet_library_speech() -> dict[str, Any]:
        from ...fleet import speech_model as _sm

        return await asyncio.to_thread(_sm.view, _speech_home())

    @app.post("/fleet/speech-model/download")
    async def fleet_library_speech_download() -> dict[str, Any]:
        """Get it: refused in words when the drive would keep less than a
        tenth free (D-43.2); a second press answers with the running one."""
        from ...fleet import speech_model as _sm

        home = _speech_home()
        try:
            await asyncio.to_thread(_sm.download_for(home).start)
        except _sm.DownloadRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return await asyncio.to_thread(_sm.view, home)

    @app.post("/fleet/speech-model/cancel")
    async def fleet_library_speech_cancel() -> dict[str, Any]:
        from ...fleet import speech_model as _sm

        home = _speech_home()
        await asyncio.to_thread(_sm.download_for(home).cancel)
        return await asyncio.to_thread(_sm.view, home)

    @app.delete("/fleet/speech-model")
    async def fleet_library_speech_remove() -> dict[str, Any]:
        """Remove: the folder is deleted (it can be downloaded again).
        Refused while it downloads or a recording is heard with it."""
        from ...fleet import speech_model as _sm

        home = _speech_home()
        try:
            await asyncio.to_thread(_sm.download_for(home).remove)
        except _sm.DownloadRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return await asyncio.to_thread(_sm.view, home)

    # --- the model library (next leaps 43-b): Load, Unload, Remove ---------
    # Each runs off the loop (a load can take minutes); one action per
    # server at a time (``library.server_action``). Remove is refused without
    # its card's press (``confirm``): it cannot be undone.

    async def _library_act(action: str, node_id: str, model: str, **kw: Any) -> dict[str, Any]:
        from ...fleet import library as _lib
        from ...peers import library_door as _door

        try:
            # 43-c: on a paired computer's server, that computer does it.
            out = await _door.act(d, action, node_id, model, **kw)
        except _lib.LibraryProblem as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None
        await _lib.announce(d, action, out, by="page")
        return out

    @app.post("/fleet/nodes/{node_id}/models/load")
    async def fleet_model_load(node_id: str, body: ModelDownloadBody) -> dict[str, Any]:
        """Load: the model kept loaded until Unload, the room the server gave
        it read back and written as its window (Undo puts it back)."""
        from ...fleet import library as _lib

        return await _library_act(_lib.LOAD, node_id, body.model)

    @app.post("/fleet/nodes/{node_id}/models/unload")
    async def fleet_model_unload(node_id: str, body: ModelDownloadBody) -> dict[str, Any]:
        """Unload: its memory is freed; "unloaded" only once the server no
        longer lists it."""
        from ...fleet import library as _lib

        return await _library_act(_lib.UNLOAD, node_id, body.model)

    @app.post("/fleet/nodes/{node_id}/models/remove/card")
    async def fleet_model_remove_card(node_id: str, body: ModelDownloadBody) -> dict[str, Any]:
        """The Remove card's words BEFORE anything is removed: "This cannot
        be undone. You can download it again (19 GB).", and what Iron Jarvis
        uses it for."""
        from ...fleet import library as _lib
        from ...peers import library_door as _door

        try:
            return await _door.remove_card(d, node_id, body.model)
        except _lib.LibraryProblem as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None

    @app.post("/fleet/nodes/{node_id}/models/remove")
    async def fleet_model_remove(node_id: str, body: ModelRemoveBody) -> dict[str, Any]:
        """Remove ONE model. 409 in words without ``confirm`` (the card's own
        press); cannot be undone."""
        from ...fleet import library as _lib

        return await _library_act(_lib.REMOVE, node_id, body.model, confirmed=body.confirm is True)

    # --- try a model on your last questions (next leaps 43-d) --------------
    # The chat's last five questions asked of a model of your own, in the
    # background; nothing in the chat or the settings changes. One try at a
    # time; the card reads it back by id.

    @app.post("/chat/threads/{thread_id}/try-model")
    async def chat_try_model(thread_id: str, body: ModelTryBody) -> dict[str, Any]:
        """Start a try: refused in words (404 no such chat; 409 not a model of
        your own, the chat's own model, no questions, a try running) before
        anything is asked. ``{try: <the card's view>}``."""
        from ...fleet import try_model as _try

        provider = (body.provider or "").strip()
        if not provider and (body.node or "").strip():
            provider = _try.provider_for_node(body.node.strip())
        mgr = _try.manager_for(d)
        try:
            run = await mgr.start(d, thread_id, provider, body.model, by="page")
        except _try.TryRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from None
        return {"try": run.view()}

    @app.get("/chat/try-model/{try_id}")
    async def chat_try_model_get(try_id: str) -> dict[str, Any]:
        """One try, as its card shows it (404 once it is no longer kept)."""
        from ...fleet import try_model as _try

        run = _try.manager_for(d).get(try_id)
        if run is None:
            raise HTTPException(status_code=404, detail=_try.NOT_KEPT_WORDS.format(n=_try.KEEP_RUNS))
        return {"try": run.view()}

    @app.post("/chat/try-model/{try_id}/stop")
    async def chat_try_model_stop(try_id: str) -> dict[str, Any]:
        """Stop a running try: the questions not yet asked are not asked."""
        from ...fleet import try_model as _try

        run = _try.manager_for(d).stop(try_id)
        if run is None:
            raise HTTPException(status_code=404, detail=_try.NOT_KEPT_WORDS.format(n=_try.KEEP_RUNS))
        return {"try": run.view()}
