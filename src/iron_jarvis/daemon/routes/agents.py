"""Agent/tool routes facade: core agents, roster, threads, spawn + flat submodule delegation.

Decomposed flat into:
* :mod:`.agents_panel` — ``/tools``, ``/skills*``, ``/chat/panel*``
* :mod:`.agents_remote` — ``/agents/remote*``, ``/agents/task-door*``
* :mod:`.agents_files` — ``/agents/{name}/files*``, ``/inbox``, ``/avatar``, ``/faces``
* :mod:`.agents_mcp` — ``/tools/custom*``, ``/mcp/*``

All public and test-imported symbols stay re-exported here, and :func:`register`
mounts every submodule in exact original Starlette route-registration order.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException

from ...agents import faces
from ...agents import hand_off_guard  # v1.529.0: one run per hand-off
from ...agents import model_team as _team
from ...agents.allowance import allowance_state, month_spend, refusal_for
from ...agents.files import agent_slug  # noqa: F401
from ...agents.remote import RemoteAgentRegistry  # noqa: F401 - registers SQLModel table
from ...core.logging import get_logger
from ...core.models import AgentType
from ..app import _session_view
from ..chat_append import append_to_chat_thread  # noqa: F401 - monkeypatch seam for agents_panel
from ..schemas import (
    AGENT_APPROVAL_MODES,
    AgentCreate,
    AgentPatch,
    McpServerBody,
    PauseBody,
    RemoteAgentRun,
    SpawnBody,
)
from . import agents_files as _agents_files
from . import agents_mcp as _agents_mcp
from . import agents_panel as _agents_panel
from . import agents_remote as _agents_remote
from .agents_files import (  # noqa: F401 - re-exported for callers & tests
    _AVATAR_MAX_BYTES,
    _AVATAR_MAX_DIM,
    _AVATAR_PROMPT,
    _NO_IMAGE_MODEL,
    _PREVIEW_CHARS,
    _PREVIEW_UNSAFE,
    AgentFilesInstructions,
    AgentFilesNotes,
    _avatar_slug,
    _generate_avatar_bytes,
    _normalize_avatar_png,
    _preview_text,
    _sniff_image,
    _thread_activity,
)
from .agents_mcp import (  # noqa: F401 - re-exported for callers & tests
    LOCKED_ASKS,
    LOCKED_EDIT,
    LOCKED_POLICY,
    ConnectionIndex,
    McpServerSwitchPatchBody,
    _apply_specs,
    _blurb_for,
    _body_from_spec,
    _exists_for,
    _first_package,
    _first_sentence,
    _fold_name,
    _mcp_policy_describe,
    _pack_row,
    _pack_vault_values,
    _package_key,
    _plain_validation_words,
    _put_back_pack,
    _same_server,
    _same_server_other_name,
    _server_key,
    catalog_blurbs,
    connection_index,
    known_connections,
    launcher_note,
    launcher_ready,
    mcp_server_row,
    preview_rows,
    set_mcp_policy,
    switch_mcp_pack,
    update_mcp_pack,
)
from .agents_panel import (  # noqa: F401 - re-exported for callers & tests
    _PANEL_ROUNDS,
    _PANEL_STOPPED,
    _ROUND_ID_RX,
    panel_reply_lines,
    panel_round_id,
    stop_panel_round,
)
from .agents_remote import (  # noqa: F401 - re-exported for callers & tests
    FIREWALL_NOTE,
    FIREWALL_PLACE,
    LAN_ACCESS_KEY,
    LAN_ACCESS_PLACE,
    PAIRED_REMOTE_REFUSAL,
    _lan_access_label,
    reachability,
)

log = get_logger("daemon.routes.agents")

#: A day off with no stated reason still has one on the record (v1.295.0):
#: this is what every refused spawn says back until the agent is resumed.
PAUSE_DEFAULT_REASON = "paused by the user"

#: How the allowance AUTO-pause words its reason — the literal
#: ``agents.allowance.after_run`` writes (``f"monthly allowance used up (…)"``).
#: A user's own pause never starts like this, which is how the PATCH below
#: tells "lift it because the allowance was raised" from "the user said no".
#: Pinned against that source line in tests/test_agent_employee_routes_v1295.py.
AUTO_PAUSE_PREFIX = "monthly allowance used up"


def _open_folder(path: str) -> None:
    """Show *path* in the OS file manager (Explorer / Finder / xdg-open).
    Module-level so tests monkeypatch it instead of really opening a window —
    the ``routes/documents._open_native`` pattern."""
    import subprocess
    import sys

    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 — explicit, user-initiated open
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])



def add_mcp_pack(
    d, body: McpServerBody, *, enabled: bool = True, secret_places: dict[str, list[Any]] | None = None
) -> dict[str, Any]:
    """Register an external MCP server (persisted; loaded live best-effort,
    guaranteed on the next restart).

    The ONE add path (v1.343.0): ``POST /mcp/servers`` delegates here, and
    the import/apply door adds each chosen pack through the same function
    so the secret split, the live load and the add note cannot drift.
    Raises ``HTTPException`` exactly as the route answers.

    v1.355.0 (G44): the body lives in :func:`iron_jarvis.mcp.pack_door.
    add_pack` so the Directory's Connect and the chat's ``app_connect`` go
    through it too (a service must not import a route module); this wrapper
    keeps the route's name, signature and answer byte for byte.

    v1.356.0 (G78): ``enabled=False`` (keyword only; the import door, for a
    server its app had switched off) saves the pack switched off — see
    :func:`iron_jarvis.mcp.pack_door.add_pack`. Every other caller is
    unchanged.

    Next leaps 45-b: ``secret_places`` (keyword only; the import door, from
    ``mcp.import_config.secret_places``) names the env keys, header names
    and argument indexes whose value the config marks as a password: they go
    to the vault whatever they are called.
    """
    from ...mcp.pack_door import PackDoorError, add_pack

    marked: dict[str, Any] = {}
    if secret_places:
        marked = {
            "secret_keys": list(secret_places.get("env") or []),
            "secret_headers": list(secret_places.get("headers") or []),
            "secret_args": list(secret_places.get("args") or []),
        }
    try:
        if enabled:
            return add_pack(d.platform, body, persist=d._persist_config, **marked)
        return add_pack(d.platform, body, persist=d._persist_config, enabled=False, **marked)
    except PackDoorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)



def remove_mcp_pack(d, name: str) -> dict[str, Any]:
    """Remove a configured pack: its config row, its vault rows
    (``mcp.<name>.*``), its manifest, its live tools and their client.

    The ONE remove path (v1.343.0): ``DELETE /mcp/servers/{name}`` delegates
    here (its answer is unchanged), and the import/apply door's
    ``replace: true`` removes the old pack through the same function before
    re-adding. Raises ``HTTPException(404)`` for an unknown name.

    v1.355.0 (G44): the body is :func:`iron_jarvis.mcp.pack_door.
    remove_pack` — the Directory's Disconnect and the chat's Undo of
    ``app_connect`` remove through it too, so every one of them drops the
    manifest, the live client and the load record (``close_tools_clients``
    and ``forget_load_record`` run there).
    """
    from ...mcp.pack_door import PackDoorError, remove_pack

    try:
        return remove_pack(d.platform, name, persist=d._persist_config)
    except PackDoorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)



def _mcp_vault_desc(name: str, key: str) -> str:
    """Vault description for a stored extension credential (kept in ``routes/agents.py``)."""
    return f"MCP pack {name}: {key}"


def reload_mcp_pack(d, name: str) -> dict[str, Any]:
    """Retry a configured extension through the one reload door (``mcp.tools.reload_pack``)."""
    from ...mcp.tools import reload_pack

    return reload_pack(
        d.platform, name, home=d.platform.config.home, offer_sign_in=True, persist=d._persist_config
    )


def _register_reload_mcp_route(app: FastAPI, d) -> None:
    """Register ``POST /mcp/servers/{name}/reload`` via ``mcp.tools.reload_pack`` (pinned in ``routes/agents.py``)."""

    @app.post("/mcp/servers/{name}/reload")
    def reload_mcp_server(name: str, detail: bool = False) -> dict[str, Any]:
        from ...mcp.tools import reload_pack

        try:
            r = reload_pack(
                d.platform, name, home=d.platform.config.home, offer_sign_in=True, persist=d._persist_config
            )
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


def _json_list(text: Any) -> list[Any]:
    """A stored JSON list; garbage reads as ``[]`` (v1.435.0: lifted out of
    ``register`` with the agent doors below, which read it too)."""
    try:
        value = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return list(value) if isinstance(value, list) else []


def team_account_problem(platform: Any, account: str, provider: str) -> str:
    """Why a team member cannot run on ``account`` (v1.394.0), or "".
    Read from Iron-Proxy's CACHED snapshot (never a call): the account
    must be one it lists, and of the vendor the agent's model runs on."""
    from ...harness import build_accounts as BA

    svc = getattr(platform, "iron_proxy", None)
    if BA.snapshot(svc) is None:
        return (
            "Iron-Proxy is off or has not listed its accounts yet — turn it on in "
            "Settings › Connections, or leave the account blank for the normal pick"
        )
    row = BA.find(svc, account)
    if row is None:
        return "Iron-Proxy does not list that account — pick one it lists, or leave it blank"
    served = _team._served_cli(provider, getattr(platform, "providers", None))
    if not served:
        return (
            f"'{row['name']}' is a {row['vendor_label']} account, and an account only "
            "applies to an agent that runs on Claude Code, Codex or Grok — pick its model first"
        )
    if served != row["provider"]:
        return (
            f"'{row['name']}' is a {row['vendor_label']} account, and this agent runs on "
            f"{_team.model_words(platform, provider, '')} — pick an account of that "
            "vendor, or leave it blank for the normal pick"
        )
    return ""


