"""Agents use the Jarvis browser on their own, inside a site's consent (next
leaps 07-c, idea 07).

A schedule, a rule or a goal may say it uses the Jarvis browser
(``browser: "jarvis"``). Its runs then hold the browser tools, bound to the
Jarvis browser and never to Your browser, and work there with nobody present:

* **Reading** (opening a page, reading it, a picture of it) runs on a site the
  Jarvis browser has a yes for: a row at ``read`` or ``act``
  (``browser/jarvis_sites``). A site with no row, or one switched off, stops
  the run.
* **Acting** (a click, typing, a key, a scroll, a form) runs only on a site at
  ``act`` that **may run with nobody there** (``unattended``, D-07.3: asked once
  per site, by name). Anything less stops the run.
* **Every risk-door flag** (paying, deleting, a password field, a flagged
  page) stops the run too: nobody is there to say yes.
* **A step budget**: at most ``policy.max_steps`` acting steps per run (the
  computer-use budget, 20 by default); the next one stops the run.

A stop is a refusal in words that begins with :data:`STOP_LEAD`, written by the
registry's ledgered deny path (or by the tool itself, when the page moved
under it), with :data:`STOP_MARK` in its data. The runtime ends the run there
(``agents/runtime._jarvis_stop_of``) and the run's outcome is "Needs you"
(``agents/outcome`` counts the ledger's rows that begin with the lead).

ONE predicate, :func:`judge`, is read by the registry before its permission
decision (``tools/registry.invoke``): a call the site's consent covers is
lifted (no card: nobody is there to answer one), a call outside it is refused.
The tools check the same consent again when they run
(``browser/tools._ActingTool.execute``), so a lift is never the only check.
The deny floor stands: a ``Deny`` on a browser tool is decided before any
lift, and nothing here lifts a call outside a Jarvis browser run.

Who may set the mark: only the doors, from the record the person set up
(``scheduling/knobs``, ``reflex/router``, ``goals/engine``), on the run's OWN
options (:data:`RUN_OPTION`); the runtime copies it to each call's
``ToolContext.jarvis_run``. A model argument never sets it.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Mapping

#: The run's own option a door writes (never a model argument).
RUN_OPTION = "jarvis_browser"
#: The one word a schedule, a rule or a goal names it by.
BROWSER_WORD = "jarvis"

#: The tools a Jarvis browser run holds: the fourteen browser tools and the
#: form tool. Never the replay (a recorded task runs from its schedule only),
#: never the sign-in window (the person signs in themselves).
RUN_TOOLS: tuple[str, ...] = (
    "browser_get_status", "browser_list_tabs", "browser_get_active_tab",
    "browser_read_page", "browser_get_elements", "browser_screenshot",
    "browser_activate_tab", "browser_scroll", "browser_create_tab", "browser_close_tab",
    "browser_click", "browser_type", "browser_press_key", "browser_navigate",
    "browser_fill_form",
)
#: Reads that name no page's site (the tab list shows a site with no yes by
#: its site only, ``browser/tools._jarvis_tab_rows``).
NO_SITE_READS = frozenset({"browser_get_status", "browser_list_tabs", "browser_get_active_tab"})
#: Reads of a page: its site needs a yes (``read`` or ``act``).
PAGE_READS = frozenset({"browser_read_page", "browser_get_elements", "browser_screenshot"})
#: Opening a page: its site needs a yes (``read`` or ``act``).
OPENS = frozenset({"browser_navigate", "browser_create_tab"})
#: Changing a page: its site needs ``act`` and "may run with nobody there".
PAGE_ACTS = frozenset({"browser_click", "browser_type", "browser_press_key", "browser_scroll", "browser_fill_form"})
#: Moving between the run's own tabs: no site.
TAB_ACTS = frozenset({"browser_activate_tab", "browser_close_tab"})
#: Every call that counts against the step budget.
STEPS = OPENS | PAGE_ACTS | TAB_ACTS

#: The data key of a refusal that ends the run (read by the runtime).
STOP_MARK = "jarvis_stop"
#: The words every stop begins with (read by ``agents/outcome``: such a run
#: "Needs you").
STOP_LEAD = "Stopped in the Jarvis browser."
#: The registry's label for such a refusal.
LABEL = "stopped in the Jarvis browser"

NO_YES = (
    STOP_LEAD + " It has no yes for {host} yet, so nothing was opened or read there. "
    "To give it, say in a chat on your PC: let the Jarvis browser read {host}."
)
SITE_OFF = (
    STOP_LEAD + " {host} is switched off on the Jarvis browser card, so nothing was done there."
)
READ_ONLY_SITE = (
    STOP_LEAD + " It may only read {host}, so nothing was done there. To let it act, say in a "
    "chat on your PC: let the Jarvis browser act on {host} with nobody there."
)
NOT_NOBODY_THERE = (
    STOP_LEAD + " {host} may not run with nobody there, so nothing was done there. To let it, "
    "say in a chat on your PC: let the Jarvis browser act on {host} with nobody there."
)
OUT_OF_STEPS = (
    STOP_LEAD + " This run used its {n} steps there, so it did nothing more."
)
RISKY = (
    STOP_LEAD + " {reason}. That needs your OK, and nobody was there to give it, so nothing was done."
)
NEVER_YOURS = (
    STOP_LEAD + " This work uses the Jarvis browser only, never Your browser, so nothing was done."
)
WEB_ONLY = (
    STOP_LEAD + " It opens web pages only (addresses starting with http or https), so nothing was opened."
)


def web_only_words(dest: str) -> str:
    """The stop words for a page opened at ``dest`` that has no site name
    here: :data:`WEB_ONLY`, or (H-23 review 4) for a web address whose
    site's name has no plain-letter form, that, in true words."""
    from .jarvis_sites import NAME_UNCLEAR, unclear_name

    return f"{STOP_LEAD} {NAME_UNCLEAR} Nothing was opened." if unclear_name(dest) else WEB_ONLY
