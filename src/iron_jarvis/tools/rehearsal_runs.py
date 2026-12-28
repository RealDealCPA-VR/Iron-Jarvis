"""Leap 06-a: start a rehearsal of a rule or a schedule, and read its report.
Leap 06-b: and of a workflow (``WorkflowEngine`` with the rehearsal on its
run record) or a goal (``GoalEngine.run_iteration(…, rehearsal=)``).

One door for the page (``daemon/routes/rehearsals.py``) and for chat (the
``rehearse`` tool below): :func:`start` runs the subject through ITS OWN door
with the rehearsal on the run (``ReflexRouter.rehearse``,
``platform.rehearse_scheduled``); :func:`report` builds the card from the
ledger's rehearsed rows — the sentence, the counts and every item are counted
from those rows by code, never from the model's closing words; :func:`keep`
stamps ``rehearsed_at`` on the subject; :func:`stop` stops its runs.

Nothing here sends a notice: the person who pressed Rehearse reads the report
where they pressed it (the bell and every destination stay quiet for a
rehearsal's run, ``comm/notifier.is_rehearsal_run``).
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.models import Session, ToolInvocation
from . import rehearsal as R
from .base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .rehearsal_store import RehearsalRecord, RehearsalStore

#: The most items a report lists (the sentence counts them all).
REPORT_ITEMS_MAX = 200
#: A rehearsal still "running" with no run after this long did not start
#: (the daemon stopped before its run was made).
NEVER_STARTED_AFTER = timedelta(minutes=3)

#: Background drivers of schedule rehearsals, by rehearsal id (a strong
#: reference, and what Stop cancels before the run exists).
_DRIVERS: dict[str, "asyncio.Task[Any]"] = {}

_ACTIVE = ("active", "queued")
_KIND_ALIASES = {"rule": "rule", "reflex": "rule", "rules": "rule", "schedule": "schedule", "schedules": "schedule",
                 # Next leaps 19-b: a schedule Iron Jarvis offers (Improvements),
                 # rehearsed through the schedule's own door before it is made.
                 "offer": "offer",
                 # Leap 06-b: a saved workflow and a goal.
                 "workflow": "workflow", "workflows": "workflow", "goal": "goal", "goals": "goal"}
#: The refusal when the kind is not one of these.
UNKNOWN_KIND_WORDS = "Only a rule, a schedule, a workflow or a goal can be rehearsed."
#: The finish a workflow's real run announces (an outgoing webhook may hear it).
_WORKFLOW_FINISH_EVENTS = (
    "workflow.completed", "workflow.step_started", "workflow.step_completed", "workflow.waiting",
)


class RehearsalRefused(Exception):
    """A rehearsal that cannot start, in words for a person (``status`` is
    the HTTP code the route answers with)."""

    def __init__(self, words: str, status: int = 400) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


def _shape_of(kind: str, subject: Any) -> str:
    """What the subject being rehearsed does (``rehearse_first.subject_shape``
    of the object its run is made from), written on its record so Keep it
    can tell an edit since. Pure."""
    from .rehearse_first import subject_shape

    return subject_shape(kind, subject)


def _store(platform: Any) -> RehearsalStore:
    return RehearsalStore(platform.engine)


# --------------------------------------------------------------------------- #
# Finding the subject
# --------------------------------------------------------------------------- #


def _find_rule(platform: Any, ident: str) -> Any:
    store = getattr(platform, "reflex", None)
    if store is None:
        return None
    rule = store.get(ident)
    if rule is not None:
        return rule
    want = " ".join(str(ident or "").split()).lower()
    for r in store.list():
        if " ".join(str(r.name or "").split()).lower() == want:
            return r
    return None


def _find_schedule(platform: Any, ident: str) -> Any:
    sched = getattr(platform, "scheduler", None)
    if sched is None:
        return None
    task = sched.get(ident)
    if task is not None:
        return task
    want = " ".join(str(ident or "").split()).lower()
    for t in sched.list():
        if t.id == ident or " ".join(str(t.name or "").split()).lower() == want:
            return t
    return None


def _find_workflow(platform: Any, ident: str) -> Any:
    """A saved workflow by its name (exactly, then ignoring case and spaces)
    or its id. BLOCKING."""
    from ..workflows.store import WorkflowStore

    store = WorkflowStore(platform.engine)
    found = store.get(ident)
    if found is not None:
        return found
    want = " ".join(str(ident or "").split()).lower()
    for w in store.list():
        if w.id == ident or " ".join(str(w.name or "").split()).lower() == want:
            return w
    return None


def _find_goal(platform: Any, ident: str) -> Any:
    """A goal by its id or its name (ignoring case and spaces). BLOCKING."""
    goals = getattr(platform, "goal_engine", None)
    if goals is None:
        return None
    found = goals.store.get(ident)
    if found is not None:
        return found
    want = " ".join(str(ident or "").split()).lower()
    for g in goals.store.list():
        if " ".join(str(g.name or "").split()).lower() == want:
            return g
    return None


_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300

#: Outbound tools a workflow step cannot run inside a Local-only rehearsal.
_LOCAL_ONLY_BLOCKED_TOOLS = frozenset({
    "web_search",
    "web_fetch",
    "browse",
    "web_action",
    "web_extract",
    "web_look",
    "rest_call",
    "delegate_remote",
    "generate_media",
    "phone_send",
    "send_to_computer",
})


def _rehearsal_wall_state(platform: Any, *, from_tool: bool = False) -> tuple[bool, Any, Any, str]:
    """C9-A6 (P0): Load active Client Wall state for rehearsal lookup/start.
    Fails closed when ``not turn.ok`` or the client map is unreadable. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, ""
    inherited = wall.inherited()
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not (from_tool or inherited is not None or strict):
        return False, turn, None, ""
    if not getattr(turn, "ok", True):
        return (
            True,
            turn,
            client_store.EMPTY_MAP,
            "The Client Wall could not be verified, so no rehearsal was started.",
        )
    engine = getattr(platform, "engine", None)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return False, turn, None, ""
            return (
                True,
                turn,
                None,
                "The Client Wall could not be verified, so no rehearsal was started.",
            )
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        if engine is None and not strict:
            return False, turn, None, ""
        return (
            True,
            turn,
            None,
            "The Client Wall could not be verified, so no rehearsal was started.",
        )
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, ""
    return True, turn, cmap, ""


def _project_root(platform: Any, project_id: Any) -> str:
    pid = str(project_id or "").strip()
    engine = getattr(platform, "engine", None)
    if not pid or engine is None:
        return ""
    try:
        from ..core.models import Project

        with session_scope(engine) as db:
            proj = db.get(Project, pid)
            return str(getattr(proj, "root", "") or "") if proj is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _subject_folders_and_text(platform: Any, kind: str, subject: Any) -> tuple[list[str], str, str]:
    """Return ``(folders, title, text)`` describing a rehearsal subject for
    Client Wall checks. BLOCKING."""
    folders: list[str] = []
    texts: list[str] = []
    title = str(getattr(subject, "name", "") or getattr(subject, "title", "") or "")

    def _add_folder(val: Any) -> None:
        s = str(val or "").strip()
        if s and s not in folders:
            folders.append(s)

    def _add_text(val: Any) -> None:
        s = str(val or "").strip()
        if s:
            texts.append(s)

    _add_text(title)
    _add_folder(getattr(subject, "workspace_root", ""))
    _add_folder(getattr(subject, "folder", ""))
    _add_folder(_project_root(platform, getattr(subject, "project_id", None)))

    if kind == "rule":
        _add_text(getattr(subject, "match", ""))
        _add_text(getattr(subject, "task_template", ""))
        _add_text(getattr(subject, "target", ""))
        decoded = subject.decoded_start() if hasattr(subject, "decoded_start") else {}
        if isinstance(decoded, dict):
            _add_folder(decoded.get("path"))
            _add_text(decoded.get("name"))
    elif kind == "schedule":
        try:
            payload = json.loads(getattr(subject, "payload_json", "") or "{}")
        except (TypeError, ValueError):
            payload = {}
        if isinstance(payload, dict):
            _add_folder(payload.get("workspace_root"))
            _add_folder(payload.get("folder"))
            _add_folder(_project_root(platform, payload.get("project_id")))
            _add_text(payload.get("task"))
            _add_text(payload.get("workflow"))
            _add_text(payload.get("message"))
    elif kind == "workflow":
        _add_text(getattr(subject, "description", ""))
        _add_text(getattr(subject, "steps_json", ""))
    elif kind == "goal":
        _add_text(getattr(subject, "objective", ""))
        _add_text(getattr(subject, "done_when", ""))
    elif kind == "offer":
        _add_text(getattr(subject, "task", ""))
        _add_text(getattr(subject, "words", ""))
        _add_text(getattr(subject, "steps_json", ""))
    return folders, title, "\n".join(texts)


def _wall_allows_subject(platform: Any, kind: str, subject: Any, turn: Any, cmap: Any) -> bool:
    """Fail-closed Client Wall check over every folder and chunked text of
    *subject*. BLOCKING."""
    from ..workmap.clients import wall

    folders, title, full_text = _subject_folders_and_text(platform, kind, subject)
    for fld in folders or [""]:
        if not wall.may_tell(
            turn,
            cmap,
            folder=fld,
            title=title,
            snippet=full_text[:_WALL_CHUNK_CHARS],
        ):
            return False
    # Also run named attribution with folder="" so client names in text are caught
    # even when the subject sits in the current turn's own folder.
    if not wall.may_tell(turn, cmap, folder="", title=title, snippet=full_text[:_WALL_CHUNK_CHARS]):
        return False
    pos = _WALL_CHUNK_STEP
    while pos < len(full_text):
        if not wall.may_tell(turn, cmap, folder="", title="", snippet=full_text[pos : pos + _WALL_CHUNK_CHARS]):
            return False
        pos += _WALL_CHUNK_STEP
    return True


