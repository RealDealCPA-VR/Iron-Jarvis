"""A recorded task, run in the Jarvis browser step by step BY CODE (next
leaps 07-b, idea 07).

WHAT RUNS. ``steps.json`` beside the recording's ``SKILL.md``
(``browser/recording.write_steps``): the cleaned steps and the checks the user
ticked under "What shows it worked?". :func:`run_steps` opens a new tab in the
Jarvis browser and does each step itself, never a model choosing a click:

* a page step opens the recorded address (``navigate``) or checks that the
  page the step before led to is the recorded one (``arrive``);
* an element step reads the page again and RE-FINDS the element by its role
  and name (case folded, whole, as the page reader matches them): none, or
  more than one, stops the run at that step and says which;
* every step that changes something passes through the ONE risk door
  (``risk.browser_risk_decision``); a step it flags (paying, deleting, a
  password, a flagged page) PARKS the run as "Needs you" and nothing is sent;
* typing into a password or payment field, and choosing a file, always park
  the run: no value for those is ever kept, and none is typed;
* a page that asks to sign in where a recorded page should be ends the run
  "Needs you: sign in to <site>"; it never fills a password and never tries
  to get past a site's extra check.

After the last step the checks run on one read of the page
(``endstate.run_checks``) and a picture of the page is saved through the
artifact store, with its absolute path. "Done" is said only when every check
passed; a failed check is a failed run ("Could not prove it finished"), and so
is a recording with no check at all.

WITH NOBODY THERE (a schedule's run, :func:`fire`): ``browser_replay`` is
called through the REAL registry (``tools/registry.invoke``) with the run's
override ``ask`` and the schedule's standing OKs, so it runs only when BOTH

1. every site the recording uses has ``unattended`` on (asked once per site,
   by name: :func:`allow_schedule`), and
2. the schedule holds a standing OK for these EXACT arguments: the
   recording's name and the hash of its ``steps.json``
   (:func:`replay_args`), so an edited recording asks again.

The run never reaches Your browser: the tool holds the Jarvis browser only,
and refuses a call that names another (:data:`NEVER_YOURS`).

Every run writes one :class:`JarvisReplayRun` row (its outcome, the step it
stopped at, the checks, the picture), and a step that raises is a failed
step. Functions marked BLOCKING touch SQLite or the disk.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable, Mapping

from sqlmodel import Field, Session, SQLModel, select

from ..core.ids import new_id, utcnow
from ..core.logging import get_logger
from . import endstate
from . import protocol as P
from .errors import ANSWER_LOST_CODES, BrowserError
from .jarvis_sites import ACCESS_ACT, host_of

log = get_logger("browser.replay")

#: The tool a schedule runs a recorded task through.
REPLAY_TOOL = "browser_replay"
#: The tools whose work a replay does step by step: a Deny on any one of them
#: refuses the whole replay (``registry.invoke`` reads ``acts_through``).
ACTS_THROUGH: tuple[str, ...] = ("browser_navigate", "browser_click", "browser_type", "browser_press_key")
#: Each recorded step kind and the tool whose door it passes.
STEP_TOOL: dict[str, str] = {
    "navigate": "browser_navigate",
    "click": "browser_click",
    "type": "browser_type",
    "select": "browser_type",
    "key": "browser_press_key",
}
#: The ledger's session id for a schedule's replay: ``replay:<run id>``.
SESSION_PREFIX = "replay:"
#: The schedule knob's one value.
BROWSER_KNOB = "jarvis"

# Outcomes (the run row's ``status``).
DONE = "done"
NOT_PROVED = "not_proved"
NEEDS_YOU = "needs_you"
FAILED = "failed"
#: Stopped by Emergency stop (the person's own stop): the schedule's row
#: reads Stopped and nothing is delivered (``scheduling/run_outcome.
#: STATUS_CANCELLED``, the same word).
CANCELLED = "cancelled"
OUTCOMES: tuple[str, ...] = (DONE, NOT_PROVED, NEEDS_YOU, FAILED, CANCELLED)

#: How long a replay stopped mid-step waits to close the tab it opened.
CLOSE_ON_STOP_S = 10.0

#: How often, and how long apart, an ``arrive`` step looks for its page.
ARRIVE_TRIES = 6
ARRIVE_PAUSE_S = 0.5

#: Words in an address that mark a sign-in page, matched on token/segment
#: boundaries so ordinary words like ``lesson``, ``author``, ``authority``,
#: ``assorted``, ``blossom``, or ``crossorigin`` never false-positive (C10-C12).
_SIGN_IN_WORDS: tuple[str, ...] = ("login", "log-in", "signin", "sign-in", "sign_in", "logon", "auth", "sso")
_SIGN_IN_RE = re.compile(
    r"(?:^|[^a-z0-9])(login|log[-_]?in|signin|sign[-_]?in|logon|oauth2?|sso|auth|authenticate|authorize)(?:$|[^a-z0-9])"
)

NEVER_YOURS = (
    "A recorded task runs only in the Jarvis browser, never in Your browser. Nothing was done."
)
NOT_FROM_HERE = (
    "A recorded task runs in the Jarvis browser from its schedule. Ask in chat to put it on "
    "a schedule; Run now in its row's menu on the Schedules page then runs it. Nothing was done."
)
CHANGED = (
    "The recording “{name}” changed since it was allowed to run with nobody there, so it "
    "did not run. Allow it again on its schedule's row."
)
NO_CHECKS = (
    "Could not prove it finished: this task has nothing to check it by. Record it again and "
    "tick what shows it worked."
)


class ReplayRefused(ValueError):
    """A replay that cannot start, with one plain sentence why."""


# --------------------------------------------------------------------------- #
# The run's record
# --------------------------------------------------------------------------- #


class JarvisReplayRun(SQLModel, table=True):
    """One run of a recorded task in the Jarvis browser (07-b)."""

    __tablename__ = "jarvisreplayrun"

    id: str = Field(primary_key=True)
    schedule: str = Field(default="", index=True)
    skill: str = ""
    steps_hash: str = ""
    status: str = ""
    words: str = ""
    step: int = 0
    steps_done: int = 0
    checks_json: str = "[]"
    picture_path: str = ""
    picture_name: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None


def _run_row(rec: JarvisReplayRun) -> dict[str, Any]:
    try:
        checks = json.loads(rec.checks_json or "[]")
    except ValueError:
        checks = []
    return {
        "id": rec.id,
        "schedule": rec.schedule,
        "skill": rec.skill,
        "status": rec.status,
        "words": rec.words,
        "step": rec.step,
        "steps_done": rec.steps_done,
        "checks": checks if isinstance(checks, list) else [],
        "picture_path": rec.picture_path,
        "picture_url": picture_url(rec.picture_name),
        "started_at": rec.started_at.isoformat() if rec.started_at else None,
        "ended_at": rec.ended_at.isoformat() if rec.ended_at else None,
    }


def picture_url(name: str) -> str:
    """The daemon path the dashboard shows a saved picture from, or ""."""
    if not name:
        return ""
    from .screenshot import artifact_url

    return artifact_url(name)


def write_run(engine: Any, run_id: str, schedule: str, skill: str, sha: str, result: "ReplayResult") -> dict[str, Any]:
    """Write one run's result in ONE transaction (made, or finished when the
    row exists). BLOCKING."""
    with Session(engine) as db:
        rec = db.get(JarvisReplayRun, run_id)
        if rec is None:
            rec = JarvisReplayRun(id=run_id, schedule=schedule, skill=skill, steps_hash=sha)
        rec.status = result.status
        rec.words = result.words[:500]
        rec.step = int(result.step or 0)
        rec.steps_done = int(result.steps_done or 0)
        rec.checks_json = json.dumps(result.checks, ensure_ascii=False)
        rec.picture_path = result.picture_path
        rec.picture_name = result.picture_name
        rec.ended_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return _run_row(rec)


def last_runs(engine: Any, schedules: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The newest run of each named schedule. BLOCKING. Never raises."""
    names = [str(n) for n in schedules if n]
    if not names:
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        with Session(engine) as db:
            rows = db.exec(
                select(JarvisReplayRun)
                .where(JarvisReplayRun.schedule.in_(names))  # type: ignore[attr-defined]
                .order_by(JarvisReplayRun.started_at.desc())  # type: ignore[attr-defined]
            ).all()
            for rec in rows:
                out.setdefault(rec.schedule, _run_row(rec))
    except Exception:  # noqa: BLE001 — no table yet: no runs
        log.debug("replay runs not readable", exc_info=True)
    return out