#: The reason a password or payment field stops a run (:func:`risky`).
PASSWORD_FIELD = "This is a password or payment field"
#: D-07.4: the site signed the Jarvis browser out (a sign-in page where the
#: run was sent). It never fills a password and never presses Sign in.
SIGNED_OUT = (
    STOP_LEAD + " Needs you: sign in to {host}. The Jarvis browser is signed out there, so nothing "
    "more was done. Press Open on the Jarvis browser card on the Browser page and sign in."
)

#: 07-c review: a run with nobody there that finds the Jarvis browser
#: unusable right now (its sign-in window open, a task being recorded in it,
#: or switched off) stops there, "Needs you", instead of spending its turns on
#: refusals (:func:`held_stop`).
WINDOW_STOP = (
    STOP_LEAD + " Needs you: its window is open on this PC, so nothing was done in it. "
    "Close the window, then run this again."
)
RECORDING_STOP = (
    STOP_LEAD + " Needs you: a task is being recorded in it, so nothing was done. Stop the "
    "recording on the Jarvis browser card on the Browser page, then run this again."
)
OFF_STOP = (
    STOP_LEAD + " Needs you: it is off, so nothing was done. Switch it to Read pages only or Read "
    "and act on the Jarvis browser card on the Browser page, then run this again."
)

#: A schedule, rule or goal that names the Jarvis browser while it is off.
OFF_REFUSAL = (
    "The Jarvis browser is off, so this cannot use it. Switch it to Read pages only or Read and "
    "act on the Jarvis browser card on the Browser page first."
)
#: 07-c review: a schedule, rule or goal is given the Jarvis browser with
#: nobody there on the PC, never from a paired phone (turning it off is
#: allowed there). Said by every door that turns it on
#: (:func:`turn_on_refusal`).
FROM_PHONE_REFUSAL = (
    "Work that runs with nobody there is given the Jarvis browser on your PC, not from your phone, "
    "so nothing was changed. Open this on your PC."
)
#: H-19: …and the card of a chat started on the PC that asked to give it is
#: answered on the PC too: an Allow pressed on a paired phone, or a reply
#: from a destination (``phone/context.card_answered_away``), gives nothing.
ANSWERED_AWAY_REFUSAL = (
    "Work that runs with nobody there is given the Jarvis browser on your PC, and this card was "
    "answered from your phone or a message, so nothing was changed. Ask again in the chat on your PC "
    "and answer the card there."
)
#: 07-c review 3: …and, once a phone has been paired here, never from other
#: work no person at this PC started either (a destination's message such as
#: Slack or email, another computer's or app's door, a schedule, rule or goal
#: running on its own): the same decision as ``phone/allowed._held``. Said
#: after ``phone/allowed.away_words`` (where that work came from).
AWAY_REFUSAL = (
    "Work that runs with nobody there is given the Jarvis browser on your PC, so nothing was changed. "
    "Open this on your PC."
)
#: …and anything but the one word.
NOT_A_BROWSER ='browser must be "jarvis" (the Jarvis browser); work with nobody there never uses Your browser.'