def _subject_is_local_only(platform: Any, kind: str, subject: Any) -> bool:
    """C9-A6 (P0): True when *subject* is marked Local-only or tied to a
    Local-only chat/workflow. Fails closed on corrupt payloads or read errors.
    BLOCKING."""
    from ..providers import egress

    if bool(getattr(subject, "local_only", False)):
        return True
    engine = getattr(platform, "engine", None)
    tid = str(getattr(subject, "chat_thread_id", "") or "").strip()
    if tid and egress.thread_local_only_or_unread(engine, tid):
        return True
    if kind == "schedule":
        try:
            payload = json.loads(getattr(subject, "payload_json", "") or "{}")
            if not isinstance(payload, dict):
                return True
        except (TypeError, ValueError):
            return True
        if payload.get("local_only") is True:
            return True
        ptid = str(payload.get("chat_thread_id") or "").strip()
        if ptid and egress.thread_local_only_or_unread(engine, ptid):
            return True
        if str(getattr(subject, "kind", "") or "") == "workflow":
            wf_name = str(payload.get("workflow") or "").strip()
            if wf_name and engine is not None:
                wf_rec = _find_workflow(platform, wf_name)
                if wf_rec is not None and bool(getattr(wf_rec, "local_only", False)):
                    return True
    elif kind == "rule":
        if str(getattr(subject, "action", "") or "") == "workflow":
            wf_name = str(getattr(subject, "target", "") or "").strip()
            if wf_name and engine is not None:
                wf_rec = _find_workflow(platform, wf_name)
                if wf_rec is not None and bool(getattr(wf_rec, "local_only", False)):
                    return True
    elif kind == "goal":
        try:
            from ..agents import chat_delivery as CD

            target_tid = CD.report_target_of(engine, "goal", getattr(subject, "id", ""))
            if target_tid and egress.thread_local_only_or_unread(engine, target_tid):
                return True
        except Exception:  # noqa: BLE001 — fail closed if report target unreadable
            return True
    return False


def _agent_provider_model(platform: Any, agent_name: str, fallback_provider: str = "", fallback_model: str = "") -> tuple[str, str]:
    """Resolve the (provider, model) an unattended run will use."""
    cfg = getattr(platform, "config", None)
    prov = str(fallback_provider or "").strip()
    mod = str(fallback_model or "").strip()
    aname = str(agent_name or "").strip()
    if aname and not prov:
        reg = getattr(platform, "agents_registry", None)
        rec = reg.get(aname) if reg is not None and hasattr(reg, "get") else None
        if rec is not None:
            prov = str(getattr(rec, "provider", "") or "").strip() or prov
            mod = str(getattr(rec, "model", "") or "").strip() or mod
    if not prov:
        prov = str(getattr(cfg, "default_provider", "") or "").strip()
    if not mod:
        mod = str(getattr(cfg, "default_model", "") or "").strip()
    return prov, mod


def _workflow_stays_local(platform: Any, wf_def: Any) -> tuple[bool, str]:
    """Verify every step in *wf_def* stays on this network under Local only."""
    from ..providers import egress
    from ..providers.failure_words import peer_gone_words

    if wf_def is None:
        return False, "This workflow could not be checked for Local only safety, so it was not rehearsed."

    providers = getattr(platform, "providers", None)
    cfg = getattr(platform, "config", None)

    def _walk(steps: Any) -> tuple[bool, str]:
        for step in steps or ():
            skind = str(getattr(step, "kind", "") or "")
            if skind == "agent":
                prov, mod = _agent_provider_model(
                    platform,
                    str(getattr(step, "agent", "") or ""),
                    str(getattr(step, "provider", "") or ""),
                    str(getattr(step, "model", "") or ""),
                )
                gone = egress.peer_gone_name(prov, providers)
                if gone:
                    return False, f"{peer_gone_words(gone)} So it was not rehearsed."
                if not egress.stays_on_this_network(prov, providers, cfg, model=mod):
                    return (
                        False,
                        f"This chat is Local only and the workflow uses a model outside this network ({prov or 'default'}), so it was not rehearsed.",
                    )
            elif skind == "tool":
                tname = str(getattr(step, "tool", "") or "").strip()
                if tname in _LOCAL_ONLY_BLOCKED_TOOLS or tname.startswith("mcp__"):
                    return (
                        False,
                        f"This chat is Local only and the workflow calls an external tool ({tname}), so it was not rehearsed.",
                    )
            for branch in (getattr(step, "steps", None), getattr(step, "else_steps", None)):
                if branch:
                    ok, why = _walk(branch)
                    if not ok:
                        return False, why
        return True, ""

    return _walk(getattr(wf_def, "steps", None))


def _subject_stays_local(platform: Any, kind: str, subject: Any) -> tuple[bool, str]:
    """C9-A6 (P0): When the active turn is Local only, verify *subject* does
    not call a cloud model or remote host before starting a rehearsal.
    Local-only and pure-local subjects still work in Local-only turns. BLOCKING."""
    from ..providers import egress
    from ..providers.failure_words import peer_gone_words

    providers = getattr(platform, "providers", None)
    cfg = getattr(platform, "config", None)

    if kind == "workflow":
        try:
            from ..workflows.store import WorkflowStore

            wf = WorkflowStore(platform.engine).load_def(subject.name)
        except Exception:  # noqa: BLE001 — fail closed
            return False, "This workflow could not be verified for Local only safety, so it was not rehearsed."
        return _workflow_stays_local(platform, wf)

    if kind == "rule":
        action = str(getattr(subject, "action", "") or "")
        if action == "remote_agent":
            return (
                False,
                "This chat is Local only and that rule sends work to another computer, so it was not rehearsed.",
            )
        if action == "workflow":
            wf_name = str(getattr(subject, "target", "") or "").strip()
            wf_rec = _find_workflow(platform, wf_name) if wf_name else None
            if wf_rec is None:
                return False, "This chat is Local only and that rule's workflow could not be checked, so it was not rehearsed."
            return _subject_stays_local(platform, "workflow", wf_rec)
        if bool(getattr(subject, "local_only", False)) and not str(getattr(subject, "agent_name", "") or "").strip():
            return True, ""
        prov, mod = _agent_provider_model(platform, str(getattr(subject, "agent_name", "") or ""))
        gone = egress.peer_gone_name(prov, providers)
        if gone:
            return False, f"{peer_gone_words(gone)} So it was not rehearsed."
        if not egress.stays_on_this_network(prov, providers, cfg, model=mod):
            return (
                False,
                f"This chat is Local only and that rule runs on a cloud model ({prov or 'default'}), so it was not rehearsed.",
            )
        return True, ""

    if kind == "schedule":
        try:
            payload = json.loads(getattr(subject, "payload_json", "") or "{}")
            if not isinstance(payload, dict):
                return False, "This schedule could not be verified for Local only safety, so it was not rehearsed."
        except (TypeError, ValueError):
            return False, "This schedule could not be verified for Local only safety, so it was not rehearsed."
        if str(getattr(subject, "kind", "") or "") == "workflow":
            wf_name = str(payload.get("workflow") or "").strip()
            wf_rec = _find_workflow(platform, wf_name) if wf_name else None
            if wf_rec is None:
                return False, "This chat is Local only and that schedule's workflow could not be checked, so it was not rehearsed."
            return _subject_stays_local(platform, "workflow", wf_rec)
        if payload.get("local_only") is True and not str(payload.get("provider") or "").strip() and not str(payload.get("agent_name") or "").strip():
            return True, ""
        prov, mod = _agent_provider_model(
            platform,
            str(payload.get("agent_name") or ""),
            str(payload.get("provider") or ""),
            str(payload.get("model") or ""),
        )
        gone = egress.peer_gone_name(prov, providers)
        if gone:
            return False, f"{peer_gone_words(gone)} So it was not rehearsed."
        if not egress.stays_on_this_network(prov, providers, cfg, model=mod):
            return (
                False,
                f"This chat is Local only and that schedule runs on a cloud model ({prov or 'default'}), so it was not rehearsed.",
            )
        return True, ""

    if kind == "goal":
        if bool(getattr(subject, "local_only", False)) and not str(getattr(subject, "agent_name", "") or "").strip():
            return True, ""
        prov, mod = _agent_provider_model(platform, str(getattr(subject, "agent_name", "") or ""))
        gone = egress.peer_gone_name(prov, providers)
        if gone:
            return False, f"{peer_gone_words(gone)} So it was not rehearsed."
        if not egress.stays_on_this_network(prov, providers, cfg, model=mod):
            return (
                False,
                f"This chat is Local only and that goal runs on a cloud model ({prov or 'default'}), so it was not rehearsed.",
            )
        return True, ""

    if kind == "offer":
        from ..scheduling import offers as O

        if getattr(subject, "kind", "") == O.KIND_STEPS:
            try:
                wf = O.workflow_def(subject)
            except Exception:  # noqa: BLE001
                return False, "This offer could not be verified for Local only safety, so it was not rehearsed."
            return _workflow_stays_local(platform, wf)
        prov, mod = _agent_provider_model(
            platform,
            "",
            str(getattr(subject, "provider", "") or ""),
            str(getattr(subject, "model", "") or ""),
        )
        gone = egress.peer_gone_name(prov, providers)
        if gone:
            return False, f"{peer_gone_words(gone)} So it was not rehearsed."
        if not egress.stays_on_this_network(prov, providers, cfg, model=mod):
            return (
                False,
                f"This chat is Local only and that offer runs on a cloud model ({prov or 'default'}), so it was not rehearsed.",
            )
        return True, ""

    return False, "This chat is Local only and that rehearsal could not be verified local, so nothing ran."


