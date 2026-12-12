"""THE COUNCIL AT NIGHT (next leaps 23-e, R5.15 of the build-out plan;
``docs/next-leaps/06-coding-proof-council-board-landing.md``, idea 23 "Race
the tools"; choice D-23.3).

Tonight's "Try it on several models" is "Ask the council" now (D-23.1): a
night task asked of the council is done by up to three of the user's coding
tools and models, each in its own copy of the folder, judged by the SAME
check, and the morning's row has the council's card and its suggestion.

What is different at night, and only at night:

* **The seats** (:func:`night_tool_seat`, D-23.3): a coding tool starts
  only when Iron Jarvis reads it on the user's plan or local — a tool
  billed per use, or one that signs in by itself (Iron Jarvis cannot tell
  whether that is a plan or pay per use), does not start; neither does a
  tool under Local only. A tool on its plan may still be billed per use
  (:func:`sign_in_refusal`): Claude Code with an API key, a gateway's
  address or a switch to another cloud in this PC's environment, and Codex
  with its own key or token there, do not start (:func:`env_names`, from
  the repository's own lists); Codex is asked how it signs in NOW, when the
  night starts it, with the environment and home its session will start
  with (:func:`start_sign_in`: an API key, or no answer it knows, does not
  start); and a Claude Code that says at its start it runs on an API key
  (its helper or a Console key) is stopped at once (read by
  ``council.run_tool`` every second, :func:`per_use_said`: Claude Code's own
  status is not read before it starts). NOT seen: a tool's own settings
  file choosing a key or another cloud (Claude Code is stopped only if it
  then says so; Codex says nothing). Models keep the night's own
  pay-per-use limit (``attempts.check_target(..., every_pick=True)``,
  default $0).
* **The mode** (:func:`night_mode`): the night's allow-list
  (``night.RUNS_UNASKED``: file changes in its own copy and its commands,
  everything else asks) mapped through ``handoff.MODE_STRICTNESS`` with
  "never looser": a tool works in the mode that changes files WITHOUT
  asking and asks before anything else (``EDITS_FREELY``). A tool with no
  such mode (Codex on Windows, Grok, Pi) does not start — at night every
  change it asked for would wait for nobody.
* **Its cards** (:class:`NightCards`): a tool's question waits the night's
  card wait (``night_card_wait_minutes``; the bell and the phone show it
  meanwhile), then the council DECLINES it — the tool is told in plain
  words, a ``declined`` note keeps it for the morning, and the attempt ends
  "Needs you" (never "Finished": it skipped a step).
* **The check** (``council.check_copy``): only a command the user already
  said yes to in this folder runs at night; one not said yes to yet is not
  run (nobody pressed Start on a card that showed it), and the suggestion
  says so.
* **The account** (:func:`window_refusal`): a tool seat whose account is at
  its usage limit, or at or past ``build_accounts.TAKEOVER_MAX_PERCENT`` of a
  window, when the night starts it does not start (the same floor as a model
  seat's ``model_team.floor_refusal``) — nobody sees the percent at night.
* **The list** (:func:`night_tools`): Tonight lists only the tools the
  night's rules let work, and says why for the others.
* **The start**: queued on Tonight (or from chat), it starts inside the
  night's limits (the window, "Night tasks at once", each task's minutes)
  with no start card — :func:`queue_problem` refuses at queue time what the
  night would refuse, and :func:`prepare_night` reads everything again when
  it starts; a seat refused then is a "Did not start" row and the others run.

Nothing a model does starts a council: only the user's own Tonight row or
chat's ``night_task_add`` card.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from typing import Any

from . import council as C

log = logging.getLogger(__name__)

#: The permission level a night council's tools are judged against
#: (``night.POSTURE``: changes files without asking, asks before a command).
NIGHT_LEVEL = "approve_for_me"
#: The clock a tool card's wait is measured on (tests inject one).
NIGHT_CLOCK = time.monotonic
#: Who declined a card nobody answered (the approval metric's own word).
ACTOR = "timeout"

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

NIGHT_PAY = (
    "{label} is pay per use, and at night the council works only on your plans and on models on this PC "
    "or your network. Nothing started."
)
NIGHT_OWN = (
    "{label} signs in by itself, so Iron Jarvis cannot tell whether it is on your plan or pay per use, and at "
    "night the council works only on your plans and on models on this PC or your network. Nothing started."
)
NIGHT_NO_MODE = (
    "{label} has no mode that changes files in its own copy without asking and asks before anything else, "
    "so it cannot work for the council at night. Nothing started."
)
NIGHT_LOCAL_ONLY = (
    "This task runs Local only, so nothing may leave your network, and {label} works in the cloud. "
    "Nothing started."
)
#: A tool seat whose account is at its usage limit, or at or past
#: ``build_accounts.TAKEOVER_MAX_PERCENT`` of a window, when the night starts
#: it (the same floor and words as ``model_team.floor_refusal`` for a model
#: seat): nobody is there at night to see the start card's percent.
NIGHT_AT_LIMIT = "{label} would run on {name}, which is at its usage limit{until} — nothing new starts there. Nothing started."
NIGHT_NEAR_LIMIT = (
    "{label} would run on {name}, which is at {percent}% {where} — nothing new starts on an account at "
    "{floor} or more.{reset} Nothing started."
)
#: D-23.3: a tool on its plan that would still be billed per use, by the
#: credential's NAME (never its value). "Can use": a seat on one of the
#: user's accounts has Claude Code's two key names removed by that account
#: (``pane_accounts.PANE_OWN_KEYS``), so on this PC's own login it would, on
#: an account it would not; it is refused either way (the safe side).
NIGHT_ENV_KEY = (
    "{label} can use the API key in this PC's environment ({name}) instead of your plan, which is billed per "
    "use, and at night the council works only on your plans and on models on this PC or your network. "
    "Nothing started."
)
#: ...a switch in this PC's environment that sends it to another cloud
#: (Amazon, Google, Microsoft), which bills per use.
NIGHT_OTHER_CLOUD = (
    "{label} would run on another cloud ({name} is set in this PC's environment), which is billed per use, "
    "and at night the council works only on your plans and on models on this PC or your network. "
    "Nothing started."
)
#: ...an address of its own in this PC's environment (a gateway).
NIGHT_ENV_ADDRESS = (
    "{label} would send its work to the address in this PC's environment ({name}), so Iron Jarvis cannot "
    "tell whether it is on your plan or pay per use, and at night the council works only on your plans and "
    "on models on this PC or your network. Nothing started."
)
#: ...a sign-in of its own in this PC's environment that is not named a key.
NIGHT_ENV_TOKEN = (
    "{label} would sign in with the token in this PC's environment ({name}) ahead of your plan's sign-in, so "
    "Iron Jarvis cannot tell whether it is on your plan or pay per use, and at night the council works only "
    "on your plans and on models on this PC or your network. Nothing started."
)
NIGHT_API_KEY = (
    "{label} is signed in with an API key, which is billed per use, and at night the council works only on "
    "your plans and on models on this PC or your network. Nothing started."
)
NIGHT_SIGN_IN_UNKNOWN = (
    "Iron Jarvis cannot tell yet whether {label} is signed in with your plan or with an API key (billed per "
    "use), and at night the council works only on your plans and on models on this PC or your network; try "
    "again in a minute. Nothing started."
)
#: The night's START asks the tool itself (:func:`start_sign_in`) and gets no
#: answer it knows (not installed there, no answer in time, words it does not
#: know), or cannot tell where the tool would sign in.
NIGHT_SIGN_IN_UNREAD = (
    "Iron Jarvis could not read how {label} is signed in when the night started it (your plan, or an API key "
    "billed per use), and at night the council works only on your plans and on models on this PC or your "
    "network. Nothing started."
)
#: The tools whose own status command says plan or API key: asked again, NOW,
#: when the night starts them (:func:`start_sign_in`). Claude Code's status is
#: not read (its words were never measured on a real one): it is stopped once
#: it says it runs on an API key (:func:`per_use_said`).
ASKED_AT_START = ("codex",)
#: The environment names that put Claude Code on an API key (its own
#: ``apiKeySource`` "ANTHROPIC_API_KEY"; a token for a gateway is billed too).
#: The switches that send it to another cloud are NOT copied here: they are
#: read from ``claude_native.transport.BACKEND_SWITCHES`` (the switches the
#: shared login environment, ``claude_models.child_env``, strips from chat's
#: ``claude`` child; a Build › Code child keeps them), and Codex's own sign-in
#: names from ``codex_native.adapter._AUTH_ENV`` (:func:`env_names`).
CLAUDE_KEY_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: ...and the one that sends its work to another address (a gateway; read
#: as "cannot tell", never as a plan).
CLAUDE_ADDRESS_ENV = ("ANTHROPIC_BASE_URL",)
#: A night tool attempt stopped because its tool said it runs on an API key
#: (``council.run_tool``; the attempt's words are "Stopped: " and this).
PER_USE_STATUS = "per_use"
PER_USE_STOPPED = "{said} At night the council works only on your plans, so it was stopped at once."
#: ...and when its reply had already ended by the time it was read.
PER_USE_ENDED = "{said} At night the council works only on your plans, so its work is not suggested."
PER_USE_USAGE = "{label} reported a cost billed per use."
TOOL_UNKNOWN = "“{name}” is not one of your coding tools. Pick from the list."
NO_TOOLS_READ = "Iron Jarvis could not read which coding tools are on this PC, so the task was not queued; try again."
NO_TOOLS_READ_LIST = "Iron Jarvis could not read which coding tools are on this PC; try again."
NONE_STARTED = "None of the council's attempts could start: {each}"
#: What a tool asked for, in the card's own words (the bell lists names,
#: never arguments).
ASK_TOOL = "{label} asked to use {tool}"
ASK_QUESTION = "{label} asked you a question"
#: An attempt that ended with a card declined at night ("needs you").
NEEDS_YOU_WHY = "needs_you"
NEEDS_YOU_WORDS = "Needs you: {what} at night, and nobody was there to say yes, so it was declined"
#: The suggestion when the folder's check was not said yes to yet (``council.suggest``).
NO_CONFIRMED_PICK = C.NO_CONFIRMED_PICK


# --------------------------------------------------------------------------- #
# the seats at night
# --------------------------------------------------------------------------- #


def night_mode(want: str) -> str:
    """The mode a tool seat works in at night: its mode that changes files
    without asking and asks before anything else (``EDITS_FREELY``), never
    looser and never stricter — or :class:`council.CouncilRefused` in words.
    Pure (the mode tables only)."""
    from ..hosted import words as W
    from ..hosted.handoff import EDITS_FREELY, strictness
    from ..hosted.service import Refused

    label = W.label(want)
    try:
        mode = C.tool_mode(NIGHT_LEVEL, want)
    except (C.CouncilRefused, Refused):
        raise C.CouncilRefused(NIGHT_NO_MODE.format(label=label)) from None
    if mode == "full" or strictness(want, mode) != EDITS_FREELY:
        raise C.CouncilRefused(NIGHT_NO_MODE.format(label=label))
    return mode


def _night_cost(platform: Any, want: str) -> str:
    """What a tool seat costs ("plan", "free", "pay", "own"). BLOCKING (cached)."""
    from ..agents import model_team as MT
    from ..hosted import words as W

    provider = W.PROVIDERS.get(want, "")
    if not provider:
        return "own"
    cost = MT.cost_type(platform, provider, "")
    return cost if cost in ("free", "plan", "pay") else "pay"


def night_tool_seat(platform: Any, svc: Any, want: str, *, rows: list[dict[str, Any]], local_only: bool,
                    caller_pin: Any, parent: Any = None) -> "C.Seat":
    """One tool seat of a night council, or :class:`council.CouncilRefused`
    in words. The day's rules (installed, signed in, its account in the
    session's account group) plus the night's: Local only refuses any tool,
    its mode is :func:`night_mode`, and it starts only when it is read on a
    plan or local (D-23.3, :func:`sign_in_refusal`). BLOCKING (cached reads
    only)."""
    from ..hosted import words as W

    label = W.label(want)
    mode = _night_rules(platform, want, rows, local_only=local_only, at_start=True)
    seat = C.tool_seat(platform, svc, want, rows=rows, local_only=False, approval_mode=NIGHT_LEVEL,
                       caller_pin=caller_pin, parent=parent)
    # The seat as it will run: read again, never looser than what was said.
    if seat.mode != mode or seat.cost not in ("plan", "free"):
        raise C.CouncilRefused(NIGHT_PAY.format(label=label) if seat.cost not in ("plan", "free")
                               else NIGHT_NO_MODE.format(label=label))
    floor = window_refusal(platform, want, seat.account)
    if floor:
        raise C.CouncilRefused(floor)
    if want in ASKED_AT_START:
        seat = start_sign_in(platform, seat)
    return seat


def _home_in(env: Any, name: str) -> str:
    """``name``'s value in ``env``, matched as Windows does (any case)."""
    return next((str(v) for k, v in env.items() if str(k).upper() == name.upper() and str(v).strip()), "")


