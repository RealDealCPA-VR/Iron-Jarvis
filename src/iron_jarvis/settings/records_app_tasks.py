"""Which other AI apps may hand Jarvis tasks, from chat (next leaps 44-a, D-44.2).

Each connected app (Claude desktop, Claude Code, Codex) has one switch, "Let
<app> hand Jarvis tasks" (``mcpserver/apps.AppConnections.set_tasks``), off
until the owner turns it on with a press on that app's row under Other tools.
Chat reaches it two ways, the 41-a pattern (``records_peers``):

* ``app_tasks`` (allow, reads only): each app, whether it is connected,
  whether it may hand Jarvis tasks, and how many it handed in today.
* ``app_tasks_off`` (allow: it only narrows, like ``peer_allow_off``): turns
  the switch OFF for one app, or every app, through THE body the press and the
  bell's "Stop requests from <app>" run (``routes/work_map.change_app_tasks``),
  so the cards that app's tasks are waiting on are declined too. Its Undo puts
  the switch back on only on a PERSON's Undo press (``perform_undo(pressed=
  True)``); a model's undo is refused in words, because turning it ON is never
  chat's (the page door ``app_tasks_on`` says where the press is).

Neither reaches a low run's roster (``LOW_TRUST_DENY`` keeps the writer: a
task from another app must not be able to change what other apps may do).
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from . import records as R

READER = "app_tasks"
WRITER = "app_tasks_off"
#: The record kind this module's Undo serves (``records.restore``).
KIND = "app_tasks"
TIERS: dict[str, str] = {WRITER: "allow"}
ALL_TIERS: dict[str, str] = {READER: "allow", WRITER: "allow"}
WHICH_APP = "Say which app: Claude desktop, Claude Code or Codex."

#: Where the switch is: the "Other tools" part at the foot of the chat list
#: (Claude desktop) and of Chat › Code's list (Claude Code, Codex).
HREF = "/chat"
#: Claude Code's and Codex's rows are drawn only in Chat › Code
#: (``dashboard/lib/otherTools.ts`` MODE_APPS).
CODE_HREF = "/chat?view=code"
CODE_APPS = ("claude-code", "codex")
PLACE = "Other tools, at the foot of the chat list (Claude Code and Codex: in Chat › Code)"
#: The door's label for each place.
LABEL = "Open Other tools"
CODE_LABEL = "Open Other tools in Chat › Code"


def href_for(app: str) -> str:
    """Where ``app``'s row (and its switch) is drawn."""
    return CODE_HREF if app in CODE_APPS else HREF


def door_for(app: str) -> dict[str, str]:
    """The door to ``app``'s row: Chat › Code for Claude Code and Codex, the
    chat list for Claude desktop (and for no one app)."""
    code = app in CODE_APPS
    return {"href": CODE_HREF if code else HREF, "label": CODE_LABEL if code else LABEL}


NOT_HERE = "Which apps may hand Jarvis tasks can only be changed while Iron Jarvis's window is running."
ON_IS_A_PRESS = (
    "Letting an app hand Jarvis tasks is your own press on that app's row under Other tools; chat can show "
    "the switches and turn them off."
)
PRESS_TO_UNDO = (
    "Turning it back on takes your own press: press Undo under the change, or turn it on under Other "
    "tools. Nothing was changed."
)
SCAN_CHARS = 2000


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def _apps(platform: Any) -> Any:
    return getattr(platform, "app_connections", None)


def _find(typed: str) -> str:
    """The app the words name ("Claude desktop", "codex", "claude-code"), or
    ""."""
    from ..mcpserver.apps import APPS, LABELS

    want = " ".join(str(typed or "").replace("-", " ").split()).casefold()
    for app in APPS:
        if want in (app.replace("-", " "), LABELS[app].casefold()):
            return app
    return ""


def snap(platform: Any, name: str) -> dict[str, Any] | None:
    """``{"work": on}`` for the app ``name``, or None for no such app.
    BLOCKING."""
    from ..mcpserver.apps import APPS

    apps = _apps(platform)
    if name not in APPS or apps is None:
        return None
    return {"work": bool(apps.tasks_on(name))}


#: Next leaps 11-a (second review): an Undo that turns a switch back on, from a phone.
APP_TASKS_FROM_PHONE_UNDO = (
    "Letting another app hand Jarvis tasks is turned back on on your PC, not from a phone. Nothing was changed."
)


