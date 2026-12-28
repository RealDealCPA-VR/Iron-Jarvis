"""Pi configuration management and local-engine sync (v1.798.0).

Reads and writes Pi's own config files under :func:`iron_jarvis.hosted.pi.agent_dir`
(``PI_CODING_AGENT_DIR``, else ``~/.pi/agent``):

* ``models.json`` — custom providers and their models.
* ``settings.json`` — ``defaultProvider``, ``defaultModel``,
  ``defaultThinkingLevel``, ``compaction``, ``packages``, plus any user keys.
* Read-only overview of ``extensions/``, ``skills/``, ``prompts/``, and
  ``APPEND_SYSTEM.md``.

Security and data-safety invariants:

1. **No raw secrets on GET.** Plaintext ``apiKey`` values on disk are NEVER
   returned. Only env-var references (``OPENAI_API_KEY``, ``$OPENAI_API_KEY``,
   ``${OPENAI_API_KEY}``) are surfaced in ``apiKeyEnv``; raw secrets return
   ``hasApiKey: true, apiKeyEnv: ""``.
2. **Existing keys preserved on PUT.** Omitting or sending an empty ``apiKey``
   (with ``clearApiKey`` falsy) keeps the existing on-disk ``apiKey`` intact.
3. **Unknown keys preserved.** Custom top-level, provider-level, model-level,
   and nested ``compaction`` keys in ``models.json`` and ``settings.json``
   survive every edit and local-engine sync untouched.
4. **Atomic writes with ``.bak`` backups.** Every file modification backs up
   the existing file to ``<file>.bak`` and writes via a unique sibling temp
   file + ``os.replace`` under a process lock.
5. **Blocking I/O off the event loop.** Every function here is BLOCKING and
   must be called through ``asyncio.to_thread`` from async routes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..providers import egress as _egress
from . import pi as P

log = logging.getLogger(__name__)

#: Serializes read-modify-write cycles on ``models.json`` / ``settings.json``.
_CONFIG_LOCK = threading.RLock()

#: Maximum size of a Pi config JSON file we will read or rewrite.
MAX_CONFIG_BYTES = 2_000_000
#: Bounds on submitted lists and directory scans.
MAX_PROVIDERS = 100
MAX_MODELS_PER_PROVIDER = 500
MAX_PACKAGES = 200
MAX_RESOURCE_ITEMS = 200

DEFAULT_API = "openai-completions"
#: Placeholder key written when syncing a keyless local OpenAI-compatible engine
#: into Pi's ``models.json`` (only when no ``apiKey`` exists yet for that entry).
SYNC_LOCAL_DEFAULT_API_KEY = "not-needed"
#: Short bounded timeout for optional local-engine ``/v1/models`` fallback probe.
LOCAL_PROBE_TIMEOUT_S = 1.5

#: Display labels for Iron Jarvis's local inference engine kinds.
KIND_LABELS: dict[str, str] = {
    "omlx": "oMLX",
    "vllm": "vLLM",
    "tensorfold": "TensorFold",
    "strata": "Strata",
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
    "llamacpp": "llama.cpp",
    "litellm": "LiteLLM",
    "openai-compat": "Local OpenAI",
}

_PROVIDER_ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_API_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_ENV_VAR_BARE_RX = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_ENV_VAR_DOLLAR_RX = re.compile(r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]{0,63})\}|([A-Za-z_][A-Za-z0-9_]{0,63}))$")
#: Valid user-supplied ``apiKeyEnv`` inputs: ``VAR``, ``$VAR``, or ``${VAR}``
#: (rejecting ``!command`` shell directives, whitespace, and control chars).
_VALID_ENV_INPUT_RX = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]{0,63}|\$[A-Za-z_][A-Za-z0-9_]{0,63}|\$\{[A-Za-z_][A-Za-z0-9_]{0,63}\})$"
)
#: Credential prefixes that can look all-uppercase; never misclassify as an env var.
_SECRET_LIKE_PREFIXES: tuple[str, ...] = (
    "AKIA",
    "ASIA",
    "AIZA",
    "SK_",
    "PK_",
    "RK_",
    "GH_",
    "GLPAT_",
    "XOX",
)
_KNOWN_INPUT_KINDS = frozenset({"text", "image"})
_VALID_THINKING_LEVELS = frozenset(P.EFFORTS)


class PiConfigError(Exception):
    """A validation or file-safety refusal with a plain user-facing sentence."""

    def __init__(self, sentence: str, status: int = 400) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def extract_env_var(raw: Any) -> str:
    """Return the referenced environment variable name when *raw* is an env-var
    reference (``OPENAI_API_KEY``, ``$OPENAI_API_KEY``, ``${OPENAI_API_KEY}``),
    else ``""``. Never echoes literal secrets or ``!command`` directives."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s or s.startswith("!"):
        return ""
    m = _ENV_VAR_DOLLAR_RX.match(s)
    if m:
        return m.group(1) or m.group(2) or ""
    if "_" in s and _ENV_VAR_BARE_RX.match(s) and not s.startswith(_SECRET_LIKE_PREFIXES):
        return s
    return ""


