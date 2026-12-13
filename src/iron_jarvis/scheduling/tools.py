"""Agent-facing scheduling tool (§19 tool interface, §25 cron).

``schedule_create`` lets an agent register its *own* durable scheduled task
through the tool loop. It is constructed with the assembled ``platform`` (like
:class:`~iron_jarvis.agents.delegate_tool.DelegateTool`) and acts on
``platform.scheduler``. ``schedule_tools(platform)`` builds it for registration.
"""

from __future__ import annotations

from typing import Any

from ..tools.base import Reversibility, Tool, ToolContext, ToolResult

#: 10-c: the card a schedule or a rule asks on when chat turns "Send its files
#: to my phone" on (the knob ``send_files``, scheduling/knobs.py; the rule's
#: ``ReflexRule.send_files``).
SEND_FILES_CARD = "Make “{name}” send the files it makes to your phone after each run"


def phone_files_check(name: str, *, what: str = "schedule", also: str = "") -> Any:
    """10-c (G10): the card for EVERY chat door that turns "Send its files to
    my phone" on (``schedule_create``, ``schedule_update``, ``reflex_create``,
    ``reflex_update``): a schedule or a rule that sends its files off this PC
    is the person's yes, never the model's argument alone. "Allow once"
    only, in every approval level ("Don't ask" included), refused in words
    where nobody can answer a card. ``also``: another card's words that ride
    first (making it live without a rehearsal). Turning it off asks nothing."""
    from ..tools.base import SpendCheck
    from ..webhooks.tools import ADDRESS_REASON

    words = SEND_FILES_CARD.format(name=str(name or "").strip()[:80] or f"this {what}")
    if also:
        words = f"{also}. {words}"
    return SpendCheck(ask=True, words=words, once_only=True, reason=ADDRESS_REASON,
                      dont_ask_skips=False, attended_only=True)