def _same_home(a: str, b: str) -> bool:
    import os

    if not a or not b:
        return not a and not b
    return os.path.normcase(os.path.realpath(os.path.expanduser(a))) == \
        os.path.normcase(os.path.realpath(os.path.expanduser(b)))


def _start_login(platform: Any, seat: "C.Seat", unread: str) -> "tuple[Any, str, str]":
    """``(accounts, pin, title)`` a night tool seat's session will start on,
    chosen exactly as ``hosted.service._resolve_account`` chooses it when the
    session is made: the seat's own account (its home from the account
    manager's cached list), else the first account that can take work
    (``pane_accounts._first_free_from_cache``, the SAME cached choice, no
    call), else this PC's own login. ``accounts`` is None when no account
    applies; ``pin`` is what the seat is kept on so the session starts on the
    login that was read ("" = it already is, or nothing to keep). BLOCKING
    (cached reads)."""
    from ..hosted import words as W
    from ..terminals import pane_accounts as PA
    from . import build_accounts as BA

    proxy = getattr(platform, "iron_proxy", None)
    provider = W.PROXY.get(seat.tool, "")
    if provider not in PA.SPECS:
        return None, "", ""
    if seat.account:
        home = BA.home_of(BA.snapshot(proxy), seat.account)
        if not home:
            raise C.CouncilRefused(unread)
        record = {"id": seat.account, "title": seat.account_name or seat.account, "home": home,
                  "unset": sorted(PA.PANE_OWN_KEYS.get(provider, ()))}
        return PA.from_recorded({provider: record})[0], "", ""
    got = PA.PaneAccounts()
    if proxy is not None and getattr(proxy, "enabled", False):
        PA._first_free_from_cache(proxy, [provider], got)  # noqa: SLF001 — the session's own choice
    record = got.records.get(provider)
    if not record:
        return None, "", ""
    pid = str(record.get("id") or "")
    # No id: the session starts on this PC's own login ("default" keeps it there).
    return got, (pid or PA.DEFAULT), (str(record.get("title") or "") if pid else PA.DEFAULT_TITLE)


