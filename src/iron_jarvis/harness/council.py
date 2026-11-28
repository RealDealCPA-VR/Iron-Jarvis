"""THE COUNCIL WITH TOOLS, FROM CHAT › CODE (next leaps 23-a, R3.7 of the
build-out plan; ``docs/next-leaps/06-coding-proof-council-board-landing.md``,
idea 23 "Race the tools").

One task, done several ways at once: the user's own coding tools (Claude
Code, Codex, Pi, OpenCode, Grok, Antigravity — whichever is installed and
signed in) and Jarvis on a model, each in ITS OWN COPY OF THE FOLDER. Today's
"Try on several models" is the same idea and the same name now (D-23.1): the
box's chip reads **Council…**, and each try is an **attempt**.

WHAT IS NEW HERE, AND WHAT IS NOT. ``harness/attempts`` keeps the copies,
the card, Keep and Discard all, unchanged; a council is an attempts turn
whose plan carries :class:`Run`. This module holds the words, the START CARD
and the TOOL RUNNER:

* **The start card** (:func:`prepare`, ``POST /build/sessions/{id}/council/
  plan`` reads only): per seat where it runs and what it costs (this PC /
  your network / cloud; free / your plan / pay per use, ``VOCABULARY.md``),
  the account's usage window AS LAST READ (cached only, never a vendor
  call), the ONE check command every attempt is judged by, and "About three
  times the usage of one reply". Every refusal is said here, before anything
  starts: a tool that is not installed or not signed in, a cloud tool under
  Local only, a tool with no mode as strict as the session's, a pay-per-use
  seat past the pay-per-use limit, a model ``attempts.check_target``
  refuses. ``POST .../council/start {plan_id}`` starts ONLY what the card
  showed: the plan id proves the card was seen, and a seat whose cost,
  account or the check that changed since is refused in words
  (:data:`PLAN_CHANGED`) — never a pay-per-use seat the card did not show.
* **A tool attempt** (:func:`run_tool`): a REAL Build › Code session of that
  tool, made in the attempt's own copy (``svc.create`` the way
  ``hosted/handoff.start`` makes a helper: never looser than the session's
  permission level, never Full access, an account of the session's account
  group), marked ``council_of = "<thread>:<turn>"`` and titled "Council:
  <task>". Its first message is the task in the user's words, and when the
  session already talked, Release C's written hand-off of it
  (``hosted/tool_switch.build``, from Iron Jarvis's own record, fenced as
  data). Its permission cards are ITS OWN session's (the bell lists them and
  opens it): the council never answers them. Stop on the council stops it.
* **The check** (:func:`check_copy`): when an attempt ends, Iron Jarvis runs
  the folder's ONE check command in that attempt's copy itself
  (``hosted/proof.run_checks``, bounded, killed as a tree, below-normal
  priority), so every attempt is judged by the same test. A command the
  user never said yes to in this folder runs only because the start card
  showed it and the user pressed Start (for this council only; nothing is
  kept). No command, or the folder's tests turned off: no check, said.

Usage of a tool attempt is what the tool itself reported (its ``usage``
events, ``hosted/panes.totals``), never priced here. Nothing a model does
starts a council: only the start card's Start (a person's press).

The council's suggestion and the reviewer (23-b), Build › Code and chat
(23-c), a plain folder (23-d) and the night (23-e) are later phases.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

log = logging.getLogger(__name__)

#: The card's name on screen (D-23.1: "the council" is the name).
TITLE = "The council"
#: A seat is a coding tool or a model.
KIND_TOOL = "tool"
KIND_MODEL = "model"
#: How long a start card's plan stays good (then it is read again).
PLAN_TTL_S = 15 * 60
MAX_PLANS = 64
#: The longest a tool attempt may work when the session sets no time cap.
TOOL_MAX_S = 3 * 60 * 60
#: How often a waiting tool attempt's row is said again.
LOOK_S = 1.0
#: Stop waits this long for a tool to end its reply.
STOP_WAIT_S = 20.0
#: The member session's first message, at most.
TASK_CHARS = 20_000

#: The tools whose work always runs in the cloud (their vendor's service).
CLOUD_TOOLS = frozenset({"claude-code", "codex", "grok", "antigravity"})

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

NO_SEATS = "Pick who should do it: a coding tool or a model. Nothing started."
TOO_MANY = "The council takes at most three attempts. Pick up to three; nothing started."
NO_TASK = "Say what the council should do. Nothing started."
TWICE = "{label} is picked twice. Pick each tool or model once; nothing started."
TOOL_UNKNOWN = "“{name}” is not one of your coding tools or models. Pick from the list; nothing started."
TOOL_NOT_INSTALLED = "{label} is not installed on this PC, so it cannot be one of the council. Nothing started."
TOOL_SIGNED_OUT = (
    "{label} is not signed in on this PC, so it cannot be one of the council. Sign in to it in "
    "Settings › Connections; nothing started."
)
TOOL_LOCAL_ONLY = (
    "This session is Local only, so nothing may leave your network, and {label} works in the cloud. "
    "Pick models that run locally; nothing started."
)
TOOL_LOCAL_UNSURE = (
    "This session is Local only, and Iron Jarvis cannot tell that {label} keeps to this PC or your "
    "network. Pick models that run locally; nothing started."
)
TOOL_TOO_LOOSE = (
    "{why}, and this session asks before it {does}. Pick another tool, or change this session's "
    "permission level; nothing started."
)
TOOL_CANNOT = {
    1: "{label} cannot ask before it changes files",
    2: "{label} cannot ask before it runs a command",
}
TOOL_DOES = {1: "changes files", 2: "runs a command"}
TOOL_PAY_ZERO = (
    "{label} is pay per use, and your pay-per-use limit is $0 a month ({place}), so the council does not "
    "use it. Raise the limit there, or pick another; nothing started."
)
TOOL_PAY_SPENT = (
    "{label} is pay per use, and this month's pay-per-use spend (${spend:.2f}) has reached your "
    "${cap:.2f} limit ({place}). Pick another; nothing started."
)
PLAN_GONE = (
    "That council card is out of date (it is more than 15 minutes old, or Iron Jarvis restarted). Look "
    "at the card again; nothing started."
)
PLAN_OTHER = "That council card belongs to another session. Nothing started."
PLAN_CHANGED = "Something on the council card changed since you saw it: {what}. Look at the card again; nothing started."
EMERGENCY = (
    "Emergency stop is on, so the council does not start. The user can turn it off on the Autonomy page."
)
NOT_STARTED_TOOL = "{label} could not start its session ({why})."
NO_COPIES = (
    "The council gives each attempt its own copy of the folder, and this folder is not set up for copies yet. "
    "Nothing started."
)
#: An attempt's tool session that Keep or Discard all could not close
#: (its tool still works in the background, ...): it stays in Chat › Code.
NOT_ARCHIVED = "The session of the attempt on {label} stayed open in Chat › Code: {why}"
#: How a tool attempt's reply ended when the session's level stopped it
#: (its words: ``attempts.PLAN_NOW_WORDS`` / ``attempts.LEVEL_STOP_WORDS``).
STATUS_PLAN_ON = "plan_on"
STATUS_LEVEL_STOP = "level_stop"

#: Where a seat runs and what it costs, in the app's words (VOCABULARY.md).
WHERE_WORDS = {"this_pc": "this PC", "network": "your network", "cloud": "cloud", "": "its own settings"}
COST_WORDS = {"free": "free", "plan": "your plan", "pay": "pay per use", "own": "its own sign-in"}

#: The ONE check's words on the start card.
CHECK_RUN = "Every attempt is checked the same way: Iron Jarvis runs `{command}` in its copy."
CHECK_ASK = (
    "Every attempt is checked the same way: Iron Jarvis runs `{command}` in its copy. You have not said "
    "yes to this command in this folder, so pressing Start says yes for this council only."
)
CHECK_OFF_FOLDER = "No check: this folder's own settings turn its tests off."
CHECK_OFF_YOU = "No check: you turned off running tests after replies in this folder."
CHECK_NONE = "No check: Iron Jarvis found no test command in this folder."
HANDOFF_WORDS = (
    "{tools} {verb} given a summary of this session so far, which Iron Jarvis writes from its own record."
)
NO_HANDOFF_WORDS = "{tools} {verb} given your words only: this session has no earlier messages."

_TIMES = {1: "once", 2: "twice", 3: "3 times"}
_USAGE = {1: "About the usage of one reply.", 2: "About twice the usage of one reply.",
          3: "About three times the usage of one reply."}


class CouncilRefused(Exception):
    """A council refused in ONE plain sentence, before anything started."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _names(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# --------------------------------------------------------------------------- #