class ScheduleCreateTool(Tool):
    """Create a durable scheduled task (cron, one-time date, or interval)."""

    name = "schedule_create"
    description = (
        "Create a persistent scheduled task. Supply exactly one trigger: `cron` "
        "(a 5-field crontab string), `run_at` (an ISO-8601 datetime for a "
        "one-time fire), or `interval_seconds` (a fixed repeat period). For work "
        "to do on a schedule, give `task`: what to do each time, in the user's "
        "own words (e.g. 'pull together the list of flats with rent due this "
        "week'); it runs as an agent task at every fire, which finds the files "
        "and details then, so they need not be asked for first. To run a skill "
        "the user recorded in the browser, by itself in the Jarvis browser, give "
        "`task` plus `payload` {\"browser\": \"jarvis\", \"replay\": <the "
        "recording's name>}; the user then presses Allow on its row. To run a task saved "
        "from a program's window (desktop_save_task), give `task` plus `payload` {\"desktop\": "
        "<the saved task's name>}; it runs only after the user presses Allow on its row. For a task "
        "that must use a website with nobody there (read a page, or click and type "
        "where the user allowed it), give `browser` \"jarvis\" (no replay): the "
        "task's agent then works in the Jarvis browser, inside each site's yes; a "
        "site without one stops the run and the user is told what to say. Otherwise "
        "`kind` is 'workflow' (default — `payload` is a workflow definition) or "
        "'event' (`payload` carries the event to publish). A task schedule is rehearsed on its "
        "NEXT fire (nothing changes; the report comes to this chat) and runs for real only once "
        "the user keeps it, unless the user said to make it live now (rehearse_first false). "
        "`report_when` (a task schedule made in a chat): \"changed\" when the user wants to hear "
        "only when something changed (a fire with nothing new writes nothing), \"changed_brief\" "
        "for one short line when nothing did; leave it out to report every time. "
        "`payload.send_files` true (only when the user asked for the results on their phone) sends "
        "the files each run makes, or a recorded task's picture, to their phone after its outcome "
        "line; the user is asked first. "
        "Returns the created task name and its next run time."
    )
    permission_key = "schedule_create"
    # Calm UI redesign S5: a schedule made from chat has an Undo (it removes
    # the schedule) — settings.records holds the snapshot/restore.
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "cron": {"type": "string"},
            "run_at": {"type": "string"},
            "interval_seconds": {"type": "integer", "minimum": 1},
            "task": {"type": "string"},
            "kind": {"type": "string", "enum": ["task", "workflow", "event"]},
            "payload": {"type": "object"},
            "rehearse_first": {
                "type": "boolean",
                "description": (
                    "Default true: a task schedule's next fire runs as a rehearsal (nothing changes) "
                    "and it runs for real only once the user keeps it. false ONLY when the user said "
                    "to make it live now without a rehearsal."
                ),
            },
            "report_when": {"type": "string", "enum": ["always", "changed", "changed_brief"]},
            "browser": {
                "type": "string",
                "enum": ["jarvis"],
                "description": (
                    "A task schedule only: \"jarvis\" lets the task's agent use the Jarvis browser "
                    "with nobody there, inside each site's yes. Leave it out otherwise."
                ),
            },
        },
        "required": ["name"],
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        """Leap 06-c (review): this tool runs unasked, so a TASK schedule the
        model asks to make live at once (``rehearse_first: false``) asks the
        person on a card first (``rehearse_first.keep_live_check``): the
        model's argument alone never skips the rehearsal. Every other call
        has no opinion (no card, as before)."""
        import json as _json
        from types import SimpleNamespace

        from ..tools import rehearse_first as RF

        task = args.get("task")
        task = task.strip() if isinstance(task, str) else ""
        if (args.get("kind") or ("task" if task else "workflow")) != "task":
            return None
        payload = args.get("payload")
        if payload is not None and not isinstance(payload, dict):
            return None  # refused in words by execute
        payload = {**(payload or {}), **({"task": task} if task else {})}
        row = SimpleNamespace(kind="task", payload_json=_json.dumps(payload, default=str))
        skips = RF.asks_to_skip("schedule", row, args)
        from .knobs import silent_files_problem

        # 10-c review 3: beside "Don't notify" it is refused by the knob
        # check in words, so no card says its files will go to the phone.
        if payload.get("send_files") is True and not silent_files_problem(payload):
            # 10-c (G10): asked on a card (every level), refused in words
            # where nobody can answer one (``phone_files_check``).
            return phone_files_check(str(args.get("name") or ""),
                                    also=RF.keep_live_check().words if skips else "")
        return RF.keep_live_check() if skips else None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        from ..settings.records import capture_create_undo

        return await capture_create_undo(self.platform, "schedule", str(args.get("name") or ""))

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        from . import knobs as _knobs

        payload = args.get("payload")
        # Idea 39 (39-c): when it reports, checked BEFORE anything is made.
        from ..agents import report_shape as _shape

        report_when = args.get("report_when")
        if report_when is not None and (
            not isinstance(report_when, str) or report_when.strip().lower() not in _shape.REPORT_WHEN_VALUES
        ):
            return ToolResult(ok=False, error=_shape.UNKNOWN_WHEN_WORDS)
        report_when = _shape.clean_report_when(report_when)
        # v1.483.0: a plain TASK schedule from chat (the Schedules page could
        # always make one; this tool offered only a whole workflow definition,
        # so "every Monday at 8, pull together the rent list" became questions
        # instead of a schedule). The task runs as an agent task at each fire,
        # exactly like a task schedule made on the page; no new power (a
        # workflow can hold the same agent step).
        task = args.get("task")
        if task is not None and not isinstance(task, str):
            return ToolResult(ok=False, error="task must be the work to do each time, as text")
        task = (task or "").strip()
        kind = args.get("kind") or ("task" if task else "workflow")
        if kind == "task":
            if payload is not None and not isinstance(payload, dict):
                return ToolResult(ok=False, error="payload must be an object of schedule knobs")
            payload = dict(payload or {})
            if task:
                payload["task"] = task
            if args.get("browser") is not None:
                # Next leaps 07-c: the run's browser, checked with the other
                # knobs below (refused while the Jarvis browser is off, and
                # anything but "jarvis").
                payload["browser"] = args.get("browser")
            # Intent-first release 5: a kept list is written only by the
            # understanding step, never by the model's payload. What this
            # chat reply's own step read in the USER's message is kept with
            # the schedule for every run (never the task the model wrote).
            from ..capability_search import task_step as _ts

            _ts.scrub(payload)
            _kept = _ts.chat_step_list(ctx)
            if _kept is not None:
                payload[_ts.PAYLOAD_KEY] = _kept
            if not str(payload.get("task") or "").strip():
                return ToolResult(ok=False, error=(
                    "a task schedule needs `task`: what to do each time, in the user's own words"))
            # Leap 06-c: the mode is set by code (D-06.1: rehearse first
            # unless the user said not to), never by the model's payload.
            import json as _json
            from types import SimpleNamespace

            from ..tools import rehearse_first as RF

            payload.pop("mode", None)
            mode = RF.create_mode(
                "schedule", SimpleNamespace(kind="task", payload_json=_json.dumps(payload, default=str)),
                args.get("rehearse_first"),
            )
            if mode != RF.LIVE:
                payload["mode"] = mode
        elif task:
            return ToolResult(ok=False, error=(
                f"`task` makes a task schedule; leave `kind` out, or set it to 'task' (not {kind!r})"))
        elif args.get("browser") is not None:
            return ToolResult(ok=False, error="`browser` is for a task schedule (give `task`).")
        if report_when != _shape.REPORT_WHEN_ALWAYS and kind != "task":
            return ToolResult(ok=False, error=_shape.NOT_A_TASK_WORDS)
        # THE SCRIPT KNOB IS THE USER'S (v1.299.0): a pre-run command runs on
        # the host with the shell tool's confinement, so a schedule an AGENT
        # makes may never carry one — refused by name, before anything else
        # (v1.483.0: a TASK schedule made here could fire it, so this refusal
        # is what keeps it the user's).
        if isinstance(payload, dict) and payload.get("script") not in (None, {}):
            return ToolResult(ok=False, error=_knobs.SCRIPT_FROM_AGENT_REFUSAL)
        from ..providers.egress import local_only_now
        from .checks import ScheduleRefused, check_payload, local_only_problem

        # H-1 (north star 2): a schedule made INSIDE Local only work carries
        # Local only itself, on the knob a fire reads whatever becomes of its
        # chat (19-b's ``payload.local_only``; ``platform._dispatch_scheduled``
        # only ever turns it on, ``Scheduler.update_task`` never takes it off).
        # Its chat alone is not enough: a Local only rule's run reports to a
        # chat that is not Local only (05-b). Stamped BEFORE the add-time
        # check (H-1 review), so a Local only schedule whose runs would leave
        # this network is refused here in words, never made to fail each fire.
        # An event schedule's event carries it too (the bus's own mark).
        stamped = local_only_now()
        payload = stamp_local_only(payload)
        try:
            # The add-time rules the routes apply (``scheduling/checks``: the
            # agent, the account, the destinations, the knobs with
            # ``from_user=False``); the folder probe inside is blocking, so
            # off the loop.
            def _check() -> str:
                body = payload if isinstance(payload, dict) else {}
                problem = local_only_problem(self.platform, str(kind), body) if stamped else ""
                if not problem:
                    check_payload(self.platform, str(args.get("name") or ""), str(kind), body, from_user=False)
                return problem

            problem = await asyncio.to_thread(_check)
        except ScheduleRefused as exc:
            return ToolResult(ok=False, error=exc.detail)
        if problem:
            return ToolResult(ok=False, error=problem)
        from ..agents.chat_delivery import report_chat_for, stamp_when_linked

        # Review: a NEW chat's first turn reads its chat through the turn.
        report_chat = await asyncio.to_thread(report_chat_for, self.platform, ctx)
        try:
            # v1.505.0 (north-star 5.4): the row's write is off the loop too
            # (the scheduler is APScheduler's thread-safe BackgroundScheduler).
            rec = await asyncio.to_thread(
                self.platform.scheduler.add_task,
                args.get("name") or "",
                args.get("cron"),
                run_at=args.get("run_at"),
                interval_seconds=args.get("interval_seconds"),
                kind=kind,
                payload=payload,
                # Idea 39 (39-a): made in a chat, it reports there (D-39.1);
                # Stop reporting is on its row and on each report.
                chat_thread_id=report_chat,
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))

        next_run = rec.next_run.isoformat() if rec.next_run is not None else None
        data: dict[str, Any] = {
            "name": rec.name,
            "trigger_type": rec.trigger_type,
            "kind": rec.kind,
            "next_run": next_run,
        }
        card = _created_card(rec.name)
        from ..tools import rehearse_first as RF

        mode = RF.mode_of("schedule", rec)
        data["mode"] = mode
        if card and mode != RF.LIVE:
            card["rehearse"] = RF.card_view("schedule", rec.id, rec.name, mode)
        if report_when != _shape.REPORT_WHEN_ALWAYS:
            # Idea 39 (39-c): through the one writer (it reports only when
            # something changed, or one short line when nothing did).
            set_when = await asyncio.to_thread(
                _shape.set_report_when, self.platform.engine, "schedule", rec.id, report_when,
            )
            if not set_when.get("ok"):
                report_when = _shape.REPORT_WHEN_ALWAYS
        data["report_when"] = report_when
        reports = bool(getattr(rec, "chat_thread_id", ""))
        if not reports:
            # Review: the page names a new chat a moment after its first
            # question; the schedule reports there once it does.
            reports = await stamp_when_linked(self.platform, ctx, "schedule", rec.id)
        if card:
            if reports:
                # Idea 39 (39-a): the card says where its results will go.
                card["new"] = f"{card.get('new') or 'created'} \u00b7 {REPORTS_HERE_CARD}"
            data["record_change"] = card
        data["reports_here"] = reports
        return ToolResult(
            ok=True,
            output=f"scheduled task '{rec.name}' (next run: {next_run})"
            + (f"; {REPORTS_HERE_WORDS}" if reports else "")
            + (f"; it reports: {_shape.report_when_words(report_when).lower()}"
               if report_when != _shape.REPORT_WHEN_ALWAYS else "")
            + (f". {RF.READY_WORDS}: {RF.waiting_words('schedule', mode)}" if mode != RF.LIVE else ""),
            data=data,
        )


