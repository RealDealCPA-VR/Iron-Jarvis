"""Custom-tool and MCP extension routes (split flat from :mod:`daemon.routes.agents`)."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Callable

from fastapi import FastAPI, HTTPException

from ...core.failures import plain_failure
from ...core.logging import get_logger
from ..schemas import (
    CustomToolCreate,
    McpImportApplyBody,
    McpImportPreviewBody,
    McpPolicyBody,
    McpServerBody,
    McpServerPatchBody,
    McpSettingsPatch,
    McpSuggestBody,
    ToolGenerateBody,
)

log = get_logger("daemon.routes.agents")


def _agents_mod():
    from . import agents

    return agents


_LOCAL_ONLY_MCP_MSG = "Local only is on, so remote extensions cannot be contacted off this network."


def _is_local_only_mode(d: Any) -> bool:
    cfg = getattr(getattr(d, "platform", None), "config", None)
    if bool(getattr(cfg, "local_only", False)):
        return True
    try:
        from ...providers import egress as _egress

        return bool(_egress.local_only_now())
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _mcp_pack_blocked_by_local_only(d: Any, cfg: dict[str, Any]) -> bool:
    """True when Local-only is active and *cfg* points to a non-private remote MCP server (C22-A7)."""
    if not _is_local_only_mode(d):
        return False
    transport = str(cfg.get("transport") or "stdio").strip().lower()
    url = str(cfg.get("url") or "").strip()
    url_secret = str(cfg.get("url_secret") or "").strip()
    is_remote = transport in ("http", "sse", "streamable_http", "streamable-http") or (
        (bool(url) or bool(url_secret)) and transport != "stdio"
    )
    if not is_remote:
        return False
    # mcp.secrets.resolve_url prefers url_secret over literal url: resolve and
    # enforce url_secret FIRST (fail closed if unreadable/empty), and also
    # validate literal url whenever present.
    candidates: list[str] = []
    if url_secret:
        try:
            secrets = getattr(getattr(d, "platform", None), "secrets", None)
            resolved = str(secrets.get(url_secret) or "").strip() if secrets is not None else ""
        except Exception:  # noqa: BLE001 — fail closed
            return True
        if not resolved:
            return True
        candidates.append(resolved)
    if url:
        candidates.append(url)
    if not candidates:
        return True
    try:
        from ...providers import egress as _egress

        return any(not _egress.private_host(u) for u in candidates)
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _mask_mcp_failure_text(value: Any) -> str:
    """Redact URL userinfo, secret query parameters, and tokens from MCP error text (C22-A7)."""
    raw = str(value or "")
    if not raw:
        return ""
    from ...mcp.tools import _mask_text

    return _mask_text(raw, limit=max(len(raw), 4000))

def switch_mcp_pack(d, name: str, enabled: bool) -> dict[str, Any]:
    """Switch a configured pack ON or OFF without losing it (v1.356.0, G78):
    :func:`iron_jarvis.mcp.pack_door.set_pack_enabled` (the one door — a pack
    is added, changed or removed only through ``mcp/pack_door``), answered as
    the ``GET /mcp/servers`` row plus ``changed`` and, for a pack turned ON,
    ``reloaded`` / ``note`` in the edit route's words (the reload is the
    Retry's). Raises ``HTTPException(404)`` for an unknown name. BLOCKING
    when it turns a pack on — the routes calling it are sync ``def``s
    (FastAPI's threadpool)."""
    from ...mcp.pack_door import PackDoorError, set_pack_enabled

    try:
        out = set_pack_enabled(d.platform, name, bool(enabled), persist=d._persist_config)
    except PackDoorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    row = _pack_row(d, name) or {"name": name}
    answer: dict[str, Any] = {**_agents_mod().mcp_server_row(d, row), "changed": bool(out.get("changed"))}
    if not enabled:
        answer["reloaded"] = False
        answer["tools_unloaded"] = int(out.get("tools_unloaded") or 0)
        answer["note"] = None
        return answer
    loaded = int(out.get("tools_loaded") or 0)
    if not out.get("changed"):
        answer["reloaded"] = loaded > 0 or bool(answer.get("tools_loaded"))
        answer["note"] = None
        return answer
    answer["reloaded"] = loaded > 0
    if loaded > 0:
        answer["note"] = None
    elif isinstance(out.get("sign_in"), dict):
        # Next leaps 45-a: it signs in through the browser (found as the
        # switch started it): no failure, the press is on its row.
        company = str(out["sign_in"].get("company") or "")
        answer["note"] = f"switched on — it needs you to sign in with {company}: press Sign in with {company}"
    elif out.get("key_needed"):
        answer["note"] = f"switched on, but it did not start: {out['key_needed']}"
    else:
        reason = str(out.get("reason") or out.get("last_error") or "it did not start")
        answer["note"] = f"switched on, but it did not start: {reason}; see its row for the fix"
    return answer



def launcher_ready(command: str) -> bool:
    """Would the launcher find this stdio command right now? The catalog's
    ``runtime_ready`` (v1.316.0) and the import preview's (v1.343.0) share
    this ONE answer: the launcher's OWN resolution (``resolve_launcher``:
    real PATH, then the per-user bin dirs a GUI-launched daemon misses) —
    a which-only check would disagree with what actually starts. Any
    fault is False, never a raise."""
    from ...mcp.tools import resolve_launcher

    try:
        resolve_launcher(command)
        return True
    except Exception:  # noqa: BLE001 — not found / unreadable dir = not ready
        return False


#: What a missing launcher is called on a preview row (plain words).
_LAUNCHER_WORDS: dict[str, str] = {
    "npx": "npx (Node.js)",
    "node": "node (Node.js)",
    "npm": "npm (Node.js)",
    "bunx": "bunx (Bun)",
    "uvx": "uvx (uv)",
    "uv": "uv",
    "pipx": "pipx",
    "python": "python",
    "python3": "python3",
    "docker": "docker (Docker Desktop)",
}


def launcher_note(command: str, ready: bool) -> str:
    """``""`` when the launcher resolves; else "needs npx (Node.js)"."""
    if ready:
        return ""
    cmd = str(command or "").strip()
    if not cmd:
        return "needs a command"
    base = cmd.lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    for ext in (".cmd", ".exe"):
        base = base.removesuffix(ext)
    return f"needs {_LAUNCHER_WORDS.get(base, cmd)}"


def _fold_name(name: Any) -> str:
    """A name compared without case, spaces, ``-`` or ``_`` (v1.354.0, G50):
    ``brave_search``, ``brave-search`` and ``Brave Search`` are one server,
    and the catalog's ``sequential_thinking`` is the Tools catalog's
    ``sequentialthinking``."""
    return re.sub(r"[\s_-]+", "", str(name or "").strip().lower())


class ConnectionIndex(dict):
    """What is ALREADY connected here, by folded name (v1.354.0, G50): the
    mapping itself is folded name -> how (``"pack"`` | ``"app"`` |
    ``"memory"``, a pack first) -- :func:`known_connections`' answer -- and
    (v1.355.0 integrate) the facts the import preview needs to say it
    HONESTLY:

    * ``packs`` -- folded name -> the stored pack rows of that folded name, so
      a differently SPELLED name (``brave-search`` vs ``brave_search``) is
      "already added" only when that row runs the same server
      (:func:`_same_server`), and says under which name;
    * ``others`` -- folded name -> ``"app"`` / ``"memory"`` ignoring packs
      (what a name means when its pack is a different server);
    * ``signed_in`` -- folded name -> the card name of an OAuth sign-in. A
      Google Drive / OneDrive / Dropbox sign-in gives MEMORY SEARCH, not
      that server's tools, so it is never "already connected" for an
      imported server of the same name; the row says the sign-in instead.
    * ``keyed`` (v1.356.0 integrate) -- folded name -> the card name of a
      KEY connection (Pixio's). A saved key powers a built-in tool, never an
      imported server of the same name, so it is not "already connected"
      either (the OAuth rule, for keys); the row says the key instead.
    """

    def __init__(self) -> None:
        super().__init__()
        self.packs: dict[str, list[dict[str, Any]]] = {}
        self.others: dict[str, str] = {}
        self.signed_in: dict[str, str] = {}
        self.keyed: dict[str, str] = {}


def connection_index(d) -> ConnectionIndex:
    """Build the :class:`ConnectionIndex`: ``config.mcp_servers`` plus the
    Directory's own list (``connectors.service.list_connectors``) read ONCE;
    a list that cannot be read leaves the packs alone answering, never an
    error."""
    index = ConnectionIndex()
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if isinstance(s, dict) and _fold_name(s.get("name")):
            fold = _fold_name(s.get("name"))
            index.setdefault(fold, "pack")
            index.packs.setdefault(fold, []).append(s)
    try:
        from ...connectors.service import list_connectors

        rows = list_connectors(d.platform)
    except Exception:  # noqa: BLE001 — the preview never fails on the gallery
        rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        via = str(row.get("connect_via") or "")
        if via == "memory":
            for key in (row.get("id"), row.get("name")):
                if _fold_name(key):
                    index.setdefault(_fold_name(key), "memory")
                    index.others.setdefault(_fold_name(key), "memory")
        elif via == "oauth" and row.get("connected") is True:
            # v1.355.0 integrate: a SIGN-IN is not the server. It gives
            # memory search; the imported server gives its own tools.
            for key in (row.get("id"), row.get("catalog_id")):
                if _fold_name(key):
                    index.signed_in.setdefault(_fold_name(key), str(row.get("name") or key))
        elif via == "api_key" and row.get("connected") is True:
            # v1.356.0 integrate (wave-5 follow-up): a saved KEY is not the
            # server either — Pixio's key powers the built-in media tool; an
            # imported "pixio" server is a different server with its own tools.
            for key in (row.get("id"), row.get("catalog_id")):
                if _fold_name(key):
                    index.keyed.setdefault(_fold_name(key), str(row.get("name") or key))
        elif via == "mcp" and row.get("connected") is True:
            for key in (row.get("id"), row.get("catalog_id")):
                if _fold_name(key):
                    # A Directory MCP card IS a pack (its row in
                    # config.mcp_servers): it never speaks for a DIFFERENT
                    # server of a similar name.
                    index.setdefault(_fold_name(key), "app")
    return index


def known_connections(d) -> dict[str, str]:
    """What is ALREADY connected here, by folded name -> how (v1.354.0, G50):
    ``"pack"`` (a pack in ``config.mcp_servers``), ``"app"`` (a Directory
    connection that is live: a key, a catalog pack under its catalog id) or
    ``"memory"`` (a memory source, e.g. a brain served by a tool). Since
    v1.355.0 an OAuth sign-in is NOT listed (see :class:`ConnectionIndex`).
    Read through ``connectors.service.list_connectors`` -- the Directory's
    own list -- ONCE per answer."""
    return _agents_mod().connection_index(d)


def _server_key(transport: Any, command: Any, args: Any, url: Any) -> tuple[str, str]:
    """Which server a pack runs, for "is this the SAME server": an http/sse
    pack by its address (case and a trailing ``/`` ignored), a stdio pack by
    its first package (:func:`_package_key`), else its program's name."""
    kind = str(transport or "stdio").strip().lower()
    if kind in ("http", "sse", "streamable-http", "streamable_http"):
        return ("url", str(url or "").strip().rstrip("/").lower())
    package = _first_package(args)
    if package:
        return ("pkg", package)
    base = re.split(r"[\\/]", str(command or "").strip().lower())[-1]
    for ext in (".cmd", ".exe", ".bat"):
        base = base.removesuffix(ext)
    return ("cmd", base)


def _same_server(cfg: dict[str, Any], spec: Any) -> bool:
    return _server_key(
        cfg.get("transport"), cfg.get("command"), cfg.get("args"), cfg.get("url")
    ) == _server_key(
        getattr(spec, "transport", "stdio"),
        getattr(spec, "command", ""),
        getattr(spec, "args", []),
        getattr(spec, "url", ""),
    )


def _exists_for(spec: Any, known: dict[str, str]) -> tuple[str, str]:
    """``(exists_as, exists_name)`` for one preview spec (v1.355.0
    integrate): a pack of the EXACT name is "pack"; a pack whose name differs
    only in spelling is "pack" only when it runs the same server (and
    ``exists_name`` says its name), else what the name means otherwise. A
    plain dict (an older caller) keeps the v1.354.0 answer."""
    name = str(getattr(spec, "name", "") or "")
    if not name:
        return "", ""
    fold = _fold_name(name)
    exists_as = known.get(fold, "")
    if exists_as != "pack" or not isinstance(known, ConnectionIndex):
        return exists_as, ""
    rows = known.packs.get(fold, [])
    if any(r.get("name") == name for r in rows):
        return "pack", ""
    same = next((r for r in rows if _same_server(r, spec)), None)
    if same is not None:
        return "pack", str(same.get("name") or "")
    return known.others.get(fold, ""), ""


_PKG_PREFIX_RX = re.compile(r"^(?:npm|pip|pypi):", re.IGNORECASE)
#: A description that names the mechanism is not a description (the G42
#: rule: no card says MCP).
_MECHANISM_WORD_RX = re.compile(r"\bMCP\b", re.IGNORECASE)


def _package_key(arg: Any) -> str:
    """A package reference without its version or prefix, lowercased:
    ``@scope/pkg@1.2`` → ``@scope/pkg``, ``pkg@latest`` → ``pkg``,
    ``pip:pkg==1.0`` → ``pkg``. ``""`` for a flag or a ``<placeholder>``."""
    text = _PKG_PREFIX_RX.sub("", str(arg or "").strip()).lower()
    if not text or text.startswith(("-", "<")):
        return ""
    if text.startswith("@"):
        scope, _, rest = text.partition("/")
        if not rest:
            return ""
        text = f"{scope}/{rest.split('@', 1)[0]}"
    else:
        text = text.split("@", 1)[0]
    return re.split(r"[=<>~!]", text, maxsplit=1)[0].strip()


def _first_package(args: Any) -> str:
    # v1.460.0: past a launcher option's value (`uvx --python 3.13 pkg`).
    from ...mcp.launch_args import package_arg

    key = _package_key(package_arg(args))
    if key:
        return key
    for arg in list(args or []):
        key = _package_key(arg)
        if key:
            return key
    return ""


def _first_sentence(text: Any) -> str:
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return ""
    first = re.split(r"(?<=[.!?])\s", raw, maxsplit=1)[0].strip()
    return first if first.endswith((".", "!", "?")) else first + "."


def catalog_blurbs(d) -> dict[str, str]:
    """Package → one line about what it does (v1.354.0, G49): the
    Directory catalog's ``blurb`` first (``connectors/catalog.CATALOG``),
    then the first sentence of the Tools catalog's description for a
    package only that one lists. A line that names the mechanism is left
    out, so a row then says where it came from instead."""
    index: dict[str, str] = {}
    try:
        from ...connectors.catalog import CATALOG

        for c in CATALOG:
            key = _first_package(c.args) if c.connect_via == "mcp" else ""
            if key and c.blurb and not _MECHANISM_WORD_RX.search(c.blurb):
                index.setdefault(key, c.blurb)
            # v1.355.0 (G44): a card that now reaches a maintained server
            # (GitHub's) still describes the package it used to run — an
            # imported Claude Desktop config naming it is the same app.
            for old in getattr(c, "replaces", None) or []:
                old_key = _package_key(old)
                if old_key and c.blurb and not _MECHANISM_WORD_RX.search(c.blurb):
                    index.setdefault(old_key, c.blurb)
    except Exception:  # noqa: BLE001 — a blurb never breaks the preview
        pass
    for row in getattr(d, "_MCP_CATALOG", None) or []:
        if not isinstance(row, dict):
            continue
        key = _first_package(row.get("args"))
        line = _first_sentence(row.get("description"))
        if key and line and not _MECHANISM_WORD_RX.search(line):
            index.setdefault(key, line)
    return index


def _blurb_for(spec: Any, blurbs: dict[str, str]) -> str:
    """The catalog line for a stdio spec whose arguments name a package the
    catalog knows; ``""`` otherwise (an http pack, an unknown package)."""
    if getattr(spec, "transport", "stdio") != "stdio":
        return ""
    for arg in getattr(spec, "args", None) or []:
        key = _package_key(arg)
        if key and key in blurbs:
            return blurbs[key]
    return ""


def preview_rows(
    d,
    specs: list[Any],
    *,
    known: dict[str, str] | None = None,
    blurbs: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The import preview's rows (v1.343.0): each spec's ``preview_row``
    (names only — ``mcp/import_config.PackSpec.preview_row`` never carries
    a value) plus ``exists`` (the name is already in ``config.mcp_servers``),
    ``runtime_ready`` (:func:`launcher_ready`, cached per command; always
    True for an http/sse pack — nothing to launch) and ``launcher_note``.

    v1.354.0: ``exists`` also covers a server connected ANOTHER way — a live
    Directory connection or a memory source (:func:`known_connections`,
    names compared folded) — and ``exists_as`` says which (``"pack"`` /
    ``"app"`` / ``"memory"``, ``""`` when new); ``blurb`` is the catalog's
    one line about the package (:func:`catalog_blurbs`, ``""`` when the
    catalog does not know it); ``disabled`` (from the spec) says the app it
    came from has it switched off. ``known`` / ``blurbs`` let a caller that
    previews many lists (the sources route) read them once."""
    if known is None:
        known = known_connections(d)
    if blurbs is None:
        blurbs = _agents_mod().catalog_blurbs(d)
    cache: dict[str, bool] = {}
    rows: list[dict[str, Any]] = []
    for spec in specs:
        row = spec.preview_row()
        if spec.transport == "stdio":
            cmd = spec.command
            if cmd not in cache:
                cache[cmd] = _agents_mod().launcher_ready(cmd)
            ready = cache[cmd]
            note = launcher_note(cmd, ready)
        else:
            ready, note = True, ""
        exists_as, exists_name = _exists_for(spec, known)
        row["exists"] = bool(exists_as)
        row["runtime_ready"] = ready
        row["launcher_note"] = note
        row["exists_as"] = exists_as
        row["blurb"] = _blurb_for(spec, blurbs)
        # v1.355.0 integrate (two keys, present only when they say
        # something): the name the SAME server is already added under, and
        # an OAuth sign-in of the same name (memory search, not these tools).
        if exists_name and exists_name != spec.name:
            row["exists_name"] = exists_name
        signed_in = (
            getattr(known, "signed_in", {}).get(_fold_name(spec.name), "") if spec.name else ""
        )
        if signed_in and not exists_as:
            row["signed_in_app"] = signed_in
        # v1.356.0 integrate: a KEY of the same name (Pixio's) - said, never
        # "already connected" (the key powers a built-in tool, not this server).
        keyed = getattr(known, "keyed", {}).get(_fold_name(spec.name), "") if spec.name else ""
        if keyed and not exists_as:
            row["key_app"] = keyed
        rows.append(row)
    return rows


def _body_from_spec(spec: Any, overrides: dict[str, str], auto_approve: bool) -> McpServerBody:
    """A ``McpServerBody`` for the one add door from a spec plus the values
    the user typed (``overrides``: env keys for a stdio pack, header names
    — or ``auth`` — for an http one). Raises ``ValueError`` when the shape
    does not validate (the caller reports it as a skip)."""
    from ..schemas import McpAuthBody

    overrides = {str(k): ("" if v is None else str(v)) for k, v in dict(overrides or {}).items()}
    asks = list(getattr(spec, "asks", None) or [])
    if asks:
        # v1.355.0 integrate: a value the config left as a placeholder
        # (``${input:token}``, ``Bearer ${TOKEN}``) is filled with what the
        # user typed for its name — on a COPY, so a refused add leaves the
        # parsed spec as it was.
        import copy as _copy

        from ...mcp.import_config import fill_placeholders

        spec = _copy.deepcopy(spec)
        missing = fill_placeholders(spec, overrides)
        if missing:
            raise ValueError(f"type a value for {', '.join(missing)} first")
        overrides = {k: v for k, v in overrides.items() if k not in asks}
    env = dict(spec.env)
    headers = dict(spec.headers)
    auth = dict(spec.auth) if spec.auth else None
    for key, value in overrides.items():
        k = str(key)
        v = value
        if spec.transport == "stdio":
            env[k] = v
        elif k.lower() in ("auth", "auth.value", "token"):
            auth = {**(auth or {"header": "Authorization", "format": "Bearer {value}"}), "value": v}
        else:
            headers[k] = v
    kwargs: dict[str, Any] = {
        "name": spec.name,
        "transport": spec.transport,
        "auto_approve": bool(auto_approve),
    }
    if spec.transport == "stdio":
        kwargs.update(command=spec.command, args=list(spec.args), env=env)
        if spec.cwd:
            kwargs["cwd"] = spec.cwd
    else:
        kwargs.update(url=spec.url, headers=headers)
        if auth and auth.get("value"):
            kwargs["auth"] = McpAuthBody(
                header=str(auth.get("header") or "Authorization"),
                format=str(auth.get("format") or "Bearer {value}"),
                value=str(auth.get("value") or ""),
            )
    return McpServerBody(**kwargs)


def _apply_specs(
    d,
    specs: list[Any],
    names: list[str],
    overrides: dict[str, dict[str, str]],
    auto_approve: bool,
    replace: bool,
) -> dict[str, Any]:
    """Add the chosen specs through :func:`add_mcp_pack` — the SAME door
    ``POST /mcp/servers`` uses, so the secret split, the live load and the
    add note cannot drift — and answer ``{added, skipped}``.

    A name not in ``names`` is left alone; a name in ``names`` that no spec
    carries is skipped ("not in the paste"); an existing pack is skipped
    ("already added") unless ``replace`` removes it first
    (:func:`remove_mcp_pack`); a spec with no usable name is skipped; a
    refusal from the add door (an invalid shape, the vault refusing) is
    the skip's ``why`` — key names only, never a value.

    ORDER MATTERS for ``replace``: the body is BUILT (and so validated —
    a parsed entry can carry a url the add door refuses) before anything
    is removed, so a skip for a bad shape leaves the original pack and its
    vault rows untouched. The one refusal that cannot be checked ahead is
    the vault refusing the NEW values (503) after the old pack is gone: in
    that case :func:`_put_back_pack` restores the old config row and
    re-stores its vault values best-effort, and the skip says what could
    not be put back (key names only).
    """
    wanted = [str(n) for n in (names or [])]
    by_name: dict[str, Any] = {}
    for spec in specs:
        if spec.name and spec.name not in by_name:
            by_name[spec.name] = spec
    nameless = [s for s in specs if not s.name]
    added: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for name in wanted:
        if not name:
            if nameless and not any(s["name"] == "" for s in skipped):
                skipped.append({"name": "", "why": "no usable name"})
            continue
        spec = by_name.get(name)
        if spec is None:
            skipped.append({"name": name, "why": "not in the paste"})
            continue
        # The body first: a shape the add door refuses must skip BEFORE
        # any removal, or a replace would destroy the pack it could not
        # replace.
        try:
            body = _body_from_spec(spec, dict((overrides or {}).get(name) or {}), auto_approve)
        except (ValueError, TypeError) as exc:
            skipped.append({"name": name, "why": _plain_validation_words(exc)})
            continue
        old_row = _pack_row(d, name)
        old_name = name
        if old_row is None:
            # v1.356.0 integrate (wave-5 follow-up): the SAME server already
            # added under another spelling (the preview's "already added as
            # X") is never silently added a second time under the new one —
            # it is skipped with that name, or (replace) X is replaced.
            other = _same_server_other_name(d, spec)
            if other:
                if not replace:
                    skipped.append({"name": name, "why": f"already added as {other}"})
                    continue
                old_row, old_name = _pack_row(d, other), other
        old_values: dict[str, str] = {}
        if old_row is not None:
            if not replace:
                skipped.append({"name": name, "why": "already added"})
                continue
            old_values = _pack_vault_values(d, old_name, old_row)
            try:
                _agents_mod().remove_mcp_pack(d, old_name)
            except HTTPException as exc:
                skipped.append({"name": name, "why": f"could not replace: {exc.detail}"})
                continue
        # v1.356.0 (G78): a server its app had switched OFF (the preview
        # row's `disabled`) that the user ticked anyway is added switched
        # off, as it was there — saved with its keys, loaded only when the
        # user turns it on.
        switched_off = bool(getattr(spec, "disabled", False))
        # Next leaps 45-b: a value the config marks as a password (VS Code's
        # `inputs`; every value the public list marks secret) goes to the
        # vault whatever its setting, header or argument is called.
        from ...mcp.import_config import secret_places as _secret_places

        places = _secret_places(spec)
        marked = {"secret_places": places} if any(places.values()) else {}
        try:
            result = (
                _agents_mod().add_mcp_pack(d, body, enabled=False, **marked)
                if switched_off
                else _agents_mod().add_mcp_pack(d, body, **marked)
            )
        except HTTPException as exc:
            why = str(exc.detail)
            if old_row is not None:
                why = _put_back_pack(d, old_row, old_values, why)
            skipped.append({"name": name, "why": why})
            continue
        from ...mcp.tools import STATE_OFF as _STATE_OFF
        from ...mcp.tools import load_status as _mcp_load_status

        status = _mcp_load_status(name) or {}
        tools_loaded = int(result.get("tools_loaded") or 0)
        added.append(
            {
                "name": name,
                "tools_loaded": tools_loaded,
                "note": result.get("note"),
                "state": (
                    _STATE_OFF
                    if result.get("enabled") is False
                    else status.get("state") or ("ok" if tools_loaded else "failed")
                ),
                # Next leaps 45-a: only for one that signs in through the browser.
                **({"sign_in": result["sign_in"]} if isinstance(result.get("sign_in"), dict) else {}),
            }
        )
    return {"added": added, "skipped": skipped}


def _same_server_other_name(d, spec: Any) -> str:
    """The stored pack name that runs the SAME server as *spec* under a
    differently spelled name (folded equal, ``_same_server``), or ``""`` —
    the apply-side twin of the preview's ``exists_name`` (v1.356.0
    integrate)."""
    name = str(getattr(spec, "name", "") or "")
    fold = _fold_name(name)
    if not fold:
        return ""
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if not isinstance(s, dict):
            continue
        other = str(s.get("name") or "")
        if other and other != name and _fold_name(other) == fold and _same_server(s, spec):
            return other
    return ""


def _pack_row(d, name: str) -> dict[str, Any] | None:
    """A COPY of the stored config row named *name*, or None."""
    for s in getattr(d.platform.config, "mcp_servers", None) or []:
        if isinstance(s, dict) and str(s.get("name") or "") == name:
            return json.loads(json.dumps(s))
    return None


def _pack_vault_values(d, name: str, row: dict[str, Any]) -> dict[str, str]:
    """The pack's vault rows (``mcp.<name>.*``) read into memory so a failed
    replace can put them back. Values stay in this process: nothing here is
    logged or returned. A row that cannot be read is left out."""
    from ...mcp.secrets import pack_vault_names as _pack_vault_names

    secrets = getattr(d.platform, "secrets", None)
    out: dict[str, str] = {}
    if secrets is None:
        return out
    try:
        names = _pack_vault_names(secrets, name, row)
    except Exception:  # noqa: BLE001 — best effort
        return out
    for vault_name in names:
        try:
            value = secrets.get(vault_name)
        except Exception:  # noqa: BLE001
            value = None
        if value:
            out[vault_name] = str(value)
    return out


def _put_back_pack(d, row: dict[str, Any], values: dict[str, str], why: str) -> str:
    """After ``replace`` removed a pack and the add door then refused the
    new one (the vault refusing its values), restore the OLD config row
    and re-store its vault values best-effort. Returns the skip's ``why``
    extended with what happened — vault names cut to their KEY, never a
    value. The old pack's tools come back on the next load (Retry or a
    restart); the row is what must not be lost."""
    name = str(row.get("name") or "")
    servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
    if name and not any(isinstance(s, dict) and s.get("name") == name for s in servers):
        servers.append(row)
        d.platform.config.mcp_servers = servers
        try:
            d._persist_config(["mcp_servers"])
        except Exception as exc:  # noqa: BLE001 — the in-memory row still stands
            log.warning("Extension %r: put-back could not be persisted: %s", name, type(exc).__name__)
    lost: list[str] = []
    secrets = getattr(d.platform, "secrets", None)
    for vault_name, value in values.items():
        key = vault_name[len(f"mcp.{name}."):] if vault_name.startswith(f"mcp.{name}.") else vault_name
        try:
            if secrets is None:
                raise RuntimeError("no vault")
            secrets.set(vault_name, value, kind="api_key", description=_agents_mod()._mcp_vault_desc(name, key))
        except Exception:  # noqa: BLE001 — names only
            lost.append(key)
    note = f"{why}; the earlier extension was put back"
    if lost:
        note += f", but its stored {', '.join(sorted(lost))} could not be; enter it again in Settings"
    return note


def _plain_validation_words(exc: BaseException) -> str:
    """Pydantic's ``ValidationError`` text, cut to its one sentence."""
    text = str(exc)
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Value error, "):
            return line[len("Value error, "):].split(" [type=", 1)[0]
    return text.splitlines()[0][:200] if text else "the extension could not be read"