def codex_words(label: str, status: Any) -> "str | None":
    """Codex's ``codex login status`` reading in words: "" on ChatGPT (your
    plan), :data:`NIGHT_API_KEY` on an API key, None when it says neither
    (not read, not signed in, words it does not know: cannot tell)."""
    if status is None or status.signed_in is not True:
        return None
    low = str(status.detail or "").lower()
    if "chatgpt" in low:
        return ""
    if "api key" in low:
        return NIGHT_API_KEY.format(label=label)
    return None


def start_sign_in(platform: Any, seat: "C.Seat") -> "C.Seat":
    """D-23.3 at the night's START (in :func:`prepare_night`'s worker thread):
    a tool in :data:`ASKED_AT_START` is asked NOW how it signs in — its own
    status command, run with the environment and home its session will start
    with (:func:`_start_login`, ``hosted.process.build_env``), never a reading
    kept from earlier (it may be minutes or days old, and a seat on one of
    the user's accounts signs in from that account's home, not this PC's).
    Your plan: the seat, kept on the login that was read (so the session
    cannot start on another account meanwhile). An API key: refused. No
    answer it knows: refused ("cannot tell"). The reading also becomes the
    kept one when it is this PC's own login. BLOCKING (one run of the tool's
    status command, at most ``cli_auth.PROBE_TIMEOUT_S``, through
    ``core.procs``)."""
    import os
    from dataclasses import replace

    from ..hosted import words as W
    from ..hosted.process import build_env
    from ..providers.cli_auth import DEFAULT_PROBE
    from ..terminals import pane_accounts as PA

    label = W.label(seat.tool)
    unread = NIGHT_SIGN_IN_UNREAD.format(label=label)
    try:
        accounts, pin, title = _start_login(platform, seat, unread)
        env = build_env(accounts)
        spec = PA.SPECS.get(W.PROXY.get(seat.tool, ""))
        var = spec.home_var if spec is not None else ""
        ours = not var or _same_home(_home_in(env, var), _home_in(os.environ, var))
        status = DEFAULT_PROBE.read_in(W.CLI.get(seat.tool, seat.tool), env, keep=ours)
    except C.CouncilRefused:
        raise
    except Exception:  # noqa: BLE001 — unsure: it does not start
        log.debug("could not ask a coding tool how it signs in at the night's start", exc_info=True)
        raise C.CouncilRefused(unread) from None
    said = codex_words(label, status)
    if said is None:
        raise C.CouncilRefused(unread)
    if said:
        raise C.CouncilRefused(said)
    return replace(seat, account=pin, account_name=title or seat.account_name) if pin else seat


