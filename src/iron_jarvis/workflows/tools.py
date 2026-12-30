"""Agent-facing workflow tools (§19 tool interface, §24).

``workflow_create`` lets an agent save its *own* workflow definition through the
tool loop. The workflow persists as a
:class:`~iron_jarvis.workflows.models.WorkflowRecord` (via :class:`WorkflowStore`)
so the user sees it in the dashboard and the engine can re-load + run it.

v1.170.0 adds the other two verbs of the module's tool surface:

* ``workflow_list`` — READ-ONLY discovery: name, description, step count, and
  the project each def is pinned to. Without it a model could *save* workflows
  it could never enumerate, so "run my month-end workflow" started from a guess.
* ``workflow_run`` — start a SAVED workflow by name. The stored steps and the
  def's project pin resolve through :meth:`WorkflowStore.load_def` (the ONE
  stored-record -> def seam), the record is created synchronously, and the run
  is driven in the BACKGROUND — the tool loop is never parked behind a
  multi-minute run, mirroring ``POST /workflows/run``.

Each tool is constructed with the assembled ``platform`` (like
:class:`~iron_jarvis.agents.delegate_tool.DelegateTool`) and acts on
``platform.engine``. ``workflow_tools(platform)`` builds them for registration.
"""

from __future__ import annotations

import asyncio
import json as _json
from typing import Any

from ..tools.base import Reversibility, Tool, ToolContext, ToolResult
from .store import WorkflowStore
from .validate import BLOCKS_FOR_MODELS, count_saved, count_steps, steps_words


#: D-09.1: said wherever a For each holds an Agent step (the dashboard's
#: ``EACH_COST_LINE`` in ``components/workflow/blocks.ts`` is the same line).
EACH_COST_LINE = "Each Agent step inside runs once for every item: one model run per item."


def _agent_inside(steps: Any) -> bool:
    for raw in steps if isinstance(steps, list) else []:
        if not isinstance(raw, dict):
            continue
        if str(raw.get("kind") or "agent").strip().lower() == "agent":
            return True
        if _agent_inside(raw.get("steps")) or _agent_inside(raw.get("else_steps")):
            return True
    return False


def each_cost_note(steps: Any) -> str:
    """``". Each Agent step inside …"`` when any For each in *steps* (inside
    blocks too) holds an Agent step; ``""`` otherwise."""
    for raw in steps if isinstance(steps, list) else []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "agent").strip().lower()
        if kind == "for_each" and _agent_inside(raw.get("steps")):
            return ". " + EACH_COST_LINE
        if each_cost_note(raw.get("steps")) or each_cost_note(raw.get("else_steps")):
            return ". " + EACH_COST_LINE
    return ""


def _iter_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_iter_strings(v))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out.extend(_iter_strings(v))
    return out