def _should_withhold_local_only(*, from_tool: bool) -> bool:
    """True when the active turn is cloud-bound or outside and must not see or
    rehearse Local-only subjects."""
    from ..providers import egress
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False
    inherited = wall.inherited()
    turn = wall.current()
    if not (from_tool or inherited is not None or getattr(turn, "outside", False)):
        return False
    if getattr(turn, "outside", False) or not getattr(turn, "ok", True):
        return True
    try:
        return not bool(egress.may_recall_local_only_chats())
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _subject_visible(
    platform: Any,
    kind: str,
    subject: Any,
    *,
    from_tool: bool = False,
    wall_state: tuple[bool, Any, Any, str] | None = None,
) -> bool:
    """True iff the active turn may see or rehearse *subject* under BOTH Client
    Wall and Local-only withholding rules. BLOCKING."""
    wall_on, turn, cmap, wall_err = (
        wall_state if wall_state is not None else _rehearsal_wall_state(platform, from_tool=from_tool)
    )
    if wall_on:
        if wall_err or cmap is None:
            return False
        if not _wall_allows_subject(platform, kind, subject, turn, cmap):
            return False
    if _should_withhold_local_only(from_tool=from_tool) and _subject_is_local_only(platform, kind, subject):
        return False
    return True


def _names(platform: Any, kind: str, *, from_tool: bool = False) -> list[str]:
    try:
        wall_state = _rehearsal_wall_state(platform, from_tool=from_tool)
        if wall_state[0] and wall_state[3]:
            return []
        if kind == "rule":
            items = [r for r in platform.reflex.list() if r.name]
        elif kind == "workflow":
            from ..workflows.store import WorkflowStore

            items = list(WorkflowStore(platform.engine).list())
        elif kind == "goal":
            items = [g for g in platform.goal_engine.store.list() if g.name]
        else:
            items = list(platform.scheduler.list())
        from ..providers import egress

        local_only_active = False
        if from_tool:
            try:
                local_only_active = bool(egress.local_only_now())
            except Exception:  # noqa: BLE001 — fail closed
                local_only_active = True
        visible = [
            it.name
            for it in items
            if _subject_visible(platform, kind, it, from_tool=from_tool, wall_state=wall_state)
            and (not local_only_active or _subject_stays_local(platform, kind, it)[0])
        ]
        return visible[:20]
    except Exception:  # noqa: BLE001
        return []


_PLURAL_KIND = {"rule": "rules", "schedule": "schedules", "workflow": "workflows", "goal": "goals"}


def _destinations_words(platform: Any, payload: dict) -> str:
    """Where a schedule's result goes (its delivery line), in words, or ""
    when it notifies nobody."""
    if payload.get("notify") is False:
        return ""
    where = destination_names(platform, payload.get("notify_channels"))
    return f"send the result to {where}" if where else ""


def destination_names(platform: Any, names: Any = None) -> str:
    """Where a message goes, in words ("this PC and Slack"): ``names``, or
    every destination the notifier sends to; "" when there is none. Never
    raises. (Leap 06-b: a workflow's notify step in a rehearsal says it.)"""
    if not isinstance(names, list) or not names:
        try:
            names = list(platform.notifier.channels())
        except Exception:  # noqa: BLE001
            names = []
    said = []
    for n in names[:4]:
        n = str(n or "").strip()
        if not n:
            continue
        said.append("this PC" if n.lower() in ("desktop", "this_pc", "this-pc") else n[:1].upper() + n[1:])
    if not said:
        return ""
    return said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]


# --------------------------------------------------------------------------- #
# Start, stop, keep
# --------------------------------------------------------------------------- #


async def start(platform: Any, kind: str, ident: str, *, from_tool: bool = False) -> dict[str, Any]:
    """Start a rehearsal of the rule or schedule ``ident`` (its id or its
    name) and return its report (status ``running``, or already settled for
    a rule that hands work to another computer, or ``failed`` in words).
    Raises :class:`RehearsalRefused` for an unknown kind or subject."""
    from ..providers import egress

    k = _KIND_ALIASES.get(str(kind or "").strip().lower(), "")
    if not k:
        raise RehearsalRefused(UNKNOWN_KIND_WORDS)
    ident = " ".join(str(ident or "").split())
    if k == "offer":
        return await start_offer(platform, ident, from_tool=from_tool)
    if not ident:
        raise RehearsalRefused(f"Say which {k} to rehearse.")
    wall_state = await asyncio.to_thread(_rehearsal_wall_state, platform, from_tool=from_tool)
    if wall_state[0] and wall_state[3]:
        raise RehearsalRefused(wall_state[3], status=403)
    finder = {"rule": _find_rule, "workflow": _find_workflow, "goal": _find_goal}.get(k, _find_schedule)
    subject = await asyncio.to_thread(finder, platform, ident)
    if subject is not None:
        visible = await asyncio.to_thread(
            _subject_visible, platform, k, subject, from_tool=from_tool, wall_state=wall_state
        )
        if not visible:
            subject = None
    if subject is None:
        names = await asyncio.to_thread(_names, platform, k, from_tool=from_tool)
        listed = ", ".join(f"“{n}”" for n in names)
        what = _PLURAL_KIND.get(k, k + "s")
        raise RehearsalRefused(
            f"There is no {k} called “{ident}”." + (f" Your {what}: {listed}." if listed else ""),
            status=404,
        )
    if egress.local_only_now():
        stays_ok, stays_why = await asyncio.to_thread(_subject_stays_local, platform, k, subject)
        if not stays_ok:
            raise RehearsalRefused(stays_why, status=409)
    store = _store(platform)
    if k == "workflow":
        return await _start_workflow(platform, store, subject)
    if k == "goal":
        return await _start_goal(platform, store, subject)
    if k == "rule":
        router = getattr(platform, "reflex_router", None)
        if router is None:
            raise RehearsalRefused("Rules are not running in this copy of Iron Jarvis.", status=409)
        sample = router.sample_for(subject)
        # Idea 31-c (review 3): a sorting file rule rehearses on a real file,
        # one still where it arrived (review 4: read off the loop).
        from ..reflex.router import sort_sample_problem

        why = await asyncio.to_thread(sort_sample_problem, subject, sample)
        if why:
            raise RehearsalRefused(why, status=409)
        rec = await asyncio.to_thread(
            lambda: store.create(kind="rule", subject_id=subject.id, name=subject.name or subject.id, sample=sample,
                                 shape=_shape_of("rule", subject))
        )
        await asyncio.to_thread(record_side_doors, platform, "rule", subject, rec.id)
        res = await router.rehearse(subject, sample, rehearsal=rec.id)
        await asyncio.to_thread(_settle_start, store, rec.id, res)
    else:
        rec = await asyncio.to_thread(
            lambda: store.create(kind="schedule", subject_id=subject.id, name=subject.name, sample={},
                                 shape=_shape_of("schedule", subject))
        )
        rehearse = getattr(platform, "rehearse_scheduled", None)
        if rehearse is None:
            await asyncio.to_thread(
                lambda: store.update(rec.id, status="failed", finished_at=utcnow(),
                                     summary={"error": "Schedules are not running in this copy of Iron Jarvis."})
            )
        else:
            await asyncio.to_thread(record_side_doors, platform, "schedule", subject, rec.id)
            _DRIVERS[rec.id] = asyncio.ensure_future(_drive_schedule(platform, store, rec.id, subject))
    return await asyncio.to_thread(report, platform, rec.id)