@dataclass(frozen=True)
class Verdict:
    """:func:`judge`'s answer. ``lift``: the site's consent covers this call
    (the registry asks nobody); ``refusal``: the words that stop the run.
    Neither: the registry decides as it always has."""

    lift: bool = False
    refusal: str = ""


_NOTHING = Verdict()
_LIFT = Verdict(lift=True)


# --------------------------------------------------------------------------- #
# whose run is it
# --------------------------------------------------------------------------- #


def wanted(value: Any) -> bool:
    """Whether a record's ``browser`` value names the Jarvis browser."""
    return isinstance(value, str) and value.strip().lower() == BROWSER_WORD


def check_value(value: Any) -> str:
    """The one word a record may carry ("" or "jarvis"); raises ValueError
    with words for anything else."""
    if value is None or value == "":
        return ""
    if wanted(value):
        return BROWSER_WORD
    raise ValueError(NOT_A_BROWSER)


def off_refusal(platform: Any) -> str:
    """:data:`OFF_REFUSAL` while the Jarvis browser is off (or missing), else
    "". Read where a record that names it is made or changed. Never raises."""
    runtime = getattr(platform, "jarvis_browser", None)
    if runtime is None:
        return OFF_REFUSAL
    try:
        access = runtime.access()
    except Exception:  # noqa: BLE001 — unreadable: off
        return OFF_REFUSAL
    return "" if access in ("read_only", "interactive") else OFF_REFUSAL


def away_refusal(platform: Any) -> str:
    """The words that refuse turning a schedule's, rule's or goal's use of
    the Jarvis browser ON from where the work being done came from, else "".
    The same decision as ``phone/allowed._held``:

    * from a paired phone (``phone/context.from_phone``): :data:`FROM_PHONE_REFUSAL`;
    * (H-19) a call whose card was answered away from this PC (a paired
      phone's Allow, a destination's reply: ``phone/context
      .card_answered_away``), whoever started the chat:
      :data:`ANSWERED_AWAY_REFUSAL`;
    * started by a person at this PC (``phone/context.pc_started``): "";
    * any other work (a destination's message, another computer's or app's
      door, work running on its own) once a phone has ever been paired here
      (``phone/allowed.paired_for_now``): ``away_words()`` and
      :data:`AWAY_REFUSAL`; before any phone was paired nothing changes.

    Never raises; a look that raises refuses (fails closed)."""
    try:
        from ..phone.context import card_answered_away, from_phone, pc_started

        if from_phone():
            return FROM_PHONE_REFUSAL
        if card_answered_away():
            return ANSWERED_AWAY_REFUSAL
        if pc_started():
            return ""
        engine = getattr(platform, "engine", None)
        if engine is None:
            return ""
        from ..phone.allowed import away_words, paired_for_now

        return away_words() + AWAY_REFUSAL if paired_for_now(engine) else ""
    except Exception:  # noqa: BLE001 — cannot tell: refused (fails closed)
        return FROM_PHONE_REFUSAL


def turn_on_refusal(platform: Any) -> str:
    """The words that refuse turning a schedule's, rule's or goal's use of
    the Jarvis browser ON right now: from a paired phone or other work no
    person at this PC started (:func:`away_refusal`), or while it is off
    (:func:`off_refusal`); "" when it may. The one look every door that
    turns it on asks (the rule, goal and schedule routes and chat tools; the
    schedule's add-time check asks :func:`away_refusal` itself). Never raises."""
    return away_refusal(platform) or off_refusal(platform)