class _WorkflowWall:
    """C10-A4 (P0): Shared Client Wall + Local-only gate for workflow tools.

    BLOCKING (loads the client wall map); always construct inside
    ``asyncio.to_thread``. Fails closed when ``not turn.ok`` or the client map
    cannot be read.
    """

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.ok = False
        self.unrestricted = False
        self.turn: Any = None
        self.cmap: Any = None
        self.wall: Any = None
        self.enforce_local_only = True
        try:
            from ..providers import egress as _egress
            from ..workmap.clients import store as _cstore
            from ..workmap.clients import wall as _wall

            self.wall = _wall
            if _wall.on_owner_screen():
                self.unrestricted = True
                self.ok = True
                self.enforce_local_only = False
                return
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return
            if getattr(turn, "outside", False):
                turn, cmap = _wall.outside_and_map(engine)
            else:
                loaded = _cstore.load_wall_map(engine)
                cmap = _wall.map_for(turn, loaded)
            if not getattr(turn, "ok", True) or not isinstance(cmap, _cstore.ClientMap):
                return
            self.turn = turn
            self.cmap = cmap
            try:
                self.enforce_local_only = bool(getattr(turn, "outside", False)) or (
                    not bool(_egress.may_recall_local_only_chats())
                )
            except Exception:  # noqa: BLE001 — fail closed
                self.enforce_local_only = True
            self.ok = True
        except Exception:  # noqa: BLE001 — fail closed
            self.ok = False

    def text_ok(self, text: str) -> bool:
        if not self.ok:
            return False
        if self.unrestricted:
            return True
        full = str(text or "")
        if not full.strip():
            return True
        if not self.wall.may_tell(self.turn, self.cmap, folder="", title="", snippet=full[:3500]):
            return False
        if len(full) > 3500:
            pos = 3300
            while pos < len(full):
                if not self.wall.may_tell(
                    self.turn, self.cmap, folder="", title="", snippet=full[pos : pos + 3500]
                ):
                    return False
                pos += 3300
        return True

    def path_text_ok(self, text: str) -> bool:
        """Validate *text* for both client names AND embedded/bare folder paths
        against the active Client Wall (C22-A2)."""
        if not self.ok:
            return False
        if self.unrestricted:
            return True
        full = str(text or "")
        if not full.strip():
            return True
        if "/" in full or "\\" in full:
            if not self.wall.may_tell(self.turn, self.cmap, folder=full):
                return False
            import re as _re

            # Also check any path-like tokens or drive/root paths embedded in prose.
            candidates: list[str] = []
            for m in _re.finditer(r"(?:[A-Za-z]:[/\\]|\\\\|//|/)[^\r\n\"'<>|]+", full):
                seg = m.group(0).strip().rstrip(".,;:)")
                if seg:
                    candidates.append(seg)
            for tok in full.split():
                t = tok.strip(" \t\r\n\"'<>|()[]{}.,;:")
                if ("/" in t or "\\" in t) and t:
                    candidates.append(t)
            for cand in dict.fromkeys(candidates):
                if not self.wall.may_tell(self.turn, self.cmap, folder=cand):
                    return False
        return True

    def project_ok(self, proj: Any) -> bool:
        if not self.ok:
            return False
        if self.unrestricted or proj is None:
            return True
        root = str(getattr(proj, "root", "") or "").strip()
        if root and not self.wall.may_tell(self.turn, self.cmap, folder=root):
            return False
        name = str(getattr(proj, "name", "") or "").strip()
        if name and not self.wall.may_tell(self.turn, self.cmap, folder="", title=name):
            return False
        for attr in ("brief", "instructions"):
            val = str(getattr(proj, attr, "") or "")
            if val and not self.text_ok(val):
                return False
        return True

    def workflow_ok(
        self,
        rec: Any,
        proj: Any = None,
        *,
        has_pin: bool = False,
        allow_local_only_run: bool = False,
    ) -> bool:
        if not self.ok:
            return False
        if self.unrestricted:
            return True
        if self.enforce_local_only and bool(getattr(rec, "local_only", False)):
            # H-1: An owner in an ordinary non-outside chat may explicitly run
            # their own non-walled Local-only workflow by exact name (it runs
            # under local_only_scope(True) and reports fixed non-leaking words).
            # Outside turns, list enumeration, unknown-name hints, and overwrites
            # always withhold Local-only workflows.
            if not (allow_local_only_run and not getattr(self.turn, "outside", False)):
                return False
        folder = str(getattr(rec, "folder", "") or "").strip()
        if folder and not self.wall.may_tell(self.turn, self.cmap, folder=folder):
            return False
        if proj is not None:
            if not self.project_ok(proj):
                return False
        elif has_pin and (
            getattr(self.turn, "outside", False)
            or getattr(self.turn, "owner", None) is not None
            or getattr(self.turn, "spans", False)
        ):
            return False
        wf_name = str(getattr(rec, "name", "") or "")
        wf_desc = str(getattr(rec, "description", "") or "")
        if wf_name and (
            not self.wall.may_tell(self.turn, self.cmap, folder="", title=wf_name)
            or not self.path_text_ok(wf_name)
        ):
            return False
        if wf_desc and (not self.text_ok(wf_desc) or not self.path_text_ok(wf_desc)):
            return False
        try:
            steps = _json.loads(getattr(rec, "steps_json", "") or "[]")
        except (TypeError, ValueError):
            return False
        for s in _iter_strings(steps):
            if not self.text_ok(s) or not self.path_text_ok(s):
                return False
        return True