def window_refusal(platform: Any, want: str, account: str, now: Any = None) -> str:
    """The sentence when the account a night tool seat would run on is at its
    usage limit, or at or past ``build_accounts.TAKEOVER_MAX_PERCENT`` of a
    usage window (D-23.3 "inside the night's limits", G7 "stops near account
    limits"); "" otherwise — including when the account or its numbers are not
    known (the same rule as ``model_team.floor_refusal`` for a model seat).
    The account is the seat's own, else the Default of the tool's vendor (the
    one a new session starts on, as ``night_forecast.planned_account`` reads
    it). Cached reads only; never raises."""
    try:
        from ..agents import model_team as MT
        from ..hosted import words as W
        from . import build_accounts as BA

        provider = W.PROVIDERS.get(want, "")
        vendor = BA.vendor_of(platform, provider) if provider else ""
        if not vendor:
            return ""
        svc = getattr(platform, "iron_proxy", None)
        snap = BA.snapshot(svc)
        if snap is None:
            return ""
        row = BA.find(svc, account) if account else BA.default_for(svc, vendor)
        if row is None:
            return ""
        label = W.label(want)
        vendor_label = BA.VENDORS.get(str(row.get("vendor") or ""), {}).get("label") or "its account"
        name = f"{vendor_label} ({row.get('name')})" if row.get("name") else vendor_label
        if row.get("status") == BA.LIMIT:
            when = MT._reset_words(row.get("resets_at"))  # noqa: SLF001
            return NIGHT_AT_LIMIT.format(label=label, name=name, until=f" until {when}" if when else "")
        state = BA._state_of(snap, str(row.get("id") or ""))  # noqa: SLF001
        peak = BA.peak_percent(state, now)
        if peak is None or peak < BA.TAKEOVER_MAX_PERCENT:
            return ""
        usage = BA.peak_usage(state, now) or {}
        adj = MT._window_adjective(usage.get("window_mins"))  # noqa: SLF001
        when = MT._reset_words(usage.get("resets_at"))  # noqa: SLF001
        return NIGHT_NEAR_LIMIT.format(
            label=label, name=name, percent=int(round(peak)),
            where=f"of its {adj} window" if adj else "of a usage window",
            floor=MT._floor_words(), reset=f" It resets at {when}." if when else "")  # noqa: SLF001
    except Exception:  # noqa: BLE001 — unsure: the account's own limit decides
        log.debug("night tool seat usage read failed", exc_info=True)
        return ""