# the seats
# --------------------------------------------------------------------------- #


@dataclass
class Seat:
    """One seat of the council as the start card shows it."""

    label: str
    kind: str
    tool: str = ""
    provider: str = ""
    model: str = ""
    where: str = ""
    cost: str = ""
    account: str = ""
    account_name: str = ""
    #: The tool's permission level for this council (tool seats).
    mode: str = ""
    #: The account's usage window as last read: {percent, window}.
    window: "dict[str, Any] | None" = None

    def key(self) -> str:
        return f"tool:{self.tool}" if self.kind == KIND_TOOL else f"model:{self.provider}/{self.model}"

    def facts(self) -> dict[str, Any]:
        """What the plan id stands for: the start refuses when one changed."""
        return {"key": self.key(), "cost": self.cost, "account": self.account, "mode": self.mode,
                "where": self.where}

    def line(self) -> str:
        """"Claude Code on your plan (42% of this window used)", "Jarvis on
        GLM local (free)"."""
        pct = (self.window or {}).get("percent")
        used = f" ({pct}% of this window used)" if isinstance(pct, int) and not isinstance(pct, bool) else ""
        if self.kind == KIND_TOOL:
            if self.cost == "own":
                return f"{self.label} on its own sign-in"
            if self.cost == "pay":
                return f"{self.label}, pay per use"
            return f"{self.label} on your plan{used}"
        if self.cost == "free":
            # "Jarvis on your local model (free)"; a name that already ends in
            # brackets ("glm-local (Ollama)") takes a comma instead.
            return f"Jarvis on {self.label}, free" if self.label.endswith(")") else f"Jarvis on {self.label} (free)"
        if self.cost == "pay":
            return f"Jarvis on {self.label}, pay per use"
        return f"Jarvis on {self.label}, your plan{used}"

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key(), "label": self.label, "kind": self.kind, "where": self.where,
            "where_words": WHERE_WORDS.get(self.where, WHERE_WORDS[""]),
            "cost": self.cost, "cost_words": COST_WORDS.get(self.cost, ""), "line": self.line(),
        }
        if self.tool:
            out["tool"] = self.tool
        else:
            out["provider"] = self.provider
            out["model"] = self.model
        if self.account_name:
            out["account_name"] = self.account_name
        pct = (self.window or {}).get("percent")
        if isinstance(pct, int) and not isinstance(pct, bool):
            out["percent"] = pct
            out["window"] = str((self.window or {}).get("window") or "")
        return out


def _clean_seat(raw: Any) -> "dict[str, str] | None":
    """One seat as the start card's request names it: ``{"tool"}``,
    ``{"provider", "model"}`` or ``{"name"}`` (a tool's or a model's name)."""
    if isinstance(raw, str):
        raw = {"name": raw}
    if not isinstance(raw, dict):
        return None
    out = {k: str(raw.get(k) or "").strip()[:200] for k in ("tool", "provider", "model", "name")}
    return out if any(out.values()) else None