def _load_projects_map(engine: Any, pin_ids: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not pin_ids or engine is None:
        return out
    from ..core.db import session_scope
    from ..core.models import Project

    with session_scope(engine) as db:
        for pid in pin_ids:
            proj = db.get(Project, pid)
            if proj is not None:
                db.expunge(proj)
                out[pid] = proj
    return out


class WorkflowCreateTool(Tool):
    """Save a named, ordered workflow so it persists and shows in the dashboard."""

    name = "workflow_create"
    description = (
        "Save a reusable workflow that persists (the user sees it in the "
        "dashboard and it can be scheduled/run later). `steps` is an ordered "
        "list; a step's `kind`: agent (default) runs `agent` on `task`; tool "
        "calls `tool` with `args`, no model; ask asks the user `message`; "
        "notify sends it. {{Step}} is an earlier step's result. "
        # Idea 09 (09-a): the two blocks, in the ONE text every door that lets
        # a model write a workflow uses (``validate.BLOCKS_FOR_MODELS``). Kept
        # short: it goes out with every agent step that offers this tool.
        + BLOCKS_FOR_MODELS
        + " Re-using a `name` updates the existing workflow in place (an existing "
        "project pin is KEPT unless you pass `project`). When this task is "
        "grounded in a project, the workflow is pinned to that project "
        "automatically so its runs ground there too; pass `project` (a project "
        "id or exact name) to pin somewhere else explicitly. Returns the saved "
        "workflow name and step count."
    )
    permission_key = "workflow_create"
    # Calm UI redesign S5: Undo removes a new workflow, or restores the steps a
    # re-save replaced (settings.records).
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        # What each field is for is said once, in the
                        # description above (every word here is sent with
                        # every agent step that offers this tool).
                        "name": {"type": "string"},
                        "kind": {"type": "string", "description": "agent|tool|ask|notify|if|for_each|wait_until"},
                        "agent": {"type": "string"},
                        "task": {"type": "string"},
                        "tool": {"type": "string"},
                        "args": {"type": "object"},
                        "message": {"type": "string"},
                        "on_failure": {"type": "string", "description": "halt|retry|skip"},
                        "condition": {"type": "object"},
                        "over": {"type": "object"},
                        "steps": {"type": "array", "items": {"type": "object"}},
                        "else_steps": {"type": "array", "items": {"type": "object"}},
                        "max_items": {"type": "integer", "description": "for_each: default 200"},
                        "parallel": {"type": "integer", "description": "for_each: 1-4 at once"},
                        # Idea 09 (09-c): a Wait until's three fields.
                        "until": {"type": "object"},
                        "timeout_minutes": {"type": "integer", "description": "wait_until: default 43200"},
                        "on_timeout": {"type": "string", "description": "wait_until: fail|continue"},
                    },
                },
            },
            "description": {"type": "string"},
            "project": {
                "type": "string",
                "description": (
                    "optional project to pin the workflow to (project id or "
                    "exact name); when omitted, the current task's own "
                    "project is used, if it has one"
                ),
            },
        },
        "required": ["name", "steps"],
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        from ..settings.records import capture_create_undo

        return await capture_create_undo(self.platform, "workflow", str(args.get("name") or ""))

    def _own_project(self, ctx: ToolContext) -> str | None:
        """The producing task's project: ``ctx.project_id`` when the caller
        resolved one (v1.200.0, chat lanes — getattr-safe for older duck-typed
        contexts), else the Session row's pin, exactly like
        :meth:`ArtifactStore.save` inherits a session's project."""
        pid = getattr(ctx, "project_id", None)
        if pid:
            return str(pid)
        sid = getattr(ctx, "session_id", None)
        if not sid:
            return None
        from ..core.db import session_scope
        from ..core.models import Session as _Session

        with session_scope(self.platform.engine) as db:
            parent = db.get(_Session, sid)
            if parent is not None and parent.project_id:
                return parent.project_id
        return None

    def _resolve_project(
        self, requested: str, *, wf_wall: "_WorkflowWall | None" = None
    ) -> tuple[str | None, str | None]:
        """Resolve an explicit ``project`` arg (id or exact name, name
        case-insensitive) to ``(project_id, error)``. Only projects allowed by
        the active Client Wall are matchable or named in mismatch hints."""
        from sqlmodel import select as _select

        from ..core.db import session_scope
        from ..core.models import Project

        gate = wf_wall if wf_wall is not None else _WorkflowWall(self.platform.engine)
        if not gate.ok:
            return None, "Iron Jarvis could not check project access for this turn."

        with session_scope(self.platform.engine) as db:
            row = db.get(Project, requested)
            if row is not None:
                db.expunge(row)
                if gate.project_ok(row):
                    return row.id, None
            all_rows = list(db.exec(_select(Project)))
            for r in all_rows:
                db.expunge(r)
        rows = [p for p in all_rows if gate.project_ok(p)]
        matches = [
            p for p in rows if (p.name or "").strip().lower() == requested.lower()
        ]
        if len(matches) == 1:
            return matches[0].id, None
        if len(matches) > 1:
            ids = ", ".join(p.id for p in matches[:5])
            return None, (
                f"project name '{requested}' is ambiguous ({len(matches)} "
                f"projects share it): pass the project id instead: {ids}"
            )
        known = [p.name for p in rows if (p.name or "").strip()]
        hint = f"; known projects: {', '.join(known[:10])}" if known else ""
        return None, f"no project matching '{requested}'{hint}"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = args.get("name") or ""
        if not name:
            return ToolResult(ok=False, error="name is required")
        steps = args.get("steps") or []
        # The SAME check the Workflows page makes before it saves, refused in
        # the SAME words (the intelligence plan, release 3): a workflow made
        # in chat that cannot work is refused now, with the reason, instead
        # of failing at its turn. Nothing is saved.
        from .checks import step_problem

        # Off the loop: the check reads what listens on this PC (09-c).
        problem = await asyncio.to_thread(step_problem, steps, self.platform)
        if problem:
            return ToolResult(
                ok=False, error=problem, data={"refused": "step_check", "saved": False}
            )
        requested = str(args.get("project") or "").strip()
        from ..providers.egress import local_only_now

        is_local = local_only_now()

        def _persist_workflow():
            wf_wall = _WorkflowWall(self.platform.engine)
            if not wf_wall.ok:
                return None, None, None, "Iron Jarvis could not check client access for this turn."
            desc = str(args.get("description", "") or "")
            save_folder: str | None = None
            if not wf_wall.unrestricted:
                if getattr(wf_wall.turn, "outside", False):
                    return None, None, None, "cannot save a workflow from an outside turn"
                if getattr(wf_wall.turn, "spans", False):
                    return None, None, None, "cannot save a workflow from a turn that spans multiple clients"
                if name and (
                    not wf_wall.wall.may_tell(wf_wall.turn, wf_wall.cmap, folder="", title=name)
                    or not wf_wall.path_text_ok(name)
                ):
                    return None, None, None, f"cannot save workflow '{name}' from this turn"
                if desc and (not wf_wall.text_ok(desc) or not wf_wall.path_text_ok(desc)):
                    return None, None, None, "cannot save workflow whose description references another client"
                for s in _iter_strings(steps):
                    if not wf_wall.text_ok(s):
                        return None, None, None, "cannot save workflow whose steps reference another client"
                    if not wf_wall.path_text_ok(s):
                        return None, None, None, "cannot save workflow whose steps reference a disallowed folder"
            if requested:
                pid, err = self._resolve_project(requested, wf_wall=wf_wall)
                if err:
                    return None, None, None, err
            else:
                pid = self._own_project(ctx)
                if pid:
                    proj_map = _load_projects_map(self.platform.engine, {pid})
                    if pid in proj_map and not wf_wall.project_ok(proj_map[pid]):
                        return None, None, None, f"no project matching '{pid}'"
            if not wf_wall.unrestricted:
                turn_owner = getattr(wf_wall.turn, "owner", None)
                if turn_owner:
                    ws = str(getattr(ctx, "workspace", "") or "").strip()
                    if ws:
                        ws_owners = wf_wall.wall.owners_of(wf_wall.cmap, folder=ws)
                        if (
                            ws_owners == frozenset({turn_owner})
                            and wf_wall.wall.may_tell(wf_wall.turn, wf_wall.cmap, folder=ws)
                        ):
                            save_folder = ws
                    if not save_folder:
                        client_root = getattr(wf_wall.turn, "client", None)
                        if client_root is not None and getattr(client_root, "folder", ""):
                            save_folder = str(client_root.folder)
                        elif str(turn_owner).startswith("client:"):
                            cid = str(turn_owner).split(":", 1)[1]
                            roots = wf_wall.cmap.roots_of(cid) if hasattr(wf_wall.cmap, "roots_of") else ()
                            if roots and getattr(roots[0], "folder", ""):
                                save_folder = str(roots[0].folder)
                        elif str(turn_owner).startswith("waiting:"):
                            wid = str(turn_owner).split(":", 1)[1]
                            for w in getattr(wf_wall.cmap, "waiting", ()) or ():
                                if str(getattr(w, "client_id", "")) == wid and getattr(w, "homes", ()):
                                    save_folder = str(w.homes[0])
                                    break
                        elif str(turn_owner).startswith("folder:"):
                            fkey = str(turn_owner).split(":", 1)[1]
                            if fkey:
                                save_folder = fkey
                    if not save_folder:
                        proj_bound = False
                        if pid:
                            pmap = _load_projects_map(self.platform.engine, {pid})
                            p_obj = pmap.get(pid)
                            p_root = str(getattr(p_obj, "root", "") or "").strip() if p_obj is not None else ""
                            if p_root and wf_wall.wall.owners_of(wf_wall.cmap, folder=p_root) == frozenset({turn_owner}):
                                proj_bound = True
                        if not proj_bound:
                            return (
                                None,
                                None,
                                None,
                                "cannot save workflow without a verified client folder for this turn",
                            )
            # pid=None flows through as KEEP (v1.200.0 store semantics): a fresh
            # def simply stays unpinned, and a re-save of an already-pinned def by
            # a project-less caller no longer silently unpins it.
            _store = WorkflowStore(self.platform.engine)
            existing = _store.get(name)
            existed = existing is not None
            if existing is not None:
                pins = _store.pins()
                ex_pid = pins.get(existing.name)
                ex_projs = _load_projects_map(self.platform.engine, {ex_pid} if ex_pid else set())
                if not wf_wall.workflow_ok(existing, ex_projs.get(ex_pid) if ex_pid else None, has_pin=bool(ex_pid)):
                    return None, None, None, f"cannot update workflow '{name}' from this turn"
                if not wf_wall.unrestricted and save_folder:
                    ex_folder = str(getattr(existing, "folder", "") or "").strip()
                    if ex_folder and not wf_wall.wall.may_tell(wf_wall.turn, wf_wall.cmap, folder=ex_folder):
                        return None, None, None, f"cannot update workflow '{name}' from this turn"
            # H-1: saved inside Local only work, every run of it is Local only,
            # whoever starts it later (a schedule, a rule, the Run button).
            rec = _store.save(
                name, steps, desc, project_id=pid,
                folder=save_folder,
                local_only=is_local,
            )
            return rec, pid, existed, None

        # DC-P0-6: keep SQLite reads/writes off the asyncio event loop.
        rec, pid, existed, err = await asyncio.to_thread(_persist_workflow)
        if err:
            return ToolResult(ok=False, error=err)
        # 09-b review: THE count (``validate.count_steps``), the steps inside
        # an If or a For each too, as the Workflows page says it.
        n_steps = count_steps(steps)
        data: dict[str, Any] = {"name": rec.name, "steps": n_steps, "id": rec.id}
        try:
            from ..settings.records import create_card

            _card = create_card(
                "workflow", rec.name, steps_words(n_steps), existed=existed
            )
            if _card:
                data["record_change"] = _card
        except Exception:  # noqa: BLE001 — a card never fails the tool
            pass
        note = ""
        if pid:
            data["project_id"] = pid
            note = f", pinned to project {pid}"
        # D-09.1: what a For each with an Agent step inside costs, said here
        # too, as the chat's card and the canvas's panel say it.
        note += each_cost_note(steps)
        return ToolResult(
            ok=True,
            output=f"saved workflow '{rec.name}' with {n_steps} step(s){note}",
            data=data,
        )


