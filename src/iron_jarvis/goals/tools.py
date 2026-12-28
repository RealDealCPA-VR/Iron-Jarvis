"""``goal_start``: start, from chat, a goal Jarvis keeps at until it is done
(leap 08-a, idea 08).

ONE chat door for a goal that WORKS: one of the user's own agents works on
it in tries, Jarvis decides after each try whether it is done (D-08.1, by
``goals/checker``: the checks derived by code from "Done when", then a second
model that tries to prove it is NOT done; with no real model chosen, "Only
you can mark this done"), and it pauses ONCE when its budget is reached
(``GoalEngine.run_iteration``). ``goal_add`` keeps recording an intent the
autonomy loop reads; its description points work that must be kept at here.

Ask tier (a card, in the stream lane; the POST lane cannot show one, so it
never arms this tool), with an Undo that removes the goal and stops a try in
flight (``records.restore("goal_contract")`` -> ``GoalEngine.delete_goal``).
Made inside Local only work, the goal is Local only on every try (H-1's
knob, ``GoalContractRecord.local_only``), and one whose tries would leave
this network is refused at the door, never made to fail each try. Its first
try starts at once, after the card's yes (approve once, then it carries on);
a schedule, if given, brings the next ones.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..core.logging import get_logger
from ..tools.base import Reversibility, SpendCheck, Tool, ToolContext, ToolResult

log = get_logger("goals.tools")

#: The budget a goal from chat gets when the request names none: the chat
#: card's own default (``GoalContractCard.GOAL_DEFAULT_BUDGET_DOLLARS``),
#: small enough that a runaway goal is a nuisance, not a bill; said on the
#: card and in the answer.
DEFAULT_BUDGET_DOLLARS = 2.0

#: H-1 (as ``scheduling/checks.LOCAL_ONLY_SCHEDULE``): what a goal set up
#: INSIDE Local only work answers when its tries would leave this network.
LOCAL_ONLY_GOAL = (
    "This work is Local only, so a goal it sets up may run only on a model on this PC or your own "
    "network, and {model} is not one, so every try would be refused. Nothing was made. Name an agent "
    "that runs on a model on this PC or your network, or set it up from a chat that is not Local only."
)

#: Who works on it when the request names no agent.
DEFAULT_WORKER = "Iron Jarvis"
#: Leap 08-d: who works on it when the goal is given to the team.
TEAM_WORKER_WORDS = "the team"


def _clean(value: Any, cap: int = 4000) -> str:
    return " ".join(str(value or "").split())[:cap]


def _budget_of(raw: Any) -> "float | None":
    """The dollars a call's ``budget`` gives: :data:`DEFAULT_BUDGET_DOLLARS`
    when it names none, ``None`` when it is not a finite number above 0
    (``execute`` refuses it in words). The one reading the card and the tool
    share."""
    import math

    if raw in (None, ""):
        return DEFAULT_BUDGET_DOLLARS
    if isinstance(raw, bool):
        return None
    try:
        budget = float(raw)
    except (TypeError, ValueError):
        return None
    return budget if math.isfinite(budget) and budget > 0 else None


def goal_cost_words(budget: float, *, checker: bool, first_try_now: bool = True) -> str:
    """G10: the card's words on what a goal from chat may spend, in plain
    words and only what the engine does: its budget in dollars, checked
    BEFORE each try (review 4: no try has a dollar cap of its own, so the try
    that reaches the budget can go past it), when its first try starts (on
    the yes; leap 06-c review: a goal that waits to be kept starts none until
    it is rehearsed or kept, ``first_try_now`` False), and (when a real model
    checks it, D-08.1) that the check after each try is one small model call
    counted in that budget. Pure."""
    when = (
        "Its first try starts as soon as you say yes" if first_try_now
        else "Its first try waits for you to rehearse it or keep it"
    )
    words = (
        f"This goal's budget is ${budget:.2f}, checked before each try, so the try that reaches it "
        f"may go past it. {when}"
    )
    if checker:
        words += ", and the check after each try is one small model call, counted in that budget"
    return words + "."


def wakes_of(args: dict[str, Any]) -> list[dict[str, Any]]:
    """Leap 08-c: the starts a ``goal_start`` / ``goal_update`` call names
    (``watch_page`` first, then ``wake_on``), unchecked. Pure."""
    out: list[dict[str, Any]] = []
    page = _clean(args.get("watch_page"), 2000)
    if page:
        out.append({"kind": "page_changed", "url": page})
    raw = args.get("wake_on")
    if isinstance(raw, dict):
        raw = [raw]
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("kind"):
            out.append({k: item[k] for k in ("kind", "match", "url") if item.get(k)})
    return out


def wake_card_words(args: dict[str, Any]) -> str:
    """Leap 08-c: the card's line on what wakes the goal ("" for none).
    Pure."""
    from .wake import clean_wakes, wake_words

    try:
        on = clean_wakes(wakes_of(args))
    except ValueError:
        return ""
    words = wake_words({"on": on})
    if not words:
        return ""
    reads = any(e.get("kind") == "page_changed" for e in on)
    return (
        words.rstrip(".") + ", at most one try every 15 minutes"
        + ("; the page is read at most every 15 minutes, only while the goal runs" if reads else "")
        + "."
    )


def goal_cost_note(budget: float) -> str:
    """The short form the ledger row and the bell carry (``SpendCheck.
    cost_note``), with the same promise as :func:`goal_cost_words`. Pure."""
    return f"budget ${budget:.2f}, checked before each try"


def local_only_refusal(platform: Any, agent: str = "") -> str:
    """H-1: :data:`LOCAL_ONLY_GOAL` when a Local only goal's tries would run
    on a model off this network (so every try would be refused), else "".
    The one rule ``goal_start`` and ``POST /goals`` (the chat's Make it a
    goal card in a Local only chat) both refuse at the door with. BLOCKING
    (an agent read)."""
    from ..providers import egress
    from ..scheduling.checks import _shown_model
    from ..scheduling.offers import _model_stays_home
    from .checker import work_model

    provider, model = work_model(platform, agent)
    gone = egress.peer_gone_name(provider, getattr(platform, "providers", None))
    if gone:
        # Next leaps 42-a review round 7: a model a paired computer no longer
        # shares is not off this network, and no chat can make it run: what
        # really happened, by the computer's name. Still nothing is made.
        return gone_goal_words(platform, agent, provider, gone)
    if _model_stays_home(platform, provider, model):
        return ""
    return LOCAL_ONLY_GOAL.format(model=_shown_model(platform, provider, model))


def gone_goal_words(platform: Any, agent: str, provider: str, computer: str) -> str:
    """The refusal of a goal whose tries would run on a model *computer* no
    longer shares (42-a review round 7): its sentence, "Nothing was made.",
    and the one way on (another agent, or another default model). Never
    raises."""
    from ..providers.failure_words import peer_gone_words

    own = False
    name = " ".join(str(agent or "").split())
    if name:
        try:
            rec = platform.agents_registry.get(name)
            own = rec is not None and str(getattr(rec, "provider", "") or "").strip() == provider
        except Exception:  # noqa: BLE001 - a builtin, or none: the default
            own = False
    fix = "Name an agent that runs on another model." if own else "Pick another default model in Settings."
    return f"{peer_gone_words(computer)} Nothing was made. {fix}"


class GoalStartTool(Tool):
    """Start a goal one of the user's agents keeps at until it is done."""

    name = "goal_start"
    description = (
        "Start a GOAL Iron Jarvis keeps working at until it is DONE: work the user wants KEPT AT "
        "('keep chasing the suppliers until every quote is in', 'keep at the migration until the "
        "tests pass'). One of the user's own agents (`agent`, by its name; none = Iron Jarvis; "
        "'team' = the whole team, each try one objective Jarvis splits among the agents) "
        "works on it in tries; the first try starts at once and `schedule` (a cron line such as "
        "'0 9 * * *', daily at 9) brings the next ones. After each try Jarvis checks whether it is "
        "done: `done_when` says what done looks like (a file it must make and words its report must "
        "say, each in quotes: '\"Q3 summary.xlsx\" is made and it says \"all quotes in\"'), and a second model "
        "tries to prove it is not done (one small model call per try, counted in the budget); with "
        "no model chosen, only the user can mark it done. It pauses once its `budget` (in dollars, "
        "default 2; checked before each try, so the try that reaches it may go past it) is reached. "
        "It starts as 'Ready to rehearse' (no try runs for real until the user rehearses it or "
        "keeps it) unless the user said to start it for real now (rehearse_first false). "
        "It can also WAKE when something relevant happens: `watch_page` (a public web page whose "
        "change starts a try, read at most every 15 minutes) or `wake_on` (an email, a file in a "
        "watched folder, a download, a calendar event, a webhook call, another task ending short), "
        "at most one try every 15 minutes; a try that changes nothing says nothing (`tell`). "
        "Asks first; Undo removes the goal. For an intent Jarvis should only "
        "keep in mind (never work on), use goal_add."
    )
    permission_key = "goal_start"
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "The goal, in the user's own words."},
            "done_when": {
                "type": "string",
                "description": (
                    "What done looks like: a file it must make and words its report must say, each in "
                    "quotes, as the user said them ('\"Q3 summary.xlsx\" is made and it says \"all quotes in\"')."
                ),
            },
            "agent": {"type": "string", "description": (
                "One of the user's own agents, by name; empty = Iron Jarvis; 'team' = the whole team "
                "(each try is one objective, its cost every member's)."
            )},
            "schedule": {"type": "string", "description": "A cron line for the next tries; empty = only when asked."},
            "budget": {"type": "number", "exclusiveMinimum": 0, "description": "Its budget in dollars, checked before each try."},
            "rehearse_first": {
                "type": "boolean",
                "description": (
                    "Default true: the goal waits as 'Ready to rehearse' and no try runs for real until the "
                    "user rehearses it or keeps it. false ONLY when the user said to start it for real now "
                    "without a rehearsal."
                ),
            },
            "browser": {
                "type": "string",
                "enum": ["jarvis"],
                "description": (
                    "\"jarvis\" when the work uses the Jarvis browser (Iron Jarvis's own browser, with the "
                    "user's sign-ins): its tries read and act there with nobody there, only on sites the "
                    "user allowed. Never the user's own browser."
                ),
            },
            "watch_page": {
                "type": "string",
                "description": (
                    "A public web page (https://…) to watch: when its text changes, the goal wakes for one "
                    "try. Read at most every 15 minutes, only while the goal runs."
                ),
            },
            "wake_on": {
                "type": "array",
                "description": "Other things that wake it for one try (at most 5).",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["email", "file", "download", "calendar", "webhook", "run_ended"],
                        },
                        "match": {"type": "string", "description": "Words it must mention; empty = any."},
                    },
                    "required": ["kind"],
                },
            },
            "tell": {
                "type": "string",
                "enum": ["on_change", "less"],
                "description": (
                    "When its tries report in this chat: on_change (default: only a try that changed "
                    "something, a few a day, and its finish) or less (only when it finishes or needs you)."
                ),
            },
        },
        "required": ["text"],
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """G10 (review, 08-a round 3): the card says what the goal may spend
        (its budget, the default when the request names none, and the
        checker's one small model call per try), every time: no "Always", no
        Auto judge, an unattended run refuses (unattended work that spends,
        like the night shift's queue). "Don't ask" keeps its own posture.
        ``None`` for a call ``execute`` refuses in words (the ordinary card)."""
        if not _clean(args.get("text")):
            return None
        budget = _budget_of(args.get("budget"))
        if budget is None:
            return None
        from . import checker as C

        try:
            provider, _model = await asyncio.to_thread(C.work_model, self.platform, _clean(args.get("agent"), 80))
            checker = C.real_model(provider)
        except Exception:  # noqa: BLE001 — unsure: say the checker's cost too
            checker = True
        # Leap 06-c (review): "start it for real now" (``rehearse_first:
        # false``) is the person's yes on THIS card, which says so; the
        # model's argument alone never skips the rehearsal.
        from ..tools import rehearse_first as RF

        now = RF.asks_to_skip("goal", None, args)
        words = goal_cost_words(budget, checker=checker, first_try_now=now)
        # Leap 08-c: the card says what wakes it, and how often at most.
        woken = wake_card_words(args)
        if woken:
            words = f"{words} {woken}"
        return SpendCheck(
            ask=True,
            words=f"{words} {RF.KEEP_LIVE_NEW_WORDS}." if now else words,
            cost_note=f"{goal_cost_note(budget)}; {RF.KEEP_LIVE_NOTE}" if now else goal_cost_note(budget),
            dont_ask_skips=True,
            attended_only=True,
        )

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        # The store mints the goal's id, so the capture is named after the
        # write (``bind_created``); Undo removes the goal (and stops its try).
        from ..settings.records import capture_create_undo

        return await capture_create_undo(self.platform, "goal_contract", "", pending=True)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        engine = getattr(self.platform, "goal_engine", None)
        if engine is None:
            return ToolResult(ok=False, error="Goals are not available right now.")
        text = _clean(args.get("text"))
        if not text:
            return ToolResult(ok=False, error="A goal needs its words: what should be kept at until it is done.")
        done_when = _clean(args.get("done_when"), 400)
        agent = _clean(args.get("agent"), 80)
        schedule = _clean(args.get("schedule"), 120)
        budget = _budget_of(args.get("budget"))
        if budget is None:
            return ToolResult(
                ok=False, error="budget is the goal's budget in dollars, checked before each try, as a number above 0."
            )

        from ..providers.egress import local_only_now
        from . import checker as C

        # H-1: made inside Local only work, it is Local only on every try.
        local_only = local_only_now()
        # Leap 06-c (D-06.1): rehearse first unless the user said not to.
        from ..tools import rehearse_first as RF

        mode = RF.create_mode("goal", None, args.get("rehearse_first"))
        wake_on = wakes_of(args)
        # Next leaps 07-c: a goal whose tries use the Jarvis browser.
        from ..browser import unattended as _unattended

        try:
            browser = _unattended.check_value(args.get("browser"))
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        refused = _unattended.turn_on_refusal(self.platform) if browser else ""
        if refused:
            # 07-c review: never from a paired phone, never while it is off.
            return ToolResult(ok=False, error=refused)

        def _plan() -> tuple[dict[str, Any], str, str]:
            if local_only:
                problem = local_only_refusal(self.platform, agent)
                if problem:
                    return {}, "", problem
            if wake_on:
                # Leap 08-c: a public page only, none for Local only work, and
                # a start this computer hears (said with what sets it up).
                from .wake import wakes_problem

                problem = wakes_problem(wake_on, platform=self.platform, local_only=local_only)
                if problem:
                    return {}, "", f"Nothing was made: {problem.rstrip('.')}."
            verifier, words = C.default_verifier(self.platform, done_when, agent_name=agent)
            return verifier, words, ""

        verifier, checker_words, problem = await asyncio.to_thread(_plan)
        if problem:
            return ToolResult(ok=False, error=problem)

        from ..agents.chat_delivery import report_chat_for, stamp_when_linked

        # Idea 39 (39-a): made in a chat, each try reports there.
        report_chat = await asyncio.to_thread(report_chat_for, self.platform, ctx)
        # Intent-first release 5: what THIS chat reply's own step read in the
        # user's message is kept with the goal for every try (never the
        # contract text the model wrote).
        import json as _json

        from ..capability_search.task_step import chat_step_list

        _kept = chat_step_list(ctx)
        try:
            record = await engine.create_goal(
                understood_json=_json.dumps(_kept, ensure_ascii=True, sort_keys=True) if _kept else "",
                name=text[:60],
                contract_text=text,
                agent_name=agent,
                project_id=getattr(ctx, "project_id", None) or None,
                schedule=schedule,
                budget={"max_dollars": budget},
                verifier=verifier,
                origin="chat",
                chat_thread_id=report_chat,
                done_when=done_when,
                local_only=local_only,
                mode=mode,
                wake_on=wake_on,
                tell=str(args.get("tell") or ""),
                browser=browser,
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))

        reports = bool(getattr(record, "chat_thread_id", ""))
        if not reports:
            # A NEW chat's first turn: it reports there once the page names it.
            reports = await stamp_when_linked(self.platform, ctx, "goal", record.id)
        from .models import names_the_team

        worker = TEAM_WORKER_WORDS if names_the_team(agent) else (agent or DEFAULT_WORKER)
        lines = [
            f"Who works on it: {worker}",
            f"Done when: {done_when}" if done_when else "Done when: not said",
            checker_words,
            f"Budget: ${budget:.2f}, checked before every try; it pauses when it is reached",
        ]
        from .wake import TELL_WORDS, norm_tell, wake_words

        woke = wake_words(record.decoded_wake())
        if woke:
            # Leap 08-c: what wakes it, and when it tells you.
            lines.append(woke.rstrip(".") + ", at most one try every 15 minutes")
            lines.append(TELL_WORDS[norm_tell(record.tell)].rstrip("."))
        card_new = "; ".join(lines[:2] + [f"budget ${budget:.2f}"])
        data: dict[str, Any] = {
            "goal_id": record.id,
            "verifier": verifier.get("kind"),
            "agent": worker,
            "done_when": done_when,
            "reports_here": reports,
        }
        try:
            from ..scheduling.tools import REPORTS_HERE_CARD
            from ..settings.records import bind_created, create_card

            bind_created(record.id)
            card = create_card(
                "goal_contract", record.id,
                f"{card_new} · {REPORTS_HERE_CARD}" if reports else card_new,
                label=f"Goal “{record.name}”",
            )
        except Exception:  # noqa: BLE001 — a card never fails the tool
            card = None
        waits = mode != RF.LIVE
        if card:
            if waits:
                # Leap 06-c: the card's Ready-to-rehearse section (Rehearse,
                # Keep it without rehearsing, Undo).
                card["rehearse"] = RF.card_view("goal", record.id, record.name, mode)
            data["record_change"] = card
        data["mode"] = mode
        # Review: Emergency stop refuses every try, so the answer never says
        # a try "starts now" that its first gate would refuse.
        held = "" if waits else self._emergency_stop(engine, record.id)
        started = False if (held or waits) else self._start_first_try(engine, record.id)
        if waits:
            timing = f"{RF.READY_WORDS}: {RF.GOAL_FIRST_WORDS.rstrip('.')}"
        elif held:
            timing = (
                f"Its first try did not start: {held.rstrip('.')}. Once Emergency stop is off, "
                + (f"its schedule ({schedule}) brings the tries, or press Run now on Autonomy" if schedule
                   else "press Run now on Autonomy")
            )
        elif started:
            timing = "Its first try was asked to start now" + (
                f"; the next ones follow its schedule ({schedule})" if schedule
                else "; press Run now on Autonomy for another"
            )
        else:
            timing = "Its first try could not start now; press Run now on Autonomy"
        from ..scheduling.tools import REPORTS_HERE_WORDS

        output = (
            f"Started the goal '{record.name}'. " + ". ".join(lines) + f". {timing}."
            + (f" It {REPORTS_HERE_WORDS.removeprefix('it ')}." if reports else "")
        )
        return ToolResult(ok=True, output=output, data=data)

    @staticmethod
    def _emergency_stop(engine: Any, goal_id: str) -> str:
        """Emergency stop's sentence when it is on (a try would be refused at
        its first gate, ``run_iteration``), else "". Never raises."""
        try:
            from .engine import _goal_origin

            stop = getattr(engine.orch, "emergency_stop_reason", None)
            return str(stop(_goal_origin(goal_id)) or "") if callable(stop) else ""
        except Exception:  # noqa: BLE001 — unsure: the try's own gate still holds
            return ""

    def _start_first_try(self, engine: Any, goal_id: str) -> bool:
        return _launch_first_try(self.platform, engine, goal_id)


