"""OpenCode CLI integration — restricted to models served by hardware you own.

OpenCode can reach three very different things through one command:

* models on YOUR machines (an OpenAI-compatible server on the LAN/Tailscale),
* models on OpenCode's hosted free tier,
* PAID remote models reached *through* one of your own proxies.

That third case is why "is the base URL local?" is not a sufficient test. A
LiteLLM proxy on your own Tailscale IP can expose an alias that simply forwards
to OpenRouter — local-looking address, real money. So a model is treated as
local only when BOTH hold:

1. its OpenCode provider's ``baseURL`` is a non-global host (private, loopback,
   or CGNAT — Tailscale's 100.64.0.0/10 reports ``is_private == False``, so the
   test is ``not is_global``), and
2. if that host is a proxy that publishes its routing table, the specific alias
   resolves to a backend that is itself local — an alias with no local backend
   is a passthrough and is excluded.

Everything else is refused rather than guessed at, because guessing wrong here
spends the user's money.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ..core import procs

log = logging.getLogger(__name__)

#: Hostnames that are always this machine / this network.
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".ts.net")

_PROBE_TIMEOUT = 4.0
#: C22-B2: Hard cap on /model/info passthrough probe response size (2 MiB).
_MAX_PASSTHROUGH_BYTES = 2 * 1024 * 1024


def binary(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """Path to the ``opencode`` executable, or None when it isn't installed."""
    found = which("opencode")
    if found:
        return found
    # npm global installs on Windows are frequently outside a GUI process' PATH.
    for cand in (
        Path.home() / "AppData" / "Roaming" / "npm" / "opencode",
        Path.home() / ".local" / "bin" / "opencode",
        Path.home() / ".opencode" / "bin" / "opencode",
    ):
        if cand.exists():
            return str(cand)
    return None


def installed(which: Callable[[str], str | None] = shutil.which) -> bool:
    return binary(which) is not None


# --- locality ------------------------------------------------------------------


def is_local_url(url: str) -> bool:
    """True when *url*'s host is on this machine or this private network.

    C7-B3: delegates to :func:`egress.private_host` so decimal/hex/octal IPs
    (e.g. ``134744072``, ``0x08080808``), unspecified ``0.0.0.0``, and special
    non-local ranges (TEST-NET ``192.0.2.0/24``, benchmark ``198.18.0.0/15``)
    are rejected consistently with the rest of Local-only egress enforcement.
    """
    raw = str(url or "").strip()
    if not raw or "://" not in raw:
        return False
    try:
        parsed = urlparse(raw)
        if (parsed.scheme or "").lower() not in ("http", "https") or not parsed.hostname:
            return False
    except Exception:  # noqa: BLE001 — an unparseable URL is simply not local
        return False
    from .egress import private_host

    return bool(private_host(raw))


# --- OpenCode's own config -----------------------------------------------------


#: When set (non-blank), the ONLY folder OpenCode's config is read from — for
#: daemons that must not see the developer's own setup: the test suite and the
#: processes it starts (``tests/conftest.py``), the end-to-end launcher and the
#: scratch stacks. The developer's OpenCode config points at their real model
#: gateway, and reading it makes the daemon ask that gateway ``/model/info``
#: at every start (the gateway-key review).
CONFIG_DIR_ENV = "IRONJARVIS_OPENCODE_CONFIG_DIR"


def opencode_config_paths(environ: Any = None) -> list[Path]:
    """Where OpenCode's config is read from: :data:`CONFIG_DIR_ENV` alone when
    it is set, else ``~/.config/opencode`` and ``$XDG_CONFIG_HOME/opencode``."""
    env = os.environ if environ is None else environ
    override = str(env.get(CONFIG_DIR_ENV) or "").strip()
    if override:
        base = Path(override)
        return [base / "opencode.jsonc", base / "opencode.json"]
    home = Path.home()
    out = [
        home / ".config" / "opencode" / "opencode.jsonc",
        home / ".config" / "opencode" / "opencode.json",
    ]
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg:
        out += [
            Path(xdg) / "opencode" / "opencode.jsonc",
            Path(xdg) / "opencode" / "opencode.json",
        ]
    return out


def _config_paths() -> list[Path]:
    return opencode_config_paths()


def _strip_jsonc(raw: str) -> str:
    """Drop // and /* */ comments so ``json`` can read a .jsonc file."""
    raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", raw)


def config_providers(paths: list[Path] | None = None) -> dict[str, str]:
    """``{provider_id: base_url}`` from OpenCode's config ("" when unset)."""
    out: dict[str, str] = {}
    for path in paths if paths is not None else _config_paths():
        try:
            if not path.is_file():
                continue
            data = json.loads(_strip_jsonc(path.read_text("utf-8")))
        except Exception:  # noqa: BLE001 — a broken config never breaks detection
            continue
        for pid, spec in (data.get("provider") or {}).items():
            if not isinstance(spec, dict):
                continue
            base = str(((spec.get("options") or {}).get("baseURL") or "")).strip()
            out.setdefault(str(pid), base)
    return out


# --- model listing --------------------------------------------------------------