def validate_base_url(url: Any) -> str:
    """Validate that a provider ``baseUrl`` is an ``http://`` or ``https://`` URL
    with a host and no embedded credentials or control characters."""
    if not isinstance(url, str):
        raise PiConfigError("Each provider needs a base URL starting with http:// or https://.", 400)
    raw = url.strip()
    if not raw:
        raise PiConfigError("Each provider needs a base URL starting with http:// or https://.", 400)
    if len(raw) > 2048 or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in raw):
        raise PiConfigError("Provider base URL cannot contain spaces or control characters.", 400)
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise PiConfigError("Provider base URL is not a valid http:// or https:// address.", 400) from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise PiConfigError("Provider base URL must start with http:// or https:// and include a host.", 400)
    if parts.username is not None or parts.password is not None:
        raise PiConfigError("Provider base URL cannot include a username or password; use the API key field instead.", 400)
    return raw


def normalize_local_base_url(url: str, *, api: str = DEFAULT_API) -> str:
    """Normalize an Iron Jarvis local endpoint URL to the base URL Pi expects
    (``<root>/v1`` for OpenAI-compatible APIs, ``<root>`` for Anthropic)."""
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    low = raw.lower()
    if api == "anthropic-messages":
        for suffix in ("/v1/messages", "/messages"):
            if low.endswith(suffix):
                raw = raw[: -len(suffix)].rstrip("/")
                break
        return raw
    for suffix in ("/v1/chat/completions", "/chat/completions", "/v1/models", "/api/chat", "/api/generate", "/api/tags"):
        if low.endswith(suffix):
            raw = raw[: -len(suffix)].rstrip("/")
            low = raw.lower()
            break
    if not low.endswith("/v1"):
        raw = f"{raw}/v1"
    return raw