# --------------------------------------------------------------------------- #
# The result of one run
# --------------------------------------------------------------------------- #


@dataclass
class ReplayResult:
    """What one run came to. ``words`` is one plain sentence."""

    status: str
    words: str
    step: int = 0
    steps_done: int = 0
    total: int = 0
    checks: list[dict[str, Any]] = field(default_factory=list)
    picture_path: str = ""
    picture_name: str = ""
    site: str = ""

    def data(self) -> dict[str, Any]:
        out = asdict(self)
        out["picture_url"] = picture_url(self.picture_name)
        return out


def _flat(text: Any, limit: int = 80) -> str:
    return " ".join(str(text or "").split())[:limit]


def _step_words(step: Mapping[str, Any]) -> str:
    """One step as a person says it, page words quoted and bounded."""
    kind = str(step.get("kind") or "")
    if kind in ("navigate", "arrive"):
        return f"open {_flat(step.get('url'), 120)}"
    target = step.get("target") if isinstance(step.get("target"), Mapping) else {}
    name = _flat(target.get("name") or target.get("text"))
    role = _flat(target.get("role"), 30) or "element"
    what = f"the {role} “{name}”" if name else f"the {role}"
    if kind == "click":
        return f"click {what}"
    if kind in ("type", "select"):
        return f"fill in {what}"
    if kind == "key":
        return f"press {_flat(step.get('key'), 20)}"
    if kind == "file":
        return f"choose a file in {what}"
    return "a step"


def sign_in_page(url: str, elements: Iterable[Mapping[str, Any]] = ()) -> bool:
    """Whether a page looks like a sign-in page: its address names signing in,
    or it holds a password field."""
    low = str(url or "").lower()
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(low)
        where = f"{parts.hostname or ''}{parts.path or ''}"
        if parts.query:
            where = f"{where}?{parts.query}"
    except ValueError:
        where = low
    if _SIGN_IN_RE.search(where):
        return True
    for el in elements or ():
        if not isinstance(el, Mapping):
            continue
        kind = str(el.get("type") or el.get("field_type") or el.get("input_type") or "").lower()
        auto = str(el.get("autocomplete") or "").lower()
        if kind == "password" or "password" in auto:
            return True
    return False


def _same_page(seen: str, recorded: str) -> bool:
    """The page's scheme, host and path are the recorded ones."""
    from .recording import page_url

    return bool(recorded) and page_url(seen) == recorded


def _find(elements: Iterable[Mapping[str, Any]], role: str, name: str) -> list[dict[str, Any]]:
    want_role, want_name = role.strip().casefold(), name.strip().casefold()
    return [
        dict(el)
        for el in elements or ()
        if isinstance(el, Mapping)
        and str(el.get("role") or "").strip().casefold() == want_role
        and str(el.get("name") or "").strip().casefold() == want_name
    ]


def _sensitive(el: Mapping[str, Any]) -> bool:
    if el.get("sensitive") is True:
        return True
    kind = str(el.get("type") or el.get("field_type") or "").strip().lower()
    auto_raw = str(el.get("autocomplete") or "").strip().lower()
    auto_tokens = set(auto_raw.split())
    return (
        kind in ("password", "file")
        or "password" in auto_raw
        or "one-time-code" in auto_tokens
        or any(tok.startswith("cc-") for tok in auto_tokens)
    )


# --------------------------------------------------------------------------- #
# Running the steps (the browser's own thread does the waiting)
# --------------------------------------------------------------------------- #


Pause = Callable[[float], Awaitable[Any]]


