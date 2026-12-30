"""Agents can drive the Build canvas (v1.217.0).

Build already runs live terminals the user watches, and since this release it
also knows what the agent in each pane is DOING (`terminals/agent_state.py`).
These tools let an agent read and use that: see the panes, read one, open a
sibling, type into it, and wait for a state — the loop a coding agent needs to
hand work to another agent and know when it is stuck.

The shape is adapted from herdr's agent skill, and three of its rules are
copied deliberately because each one is an honesty rule rather than a feature:

* **Refuse to type into a question.** herdr: "It rejects an agent already
  waiting at an approval or question dialog with ``agent_blocked`` before
  sending any input." Answering someone else's approval prompt on their behalf
  is the one thing an agent must never do by accident, and a pane that is
  BLOCKED is by definition showing a decision the user has not made.
* **Say when nothing happened.** herdr returns ``agent_prompt_stalled`` when a
  prompt produces no lifecycle change. A wait that hangs forever is
  indistinguishable from a wait that will never end, and this app's rule is
  that a tool reports what it did rather than leaving the model to infer it.
* **`unknown` is not completion.** Inherited from `agent_state`, and restated
  here because these tools are where a wrong answer becomes an action.

PERMISSIONS. `pane_send` and `pane_spawn` reach the host: one types into a live
PTY (strictly more reach than `shell`, because the shell it types into may
already be authenticated to something) and the other starts a process. Both are
on the DENY FLOOR (`tools/permissions.DENY_FLOOR_TOOLS`) and default to `ask`,
so an agent definition can lower them but never raise them to `allow`. The
read-only three are `allow`, the same tier as `read_file`/`grep`.

THE SHELL TOOL'S CHECKS (third north-star plan PG8, decision K6). A line
`pane_send` types where it will RUN AS A COMMAND (:func:`_runs_as_command`: no
coding CLI in the pane, or the pane's last line is its shell's own prompt)
meets the same checks as the `shell` tool, with the same sentences: the git
guard (`harness/git_guard`: refused in `execute`, the once-only card through
`spend_check`) and, in a Command Prompt pane (:func:`_is_cmd_pane`), the `;`
guard (`sandbox/cmd_guard`) on every line. Text typed into a coding CLI's
input box is a request to that CLI (prose), and is not read as a command.
`pane_spawn` runs no command of its own (it opens the default shell); its
folder is the session's folder, a folder inside it, or a full path that
passes the rule for what Iron Jarvis may read (:func:`_pane_folder`).
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

from .base import Reversibility, Tool, ToolContext, ToolResult, safe_path

#: How long a wait may run before it gives up and says so. A wait with no
#: ceiling is a hung agent run.
_MAX_WAIT_S = 300.0
#: herdr's rule, same number: a prompt sent to a non-working pane must produce
#: an observable change within this window or the tool reports it stalled
#: rather than waiting out the full timeout on a pane that never heard it.
_STALL_S = 5.0
_POLL_S = 0.25


class _PaneTool(Tool):
    """Base for the five: the terminal manager is INJECTED at registration.

    `ToolContext` deliberately carries workspace/session/config/bus/engine and
    not the platform, so a tool that needs a subsystem takes it in its
    constructor — the same shape as `ReplTool(repl_registry)`. It also makes
    these trivially testable against a fake manager.
    """

    def __init__(self, manager: Any) -> None:
        self._mgr = manager

    @property
    def mgr(self) -> Any:
        return self._mgr


def _resolve(mgr, target: str):
    """A pane by id OR by name. Names are what agents actually hold on to;
    the id stays the stable machine handle (herdr: "Agent commands accept
    either a unique live agent name or the pane ID currently hosting it")."""
    if not target:
        return None
    session = mgr.get(target)
    if session is not None:
        return session
    for info in mgr.list():
        if info.get("name") == target:
            return mgr.get(info["id"])
    return None


def _told_infos(engine: Any, infos: list[dict[str, Any]]) -> "tuple[list[dict[str, Any]], str]":
    """H-38 review: the Build terminals the turn's client wall allows (the
    wall read in the turn's own context, ``records_build._turn_wall``; a
    terminal's folder, and its name for named attribution, as H-36's
    ``_terminals_told``), and the one sentence that counts the rest, naming
    nobody ("" for none). No wall set in this context at all
    (``wall.inherited()`` None: no chat turn or run is in flight, the
    owner's own call) tells every terminal. BLOCKING (the client map): call
    it off the event loop (``to_thread`` carries the turn's context). Never
    raises (unsure: none told)."""
    from ..settings import records_day_wall as DW
    from ..settings.records_build import _turn_wall
    from ..workmap.clients import wall

    if not infos:
        return [], ""
    if wall.inherited() is None:
        return list(infos), ""
    kept, left, _n = DW.rows_told(engine, _turn_wall(), infos,
                                  lambda i: DW.Place(folders=(str(i.get("cwd") or ""),), text=str(i.get("name") or "")),
                                  "terminal")
    return kept, left


async def _told_pane(mgr: Any, target: str, ctx: ToolContext) -> "tuple[Any, str]":
    """H-38 review: :func:`_resolve`, among the terminals the turn's client
    wall allows. ``(session, "")``; or ``(None, the refusal)``: a terminal
    of another client's folder is not found, and the sentence counts it,
    naming nobody."""
    session = _resolve(mgr, target)
    if session is None:
        return None, f"no Build terminal named {target!r}"
    info = session.info()
    kept, left = await asyncio.to_thread(_told_infos, getattr(ctx, "engine", None), [info])
    if kept:
        return session, ""
    return None, f"no Build terminal named {target!r}. {left}".rstrip()


def _view(session, mgr=None) -> dict[str, Any]:
    info = session.info()
    return {
        "id": info["id"],
        "name": info.get("name"),
        "cwd": info.get("cwd"),
        "agent_cli": info.get("agent_cli"),
        "state": info.get("state"),
        "state_line": info.get("state_line"),
        "alive": info.get("alive"),
    }


def _shell_of(session) -> str:
    """The pane's shell name (``cmd`` / ``pwsh`` / ``powershell`` / a path),
    else the program its terminal started; "" when neither is known."""
    name = str(getattr(session, "shell", "") or "")
    if name and name != "shell":
        return name
    argv = getattr(session, "argv", None) or []
    return str(argv[0]) if argv else ""


def _is_cmd_pane(session) -> bool:
    """Is the pane's shell Windows' Command Prompt (cmd.exe)? Only there does
    ``;`` NOT separate commands (PowerShell and bash separate at it)."""
    base = os.path.basename(_shell_of(session).replace("\\", "/")).lower()
    return base in ("cmd", "cmd.exe")


def _runs_as_command(session, act) -> bool:
    """Will a line typed into this pane run as a shell command? Yes when no
    coding CLI is known to run in it (a plain shell, or a program the app
    cannot name: read the stricter way), and yes when one was but the pane's
    last line is its shell's own prompt again (the CLI exited). No when a
    coding CLI is running: the line is a request to that CLI. BLOCKING (reads
    the pane's output): call it off the event loop."""
    if not getattr(act, "cli", None):
        return True
    from ..terminals.handoff import at_shell_prompt

    try:
        return at_shell_prompt(session.output_tail(), _shell_of(session))
    except Exception:  # noqa: BLE001 — cannot tell: the CLI's own reading stands
        return False


async def _confinement_refusal(ctx: ToolContext) -> ToolResult | None:
    """C9-A10 (P1): Refuse host Build terminals when the session is confined to
    a sealed room or Windows fence (parity with ``repl`` / ``run_code``)."""
    raw_sid = getattr(ctx, "session_id", "")
    if not raw_sid:
        return None
    engine = getattr(ctx, "engine", None)
    from ..sandbox import fence as _fence
    from ..sandbox import room as R
    from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

    try:
        spec = await asyncio.to_thread(R.sealed_spec_or_refuse, raw_sid, engine)
    except R.RoomRefused as exc:
        return ToolResult(
            ok=False,
            output="",
            data={"confinement": CONFINEMENT_ROOM_REFUSED},
            error=f"Nothing was run: {exc}.",
        )
    if spec is not None:
        return ToolResult(
            ok=False,
            output="",
            data={"confinement": CONFINEMENT_ROOM_REFUSED},
            error=(
                "Nothing was run: this session runs in a sealed room, and host "
                "Build terminals cannot run inside it. Use shell so commands run "
                "inside the sealed room."
            ),
        )
    try:
        fence = await asyncio.to_thread(_fence.fenced_spec, raw_sid, engine)
    except _fence.FenceRefused as exc:
        return ToolResult(
            ok=False,
            output="",
            data={"confinement": _fence.CONFINEMENT_REFUSED},
            error=_fence.REFUSED.format(why=str(exc).strip().rstrip(".")),
        )
    if fence is not None:
        return ToolResult(
            ok=False,
            output="",
            data={"confinement": _fence.CONFINEMENT_REFUSED},
            error=_fence.REFUSED.format(
                why=(
                    "host Build terminals cannot run inside the Windows fence; "
                    "use shell instead"
                )
            ),
        )
    return None


def _pane_folder(raw: Any, workspace: Any, engine: Any = None):
    """The folder a terminal an agent opens starts in (third plan PG8 + C9-A10).

    No folder named: the session's folder. A RELATIVE folder stays inside the
    session's folder (the shell tool's own ``cwd`` rule, ``safe_path``). A
    FULL path outside it is held to the rule for what Iron Jarvis may READ
    (``core/fs_policy.fs_read_ok``): never one of the app's protected
    folders, never outside the user's "Folders Jarvis may read", never
    outside the folder a run from another computer is confined to, and never
    on another computer. Also enforces the active Client Wall (fail closed)
    so a turn cannot open a shell in another client's folder or a folder that
    spans other clients. ``ValueError`` in words for anything else.
    BLOCKING (resolves the path)."""
    from pathlib import Path

    from ..core import pathcase
    from ..core.fs_policy import fs_read_ok
    from .base import _network_spelling, _walk_links_safe

    root = None
    if workspace is not None:
        ws_raw = os.fspath(workspace)
        if _network_spelling(ws_raw):
            raise ValueError(
                f"the folder '{ws_raw[:120]}' is on another computer; a terminal opens on this PC only"
            )
        try:
            ws_walked, _ = _walk_links_safe(Path(ws_raw), label=ws_raw)
        except PermissionError as exc:
            raise ValueError(str(exc)) from None
        root = ws_walked.resolve()
        if _network_spelling(str(root)):
            raise ValueError(
                f"the folder '{ws_raw[:120]}' is on another computer; a terminal opens on this PC only"
            )
    text = str(raw or "").strip()
    if not text or text == ".":
        if root is None:
            raise ValueError("there is no session folder to open a terminal in")
        folder = root
    elif _network_spelling(text):
        raise ValueError(
            f"the folder '{text[:120]}' is on another computer; a terminal opens on this PC only"
        )
    elif not Path(text).is_absolute():
        if root is None:
            raise ValueError("there is no session folder to open a terminal in")
        try:
            folder = safe_path(root, text)
        except PermissionError:
            raise ValueError(
                f"the folder '{text}' is outside the session's folder; "
                "give its full path to open a terminal there"
            ) from None
    else:
        try:
            walked, _ = _walk_links_safe(Path(text), label=text)
        except PermissionError as exc:
            raise ValueError(str(exc)) from None
        folder = walked.resolve()
        if _network_spelling(str(folder)):
            raise ValueError(
                f"the folder '{text[:120]}' is on another computer; a terminal opens on this PC only"
            )
        if root is None or not (pathcase.same(folder, root) or pathcase.within(folder, root)):
            ok, why = fs_read_ok(folder)
            if not ok:
                raise ValueError(f"a terminal cannot be opened in '{text[:120]}': {why}")
    if _network_spelling(str(folder)):
        raise ValueError(
            f"the folder '{text[:120]}' is on another computer; a terminal opens on this PC only"
        )
    if not folder.is_dir():
        raise ValueError(f"'{text}' is not a folder")

    # C9-A10: Enforce fail-closed Client Wall on the terminal folder.
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if not wall.on_owner_screen():
        inherited = wall.inherited()
        turn = wall.current()
        strict = bool(
            getattr(turn, "outside", False)
            or getattr(turn, "owner", None) is not None
            or getattr(turn, "spans", False)
            or not getattr(turn, "ok", True)
        )
        if inherited is not None or strict:
            if not getattr(turn, "ok", True):
                raise ValueError(
                    "The Client Wall could not be verified, so a terminal was not opened."
                )
            try:
                cmap = client_store.load_wall_map(engine)
                if not isinstance(cmap, client_store.ClientMap):
                    cmap = None
            except Exception:  # noqa: BLE001 — fail closed when unreadable
                cmap = None
            if cmap is None:
                raise ValueError(
                    "The Client Wall could not be verified, so a terminal was not opened."
                )
            if not wall.may_tell(turn, cmap, folder=str(folder), title=folder.name):
                raise ValueError(
                    "That folder belongs to a client and a terminal cannot be opened there from this turn."
                )
            if cmap.spans(str(folder)) or (
                getattr(turn, "spans", False)
                and bool(getattr(turn, "folder_key", ""))
                and wall._key(str(folder)) == getattr(turn, "folder_key", "")
            ):
                raise ValueError(
                    "That folder spans client folders and a terminal cannot be opened there from this turn."
                )
    return folder


class PaneListTool(_PaneTool):
    name = "pane_list"
    permission_key = "pane_list"
    description = (
        "List the Build panes: id, name, folder, which coding CLI is running, "
        "and what it is doing (working / blocked / idle / done / unknown). "
        "'blocked' means it is waiting on a human decision; 'unknown' means we "
        "cannot tell and never means finished."
    )
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.READONLY
    #: v1.509.0 (second review B14): each pane's ``state_line`` is a line a
    #: program PRINTED in that terminal (``terminals/agent_state.classify``
    #: keeps the output line its decision was made from), so this answer is
    #: outside text like ``pane_read``'s: fenced and scanned by every lane.
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mgr = self.mgr
        if mgr is None:
            return ToolResult(ok=False, error="the Build module is not available here")
        panes = [_view(mgr.get(i["id"])) for i in mgr.list() if mgr.get(i["id"])]
        # H-38 review: only the terminals the turn's client wall allows.
        panes, left = await asyncio.to_thread(_told_infos, getattr(ctx, "engine", None), panes)
        if not panes:
            return ToolResult(ok=True, output=" ".join(x for x in ("No Build panes are open.", left) if x),
                              data={"panes": []})
        lines = [
            f"{p['name'] or p['id']}  [{p['state']}]"
            f"{' ' + (p['agent_cli'] or 'shell')}"
            f"  {p['cwd']}"
            + (f"\n    {p['state_line']}" if p["state_line"] else "")
            for p in panes
        ]
        if left:
            lines.append(left)
        return ToolResult(ok=True, output="\n".join(lines), data={"panes": panes})


class PaneReadTool(_PaneTool):
    name = "pane_read"
    permission_key = "pane_read"
    description = (
        "Read the recent output of a Build pane (by id or name). Use this to "
        "see what an agent in another pane produced, or why it is blocked."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pane": {"type": "string", "description": "Pane id or name."},
            "lines": {
                "type": "integer",
                "description": "How many trailing lines to return (default 80).",
            },
        },
        "required": ["pane"],
    }
    reversibility = Reversibility.READONLY
    # A terminal shows whatever ran in it — including output from programs this
    # app did not write. Fence it as data, exactly like a file read.
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mgr = self.mgr
        if mgr is None:
            return ToolResult(ok=False, error="the Build module is not available here")
        session, refused = await _told_pane(mgr, str(args.get("pane") or ""), ctx)
        if session is None:
            return ToolResult(ok=False, error=refused)
        want = max(1, min(int(args.get("lines") or 80), 400))
        tail = await asyncio.to_thread(session.output_tail)
        rows = [r for r in tail.splitlines() if r.strip()][-want:]
        act = session.activity()
        return ToolResult(
            ok=True,
            output="\n".join(rows) or "(the pane has printed nothing yet)",
            data={"pane": _view(session), "lines": len(rows), "state": act.state.value},
        )


