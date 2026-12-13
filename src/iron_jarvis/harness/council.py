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

THE SUGGESTION AND THE REVIEWER (next leaps 23-b, R3.8; choices D-23.2,
D-23.4):

* **The reviewer** is one more seat on the start card (:func:`reviewer_seat`,
  its place and cost shown before Start): the model team's Review member,
  else the checks' reviewer (``ci_fix.pick_reviewer``, the ``ci_reviewer``
  setting) — only on your plan, on this PC or your network (D-23.2), never
  pay per use, and refused IN WORDS under Local only when it is a cloud
  model. When every attempt has ended, it reads every attempt that PASSED
  the same check, side by side, in one read-only brief
  (:func:`review_brief`: ``finish.review_brief`` around each copy's
  ``ci_fix.change_for_review``, scanned and fenced per attempt, bounded);
  its report ends with one line per attempt (``A approve`` / ``B changes:
  …``) and ONLY those lines are read (:func:`verdict_lines`). Its words are
  kept as the reviewer's, masked, and never reach a model.
* **The suggestion** (:func:`suggest`) is pure, on the card's own record:
  finished with a changed file, the same check passed, no point left open,
  the reviewer's verdict, fewer lines, less time; the sentence names the
  reason that decided it, with the numbers. No attempt passed: no pick
  (D-23.4). It never presses Keep.

Build › Code and chat (23-c), a plain folder (23-d) and the night (23-e)
are later phases.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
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
#: How the attempts get their own copies of the folder (``Prepared.copies``).
COPIES_GIT = "git"
COPIES_PLAIN = "plain"
#: Next leaps 23-d: the folder became a repository (or stopped being one)
#: between the start card and Start.
COPIES_CHANGED = "how each attempt gets its own copy of the folder"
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
#: H-25: the folder's command cannot be shown exactly as it would run.
CHECK_UNSHOWN = "No check: this folder's test command cannot be shown exactly as it would run, so it is not run."
HANDOFF_WORDS = (
    "{tools} {verb} given a summary of this session so far, which Iron Jarvis writes from its own record."
)
NO_HANDOFF_WORDS = "{tools} {verb} given your words only: this session has no earlier messages."

_TIMES = {1: "once", 2: "twice", 3: "3 times"}
_USAGE = {1: "About the usage of one reply.", 2: "About twice the usage of one reply.",
          3: "About three times the usage of one reply."}
#: 23-b: added to the usage line when the card shows a reviewer seat.
REVIEWER_USAGE = ", plus the reviewer's read."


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


def caller_of(platform: Any, thread_id: str, setup: dict[str, Any]) -> "tuple[Any, Any]":
    """``(caller pin, parent)``: the account a council's seats are chosen
    from (its Jarvis seats and reviewer by the pin, its tool seats by the
    parent, ``hosted/handoff.helper_account``).

    Next leaps 23-c (review 2): a council HOST's (a council asked from Build
    › Code) is the Build › Code session's OWN account and tool
    (``council_hosts.session_caller``) — never the host's, which has no
    account of its own (``routes/build.turn_account`` would give it the
    vendor's Default, an account of another group). Every other session's
    is its turn's account, the parent being the tool whose accounts that
    is. Raises what ``turn_account`` raises (``HostRefused`` for a Build ›
    Code session that is gone). BLOCKING."""
    from . import council_hosts as CH

    host = CH.clean_host((setup or {}).get(CH.HOST_KEY))
    if host is not None:
        return CH.session_caller(platform, host["of"])
    from ..daemon.routes.build import turn_account

    pin, _provider = turn_account(platform, thread_id, setup)
    return pin, SimpleNamespace(
        harness=_session_tool(pin),
        account=str(getattr(pin, "profile_id", "") or "") if pin is not None else "",
        account_name=str(getattr(pin, "title", "") or "") if pin is not None else "",
    )


def tool_seat(platform: Any, svc: Any, want: str, *, rows: list[dict[str, Any]], local_only: bool,
              approval_mode: str, caller_pin: Any, parent: Any = None) -> Seat:
    """One tool seat with its facts, or :class:`CouncilRefused` in words.
    BLOCKING (cached reads only: the tool list, the accounts, one month's
    pay-per-use spend for a tool billed per use).

    ``parent`` (:func:`caller_of`): whose account the seat's follows; not
    given = the tool whose accounts ``caller_pin`` is, on that account."""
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
        if parent is None:
            parent = SimpleNamespace(harness=_session_tool(caller_pin),
                                     account=str(getattr(caller_pin, "profile_id", "") or "") if caller_pin else "")
        try:
            account = helper_account(svc, parent, want)
        except Refused as exc:
            raise CouncilRefused(f"{str(exc).rstrip('.')}. Nothing started.", 409) from None
    # H-29: only the seat's OWN account is named, with its window. A seat with
    # none is made with none (its session takes the first free account when
    # it starts, which may not be the first one ready now): the card names no
    # account rather than one the tool may not run on.
    usage = MT.usage_for(platform, provider, account) if provider and cost == "plan" and account else None
    window = None
    name = ""
    if usage:
        name = str(usage.get("account_name") or "")
        if isinstance(usage.get("percent"), int):
            window = {"percent": usage["percent"], "window": str(usage.get("window") or "")}
    if account and not name:
        # Next leaps 23-c (review 2): the start card names the account each
        # tool seat runs on, so the user sees it before Start.
        from .council_hosts import account_title

        name = account_title(platform, account) or (
            str(getattr(parent, "account_name", "") or "")
            if parent is not None and account == str(getattr(parent, "account", "") or "") else "")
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
    #: Next leaps 23-b (D-23.2): the reviewer, one more seat on the card
    #: (None = no reviewer), and why one may not read when it may not.
    reviewer: "ReviewerSeat | None" = None
    reviewer_note: str = ""
    #: Next leaps 23-c: the hand-off the tool seats are given, written by the
    #: caller (a Build › Code session's own log, ``council_hosts.
    #: hosted_handoff``); None = written from the Chat › Code session's own
    #: transcript (:func:`handoff_text`).
    handoff: "str | None" = None
    #: Next leaps 23-d: how the attempts get their copies (:data:`COPIES_GIT`
    #: or :data:`COPIES_PLAIN`), and the plain folder's path (the start card's
    #: "Make this folder a repository" press makes THAT folder one).
    copies: str = COPIES_GIT
    folder: str = ""
    #: Review 2 of 23-d: plain copies because Git is not on this PC (the card
    #: then neither says the folder is not a repository nor offers to make it one).
    no_git: bool = False
    #: Next leaps 23-e: a NIGHT council (``council_night.prepare_night``, no
    #: start card): the seats the night refused, by index, each a "Did not
    #: start" row while the others run.
    night_refused: dict[int, str] = field(default_factory=dict)
    night: bool = False

    def fingerprint(self) -> str:
        body = json.dumps({"seats": [s.facts() for s in self.seats],
                           "check": str(self.check.get("command") or self.check.get("state") or ""),
                           "task": self.task,
                           # 23-d: a folder made a repository (or no longer
                           # one) since the card is a change.
                           **({"copies": self.copies} if self.copies != COPIES_GIT else {}),
                           # 23-b: a reviewer that changed since the card is a change.
                           **({"reviewer": self.reviewer.facts()} if self.reviewer is not None else {})},
                          sort_keys=True)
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
        if self.reviewer is not None:
            # Next leaps 23-b: the reviewer's seat, its place and cost — and
            # the usage line counts its read too.
            out["reviewer"] = self.reviewer.view()
            out["usage_line"] = out["usage_line"].rstrip(".") + REVIEWER_USAGE
        elif self.reviewer_note:
            out["reviewer_note"] = self.reviewer_note
        if self.copies == COPIES_PLAIN:
            # Next leaps 23-d: a folder that is not a repository — the card
            # first offers to make it one (the existing press), and says how
            # the plain copies work if the user starts anyway.
            from . import folder_copies as FC

            if self.no_git:
                out["plain"] = {"lead": FC.NO_GIT_LEAD, "offer": "", "words": FC.PLAIN_WORDS,
                                "folder": self.folder}
            else:
                out["plain"] = {"lead": FC.NOT_A_REPO, "offer": FC.MAKE_REPO, "words": FC.PLAIN_WORDS,
                                "folder": self.folder}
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
    if check.get("unshown"):
        return CHECK_UNSHOWN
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
    if old.copies != new.copies:
        # Next leaps 23-d: the folder became a repository (or stopped being one).
        return COPIES_CHANGED
    was_r = old.reviewer.facts() if old.reviewer is not None else None
    now_r = new.reviewer.facts() if new.reviewer is not None else None
    if was_r != now_r:
        # Next leaps 23-b: the reviewer is a seat too.
        if now_r is None or new.reviewer is None:
            return "there is no reviewer now"
        who = new.reviewer.label
        if was_r is None or was_r["member"] != now_r["member"] or was_r["provider"] != now_r["provider"]:
            return f"the reviewer would be {who}"
        if was_r["cost"] != now_r["cost"]:
            return f"the reviewer, {who}, is {COST_WORDS.get(now_r['cost'], now_r['cost'])} now"
        return f"the reviewer, {who}, would run differently"
    return "the seats"