def team_on_demo(provider: Any, roles: Any) -> None:
    """v1.394.0 review: the demo model is never a team member — its
    answers are scripted, and the planner would hand it real work. 422 in
    words; nothing written."""
    if roles and str(provider or "").strip() == "mock":
        raise HTTPException(
            status_code=422,
            detail=(
                "The demo model (scripted) cannot be on the model team: its answers are "
                "scripted. Pick a real model for this agent first, or take its roles off."
            ),
        )


def employee_fields(
    platform: Any, body: Any, *, name: str, creating: bool, provider: str = ""
) -> dict[str, Any]:
    """Validate a hire/edit body's employee fields and return ONLY the
    provided ones as ``register()`` kwargs (v1.295.0).

    Plain-words 422s, never silent coercion: a value the registry or the
    runtime would quietly reshape ("yolo" → approve_for_me, an unknown
    base type → builder) is refused HERE with the reason, because the job
    card the user wrote and the one on file must say the same thing. On a
    PATCH ``None`` means "keep" and is simply not passed; on a create every
    field is present (its default when unstated) and all are passed.
    """

    def refuse(sentence: str) -> None:
        raise HTTPException(status_code=422, detail=sentence)

    builtins = ", ".join(t.value for t in AgentType if t is not AgentType.SUPERVISOR)
    out: dict[str, Any] = {}

    base_type = getattr(body, "base_type", None)
    if base_type is not None:
        base = str(base_type).strip()
        try:
            AgentType(base)
        except ValueError:
            refuse(
                f"base_type '{base_type}' is not a builtin agent type — "
                f"pick one of: {builtins}"
            )
        if base == AgentType.SUPERVISOR.value:
            refuse(
                "base_type 'supervisor' is refused: the builtin supervisor "
                "would run and silently discard this agent's custom system "
                f"prompt — pick one of: {builtins}"
            )
        out["base_type"] = base

    mode = getattr(body, "approval_mode", None)
    if mode is not None:
        posture = str(mode).strip()
        if posture == "yolo":
            refuse(
                "approval_mode 'yolo' is refused for an agent: a chat's "
                "auto-approve is consented to one turn at a time with you "
                "watching, and a background run of many tool calls is a "
                "different blast radius — use 'approve_for_me' or "
                "'always_ask', or leave it blank for the default"
            )
        if posture not in AGENT_APPROVAL_MODES:
            refuse(
                f"approval_mode '{mode}' is not one of: approve_for_me, "
                "always_ask (or blank for the default)"
            )
        out["approval_mode"] = posture

    # Bounds already enforced by the schema's own validator (the session
    # door's `_clean_max_steps`); None on a create = the configured default.
    # On a PATCH, None = keep, and `clear_max_steps` passes None EXPLICITLY
    # (the registry only keeps an OMITTED kwarg) to go back to the default.
    steps = getattr(body, "max_steps", None)
    if getattr(body, "clear_max_steps", False):
        if steps is not None:
            refuse(
                f"clear_max_steps and max_steps={steps} say opposite things "
                "— send one or the other"
            )
        out["max_steps"] = None
    elif creating or steps is not None:
        out["max_steps"] = steps

    for field, unit in (("allowance_tokens", "tokens"), ("allowance_usd", "dollars")):
        amount = getattr(body, field, None)
        if amount is None:
            continue
        if isinstance(amount, bool) or amount < 0:
            refuse(
                f"{field} must be 0 (unlimited) or a positive number of "
                f"{unit} for the month, not {amount!r}"
            )
        out[field] = amount

    manager = getattr(body, "reports_to", None)
    if manager is not None:
        target = str(manager).strip()
        if target in (name, f"custom:{name}"):
            refuse(
                "reports_to cannot be the agent itself — an agent is not its "
                "own manager; leave it blank to report to you"
            )
        if target.startswith("custom:"):
            bare = target[len("custom:"):]
            if not bare or platform.agents_registry.get(bare) is None:
                refuse(
                    f"reports_to '{target}' names a custom agent that does "
                    "not exist — create it first, or leave reports_to blank "
                    "to report to you"
                )
        elif target:
            try:
                AgentType(target)
            except ValueError:
                refuse(
                    f"reports_to '{target}' is neither a builtin agent "
                    f"({builtins}, supervisor) nor 'custom:<name>' of an "
                    "existing custom agent; leave it blank to report to you"
                )
        out["reports_to"] = target

    # THE MODEL TEAM (v1.394.0): the roles are a small fixed vocabulary
    # (agents/model_team.ROLES) — an unknown one is refused, never
    # dropped quietly; an empty list takes the agent off the team.
    roles = getattr(body, "roles", None)
    if roles is not None:
        bad = _team.unknown_roles(roles)
        if bad:
            refuse(
                f"roles must be some of: {', '.join(_team.ROLE_IDS)} — "
                f"'{bad[0]}' is not one"
            )
        out["roles"] = _team.clean_roles(roles)
    account = getattr(body, "account", None)
    if account is not None:
        acct = " ".join(str(account).split())
        if acct:
            problem = team_account_problem(platform, acct, provider)
            if problem:
                refuse(problem)
        out["account"] = acct

    for field in ("skills", "deny_tools"):
        items = getattr(body, field, None)
        if items is None:
            continue
        cleaned: list[str] = []
        for index, raw in enumerate(items, start=1):
            text = str(raw).strip()
            if not text:
                refuse(
                    f"{field} must be a list of names — entry {index} is "
                    "blank"
                )
            if text not in cleaned:
                cleaned.append(text)
        out[field] = cleaned
    return out


