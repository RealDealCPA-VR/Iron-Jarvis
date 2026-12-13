"""A coding press made on a paired phone, named (next leaps 11-b).

Push, Open a pull request, Commit, Merge, Discard and a night's Merge all are
the user's own presses wherever they are made; the phone's door lets them
through (``phone/census``). When one is pressed on a paired phone:

* the session's own record says so (``harness/branches`` keeps ``pushed_on``,
  ``pr_on`` and ``merged_on`` beside ``pushed_at``, ``pr_url`` and
  ``merged_at``; :func:`pressed_lines` is what the Branch view and the
  night's row show: "Pushed, pressed on Pocket.");
* one row goes into the activity record (the event ``phone.pressed``: the
  phone, the press, the session and its branch; never a key, a code or an
  address), so "what did my phone do?" is answered from the record.

A press made on this PC is unchanged: no field, no row. Merge keeps its
confirm press on the phone as on the PC (the page's own two presses).
"""

from __future__ import annotations

import logging
from typing import Any

from .context import from_phone, phone_name

log = logging.getLogger(__name__)

#: The presses a phone may make on a coding session's branch, and the words
#: of the activity row (``phone.pressed``'s ``action``).
ACTIONS: dict[str, str] = {
    "commit": "Commit",
    "push": "Push",
    "pull_request": "Open a pull request",
    "merge": "Merge",
    "discard": "Discard",
    "merge_all": "Merge all",
    "merge_all_undo": "Undo of Merge all",
}

#: The press -> the field of the session's git facts that keeps the phone's
#: name (``harness/branches.GIT_KEYS``), and the line the screens show.
NOTED: dict[str, tuple[str, str]] = {
    "push": ("pushed_on", "Pushed, pressed on {name}."),
    "pull_request": ("pr_on", "Pull request opened, pressed on {name}."),
    "merge": ("merged_on", "Merged, pressed on {name}."),
}

#: The longest phone name a record keeps (``devices.NAME_MAX``).
_NAME_MAX = 40

#: 11-b review (D-11.2, "a lost phone must not be able to approve a push"):
#: the presses that send work out of this PC (a push, a pull request, a push
#: with replies on its pull request) or change the folder the user picked (a
#: merge, a night's Merge all and its Undo) are made on a paired phone only
#: while its sign-in is under a day old, like the cards that always ask.
#: Commit and Discard stay on this PC (Discard moves the copy to the trash).
#: Each press's own route asks :func:`waits` FIRST, before it reads or holds
#: anything; ``FRESH_ROUTES`` is every such route the phone's door lets
#: through (``tests/test_leap11b_phone_git_presses.py`` checks it against
#: the door's census, so a new push or merge route cannot skip it).
FRESH_PRESSES: frozenset[str] = frozenset(
    {"push", "pull_request", "merge", "merge_all", "merge_all_undo", "push_and_reply"})

#: (method, route) of every press in :data:`FRESH_PRESSES` -> its press.
FRESH_ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/build/sessions/{thread_id}/git/push"): "push",
    ("POST", "/build/sessions/{thread_id}/git/pr"): "pull_request",
    ("POST", "/build/sessions/{thread_id}/git/merge"): "merge",
    ("POST", "/build/app/sessions/{sid}/git/push"): "push",
    ("POST", "/build/app/sessions/{sid}/git/pr"): "pull_request",
    ("POST", "/build/app/sessions/{sid}/git/merge"): "merge",
    ("POST", "/build/night/summaries/{night}/land"): "merge_all",
    ("POST", "/build/night/land/{record_id}/undo"): "merge_all_undo",
    # 25-c: the Branch view's Merge, through the preview of any coding branch.
    ("POST", "/build/merge"): "merge",
    ("POST", "/build/sessions/{thread_id}/pr-comments/send"): "push_and_reply",
}