async def run_steps(
    runtime: Any,
    recording: Any,
    values: Mapping[str, Any] | None = None,
    *,
    unattended: bool,
    allowed_hosts: Iterable[str] = (),
    pause: Pause | None = None,
    session_id: str | None = None,
    stopped: Callable[[], bool] | None = None,
) -> ReplayResult:
    """Run ``recording``'s steps in the Jarvis browser ``runtime``, then its
    checks, and save the picture. Never raises: a step that raises is a
    failed step, with its number.

    ``stopped`` (a schedule's run: :func:`stop_check`) is read before every
    step, while a page step waits for its page, and before the checks: once
    it says so (Emergency stop), the run ends there and nothing more is done
    to the page."""
    from .risk import browser_risk_decision, own_app_refusal, request_text_of, tab_is_flagged

    wait = pause or asyncio.sleep
    steps = list(getattr(recording, "steps", []) or [])
    proof = list(getattr(recording, "proof", []) or [])
    hosts = {h for h in (allowed_hosts or ()) if h}
    vals = {str(k): str(v) for k, v in (values or {}).items() if isinstance(k, str)}
    total = len(steps)
    tab_id: int | None = None
    done = 0
    result: ReplayResult | None = None
    reading_checks = False

    def halted() -> bool:
        if stopped is None:
            return False
        try:
            return bool(stopped())
        except Exception:  # noqa: BLE001 — an unreadable switch reads as off, as the scheduler reads it
            return False

    async def tab_row() -> dict[str, Any]:
        rows = (await runtime.command(P.METHOD_LIST_TABS)).get("tabs") or []
        for row in rows:
            if row.get("id") == tab_id:
                return dict(row)
        raise BrowserError("TAB_NOT_FOUND", tab_id=tab_id)

    def stop(status: str, n: int, words: str, site: str = "") -> ReplayResult:
        return ReplayResult(status=status, words=words, step=n, steps_done=done, total=total, site=site)

    def switched_off(n: int, before: str) -> ReplayResult:
        # The person's own stop: ``cancelled``, never a failure (07-b review).
        return stop(CANCELLED, n, STOPPED_BY_SWITCH.format(before=before, done=done, total=total))

    async def where_am_i(n: int, recorded_host: str) -> ReplayResult | None:
        """After a page change: a sign-in page or a site the task may not use
        ends the run here."""
        row = await tab_row()
        url = str(row.get("url") or "")
        here = host_of(url)
        own = own_app_refusal(url)
        if own is not None:
            return stop(FAILED, n, f"Step {n} led to Iron Jarvis's own page, so the run stopped.")
        if not here or here not in hosts:
            if here and sign_in_page(url):
                site = recorded_host or here
                return stop(NEEDS_YOU, n, f"Needs you: sign in to {site}", site=site)
            where = here or "a page with no site"
            return stop(
                FAILED, n,
                f"Step {n} led to {where}, a site this task was not allowed to use, so the run stopped there.",
            )
        return None

    last_host = ""

    def off_site(n: int, url: str, elements: Any, *, at_end: bool = False) -> ReplayResult | None:
        """Before every element step and before the checks: the page must be
        on a site this task may use (``hosts``: the sites with the nobody-
        there yes). A click can lead anywhere, so this is read from the page
        itself, not from the steps. (Iron Jarvis's own page is refused by the
        page read itself, before this: ``runtime.read_page_snapshot``.)"""
        here = host_of(url)
        if here and here in hosts:
            return None
        if sign_in_page(url, elements):
            site = last_host or here
            return stop(NEEDS_YOU, n, f"Needs you: sign in to {site}", site=site)
        where = here or "a page with no site"
        if at_end:
            return stop(
                FAILED, n,
                f"The last step led to {where}, a site this task was not allowed to use, so its "
                "checks were not read there.",
            )
        return stop(
            FAILED, n,
            f"Step {n} was on {where}, a site this task was not allowed to use, so the run stopped "
            "there. Nothing was done there.",
        )

    async def read_here(n: int, *, at_end: bool = False) -> tuple[Any, ReplayResult | None]:
        """Read the page for step ``n`` (or for the checks), on a site this
        task may use. The tab's address is read first from the tab list (no
        page read), so a site the Jarvis browser has no row for gets the same
        sign-in or other-site sentence as any other site: the page read
        itself refuses such a site in words written for a model."""
        url = str((await tab_row()).get("url") or "")
        if url and own_app_refusal(url) is not None:
            return None, stop(FAILED, n, f"Step {n} led to Iron Jarvis's own page, so the run stopped.")
        away = off_site(n, url, (), at_end=at_end)
        if away is not None:
            return None, away
        try:
            snap = await runtime.read_page_snapshot(tab_id)
        except BrowserError as exc:
            if str(getattr(exc, "code", "")) != "PERMISSION_DENIED":
                raise
            # The page moved on between the two reads: read where it is now.
            away = off_site(n, str((await tab_row()).get("url") or ""), (), at_end=at_end)
            if away is not None:
                return None, away
            raise
        return snap, off_site(n, str(snap.url or ""), snap.elements, at_end=at_end)

    async def steps_then_checks() -> ReplayResult:
        nonlocal tab_id, done, last_host, reading_checks
        if total == 0:
            return stop(FAILED, 0, "This recording has no steps.")
        first = steps[0]
        if first.get("kind") not in ("navigate", "arrive"):
            return stop(FAILED, 1, "This recording does not say which page it starts on. Record it again.")
        opened = await runtime.command(P.METHOD_CREATE_TAB, dict(P.create_tab_params(None)))
        tab_id = opened.get("tab_id")
        for n, step in enumerate(steps, start=1):
            if halted():
                return switched_off(n, f"step {n}")
            kind = str(step.get("kind") or "")
            if kind in ("navigate", "arrive"):
                recorded = str(step.get("url") or "")
                recorded_host = host_of(recorded)
                last_host = recorded_host or last_host
                if kind == "arrive" and n > 1:
                    seen = ""
                    for _ in range(ARRIVE_TRIES):
                        if halted():
                            return switched_off(n, f"step {n}")
                        seen = str((await tab_row()).get("url") or "")
                        if _same_page(seen, recorded):
                            break
                        await wait(ARRIVE_PAUSE_S)
                    if _same_page(seen, recorded):
                        done += 1
                        continue
                    where = await where_am_i(n, recorded_host)
                    if where is not None:
                        return where
                    if sign_in_page(seen):
                        return stop(NEEDS_YOU, n, f"Needs you: sign in to {recorded_host}", site=recorded_host)
                    return stop(
                        FAILED, n,
                        f"Step {n} did not match: the page was not {_flat(recorded, 120)}.",
                    )
                if recorded_host not in hosts:
                    return stop(FAILED, n, f"Step {n} opens {recorded_host}, a site this task may not use.")
                own = own_app_refusal(recorded)
                if own is not None:
                    return stop(FAILED, n, f"Step {n} opens Iron Jarvis's own page, which is never opened.")
                decision = browser_risk_decision(
                    "browser_navigate",
                    url=recorded,
                    page_url=str((await tab_row()).get("url") or ""),
                    request_text=request_text_of(runtime),
                    policy=getattr(runtime, "policy", None),
                )
                if decision.requires_approval:
                    return stop(
                        NEEDS_YOU, n,
                        f"Needs you: step {n} ({_step_words(step)}) needs your OK: "
                        f"{_flat(decision.reason, 160)}. Nothing was opened.",
                    )
                await runtime.command(P.METHOD_NAVIGATE, dict(P.navigate_params(recorded, tab_id)))
                runtime.invalidate_snapshot(tab_id)
                where = await where_am_i(n, recorded_host)
                if where is not None:
                    return where
                seen = str((await tab_row()).get("url") or "")
                if not _same_page(seen, recorded):
                    snap = await runtime.read_page_snapshot(tab_id)
                    if sign_in_page(seen, snap.elements):
                        return stop(NEEDS_YOU, n, f"Needs you: sign in to {recorded_host}", site=recorded_host)
                    return stop(FAILED, n, f"Step {n} did not match: the page was not {_flat(recorded, 120)}.")
                done += 1
                continue

            if kind == "file":
                return stop(
                    NEEDS_YOU, n,
                    f"Needs you: step {n} chooses a file, which only you do. Nothing was chosen.",
                )
            if kind in ("type", "select") and step.get("sensitive"):
                return stop(
                    NEEDS_YOU, n,
                    f"Needs you: step {n} is a password, payment or file field, which only you fill in. "
                    "Nothing was typed.",
                )
            target = step.get("target") if isinstance(step.get("target"), Mapping) else None
            snap, away = await read_here(n)
            if away is not None:
                return away
            if kind == "key" and not target:
                found_row: dict[str, Any] | None = None
            else:
                role = str((target or {}).get("role") or "")
                name = str((target or {}).get("name") or "")
                if not role or not name:
                    return stop(
                        FAILED, n,
                        f"Step {n} ({_step_words(step)}) names no element by its role and name, so it "
                        "cannot be found again by itself.",
                    )
                rows = _find(snap.elements, role, name)
                if not rows:
                    here = str(snap.url or "")
                    if sign_in_page(here, snap.elements):
                        site = host_of(here) or ""
                        return stop(NEEDS_YOU, n, f"Needs you: sign in to {site}", site=site)
                    return stop(FAILED, n, f"Step {n} did not match: {_step_words(step)} is not on the page.")
                if len(rows) > 1:
                    return stop(
                        FAILED, n,
                        f"Step {n} did not match: more than one {_flat(role, 30)} “{_flat(name)}” is on the page.",
                    )
                found_row = rows[0]
            text = ""
            if kind in ("type", "select"):
                if found_row is not None and _sensitive(found_row):
                    return stop(
                        NEEDS_YOU, n,
                        f"Needs you: step {n} is a password or payment field, which only you fill in. "
                        "Nothing was typed.",
                    )
                fixed = step.get("fixed")
                if isinstance(fixed, str) and fixed:
                    text = fixed
                else:
                    holder = str(step.get("placeholder") or "")
                    if unattended or holder not in vals:
                        return stop(
                            NEEDS_YOU, n,
                            f"Needs you: step {n} asks for “{_flat(holder, 40)}” each time. Nothing was typed.",
                        )
                    text = vals[holder]
            tool = STEP_TOOL.get(kind, "")
            if not tool:
                return stop(FAILED, n, f"Step {n} is not a step Iron Jarvis knows.")
            decision = browser_risk_decision(
                tool,
                target_label=str((found_row or {}).get("name") or ""),
                target_element=found_row,
                text=text,
                page_url=str(snap.url or ""),
                page_flagged=tab_is_flagged(getattr(runtime, "snapshots", None), tab_id),
                request_text=request_text_of(runtime),
                policy=getattr(runtime, "policy", None),
                key=str(step.get("key") or "") if kind == "key" else "",
            )
            if decision.requires_approval:
                return stop(
                    NEEDS_YOU, n,
                    f"Needs you: step {n} ({_step_words(step)}) needs your OK: "
                    f"{_flat(decision.reason, 160)}. Nothing was done to the page.",
                )
            el_target = {"element_id": str(found_row.get("id") or "")} if found_row else None
            origin = P.page_origin(str(snap.url or ""))
            if kind == "click":
                params = dict(P.click_params(el_target or {}, tab_id, snapshot_id=snap.snapshot_id or None))
                method = P.METHOD_CLICK
            elif kind in ("type", "select"):
                params = dict(P.type_text_params(
                    el_target or {}, text, tab_id, clear=True, snapshot_id=snap.snapshot_id or None,
                ))
                method = P.METHOD_TYPE_TEXT
            else:
                params = dict(P.press_key_params(
                    str(step.get("key") or ""), tab_id, target=el_target, snapshot_id=snap.snapshot_id or None,
                ))
                method = P.METHOD_PRESS_KEY
            if origin and method in P.ORIGIN_CHECKED_METHODS:
                params["origin"] = origin
            try:
                await runtime.command(method, params)
            except BrowserError as exc:
                if exc.code in ANSWER_LOST_CODES:
                    return stop(
                        FAILED, n,
                        f"Step {n} ({_step_words(step)}) got no answer from the page, so it is not known "
                        "whether it was done. It was not tried again.",
                    )
                raise
            runtime.invalidate_snapshot(tab_id)
            done += 1

        # The checks, on one read of the page (on a site this task may use).
        if halted():
            return switched_off(total, "its checks")
        reading_checks = True
        snap, away = await read_here(total, at_end=True)
        if away is not None:
            return away
        checks = endstate.run_checks(proof, url=str(snap.url or ""), text=str(snap.text or ""), elements=snap.elements)
        if not checks:
            result = ReplayResult(NOT_PROVED, NO_CHECKS, 0, done, total, checks)
        else:
            failed = [c for c in checks if not c.get("passed")]
            if failed:
                result = ReplayResult(
                    NOT_PROVED,
                    f"Could not prove it finished: {endstate.check_words(failed[0])} was not true.",
                    0, done, total, checks,
                )
            else:
                said = "; ".join(endstate.check_words(c) for c in checks[:3])
                result = ReplayResult(DONE, f"Done: {said}.", 0, done, total, checks)
        return result

    try:
        result = await steps_then_checks()
    except asyncio.CancelledError:
        # The registry's deadline, or the daemon closing: the tab it opened is
        # closed (bounded, shielded from a second stop), then the stop goes on
        # (``fire`` still writes the run's row). 07-b review note.
        if tab_id is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(runtime.command(P.METHOD_CLOSE_TAB, {"tab_id": tab_id})), CLOSE_ON_STOP_S,
                )
            except BaseException:  # noqa: BLE001 — the stop goes on whatever this did
                log.debug("a stopped recorded task's tab was not closed", exc_info=True)
        raise
    except BrowserError as exc:
        why = _flat(getattr(exc, "message", "") or exc, 200)
        if reading_checks:
            # Every step was done: the CHECKS could not be read, never a step.
            result = stop(FAILED, 0, f"Every step was done, but its checks could not be read: {why}")
        else:
            n = max(1, min(done + 1, total))
            result = stop(FAILED, n, f"Step {n} could not be done: {why}")
    except Exception as exc:  # noqa: BLE001 — a step that raises is a failed step
        log.warning("a recorded task's step raised", exc_info=True)
        if reading_checks:
            result = stop(FAILED, 0, f"Every step was done, but its checks could not be read ({type(exc).__name__}).")
        else:
            n = max(1, min(done + 1, total))
            result = stop(FAILED, n, f"Step {n} could not be done ({type(exc).__name__}).")
    if tab_id is not None:
        # A picture of where it ended, whatever the outcome (its words say
        # so when none could be saved), ONLY when the tab is on an allowed
        # site and not a local file or Iron Jarvis's own page (C17-C10); then
        # the tab it opened is closed.
        try:
            final_url = str((await tab_row()).get("url") or "")
        except Exception:  # noqa: BLE001
            final_url = ""
        final_host = host_of(final_url)
        if (
            final_host
            and final_host in hosts
            and own_app_refusal(final_url) is None
            and P.local_page_kind(final_url) != "file"
        ):
            await take_picture(runtime, result, tab_id, session_id=session_id)
        else:
            said = result.words.strip()
            if said and said[-1] not in ".!?":
                said += "."
            result.words = (said + " No picture could be saved.").strip()
        try:
            await runtime.command(P.METHOD_CLOSE_TAB, {"tab_id": tab_id})
        except Exception:  # noqa: BLE001 — the outcome stands
            log.debug("a recorded task's tab was not closed", exc_info=True)
    return result