async def prepare(d: Any, thread_id: str, task: str, seats: list[Any], *, row: Any = None) -> Prepared:
    """Read everything the start card shows and refuse in words what may not
    run. Off the loop for every read; starts nothing.

    Next leaps 23-c: ``row`` — a session NOT SAVED yet (chat's
    ``council_start``: the card is read for the new Chat › Code session its
    yes makes, so a card nobody says yes to leaves no session behind)."""
    from ..agents import model_team as MT
    from ..agents.orchestrator import emergency_stop_on
    from ..daemon.routes.build import _setup_of, _turn_pair
    from ..daemon.routes.build_attempts import menu_rows
    from ..hosted.service import service_for
    from ..projects.locate import project_for_path
    from . import attempts as A
    from . import sessions as S
    from .council_hosts import GONE as HOST_GONE
    from .council_hosts import host_of

    platform = d.platform
    if emergency_stop_on(getattr(platform, "config", None)):
        raise CouncilRefused(EMERGENCY, 409)
    cleaned = [c for c in (_clean_seat(x) for x in (seats or [])) if c]
    if not cleaned:
        raise CouncilRefused(NO_SEATS)
    if len(cleaned) > A.MAX_ATTEMPTS:
        raise CouncilRefused(TOO_MANY)
    if row is None:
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
    copies = await asyncio.to_thread(_can_copy, row)
    no_git = False
    if copies == COPIES_PLAIN:
        from . import branches as B

        no_git = not await asyncio.to_thread(B.git_path)
    if not copies:
        from . import folder_copies as FC

        # Next leaps 23-d: a plain folder that cannot be copied says why.
        why = await asyncio.to_thread(FC.plain_problem, S.folder_of(row)) if S.git_of(row) is None else ""
        raise CouncilRefused(why if why and why != FC.NOT_MADE.format(why="no folder") else NO_COPIES, 409)
    setup = _setup_of(row)
    local_only = setup.get("local_only") is True
    approval = str(setup.get("approval_mode") or "")
    project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
    session_pair = _turn_pair(platform, SimpleNamespace(
        provider=str(setup.get("provider") or ""), model=str(setup.get("model") or ""),
    ), project)
    try:
        # Next leaps 23-c (review 2): a hosted council's seats follow the
        # Build › Code session's own account, never its hidden host's.
        caller_pin, parent = await asyncio.to_thread(caller_of, platform, thread_id, setup)
    except Exception:  # noqa: BLE001 — no account of its own: the tools' usual choice
        caller_pin, parent = None, None
        if host_of(setup) is not None:
            # A hosted council whose Build › Code session cannot be read:
            # never seats on an account nobody chose for it.
            raise CouncilRefused(HOST_GONE, 404) from None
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
                                           approval_mode=approval, caller_pin=caller_pin, parent=parent)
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
    reviewer: "ReviewerSeat | None" = None
    reviewer_note = ""
    if check.get("state") in ("run", "ask") and str(check.get("command") or "").strip():
        # Next leaps 23-b (D-23.2): the reviewer reads the attempts that pass
        # the check — with no check nothing can pass, so no seat is shown.
        reviewer, reviewer_note = await asyncio.to_thread(
            reviewer_seat, platform, local_only=local_only, caller_pin=caller_pin,
            session_provider=session_pair[0], session_model=session_pair[1],
        )
    return Prepared(thread_id=thread_id, task=task, seats_in=cleaned, seats=out_seats, targets=targets,
                    check=check, history=history, reviewer=reviewer, reviewer_note=reviewer_note,
                    copies=copies, folder=S.folder_of(row) if copies == COPIES_PLAIN else "", no_git=no_git)


def _can_copy(row: Any) -> str:
    """How the attempts get their own copies of the session's folder:
    :data:`COPIES_GIT` (a session on its own branch, or a folder in a git
    repository that can branch), :data:`COPIES_PLAIN` (next leaps 23-d: a
    session with no branch of its own in a folder that is NOT in a
    repository, or on a PC without git — ``folder_copies``), or "" (none: a
    repository that cannot branch, a folder that cannot be copied or is too
    big to copy: ``folder_copies.plain_problem``). Said on the start card,
    never only at Start. BLOCKING (a few git reads; a bounded walk of a
    plain folder); unsure = "" ."""
    from . import branches as B
    from . import folder_copies as FC
    from . import sessions as S

    try:
        facts = S.git_of(row)
        folder = S.folder_of(row)
        if not B.git_path():
            return COPIES_PLAIN if facts is None and folder and not FC.plain_problem(folder) else ""
        if facts is not None:
            return COPIES_GIT if not facts.get("removed_at") else ""
        info = B.inspect_folder(folder) if folder else {}
        if not info.get("repo"):
            return COPIES_PLAIN if folder and not FC.plain_problem(folder) else ""
        return COPIES_GIT if info.get("can_branch") else ""
    except Exception:  # noqa: BLE001
        return ""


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
    if got.get("state") in ("run", "ask") and PROOF.why_not_shown_exactly(str(got.get("command") or "")):
        # H-25: the start card shows the command and Start is its yes, so a
        # command no card can show exactly as it runs is never run (the one
        # rule, ``proof.why_not_shown_exactly``; a merge says the same).
        return {"state": "none", "unshown": True}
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
    #: Next leaps 23-b: the reviewer the start card showed (None = none),
    #: and the card's ``review`` record once it read (or did not).
    reviewer: "ReviewerSeat | None" = None
    review: "dict[str, Any] | None" = None
    #: Next leaps 23-e: a night council — a check the user has not said yes
    #: to is not run (nobody pressed Start on a card that showed it), and a
    #: tool's cards are declined after the night's card wait.
    night: bool = False

    @property
    def command(self) -> str:
        state = self.check.get("state")
        if state == "run" or (state == "ask" and not self.night):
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
#: Next leaps 23-e: a tool's card declined at night (``council_night.NightCards``).
EV_DECLINED = "council_declined"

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
        if seat is not None and getattr(run, "night", False):
            # H-29: at night the 95% line (and the account's own limit, its
            # sign-in, whether it is on) is read AGAIN right before the session
            # is made, on the account the seat ENDED on: a reading that moved
            # since the seat was chosen (the night's other seats ran first)
            # never starts the tool there.
            from . import council_night as CN

            again = await asyncio.to_thread(CN.account_refusal, platform, tool, seat.account)
            if again:
                a.refused = again
                queue.put_nowait(("frame", a.id, "error", json.dumps({"detail": again})))
                return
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
        # Next leaps 23-e: at night (the night task's ``NightTurn`` is armed in
        # this lane's context) its cards wait the night's card wait, then are
        # declined — never answered yes, never left waiting till morning.
        from . import night as _night

        night_turn = _night.current() if getattr(run, "night", False) else None
        cards = None
        if night_turn is not None:
            from .council_night import NightCards

            cards = NightCards(night_turn, a.target.label)
        while not turn.finished.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(turn.finished.wait(), timeout=LOOK_S)
            if turn.finished.is_set():
                break
            paid = night_paid(run, svc, sid, a, turn)
            if paid:
                # Next leaps 23-e (D-23.3): at night a tool that says it runs
                # on an API key (billed per use) is stopped at once.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(svc.interrupt(sid), timeout=STOP_WAIT_S)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(turn.finished.wait(), timeout=STOP_WAIT_S)
                queue.put_nowait(night_paid_frame(a, turn, paid, ended=False))
                return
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
            if cards is not None and live is not None:
                await cards.look(svc, sid, live, a.id, queue)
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
        paid = night_paid(run, svc, sid, a, turn)
        if paid:
            # ...and one whose reply ended first is never suggested.
            queue.put_nowait(night_paid_frame(a, turn, paid, ended=True))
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
    finally:
        if sid and getattr(run, "night", False):
            await close_at_night(svc, sid)