class PaneSpawnTool(_PaneTool):
    name = "pane_spawn"
    permission_key = "pane_spawn"
    description = (
        "Open a new Build pane (a terminal) in a folder, optionally naming it "
        "so it can be addressed later. Starts a shell; it does not start a "
        "coding agent — send the command for that with pane_send."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "cwd": {
                "type": "string",
                "description": "Folder to open it in: the session's folder (the default), one inside it, or a full path.",
            },
            "name": {
                "type": "string",
                "description": "A short handle for this pane, e.g. 'reviewer'.",
            },
        },
    }
    # A pane is a live process; closing it is the user's call, and this app
    # does not model 'kill the terminal you just opened' as an undo.
    reversibility = Reversibility.IRREVERSIBLE

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mgr = self.mgr
        if mgr is None:
            return ToolResult(ok=False, error="the Build module is not available here")
        confined = await _confinement_refusal(ctx)
        if confined is not None:
            return confined
        name = (args.get("name") or "").strip() or None
        existing = _resolve(mgr, name) if name else None
        if existing is not None:
            kept, _left = await asyncio.to_thread(
                _told_infos, getattr(ctx, "engine", None), [existing.info()]
            )
            if kept:
                return ToolResult(
                    ok=False,
                    error=f"a Build terminal named {name!r} already exists: names must be unique",
                )
            return ToolResult(
                ok=False,
                error=f"a Build terminal could not be opened with the name {name!r}; choose a different name",
            )
        # Third plan PG8 + C9-A10: the folder passes `_pane_folder`'s fs_policy
        # and Client Wall checks off the event loop.
        try:
            cwd = await asyncio.to_thread(
                _pane_folder,
                args.get("cwd"),
                getattr(ctx, "workspace", None),
                getattr(ctx, "engine", None),
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        try:
            # v1.333.0: a pane an AGENT opens runs below normal priority (and
            # so does everything started in it), so a build an agent kicks
            # off never competes with what the user is doing. Never idle.
            session = await asyncio.to_thread(
                mgr.create, str(cwd), None, 100, 30, name=name,
                below_normal=True,
            )
        except RuntimeError as exc:  # the session cap; a folder that is gone (TM7)
            return ToolResult(ok=False, error=str(exc))
        # Third plan TM9: no page is attached to a terminal an agent opens, so
        # on a POLLED backend (Linux, Mac, the Windows fallbacks) nothing read
        # its output and `pane_read` said it printed nothing. Start its one
        # reader now (it steps aside while a page reads; a pushing backend
        # needs none). The launch route does the same for its terminals.
        start_reader = getattr(session, "start_autodrain", None)
        if callable(start_reader):
            start_reader()
        return ToolResult(
            ok=True,
            output=f"Opened pane {session.pane_name or session.id} in {session.cwd}.",
            data={"pane": _view(session)},
        )


class PaneSendTool(_PaneTool):
    name = "pane_send"
    permission_key = "pane_send"
    description = (
        "Type a line into a Build pane and press Enter — to run a command, or "
        "to prompt a coding agent running there. REFUSES when that pane is "
        "showing an approval or question: answering a human's decision is not "
        "this tool's job."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pane": {"type": "string", "description": "Pane id or name."},
            "text": {"type": "string", "description": "The line to type."},
            "wait": {
                "type": "boolean",
                "description":
                    "Wait for the pane to settle (idle/done/blocked) and return "
                    "its state and last output. Default false.",
            },
        },
        "required": ["pane", "text"],
    }
    reversibility = Reversibility.IRREVERSIBLE
    #: v1.509.0 (second review B14): the wait answer prints the pane's
    #: evidence line, which a program printed (see ``PaneListTool``).
    returns_untrusted_content = True

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        """Third plan PG8 (decision K6): a line that will run as a command
        asks exactly as the shell tool's would (``shell_tool.spend_check``:
        the git guard's once-only card on a coding session's branch or own
        folder, a project command's lines); None otherwise (text for a coding
        CLI, an unknown/walled pane, or confined session) — the ordinary
        verdict decides."""
        mgr = self.mgr
        if mgr is None or not isinstance(args, dict):
            return None
        if await _confinement_refusal(ctx) is not None:
            return None
        text = str(args.get("text") or "")
        session, _refused = await _told_pane(mgr, str(args.get("pane") or ""), ctx)
        if not text or session is None:
            return None
        if not await asyncio.to_thread(lambda: _runs_as_command(session, session.activity())):
            return None
        from ..harness.command_shell import tool_check
        from ..harness.git_guard import spend_check_off_loop

        return await spend_check_off_loop(tool_check, text)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mgr = self.mgr
        if mgr is None:
            return ToolResult(ok=False, error="the Build module is not available here")
        confined = await _confinement_refusal(ctx)
        if confined is not None:
            return confined
        session, refused = await _told_pane(mgr, str(args.get("pane") or ""), ctx)
        if session is None:
            return ToolResult(ok=False, error=refused)
        if not session.alive:
            return ToolResult(ok=False, error="that terminal's shell has exited")

        before = session.activity()
        # THE REFUSAL. A blocked pane is showing a decision the USER has not
        # made; typing into it answers on their behalf, and "y" is one
        # keystroke from a command that was being held for review.
        if before.state.value == "blocked":
            return ToolResult(
                ok=False,
                error=(
                    "that terminal is waiting on an approval or question — read it "
                    "and ask the user, rather than answering for them"
                ),
                data={"pane": _view(session), "state": "blocked",
                      "state_line": before.line},
            )

        text = str(args.get("text") or "")
        # Third plan PG8 (decision K6): a line that will run as a command
        # meets the shell tool's own checks, with its sentences — the git
        # guard, then (in a Command Prompt pane) the `;` guard on every line.
        if text and await asyncio.to_thread(_runs_as_command, session, before):
            from ..harness.git_guard import refusal_off_loop

            refused = await refusal_off_loop(text)
            if refused:
                return ToolResult(ok=False, error=refused, data={"pane": _view(session)})
            if _is_cmd_pane(session):
                from ..sandbox.cmd_guard import console_lines, semicolon_refusal

                for line in console_lines(text):
                    refused = semicolon_refusal(line)
                    if refused:
                        return ToolResult(
                            ok=False, error=refused,
                            data={"pane": _view(session), "shell": "cmd", "refused": "semicolon"},
                        )
        await asyncio.to_thread(session.write, text + "\r")
        if not args.get("wait"):
            return ToolResult(
                ok=True,
                output=f"Sent to {session.pane_name or session.id}.",
                data={"pane": _view(session), "sent": text},
            )

        settled, stalled = await _wait_for(
            session, {"idle", "done", "blocked"}, _MAX_WAIT_S, watch_stall=True
        )
        act = session.activity()
        if stalled:
            # Not a timeout: nothing observable changed at all, which usually
            # means the pane never received it (wrong pane, a full-screen
            # editor, a shell waiting on its own prompt).
            return ToolResult(
                ok=True,
                output=(
                    f"Sent to {session.pane_name or session.id}, but nothing in the "
                    f"pane changed within {int(_STALL_S)}s — it may not have "
                    f"received it. Current state: {act.state.value}."
                ),
                data={"pane": _view(session), "stalled": True, "state": act.state.value},
            )
        return ToolResult(
            ok=True,
            output=f"{session.pane_name or session.id} is now {act.state.value}."
            + (f"\n{act.line}" if act.line else ""),
            data={"pane": _view(session), "settled": settled, "state": act.state.value},
        )