#: v1.486.0: how many schedules ``schedule_list`` shows at most.
LIST_MAX = 50
_DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


def _clock(minute: str, hour: str) -> str | None:
    if not (minute.isdigit() and hour.isdigit()):
        return None
    h, m = int(hour), int(minute)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _day_words(field: str) -> str | None:
    if field in ("1-5", "MON-FRI", "mon-fri"):
        return "every weekday"
    if field in ("0,6", "6,0", "SAT,SUN", "sat,sun"):
        return "every weekend day"
    names = []
    for part in field.split(","):
        if not part.isdigit() or int(part) > 7:
            return None
        names.append(_DAYS[int(part) % 7])
    return "every " + " and ".join(names) if names else None


def when_words(rec: Any) -> str:
    """The schedule's timing in plain words, with the exact trigger kept.

    Common cron shapes are said in words ("every day at 8:00 AM"); anything
    else is given as it is stored ("cron 0 */2 * * 1"), never guessed.
    """
    kind = getattr(rec, "trigger_type", "cron")
    if kind == "date":
        at = getattr(rec, "run_at", None)
        return f"once, at {at.isoformat() if at is not None else 'an unknown time'}"
    if kind == "interval":
        secs = int(getattr(rec, "interval_seconds", 0) or 0)
        for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
            if secs and secs % size == 0:
                n = secs // size
                return f"every {n} {unit}{'' if n == 1 else 's'}"
        return f"every {secs} seconds"
    cron = str(getattr(rec, "cron", "") or "").strip()
    parts = cron.split()
    if len(parts) == 5:
        minute, hour, dom, month, dow = parts
        at = _clock(minute, hour)
        if at and month == "*":
            if dom == "*" and dow == "*":
                return f"every day at {at} (cron {cron})"
            if dom == "*":
                days = _day_words(dow)
                if days:
                    return f"{days} at {at} (cron {cron})"
            if dow == "*" and dom.isdigit():
                return f"on day {int(dom)} of every month at {at} (cron {cron})"
    return f"cron {cron}"