async def close_at_night(svc: Any, sid: str) -> None:
    """H-22: a NIGHT tool attempt that ended (finished, at its time limit,
    stopped, Emergency stop) leaves nothing running: its coding tool and
    everything it started stop — ``close_tool``, the tree kill through
    ``core/procs`` that "Close it now" uses — as the night task's own
    session's programs end with it. The conversation stays (the next message
    resumes it). Bounded by :data:`STOP_WAIT_S`; never raises but
    ``CancelledError`` (a tool still working by itself refuses the close; the
    idle stop ends it later)."""
    try:
        await asyncio.shield(asyncio.wait_for(svc.close_tool(sid), timeout=STOP_WAIT_S))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — said in the log, never on the row
        log.info("a night council tool's session (%s) could not be closed", sid, exc_info=True)


def night_paid(run: Any, svc: Any, sid: str, a: Any, turn: Any) -> str:
    """Next leaps 23-e (D-23.3): at night, what a tool attempt's tool said
    about being billed per use ("" = nothing, or not a night council's).
    Pure (the live session and the reply's events as they are now)."""
    if not getattr(run, "night", False):
        return ""
    from .council_night import per_use_said

    return per_use_said(a.target.label, svc.live.get(sid), list(turn.events))


def night_paid_frame(a: Any, turn: Any, said: str, *, ended: bool) -> tuple[Any, ...]:
    """The ``EV_DONE`` frame of a night tool attempt stopped (or, when its
    reply had ended, not suggested) because it runs on an API key."""
    from ..hosted.handoff import summarize

    from . import council_night as CN

    events = list(turn.events)
    return ("frame", a.id, EV_DONE, json.dumps({
        "status": CN.PER_USE_STATUS,
        "error": (CN.PER_USE_ENDED if ended else CN.PER_USE_STOPPED).format(said=said),
        "usage": _turn_usage(events, turn.id, a.cost),
        "steps": summarize(events, turn.id).get("steps", 0)}))


async def check_copy(platform: Any, plan: Any, a: Any, queue: "asyncio.Queue") -> None:
    """The ONE check in this attempt's copy (``hosted/proof.run_checks``):
    the same command for every attempt, run by Iron Jarvis itself. Its
    record rides an ``EV_PROOF`` frame. Cancelled (Stop): the command's tree
    is killed. No command: a "not checked" record, said."""
    from ..hosted import proof as PROOF

    run: Run = plan.council
    command = run.command
    turn_key = f"{plan.turn_id}.{a.id}"
    if not command and run.night and run.check.get("state") == "ask" and run.check.get("command"):
        # Next leaps 23-e: at night a command the user has not said yes to in
        # this folder is not run (said on the row; the suggestion says why).
        rec = PROOF._record(turn_key, PROOF.TESTS_ASK, PROOF.WHY_ASK,  # noqa: SLF001
                            command=str(run.check.get("command") or ""))
        queue.put_nowait(("frame", a.id, EV_PROOF, json.dumps(slim_proof(rec))))
        return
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


# --------------------------------------------------------------------------- #
# next leaps 23-b: the suggestion (pure, on the card's own record)
# --------------------------------------------------------------------------- #

#: D-23.4: no attempt passed — no pick.
NO_PICK = "No suggestion: no attempt passed its tests."
#: No attempt was checked (the folder has no check): nothing to pass.
NO_CHECK_PICK = "No suggestion: there was no check to pass, so Iron Jarvis cannot tell which attempt works."
#: Next leaps 23-e: at night the folder's check was not run because the user
#: has not said yes to it yet.
NO_CONFIRMED_PICK = (
    "No suggestion: you have not said yes to this folder's check yet, and nobody is there at night to say it, "
    "so Iron Jarvis did not run it and cannot tell which attempt works."
)
#: The reviewer's verdicts as the card keeps them.
APPROVE = "approve"
CHANGES = "changes"
_VERDICT_RANK = {APPROVE: 0, "": 1, CHANGES: 2}
#: What decided the pick (``suggest()["reason"]``).
REASON_ONLY = "only"
REASON_OPEN = "open"
REASON_REVIEW = "review"
REASON_LINES = "lines"
REASON_TIME = "time"
REASON_FIRST = "first"
#: The pick's short line on the summary says what decided it.
_PICK_MARK = {REASON_OPEN: "nothing left open", REASON_REVIEW: "the reviewer approves",
              REASON_LINES: "smaller change", REASON_TIME: "quicker"}
#: The mark when the reviewer's verdicts decided but it did not approve the
#: pick (it asked for changes to the next one and said nothing of this one).
_PICK_MARK_NO_CHANGES = "the reviewer asked for no changes"


def _int(v: Any) -> "int | None":
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _time_words(ms: "int | None") -> str:
    if ms is None:
        return "an unknown time"
    s = max(0, round(ms / 1000))
    if s < 60:
        return f"{s} s"
    m, rest = divmod(s, 60)
    if m < 60:
        return f"{m} min {rest} s" if rest else f"{m} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _open_points(it: dict[str, Any]) -> int:
    """Points of the request its finish check left open (a model attempt's
    record; a tool attempt has none: the same check is its proof)."""
    from .night import finish_unmet

    return finish_unmet(it.get("finish"))


def _said_read(review: "dict[str, Any] | None") -> "list[str] | None":
    """The attempts a counted review says it read (its ``read`` list), or
    None when the record does not say."""
    if not isinstance(review, dict) or review.get("state") != "done" or not isinstance(review.get("read"), list):
        return None
    return [str(x) for x in review["read"] if isinstance(x, str) and x]


def _verdict_of(review: "dict[str, Any] | None", aid: str) -> str:
    """The reviewer's counted verdict on one attempt ("" = none counted; a
    verdict on an attempt the review says it did not read never counts)."""
    if not isinstance(review, dict) or review.get("state") != "done":
        return ""
    read = _said_read(review)
    if read is not None and aid not in read:
        return ""
    got = (review.get("verdicts") or {}).get(aid) if isinstance(review.get("verdicts"), dict) else None
    v = got.get("verdict") if isinstance(got, dict) else None
    return v if v in (APPROVE, CHANGES) else ""


def _judged_all(review: "dict[str, Any] | None", ids: list[str]) -> bool:
    """Did the reviewer read EVERY one of these attempts? Its verdicts order
    attempts only then: an attempt whose change it could not read is never
    ranked by what it said of the others. A record with no ``read`` list
    counts an attempt as read only when it holds a verdict on it."""
    if not isinstance(review, dict) or review.get("state") != "done":
        return False
    read = _said_read(review)
    if read is None:
        return all(_verdict_of(review, aid) for aid in ids)
    return all(aid in read for aid in ids)


def _passed_check(it: dict[str, Any]) -> bool:
    proof = it.get("proof")
    return isinstance(proof, dict) and proof.get("tests") == "passed"


def eligible(it: dict[str, Any]) -> bool:
    """Steps (1) and (2): it ended on its own words ("finished") having
    changed at least one file, and passed the same check."""
    return str(it.get("why") or "") == "finished" and bool(it.get("files")) and _passed_check(it)