def refusal_status(words: str) -> int:
    """The HTTP status a route refuses :func:`turn_on_refusal`'s words with:
    400 while the Jarvis browser is off, else 403 (where the work came from,
    as every phone refusal past the door)."""
    return 400 if words == OFF_REFUSAL else 403


def run_option_of(session: Any) -> bool:
    """Whether a run's OWN options carry :data:`RUN_OPTION`. Pure."""
    try:
        from ..scheduling.knobs import session_options

        return session_options(session).get(RUN_OPTION) is True
    except Exception:  # noqa: BLE001
        return False


def in_run(ctx: Any) -> bool:
    """Whether this call belongs to a Jarvis browser run (the runtime sets
    ``ToolContext.jarvis_run`` from the run's own options)."""
    return getattr(ctx, "jarvis_run", False) is True


def stop_data(extra: "Mapping[str, Any] | None" = None) -> dict[str, Any]:
    return {"status": "refused", STOP_MARK: True, **dict(extra or {})}


def stop_result(words: str) -> Any:
    """A refusal that ends a Jarvis browser run (the tool's own, when the page
    moved after the registry's look)."""
    from ..tools.base import ToolResult

    # The words once: a failed call's error and output are both handed on
    # (``tools/registry.compose_failure_text``), so the output stays empty.
    return ToolResult(ok=False, error=words, output="", data=stop_data())


def held_stop(result: Any) -> str:
    """07-c review: the stop words for a refusal that means the Jarvis
    browser cannot be used right now at all (:data:`WINDOW_STOP`,
    :data:`RECORDING_STOP`, :data:`OFF_STOP`), "" for any other result.
    ``result``: a refusal's words or a ``ToolResult``. Never raises."""
    try:
        from .managed_backend import RECORDING_OPEN, WINDOW_OPEN

        if isinstance(result, str):
            text, code = result, ""
        else:
            if getattr(result, "ok", True) is not False:
                return ""
            text = str(getattr(result, "error", "") or getattr(result, "output", "") or "")
            data = getattr(result, "data", None)
            code = str(data.get("code") or "") if isinstance(data, dict) else ""
        if WINDOW_OPEN in text:
            return WINDOW_STOP
        if RECORDING_OPEN in text:
            return RECORDING_STOP
        if code == "BROWSER_ACCESS_OFF" or text.startswith("BROWSER_ACCESS_OFF"):
            return OFF_STOP
    except Exception:  # noqa: BLE001 — unreadable: not a stop
        return ""
    return ""


def is_stop(result: Any) -> bool:
    """A FAILED call marked as a Jarvis browser stop. A result's data is data
    (a connected app's tool puts the remote's reply there), so the runtime
    reads this only in a Jarvis browser run, for a browser tool."""
    data = getattr(result, "data", None)
    return (
        getattr(result, "ok", True) is False
        and isinstance(data, dict)
        and data.get(STOP_MARK) is True
        and str(getattr(result, "error", "") or "").lstrip().startswith(STOP_LEAD)
    )


def risky(reason: str) -> str:
    """:data:`RISKY` for the door's reason (its first letter raised, its
    last full stop dropped)."""
    text = " ".join(str(reason or "").split()).rstrip(".") or "This step needs a person"
    return RISKY.format(reason=text[:1].upper() + text[1:])