class WorkflowListTool(Tool):
    """Read-only discovery of the user's saved workflows (v1.170.0)."""

    name = "workflow_list"
    description = (
        "List the user's saved workflows: each name, description, step count, "
        "and the project it is pinned to (null when unpinned). Read-only — "
        "start one with workflow_run, save one with workflow_create."
    )
    permission_key = "workflow_list"
    reversibility = Reversibility.READONLY
    #: Max entries in the human-readable output (data stays complete).
    OUTPUT_CAP = 50
    input_schema = {"type": "object", "properties": {}}

    def __init__(self, platform) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        def _load():
            wf_wall = _WorkflowWall(self.platform.engine)
            if not wf_wall.ok:
                return [], {}, {}
            store = WorkflowStore(self.platform.engine)
            all_rows = store.list()
            pins = store.pins()
            pin_ids = {pid for pid in pins.values() if pid}
            projs = _load_projects_map(self.platform.engine, pin_ids)
            rows = [
                r
                for r in all_rows
                if wf_wall.workflow_ok(
                    r,
                    projs.get(pins[r.name]) if pins.get(r.name) else None,
                    has_pin=bool(pins.get(r.name)),
                )
            ]
            names = {
                pid: proj.name
                for pid, proj in projs.items()
                if (proj.name or "").strip()
            }
            return rows, pins, names

        rows, pins, names = await asyncio.to_thread(_load)
        entries: list[dict[str, Any]] = []
        for r in rows:
            count = count_saved(r.steps_json)
            pid = pins.get(r.name)
            entries.append(
                {
                    "name": r.name,
                    "description": r.description or "",
                    "steps": count,
                    # The pinned project's name; a DANGLING pin (project since
                    # deleted) honestly falls back to the raw id rather than
                    # pretending the def is unpinned.
                    "project": (names.get(pid) or pid) if pid else None,
                    "project_id": pid or None,
                }
            )
        if not entries:
            output = "No saved workflows yet."
        else:
            # Defs are agent-mintable (workflow_create) and never pruned, so
            # the human-readable text is BOUNDED — a huge catalog must not dump
            # wholesale into the model context. Truncation is REPORTED (the
            # repo rule: a silently short listing reads as complete);
            # data["workflows"] stays complete for _store_as/repl access.
            shown = entries[: self.OUTPUT_CAP]
            lines = [
                f"• {e['name']} — {e['steps']} step(s)"
                + (f", pinned to {e['project']}" if e["project"] else "")
                for e in shown
            ]
            output = f"{len(entries)} saved workflow(s):\n" + "\n".join(lines)
            hidden = len(entries) - len(shown)
            if hidden:
                output += f"\n(+{hidden} more — data carries the full list)"
        return ToolResult(
            ok=True, output=output, data={"workflows": entries, "count": len(entries)}
        )