def tool_of(raw: str) -> str:
    """A coding tool's id from its id or name ("Codex", "claude code"), else ""."""
    from ..hosted.handoff import tool_id
    from ..hosted.words import LABELS

    raw = str(raw or "").strip()
    if raw.lower() in LABELS:
        return raw.lower()
    return tool_id(raw)


# --------------------------------------------------------------------------- #
# the rules each tool seat follows
# --------------------------------------------------------------------------- #

#: Chat › Code's permission level (``chat_turn.APPROVAL_MODES``) as the
#: strictness ``hosted/handoff.MODE_STRICTNESS`` reads: "Ask before every
#: action" asks before a file changes; "Ask before commands" (the default) and
#: "Accept edits" change files but ask before a command; "Auto" is read as
#: that too (never looser for a tool); "Don't ask" asks nothing.
_CHAT_STRICTNESS = {"always_ask": 1, "approve_for_me": 2, "accept_edits": 2, "auto": 2, "yolo": 3}
#: A Claude Code mode at each strictness (``helper_mode``'s starting session).
_AS_CLAUDE = {1: "ask", 2: "edits", 3: "auto"}


def tool_mode(approval_mode: str, want: str) -> str:
    """The permission level a tool seat starts in: never looser than the
    Chat › Code session's level, never Full access — or
    :class:`CouncilRefused` in words. Pure (the mode tables only)."""
    from ..hosted import words as W
    from ..hosted.handoff import helper_mode
    from ..hosted.service import Refused

    from ..daemon.chat_turn import normalize_approval_mode

    need = _CHAT_STRICTNESS.get(normalize_approval_mode(approval_mode), 2)
    try:
        mode = helper_mode("claude-code", _AS_CLAUDE[need], want)
    except Refused:
        raise CouncilRefused(TOOL_TOO_LOOSE.format(
            why=TOOL_CANNOT.get(need, TOOL_CANNOT[1]).format(label=W.label(want)),
            does=TOOL_DOES.get(need, TOOL_DOES[1]),
        )) from None
    if mode == "full":
        raise CouncilRefused(TOOL_TOO_LOOSE.format(
            why=TOOL_CANNOT[1].format(label=W.label(want)), does=TOOL_DOES[1],
        ))
    return mode


def _session_tool(pin: Any) -> str:
    """The coding tool whose accounts the Chat › Code session's pin is
    (``claude-cli`` -> ``claude-code``), else ""."""
    from ..hosted import words as W

    provider = str(getattr(pin, "ij_provider", "") or "") if pin is not None else ""
    return next((h for h, p in W.PROVIDERS.items() if p == provider), "")


def tool_seat(platform: Any, svc: Any, want: str, *, rows: list[dict[str, Any]], local_only: bool,
              approval_mode: str, caller_pin: Any) -> Seat:
    """One tool seat with its facts, or :class:`CouncilRefused` in words.
    BLOCKING (cached reads only: the tool list, the accounts, one month's
    pay-per-use spend for a tool billed per use)."""
    from ..agents import model_team as MT
    from ..hosted import words as W
    from ..hosted.handoff import helper_account
    from ..hosted.service import Refused

    label = W.label(want)
    row = next((r for r in rows if r.get("id") == want), None)
    if row is None or not row.get("installed"):
        raise CouncilRefused(TOOL_NOT_INSTALLED.format(label=label))
    if row.get("signed_in") is False:
        raise CouncilRefused(TOOL_SIGNED_OUT.format(label=label))
    provider = W.PROVIDERS.get(want, "")
    where = "cloud" if want in CLOUD_TOOLS else ""
    if local_only:
        raise CouncilRefused((TOOL_LOCAL_ONLY if where == "cloud" else TOOL_LOCAL_UNSURE).format(label=label))
    mode = tool_mode(approval_mode, want)
    cost = "own"
    if provider:
        cost = MT.cost_type(platform, provider, "")
        if cost not in ("free", "plan", "pay"):
            cost = "pay"
    if cost == "pay":
        try:
            cap = max(0.0, float(getattr(getattr(platform, "config", None), "team_paid_cap_usd", 0.0) or 0.0))
        except (TypeError, ValueError):
            cap = 0.0
        if cap <= 0:
            raise CouncilRefused(TOOL_PAY_ZERO.format(label=label, place=MT.PAY_PLACE))
        spend = MT.paid_spend_this_month(platform)
        if spend >= cap:
            raise CouncilRefused(TOOL_PAY_SPENT.format(label=label, spend=spend, cap=cap, place=MT.PAY_PLACE))
    account = ""
    if row.get("own_sign_in") is not True:
        # The same rule as a hand-off helper: the session's own account for
        # the same vendor, else an account of the session's account group —
        # never across work and personal.
        parent = SimpleNamespace(harness=_session_tool(caller_pin),
                                 account=str(getattr(caller_pin, "profile_id", "") or "") if caller_pin else "")
        try:
            account = helper_account(svc, parent, want)
        except Refused as exc:
            raise CouncilRefused(f"{str(exc).rstrip('.')}. Nothing started.", 409) from None
    usage = MT.usage_for(platform, provider, account) if provider and cost == "plan" else None
    window = None
    name = ""
    if usage:
        name = str(usage.get("account_name") or "")
        if isinstance(usage.get("percent"), int):
            window = {"percent": usage["percent"], "window": str(usage.get("window") or "")}
    return Seat(label=label, kind=KIND_TOOL, tool=want, provider=provider, where=where, cost=cost,
                account=account, account_name=name, mode=mode, window=window)


