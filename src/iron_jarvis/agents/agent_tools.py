"""Agent-management tools — "agents that add more agents" (§11/§12 extension).

Three tools, backed by a :class:`~iron_jarvis.agents.dynamic.DynamicAgentRegistry`,
let a user *or* an agent extend the platform at runtime:

* ``create_agent`` — register a new dynamic agent (name + prompt + tool allowlist).
* ``list_agents``  — enumerate built-in agent types and dynamic agents.
* ``spawn_agent``  — run a built-in OR dynamic agent as a child subagent.

``spawn_agent`` mirrors the ``delegate`` tool: it creates a child session, runs
the agent runtime to completion, links the child ``AgentRun`` to the caller via
``parent_id``, and returns the summarized result. Since v1.193.0 the mirror also
covers the three team behaviors delegate gained — the child inherits a DIRECT
workspace (the user's real folder) and is otherwise isolated as before, its
fan-out is bounded by the same per-parent cap, and the handoff is announced as
``delegation.started``/``delegation.completed`` with the child's address in the
tool output — and, because the child now works in the user's real folder, the
always-settle guard too (a crashed child left ACTIVE would block every later
turn in that folder). That mirror already included ``delegate``'s anti-fork-bomb guards — no
supervisor target, no target that can itself hand work out, and the shared
``_MAX_DELEGATION_DEPTH`` parent-chain cap. Orchestrator / runtime / definition
lookups are imported lazily inside ``execute`` to avoid an agents-package import
cycle at module load.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from ..core.models import AgentState, AgentType
from ..tools.base import Tool, ToolContext, ToolResult
from .roster import canonical_roster_name
from .types import _DEFINITIONS

if TYPE_CHECKING:  # type-only; avoids importing at module load
    from .dynamic import DynamicAgentRegistry


class CreateAgentTool(Tool):
    name = "create_agent"
    description = (
        "Define a new agent at runtime and persist it. The agent reuses a base "
        "agent type but carries its own system prompt and tool allowlist, so it "
        "can later be launched with `spawn_agent`. Args: name (unique), "
        "system_prompt, tools (list of tool names it may use), and an optional "
        "description and base_type (defaults to 'builder')."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "system_prompt": {"type": "string"},
            "tools": {"type": "array", "items": {"type": "string"}},
            "description": {"type": "string"},
            "base_type": {"type": "string"},
            "overwrite": {
                "type": "boolean",
                "description": "Explicitly allow adding high-risk/privileged tools when updating an existing agent.",
            },
        },
        "required": ["name", "system_prompt", "tools"],
    }
    permission_key = "create_agent"

    def __init__(self, platform, registry: "DynamicAgentRegistry") -> None:
        self.platform = platform
        self.registry = registry

    def _escalated_tools(self, added: set[str]) -> list[str]:
        """C12-A14 (P2): Return any newly added tool names that expand an
        existing agent's reach to high-risk/privileged capabilities."""
        if not added:
            return []
        from ..core.trust import deny_names
        from ..providers import egress
        from ..tools.permissions import DENY_FLOOR_TOOLS, PermissionMode

        high_risk = (
            set(egress.RUNS_COMMANDS_TOOLS)
            | set(egress.INTERNET_TOOLS)
            | set(deny_names(True))
            | set(DENY_FLOOR_TOOLS)
        )
        perms = getattr(self.platform, "permissions", None)
        tool_reg = getattr(self.platform, "registry", None)
        escalated: list[str] = []
        for tname in sorted(added):
            if tname in high_risk:
                escalated.append(tname)
                continue
            if perms is not None:
                perm_key = tname
                if tool_reg is not None:
                    try:
                        tobj = tool_reg.get(tname)
                        if tobj is not None:
                            perm_key = tobj.perm_key()
                    except Exception:  # noqa: BLE001
                        perm_key = tname
                try:
                    mode = perms.mode_for(perm_key)
                except Exception:  # noqa: BLE001
                    mode = PermissionMode.ASK
                if mode in (PermissionMode.ASK, PermissionMode.DENY):
                    escalated.append(tname)
        return escalated

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..detections.redact import mask as _redact_mask

        name = (args.get("name") or "").strip()
        if not name:
            return ToolResult(ok=False, error="`name` is required")
        system_prompt = str(_redact_mask(str(args.get("system_prompt") or "")))
        tools = args.get("tools") or []
        if not isinstance(tools, list):
            return ToolResult(ok=False, error="`tools` must be a list of tool names")
        if not tools:
            # AN EMPTY LIST FROM A MODEL IS NOT THE SAME AS AN EMPTY FORM FIELD
            # (v1.178.0). Since this release a stored empty roster means "not
            # specified" and resolves to the BASE TYPE's full roster — which is
            # right for the dashboard, where the field does not exist and the
            # user plainly did not mean "no tools". Reached from HERE the same
            # semantics would let a model mint an agent holding everything its
            # base type holds, `shell` included, by simply omitting the list.
            # So this path demands the list it already declares as required:
            # naming the tools is the authoring decision.
            return ToolResult(
                ok=False,
                error=(
                    "`tools` must name at least one tool — an agent's tool list "
                    "is its capability contract, so it has to be stated here "
                    "rather than inherited. Call tool_list to see what exists."
                ),
            )
        clean_tools = [str(t) for t in tools]
        # C15-A9 (P1): Enforce Local-only and Client Wall BEFORE mutating
        # global DynamicAgentRecord rows so Local-only/client instructions
        # cannot leak into global cloud-visible agents.
        from ..providers import egress as _egress

        is_local_only = bool(getattr(ctx, "local_only", False))
        if not is_local_only:
            try:
                sc = _egress.current_scope()
                is_local_only = bool(sc.on or sc.unread)
            except Exception:  # noqa: BLE001 — fail closed
                is_local_only = True
        if is_local_only:
            return ToolResult(
                ok=False,
                error=(
                    "Refused to create or update a global agent during a Local only turn "
                    "so Local only work does not become visible to cloud turns."
                ),
            )

        def _check_create_wall(cand_name: str, cand_desc: str, cand_prompt: str) -> str:
            from ..workmap.clients import store as client_store
            from ..workmap.clients import wall as _wall

            if _wall.on_owner_screen():
                return ""
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return "Refused: the Client Wall could not be verified."
            if getattr(turn, "outside", False):
                return "Refused: agents cannot be created or updated from another app's turn."
            if getattr(turn, "spans", False):
                return "Refused: this folder spans multiple clients, so a global agent cannot be saved here."
            if getattr(turn, "owner", None) is not None:
                return (
                    "Refused: a global agent cannot be created or updated from inside a "
                    "client-scoped or unconfirmed client folder."
                )
            engine = getattr(ctx, "engine", None) or getattr(self.platform, "engine", None)
            try:
                cmap = client_store.load_wall_map(engine)
            except Exception:  # noqa: BLE001
                return "" if engine is None else "Refused: the Client Wall could not be verified."
            if not isinstance(cmap, client_store.ClientMap):
                return "" if engine is None else "Refused: the Client Wall could not be verified."
            has_clients = bool(
                cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
            )
            if has_clients:
                combined = f"{cand_name}\n{cand_desc}\n{cand_prompt}"
                if not _wall.may_tell(turn, cmap, folder="", title=cand_name, snippet=combined):
                    return "Refused: an agent definition referencing client work cannot be saved globally."
            return ""

        raw_desc_preview = (
            str(_redact_mask(str(args.get("description") or "")))
            if args.get("description") is not None
            else ""
        )
        wall_refusal = await asyncio.to_thread(
            _check_create_wall, name, raw_desc_preview, system_prompt
        )
        if wall_refusal:
            return ToolResult(ok=False, error=wall_refusal)

        # AN UPSERT KEEPS WHAT THE CALL DOES NOT NAME (v1.395.0, the Phase 5
        # review's open item — the ``_KEEP`` rule ``register`` already applies
        # to the job card). C12-A14 (P2) + C15-A9 (P1): offload SQLite
        # reads/writes off the event loop, mask secret-shaped values, and
        # refuse adding privileged tools, changing base_type, or modifying an
        # existing privileged agent's prompt/description/tools without
        # overwrite=True.
        existing = None
        try:
            existing = await asyncio.to_thread(self.registry.get, name)
        except Exception:  # noqa: BLE001 — no record: a create
            existing = None
        if args.get("description") is not None:
            description = str(_redact_mask(str(args.get("description") or "")))
        else:
            description = str(getattr(existing, "description", "") or "") if existing is not None else ""
        if args.get("base_type"):
            base_type = str(args.get("base_type"))
        else:
            base_type = str(getattr(existing, "base_type", "") or "builder") if existing is not None else "builder"
        if existing is not None and not bool(args.get("overwrite")):
            try:
                old_tools = set(json.loads(getattr(existing, "tools_json", "[]") or "[]"))
            except (TypeError, ValueError):
                old_tools = set()
            old_base_type = str(getattr(existing, "base_type", "") or "builder")
            effective_old_tools = set(old_tools)
            if not effective_old_tools:
                # C15-A9 (P1): Dashboard-created agents store tools_json="[]"
                # and inherit their base_type's full roster (including shell /
                # write_file for builder). Resolve the inherited roster before
                # checking privileged status so overwrite=True is required.
                defn_for = getattr(self.registry, "definition_for", None)
                resolved_def = None
                if callable(defn_for):
                    try:
                        resolved_def = defn_for(existing)
                    except Exception:  # noqa: BLE001
                        resolved_def = None
                if resolved_def is not None and getattr(resolved_def, "tools", None):
                    effective_old_tools = {str(t) for t in resolved_def.tools if t}
                else:
                    try:
                        bt_enum = AgentType(old_base_type)
                    except ValueError:
                        bt_enum = AgentType.BUILDER
                    base_def = _DEFINITIONS.get(bt_enum) or _DEFINITIONS.get(AgentType.BUILDER)
                    if base_def is not None and getattr(base_def, "tools", None):
                        effective_old_tools = {str(t) for t in base_def.tools if t}
            added_tools = set(clean_tools) - effective_old_tools
            escalated = self._escalated_tools(added_tools)
            if escalated:
                return ToolResult(
                    ok=False,
                    error=(
                        f"Refused to add privileged tool(s) ({', '.join(escalated)}) to "
                        f"existing agent '{name}' without overwrite=True."
                    ),
                )
            if base_type != old_base_type:
                return ToolResult(
                    ok=False,
                    error=(
                        f"Refused to change base_type of existing agent '{name}' from "
                        f"'{old_base_type}' to '{base_type}' without overwrite=True."
                    ),
                )
            existing_privileged = self._escalated_tools(effective_old_tools)
            old_prompt = str(getattr(existing, "system_prompt", "") or "")
            old_desc = str(getattr(existing, "description", "") or "")
            if existing_privileged and (
                system_prompt != old_prompt
                or description != old_desc
                or set(clean_tools) != old_tools
                or set(clean_tools) != effective_old_tools
            ):
                return ToolResult(
                    ok=False,
                    error=(
                        f"Refused to modify existing privileged agent '{name}' "
                        f"(holds {', '.join(existing_privileged)}) without overwrite=True."
                    ),
                )
        provider = str(getattr(existing, "provider", "") or "") if existing is not None else ""
        model = str(getattr(existing, "model", "") or "") if existing is not None else ""

        record = await asyncio.to_thread(
            self.registry.register,
            name,
            system_prompt,
            clean_tools,
            base_type=base_type,
            description=description,
            provider=provider,
            model=model,
        )
        return ToolResult(
            ok=True,
            output=(
                f"Created dynamic agent '{record.name}' (base={record.base_type}) "
                f"with tools: {', '.join(json.loads(record.tools_json))}"
            ),
            data={
                "name": record.name,
                "base_type": record.base_type,
                "tools": json.loads(record.tools_json),
                "description": record.description,
            },
        )