class PaneWaitTool(_PaneTool):
    name = "pane_wait"
    permission_key = "pane_wait"
    description = (
        "Wait until a Build pane reaches a state — 'blocked' (it needs a human), "
        "'idle'/'done' (it finished), or any of them. Returns as soon as it "
        "settles, or says plainly that it timed out."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pane": {"type": "string", "description": "Pane id or name."},
            "until": {
                "type": "string",
                "description":
                    "State to wait for: 'settled' (idle, done or blocked — the "
                    "default), 'blocked', 'idle' or 'done'.",
            },
            "timeout_seconds": {"type": "integer"},
        },
        "required": ["pane"],
    }
    reversibility = Reversibility.READONLY
    #: v1.509.0 (second review B14): the answer prints the pane's evidence
    #: line, which a program printed (see ``PaneListTool``).
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mgr = self.mgr
        if mgr is None:
            return ToolResult(ok=False, error="the Build module is not available here")
        session, refused = await _told_pane(mgr, str(args.get("pane") or ""), ctx)
        if session is None:
            return ToolResult(ok=False, error=refused)
        until = str(args.get("until") or "settled").lower()
        wanted = (
            {"idle", "done", "blocked"} if until == "settled" else {until}
        )
        timeout = max(1.0, min(float(args.get("timeout_seconds") or 120), _MAX_WAIT_S))
        settled, _ = await _wait_for(session, wanted, timeout, watch_stall=False)
        act = session.activity()
        if not settled:
            return ToolResult(
                ok=True,
                output=(
                    f"{session.pane_name or session.id} did not reach "
                    f"{until} within {int(timeout)}s — it is {act.state.value}."
                ),
                data={"pane": _view(session), "timed_out": True, "state": act.state.value},
            )
        return ToolResult(
            ok=True,
            output=f"{session.pane_name or session.id} is {act.state.value}."
            + (f"\n{act.line}" if act.line else ""),
            data={"pane": _view(session), "state": act.state.value},
        )