def model_seat(platform: Any, target: Any, *, local_only: bool) -> Seat:
    """A model seat's card facts (the refusals are ``attempts.check_target``'s,
    run by the caller). BLOCKING (cached reads)."""
    from ..agents import model_team as MT
    from ..providers.egress import PLACE_CLOUD, PLACE_THIS_PC, model_place

    cost = MT.cost_type(platform, target.provider, target.model)
    try:
        place = model_place(target.provider, getattr(platform, "providers", None),
                            getattr(platform, "config", None), target.model)
    except Exception:  # noqa: BLE001 — fail closed: cloud
        place = PLACE_CLOUD
    where = "cloud" if place == PLACE_CLOUD else "this_pc" if place == PLACE_THIS_PC else "network"
    usage = MT.usage_for(platform, target.provider, "") if cost == "plan" else None
    window = None
    if usage and isinstance(usage.get("percent"), int):
        window = {"percent": usage["percent"], "window": str(usage.get("window") or "")}
    return Seat(label=target.label, kind=KIND_MODEL, provider=target.provider, model=target.model,
                where=where, cost=cost if cost in ("free", "plan", "pay") else "pay",
                account_name=str((usage or {}).get("account_name") or ""), window=window)


# --------------------------------------------------------------------------- #
# the plan behind a start card
# --------------------------------------------------------------------------- #


@dataclass
class Prepared:
    """Everything the start card shows, and what Start starts."""

    thread_id: str
    task: str
    seats_in: list[dict[str, str]]
    seats: list[Seat]
    targets: list[Any]
    check: dict[str, Any]
    history: bool
    plan_id: str = ""
    created: float = field(default_factory=time.monotonic)

    def fingerprint(self) -> str:
        body = json.dumps({"seats": [s.facts() for s in self.seats],
                           "check": str(self.check.get("command") or self.check.get("state") or ""),
                           "task": self.task}, sort_keys=True)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def tool_labels(self) -> list[str]:
        return [s.label for s in self.seats if s.kind == KIND_TOOL]

    def card(self) -> dict[str, Any]:
        n = len(self.seats)
        lead = f"The council will do this task {_TIMES.get(n, f'{n} times')}: " + \
            _names([s.line() for s in self.seats]) + "."
        tools = self.tool_labels()
        out: dict[str, Any] = {
            "plan_id": self.plan_id, "title": TITLE, "task": self.task, "lead": lead,
            "seats": [s.view() for s in self.seats], "times": n,
            "usage_line": _USAGE.get(n, f"About {n} times the usage of one reply."),
            "check": {"state": self.check.get("state", "none"), "command": str(self.check.get("command") or ""),
                      "words": check_words(self.check)},
        }
        if tools:
            verb = "is" if len(tools) == 1 else "are"
            out["handoff_words"] = (HANDOFF_WORDS if self.history else NO_HANDOFF_WORDS).format(
                tools=_names(tools), verb=verb)
        return out


def check_words(check: dict[str, Any]) -> str:
    state = str(check.get("state") or "none")
    command = str(check.get("command") or "")
    if state == "run" and command:
        return CHECK_RUN.format(command=command)
    if state == "ask" and command:
        return CHECK_ASK.format(command=command)
    if state == "off":
        return CHECK_OFF_YOU if check.get("why") == "you" else CHECK_OFF_FOLDER
    return CHECK_NONE


_PLANS: "dict[str, Prepared]" = {}
_PLANS_LOCK = threading.Lock()


def keep_plan(prep: Prepared) -> str:
    """Keep a start card's plan; its id proves the card was seen."""
    prep.plan_id = "cp_" + secrets.token_hex(10)
    now = time.monotonic()
    with _PLANS_LOCK:
        for pid in [p for p, v in _PLANS.items() if now - v.created > PLAN_TTL_S]:
            _PLANS.pop(pid, None)
        while len(_PLANS) >= MAX_PLANS:
            _PLANS.pop(next(iter(_PLANS)))
        _PLANS[prep.plan_id] = prep
    return prep.plan_id


def take_plan(plan_id: str, thread_id: str) -> Prepared:
    """The plan a start card showed (used once), or :class:`CouncilRefused`."""
    with _PLANS_LOCK:
        prep = _PLANS.get(str(plan_id or ""))
        if prep is None or time.monotonic() - prep.created > PLAN_TTL_S:
            _PLANS.pop(str(plan_id or ""), None)
            raise CouncilRefused(PLAN_GONE, 409)
        if prep.thread_id != thread_id:
            raise CouncilRefused(PLAN_OTHER, 409)
        _PLANS.pop(prep.plan_id, None)
    return prep


def put_back(prep: Prepared) -> None:
    """A start refused for a reason the user can fix (the session was busy):
    the card stays good."""
    with _PLANS_LOCK:
        _PLANS[prep.plan_id] = prep


def changed(old: Prepared, new: Prepared) -> str:
    """What changed between the card and now, in words ("" = nothing)."""
    if old.fingerprint() == new.fingerprint():
        return ""
    before = {s.key(): s for s in old.seats}
    for s in new.seats:
        was = before.get(s.key())
        if was is None:
            return f"{s.label} is not the seat you saw"
        if was.cost != s.cost:
            return f"{s.label} is {COST_WORDS.get(s.cost, s.cost)} now, not {COST_WORDS.get(was.cost, was.cost)}"
        if was.account != s.account:
            return f"{s.label} would run on another account"
        if was.mode != s.mode or was.where != s.where:
            return f"{s.label} would run differently"
    if str(old.check.get("command") or "") != str(new.check.get("command") or "") or \
            old.check.get("state") != new.check.get("state"):
        return "the check command"
    return "the seats"