def _tests_phrase(proof: Any) -> str:
    """"the same 14 tests" / "the same check (12 of 14 tests passed)" /
    "the same check"."""
    proof = proof if isinstance(proof, dict) else {}
    ran, passed = _int(proof.get("ran")), _int(proof.get("passed"))
    if ran and passed is not None:
        if passed == ran:
            return "the same test" if ran == 1 else f"the same {ran} tests"
        return f"the same check ({passed} of {ran} tests passed)"
    return "the same check"


def _ended_lower(it: dict[str, Any]) -> str:
    from .attempts import WHY_WORDS

    said = str(it.get("words") or "").strip() or WHY_WORDS.get(str(it.get("why") or ""), "ended")
    said = said.rstrip(".")
    return said[:1].lower() + said[1:]


def _short_line(it: dict[str, Any], mark: str = "") -> str:
    """One attempt in a few words: "Codex: passed, 2 files, smaller change",
    "Your local model: 1 test failing", "Claude Code: stopped at its step
    limit (40 steps)"."""
    label = str(it.get("label") or it.get("id") or "An attempt")
    files = len(it.get("files") or [])
    if str(it.get("why") or "") != "finished":
        return f"{label}: {_ended_lower(it)}"
    if not files:
        return f"{label}: changed no files"
    proof = it.get("proof") if isinstance(it.get("proof"), dict) else {}
    tests = proof.get("tests")
    if tests == "passed":
        bits = ["passed", _plural(files, "file")]
        left = _open_points(it)
        if left:
            bits.append(f"{_plural(left, 'point')} left open")
        if mark:
            bits.append(mark)
        return f"{label}: " + ", ".join(bits)
    if tests == "failed":
        k = _int(proof.get("failed"))
        if k is None:
            ran, passed = _int(proof.get("ran")), _int(proof.get("passed"))
            k = ran - passed if ran is not None and passed is not None and ran >= passed else None
        return f"{label}: {_plural(k, 'test')} failing" if k else f"{label}: failed the same check"
    return f"{label}: finished, {_plural(files, 'file')}, not checked"


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def suggest(items: list[dict[str, Any]], review: "dict[str, Any] | None" = None) -> dict[str, Any]:
    """THE COUNCIL'S SUGGESTION — pure, on the card's own record only.

    ``{pick, label, reason, words, summary, ranked}``: ``pick`` is an
    attempt id ("" = none, D-23.4); ``ranked`` the attempts that passed, best
    first; ``words`` "Suggested: Codex. It passed the same 14 tests and
    changed the fewest lines (12 against 48). The reviewer agrees."; and
    ``summary`` every attempt in a few words, then "Suggested: Codex."

    The order: (1) ended "finished" and changed a file; (2) passed the same
    check; (3) no point of the request left open; (4) the reviewer's verdict
    — counted only when it read every attempt that passed; a "changes" moves
    an attempt down only among those equal so far, never below one that
    failed the check; (5) fewer lines changed; (6) less time.
    The sentence names the reason that decided it, with the numbers. Never
    raises on junk; never changes ``items``; never keeps anything."""
    rows = [it for it in (items or []) if isinstance(it, dict) and str(it.get("id") or "")]
    passing = [it for it in rows if eligible(it)]
    # Step (4) counts only when the reviewer read every attempt that passed:
    # otherwise one it never saw would be ranked by what it said of another.
    judged = _judged_all(review, [str(it["id"]) for it in passing])

    def key(it: dict[str, Any]) -> tuple:
        lines = _int(it.get("lines"))
        ms = _int(it.get("ms"))
        return (1 if _open_points(it) else 0,
                _VERDICT_RANK[_verdict_of(review, str(it["id"]))] if judged else _VERDICT_RANK[""],
                lines if lines is not None else 10**12, ms if ms is not None else 10**15)

    ranked = sorted(passing, key=key)  # stable: equal attempts keep the card's order
    if not ranked:
        checked = any(isinstance(it.get("proof"), dict) and it["proof"].get("tests") in ("passed", "failed")
                      for it in rows)
        not_confirmed = any(isinstance(it.get("proof"), dict) and it["proof"].get("tests") == "ask"
                            for it in rows)
        words = NO_PICK if checked else NO_CONFIRMED_PICK if not_confirmed else NO_CHECK_PICK
        summary = " ".join(_short_line(it) + "." for it in rows)
        return {"pick": "", "label": "", "reason": "", "words": words,
                "summary": (summary + " " + words).strip(), "ranked": []}
    top = ranked[0]
    others = ranked[1:]
    label = str(top.get("label") or top["id"])
    phrase = _tests_phrase(top.get("proof"))
    top_lines, top_ms = _int(top.get("lines")), _int(top.get("ms"))
    if not others:
        reason = REASON_ONLY
        why = f"It passed {phrase}, and no other attempt did."
    else:
        nxt = others[0]
        k_top, k_next = key(top), key(nxt)
        nxt_label = str(nxt.get("label") or nxt["id"])
        if k_top[0] != k_next[0]:
            reason = REASON_OPEN
            why = (f"It passed {phrase} and left no point of the request open ({nxt_label} left "
                   f"{_open_points(nxt)}).")
        elif k_top[1] != k_next[1]:
            reason = REASON_REVIEW
            # Reached only when the reviewer read every attempt that passed;
            # each half says what its own verdict line said, nothing more.
            why = (f"It passed {phrase}, and the reviewer approved it" if _verdict_of(review, str(top["id"])) == APPROVE
                   else f"It passed {phrase}, and the reviewer did not ask for changes to it")
            why += (f" and asked for changes to {nxt_label}." if _verdict_of(review, str(nxt["id"])) == CHANGES
                    else f" but gave no verdict on {nxt_label}.")
        elif k_top[2] != k_next[2] and top_lines is not None:
            reason = REASON_LINES
            rest = [str(_int(o.get("lines"))) for o in others if _int(o.get("lines")) is not None]
            why = f"It passed {phrase} and changed the fewest lines ({top_lines} against {_and(rest)})."
        elif k_top[3] != k_next[3] and top_ms is not None:
            reason = REASON_TIME
            why = (f"It passed {phrase}, changed as many lines, and took less time ({_time_words(top_ms)} "
                   f"against {_time_words(_int(nxt.get('ms')))}).")
        else:
            reason = REASON_FIRST
            why = f"It passed {phrase}; the attempts that passed are alike, so it is the first of them."
    verdict = _verdict_of(review, str(top["id"]))
    if verdict == APPROVE and reason != REASON_REVIEW:
        why += " The reviewer agrees."
    elif verdict == CHANGES:
        # "too" is a claim about EVERY other attempt: said only when the
        # record holds a CHANGES verdict on each of them.
        if others and all(_verdict_of(review, str(o["id"])) == CHANGES for o in others):
            why += " The reviewer asked for changes to it too."
        elif others:
            why += " The reviewer asked for changes to it: see the reviewer's view."
        else:
            why += " The reviewer asked for changes: see the reviewer's view."
    said_read = _said_read(review)
    if said_read is not None:
        unread = [str(it.get("label") or it["id"]) for it in ranked if str(it["id"]) not in said_read]
        if len(unread) == 1:
            why += f" The reviewer could not read {unread[0]}'s change."
        elif unread:
            why += f" The reviewer could not read the changes of {_and(unread)}."
    words = f"Suggested: {label}. {why}"
    mark = _PICK_MARK.get(reason, "")
    if reason == REASON_REVIEW and verdict != APPROVE:
        mark = _PICK_MARK_NO_CHANGES
    summary = " ".join(_short_line(it, mark if it is top else "") + "." for it in rows)
    return {"pick": str(top["id"]), "label": label, "reason": reason, "words": words,
            "summary": f"{summary} Suggested: {label}.", "ranked": [str(it["id"]) for it in ranked]}