def create_custom_agent(platform: Any, body: AgentCreate) -> Any:
    """THE body of ``POST /agents`` (v1.435.0, chat-first plan Wave 3 group G):
    a hire through the SAME rules the Agents page uses (the name must be new,
    the employee fields validated by :func:`employee_fields`, never the demo
    model on the team). Returns the stored record. Raises ``HTTPException``
    with the route's own status and words. Blocking (SQLite)."""
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    # A hire is a CREATE (v1.295.0). The registry upserts by name, so a
    # second POST used to overwrite the whole job card (allowance, manager,
    # skills, pause) with whatever the new body carried — a re-create that
    # cost an employee its terms. Editing is the PATCH on its row.
    if platform.agents_registry.get(name) is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{name} already exists — edit it on its row (PATCH) "
                "instead of re-creating it"
            ),
        )
    fields = employee_fields(platform, body, name=name, creating=True, provider=body.provider)
    team_on_demo(body.provider, fields.get("roles") or [])
    rec = platform.agents_registry.register(
        name,
        body.system_prompt,
        body.tools,
        description=body.description,
        provider=body.provider,
        model=body.model,
        **fields,
    )
    return rec


def update_custom_agent(platform: Any, name: str, body: AgentPatch) -> Any:
    """THE body of ``PATCH /agents/{name}`` (v1.435.0, chat-first plan Wave 3
    group G): chat's ``agent_update`` changes an agent through it — PARTIAL,
    only the fields the body carries. Returns the stored record. Raises
    ``HTTPException`` with the route's own status and words. Blocking."""
    rec = platform.agents_registry.get(name)
    if rec is None:
        raise HTTPException(status_code=404, detail="unknown agent")
    # PARTIAL on purpose (v1.295.0): the identity columns (`register`'s
    # positional parameters, always written) travel body-or-record, and
    # the job-card kwargs are passed ONLY when the body carries them (the
    # registry keeps an omitted one). The old route re-passed
    # `rec.provider`/`rec.model`/`rec.base_type` unconditionally, so a
    # PATCH that changed the model was silently a no-op.
    fields = employee_fields(
        platform, body, name=rec.name, creating=False,
        provider=body.provider if body.provider is not None else rec.provider,
    )
    # THE MODEL TEAM (v1.394.0): an account belongs to ONE vendor's model.
    # Moving a member with an account to another vendor's model would
    # leave its runs pinned to an account that cannot serve them — said
    # here, never cleared behind the user's back.
    stored_account = str(getattr(rec, "account", "") or "")
    _mgr = getattr(platform, "providers", None)
    # v1.394.0 review: a model change WITHIN the account's vendor keeps an
    # account that still applies — nothing to refuse (the check refused
    # every model change while Iron-Proxy was off or not read yet).
    _same_vendor = bool(body.provider is not None and stored_account) and (
        _team._served_cli(body.provider, _mgr) != ""
        and _team._served_cli(body.provider, _mgr) == _team._served_cli(rec.provider, _mgr)
    )
    if body.provider is not None and stored_account and "account" not in fields and not _same_vendor:
        problem = team_account_problem(platform, stored_account, body.provider)
        if problem:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{rec.name} runs on an Iron-Proxy account of its own — {problem}. "
                    "Set its account to \"No account of its own\" in Settings › Model team "
                    "first, then pick the new model."
                ),
            )
    # The demo model is never on the team (its answers are scripted).
    team_on_demo(
        body.provider if body.provider is not None else rec.provider,
        fields["roles"] if "roles" in fields else _team.roles_of(rec),
    )
    updated = platform.agents_registry.register(
        name,
        body.system_prompt if body.system_prompt is not None else rec.system_prompt,
        [str(t) for t in body.tools] if body.tools is not None else _json_list(rec.tools_json),
        base_type=fields.pop("base_type", rec.base_type),
        description=body.description if body.description is not None else rec.description,
        provider=body.provider if body.provider is not None else rec.provider,
        model=body.model if body.model is not None else rec.model,
        **fields,
    )
    # Raising the allowance LIFTS an allowance auto-pause (reviewer
    # finding): the refusal says "raise it on the Agents page", so the
    # raise must be enough on its own. Only when THIS body changed a bound,
    # only for the AUTO reason (a user's day off is never lifted here),
    # and only if the month's ledger is no longer exhausted against the
    # new bound; the 80% warning dedupe is reset so the new bound warns
    # afresh.
    allowance_changed = (
        updated.allowance_tokens != rec.allowance_tokens
        or updated.allowance_usd != rec.allowance_usd
    )
    auto_paused = str(getattr(updated, "paused_reason", "") or "").startswith(
        AUTO_PAUSE_PREFIX
    )
    if allowance_changed and auto_paused:
        state = allowance_state(
            updated, month_spend(platform.engine, f"custom:{updated.name}")
        )
        if state.get("status") != "exhausted":
            resumed = platform.agents_registry.resume(name)
            cleared = platform.agents_registry.set_warned_month(name, "")
            updated = cleared or resumed or updated
    return updated


