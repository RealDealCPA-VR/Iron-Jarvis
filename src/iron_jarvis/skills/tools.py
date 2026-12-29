"""Skill tools (§23 + §19).

Exposes the registry to agents: ``skill_search`` finds relevant skills and
``skill_load`` returns a skill's full instructions so the agent can apply them.
Both wrap a :class:`SkillRegistry` injected via the constructor.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .framework import SkillRegistry

_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _is_mcp_session(ctx: ToolContext) -> bool:
    return str(getattr(ctx, "session_id", "") or "").startswith("mcp:")


def _is_ext_mcp_session(ctx: ToolContext) -> bool:
    return str(getattr(ctx, "session_id", "") or "").startswith("mcp:ext:")


def _wall_may_tell_chunked(
    wall: Any,
    turn: Any,
    cmap: Any,
    *,
    folder: str = "",
    title: str = "",
    text: str = "",
) -> bool:
    full = str(text or "")
    if not wall.may_tell(turn, cmap, folder=folder, title=title, snippet=full[:_WALL_CHUNK_CHARS]):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = _WALL_CHUNK_STEP
    while pos < len(full):
        if not wall.may_tell(
            turn, cmap, folder=folder, title="", snippet=full[pos : pos + _WALL_CHUNK_CHARS]
        ):
            return False
        pos += _WALL_CHUNK_STEP
    return True


def _skill_local_only_allowed(sk: Any, ctx: Any = None, *, turn: Any = None) -> bool:
    """C7-A9 + C8-A3 (P0): A skill marked ``local_only: true`` may be searched
    or loaded only on the owner's own screens or inside an internal turn allowed
    to recall Local-only work. External/outside turns (including ``ext:*`` MCP
    tokens) are always denied regardless of ``egress.local_only_scope``. Fails
    closed if the egress scope or client wall cannot be read."""
    if not bool(getattr(sk, "local_only", False)):
        return True
    if ctx is not None and _is_ext_mcp_session(ctx):
        return False
    if turn is not None and (
        bool(getattr(turn, "outside", False)) or not bool(getattr(turn, "ok", True))
    ):
        return False
    try:
        from ..providers import egress as _egress
        from ..workmap.clients import wall as _wall

        if _wall.on_owner_screen():
            return True
        cur_turn = _wall.current()
        if bool(getattr(cur_turn, "outside", False)) or not bool(getattr(cur_turn, "ok", True)):
            return False
        sc = _egress.current_scope()
        if bool(getattr(sc, "unread", False)):
            return False
        return bool(_egress.may_recall_local_only_chats())
    except Exception:  # noqa: BLE001 — fail closed
        return False


def _skill_dir_hidden_local_only(skill_dir: Any) -> bool:
    """C7-A9 + C8-A3 + C18-A6 (P0): True when ``<skill_dir>/SKILL.md`` is marked
    ``local_only: true`` and the active turn is cloud-bound or outside."""
    try:
        from pathlib import Path

        from .loader import SKILL_FILE, _flag, read_skill_md
        from .saved_scripts import is_link_or_junction

        p = Path(skill_dir)
        if is_link_or_junction(p) or is_link_or_junction(p / SKILL_FILE):
            return True
        if not (p / SKILL_FILE).is_file():
            return False
        meta, _ = read_skill_md(p)
        if not _flag(meta.get("local_only"), False):
            return False
        from ..providers import egress as _egress
        from ..workmap.clients import wall as _wall

        if _wall.on_owner_screen():
            return False
        turn = _wall.current()
        if bool(getattr(turn, "outside", False)) or not bool(getattr(turn, "ok", True)):
            return True
        sc = _egress.current_scope()
        if bool(getattr(sc, "unread", False)):
            return True
        return not bool(_egress.may_recall_local_only_chats())
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _redact_skill_text(text: str) -> str:
    """C7-A9 (P1): Mask secret-shaped values before saving to SKILL.md or scripts."""
    if not text:
        return text
    from ..detections.redact import mask as redact_mask

    return str(redact_mask(text))


def skill_allowed_by_wall(
    sk: Any, turn: Any, cmap: Any, *, check_invocable: bool = True
) -> bool:
    """True iff *sk* may be listed or loaded under Client Wall ``(turn, cmap)``.

    Enforces ``archived_at``, optional ``model_invocable``,
    ``local_only``, ``client_only.may_offer``, and chunked ``wall.may_tell``
    across the skill's folder, slug, name, description, ``when_to_use``, and
    full instructions (blocking client-named skills even when they lack
    explicit ``client:`` frontmatter). Fails closed when ``not turn.ok``.
    """
    from ..workmap.clients import wall
    from .client_only import may_offer

    if getattr(sk, "archived_at", None):
        return False
    if not _skill_local_only_allowed(sk, turn=turn):
        return False
    if check_invocable and not getattr(sk, "model_invocable", True):
        return False
    if not getattr(turn, "ok", False):
        return False
    if not may_offer(sk, turn):
        return False
    raw_slug = str(getattr(sk, "slug", "") or "").strip()
    raw_name = str(getattr(sk, "name", "") or "").strip()
    title = raw_slug or raw_name
    if not title:
        return False
    folder = str(getattr(sk, "dir", "") or "").strip()
    desc = str(getattr(sk, "description", "") or "")
    when_to_use = str(getattr(sk, "when_to_use", "") or "")
    body = str(getattr(sk, "instructions", "") or "")
    combined = "\n".join(p for p in (raw_slug, raw_name, desc, when_to_use, body) if p)
    return _wall_may_tell_chunked(wall, turn, cmap, folder=folder, title=title, text=combined)


def _skill_wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, bool]:
    """Return ``(active, turn, cmap, failed_closed)`` for skill tools.

    Active whenever ``not wall.on_owner_screen()`` and either ``turn.outside``,
    ``turn.owner``, ``turn.spans``, ``not turn.ok``, the call originates over
    ``/mcp``, or the Client Wall map is non-empty (C5-A6). Fails closed if the
    Client Wall map cannot be read. BLOCKING.
    """
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, False
    turn = wall.current()
    is_mcp = _is_mcp_session(ctx)
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
        or is_mcp
    )
    if not getattr(turn, "ok", False):
        return True, turn, client_store.EMPTY_MAP, True
    engine = getattr(ctx, "engine", None)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return False, turn, None, False
            return True, turn, None, True
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        if engine is None and not strict:
            return False, turn, None, False
        return True, turn, None, True
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, False
    return True, turn, cmap, False


class SkillSearchTool(Tool):
    """Find skills relevant to a query (§23)."""

    name = "skill_search"
    description = "Search available skills by topic; returns matching names and descriptions."
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "k": {"type": "integer"},
        },
        "required": ["query"],
    }
    #: v1.372.0: a search of the skill library changes nothing (the IJ
    #: harness arms it in plan mode, whose tools must all be reads).
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args.get("query", ""))
        raw_k = args.get("k", 5)
        try:
            k = 5 if isinstance(raw_k, bool) or raw_k is None else int(raw_k)
        except (TypeError, ValueError):
            k = 5
        k = max(1, min(k, 50))
        is_mcp = _is_mcp_session(ctx)
        is_ext = _is_ext_mcp_session(ctx)
        wall_active, turn, cmap, failed_closed = await asyncio.to_thread(_skill_wall_context, ctx)
        if wall_active and failed_closed:
            return ToolResult(ok=True, output="(no matching skills)", data={"skills": []})

        # Next leaps 19-c: a client's skill is found only inside that
        # client's own folders (``client_only.may_offer``, the turn's wall);
        # looked past, so the ones left out never shorten the answer.
        from .client_only import offered as _offered

        if wall_active:
            if hasattr(self._registry, "list") and callable(self._registry.list):
                all_count = len(self._registry.list() or ())
            elif hasattr(self._registry, "all") and callable(self._registry.all):
                all_count = len(self._registry.all() or ())
            else:
                all_count = k + 20
            pool = self._registry.search(query, max(k + 8, all_count))
            hits = [
                s for s in pool
                if _skill_local_only_allowed(s, ctx) and skill_allowed_by_wall(s, turn, cmap)
            ][:k]
        else:
            hits = [
                s for s in _offered(self._registry.search(query, k + 8))
                if _skill_local_only_allowed(s, ctx)
            ][:k]

        # C3-A2: Never expose workspace project-skill discovery to ext:* tokens
        # or outside-app walls.
        skip_project_discovery = is_ext or bool(getattr(turn, "outside", False))
        folder = "" if skip_project_discovery else str(getattr(ctx, "workspace", "") or "")
        if folder and len(hits) < k:
            # v1.417.0: the session folder's own skills (``skills/native``)
            # are found too — after the library's, never in its place.
            from . import native
            from .framework import SkillRegistry as _Reg

            local = _Reg()
            for s in await asyncio.to_thread(native.project_skills, folder):
                if self._registry.get(s.name) is None:
                    local._skills[s.name] = s
            if wall_active:
                local_count = len(local.list()) if hasattr(local, "list") else 20
                local_hits = [
                    s for s in local.search(query, max(k - len(hits) + 8, local_count))
                    if skill_allowed_by_wall(s, turn, cmap)
                ][: max(0, k - len(hits))]
            else:
                local_hits = [
                    s for s in _offered(local.search(query, k - len(hits) + 8))
                    if _skill_local_only_allowed(s)
                ][: max(0, k - len(hits))]
            hits = hits + local_hits
        # Review (v1.417.0): what the model reads of each hit is the list's
        # own (``native.shown_entry``) — a description from another program's
        # folder or the session folder's own is SCANNED, a flagged name left
        # out. Off the loop (the scan reads the text).
        from . import native as _native

        shown = await asyncio.to_thread(
            lambda: [e for e in (_native.shown_entry(s) for s in hits) if e is not None]
        )
        if is_mcp or bool(getattr(turn, "outside", False)):
            from ..detections.redact import mask as redact_mask

            shown = [(n, str(redact_mask(desc))) for n, desc in shown]
        if not shown:
            return ToolResult(ok=True, output="(no matching skills)", data={"skills": []})
        lines = [f"{n}: {desc}" for n, desc in shown]
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data={"skills": [{"name": n, "description": desc} for n, desc in shown]},
        )


class SkillLoadTool(Tool):
    """Load a skill's instructions by name (§23)."""

    name = "skill_load"
    description = (
        "Load a skill by name and return its full instructions, after a line naming the "
        "skill's base directory (its scripts/ and references/ are there — run and read them "
        "from that folder). args fills the skill's $ARGUMENTS."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "args": {"type": "string", "description": "Optional arguments for the skill ($ARGUMENTS)"},
        },
        "required": ["name"],
    }
    #: v1.372.0: loading a skill returns its text and changes nothing.
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import native

        name = str(args.get("name", "")).strip()
        is_mcp = _is_mcp_session(ctx)
        is_ext = _is_ext_mcp_session(ctx)
        wall_active, turn, cmap, failed_closed = await asyncio.to_thread(_skill_wall_context, ctx)
        if wall_active and failed_closed:
            return ToolResult(ok=False, error=f"unknown skill '{name}'")

        # v1.417.0 (skill parity): the registry's skill, else the session
        # FOLDER's own (``.claude/skills``, ``.agents/skills`` … from its
        # folder up to the repository root — ``skills/native``), else a
        # plugin skill asked for by Claude Code's ``<plugin>:<skill>`` name.
        # C3-A2: Never expose workspace project-skill discovery to ext:* tokens
        # or outside-app walls.
        skip_project_discovery = is_ext or bool(getattr(turn, "outside", False))
        folder = "" if skip_project_discovery else str(getattr(ctx, "workspace", "") or "")
        skill = self._registry.get(name) or await asyncio.to_thread(
            native.find, self._registry, name, folder,
        )
        from .client_only import may_offer as _may_offer

        if skill is None or not _may_offer(skill) or not _skill_local_only_allowed(skill, ctx):
            # Next leaps 19-c + C7-A9: a client's skill outside that client's
            # own folders (or a Local-only skill in a cloud chat) answers
            # exactly as a skill that does not exist.
            return ToolResult(ok=False, error=f"unknown skill '{name}'")
        # C4-A9 (P2): Check Client Wall BEFORE model_invocable so a hidden
        # client-named skill with model_invocable=False never leaks existence,
        # while a public non-client manual-only skill still gives the explicit
        # user-invocable message below.
        if wall_active and not skill_allowed_by_wall(skill, turn, cmap, check_invocable=False):
            return ToolResult(ok=False, error=f"unknown skill '{name}'")
        if not getattr(skill, "model_invocable", True):
            # Claude Code's rule (``disable-model-invocation: true``; Codex's
            # ``allow_implicit_invocation: false``): only the user runs it.
            return ToolResult(
                ok=False,
                error=(
                    f"The skill '{skill.name}' runs only when the user asks for it "
                    f"(they type /{skill.name}); it cannot be loaded by a model."
                ),
            )

        # v1.372.0: the ONE rule ``inject`` and the "/skill" playbook follow
        # (``framework.guarded_instructions``): a skill that did not come from
        # the user (another program's skill folder, a plugin, an agent-made
        # one, a project's own) is scanned for planted instructions before a
        # model reads it; the user's own and the bundled ones come back
        # verbatim. Off the loop (the scan reads the text). v1.417.0: Claude
        # Code's result — the base directory line, then the body with its
        # arguments (``args``) and ``${CLAUDE_SKILL_DIR}`` filled. The skill's
        # ``allowed-tools`` grants nothing: every call it leads to is asked
        # for under Iron Jarvis's own rules.
        # C3-A2: External API tokens (ext:*) never receive local filesystem
        # Base directory paths (or ${CLAUDE_SKILL_DIR} local expansion), and
        # all /mcp / outside skill_load output passes through redact_mask().
        def _render_skill() -> str:
            if is_ext:
                from ..harness.claude_commands import substitute
                from .framework import guarded_instructions

                body = guarded_instructions(
                    skill,
                    event_bus=getattr(ctx, "event_bus", None),
                    session_id=getattr(ctx, "session_id", None),
                    cap=None,
                )
                rendered = substitute(
                    str(body or ""),
                    str(args.get("args") or ""),
                    getattr(skill, "argument_names", ()) or (),
                )
            else:
                rendered = native.invocation_text(
                    skill,
                    str(args.get("args") or ""),
                    event_bus=getattr(ctx, "event_bus", None),
                    session_id=getattr(ctx, "session_id", None),
                    cap=None,
                )
            if is_mcp or bool(getattr(turn, "outside", False)):
                from ..detections.redact import mask as redact_mask

                rendered = str(redact_mask(rendered))
            return rendered

        text = await asyncio.to_thread(_render_skill)
        return ToolResult(
            ok=True,
            output=text,
            data={
                "name": skill.name,
                "description": skill.description,
                "base_dir": "" if is_ext else native.base_dir(skill),
                "examples": skill.examples,
                "scripts": skill.scripts,
                "templates": skill.templates,
            },
        )