def record_side_doors(platform: Any, kind: str, subject: Any, rid: str) -> None:
    """The side doors of a rule's or a schedule's rehearsal, written BEFORE
    its run starts (so a report never grows after it says ready): a TASK
    schedule's delivery line sends nothing, and an outgoing webhook would
    hear a session's task finish (a rule that hands work to another
    computer finishes no task here: no webhook hears it). One helper for
    every rehearsal of them: the person's (:func:`start`) and one on a
    real one (leap 06-c: the router, the scheduler's fire gate). BLOCKING."""
    if kind == "rule":
        if str(getattr(subject, "action", "") or "") == "session":
            _record_webhooks(platform, rid)
        return
    if str(getattr(subject, "kind", "") or "") != "task":
        return
    try:
        payload = json.loads(subject.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    where = _destinations_words(platform, payload if isinstance(payload, dict) else {})
    if where:
        R.record_side_door(platform.engine, session_id=rid, door="schedule_delivery", words=where)
    _record_webhooks(platform, rid)


#: The events a rule's or a schedule's run sends an outgoing webhook when its
#: task finishes (the Webhooks page's "A task finishes").
_FINISH_EVENTS = ("session.completed", "agent.completed")
#: The most webhooks one report lists.
_WEBHOOKS_MAX = 10


async def start_offer(platform: Any, offer_id: str, *, from_tool: bool = False) -> dict[str, Any]:
    """Next leaps 19-b: rehearse a schedule Iron Jarvis OFFERS (Improvements)
    before it exists: the schedule Accept would save (``scheduling/offers.
    task_of``, not saved) runs through the schedule's own door
    (``platform.rehearse_scheduled``) exactly as a kept schedule's rehearsal
    does, with the same side doors, after the same add-time rules Accept
    applies (an account gone or off; Local only work, read again from its
    chats, whose model leaves this network: refused in words, nothing run).
    One rehearsal of an offer runs at a time: a press while one runs, or
    while another press is starting one, gets that one (a conditional write
    claims the offer first). The offer keeps the newest
    rehearsal's id; its report is ``GET /rehearsals/{id}``."""
    from ..providers import egress
    from ..scheduling import offers as O

    oid = " ".join(str(offer_id or "").split())
    if oid.startswith("schedule_offer:"):
        oid = oid.split(":", 1)[1]  # the id suggestion_list shows
    if not oid:
        raise RehearsalRefused("Say which offer to rehearse.")
    wall_state = await asyncio.to_thread(_rehearsal_wall_state, platform, from_tool=from_tool)
    if wall_state[0] and wall_state[3]:
        raise RehearsalRefused(wall_state[3], status=403)
    row = await asyncio.to_thread(O.get, platform.engine, oid)
    if row is not None:
        visible = await asyncio.to_thread(
            _subject_visible, platform, "offer", row, from_tool=from_tool, wall_state=wall_state
        )
        if not visible:
            row = None
    if row is None:
        raise RehearsalRefused("There is no such offer.", status=404)
    if egress.local_only_now():
        stays_ok, stays_why = await asyncio.to_thread(_subject_stays_local, platform, "offer", row)
        if not stays_ok:
            raise RehearsalRefused(stays_why, status=409)
    if row.status != O.WAITING:
        raise RehearsalRefused("This offer was already answered, so it is not rehearsed.", status=409)
    if O.claim_is_live(row.rehearsal_id):
        raise RehearsalRefused("A rehearsal of it is starting. Its report will show here.", status=409)
    if row.rehearsal_id and not row.rehearsal_id.startswith("claim:"):
        before = await asyncio.to_thread(_store(platform).get, row.rehearsal_id)
        if before is not None and before.status == "running":
            return await asyncio.to_thread(report, platform, before.id)
    if row.kind == O.KIND_STEPS:
        return await _start_offer_steps(platform, row)
    rehearse = getattr(platform, "rehearse_scheduled", None)
    if rehearse is None:
        raise RehearsalRefused("Schedules are not running in this copy of Iron Jarvis.", status=409)
    task = await asyncio.to_thread(O.task_of, platform, row)
    try:
        payload = json.loads(task.payload_json or "{}")
        await asyncio.to_thread(O.check, platform, row, task.name, payload)
    except O.OfferRefused as exc:
        raise RehearsalRefused(exc.words, status=exc.status) from None
    # One press at a time (review): the offer's rehearsal is claimed with a
    # conditional write; a press that loses answers the winner's report.
    claim = await asyncio.to_thread(O.claim_rehearsal, platform.engine, row.id, row.rehearsal_id)
    if not claim:
        now = await asyncio.to_thread(O.get, platform.engine, row.id)
        rid = getattr(now, "rehearsal_id", "") or ""
        if rid and not rid.startswith("claim:"):
            return await asyncio.to_thread(report, platform, rid)
        # (a stale claim was taken by the other press, which won)
        raise RehearsalRefused("A rehearsal of it is starting. Its report will show here.", status=409)
    store = _store(platform)
    try:
        rec = await asyncio.to_thread(
            lambda: store.create(kind="offer", subject_id=row.id, name=task.name, sample={})
        )
    except BaseException:
        await asyncio.to_thread(O.set_rehearsal, platform.engine, row.id, row.rehearsal_id)
        raise
    await asyncio.to_thread(O.set_rehearsal, platform.engine, row.id, rec.id)
    where = _destinations_words(platform, payload)
    if where:
        await asyncio.to_thread(
            lambda: R.record_side_door(platform.engine, session_id=rec.id, door="schedule_delivery", words=where)
        )
    await asyncio.to_thread(_record_webhooks, platform, rec.id)
    _DRIVERS[rec.id] = asyncio.ensure_future(_drive_schedule(platform, store, rec.id, task))
    return await asyncio.to_thread(report, platform, rec.id)


async def _start_offer_steps(platform: Any, row: Any) -> dict[str, Any]:
    """The intelligence plan, release 11: rehearse the FIXED STEPS an offer
    would save, before they exist, through the workflow engine's own door
    (06-b): the workflow Accept would save (``scheduling/offers.
    workflow_def``, not saved) runs with this rehearsal on its record, its
    input filled by code exactly as each fire fills it, so every step that
    would change something is held and listed. No model: the steps are tool
    steps. One rehearsal at a time (the offer's claim, as a schedule
    offer's). The offer keeps its id: Accept reads its report."""
    from ..scheduling import fixed_steps as F
    from ..scheduling import offers as O
    from ..workflows.engine import STARTED_BY_PERSON, WorkflowEngine

    claim = await asyncio.to_thread(O.claim_rehearsal, platform.engine, row.id, row.rehearsal_id)
    if not claim:
        now = await asyncio.to_thread(O.get, platform.engine, row.id)
        rid = getattr(now, "rehearsal_id", "") or ""
        if rid and not rid.startswith("claim:"):
            return await asyncio.to_thread(report, platform, rid)
        raise RehearsalRefused("A rehearsal of it is starting. Its report will show here.", status=409)
    store = _store(platform)
    try:
        rec = await asyncio.to_thread(
            lambda: store.create(kind="offer", subject_id=row.id, name=str(row.title or "repeated-task"), sample={})
        )
    except BaseException:
        await asyncio.to_thread(O.set_rehearsal, platform.engine, row.id, row.rehearsal_id)
        raise
    await asyncio.to_thread(O.set_rehearsal, platform.engine, row.id, rec.id)

    def _failed(words: str) -> None:
        store.update(rec.id, status="failed", finished_at=utcnow(), summary={"error": words})

    wf = await asyncio.to_thread(O.workflow_def, row)
    try:
        values = await asyncio.to_thread(F.resolve_inputs, O.inputs_of(row), wf.folder)
    except F.InputMissing as exc:
        await asyncio.to_thread(_failed, _sentence_case(str(exc)))
        return await asyncio.to_thread(report, platform, rec.id)
    engine = WorkflowEngine(platform, getattr(platform, "orchestrator", None))
    try:
        run = await asyncio.to_thread(
            lambda: engine.create_record(wf, values or None, started_by=STARTED_BY_PERSON, rehearsal_id=rec.id)
        )
    except ValueError as exc:
        await asyncio.to_thread(_failed, " ".join(str(exc).split()) or "These steps cannot run.")
        return await asyncio.to_thread(report, platform, rec.id)
    await asyncio.to_thread(lambda: store.update(rec.id, run_id=run.id))
    await asyncio.to_thread(_record_webhooks, platform, rec.id, _WORKFLOW_FINISH_EVENTS, "workflow")
    _DRIVERS[rec.id] = asyncio.ensure_future(
        _drive_workflow(platform, store, rec.id, engine, run, wf, inputs=values or None)
    )
    return await asyncio.to_thread(report, platform, rec.id)


def _record_webhooks(
    platform: Any, rid: str, events: "tuple[str, ...]" = _FINISH_EVENTS, what: str = "task"
) -> None:
    """A SIDE DOOR (``rehearsal.SIDE_DOORS["outbound_webhook"]``): every
    outgoing webhook that would hear the task finish (or, ``what`` workflow,
    any of the workflow's own events) is one rehearsed row, written BEFORE the run so the report never
    grows after it is ready. The delivery itself skips every event of a
    rehearsal's run (``webhooks/outbound.on_event``), and a workflow's
    rehearsal publishes no workflow event at all. BLOCKING. Never raises."""
    hooks = getattr(platform, "outbound_webhooks", None)
    if hooks is None:
        return
    try:
        slugs = list(hooks.subscribed_to(events))[:_WEBHOOKS_MAX]
    except Exception:  # noqa: BLE001
        return
    for slug in slugs:
        said = (
            f"tell another app through the webhook “{slug}” how the workflow's run went"
            if what == "workflow" else
            f"tell another app through the webhook “{slug}” that the {what} finished"
        )
        R.record_side_door(
            platform.engine, session_id=rid, door="outbound_webhook",
            words=said,
            target=slug,
        )


# --------------------------------------------------------------------------- #
# Leap 06-b: a workflow and a goal
# --------------------------------------------------------------------------- #

#: Run statuses of a workflow run that has not ended.
from ..workflows.models import LIVE_RUN_STATUSES as _WORKFLOW_LIVE  # noqa: E402 — 09-c: the ONE list


async def _start_workflow(platform: Any, store: RehearsalStore, subject: Any) -> dict[str, Any]:
    """Rehearse the saved workflow ``subject`` through the workflow engine's
    own door: its run record is made with the rehearsal on it
    (``WorkflowEngine.create_record(…, rehearsal_id=)``), the same checks a
    real run meets refuse it first, and its steps run in the background
    exactly as a real run's would, blocks (If, For each) included. A workflow
    of fixed steps (tools, notify, ask) is rehearsed with no model call."""
    from ..workflows.engine import STARTED_BY_PERSON, WorkflowEngine

    rec = await asyncio.to_thread(
        lambda: store.create(kind="workflow", subject_id=subject.id, name=subject.name, sample={},
                             shape=_shape_of("workflow", subject))
    )

    def _failed(words: str) -> None:
        store.update(rec.id, status="failed", finished_at=utcnow(), summary={"error": words})

    try:
        from ..workflows.store import WorkflowStore

        wf = await asyncio.to_thread(WorkflowStore(platform.engine).load_def, subject.name)
    except ValueError as exc:  # a step of a kind this version does not know
        await asyncio.to_thread(_failed, str(exc) or "This workflow cannot run.")
        return await asyncio.to_thread(report, platform, rec.id)
    if wf is None:
        await asyncio.to_thread(_failed, "The workflow it rehearses is no longer there.")
        return await asyncio.to_thread(report, platform, rec.id)
    engine = WorkflowEngine(platform, getattr(platform, "orchestrator", None))
    try:
        run = await asyncio.to_thread(
            lambda: engine.create_record(wf, started_by=STARTED_BY_PERSON, rehearsal_id=rec.id)
        )
    except ValueError as exc:  # no steps, a block that cannot run: the real run's own refusal
        await asyncio.to_thread(_failed, " ".join(str(exc).split()) or "This workflow cannot run.")
        return await asyncio.to_thread(report, platform, rec.id)
    await asyncio.to_thread(lambda: store.update(rec.id, run_id=run.id))
    events = _WORKFLOW_FINISH_EVENTS + (_FINISH_EVENTS if any(_has_agent_step(s) for s in wf.steps) else ())
    await asyncio.to_thread(_record_webhooks, platform, rec.id, events, "workflow")
    _DRIVERS[rec.id] = asyncio.ensure_future(_drive_workflow(platform, store, rec.id, engine, run, wf))
    return await asyncio.to_thread(report, platform, rec.id)


def _has_agent_step(step: Any) -> bool:
    if getattr(step, "kind", "") == "agent":
        return True
    return any(_has_agent_step(s) for s in [*(getattr(step, "steps", None) or []),
                                             *(getattr(step, "else_steps", None) or [])])


def _end_workflow_run(platform: Any, run_id: str) -> None:
    """A stopped rehearsal's workflow run ends ``cancelled`` (never left
    "running"). BLOCKING. Never raises."""
    try:
        from ..workflows.models import WorkflowRunRecord

        with session_scope(platform.engine) as db:
            row = db.get(WorkflowRunRecord, run_id)
            if row is not None and row.status in _WORKFLOW_LIVE:
                row.status = "cancelled"
                row.current_session_id = None
                row.finished_at = row.finished_at or utcnow()
                db.add(row)
                db.commit()
    except Exception:  # noqa: BLE001
        pass


async def _drive_workflow(
    platform: Any, store: RehearsalStore, rid: str, engine: Any, run: Any, wf: Any,
    inputs: "dict[str, str] | None" = None,
) -> None:
    """The workflow's rehearsal, run in the background. Its run record
    settles the report (:func:`_settle_workflow`). A Stop cancels this task;
    the run then ends Stopped. ``inputs`` (release 11): the run's inputs, as
    its record was made with them."""
    try:
        if inputs:
            await engine.run_record(run, wf, inputs=inputs)
        else:
            await engine.run_record(run, wf)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(_end_workflow_run, platform, run.id))
        await asyncio.shield(asyncio.to_thread(
            lambda: store.update(rid, status="stopped", finished_at=utcnow())
        ))
        raise
    except Exception:  # noqa: BLE001 — a step that raises is a failed step
        await asyncio.to_thread(
            lambda: store.update(rid, status="failed", finished_at=utcnow(),
                                 summary={"error": "The rehearsal stopped with an error."})
        )
    finally:
        _DRIVERS.pop(rid, None)