def _launch_first_try(platform: Any, engine: Any, goal_id: str) -> bool:
    """The goal's FIRST try, now, in the background (the card's yes was
    the consent: approve once, then it carries on). Through the
    daemon's managed launcher when there is one (registered for cancel
    and a clean shutdown), else a bare task. Every gate of a try still
    applies inside (``run_iteration``: Emergency stop, the budget, the
    agent). True when it was launched; never raises."""
    try:
        coro = engine.run_iteration(goal_id)
        orch = getattr(platform, "orchestrator", None)
        spawn = getattr(orch, "spawn_managed", None)
        if callable(spawn):
            return spawn(f"goal-start:{goal_id}", coro) is not None
        task = asyncio.ensure_future(coro)
        _FIRST_TRIES.add(task)
        task.add_done_callback(_FIRST_TRIES.discard)
        return True
    except Exception:  # noqa: BLE001 — the goal is made; Run now still works
        log.warning("goal %s: its first try did not start", goal_id, exc_info=True)
        return False


async def start_first_try(platform: Any, engine: Any, goal_id: str) -> str:
    """Leap 06-c: a goal that waited to be kept is kept: its first try
    starts now (the same launcher ``goal_start`` uses; every gate of a try
    is inside). Returns the sentence for the answer. Never raises."""
    held = GoalStartTool._emergency_stop(engine, goal_id)
    if held:
        return f"Its first try did not start: {held.rstrip('.')}."
    if _launch_first_try(platform, engine, goal_id):
        return "Its first try was asked to start now."
    return "Its first try could not start now; press Run now on Autonomy."


#: Strong refs to first tries started with no managed launcher (bare
#: platforms), until they settle.
_FIRST_TRIES: set = set()


def goal_start_tools(platform) -> list[Tool]:
    """The goal tools bound to the assembled ``platform``."""
    return [GoalStartTool(platform)]