def changed_lines(facts: "dict[str, Any] | None", base_commit: str, files: list[str]) -> "int | None":
    """Lines an attempt changed against where it started (added + removed;
    ``git diff --numstat``, committed and not, plus each NEW file's lines),
    counted only over ``files`` (``attempts.changed_files``: caches left
    out). A file that is not text counts 0. BLOCKING; None when git could
    not say."""
    from pathlib import Path

    from . import branches as B

    try:
        if not facts:
            return None
        wt = Path(str(facts.get("worktree") or ""))
        if not wt.is_dir():
            return None
        wanted = {f.replace("\\", "/") for f in files or []}
        if not wanted:
            return 0
        got = B._g(["diff", "--numstat", "--no-renames", base_commit or "HEAD"], wt, reads=True)  # noqa: SLF001
        if not got.ok:
            return None
        total = 0
        seen: set[str] = set()
        for line in (got.out or "").splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            path = parts[2].strip().replace("\\", "/")
            if path not in wanted:
                continue
            seen.add(path)
            for n in parts[:2]:
                if n.isdigit():
                    total += int(n)
        for rel in sorted(wanted - seen):
            p = wt / rel
            try:
                if not p.is_file() or p.stat().st_size > 2_000_000:
                    continue
                data = p.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8000]:
                continue
            total += data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
        return total
    except Exception:  # noqa: BLE001
        log.debug("counting an attempt's lines failed", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# next leaps 23-b: the reviewer — one more seat on the start card
# --------------------------------------------------------------------------- #

#: The role a model team member holds to be the council's reviewer.
REVIEW_ROLE = "review"
#: The agent name the reviewer's run is recorded under.
REVIEWER_AGENT = "council reviewer"
#: Each passing attempt's change in the brief, at most (after the mask).
MAX_ATTEMPT_CHANGE_CHARS = 12_000
#: The reviewer's own words as the card keeps them.
MAX_REPORT_CHARS = 4_000
MAX_NOTE_CHARS = 300
#: The attempts' letters in the brief (at most three attempts).
LETTERS = "ABC"
#: The source a flagged piece of an attempt's change is named by.
CHANGE_SOURCE = "an attempt's change (council review)"

REVIEWER_LOCAL_ONLY = (
    "No reviewer: this session is Local only, so nothing may leave your network, and {label} works in "
    "the cloud."
)
REVIEWER_PAY = (
    "No reviewer: {label} is pay per use, and the council's reviewer runs only on your plan, on this PC "
    "or on your network."
)
REVIEWER_NOT_READY = "No reviewer: {label} is not connected."
#: Next leaps 42-a review round 7: the reviewer's model is one a paired
#: computer no longer shares (never "pay per use" or "works in the cloud").
REVIEWER_PEER_GONE = (
    "No reviewer: {label} runs on {computer}, and {computer} no longer shares its models with this computer."
)
REVIEWER_NO_ONE = (
    "No reviewer: no one on your model team who holds Reviewing a change can read the attempts now."
)
#: The review's ending, as the card's ``review.state`` keeps it.
REVIEW_DONE = "done"
REVIEW_NOT_COUNTED = "not_counted"
REVIEW_FAILED = "failed"
REVIEW_NOT_RUN = "not_run"
REVIEW_STOPPED = "stopped"
REVIEW_STATES = (REVIEW_DONE, REVIEW_NOT_COUNTED, REVIEW_FAILED, REVIEW_NOT_RUN, REVIEW_STOPPED)
#: Why a review was not counted or not run (the card's ``review.why``).
WHY_NO_LINES = "its answer did not end with one line for each attempt"
WHY_NO_REPORT = "it ended without a report"
WHY_LOW_TRUST = "its run read something that looked like an instruction, so it was not counted"
WHY_FLAGGED = "its report read like an instruction, so it was not counted"
WHY_CHANGED = "{label} would now run differently than the start card showed ({what})"
WHY_STOPPED = "the council was stopped"


@dataclass
class ReviewerSeat:
    """The council's reviewer as the start card shows it."""

    label: str
    provider: str
    model: str = ""
    #: The model team member's name ("" = the checks' reviewer).
    member: str = ""
    where: str = ""
    cost: str = ""
    account: str = ""
    account_name: str = ""
    window: "dict[str, Any] | None" = None

    def facts(self) -> dict[str, Any]:
        return {"member": self.member, "provider": self.provider, "model": self.model, "cost": self.cost,
                "where": self.where, "account": self.account}

    def line(self) -> str:
        """"Codex reads every attempt that passes the check, side by side, on
        your plan (10% of this window used)."."""
        who = f"{self.label}, your model team's reviewer," if self.member else self.label
        if self.cost == "free":
            return (f"{who} reads every attempt that passes the check, side by side, on "
                    f"{WHERE_WORDS.get(self.where, WHERE_WORDS[''])} (free).")
        pct = (self.window or {}).get("percent")
        used = f" ({pct}% of this window used)" if isinstance(pct, int) and not isinstance(pct, bool) else ""
        return f"{who} reads every attempt that passes the check, side by side, on your plan{used}."

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "label": self.label, "where": self.where, "where_words": WHERE_WORDS.get(self.where, WHERE_WORDS[""]),
            "cost": self.cost, "cost_words": COST_WORDS.get(self.cost, ""), "line": self.line(),
        }
        if self.member:
            out["member"] = self.member
        if self.account_name:
            out["account_name"] = self.account_name
        pct = (self.window or {}).get("percent")
        if isinstance(pct, int) and not isinstance(pct, bool):
            out["percent"] = pct
        return out


def _where_of(platform: Any, provider: str, model: str) -> str:
    from ..agents import model_team as MT
    from ..providers.egress import PLACE_CLOUD, PLACE_THIS_PC

    place = MT.place_of(platform, provider, model)
    return "cloud" if place == PLACE_CLOUD else "this_pc" if place == PLACE_THIS_PC else "network"


def _peer_gone_reviewer(platform: Any, provider: str, label: str) -> str:
    """:data:`REVIEWER_PEER_GONE` when the reviewer's model is one a paired
    computer no longer shares (``egress.peer_gone_name``), else "". Asked
    FIRST: such a model reads "pay per use" and "cloud" to the cost and place
    readers, which is untrue (42-a review round 7). Never raises."""
    try:
        from ..providers.egress import peer_gone_name

        computer = peer_gone_name(provider, getattr(platform, "providers", None))
    except Exception:  # noqa: BLE001 — judged by the rules after it
        computer = ""
    return REVIEWER_PEER_GONE.format(label=label, computer=computer) if computer else ""


def _reviewer_candidate(platform: Any, record: Any, *, label: str, provider: str, model: str, member: str,
                        local_only: bool, caller_pin: Any) -> "tuple[ReviewerSeat | None, str]":
    """One possible reviewer: its seat, or why it may not read (in words)."""
    from ..agents import model_team as MT

    gone = _peer_gone_reviewer(platform, provider, label)
    if gone:
        return None, gone
    where = _where_of(platform, provider, model)
    if local_only and where == "cloud":
        return None, REVIEWER_LOCAL_ONLY.format(label=label)
    cost = MT.cost_type(platform, provider, model)
    if cost not in ("free", "plan"):
        return None, REVIEWER_PAY.format(label=label)
    if MT.provider_ready(platform, provider) is False:
        return None, REVIEWER_NOT_READY.format(label=label)
    account = name = ""
    window = None
    if cost == "plan":
        pin, why = MT.member_account(platform, record, caller_pin)
        if why:
            return None, f"No reviewer: {why[:1].lower()}{why[1:]}"
        account = str(getattr(pin, "profile_id", "") or "") if pin is not None else ""
        usage = MT.usage_for(platform, provider, account)
        if usage:
            name = str(usage.get("account_name") or "")
            if isinstance(usage.get("percent"), int):
                window = {"percent": usage["percent"], "window": str(usage.get("window") or "")}
    return ReviewerSeat(label=label, provider=provider, model=model, member=member, where=where, cost=cost,
                        account=account, account_name=name, window=window), ""