async def prepare(d: Any, thread_id: str, task: str, seats: list[Any]) -> Prepared:
    """Read everything the start card shows and refuse in words what may not
    run. Off the loop for every read; starts nothing."""
    from ..agents import model_team as MT
    from ..agents.orchestrator import emergency_stop_on
    from ..daemon.routes.build import _setup_of, _turn_pair, turn_account
    from ..daemon.routes.build_attempts import menu_rows
    from ..hosted.service import service_for
    from ..projects.locate import project_for_path
    from . import attempts as A
    from . import sessions as S

    platform = d.platform
    if emergency_stop_on(getattr(platform, "config", None)):
        raise CouncilRefused(EMERGENCY, 409)
    cleaned = [c for c in (_clean_seat(x) for x in (seats or [])) if c]
    if not cleaned:
        raise CouncilRefused(NO_SEATS)
    if len(cleaned) > A.MAX_ATTEMPTS:
        raise CouncilRefused(TOO_MANY)
    row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
    if row is None:
        raise CouncilRefused("no such coding session", 404)
    if getattr(row, "archived_at", None) is not None:
        from ..daemon.routes.build import ARCHIVED_SENTENCE

        raise CouncilRefused(ARCHIVED_SENTENCE, 409)
    if S.mode_of(row) == S.MODE_PLAN:
        raise CouncilRefused(A.PLAN_MODE, 409)
    task = str(task or "").strip()
    history = bool(await asyncio.to_thread(S.history, row))
    if not task:
        task = await asyncio.to_thread(_last_question, row)
    if not task:
        raise CouncilRefused(NO_TASK)
    if not await asyncio.to_thread(_can_copy, row):
        raise CouncilRefused(NO_COPIES, 409)
    setup = _setup_of(row)
    local_only = setup.get("local_only") is True
    approval = str(setup.get("approval_mode") or "")
    project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
    session_pair = _turn_pair(platform, SimpleNamespace(
        provider=str(setup.get("provider") or ""), model=str(setup.get("model") or ""),
    ), project)
    try:
        caller_pin, _provider = await asyncio.to_thread(turn_account, platform, thread_id, setup)
    except Exception:  # noqa: BLE001 — no account of its own: the tools' usual choice
        caller_pin = None
    menu: "A.Menu | None" = None
    svc = service_for(platform)
    tools: "list[dict[str, Any]] | None" = None
    out_seats: list[Seat] = []
    targets: list[Any] = []
    for raw in cleaned:
        want = tool_of(raw.get("tool") or "") or (tool_of(raw["name"]) if raw.get("name") else "")
        if raw.get("tool") and not want:
            raise CouncilRefused(TOOL_UNKNOWN.format(name=raw["tool"][:60]))
        if want:
            if tools is None:
                tools = await asyncio.to_thread(svc.harnesses)
            seat = await asyncio.to_thread(tool_seat, platform, svc, want, rows=tools, local_only=local_only,
                                           approval_mode=approval, caller_pin=caller_pin)
            targets.append(A.Target(label=seat.label, provider=seat.provider, model="", kind=KIND_TOOL,
                                    tool=want, said=raw.get("name") or ""))
            out_seats.append(seat)
            continue
        if menu is None:
            rows = await asyncio.to_thread(menu_rows, d)
            members = await asyncio.to_thread(MT.team_members, platform)
            menu = A.Menu(rows=rows, members=members, session_provider=session_pair[0],
                          session_model=session_pair[1])
        try:
            if raw.get("provider"):
                got = await asyncio.to_thread(A.resolve, platform, A.Request(
                    picks=[(raw["provider"], raw.get("model") or "")]), menu, local_only=local_only)
                target = (got or [None])[0]
            else:
                target = await asyncio.to_thread(A._resolve_one, platform, menu, raw.get("name") or "")  # noqa: SLF001
        except A.AttemptsRefused as exc:
            raise CouncilRefused(str(exc), exc.status) from None
        if isinstance(target, str):
            raise CouncilRefused(target)
        if target is None:
            raise CouncilRefused(TOOL_UNKNOWN.format(name=(raw.get("name") or raw.get("model") or "")[:60]))
        try:
            await asyncio.to_thread(
                A.check_target, platform, target, local_only=local_only, session_pair=session_pair,
                caller_pin=caller_pin, scope=f"build:{thread_id}:council",
            )
        except A.AttemptsRefused as exc:
            raise CouncilRefused(str(exc), exc.status) from None
        targets.append(target)
        out_seats.append(await asyncio.to_thread(model_seat, platform, target, local_only=local_only))
    seen: set[str] = set()
    for s in out_seats:
        if s.key() in seen:
            raise CouncilRefused(TWICE.format(label=s.label))
        seen.add(s.key())
    check = await asyncio.to_thread(the_check, platform.engine, row)
    return Prepared(thread_id=thread_id, task=task, seats_in=cleaned, seats=out_seats, targets=targets,
                    check=check, history=history)


def _can_copy(row: Any) -> bool:
    """Can the attempts get their own copies of the session's folder (a
    session on its own branch, or a folder in a git repository that can
    branch)? Said on the start card, never only at Start. BLOCKING (a few
    git reads); unsure = no."""
    from . import branches as B
    from . import sessions as S

    try:
        if not B.git_path():
            return False
        facts = S.git_of(row)
        if facts is not None:
            return not facts.get("removed_at")
        folder = S.folder_of(row)
        info = B.inspect_folder(folder) if folder else {}
        return bool(info.get("repo")) and bool(info.get("can_branch"))
    except Exception:  # noqa: BLE001
        return False


def _last_question(row: Any) -> str:
    from . import sessions as S

    for m in reversed(S.history(row)):
        if m.get("role") == "user" and str(m.get("content") or "").strip():
            return str(m["content"]).strip()
    return ""


def the_check(engine: Any, row: Any) -> dict[str, Any]:
    """The folder's ONE check command (``hosted/proof.decide``, the same
    reading as a Build › Code reply's check), for the session's folder.
    BLOCKING (small reads); never raises."""
    from ..hosted import proof as PROOF
    from . import sessions as S

    folder = S.folder_of(row) or S.checkout_of(row)
    if not folder:
        return {"state": "none"}
    got = PROOF.decide(engine, folder, key=S.checkout_of(row) or folder)
    if got.get("state") in ("run", "ask") and not str(got.get("command") or "").strip():
        return {"state": "none"}
    return got