async def take_picture(runtime: Any, result: ReplayResult, tab_id_hint: Any = None, *, session_id: str | None = None) -> None:
    """Save a picture of the tab the run ended on through the artifact store
    and put its absolute path on ``result``. A picture that cannot be taken
    leaves the outcome as it is and says so in the words."""
    from .screenshot import artifact_name, decode_capture, filename_for, save_capture

    try:
        capture = await runtime.screenshot_capture(tab_id_hint)
        png, media_type, _tab = decode_capture(capture)
        name = artifact_name(str(capture.get("tab_url") or ""), tab_id=capture.get("tab_id"), label="proof")
        saved = await save_capture(
            getattr(runtime, "artifacts", None), png, name=name,
            filename=filename_for(media_type, "proof"), session_id=session_id,
        )
        result.picture_path = str(saved.path)
        result.picture_name = str(saved.name)
    except Exception:  # noqa: BLE001 — the run's outcome stands
        log.info("a recorded task's picture could not be saved", exc_info=True)
        said = result.words.strip()
        if said and said[-1] not in ".!?":
            said += "."
        result.words = (said + " No picture could be saved.").strip()


def replay_args(skill: str, sha: str) -> dict[str, str]:
    """The EXACT arguments a schedule runs a recording with, which its
    standing OK is minted for: the name and the hash of ``steps.json``."""
    return {"skill": str(skill), "steps": str(sha)}