def reviewer_seat(platform: Any, *, local_only: bool, caller_pin: Any, session_provider: str,
                  session_model: str) -> "tuple[ReviewerSeat | None, str]":
    """THE COUNCIL'S REVIEWER (D-23.2): ``(seat, "")``, or ``(None, words)``
    when there is one that may not read (a cloud model under Local only, pay
    per use, not connected, an account of another group), or ``(None, "")``
    when there is none at all.

    The model team's Review member first (free before plan, the roster's
    order): only when no member holds the role, the checks' reviewer
    (``ci_fix.pick_reviewer`` with the ``ci_reviewer`` setting, Claude Code
    or Codex). Never pay per use, never a provider the user did not pick,
    never a cloud model under Local only. BLOCKING (cached reads only);
    never raises (no reviewer on an error)."""
    from ..agents import model_team as MT

    try:
        members = [r for r in MT.team_members(platform) if REVIEW_ROLE in MT.roles_of(r)]
        if members:
            found: list[tuple[int, int, ReviewerSeat]] = []
            first_no = ""
            default = str(getattr(getattr(platform, "config", None), "default_provider", "") or "")
            for idx, r in enumerate(members):
                own = str(getattr(r, "provider", "") or "").strip()
                provider = own or session_provider or default
                if not provider or provider.lower() == "mock":
                    continue
                model = MT.pinned_model(platform, r) if own else str(session_model or "")
                name = str(getattr(r, "name", "") or "")
                label = f"{name} ({MT.model_words(platform, provider, model)})"
                seat, why = _reviewer_candidate(platform, r, label=label, provider=provider, model=model,
                                                member=name, local_only=local_only, caller_pin=caller_pin)
                if seat is None:
                    first_no = first_no or why
                    continue
                found.append((0 if seat.cost == "free" else 1, idx, seat))
            if found:
                return sorted(found, key=lambda x: (x[0], x[1]))[0][2], ""
            return None, first_no or REVIEWER_NO_ONE
        from . import ci_fix as CI

        setting = getattr(getattr(platform, "config", None), "ci_reviewer", "auto")
        provider, _why = CI.pick_reviewer(platform, setting, session_provider)
        if not provider:
            return None, ""
        label = CI.reviewer_label(provider)
        stand = SimpleNamespace(name=label, provider=provider, account="", model="")
        return _reviewer_candidate(platform, stand, label=label, provider=provider, model="", member="",
                                   local_only=local_only, caller_pin=caller_pin)
    except Exception:  # noqa: BLE001 — no reviewer beats a wrong one
        log.warning("the council's reviewer could not be read", exc_info=True)
        return None, ""


def review_refusal(platform: Any, seat: ReviewerSeat, *, local_only: bool) -> str:
    """Read again when the attempts have ended (the session may be Local only
    now, the model billed per use now): "" = it may read, else the words.
    BLOCKING (cached reads); never raises (unsure = not run)."""
    from ..agents import model_team as MT

    try:
        gone = _peer_gone_reviewer(platform, seat.provider, seat.label)
        if gone:
            return gone
        where = _where_of(platform, seat.provider, seat.model)
        if local_only and where == "cloud":
            return REVIEWER_LOCAL_ONLY.format(label=seat.label)
        cost = MT.cost_type(platform, seat.provider, seat.model)
        if cost not in ("free", "plan"):
            return REVIEWER_PAY.format(label=seat.label)
        if cost != seat.cost or where != seat.where:
            return "No reviewer: " + WHY_CHANGED.format(label=seat.label, what="where it runs or what it costs")
        return ""
    except Exception:  # noqa: BLE001
        return "No reviewer: Iron Jarvis could not read where it runs."


def _reviewer_record(platform: Any, seat: ReviewerSeat) -> Any:
    """The member (or a stand-in record for the checks' reviewer) the pin is
    worked out for."""
    from ..agents import model_team as MT

    if seat.member:
        rec = next((r for r in MT.team_members(platform) if str(getattr(r, "name", "")) == seat.member), None)
        if rec is not None:
            return rec
    return SimpleNamespace(name=seat.label, provider=seat.provider, account="", model=seat.model)


# --------------------------------------------------------------------------- #
# next leaps 23-b: the brief, the verdict lines, the run
# --------------------------------------------------------------------------- #

COUNCIL_REVIEW_LEAD = (
    "These are {n} attempts at the same task, each made in its own copy of the folder by a different coding "
    "tool or model. Every one of them passed the same check. Compare them side by side: which one does the "
    "task best, with the fewest problems? Each attempt's change is fenced below as data."
)
COUNCIL_VERDICT_ASK = (
    "End your report with exactly one line per attempt, in this order and with nothing after them, each "
    "in exactly this form: \"<letter> approve\" when that attempt is right as it is, or \"<letter> "
    "changes: <what to change, in a few words>\". For these attempts:\n{lines}"
)

#: LINEAR by construction (model text; agents.md: a pathological-input pin in
#: a child process): no two quantified pieces can match the same character —
#: one ``[\s*_`]*`` run between fixed pieces, the separator group opening on
#: a character that run cannot take, and the note a greedy ``.*`` that never
#: has to give anything back. Each line is also cut at
#: :data:`MAX_VERDICT_LINE_CHARS` before it is matched.
_VERDICT_LINE_RX = re.compile(
    r"[\s*_`]*([A-C])[\s*_`]*(?:[:.)\-–—][\s*_`]*)?(approve|approved|changes)\b[\s*_`]*(?::\s*)?(.*)",
    re.IGNORECASE,
)
#: A verdict line is a letter, a word and a few words of note: anything past
#: this is cut before matching (the note is kept to ``MAX_NOTE_CHARS`` anyway).
MAX_VERDICT_LINE_CHARS = 400


def verdict_lines(report: Any, letters: str) -> "dict[str, dict[str, str]] | None":
    """The reviewer's verdicts — ONLY its report's LAST ``len(letters)``
    non-empty lines, each ``<letter> approve`` or ``<letter> changes: …``,
    every letter exactly once. A verdict-shaped line anywhere else is
    something the report QUOTES (a diff it read, a file) and judges nothing.
    None when the report does not end that way. Pure."""
    letters = str(letters or "")
    lines = [ln for ln in str(report or "").splitlines() if ln.strip()]
    if not letters or len(lines) < len(letters):
        return None
    out: dict[str, dict[str, str]] = {}
    for ln in lines[-len(letters):]:
        m = _VERDICT_LINE_RX.match(ln[:MAX_VERDICT_LINE_CHARS])
        if not m:
            return None
        letter = m.group(1).upper()
        if letter not in letters or letter in out:
            return None
        word = m.group(2).lower()
        verdict = CHANGES if word == "changes" else APPROVE
        note = m.group(3).strip() if verdict == CHANGES else ""
        out[letter] = {"verdict": verdict, **({"note": note[:MAX_NOTE_CHARS]} if note else {})}
    return out if set(out) == set(letters) else None


@dataclass
class ReviewEntry:
    """One passing attempt as the reviewer reads it."""

    letter: str
    aid: str
    label: str
    proof: str
    files: int
    change: str


def review_brief(task: str, entries: list[ReviewEntry], *, event_bus: Any = None, session_id: str = "") -> str:
    """THE REVIEWER'S BRIEF: every passing attempt's change ONCE, side by
    side, each scanned (``promptguard``: a flagged piece is replaced) and
    FENCED as data (``computeruse.safety.wrap_untrusted``), inside the team
    review's own brief (``finish.review_brief``: the read-only rules, the
    user's request masked, the findings form), then the one-line-per-attempt
    ask. Pure but the scan; never raises."""
    from ..computeruse.safety import wrap_untrusted
    from ..core.promptguard import scan_context
    from .finish import review_brief as team_brief

    blocks: list[str] = [COUNCIL_REVIEW_LEAD.format(n=len(entries))]
    for e in entries:
        # (``review`` leaves an attempt whose change could not be read out.)
        text = str(e.change or "").strip() or "(no change could be read)"
        try:
            scanned = scan_context(text, source=CHANGE_SOURCE, cap=None)
            if getattr(scanned, "blocked", None) and event_bus is not None:
                from ..core.promptguard import publish_blocked

                with contextlib.suppress(Exception):
                    publish_blocked(event_bus, session_id or None, scanned)
            text = scanned.text
        except Exception:  # noqa: BLE001 — fenced either way
            pass
        blocks.append(f"### Attempt {e.letter}: {e.label} ({e.proof}; {_plural(e.files, 'file')} changed)\n"
                      + wrap_untrusted(text))
    body = team_brief(task, "", "\n\n".join(blocks))
    ask = COUNCIL_VERDICT_ASK.format(lines="\n".join(f"{e.letter} — {e.label}" for e in entries))
    return body + "\n\n" + ask


