"""Security bridge for sealed micro-app reads and host-approved proposals.

Enforces every trust boundary:
* HMAC-SHA256 ephemeral ``scope_token`` verification bound to
  ``(microapp_id, thread_id, project_id, workspace, local_only, exp)``.
* Read-only allowlist (``kits.screens.DEFAULT_SCREEN_ASK_TOOLS``) for
  ``jarvis.read``; zero silent writes.
* Refusal of ``live:`` Office paths (``kits.screens._has_live_office_arg``).
* Real Client Wall isolation (``workmap.clients.wall``) on BOTH context scope
  AND explicit filesystem path arguments — a micro-app in Client A's workspace
  can NEVER read or mutate Client B's files or memory.
* Real Local-only enforcement (``providers.egress.local_only_scope`` +
  ``reaches_outside``).
* Low-trust overrides + ``redact_mask`` on all outputs, errors, and data.
* Instance-scoped ``ProposalStore`` (ZERO module-level Platform/Engine/Store
  globals) with bounded 10-minute TTL and atomic single-use approval execution
  through ``platform.registry.invoke`` (with real Undo journal).
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..core import pathcase
from ..core.fs_policy import is_protected_path
from ..core.models import PermissionMode
from ..core.trust import deny_names, low_trust_overrides
from ..detections.redact import mask as redact_mask
from ..kits.screens import (
    DEFAULT_SCREEN_ASK_TOOLS,
    _has_live_office_arg,
    _mask_screen_data,
)
from ..providers import egress
from ..tools.base import ToolContext, spend_checks_for
from ..tools.permissions import DENY_FLOOR_TOOLS
from ..workmap.clients import TurnWall, wall
from .models import MicroAppRecord
from .store import MicroAppError, ScopeTokenClaims, get_microapp, verify_scope_token

#: Default proposal lifetime (10 minutes).
DEFAULT_PROPOSAL_TTL_S = 600.0
#: Maximum concurrent proposals held per ProposalStore instance.
MAX_PROPOSALS = 256
#: Maximum summary text length stored on a proposal.
MAX_SUMMARY_CHARS = 500


@dataclass
class MicroAppProposal:
    """A pending host-side approval request proposed by a sealed micro-app."""

    id: str
    microapp_id: str
    thread_id: str
    project_id: str | None
    workspace: str
    local_only: bool
    tool: str
    args: dict[str, Any]
    summary: str
    created_at: float
    expires_at: float
    status: str = "pending"  # pending | executing | approved | declined | expired
    decided_at: float | None = None
    result: dict[str, Any] | None = None


class ProposalStore:
    """Per-app/platform bounded store of pending micro-app write proposals.

    NEVER instantiated as a module-level global; the daemon attaches one
    instance to ``app.state`` so tests and multi-instance runs stay isolated.
    """

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_PROPOSAL_TTL_S,
        max_entries: int = MAX_PROPOSALS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._ttl_s = max(1.0, float(ttl_s))
        self._max_entries = max(1, int(max_entries))
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._lock = threading.RLock()
        self._items: dict[str, MicroAppProposal] = {}

    def _now(self, now: float | None = None) -> float:
        return float(self._clock() if now is None else now)

    def prune(self, *, now: float | None = None) -> int:
        """Expire and evict proposals past TTL or over capacity."""
        ts = self._now(now)
        removed = 0
        with self._lock:
            expired_ids = [
                pid
                for pid, prop in self._items.items()
                if ts > prop.expires_at and prop.status != "executing"
            ]
            for pid in expired_ids:
                self._items.pop(pid, None)
                removed += 1
            while len(self._items) > self._max_entries:
                oldest = next(iter(self._items))
                self._items.pop(oldest, None)
                removed += 1
        return removed

    def create(
        self,
        *,
        microapp_id: str,
        thread_id: str,
        project_id: str | None,
        workspace: str,
        local_only: bool,
        tool: str,
        args: dict[str, Any],
        summary: str,
        now: float | None = None,
    ) -> MicroAppProposal:
        ts = self._now(now)
        pid = f"prop_{uuid.uuid4().hex[:12]}"
        prop = MicroAppProposal(
            id=pid,
            microapp_id=microapp_id,
            thread_id=thread_id,
            project_id=project_id,
            workspace=workspace,
            local_only=bool(local_only),
            tool=tool,
            args=dict(args),
            summary=" ".join(str(summary or "").split()).strip()[:MAX_SUMMARY_CHARS],
            created_at=ts,
            expires_at=ts + self._ttl_s,
            status="pending",
        )
        with self._lock:
            self.prune(now=ts)
            if len(self._items) >= self._max_entries:
                oldest = next(iter(self._items))
                self._items.pop(oldest, None)
            self._items[pid] = prop
        return prop

    def get(self, proposal_id: str, *, now: float | None = None) -> MicroAppProposal | None:
        ts = self._now(now)
        with self._lock:
            prop = self._items.get(str(proposal_id or ""))
            if prop is None:
                return None
            if prop.status == "pending" and ts > prop.expires_at:
                prop.status = "expired"
                return None
            return prop

    def claim_pending(
        self,
        microapp_id: str,
        proposal_id: str,
        *,
        now: float | None = None,
    ) -> tuple[MicroAppProposal | None, str]:
        """Atomically claim a pending proposal so it can only be decided once."""
        ts = self._now(now)
        with self._lock:
            prop = self._items.get(str(proposal_id or ""))
            if prop is None or prop.microapp_id != microapp_id:
                return None, "Proposal was not found for this view."
            if prop.status == "pending" and ts > prop.expires_at:
                prop.status = "expired"
                return None, "This approval request has expired."
            if prop.status != "pending":
                return None, f"This approval request was already {prop.status}."
            prop.status = "executing"
            return prop, ""

    def finalize(
        self,
        proposal_id: str,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> None:
        ts = self._now(now)
        with self._lock:
            prop = self._items.get(str(proposal_id or ""))
            if prop is not None:
                prop.status = status
                prop.decided_at = ts
                prop.result = result

    def list_for_microapp(
        self,
        microapp_id: str,
        *,
        now: float | None = None,
    ) -> list[MicroAppProposal]:
        ts = self._now(now)
        with self._lock:
            self.prune(now=ts)
            return [
                prop
                for prop in self._items.values()
                if prop.microapp_id == microapp_id
            ]


def _resolve_bound_wall(engine: Any, workspace: str) -> tuple[TurnWall, Any]:
    """Build the real Client Wall for *workspace* (BLOCKING: call off-loop).

    * When *workspace* belongs to a client/waiting/provisional owner, bind the
      wall strictly to that owner with ``named=frozenset()`` so the micro-app
      may read its own client's work and NEVER another client's.
    * When *workspace* is empty, unowned, or unreadable, fall back to
      ``wall.outside_and_map(engine)`` so NO client's work is accessible.
    """
    ws = str(workspace or "").strip()
    if not ws:
        return wall.outside_and_map(engine)
    turn, cmap = wall.turn_and_map(engine, ws, "")
    if not turn.ok:
        return TurnWall(ok=False, folder_key=turn.folder_key, outside=True), cmap
    if turn.owner is None:
        out_turn, out_map = wall.outside_and_map(engine)
        return out_turn, out_map
    return turn, cmap


def _check_args_client_wall(
    tool_name: str,
    args: dict[str, Any],
    workspace: str,
    bound_turn: TurnWall,
    cmap: Any,
    *,
    tool: Any = None,
) -> tuple[str | None, Path | None]:
    """Enforce BOTH real Client Wall AND strict workspace confinement on every
    filesystem path argument (mirroring ``kits.reach.check_screen_reach``).

    * When *workspace* is non-empty: validate *workspace* itself (no unsafe
      spellings, symlinks, or junctions) and require every extracted path
      argument to satisfy ``wall.may_tell`` AND stay within *workspace*
      (``pathcase.same`` / ``pathcase.within``) and outside protected paths.
    * When *workspace* is empty: refuse ANY extracted path argument AND any
      file-access tool (``_SCREEN_FILE_TOOLS`` or tools declaring
      ``workspace_paths``) instead of falling back to ``config.home``.
    """
    from ..kits.reach import _SCREEN_FILE_TOOLS, _decode_file_uri, _extract_paths
    from ..kits.script_tools import (
        has_link_or_junction_ancestor,
        is_link_or_junction,
        is_unsafe_path_spelling,
    )

    raw_paths = _extract_paths(args)
    ws_str = str(workspace or "").strip()
    is_file_tool = (
        tool_name in _SCREEN_FILE_TOOLS
        or bool(getattr(tool, "workspace_paths", ()))
    )

    if not ws_str:
        # Check Client Wall first for honest refusal when targeting a client path.
        for raw_p in raw_paths:
            decoded = _decode_file_uri(raw_p)
            if decoded is None or is_unsafe_path_spelling(decoded):
                return "Blocked: unsafe file path argument.", None
            cand = Path(decoded)
            if cand.is_absolute():
                try:
                    res_p = cand.resolve()
                except OSError:
                    return "Blocked: target file path could not be verified.", None
                res_str = str(res_p)
                if not (
                    wall.may_tell(bound_turn, cmap, folder=res_str, files=[res_str])
                    and wall.may_tell(bound_turn, cmap, folder=str(res_p.parent), files=[res_str])
                ):
                    return "Blocked by Client Wall: this view cannot access another client's files.", None
        if raw_paths or is_file_tool:
            return "Blocked: this view has no bound workspace folder and cannot access files.", None
        return None, None

    # Validate the bound workspace itself (fail closed on unsafe spellings / links / junctions).
    if (
        is_unsafe_path_spelling(ws_str)
        or is_link_or_junction(Path(ws_str))
        or has_link_or_junction_ancestor(Path(ws_str))
    ):
        return "Blocked: this view's bound workspace folder is invalid or uses a symbolic link.", None
    try:
        ws_path = Path(ws_str).resolve()
    except OSError:
        return "Blocked: this view's bound workspace folder could not be verified.", None

    if not raw_paths:
        return None, ws_path

    for raw_p in raw_paths:
        decoded = _decode_file_uri(raw_p)
        if decoded is None or is_unsafe_path_spelling(decoded):
            return "Blocked: unsafe file path argument.", None
        cand = Path(decoded)
        if not cand.is_absolute():
            cand = ws_path / cand
        if is_link_or_junction(cand) or has_link_or_junction_ancestor(
            cand, stop_at=ws_path
        ):
            return "Blocked: symbolic links and junctions are not permitted from a sealed view.", None
        try:
            resolved = cand.resolve()
        except OSError:
            return "Blocked: target file path could not be verified.", None

        resolved_str = str(resolved)
        parent_str = str(resolved.parent)
        # Check Client Wall FIRST so cross-client access reports Client Wall honestly.
        allowed_self = wall.may_tell(
            bound_turn, cmap, folder=resolved_str, files=[resolved_str]
        )
        allowed_parent = wall.may_tell(
            bound_turn, cmap, folder=parent_str, files=[resolved_str]
        )
        if not (allowed_self and allowed_parent):
            return "Blocked by Client Wall: this view cannot access another client's files.", None

        # Enforce strict workspace confinement so non-client host files (e.g.
        # daemon token.txt, config.toml, user profile) can never be reached.
        if not (pathcase.same(resolved, ws_path) or pathcase.within(resolved, ws_path)):
            return "Blocked: this view is limited to its bound workspace folder.", None
        if is_protected_path(resolved):
            return "Blocked: protected system or app files cannot be accessed from a sealed view.", None

    return None, ws_path


def _blocked_proposal_tools(platform: Any) -> frozenset[str]:
    """Tools a sealed micro-app may NEVER propose or execute (deny floor + low-trust deny)."""
    return DENY_FLOOR_TOOLS | deny_names(True, registry=getattr(platform, "registry", None))


async def _microapp_own_check_refusal(
    platform: Any,
    tool_name: str,
    args: dict[str, Any],
    ctx: Any,
    *,
    allowed_names: set[str] | None = None,
) -> str:
    """Honour a tool's own spend/file-guard check (``spend_checks_for``) before
    a sealed micro-app read or approved proposal invokes it."""
    from types import SimpleNamespace

    call = SimpleNamespace(name=tool_name, arguments=args)
    checks = await spend_checks_for(platform.registry, [call], ctx, allowed_names)
    check = checks.get(id(call))
    if check is None or not getattr(check, "ask", False):
        return ""
    reason = str(
        getattr(check, "words", "")
        or getattr(check, "reason", "")
        or getattr(check, "question", "")
        or "needs your approval"
    ).strip()
    return f'"{tool_name}" requires approval in chat ({reason}). Not run from a sealed view.'


def _verify_and_load_scope(
    engine: Any,
    microapp_id: str,
    scope_token: str,
    *,
    now: float | None = None,
) -> tuple[ScopeTokenClaims, MicroAppRecord, bool]:
    """Verify *scope_token*, load the backing ``MicroAppRecord``, and compute
    fail-closed ``effective_local_only``. BLOCKING: call off-loop."""
    claims = verify_scope_token(
        scope_token,
        expected_microapp_id=microapp_id,
        now=now,
    )
    rec = get_microapp(engine, microapp_id)
    if rec is None:
        raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
    if rec.thread_id != claims.thread_id:
        raise MicroAppError("invalid_token", "Scope token thread does not match this view.")
    if (rec.project_id or None) != (claims.project_id or None):
        raise MicroAppError("invalid_token", "Scope token project does not match this view.")
    if str(rec.workspace or "") != str(claims.workspace or ""):
        raise MicroAppError("invalid_token", "Scope token workspace does not match this view.")

    # Fail closed on local_only: if either the token, the record, OR the live
    # chat thread says local_only (or thread cannot be read), stay local only.
    effective_lo = bool(claims.local_only or rec.local_only)
    if not effective_lo and rec.thread_id:
        try:
            if egress.thread_local_only_or_unread(engine, rec.thread_id):
                effective_lo = True
        except Exception:  # noqa: BLE001 — fail closed
            effective_lo = True
    return claims, rec, effective_lo


def _effective_workspace(bound_ws: Path | None) -> Path:
    """Return the validated bound workspace, or an inert non-home scratch path
    when unbound (NEVER falls back to ``platform.config.home``)."""
    if bound_ws is not None:
        return bound_ws
    return Path(tempfile.gettempdir()) / "iron-jarvis-microapp-unbound"


async def handle_microapp_read(
    platform: Any,
    microapp_id: str,
    scope_token: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    allowed_tools: set[str] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Execute a read-only tool request from a sealed micro-app.

    Fails closed on invalid/expired/mismatched ``scope_token``, non-allowlisted
    tools, ``live:`` Office paths, Client Wall violations, and Local-only
    network tools. Masks all returned output/error/data via ``redact_mask``.
    """
    clean_tool = str(tool_name or "").strip()
    clean_args = dict(args) if isinstance(args, dict) else {}

    if not clean_tool:
        return {"ok": False, "output": "", "error": "Tool name is required.", "data": None}
    if _has_live_office_arg(clean_args):
        return {
            "ok": False,
            "output": "",
            "error": "Sealed views cannot read live Office documents.",
            "data": None,
        }

    tool = platform.registry.get(clean_tool)

    def _preflight() -> tuple[ScopeTokenClaims, bool, TurnWall, Any, str | None, Path | None]:
        claims, _rec, eff_lo = _verify_and_load_scope(
            platform.engine, microapp_id, scope_token, now=now
        )
        bound_turn, cmap = _resolve_bound_wall(platform.engine, claims.workspace)
        wall_err, bound_ws = _check_args_client_wall(
            clean_tool, clean_args, claims.workspace, bound_turn, cmap, tool=tool
        )
        return claims, eff_lo, bound_turn, cmap, wall_err, bound_ws

    try:
        claims, effective_local_only, bound_turn, _cmap, wall_err, bound_ws = await asyncio.to_thread(
            _preflight
        )
    except MicroAppError as exc:
        return {"ok": False, "output": "", "error": redact_mask(exc.message), "data": None}

    if wall_err:
        return {"ok": False, "output": "", "error": redact_mask(wall_err), "data": None}

    effective_allowed = (
        set(DEFAULT_SCREEN_ASK_TOOLS) if allowed_tools is None else set(allowed_tools)
    )
    if clean_tool not in effective_allowed:
        return {
            "ok": False,
            "output": "",
            "error": f"`{clean_tool}` is not allowed for direct reads from a sealed view.",
            "data": None,
        }

    if tool is None:
        return {
            "ok": False,
            "output": "",
            "error": f"Unknown tool '{clean_tool}'.",
            "data": None,
        }

    if effective_local_only and (
        clean_tool in egress.INTERNET_TOOLS
        or egress.reaches_outside(tool, platform.registry)
    ):
        return {
            "ok": False,
            "output": "",
            "error": f"This conversation is local only, so `{clean_tool}` cannot run.",
            "data": None,
        }

    low_overrides = low_trust_overrides(
        None, deny_names(True, registry=getattr(platform, "registry", None))
    )
    ctx = ToolContext(
        workspace=_effective_workspace(bound_ws),
        session_id=f"microapp:{microapp_id}",
        agent_run_id=f"microapp:{microapp_id}",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        project_id=claims.project_id,
        thread_id=claims.thread_id,
        cannot_ask=True,
    )

    with egress.local_only_scope(effective_local_only), wall.turn_scope(bound_turn):
        own_refusal = await _microapp_own_check_refusal(
            platform, clean_tool, clean_args, ctx, allowed_names=effective_allowed
        )
        res = await platform.registry.invoke(
            clean_tool,
            clean_args,
            ctx,
            platform.permissions,
            agent_overrides=low_overrides,
            deny_reason=own_refusal,
            deny_label="needs approval" if own_refusal else "permission denied",
            allowed_names=effective_allowed,
        )

    masked_output = redact_mask(res.output) if isinstance(res.output, str) else ""
    masked_error = redact_mask(res.error) if isinstance(res.error, str) else None
    return {
        "ok": bool(res.ok),
        "output": masked_output,
        "error": masked_error or "",
        "data": _mask_screen_data(res.data),
    }


