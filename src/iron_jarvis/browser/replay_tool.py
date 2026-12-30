"""The tool a schedule runs a recorded task through (next leaps 07-b):
``browser_replay``, in the Jarvis browser only.

It lives apart from ``browser/tools.py``, whose fifteen tools are the chat's
built-in browser tools (the approval card's tab answer is for those only):
this one is never offered in a chat, never over the outward connection
(``mcpserver/server.py``), and never in a lookup
(``capability_search/index.NOT_FOR_CHAT``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .service import ACCESS_INTERACTIVE
from .tools import BROWSER_ARG, JARVIS, _access_of, _jarvis_refusal_now, browser_of


class BrowserReplayTool(Tool):
    """07-b: a RECORDED task, run in the Jarvis browser step by step by code
    (``browser/replay.run_steps``), never by a model choosing each click.

    * **Its schedule's door only.** It runs for a schedule's run
      (``browser/replay.fire``: the ledger's session ``replay:<run id>``, with
      nobody to ask). Any other caller (a chat, an agent run, the outward
      connection) is refused in words (:data:`replay.NOT_FROM_HERE`).
    * **Never Your browser.** It holds the Jarvis browser only; a call that
      names another browser is refused (:data:`replay.NEVER_YOURS`).
    * **Both yeses, every run.** Every site the recording uses must have
      ``unattended`` on; the registry lifts this tool's ask only by the
      schedule's standing OK for these EXACT arguments, the recording's name
      and the hash of its ``steps.json`` (``steps``), and the hash is read
      again here, so an edited recording asks again.
    * **A denied step tool denies the replay** (:attr:`acts_through`).

    Not on the deny floor itself: no agent's setting reaches it (its door
    passes the run's own ``ask``), and its steps each pass the risk door.
    """

    name = "browser_replay"
    description = (
        "Run a task the user recorded in the browser, in the Jarvis browser, step by step "
        "by code, and check what shows it worked. Used by a schedule; it asks before it runs."
    )
    permission_key = "browser_replay"
    input_schema = {
        "type": "object",
        "properties": {
            "skill": {"type": "string", "description": "The recorded task's name."},
            "steps": {"type": "string", "description": "The hash of its steps.json."},
        },
        "required": ["skill", "steps"],
    }
    risk_class = RiskClass.PAGE_ACTION
    reversibility = Reversibility.IRREVERSIBLE
    returns_untrusted_content = False
    #: Each step runs as one of these; a Deny on any refuses the whole replay.
    acts_through: tuple[str, ...] = (
        "browser_navigate", "browser_click", "browser_type", "browser_press_key",
    )
    #: 07-b: ``execute()`` validates ``browser`` itself (refusing non-Jarvis with NEVER_YOURS).
    arg_aliases: tuple[str, ...] = (BROWSER_ARG,)

    def __init__(self, jarvis: Any, *, skills: Any = None, pause: Any = None) -> None:
        self.jarvis = jarvis
        self._skills = skills
        self._pause = pause

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only the name and the hash are kept: no value is ever an argument."""
        if not isinstance(args, Mapping):
            return {}
        return {k: str(args.get(k) or "")[:200] for k in ("skill", "steps", BROWSER_ARG) if k in args}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from types import SimpleNamespace

        from . import replay as R
        from .recording import RecordingRefused, load_recording

        def refused(words: str, status: str = "refused") -> ToolResult:
            return ToolResult(ok=False, error=words, output=words, data={"status": status})

        if BROWSER_ARG in (args or {}) and browser_of(args) != JARVIS:
            return refused(R.NEVER_YOURS)
        session = str(getattr(ctx, "session_id", "") or "")
        if not session.startswith(R.SESSION_PREFIX) or not getattr(ctx, "cannot_ask", False):
            return refused(R.NOT_FROM_HERE)
        runtime = self.jarvis
        if runtime is None or getattr(runtime, "name", "") != JARVIS:
            return refused(R.NEVER_YOURS)
        if _access_of(runtime) != ACCESS_INTERACTIVE:
            return refused(
                "The Jarvis browser is off or reads only, so the recorded task did not run. "
                "Turn it on in Settings › Browser."
            )
        words = _jarvis_refusal_now(runtime)
        if words:
            return refused(words)
        name = str(args.get("skill") or "")
        try:
            rec = await asyncio.to_thread(load_recording, SimpleNamespace(skills=self._skills), name)
        except RecordingRefused as exc:
            return refused(str(exc))
        if str(args.get("steps") or "") != rec.sha:
            return refused(R.CHANGED.format(name=rec.name), status=R.NEEDS_YOU)
        if rec.values:
            return refused(R.VALUES_REFUSAL.format(name=rec.name), status=R.NEEDS_YOU)
        sites = getattr(runtime, "sites", None)
        allowed: list[str] = []
        for host in rec.hosts:
            ok = False
            try:
                ok = bool(await asyncio.to_thread(sites.unattended_ok, host)) if sites is not None else False
            except Exception:  # noqa: BLE001 — unreadable: not allowed
                ok = False
            if not ok:
                return refused(
                    f"Needs you: let the Jarvis browser run on {host} with nobody there "
                    "(on the schedule's row). Nothing was done.",
                    status=R.NEEDS_YOU,
                )
            allowed.append(host)
        result = await R.run_steps(
            runtime, rec, unattended=True, allowed_hosts=allowed, pause=self._pause, session_id=session,
            # Emergency stop, read before every step (``replay.stop_check``).
            stopped=R.stop_check(session),
        )
        data = result.data()
        data["status"] = result.status
        text = result.words
        if result.picture_path:
            text += f" Picture: {result.picture_path}"
        return ToolResult(ok=result.status == R.DONE, output=text, error="" if result.status == R.DONE else text, data=data)