def pause_custom_agent(platform: Any, name: str, reason: str = "") -> Any:
    """THE body of ``POST /agents/{name}/pause`` (v1.435.0, Wave 3 group G):
    a day off — every spawn answers with ``reason`` until resumed (blank gets
    :data:`PAUSE_DEFAULT_REASON`). Returns the record; 404 for an unknown
    agent. Blocking."""
    reason = (reason or "").strip() or PAUSE_DEFAULT_REASON
    rec = platform.agents_registry.set_paused(name, reason)
    if rec is None:
        raise HTTPException(status_code=404, detail="unknown agent")
    return rec


def resume_custom_agent(platform: Any, name: str) -> Any:
    """THE body of ``POST /agents/{name}/resume`` (v1.435.0, Wave 3 group G).
    Returns the record; 404 for an unknown agent. Blocking."""
    rec = platform.agents_registry.resume(name)
    if rec is None:
        raise HTTPException(status_code=404, detail="unknown agent")
    return rec


def delete_custom_agent(platform: Any, name: str) -> None:
    """THE body of ``DELETE /agents/{name}`` (v1.435.0, Wave 3 group G): the
    row goes and the agent's folder MOVES to the trash (``DynamicAgentRegistry.
    remove``). 404 for an unknown agent. Blocking."""
    if not platform.agents_registry.remove(name):
        raise HTTPException(status_code=404, detail="unknown agent")


async def _first_spawn(d, turn: str) -> dict[str, Any] | None:
    """The run *turn* already handed off to, as the spawn door answers
    it, or None (v1.529.0, ``agents.hand_off_guard``)."""
    if not turn:
        return None
    first = await asyncio.to_thread(hand_off_guard.find_handed, d.platform.engine, turn)
    row = await asyncio.to_thread(d.orchestrator.get_session, first) if first else None
    return None if row is None else _session_view(row, d)


def _spawn_options(body: Any) -> "dict[str, Any] | None":
    """The spawned run's options: Local only (v1.332.0) and the user's own
    words for its understanding step (intent-first release 5). None when
    neither (exactly as before)."""
    from ...capability_search.task_step import door_words

    out: dict[str, Any] = {"local_only": True} if getattr(body, "local_only", False) else {}
    out.update(door_words(body))
    return out or None