def _run(argv: list[str], timeout: float = 25.0) -> tuple[int, str, str]:
    # `core.procs.run` (v1.333.0): a timeout kills the whole tree (opencode is
    # an npm shim) and the drain is bounded; it still raises TimeoutExpired.
    # Strip daemon-only auth tokens before spawning (C6-B7).
    from .claude_models import scrub_daemon_env

    res = procs.run(argv, timeout=timeout, env=scrub_daemon_env()).check_timeout()  # fixed argv, no shell
    return res.returncode, procs.text(res.stdout, "utf-8"), procs.text(res.stderr, "utf-8")


def list_models(runner: Callable[..., tuple[int, str, str]] | None = None,
                which: Callable[[str], str | None] = shutil.which) -> list[str]:
    """Every ``provider/model`` OpenCode knows about, local or not."""
    exe = binary(which)
    if not exe:
        return []
    try:
        code, out, _err = (runner or _run)([exe, "models"])
    except Exception:  # noqa: BLE001 — detection never raises
        return []
    if code != 0:
        return []
    return [
        ln.strip()
        for ln in out.splitlines()
        if "/" in ln.strip() and not ln.strip().startswith(("#", "-", "$"))
    ]


def _passthrough_aliases(
    base_url: str,
    http_get: Callable[..., Any] | None = None,
    headers: dict[str, str] | None = None,
) -> set[str] | None:
    """Aliases a proxy forwards to a REMOTE backend (so: not local), or
    ``None`` when a proxy answered HTTP 401/403/5xx (fail closed: caller skips
    every alias of that proxy provider rather than assuming they are local).

    Reads a LiteLLM-style ``/model/info``. An entry whose backend ``api_base``
    is missing, or is itself a public host, is a passthrough — the request
    leaves your network even though the proxy in front of it did not.
    HTTP 404/405 (ordinary Ollama/vLLM servers without ``/model/info``) or a
    transport error returns an empty set so provider-level locality still
    applies.

    *headers* (the gateway-key fix): the saved key of the Iron Jarvis
    endpoint that IS this server (``FleetRegistry.headers_for_url``). The
    user's OpenCode points at their keyed LiteLLM gateway, and this read went
    out bare on every daemon boot — and on every app the test suite started.
    Passed to *http_get* only when there are some.
    """
    root = (base_url or "").strip().rstrip("/")
    for suffix in ("/v1", "/chat/completions"):
        if root.endswith(suffix):
            root = root[: -len(suffix)].rstrip("/")
    out: set[str] = set()
    # C22-B2 (P0): Validate proxy root against IMDS, link-local, DNS rebinding,
    # and reserved loopback control ports BEFORE sending vaulted headers.
    from ..fleet.anthropic_compat import address_problem as _fleet_addr_problem
    from ..fleet.probes import _probe_dns_guard_active, _probe_dns_is_custom_stub

    eff_dns = False
    if _probe_dns_is_custom_stub():
        eff_dns = True
    elif http_get is None and not _probe_dns_guard_active():
        import httpx as _httpx

        from ..core import http as _core_http_check

        eff_dns = (
            getattr(_core_http_check.get, "__module__", "") == "iron_jarvis.core.http"
            and getattr(_core_http_check.client, "__module__", "") == "iron_jarvis.core.http"
            and getattr(_httpx.Client, "__module__", "").startswith("httpx")
        )
    if not root or _fleet_addr_problem(root, keyed=False, resolve_dns=eff_dns):
        return None
    try:
        url = f"{root}/model/info"
        data: Any = None
        use_streaming = False
        if http_get is None:
            import httpx as _httpx

            from ..core import http as _http

            use_streaming = (
                getattr(_http.get, "__module__", "") == "iron_jarvis.core.http"
                and getattr(_httpx.Client, "__module__", "").startswith("httpx")
            )
            if not use_streaming:
                def http_get(u: str, headers: dict[str, str] | None = None) -> Any:  # type: ignore[misc]
                    # C7-B1: never route local proxy /model/info probes (or gateway
                    # keys) through ambient HTTP_PROXY/HTTPS_PROXY env vars.
                    return _http.get(
                        u,
                        headers=headers or {},
                        timeout=_PROBE_TIMEOUT,
                        follow_redirects=False,
                        trust_env=False,
                    )

        if use_streaming:
            from ..core import http as _http
            from ..fleet.probes import _probe_headers, _read_bounded_raw_bytes

            with _http.client(
                timeout=_PROBE_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                stream_fn = getattr(client, "stream", None)
                if callable(stream_fn):
                    with stream_fn("GET", url, headers=_probe_headers(headers)) as resp:
                        status = getattr(resp, "status_code", None)
                        if isinstance(status, int):
                            if status in (404, 405):
                                return out
                            if not (200 <= status < 300):
                                return None
                        try:
                            raw_bytes = _read_bounded_raw_bytes(resp, _MAX_PASSTHROUGH_BYTES)
                            data = json.loads(raw_bytes.decode("utf-8"))
                        except Exception:  # noqa: BLE001 — overflow / bomb / non-JSON fails closed
                            return None
                else:
                    resp = client.get(url, headers=dict(headers) if headers else {})
                    status = getattr(resp, "status_code", None)
                    if isinstance(status, int):
                        if status in (404, 405):
                            return out
                        if not (200 <= status < 300):
                            return None
                    resp_headers = getattr(resp, "headers", None)
                    if resp_headers is not None and hasattr(resp_headers, "get"):
                        cl = str(resp_headers.get("content-length") or "").strip()
                        if cl.isdigit() and int(cl) > _MAX_PASSTHROUGH_BYTES:
                            return None
                    raw_content = getattr(resp, "content", None)
                    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > _MAX_PASSTHROUGH_BYTES:
                        return None
                    if not hasattr(resp, "json"):
                        return None
                    try:
                        data = resp.json()
                    except Exception:  # noqa: BLE001
                        return None
        else:
            assert http_get is not None
            resp = http_get(url, headers=dict(headers)) if headers else http_get(url)
            status = getattr(resp, "status_code", None)
            if isinstance(status, int):
                if status in (404, 405):
                    return out  # ordinary Ollama/vLLM/LM Studio without /model/info
                if not (200 <= status < 300):
                    # C7-B3: fail closed on redirects (3xx), auth refusals (401/403),
                    # rate limits (429), and server errors (5xx).
                    return None
            resp_headers = getattr(resp, "headers", None)
            if resp_headers is not None and hasattr(resp_headers, "get"):
                cl = str(resp_headers.get("content-length") or "").strip()
                if cl.isdigit() and int(cl) > _MAX_PASSTHROUGH_BYTES:
                    return None
            raw_content = getattr(resp, "content", None)
            if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > _MAX_PASSTHROUGH_BYTES:
                return None
            if not hasattr(resp, "json"):
                return None
            try:
                data = resp.json()
            except Exception:  # noqa: BLE001 — non-JSON 200 (e.g. login HTML) fails closed
                return None
        if not isinstance(data, dict):
            return None
    except Exception as exc:  # noqa: BLE001 — fail closed on non-404/405 HTTP errors
        err_resp = getattr(exc, "response", None)
        err_status = getattr(err_resp, "status_code", None)
        if isinstance(err_status, int):
            if err_status in (404, 405):
                return out
            return None
        return out
    from .egress import is_cloud_model_name

    raw_rows = (data or {}).get("data")
    if raw_rows is None:
        raw_rows = []
    if not isinstance(raw_rows, list):
        return None
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("model_name") or "").strip()
        if not name:
            continue
        params = row.get("litellm_params")
        if not isinstance(params, dict):
            # C18-B7: fail closed on malformed litellm_params instead of crashing.
            out.add(name)
            continue
        api_base = str(params.get("api_base") or "").strip()
        upstream_model = str(params.get("model") or "").strip()
        if (
            not api_base
            or not is_local_url(api_base)
            or (upstream_model and is_cloud_model_name(upstream_model))
        ):
            out.add(name)
    return out