class WorkflowRunTool(Tool):
    """Start a SAVED workflow by name; the run proceeds in the background."""

    name = "workflow_run"
    description = (
        "Run a SAVED workflow by name. The stored steps and the workflow's "
        "project pin are resolved server-side, the run starts in the "
        "BACKGROUND, and the result carries its run_id (the user watches it "
        "on the Workflows page or in chat). Optional `inputs` ({name: value}) "
        "pre-seed named values steps can reference as {{name}}. Use "
        "workflow_list to see what exists."
    )
    permission_key = "workflow_run"
    # Deliberately NOT declared reversible: a run spawns agent steps whose
    # effects (sends, files, notifications) have their own undo stories.
    input_schema = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "the saved workflow's exact name",
            },
            "inputs": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": (
                    "optional named string values pre-seeded into the run; "
                    "steps reference each as {{name}}"
                ),
            },
        },
        "required": ["name"],
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .engine import UnknownStepKind, WorkflowEngine

        name = str(args.get("name") or "").strip()
        if not name:
            return ToolResult(ok=False, error="name is required")
        def _load_wf():
            wf_wall = _WorkflowWall(self.platform.engine)
            if not wf_wall.ok:
                return None, []
            store = WorkflowStore(self.platform.engine)
            pins = store.pins()
            rec = store.get(name)
            if rec is not None:
                pid = pins.get(rec.name)
                projs = _load_projects_map(self.platform.engine, {pid} if pid else set())
                if wf_wall.workflow_ok(
                    rec,
                    projs.get(pid) if pid else None,
                    has_pin=bool(pid),
                    allow_local_only_run=True,
                ):
                    wf_obj = store.load_def(name)
                    if wf_obj is not None:
                        return wf_obj, []
            all_rows = store.list()
            pin_ids = {p for p in pins.values() if p}
            projs = _load_projects_map(self.platform.engine, pin_ids)
            known_names = [
                r.name
                for r in all_rows
                if wf_wall.workflow_ok(
                    r,
                    projs.get(pins[r.name]) if pins.get(r.name) else None,
                    has_pin=bool(pins.get(r.name)),
                )
            ]
            return None, known_names

        # load_def is the ONE stored-record -> def seam — the project pin
        # rides along for free (the same fix the reflex router got).
        # DC-P0-6: off the asyncio event loop.
        try:
            wf, known = await asyncio.to_thread(_load_wf)
        except UnknownStepKind as exc:
            # Idea 09 (09-a review 4): a stored step of a kind this version
            # does not know says its own sentence, as a rule's start and a
            # schedule's fire do, never "UnknownStepKind: …" from the registry.
            return ToolResult(ok=False, error=str(exc))
        if wf is None:
            if known:
                listed = ", ".join(known[:20])
                more = f" (+{len(known) - 20} more)" if len(known) > 20 else ""
                hint = f"; saved workflows: {listed}{more}"
            else:
                hint = (
                    "; no workflows are saved yet — save one with workflow_create"
                )
            return ToolResult(ok=False, error=f"no saved workflow '{name}'{hint}")
        raw = args.get("inputs")
        inputs: dict[str, str] | None = None
        if raw is not None and not isinstance(raw, dict):
            # A malformed `inputs` (a string, a list, …) must be an HONEST
            # error, not a run silently started WITHOUT its inputs — every
            # {{name}} template would go unresolved and nothing would say why.
            return ToolResult(
                ok=False, error="inputs must be an object of {name: value}"
            )
        if isinstance(raw, dict) and raw:
            inputs = {
                str(k): (v if isinstance(v, str) else _json.dumps(v))
                for k, v in raw.items()
            }
        if inputs:
            # The intelligence plan, release 11: a workflow saved from fixed
            # steps reads plain text only (the run route's own check).
            from ..scheduling.fixed_steps import run_problem

            problem = await asyncio.to_thread(run_problem, self.platform, wf, inputs)
            if problem:
                return ToolResult(ok=False, error=problem)
        # Pass `inputs` ONLY when the caller provided some: with the kwarg
        # absent this is byte-identical to the pre-v1.170.0 engine calls, so
        # input-less runs cannot regress (contract 5 owns the seeding).
        kwargs: dict[str, Any] = {"inputs": inputs} if inputs is not None else {}
        # The SHARED daemon orchestrator when attached (so the cancel route can
        # reach the in-flight step session); None lets the engine build a
        # throwaway one — same split as the scheduler's workflow dispatch.
        engine = WorkflowEngine(self.platform, self.platform.orchestrator)
        # Idea 39 (39-a): run from a chat, its end is reported in that chat.
        from ..agents.chat_delivery import report_chat_for, stamp_when_linked

        # Review: a NEW chat's first turn reads its chat through the turn.
        report_chat = await asyncio.to_thread(report_chat_for, self.platform, ctx)
        try:
            # v1.505.0 (north-star 5.4): the INSERT may wait behind a long
            # writer (Compact, a backup) for SQLite's busy timeout — off the
            # loop, as POST /workflows/run does.
            rec = await asyncio.to_thread(
                lambda: engine.create_record(wf, **kwargs, **({"chat_thread_id": report_chat} if report_chat else {}))
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if not report_chat:
            # Review: the run's end reads its record, so a chat the page names
            # for this turn while it runs is where it reports.
            await stamp_when_linked(self.platform, ctx, "workflow", rec.id)
        task = self._launch(engine.run_record(rec, wf, **kwargs), rec.id)
        if task is None:
            # The managed spawner REFUSED (daemon draining — for a no-session-
            # row workflow id, None never means "parked"). The record was
            # already persisted "running", and unfinished statuses are never
            # pruned — left alone it would spin forever for a run that will
            # never execute. Flip it honestly and tell the model the truth.
            from ..core.ids import utcnow

            detail = "Iron Jarvis is shutting down — the run did not start"
            try:
                outs = _json.loads(rec.outputs_json or "{}")
            except (ValueError, TypeError):
                outs = {}
            outs.setdefault(
                "__launch__",
                {"status": "failed", "summary": detail, "kind": "system"},
            )
            # v1.505.0 (north-star 5.4): through the engine's ordered write,
            # off the loop (never a bare ``to_thread(_update_record)``).
            await engine._persist(
                rec.id, status="failed", outputs=outs, finished_at=utcnow()
            )
            return ToolResult(ok=False, error=detail)
        return ToolResult(
            ok=True,
            output=(
                f"started workflow '{wf.name}' "
                f"({count_steps(wf.steps)} step(s), run {rec.id})"
            ),
            # Contract 2 (v1.170.0): the chat lanes key their `workflow_run`
            # payload off exactly these three fields.
            data={"run_id": rec.id, "workflow": wf.name, "status": "running"},
        )

    def _launch(self, coro: Any, run_id: str) -> Any:
        """Drive the run in the background. Prefer the daemon's managed spawner
        (task registered for cancellation + graceful shutdown — the same path
        ``POST /workflows/run`` takes via ``_spawn_bg``); fall back to a bare
        task for bare-platform embedding (tests, CLI). Returns the task, or
        ``None`` when the managed spawner refused (daemon draining) — the
        caller flips the already-persisted record to ``failed`` and reports
        honestly instead of claiming a run that will never execute."""
        spawn = getattr(self.platform.orchestrator, "spawn_managed", None)
        if callable(spawn):
            return spawn(run_id, coro)
        return asyncio.ensure_future(coro)


def workflow_tools(platform) -> list[Tool]:
    """Build the workflow tools bound to the assembled ``platform``."""
    return [
        WorkflowCreateTool(platform),
        WorkflowListTool(platform),
        WorkflowRunTool(platform),
    ]