def attempt_change(facts: "dict[str, Any] | None", base_commit: str) -> str:
    """One attempt's change for the reviewer: ``ci_fix.change_for_review``
    of its copy against where it started (committed and not, new files),
    masked, cut at :data:`MAX_ATTEMPT_CHANGE_CHARS`. BLOCKING; "" on any
    failure."""
    from pathlib import Path

    from . import ci_fix as CI

    try:
        wt = Path(str((facts or {}).get("worktree") or ""))
        if not wt.is_dir() or not base_commit:
            return ""
        text = CI.change_for_review(wt, base_commit)
        if len(text) > MAX_ATTEMPT_CHANGE_CHARS:
            text = text[:MAX_ATTEMPT_CHANGE_CHARS].rstrip() + "\n[the rest of this attempt's change is left out]"
        return text
    except Exception:  # noqa: BLE001
        log.debug("reading an attempt's change for the reviewer failed", exc_info=True)
        return ""


@dataclass
class ReviewJob:
    """What the reviewer's run is given."""

    thread_id: str
    folder: str
    seat: ReviewerSeat
    task: str
    letters: str
    local_only: bool = False
    pin: Any = None


@dataclass
class ReviewResult:
    #: ``{letter: {verdict, note?}}`` — counted only from the last lines.
    verdicts: "dict[str, dict[str, str]] | None"
    report: str = ""
    why: str = ""


async def run_review(platform: Any, job: ReviewJob) -> ReviewResult:
    """The reviewer's run: a READ-ONLY helper of the Chat › Code session
    (``helpers.HelperParent(review_only=True)``: ``REVIEW_TOOLS`` and nothing
    else) on the reviewer's own model (held: no fallback, no failover) and
    the account the start card's rules give it, in the session's folder,
    bounded by ``finish.REVIEW_DEADLINE_S``. Its verdicts are ONLY its
    report's last lines (:func:`verdict_lines`); a run that went to low
    trust or a report that reads like an instruction counts nothing."""
    from ..agents import model_team as MT
    from ..agents.orchestrator import Orchestrator
    from ..agents.runtime import RUNTIME_WROTE_RESULT, AgentRuntime
    from ..agents.types import get_agent_definition
    from ..computeruse.safety import detect_injection
    from ..core.models import AgentType
    from . import helpers as H
    from . import sessions as S
    from .finish import REVIEW_DEADLINE_S

    seat = job.seat
    parent = H.HelperParent(
        session_id=S.session_id_for(job.thread_id), folder=job.folder, provider=seat.provider,
        model=seat.model, tools=tuple(H.REVIEW_TOOLS), review_only=True, own_model=True,
        local_only=job.local_only, pin=job.pin, member=seat.member,
    )
    orch = Orchestrator(platform)
    session = await orch.create_session(
        job.task, AgentType.REVIEWER, provider=seat.provider, model=seat.model or None,
        workspace_root=job.folder, origin=H.HELPER_ORIGIN, agent_name=REVIEWER_AGENT, options=parent.options(),
    )
    with H.pinned(parent):
        task = asyncio.ensure_future(AgentRuntime(platform).run(
            session, H.helper_definition(parent, get_agent_definition(AgentType.REVIEWER)),
        ))
    try:
        run = await asyncio.wait_for(task, timeout=REVIEW_DEADLINE_S)
    except asyncio.TimeoutError:
        with contextlib.suppress(Exception):
            await orch._finalize_cancelled(session, reason="The review ran out of time.")  # noqa: SLF001
        return ReviewResult(None, why=f"it did not finish within {int(REVIEW_DEADLINE_S // 60)} minutes")
    except asyncio.CancelledError:
        with contextlib.suppress(BaseException):
            await asyncio.shield(orch._finalize_cancelled(session))  # noqa: SLF001
        raise
    except Exception as exc:  # noqa: BLE001 — a failed review is a result
        with contextlib.suppress(Exception):
            await orch._finalize_failed(session, exc)  # noqa: SLF001
        from ..core.failures import plain_failure

        return ReviewResult(None, why=plain_failure("it failed", exc).rstrip("."))
    with contextlib.suppress(Exception):
        await orch.settle_child(session, run)
    report = H.report_text(getattr(run, "result", "") or "")
    if not report.strip() or report.strip().startswith(RUNTIME_WROTE_RESULT):
        return ReviewResult(None, why=WHY_NO_REPORT)
    try:
        low = bool(await asyncio.to_thread(MT._low_trust, platform.engine, str(getattr(session, "id", "") or "")))  # noqa: SLF001
    except Exception:  # noqa: BLE001 — unsure is low
        low = True
    if low:
        return ReviewResult(None, report=report, why=WHY_LOW_TRUST)
    # Both read model text: off the event loop (CLAUDE.md, the daemon rules).
    try:
        flagged = bool((await asyncio.to_thread(detect_injection, report)).get("flagged"))
    except Exception:  # noqa: BLE001 — unscanned is not counted
        flagged = True
    if flagged:
        return ReviewResult(None, report="", why=WHY_FLAGGED)
    got = await asyncio.to_thread(verdict_lines, report, job.letters)
    if got is None:
        return ReviewResult(None, report=report, why=WHY_NO_LINES)
    return ReviewResult(got, report=report)


#: THE SEAM a test replaces (``async (platform, ReviewJob) -> ReviewResult``).
REVIEWER = run_review

#: The side frame the attempts turn sends while the reviewer reads.
EV_REVIEW = "council_review"


def _keep_report(report: str) -> str:
    """The reviewer's own words as the card keeps them: masked, capped."""
    from ..detections.redact import mask

    text = str(mask(str(report or ""))).strip()
    if len(text) > MAX_REPORT_CHARS:
        text = text[:MAX_REPORT_CHARS].rstrip() + "\n[… the rest of its words are left out]"
    return text


def review_head(seat: ReviewerSeat) -> dict[str, Any]:
    """Who the review record is about (every ending carries it)."""
    rec: dict[str, Any] = {"reviewer": seat.label, "provider": seat.provider, "model": seat.model,
                           "cost": seat.cost, "where": seat.where}
    if seat.member:
        rec["member"] = seat.member
    return rec


#: The session's Local only could not be read when the attempts ended.
REVIEWER_UNSURE = "No reviewer: Iron Jarvis could not read whether this session is Local only now."
REVIEWER_NO_CHANGE = "No reviewer: Iron Jarvis could not read the change of any attempt that passed."


async def review_gate(platform: Any, plan: Any) -> "tuple[str, bool]":
    """Read again when the attempts have ended: may the start card's reviewer
    read NOW? ``(words, local_only)`` — "" = it may. Local only is the
    session's own setting as it is now, an app holding the session local
    (``egress`` holds), or the attempts' own; a session that cannot be read
    is unsure, and unsure never reaches a reviewer. Off the loop."""
    from ..daemon.routes.build import _setup_of
    from ..providers import egress as _egress
    from . import sessions as S

    seat: ReviewerSeat = plan.council.reviewer
    local_only = bool(getattr(plan, "local_only", False))
    try:
        row = await asyncio.to_thread(S.get_row, platform.engine, plan.thread_id)
        if row is None:
            return REVIEWER_UNSURE, True
        setup = _setup_of(row)
        if setup.get("local_only") is True or _egress.clean_holds(setup.get(_egress.HOLDS_KEY)):
            local_only = True
    except Exception:  # noqa: BLE001 — unsure: not run
        log.info("the council could not read the session's Local only", exc_info=True)
        return REVIEWER_UNSURE, True
    return await asyncio.to_thread(review_refusal, platform, seat, local_only=local_only), local_only