# --------------------------------------------------------------------------- #
# what a council run carries (``attempts.Plan.council``)
# --------------------------------------------------------------------------- #


@dataclass
class Run:
    """A running council's own facts: the check, the hand-off text for the
    tool seats, each tool seat's mode and account."""

    check: dict[str, Any]
    handoff: str = ""
    seats: dict[str, Seat] = field(default_factory=dict)
    #: Each attempt's check run (``hosted/proof._Running``), so Stop and
    #: Emergency stop end it.
    runs: dict[str, Any] = field(default_factory=dict)

    @property
    def command(self) -> str:
        if self.check.get("state") in ("run", "ask"):
            return str(self.check.get("command") or "")
        return ""


def handoff_text(row: Any, *, event_bus: Any = None) -> str:
    """Release C's written hand-off of the Chat › Code session so far, for a
    tool seat: what the user asked and Jarvis's final replies, from Iron
    Jarvis's OWN record, masked, scanned and fenced as data
    (``hosted/tool_switch.build``). "" when the session has no earlier
    messages. BLOCKING; never raises."""
    try:
        from ..hosted import tool_switch as TS
        from . import sessions as S

        events: list[dict[str, Any]] = []
        for m in S.history(row):
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            if m.get("role") == "user":
                events.append({"type": "user", "text": content})
            elif m.get("role") == "assistant":
                events.append({"type": "text_done", "text": content})
        if not events:
            return ""
        return TS.build(events, to_tool="", folder=S.folder_of(row), fallback_tool="Iron Jarvis",
                        event_bus=event_bus)
    except Exception:  # noqa: BLE001 — the task's own words still go
        log.warning("the council's hand-off could not be written", exc_info=True)
        return ""


def first_message(task: str, handoff: str) -> str:
    from ..hosted.tool_switch import with_handoff

    return with_handoff(str(task or "")[:TASK_CHARS], handoff)


# --------------------------------------------------------------------------- #
# a tool attempt, running
# --------------------------------------------------------------------------- #

#: The side frames a tool attempt's lane sends (``attempts.Attempt.fold``).
EV_SESSION = "council_session"
EV_STATE = "council_state"
EV_DONE = "council_done"
EV_PROOF = "council_proof"

#: A Build › Code reply's ending as an attempt's.
_TURN_DONE = {"done", "completed"}


def _svc(platform: Any) -> Any:
    from ..hosted.service import service_for

    return service_for(platform)


def _time_limit(plan: Any) -> float:
    """The tool attempt's bound: the session's time cap when it set one,
    else :data:`TOOL_MAX_S`."""
    try:
        from .reply_cap import SETUP_KEY, clean

        rec = clean(plan.setup.get(SETUP_KEY)) if isinstance(plan.setup, dict) else None
        minutes = (rec or {}).get("minutes")
        if isinstance(minutes, int) and minutes > 0:
            return float(minutes * 60)
    except Exception:  # noqa: BLE001
        pass
    return float(TOOL_MAX_S)


def _turn_usage(events: list[dict[str, Any]], turn_id: str, cost: str) -> dict[str, Any]:
    """The tool's OWN usage for its reply (``panes.totals``), never priced
    here. A plan's dollars are a list-price equivalent (never spend)."""
    from ..hosted.panes import totals

    tot = totals([e for e in events if e.get("turn") in (turn_id, None)])
    usage: dict[str, Any] = {"input_tokens": int(tot.get("input") or 0), "output_tokens": int(tot.get("output") or 0)}
    cost_usd = tot.get("cost_usd")
    if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool):
        usage["cost_usd"] = round(float(cost_usd), 9)
        if cost != "pay" or tot.get("list_price") is True:
            usage["list_price_equivalent"] = True
    return usage


def level_step(watch: Any, now: "tuple[str, bool] | None", running: str, mode: str,
               tool: str) -> "tuple[str, str, str]":
    """Fourth review CS4 (decision D4 A, G14) for a TOOL attempt: what the
    session's level and Plan, read ``now``, mean for a tool that runs with
    the level ``running`` in ``mode`` — ``(level, mode, stop)``. A stricter
    level the user set since the council started gives the tool the mode
    :func:`tool_mode` gives that level, when it is stricter than its own;
    a level its tool has no mode for stops it (:data:`STATUS_LEVEL_STOP`);
    Plan switched on stops it (:data:`STATUS_PLAN_ON`: a model attempt
    changes nothing more from its next step, and a tool's own plan mode is
    not the same on every tool). A looser level changes nothing (it waits
    for the next message). Pure."""
    from ..hosted.handoff import strictness

    level, plan_on = watch.tighten(running, False, now)
    if plan_on:
        return level, mode, STATUS_PLAN_ON
    if level == running:
        return running, mode, ""
    try:
        want = tool_mode(level, tool)
    except CouncilRefused:
        return level, mode, STATUS_LEVEL_STOP
    if strictness(tool, want) < strictness(tool, mode):
        return level, want, ""
    return level, mode, ""