def restore_kind(platform: Any, name: str, prior: dict[str, Any] | None, desc: dict[str, Any]) -> str:
    """Undo of ``app_tasks_off``: put the switch back ON, only on a person's
    Undo press (``desc["pressed"]``, set by ``perform_undo`` itself), only
    when it was on before and is still off. BLOCKING."""
    from ..mcpserver.apps import APPS, LABELS, AppConnectError
    from ..phone.context import from_phone

    if from_phone():
        # Next leaps 11-a (second review): this Undo lets something in again,
        # so it is pressed on the PC, never from a paired phone.
        raise R.RecordError(APP_TASKS_FROM_PHONE_UNDO)
    if desc.get("pressed") is not True:
        raise R.RecordError(PRESS_TO_UNDO)
    apps = _apps(platform)
    if name not in APPS or apps is None:
        raise R.RecordError("That app is not one Iron Jarvis connects to, so nothing was put back.")
    prior = prior if isinstance(prior, dict) else {}
    if prior.get("work") is not True:
        return f"undo: nothing to put back for {LABELS[name]}"
    if apps.tasks_on(name):
        raise R.RecordError(f"{LABELS[name]} may already hand Jarvis tasks, so nothing was changed.")
    try:
        apps.set_tasks(name, True)
    except AppConnectError as exc:
        raise R.RecordError(str(exc)) from None
    return f"undo: {LABELS[name]} can hand Jarvis tasks again"


def _rows(platform: Any) -> list[dict[str, Any]]:
    """Each app's row (BLOCKING): label, connected, may hand tasks, today's
    count."""
    from ..mcpserver import app_work
    from ..mcpserver.apps import APPS, LABELS

    apps = _apps(platform)
    out: list[dict[str, Any]] = []
    home = getattr(getattr(platform, "config", None), "home", ".")
    connected = apps.connected() if apps is not None else set()
    for app in APPS:
        on = bool(apps.tasks_on(app)) if apps is not None else False
        out.append({"app": app, "label": LABELS[app], "connected": app in connected, "tasks": on,
                    "today": app_work.counts(home, app)["tasks"] if on else 0})
    return out


def _line(row: dict[str, Any]) -> str:
    from ..mcpserver import app_work

    if not row["connected"]:
        return f"- {row['label']}: not connected."
    if not row["tasks"]:
        return f"- {row['label']}: connected; may not hand Jarvis tasks (off)."
    return (f"- {row['label']}: may hand Jarvis tasks (on); {row['today']} of {app_work.TASKS_PER_DAY} "
            "today.")


class AppTasksTool(Tool):
    name = READER
    description = (
        "List the other AI apps connected to Iron Jarvis (Claude desktop, Claude Code, Codex) and whether "
        "each may hand Jarvis tasks (the switch \"Let <app> hand Jarvis tasks\" under Other tools), with how "
        "many it handed in today. Reads only. Turning a switch ON is only the user's press on that app's "
        "row; app_tasks_off turns one off. `app` (optional): the one app the user asked about."
    )
    input_schema = {"type": "object", "properties": {"app": {"type": "string"}}}
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # The door opens the asked-about app's own row (Chat › Code for
        # Claude Code and Codex); the list always shows every app.
        app = _find(str((args or {}).get("app") or ""))
        door = href_for(app)
        try:
            rows = await asyncio.to_thread(_rows, self.platform)
        except Exception:  # noqa: BLE001 — said in words, never a traceback
            return ToolResult(ok=False, error="Your connected apps could not be read just now.",
                              data={"door": door, "app": app})
        lines = ["Which other apps may hand Jarvis tasks:", *(_line(r) for r in rows), ON_IS_A_PRESS]
        return ToolResult(ok=True, output="\n".join(lines), data={"apps": rows, "door": door, "app": app})


class AppTasksOffTool(R._RecordTool):
    name = WRITER
    RECORD = KIND
    description = (
        "Stop an app handing Jarvis tasks: turn OFF \"Let <app> hand Jarvis tasks\" for `app` (\"Claude "
        "desktop\", \"Claude Code\" or \"Codex\"; one app per call). The cards its tasks are waiting on in "
        "the bell are declined; tasks already running go on. It only ever turns the switch OFF: turning it "
        "on is the user's press on the app's row under Other tools. The change has an Undo the user presses."
    )
    input_schema = {
        "type": "object",
        "properties": {"app": {"type": "string"}},
        "required": ["app"],
    }

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("app") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        return _find(self._target(args))

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        got = await super().capture_undo(args, ctx)
        if got is None:
            return None
        desc = json.loads(got["pre_inline"])
        desc.pop("pressed", None)  # only perform_undo says a person pressed
        return {**got, "pre_inline": json.dumps(desc, default=str)}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..mcpserver.apps import APPS, LABELS

        app = _find(self._target(args))
        if app not in APPS:
            return ToolResult(ok=False, error=WHICH_APP, data={"door": HREF})
        now = await asyncio.to_thread(snap, self.platform, app)
        if not (now or {}).get("work"):
            return ToolResult(ok=False, error=f"{LABELS[app]} may not hand Jarvis tasks now, so nothing was changed.",
                              data={"door": href_for(app), "app": app})
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NOT_HERE, data={"door": href_for(app), "app": app})
        from fastapi import HTTPException

        from ..daemon.routes.work_map import change_app_tasks

        try:
            out = await change_app_tasks(d, app, False)
        except HTTPException as exc:
            return ToolResult(ok=False, error=str(exc.detail), data={"door": href_for(app), "app": app})
        return ToolResult(
            ok=True,
            output=f"{out.get('words') or ''} {ON_IS_A_PRESS}",
            data={
                "record_change": self._card("Switched off", f"{LABELS[app]} handing Jarvis tasks", "on", "off",
                                            f"app_tasks.{app}"),
                "door": href_for(app),
                "app": app,
            },
        )


