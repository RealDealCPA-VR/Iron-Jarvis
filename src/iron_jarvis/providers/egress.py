"""Local only: a chat whose words never leave the user's own network (v1.332.0).

The user asked for "a local toggle in the chat to indicate nothing hits the
cloud in a specific session without user permission". This module is the ONE
place that answers the two questions the toggle needs:

* **Where does this model run?** :func:`stays_on_this_network` — True only for
  a provider whose inference runs on hardware the user owns AND whose address
  is on the user's own network. ``providers.local.is_local_provider`` names the
  providers that CAN be local; a ``custom`` endpoint pointed at
  ``https://ollama.com`` or OpenRouter is "local-kind" by name and a cloud by
  address, so the address decides. FAIL CLOSED: no address, an address we
  cannot read, any fault at all — the model is treated as cloud. Since
  v1.362.0 the answer is per MODEL as well: a model PROXY on the user's
  network (LiteLLM) routes each name to its own upstream, and a name it sends
  to a cloud service is cloud (:func:`proxy_routes_to_cloud`, read from the
  proxy's own routing table — ``fleet/upstreams.py``).
* **Is this chat local only right now?** :data:`LOCAL_ONLY`, a ContextVar
  holding a small frozen :class:`LocalOnlyScope` ``{on, allowed_once}``, set
  around the whole turn by the chat lanes (and around a session's model calls
  by the agent runtime). ``allowed_once`` names the ONE cloud provider the user
  said yes to for this message. A ContextVar, not a flag on a shared object,
  for the reason ``providers/budget.RUN_BUDGET_USD`` and ``mcp/interact.
  MCP_SCOPE`` are ContextVars: the router and every adapter are SHARED by every
  concurrent turn, so a value set on them would leak into the next caller.
  ``asyncio.to_thread`` and ``asyncio.create_task`` copy the context;
  ``run_in_executor`` does NOT — wrap such a call in
  ``contextvars.copy_context().run``.

:func:`check_egress` is the guard every model-calling path consults; it raises
:class:`LocalOnlyRefused`, a provider error the router never fails over from
(``no_failover``), whose sentence names the provider in words and says what to
do. The dashboard's ask-first card is the friendly front door; THIS is the
lock, and it is the server's.

No DNS lookups here, ever: the predicate runs on every model call, on the
loop, and a name that needs resolving to be judged is judged by its shape
(a single-label name, a private suffix) or not at all.
"""

from __future__ import annotations

import ipaddress
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncIterator, Iterable, Iterator
from urllib.parse import urlsplit

from .adapters.base import ProviderError
from .local import is_local_provider

#: Host suffixes that name a machine on the user's own network. ``.ts.net`` is
#: Tailscale's MagicDNS (a tailnet is the user's own network, which is how the
#: daily driver reaches its Sparks); ``.home.arpa`` is RFC 8375.
PRIVATE_SUFFIXES: tuple[str, ...] = (".local", ".lan", ".home.arpa", ".internal", ".ts.net")

#: Address blocks that are the user's own network: loopback, RFC 1918,
#: link-local, CGNAT 100.64.0.0/10 (Tailscale hands these out), and the IPv6
#: loopback / unique-local / link-local blocks. Deliberately NOT
#: ``ip.is_private``: that also admits documentation and benchmark ranges no
#: home network uses.
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "169.254.0.0/16", "100.64.0.0/10",
        "::1/128", "fc00::/7", "fe80::/10",
    )
)

#: A host NAME the predicate will judge: dot-separated labels of letters,
#: digits, hyphens and underscores. Anything else is not a name at all.
_HOSTNAME_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,62})(?:\.[a-z0-9_](?:[a-z0-9_-]{0,62}))*$")

#: Tools whose whole job is to reach the internet (or a machine/service off
#: this network). A local-only turn never arms them, whatever picked them —
#: the "+" menu, a skill, the sentence, a saved setup. The web pair is the
#: read-only web tier (``tools/permissions.READ_ONLY_WEB_TOOLS``);
#: ``delegate_remote`` hands the task to another machine's agent; the Pixio
#: tools send prompts and media to a hosted generation service.
INTERNET_TOOLS: frozenset[str] = frozenset({
    "web_search", "web_fetch", "delegate_remote", "model_download",
    "pixio_generate", "pixio_upload", "pixio_models", "pixio_params", "pixio_status",
    "integration_test",
})

#: Tools that run a command or a script (v1.332.0). Any of them can open a
#: socket — a ``curl`` in the shell, ``urllib`` in a cell — and the two pane
#: tools type into a Build terminal, which may be running a cloud CLI. Custom
#: command tools (``tools/dynamic.CommandTool``) join them by class.
RUNS_COMMANDS_TOOLS: frozenset[str] = frozenset({
    "shell", "run_code", "repl", "code_run", "pane_send", "pane_spawn",
    # v1.364.0 (IJ harness): a long-running program, and typing into it.
    "process_start", "process_write",
})

#: Tools that ask a connected app (an MCP pack, which can be a remote
#: service) for one of its resources BY A URI THE MODEL WROTE (v1.364.0, IJ
#: harness). The URI is words that leave this PC when the pack is remote, so
#: a local-only turn cards the call. Listing an app's resources sends no
#: words of the chat and is not here.
READS_APP_RESOURCES_TOOLS: frozenset[str] = frozenset({
    "mcp_read_resource",
})

#: Tools that set an address outside this PC which later events are posted to
#: (v1.332.0): an outbound webhook sends every matching event, this chat's
#: included, to its ``target_url``; ``webhook_update`` can change that address
#: or resume a paused one.
SETS_OUTSIDE_ADDRESS_TOOLS: frozenset[str] = frozenset({
    "webhook_add", "webhook_update",
})

#: Tools that send a PROMPT to a hosted media service and spend there
#: (v1.346.0, media in chat). NOT in :data:`INTERNET_TOOLS` on purpose: the
#: user asked for media from the chat, so a local-only turn keeps the tool
#: armed and CARDS every call ("Allow once") instead of silently dropping it
#: — the one-message OK on the card is the user's consent for that prompt to
#: leave this PC. The POST lane, which can ask nobody, does not arm it.
GENERATES_MEDIA_TOOLS: frozenset[str] = frozenset({
    "generate_media",
})

#: Tools that call one of the user's own web services with its saved key
#: (v1.357.0, G84: ``rest_call`` and the REST hookups). NOT in
#: :data:`INTERNET_TOOLS`, for the reason media is not: the user named the
#: service in the chat, so a local-only turn that has the tool keeps it and
#: CARDS every call ("Allow once") — the one-message OK is the consent for
#: that request to leave this PC. A hookup on this network is carded too:
#: what the address points at is the user's saved setting, not a judgement
#: this list makes.
CALLS_YOUR_SERVICES_TOOLS: frozenset[str] = frozenset({
    "rest_call",
})

#: Tools that send a FILE of this PC through a destination the user set up
#: (10-c, ``phone_send``: Telegram, Slack, email). Not in
#: :data:`INTERNET_TOOLS`, for the reason media is not: the user asked for the
#: file on their phone, so a local-only turn keeps the tool and CARDS every
#: call ("Allow once"); the POST lane, which can ask nobody, does not arm it.
SENDS_FILES_TOOLS: frozenset[str] = frozenset({
    "phone_send",
})

#: Tools that open a page in a browser of their own (v1.371.0 review:
#: ``page_screenshot``, the IJ harness's look at a dev server). Only a page on
#: this PC or the user's network is OPENED, but the page then loads what it
#: names — a font, a script, an image from anywhere — and a page the model
#: wrote can name an outside address carrying anything. The same reason
#: computer use's isolated browser is here: a local-only turn CARDS every
#: call ("Allow once"), the Browser pane's own page included.
OPENS_PAGES_TOOLS: frozenset[str] = frozenset({
    "page_screenshot",
    # v1.376.0: the agent's own browser. Opening a page, and a click or a
    # typed Enter that can take the page somewhere, card every call in a
    # local-only turn; reading the page already loaded (page_read) does not.
    "page_open",
    "page_click",
    "page_type",
})

#: The words a person knows each cloud provider by. Anything not here reads as
#: its id (a fleet node reads as the label the user gave it).
_FRIENDLY: dict[str, str] = {
    "claude-cli": "Claude",
    "anthropic": "Claude",
    "codex-cli": "ChatGPT",
    "openai": "OpenAI",
    "google": "Gemini",
    "grok-cli": "Grok",
    "xai": "Grok",
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "custom": "your own model server",
    "auto": "Auto",
}