# --------------------------------------------------------------------------- #
# Consent for running with nobody there (D-07.3): once per site, by name
# --------------------------------------------------------------------------- #

#: ONE lock for every consent check and write (the sites' rows and the
#: schedule's standing OK are written together, never half).
_CONSENT_LOCK = threading.Lock()


def _schedule_skill(platform: Any, schedule: str) -> tuple[Any, dict[str, Any]]:
    task = platform.scheduler.get(schedule) if getattr(platform, "scheduler", None) is not None else None
    if task is None:
        raise ReplayRefused(f"There is no schedule called “{_flat(schedule)}”.")
    payload = task.decoded_payload() if hasattr(task, "decoded_payload") else {}
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("browser") != BROWSER_KNOB or not isinstance(payload.get("replay"), str):
        raise ReplayRefused(f"The schedule “{_flat(schedule)}” does not run a recorded task in the Jarvis browser.")
    return task, payload


def consent_state(platform: Any, schedule: str) -> dict[str, Any]:
    """What running ``schedule`` with nobody there still needs: each site by
    name (allowed or not) and whether its standing OK for THIS recording is
    live. BLOCKING."""
    from ..core.grants import args_hash
    from .jarvis_sites import clean_host
    from .recording import load_recording

    _task, payload = _schedule_skill(platform, schedule)
    rec = load_recording(platform, str(payload.get("replay")))
    sites = platform.jarvis_browser.sites
    norm_hosts = list(dict.fromkeys(clean_host(h) or h for h in rec.hosts if clean_host(h) or h))
    rows = [{"host": h, "allowed": bool(sites.unattended_ok(h))} for h in norm_hosts]
    store = getattr(platform, "grants", None)
    live = False
    if store is not None:
        hit = store.match([("schedule", schedule)], REPLAY_TOOL, replay_args(rec.name, rec.sha), touch=False)
        live = hit is not None and hit.args_hash == args_hash(REPLAY_TOOL, replay_args(rec.name, rec.sha))
    return {
        "schedule": schedule,
        "skill": rec.name,
        "sites": rows,
        "allowed": live and all(r["allowed"] for r in rows),
        "ok_live": live,
    }