def _mcp_policy_describe(s: dict[str, Any]) -> dict[str, Any]:
    from ...mcp.policy import describe

    try:
        return describe(s)
    except Exception:  # noqa: BLE001 — a row is never lost over its settings
        return {}


#: v1.577.0: a LOCKED app (Microsoft 365) asks before each use; its own
#: settings cannot say otherwise.
LOCKED_POLICY = (
    "This app is locked: Iron Jarvis asks before each use of it, and that cannot "
    "be changed here."
)


def set_mcp_policy(d, name: str, body: "McpPolicyBody") -> dict[str, Any]:
    """Save one app's own settings (``PUT /mcp/servers/{name}/policy``, and
    chat through the same function). PARTIAL; validated; persisted; read LIVE
    by every check (``mcp.policy`` is bound to the saved rows), so nothing is
    restarted. Turning ``trust_all`` on releases the tools held back right
    now (the manifest marks them trusted). 404 for an unknown app, 409 for a
    locked app's approval or trust, 422 for an unknown mode."""
    from ...mcp import policy as _policy

    servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
    target = next((s for s in servers if isinstance(s, dict) and s.get("name") == name), None)
    if target is None:
        raise HTTPException(status_code=404, detail="no such server")
    fields = set(body.model_fields_set)
    if "approval" in fields and body.approval is not None:
        raw = str(body.approval or "").strip().lower()
        if raw not in _policy.APPROVAL_MODES:
            raise HTTPException(
                status_code=422,
                detail="approval must be one of: " + ", ".join(repr(m) for m in _policy.APPROVAL_MODES),
            )
        if target.get("locked") and raw not in ("", _policy.APPROVAL_ASK):
            raise HTTPException(status_code=409, detail=LOCKED_POLICY)
        if raw:
            target["approval"] = raw
        else:
            target.pop("approval", None)
    if "trust_all" in fields and body.trust_all is not None:
        if body.trust_all and target.get("locked"):
            raise HTTPException(status_code=409, detail=LOCKED_POLICY)
        if body.trust_all:
            target["trust_all"] = True
        else:
            target.pop("trust_all", None)
    if "pinned_tools" in fields and body.pinned_tools is not None:
        pins = _policy.normalise_pins(body.pinned_tools)
        if pins:
            target["pinned_tools"] = pins
        else:
            target.pop("pinned_tools", None)
    if "lazy" in fields and body.lazy is not None:
        if body.lazy:
            target["lazy"] = True
        else:
            target.pop("lazy", None)
    for key in ("resource_timeout_s", "resource_chars"):
        if key in fields:
            value = getattr(body, key)
            if value is None or float(value) <= 0:
                target.pop(key, None)
            else:
                target[key] = value
    d.platform.config.mcp_servers = servers
    d._persist_config(["mcp_servers"])
    released: list[str] = []
    if _policy.policy_of(target).trust_all:
        from ...mcp.tools import quarantine_registered

        before = {
            n.split("__", 2)[-1]
            for n in d.platform.registry.mcp_names(name)
            if getattr(d.platform.registry.get(n), "quarantined", False)
        }
        try:
            held = set(quarantine_registered(d.platform.registry, d.platform.config.home).get(name, []))
        except Exception:  # noqa: BLE001 — the setting is saved; the next load applies it
            held = before
        released = sorted(before - held)
    loaded = {n.split("__", 2)[-1] for n in d.platform.registry.mcp_names(name)}
    pins = list(_policy.policy_of(target).pinned)
    return {
        "name": name,
        "policy": _policy.describe(target),
        "released": released,
        # A pin the app does not offer (a typo, or a tool of a later version)
        # is kept and named, never silently dropped.
        "unknown_pins": [p for p in pins if loaded and p not in loaded],
        "note": "saved: it applies to the next call",
    }