def _read_json_file(
    path: Path,
    *,
    strict_size: bool = False,
    strict_parse: bool = False,
) -> dict[str, Any]:
    """Read a JSON object from *path*. Returns ``{}`` when absent (or when
    unreadable and ``strict_parse=False``).

    When ``strict_parse=True`` (used before writes/syncs), an existing file
    that cannot be read, contains malformed JSON, or is not a JSON object
    raises :class:`PiConfigError` so existing config is never silently wiped."""
    try:
        if not path.exists():
            return {}
        if not path.is_file():
            if strict_parse:
                raise PiConfigError(f"Pi's {path.name} is not a regular file, so nothing was changed.", 400)
            return {}
        size = path.stat().st_size
        if size > MAX_CONFIG_BYTES:
            if strict_size or strict_parse:
                raise PiConfigError(f"Pi's {path.name} is larger than 2 MB and was not modified.", 400)
            return {}
        text = path.read_text(encoding="utf-8")
        if text.startswith("\ufeff"):
            text = text[1:]
        data = json.loads(text)
        if not isinstance(data, dict):
            if strict_parse:
                raise PiConfigError(
                    f"Pi's {path.name} must contain a JSON object, so nothing was changed.",
                    400,
                )
            return {}
        return data
    except PiConfigError:
        raise
    except ValueError:
        if strict_parse:
            raise PiConfigError(
                f"Pi's {path.name} contains invalid JSON, so nothing was changed. Fix or back up that file first.",
                400,
            ) from None
        log.debug("could not parse Pi config file %s", path.name, exc_info=True)
        return {}
    except OSError:
        if strict_parse:
            raise PiConfigError(f"Pi's {path.name} could not be read, so nothing was changed.", 400) from None
        log.debug("could not read Pi config file %s", path.name, exc_info=True)
        return {}


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Write *data* atomically to *path* after saving an atomic ``.bak`` copy
    of any pre-existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        bak = path.with_name(path.name + ".bak")
        bak_tmp = path.with_name(f"{path.name}.bak.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(bak_tmp, "wb") as fh:
                fh.write(path.read_bytes())
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(bak_tmp, bak)
        finally:
            if bak_tmp.exists():
                with contextlib.suppress(OSError):
                    bak_tmp.unlink()
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


def _pos_int_or_none(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int) and val > 0:
        return val
    if isinstance(val, float) and val > 0 and val.is_integer():
        return int(val)
    return None


def _read_model_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    mid = str(raw.get("id") or "").strip()
    if not mid:
        return None
    name = str(raw.get("name") or mid).strip() or mid
    reasoning = bool(raw.get("reasoning"))
    raw_input = raw.get("input")
    if isinstance(raw_input, list):
        inputs = [str(x).strip() for x in raw_input if isinstance(x, str) and str(x).strip()]
    else:
        inputs = []
    if not inputs:
        inputs = ["text"]
    return {
        "id": mid,
        "name": name,
        "reasoning": reasoning,
        "input": inputs,
        "contextWindow": _pos_int_or_none(raw.get("contextWindow")),
        "maxTokens": _pos_int_or_none(raw.get("maxTokens")),
    }


def _read_providers(doc: dict[str, Any]) -> list[dict[str, Any]]:
    raw_providers = doc.get("providers")
    if not isinstance(raw_providers, dict):
        return []
    out: list[dict[str, Any]] = []
    for pid, pdata in raw_providers.items():
        if not isinstance(pid, str) or not pid.strip() or not isinstance(pdata, dict):
            continue
        raw_key = pdata.get("apiKey")
        key_str = raw_key.strip() if isinstance(raw_key, str) else ""
        env_name = extract_env_var(key_str) if key_str else ""
        models_raw = pdata.get("models")
        models = [
            row
            for row in (_read_model_row(m) for m in (models_raw if isinstance(models_raw, list) else []))
            if row is not None
        ]
        out.append({
            "id": pid.strip(),
            "baseUrl": str(pdata.get("baseUrl") or "").strip(),
            "api": str(pdata.get("api") or DEFAULT_API).strip() or DEFAULT_API,
            "hasApiKey": bool(key_str),
            "apiKeyEnv": env_name,
            "models": models,
        })
    return out


def _read_settings(doc: dict[str, Any]) -> dict[str, Any]:
    raw_comp = doc.get("compaction")
    if isinstance(raw_comp, dict):
        compaction: dict[str, Any] = dict(raw_comp)
        compaction["enabled"] = bool(raw_comp.get("enabled", True))
    else:
        compaction = {"enabled": True}
    raw_pkgs = doc.get("packages")
    packages: list[Any] = []
    if isinstance(raw_pkgs, list):
        for p in raw_pkgs[:MAX_PACKAGES]:
            if isinstance(p, str) and p.strip():
                packages.append(p.strip())
            elif isinstance(p, dict):
                packages.append(dict(p))
    return {
        "defaultProvider": str(doc.get("defaultProvider") or "").strip(),
        "defaultModel": str(doc.get("defaultModel") or "").strip(),
        "defaultThinkingLevel": str(doc.get("defaultThinkingLevel") or "").strip(),
        "compaction": compaction,
        "packages": packages,
    }


def read_resources(agent: Path) -> dict[str, Any]:
    """Read-only bounded scan of ``<agent>/{extensions,skills,prompts}`` and
    ``APPEND_SYSTEM.md``."""

    def _list_dir(name: str) -> list[str]:
        target = agent / name
        try:
            if not target.is_dir():
                return []
            items: list[str] = []
            with os.scandir(target) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    items.append(entry.name)
                    if len(items) >= MAX_RESOURCE_ITEMS:
                        break
            items.sort(key=str.lower)
            return items
        except OSError:
            return []

    has_append = False
    try:
        has_append = (agent / "APPEND_SYSTEM.md").is_file()
    except OSError:
        has_append = False
    return {
        "extensions": _list_dir("extensions"),
        "skills": _list_dir("skills"),
        "prompts": _list_dir("prompts"),
        "hasAppendSystem": has_append,
    }


def _probe_local_models(base_url: str, headers: dict[str, str] | None = None) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Best-effort short bounded ``GET <base_url>/models`` for a configured local
    OpenAI-compatible engine when no cached sampler snapshot exists yet."""
    import inspect

    import httpx

    models: list[dict[str, str]] = []
    ctx_map: dict[str, int] = {}
    url = base_url.rstrip("/") + "/models"
    try:
        # C10-A14 (P2): Disable ambient proxies (trust_env=False) and redirects
        # so local fleet Authorization headers never leak to HTTP_PROXY and LAN
        # probes do not break under corporate proxy env vars.
        cls = httpx.Client
        real_cls = getattr(getattr(httpx, "_client", None), "Client", None)
        if real_cls is not None and cls is real_cls:
            client_cm = cls(timeout=LOCAL_PROBE_TIMEOUT_S, follow_redirects=False, trust_env=False)
        else:
            try:
                sig_params = inspect.signature(cls).parameters
                has_varkw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                )
                extra: dict[str, Any] = {}
                if has_varkw or "follow_redirects" in sig_params:
                    extra["follow_redirects"] = False
                if has_varkw or "trust_env" in sig_params:
                    extra["trust_env"] = False
                client_cm = cls(timeout=LOCAL_PROBE_TIMEOUT_S, **extra)
            except (TypeError, ValueError):
                client_cm = cls(timeout=LOCAL_PROBE_TIMEOUT_S, follow_redirects=False)
        with client_cm as client:
            resp = client.get(url, headers=headers or {})
        if not (200 <= resp.status_code < 300):
            return models, ctx_map
        body = resp.json()
        rows = body.get("data") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            return models, ctx_map
        seen: set[str] = set()
        for row in rows[:MAX_MODELS_PER_PROVIDER]:
            if not isinstance(row, dict):
                continue
            mid = str(row.get("id") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            models.append({"id": mid, "name": mid})
            cw = _pos_int_or_none(row.get("context_length")) or _pos_int_or_none(row.get("max_model_len"))
            if cw is not None:
                ctx_map[mid] = cw
    except Exception:  # noqa: BLE001 — offline or unreachable local engine is normal
        return [], {}
    return models, ctx_map


def _iter_local_candidates(platform: Any) -> list[dict[str, Any]]:
    """Extract configured local-engine node specs from ``platform.fleet`` (or
    fallback ``platform.config``) without importing the ``fleet`` package."""
    fleet = getattr(platform, "fleet", None) if platform is not None else None
    out: list[dict[str, Any]] = []
    if fleet is not None and callable(getattr(fleet, "nodes", None)):
        try:
            raw_nodes = list(fleet.nodes())
        except Exception:  # noqa: BLE001
            raw_nodes = []
        headers_fn = getattr(fleet, "headers_for", None)
        for node in raw_nodes:
            if not getattr(node, "enabled", True):
                continue
            if getattr(node, "parent_id", ""):
                continue  # topology children route through their proxy
            if getattr(node, "source", "") == "peer":
                continue  # paired computers' servers are relayed, not direct local URLs
            base_url = str(getattr(node, "base_url", "") or "").strip()
            if not base_url:
                continue
            headers: dict[str, str] = {}
            if callable(headers_fn):
                with contextlib.suppress(Exception):
                    headers = dict(headers_fn(node) or {})
            out.append({
                "id": str(getattr(node, "id", "") or "").strip(),
                "label": str(getattr(node, "label", "") or "").strip(),
                "kind": str(getattr(node, "kind", "unknown") or "unknown").strip().lower(),
                "protocol": str(getattr(node, "protocol", "openai") or "openai").strip().lower(),
                "base_url": base_url,
                "default_model": str(getattr(node, "default_model", "") or "").strip(),
                "headers": headers,
            })
        return out

    cfg = getattr(platform, "config", None) if platform is not None else None
    if cfg is None:
        return []
    if getattr(cfg, "ollama_base_url", None):
        out.append({
            "id": "ollama",
            "label": "Ollama",
            "kind": "ollama",
            "protocol": "openai",
            "base_url": str(cfg.ollama_base_url).strip(),
            "default_model": str(getattr(cfg, "ollama_model", "") or "").strip(),
            "headers": {},
        })
    if getattr(cfg, "custom_base_url", None):
        out.append({
            "id": "custom",
            "label": "Custom endpoint",
            "kind": "openai-compat",
            "protocol": "openai",
            "base_url": str(cfg.custom_base_url).strip(),
            "default_model": str(getattr(cfg, "custom_model", "") or "").strip(),
            "headers": {},
        })
    for raw in getattr(cfg, "fleet_nodes", None) or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("enabled") is False or raw.get("parent_id") or raw.get("source") == "peer":
            continue
        base_url = str(raw.get("base_url") or "").strip()
        nid = str(raw.get("id") or "").strip()
        if not nid or not base_url:
            continue
        out.append({
            "id": nid,
            "label": str(raw.get("label") or "").strip(),
            "kind": str(raw.get("kind") or "unknown").strip().lower(),
            "protocol": str(raw.get("protocol") or "openai").strip().lower(),
            "base_url": base_url,
            "default_model": str(raw.get("default_model") or "").strip(),
            "headers": {},
        })
    return out


def _discover_local_engines_full(
    platform: Any = None,
    fleet_sampler: Any = None,
    *,
    probe_missing: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """BLOCKING-light: inspect Iron Jarvis's configured local OpenAI-compatible
    engines (``oMLX``, ``vLLM``, ``TensorFold``, ``Strata``, Ollama, LM Studio,
    llama.cpp, LiteLLM, local custom endpoints). Uses cached sampler snapshots
    and ``default_model`` first; falls back to a short bounded ``/v1/models``
    probe only when a node has no cached models yet and probing is enabled."""
    from ..providers import local_servers_seen as _lss

    candidates = _iter_local_candidates(platform)
    engines: list[dict[str, Any]] = []
    ctx_by_engine: dict[str, dict[str, int]] = {}
    seen_ids: set[str] = set()
    latest_fn = getattr(fleet_sampler, "latest", None) if fleet_sampler is not None else None

    for cand in candidates:
        eid = cand["id"]
        if not eid or eid in seen_ids:
            continue
        raw_url = cand["base_url"]
        try:
            validated_url = validate_base_url(raw_url)
        except PiConfigError:
            continue
        if not _egress.private_host(validated_url):
            continue
        api = "anthropic-messages" if cand["protocol"] == "anthropic" else DEFAULT_API
        norm_url = normalize_local_base_url(validated_url, api=api)
        if not norm_url:
            continue
        kind = cand["kind"]
        raw_label = cand["label"]
        if raw_label and not (raw_label == "Custom endpoint" and kind in KIND_LABELS):
            label = raw_label
        else:
            label = KIND_LABELS.get(kind) or raw_label or eid

        models: list[dict[str, str]] = []
        seen_models: set[str] = set()
        ctx_map: dict[str, int] = {}

        if callable(latest_fn):
            snap = None
            with contextlib.suppress(Exception):
                snap = latest_fn(eid)
            snap_models = getattr(snap, "models", None) if snap is not None else None
            for m in snap_models or []:
                mid = str(getattr(m, "id", "") or "").strip()
                if not mid or mid in seen_models:
                    continue
                seen_models.add(mid)
                models.append({"id": mid, "name": mid})
                cw = _pos_int_or_none(getattr(m, "context_length", None)) or _pos_int_or_none(
                    getattr(m, "max_model_len", None)
                )
                if cw is not None:
                    ctx_map[mid] = cw

        default_model = cand["default_model"]
        if default_model and default_model not in seen_models:
            seen_models.add(default_model)
            models.append({"id": default_model, "name": default_model})

        if not models and probe_missing and not _lss.PROBE_FORCED_OFF and api == DEFAULT_API:
            probed_models, probed_ctx = _probe_local_models(norm_url, headers=cand["headers"])
            models.extend(probed_models)
            ctx_map.update(probed_ctx)

        seen_ids.add(eid)
        engines.append({
            "id": eid,
            "label": label,
            "baseUrl": norm_url,
            "api": api,
            "models": models,
        })
        ctx_by_engine[eid] = ctx_map

    return engines, ctx_by_engine


def discover_local_engines(
    platform: Any = None,
    fleet_sampler: Any = None,
    *,
    probe_missing: bool = True,
) -> list[dict[str, Any]]:
    """Public shape of configured local engines for ``GET /build/app/pi/config``."""
    engines, _ = _discover_local_engines_full(platform, fleet_sampler, probe_missing=probe_missing)
    return engines


def read_config(
    platform: Any = None,
    fleet_sampler: Any = None,
    *,
    agent_dir: Path | None = None,
    probe_missing: bool = True,
    local_engines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """BLOCKING: read Pi's sanitized configuration, resources, and Iron Jarvis's
    configured local engines. NEVER returns raw ``apiKey`` values."""
    agent = Path(agent_dir) if agent_dir is not None else P.agent_dir()
    with _CONFIG_LOCK:
        models_doc = _read_json_file(agent / "models.json")
        settings_doc = _read_json_file(agent / "settings.json")
    engines = (
        list(local_engines)
        if local_engines is not None
        else discover_local_engines(platform, fleet_sampler, probe_missing=probe_missing)
    )
    return {
        "agent_dir": str(agent),
        "providers": _read_providers(models_doc),
        "settings": _read_settings(settings_doc),
        "resources": read_resources(agent),
        "localEngines": engines,
    }


def _validate_and_merge_model(raw: Any, existing: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PiConfigError("Each model entry must be an object with an id.", 400)
    mid = str(raw.get("id") or "").strip()
    if not mid or len(mid) > 160 or any(ord(c) < 32 or ord(c) == 127 for c in mid):
        raise PiConfigError("Each model needs a valid id.", 400)
    merged: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    merged["id"] = mid
    name = str(raw.get("name") or "").strip() if "name" in raw else str(merged.get("name") or "")
    merged["name"] = name or mid
    if "reasoning" in raw:
        merged["reasoning"] = bool(raw.get("reasoning"))
    elif "reasoning" not in merged:
        merged["reasoning"] = False
    if "input" in raw:
        raw_in = raw.get("input")
        if not isinstance(raw_in, list):
            raise PiConfigError(f'Model "{mid}" input must be a list (for example ["text"] or ["text", "image"]).', 400)
        cleaned_in = [str(x).strip() for x in raw_in if isinstance(x, str) and str(x).strip()]
        bad = [x for x in cleaned_in if x not in _KNOWN_INPUT_KINDS]
        if bad:
            raise PiConfigError(f'Model "{mid}" has an unsupported input kind: {bad[0]}.', 400)
        merged["input"] = cleaned_in or ["text"]
    elif "input" not in merged:
        merged["input"] = ["text"]
    for field in ("contextWindow", "maxTokens"):
        if field in raw:
            val = raw.get(field)
            if val is None or val == "":
                merged.pop(field, None)
            else:
                num = _pos_int_or_none(val)
                if num is None:
                    raise PiConfigError(f'Model "{mid}" {field} must be a positive whole number.', 400)
                merged[field] = num
    return merged


def _validate_and_merge_providers(
    incoming: list[dict[str, Any]],
    existing_doc: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(incoming, list):
        raise PiConfigError("Providers must be a list.", 400)
    if len(incoming) > MAX_PROVIDERS:
        raise PiConfigError(f"Pi config supports at most {MAX_PROVIDERS} custom providers.", 400)
    old_map = existing_doc.get("providers") if isinstance(existing_doc.get("providers"), dict) else {}
    new_providers: dict[str, Any] = {}
    for entry in incoming:
        if not isinstance(entry, dict):
            raise PiConfigError("Each provider entry must be an object.", 400)
        pid = str(entry.get("id") or "").strip()
        if not pid or not _PROVIDER_ID_RX.match(pid):
            raise PiConfigError(
                "Each provider needs an id using only letters, numbers, dots, hyphens, or underscores.",
                400,
            )
        if pid in new_providers:
            raise PiConfigError(f'Duplicate provider id "{pid}".', 400)
        base_url = validate_base_url(entry.get("baseUrl"))
        api = str(entry.get("api") or DEFAULT_API).strip() or DEFAULT_API
        if not _API_NAME_RX.match(api):
            raise PiConfigError(f'Provider "{pid}" has an invalid API type "{api}".', 400)

        old_p = old_map.get(pid) if isinstance(old_map.get(pid), dict) else {}
        merged_p: dict[str, Any] = dict(old_p)
        merged_p["baseUrl"] = base_url
        merged_p["api"] = api

        clear_key = bool(entry.get("clearApiKey"))
        raw_new_key = entry.get("apiKey")
        if raw_new_key is not None and not isinstance(raw_new_key, str):
            raise PiConfigError(f'Provider "{pid}" API key must be a string.', 400)
        if isinstance(raw_new_key, str) and any(ord(c) < 32 or ord(c) == 127 for c in raw_new_key):
            raise PiConfigError(f'Provider "{pid}" API key cannot contain control characters or line breaks.', 400)
        new_key = raw_new_key.strip() if isinstance(raw_new_key, str) else ""
        if new_key.startswith("!"):
            raise PiConfigError(
                f'Provider "{pid}" API key cannot start with "!" (shell command directives are not allowed here).',
                400,
            )

        raw_new_env = entry.get("apiKeyEnv")
        if raw_new_env is not None and not isinstance(raw_new_env, str):
            raise PiConfigError(f'Provider "{pid}" API key environment variable must be a string.', 400)
        if isinstance(raw_new_env, str) and any(ord(c) < 32 or ord(c) == 127 for c in raw_new_env):
            raise PiConfigError(
                f'Provider "{pid}" API key environment variable cannot contain control characters or line breaks.',
                400,
            )
        new_env = raw_new_env.strip() if isinstance(raw_new_env, str) else ""
        if new_env:
            if not _VALID_ENV_INPUT_RX.match(new_env) or new_env.startswith(_SECRET_LIKE_PREFIXES):
                raise PiConfigError(
                    f'Provider "{pid}" API key environment variable must be a valid variable name '
                    f"(such as OPENAI_API_KEY or $OPENAI_API_KEY).",
                    400,
                )
        old_key = old_p.get("apiKey") if isinstance(old_p.get("apiKey"), str) else ""

        if clear_key:
            merged_p.pop("apiKey", None)
        elif new_key:
            merged_p["apiKey"] = new_key
        elif new_env:
            # Preserve exact existing on-disk spelling (e.g. "$OPENAI_API_KEY")
            # when the user did not change the referenced env var name.
            if old_key and extract_env_var(old_key) == (extract_env_var(new_env) or new_env):
                merged_p["apiKey"] = old_key
            else:
                merged_p["apiKey"] = new_env
        elif old_key:
            merged_p["apiKey"] = old_key

        old_models_raw = old_p.get("models") if isinstance(old_p.get("models"), list) else []
        old_models_by_id = {
            str(m.get("id") or "").strip(): m
            for m in old_models_raw
            if isinstance(m, dict) and str(m.get("id") or "").strip()
        }
        in_models = entry.get("models")
        if in_models is None:
            merged_p["models"] = list(old_models_raw)
        else:
            if not isinstance(in_models, list):
                raise PiConfigError(f'Provider "{pid}" models must be a list.', 400)
            if len(in_models) > MAX_MODELS_PER_PROVIDER:
                raise PiConfigError(
                    f'Provider "{pid}" has too many models (maximum {MAX_MODELS_PER_PROVIDER}).',
                    400,
                )
            merged_models: list[dict[str, Any]] = []
            seen_mids: set[str] = set()
            for m_raw in in_models:
                m_obj = _validate_and_merge_model(
                    m_raw,
                    old_models_by_id.get(str(m_raw.get("id") or "").strip()) if isinstance(m_raw, dict) else None,
                )
                if m_obj["id"] in seen_mids:
                    raise PiConfigError(f'Provider "{pid}" has duplicate model id "{m_obj["id"]}".', 400)
                seen_mids.add(m_obj["id"])
                merged_models.append(m_obj)
            merged_p["models"] = merged_models

        new_providers[pid] = merged_p

    out_doc = dict(existing_doc)
    out_doc["providers"] = new_providers
    return out_doc


def _validate_and_merge_settings(
    incoming: dict[str, Any],
    existing_doc: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(incoming, dict):
        raise PiConfigError("Settings must be an object.", 400)
    out_doc = dict(existing_doc)

    if "defaultProvider" in incoming:
        val = str(incoming.get("defaultProvider") or "").strip()
        if val:
            out_doc["defaultProvider"] = val
        else:
            out_doc.pop("defaultProvider", None)

    if "defaultModel" in incoming:
        val = str(incoming.get("defaultModel") or "").strip()
        if val:
            out_doc["defaultModel"] = val
        else:
            out_doc.pop("defaultModel", None)

    if "defaultThinkingLevel" in incoming:
        val = str(incoming.get("defaultThinkingLevel") or "").strip().lower()
        if val:
            if val not in _VALID_THINKING_LEVELS:
                raise PiConfigError(
                    f'"{val}" is not a valid Pi thinking level — use {", ".join(P.EFFORTS)}.',
                    400,
                )
            out_doc["defaultThinkingLevel"] = val
        else:
            out_doc.pop("defaultThinkingLevel", None)

    if "compaction" in incoming and incoming.get("compaction") is not None:
        comp_in = incoming.get("compaction")
        if not isinstance(comp_in, dict):
            raise PiConfigError("Compaction settings must be an object.", 400)
        old_comp = out_doc.get("compaction") if isinstance(out_doc.get("compaction"), dict) else {}
        merged_comp = dict(old_comp)
        if "enabled" in comp_in:
            merged_comp["enabled"] = bool(comp_in.get("enabled"))
        for num_field in ("reserveTokens", "keepRecentTokens"):
            if num_field in comp_in:
                val = comp_in.get(num_field)
                if val is None or val == "":
                    merged_comp.pop(num_field, None)
                else:
                    num = _pos_int_or_none(val)
                    if num is None:
                        raise PiConfigError(f"Compaction {num_field} must be a positive whole number.", 400)
                    merged_comp[num_field] = num
        out_doc["compaction"] = merged_comp

    if "packages" in incoming and incoming.get("packages") is not None:
        raw_pkgs = incoming.get("packages")
        if not isinstance(raw_pkgs, list):
            raise PiConfigError("Packages must be a list.", 400)
        if len(raw_pkgs) > MAX_PACKAGES:
            raise PiConfigError(f"At most {MAX_PACKAGES} Pi packages are supported.", 400)
        old_pkg_dicts: dict[str, dict[str, Any]] = {}
        for old_item in out_doc.get("packages") if isinstance(out_doc.get("packages"), list) else []:
            if isinstance(old_item, dict):
                src = str(old_item.get("source") or "").strip()
                if src and src not in old_pkg_dicts:
                    old_pkg_dicts[src] = dict(old_item)
        cleaned_pkgs: list[Any] = []
        for item in raw_pkgs:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    # Preserve rich package object config (e.g. extensions/skills filters)
                    # when the UI round-trips its `source` string unchanged.
                    cleaned_pkgs.append(old_pkg_dicts.get(s, s))
            elif isinstance(item, dict):
                cleaned_pkgs.append(dict(item))
            else:
                raise PiConfigError("Each package entry must be a package name string or object.", 400)
        out_doc["packages"] = cleaned_pkgs

    return out_doc


def write_config(
    providers: list[dict[str, Any]] | None,
    settings: dict[str, Any] | None,
    *,
    agent_dir: Path | None = None,
) -> None:
    """BLOCKING: validate and atomically write ``models.json`` and/or
    ``settings.json`` under :data:`_CONFIG_LOCK`, preserving unknown keys and
    existing ``apiKey`` values when omitted, and creating ``.bak`` backups."""
    agent = Path(agent_dir) if agent_dir is not None else P.agent_dir()
    models_path = agent / "models.json"
    settings_path = agent / "settings.json"
    with _CONFIG_LOCK:
        # Validate both payloads BEFORE writing either file so a validation
        # failure never leaves config half-updated.
        new_models_doc: dict[str, Any] | None = None
        new_settings_doc: dict[str, Any] | None = None
        if providers is not None:
            existing_models = _read_json_file(models_path, strict_size=True, strict_parse=True)
            new_models_doc = _validate_and_merge_providers(providers, existing_models)
        if settings is not None:
            existing_settings = _read_json_file(settings_path, strict_size=True, strict_parse=True)
            new_settings_doc = _validate_and_merge_settings(settings, existing_settings)
        if new_models_doc is not None:
            _atomic_write_json(models_path, new_models_doc)
        if new_settings_doc is not None:
            _atomic_write_json(settings_path, new_settings_doc)


def sync_local_engines_with_discovered(
    platform: Any = None,
    fleet_sampler: Any = None,
    *,
    engine_ids: list[str] | None = None,
    agent_dir: Path | None = None,
    probe_missing: bool = True,
) -> tuple[list[str], list[dict[str, Any]]]:
    """BLOCKING: idempotently merge selected (or all) Iron Jarvis configured
    local OpenAI-compatible engines into Pi's ``models.json``, preserving all
    other providers, user keys, and unknown keys.

    Returns ``(synced_ids, discovered_local_engines)`` so route handlers can
    reuse the discovered engines in the response without double-probing."""
    engines, ctx_by_engine = _discover_local_engines_full(
        platform, fleet_sampler, probe_missing=probe_missing
    )
    if engine_ids is not None:
        wanted = {str(x).strip() for x in engine_ids if isinstance(x, str) and str(x).strip()}
        selected = [e for e in engines if e["id"] in wanted]
    else:
        selected = engines
    if not selected:
        return [], engines

    agent = Path(agent_dir) if agent_dir is not None else P.agent_dir()
    models_path = agent / "models.json"
    synced: list[str] = []

    with _CONFIG_LOCK:
        existing_doc = _read_json_file(models_path, strict_size=True, strict_parse=True)
        out_doc = dict(existing_doc)
        providers_map = dict(existing_doc.get("providers")) if isinstance(existing_doc.get("providers"), dict) else {}

        for eng in selected:
            pid = eng["id"]
            if not _PROVIDER_ID_RX.match(pid):
                continue
            old_p = providers_map.get(pid) if isinstance(providers_map.get(pid), dict) else {}
            merged_p: dict[str, Any] = dict(old_p)
            merged_p["baseUrl"] = eng["baseUrl"]
            merged_p["api"] = eng["api"]
            if not (isinstance(merged_p.get("apiKey"), str) and merged_p["apiKey"].strip()):
                merged_p["apiKey"] = SYNC_LOCAL_DEFAULT_API_KEY

            old_models_raw = old_p.get("models") if isinstance(old_p.get("models"), list) else []
            merged_models: list[dict[str, Any]] = []
            by_id_idx: dict[str, int] = {}
            for m in old_models_raw:
                if isinstance(m, dict) and str(m.get("id") or "").strip():
                    mid = str(m["id"]).strip()
                    if mid not in by_id_idx:
                        by_id_idx[mid] = len(merged_models)
                        merged_models.append(dict(m))

            ctx_map = ctx_by_engine.get(pid, {})
            for em in eng.get("models") or []:
                mid = str(em.get("id") or "").strip()
                if not mid:
                    continue
                cw = ctx_map.get(mid)
                if mid in by_id_idx:
                    cur = merged_models[by_id_idx[mid]]
                    if cw is not None and not _pos_int_or_none(cur.get("contextWindow")):
                        cur["contextWindow"] = cw
                else:
                    entry: dict[str, Any] = {
                        "id": mid,
                        "name": str(em.get("name") or mid).strip() or mid,
                        "reasoning": False,
                        "input": ["text"],
                    }
                    if cw is not None:
                        entry["contextWindow"] = cw
                    by_id_idx[mid] = len(merged_models)
                    merged_models.append(entry)

            merged_p["models"] = merged_models
            providers_map[pid] = merged_p
            synced.append(pid)

        if not synced:
            return [], engines
        out_doc["providers"] = providers_map
        _atomic_write_json(models_path, out_doc)

    return synced, engines


def sync_local_engines(
    platform: Any = None,
    fleet_sampler: Any = None,
    *,
    engine_ids: list[str] | None = None,
    agent_dir: Path | None = None,
    probe_missing: bool = True,
) -> list[str]:
    """BLOCKING: idempotently merge selected (or all) local engines into Pi's
    ``models.json`` and return the synced engine ids."""
    synced, _ = sync_local_engines_with_discovered(
        platform,
        fleet_sampler,
        engine_ids=engine_ids,
        agent_dir=agent_dir,
        probe_missing=probe_missing,
    )
    return synced