def _settle_workflow(platform: Any, store: RehearsalStore, rec: RehearsalRecord) -> RehearsalRecord:
    """A workflow's rehearsal settles from its RUN RECORD: finished →
    ``ready`` (a step that failed and was gone past is said in ``detail``),
    a step that stopped it → ``failed`` with that step's own words, cancelled
    → ``stopped``. A run left unfinished with no driver (Iron Jarvis
    restarted) → ``failed``. BLOCKING."""
    from ..workflows.models import WorkflowRunRecord
    from ..workflows.step_outcome import step_failures

    if rec.id in _DRIVERS:
        return rec
    run = None
    if rec.run_id:
        with session_scope(platform.engine) as db:
            run = db.get(WorkflowRunRecord, rec.run_id)
            if run is not None:
                db.expunge(run)
    if run is None:
        if rec.created_at and utcnow().replace(tzinfo=None) - rec.created_at.replace(tzinfo=None) > NEVER_STARTED_AFTER:
            return store.update(rec.id, status="failed", finished_at=utcnow(),
                                summary={"error": "The rehearsal did not start."}) or rec
        return rec
    status = str(run.status or "")
    if status == "cancelled":
        return store.update(rec.id, status="stopped", finished_at=utcnow()) or rec
    if status in _WORKFLOW_LIVE or status == "interrupted":
        return store.update(rec.id, status="failed", finished_at=utcnow(), summary={
            "error": "The rehearsal stopped before it finished, when Iron Jarvis restarted."
        }) or rec
    try:
        steps = [str(s.get("name") or "") for s in json.loads(run.steps_json or "[]") if isinstance(s, dict)]
        outputs = json.loads(run.outputs_json or "{}")
    except (TypeError, ValueError):
        steps, outputs = [], {}
    halted, skipped = step_failures(steps, outputs if isinstance(outputs, dict) else {})
    if status == "failed":
        if halted is not None:
            words = f"The step “{halted[0]}” failed: {halted[1].get('summary') or 'it failed'}"
        else:
            words = "Its run could not finish."
        return store.update(rec.id, status="failed", finished_at=utcnow(), summary={"error": words}) or rec
    detail = ""
    if skipped:
        names = ", ".join(f"“{n}”" for n, _ in skipped[:5])
        detail = f"These steps failed and the run went on past them: {names}"
    return store.update(rec.id, status="ready", finished_at=utcnow(), summary={"detail": detail}) or rec


async def _start_goal(platform: Any, store: RehearsalStore, goal: Any) -> dict[str, Any]:
    """Rehearse one try of the goal ``goal`` (``GoalEngine.run_iteration(…,
    rehearsal=)``) in the background: its books are not touched."""
    engine = getattr(platform, "goal_engine", None)
    rec = await asyncio.to_thread(
        lambda: store.create(kind="goal", subject_id=goal.id, name=goal.name or goal.id, sample={},
                             shape=_shape_of("goal", goal))
    )
    if engine is None:
        await asyncio.to_thread(
            lambda: store.update(rec.id, status="failed", finished_at=utcnow(),
                                 summary={"error": "Goals are not running in this copy of Iron Jarvis."})
        )
        return await asyncio.to_thread(report, platform, rec.id)
    # A side door: an outgoing webhook would hear the try's run finish.
    await asyncio.to_thread(_record_webhooks, platform, rec.id)

    async def _one_try() -> dict[str, Any]:
        res = await engine.run_iteration(goal.id, rehearsal=rec.id)
        sid = str(res.get("session_id") or "")
        if res.get("refused"):
            reason = " ".join(str(res.get("reason") or "").split())
            return {"ok": False, "session_id": "", "error": f"A real try would not run: {reason}".rstrip(": ")}
        if not sid:
            return {"ok": False, "session_id": "", "error": str(res.get("reason") or "It could not run.")}
        return {"ok": True, "session_id": sid, "detail": ""}

    _DRIVERS[rec.id] = asyncio.ensure_future(_drive(store, rec.id, _one_try()))
    return await asyncio.to_thread(report, platform, rec.id)


def renew_in(engine: Any, options: dict[str, Any]) -> str:
    """Run again, or a follow-up, of a REHEARSAL's run (``options`` are the
    new run's, copied from the old one's): the new run is a NEW rehearsal of
    the same subject, with its own record and so its own report. It never
    joins the old one: a report the user read or kept never changes under
    them. The new run stays a rehearsal (the safe direction): even when no
    record can be written it gets a fresh id. Returns the new id ("" when
    the old run was no rehearsal). BLOCKING."""
    old = str(options.get(R.REHEARSAL_OPTION) or "").strip() if isinstance(options, dict) else ""
    if not old:
        return ""
    try:
        fresh = RehearsalStore(engine).renew(old).id
    except Exception:  # noqa: BLE001 — still a rehearsal, never the old report
        from ..core.ids import new_id

        fresh = new_id("reh")
    options[R.REHEARSAL_OPTION] = fresh
    return fresh


def _settle_start(store: RehearsalStore, rid: str, res: dict[str, Any]) -> None:
    if not res.get("ok"):
        store.update(rid, status="failed", finished_at=utcnow(),
                     summary={"error": str(res.get("error") or "It could not start.")})
        return
    sid = str(res.get("session_id") or "")
    if sid:
        store.update(rid, session_ids=[sid])
        return
    # Nothing to run (a hand-off to another computer is one rehearsed row).
    store.update(rid, status="ready", finished_at=utcnow(), summary={"detail": ""})


async def _drive_schedule(platform: Any, store: RehearsalStore, rid: str, task: Any) -> None:
    """The schedule's rehearsal, run in the background (its fire awaits the
    run); its result settles the record. A Stop cancels this task."""
    await _drive(store, rid, platform.rehearse_scheduled(task, rid))


async def _drive(store: RehearsalStore, rid: str, work: Any) -> None:
    """Await ``work`` (``{"ok", "session_id", "detail"}`` or ``{"ok": False,
    "error"}``) in the background; its result settles the record (a run it
    started settles the report when it ends). A Stop cancels this task."""
    try:
        res = await work
        sid = str(res.get("session_id") or "")
        if sid:
            await asyncio.to_thread(lambda: store.update(rid, session_ids=[sid]))
        if not res.get("ok"):
            await asyncio.to_thread(
                lambda: store.update(rid, status="failed", finished_at=utcnow(),
                                     summary={"error": str(res.get("error") or "It could not run.")})
            )
        elif not sid:
            await asyncio.to_thread(
                lambda: store.update(rid, status="ready", finished_at=utcnow(),
                                     summary={"detail": str(res.get("detail") or "")})
            )
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(
            lambda: store.update(rid, status="stopped", finished_at=utcnow())
        ))
        raise
    except Exception:  # noqa: BLE001 — a step that raises is a failed step
        await asyncio.to_thread(
            lambda: store.update(rid, status="failed", finished_at=utcnow(),
                                 summary={"error": "The rehearsal stopped with an error."})
        )
    finally:
        _DRIVERS.pop(rid, None)