def mcp_server_row(d, s: dict[str, Any]) -> dict[str, Any]:
    """ONE configured pack as ``GET /mcp/servers`` lists it (v1.343.0, lane
    J: lifted out of the route so the PATCH answer is the same row). Key and
    header NAMES only, never a value; annotated with the live tool count and
    the load record."""
    from ...mcp.tools import STATE_OFF as _STATE_OFF
    from ...mcp.tools import load_status as _mcp_load_status
    from ...mcp.tools import pack_enabled as _pack_enabled

    name = s.get("name") or ""
    # v1.356.0 (G78): every row says whether the pack is switched on; a
    # switched-off row's state is "off" (it has no load record by design).
    _enabled = _pack_enabled(s)
    loaded = d.platform.registry.mcp_names(name) if name else []
    # v1.299.0: the per-tool view, read off the LIVE Tool objects so the
    # row and the resolver cannot disagree about what is held back.
    tool_rows = []
    for full in loaded:
        live = d.platform.registry.get(full)
        tool_rows.append(
            {
                "name": full.split("__", 2)[-1],
                "write_like": bool(getattr(live, "write_like", True)),
                "quarantined": bool(getattr(live, "quarantined", False)),
            }
        )
    # v1.229.0 (audit U4): WHY a server holds 0 tools. The load record
    # keeps the skip reason (e.g. "FileNotFoundError: npx not found")
    # that used to live only in a daemon.log warning; `null` means it
    # loaded (or was never attempted in this process).
    status = _mcp_load_status(name) if name else None
    # v1.342.0 (lane C): a row carries env KEY NAMES, never a value.
    # `env` (plain entries) and `env_secrets` (vault names) stay out
    # of the answer; `env_keys` + `secret_keys` say what is set. A
    # pre-migration row that still holds a plain token is masked the
    # same way — the key is listed, the value never leaves.
    _plain_env = dict(s.get("env") or {})
    _env_secrets = dict(s.get("env_secrets") or {})
    # v1.343.0 (lane H): an http pack's `headers` are VALUES and its
    # `header_secrets` are vault names — neither rides the row; the
    # row lists header NAMES and says whether an auth value is set.
    _plain_headers = dict(s.get("headers") or {})
    _header_secrets = dict(s.get("header_secrets") or {})
    # v1.351.0 (G12): `arg_secrets` / `url_secret` are vault NAMES (the
    # argv / url twins of `env_secrets`) — they stay out of the row like the
    # others. And the command, args and url are shown MASKED, as the import
    # preview's rows have been since v1.343.0 (`PackSpec.preview_row`): a
    # stored placeholder is already masked, and a row from before the
    # migration (or a Directory connect that has not been migrated yet) must
    # still never put a token in front of the browser.
    from ...detections.redact import mask as _mask

    _row = {
        k: v
        for k, v in s.items()
        if k not in ("env", "env_secrets", "headers", "header_secrets", "arg_secrets", "url_secret")
    }
    if isinstance(_row.get("command"), str):
        _row["command"] = _mask(_row["command"])
    if isinstance(_row.get("url"), str):
        _row["url"] = _mask(_row["url"])
    # v1.342.0 (integration): an HTTP pack's header token (`auth.value`,
    # the non-env secret shape _build_transport reads) is a VALUE too.
    # The row keeps the auth shape and says a value is set, never what.
    # v1.343.0: the same for `auth.secret` (the vault name the POST
    # door stores) — the row says `value_set`, not where.
    _auth_set = False
    if isinstance(_row.get("auth"), dict):
        _auth_set = bool(_row["auth"].get("value") or _row["auth"].get("secret"))
        # Next leaps 45-a: `oauth` (a browser sign-in's token) is a vault
        # NAME too, so it stays out of the row like `secret`.
        _row["auth"] = {
            k: v for k, v in _row["auth"].items() if k not in ("value", "secret", "oauth")
        } | {"value_set": _auth_set}
    _sign_in: dict[str, Any] = {}
    from ...mcp import sign_in as _sign_in_mod

    if _sign_in_mod.is_sign_in_row(s):
        # Next leaps 45-a (additive, a browser sign-in's row only): the press
        # "Sign in with <company>" shows while it needs the user's sign-in.
        _have = _sign_in_mod.signed_in(getattr(d.platform, "secrets", None), str(name))
        _words = str((status or {}).get("last_error") or "") if status else ""
        _needed = (not _have) or (
            _sign_in_mod.SIGN_IN_FIRST in _words and str((status or {}).get("state") or "") in ("failed", "failing")
        )
        _sign_in = {
            "sign_in": {
                "company": _sign_in_mod.row_company(s),
                "signed_in": bool(_have),
                "needed": bool(_needed and _enabled),
            }
        }
    return {
        **_row,
        # Rows saved by the marketplace connect flow OMIT env/args
        # when empty — normalize so clients can rely on the keys
        # (a missing env crashed the Tools page on real installs).
        # v1.351.0 (G12): each argument masked (see above).
        "args": [_mask(str(a)) for a in (s.get("args") or [])],
        "env_keys": sorted(str(k) for k in _plain_env),
        "secret_keys": sorted(str(k) for k in _env_secrets),
        # v1.343.0: the http shape — transport ("stdio" when the
        # row predates it), header NAMES, whether auth is set.
        "transport": (
            s["transport"]
            if isinstance(s.get("transport"), str) and s.get("transport")
            else "stdio"
        ),
        "header_names": sorted(
            {str(k) for k in _plain_headers} | {str(k) for k in _header_secrets}
        ),
        "auth_set": _auth_set,
        "tools_loaded": len(loaded),
        "tool_names": [n.split("__", 2)[-1] for n in loaded],
        # v1.299.0 (additive): write-like tools that APPEARED or
        # CHANGED since the pack was first trusted; they ask until
        # `POST /mcp/servers/{name}/tools/{tool}/trust`.
        "tools": tool_rows,
        "quarantined": [t["name"] for t in tool_rows if t["quarantined"]],
        # v1.577.0: the app's own settings (pins, who asks, trust, resource
        # limits), normalised as the checks read them (`mcp.policy`).
        "policy": _mcp_policy_describe(s),
        "last_error": status.get("last_error") if status else None,
        # v1.256.0 (R-02): the same raw text, plus what it MEANS and
        # what to do. Classified once on the load record so this row
        # and the Overview hero cannot form two opinions about it.
        "reason": status.get("reason") if status else None,
        "fix": status.get("fix") if status else None,
        "last_attempt_at": status.get("at") if status else None,
        # v1.311.0: "starting" while the daemon's background load
        # has not answered yet (packs load after boot now) — a row
        # must not read as "0 tools, broken" in that window.
        # v1.342.0: "ok" / "failed" / "failing" (loaded, but its
        # calls fail) — the row says it in words. v1.356.0 (G78): "off"
        # for a pack the user switched off.
        "state": _STATE_OFF if not _enabled else (status.get("state") if status else None),
        # v1.356.0 (G78): always a bool (absent on the stored row = on).
        "enabled": _enabled,
        # v1.342.0: call-time failures since the last success or
        # Retry, and the child's last output (masked, bounded) —
        # the one clue a crashed pack leaves behind.
        "failures": int(status.get("failures") or 0) if status else 0,
        "stderr_tail": str(status.get("stderr_tail") or "") if status else "",
    } | (
        # v1.415.0 (additive, npx/uvx packs only): how the server was
        # started — directly from the launcher's files, or through the
        # launcher and why (`mcp/direct_launch`).
        {"launch": dict(status["launch"])}
        if status and isinstance(status.get("launch"), dict)
        else {}
    ) | _sign_in