def allow_schedule(platform: Any, schedule: str, sites: Iterable[str]) -> dict[str, Any]:
    """The person's yes to running ``schedule``'s recording with nobody
    there. ``sites`` must name EVERY site the recording uses (the card
    names each one); each gets ``unattended`` on, and the schedule gets a
    standing OK for the exact arguments (:func:`replay_args`). The check and
    both writes happen under one lock; a write that fails takes the other
    back. BLOCKING."""
    from .jarvis_sites import clean_host
    from .recording import load_recording

    named = sorted({clean_host(s) or str(s) for s in (sites or ()) if str(s or "").strip()})
    with _CONSENT_LOCK:
        _task, payload = _schedule_skill(platform, schedule)
        rec = load_recording(platform, str(payload.get("replay")))
        if rec.values:
            raise ReplayRefused(VALUES_REFUSAL.format(name=rec.name))
        wanted_set: set[str] = set()
        for raw_host in rec.hosts:
            cleaned = clean_host(raw_host)
            if not cleaned:
                raise ReplayRefused(
                    f"This recording contains an invalid site name ({_flat(str(raw_host), 80)}). Nothing was changed."
                )
            wanted_set.add(cleaned)
        wanted = sorted(wanted_set)
        if named != wanted:
            raise ReplayRefused(
                "The sites named are not the ones this task uses ("
                + ", ".join(wanted) + "). Nothing was changed."
            )
        store = platform.grants
        args = replay_args(rec.name, rec.sha)
        from ..core.grants import args_hash

        grant = store.create(
            "schedule", schedule, REPLAY_TOOL, args_hash(REPLAY_TOOL, args),
            _flat(f"Run the recorded task “{rec.name}” in the Jarvis browser with nobody there", 160),
        )
        sites_store = platform.jarvis_browser.sites
        before = {h: sites_store.get(h) for h in wanted}
        try:
            for host in wanted:
                sites_store.set_unattended(host, True)
        except Exception:
            for host, row in before.items():
                try:
                    if row is None:
                        sites_store.delete(host)
                    else:
                        sites_store.set_access(host, row.get("access") or ACCESS_ACT)
                        sites_store.set_unattended(host, bool(row.get("unattended")))
                except Exception:  # noqa: BLE001
                    log.warning("could not put a site's row back", exc_info=True)
            store.revoke(grant.id)
            raise
        # An OK for an older version of the recording runs nothing (the hash
        # differs); it is taken back so the row lists one.
        for old in store.list("schedule", schedule):
            if old.tool == REPLAY_TOOL and old.id != grant.id:
                store.revoke(old.id)
    return {"schedule": schedule, "skill": rec.name, "sites": wanted, "grant_id": grant.id}


VALUES_REFUSAL = (
    "“{name}” asks for values each time it runs, so it cannot run with nobody there. "
    "Record it again with the text typed for it (“Always type”)."
)


# --------------------------------------------------------------------------- #
# The schedule's knob (checked at add, at patch and at each run)
# --------------------------------------------------------------------------- #


def check_schedule_knob(platform: Any, payload: Mapping[str, Any]) -> None:
    """Refuse a schedule that runs a recording in the Jarvis browser when it
    cannot (raises ``scheduling.knobs.KnobError``): the Jarvis browser off,
    the skill not a recording, values asked each time, or no check of what
    shows it worked. BLOCKING."""
    from ..scheduling.knobs import KnobError
    from .recording import RecordingRefused, load_recording

    if "browser" not in payload and "replay" not in payload:
        return
    if payload.get("local_only") is True:
        raise KnobError(LOCAL_ONLY_REFUSAL)
    runtime = getattr(platform, "jarvis_browser", None)
    access = ""
    if runtime is not None:
        try:
            access = runtime.access()
        except Exception:  # noqa: BLE001
            access = ""
    if access != "interactive":
        raise KnobError(
            "The Jarvis browser is off or reads only, so it cannot run a recorded task. "
            "Turn it on in Settings › Browser first."
        )
    try:
        rec = load_recording(platform, str(payload.get("replay") or ""))
    except RecordingRefused as exc:
        raise KnobError(str(exc)) from None
    if rec.values:
        raise KnobError(VALUES_REFUSAL.format(name=rec.name))
    if not rec.proof:
        raise KnobError(
            f"“{rec.name}” has no check of what shows it worked, so a run could never say Done. "
            "Record it again and add a check under “What shows it worked?”."
        )


# --------------------------------------------------------------------------- #
# The pre-check (changes nothing on the page)
# --------------------------------------------------------------------------- #