async def stop(platform: Any, rehearsal_id: str) -> dict[str, Any]:
    """Stop a running rehearsal: its runs are cancelled (they changed
    nothing), and the record says Stopped."""
    store = _store(platform)
    rec = await asyncio.to_thread(store.get, rehearsal_id)
    if rec is None:
        raise RehearsalRefused("There is no such rehearsal.", status=404)
    if rec.status == "running":
        orch = getattr(platform, "orchestrator", None)
        for sid, status in await asyncio.to_thread(_session_states, platform, rec):
            if status in _ACTIVE and orch is not None:
                try:
                    await asyncio.to_thread(orch.cancel_session, sid)
                except (KeyError, ValueError):
                    pass
        driver = _DRIVERS.get(rec.id)
        if driver is not None and not driver.done():
            driver.cancel()
        await asyncio.to_thread(lambda: store.update(rec.id, status="stopped", finished_at=utcnow()))
    return await asyncio.to_thread(report, platform, rec.id)


async def keep(platform: Any, rehearsal_id: str) -> dict[str, Any]:
    """Keep it: the user read the report and keeps the rule or schedule as
    it is — ``rehearsed_at`` is stamped on it. Only a finished report can be
    kept."""
    store = _store(platform)
    rec = await asyncio.to_thread(store.get, rehearsal_id)
    if rec is None:
        raise RehearsalRefused("There is no such rehearsal.", status=404)
    if rec.subject_kind == "offer":
        # 19-b: an offered schedule does not exist yet; Accept makes it.
        raise RehearsalRefused("This schedule is only offered so far. Accept it on Improvements to make it.",
                               status=409)
    view = await asyncio.to_thread(report, platform, rec.id)
    if view["status"] != "ready":
        raise RehearsalRefused("Only a finished rehearsal can be kept.", status=409)
    if rec.subject_kind == "rule":
        # Leap 05-c: Keep it approves what THIS rehearsal showed; a rule that
        # changed since (what it does, what starts it, where it works) keeps
        # nothing, and is not stamped as rehearsed either.
        from ..reflex import limits as _limits

        rule = await asyncio.to_thread(platform.reflex.get, rec.subject_id)
        if rule is not None and str(rule.action or "") == "session" and not await asyncio.to_thread(
            _limits.unchanged, platform, rec, rule
        ):
            raise RehearsalRefused(_limits.STALE_WORDS, status=409)
    from . import rehearse_first as RF

    # Leap 06-c (review): Keep it approves what THIS rehearsal showed, for
    # every kind and every rule action: a subject that changed since (a
    # schedule's task, a rule's what-it-does, a workflow's steps) keeps
    # nothing, is not stamped, and never goes live. Asked first, read-only
    # (so nothing is written for a stale one), then again inside the ONE
    # locked transaction that stamps it and makes it live
    # (``rehearse_first.keep_subject``).
    what = rec.subject_kind if rec.subject_kind in ("rule", "workflow", "goal") else "schedule"
    now_shape = await asyncio.to_thread(RF.current_shape, platform.engine, rec.subject_kind, rec.subject_id)
    if now_shape is None:
        raise RehearsalRefused(f"The {what} it rehearsed is no longer there.", status=404)
    waits = RF.LIVE
    if rec.subject_kind in RF.KINDS:
        waits = await asyncio.to_thread(RF.stored_mode, platform.engine, rec.subject_kind, rec.subject_id)
    said = str(getattr(rec, "subject_shape", "") or "")
    if (said and said != now_shape) or (not said and waits not in (None, RF.LIVE)):
        raise RehearsalRefused(RF.stale_words(rec.subject_kind), status=409)
    kept_limits = None
    if rec.subject_kind == "rule":
        # Leap 05-c: Keep it on a rule's rehearsal writes its LIMITS from
        # what this rehearsal listed: the folders it may write in and an OK
        # for each step that would have asked (``reflex/limits.keep``),
        # BEFORE it can go live (a real signal never runs without them).
        from ..reflex import limits as _limits

        kept_limits = await asyncio.to_thread(_limits.keep, platform, rec, rec.subject_id)
    also = ""
    if kept_limits and kept_limits.get("pinned_root"):
        # Keep it pinned the rule's folder itself: that change is its own.
        from types import SimpleNamespace

        from ..reflex import limits as _limits

        rule_then = await asyncio.to_thread(platform.reflex.get, rec.subject_id)
        if rule_then is not None:
            # Accepted only when, without that folder, it is still what the
            # rehearsal showed (an edit's change of anything is not).
            fields = {k: getattr(rule_then, k, None) for k in _limits.LIMITS_FIELDS}
            fields["workspace_root"] = ""
            if said and _limits.shape(SimpleNamespace(**fields)) == said:
                also = _limits.shape_pinned(SimpleNamespace(**fields), kept_limits["pinned_root"])
    when = utcnow()
    got = await asyncio.to_thread(lambda: RF.keep_subject(platform.engine, rec, when, also=also))
    if got["status"] != "ok":
        if kept_limits:
            # An edit landed between the check and the keep: the Limits
            # just written are for a rehearsal of what it no longer does.
            await asyncio.to_thread(_drop_limits, platform, rec.subject_id, kept_limits)
        if got["status"] == "gone":
            raise RehearsalRefused(f"The {what} it rehearsed is no longer there.", status=404)
        raise RehearsalRefused(RF.stale_words(rec.subject_kind), status=409)
    await asyncio.to_thread(lambda: store.update(rec.id, kept_at=when))
    live_words = ""
    if rec.subject_kind in RF.KINDS and got.get("previous") not in (None, RF.LIVE):
        # Leap 06-c: Keep it is the yes. A rule, schedule or goal Jarvis made
        # in chat that waited to be kept runs for real from now on (a goal's
        # first try starts; a one-time schedule whose time went by runs now).
        went = await RF.went_live(platform, rec.subject_kind, rec.subject_id, got.get("previous"))
        live_words = " ".join(w for w in (RF.RUNS_FOR_REAL_WORDS + ".", str(went.get("words") or "")) if w)
    view = await asyncio.to_thread(report, platform, rec.id)
    if live_words:
        view["live_words"] = live_words
    return view


def _drop_limits(platform: Any, rule_id: str, kept: dict[str, Any]) -> None:
    """Take back the Limits a refused Keep it just wrote (their OKs are
    revoked). Only when they are still the ones it wrote. Never raises."""
    try:
        from ..reflex import limits as _limits
        from ..reflex.models import ReflexRule

        grants = getattr(platform, "grants", None)
        if grants is not None:
            _limits.drop_kept_grants(grants, kept.get("grants") or [])
        with session_scope(platform.engine) as db:
            row = db.get(ReflexRule, rule_id)
            if row is not None and _limits.decoded(row).get("rehearsal_id") == kept.get("rehearsal_id"):
                row.limits_json = ""
                pinned = str(kept.get("pinned_root") or "")
                if pinned and str(row.workspace_root or "") == pinned:
                    row.workspace_root = ""
                db.add(row)
                db.commit()
    except Exception:  # noqa: BLE001
        from ..core.logging import get_logger

        get_logger(__name__).warning(
            "rule %s: the Limits of a refused Keep it could not be taken back", rule_id, exc_info=True)


#: A finished report not kept yet is offered again on its page for this
#: long (a running one always is), so a reload or a second Rehearse never
#: loses it.
REOPEN_FOR = timedelta(hours=1)
#: The most reports a page is offered again.
REOPEN_MAX = 5


def open_reports(platform: Any, kind: str) -> list[dict[str, Any]]:
    """The reports of ``kind`` (rule or schedule) still worth showing on its
    page: for each subject its NEWEST rehearsal, when it is still running, or
    finished within :data:`REOPEN_FOR` and not kept. Newest first, at most
    :data:`REOPEN_MAX`. BLOCKING. Raises :class:`RehearsalRefused` for an
    unknown kind."""
    k = _KIND_ALIASES.get(str(kind or "").strip().lower(), "")
    if not k:
        raise RehearsalRefused(UNKNOWN_KIND_WORDS)
    since = utcnow().replace(tzinfo=None) - REOPEN_FOR
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in _store(platform).newest(k):
        if rec.subject_id in seen:
            continue
        seen.add(rec.subject_id)
        ended = rec.finished_at.replace(tzinfo=None) if rec.finished_at else None
        # Leap 06-c: a rehearsal on a real one whose subject still waits to
        # be kept is offered however old it is (its Keep it is the yes).
        waits = (
            getattr(rec, "origin", "") == "next" and rec.status == "ready" and not rec.kept_at
            and _still_waits(platform, k, rec.subject_id)
        )
        if waits:
            ended = None
        if rec.status != "running" and (
            rec.status != "ready" or rec.kept_at or (ended is not None and ended < since)
        ):
            # Review 6: a finished report that is kept, old or not ready is
            # never offered, so its card (a read of the run table and the
            # ledger) is not built. Only a running one can still settle.
            continue
        view = report(platform, rec.id)
        recent = view["status"] == "ready" and not view["kept_at"] and (ended is None or ended >= since)
        if view["status"] == "running" or recent:
            out.append(view)
        if len(out) >= REOPEN_MAX:
            break
    return out


def _still_waits(platform: Any, kind: str, subject_id: str) -> bool:
    """Leap 06-c: does this rule or schedule still wait to be kept? BLOCKING;
    never raises (unsure: no)."""
    if kind not in ("rule", "schedule"):
        return False
    try:
        from . import rehearse_first as RF

        return RF.stored_mode(platform.engine, kind, subject_id) not in (None, RF.LIVE)
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# The report, from the ledger
# --------------------------------------------------------------------------- #