async def spawn_door(d, name: str, body: SpawnBody, *, before_start: Any = None) -> dict[str, Any]:
    """The whole ``POST /agents/{name}/spawn`` door (lifted out of the route in
    fourth plan G28, DT1, behaviour unchanged): the hand-off guard, the run
    made, stamped and started, answered as the route answers it. Raises what
    the route raised (``HTTPException``; ``LocalOnlyRefused`` from
    ``create_session``, which the app turns into its 409). The route and
    ``daemon/chat_hand_off`` both call it, so both go through ONE guard.
    ``before_start`` (async, given the new run's id) runs after the run is
    made and stamped and before it starts (the chat's hand-off line is
    written there). A run the turn already started is answered as it is."""
    from ...agents.types import get_agent_definition
    from ...core.models import AgentType

    # v1.529.0: a hand-off that already started its run is answered with
    # that run before anything else is checked (an allowance the first
    # run spent must not turn the second window's answer into a refusal).
    first = await _first_spawn(d, body.handed_from_turn)
    if first is not None:
        return first
    definition = d.platform.agents_registry.definition(name)
    rec = d.platform.agents_registry.get(name)
    # WHO RAN (v1.193.0). THIS IS THE MOST COMMON WAY A USER RUNS THEIR OWN
    # AGENT (the Agents page's Run button) and it published no
    # ``delegation.started``, so the ledger had nothing to read back and the
    # run was credited to ``definition.type`` — i.e. a user running their own
    # tax-reader left ``custom:tax-reader`` reading "(no runs yet)" forever
    # while ``builder`` absorbed the history. The name is taken from the
    # RECORD (``rec.name``, the registry key's own casing), never from the
    # URL segment, which ``definition()``/``get()`` may have matched
    # differently.
    agent_name = ""
    if definition is not None and rec is not None:
        agent_name = f"custom:{rec.name}"
    if definition is None:
        try:
            definition = get_agent_definition(AgentType(name))
            agent_name = definition.type.value  # a builtin IS its roster name
        except ValueError:
            raise HTTPException(status_code=404, detail="unknown agent")
    elif definition.type is AgentType.SUPERVISOR:
        # Honest refusal, not silent substitution (v1.166.0): run_session
        # reroutes SUPERVISOR-typed sessions to the builtin run_supervised,
        # which cannot honor this record's custom system prompt — spawning
        # would silently discard a user-authored prompt. Unreachable via
        # POST /agents today (base_type is hardcoded "builder"), but a
        # directly registered record must not slip through the seam.
        raise HTTPException(
            status_code=409,
            detail=(
                f"dynamic agent '{name}' is based on 'supervisor': the "
                "builtin supervisor would run and silently discard the "
                "record's custom system prompt. Re-create it with a "
                "non-supervisor base type, or POST /sessions with "
                "agent_type 'supervisor' to use the builtin."
            ),
        )
    # A day off or a spent allowance refuses the run HERE, before a session
    # row exists (v1.295.0): `refusal_for` reads the month's ledger, so it
    # leaves the loop like every other DB read on this route.
    if rec is not None:
        reason = await asyncio.to_thread(refusal_for, rec, d.platform.engine)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
        # v1.424.0 (D6): the agent's OWN account (a team member's, or —
        # new — any custom agent's) must be one the user's account groups
        # allow, refused in words before a session row exists.
        reason = await asyncio.to_thread(_team.account_refusal, d.platform, rec)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
    # Parity with POST /sessions (v1.166.0): an explicit body.provider/model
    # wins; the dynamic record's pinned pair is the fallback.
    provider = body.provider or (rec.provider if (rec and rec.provider) else None)
    model = body.model or (rec.model if (rec and rec.model) else None)
    # The folder rides the spawn too (v1.189.0) — same contract, same
    # honest 400, same single predicate as POST /sessions.
    workspace_root = (body.workspace_root or "").strip() or None
    if workspace_root:
        from ...core.fs_policy import usable_workspace_root

        # v1.228.0: writability is PROBED now — off the loop, as /sessions.
        if not await asyncio.to_thread(usable_workspace_root, workspace_root):
            raise HTTPException(
                status_code=400,
                detail=(
                    "workspace_root must be an existing, absolute, "
                    "non-protected folder this app may write in "
                    "(missing, protected, not a directory, or not "
                    f"writable): {workspace_root} — pick a folder you can "
                    "save files in"
                ),
            )
    # ONE RUN PER HAND-OFF (v1.529.0): a chat turn that hands off to one
    # of YOUR agents, posted by two windows on one chat, starts one run;
    # the second window gets that run back (same id, its status). The
    # same order as POST /sessions: held -> lookup -> create -> stamp ->
    # let go -> start. No name: exactly as before.
    turn = body.handed_from_turn
    async with hand_off_guard.held(d.platform.engine, turn):
        first = await _first_spawn(d, turn)
        if first is not None:
            return first
        session = await d.orchestrator.create_session(
            body.task,
            definition.type,
            provider=provider,
            model=model,
            project_id=body.project_id or None,
            allow_tools=body.allow_tools or None,
            workspace_root=workspace_root,
            origin=body.origin,
            agent_name=agent_name,
            # The chat posture rides a custom-agent escalation too (v1.232.0);
            # when the spawn states none, the job card's posture applies
            # (v1.295.0), and so does its per-run step budget.
            approval_mode=body.approval_mode
            or (str(getattr(rec, "approval_mode", "") or "") if rec is not None else ""),
            max_steps=getattr(rec, "max_steps", None) if rec is not None else None,
            # LOCAL ONLY RIDES THE ESCALATION (v1.332.0): stored on the row; a
            # provider off this network is refused inside create_session (409).
            options=_spawn_options(body),
            # v1.344.0: what the chat already ran this turn rides the
            # custom-agent escalation too (SpawnBody.prior_tool_results).
            prior_tool_results=getattr(body, "prior_tool_results", None),
            # v1.345.0: the chat the custom-agent escalation was asked in —
            # the daemon appends the run's final line to it.
            chat_thread_id=getattr(body, "chat_thread_id", ""),
        )
        if turn:
            await asyncio.to_thread(
                hand_off_guard.stamp, d.platform.engine, session.id, turn
            )
            session.handed_from_turn = turn
    if before_start is not None:
        await before_start(session.id)
    # Run through the orchestrator (with the dynamic definition override) so
    # a crashed run is finalized FAILED instead of stranded ACTIVE, and
    # post-run learning + git review fire for spawned agents too — the old
    # hand-rolled inline runner here had none of that (v1.166.0).
    def _run():
        # v1.424.0 (D6): a custom agent that runs on its own model or names
        # an account of its own runs INSIDE `member_scope` — its account
        # pinned for every lease (the Agents page's Run button used to
        # lease Iron-Proxy's first free account), a member's model held —
        # entered in the run's own task (`run_as_member`), so a run the
        # governor parks keeps it. Anyone else: exactly as before.
        if rec is not None and (_team.runs_elsewhere(rec) or _team.has_own_account(rec)):
            return _team.run_as_member(
                d.platform, rec,
                lambda: d.orchestrator.run_session(session.id, definition=definition),
            )
        return d.orchestrator.run_session(session.id, definition=definition)

    if body.wait:
        session = await _run()
    else:
        # Non-blocking spawn: the UI jumps straight to the live session view
        # (parity with POST /sessions wait:false). A parked spawn returns
        # None (v1.167.0) — re-read the row so the response says QUEUED,
        # not a stale "active" for work that never started.
        parked = d._spawn_bg(session.id, _run())
        if parked is None:
            session = d.orchestrator.get_session(session.id) or session
    return _session_view(session, d)