async def precheck(platform: Any, skill: str) -> dict[str, Any]:
    """Open the recording's first page in the Jarvis browser, and say whether
    it is signed in and whether the first page's recorded elements are there.
    Reads only: no click, no typing, no key; the tab it opened is closed."""
    from .recording import RecordingRefused, load_recording
    from .risk import browser_risk_decision, own_app_refusal, request_text_of

    runtime = getattr(platform, "jarvis_browser", None)
    if runtime is None:
        return {"ok": False, "words": "The Jarvis browser is not available on this computer."}
    try:
        rec = await asyncio.to_thread(load_recording, platform, skill)
    except RecordingRefused as exc:
        return {"ok": False, "words": str(exc)}
    if runtime.access() == "off":
        return {"ok": False, "words": "The Jarvis browser is off. Turn it on in Settings › Browser first."}
    first = rec.steps[0] if rec.steps else {}
    url = str(first.get("url") or "").strip()
    from urllib.parse import urlparse

    parsed_url = urlparse(url)
    host = host_of(url)
    if (parsed_url.scheme or "").lower() not in ("http", "https") or not host:
        return {
            "ok": False,
            "words": "This recording's first page is not a valid web address, so nothing was opened.",
        }
    if own_app_refusal(url) is not None:
        return {
            "ok": False,
            "site": host,
            "words": "This recording opens Iron Jarvis's own page, which is never opened.",
        }
    sites = runtime.sites
    row = await asyncio.to_thread(sites.get, host) if host else None
    if not row or row.get("access") not in ("read", ACCESS_ACT):
        return {"ok": False, "site": host, "words": f"The Jarvis browser has no yes for {host} yet. Allow it first."}
    decision = browser_risk_decision(
        "browser_navigate",
        url=url,
        page_url="",
        request_text=request_text_of(runtime),
        policy=getattr(runtime, "policy", None),
    )
    if decision.requires_approval:
        return {
            "ok": False,
            "site": host,
            "words": (
                f"Needs you: opening this page needs your OK: "
                f"{_flat(decision.reason, 160)}. Nothing was opened."
            ),
        }
    wanted: list[dict[str, str]] = []
    for step in rec.steps[1:]:
        if step.get("kind") in ("navigate", "arrive"):
            break
        target = step.get("target") if isinstance(step.get("target"), Mapping) else {}
        if target.get("role") and target.get("name"):
            wanted.append({"role": str(target["role"]), "name": str(target["name"])})
    tab_id = None
    try:
        opened = await runtime.command(P.METHOD_CREATE_TAB, dict(P.create_tab_params(url)))
        tab_id = opened.get("tab_id")
        snap = await runtime.read_page_snapshot(tab_id)
        seen = str(snap.url or "")
        if own_app_refusal(seen) is not None:
            return {
                "ok": False,
                "site": host,
                "signed_in": False,
                "words": "The page went to Iron Jarvis's own page, which is never opened.",
            }
        if host_of(seen) != host or sign_in_page(seen, snap.elements):
            return {"ok": False, "site": host, "signed_in": False, "words": f"Needs you: sign in to {host}"}
        missing = [w for w in wanted if not _find(snap.elements, w["role"], w["name"])]
        if missing:
            m = missing[0]
            return {
                "ok": False, "site": host, "signed_in": True,
                "words": f"The first page is open, but the {_flat(m['role'], 30)} “{_flat(m['name'])}” is not on it.",
            }
        return {"ok": True, "site": host, "signed_in": True,
                "words": f"Ready: signed in to {host}, and the first page has what the task needs."}
    except BrowserError as exc:
        return {"ok": False, "site": host, "words": _flat(getattr(exc, "message", exc), 200)}
    finally:
        if tab_id is not None:
            try:
                await runtime.command(P.METHOD_CLOSE_TAB, {"tab_id": tab_id})
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# A schedule's run, with nobody there
# --------------------------------------------------------------------------- #

#: A whole replay may take this long at most (each step has its own bound).
REPLAY_DEADLINE_S = 15 * 60
#: The bell's event for a finished run (a quiet row with the picture's link).
EVENT_FINISHED = "browser.replay_finished"

DENIED = (
    "Running recorded tasks is set to Deny in Settings › Permissions, so “{name}” did not run. "
    "Nothing was opened."
)
LOCAL_ONLY_REFUSAL = (
    "A Local only schedule cannot run a recorded task: the Jarvis browser is not used with "
    "Local only yet. Nothing was opened."
)
STOPPED = "The recorded task was stopped before it finished."
#: Emergency stop's words for a run it stopped between steps (:func:`stop_all`).
STOPPED_BY_SWITCH = (
    "Emergency stop was turned on, so the recorded task stopped before {before}. "
    "{done} of {total} steps were done; nothing more was done to the page."
)


class _Live:
    """One schedule's run in flight: its stop flag, and the settings
    Emergency stop is read from live."""

    __slots__ = ("flag", "config")

    def __init__(self, config: Any) -> None:
        self.flag = threading.Event()
        self.config = config

    def stopped(self) -> bool:
        if self.flag.is_set():
            return True
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(self.config))


_LIVE_LOCK = threading.Lock()
#: The runs in flight, by their ledger session (``replay:<run id>``).
_LIVE: dict[str, _Live] = {}


def stop_check(session_id: str) -> Callable[[], bool] | None:
    """What a run in flight reads before each step (:func:`run_steps`'s
    ``stopped``), or None for a session that is no schedule's run."""
    with _LIVE_LOCK:
        live = _LIVE.get(str(session_id or ""))
    return live.stopped if live is not None else None


def stop_all(platform: Any = None) -> list[str]:
    """Emergency stop's part (``Orchestrator.stop_unattended``): every
    recorded task in flight stops before its next step, its run row still
    written. Returns their ledger sessions. Thread-safe; never raises."""
    with _LIVE_LOCK:
        items = list(_LIVE.items())
    for _sid, live in items:
        live.flag.set()
    return [sid for sid, _live in items]
#: A step tool set to Deny refuses the whole replay (``acts_through``): which
#: one, in words.
STEP_DENIED = (
    "{what} in the browser is set to Deny in Settings › Permissions, so “{name}” did not run. "
    "Nothing was opened."
)
_STEP_DENIED_WHAT: dict[str, str] = {
    "browser_navigate": "Opening a page",
    "browser_click": "Clicking",
    "browser_type": "Typing",
    "browser_press_key": "Pressing a key",
}