async def run_tool(platform: Any, plan: Any, a: Any, queue: "asyncio.Queue") -> None:
    """ONE tool attempt: its Build › Code session in the attempt's copy, its
    first message, then a wait for that reply's end (bounded). Its rows go
    to ``queue`` as side frames. Cancelled (Stop): the tool is told to stop
    and its reply ends. Raises nothing but ``CancelledError``."""
    from ..hosted import store
    from ..hosted.handoff import summarize

    svc = _svc(platform)
    run: Run = plan.council
    seat = run.seats.get(a.id)
    tool = a.target.tool
    sid = ""
    try:
        name = " ".join(str(plan.task or "").split())[:80] or "a task"
        try:
            made = await svc.create({
                "harness": tool, "folder": a.folder, "mode": seat.mode if seat else "",
                "title": f"Council: {name}"[:120], "account": seat.account if seat else "",
            })
            sid = str(made.get("id") or "")
            await asyncio.to_thread(store.update, svc.engine, sid,
                                    council_of=f"{plan.thread_id}:{plan.turn_id}"[:200])
        except Exception as exc:  # noqa: BLE001 — said on the row
            from ..core.failures import plain_failure

            said = plain_failure("its session could not be made", exc).rstrip(".")
            queue.put_nowait(("frame", a.id, "error", json.dumps({
                "detail": NOT_STARTED_TOOL.format(label=a.target.label, why=said)})))
            return
        a.session = sid
        queue.put_nowait(("frame", a.id, EV_SESSION, json.dumps({"session": sid})))
        turn_id = f"council-{uuid.uuid4().hex[:12]}"
        turn = await svc.start_turn(sid, first_message(plan.task, run.handoff), turn_id)
        a.t0 = time.monotonic()
        deadline = a.t0 + _time_limit(plan)
        said = ("", -1)
        # Fourth review CS4 (decision D4 A): the tool follows the session's
        # level like a model attempt — the watch the attempts turn armed.
        watch = getattr(plan, "level_watch", None)
        from ..daemon.chat_turn import normalize_approval_mode

        level = normalize_approval_mode(getattr(watch, "level", "")) if watch is not None else ""
        mode = str(seat.mode if seat else "")
        while not turn.finished.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(turn.finished.wait(), timeout=LOOK_S)
            if turn.finished.is_set():
                break
            if watch is not None:
                level, want, stop = level_step(watch, await asyncio.to_thread(watch.read), level, mode, tool)
                if want != mode and not stop:
                    try:
                        out = await asyncio.wait_for(svc.patch(sid, {"mode": want}), timeout=STOP_WAIT_S)
                        # A tool that takes a mode only from its NEXT message
                        # (OpenCode, Grok, Antigravity, Codex while a reply is
                        # open: ``applied["mode"] == "next"``) would keep its
                        # looser mode for this reply, which is the whole
                        # attempt: it is stopped, never left looser.
                        applied = (out.get("applied") or {}) if isinstance(out, dict) else {}
                        if applied.get("mode") == "now":
                            mode = want
                        else:
                            stop = STATUS_LEVEL_STOP
                    except Exception:  # noqa: BLE001 — a tool that cannot take it stops
                        log.info("a council tool (%s) could not take a stricter mode", a.id, exc_info=True)
                        stop = STATUS_LEVEL_STOP
                if stop:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(svc.interrupt(sid), timeout=STOP_WAIT_S)
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(turn.finished.wait(), timeout=STOP_WAIT_S)
                    events = list(turn.events)
                    queue.put_nowait(("frame", a.id, EV_DONE, json.dumps({
                        "status": stop, "usage": _turn_usage(events, turn.id, a.cost),
                        "steps": summarize(events, turn.id).get("steps", 0)})))
                    return
            live = svc.live.get(sid)
            waiting = bool(live is not None and getattr(live, "asks", None))
            steps = sum(1 for e in list(turn.events) if e.get("type") == "tool" and e.get("status") == "done"
                        and not e.get("parent"))
            now = ("waiting" if waiting else "running", steps)
            if now != said:
                said = now
                queue.put_nowait(("frame", a.id, EV_STATE, json.dumps({"state": now[0], "steps": steps})))
            if time.monotonic() >= deadline:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(svc.interrupt(sid), timeout=STOP_WAIT_S)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(turn.finished.wait(), timeout=STOP_WAIT_S)
                queue.put_nowait(("frame", a.id, EV_DONE, json.dumps({
                    "status": "time_limit", "usage": _turn_usage(list(turn.events), turn.id, a.cost),
                    "steps": steps})))
                return
        events = list(turn.events)
        got = summarize(events, turn.id)
        status = str(turn.status or got.get("status") or "")
        queue.put_nowait(("frame", a.id, EV_DONE, json.dumps({
            "status": status, "reply": got.get("reply", "")[-1200:], "error": got.get("error", ""),
            "steps": got.get("steps", 0), "usage": _turn_usage(events, turn.id, a.cost),
        })))
    except asyncio.CancelledError:
        a.cancelled = True
        if sid:
            with contextlib.suppress(BaseException):
                await asyncio.shield(asyncio.wait_for(svc.interrupt(sid), timeout=STOP_WAIT_S))
        raise
    except Exception as exc:  # noqa: BLE001 — said on the row
        log.warning("a council tool attempt (%s) broke", a.id, exc_info=True)
        from ..core.failures import plain_failure

        queue.put_nowait(("frame", a.id, "error", json.dumps({
            "detail": plain_failure("The attempt stopped on an internal error.", exc)})))