#: C16-B4 (P0): Cloud instance metadata hostnames and IPs that are NEVER part
#: of the user's own network (even though link-local / ULA / ``.internal`` /
#: single-label LAN names otherwise are).
_IMDS_HOSTS: frozenset[str] = frozenset({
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
_IMDS_SUFFIXES: tuple[str, ...] = (
    ".metadata.google.internal",
    ".metadata.goog",
    ".metadata.azure.internal",
    ".ipv6-literal.net",
)
_IMDS_IPS: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address] = frozenset({
    ipaddress.IPv4Address("169.254.169.254"),
    ipaddress.IPv4Address("169.254.170.2"),
    ipaddress.IPv4Address("169.254.169.253"),
    ipaddress.IPv4Address("100.100.100.200"),
    ipaddress.IPv6Address("fd00:ec2::254"),
})
_IMDS_V4_NET = ipaddress.IPv4Network("169.254.169.0/24")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_IMDS_HOST_LABELS: frozenset[str] = frozenset({"metadata", "instance-data"})


def _is_imds_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if *ip* (or any IPv6-transition embedded IPv4 inside it) is a cloud
    metadata endpoint or RFC 8215 NAT64 local prefix (C16-B4, C19-B5)."""
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_LOCAL_NET:
        return True
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _IPV4_COMPAT_NET and ip not in (_UNSPEC_V6, _LOOPBACK_V6))
            or ip in _SIIT_NET
            or ip in _NAT64_WK_NET
            or ip in _NAT64_LOCAL_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return any(
        cand in _IMDS_IPS
        or (isinstance(cand, ipaddress.IPv4Address) and cand in _IMDS_V4_NET)
        for cand in candidates
    )


def _is_imds_hostname(host: str) -> bool:
    """True for cloud metadata hostnames including ``metadata.*``,
    ``instance-data.*``, or link-local/IMDS IP prefixes under private suffixes
    like ``169.254.169.254.local`` (C19-B5)."""
    if (
        host in _IMDS_HOSTS
        or host == "ipv6-literal.net"
        or host.endswith(_IMDS_SUFFIXES)
    ):
        return True
    labels = host.split(".")
    if any(lbl in _IMDS_HOST_LABELS for lbl in labels):
        return True
    if len(labels) > 4:
        for i in range(len(labels) - 3):
            try:
                seg_ip = ipaddress.IPv4Address(".".join(labels[i : i + 4]))
            except ValueError:
                continue
            if seg_ip.is_link_local or _is_imds_ip(seg_ip):
                return True
    return False


# --------------------------------------------------------------------------- #
# Where does this model run?
# --------------------------------------------------------------------------- #
def private_host(url: str) -> bool:
    """True when *url*'s host is on the user's own network (see the module
    docstring for the list). Cloud metadata hosts/IPs (``169.254.169.254``,
    ``169.254.170.2``, ``fd00:ec2::254``, ``metadata.google.internal``,
    ``instance-data``, ``*.ipv6-literal.net``, and transition/numeric encodings
    of them) always return False (C16-B4). A bare ``host:port`` is read as
    ``http://``. Never raises; anything unreadable is False."""
    try:
        raw = str(url or "").strip()
        if not raw or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            return False
        if "://" not in raw:
            raw = "http://" + raw
        host = (urlsplit(raw).hostname or "").strip().lower().rstrip(".")
        if not host:
            return False
        if _is_imds_hostname(host):
            return False
        if ":" in host:
            # An IPv6 zone id (fe80::1%eth0). ONLY there: in a NAME a "%" is
            # percent-encoding, which a browser DECODES (URL Standard host
            # parsing) — "evil%2ecom" opens evil.com, and cutting it at the
            # "%" judged it a LAN name "evil" (v1.371.0 review). A name with a
            # "%" then fails the name check below: fail closed.
            host = host.split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            if _is_imds_ip(ip):
                return False
            mapped = getattr(ip, "ipv4_mapped", None)
            if mapped is not None:
                ip = mapped
            return any(ip in net for net in _PRIVATE_NETS if net.version == ip.version)
        if not _HOSTNAME_RE.match(host):
            return False  # not a name a resolver would take: fail closed
        if host == "localhost" or host.endswith(".localhost"):
            return True
        if "." not in host:
            # A bare NUMBER is an address, not a name: the resolver reads
            # ``134744072`` / ``0x8080808`` as 8.8.8.8 (inet_aton's forms), so
            # it is judged as the address it spells, never waved through as a
            # LAN machine's single-label name (v1.332.0 review).
            if re.fullmatch(r"0x[0-9a-f]*|[0-9]+", host):
                try:
                    num = int(host, 16) if host.startswith("0x") else (
                        int(host, 8) if len(host) > 1 and host.startswith("0") else int(host)
                    )
                    v4 = ipaddress.IPv4Address(num)
                except (ValueError, ipaddress.AddressValueError):
                    return False
                if _is_imds_ip(v4):
                    return False
                return any(v4 in net for net in _PRIVATE_NETS if net.version == 4)
            return True  # a single-label name (``spark1``) lives on the LAN
        return host.endswith(PRIVATE_SUFFIXES)
    except Exception:  # noqa: BLE001 — fail closed
        return False


def endpoint_host_port(url: str) -> tuple[str, int] | None:
    """Normalized ``(host_class, effective_port)`` for matching two URLs that
    refer to the same local/network endpoint (C6-B6, C6-B14).

    Treats all loopback spellings (``localhost``, ``*.localhost``,
    ``127.0.0.0/8``, ``::1``, and IPv4-mapped ``::ffff:127.0.0.0/8``) as one
    loopback class, canonicalizes IP literals, and fills default ports
    (``443`` for ``https``, ``80`` otherwise). Returns ``None`` when *url* is
    blank or has no host; raises ``ValueError`` on a malformed port so
    security callers can fail closed."""
    raw = str(url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    if ":" in host:
        host = host.split("%", 1)[0]
    scheme = (parsed.scheme or "http").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    if host == "localhost" or host.endswith(".localhost"):
        norm_host = "__loopback__"
    else:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            norm_host = host
        else:
            mapped = getattr(ip, "ipv4_mapped", None)
            if mapped is not None:
                ip = mapped
            norm_host = "__loopback__" if ip.is_loopback else str(ip)
    return (norm_host, port)


def _innermost(adapter: Any) -> Any:
    inner = adapter
    for _ in range(4):
        nxt = getattr(inner, "inner", None)
        if nxt is None:
            break
        inner = nxt
    return inner


def endpoint_url(provider: str, manager: Any = None, config: Any = None) -> str:
    """The base URL *provider*'s adapter talks to, or ``""`` when unknown.

    Read off the adapter the manager builds for it (a fleet node's
    ``base_url``, else the adapter's ``_endpoint``) — what will REALLY be
    called — then the manager's configured ollama/custom URL, then the
    config's. Never raises."""
    p = (provider or "").strip().lower()
    if manager is not None:
        try:
            inner = _innermost(manager.get(p))
            node = getattr(inner, "node", None)
            url = str(getattr(node, "base_url", "") or "") if node is not None else ""
            url = url or str(getattr(inner, "_endpoint", "") or "")
            if url:
                return url
        except Exception:  # noqa: BLE001 — fall through to the configured URL
            pass
        attr = {"ollama": "_ollama_base_url", "custom": "_custom_base_url"}.get(p)
        if attr:
            try:
                url = str(getattr(manager, attr, "") or "")
                if url:
                    return url
            except Exception:  # noqa: BLE001
                pass
    if config is not None:
        key = {"ollama": "ollama_base_url", "custom": "custom_base_url"}.get(p)
        if key:
            try:
                return str(getattr(config, key, "") or "")
            except Exception:  # noqa: BLE001
                return ""
    return ""


def server_of(adapter: Any, manager: Any = None) -> "tuple[str, str, str]":
    """WHICH model server *adapter* talks to, as (provider, model, address):
    the one identity a chat's kept blocks are held for (v1.630.0,
    ``daemon/chat_notes``). The address is read the way :func:`endpoint_url`
    reads it (the adapter's own node or endpoint, else the manager's
    configured Ollama / custom address), so the same provider re-pointed at
    another address is another server. A wrapped adapter answers for the one
    it wraps. ``("", "", "")`` when it cannot be told. Never raises."""
    try:
        inner = _innermost(adapter)
        provider = str(getattr(inner, "provider", "") or getattr(adapter, "provider", "") or "").strip()
        model = str(getattr(inner, "model", "") or getattr(adapter, "model", "") or "").strip()
        node = getattr(inner, "node", None)
        url = str(getattr(node, "base_url", "") or "") if node is not None else ""
        url = url or str(getattr(inner, "_endpoint", "") or "")
        if not url and manager is not None:
            attr = {"ollama": "_ollama_base_url", "custom": "_custom_base_url"}.get(provider.lower())
            if attr:
                url = str(getattr(manager, attr, "") or "")
        return provider, model, url.strip()
    except Exception:  # noqa: BLE001 — cannot tell: no server
        return "", "", ""


def default_model_of(provider: str, manager: Any = None) -> str:
    """The model *provider*'s adapter sends when the caller names none (a
    custom endpoint's saved model, a fleet node's default). ``""`` when
    unknown. Never raises."""
    if manager is None:
        return ""
    try:
        return str(getattr(_innermost(manager.get((provider or "").strip().lower())), "model", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def proxy_routes_to_cloud(provider: str, model: str = "", manager: Any = None) -> bool:
    """True when *provider* is a model PROXY whose own routing table sends
    *model* (``""`` = the provider's default model) to a cloud service
    (v1.362.0). False when no table describes it — the address then decides,
    as it did before. The table is the fleet registry's cached read
    (``ProviderManager.upstream_place``): never a network call. Never raises;
    a fault reads as cloud."""
    if manager is None:
        return False
    try:
        oracle = getattr(manager, "upstream_place", None)
        if not callable(oracle):
            return False
        p = (provider or "").strip().lower()
        name = (model or "").strip() or default_model_of(p, manager)
        return oracle(p, name) == "cloud"
    except Exception:  # noqa: BLE001 — fail closed
        return True


#: Hosted / cloud provider prefixes that OpenCode itself can target even if
#: misconfigured in an allowlist (C7-B3).
_HOSTED_OPENCODE_PROVIDERS: frozenset[str] = frozenset({
    "opencode",
    "openai",
    "anthropic",
    "google",
    "xai",
    "openrouter",
    "groq",
    "deepseek",
    "together",
    "togetherai",
    "mistral",
    "cohere",
    "perplexity",
    "fireworks",
    "bedrock",
    "amazon-bedrock",
    "vertex",
    "google-vertex",
    "azure",
    "github-copilot",
    "huggingface",
    "replicate",
    "cerebras",
    "sambanova",
    "deepinfra",
    "cloudflare",
    "vercel",
    "moonshotai",
    "zhipu",
    "dashscope",
    "minimax",
})


def is_cloud_model_name(model: str) -> bool:
    """True when *model* is an Ollama cloud-backed tag (``:cloud`` / ``-cloud``).

    Single intra-package wrapper around ``fleet.library.is_cloud_name`` so
    other modules inside ``providers/`` do not add extra cross-package edges.
    Never raises.
    """
    try:
        from ..fleet.library import is_cloud_name

        return bool(is_cloud_name(model))
    except Exception:  # noqa: BLE001 — fail closed on unexpected error
        return True


def _opencode_entry_is_cloud(entry: str) -> bool:
    s = str(entry or "").strip()
    if not s:
        return True
    if is_cloud_model_name(s):
        return True
    prov, sep, model = s.partition("/")
    if sep:
        if prov.strip().lower() in _HOSTED_OPENCODE_PROVIDERS:
            return True
        if is_cloud_model_name(model):
            return True
    return False


def opencode_model_is_local(
    manager: Any = None, config: Any = None, model: str = ""
) -> bool:
    """True when an ``opencode-cli`` call (for *model*, or default when blank)
    stays strictly on the user's own hardware (C7-B3)."""
    target = (model or "").strip() or default_model_of("opencode-cli", manager)
    if manager is None and config is None:
        # Bare name-level check with no target model remains True;
        # an explicit target model with no allowlist cannot be verified.
        return not target
    allowed: list[str] | None = None
    if manager is not None:
        if hasattr(manager, "_opencode_cache"):
            cached = getattr(manager, "_opencode_cache", None)
            if isinstance(cached, list):
                allowed = list(cached)
        else:
            # Lightweight manager double without _opencode_cache: ask
            # its adapter's injected _allowed() callback.
            try:
                inner = _innermost(manager.get("opencode-cli"))
                resolver = getattr(inner, "_allowed", None)
                if callable(resolver):
                    allowed = list(resolver() or ())
            except Exception:  # noqa: BLE001
                allowed = None
    if allowed is None and config is not None:
        raw = str(getattr(config, "opencode_local_models", "") or "").strip()
        if raw:
            allowed = [m.strip() for m in raw.split(",") if m.strip()]
    if not allowed:
        return False
    if target:
        if _opencode_entry_is_cloud(target):
            return False
        return target in allowed
    # C7-B3: empty default model resolves to allowed[0] in
    # OpencodeCliAdapter._resolve_model(); require every candidate in
    # the active allowlist (including allowed[0]) to be non-cloud.
    return all(not _opencode_entry_is_cloud(m) for m in allowed)


def stays_on_this_network(
    provider: str, manager: Any = None, config: Any = None, model: str = ""
) -> bool:
    """True when a call to *provider* (for *model*) never leaves the user's
    own network.

    * a provider ``is_local_provider`` does not name → False (every cloud API
      and every subscription CLI: their inference is someone else's);
    * ``opencode-cli`` → when *manager* or *config* is supplied, requires a
      non-empty local allowlist and verifies the requested (or default
      resolved) model is in it and is not cloud/hosted (C7-B3); bare
      ``stays_on_this_network("opencode-cli")`` with no manager/config/model
      stays True for name-level classification;
    * an Ollama cloud model (``…:cloud`` / ``…-cloud``, next leaps 42-a) →
      False whatever the address: it runs on Ollama's servers;
    * ``ollama`` / ``custom`` / ``fleet-*`` → True only when the endpoint's
      host passes :func:`private_host`; no URL → False; and (v1.362.0) only
      when the endpoint, if it is a model proxy whose routing table we have
      read, does not send *model* on to a cloud service
      (:func:`proxy_routes_to_cloud`; ``""`` = the provider's default model);
    * ``mock`` → True. A deliberate reading, not a loophole: the offline demo
      model runs inside this process and sends nothing anywhere, so refusing
      it would refuse the one model a fresh install has.

    Pure, cheap, never raises."""
    try:
        p = (provider or "").strip().lower()
        if p == "mock":
            return True
        if not is_local_provider(p):
            return False
        # Next leaps 42-a review: an Ollama CLOUD model (``…:cloud`` /
        # ``…-cloud``) is served through a local Ollama but RUNS on Ollama's
        # servers, under that Ollama's sign-in: never on this network.
        if p == "opencode-cli":
            return opencode_model_is_local(manager, config, model)

        if is_cloud_model_name((model or "").strip() or default_model_of(p, manager)):
            return False
        url = endpoint_url(p, manager, config)
        if not (url and private_host(url)):
            return False
        return not proxy_routes_to_cloud(p, model, manager)
    except Exception:  # noqa: BLE001 — fail closed
        return False


#: The three answers :func:`model_place` gives (v1.351.0, G14).
PLACE_THIS_PC = "this_pc"
PLACE_NETWORK = "network"
PLACE_CLOUD = "cloud"


def _loopback_host(url: str) -> bool:
    """True when *url*'s host is THIS computer (127.0.0.0/8, ::1,
    ``localhost``). Never raises; anything unreadable is False."""
    try:
        raw = str(url or "").strip()
        if not raw:
            return False
        if "://" not in raw:
            raw = "http://" + raw
        host = (urlsplit(raw).hostname or "").strip().lower().rstrip(".")
        if host == "localhost" or host.endswith(".localhost"):
            return True
        try:
            ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            return False
        mapped = getattr(ip, "ipv4_mapped", None)
        return (mapped or ip).is_loopback
    except Exception:  # noqa: BLE001
        return False


def model_place(provider: str, manager: Any = None, config: Any = None, model: str = "") -> str:
    """WHERE the model behind *provider* runs, in one of three words
    (v1.351.0, G14): :data:`PLACE_THIS_PC`, :data:`PLACE_NETWORK` or
    :data:`PLACE_CLOUD`.

    The SAME predicate as :func:`stays_on_this_network` — anything it calls
    cloud is cloud here, so the system prompt, the route object and the
    local-only lock can never disagree. Inside "stays on this network" the
    address splits the two local answers: a loopback endpoint (and the
    offline demo model, which runs inside this process) is THIS PC; a fleet
    node, a LAN box or a tailnet machine is the user's NETWORK, and so is a
    local-by-construction provider whose address we cannot read (the honest
    wider word — never "this PC" on a guess). *model* (v1.362.0): a name a
    model proxy sends to a cloud service is cloud. Pure, cheap, never
    raises."""
    try:
        if not stays_on_this_network(provider, manager, config, model):
            return PLACE_CLOUD
        p = (provider or "").strip().lower()
        if p == "mock":
            return PLACE_THIS_PC
        # Next leaps 42-a: a server a PAIRED computer shares runs on that
        # computer, so it is never "this PC" (even two Iron Jarvis on one PC,
        # paired by its own address, are two computers to each other).
        from ..fleet.registry import is_peer_provider

        if is_peer_provider(p):
            return PLACE_NETWORK
        url = endpoint_url(p, manager, config)
        return PLACE_THIS_PC if _loopback_host(url) else PLACE_NETWORK
    except Exception:  # noqa: BLE001 — fail closed: cloud
        return PLACE_CLOUD


def friendly_name(provider: str, manager: Any = None) -> str:
    """The name a person reads for *provider*: the table above, a fleet node's
    own label, else the id. Never raises."""
    p = (provider or "").strip()
    if p.lower() in _FRIENDLY:
        return _FRIENDLY[p.lower()]
    if p.startswith("fleet-") and manager is not None:
        try:
            node = getattr(_innermost(manager.get(p)), "node", None)
            label = " ".join(str(getattr(node, "label", "") or "").split())
            if label:
                return label[:80]
        except Exception:  # noqa: BLE001 — wording only
            pass
    # 42-a review round 5: a paired computer's server that went (its switch
    # turned off, the pairing removed, a restart since) is still named by its
    # computer, never by its id.
    try:
        from ..fleet.registry import is_peer_provider

        if is_peer_provider(p):
            name = ""
            if manager is not None and callable(getattr(type(manager), "peer_name", None)):
                name = " ".join(str(manager.peer_name(p) or "").split())
            return name[:80] if name else PEER_UNNAMED
    except Exception:  # noqa: BLE001 — wording only
        pass
    return p or "a cloud model"


#: 42-a review round 5: a paired computer's server whose computer's name was
#: never known here (VOCABULARY.md).
PEER_UNNAMED = "a paired computer"


def peer_gone(provider: str, manager: Any = None) -> bool:
    """Is *provider* a model server a PAIRED computer shared and no longer
    shares with this one (its switch turned off, the pairing removed, a
    restart since: it is not registered here any more)? Then nothing can be
    sent to it, so it is NOT a Local only question: a Local only check lets
    it through to the refusal that says what really happened
    (``router._unavailable_error``: "desk no longer shares its models with
    this computer."), which still sends nothing and moves nothing (42-a
    review round 6). False for a paired computer's server that IS still
    registered (judged by its address, as before), for every other provider,
    and when unsure. Never raises."""
    try:
        from ..fleet.registry import is_peer_provider

        if not is_peer_provider(provider):
            return False
        registered = getattr(manager, "is_registered", None)
        return callable(registered) and not registered(str(provider or "").strip())
    except Exception:  # noqa: BLE001 — unsure: judged as before
        return False


def peer_gone_name(provider: str, manager: Any = None) -> str:
    """THE one rule for a cost or place reading (42-a review round 7): when
    *provider* is a model a paired computer no longer shares
    (:func:`peer_gone`), the name of that computer ("desk"; "a paired
    computer" when its name was never known here; never an id), else "".

    The shared readers (``billing.billing_kind``, ``model_team.cost_type``,
    :func:`model_place` and :func:`stays_on_this_network`) answer "billed per
    use" and "cloud" for such a model, which is untrue: every place that
    turns one of those readings into a refusal or words a person sees asks
    this FIRST and says what really happened
    (``failure_words.peer_gone_words``). It stays a refusal: nothing is
    made, sent or moved. ``tests/test_next_leaps_42a_peer_models.py`` lists
    every caller of those readers. Never raises."""
    if not peer_gone(provider, manager):
        return ""
    try:
        return friendly_name(provider, manager) or PEER_UNNAMED
    except Exception:  # noqa: BLE001 — wording only
        return PEER_UNNAMED


# --------------------------------------------------------------------------- #
# Is this chat local only right now?
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class LocalOnlyScope:
    """The local-only posture of the work in flight in THIS context.

    ``on`` — nothing may reach a model off this network without the user's
    OK. ``allowed_once`` — the ONE provider name the user approved for this
    message ("" = none). It is never remembered past the turn that carries it.
    """

    on: bool = False
    allowed_once: str = ""
    #: H-14 review: on because whether the chat is Local only could not be
    #: read (never because it is). Its refusal says so, and no one-message
    #: OK is honoured (the apps held on the chat could not be read either).
    unread: bool = False


_OFF = LocalOnlyScope()

LOCAL_ONLY: ContextVar[LocalOnlyScope] = ContextVar("iron_jarvis_local_only", default=_OFF)


def make_scope(on: Any, allowed_once: Any = "", unread: Any = False) -> LocalOnlyScope:
    """A normalised scope: ``allowed_once`` only means something while ``on``
    and the chat's switch was read (``unread`` is on, never a guess)."""
    flag = on is True
    lost = flag and unread is True
    once = " ".join(str(allowed_once or "").split()) if flag and not lost else ""
    return LocalOnlyScope(on=flag, allowed_once=once, unread=lost)


@contextmanager
def local_only_scope(on: Any, allowed_once: Any = "", unread: Any = False) -> Iterator[LocalOnlyScope]:
    """Set :data:`LOCAL_ONLY` for the body of the ``with`` (reset after)."""
    scope = make_scope(on, allowed_once, unread)
    token = LOCAL_ONLY.set(scope)
    try:
        yield scope
    finally:
        try:
            LOCAL_ONLY.reset(token)
        except (ValueError, LookupError):  # a token from another context
            LOCAL_ONLY.set(_OFF)


def current_scope() -> LocalOnlyScope:
    """The scope of the work in flight in THIS context (off by default)."""
    try:
        return LOCAL_ONLY.get()
    except Exception:  # noqa: BLE001 — never raises
        return _OFF


def local_only_now() -> bool:
    """Is the work in flight in THIS context Local only (a Local only chat's
    turn, a Local only run's tool call, or a fail-closed ``unread`` scope)? A
    turn sent with the one-message OK still is: the OK covers that message's
    model call, never a record the turn leaves behind. H-1 / C16-B11: every
    door that makes a record which later runs a model by itself reads this,
    and stamps the record Local only. Never raises."""
    sc = current_scope()
    return bool(sc.on or sc.unread)


async def scoped_frames(frames: AsyncIterator[Any], scope: LocalOnlyScope) -> AsyncIterator[Any]:
    """*frames* iterated with *scope* set in the iterating task's context.

    For a turn that is a generator (the stream lane): the scope is set when
    the first frame is asked for, so every task the turn creates from then on
    (the model pump, the tool rounds) copies it, and it is reset when the
    stream ends however it ends. A scope that is off sets nothing at all.

    Closing this generator closes *frames* (in both cases): a dropped
    connection must still reach the turn's own ``finally`` blocks at once,
    never at garbage collection."""
    token = LOCAL_ONLY.set(scope) if (scope.on or scope.unread) else None
    try:
        async for frame in frames:
            yield frame
    finally:
        try:
            close = getattr(frames, "aclose", None)
            if close is not None:
                await close()
        finally:
            if token is not None:
                try:
                    LOCAL_ONLY.reset(token)
                except (ValueError, LookupError):
                    LOCAL_ONLY.set(_OFF)


#: H-14 review: a turn refused because whether its chat is Local only could
#: not be read (``{name}``: the model it would have gone to).
LOCAL_ONLY_UNREAD_SEND_WORDS = (
    "Whether this chat is Local only could not be read, so nothing was sent to {name}. "
    "Try again in a moment."
)


class LocalOnlyRefused(ProviderError):
    """Nothing was sent: this chat is local only and *provider* runs off the
    user's network. Never transient, never failed over from (``no_failover``,
    the flag ``router.is_no_failover`` reads for Iron-Proxy's account
    sentences). ``code`` is what the dashboard keys its two actions on."""

    code = "local_only"
    no_failover = True

    def __init__(self, provider: str, model: str = "", *, manager: Any = None) -> None:
        self.provider = str(provider or "")
        self.model = str(model or "")
        name = friendly_name(self.provider, manager)
        # H-14 review: the scope is on because the chat's switch could not be
        # read. Said as that, with no "send once" (``payload`` names no
        # provider, so the page shows the words as they are).
        self.unread = bool(current_scope().unread)
        if self.unread:
            super().__init__(LOCAL_ONLY_UNREAD_SEND_WORDS.format(name=name), transient=False)
            return
        if self._proxied(manager):
            # v1.362.0: the server is on the user's network and the NAME is
            # what leaves it — saying "nothing was sent to DGX Spark" would
            # read as a broken local box.
            shown = " ".join(self.model.split())[:80] or "this model"
            who = name[:1].upper() + name[1:]  # it opens a sentence
            super().__init__(
                f"This chat is local only, so nothing was sent. {who} passes"
                f" {shown} on to a cloud service. Pick a local model, or allow"
                f" it for this one message.",
                transient=False,
            )
            return
        super().__init__(
            f"This chat is local only, so nothing was sent to {name}. Pick a"
            f" local model, or allow {name} for this one message.",
            transient=False,
        )

    def _proxied(self, manager: Any) -> bool:
        """True when the provider's address is on this network and only its
        proxy's routing sends the model off it. Wording only; never raises."""
        try:
            p = self.provider.strip().lower()
            if not is_local_provider(p) or p in ("opencode-cli", "mock"):
                return False
            url = endpoint_url(p, manager)
            return bool(url) and private_host(url) and proxy_routes_to_cloud(p, self.model, manager)
        except Exception:  # noqa: BLE001
            return False

    def payload(self) -> dict[str, Any]:
        """The refusal as the routes and the stream's error frame carry it."""
        unread = getattr(self, "unread", False) is True
        return {
            "detail": str(self),
            "code": self.code,
            "provider": "" if unread else self.provider,
            "model": "" if unread else self.model,
        }


class PictureKeptHere(LocalOnlyRefused):
    """Nothing was sent: the message carries a picture, the model chosen for
    it cannot see, and the one model connected that could runs off this
    network (v1.502.0, the owner's decision D1). The chosen model was a model
    on this network or one the user picked by name, so moving the picture to
    *provider* is the user's call, never a routing fallback. A
    :class:`LocalOnlyRefused` on purpose: ``code="local_only"`` gives the
    page the same two answers ("Send to X once" re-sends this message on X,
    "Choose a local model"), and nothing fails over from it."""

    def __init__(
        self, provider: str, model: str = "", *, primary: str = "", manager: Any = None,
        primary_stays: bool = True,
    ) -> None:
        self.provider = str(provider or "")
        self.model = str(model or "")
        self.primary = str(primary or "")
        name = friendly_name(self.provider, manager)
        chosen = friendly_name(self.primary, manager) if self.primary else "The model chosen for this message"
        # The true reason, for each of the two cases (lead review): a model on
        # this network kept the picture here; a model the user PICKED that
        # itself runs off this network kept it because it was their pick.
        if primary_stays:
            why = "which runs off this network. Choose a model on this network that can see pictures"
        else:
            why = "which is not the model you picked. Choose a model that can see pictures"
        ProviderError.__init__(
            self,
            f"{chosen[:1].upper() + chosen[1:]} can't see pictures, so nothing was sent."
            f" Iron Jarvis didn't move this message to {name}, {why}, or"
            f" send it to {name} once.",
            transient=False,
        )


def refusal_of(exc: BaseException | None) -> "LocalOnlyRefused | None":
    """*exc* (or what it was raised from) when it is a local-only refusal."""
    seen = 0
    while exc is not None and seen < 6:
        if isinstance(exc, LocalOnlyRefused):
            return exc
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return None


def is_allowed_once(scope: LocalOnlyScope, *names: str) -> bool:
    """True when the user's one-message OK covers any of *names*."""
    once = (scope.allowed_once or "").strip().lower()
    return bool(once) and any((n or "").strip().lower() == once for n in names)


def egress_ok(
    provider: str, *, manager: Any = None, config: Any = None,
    also: Iterable[str] = (), scope: "LocalOnlyScope | None" = None,
    model: str = "",
) -> bool:
    """True when a call to *provider* (for *model*, ``""`` = its default) is
    allowed under the current scope: the scope is off, it stays on this
    network, or the user allowed it (or one of the *also* names it was asked
    for by) for this message."""
    sc = scope if scope is not None else current_scope()
    if not sc.on:
        return True
    if stays_on_this_network(provider, manager, config, model):
        return True
    return is_allowed_once(sc, provider, *also)


def check_egress(
    provider: str, model: str = "", *, manager: Any = None, config: Any = None,
    also: Iterable[str] = (),
) -> None:
    """Raise :class:`LocalOnlyRefused` when the current scope is on, *provider*
    does not stay on this network, and the user has not allowed it (or one of
    the *also* names) for this message. Silent otherwise."""
    if not egress_ok(provider, manager=manager, config=config, also=also, model=model):
        raise LocalOnlyRefused(provider, model, manager=manager)


# --------------------------------------------------------------------------- #
# Tools that reach past this PC: in a local-only turn they always ask
# --------------------------------------------------------------------------- #
def _schema_props(tool: Any) -> dict[str, Any]:
    for attr in ("input_schema", "parameters"):
        schema = getattr(tool, attr, None)
        if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
            return schema["properties"]
    return {}


def _browser_reaches_out(tool: Any) -> bool:
    """A browser-add-on tool that acts or loads an address. Read off the tool
    itself: ``min_access`` above ``read_only`` (an unrecognised level counts
    as acting, the tools' own strictest reading), or a ``url`` argument."""
    from ..browser.tools import _ACCESS_RANK, _BrowserTool

    if not isinstance(tool, _BrowserTool):
        return False
    rank = _ACCESS_RANK.get(str(getattr(tool, "min_access", "")), _ACCESS_RANK["interactive"])
    return rank > _ACCESS_RANK["read_only"] or "url" in _schema_props(tool)


def reaches_outside(tool: Any, registry: Any = None) -> bool:
    """True when *tool* can carry this chat's words past this PC by itself
    (v1.332.0, L3): a browser tool that acts or loads an address (the add-on's
    family and computer use's isolated browser), a channel send (``notify``),
    a command or script runner, a webhook that posts later events to an
    outside address, or a pack tool (an MCP pack can be a remote service).
    Derived from the tool's class and the registry's own pack list,
    never from a name prefix. Never raises; a fault reads as True for a known
    tool (fail closed) and False for a missing one (nothing to run)."""
    if tool is None:
        return False
    try:
        name = str(getattr(tool, "name", "") or "")
        if (
            name in INTERNET_TOOLS
            or name in RUNS_COMMANDS_TOOLS
            or name in SETS_OUTSIDE_ADDRESS_TOOLS
            or name in GENERATES_MEDIA_TOOLS
            or name in CALLS_YOUR_SERVICES_TOOLS
            or name in READS_APP_RESOURCES_TOOLS
            or name in OPENS_PAGES_TOOLS
            or name in SENDS_FILES_TOOLS
        ):
            return True
        if _browser_reaches_out(tool):
            return True
        from ..comm.tools import NotifyTool
        from ..computeruse.tools import BrowseTool, WebActionTool
        from ..kits.script_tools import ScriptTool
        from ..mcp.tools import MCPRemoteTool
        from ..tools.dynamic import CommandTool

        if isinstance(tool, (NotifyTool, BrowseTool, WebActionTool, MCPRemoteTool, CommandTool, ScriptTool)):
            return True
        if registry is not None:
            try:
                if name in set(registry.mcp_names()):
                    return True
            except Exception:  # noqa: BLE001 — a double without the list
                pass
        return False
    except Exception:  # noqa: BLE001 — fail closed
        return True


def ask_first_tools(registry: Any, names: "Iterable[str] | None" = None) -> frozenset[str]:
    """The tools (of *names*, else every registered one) that must ASK in a
    local-only turn (v1.332.0, L3). The ONE list both chat lanes read: the
    stream lane cards each call in every approval mode with "Allow once"
    only, and the POST lane, which can ask nobody, does not arm them."""
    try:
        pool = list(names) if names is not None else list(registry.names())
    except Exception:  # noqa: BLE001
        return frozenset()
    out: set[str] = set()
    for n in pool:
        try:
            tool = registry.get(n)
        except Exception:  # noqa: BLE001
            tool = None
        if reaches_outside(tool, registry):
            out.add(str(n))
    return frozenset(out)


def asks_first(registry: Any, name: str, scope: "LocalOnlyScope | None" = None) -> bool:
    """True when this call must show its card whatever the approval mode:
    the turn is local only and the tool reaches outside this PC. The user's
    one-message OK for a MODEL does not cover a tool."""
    sc = scope if scope is not None else current_scope()
    if not sc.on:
        return False
    try:
        tool = registry.get(name)
    except Exception:  # noqa: BLE001
        return False
    return reaches_outside(tool, registry)


def route_flags(provider: str, manager: Any = None, model: str = "") -> dict[str, bool]:
    """The receipt keys every chat lane puts on its route object:
    ``local_only`` (this turn ran under the toggle), ``allowed_once``
    (it was answered off this network with the user's one-message OK) and,
    since v1.351.0 (G14, additive, LAST), ``on_this_network`` — whether the
    model that ANSWERED runs on the user's own network (this PC included),
    from :func:`stays_on_this_network`, the one predicate the local-only lock
    and the system prompt's "where you run" line also read. *model*
    (v1.362.0): the model that answered, so a name a proxy sends to the cloud
    reads as cloud."""
    sc = current_scope()
    here = stays_on_this_network(provider, manager, None, model)
    return {
        "local_only": bool(sc.on),
        "allowed_once": bool(sc.on and sc.allowed_once and not here),
        "on_this_network": bool(here),
    }


# --------------------------------------------------------------------------- #
# Long-term memory bases: which ones are on this PC
# --------------------------------------------------------------------------- #
def ltm_connector_is_local(connector: Any) -> bool:
    """True for a memory base that reads files on this PC (the markdown
    brain, an Obsidian vault). Every other kind — a cloud drive, Notion, an
    HTTP retrieval service, a remote machine over SSH, an MCP brain — is
    treated as remote: fail closed."""
    try:
        from ..ltm.base import MarkdownDirConnector

        return isinstance(connector, MarkdownDirConnector)
    except Exception:  # noqa: BLE001 — fail closed
        return False


def local_ltm(ltm: Any) -> Any:
    """A stand-in for *ltm* holding only its local bases (same search API),
    or *ltm* itself when every base is local. ``None`` stays ``None``."""
    if ltm is None:
        return None
    try:
        conns = list(ltm.connectors())
    except Exception:  # noqa: BLE001 — unreadable → nothing remote leaks
        conns = None
    if conns is not None and all(ltm_connector_is_local(c) for c in conns):
        return ltm
    from ..ltm.manager import LongTermMemory

    out = LongTermMemory()
    for c in conns or []:
        if ltm_connector_is_local(c):
            try:
                out.register(c)
            except Exception:  # noqa: BLE001
                continue
    return out


# --------------------------------------------------------------------------- #
# A saved chat's own setting
# --------------------------------------------------------------------------- #
#: v1.428.0: a chat that has READ an app kept on the user's own models
#: (Microsoft 365, ``connectors/ms365.py``) names that app here, in its saved
#: setup — and from then on the chat is Local only whatever the switch says:
#: its replies may quote the mail, and the next turn sends them again.
HOLDS_KEY = "local_only_holds"
_HOLD_ID_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_PENDING_HOLDS: dict[str, set[str]] = {}
_PENDING_MAX = 200
#: v1.428.0 review: the chat each linked turn was saved as. The page may link
#: a new chat's first turn BEFORE the tool reads the mail (it saves the chat
#: while the turn still runs), so a hold during a turn with no thread id looks
#: here first — never a pending hold nobody will take. One lock covers both
#: maps, so a link and a hold of the same turn can never miss each other.
_TURN_THREADS: dict[str, str] = {}
_HOLD_LOCK = __import__("threading").Lock()


def clean_holds(raw: Any) -> list[str]:
    """The app ids a saved setup holds a chat local for (sorted, valid, ≤ 8)."""
    if not isinstance(raw, list):
        return []
    return sorted({str(x) for x in raw if isinstance(x, str) and _HOLD_ID_RX.match(x)})[:8]


def setup_says_local_only_strict(setup_json: Any) -> bool:
    """:func:`setup_says_local_only` for a reader that must FAIL CLOSED
    (H-14 review): a saved setup that cannot be parsed RAISES (ValueError),
    never reads as "not Local only". An empty setup is not Local only.
    H-18: JSON that is not an object (``[1]``) is not a setup either: it
    raises too (:func:`setup_unread`)."""
    if setup_unread(setup_json):
        raise ValueError("the saved setup cannot be read")
    return setup_says_local_only(setup_json)


def setup_local_only_read(setup_json: Any) -> "bool | None":
    """A saved setup's Local only for a reader that must FAIL CLOSED and
    still say why (H-17): True (the switch, or an app's hold), False (an
    empty setup, or one that says not), None (a setup that cannot be parsed,
    or the read itself failed). Never raises."""
    try:
        return bool(setup_says_local_only_strict(setup_json))
    except Exception:  # noqa: BLE001 — cannot be parsed: unsure
        return None


def setup_local_only_or_unread(setup_json: Any) -> bool:
    """:func:`setup_local_only_read` as a yes or no, FAIL CLOSED (H-17):
    True when the saved setup says Local only OR cannot be parsed. Every
    reader where a wrong "not Local only" would let a chat's words leave
    this PC or reach a model off this network reads this one (or
    :func:`setup_local_only_read`); ``tests/test_h17_unparsed_setup_kept_home.py``
    lists them. Never raises."""
    return setup_local_only_read(setup_json) is not False


#: H-18: what a saved setup that cannot be read (not JSON, or not an object)
#: reads as for a reader that acts on it or writes it back: Local only.
UNREAD_SETUP_READS_AS: dict[str, Any] = {"local_only": True}


def setup_unread(setup_json: Any) -> bool:
    """H-18: is there a saved setup that cannot be read as one (not JSON, or
    not an object)? An empty one can be (it is ``{}``). Never raises."""
    import json

    if setup_json is None or not str(setup_json).strip():
        return False
    try:
        return not isinstance(json.loads(setup_json), dict)
    except Exception:  # noqa: BLE001 — cannot be parsed
        return True


def setup_or_local_only(setup_json: Any) -> dict[str, Any]:
    """A saved setup (a chat's or a coding session's ``setup_json``) as a
    dict, FAIL CLOSED (H-18): ``{}`` for an empty one, and for one that
    cannot be read :data:`UNREAD_SETUP_READS_AS` (Local only), never ``{}``.
    So a reader that sends on what it reads keeps the work home, and a
    writer that merges into it and saves never turns such a chat or session
    into an ordinary one. Never raises; a fresh dict every call."""
    import json

    if setup_unread(setup_json):
        return dict(UNREAD_SETUP_READS_AS)
    if setup_json is None or not str(setup_json).strip():
        return {}
    return json.loads(setup_json)


def setup_says_local_only(setup_json: Any) -> bool:
    """True when a saved thread's ``setup_json`` carries ``local_only: true``,
    or holds the chat local for an app it read (v1.428.0, :data:`HOLDS_KEY`)."""
    import json

    try:
        data = json.loads(setup_json or "{}")
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(data, dict):
        return False
    return data.get("local_only") is True or bool(clean_holds(data.get(HOLDS_KEY)))


def hold_local_only(engine: Any, thread_id: Any, app: str) -> bool:
    """Keep the saved chat *thread_id* Local only for *app* from now on
    (v1.428.0). BLOCKING (one row read + write, under the conversation write
    lock); never touches ``updated_at`` (the page's save check must not trip
    on it). False when there is no such chat or the write failed."""
    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None or not _HOLD_ID_RX.match(str(app or "")):
        return False
    try:
        import json

        from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
        from ..core.models import ChatThreadRecord as T

        with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
            row = db.get(T, tid)
            if row is None:
                return False
            try:
                setup = json.loads(row.setup_json or "{}")
            except ValueError:
                setup = {}
            if not isinstance(setup, dict):
                setup = {}
            holds = clean_holds(setup.get(HOLDS_KEY))
            if app in holds and setup.get("local_only") is True:
                return True
            setup["local_only"] = True
            setup[HOLDS_KEY] = clean_holds([*holds, app])
            row.setup_json = json.dumps(setup)
            db.add(row)
            db.commit()
        return True
    except Exception:  # noqa: BLE001 — the tool's own refusal still holds each turn
        return False


def note_pending_hold(turn_id: Any, app: str) -> str:
    """A new chat's FIRST turn has no saved chat id in its context: when the
    page has ALREADY linked the turn, answer that chat's id (the caller holds
    it now); else remember that the turn read *app*, for
    :func:`link_turn_holds` when the page links it, and answer ""."""
    tid = str(turn_id or "").strip()[:80]
    if not tid or not _HOLD_ID_RX.match(str(app or "")):
        return ""
    with _HOLD_LOCK:
        linked = _TURN_THREADS.get(tid, "")
        if linked:
            return linked
        if tid not in _PENDING_HOLDS and len(_PENDING_HOLDS) >= _PENDING_MAX:
            _PENDING_HOLDS.pop(next(iter(_PENDING_HOLDS)))
        _PENDING_HOLDS.setdefault(tid, set()).add(app)
    return ""


def link_turn_holds(turn_id: Any, thread_id: Any) -> list[str]:
    """The page linked *turn_id* to the chat it saved: remember the link (a
    hold later in this turn goes straight to the chat) and answer the apps the
    turn already read, for the caller to hold."""
    tid = str(turn_id or "").strip()[:80]
    th = str(thread_id or "").strip()[:80]
    if not tid:
        return []
    with _HOLD_LOCK:
        if th:
            if tid not in _TURN_THREADS and len(_TURN_THREADS) >= _PENDING_MAX:
                _TURN_THREADS.pop(next(iter(_TURN_THREADS)))
            _TURN_THREADS[tid] = th
        return sorted(_PENDING_HOLDS.pop(tid, set()))


def take_pending_holds(turn_id: Any) -> list[str]:
    with _HOLD_LOCK:
        return sorted(_PENDING_HOLDS.pop(str(turn_id or "").strip()[:80], set()))


# v1.435.0 (chat-first plan, Wave 3 group I, decision D3): Local only turned
# on or off FROM CHAT (``settings.records_history.ChatLocalOnlyTool``). A new
# chat's first turn has no saved id yet, so its choice waits here — keyed by
# the turn, under the SAME lock as the holds — and the link route applies it
# to the chat the page saved (``routes/chat.link_chat_turn``).
_PENDING_LOCAL: dict[str, bool] = {}


def linked_thread(turn_id: Any) -> str:
    """The saved chat the page linked *turn_id* to ("" when not linked yet)."""
    tid = str(turn_id or "").strip()[:80]
    if not tid:
        return ""
    with _HOLD_LOCK:
        return _TURN_THREADS.get(tid, "")


def pending_holds_of(turn_id: Any) -> list[str]:
    """The apps *turn_id* read that hold its (not yet saved) chat Local only —
    a peek: the link route still takes them."""
    tid = str(turn_id or "").strip()[:80]
    if not tid:
        return []
    with _HOLD_LOCK:
        return sorted(_PENDING_HOLDS.get(tid, set()))


def note_pending_local_only(turn_id: Any, on: bool) -> str:
    """A new chat's first turn turned Local only *on* (or off) before the
    chat had a saved id: when the page has ALREADY linked the turn, answer
    that chat's id (the caller writes it now); else remember the choice for
    :func:`take_pending_local_only` and answer ""."""
    tid = str(turn_id or "").strip()[:80]
    if not tid:
        return ""
    with _HOLD_LOCK:
        linked = _TURN_THREADS.get(tid, "")
        if linked:
            return linked
        if tid not in _PENDING_LOCAL and len(_PENDING_LOCAL) >= _PENDING_MAX:
            _PENDING_LOCAL.pop(next(iter(_PENDING_LOCAL)))
        _PENDING_LOCAL[tid] = on is True
    return ""


def take_pending_local_only(turn_id: Any) -> "bool | None":
    """The Local only choice a turn made before its chat was saved (None =
    none). The link route applies it with :func:`set_thread_local_only`."""
    with _HOLD_LOCK:
        return _PENDING_LOCAL.pop(str(turn_id or "").strip()[:80], None)


def set_thread_local_only(engine: Any, thread_id: Any, on: bool) -> "bool | None":
    """Switch the saved chat *thread_id* Local only *on* or off (v1.435.0,
    D3). BLOCKING (one row read + write, under the conversation write lock);
    never touches ``updated_at`` (the page's save check must not trip on it —
    the ``hold_local_only`` rule). Off never clears an app's hold: a held
    chat stays Local only. Answers the state now stored (True / False), or
    None when there is no such chat or the write failed."""
    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None:
        return None
    try:
        import json

        from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
        from ..core.models import ChatThreadRecord as T

        with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
            row = db.get(T, tid)
            if row is None:
                return None
            raw_setup = row.setup_json
            if raw_setup is None or (isinstance(raw_setup, str) and not raw_setup.strip()):
                setup: dict[str, Any] = {}
            else:
                try:
                    parsed = json.loads(raw_setup)
                except (TypeError, ValueError):
                    return None
                if not isinstance(parsed, dict):
                    return None
                setup = parsed
            holds = clean_holds(setup.get(HOLDS_KEY))
            if on is True or holds:
                setup["local_only"] = True
            else:
                setup.pop("local_only", None)
            row.setup_json = json.dumps(setup)
            db.add(row)
            db.commit()
            return setup.get("local_only") is True
    except Exception:  # noqa: BLE001 — the caller says it could not be saved
        return None


def thread_holds(engine: Any, thread_id: Any) -> list[str]:
    """The apps a saved chat is held Local only for ([] = none, or unread).
    Blocking (one row read): call it off the loop."""
    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None:
        return []
    try:
        import json

        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T

        with session_scope(engine) as db:
            row = db.exec(select(T.setup_json).where(T.id == tid)).first()
        data = json.loads(row or "{}")
        return clean_holds(data.get(HOLDS_KEY)) if isinstance(data, dict) else []
    except Exception:  # noqa: BLE001 — unread: no hold known (the tool still refuses)
        return []


def thread_local_only(engine: Any, thread_id: Any) -> bool:
    """True when the saved chat *thread_id* is switched to local only.
    Blocking (one row read): call it off the loop. A missing id, a missing
    row or any read failure is False — the caller then goes by what the
    request itself says."""
    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None:
        return False
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T

        with session_scope(engine) as db:
            row = db.exec(select(T.setup_json).where(T.id == tid)).first()
        return setup_says_local_only(row)
    except Exception:  # noqa: BLE001 — a read failure is "the body decides"
        return False


def thread_local_only_read(engine: Any, thread_id: Any) -> "bool | None":
    """:func:`thread_local_only` for a caller that must FAIL CLOSED: a read
    that fails is None, never False (H-12: a goal's try is not started on a
    guess that its chat is not Local only). A missing id or a missing row is
    False (no chat: nothing to keep home). A saved setup that cannot be
    parsed is a read that failed too (H-12, review): None. Blocking (one row
    read): call it off the loop."""
    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None:
        return False
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T

        with session_scope(engine) as db:
            row = db.exec(select(T.setup_json).where(T.id == tid)).first()
        return setup_says_local_only_strict(row)  # raises on a setup it cannot parse: unsure
    except Exception:  # noqa: BLE001 — unsure: the caller refuses
        return None


def thread_local_only_or_unread(engine: Any, thread_id: Any) -> bool:
    """:func:`thread_local_only_read` as a yes or no, FAIL CLOSED (H-14):
    True when the saved chat *thread_id* is Local only OR its switch could
    not be read. For every caller where a wrong "not Local only" would let
    something leave this PC or reach a model off this network (a voice note
    or a recording sent to a speech service, an event's words to a webhook
    or the phone, a run started on the default model). A missing id or a
    missing row is False (no chat: nothing to keep home). Blocking (one row
    read): call it off the loop. Never raises."""
    try:
        return thread_local_only_read(engine, thread_id) is not False
    except Exception:  # noqa: BLE001 — unsure: kept home
        return True


#: H-14: a door that starts work FROM a chat (a coding session, a run, a
#: goal) and could not read whether that chat is Local only starts nothing.
LOCAL_ONLY_UNREAD_START_WORDS = (
    "Whether this chat is Local only could not be read, so nothing was started and nothing was sent. "
    "Try again in a moment."
)


def may_recall_local_only_chats() -> bool:
    """True only for work that itself stays on this network: the scope is on
    and the user has NOT allowed a model off it for this message (v1.332.0).
    Everything else (a chat that is not local only, an agent run, a turn sent
    with the one-message OK) must not be handed a local-only chat's text by
    recall or a history search."""
    sc = current_scope()
    return bool(sc.on and not sc.allowed_once)


import threading as _lo_threading
import weakref as _lo_weakref

_LO_CACHE_LOCK = _lo_threading.Lock()
_LO_CONN_SEQ = 0
_LO_CACHE_MAX_CONNS = 32
# Per-engine -> {conn_id: ((total_changes, data_version, schema_version), frozenset[str])}
# Keying by conn_id avoids QueuePool round-robin thrashing across pooled
# connections while guaranteeing immediate invalidation on same-connection
# writes (`total_changes`), cross-connection/process writes (`data_version`),
# and DDL/table drops (`schema_version`).
_LO_CACHE: "_lo_weakref.WeakKeyDictionary[Any, dict[int, tuple[tuple[int, int, int], frozenset[str]]]]" = (
    _lo_weakref.WeakKeyDictionary()
)


def _local_only_cache_stamp(db: Any) -> "tuple[int, tuple[int, int, int]] | None":
    """O(1) SQLite freshness stamp for :func:`local_only_thread_ids` (PERF-5):
    returns ``(conn_id, (total_changes, data_version, schema_version))`` in ONE
    lightweight SQLite header query, or ``None`` for non-SQLite connections."""
    global _LO_CONN_SEQ
    sa_conn = db.connection()
    raw = sa_conn.connection
    driver = getattr(raw, "driver_connection", None) or raw
    total_changes = getattr(driver, "total_changes", None)
    info = getattr(raw, "info", None)
    if total_changes is None or not isinstance(info, dict):
        return None
    cid = info.get("_ij_lo_cid")
    if cid is None:
        with _LO_CACHE_LOCK:
            _LO_CONN_SEQ += 1
            cid = _LO_CONN_SEQ
        info["_ij_lo_cid"] = cid
    row = sa_conn.exec_driver_sql(
        "SELECT data_version, schema_version FROM pragma_data_version, pragma_schema_version"
    ).first()
    dv = int(row[0]) if row is not None else 0
    sv = int(row[1]) if row is not None else 0
    return int(cid), (int(total_changes), dv, sv)


def invalidate_local_only_cache(engine: Any = None) -> None:
    """Drop cached :func:`local_only_thread_ids` entries (all or one engine)."""
    with _LO_CACHE_LOCK:
        if engine is None:
            _LO_CACHE.clear()
        else:
            try:
                _LO_CACHE.pop(engine, None)
            except TypeError:
                pass


def local_only_thread_ids(engine: Any) -> "frozenset[str] | None":
    """The ids of every saved chat switched to local only (v1.332.0), or
    ``None`` when the store cannot be read (the caller then leaves past chats
    out entirely: fail closed). A chat whose saved setup cannot be parsed is
    IN the set (H-17: fail closed; every caller keeps the set's chats home).
    Cached per engine + pooled connection against SQLite ``PRAGMA data_version``
    + ``schema_version`` + ``total_changes`` so unchanged repeated reads skip
    scanning ``chatthreadrecord`` while any write or DB error invalidates /
    fails closed. Blocking: call off the loop."""
    if engine is None:
        return None
    try:
        from sqlalchemy import func, or_
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T

        with session_scope(engine) as db:
            stamp = _local_only_cache_stamp(db)
            if stamp is not None:
                cid, token = stamp
                with _LO_CACHE_LOCK:
                    try:
                        per_eng = _LO_CACHE.get(engine)
                    except TypeError:
                        per_eng = None
                    cached = per_eng.get(cid) if per_eng is not None else None
                if cached is not None and cached[0] == token:
                    return cached[1]
            rows = list(db.exec(
                select(T.id, T.setup_json).where(or_(
                    T.setup_json.contains("local_only"),  # type: ignore[union-attr]
                    # H-17: a setup that is not empty and is not JSON (cut
                    # off, damaged) may have lost its "local_only": read it.
                    # H-18: nor one that is JSON but not an object ("[1]"):
                    # every saved object starts with "{"; the read below
                    # decides, so a wider pick here only costs a parse.
                    (func.length(func.trim(T.setup_json)) > 0) & (
                        (func.json_valid(T.setup_json) == 0)
                        | (func.substr(func.trim(T.setup_json), 1, 1) != "{")),
                ))
            ))
            result = frozenset(tid for tid, setup in rows if setup_local_only_or_unread(setup))
            if stamp is not None:
                cid, token = stamp
                with _LO_CACHE_LOCK:
                    try:
                        per_eng = _LO_CACHE.get(engine)
                        if per_eng is None:
                            per_eng = {}
                            _LO_CACHE[engine] = per_eng
                        if len(per_eng) >= _LO_CACHE_MAX_CONNS and cid not in per_eng:
                            per_eng.pop(next(iter(per_eng)), None)
                        per_eng[cid] = (token, result)
                    except TypeError:
                        pass
            return result
    except Exception:  # noqa: BLE001 — unreadable: the caller fails closed
        invalidate_local_only_cache(engine)
        return None


async def effective_local_only_read(engine: Any, local_only: Any, thread_id: Any) -> "bool | None":
    """A request's local-only verdict: what the request says OR what the saved
    chat it names says, or None when the request did not say Local only and
    the saved chat's switch could not be read (H-14 review: the phone never
    sends the switch, so the saved one alone decides there). A stale client
    cannot switch a saved local-only chat off by leaving the flag out. The
    row read runs off the loop."""
    if local_only is True:
        return True
    tid = str(thread_id or "").strip()
    if not tid:
        return False
    import asyncio

    try:
        return await asyncio.to_thread(thread_local_only_read, engine, tid)
    except Exception:  # noqa: BLE001 — unsure: the caller keeps it home
        return None


async def effective_local_only(engine: Any, local_only: Any, thread_id: Any) -> bool:
    """:func:`effective_local_only_read` as a yes or no, FAIL CLOSED (H-14
    review): a saved chat whose switch could not be read is Local only, so
    nothing is sent off this network on a guess. Never raises."""
    return (await effective_local_only_read(engine, local_only, thread_id)) is not False


__all__ = [
    "INTERNET_TOOLS",
    "LOCAL_ONLY",
    "LocalOnlyRefused",
    "LocalOnlyScope",
    "PictureKeptHere",
    "PRIVATE_SUFFIXES",
    "RUNS_COMMANDS_TOOLS",
    "SETS_OUTSIDE_ADDRESS_TOOLS",
    "GENERATES_MEDIA_TOOLS",
    "CALLS_YOUR_SERVICES_TOOLS",
    "ask_first_tools",
    "asks_first",
    "check_egress",
    "current_scope",
    "effective_local_only",
    "effective_local_only_read",
    "setup_or_local_only",
    "setup_unread",
    "egress_ok",
    "endpoint_url",
    "friendly_name",
    "is_allowed_once",
    "local_ltm",
    "linked_thread",
    "local_only_scope",
    "local_only_thread_ids",
    "ltm_connector_is_local",
    "may_recall_local_only_chats",
    "make_scope",
    "model_place",
    "note_pending_local_only",
    "pending_holds_of",
    "PLACE_CLOUD",
    "PLACE_NETWORK",
    "PLACE_THIS_PC",
    "private_host",
    "reaches_outside",
    "refusal_of",
    "route_flags",
    "scoped_frames",
    "set_thread_local_only",
    "setup_says_local_only",
    "setup_says_local_only_strict",
    "setup_local_only_or_unread",
    "setup_local_only_read",
    "stays_on_this_network",
    "take_pending_local_only",
    "thread_local_only",
    "thread_local_only_or_unread",
    "thread_local_only_read",
    "LOCAL_ONLY_UNREAD_START_WORDS",
    "LOCAL_ONLY_UNREAD_SEND_WORDS",
]