def local_models(
    *,
    runner: Callable[..., tuple[int, str, str]] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    providers: dict[str, str] | None = None,
    http_get: Callable[..., Any] | None = None,
    headers_for: Callable[[str], dict[str, str]] | None = None,
) -> list[str]:
    """``provider/model`` entries genuinely served by hardware the user owns.

    ``headers_for`` (the gateway-key fix) answers the saved key's headers for
    a provider address (``FleetRegistry.headers_for_url``)."""
    from .egress import is_cloud_model_name

    provs = providers if providers is not None else config_providers()
    local_provs = {pid: url for pid, url in provs.items() if url and is_local_url(url)}
    if not local_provs:
        return []
    passthrough: dict[str, set[str] | None] = {}
    for pid, url in local_provs.items():
        headers: dict[str, str] = {}
        if headers_for is not None:
            try:
                headers = dict(headers_for(url) or {})
            except Exception:  # noqa: BLE001 — read without a key
                headers = {}
        passthrough[pid] = _passthrough_aliases(url, http_get, headers)
    out: list[str] = []
    for entry in list_models(runner=runner, which=which):
        pid, _, model = entry.partition("/")
        if pid not in local_provs:
            continue  # hosted/remote provider (e.g. OpenCode's own free tier)
        pt = passthrough.get(pid)
        if pt is None:
            continue  # C7-B3: proxy returned 401/403/5xx — fail closed
        if model in pt:
            continue  # local-looking proxy alias that forwards off-network
        if is_cloud_model_name(model) or is_cloud_model_name(entry):
            continue  # C7-B3: Ollama :cloud/-cloud model runs off this network
        out.append(entry)
    return out


def allowed_models(config: Any, **kw: Any) -> list[str]:
    """The models this install may use: an explicit allowlist, else auto-detect.

    ``opencode_local_models`` (CSV) is the user's override and wins outright —
    detection is a convenience, not a cage.
    """
    raw = (getattr(config, "opencode_local_models", "") or "").strip()
    if raw:
        return [m.strip() for m in raw.split(",") if m.strip()]
    return local_models(**kw)