def _night_rules(platform: Any, want: str, rows: list[dict[str, Any]], *, local_only: bool,
                 at_start: bool = False) -> str:
    """The night's rules for one tool, in order (the queue and the start read
    the SAME ones): installed, signed in, never under Local only, the night's
    mode, and on a plan or local. Returns its mode; raises
    :class:`council.CouncilRefused` with the words. ``at_start``: a tool in
    :data:`ASKED_AT_START` is not judged by the kept reading of its sign-in
    (:func:`night_tool_seat` asks it again, now). BLOCKING (cached reads)."""
    from ..hosted import words as W

    label = W.label(want)
    row = next((r for r in rows if r.get("id") == want), None)
    if row is None or not row.get("installed"):
        raise C.CouncilRefused(C.TOOL_NOT_INSTALLED.format(label=label))
    if row.get("signed_in") is False:
        raise C.CouncilRefused(C.TOOL_SIGNED_OUT.format(label=label))
    if local_only:
        raise C.CouncilRefused(NIGHT_LOCAL_ONLY.format(label=label) if want in C.CLOUD_TOOLS
                               else C.TOOL_LOCAL_UNSURE.format(label=label))
    mode = night_mode(want)
    cost = _night_cost(platform, want)
    if cost == "own":
        raise C.CouncilRefused(NIGHT_OWN.format(label=label))
    if cost not in ("plan", "free"):
        raise C.CouncilRefused(NIGHT_PAY.format(label=label))
    said = sign_in_refusal(want, kept=not (at_start and want in ASKED_AT_START))
    if said:
        raise C.CouncilRefused(said)
    return mode


#: How :func:`env_names` reads a name: set when not blank; an on/off switch
#: (``claude_native.transport.overrides``' own rule: anything but blank, 0,
#: false, no, off is on); an address other than the vendor's own
#: (``claude_native.transport.DEFAULT_UPSTREAM``).
ENV_SET, ENV_SWITCH, ENV_ADDRESS = "set", "switch", "address"


def env_names(want: str) -> list[tuple[str, str, str]]:
    """Every name in this PC's environment that moves a coding tool off its
    plan, in the order read: ``(name, words, how)`` (``how``: ``ENV_SET``,
    ``ENV_SWITCH`` or ``ENV_ADDRESS``). THE KIND, from the repository's own
    lists (never copied): Claude Code's key names (``CLAUDE_KEY_ENV``), its
    address (``CLAUDE_ADDRESS_ENV``) and the switches that send it to
    another cloud (``claude_native.transport.BACKEND_SWITCHES``); Codex's
    own ways to sign in, which come ahead of its ChatGPT sign-in
    (``codex_native.adapter._AUTH_ENV``; a name with ``API_KEY`` in it is a
    key, any other a token). ``OPENAI_API_KEY`` is not one: Codex does not
    sign in with it (``codex_native.adapter``'s reading of Codex's source),
    and a seat on an account has it removed. Other tools: none (each one
    that can pass the night's other rules is listed here)."""
    if want == "claude-code":
        from ..providers.adapters.claude_native.transport import BACKEND_SWITCHES

        return ([(n, NIGHT_ENV_KEY, ENV_SET) for n in CLAUDE_KEY_ENV]
                + [(n, NIGHT_ENV_ADDRESS, ENV_ADDRESS) for n in CLAUDE_ADDRESS_ENV]
                + [(n, NIGHT_OTHER_CLOUD, ENV_SWITCH) for n in BACKEND_SWITCHES])
    if want == "codex":
        from ..providers.adapters.codex_native.adapter import _AUTH_ENV

        return [(n, NIGHT_ENV_KEY if "API_KEY" in n.upper() else NIGHT_ENV_TOKEN, ENV_SET) for n in _AUTH_ENV]
    return []


def _is_on(env: Any, name: str, how: str) -> bool:
    """Whether ``name`` in ``env`` moves the tool off its plan, read ``how``."""
    raw = str(env.get(name) or "").strip()
    if not raw:
        return False
    if how == ENV_SWITCH:
        from ..providers.adapters.claude_native.transport import overrides

        return name in overrides({name: raw})
    if how == ENV_ADDRESS:
        from ..providers.adapters.claude_native.transport import DEFAULT_UPSTREAM

        return raw.rstrip("/").lower() != DEFAULT_UPSTREAM.rstrip("/").lower()
    return True