def _step_denied_words(platform: Any, name: str) -> str:
    from ..tools.permissions import PermissionMode

    for tool in ACTS_THROUGH:
        try:
            if platform.permissions.mode_for(tool) is PermissionMode.DENY:
                return STEP_DENIED.format(what=_STEP_DENIED_WHAT[tool], name=name)
        except Exception:  # noqa: BLE001
            continue
    return STEP_DENIED.format(what="A step of it", name=name)

CONSENT_NEEDED = (
    "Needs you: let “{name}” run in the Jarvis browser with nobody there. Press Allow on "
    "its row; it names each site first."
)


def _from_tool(result: Any) -> tuple[str, str, dict[str, Any]]:
    """``(status, words, data)`` from the registry's answer: its data's
    outcome, or what the registry refused."""
    data = dict(result.data) if isinstance(getattr(result, "data", None), Mapping) else {}
    status = str(data.get("status") or "")
    words = str(result.output or result.error or "").strip()
    if status in OUTCOMES:
        return status, str(data.get("words") or words), data
    if status == "refused":
        return FAILED, words, data
    return "", words, data


async def fire(platform: Any, schedule: str, payload: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Run ``schedule``'s recorded task with nobody there, through the real
    registry. Returns ``(status, words, run row)``; every run writes its row.
    Never raises."""
    from pathlib import Path

    from ..scheduling.knobs import KnobError
    from ..tools.base import ToolContext
    from .recording import RecordingRefused, load_recording

    from ..providers.egress import local_only_scope
    from ..tools.permissions import PermissionMode

    run_id = new_id("replay")
    cancelled = False
    skill = str(payload.get("replay") or "") if isinstance(payload, Mapping) else ""
    sha = ""
    result = ReplayResult(FAILED, "The recorded task did not run.")
    try:
        if not isinstance(payload, Mapping) or payload.get("browser") != BROWSER_KNOB:
            result = ReplayResult(FAILED, NEVER_YOURS)
        else:
            try:
                await asyncio.to_thread(check_schedule_knob, platform, payload)
                rec = await asyncio.to_thread(load_recording, platform, skill)
            except (KnobError, RecordingRefused) as exc:
                result = ReplayResult(FAILED, str(getattr(exc, "detail", "") or exc))
            else:
                sha = rec.sha
                # A Deny on the tool itself is never lifted: the run's own
                # override only LOWERS another setting to ask (below).
                base_denied = platform.permissions.mode_for(REPLAY_TOOL) is PermissionMode.DENY
                ctx = ToolContext(
                    workspace=Path(platform.config.home),
                    session_id=SESSION_PREFIX + run_id,
                    agent_run_id=run_id,
                    config=platform.config,
                    event_bus=platform.event_bus,
                    engine=platform.engine,
                    cannot_ask=True,
                )
                # Emergency stop reaches the run while it goes (stop_all, and
                # the switch read before every step).
                live = _Live(getattr(platform, "config", None))
                with _LIVE_LOCK:
                    _LIVE[ctx.session_id] = live
                # Local only work never reaches the Jarvis browser (07-a's
                # own refusal reads this scope too).
                try:
                    with local_only_scope(payload.get("local_only") is True):
                        answer = await platform.registry.invoke(
                            REPLAY_TOOL,
                            replay_args(rec.name, rec.sha),
                            ctx,
                            platform.permissions,
                            # The run's own ask: no setting lifts it, only the
                            # schedule's standing OK for these exact
                            # arguments; a Deny stays a Deny.
                            {REPLAY_TOOL: PermissionMode.DENY.value if base_denied else PermissionMode.ASK.value},
                            grants=getattr(platform, "grants", None),
                            scopes=[("schedule", schedule)],
                            deadline_s=REPLAY_DEADLINE_S,
                        )
                finally:
                    with _LIVE_LOCK:
                        _LIVE.pop(ctx.session_id, None)
                status, words, data = _from_tool(answer)
                if not status and base_denied:
                    status, words = FAILED, DENIED.format(name=rec.name)
                if not status:
                    if "set to Deny" in words:
                        status, words = FAILED, _step_denied_words(platform, rec.name)
                    elif str(getattr(answer, "error", "") or "").startswith("permission denied"):
                        status, words = NEEDS_YOU, CONSENT_NEEDED.format(name=schedule)
                    else:
                        status = FAILED
                result = ReplayResult(
                    status, words or "The recorded task did not run.",
                    step=int(data.get("step") or 0), steps_done=int(data.get("steps_done") or 0),
                    total=int(data.get("total") or 0),
                    checks=list(data.get("checks") or []) if isinstance(data.get("checks"), list) else [],
                    picture_path=str(data.get("picture_path") or ""),
                    picture_name=str(data.get("picture_name") or ""),
                    site=str(data.get("site") or ""),
                )
    except asyncio.CancelledError:
        # Stopped (the daemon closing, or its deadline): the run still
        # writes its result, then the stop goes on.
        cancelled = True
        result = ReplayResult(FAILED, STOPPED)
    except Exception as exc:  # noqa: BLE001 — every run writes a result
        log.warning("a recorded task's run raised", exc_info=True)
        result = ReplayResult(FAILED, f"The recorded task could not run ({type(exc).__name__}).")
    try:
        row = await asyncio.to_thread(write_run, platform.engine, run_id, schedule, skill, sha, result)
    except Exception:  # noqa: BLE001
        log.warning("a recorded task's run could not be written", exc_info=True)
        row = {"id": run_id, "status": result.status, "words": result.words,
               "picture_path": result.picture_path, "picture_url": picture_url(result.picture_name)}
    try:
        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            maybe = bus.publish(EVENT_FINISHED, {
                "schedule": schedule,
                "status": result.status,
                "words": result.words[:300],
                "picture_url": row.get("picture_url") or "",
                "run_id": run_id,
            })
            if asyncio.iscoroutine(maybe):
                await maybe
    except Exception:  # noqa: BLE001
        log.debug("the replay's bell event was not published", exc_info=True)
    if cancelled:
        raise asyncio.CancelledError
    return result.status, result.words, row