def app_task_tools(platform: Any) -> list[Tool]:
    return [AppTasksTool(platform), AppTasksOffTool(platform)]


# --------------------------------------------------------------------------- #
# the words that bring them to a chat reply
# --------------------------------------------------------------------------- #
#: One of the apps, by its name.
_APP_NAME = re.compile(r"\b(?:claude\s+desktop|claude\s+code|codex|other\s+(?:ai\s+)?apps?)\b", re.IGNORECASE)
#: What the switch is about: tasks handed in, requests from it.
_TASK_WORDS = re.compile(
    r"\b(?:hand(?:s|ing)?\s+(?:jarvis|you|me|iron\s+jarvis)?\s*(?:tasks?|work)|tasks?\s+(?:from|to\s+jarvis)"
    r"|requests?\s+from|give\s+(?:jarvis|you)\s+(?:tasks?|work)|send(?:s|ing)?\s+(?:jarvis|you)\s+(?:tasks?|work))\b",
    re.IGNORECASE,
)
_OFF_VERB = re.compile(
    r"\b(?:stop|turn(?:ed)?\s+off|switch(?:ed)?\s+off|disable|block|revoke|disallow|forbid|prevent"
    r"|(?:don['’]?t|do\s+not|no\s+longer|never)\s+(?:let|allow))\b",
    re.IGNORECASE,
)
_ON_VERB = re.compile(r"\b(?:let(?!\s+(?:me|us)\b)|allow|permit|enable|turn\s+on|switch\s+on)\b", re.IGNORECASE)
_NOT_BEFORE_ON = re.compile(r"\b(?:don['’]?t|do\s+not|no\s+longer|never)\s+$", re.IGNORECASE)


def tools_for(text: str) -> list[str]:
    """The app-task tools a chat message asks for: the reader when it names
    one of the apps beside handing Jarvis tasks; the writer too when it asks
    to stop that. A question keeps the reader only. Pure; linear."""
    t = str(text or "")[:SCAN_CHARS]
    if not (_APP_NAME.search(t) and _TASK_WORDS.search(t)):
        return []
    out = [READER]
    if _OFF_VERB.search(t) and not R.is_question(t):
        out.append(WRITER)
    return out


def switch_on_asked(text: str) -> bool:
    """Does *text* ask to LET an app hand Jarvis tasks ("let Claude desktop
    hand you tasks")? That is the owner's press on the app's row (the page
    door ``app_tasks_on``), never chat's. Pure."""
    t = str(text or "")[:SCAN_CHARS]
    if not (_APP_NAME.search(t) and _TASK_WORDS.search(t)):
        return False
    for m in _ON_VERB.finditer(t):
        if not _NOT_BEFORE_ON.search(t[max(0, m.start() - 12):m.start()]):
            return True
    return False


_DESKTOP_NAME = re.compile(r"\bclaude\s+desktop\b", re.IGNORECASE)
_CODE_NAME = re.compile(r"\b(?:claude\s+code|codex)\b", re.IGNORECASE)
#: The page door's label when the words name only Claude Code or Codex.
CODE_ON_LABEL = "Turn it on in Chat › Code"


def on_door(text: str, door: dict[str, str]) -> dict[str, str]:
    """The page door ``app_tasks_on`` for *text*: Chat › Code when the words
    name Claude Code or Codex and not Claude desktop (their rows are drawn
    only there), else ``door`` as it is. Pure; linear."""
    t = str(text or "")[:SCAN_CHARS]
    if _CODE_NAME.search(t) and not _DESKTOP_NAME.search(t):
        return {**door, "href": CODE_HREF, "label": CODE_ON_LABEL}
    return door


ALL_PATTERNS = (_APP_NAME, _TASK_WORDS, _OFF_VERB, _ON_VERB, _NOT_BEFORE_ON, _DESKTOP_NAME, _CODE_NAME)