#: The keys that make up a pack row's SHAPE (stdio or http). Anything else a
#: stored row carries (``auto_approve``, a Directory mark) is kept as is by
#: an edit.
_PACK_SHAPE_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "transport",
        "command",
        "args",
        "env",
        "env_secrets",
        "cwd",
        "url",
        "headers",
        "header_secrets",
        "auth",
        # v1.351.0 (G12): rebuilt by the edit, never copied blindly.
        "arg_secrets",
        "url_secret",
    }
)


class McpServerSwitchPatchBody(McpServerPatchBody):
    """``PATCH /mcp/servers/{name}``'s body (v1.356.0, G78): the v1.343.0
    partial edit (:class:`McpServerPatchBody`, unchanged) plus ``enabled`` —
    ``false`` switches the pack OFF without losing it (row, vault secrets and
    manifest kept; tools, client and load record gone), ``true`` switches it
    back on through the Retry's reload (no token typed again). Omitted or
    ``null`` = no switch, so every older body behaves exactly as before.
    (Declared here, beside the route that reads it, rather than in
    ``daemon/schemas.py``.)"""

    enabled: bool | None = None


#: v1.428.0: why a locked app's settings cannot be edited here.
LOCKED_EDIT = (
    "This app is locked down and set up only from its card in Settings › Connections. "
    "To change it, press Disconnect on that card, then connect it again."
)