def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    _agents_panel.register_tools_and_skills(app, d)

    # --- portrait storage (v1.171.0): <home>/avatars/<slug>.png -------------

    def _avatar_path(name: str) -> Path:
        return _agents_files.avatar_path(d, name)

    def _effective_tools(name: str) -> list[str] | None:
        """What this agent ACTUALLY holds, inheritance resolved (v1.178.0).

        Never raises: a display field must not be able to break the agents list.

        NONE MEANS UNKNOWN, `[]` MEANS GENUINELY NONE (v1.185.0). It used to
        return `[]` from both the failure branch and the real-empty case, so the
        card could not tell "the registry would not answer" from "this agent
        holds nothing" — and it renders those two as opposite sentences: the
        first is "this daemon does not report it, fall back to the stored list",
        the second is a claim about the agent. Collapsing them meant a registry
        hiccup displayed as a confident, wrong roster — the same shape as the
        v1.178.0 bug this field was ADDED to fix, one level up.

        The clients already speak this dialect: `effectiveOrNull` in SetupCard
        maps a non-array to `null` and its `ToolOrigin` carries "unreported",
        because the field is absent on a pre-v1.178.0 daemon. An unknown is
        indistinguishable from that older daemon, which is exactly right.
        """
        try:
            definition = d.platform.agents_registry.definition(name)
        except Exception:  # noqa: BLE001 — a display field never breaks the list
            return None
        return list(definition.tools) if definition is not None else None

    def _avatar_url(name: str) -> str | None:
        """The serve URL — ONLY when a stored portrait actually exists.
        None otherwise, so no client ever renders a broken 404 image."""
        try:
            if name and _avatar_path(name).is_file():
                return f"/agents/{quote(name, safe='')}/avatar"
        except OSError:
            pass
        return None

    # --- face overrides (v1.180.0): <home>/faces/<slug>.json ----------------
    # THE SAME SLUG as the portrait above, by construction — an agent's
    # portrait and its face key can never disagree because there is exactly one
    # `_avatar_slug` and both paths are built from it here.

    def _face_slug(name: str) -> str:
        return _agents_files.face_slug(name)

    def _face_override(name: str) -> dict[str, str] | None:
        """This agent's stored override, or None when it derives from its name.

        None (not ``{}``) so the wire field reads exactly like ``avatar``: a
        null means "no override — derive", which is what every surface did
        before this feature existed. Never raises: a display field must not be
        able to break the agents list or the roster.
        """
        try:
            if not name:
                return None
            return faces.read_face(d.platform.config.home, _face_slug(name)) or None
        except Exception:  # noqa: BLE001 — a display field never breaks the list
            return None

    def _image_key() -> str | None:
        """Same key resolution as the creative routes: vault first, env second."""
        try:
            key = d.platform.secrets.get("pixio")
        except Exception:  # noqa: BLE001 — vault miss = not configured
            key = None
        return key or os.environ.get("PIXIO_API_KEY") or None

    def _dynamic_row(r) -> dict[str, Any]:
        """ONE row shape for a custom agent — ``GET /agents`` and the
        pause/resume doors all answer with it (v1.295.0), so the Agents page
        never has to re-fetch the list to learn what it just changed.

        Every pre-v1.295.0 key is kept verbatim; the employee fields are
        additive. ``allowance`` is one ledger read per agent, guarded: a
        broken ledger costs that field (null), never the list.
        """
        paused_reason = str(getattr(r, "paused_reason", "") or "")
        paused_at = getattr(r, "paused_at", None)
        paused = None
        if paused_reason:
            paused = {
                "reason": paused_reason,
                "at": paused_at.isoformat() if paused_at is not None else None,
            }
        try:
            allowance = allowance_state(
                r, month_spend(d.platform.engine, f"custom:{r.name}")
            )
        except Exception:  # noqa: BLE001 — the allowance is a bonus, the row is the job
            allowance = None
        return {
            "name": r.name,
            "description": r.description,
            "provider": r.provider,
            "model": r.model,
            # Editable fields so the Agents page can PATCH them without a
            # separate detail fetch.
            "system_prompt": r.system_prompt,
            # `tools` stays the STORED list — the Agents page PATCHes
            # this field back, so echoing an inherited roster here would
            # freeze the inheritance into an explicit allowlist on the
            # first save the user makes for an unrelated reason.
            "tools": _json_list(r.tools_json),
            # ...and `effective_tools` is what the agent ACTUALLY holds
            # (v1.178.0): an empty stored list inherits the base type's
            # roster, so a card rendering only `tools` would tell the
            # user "no tools" about an agent that works. Read-only,
            # additive, and never PATCHed back.
            "effective_tools": _effective_tools(r.name),
            # v1.171.0 additive: the portrait URL when one is stored
            # (None otherwise) — the Setup card's avatar row reads it.
            "avatar": _avatar_url(r.name),
            # v1.180.0 additive, exactly the same contract: the chosen
            # face when one is stored, null when the face derives from
            # the name. A client older than this field, or a daemon
            # older than it, both land on the derived face.
            "face": _face_override(r.name),
            # --- the job card (v1.295.0) ---------------------------------
            "base_type": str(getattr(r, "base_type", "") or "builder"),
            "approval_mode": str(getattr(r, "approval_mode", "") or ""),
            "max_steps": getattr(r, "max_steps", None),
            "reports_to": str(getattr(r, "reports_to", "") or ""),
            "skills": _json_list(getattr(r, "skills_json", "[]")),
            "deny_tools": _json_list(getattr(r, "deny_tools_json", "[]")),
            # The day off: {reason, at} while paused, null otherwise.
            "paused": paused,
            # The monthly allowance against this month's ledger, or null.
            "allowance": allowance,
            # --- the model team (v1.394.0) ------------------------------
            # One or more roles make it a team member; `account` is the
            # Iron-Proxy account its runs use ("" = the provider's normal
            # pick). Additive: an older page simply does not read them.
            "roles": _team.roles_of(r),
            "account": str(getattr(r, "account", "") or ""),
        }

    @app.get("/agents")
    def list_agents() -> dict[str, Any]:
        from ...agents.types import _DEFINITIONS

        return {
            "builtin": [t.value for t in _DEFINITIONS],
            "dynamic": [_dynamic_row(r) for r in d.platform.agents_registry.list()],
        }

    @app.post("/agents")
    def create_agent(body: AgentCreate) -> dict[str, Any]:
        rec = create_custom_agent(d.platform, body)
        return {
            "name": rec.name,
            "provider": rec.provider,
            "model": rec.model,
            "base_type": rec.base_type,
        }

    @app.get("/agents/roster")
    def agents_roster() -> dict[str, Any]:
        """The capability roster (v1.139.0): every agent that could take work
        — builtin specialists, dynamic ("custom:<slug>") and remote
        ("remote:<name>") agents — with delegability, live health, and honest
        measured stats (sample counts always included; None when unmeasured).
        Read-only composition over existing data; the dashboard renders each
        entry's ``line`` verbatim."""
        try:
            from ...agents.roster import build_roster

            entries = build_roster(d.platform)
        except Exception:  # noqa: BLE001 — an empty roster beats a 500
            entries = []
        # v1.171.0: join the roster against agent-thread activity in ONE query
        # pass (a single AgentThreads.list(), processed in memory — never N+1).
        # A failed join costs the new fields only, never the roster itself.
        activity: dict[str, tuple[str, str]] = {}
        try:
            from ...agents.threads import AgentThreads

            activity = _thread_activity(AgentThreads(d.platform.engine).list())
        except Exception:  # noqa: BLE001 — activity is a bonus, roster is the job
            activity = {}
        # Roster kind → thread-participant source (the one bridge, both ways).
        source_by_kind = {"builtin": "builtin", "dynamic": "dynamic", "remote": "remote"}
        roster = []
        for e in entries:
            try:
                bare = e.name.partition(":")[2] if ":" in e.name else e.name
                last = activity.get(f"{source_by_kind.get(e.kind, 'builtin')}:{bare}")
                roster.append(
                    {
                        "name": e.name,
                        "kind": e.kind,
                        "description": e.description,
                        "delegable": e.delegable,
                        "healthy": e.healthy,
                        "stats": e.stats,
                        "line": e.line(),
                        # v1.193.0 additive: liveness as its own field, so the
                        # rail reads a value instead of string-parsing `line`.
                        # "busy" | "queued" | "idle" | "unknown" — and "unknown"
                        # is honest: delegated children never enter the
                        # orchestrator registries, so a quiet agent is not a
                        # promise that it is free (see roster.py LIVENESS).
                        # getattr, not e.activity: the loop below turns ANY
                        # attribute error into `continue`, so an entry missing
                        # one field would drop that entry from the rail
                        # entirely — and an older or duck-typed entry missing
                        # this one would empty the WHOLE roster. "unknown" is
                        # already the honest value for "we cannot tell".
                        "activity": getattr(e, "activity", "unknown"),
                        # v1.171.0 additive (frozen contract): real activity or
                        # honest nulls — never an invented "just now".
                        "last_active": last[0] if last else None,
                        "last_message": last[1] if last else None,
                        "avatar": _avatar_url(bare),
                        # v1.180.0 additive: the chosen face, or null to derive.
                        # Keyed on the BARE name like the portrait, so a roster
                        # entry ("custom:remy") and a thread seat ("dynamic:remy")
                        # resolve to the same stored face.
                        "face": _face_override(bare),
                        # v1.295.0 additive: the day off and the allowance.
                        # getattr with defaults, same reason as `activity`
                        # above — an older or duck-typed entry missing one of
                        # these must not drop from the rail.
                        "paused": bool(getattr(e, "paused", False)),
                        "pause_reason": str(getattr(e, "pause_reason", "") or ""),
                        "allowance": getattr(e, "allowance", None),
                        "reports_to": str(getattr(e, "reports_to", "") or ""),
                        # v1.296.0 additive: the assignment-driven health
                        # dict (last run, last outcome, queued/running/
                        # blocked counts) — None when the entry has none.
                        "health": getattr(e, "health", None),
                    }
                )
            except Exception:  # noqa: BLE001 — one bad entry must not drop the rest
                continue
        return {"roster": roster}

    # --- @mention in chat (v1.150.0) --------------------------------------

    def _roster_to_participant(entry) -> dict[str, str]:
        """A roster entry as a THREAD participant.

        The two vocabularies differ by design and have to be bridged in exactly
        one place: the roster names things ``builder`` / ``custom:<slug>`` /
        ``remote:<name>`` (what a delegating model reads), while a thread stores
        ``{source, name}`` with source ``builtin|dynamic|remote``.
        """
        kind = str(getattr(entry, "kind", "") or "")
        name = str(getattr(entry, "name", "") or "")
        source = {"builtin": "builtin", "dynamic": "dynamic", "remote": "remote"}.get(
            kind, "builtin"
        )
        bare = name.split(":", 1)[1] if ":" in name else name
        return {"source": source, "name": bare, "role": "participant"}

    @app.get("/agents/mentionable")
    def agents_mentionable() -> dict[str, Any]:
        """Everyone reachable with ``@`` from chat — the picker's catalog.

        Built from the SAME roster the delegation prompt reads, so what you can
        mention and what a model can hand work to never drift apart. Offline
        remotes are INCLUDED and flagged rather than hidden: "my agent isn't in
        the list" is a worse failure than "my agent is listed as offline".
        """
        from ...agents.roster import build_roster

        try:
            entries = build_roster(d.platform)
        except Exception:  # noqa: BLE001 — an empty picker beats a 500
            entries = []
        out = []
        for e in entries:
            try:
                p = _roster_to_participant(e)
                out.append(
                    {
                        "mention": p["name"],       # what the user types after @
                        "name": e.name,             # the roster's own id
                        "kind": e.kind,
                        "source": p["source"],
                        "description": e.description,
                        "healthy": bool(e.healthy),
                        "delegable": bool(e.delegable),
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        return {"agents": out}


    _agents_panel.register_panel(app, d, roster_to_participant=_roster_to_participant)

    def _register_run_remote(_app, _d, _remote_reg) -> None:
        @app.post("/agents/remote/{name}/run")
        async def run_remote_agent(name: str, body: RemoteAgentRun) -> dict[str, Any]:
            reg = _remote_reg()
            rec = await asyncio.to_thread(reg.get, name)
            if rec is None:
                raise HTTPException(status_code=404, detail="no such remote agent")
            if not rec.enabled:
                raise HTTPException(status_code=400, detail="remote agent is disabled")
            res = await reg.run(rec, body.task or "", d.platform.secrets.get)
            if not res.get("ok"):
                # 424 Failed Dependency — the remote agent itself failed to answer.
                raise HTTPException(status_code=424, detail=res.get("detail") or "remote call failed")
            return {"result": res.get("result") or "", "agent": name, "kind": rec.kind}

    _agents_remote.register(app, d, register_run=_register_run_remote)
    _agents_files.register(app, d)

    # keeps its priority), BEFORE the {name} edit/delete catch-alls below. ---

    @app.post("/agents/{name}/pause")
    def pause_agent(name: str, body: PauseBody) -> dict[str, Any]:
        """Give a custom agent a day off: every spawn answers 409 with the
        reason until ``/resume``. Answers with the same row ``GET /agents``
        shows, so the page can render the change without a second fetch."""
        return _dynamic_row(pause_custom_agent(d.platform, name, body.reason))

    @app.post("/agents/{name}/resume")
    def resume_agent(name: str) -> dict[str, Any]:
        return _dynamic_row(resume_custom_agent(d.platform, name))

    # --- Dynamic-agent edit / delete (catch-all {name} — keep AFTER remote) ---

    @app.patch("/agents/{name}")
    def patch_agent(name: str, body: AgentPatch) -> dict[str, Any]:
        return _dynamic_row(update_custom_agent(d.platform, name, body))

    @app.delete("/agents/{name}")
    def delete_agent(name: str) -> dict[str, Any]:
        # v1.504.0 (north-star plan 4.8): recorded with its Undo, the way
        # chat's agent_delete is: the snapshot before, and the trash folder
        # the agent's own folder moved to, so the Undo brings both back.
        from ...settings import page_records as _pr
        from ...settings.records_projects import _trash_folders

        prior = _pr.snapshot(d.platform, "agent", name)
        had = _trash_folders(d.platform, name)
        delete_custom_agent(d.platform, name)
        out: dict[str, Any] = {"removed": name}
        if prior is not None:
            moved = sorted(_trash_folders(d.platform, name) - had)
            out["action_id"] = _pr.journal_removal(
                d.platform, tool="agent_delete", record="agent", name=name, prior=prior,
                summary=f"Removed the agent '{name}'.",
                extra={"after": None, "trash": moved[0] if len(moved) == 1 else ""},
            )
        return out

    # --- Agent threads: the rooms behind chat @-mentions, the phone and remote
    # inbound. The round table's own doors (list, create, participants,
    # delete, say, remember) left with the round table: it went from the
    # dashboard in v1.308.0 and its routes in v1.439.0 (Wave 6, decision D6;
    # docs/ROUTES-WITHOUT-A-SCREEN.md). ONE room is still read here (the chat
    # page mirrors a room's inbound lines; the mission screen shows a room's
    # transcript), and the rooms themselves live on in agents/threads.py.

    def _threads():
        from ...agents.threads import AgentThreads

        return AgentThreads(d.platform.engine)

    def _thread_view(rec) -> dict[str, Any]:
        # ONE shape, shared with the project world's room route (v1.304.0:
        # + ``project_id``, "" for a general room).
        from ...agents.threads import thread_view

        return thread_view(rec)

    @app.get("/agents/worlds")
    async def agent_worlds() -> dict[str, Any]:
        """The Agents page's landing (v1.304.0): one WORLD per active project
        — ``{project: {id, name, status, brief, root, created_at}, team:
        [{name, kind, label, avatar, face}], thread_id (its round table, or
        null), counts: {waiting, running, queued, done_7d}, last_activity}``
        — newest activity first, plus ``general: {thread_count}`` (the rooms
        bound to no project). A few grouped queries off the loop; the asks
        are read from the approvals registry ON the loop (in-memory)."""
        from ...projects import world as _world
        from .projects import _review_ids, _world_asks

        reviews = _review_ids(d)
        data = await asyncio.to_thread(_world.gather_worlds, d.platform, reviews)
        out = []
        for w in data["worlds"]:
            snap = w.pop("snap")
            asks = _world_asks(d, [s["id"] for s in snap["active"]])
            last = w.pop("last_activity", None)
            out.append(
                {
                    **w,
                    "counts": _world.counts_for(snap, asks),
                    "last_activity": _world._iso(last),
                }
            )
        return {"worlds": out, "general": data["general"]}

    @app.get("/agents/threads/{thread_id}")
    def get_agent_thread(thread_id: str) -> dict[str, Any]:
        from ...core.db import CONVERSATION_WRITE_LOCK
        from ..chat_append import older_count

        # 48-b (additive, LAST): ``older`` is how many of the room's messages
        # left its live 400 and are kept (GET .../older reads them). Read with
        # the room under the conversation write lock, as a chat's is, so the
        # two describe the same save: the page takes ``older`` as where
        # ``messages[0]`` sits. A sync route: the wait runs off the loop.
        with CONVERSATION_WRITE_LOCK:
            rec = _threads().get(thread_id)
            older = older_count(d.platform.engine, rec.id) if rec is not None else 0
        if rec is None:
            raise HTTPException(status_code=404, detail="no such thread")
        return {**_thread_view(rec), "older": older}

    @app.get("/agents/threads/{thread_id}/older")
    def get_agent_thread_older(
        thread_id: str, offset: int = 0, limit: int = 200, before: int | None = None,
    ) -> dict[str, Any]:
        """A room's OLDER messages, oldest first (48-b): the ones that left
        its live 400 (``messages``) and were kept instead of deleted. The
        same answer as ``GET /chat/threads/{id}/older``: ``total``,
        ``first_seq`` (0 = the room's first message), ``before`` for the
        ``limit`` just before a position, and ``start_kept`` — whether
        position 0 is the room's VERY first message (a room made before this
        PC started keeping them may have lost its first ones then)."""
        import json as _json

        from ...agents.threads import _MAX_MESSAGES as _ROOM_LIVE_MAX
        from ..chat_append import older_count, older_window, read_older, start_kept_of

        rec = _threads().get(thread_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such thread")
        engine = d.platform.engine
        total = older_count(engine, thread_id)
        start, count = older_window(offset=offset, limit=limit, before=before, total=total)
        live = 0
        if total <= 0:  # only then does the live count decide (see start_kept)
            try:
                live = len(_json.loads(rec.messages_json or "[]"))
            except (TypeError, ValueError):  # unreadable: counted as full
                live = _ROOM_LIVE_MAX
        return {
            "id": thread_id,
            "total": total,
            "offset": max(0, int(offset or 0)),
            "first_seq": start,
            "start_kept": start_kept_of(engine, rec, total, live, room=True, cap=_ROOM_LIVE_MAX),
            "messages": read_older(engine, thread_id, offset=start, limit=count) if count > 0 else [],
        }


    _agents_mcp.register(app, d, register_reload=_register_reload_mcp_route)

    @app.post("/agents/{name}/spawn")
    async def spawn_agent_ep(name: str, body: SpawnBody) -> dict[str, Any]:
        # The whole door, guard included (fourth plan G28: lifted so the
        # daemon's own hand-off goes through the same one).
        return await spawn_door(d, name, body)