def _does_words(rec: Any) -> str:
    try:
        payload = rec.decoded_payload()
    except Exception:  # noqa: BLE001 — a bad payload still lists the schedule
        payload = {}
    if rec.kind == "task":
        task = " ".join(str(payload.get("task") or "").split())
        return f"does: {task[:200]}" if task else "a task schedule with no task"
    if rec.kind == "event":
        return f"publishes the event {payload.get('event') or payload.get('type') or '(unnamed)'}"
    name = payload.get("name") if isinstance(payload, dict) else None
    return f"runs the workflow {name}" if name else "runs a workflow"


class ScheduleListTool(Tool):
    """List the scheduled tasks, so a schedule can be found by what it does."""

    name = "schedule_list"
    description = (
        "List the user's scheduled tasks (the Schedules page): each one's name, when it runs "
        "in plain words, what it does, whether it is on or paused, and its next run and how "
        "the last run went. Call it to find which schedule the user means ('the daily 8 "
        "o'clock reminder') before changing one with schedule_update or schedule_delete, "
        "which take the schedule's name. It only reads."
    )
    permission_key = "schedule_list"
    reversibility = Reversibility.READONLY
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Optional words to keep only schedules whose name or work holds them.",
            },
        },
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        scheduler = getattr(self.platform, "scheduler", None)
        if scheduler is None:
            return ToolResult(ok=False, error="Schedules are not available here.")
        rows = await asyncio.to_thread(scheduler.list)
        words = [w for w in str(args.get("query") or "").lower().split() if w]
        lines: list[str] = []
        results: list[dict[str, Any]] = []
        for rec in rows:
            # H-1 review: a Local only schedule's task words reach only a turn
            # that may be handed a Local only chat's text (and a query cannot
            # match them either).
            when = when_words(rec)
            does = f"does: {LOCAL_ONLY_DOES}" if kept_home_from_turn(rec) else _does_words(rec)
            text = f"{rec.name} {does}".lower()
            if words and not all(w in text for w in words):
                continue
            state = "on" if rec.enabled else "paused"
            nxt = rec.next_run.isoformat() if rec.next_run is not None and rec.enabled else ""
            last = rec.last_status or "never run"
            lines.append(
                f"- {rec.name}: {when}; {does}; {state}"
                + (f"; next run {nxt}" if nxt else "")
                + f"; last run: {last}"
            )
            results.append({
                "name": rec.name, "when": when, "does": does, "enabled": bool(rec.enabled),
                "next_run": nxt or None, "last_status": rec.last_status or "",
            })
        total = len(results)
        if not rows:
            return ToolResult(ok=True, output="There are no scheduled tasks.", data={"schedules": []})
        if not results:
            return ToolResult(
                ok=True,
                output=f"No scheduled task matches {args.get('query')!r}. All {len(rows)}: "
                + ", ".join(r.name for r in rows[:LIST_MAX]),
                data={"schedules": []},
            )
        shown = lines[:LIST_MAX]
        more = f"\n…and {total - LIST_MAX} more." if total > LIST_MAX else ""
        return ToolResult(
            ok=True,
            output=f"{total} scheduled task{'' if total == 1 else 's'}:\n" + "\n".join(shown) + more,
            data={"schedules": results[:LIST_MAX]},
        )