def sessions_of(platform: Any, rec: RehearsalRecord) -> list[str]:
    """Every run of this rehearsal: the ones it started and every helper's
    run that inherited it (found by its own options). BLOCKING."""
    out = list(RehearsalStore.sessions(rec))
    needle = f'"{R.REHEARSAL_OPTION}": "{rec.id}"'
    try:
        with session_scope(platform.engine) as db:
            rows = db.exec(
                select(Session.id).where(Session.options_json.contains(needle, autoescape=True))  # type: ignore[union-attr]
            ).all()
        for sid in rows:
            sid = sid if isinstance(sid, str) else sid[0]
            if sid not in out:
                out.append(sid)
    except Exception:  # noqa: BLE001 — the started runs still answer
        pass
    return out


def _session_states(platform: Any, rec: RehearsalRecord) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    with session_scope(platform.engine) as db:
        for sid in sessions_of(platform, rec):
            row = db.get(Session, sid)
            if row is not None:
                out.append((sid, str(getattr(row.status, "value", row.status) or "")))
    return out


def _settle(platform: Any, store: RehearsalStore, rec: RehearsalRecord) -> RehearsalRecord:
    """A running rehearsal whose runs have all ended settles: ``ready``,
    ``failed`` (one failed: its own words) or ``stopped``. BLOCKING."""
    if rec.status != "running":
        return rec
    if rec.subject_kind == "workflow" or (rec.subject_kind == "offer" and rec.run_id):
        # Release 11: an offer's fixed steps are rehearsed as a workflow.
        return _settle_workflow(platform, store, rec)
    states = _session_states(platform, rec)
    if not states:
        if rec.id in _DRIVERS:
            return rec
        if rec.created_at and utcnow().replace(tzinfo=None) - rec.created_at.replace(tzinfo=None) > NEVER_STARTED_AFTER:
            return store.update(rec.id, status="failed", finished_at=utcnow(),
                                summary={"error": "The rehearsal did not start."}) or rec
        return rec
    if any(s in _ACTIVE for _, s in states):
        return rec
    if rec.id in _DRIVERS:
        return rec  # the schedule's fire is still writing its result
    failed = [sid for sid, s in states if s == "failed"]
    if failed:
        words = ""
        with session_scope(platform.engine) as db:
            row = db.get(Session, failed[0])
            words = " ".join(str(getattr(row, "summary", "") or "").split())[:300] if row else ""
        return store.update(rec.id, status="failed", finished_at=utcnow(),
                            summary={"error": words or "Its run could not finish."}) or rec
    if all(s == "cancelled" for _, s in states):
        return store.update(rec.id, status="stopped", finished_at=utcnow()) or rec
    return store.update(rec.id, status="ready", finished_at=utcnow()) or rec


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _mask(text: str) -> str:
    """``text`` with every secret-looking value masked (``detections.redact``,
    the one mask the record readers use). Never raises."""
    try:
        from ..detections.redact import mask

        return str(mask(text) if text else text)
    except Exception:  # noqa: BLE001 — cannot mask: say nothing of it
        return "" if text else text


#: Why a step would be refused, in the Handbook's words ("a tool the agent
#: does not have, a tool set to Never run"), for the two refusals the gate
#: writes in its own words (``registry.invoke``'s roster line, the permission
#: engine's deny). Leap 06-a, the 390 px look: the card showed the ledger's
#: "`write_file` is not one of this agent's tools", backticks and all.
NOT_ITS_TOOL = "the agent that runs it does not have this tool"
SET_TO_NEVER = "it is set to Never run"


def _refused_why(output: Any) -> str:
    """The reason a refused step shows on the card: the two gate refusals in
    plain words, any other its own sentence masked (a lane's refusal is
    already written for the person), never with a code mark."""
    text = " ".join(str(output or "").split())
    if "is not one of this agent's tools" in text:
        return NOT_ITS_TOOL
    if text == "denied by policy":
        return SET_TO_NEVER
    return _mask(text.replace("`", "")[:200])


def _sentence_case(text: str) -> str:
    """``nothing new to review`` → ``Nothing new to review.``"""
    text = " ".join(text.split())
    if not text:
        return ""
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def _is_read(platform: Any, name: str | None) -> bool:
    """Did a call to ``name`` that RAN in a rehearsal only read? A tool the
    rehearsal would not hold because it only reads — never a helper's
    hand-off, the run's own list or a side door ("It read N things")."""
    tool_name = str(name or "")
    if not tool_name or tool_name in R.REHEARSAL_HELPERS or tool_name in R.REHEARSAL_OWN_STATE:
        return False
    if tool_name in R.SIDE_DOORS:
        return False
    try:
        tool = platform.registry.get(tool_name)
    except Exception:  # noqa: BLE001
        tool = None
    return tool is not None and not R.holds(tool)


def report(platform: Any, rehearsal_id: str) -> dict[str, Any]:
    """The rehearsal's card: ``{id, subject, status, sentence, counts, would,
    refused, reads, guessed_after, error, kept_at, …}``. Every number and
    item is read from the ledger's rehearsed rows of its runs. BLOCKING.
    Raises :class:`RehearsalRefused` (404) for an unknown id."""
    store = _store(platform)
    rec = store.get(rehearsal_id)
    if rec is None:
        raise RehearsalRefused("There is no such rehearsal.", status=404)
    rec = _settle(platform, store, rec)
    sessions = sessions_of(platform, rec)
    # Leap 06-b: a workflow's tool steps, notify and ask are recorded under
    # its RUN's id (their ``ToolContext.session_id``).
    # Release 11: so are an offer's fixed steps.
    run_ids = [rec.run_id] if rec.subject_kind in ("workflow", "offer") and rec.run_id else []
    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(ToolInvocation)
            .where(ToolInvocation.session_id.in_([*sessions, *run_ids, rec.id]))  # type: ignore[union-attr]
            .order_by(ToolInvocation.created_at)  # type: ignore[arg-type]
        ).all())
        for r in rows:
            db.expunge(r)
    would: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    counted: list[R.Effect] = []
    counts: dict[str, int] = {}
    reads = 0
    # No run of its own started (a schedule whose fire had nothing to run, a
    # rule that could not start): no task finished, so no webhook heard one.
    ran = bool(sessions) or bool(run_ids)
    # Leap 06-b: the order of reads and held changes, for ``guessed_after``.
    order: list[tuple[str, bool]] = []
    stopped_at: dict[str, Any] | None = None
    for row in rows:
        if not ran and row.session_id == rec.id and row.tool == "outbound_webhook":
            continue
        if not row.rehearsed:
            if not row.undo_of and _is_read(platform, row.tool):
                if row.ok:
                    reads += 1
                # A read that failed (a file a held write would have made)
                # was a read all the same.
                order.append(("read", False))
            continue
        try:
            args = json.loads(row.args_json or "{}")
        except (TypeError, ValueError):
            args = {}
        effect = R.effect_of(row.tool, args, platform.registry.get(row.tool) if row.tool else None)
        if (row.would or "run") != "refuse":
            held_tool = platform.registry.get(row.tool) if row.tool else None
            if getattr(held_tool, "preflight_state_tests", None):
                # Leap 06-b final check: its own test of the disk was skipped
                # after an earlier held change (``held_before``): it read
                # the disk as the real run would not see it, like a read.
                order.append(("read", False))
            order.append((row.tool if row.tool in R.AFTER_THE_RUN else effect.kind, True))
        if row.tool in ("workflow_ask", "workflow_held") and stopped_at is None:
            after = args.get("after") if isinstance(args.get("after"), list) else []
            asks = row.tool == "workflow_ask"
            stopped_at = {
                "question": _mask(str(effect.words or "").removeprefix("ask you: ")) if asks else "",
                # Leap 06-b review: where it stopped, in words ("would ask
                # you", "would decide using what “W” would have made").
                "where": "would ask you" if asks else f"would {_mask(str(effect.words or ''))}",
                "not_rehearsed": [_mask(str(a)) for a in after if str(a).strip()][:20],
            }
        if row.tool == "workflow_held":
            continue  # where it stopped: said by ``stopped_words``, not an item
        # An item quotes a command or a message: every secret-looking value
        # in it is masked (the shared mask), on the card and on the phone.
        item = {"kind": effect.kind, "words": _mask(effect.words), "target": _mask(effect.target),
                "would": row.would or "run"}
        if (row.would or "run") == "refuse":
            if len(refused) < REPORT_ITEMS_MAX:
                refused.append({**item, "why": _refused_why(row.output)})
            continue
        counted.append(effect)
        if effect.noun:
            counts[effect.kind] = counts.get(effect.kind, 0) + 1
        if len(would) < REPORT_ITEMS_MAX:
            would.append(item)
    summary = RehearsalStore.summary(rec)
    made_up = RehearsalStore.sample_is_made_up(rec)
    status = rec.status
    guessed = R.guessed_after(order)
    if status == "ready":
        said = R.sentence(counted)
    elif status == "stopped":
        said = "Stopped. Nothing was changed."
    elif status == "failed":
        said = "The rehearsal could not finish. Nothing was changed."
    else:
        said = "Rehearsing. Nothing is being changed."
    return {
        "id": rec.id,
        "subject": {"kind": rec.subject_kind, "id": rec.subject_id, "name": rec.subject_name},
        "status": status,
        "sentence": said,
        "counts": counts,
        "would": would,
        "would_total": len(counted),
        "refused": refused,
        "reads": reads,
        # Leap 06-b: a step that read came after a held change, so it read
        # what the change would have changed, unchanged.
        "guessed_after": guessed,
        "guessed_words": R.GUESSED_AFTER_WORDS if guessed else "",
        # Leap 06-b: a workflow's rehearsal that ended at its question, and
        # what came after it (not rehearsed).
        "stopped_at": stopped_at,
        "stopped_words": _stopped_words(stopped_at),
        # Leap 06-b review: a paused goal's rehearsal says the goal itself
        # will not run until it is resumed (read live).
        "note": PAUSED_GOAL_WORDS if _goal_is_paused(platform, rec) else "",
        "error": _mask(str(summary.get("error") or "")),
        # Why no run started, in the schedule row's own words ("nothing new
        # to review"): only for a finished rehearsal that started none. A
        # workflow's: the steps that failed and were gone past.
        "detail": _mask(_sentence_case(str(summary.get("detail") or ""))) if status == "ready" and (
            not ran or rec.subject_kind == "workflow" or bool(run_ids)
        ) else "",
        "sample": "" if rec.subject_kind != "rule" else (
            "a made-up signal" if made_up else "the last signal it matched"
        ),
        "kept_at": _iso(rec.kept_at),
        "created_at": _iso(rec.created_at),
        "finished_at": _iso(rec.finished_at),
        # Leap 05-c: what Keep it sets on a rule (its Limits line, read from
        # these same rows by code), so the person knows what they approve.
        "limits": _limits_offer(platform, rec) if status == "ready" and rec.subject_kind == "rule" else None,
    }