def _env_refusal(want: str, label: str, env: Any) -> str:
    """The first name of :func:`env_names` that is on in ``env``, in its
    words ("" = none). Said by NAME, never its value."""
    for name, words, how in env_names(want):
        if _is_on(env, name, how):
            return words.format(label=label, name=name)
    return ""


def sign_in_refusal(want: str, environ: Any = None, *, kept: bool = True) -> str:
    """Why a tool on its plan would still be billed per use at night, in
    words ("" = it would not). First this PC's environment
    (:func:`env_names`: Claude Code's API key, gateway token, address or a
    switch to another cloud; Codex's own key or token), which the tool
    reads before the signed-in account. Then, for Codex (``kept``: the list
    and the queue), its own ``codex login status`` as last read (kept, never
    a run here): "using ChatGPT" is the plan, "using an API key" is pay per
    use, and anything else — not read yet, or words it does not know — is
    "cannot tell", so it is not offered (a fresh read is started in the
    background). The night's START does not go by that kept reading
    (``kept=False``): :func:`start_sign_in` asks Codex again, now, where its
    session will run. NOT read: a tool's own settings file (Claude Code's or
    Codex's own settings choosing a key or another cloud) — Claude Code is
    stopped if it then says it runs on an API key (:func:`per_use_said`);
    Codex says nothing. Never raises."""
    import os

    from ..hosted import words as W

    label = W.label(want) if want in W.LABELS else want[:60]
    env = os.environ if environ is None else environ
    try:
        said = _env_refusal(want, label, env)
    except Exception:  # noqa: BLE001 — unsure: it does not start
        log.debug("could not read a coding tool's environment", exc_info=True)
        return NIGHT_SIGN_IN_UNKNOWN.format(label=label) if want in ("claude-code", "codex") else ""
    if said or want != "codex" or not kept:
        return said
    try:
        from ..providers.cli_auth import DEFAULT_PROBE, cached_verdicts

        cli = W.CLI.get(want, want)
        st = DEFAULT_PROBE.status(cli)
        words = codex_words(label, st)
        if words is not None:
            return words
        if st is None or st.signed_in is not True:
            with cached_verdicts():
                DEFAULT_PROBE.verdict(cli)  # a fresh read in the background, never a wait
    except Exception:  # noqa: BLE001 — unsure: it does not start
        log.debug("could not read how a coding tool signs in", exc_info=True)
    return NIGHT_SIGN_IN_UNKNOWN.format(label=label)


def per_use_said(label: str, live: Any, events: Any) -> str:
    """What a running night tool said about being billed per use ("" = it
    has not): Claude Code's own start frame names an API key
    (``hosted/claude.PER_USE_KEY_WORDS``: this PC's environment, its key
    helper or a Console key), seen on its live driver or as its notice in
    the reply, or a usage row marked ``per_use``. Pure; never raises."""
    try:
        from ..hosted.claude import PER_USE_KEY_WORDS

        key = str(getattr(getattr(live, "driver", None), "_per_use_key", "") or "")
        if key in PER_USE_KEY_WORDS:
            return PER_USE_KEY_WORDS[key]
        said = set(PER_USE_KEY_WORDS.values())
        for ev in list(events or []):
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "notice" and ev.get("text") in said:
                return str(ev["text"])
            if ev.get("type") == "usage" and ev.get("per_use") is True:
                return PER_USE_USAGE.format(label=label)
    except Exception:  # noqa: BLE001
        log.debug("could not read whether a night tool is billed per use", exc_info=True)
    return ""


#: A night refusal's tail, left out where the list says why a tool is not offered.
_NOT_STARTED_TAIL = " Nothing started."


def night_tools(platform: Any) -> list[dict[str, Any]]:
    """Tonight's council list of coding tools (``GET /build/night/council-tools``):
    each tool that is installed and not signed out, ``{id, label, night,
    why}`` — ``night`` True when the night's own rules (:func:`_night_rules`,
    the SAME ones the queue and the start read) let it work at night, else
    ``why`` says why in words. Raises what ``service.harnesses`` raises (the
    route says it could not read them). BLOCKING (the tool list, cached reads)."""
    from ..hosted import words as W
    from ..hosted.service import service_for

    rows = service_for(platform).harnesses()
    out: list[dict[str, Any]] = []
    for row in rows:
        want = str(row.get("id") or "")
        if want not in W.LABELS or not row.get("installed") or row.get("signed_in") is False:
            continue
        why = ""
        try:
            _night_rules(platform, want, rows, local_only=False)
        except C.CouncilRefused as exc:
            why = str(exc).removesuffix(_NOT_STARTED_TAIL)
        out.append({"id": want, "label": W.label(want), "night": not why, "why": why})
    return out


def tool_picks(picks: Any) -> list[str]:
    """The tool ids of a night task's picks (``{"tool": id}``)."""
    return [str(p.get("tool") or "") for p in (picks or []) if isinstance(p, dict) and p.get("tool")]