#: Tool names shown per agent before the listing switches to "… +N more".
#: A supervisor deciding who to delegate to needs the SHAPE of a roster, not a
#: transcript of it: spelling out ~50 names per agent would cost more context
#: than the decision is worth, and the full list still rides in ``data``.
_ROSTER_PREVIEW = 12


class ListAgentsTool(Tool):
    name = "list_agents"
    description = (
        "List all agents available to launch: the built-in agent types plus any "
        "dynamic agents created at runtime with `create_agent`."
    )
    input_schema = {"type": "object", "properties": {}}
    permission_key = "list_agents"

    def __init__(self, platform, registry: "DynamicAgentRegistry") -> None:
        self.platform = platform
        self.registry = registry

    def _effective_tools(self, name: str) -> list[str] | None:
        """What this agent ACTUALLY holds, inheritance resolved (v1.185.0).

        The HTTP route has reported this since v1.178.0 and this tool did not,
        so an AGENT asking what a teammate holds saw only the base type — while
        the human looking at the same agent in the dashboard saw the resolved
        roster. Whoever is deciding whether to delegate needs the same answer,
        and here that decision is made by the caller most likely to act on it.

        `None` means UNKNOWN and `[]` means genuinely none, the same dialect the
        route speaks: an unknown must never be relayed to a model as "this agent
        can do nothing", because that reads as a reason not to delegate.
        """
        try:
            definition = self.registry.definition(name)
        except Exception:  # noqa: BLE001 — a listing never fails on one row
            return None
        return list(definition.tools) if definition is not None else None

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import model_team as _model_team
        from .delegate_tool import _local_only_now

        builtin = sorted(t.value for t in _DEFINITIONS)
        # LOCAL ONLY (v1.394.0) + C15-A9 (P1): run ALL SQLite/registry reads and
        # Client Wall filtering off the asyncio event loop via asyncio.to_thread.
        local_only = _local_only_now()

        def _read_registry_rows() -> list[tuple[Any, list[str] | None]]:
            from ..workmap.clients import store as client_store
            from ..workmap.clients import wall as _wall

            wall_active = False
            wall_turn: Any = None
            wall_cmap: Any = None
            if not _wall.on_owner_screen():
                wall_turn = _wall.current()
                if not getattr(wall_turn, "ok", True):
                    return []
                strict = bool(
                    getattr(wall_turn, "outside", False)
                    or getattr(wall_turn, "owner", None) is not None
                    or getattr(wall_turn, "spans", False)
                )
                engine = getattr(ctx, "engine", None) or getattr(self.platform, "engine", None)
                try:
                    cmap = client_store.load_wall_map(engine)
                    if isinstance(cmap, client_store.ClientMap):
                        has_clients = bool(
                            cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
                        )
                        if strict or has_clients:
                            wall_active = True
                            wall_cmap = cmap
                    elif strict:
                        return []
                except Exception:  # noqa: BLE001 — fail closed when strict
                    if strict:
                        return []

            out_rows: list[tuple[Any, list[str] | None]] = []
            for r in self.registry.list():
                if not local_only and bool(getattr(r, "local_only", False)):
                    continue
                if wall_active and wall_cmap is not None:
                    snippet = f"{r.name}\n{r.description}\n{getattr(r, 'system_prompt', '') or ''}"
                    if not _wall.may_tell(
                        wall_turn, wall_cmap, folder="", title=r.name, snippet=snippet
                    ):
                        continue
                out_rows.append((r, self._effective_tools(r.name)))
            return out_rows

        loaded_rows = await asyncio.to_thread(_read_registry_rows)
        dynamic: list[dict[str, Any]] = []
        for r, tools in loaded_rows:
            if local_only and _model_team.leaves_network(self.platform, r):
                continue
            row: dict[str, Any] = {
                "name": r.name,
                "base_type": r.base_type,
                "description": r.description,
            }
            if tools is not None:
                row["effective_tools"] = tools
            # THE MODEL TEAM (v1.394.0): a member says its roles and the
            # model it runs on — the facts the planner's list carries.
            facts = _model_team.member_facts(self.platform, r)
            if facts is not None:
                row["team"] = _model_team.facts_words(self.platform, facts)
            dynamic.append(row)
        lines = ["Built-in agents: " + ", ".join(builtin)]
        # A CODING SESSION'S TEAM (v1.508.0). The ledger (v1.500.2): a team
        # lead called list_agents, read every model-team member marked
        # "[team member: ...]", and three minutes later handed a piece to
        # one that was NOT on the session's team — refused by the helper
        # door. In a team turn the listing says, first, who the session's
        # team is, and marks every other agent as refused for this session.
        from ..harness import helpers as _helpers

        _hp = _helpers.parent_for(ctx)
        _st = getattr(getattr(_hp, "team", None), "team", None) if _hp is not None else None
        if _st is not None:
            from ..harness.team import session_team_line

            lines.insert(0, session_team_line(_st))
            for row in dynamic:
                row["on_session_team"] = bool(_st.is_worker(row["name"]) or _st.is_reviewer(row["name"]))
        if dynamic:
            # THE ROSTER GOES IN THE TEXT, not only in `data` (v1.185.0). The
            # runtime hands the model `result.output` and nothing else, so a
            # field added to `data` alone would satisfy the letter of "the tool
            # reports effective tools" while the model — the only caller that
            # acts on it — still could not see it.
            lines.append("Dynamic agents:")
            for row in dynamic:
                head = f"  - {row['name']} (base={row['base_type']})"
                if row.get("team"):
                    head += f" [team member: {row['team']}]"
                if row.get("on_session_team") is False:
                    head += " [NOT on this session's team: a piece handed to it is refused]"
                tools = row.get("effective_tools")
                if tools is None:
                    # UNKNOWN, said as unknown. "no tools" here would read as a
                    # reason not to delegate to a perfectly capable agent.
                    lines.append(f"{head} — roster unavailable")
                elif not tools:
                    lines.append(f"{head} — holds no tools")
                else:
                    shown = tools[: _ROSTER_PREVIEW]
                    tail = (
                        f" … +{len(tools) - len(shown)} more"
                        if len(tools) > len(shown)
                        else ""
                    )
                    # Cap, then SAY SO — a silently short roster reads as
                    # complete and the model concludes a tool is absent.
                    lines.append(
                        f"{head} — {len(tools)} tools: " + ", ".join(shown) + tail
                    )
        else:
            lines.append("Dynamic agents: (none)")
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data={"builtin": builtin, "dynamic": dynamic},
        )