def stamp_local_only(payload: Any) -> Any:
    """H-1: ``payload`` with ``local_only: True`` when the call runs inside
    Local only work (``egress.local_only_now``), else ``payload`` unchanged
    (never a ``local_only`` written False: a stored True stays, see
    ``Scheduler.update_task``). The one stamp every schedule door a run can
    use applies (``schedule_create``, ``schedule_update``'s new payload,
    ``workflow_schedule``). A COPY; never raises."""
    from ..providers.egress import local_only_now

    if not local_only_now():
        return payload
    return {**(payload if isinstance(payload, dict) else {}), "local_only": True}


#: H-1 review: how a Local only schedule (``payload.local_only``) is named in
#: its fire's line to every destination (the phone included): never by the
#: name the Local only work that made it gave it (the night tasks' rule,
#: ``night_morning.LOCAL_ONLY_TITLE``).
LOCAL_ONLY_SCHEDULE_TITLE = "A Local only schedule"
#: H-1 review: what a Local only record does, said to a turn that may not be
#: handed a Local only chat's text (``egress.may_recall_local_only_chats``):
#: ``schedule_list`` and ``start_list`` (05-b review 4's rule).
LOCAL_ONLY_DOES = "a Local only task"


def kept_home_from_turn(rec: Any) -> bool:
    """H-1 review: must ``rec`` (a schedule) keep what it does out of THIS
    turn's answer? It is Local only (``payload.local_only``; a payload that
    cannot be read counts as Local only) and the turn may not be handed a
    Local only chat's text. Never raises."""
    from ..providers.egress import may_recall_local_only_chats

    if may_recall_local_only_chats():
        return False
    try:
        payload = rec.decoded_payload()
    except Exception:  # noqa: BLE001 - unreadable: fail closed
        return True
    return isinstance(payload, dict) and payload.get("local_only") is True


#: Idea 39 (39-a): the words on a create card when the record reports here.
REPORTS_HERE_CARD = "Reports here"
#: Idea 39 (39-a): what a schedule made in a chat tells the model and the user.
REPORTS_HERE_WORDS = (
    "it reports each result in this chat (Stop reporting is on its row and on each report)"
)


def _created_card(name: str) -> dict[str, Any] | None:
    try:
        from ..settings.records import create_card

        return create_card("schedule", name, "created")
    except Exception:  # noqa: BLE001 — a card never fails the tool
        return None


def schedule_tools(platform) -> list[Tool]:
    """Build the scheduling tools bound to the assembled ``platform``."""
    return [ScheduleCreateTool(platform), ScheduleListTool(platform)]