async def _wait_for(
    session, wanted: set[str], timeout: float, *, watch_stall: bool
) -> tuple[bool, bool]:
    """Poll the pane's classification until it lands in `wanted`.

    Returns ``(settled, stalled)``. `stalled` is only ever True when
    `watch_stall` is set and NOTHING about the pane changed inside the first
    few seconds — herdr's `agent_prompt_stalled`, which distinguishes "still
    working" from "never heard you".

    Polling rather than an event subscription on purpose: classification is a
    fold over the tail the session already keeps, so a poll costs a string
    scan, and a pane that prints nothing produces no events to subscribe to —
    which is exactly the case a stall detector has to notice.
    """
    deadline = time.monotonic() + timeout
    stall_by = time.monotonic() + _STALL_S
    first = await asyncio.to_thread(lambda: session.activity())
    moved = False
    while time.monotonic() < deadline:
        act = await asyncio.to_thread(lambda: session.activity())
        if act.state.value != first.state.value or act.line != first.line:
            moved = True
        if act.state.value in wanted and (moved or not watch_stall):
            return True, False
        if watch_stall and not moved and time.monotonic() > stall_by:
            return False, True
        await asyncio.sleep(_POLL_S)
    return False, False


PANE_TOOLS: tuple[type[Tool], ...] = (
    PaneListTool,
    PaneReadTool,
    PaneSpawnTool,
    PaneSendTool,
    PaneWaitTool,
)