def queue_problem(platform: Any, picks: list[dict[str, str]], *, local_only: bool) -> str:
    """Why a night task asked of the council cannot be queued, in words ("" =
    it can): every tool pick is one of the user's coding tools, installed,
    signed in, with the night's mode and on a plan or local (the same
    :func:`night_tool_seat` rules the start reads again). BLOCKING (the
    tool list, cached reads)."""
    wants = tool_picks(picks)
    if not wants:
        return ""
    from ..hosted import words as W
    from ..hosted.service import service_for

    for raw in wants:
        if raw not in W.LABELS:
            return TOOL_UNKNOWN.format(name=raw[:60])
    try:
        svc = service_for(platform)
        rows = svc.harnesses()
    except Exception:  # noqa: BLE001 — unsure: not queued
        log.debug("could not read the coding tools for a night council", exc_info=True)
        return NO_TOOLS_READ
    for want in wants:
        try:
            _night_rules(platform, want, rows, local_only=local_only)
        except C.CouncilRefused as exc:
            from .attempts import pick_refusal_words

            return pick_refusal_words(str(exc)).rstrip(".") + ", so the task was not queued."
    return ""


# --------------------------------------------------------------------------- #
# the plan behind a night council (no start card: the Tonight row is the ask)
# --------------------------------------------------------------------------- #


async def prepare_night(d: Any, thread_id: str, task: str, picks: list[dict[str, str]]) -> "C.Prepared":
    """Everything a night council starts with, read NOW in the night task's
    new session: each seat (a tool refused at night is kept as a "Did not
    start" row in ``night_refused``, the others run), the ONE check, the
    reviewer (only with a check the user said yes to). Raises
    :class:`council.CouncilRefused` for what refuses the whole task (no
    seat, a model not in the menu, a seat twice, no copies). Off the loop for
    every read; starts nothing."""
    from ..agents import model_team as MT
    from ..daemon.routes.build import _setup_of, _turn_pair
    from ..daemon.routes.build_attempts import menu_rows
    from ..hosted import words as W
    from ..hosted.service import service_for
    from ..projects.locate import project_for_path
    from . import attempts as A
    from . import night as N
    from . import sessions as S

    platform = d.platform
    cleaned = [p for p in (picks or []) if isinstance(p, dict) and (p.get("tool") or p.get("provider"))]
    if not cleaned:
        raise C.CouncilRefused(C.NO_SEATS)
    if len(cleaned) > A.MAX_ATTEMPTS:
        raise C.CouncilRefused(C.TOO_MANY)
    row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
    if row is None:
        raise C.CouncilRefused("no such coding session", 404)
    task = str(task or "").strip()
    if not task:
        raise C.CouncilRefused(C.NO_TASK)
    copies = await asyncio.to_thread(C._can_copy, row)  # noqa: SLF001
    if copies != C.COPIES_GIT:
        # A night task always works on its own branch (the queue refused a
        # folder that cannot have one).
        raise C.CouncilRefused(C.NO_COPIES, 409)
    night_task = await asyncio.to_thread(N.running_task_for, platform.engine, thread_id)
    setup = N.posture_setup(_setup_of(row), platform.config, night_task)
    local_only = setup.get("local_only") is True
    project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
    session_pair = _turn_pair(platform, SimpleNamespace(
        provider=str(setup.get("provider") or ""), model=str(setup.get("model") or ""),
    ), project)
    try:
        caller_pin, parent = await asyncio.to_thread(C.caller_of, platform, thread_id, setup)
    except Exception:  # noqa: BLE001 — no account of its own: the tools' usual choice
        caller_pin, parent = None, None
    svc = service_for(platform)
    tools: "list[dict[str, Any]] | None" = None
    menu: "A.Menu | None" = None
    seats: list[C.Seat] = []
    targets: list[Any] = []
    refused: dict[int, str] = {}
    for n, raw in enumerate(cleaned):
        want = str(raw.get("tool") or "")
        if want:
            label = W.label(want) if want in W.LABELS else want[:60]
            target = A.Target(label=label, provider=W.PROVIDERS.get(want, ""), model="", kind=C.KIND_TOOL,
                              tool=want, said="")
            try:
                if want not in W.LABELS:
                    raise C.CouncilRefused(TOOL_UNKNOWN.format(name=want[:60]))
                if tools is None:
                    tools = await asyncio.to_thread(svc.harnesses)
                seat = await asyncio.to_thread(
                    lambda w=want: night_tool_seat(platform, svc, w, rows=tools or [], local_only=local_only,
                                                   caller_pin=caller_pin, parent=parent))
            except C.CouncilRefused as exc:
                refused[n] = str(exc)
                seat = C.Seat(label=label, kind=C.KIND_TOOL, tool=want, provider=target.provider)
            targets.append(target)
            seats.append(seat)
            continue
        if menu is None:
            rows = await asyncio.to_thread(menu_rows, d)
            members = await asyncio.to_thread(MT.team_members, platform)
            menu = A.Menu(rows=rows, members=members, session_provider=session_pair[0],
                          session_model=session_pair[1])
        try:
            got = await asyncio.to_thread(A.resolve, platform, A.Request(
                picks=[(str(raw.get("provider") or ""), str(raw.get("model") or ""))]), menu, local_only=local_only)
        except A.AttemptsRefused as exc:
            raise C.CouncilRefused(str(exc), exc.status) from None
        target = (got or [None])[0]
        if target is None:
            raise C.CouncilRefused("The models to try it on could not be found in your model menu.")
        targets.append(target)
        seats.append(await asyncio.to_thread(C.model_seat, platform, target, local_only=local_only))
    seen: set[str] = set()
    for s in seats:
        if s.key() in seen:
            raise C.CouncilRefused(C.TWICE.format(label=s.label))
        seen.add(s.key())
    check = await asyncio.to_thread(C.the_check, platform.engine, row)
    reviewer: "C.ReviewerSeat | None" = None
    reviewer_note = ""
    if check.get("state") == "run" and str(check.get("command") or "").strip():
        # D-23.2 at night: the reviewer reads the attempts that pass a check
        # the user already said yes to (only then can one pass).
        reviewer, reviewer_note = await asyncio.to_thread(
            C.reviewer_seat, platform, local_only=local_only, caller_pin=caller_pin,
            session_provider=session_pair[0], session_model=session_pair[1],
        )
    return C.Prepared(thread_id=thread_id, task=task, seats_in=[dict(p) for p in cleaned], seats=seats,
                      targets=targets, check=check, history=False, reviewer=reviewer,
                      reviewer_note=reviewer_note, copies=copies, handoff="", night_refused=refused,
                      night=True)