#: Next leaps 19-c: ``skill_create`` over a name another client's skill
#: holds. Says neither that a skill has the name nor whose it is.
CREATE_NAME_TAKEN = "nothing was saved: that name cannot be used here. Choose another name"


class SkillCreateTool(Tool):
    """Author a durable skill from the loop (v1.90.0) — how the agent keeps a
    PROVEN solution (a validated formula workflow, a working script) for
    future reuse instead of re-deriving it every time."""

    name = "skill_create"
    description = (
        "SAVE a proven approach as a reusable skill for future conversations: "
        "name + one-line description + full markdown instructions (include "
        "the exact formulas/spec/code that worked and how they were "
        "validated). The skill appears on the Skills page immediately and is "
        "searchable via skill_search. Use after solving something non-obvious "
        "— e.g. a validated financial-statement formula workflow, or the "
        "run_code script that cracked a task. A name the user already has is "
        "refused: change that skill with skill_update instead."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "instructions": {"type": "string", "description": "Full markdown playbook"},
            "script": {
                "type": "string",
                "description": (
                    "Optional. The Python of a tool script that worked (it "
                    "reads with tools.call / tools.map and prints the answer), "
                    "saved WITH the skill so the same code runs next time: "
                    "tool_script(saved=<this skill's name>, params={...}). "
                    "Read what changes between runs (a folder, a month) from "
                    "the `params` dict."
                ),
            },
        },
        "required": ["name", "description", "instructions"],
    }

    def __init__(self, registry: SkillRegistry, config: Any) -> None:
        self._registry = registry
        self._config = config

    def _create_sync(
        self, args: dict[str, Any], session_id: str
    ) -> ToolResult:
        from ..providers import egress as _egress
        from ..workmap.clients import CLIENT_ID_RE, wall as _wall
        from .client_only import hidden_dir
        from .loader import SKILL_FILE, save_skill, slugify
        from .saved_scripts import (
            SCRIPT_DIR,
            SCRIPT_FILE,
            check_code,
            has_link_or_junction_ancestor,
            is_link_or_junction,
            with_run_note,
            write_script,
        )

        skills_root = self._config.home / "skills"
        name = str(args.get("name", ""))
        # C15-A5 (P0): Refuse symlink/junction targets on skill_dir, SKILL.md,
        # and scripts/ BEFORE any filesystem read/write.
        if name.strip():
            cand_dir = skills_root / slugify(name)
            if (
                is_link_or_junction(cand_dir)
                or has_link_or_junction_ancestor(cand_dir, stop_at=skills_root)
                or is_link_or_junction(cand_dir / SKILL_FILE)
            ):
                return ToolResult(
                    ok=False,
                    error="nothing was saved: that skill folder or file is a symbolic link or junction",
                )
        # Next leaps 19-c + C7-A9: check hidden client/Local-only skill name
        # collision BEFORE turn-wall error wording so another client's (or
        # Local-only) skill always answers uniformly as CREATE_NAME_TAKEN
        # (including on ok=False / outside / waiting turns — zero existence oracle).
        if name.strip() and (skills_root / slugify(name) / SKILL_FILE).exists():
            if hidden_dir(skills_root / slugify(name)) or _skill_dir_hidden_local_only(
                skills_root / slugify(name)
            ):
                return ToolResult(ok=False, error=CREATE_NAME_TAKEN)

        # C7-A9 (P1): Inspect Client Wall & Local-only state BEFORE writing.
        client_owner_id: str | None = None
        if not _wall.on_owner_screen():
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return ToolResult(
                    ok=False,
                    error="nothing was saved: the Client Wall could not be verified.",
                )
            if getattr(turn, "outside", False):
                return ToolResult(
                    ok=False,
                    error="nothing was saved: skills cannot be created from another app's turn.",
                )
            if getattr(turn, "spans", False):
                return ToolResult(
                    ok=False,
                    error="nothing was saved: this folder spans multiple clients. Open one client's folder first.",
                )
            owner = getattr(turn, "owner", None)
            if owner is not None:
                raw_owner = str(owner)
                if raw_owner.startswith("client:"):
                    cid = raw_owner[len("client:") :]
                    if not CLIENT_ID_RE.match(cid):
                        return ToolResult(
                            ok=False,
                            error="nothing was saved: the active client owner could not be verified.",
                        )
                    client_owner_id = cid
                else:
                    return ToolResult(
                        ok=False,
                        error=(
                            "nothing was saved: this folder belongs to an unconfirmed client, "
                            "so a reusable skill cannot be saved until the client is confirmed."
                        ),
                    )

        try:
            _sc = _egress.current_scope()
            is_local_only = bool(_sc.on or _sc.unread)
        except Exception:  # noqa: BLE001 — fail closed
            is_local_only = True

        # NEVER A SILENT REPLACE (v1.501.0, north-star 1.10): a skill of the
        # same name (the same folder) is the user's work; ``save_skill`` would
        # overwrite it in place with no earlier version kept. Refused before
        # anything is written, pointing to ``skill_update``, which keeps the
        # version before the change in ``.history``.
        if name.strip() and (skills_root / slugify(name) / SKILL_FILE).exists():
            return ToolResult(
                ok=False,
                error=(
                    f"nothing was saved: a skill named `{name.strip()}` already "
                    "exists. To change it, use skill_update (it keeps the version "
                    "before the change); to keep both, choose another name"
                ),
            )
        # C7-A9 (P1): Mask secrets in description, instructions, and script.
        description = _redact_skill_text(str(args.get("description", "")))
        instructions = _redact_skill_text(str(args.get("instructions", "")))
        # A SAVED SCRIPT (v1.473.0): checked before anything is written, so a
        # script that cannot be saved never leaves a skill that says it has one.
        script = args.get("script")
        script = _redact_skill_text(script) if isinstance(script, str) and script.strip() else ""
        if script:
            problem = check_code(script)
            if problem:
                return ToolResult(ok=False, error=f"nothing was saved: {problem}")
            cand_dir = skills_root / slugify(name)
            script_dir = cand_dir / SCRIPT_DIR
            if (
                is_link_or_junction(script_dir)
                or is_link_or_junction(script_dir / SCRIPT_FILE)
                or is_link_or_junction(script_dir / "run.py")
                or has_link_or_junction_ancestor(script_dir / SCRIPT_FILE, stop_at=skills_root)
            ):
                return ToolResult(
                    ok=False,
                    error="nothing was saved: the skill's scripts folder or script file is a symbolic link or junction",
                )
            instructions = with_run_note(instructions, name.strip())
        # Provenance (v1.297.0): a skill the LOOP CREATES is "agent"-made and
        # remembers the session — the curator's sweep only ever considers
        # agent/proposal skills, never the user's own. ONLY on a new file (an
        # existing slug is refused above since v1.501.0; the check stays for
        # a file that appeared in between, which keeps its provenance).
        provenance: dict[str, Any] = {}
        if not (skills_root / slugify(name) / SKILL_FILE).is_file():
            provenance = {
                "created_by": "agent",
                "created_session": session_id,
            }
            # v1.470.0: a skill made in CHAT was asked for by the user and
            # approved on a card, so it is pinned: the curator's sweep never
            # archives it for sitting unused. It stays "agent"-made (a model
            # wrote the words), so it is still scanned before a model reads it.
            if provenance["created_session"] == "chat":
                provenance["pinned"] = True
        if client_owner_id is not None:
            provenance["client"] = client_owner_id
        if is_local_only:
            provenance["local_only"] = True
        try:
            path = save_skill(
                skills_root,
                name,
                description,
                instructions,
                **provenance,
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        saved_script = ""
        if script:
            try:
                saved_script = str(write_script(skills_root, name, script))
            except (ValueError, OSError) as exc:
                return ToolResult(
                    ok=False,
                    error=f"the skill was saved, but its script was not: {exc}",
                    data={"path": str(path), "name": name.strip()},
                )
        # Live rescan (same repopulate the daemon's /skills endpoints use) so
        # the new skill is searchable in THIS session, not after a restart.
        try:
            self._registry.repopulate(
                self._config.home,
                getattr(self._config, "extra_skill_paths", None),
            )
        except Exception:  # noqa: BLE001 — the file is saved; a rescan hiccup
            pass  # must not fail the creation (next boot picks it up)
        output = f"skill saved: {path}"
        data: dict[str, Any] = {"path": str(path), "name": str(args.get("name", "")).strip()}
        if saved_script:
            output += (
                "\nits script was saved too: run it with tool_script(saved="
                f"\"{data['name']}\", params={{...}})"
            )
            data["script"] = saved_script
        return ToolResult(ok=True, output=output, data=data)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await asyncio.to_thread(
            self._create_sync, args, str(getattr(ctx, "session_id", "") or "")
        )


#: How many earlier versions of a skill an update keeps beside it.
SKILL_HISTORY_KEEP = 20


class SkillUpdateTool(Tool):
    """Change a skill the user already has (v1.473.0). Chat could only make
    a new one; "add a step to my tax skill" had no tool, and `skill_create`
    over the same name replaced the whole text without saying so."""

    name = "skill_update"
    description = (
        "CHANGE a skill the user already has. Give its `name` and only what "
        "changes: `description`, `instructions` (replaces the whole text), "
        "`append` (adds to the end of the text), `script` (replaces its saved "
        "tool script). Only the user's own skills can be changed, never a "
        "built-in one or one that belongs to another program. The version "
        "before the change is kept beside the skill."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The skill to change"},
            "description": {"type": "string"},
            "instructions": {"type": "string", "description": "The whole new text"},
            "append": {"type": "string", "description": "Text added to the end"},
            "script": {"type": "string", "description": "The new saved script (Python)"},
        },
        "required": ["name"],
    }

    def __init__(self, registry: SkillRegistry, config: Any) -> None:
        self._registry = registry
        self._config = config

    def _change(self, args: dict[str, Any]) -> "tuple[str, dict[str, Any], str]":
        """BLOCKING. ``(output, data, error)``."""
        import time

        from .loader import SKILL_FILE, read_skill_md, slugify, write_skill_md
        from .saved_scripts import (
            SCRIPT_DIR, SCRIPT_FILE, check_code, has_script, with_run_note,
            without_run_note, write_script,
        )

        name = str(args.get("name") or "").strip()
        if not name:
            return "", {}, "which skill? Give its name"
        skills_root = self._config.home / "skills"
        skill_dir = skills_root / slugify(name)
        from ..providers import egress as _egress
        from ..workmap.clients import CLIENT_ID_RE, wall as _wall
        from .client_only import hidden_dir, may_offer
        from .saved_scripts import has_link_or_junction_ancestor, is_link_or_junction

        # C18-A6 (P0): Refuse symlinks/junctions BEFORE hidden_dir(),
        # _skill_dir_hidden_local_only(), is_file(), or read_skill_md().
        if (
            is_link_or_junction(skills_root)
            or is_link_or_junction(skill_dir)
            or has_link_or_junction_ancestor(skill_dir, stop_at=skills_root)
            or is_link_or_junction(skill_dir / SKILL_FILE)
        ):
            return "", {}, f"the skill `{name}` is a link, so it was not changed"

        if hidden_dir(skill_dir) or _skill_dir_hidden_local_only(skill_dir):
            # Next leaps 19-c + C7-A9: a client's skill outside that client's
            # own folders (or a Local-only skill in a cloud chat) answers
            # exactly as a skill that is not there (checked BEFORE turn-wall
            # error wording so ok=False / outside / waiting turns never leak an
            # existence oracle).
            return "", {}, f"there is no skill named `{name}` in your skills"

        if not (skill_dir / SKILL_FILE).is_file():
            known = None
            try:
                known = self._registry.get(name)
            except Exception:  # noqa: BLE001
                known = None
            if known is not None and may_offer(known) and _skill_local_only_allowed(known):
                return "", {}, (
                    f"`{name}` is not one of your own skills (it is built in, or "
                    "belongs to another program), so it was not changed. Make a "
                    "skill of your own with skill_create instead"
                )
            return "", {}, f"there is no skill named `{name}` in your skills"

        client_owner_id: str | None = None
        if not _wall.on_owner_screen():
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return "", {}, "nothing was changed: the Client Wall could not be verified."
            if getattr(turn, "outside", False):
                return "", {}, "nothing was changed: skills cannot be changed from another app's turn."
            if getattr(turn, "spans", False):
                return "", {}, "nothing was changed: this folder spans multiple clients."
            owner = getattr(turn, "owner", None)
            if owner is not None:
                raw_owner = str(owner)
                if raw_owner.startswith("client:"):
                    cid = raw_owner[len("client:") :]
                    if not CLIENT_ID_RE.match(cid):
                        return "", {}, "nothing was changed: the active client owner could not be verified."
                    client_owner_id = cid
                else:
                    return "", {}, (
                        "nothing was changed: this folder belongs to an unconfirmed client, "
                        "so skills cannot be changed until the client is confirmed."
                    )
        given = {
            key: _redact_skill_text(str(args.get(key)))
            for key in ("description", "instructions", "append", "script")
            if isinstance(args.get(key), str) and str(args.get(key)).strip()
        }
        if not given:
            return "", {}, (
                "nothing to change: give description, instructions, append or script"
            )
        if "instructions" in given and "append" in given:
            return "", {}, "give `instructions` (the whole text) or `append`, not both"
        if "script" in given:
            problem = check_code(given["script"])
            if problem:
                return "", {}, f"nothing was changed: {problem}"
            script_dir = skill_dir / SCRIPT_DIR
            script_file = script_dir / SCRIPT_FILE
            if (
                is_link_or_junction(script_dir)
                or is_link_or_junction(script_file)
                or has_link_or_junction_ancestor(script_file, stop_at=skill_dir)
            ):
                return "", {}, "nothing was changed: the skill's scripts folder is a link"
        meta, body = read_skill_md(skill_dir)
        if client_owner_id is not None:
            existing_client = str(meta.get("client") or "").strip()
            if existing_client != client_owner_id:
                return "", {}, (
                    f"nothing was changed: `{name}` is a shared skill and cannot be edited "
                    "from inside a client's folder. Create a client-specific skill with "
                    "skill_create instead."
                )
        display = str(meta.get("name") or name)
        text = without_run_note(body)
        if "instructions" in given:
            text = without_run_note(given["instructions"])
        elif "append" in given:
            text = text.rstrip() + "\n\n" + given["append"].strip() + "\n"
        if not text.strip():
            return "", {}, "nothing was changed: a skill needs instructions"
        if (
            is_link_or_junction(skill_dir)
            or has_link_or_junction_ancestor(skill_dir, stop_at=skills_root)
            or is_link_or_junction(skill_dir / SKILL_FILE)
        ):
            return "", {}, "nothing was changed: that skill's folder or file is a link"
        # The version before the change, kept beside the skill.
        history = skill_dir / ".history"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            if is_link_or_junction(history):
                return "", {}, "nothing was changed: the history folder is a link"
            history.mkdir(exist_ok=True)
            (history / f"{stamp}-{SKILL_FILE}").write_bytes(
                (skill_dir / SKILL_FILE).read_bytes()
            )
            old_script = skill_dir / SCRIPT_DIR / SCRIPT_FILE
            if (
                "script" in given
                and not is_link_or_junction(skill_dir / SCRIPT_DIR)
                and not is_link_or_junction(old_script)
                and not has_link_or_junction_ancestor(old_script, stop_at=skill_dir)
                and old_script.is_file()
            ):
                (history / f"{stamp}-{SCRIPT_FILE}").write_bytes(old_script.read_bytes())
            kept = sorted(p for p in history.iterdir() if p.is_file())
            for stale in kept[: max(0, len(kept) - SKILL_HISTORY_KEEP * 2)]:
                stale.unlink()
        except OSError as exc:
            return "", {}, (
                "nothing was changed: the earlier version could not be kept "
                f"({type(exc).__name__})"
            )
        scripted = "script" in given or has_script(skill_dir)
        if scripted:
            text = with_run_note(text, display)
        if "description" in given:
            meta["description"] = given["description"].strip()
        try:
            _sc = _egress.current_scope()
            if _sc.on or _sc.unread:
                meta["local_only"] = True
        except Exception:  # noqa: BLE001 — fail closed
            meta["local_only"] = True
        write_skill_md(skill_dir, meta, text.strip(), skills_root=skills_root)
        changed = [k for k in ("description", "instructions", "append", "script") if k in given]
        if "script" in given:
            write_script(skills_root, name, given["script"])
        try:
            self._registry.repopulate(
                self._config.home, getattr(self._config, "extra_skill_paths", None)
            )
        except Exception:  # noqa: BLE001 — the file is changed; a rescan hiccup
            pass
        words = {
            "description": "its description",
            "instructions": "its instructions",
            "append": "its instructions (text added at the end)",
            "script": "its saved script",
        }
        output = (
            f"skill `{display}` changed: " + ", ".join(words[k] for k in changed)
            + f". The version before is kept in {history}."
        )
        return output, {"path": str(skill_dir), "name": display, "changed": changed}, ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            output, data, error = await asyncio.to_thread(self._change, args)
        except (ValueError, OSError) as exc:
            return ToolResult(ok=False, error=f"the skill could not be changed: {exc}")
        if error:
            return ToolResult(ok=False, error=error)
        return ToolResult(ok=True, output=output, data=data)


def skill_tools(registry: SkillRegistry, config: Any = None) -> list[Tool]:
    """Build the skill tools bound to ``registry`` (§23). With ``config`` the
    set includes ``skill_create`` (needs the home dir + rescan paths)."""
    tools: list[Tool] = [SkillSearchTool(registry), SkillLoadTool(registry)]
    if config is not None:
        tools.append(SkillCreateTool(registry, config))
        tools.append(SkillUpdateTool(registry, config))
    return tools