def stale_words(name: str) -> str:
    """The words a press in :data:`FRESH_PRESSES` is refused in on a paired
    phone whose sign-in is over a day old (the same rule and the same way
    back as ``allowed.card_stale_words``)."""
    who = " ".join(str(name or "").split())[:_NAME_MAX] or "This phone"
    return (
        f"This waits for your PC: {who} signed in more than a day ago, and a push, a pull request or a merge "
        "is pressed on a phone only within a day of signing in, so nothing was pushed or merged. To press it "
        "on this phone again, press Add your phone on your PC and type the new code on this phone."
    )


def waits(action: str) -> str:
    """The words ``action`` is refused in when it is pressed on a paired phone
    whose sign-in is over a day old, else "". Not from a phone, or a press
    not in :data:`FRESH_PRESSES`: "". Never raises; fails closed (a phone
    whose sign-in was not read counts as over a day old)."""
    from .context import signed_in_fresh

    try:
        if not from_phone() or str(action or "") not in FRESH_PRESSES:
            return ""
        if signed_in_fresh():
            return ""
        return stale_words(phone_name())
    except Exception:  # noqa: BLE001 — cannot tell: the press waits for the PC
        return stale_words("")


def refusal(action: str) -> Any:
    """A 403 answer (``{"detail": words}``, as a card's) when :func:`waits`
    refuses ``action``, else None: the first line of each press's route."""
    words = waits(action)
    if not words:
        return None
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=403, content={"detail": words})


def pressed_on() -> str:
    """The name of the paired phone this press was made on, "" when it was
    made on this PC. Never raises."""
    try:
        if not from_phone():
            return ""
        return " ".join(str(phone_name() or "").split())[:_NAME_MAX] or "your phone"
    except Exception:  # noqa: BLE001
        return ""


def facts_for(action: str) -> dict[str, str]:
    """The git facts to write with ``action``: pressed on a paired phone,
    its name (``{"pushed_on": "Pocket"}``); pressed on this PC, the field
    emptied (``{"pushed_on": ""}``: the record then says nothing, because
    the newest press of that kind was made here). ``{}`` for a press whose
    place is not kept."""
    noted = NOTED.get(str(action or ""))
    if noted is None:
        return {}
    return {noted[0]: pressed_on()}


def pressed_lines(facts: "dict[str, Any] | None") -> list[str]:
    """What a session's record says about presses made on a paired phone, one
    line each, in the order Push, Open a pull request, Merge. No git call."""
    out: list[str] = []
    if not isinstance(facts, dict):
        return out
    for _action, (key, words) in NOTED.items():
        name = " ".join(str(facts.get(key) or "").split())[:_NAME_MAX]
        if name:
            out.append(words.format(name=name))
    return out


async def note(platform: Any, action: str, *, thread_id: str = "", branch: str = "",
               where: str = "chat_code", url: str = "") -> bool:
    """Publish the activity row of a press made on a paired phone
    (``phone.pressed``); nothing for a press made on this PC. Returns True
    when a row was published. Never raises (the press stands either way)."""
    from .context import FROM_PHONE

    name = pressed_on()
    if not name or str(action or "") not in ACTIONS:
        return False
    payload: dict[str, Any] = {
        "phone_id": str(FROM_PHONE.get() or "")[:80],
        "name": name,
        "action": str(action),
        "press": ACTIONS[str(action)],
        "where": str(where or "")[:40],
    }
    for key, value in (("thread_id", thread_id), ("branch", branch), ("url", url)):
        text = str(value or "").strip()[:300]
        if text:
            payload[key] = text
    try:
        await platform.event_bus.publish("phone.pressed", payload)
        return True
    except Exception:  # noqa: BLE001 — the press stands either way
        log.debug("could not record a press made on a paired phone", exc_info=True)
        return False


__all__ = ["ACTIONS", "FRESH_PRESSES", "FRESH_ROUTES", "NOTED", "facts_for", "note", "pressed_lines", "pressed_on",
           "refusal", "stale_words", "waits"]