async def review(platform: Any, plan: Any, items: list[dict[str, Any]], stopped: Any) -> "dict[str, Any] | None":
    """THE REVIEW of a council whose attempts have all ended: every attempt
    that passed the same check, read once, side by side, by the reviewer the
    start card showed (read again here: Local only now, billed per use now,
    = not run, said). Returns the card's ``review`` record, or None when
    there is no reviewer or nothing passed. Cancelled with the turn (Stop):
    the reviewer's run is cancelled too."""
    run: Run = plan.council
    seat = getattr(run, "reviewer", None)
    if seat is None:
        return None
    passing = [it for it in items if eligible(it)][: len(LETTERS)]
    if not passing:
        return None
    rec = review_head(seat)
    no, local_only = await review_gate(platform, plan)
    if no:
        return {**rec, "state": REVIEW_NOT_RUN, "why": no}
    if stopped():
        return {**rec, "state": REVIEW_STOPPED, "why": WHY_STOPPED}
    by_id = {a.id: a for a in plan.attempts}
    entries: list[ReviewEntry] = []
    for it in passing:
        a = by_id.get(str(it["id"]))
        if a is not None and a.copy:
            # Next leaps 23-d: a plain copy's change, against the folder's
            # files as they were at the start.
            from . import folder_copies as FC

            change = await asyncio.to_thread(FC.change_text, a.copy)
        else:
            change = await asyncio.to_thread(attempt_change, a.git if a is not None else None, plan.start.sha)
        if not change.strip():
            # The reviewer reads the session's folder, not the copies: a
            # change it cannot be shown is a change it never judged, so that
            # attempt is left out of the review (no verdict of it counts).
            continue
        entries.append(ReviewEntry(letter=LETTERS[len(entries)], aid=str(it["id"]),
                                   label=str(it.get("label") or it["id"]),
                                   proof=proof_words(it.get("proof")) or "passed", files=len(it.get("files") or []),
                                   change=change))
    if not entries:
        return {**rec, "state": REVIEW_NOT_RUN, "why": REVIEWER_NO_CHANGE}
    from . import sessions as S

    # Off the loop: the scan and the mask read up to three bounded changes.
    brief = await asyncio.to_thread(review_brief, plan.task, entries,
                                    event_bus=getattr(platform, "event_bus", None),
                                    session_id=S.session_id_for(plan.thread_id))
    pin = None
    if seat.cost == "plan":
        from ..agents import model_team as MT

        caller = None
        with contextlib.suppress(Exception):
            # Next leaps 23-c (review 2): a hosted council's reviewer is
            # chosen from the Build › Code session's own account.
            caller, _parent = await asyncio.to_thread(caller_of, platform, plan.thread_id, plan.setup)
        pin, why = await asyncio.to_thread(MT.member_account, platform, _reviewer_record(platform, seat), caller)
        if why:
            return {**rec, "state": REVIEW_NOT_RUN, "why": f"No reviewer: {why[:1].lower()}{why[1:]}"}
    folder = str(plan.start.checkout or "") or str((plan.attempts[0].git or {}).get("worktree") or "")
    job = ReviewJob(thread_id=plan.thread_id, folder=folder, seat=seat, task=brief,
                    letters="".join(e.letter for e in entries), local_only=local_only, pin=pin)
    rec["read"] = [e.aid for e in entries]
    try:
        result = await REVIEWER(platform, job)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a failed review is a result
        log.warning("the council's review failed", exc_info=True)
        from ..core.failures import plain_failure

        return {**rec, "state": REVIEW_FAILED, "why": plain_failure("it failed", exc).rstrip(".")}
    report = _keep_report(result.report)
    if report:
        rec["report"] = report
    if not result.verdicts:
        # It answered, but nothing it said counts (no verdict lines, low
        # trust, a report that reads like an instruction) — or it never
        # answered at all (no report, out of time, an error): failed.
        answered = bool(result.report) or result.why in (WHY_LOW_TRUST, WHY_FLAGGED, WHY_NO_LINES)
        return {**rec, "state": REVIEW_NOT_COUNTED if answered else REVIEW_FAILED,
                "why": result.why or WHY_NO_LINES}
    letter_of = {e.letter: e.aid for e in entries}
    rec["verdicts"] = {letter_of[k]: v for k, v in result.verdicts.items() if k in letter_of}
    rec["state"] = REVIEW_DONE
    return rec


def review_words(rec: "dict[str, Any] | None") -> str:
    """One quiet line about a review that did not count or did not run
    ("" when it counted, or there was none)."""
    if not isinstance(rec, dict):
        return ""
    state = rec.get("state")
    why = str(rec.get("why") or "").strip()
    if state == REVIEW_DONE:
        return ""
    if state == REVIEW_NOT_RUN:
        return why or "No reviewer read the attempts."
    if state == REVIEW_STOPPED:
        return "The reviewer did not read the attempts: the council was stopped."
    who = str(rec.get("reviewer") or "The reviewer")
    return f"{who}'s view was not counted: {why or WHY_NO_LINES}."


def saved_review(raw: Any) -> "dict[str, Any] | None":
    """The card's ``review`` as the line keeps it: known keys and types
    only (a verdict for an attempt the reviewer did not read dies here)."""
    if not isinstance(raw, dict) or raw.get("state") not in REVIEW_STATES:
        return None
    out: dict[str, Any] = {"state": raw["state"]}
    for key, cap in (("reviewer", 120), ("member", 80), ("provider", 120), ("model", 200), ("cost", 10),
                     ("where", 20), ("why", 400), ("report", MAX_REPORT_CHARS + 80)):
        v = raw.get(key)
        if isinstance(v, str) and v:
            out[key] = v[:cap]
    read = [str(x)[:20] for x in raw.get("read") or [] if isinstance(x, str) and x][:3] \
        if isinstance(raw.get("read"), list) else []
    if read:
        out["read"] = read
    verdicts = raw.get("verdicts") if isinstance(raw.get("verdicts"), dict) else {}
    kept: dict[str, dict[str, str]] = {}
    for aid, v in list(verdicts.items())[:3]:
        if not isinstance(v, dict) or v.get("verdict") not in (APPROVE, CHANGES):
            continue
        if read and aid not in read:
            continue
        one = {"verdict": v["verdict"]}
        if isinstance(v.get("note"), str) and v["note"]:
            one["note"] = v["note"][:MAX_NOTE_CHARS]
        kept[str(aid)[:20]] = one
    if kept:
        out["verdicts"] = kept
    return out


def saved_suggestion(raw: Any) -> "dict[str, Any] | None":
    """The card's ``suggestion`` as the line keeps it."""
    if not isinstance(raw, dict) or not isinstance(raw.get("words"), str) or not raw["words"]:
        return None
    out: dict[str, Any] = {}
    for key, cap in (("pick", 20), ("label", 120), ("reason", 20), ("words", 800), ("summary", 1200)):
        v = raw.get(key)
        out[key] = v[:cap] if isinstance(v, str) else ""
    out["ranked"] = [str(x)[:20] for x in raw.get("ranked") or [] if isinstance(x, str)][:3] \
        if isinstance(raw.get("ranked"), list) else []
    return out


__all__ = [
    "CouncilRefused", "EV_DECLINED", "KIND_MODEL", "KIND_TOOL", "NO_CHECK_PICK", "NO_CONFIRMED_PICK", "NO_PICK", "PLAN_CHANGED", "PLAN_GONE",
    "Prepared", "REVIEWER", "ReviewEntry", "ReviewJob", "ReviewResult", "ReviewerSeat", "Run", "Seat",
    "TITLE", "archiver", "attempt_change", "changed", "changed_lines", "check_copy", "check_words",
    "eligible", "first_message", "handoff_text", "keep_plan", "level_step", "member_sessions",
    "not_archived_notes", "prepare", "proof_words", "put_back", "review", "review_brief", "review_refusal",
    "review_words", "reviewer_seat", "run_review", "run_tool", "saved_review", "saved_suggestion",
    "slim_proof", "suggest", "take_plan", "the_check", "tool_mode", "tool_of", "tool_seat", "verdict_lines",
]