#: v1.428.0 review: why a locked app cannot be set to run without asking.
LOCKED_ASKS = (
    "This app is locked down: Jarvis asks you before each use of it, and that "
    "cannot be turned off."
)


def update_mcp_pack(d, name: str, body: McpServerPatchBody) -> dict[str, Any]:
    """Edit a configured pack PARTIALLY and reload it (v1.343.0, lane J).

    The row that exists is the base; every field the body carries replaces
    or merges into it (``env`` / ``headers`` key by key, a secret-named
    key's value into the vault under the same names the add door uses;
    ``clear_secrets`` / ``clear_headers`` drop a key's vault row AND its row
    entry; ``auth: null`` drops the token). Omitted = keep; ``""`` is a
    value; ``cwd: ""`` stores no folder, as the add door does. The result
    is validated like a POST (an http pack needs a url, a stdio pack a
    command), every vault write lands BEFORE the row is persisted (a
    refusal changes nothing and names the KEYS), then the pack's live tools
    are unloaded (clients closed) and loaded again through the one loader,
    manifest re-diffed. Answers the ``GET /mcp/servers`` row plus
    ``{reloaded, note}``. A rename is a 422 (the name is the identity).
    Raises ``HTTPException`` exactly as the route answers.
    """
    from ...mcp.secrets import is_secret_key as _is_secret_key
    from ...mcp.secrets import split_env as _split_env
    from ...mcp.secrets import vault_name as _vault_name

    servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
    idx = next(
        (i for i, s in enumerate(servers) if isinstance(s, dict) and s.get("name") == name),
        None,
    )
    if idx is None:
        raise HTTPException(status_code=404, detail="no such server")
    if body.name is not None and body.name.strip() != name:
        raise HTTPException(
            status_code=422,
            detail="the name cannot change; remove the extension and add it again under the new name",
        )
    old = servers[idx]
    if isinstance(old, dict) and old.get("locked"):
        # v1.428.0: a LOCKED app (Microsoft 365) is changed only from its
        # card, where its rules are checked; only its switch stays editable
        # here. It always asks before each use (review: "run without asking"
        # on a mailbox of client data is not a choice this door offers).
        shape = {k for k in body.model_fields_set if k not in ("name", "enabled")}
        if "auto_approve" in shape and not body.auto_approve:
            shape.discard("auto_approve")  # turning it OFF is always fine
        if shape:
            raise HTTPException(
                status_code=409,
                detail=LOCKED_ASKS if shape == {"auto_approve"} else LOCKED_EDIT,
            )
    row = json.loads(json.dumps(old))
    old_transport = (
        row["transport"] if isinstance(row.get("transport"), str) and row.get("transport") else "stdio"
    )
    transport = body.transport if body.transport is not None else old_transport
    is_http = transport in ("http", "sse")

    # Vault work is COLLECTED first and applied in order: writes before the
    # row is persisted (a refusal leaves everything as it was), deletes
    # after (an orphaned vault row is harmless; a lost one is not).
    writes: list[tuple[str, str, str]] = []  # (vault name, value, the KEY for the words)
    deletes: list[str] = []

    # -- the stdio half ---------------------------------------------------- #
    env: dict[str, str] = {str(k): ("" if v is None else str(v)) for k, v in dict(row.get("env") or {}).items()}
    env_secrets: dict[str, str] = {str(k): str(v) for k, v in dict(row.get("env_secrets") or {}).items()}
    if body.env is not None:
        plain, secret_values = _split_env(name, body.env)
        for key, value in plain.items():
            env[key] = value
        for key, value in secret_values.items():
            sname = _vault_name(name, key)
            writes.append((sname, value, key))
            env_secrets[key] = sname
            # A pre-migration plain value under that key is superseded.
            env.pop(key, None)
    for key in body.cleared_secrets():
        sname = env_secrets.pop(key, None)
        if sname:
            deletes.append(sname)
        env.pop(key, None)
    command = body.command if body.command is not None else str(row.get("command") or "")
    cwd = body.cwd if body.cwd is not None else str(row.get("cwd") or "")
    # v1.351.0 (G12): the args. The row SHOWED them masked, and the editor
    # sends that masked line back whenever anything in it changed (often
    # split on whitespace). So: args sent back as shown = unchanged (the
    # stored args and their vault rows stay exactly as they are); otherwise
    # every `***` is put back to the real text it stood for
    # (`carry_masked_args` — one it cannot place is a 422, never a literal
    # `***` over a working secret), then split again like the add door.
    from ...detections.redact import mask as _mask
    from ...mcp.secrets import MaskedValueLeft as _MaskedValueLeft
    from ...mcp.secrets import arg_key as _arg_key
    from ...mcp.secrets import args_unchanged as _args_unchanged
    from ...mcp.secrets import carry_masked_args as _carry_masked_args
    from ...mcp.secrets import resolve_args as _resolve_args
    from ...mcp.secrets import split_args as _split_args
    from ...mcp.secrets import split_url as _split_url

    _vault_get = getattr(getattr(d.platform, "secrets", None), "get", None)
    stored_args = [str(a) for a in (row.get("args") or [])]
    old_arg_secrets = {str(k): str(v) for k, v in dict(row.get("arg_secrets") or {}).items()}
    args: list[str] = stored_args
    arg_secrets: dict[str, str] = dict(old_arg_secrets)
    if body.args is not None:
        shown_before = [_mask(a) for a in stored_args]
        if not _args_unchanged(body.args, shown_before):
            try:
                real_args, carried = _carry_masked_args(
                    body.args, shown_before, _resolve_args(stored_args, old_arg_secrets, _vault_get)
                )
            except _MaskedValueLeft as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            args, arg_values = _split_args(real_args)
            # A value put back for a `***` stays a secret even when, split off
            # its `Authorization:`, it no longer looks like one.
            for i in carried:
                if i not in arg_values:
                    arg_values[i] = real_args[i]
                    args[i] = str(body.args[i])
            arg_secrets = {}
            for i, value in sorted(arg_values.items()):
                sname = _vault_name(name, _arg_key(i))
                writes.append((sname, value, f"argument {i + 1}"))
                arg_secrets[str(i)] = sname
            deletes.extend(n for n in old_arg_secrets.values() if n not in arg_secrets.values())

    # -- the http half ----------------------------------------------------- #
    # v1.351.0 (G12): the url, the same way — sent back as the row showed it
    # = unchanged; a NEW url that carries a secret is vaulted; a `***` that
    # does not match the stored url is a 422.
    stored_url = str(row.get("url") or "")
    url = stored_url
    url_secret = str(row.get("url_secret") or "")
    if body.url is not None and body.url != _mask(stored_url):
        if "***" in body.url:
            raise HTTPException(
                status_code=422,
                detail="the url still shows *** where a hidden value was; type the whole url again",
            )
        url, url_value = _split_url(body.url)
        if url_value:
            sname = _vault_name(name, "url")
            writes.append((sname, url_value, "the url"))
            url_secret = sname
        elif url_secret:
            deletes.append(url_secret)
            url_secret = ""
    headers: dict[str, str] = {
        str(k): ("" if v is None else str(v)) for k, v in dict(row.get("headers") or {}).items()
    }
    header_secrets: dict[str, str] = {
        str(k): str(v) for k, v in dict(row.get("header_secrets") or {}).items()
    }
    if body.headers is not None:
        for header_name, value in dict(body.headers).items():
            h = str(header_name).strip()
            v = "" if value is None else str(value)
            if not h:
                continue
            if _is_secret_key(h):
                if v:
                    sname = _vault_name(name, f"header.{h}")
                    writes.append((sname, v, f"header {h}"))
                    header_secrets[h] = sname
                    headers.pop(h, None)
            else:
                headers[h] = v
    for h in body.cleared_headers():
        sname = header_secrets.pop(h, None)
        if sname:
            deletes.append(sname)
        headers.pop(h, None)
    auth: dict[str, Any] | None = dict(row["auth"]) if isinstance(row.get("auth"), dict) else None
    if body.clears_auth():
        if auth and auth.get("secret"):
            deletes.append(str(auth["secret"]))
        auth = None
    elif body.auth is not None:
        new_auth: dict[str, Any] = {
            "header": body.auth.header.strip(),
            "format": body.auth.format,
        }
        if body.auth.value:
            sname = _vault_name(name, "auth.value")
            writes.append((sname, body.auth.value, "the auth value"))
            new_auth["secret"] = sname
        elif auth and auth.get("secret"):
            new_auth["secret"] = auth["secret"]
        elif auth and auth.get("value"):
            # A pre-migration plain value: kept where it was, still masked
            # by the row (`value_set`), until a new value replaces it.
            new_auth["value"] = auth["value"]
        else:
            new_auth = {}
        auth = new_auth or None

    # -- validate the RESULT like the add door ----------------------------- #
    if is_http:
        url = (url or "").strip()
        if not url:
            raise HTTPException(status_code=422, detail=f"an {transport} extension needs a url")
        if not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="the url must start with http:// or https://")
    else:
        if not (command or "").strip():
            raise HTTPException(status_code=422, detail="an extension that runs on this PC needs a command")

    # -- the new row: today's stored shapes, byte for byte ----------------- #
    if is_http:
        new: dict[str, Any] = {"name": name, "transport": transport, "url": url}
        if url_secret:
            new["url_secret"] = url_secret
        if headers:
            new["headers"] = headers
        if header_secrets:
            new["header_secrets"] = header_secrets
        if auth:
            new["auth"] = auth
        # A pack that moved off stdio leaves its env (and argument) secrets
        # behind.
        deletes.extend(env_secrets.values())
        deletes.extend(arg_secrets.values())
    else:
        new = {
            "name": name,
            "command": command.strip(),
            "args": [str(a) for a in args],
            "env": env,
        }
        if arg_secrets:
            new["arg_secrets"] = arg_secrets
        if env_secrets:
            new["env_secrets"] = env_secrets
        if cwd:
            new["cwd"] = cwd
        # A pack that moved off http leaves its header / auth (and url)
        # secrets behind.
        deletes.extend(header_secrets.values())
        if auth and auth.get("secret"):
            deletes.append(str(auth["secret"]))
        if url_secret:
            deletes.append(url_secret)
    for key, value in row.items():
        if key not in _PACK_SHAPE_KEYS:
            new[key] = value
    if body.auto_approve is True:
        new["auto_approve"] = True
    elif body.auto_approve is False:
        new.pop("auto_approve", None)  # absent == off, matching POST

    # C13-A1: Never allow PATCH to transform an unlocked extension into a
    # locked app's program (e.g. npx @softeria/ms-365-mcp-server) or keep a
    # forged locked row.
    from ...connectors.locked_pack import locked_elsewhere_words, unlocked_copy

    _home = getattr(getattr(d.platform, "config", None), "home", None)
    _locked_app = unlocked_copy(new, home=_home)
    if _locked_app:
        raise HTTPException(status_code=409, detail=locked_elsewhere_words(_locked_app))

    # -- the vault, then the row, then the vault's leftovers --------------- #
    secrets = getattr(d.platform, "secrets", None)
    try:
        for sname, value, key in writes:
            if secrets is None:
                raise RuntimeError("no vault")
            secrets.set(sname, value, kind="api_key", description=_agents_mod()._mcp_vault_desc(name, key))
    except Exception as exc:  # noqa: BLE001 — names only, never the value
        refused = sorted(key for _s, _v, key in writes)
        # v1.506.0 (north-star 8.1): a fixed sentence, NOT plain_failure — a
        # vault failure's own text could carry what it was given, so it is
        # never kept on screen; the class name goes to the log.
        log.warning("the vault refused an extension's keys (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail=f"The vault could not keep {', '.join(refused)}, so the extension was not changed.",
        )
    servers[idx] = new
    d.platform.config.mcp_servers = servers
    d._persist_config(["mcp_servers"])
    for sname in dict.fromkeys(deletes):
        try:
            if secrets is not None:
                secrets.delete(sname)
        except Exception as exc:  # noqa: BLE001 — the row no longer names it
            log.warning("Extension %r: vault row %r could not be deleted: %s", name, sname, type(exc).__name__)

    # -- unload, then load again through the one loader -------------------- #
    from ...mcp.tools import mcp_tools as _mcp_tools
    from ...mcp.tools import pack_enabled as _pack_enabled
    from ...mcp.tools import switch_off_pack as _switch_off_pack
    from ...mcp.tools import unload_pack_tools as _unload_pack_tools

    if not _pack_enabled(new):
        # v1.356.0 (G78): an edit to a switched-off pack is SAVED (its
        # `enabled = false` rode along with the row's other non-shape keys)
        # and stays off: nothing is loaded behind the switch's back. The
        # answer says so; switching it on loads the edited row.
        _switch_off_pack(d.platform.registry, name)
        off_notes = ["saved; it's switched off, so it starts when you turn it on"]
        if body.auto_approve is not None and bool(body.auto_approve) != bool(old.get("auto_approve")):
            off_notes.append("restart Iron Jarvis for autonomous agents to pick up the auto-approve change")
        return {
            **_agents_mod().mcp_server_row(d, new),
            "reloaded": False,
            "note": "; ".join(off_notes),
        }
    _unload_pack_tools(d.platform.registry, name)
    if _mcp_pack_blocked_by_local_only(d, new):
        lo_notes = ["saved, but Local only is on so this remote extension was not started"]
        if body.auto_approve is not None and bool(body.auto_approve) != bool(old.get("auto_approve")):
            lo_notes.append("restart Iron Jarvis for autonomous agents to pick up the auto-approve change")
        return {
            **_agents_mod().mcp_server_row(d, new),
            "reloaded": False,
            "note": "; ".join(lo_notes),
        }
    loaded = 0
    errors: dict[str, dict[str, Any]] = {}
    try:
        # `home`: the reload re-diffs the pack against its manifest, as a
        # Retry does, so a tool that arrived with the edit is held back
        # exactly as it would be at the next boot.
        for tool in _mcp_tools(
            [new],
            secret_resolver=d.platform.secrets.get,
            home=d.platform.config.home,
            errors=errors,
        ):
            d.platform.registry.register(tool, mcp=True)
            loaded += 1
    except Exception as exc:  # noqa: BLE001 — the row is saved; say why it did not start
        errors.setdefault(name, {"reason": plain_failure("The extension's server did not start.", exc)})
        loaded = 0
    notes: list[str] = []
    if not loaded:
        failure = errors.get(name)
        if failure is not None:
            reason = _mask_mcp_failure_text(failure.get("reason") or failure.get("error")) or "it did not start"
            notes.append(f"saved, but it did not start: {reason}; see its row for the fix")
        else:
            notes.append("saved; it connected but advertised no tools, see its row")
    if body.auto_approve is not None and bool(body.auto_approve) != bool(old.get("auto_approve")):
        notes.append("restart Iron Jarvis for autonomous agents to pick up the auto-approve change")
    return {
        **_agents_mod().mcp_server_row(d, new),
        "reloaded": loaded > 0,
        "note": "; ".join(notes) if notes else None,
    }