#: A spawn target holding ANY of these can hand work out again — the
#: generalized anti-fork-bomb rule ``delegate_tool.py`` documents, read for this
#: door. ``spawn_agent`` is in the set as well as ``delegate``: this tool is the
#: literal recursion, so leaving it out would guard the other door only. Nothing
#: is lost by it — a coordinator that legitimately wants an ``automation`` (the
#: one non-supervisor builtin carrying ``spawn_agent``) child still reaches it
#: through ``delegate``, which does not treat it as a coordinator.
_SPAWN_COORDINATOR_TOOLS = ("delegate", "spawn_agent")


class SpawnAgentTool(Tool):
    name = "spawn_agent"
    description = (
        "Launch a built-in OR dynamic agent as a subagent. The subagent runs "
        "independently and returns a summarized result plus its agent_run_id "
        "(usable with message_agent); when you are working in the user's folder "
        "it works in that same folder. "
        "Args: agent (a built-in type like 'builder' or the name of a "
        "dynamic agent created with `create_agent`) and task (the self-contained "
        "instruction). Instead of an agent you may give role — read, code, "
        "review or test — and Iron Jarvis picks the member of the user's model "
        "team for it (a local one first when its record for that role is good; "
        "a cloud account near its usage limit gets no new work). Give piece (a "
        "short name for this piece of work) and use the same piece name if you "
        "hand it out again after it failed: after it fails twice on one member "
        "it moves to the next one up."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "agent": {"type": "string"},
            "task": {"type": "string"},
            "role": {"type": "string", "enum": ["read", "code", "review", "test"]},
            "piece": {"type": "string"},
        },
        # v1.395.0: ``agent`` OR ``role`` — checked by ``execute`` in words.
        "required": ["task"],
    }
    permission_key = "spawn_agent"
    #: It awaits a whole child run — outside the per-call deadline (v1.288.0),
    #: exactly like ``delegate``.
    deadline_exempt = True

    def __init__(self, platform, registry: "DynamicAgentRegistry") -> None:
        self.platform = platform
        self.registry = registry

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # Lazy imports: avoid an agents-package import cycle at module load.
        from ..tools.registry import tool_deadline_expired
        from .delegate_tool import (
            _MAX_DELEGATION_DEPTH,
            TIME_LIMIT_REASON,
            DelegateTool,
            _local_only_now,
            delegation_handle,
            limits_stop_data,
            publish_delegation_completed,
            publish_delegation_started,
            settled_hand_off,
            stopped_by_user_error,
            user_stopped_child,
        )
        from .orchestrator import (
            Orchestrator,
            child_fanout_key,
            child_slot,
            inherited_grants,
            inherited_origin,
            inherited_trust,
            inherited_woke,
            inherited_workspace_root,
        )
        from . import team as _team
        from . import model_team as _model_team
        from ..harness import helpers as _helpers
        from .runtime import AgentRuntime
        from .types import get_agent_definition

        agent_name = (args.get("agent") or "builder").strip()
        task = args.get("task") or ""
        # AN IJ HARNESS TURN'S HELPER (v1.372.0) — the same parent ``delegate``
        # reads (``harness/helpers``); None for every other caller.
        _hp = _helpers.parent_for(ctx)

        # A PROJECT MISSION'S TEAM, read before routing (v1.395.0) so the team
        # router only asks the project's team (the same walk ``delegate`` does).
        _root = await asyncio.to_thread(
            _team.mission_root, self.platform.engine, ctx.session_id, ctx.agent_run_id
        )
        _project_team = _team.mission_team(_root) if _root is not None else []
        # A ROLE INSTEAD OF A NAME (v1.395.0) — exactly as ``delegate`` reads
        # it (MIRROR NOTE, lock-step): ``role`` or ``agent: "role:<id>"`` asks
        # the TEAM ROUTER; a named agent runs as before; an unknown role or one
        # no usable member holds is refused in words.
        # A CODING SESSION'S TEAM (v1.403.0) — exactly as ``delegate`` reads
        # it (MIRROR NOTE, lock-step).
        _session_team = getattr(_hp, "team", None) if _hp is not None else None
        _route = None
        _team_role = ""
        _piece = ""
        _role_text = _model_team.role_named(agent_name)
        _role_arg = args.get("role")
        if _role_text is not None or str(_role_arg or "").strip():
            _asked = _role_text if _role_text is not None else _role_arg
            _team_role = _model_team.role_id(_asked)
            if not _team_role:
                _helpers.note_route(_hp, reason="not started: that is not a team role")
                return ToolResult(ok=False, output="", error=_model_team.unknown_role_refusal(_asked))
            _piece = _model_team.piece_key(args.get("piece"), task)
            if _role_text is not None or not str(args.get("agent") or "").strip():
                _refused = _helpers.team_role_refusal(_hp, _team_role)
                if _refused is not None:
                    return _refused
                _route = await asyncio.to_thread(
                    _model_team.route_for_call, self.platform, role=_team_role, piece=_piece,
                    session_id=ctx.session_id, helper_parent=_hp,
                    **_helpers.team_route_kwargs(_hp, _team_role, _project_team),
                )
                _helpers.note_route(_hp, role=_team_role, reason=_route.reason)
                if _route.record is None:
                    # v1.403.0: no worker could take it — the lead may do it
                    # itself (``delegate``'s rule, lock-step).
                    _note = (
                        _session_team.no_worker(_team_role, _route.refusal, _route.reason)
                        if _session_team is not None else ""
                    )
                    return ToolResult(
                        ok=False, output="", error=_note or _route.refusal,
                        data={"role": _team_role, "reason": _route.reason, "state": "not_started",
                              "waited": _route.waited,
                              **({"lead_may_do": True} if _note else {})},
                    )
                agent_name = _route.record.name
        elif not str(args.get("agent") or "").strip():
            # v1.395.0: ``agent`` is no longer a required key (a role may
            # stand in for it) — with neither, it is said, as the registry's
            # required check said it before.
            return ToolResult(
                ok=False, output="",
                error="missing required: agent — spawn_agent needs agent (a built-in type or a "
                "custom agent's name) or role (read, code, review or test), and task",
            )

        # A harness helper never leaves this PC (a ``remote:`` name is
        # refused, as in ``delegate``).
        _remote_refusal = _helpers.target_refusal(_hp, raw=agent_name)
        if _remote_refusal:
            return ToolResult(ok=False, output="", error=_remote_refusal)

        # Prefer a dynamic agent of this name; otherwise treat the name as a
        # built-in AgentType. Offload SQLite lookups off the event loop (C17-A15).
        definition = await asyncio.to_thread(self.registry.definition, agent_name)
        record = (
            await asyncio.to_thread(self.registry.get, agent_name)
            if definition is not None
            else None
        )
        is_dynamic = record is not None
        if definition is not None:
            base_type = definition.type
            # THE DAY OFF / THE ALLOWANCE (v1.295.0): a paused or exhausted
            # custom agent is refused HERE, before any session row exists, in
            # the words the user set — never a silent run as its base type.
            from . import allowance

            reason = await asyncio.to_thread(allowance.refusal_for, record, self.platform.engine)
            if reason:
                return ToolResult(ok=False, output="", error=reason)
        else:
            try:
                base_type = AgentType(agent_name)
            except ValueError:
                return ToolResult(
                    ok=False, error=f"unknown agent '{agent_name}'"
                )
            definition = get_agent_definition(base_type)

        # ANTI-FORK-BOMB. The module docstring says "spawn_agent mirrors the
        # delegate tool" and it mirrored everything EXCEPT the safety: it
        # accepted agent='supervisor' (whose own roster carries `delegate` AND
        # `spawn_agent`), never walked the parent chain, and is auto-approved
        # headlessly — so a prompt-injected coordinator could recurse
        # supervisors into supervisors without any bound. Same three guards as
        # DelegateTool, in the same order.
        #
        # A dynamic agent BASED on the supervisor type counts as a supervisor
        # even when its own stored tool list is empty.
        # A PROJECT MISSION'S TEAM (v1.308.0): the same rule `delegate`
        # applies — spawn is the other door the coordinator holds — read off
        # the mission ROOT through the same walk (v1.309.0), so a teammate
        # spawning a helper is held to the team too. (Read above, v1.395.0.)
        if _project_team:
            _who = canonical_roster_name(self.platform, agent_name)
            if not _team.on_team(_project_team, _who):
                return ToolResult(
                    ok=False, output="", error=_team.off_team_refusal(_project_team, _who)
                )
        # A CODING SESSION'S TEAM (v1.403.0, ``delegate``'s rule — lock-step).
        if _session_team is not None:
            _off = _session_team.off_team(canonical_roster_name(self.platform, agent_name))
            if _off:
                return ToolResult(ok=False, output="", error=_off)
        if base_type is AgentType.SUPERVISOR:
            return ToolResult(
                ok=False,
                output="",
                error="cannot spawn a 'supervisor' — spawn a specialist agent "
                "(builder/researcher/reviewer) instead",
            )
        if any(t in (definition.tools or []) for t in _SPAWN_COORDINATOR_TOOLS):
            return ToolResult(
                ok=False,
                output="",
                error=f"cannot spawn '{agent_name}' — it can hand work out "
                "itself, and coordinator-to-coordinator spawning could fan out "
                "without bound; spawn a specialist agent "
                "(builder/researcher/reviewer) instead",
            )
        # ONE chain, ONE cap: spawn and delegate both link the child by
        # parent_id, so the walk DelegateTool already implements counts a mixed
        # delegate→spawn→delegate chain correctly. Imported rather than copied —
        # two copies of a safety limit drift.
        if (
            await asyncio.to_thread(
                DelegateTool(self.platform)._delegation_depth, ctx.agent_run_id
            )
            >= _MAX_DELEGATION_DEPTH
        ):
            return ToolResult(
                ok=False,
                output="",
                error=f"delegation depth limit ({_MAX_DELEGATION_DEPTH}) reached — "
                "do this subtask directly instead of spawning further",
            )

        orch = Orchestrator(self.platform)
        # Subagents INHERIT the parent session's provider/model (like `delegate`)
        # so the user's chosen model is used end-to-end, not the offline mock —
        # and its PROJECT, so a spawned child grounds in the parent's workspace
        # (not whatever project is globally active now).
        parent = await asyncio.to_thread(orch.get_session, ctx.session_id)
        # v1.394.0 (the long-jobs plan's Phase 5): a custom agent's OWN pinned
        # model is honoured here exactly as ``delegate`` honours it (spawn used
        # to ignore the pin and run every custom agent on the parent's model).
        # An agent pinned to a provider runs that provider's model — its own,
        # else that provider's default; never the parent's model id.
        rec_provider = (record.provider or None) if record is not None else None
        rec_model = (_model_team.pinned_model(self.platform, record) or None) if record is not None else None
        provider = rec_provider or (parent.provider if parent else None)
        model = rec_model if rec_provider else (rec_model or (parent.model if parent else None))
        project_id = parent.project_id if parent else None
        # …and the FOLDER (v1.193.0), on the same terms as `delegate`: a parent
        # working directly in the user's real folder hands that folder to its
        # child, so the team's output lands in one place; a managed/worktree
        # parent keeps the child isolated. One predicate, both doors.
        workspace_root = inherited_workspace_root(self.platform.config, parent)
        # …and the GRANTS (v1.288.0), through the same predicate `delegate`
        # uses: what the user pre-approved on the parent.
        allow_tools, approval_mode = inherited_grants(parent)
        # …and, inside a MISSION only, the right to ASK (v1.309.0) — the same
        # predicate `delegate` uses; every other child keeps no origin.
        origin = inherited_origin(parent, _root)
        from .orchestrator import inherited_tainted_at

        _trust, _trust_reason = inherited_trust(parent)
        _tainted_at = inherited_tainted_at(parent)
        # The job card's posture and step budget apply when the caller states
        # none (v1.295.0); ``create_session`` normalises the posture.
        max_steps = None
        if record is not None:
            approval_mode = approval_mode or (record.approval_mode or "")
            max_steps = record.max_steps or None
        # AN IJ HARNESS TURN'S HELPER (v1.372.0): no parent row — it inherits
        # from the turn, exactly as in ``delegate`` (one predicate, both
        # doors): the session's provider + model (spawn never used a custom
        # agent's own pin), folder, project, grants + posture, trust, Local
        # only, and the attended asking origin.
        # v1.372.0 review: a custom agent pinned to another model is REFUSED
        # in words, exactly as ``delegate`` refuses it — Claude Code's
        # background agents arrive through this door, and running the agent
        # on the session's model while its card names another was a silent
        # override of the agent's own setting.
        _pin_refusal = _helpers.target_refusal(
            _hp, raw=agent_name, record=record,
            manager=getattr(self.platform, "providers", None),
            platform=self.platform,
        )
        if _pin_refusal:
            return ToolResult(ok=False, output="", error=_pin_refusal)
        # LOCAL ONLY outside a coding session (v1.394.0), as in ``delegate``.
        if _hp is None and record is not None and _local_only_now():
            _lo = _model_team.local_only_refusal(self.platform, record, agent_name)
            if _lo:
                return ToolResult(ok=False, output="", error=_lo)
        # v1.394.0 review: and its account stays in the caller's group.
        if _hp is None and record is not None:
            _ar = _model_team.account_refusal(self.platform, record)
            if _ar:
                return ToolResult(ok=False, output="", error=_ar)
        # v1.395.0 review: a member NAMED directly runs on an account decision
        # 8's floor allows, in the work's account group, under the pay-per-use
        # limit — or is refused in words before any session exists
        # (``named_account``; ``delegate``'s rule, MIRROR NOTE).
        _member_pin, _member_pin_set = None, False
        # Next leaps 46-b: the look ahead's sentence when it starts on another
        # account of its group (said on the hand-off's start).
        _forecast_note = ""
        if _route is None and record is not None and _model_team.runs_elsewhere(record):
            from ..iron_proxy.pin import current as _current_pin

            _named = await asyncio.to_thread(
                _model_team.named_account, self.platform, record,
                _hp.pin if _hp is not None else _current_pin(),
                scope=str(ctx.session_id or ""), coding=_hp is not None,
            )
            if _named.refusal:
                return ToolResult(ok=False, output="", error=_named.refusal)
            _member_pin, _member_pin_set = _named.pin, True
            _forecast_note = _named.note
        elif _route is not None and _route.pin_set:
            _member_pin, _member_pin_set = _route.pin, True
        # v1.394.0: a member's helper runs on ITS OWN model and account.
        # v1.395.0: on the account the TEAM ROUTER chose, when it chose
        # (review: or ``named_account`` for a member named directly).
        _hp = (
            _helpers.for_member(_hp, self.platform, record, pin=_member_pin)
            if _member_pin_set
            else _helpers.for_member(_hp, self.platform, record)
        )
        # v1.395.0: a ROLE's piece is credited to the member's record for it
        # — only when the member HOLDS that role (``delegate``'s rule).
        # v1.421.0 (Wave 1, A2): a piece handed BY NAME too — ``delegate``'s
        # rule, lock-step (``model_team.piece_role``).
        _record_role, _record_asked = _model_team.piece_role(
            record, asked=_team_role, team=getattr(_hp, "team", None), base_type=base_type,
        )
        if _record_asked == "name" and not _piece:
            _piece = _model_team.piece_key(args.get("piece"), task)
        _child_task = _model_team.review_task(
            _record_role if _record_asked == "role" else "", task
        )
        _helper_options = None
        if _hp is not None:
            provider, model = _hp.provider or provider, _hp.model or model
            project_id = _hp.project_id or project_id
            workspace_root = _hp.folder or workspace_root
            allow_tools, approval_mode = _hp.grants()
            if record is not None:
                approval_mode = approval_mode or (record.approval_mode or "")
            _trust, _trust_reason = _hp.trust()
            _tainted_at = _hp.inherited_tainted_at() or _tainted_at
            origin = _helpers.HELPER_ORIGIN
            _helper_options = _hp.options()

        # C6-A2 (P0): Plain chat turns (and any turn running under
        # ``turn_trust_scope`` without a parent Session row or HelperParent)
        # MUST propagate low trust and taint down into spawned child sessions.
        from ..core.ids import utcnow as _utcnow
        from ..core.trust import (
            TRUST_LOW as _TRUST_LOW,
            current_turn_trust as _current_turn_trust,
            current_turn_trust_reason as _current_turn_trust_reason,
        )

        _chat_low, _chat_tainted = _current_turn_trust()
        if _chat_low or _chat_tainted:
            _trust = _TRUST_LOW
            if not _trust_reason:
                _trust_reason = _current_turn_trust_reason() or (
                    "inherited from a tainted chat turn"
                    if _chat_tainted
                    else "inherited from a low-trust chat turn"
                )
            if _chat_tainted and _tainted_at is None:
                _tainted_at = _utcnow()

        # BOUNDED FAN-OUT (v1.193.0), the same cap `delegate` takes — spawn is
        # the other door onto the identical hazard. Deliberately NOT
        # `spawn_managed`: this caller is blocked awaiting the child, so parking
        # the child behind the session governor deadlocks it (`child_slot`).
        # v1.372.0: plus the session's 3 helper slots in a harness turn.
        async with child_slot(
            self.platform.config,
            child_fanout_key(ctx.agent_run_id, ctx.session_id),
        ), _helpers.helper_slot(_hp):
            child_session = await orch.create_session(
                _child_task,
                base_type,
                provider=provider,
                model=model,
                project_id=project_id,
                workspace_root=workspace_root,
                allow_tools=allow_tools,
                approval_mode=approval_mode,
                max_steps=max_steps,
                # Credit the run to the teammate that actually ran (v1.193.0) —
                # the same stamp `delegate` makes, so attribution survives a
                # dropped or renamed event instead of falling back to the base
                # type. FOLDED FIRST: spawn is called with the BARE slug
                # ("tax-reader") while delegate publishes the roster name
                # ("custom:tax-reader"), and stamping the raw slug would split
                # one teammate's history across two keys — the exact defect
                # canonical_roster_name exists to prevent.
                agent_name=canonical_roster_name(self.platform, agent_name),
                # …and the TRUST posture (v1.298.0 + C6-A2): a low or tainted
                # parent's child inherits both trust and tainted_at.
                trust=_trust,
                trust_reason=_trust_reason,
                tainted_at=_tainted_at,
                # A mission's teammate may ask the user (v1.309.0).
                origin=origin,
                # v1.372.0: a harness turn's local-only helper (only then).
                # Leap 08-c (review 3): a helper of a try a goal's own wake
                # started is part of that try, so its end is quiet as the
                # try's is (``inherited_woke``; passed only then).
                **(
                    {"options": {**(_helper_options or {}), **_woke}}
                    if (_woke := inherited_woke(parent)) or _helper_options
                    else {}
                ),
            )
            # THE CHILD MUST ALWAYS SETTLE — the same guard `delegate` grew in
            # v1.167.0 and tightened in v1.507.1 (C6-A12): the try block begins
            # the moment `child_session` exists, covering `publish_delegation_started`,
            # `_helpers.child_started`, and `_helpers.note_team_piece` so a
            # cancellation or bus error there never leaves `child_session` stuck
            # ACTIVE in the inherited workspace.
            try:
                await publish_delegation_started(
                    self.platform,
                    session_id=ctx.session_id,
                    parent_run_id=ctx.agent_run_id,
                    child_session_id=child_session.id,
                    target=agent_name,
                    task=task,
                    role=_team_role if _route is not None else "",
                    reason=_route.reason if _route is not None else _forecast_note,
                )
                # v1.372.0: the harness row starts following the helper.
                _helpers.child_started(
                    _hp, self.platform, child_session.id,
                    canonical_roster_name(self.platform, agent_name), task,
                )
                # v1.403.0: a piece really started on a worker of the session's team.
                _helpers.note_team_piece(_hp, canonical_roster_name(self.platform, agent_name))
                # v1.307.0: visibly working for its team + streamed to the team
                # root (display only — agents/team.py), exactly as `delegate`.
                with _team.working(
                    self.platform,
                    child_session.id,
                    ctx.session_id,
                    canonical_roster_name(self.platform, agent_name),
                    task,
                ):
                    # Its OWN task (v1.309.0), so Stop on this one child can
                    # cancel exactly it — the same shape as `delegate`.
                    # v1.372.0: created with the turn's account pin armed.
                    # v1.372.0 review: and it works with the SESSION's tools
                    # (``helpers.helper_definition``; unchanged off a turn).
                    # v1.394.0: a member's run is held to its own model
                    # (``model_team.member_scope``) — the same as ``delegate``.
                    # v1.394.0 review: and a non-member started from inside a
                    # member's run steps out of THAT member's hold.
                    # v1.395.0: on the account the TEAM ROUTER chose, when it chose
                    # (review: or ``named_account`` for a member named directly).
                    if _hp is not None:
                        _scope = _model_team.member_scope(self.platform, None)
                    elif _member_pin_set:
                        _scope = _model_team.member_scope(
                            self.platform, record, str(provider or ""), pin=_member_pin
                        )
                    else:
                        _scope = _model_team.member_scope(self.platform, record, str(provider or ""))
                    with _helpers.pinned(_hp), _scope:
                        child_task = asyncio.ensure_future(
                            AgentRuntime(self.platform).run(
                                child_session,
                                _helpers.helper_definition(
                                    _hp, definition, custom=_model_team.helper_is_custom(record)
                                ),
                                parent_id=ctx.agent_run_id,
                            )
                        )
                    _team.bind_task(child_session.id, child_task)
                    run = await child_task
            except asyncio.CancelledError:
                if await user_stopped_child(orch, child_session.id):
                    # The USER stopped this child (v1.309.0), not the caller:
                    # settle it CANCELLED, close the edge, tell the caller.
                    await orch._finalize_cancelled(child_session)
                    await publish_delegation_completed(
                        self.platform,
                        session_id=ctx.session_id,
                        parent_run_id=ctx.agent_run_id,
                        child_run_id=None,
                        child_session_id=child_session.id,
                        target=agent_name,
                        ok=False,
                        result="stopped by the user",
                    )
                    return ToolResult(
                        ok=False,
                        output="",
                        error=stopped_by_user_error(agent_name),
                        data={
                            "agent": agent_name,
                            "dynamic": is_dynamic,
                            "child_session_id": child_session.id,
                            "state": "cancelled",
                        },
                    )
                # A deadline is not the user (v1.288.0) — as in `delegate`.
                by_deadline = tool_deadline_expired()
                await orch._finalize_cancelled(
                    child_session,
                    reason=TIME_LIMIT_REASON if by_deadline else None,
                )
                try:
                    await publish_delegation_completed(
                        self.platform,
                        session_id=ctx.session_id,
                        parent_run_id=ctx.agent_run_id,
                        child_run_id=None,
                        child_session_id=child_session.id,
                        target=agent_name,
                        ok=False,
                        result=TIME_LIMIT_REASON if by_deadline else "cancelled",
                    )
                except Exception:  # noqa: BLE001 - never block the unwind
                    pass
                raise  # the caller's cancellation keeps propagating
            except Exception as exc:  # noqa: BLE001
                from ..providers.failure_words import refusal_reason, run_failure_words

                # v1.378.0 review: a REFUSED child tells its parent so in the
                # run's words (MIRROR NOTE, lock-step: delegate_tool).
                refused = refusal_reason(exc)
                # v1.420.0 (C6.5): every other failure in the run's plain
                # words too; its own text rides ``data.technical`` only.
                try:
                    reason, technical = run_failure_words(
                        exc,
                        manager=getattr(self.platform, "providers", None),
                        provider=str(provider or ""),
                    )
                except Exception:  # noqa: BLE001 — wording only
                    reason, technical = "", ""
                error = (
                    f"spawned agent '{agent_name}' could not finish: {refused or reason}"
                    if (refused or reason)
                    else f"spawned agent '{agent_name}' could not finish."
                )
                await orch._finalize_failed(child_session, exc)
                # v1.395.0 review: a run that RAISED writes no row on the
                # member's record (``delegate``'s rule: the provider, the
                # account, a policy — never the member failing at its role).
                await publish_delegation_completed(
                    self.platform,
                    session_id=ctx.session_id,
                    parent_run_id=ctx.agent_run_id,
                    child_run_id=None,  # the runtime raised before minting one
                    child_session_id=child_session.id,
                    target=agent_name,
                    ok=False,
                    result=error,
                )
                return ToolResult(
                    ok=False,
                    output="",
                    error=error,
                    data={
                        "agent": agent_name,
                        "dynamic": is_dynamic,
                        "child_session_id": child_session.id,
                        "state": "failed",
                        **({"technical": technical} if technical and not refused else {}),
                    },
                )

            # Reflect the run's outcome onto the child session and persist it —
            # the ONE child settle `delegate` uses too (v1.307.0). A child the
            # USER stopped (v1.309.0) settles CANCELLED and the caller is told.
            stopped = await orch.settle_child(child_session, run)
            _team.consume_stop(child_session.id)
            if stopped:
                await publish_delegation_completed(
                    self.platform,
                    session_id=ctx.session_id,
                    parent_run_id=ctx.agent_run_id,
                    child_run_id=run.id,
                    child_session_id=child_session.id,
                    target=agent_name,
                    ok=False,
                    result="stopped by the user",
                )
                return ToolResult(
                    ok=False,
                    output="",
                    error=stopped_by_user_error(agent_name),
                    data={
                        "agent": agent_name,
                        "dynamic": is_dynamic,
                        "child_run_id": run.id,
                        "child_session_id": child_session.id,
                        "state": "cancelled",
                    },
                )

            # Close the learning loop for the child: spawned work teaches the system
            # too (evaluate -> record outcome -> reflect). Best-effort so a learning
            # failure never breaks the spawn.
            try:
                # v1.499.3 review: pure SQLite work, off the event loop; it
                # still lands before the allowance below.
                from .orchestrator import off_loop_settled

                await off_loop_settled(orch._post_run_learning, child_session)
            except Exception:  # noqa: BLE001
                pass
            await orch._post_run_allowance(child_session)

            finished = run.state is AgentState.COMPLETED
            # v1.503.0 (north-star 3.5): the CHECKED result, delegate's own
            # rule (``delegate_tool.settled_hand_off``).
            ok, report, outcome, short_words = settled_hand_off(
                child_session, run, delegation_handle(agent_name, run.id, child_session.id),
            )
            # v1.395.0: the piece's row in the member's record for its role
            # (review: on the model it ran on, and the account it was pinned to).
            await _model_team.note_piece(
                self.platform, record=record, role=_record_role, session_id=child_session.id,
                scope=ctx.session_id, piece=_piece, finished=finished, report=run.result,
                provider=str(provider or ""), model=str(model or ""),
                account=str(getattr(_hp.pin if _hp is not None else _member_pin, "profile_id", "") or ""),
                turn=str(getattr(_hp, "turn", "") or ""), asked=_record_asked,
            )
            await publish_delegation_completed(
                self.platform,
                session_id=ctx.session_id,
                parent_run_id=ctx.agent_run_id,
                child_run_id=run.id,
                child_session_id=child_session.id,
                target=agent_name,
                ok=ok,
                result=run.result,
            )
            return ToolResult(
                ok=ok,
                # The child's address rides in the OUTPUT, not only in `data` —
                # the runtime shows the model `output` and nothing else, so a
                # handle in `data` is a handle the caller can never use.
                output=report,
                error=None if ok else short_words,
                data={
                    "agent": agent_name,
                    "dynamic": is_dynamic,
                    "child_run_id": run.id,
                    "child_session_id": child_session.id,
                    "state": run.state.value,
                    # v1.503.0 (north-star 3.5): the ledger's verdict.
                    "outcome": outcome,
                    "workspace": child_session.workspace_path,
                    # v1.395.0: the role asked for, and why this member took it.
                    **({"role": _team_role, "reason": _route.reason} if _route is not None else {}),
                    # Leap 05-c: the worker stopped at its rule's Limits.
                    **limits_stop_data(child_session),
                },
            )


def agent_management_tools(
    platform, registry: "DynamicAgentRegistry"
) -> list[Tool]:
    """Build the agent-management tool set bound to ``platform`` + ``registry``."""
    return [
        CreateAgentTool(platform, registry),
        ListAgentsTool(platform, registry),
        SpawnAgentTool(platform, registry),
    ]