async def check_copy(platform: Any, plan: Any, a: Any, queue: "asyncio.Queue") -> None:
    """The ONE check in this attempt's copy (``hosted/proof.run_checks``):
    the same command for every attempt, run by Iron Jarvis itself. Its
    record rides an ``EV_PROOF`` frame. Cancelled (Stop): the command's tree
    is killed. No command: a "not checked" record, said."""
    from ..hosted import proof as PROOF

    run: Run = plan.council
    command = run.command
    turn_key = f"{plan.turn_id}.{a.id}"
    if not command:
        why = PROOF.WHY_FOLDER_FILE if run.check.get("state") == "off" and run.check.get("why") != "you" \
            else PROOF.WHY_YOU if run.check.get("state") == "off" else PROOF.WHY_NO_COMMAND
        rec = PROOF._record(turn_key, PROOF.TESTS_OFF if run.check.get("state") == "off" else PROOF.TESTS_NOT_RUN,  # noqa: SLF001
                            why)
        queue.put_nowait(("frame", a.id, EV_PROOF, json.dumps(slim_proof(rec))))
        return
    folder = str(a.folder or (a.git or {}).get("worktree") or "")
    svc = _svc(platform)
    running = PROOF._Running(sid=f"council:{a.sid}", folder=folder)  # noqa: SLF001
    runs = PROOF._runs(svc)  # noqa: SLF001 — Emergency stop's own list
    runs[running.sid] = running
    run.runs[a.id] = running

    def hold(proc: Any) -> None:
        running.proc = proc

    try:
        timeout = max(1, int(run.check.get("timeout_s") or PROOF.TIMEOUT_S))
    except (TypeError, ValueError):
        timeout = PROOF.TIMEOUT_S
    try:
        task = asyncio.ensure_future(asyncio.to_thread(
            PROOF.run_checks, folder, command, a.sid, timeout, checkout=str(plan.start.checkout or ""),
            stop=running.stop, on_proc=hold))
        try:
            res = await asyncio.shield(task)
        except asyncio.CancelledError:
            PROOF._stop_run(running, PROOF.WHY_STOPPED)  # noqa: SLF001
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(asyncio.shield(task), timeout=STOP_WAIT_S)
            raise
        got = await asyncio.to_thread(PROOF.from_run, turn_key, command, res, why_stopped=running.why,
                                      timeout_s=timeout)
        queue.put_nowait(("frame", a.id, EV_PROOF, json.dumps(slim_proof(got.record))))
    finally:
        if runs.get(running.sid) is running:
            runs.pop(running.sid, None)
        run.runs.pop(a.id, None)


_PROOF_TESTS = frozenset({"passed", "failed", "none", "off", "not_run", "ask"})


def slim_proof(raw: Any) -> "dict[str, Any] | None":
    """An attempt's check as its card row keeps it: the result, the counts,
    the command, why, and the line — known keys and types only."""
    if not isinstance(raw, dict) or raw.get("tests") not in _PROOF_TESTS:
        return None
    out: dict[str, Any] = {"tests": raw["tests"]}
    for key, cap in (("why", 40), ("command", 500), ("line", 600)):
        v = raw.get(key)
        if isinstance(v, str) and v:
            out[key] = v[:cap]
    for key in ("ran", "passed", "failed"):
        v = raw.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[key] = v
    v = raw.get("seconds")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
        out["seconds"] = round(float(v), 2)
    return out


def proof_words(proof: "dict[str, Any] | None") -> str:
    """The same check's result in words ("the same check passed: 14 of 14")."""
    if not isinstance(proof, dict):
        return ""
    tests = proof.get("tests")
    ran, passed = proof.get("ran"), proof.get("passed")
    count = f" ({passed} of {ran} passed)" if isinstance(ran, int) and isinstance(passed, int) and ran else ""
    if tests == "passed":
        return f"the same check passed{count}"
    if tests == "failed":
        return f"the same check failed{count}"
    if tests == "none":
        return "the same check found no tests"
    return "not checked"


# --------------------------------------------------------------------------- #
# the member sessions after Keep and Discard all
# --------------------------------------------------------------------------- #


def member_sessions(card: dict[str, Any], ids: "list[str] | None" = None) -> list[str]:
    """The Build › Code sessions of a card's tool attempts (``ids``: only
    those attempts)."""
    out = []
    for it in card.get("items") or []:
        sid = str(it.get("session") or "")
        if sid and (ids is None or str(it.get("id") or "") in ids) and sid not in out:
            out.append(sid)
    return out


def archiver(platform: Any, loop: asyncio.AbstractEventLoop) -> Any:
    """A BLOCKING callable for ``attempts.keep`` / ``attempts.discard``:
    archive these member sessions (their tool's process stops first, so
    their copies can move to the trash). Runs the archive on the daemon's
    loop and waits, bounded. Returns ``{session: why}`` for each one that
    could not be archived (it stays open; the answer says so). Never
    raises."""

    def archive(sids: list[str]) -> dict[str, str]:
        svc = getattr(platform, "hosted", None)
        left: dict[str, str] = {}
        if svc is None or not sids:
            return left
        from ..core.failures import plain_failure
        from ..hosted.service import Refused

        for sid in sids:
            try:
                fut = asyncio.run_coroutine_threadsafe(svc.archive(sid), loop)
                fut.result(timeout=STOP_WAIT_S * 2)
            except Refused as exc:  # its own words (it still works in the background, ...)
                log.info("a council session could not be archived: %s", exc)
                left[sid] = str(exc)
            except Exception as exc:  # noqa: BLE001 — it stays; said on the answer
                log.info("a council session could not be archived", exc_info=True)
                left[sid] = plain_failure("It could not be closed.", exc)
        return left

    return archive


def not_archived_notes(items: list[dict[str, Any]], left: Any) -> list[str]:
    """One note per attempt whose tool session :func:`archiver` left open."""
    if not isinstance(left, dict) or not left:
        return []
    out = []
    for it in items:
        why = left.get(str(it.get("session") or ""))
        if why:
            out.append(NOT_ARCHIVED.format(label=it.get("label") or it.get("id"), why=str(why).strip()))
    return out


__all__ = [
    "CouncilRefused", "KIND_MODEL", "KIND_TOOL", "PLAN_CHANGED", "PLAN_GONE", "Prepared", "Run", "Seat",
    "TITLE", "archiver", "changed", "check_copy", "check_words", "first_message", "handoff_text",
    "keep_plan", "level_step", "member_sessions", "not_archived_notes", "prepare", "proof_words", "put_back", "run_tool", "slim_proof",
    "take_plan", "the_check", "tool_mode", "tool_of", "tool_seat",
]