async def handle_microapp_propose(
    platform: Any,
    store: ProposalStore,
    microapp_id: str,
    scope_token: str,
    tool_name: str,
    args: dict[str, Any] | None,
    summary: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Create a pending host-side approval proposal WITHOUT executing anything.

    Validates:
    * Ephemeral ``scope_token`` bound to ``microapp_id``.
    * Tool exists in ``platform.registry``.
    * Tool is NOT on ``DENY_FLOOR_TOOLS`` and NOT hard-denied by policy.
    * No ``live:`` Office paths, no Client Wall violation, and no Local-only
      network violation.
    """
    clean_tool = str(tool_name or "").strip()
    clean_args = dict(args) if isinstance(args, dict) else {}
    clean_summary = " ".join(str(summary or "").split()).strip()[:MAX_SUMMARY_CHARS]

    if not clean_tool:
        return {"ok": False, "error": "Tool name is required."}
    if _has_live_office_arg(clean_args):
        return {"ok": False, "error": "Sealed views cannot target live Office documents."}

    tool = platform.registry.get(clean_tool)

    def _preflight() -> tuple[ScopeTokenClaims, bool, TurnWall, Any, str | None]:
        claims, _rec, eff_lo = _verify_and_load_scope(
            platform.engine, microapp_id, scope_token, now=now
        )
        bound_turn, cmap = _resolve_bound_wall(platform.engine, claims.workspace)
        wall_err, _bound_ws = _check_args_client_wall(
            clean_tool, clean_args, claims.workspace, bound_turn, cmap, tool=tool
        )
        return claims, eff_lo, bound_turn, cmap, wall_err

    try:
        claims, effective_local_only, _bound_turn, _cmap, wall_err = await asyncio.to_thread(
            _preflight
        )
    except MicroAppError as exc:
        return {"ok": False, "error": redact_mask(exc.message)}

    if wall_err:
        return {"ok": False, "error": redact_mask(wall_err)}

    if tool is None:
        return {"ok": False, "error": f"Unknown tool '{clean_tool}'."}

    blocked_tools = _blocked_proposal_tools(platform)
    if clean_tool in blocked_tools or tool.perm_key() in blocked_tools:
        return {
            "ok": False,
            "error": f"`{clean_tool}` is restricted and cannot be proposed from a sealed view.",
        }

    if platform.permissions.mode_for(tool.perm_key(), args=clean_args) == PermissionMode.DENY:
        return {
            "ok": False,
            "error": f"`{clean_tool}` is denied by your current permissions.",
        }

    if effective_local_only and (
        clean_tool in egress.INTERNET_TOOLS
        or egress.reaches_outside(tool, platform.registry)
    ):
        return {
            "ok": False,
            "error": f"This conversation is local only, so `{clean_tool}` cannot be proposed.",
        }

    prop = store.create(
        microapp_id=microapp_id,
        thread_id=claims.thread_id,
        project_id=claims.project_id,
        workspace=claims.workspace,
        local_only=effective_local_only,
        tool=clean_tool,
        args=clean_args,
        summary=clean_summary or f"Run {clean_tool}",
        now=now,
    )
    return {
        "ok": True,
        "proposal_id": prop.id,
        "status": prop.status,
        "microapp_id": microapp_id,
        "tool": prop.tool,
        "args": _mask_screen_data(prop.args),
        "summary": redact_mask(prop.summary),
        "reversible": tool.reversibility.value,
        "risk_class": tool.risk_class.value,
        "expires_at": prop.expires_at,
    }


async def decide_microapp_proposal(
    platform: Any,
    store: ProposalStore,
    microapp_id: str,
    proposal_id: str,
    decision: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Resolve a pending micro-app proposal on the host PC.

    Executes ONLY when ``decision == "approve"`` — inside the bound Client Wall,
    ``egress.local_only_scope``, and real ``ToolRegistry.invoke`` + Undo journal.
    """
    norm_decision = str(decision or "").strip().lower()
    if norm_decision not in ("approve", "decline"):
        return {
            "ok": False,
            "proposal_id": str(proposal_id or ""),
            "decision": norm_decision,
            "status": "invalid",
            "executed": False,
            "output": "",
            "error": "Decision must be 'approve' or 'decline'.",
            "data": None,
        }

    prop, claim_err = store.claim_pending(microapp_id, proposal_id, now=now)
    if prop is None:
        return {
            "ok": False,
            "proposal_id": str(proposal_id or ""),
            "decision": norm_decision,
            "status": "rejected",
            "executed": False,
            "output": "",
            "error": claim_err,
            "data": None,
        }

    if norm_decision == "decline":
        declined_payload = {
            "ok": True,
            "proposal_id": prop.id,
            "decision": "decline",
            "status": "declined",
            "executed": False,
            "output": "",
            "error": "Declined by user.",
            "data": None,
        }
        store.finalize(prop.id, status="declined", result=declined_payload, now=now)
        return declined_payload

    # Approve path: re-validate every security invariant before execution.
    tool = platform.registry.get(prop.tool)
    if tool is None:
        err = f"Unknown tool '{prop.tool}'."
        store.finalize(prop.id, status="declined", now=now)
        return {
            "ok": False,
            "proposal_id": prop.id,
            "decision": "approve",
            "status": "failed",
            "executed": False,
            "output": "",
            "error": err,
            "data": None,
        }

    blocked_tools = _blocked_proposal_tools(platform)
    if prop.tool in blocked_tools or tool.perm_key() in blocked_tools:
        err = f"`{prop.tool}` is restricted and cannot run from a sealed view."
        store.finalize(prop.id, status="declined", now=now)
        return {
            "ok": False,
            "proposal_id": prop.id,
            "decision": "approve",
            "status": "failed",
            "executed": False,
            "output": "",
            "error": err,
            "data": None,
        }

    if _has_live_office_arg(prop.args):
        err = "Sealed views cannot target live Office documents."
        store.finalize(prop.id, status="declined", now=now)
        return {
            "ok": False,
            "proposal_id": prop.id,
            "decision": "approve",
            "status": "failed",
            "executed": False,
            "output": "",
            "error": err,
            "data": None,
        }

    def _recheck_scope() -> tuple[bool, TurnWall, Any, str | None, Path | None]:
        rec = get_microapp(platform.engine, microapp_id)
        eff_lo = bool(prop.local_only or (rec.local_only if rec is not None else True))
        if not eff_lo and prop.thread_id:
            try:
                if egress.thread_local_only_or_unread(platform.engine, prop.thread_id):
                    eff_lo = True
            except Exception:  # noqa: BLE001 — fail closed
                eff_lo = True
        bound_turn, cmap = _resolve_bound_wall(platform.engine, prop.workspace)
        wall_err, bound_ws = _check_args_client_wall(
            prop.tool, prop.args, prop.workspace, bound_turn, cmap, tool=tool
        )
        return eff_lo, bound_turn, cmap, wall_err, bound_ws

    effective_local_only, bound_turn, _cmap, wall_err, bound_ws = await asyncio.to_thread(
        _recheck_scope
    )
    if wall_err:
        store.finalize(prop.id, status="declined", now=now)
        return {
            "ok": False,
            "proposal_id": prop.id,
            "decision": "approve",
            "status": "failed",
            "executed": False,
            "output": "",
            "error": redact_mask(wall_err),
            "data": None,
        }

    if effective_local_only and (
        prop.tool in egress.INTERNET_TOOLS
        or egress.reaches_outside(tool, platform.registry)
    ):
        err = f"This conversation is local only, so `{prop.tool}` cannot run."
        store.finalize(prop.id, status="declined", now=now)
        return {
            "ok": False,
            "proposal_id": prop.id,
            "decision": "approve",
            "status": "failed",
            "executed": False,
            "output": "",
            "error": err,
            "data": None,
        }

    low_overrides = low_trust_overrides(
        None, deny_names(True, registry=getattr(platform, "registry", None))
    )
    ctx = ToolContext(
        workspace=_effective_workspace(bound_ws),
        session_id=f"microapp:{microapp_id}",
        agent_run_id=f"microapp:{microapp_id}",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        project_id=prop.project_id,
        thread_id=prop.thread_id,
        cannot_ask=True,
    )
    grant_set = {prop.tool, tool.perm_key()}

    with egress.local_only_scope(effective_local_only), wall.turn_scope(bound_turn):
        own_refusal = await _microapp_own_check_refusal(
            platform, prop.tool, prop.args, ctx, allowed_names={prop.tool}
        )
        res = await platform.registry.invoke(
            prop.tool,
            prop.args,
            ctx,
            platform.permissions,
            agent_overrides=low_overrides,
            session_allow=grant_set,
            card_allow=grant_set,
            deny_reason=own_refusal,
            deny_label="needs approval" if own_refusal else "permission denied",
            allowed_names={prop.tool},
        )

    masked_output = redact_mask(res.output) if isinstance(res.output, str) else ""
    masked_error = redact_mask(res.error) if isinstance(res.error, str) else ""
    masked_data = _mask_screen_data(res.data)
    approved_payload = {
        "ok": bool(res.ok),
        "proposal_id": prop.id,
        "decision": "approve",
        "status": "approved",
        "executed": True,
        "output": masked_output,
        "error": masked_error,
        "data": masked_data,
    }
    store.finalize(prop.id, status="approved", result=approved_payload, now=now)
    return approved_payload


__all__ = [
    "DEFAULT_PROPOSAL_TTL_S",
    "MAX_PROPOSALS",
    "MicroAppProposal",
    "ProposalStore",
    "decide_microapp_proposal",
    "handle_microapp_propose",
    "handle_microapp_read",
]