def run_specs(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The run's tool definitions with one line in front of each browser
    tool's words: it works in the Jarvis browser, never the user's own."""
    note = (
        "In this run the browser tools work in the Jarvis browser (Iron Jarvis's own browser, "
        "with the sign-ins the user made in it), never in the user's own browser. "
    )
    out: list[dict[str, Any]] = []
    for spec in specs:
        if isinstance(spec, dict) and spec.get("name") in RUN_TOOLS:
            spec = {**spec, "description": note + str(spec.get("description") or "")}
        out.append(spec)
    return out


# --------------------------------------------------------------------------- #
# the step budget
# --------------------------------------------------------------------------- #

_STEPS_LOCK = threading.Lock()
_STEPS_TAKEN: "OrderedDict[str, int]" = OrderedDict()
_STEPS_KEPT = 512


def _ledger_steps(engine: Any, session_id: str) -> int:
    """The acting calls this run already made (a run resumed after a restart
    keeps what it spent). BLOCKING."""
    if engine is None or not session_id:
        return 0
    try:
        from sqlmodel import Session, func, select

        from ..core.models import ToolInvocation

        with Session(engine) as db:
            return int(db.exec(
                select(func.count()).select_from(ToolInvocation).where(
                    ToolInvocation.session_id == session_id,
                    ToolInvocation.tool.in_(sorted(STEPS)),  # type: ignore[attr-defined]
                )
            ).one())
    except Exception:  # noqa: BLE001 — unreadable: start from none
        return 0


def take_steps(engine: Any, session_id: str, n: int, limit: int) -> bool:
    """Spend ``n`` acting steps of ``session_id``'s budget of ``limit``: the
    check and the spend under ONE lock, so two calls of one step cannot both
    take the last one. False (nothing spent) when they do not fit. BLOCKING
    (the first look at a run reads its ledger)."""
    want = max(1, int(n or 1))
    cap = max(1, int(limit or 1))
    with _STEPS_LOCK:
        if session_id not in _STEPS_TAKEN:
            _STEPS_TAKEN[session_id] = _ledger_steps(engine, session_id)
        _STEPS_TAKEN.move_to_end(session_id)
        if _STEPS_TAKEN[session_id] + want > cap:
            return False
        _STEPS_TAKEN[session_id] += want
        while len(_STEPS_TAKEN) > _STEPS_KEPT:
            _STEPS_TAKEN.popitem(last=False)
        return True


def forget_steps(session_id: str) -> None:
    with _STEPS_LOCK:
        _STEPS_TAKEN.pop(str(session_id or ""), None)
        _SENT_TO.pop(str(session_id or ""), None)


# --------------------------------------------------------------------------- #
# D-07.4: signed out
# --------------------------------------------------------------------------- #

#: The site each run was last sent to (the address it opened, before any
#: redirect), so a sign-in page on another site (an identity provider) is
#: told as "sign in to <the site the run was sent to>".
_SENT_TO: "OrderedDict[str, str]" = OrderedDict()

#: The calls after which the page is looked at for a sign-in page: the page
#: a run opened, read, or changed (a click or a key may move to a sign-in
#: page). A scroll and the tab moves change no address.
SIGN_IN_CHECKED = OPENS | PAGE_READS | frozenset(
    {"browser_click", "browser_type", "browser_press_key", "browser_fill_form"}
)


def note_sent_to(session_id: str, host: str) -> None:
    sid = str(session_id or "")
    if not sid or not host:
        return
    with _STEPS_LOCK:
        _SENT_TO[sid] = host
        _SENT_TO.move_to_end(sid)
        while len(_SENT_TO) > _STEPS_KEPT:
            _SENT_TO.popitem(last=False)


def sent_to(session_id: str) -> str:
    with _STEPS_LOCK:
        return _SENT_TO.get(str(session_id or ""), "")


def signed_out(session_id: str, url: str) -> str:
    """:data:`SIGNED_OUT` naming the site the run was sent to (else the
    page's own)."""
    from .jarvis_sites import host_of

    return SIGNED_OUT.format(host=sent_to(session_id) or host_of(url) or "that site")


def _sign_in(url: str, elements: Any = ()) -> bool:
    from .replay import sign_in_page

    rows = elements if isinstance(elements, (list, tuple)) else ()
    return bool(url) and sign_in_page(url, rows)


async def after_call(
    name: str, runtime: Any, args: Mapping[str, Any], result: Any, session_id: str
) -> Any:
    """D-07.4 for a run with nobody there: after a page was opened, read or
    changed, a sign-in page where the run was sent (its address names
    signing in, or it holds a password field) ends the run "Needs you: sign
    in to <site>" (:data:`SIGNED_OUT`) instead of handing the model a login
    form as if it were the page. ``result`` unchanged otherwise. Never
    raises."""
    try:
        from .jarvis_sites import host_of

        if name in OPENS and getattr(result, "ok", False):
            dest = host_of(str((args or {}).get("url") or ""))
            if dest:
                note_sent_to(session_id, dest)
        if getattr(result, "ok", True) is False and not is_stop(result):
            # 07-c review: the Jarvis browser off (or its window open, or a
            # recording in it) stops the run at the first refusal.
            held = held_stop(result)
            if held:
                return stop_result(held)
            # Every refusal of a password or payment field in the Jarvis
            # browser (the read field, the field the plan resolved, the page
            # reader's own look at a field named by css) stops a run with
            # nobody there: nobody can type it, and the model is not left to
            # work around it.
            from .managed_backend import NO_PASSWORDS

            if NO_PASSWORDS in str(getattr(result, "error", "") or ""):
                return stop_result(risky(PASSWORD_FIELD))
            return result
        if name not in SIGN_IN_CHECKED or getattr(result, "ok", False) is not True:
            return result
        data = getattr(result, "data", None)
        data = data if isinstance(data, dict) else {}
        # The page as it is now (a redirect may have moved it after the
        # reply was written); the reply's own address when it cannot be read.
        url = str(data.get("url") or "")
        tab = data.get("tab_id", (args or {}).get("tab_id"))
        has_page, now = await page_url(runtime, tab)
        if has_page and now:
            url = now
        elements = data.get("elements") if name in PAGE_READS else ()
        if _sign_in(url, elements):
            return stop_result(signed_out(session_id, url))
        return result
    except Exception:  # noqa: BLE001 — the look failed: the result stands
        return result


def step_limit(runtime: Any) -> int:
    """The computer-use step budget (``policy.max_steps``, 20 by default)."""
    policy = getattr(runtime, "policy", None)
    try:
        value = int(getattr(policy, "max_steps", 20) or 20)
    except (TypeError, ValueError):
        value = 20
    return max(1, value)


def _steps_of(name: str, args: Mapping[str, Any]) -> int:
    if name == "browser_fill_form":
        steps = args.get("steps") if isinstance(args, Mapping) else None
        return max(1, len(steps)) if isinstance(steps, list) else 1
    return 1


# --------------------------------------------------------------------------- #
# the one predicate
# --------------------------------------------------------------------------- #


async def site_row(runtime: Any, host: str) -> "dict[str, Any] | None":
    """The site's row, read off the loop; None when it has none (or cannot
    be read: an unreadable row never allows)."""
    sites = getattr(runtime, "sites", None)
    if sites is None or not host:
        return None
    try:
        return await asyncio.to_thread(sites.get, host)
    except Exception:  # noqa: BLE001
        return None


def read_words(host: str, row: "Mapping[str, Any] | None") -> str:
    """"" when the site may be opened and read with nobody there, else the
    stop words."""
    if row is None:
        return NO_YES.format(host=host)
    if row.get("access") in ("read", "act"):
        return ""
    return SITE_OFF.format(host=host)


def act_words(host: str, row: "Mapping[str, Any] | None") -> str:
    """"" when the site may be acted on with nobody there, else the stop
    words."""
    if row is None:
        return NO_YES.format(host=host)
    access = row.get("access")
    if access == "act":
        return "" if row.get("unattended") is True else NOT_NOBODY_THERE.format(host=host)
    if access == "read":
        return READ_ONLY_SITE.format(host=host)
    return SITE_OFF.format(host=host)


async def page_url(runtime: Any, tab_id: Any) -> "tuple[bool, str]":
    """``(has_page, url)`` of the tab a call would use, read without starting
    Edge (``ManagedBackend.peek_tab``). ``(False, "")`` when there is none to
    judge (the tool then refuses in its own words)."""
    peek = getattr(getattr(runtime, "backend", None), "peek_tab", None)
    if not callable(peek):
        return False, ""
    try:
        tab, url = await peek(tab_id)
    except Exception:  # noqa: BLE001 — the tool's own look refuses it in words
        return False, ""
    return tab is not None, str(url or "")


def _named_yours(args: Mapping[str, Any]) -> bool:
    from .tools import BROWSER_ARG, YOURS, browser_of

    raw = args.get(BROWSER_ARG) if isinstance(args, Mapping) else None
    if raw is None or str(raw).strip() == "":
        return False
    return browser_of(args) != "jarvis" and (browser_of(args) in (YOURS, None))


async def consent_words(
    name: str, runtime: Any, args: Mapping[str, Any], session_id: str = ""
) -> str:
    """The stop words for one call of a Jarvis browser run, judged on the
    site's yes as it stands now (without starting Edge), or "" (inside it,
    or nothing to judge: the tool then answers in its own words). Reads of a
    page and pages opened need a yes (read or act); a page changed needs act
    and "may run with nobody there". ONE rule for the registry's look
    (:func:`judge`) and the tool's own before it starts anything."""
    from .jarvis_sites import host_of

    if name in PAGE_READS or name in PAGE_ACTS:
        has_page, url = await page_url(runtime, args.get("tab_id"))
        if not has_page or not url or url == "about:blank":
            return ""
        host = host_of(url)
        if not host:
            # A read of a page that is not on the web: the tool's own words.
            return WEB_ONLY if name in PAGE_ACTS else ""
        row = await site_row(runtime, host)
        if (row is None or row.get("access") not in ("read", "act")) and _sign_in(url):
            # D-07.4: the site sent the browser to sign in on a site with no
            # yes (an identity provider): the person signs in, no yes asked.
            return signed_out(session_id, url)
        return read_words(host, row) if name in PAGE_READS else act_words(host, row)
    if name in OPENS:
        dest = str(args.get("url") or "").strip()
        if not dest or dest == "about:blank":
            return ""
        host = host_of(dest)
        if not host:
            return web_only_words(dest)
        return read_words(host, await site_row(runtime, host))
    return ""


async def judge(tool: Any, name: str, args: Any, ctx: Any) -> Verdict:
    """Next leaps 07-c: what a Jarvis browser run's call may do with nobody
    there. Read by ``tools/registry.invoke`` before its permission decision,
    for a call in a Jarvis browser run (:func:`in_run`) to one of
    :data:`RUN_TOOLS`; anything else is :data:`_NOTHING` (the registry decides
    as before). Never raises: a look that fails lifts nothing."""
    if not in_run(ctx) or name not in RUN_TOOLS:
        return _NOTHING
    args = args if isinstance(args, Mapping) else {}
    try:
        if _named_yours(args):
            return Verdict(refusal=NEVER_YOURS)
        runtime = getattr(tool, "jarvis", None)
        if runtime is None or name in NO_SITE_READS:
            return _NOTHING
        words = await consent_words(name, runtime, args, str(getattr(ctx, "session_id", "") or ""))
        if words:
            return Verdict(refusal=words)
        if name in PAGE_READS:
            return _NOTHING
        # Every call that changes something spends a step of the budget.
        limit = step_limit(runtime)
        took = await asyncio.to_thread(
            take_steps, getattr(ctx, "engine", None), str(getattr(ctx, "session_id", "") or ""),
            _steps_of(name, args), limit,
        )
        if not took:
            return Verdict(refusal=OUT_OF_STEPS.format(n=limit))
        return _LIFT
    except Exception:  # noqa: BLE001 — a look that fails lifts nothing
        return _NOTHING


__all__ = [
    "BROWSER_WORD",
    "LABEL",
    "RUN_OPTION",
    "RUN_TOOLS",
    "STOP_LEAD",
    "STOP_MARK",
    "Verdict",
    "SIGNED_OUT",
    "act_words",
    "after_call",
    "FROM_PHONE_REFUSAL",
    "check_value",
    "consent_words",
    "in_run",
    "is_stop",
    "judge",
    "away_refusal",
    "AWAY_REFUSAL",
    "held_stop",
    "off_refusal",
    "refusal_status",
    "turn_on_refusal",
    "read_words",
    "risky",
    "run_option_of",
    "run_specs",
    "stop_result",
    "take_steps",
    "wanted",
]