def register(
    app: FastAPI,
    d,
    *,
    register_reload: Callable[[FastAPI, Any], None] | None = None,
) -> None:
    """Attach custom-tool and MCP extension routes in original ``routes/agents.py`` order."""
    # Custom (agent/user-authored) reusable tools.
    @app.get("/tools/custom")
    def list_custom_tools() -> dict[str, Any]:
        import json as _json

        def _load(s: str):
            try:
                return _json.loads(s or "[]")
            except (TypeError, ValueError):
                return []

        return {
            "tools": [
                {
                    "name": r.name,
                    "description": r.description,
                    "parameters": _load(r.params_json),
                    "command": _load(r.argv_json),
                    "timeout_seconds": r.timeout_seconds,
                    "created_by": r.created_by,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in d.platform.tools_registry.list()
            ]
        }

    @app.post("/tools/custom")
    def create_custom_tool(body: CustomToolCreate) -> dict[str, Any]:
        import re as _re

        name = (body.name or "").strip()
        if not _re.match(r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$", name):
            raise HTTPException(status_code=400, detail="invalid tool name")
        if d.platform.registry.get(name) is not None and name not in set(
            d.platform.registry.custom_names()
        ):
            raise HTTPException(status_code=400, detail=f"'{name}' is a built-in tool")
        if not body.command:
            raise HTTPException(status_code=400, detail="command (argv) is required")
        # THE PROGRAM MUST EXIST (v1.205.0) — the same refusal, same wording,
        # as the `tool_create` agent tool: both doors go through
        # `missing_program_error`, so a dead tool (POSIX `mv` on a Windows
        # install — 22/22 live failures) is never persisted from either side.
        from ...tools.dynamic import missing_program_error

        not_installed = missing_program_error(
            [str(c) for c in body.command if str(c).strip()]
        )
        if not_installed:
            raise HTTPException(status_code=400, detail=not_installed)
        try:
            rec = d.platform.tools_registry.register(
                name, body.description, body.parameters, body.command, body.timeout_seconds
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That tool could not be saved.", exc))
        d.platform.registry.register(d.platform.tools_registry.build_tool(rec), custom=True)
        return {"name": rec.name}

    @app.post("/tools/custom/generate")
    async def generate_custom_tool(body: ToolGenerateBody) -> dict[str, Any]:
        """Describe the tool you want in plain language — an LLM designs the
        command-line tool (name, typed parameters, argv template) and it is
        registered immediately, usable by every agent."""
        from ...core.jsonish import loads_object
        from ...providers.adapters.base import LLMMessage

        provider = body.provider or d.platform.config.default_provider
        model = body.model or d.platform.config.default_model
        try:
            adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=plain_failure("That model could not be used. Choose another model in Settings.", exc))

        system = (
            "You design COMMAND-LINE tools for an agent platform running on "
            f"{'Windows' if os.name == 'nt' else 'POSIX'}. A tool runs an argv "
            "command in a workspace, with {param} placeholders filled from typed "
            "parameters. Respond with ONLY a JSON object (no prose, no fence): "
            '{"name": "snake_case_name", "description": "one line: what it does '
            'and when an agent should use it", "parameters": [{"name": "...", '
            '"type": "string|number|boolean", "required": true, "description": '
            '"..."}], "command": ["program", "arg", "{param}"], '
            '"timeout_seconds": 60}. Prefer python -c or powershell -Command for '
            "portability; keep it safe (no destructive defaults); every {param} "
            "in command MUST exist in parameters."
        )
        resp, _p, _m = await d._one_shot_complete(
            provider,
            adapter,
            system=system,
            messages=[
                LLMMessage(role="user", content=f"Design a tool for: {body.description}")
            ],
        )
        spec = loads_object(resp.text or "")
        if not isinstance(spec, dict) or not isinstance(spec.get("command"), list):
            raise HTTPException(
                status_code=422,
                detail="the model did not return a valid tool spec — try rephrasing",
            )
        # Register through the SAME validated path as a hand-made tool.
        try:
            timeout_s = int(spec.get("timeout_seconds") or 60)
        except (TypeError, ValueError):
            timeout_s = 60
        raw_params = spec.get("parameters")
        create = CustomToolCreate(
            name=str(spec.get("name") or ""),
            description=str(spec.get("description") or body.description)[:300],
            parameters=[p for p in raw_params if isinstance(p, dict)] if isinstance(raw_params, list) else [],
            command=[str(c) for c in spec["command"]],
            timeout_seconds=timeout_s,
        )
        result = await asyncio.to_thread(create_custom_tool, create)
        return {
            **result,
            "spec": create.model_dump(),
            "reply": (
                f"Built the `{create.name}` tool — it's live for every agent now. "
                "Try it, and delete/regenerate if it's not quite right."
            ),
        }

    @app.get("/mcp/catalog")
    async def mcp_catalog() -> dict[str, Any]:
        """The add-a-pack catalog, each row carrying ``runtime_ready``.

        v1.316.0 (UX wave 4): the Tools page painted EVERY pack with an amber
        "Needs Node" on a machine that runs Node, because ``needs`` is a static
        field. ``runtime_ready`` answers "would the launcher find this pack's
        command right now?" with the launcher's OWN resolution
        (``resolve_launcher``: real PATH, then the per-user bin dirs a
        GUI-launched daemon misses) — a which-only check would disagree with
        what actually starts. Computed per request (a user who installs uv
        sees it on reload), on COPIES (never written into the shared list),
        off the loop (PATH probes touch the disk), and any fault is False,
        never a 500. v1.343.0: the resolution is :func:`launcher_ready`,
        shared with the import preview.
        """

        def _rows() -> list[dict[str, Any]]:
            cache: dict[str, bool] = {}
            out: list[dict[str, Any]] = []
            for row in d._MCP_CATALOG:
                # v1.355.0 (G44): a server reached over the network (GitHub's
                # own) launches nothing here, so nothing is missing — the
                # import preview's rule for an http/sse pack.
                if str(row.get("transport") or "stdio").lower() in ("http", "sse"):
                    out.append({**row, "runtime_ready": True})
                    continue
                cmd = str(row.get("command") or "")
                if cmd not in cache:
                    cache[cmd] = _agents_mod().launcher_ready(cmd)
                out.append({**row, "runtime_ready": cache[cmd]})
            return out

        return {"catalog": await asyncio.to_thread(_rows)}

    @app.post("/mcp/import/preview")
    def mcp_import_preview(body: McpImportPreviewBody) -> dict[str, Any]:
        """What a paste would add (v1.343.0, "add a pack in one paste").

        ``mcp/import_config.parse_any`` reads a Claude Desktop / Claude Code
        / VS Code / Cursor JSON block, a Codex TOML, a single server object,
        a command line, a URL or an ``npx mcp-remote`` line into specs; the
        rows carry NAMES ONLY (env keys, secret keys, header names) plus
        ``exists`` / ``runtime_ready`` / ``launcher_note``. A value the
        paste carried never comes back — the apply route re-parses the
        text server-side. ``unrecognised`` is True when the text said
        something and none of it was a pack.
        """
        from ...mcp.import_config import parse_any

        text = body.text or ""
        specs = parse_any(text)
        return {
            "servers": _agents_mod().preview_rows(d, specs),
            "unrecognised": bool(text.strip()) and not specs,
        }

    @app.post("/mcp/import/apply")
    def mcp_import_apply(body: McpImportApplyBody) -> dict[str, Any]:
        """Add the chosen packs out of a paste (v1.343.0).

        The TEXT is parsed again here (values never round-trip through the
        browser; ``overrides`` are the values the user typed for keys the
        paste did not carry) and every chosen pack goes through the one add
        door (:func:`add_mcp_pack`) — secrets split into the vault, the live
        load run, the note saying why a pack did not start. Answers
        ``{added: [{name, tools_loaded, note, state}], skipped: [{name,
        why}]}``; an existing name is skipped unless ``replace`` is true.
        ``source`` (one of the scanned config files) is the sources door's
        branch of this same route.
        """
        from ...mcp.import_config import parse_any

        text = body.text or ""
        source = (body.source or "").strip()
        if text.strip():
            specs = parse_any(text)
        elif source:
            # v1.343.0 (lane I): the sources door. The file is RE-READ here by
            # its scan key — the browser never sends a path, and a key the
            # scan does not know is refused — so values come off the disk
            # and go straight into the vault, never through the browser.
            from ...mcp.import_sources import read_source

            scanned = read_source(d.platform, source)
            if scanned is None:
                raise HTTPException(status_code=404, detail="no such config file source")
            if not scanned.readable:
                raise HTTPException(
                    status_code=409,
                    detail=scanned.note or f"{scanned.label}'s config file was not found",
                )
            specs = scanned.specs
        else:
            raise HTTPException(status_code=400, detail="paste a config block, a command line or a URL")
        if not body.names:
            raise HTTPException(status_code=400, detail="choose at least one extension to add")
        return _agents_mod()._apply_specs(
            d, specs, list(body.names), dict(body.overrides or {}), bool(body.auto_approve), bool(body.replace)
        )

    @app.get("/mcp/import/sources")
    async def mcp_import_sources() -> dict[str, Any]:
        """The MCP servers the user's other apps already have (v1.343.0).

        ``mcp/import_sources.scan`` reads, READ-ONLY and off the loop,
        ``~/.claude.json`` (``CLAUDE_CONFIG_DIR`` honoured), Claude Code's
        ``settings.json``, the active project's ``.mcp.json``, Claude
        Desktop's config, Codex's ``config.toml`` (``CODEX_HOME`` honoured),
        Cursor's ``mcp.json`` and VS Code's user ``settings.json``. Each
        row is ``{source, label, origin, readable, note, servers}`` with the
        same preview rows the paste door answers — names only, never a
        value. A missing file is ``readable: false`` with an empty note; a
        malformed one names the file in one line, never its contents. Iron
        Jarvis's own server entries are not listed.

        v1.354.0 (G50): also VS Code's ``User/mcp.json``, a project's
        ``.vscode/mcp.json`` and ``.cursor/mcp.json`` (only while a project
        is active), Windsurf, Gemini CLI and the installed Claude Code
        plugins; rows carry ``disabled`` / ``exists_as`` / ``blurb`` (see
        :func:`preview_rows`).

        Wave C (item 30): also OpenCode's ``opencode.json(c)`` /
        ``config.json`` (and a project's own), Grok's ``~/.grok/config.toml``
        (and a project's ``.grok/config.toml``), Antigravity's
        ``~/.gemini/config/mcp_config.json`` and Pi's ``~/.pi/agent/mcp.json``
        (and a project's ``.pi/mcp.json``) — read-only, names only, each
        tool's placeholders asked for, never a value.
        """
        from ...mcp.import_sources import scan

        def _rows() -> list[dict[str, Any]]:
            # v1.354.0: what is already connected and the catalog's lines
            # are read ONCE for every file, not once per file.
            ag = _agents_mod()
            try:
                known = ag.connection_index(d)
            except Exception:  # noqa: BLE001
                known = {}
            try:
                blurbs = ag.catalog_blurbs(d)
            except Exception:  # noqa: BLE001
                blurbs = {}
            out: list[dict[str, Any]] = []
            for item in scan(d.platform):
                try:
                    servers = (
                        ag.preview_rows(d, item.specs, known=known, blurbs=blurbs) if item.readable else []
                    )
                except Exception:  # noqa: BLE001 — one bad file never hides the rest
                    servers = []
                out.append(item.row(servers))
            return out

        return {"sources": await asyncio.to_thread(_rows)}

    @app.get("/mcp/servers")
    def mcp_servers() -> dict[str, Any]:
        """Configured MCP servers, each annotated with how many of its tools are
        currently LIVE in the registry (0 = configured but not loaded — usually a
        server that failed to connect, or was added and needs a restart)."""
        # v1.343.0 (lane J): the row is built by `mcp_server_row` so the
        # PATCH answer and this list cannot disagree.
        servers = [
            _agents_mod().mcp_server_row(d, s)
            for s in list(getattr(d.platform.config, "mcp_servers", None) or [])
        ]
        # The Tools page checkbox binds to EFFECTIVE (what the boot-time
        # resolver actually grants: the global switch OR any per-server flag) —
        # a checkbox showing "off" while agents run tools unprompted would be
        # the dishonest kind of simple.
        _global = bool(getattr(d.platform.config, "mcp_auto_approve", False))
        # v1.356.0 ship fix: a switched-off pack's flag grants nothing — the
        # boot resolver's rule (mcp.tools.pack_grants_auto), read here too.
        from ...mcp.tools import pack_grants_auto as _pack_grants_auto

        _effective = _global or any(_pack_grants_auto(s) for s in servers)
        return {
            "servers": servers,
            "auto_approve_global": _global,
            "auto_approve_effective": _effective,
        }

    @app.patch("/mcp/settings")
    def patch_mcp_settings(body: McpSettingsPatch) -> dict[str, Any]:
        """The global "Let agents use plug-in tools without asking" switch
        (v1.127.0). Twice reported as "the checkbox doesn't stick": it used to
        be an unsaved form field consumed only by the next connect. Now it IS
        the setting.

        ON sets the persisted global flag. OFF turns the global flag off AND
        clears every per-server auto_approve — an unchecked box must mean
        "agents ask", not "agents ask unless some older per-plug-in flag still
        trusts everything" (mcp_call is one shared permission key, so any
        surviving flag would keep the blanket grant alive). ``None`` reads
        without changing. Applied by the ask-resolver at boot, so the response
        says restart rather than pretending it is live.
        """
        servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
        if body.auto_approve is None:
            _global = bool(getattr(d.platform.config, "mcp_auto_approve", False))
            return {
                "auto_approve_global": _global,
                "auto_approve_effective": _global
                or any(bool(s.get("auto_approve")) for s in servers),
                "note": None,
            }
        # Redesign S2: the global flag through the one writer (ledger + Undo).
        # v1.433.0 (Wave 1, A2): the per-app flags an OFF clears are cleared
        # BY the writer (settings/writer._mcp_auto_approve), so chat's
        # protected change and this switch do the same thing.
        from .settings import config_writer

        config_writer(d).apply({"mcp_auto_approve": bool(body.auto_approve)}, actor="tools_page")
        return {
            "auto_approve_global": bool(body.auto_approve),
            "auto_approve_effective": bool(body.auto_approve),
            "note": (
                "saved — restart Iron Jarvis so autonomous agents may use extension tools without asking"
                if body.auto_approve
                else "saved — every extension will ask before use again after the next restart"
            ),
        }

    @app.post("/mcp/servers/{name}/test")
    def test_mcp_server(name: str) -> dict[str, Any]:
        """Connect to a configured server RIGHT NOW and list its tools — proves
        the command/URL + auth work without waiting for a restart. Read-only —
        it registers nothing, so it must not touch the load record either
        (``record=False``): a green Test over a pack that failed at boot would
        otherwise clear ``last_error``, hide the Tools row's Retry and let the
        Overview say nominal while agents still hold none of its tools."""
        servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
        cfg = next((s for s in servers if s.get("name") == name), None)
        if cfg is None:
            raise HTTPException(status_code=404, detail="no such server")
        if _mcp_pack_blocked_by_local_only(d, cfg):
            return {
                "ok": False,
                "count": 0,
                "tools": [],
                "error": _LOCAL_ONLY_MCP_MSG,
                "reason": _LOCAL_ONLY_MCP_MSG,
                "fix": "Turn off Local only or use an extension on this PC or network.",
                "stderr_tail": "",
            }
        from ...mcp.tools import mcp_tools as _mcp_tools

        # v1.342.0: the loader hands a probe's failure back through `errors`,
        # so the answer is the REAL load error with its reason, fix and the
        # child's last output — "advertised no tools" is said only when the
        # pack really connected and listed none.
        errors: dict[str, dict[str, Any]] = {}
        try:
            tools = _mcp_tools(
                [cfg], secret_resolver=d.platform.secrets.get, record=False, errors=errors
            )
        except Exception as exc:  # noqa: BLE001 — report, never crash
            return {
                "ok": False,
                "count": 0,
                "tools": [],
                "error": plain_failure("The extension could not be reached to list its tools.", exc),
                "reason": "",
                "fix": "",
                "stderr_tail": "",
            }
        failure = errors.get(name)
        if failure is not None:
            return {
                "ok": False,
                "count": 0,
                "tools": [],
                "error": _mask_mcp_failure_text(failure.get("error")) or "the extension did not start",
                "reason": _mask_mcp_failure_text(failure.get("reason") or ""),
                "fix": _mask_mcp_failure_text(failure.get("fix") or ""),
                "stderr_tail": _mask_mcp_failure_text(failure.get("stderr_tail") or ""),
            }
        names = [t.name.split("__", 2)[-1] for t in tools]
        return {
            "ok": bool(tools),
            "count": len(tools),
            "tools": names,
            "error": None if tools else "connected but the server advertised no tools",
            "reason": "",
            "fix": "",
            "stderr_tail": "",
        }

    if register_reload is not None:
        register_reload(app, d)
    else:
        @app.post("/mcp/servers/{name}/reload")
        def reload_mcp_server(name: str, detail: bool = False) -> dict[str, Any]:
            try:
                r = _agents_mod().reload_mcp_pack(d, name)
            except KeyError:
                raise HTTPException(status_code=404, detail="no such server")
            payload: dict[str, Any] = {
                "ok": r["ok"],
                "tools_loaded": r["tools_loaded"],
                "last_error": r["last_error"],
            }
            if detail:
                payload["reason"] = str(r.get("reason") or "")
                payload["fix"] = str(r.get("fix") or "")
                if "sign_in" in r:
                    payload["sign_in"] = r["sign_in"]
                if r.get("stderr_tail"):
                    payload["stderr_tail"] = str(r["stderr_tail"])
            return payload

    @app.post("/mcp/servers/{name}/tools/{tool}/trust")
    def trust_mcp_tool(name: str, tool: str) -> dict[str, Any]:
        """The user trusts ONE quarantined tool by name (v1.299.0).

        A write-like tool that appeared (or changed shape) after its pack was
        connected asks regardless of the pack's auto-approve. This clears that:
        the manifest marks it trusted (so the next boot/reload keeps it) and the
        live Tool's flag drops, so the pack's permission applies to it from the
        next call. Per TOOL on purpose — trusting the pack again wholesale is
        what the quarantine exists to stop. 404 when the pack or the tool is
        unknown to both the manifest and the registry.
        """
        servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
        if not any(s.get("name") == name for s in servers):
            raise HTTPException(status_code=404, detail="no such server")
        from ...mcp.tools import clear_quarantine as _clear_quarantine

        if not _clear_quarantine(d.platform.config.home, d.platform.registry, name, tool):
            raise HTTPException(status_code=404, detail="no such tool")
        return {"ok": True, "server": name, "tool": tool}

    @app.post("/mcp/servers")
    def add_mcp_server(body: McpServerBody) -> dict[str, Any]:
        """Register an external MCP server — see :func:`add_mcp_pack`."""
        return _agents_mod().add_mcp_pack(d, body)

    @app.patch("/mcp/servers/{name}")
    def patch_mcp_server(name: str, body: McpServerSwitchPatchBody) -> dict[str, Any]:
        """Edit a connected pack (v1.343.0, lane J: PARTIAL — see
        :func:`update_mcp_pack`), or just flip its auto-approve (v1.103.0),
        or switch it on/off (v1.356.0, G78: ``enabled`` — see
        :func:`switch_mcp_pack`).

        The auto-approve flip could only ever be set at CONNECT time —
        changing your mind meant deleting the pack and re-adding it, and the
        Tools page offered a checkbox that looked like a setting but was really
        a form field for the next connect, so it never reflected or changed
        what was stored. A body carrying nothing but ``auto_approve`` still
        takes this path, byte for byte: no reload, the same answer.

        Takes effect for autonomous agents at the next restart (the ask-resolver
        is built once at boot), and the response says so rather than implying it
        is live. Turning it OFF is honest immediately in the sense that it stops
        being re-applied on the next boot.
        """
        switch = body.enabled
        edit_fields = set(body.model_fields_set) - {"enabled"}
        if switch is not None:
            if body.name is not None and body.name.strip() != name:
                raise HTTPException(
                    status_code=422,
                    detail="the name cannot change; remove the extension and add it again under the new name",
                )
            if edit_fields <= {"name"}:
                # A bare switch: the Tools row's and the Directory card's.
                return _agents_mod().switch_mcp_pack(d, name, switch)
            if not edit_fields <= {"auto_approve"}:
                # An edit AND a switch: OFF lands first (the edit is then
                # saved and not loaded); ON lands last (it loads the EDITED
                # row once, through the Retry's reload).
                if not switch:
                    _agents_mod().switch_mcp_pack(d, name, False)
                    return _agents_mod().update_mcp_pack(d, name, body)
                _agents_mod().update_mcp_pack(d, name, body)
                return _agents_mod().switch_mcp_pack(d, name, True)
        if edit_fields and not edit_fields <= {"auto_approve"}:
            return _agents_mod().update_mcp_pack(d, name, body)
        servers = list(getattr(d.platform.config, "mcp_servers", None) or [])
        target = next((s for s in servers if s.get("name") == name), None)
        if target is None:
            raise HTTPException(status_code=404, detail="no such server")
        if body.auto_approve is None:
            return {"name": name, "auto_approve": bool(target.get("auto_approve"))}
        if body.auto_approve and target.get("locked"):
            # v1.428.0 review: a LOCKED app (Microsoft 365) always asks.
            raise HTTPException(status_code=409, detail=LOCKED_ASKS)

        if body.auto_approve:
            target["auto_approve"] = True
        else:
            target.pop("auto_approve", None)  # absent == off, matching POST
        d.platform.config.mcp_servers = servers
        d._persist_config(["mcp_servers"])
        answer: dict[str, Any] = {
            "name": name,
            "auto_approve": bool(body.auto_approve),
            "note": (
                "saved — restart Iron Jarvis for autonomous agents to pick this up"
            ),
        }
        if switch is not None:
            # v1.356.0 (G78): `{auto_approve, enabled}` — the flip above, then
            # the switch; a bare `{auto_approve}` never reaches here.
            sw = _agents_mod().switch_mcp_pack(d, name, switch)
            answer.update(
                {"enabled": sw.get("enabled"), "changed": sw.get("changed"), "reloaded": sw.get("reloaded")}
            )
        return answer

    @app.put("/mcp/servers/{name}/policy")
    def put_mcp_policy(name: str, body: McpPolicyBody) -> dict[str, Any]:
        """One app's own settings (v1.577.0) — see :func:`set_mcp_policy`."""
        return _agents_mod().set_mcp_policy(d, name, body)

    @app.delete("/mcp/servers/{name}")
    def delete_mcp_server(name: str) -> dict[str, Any]:
        """Remove a pack — see :func:`remove_mcp_pack` (the one remove path;
        the import door's ``replace`` uses it too)."""
        return _agents_mod().remove_mcp_pack(d, name)

    @app.post("/mcp/suggest")
    async def suggest_mcp_server(body: McpSuggestBody) -> dict[str, Any]:
        """Describe what you want to connect — an LLM proposes the MCP server
        config (returned for review; nothing is added until you confirm)."""
        from ...core.jsonish import loads_object
        from ...providers.adapters.base import LLMMessage

        provider = body.provider or d.platform.config.default_provider
        model = body.model or d.platform.config.default_model
        try:
            adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=plain_failure("That model could not be used. Choose another model in Settings.", exc))
        system = (
            "You configure MCP (Model Context Protocol) stdio servers. Respond "
            "with ONLY a JSON object: {\"name\": \"kebab-name\", \"command\": "
            "\"npx\", \"args\": [\"-y\", \"<package>\", ...], \"env\": "
            "{\"KEY\": \"<what to put here>\"}, \"reply\": \"one short line: "
            "what this connects and any credential the user must supply\"}. "
            "Prefer well-known official/community MCP packages; if none fits, "
            "say so in reply and return an empty command."
        )
        resp, _p, _m = await d._one_shot_complete(
            provider,
            adapter,
            system=system,
            messages=[LLMMessage(role="user", content=body.description)],
        )
        spec = loads_object(resp.text or "")
        if not isinstance(spec, dict):
            raise HTTPException(
                status_code=422, detail="no valid suggestion — try rephrasing"
            )
        return {"suggestion": spec}

    @app.delete("/tools/custom/{name}")
    def delete_custom_tool(name: str) -> dict[str, Any]:
        # v1.504.0 (north-star plan 4.8): recorded with its Undo
        # (settings/page_records: the "custom_tool" record kind).
        from ...settings import page_records as _pr

        prior = _pr.snapshot(d.platform, _pr.CUSTOM_TOOL, name)
        removed = d.platform.tools_registry.remove(name)
        d.platform.registry.unregister(name)
        out: dict[str, Any] = {"removed": removed}
        if removed and prior is not None:
            out["action_id"] = _pr.journal_removal(
                d.platform, tool="custom_tool_delete", record=_pr.CUSTOM_TOOL, name=name, prior=prior,
                summary=f"Removed the custom tool '{name}'.",
            )
        return out