# --------------------------------------------------------------------------- #
# a tool's cards at night
# --------------------------------------------------------------------------- #


def ask_words(label: str, ask: Any) -> str:
    """What a tool's card asked, in the card's own words (its tool's NAME,
    never its arguments)."""
    if str(getattr(ask, "kind", "") or "") == "question":
        return ASK_QUESTION.format(label=label)
    tool = " ".join(str(getattr(ask, "tool", "") or "").split())[:60] or "a tool"
    return ASK_TOOL.format(label=label, tool=tool)


class NightCards:
    """A night council tool's open cards: each waits the night's card wait
    (measured on :data:`NIGHT_CLOCK` from when this attempt first saw it),
    then is DECLINED through the service's own answer (a person or the phone
    may answer it first: then nothing is declined). Each decline is a
    ``declined`` note on the night task and a ``council_declined`` frame on
    the attempt's row."""

    def __init__(self, turn: Any, label: str) -> None:
        self.turn = turn
        self.label = label
        self.seen: dict[str, float] = {}

    async def look(self, svc: Any, sid: str, live: Any, aid: str, queue: "asyncio.Queue") -> int:
        """Decline every card that waited the night's wait; how many were."""
        asks = getattr(live, "asks", None) or {}
        if not asks:
            return 0
        now = NIGHT_CLOCK()
        wait = float(getattr(self.turn, "card_wait_s", 0.0) or 0.0)
        declined = 0
        for ask in list(asks.values()):
            first = self.seen.setdefault(str(ask.id), now)
            if now - first < wait:
                continue
            what = ask_words(self.label, ask)
            try:
                await svc.answer(sid, str(ask.id), "deny", self.turn.declined_words(what), actor=ACTOR)
            except Exception:  # noqa: BLE001 — answered meanwhile, or gone: nothing was declined
                log.debug("a night council card could not be declined", exc_info=True)
                continue
            declined += 1
            with _suppress():
                self.turn.note("declined", self.turn.note_words(what))
            queue.put_nowait(("frame", aid, C.EV_DECLINED, json.dumps({"what": what})))
        return declined


def _suppress() -> Any:
    import contextlib

    return contextlib.suppress(Exception)


__all__ = [
    "ACTOR", "ASKED_AT_START", "ASK_QUESTION", "ASK_TOOL", "NEEDS_YOU_WHY", "NEEDS_YOU_WORDS", "NIGHT_CLOCK",
    "NIGHT_LEVEL", "NIGHT_API_KEY", "NIGHT_ENV_ADDRESS", "NIGHT_ENV_KEY", "NIGHT_ENV_TOKEN", "NIGHT_LOCAL_ONLY",
    "NIGHT_NO_MODE", "NIGHT_OTHER_CLOUD", "NIGHT_OWN", "NIGHT_PAY", "NIGHT_SIGN_IN_UNKNOWN", "NIGHT_SIGN_IN_UNREAD",
    "NONE_STARTED", "NO_CONFIRMED_PICK", "NightCards", "PER_USE_STATUS", "TOOL_UNKNOWN", "ask_words", "codex_words",
    "env_names", "night_mode", "night_tool_seat", "per_use_said", "prepare_night", "queue_problem",
    "sign_in_refusal", "start_sign_in", "tool_picks",
]