def _limits_offer(platform: Any, rec: RehearsalRecord) -> dict[str, Any] | None:
    from ..reflex import limits as _limits

    got = _limits.offer(platform, rec)
    if got is None:
        return None
    return {"folders": got["folders"], "words": _mask(got["words"])}


#: The line a paused goal's rehearsal adds (leap 06-b review).
PAUSED_GOAL_WORDS = "This goal is paused, so it will not run until you resume it."


def _goal_is_paused(platform: Any, rec: RehearsalRecord) -> bool:
    """Is the goal a rehearsal tried paused NOW? BLOCKING. Never raises."""
    if rec.subject_kind != "goal":
        return False
    try:
        goal = platform.goal_engine.store.get(rec.subject_id)
        return goal is not None and goal.state == "paused"
    except Exception:  # noqa: BLE001
        return False


def _stopped_words(stopped_at: "dict[str, Any] | None") -> str:
    """The line under a workflow's report that ended at its question."""
    if not stopped_at:
        return ""
    after = list(stopped_at.get("not_rehearsed") or [])
    where = str(stopped_at.get("where") or "would ask you")
    if not after:
        return f"It stopped where it {where}. Nothing comes after it."
    listed = after[0] if len(after) == 1 else ", ".join(after[:-1]) + " and " + after[-1]
    return f"It stopped where it {where}, so what comes after was not rehearsed: {listed}."


# --------------------------------------------------------------------------- #
# Chat: "rehearse it"
# --------------------------------------------------------------------------- #


class RehearseTool(Tool):
    """``rehearse {kind, name}``: start a rehearsal of a rule or a schedule
    from chat. It changes nothing (allow), so it is READONLY; a rehearsal
    cannot start another one. The result carries the report card
    (``data.rehearsal``), drawn by both chat lanes (``config_cards``)."""

    name = "rehearse"
    description = (
        "Rehearse one of the user's rules, schedules, workflows or goals: run "
        "it once for real reading, but change nothing — every file it would "
        "write, move or change, every message it would send and every command "
        "it would run is listed instead of done (a goal's try spends nothing "
        "of its budget). Use when the user asks to rehearse, try out, dry-run "
        "or test one of them without it doing anything. "
        "`kind` is rule, schedule, workflow or goal; `name` is its name as the "
        "user said it. "
        "A schedule Iron Jarvis OFFERS to run by itself (an Improvements suggestion "
        "whose id starts with schedule_offer:) is rehearsed with `kind` offer and "
        "`name` that id. "
        "The report shows on a card when the rehearsal ends; where no card "
        "can show (the phone), the result waits for the report and says it."
    )
    permission_key = "rehearse"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: C9-A6 (P0): Rehearsal reports quote files, signals, and automation names
    #: read during execution, so output must be fenced and scanned as untrusted.
    returns_untrusted_content = True
    #: Each call starts a run (it uses the model once): a call a restart cut
    #: off is never started again by itself.
    replay = False
    input_schema = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["rule", "schedule", "workflow", "goal", "offer"]},
            "name": {"type": "string", "description": "The rule's, schedule's, workflow's or goal's name."},
        },
        "required": ["kind", "name"],
    }

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..core.trust import current_turn_trust, low_trust_refusal

        is_low, is_tainted = current_turn_trust()
        if is_low:
            return ToolResult(ok=False, error=low_trust_refusal("rehearse", is_tainted))
        if getattr(ctx, "rehearsal_id", ""):
            return ToolResult(ok=False, error="A rehearsal cannot start another rehearsal.")
        kind = str(args.get("kind") or "")
        name = str(args.get("name") or "")
        try:
            view = await start(self.platform, kind, name, from_tool=True)
        except RehearsalRefused as exc:
            return ToolResult(ok=False, error=exc.words)
        subject = view["subject"]["name"] or name
        what = _subject_word(view["subject"]["kind"])
        gave_up = False
        if getattr(ctx, "cannot_ask", False) and view["status"] == "running":
            # The phone (the POST lane) draws no card and a rehearsal sends
            # no notice, so the reply WAITS for the report and says it. One
            # that outlasts the wait is stopped: nobody could read its report.
            view = await _wait_for_report(self.platform, view["id"])
            if view["status"] == "running":
                view = await stop(self.platform, view["id"])
                gave_up = True
        if view["status"] == "failed":
            return ToolResult(
                ok=False,
                error=f"The rehearsal of the {what} “{subject}” could not run: {view['error']}",
            )
        data = {"rehearsal": {"id": view["id"], "kind": view["subject"]["kind"], "name": subject}}
        if getattr(ctx, "cannot_ask", False):
            return ToolResult(ok=True, output=_report_words(view, what, subject, gave_up), data=data)
        lead = (
            f"Rehearsing the {what} “{subject}”. Nothing will be changed; the report "
            "will show on the card when it is done."
            if view["status"] == "running"
            else f"Rehearsed the {what} “{subject}”. {view['sentence']}"
        )
        return ToolResult(ok=True, output=lead, data=data)


#: On the phone (``ctx.cannot_ask``: a lane that draws no card) the reply
#: waits for the report at most this long, and never past the call's own
#: deadline (``tool_call_timeout_s``, 600 s by default); then it says the
#: report in words.
PHONE_WAIT_S = 540.0
#: How often the waiting reply reads the report again.
PHONE_POLL_S = 1.0
#: How many items the phone's reply lists (the sentence counts them all).
PHONE_ITEMS = 10


async def _wait_for_report(platform: Any, rehearsal_id: str) -> dict[str, Any]:
    from .registry import tool_deadline_left

    loop = asyncio.get_running_loop()
    budget = PHONE_WAIT_S
    left = tool_deadline_left()
    if left is not None:
        budget = min(budget, max(0.0, left - 10.0))
    end = loop.time() + budget
    view = await asyncio.to_thread(report, platform, rehearsal_id)
    while view["status"] == "running" and loop.time() < end:
        await asyncio.sleep(PHONE_POLL_S)
        view = await asyncio.to_thread(report, platform, rehearsal_id)
    return view


def _subject_word(kind: str) -> str:
    """The word a reply uses for what was rehearsed."""
    return kind if kind in ("rule", "workflow", "goal") else "schedule"


#: The page each kind is rehearsed on (the phone's reply names it).
_PAGE_OF = {"rule": "Rules", "workflow": "Workflows", "goal": "Autonomy", "offer": "Improvements"}


def _report_words(view: dict[str, Any], what: str, subject: str, gave_up: bool = False) -> str:
    """The report as a reply's words (the phone has no card)."""
    page = _PAGE_OF.get(str(view.get("subject", {}).get("kind") or ""), "Schedules")
    status = view["status"]
    if gave_up:
        return (
            f"The rehearsal of the {what} “{subject}” took longer than I can wait here, "
            f"so I stopped it. Nothing was changed. Rehearse it on the {page} page to "
            "see it through to the end."
        )
    if status == "stopped":
        return f"The rehearsal of the {what} “{subject}” was stopped. Nothing was changed."
    lines = [f"Rehearsed the {what} “{subject}”. {view['sentence']}"]
    if view.get("detail"):
        lines.append(str(view["detail"]))
    items = list(view.get("would") or [])
    for item in items[:PHONE_ITEMS]:
        asks = " (it would ask you first)" if item.get("would") == "ask" else ""
        lines.append(f"- Would {item['words']}{asks}")
    more = int(view.get("would_total") or len(items)) - min(len(items), PHONE_ITEMS)
    if more > 0:
        lines.append(f"- and {more} more")
    refused = list(view.get("refused") or [])
    if refused:
        lines.append("Would be refused: " + "; ".join(r["words"] for r in refused[:PHONE_ITEMS]) + ".")
    limits = view.get("limits") if isinstance(view.get("limits"), dict) else None
    if limits and limits.get("words"):
        # Leap 05-c: what Keep it would set (Keep it is on the page, not here).
        lines.append(f"On the Rules page, Keep it sets its limits: {limits['words']}")
    if view.get("stopped_words"):
        lines.append(str(view["stopped_words"]))
    if view.get("guessed_words"):
        lines.append(str(view["guessed_words"]))
    if view.get("note"):
        lines.append(str(view["note"]))
    return "\n".join(lines)


def rehearsal_tools(platform: Any) -> list[Tool]:
    return [RehearseTool(platform)]
