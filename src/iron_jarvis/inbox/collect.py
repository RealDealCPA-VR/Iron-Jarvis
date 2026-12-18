"""The Improvements inbox: ONE read over every suggestion that is waiting for
the user's answer (v1.495.0, vision plan leap 5, Phase 1).

Iron Jarvis already makes many kinds of suggestion, and each lives on its own
screen: a coach's change to an agent's instructions, a working habit for a
team member, a lesson or an instructions change from a coding session, a
skill draft, a request for a tool, a memory tidy-up, a preference it noticed,
something it wants to do by itself, and an offer to let a goal use a tool
without asking. Most go unseen. This module reads them all into one list.

THE RULES, each pinned in ``tests/test_improvements_inbox_v1495.py``:

* NOTHING NEW IS SUGGESTED AND NOTHING IS DECIDED HERE. The inbox only READS
  the stores that exist, and every item carries the address of ITS OWN
  accept and decline routes. The page presses those routes; this module has
  no decision code, so a rule a route enforces (a stale edit, a name already
  taken) is enforced here too.
* WHAT AN ACCEPT WILL DO IS READ FROM THE RECORD, never from a model's own
  sentence about its suggestion: a memory tidy-up says which notes are
  deleted or replaced (the memory review route's own view), and an accept
  the route would refuse right now (Emergency stop, a base that is not
  connected, a tool Iron Jarvis cannot add) is ``blocked`` with the reason
  BEFORE the press.
* A STORE THAT CANNOT BE READ IS NAMED (``unreadable``), never shown as
  "nothing waiting". Every kind is read with this module's own query, which
  RAISES when it fails (several stores' own ``list`` swallow a failure and
  answer an empty list). One kind failing never hides the others, and one
  row that cannot be shown never hides its kind.
* BOUNDED, AND IT SAYS SO: at most :data:`PER_KIND` rows are read for a kind
  (the group's ``count`` is a real count of all that wait), long texts are
  cut at :data:`DETAIL_CHARS` with ``cut`` set, and offers are looked for on
  at most :data:`GOALS_MAX` goals (past that the kind is named as
  incomplete).
* TWO PRESSES (``confirm``) for an accept that acts at once beyond saving
  what the item shows: it starts a task, creates a tool, deletes or
  rewrites notes, or makes a schedule that starts work by itself (19-b). A decline that is final and takes two presses on its own
  screen (rejecting something Iron Jarvis wants to do) takes two here.
* An offer to run a tool WITHOUT ASKING is listed but never decided here: it
  widens what runs unasked, so it is answered on its own screen.
* No model is called, no file on disk is opened (but Iron Jarvis's own
  state file for search by meaning, 16-a), nothing is written.
  BLOCKING (SQLite): the route is a sync ``def``.

NOT listed, on purpose: approvals of an action in flight (their own cards),
code changes waiting for review (work results, on the board and the bell),
and old skills the curator tidies by itself.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

from ..core.self_dev import self_dev_available

log = logging.getLogger(__name__)

#: Items listed for one kind (the group's count is still the real total).
PER_KIND = 30
#: A before / after / body text, at most.
DETAIL_CHARS = 6000
TITLE_CHARS = 200
WHY_CHARS = 600
LINE_CHARS = 240
EVIDENCE_LINES = 4
#: Goals with approval asks that are looked at for "without asking" offers.
GOALS_MAX = 60

KIND_COACH = "coach"
KIND_HABIT = "habit"
KIND_LESSON = "lesson"
KIND_SESSION_EDIT = "session_edit"
KIND_SKILL = "skill"
KIND_TOOL = "tool"
KIND_MEMORY = "memory"
KIND_PREFERENCE = "preference"
#: v1.499.0 (vision plan leap 3 Phase 3): a name noticed in the owner's folder
#: names that may be a client (``workmap/clients``).
KIND_CLIENT = "client"
#: Next leaps 16-a: search by meaning, offered once with what it costs here
#: (``memory/meaning``: its own file, read; the look that finds and measures
#: the model runs elsewhere, on its own pacing).
KIND_MEANING = "meaning_search"
#: Next leaps 14-b (D-14.1): recaps of agent runs, offered once
#: (``workmap/recap.offer_view``; the setting ``work_recaps_runs``).
KIND_RUN_RECAPS = "run_recaps"
KIND_WANTS = "wants"
#: Next leaps 03-a: a suggestion Iron Jarvis made from its OWN record of the
#: owner's work (``motivation/notices``: ``ProposalRecord`` source
#: ``notice``): an open item that has waited, work that did not finish, new
#: files a watcher saw. Answered through the proposal routes, with a third
#: answer, Stop suggesting this kind (``stop``: the reject route with
#: ``stop_kind``).
KIND_NOTICED = "noticed"
#: Next leaps 03-c (D-03.4, G10): the mail's and the calendar's switch,
#: each OFFERED ONCE while it was never answered and its connection exists
#: (``motivation/notices.offer_views``); each answer presses its own route
#: (``/notices/{mail|calendar}/{on|decline}``).
KIND_NOTICE_OFFER = "notice_offer"
KIND_UNASKED = "unasked"
#: Next leaps 20-a: something the owner asked for, twice or more in 30 days,
#: that Iron Jarvis had no feature for (``capability_search/misses``).
KIND_MISSING = "missing"
#: Intent-first release 6: a request that went wrong though Iron Jarvis has
#: what it needed (``capability_search/learned``), one item per kind of miss.
KIND_WENT_WRONG = "went_wrong"
#: Intent-first release 6: a way the user asked for something that a reply's
#: tools really did, kept on this PC and shown to the understanding step.
#: Listed, never waiting: :data:`QUIET_KINDS`.
KIND_ASKED = "asked"
#: Next leaps 20-c: a thing the owner asked for, kept as a note for the next
#: version (``capability_search/misses.noted``), with "Copy for the makers"
#: and, with a source folder named, "Build it tonight". Listed at the foot,
#: never waiting: :data:`QUIET_KINDS`.
KIND_NOTED = "missing_note"
#: Kinds that are listed but wait for nothing: never in ``total``.
QUIET_KINDS = frozenset({KIND_ASKED, KIND_NOTED})
#: Next leaps 19-b: an offer to run a repeated task by itself on its rhythm
#: (``scheduling/offers``), beside its skill draft.
KIND_SCHEDULE_OFFER = "schedule_offer"
#: The skill tryouts plan, release C: an offer to use the owner's own model
#: for a skill it did 3 of 3 (``skills/own_model``).
KIND_OWN_MODEL = "own_model"
#: Problem reports 2c: a problem Iron Jarvis could send to its team.
KIND_REPORT = "report"
#: Next leaps 21-a: a fix to Iron Jarvis's OWN code, with its evidence
#: (``improve/self_fix``); Fix it tonight is refused in 21-a, always in one
#: sentence before the press.
KIND_SELF_FIX = "self_fix"

#: The groups, in the order the page shows them: ``(kind, heading)``.
KINDS: tuple[tuple[str, str], ...] = (
    (KIND_PREFERENCE, "Preferences Iron Jarvis noticed"),
    (KIND_CLIENT, "Clients Iron Jarvis noticed"),
    (KIND_MEANING, "Search by meaning"),
    (KIND_RUN_RECAPS, "Recaps of agent runs"),
    (KIND_SKILL, "Skill drafts"),
    (KIND_SCHEDULE_OFFER, "Tasks Iron Jarvis could run on a schedule"),
    (KIND_OWN_MODEL, "Skills your own model can do"),
    (KIND_COACH, "Agent instructions"),
    (KIND_HABIT, "Working habits for a team member"),
    (KIND_LESSON, "Lessons from coding sessions"),
    (KIND_SESSION_EDIT, "Coding session instructions"),
    (KIND_MEMORY, "Memory tidy-up"),
    (KIND_TOOL, "Requests for a tool"),
    (KIND_MISSING, "Things you asked for that Iron Jarvis can't do yet"),
    (KIND_WENT_WRONG, "Requests that went wrong"),
    (KIND_REPORT, "Problems you can send to the Iron Jarvis team"),
    (KIND_SELF_FIX, "Fixes to Iron Jarvis itself"),
    (KIND_NOTICE_OFFER, "Suggestions from your mail and calendar"),
    (KIND_NOTICED, "Things Iron Jarvis noticed in your work"),
    (KIND_WANTS, "Things Iron Jarvis wants to do"),
    (KIND_UNASKED, "Offers to stop asking"),
    (KIND_ASKED, "How you ask for things"),
    (KIND_NOTED, "Asked for, not in Iron Jarvis yet"),
)
LABELS = dict(KINDS)

OPEN_LABEL = "Open where it lives"

STOPPED_BLOCK = (
    "Emergency stop is on, so nothing can be started. Turn it off in Settings, then approve this."
)
SELF_DEV_BLOCK = (
    "This one changes Iron Jarvis's own code, and Self-development is turned off in Settings."
)
#: Problem reports, Phase 1: how a maintainer task is told apart in the
#: stored action (``motivation/engine._create_proposal`` writes it with
#: ``json.dumps``'s default separators).
MAINTAINER_ACTION = '%"agent_type": "maintainer"%'


def self_dev_hidden_words(n: int) -> str:
    """The one line for the "fix Iron Jarvis's own code" suggestions left out
    because they cannot run here (problem reports, Phase 1)."""
    return (
        f"{_plural(n, 'older suggestion')} to change Iron Jarvis's own code "
        f"{'is' if n == 1 else 'are'} hidden because Self-development is off."
    )


#: Next leaps 21-a: how a tool-failure task the scan wrote BEFORE 21-a is
#: told apart (``improvement/engine._mint_failure_proposal`` wrote it with
#: source "event", a maintainer action and this title; ``%`` is the tool).
TOOL_FAILURE_TITLE = "Find out why % keeps failing"


def tool_failure_hidden_words(n: int) -> str:
    """21-a: the one line for the old tool-failure tasks that still wait. They
    are left out of the list (never declined): a tool that keeps failing now
    comes as a fix to Iron Jarvis itself, with its evidence."""
    return (
        f"{_plural(n, 'older suggestion')} to find out why a tool keeps failing "
        f"{'is' if n == 1 else 'are'} hidden: these now come as fixes to Iron Jarvis itself, "
        "with Self-development on."
    )
HABIT_OFF_NOTE = (
    "Accepting saves this habit. Team notes are turned off, so no model is shown it until "
    "you turn them on."
)
MEMORY_PARTIAL = "An earlier try already changed some of these notes."


# --------------------------------------------------------------------------- #
# small pure helpers
# --------------------------------------------------------------------------- #
def _one_line(text: Any, cap: int) -> str:
    words = " ".join(str(text or "").split())
    return words if len(words) <= cap else words[: cap - 1].rstrip() + "…"


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return value.isoformat()
    except Exception:  # noqa: BLE001
        return ""


def _loads(text: Any, default: Any) -> Any:
    try:
        got = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return default
    return got if isinstance(got, type(default)) else default


def _cut(text: Any) -> tuple[str, bool]:
    raw = str(text or "")
    if len(raw) <= DETAIL_CHARS:
        return raw, False
    return raw[:DETAIL_CHARS], True


def detail_diff(before: Any, after: Any, label: str = "") -> dict[str, Any]:
    b, cut_b = _cut(before)
    a, cut_a = _cut(after)
    return {"mode": "diff", "before": b, "after": a, "label": label, "cut": cut_b or cut_a}


def detail_text(text: Any, label: str = "", *, cut: bool = False) -> dict[str, Any] | None:
    body, was_cut = _cut(text)
    if not body.strip():
        return None
    return {"mode": "text", "before": "", "after": body, "label": label, "cut": bool(cut or was_cut)}


def action(label: str, path: str, *, body: dict[str, Any] | None = None, note: str = "",
           confirm: bool = False, blocked: str = "") -> dict[str, Any]:
    """One decision as the page presses it: this kind's OWN route."""
    return {
        "label": label, "method": "POST", "path": path, "body": body if body is not None else {},
        "note": note, "confirm": bool(confirm), "blocked": blocked,
    }


def item(kind: str, ref: str, *, title: str, about: str = "", why: str = "",
         evidence: list[str] | None = None, created_at: Any = None,
         detail: dict[str, Any] | None = None, accept: dict[str, Any] | None = None,
         decline: dict[str, Any] | None = None, home: str = "",
         extra: dict[str, Any] | None = None, stop: dict[str, Any] | None = None,
         home_label: str = "") -> dict[str, Any]:
    lines = [_one_line(e, LINE_CHARS) for e in (evidence or []) if str(e or "").strip()]
    out = {
        "id": f"{kind}:{ref}",
        "kind": kind,
        "ref": str(ref),
        "title": _one_line(title, TITLE_CHARS),
        "about": _one_line(about, 120),
        "why": _one_line(why, WHY_CHARS),
        "evidence": lines[:EVIDENCE_LINES],
        "created_at": _iso(created_at),
        "detail": detail,
        "accept": accept,
        "decline": decline,
        "home": {"href": home, "label": home_label or OPEN_LABEL} if home else None,
        "extra": extra or {},
    }
    if stop is not None:
        # 03-a: the third answer (only a suggestion noticed in the work has it).
        out["stop"] = stop
    return out


def _seg(value: Any) -> str:
    return quote(str(value or ""), safe="")


def _agent_home(agent: str) -> str:
    return f"/agents?view=team&agent={_seg(agent)}" if agent else "/agents?view=team"


def _note_name(ref: Any) -> str:
    """A note's own name: its file name without the folders or ``.md``."""
    tail = str(ref or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or str(ref or "")
    return tail[:-3] if tail.lower().endswith(".md") else tail


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# --------------------------------------------------------------------------- #
# one builder per kind (pure: a row's view in, an item out)
# --------------------------------------------------------------------------- #
def coach_item(view: dict[str, Any], *, team_notes_on: bool = True) -> dict[str, Any]:
    """A coach row: a change to an agent's instructions, or a working habit."""
    from ..coach.taxonomy import CATEGORIES

    pid = str(view.get("id") or "")
    agent = str(view.get("agent") or "")
    name = str(view.get("target") or agent.split(":", 1)[-1])
    paths = {
        "accept": f"/coach/proposals/{_seg(pid)}/accept",
        "decline": f"/coach/proposals/{_seg(pid)}/decline",
    }
    if str(view.get("kind") or "") == "team_note":
        found = [
            f"{f.get('path')}:{f.get('line')}: {f.get('what')}" if f.get("line") else f"{f.get('path')}: {f.get('what')}"
            for f in view.get("evidence") or [] if isinstance(f, dict) and f.get("what")
        ]
        note = (
            f"Accepting adds this to the working habits {name} is given with each piece of team work."
            if team_notes_on else HABIT_OFF_NOTE
        )
        return item(
            KIND_HABIT, pid, title=str(view.get("after") or ""), about=name,
            why=str(view.get("rationale") or ""), evidence=found, created_at=view.get("created_at"),
            accept=action("Accept", paths["accept"], note=note),
            decline=action("Decline", paths["decline"]), home=_agent_home(agent),
        )
    seen = [CATEGORIES.get(str(c), "") for c in view.get("categories") or [] if c]
    return item(
        KIND_COACH, pid, title=f"Change the instructions of {name}", about=name,
        why=str(view.get("rationale") or ""),
        evidence=[f"What the coach saw: {s}" for s in seen if s],
        created_at=view.get("created_at"),
        detail=detail_diff(view.get("before"), view.get("after"), "The agent's instructions"),
        accept=action("Accept", paths["accept"],
                      note=f"Accepting replaces the instructions of {name} with this version. The version before is kept."),
        decline=action("Decline", paths["decline"]), home=_agent_home(agent),
    )


def library_item(view: dict[str, Any], folder_name: str) -> dict[str, Any]:
    """A coding session's lesson, or a change to its instructions files."""
    rid = str(view.get("id") or "")
    thread = str(view.get("thread_id") or "")
    home = f"/chat?view=code&session={_seg(thread)}" if thread else ""
    evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    quotes = [f"“{q}”" for q in evidence.get("quotes") or [] if isinstance(q, str)]
    files = [str(p) for p in evidence.get("paths") or [] if isinstance(p, str)]
    lines = quotes[:2] + ([f"Files: {', '.join(files[:4])}"] if files else [])
    accept_path = f"/build/library/{_seg(rid)}/accept"
    decline = action("Decline", f"/build/library/{_seg(rid)}/decline")
    where = folder_name or "that folder"
    if str(view.get("kind") or "") == "layer_edit":
        file = str(view.get("file") or "")
        return item(
            KIND_SESSION_EDIT, rid, title=f"Change {file} for coding sessions in {where}", about=where,
            why=str(view.get("text") or ""), evidence=lines, created_at=view.get("created_at"),
            detail=detail_diff(view.get("before"), view.get("after"), file),
            accept=action("Accept", accept_path,
                          note=f"Accepting writes this change to {file} in {where}. It is refused if that file changed since."),
            decline=decline, home=home,
        )
    text = str(view.get("text") or "")
    return item(
        KIND_LESSON, rid, title=text, about=where, evidence=lines, created_at=view.get("created_at"),
        detail=detail_text(text, "The lesson") if len(" ".join(text.split())) > TITLE_CHARS else None,
        accept=action("Accept", accept_path,
                      note=f"Accepting keeps this lesson for later coding sessions in {where}."),
        decline=decline, home=home,
    )


#: The intelligence plan, release 10: approving an improvement keeps the
#: version before (``SkillLearningEngine._keep_before``: refused, nothing
#: changed, when it cannot be kept), and Your day's Undo puts it back.
REFINE_NOTE = ("Approving updates that skill with this version. The version before is kept: "
               "Activity › Your day can put it back.")


#: 19-c (D-19.2): a draft made for ONE client, on its card (the client's
#: name from the client map; the owner's own screen).
CLIENT_SKILL_LINE = "Used only in the folders of {name}."
CLIENT_SKILL_SOMEONE = "Used only in the folders of one client."
CLIENT_SKILL_NOTE = "Approving saves this as a skill agents and chat use only in the folders of {name}."
CLIENT_SKILL_NOTE_SOMEONE = "Approving saves this as a skill agents and chat use only in that client's folders."
SKILL_NOTE = "Approving saves this as a skill agents and chat can use."


def _without_client_line(body_md: Any) -> str:
    """A draft's SKILL.md as the card shows it: its ``client:`` frontmatter
    line left out (the card says whose it is in words; Approve keeps the
    client from the draft's evidence, never from the text)."""
    text = str(body_md or "")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    for k in range(1, len(lines)):
        if lines[k].strip() == "---":
            head = [ln for ln in lines[1:k] if not ln.lstrip().lower().startswith("client:")]
            return "\n".join([lines[0], *head, *lines[k:]])
    return text


def client_skill_words(evidence: Any, names: "dict[str, str] | None" = None) -> tuple[str, str]:
    """19-c: ``(line, approve note)`` for a draft made for ONE client (its
    evidence's ``client``), the client by name when ``names`` has it, else
    "one client"; ``("", "")`` for everyone's. Pure."""
    from ..workmap.clients import CLIENT_ID_RE

    cid = str(evidence.get("client") or "") if isinstance(evidence, dict) else ""
    if not cid or not CLIENT_ID_RE.match(cid):
        return "", ""
    who = " ".join(str((names or {}).get(cid) or "").split())
    if who:
        return CLIENT_SKILL_LINE.format(name=who), CLIENT_SKILL_NOTE.format(name=who)
    return CLIENT_SKILL_SOMEONE, CLIENT_SKILL_NOTE_SOMEONE


def skill_item(view: dict[str, Any]) -> dict[str, Any]:
    """A skill draft's card. ``view["client_names"]``: confirmed clients'
    names by id (the client map), for a draft made for ONE client (19-c)."""
    names = view.get("client_names") if isinstance(view.get("client_names"), dict) else None
    pid = str(view.get("id") or "")
    name = str(view.get("skill_name") or "a skill")
    refine = str(view.get("kind") or "") == "refine"
    sources = view.get("source_session_ids")
    runs = len(sources) if isinstance(sources, (list, tuple)) else 0
    # Next leaps 19-a: a draft from repeated chat tasks says when it was
    # asked for and the tools every one of those tasks used (its evidence,
    # read from the record), never "earlier runs". The intelligence plan,
    # release 10: so does a draft from repeated runs; and a draft whose
    # final text was found clean when it was written says so.
    from ..learning import repeats

    evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    from ..skills import teach as _teach

    if _teach.taught_of(evidence):
        # Release D1: a skill the owner taught from one chat says which.
        lines = [_teach.card_line(evidence), repeats.tools_line(evidence)]
    elif evidence.get("units"):
        lines = [repeats.times_line(evidence), repeats.tools_line(evidence)]
    else:
        lines = [f"Written from {_plural(runs, 'earlier run')}"] if runs else []
    # The skill tryouts plan, release A: how the draft did when it was tried
    # on a copy of the work, counted from its attempts (``skills/tryout``).
    tried = view.get("tryout") if isinstance(view.get("tryout"), dict) else {}
    # 19-c: a draft made for ONE client says whose, in words, first.
    client_line, client_note = client_skill_words(evidence, names)
    if client_line:
        lines = [client_line, *lines]
    lines = [line for line in (*lines, repeats.checked_line(evidence), str(tried.get("line") or "")) if line]
    body = _without_client_line(view.get("body_md"))
    detail = (
        detail_diff(_without_client_line(view.get("prev_body_md")), body, f"The skill {name}") if refine
        else detail_text(body, f"The skill {name}")
    )
    if refine:
        note = REFINE_NOTE
    elif client_note:
        note = client_note
    else:
        note = SKILL_NOTE
    return item(
        KIND_SKILL, pid, title=f"{'Update the skill' if refine else 'New skill'}: {name}", about=name,
        why=str(view.get("description") or ""),
        evidence=lines,
        created_at=view.get("created_at"), detail=detail,
        accept=action("Approve", f"/skills/proposals/{_seg(pid)}/approve", note=note),
        decline=action("Reject", f"/skills/proposals/{_seg(pid)}/reject"), home="/skills",
    )


#: 19-b: the words of an offer to run a task by itself.
OFFER_DECLINE_NOTE = "Iron Jarvis won't offer to run this by itself again."
OFFER_NOT_REHEARSED = "Not rehearsed yet."
OFFER_REHEARSE = "Rehearse"


def own_model_item(row: Any, place: str) -> dict[str, Any]:
    """Release C: "Use your own model for this skill?" Read from the draft's
    tryout record (``skills/own_model.offered``): the model and how it did,
    counted from its tries."""
    from ..skills import own_model as OM
    from ..skills import tryout as T

    pid = str(row.id)
    name = str(row.skill_name or "a skill")
    own = OM.offered(row) or {}
    model = str(own.get("model") or "")
    matched, judged = T.own_counts(own)
    where = f"{model} {place}".strip()
    local = own.get("local") is not False
    return item(
        KIND_OWN_MODEL, pid,
        title=(f"Use your own model for the skill: {name}?" if local else f"Use {model} for the skill: {name}?"),
        about=name,
        why=(f"Your own model ({where}) did this task {matched} of {judged} times on a copy of your files, "
             "the way you did it. It is free and the work stays with you." if local else
             f"{model}, the model you chose in Move taught work to, did this task {matched} of {judged} times "
             "on a copy of your files, the way you did it."),
        evidence=[T.line(row.tryout_json)] if T.line(row.tryout_json) else [],
        created_at=getattr(row, "decided_at", None) or getattr(row, "created_at", None),
        detail=None,
        accept=action("Yes, use it", f"/skills/proposals/{_seg(pid)}/own-model/accept",
                      note=f"From now on, a chat message or a task this skill fits best runs on {model}. "
                           "Undo is in Activity › Your day."),
        decline=action("Not now", f"/skills/proposals/{_seg(pid)}/own-model/decline",
                       note="The skill keeps using the model of the chat or task."),
        home="/skills",
    )


def offer_item(view: dict[str, Any]) -> dict[str, Any]:
    """19-b: "Run this by itself each Monday at 9am?" (``scheduling/offers``
    ``offer_view``). Accept makes the schedule (two presses: it starts work by
    itself); Decline is final; Rehearse (``extra.rehearse``) runs 06-a's
    rehearsal of it once, changing nothing. Every line is read from the
    record: the days and tools from the evidence, the model and account the
    schedule would use, whether the skill is one yet."""
    from ..learning import repeats

    if view.get("kind") == "steps":
        return steps_offer_item(view)
    oid = str(view.get("id") or "")
    when = str(view.get("when") or "")
    skill = str(view.get("skill_name") or "")
    evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    lines = [repeats.times_line(evidence), repeats.tools_line(evidence)]
    if skill and view.get("skill_kept"):
        lines.append(f"It uses the skill “{skill}”.")
    elif skill and view.get("draft_waiting"):
        lines.append(f"The skill draft “{skill}” is waiting under Skill drafts. A schedule made before you "
                     "approve it runs without it.")
    else:
        # 19-b review: the draft was declined, or the skill removed.
        lines.append("It runs without a skill.")
    if not view.get("rehearsal_id"):
        lines.append(OFFER_NOT_REHEARSED)
    day = str(view.get("newest_day") or "")
    uses = "the same model and account as" if view.get("account") else "the same model as"
    model_words = f"It runs on {uses} your chat on {day}" if day else f"It runs on {uses} your chats"
    there = ", and reports there" if view.get("reports_to_chat") else ""
    note = (f"Accepting makes a schedule that runs this by itself {when}. {model_words}{there}. "
            "Schedules can pause or remove it.")
    path = f"/schedules/offers/{_seg(oid)}"
    return item(
        KIND_SCHEDULE_OFFER, oid, title=f"Run this by itself {when}?", about=skill,
        why=str(view.get("why") or ""), evidence=lines, created_at=view.get("created_at"),
        detail=detail_text(view.get("words"), "What it runs each time, in your words"),
        accept=action("Accept", f"{path}/accept", confirm=True, note=note),
        decline=action("Decline", f"{path}/decline", note=OFFER_DECLINE_NOTE),
        extra={
            "rehearse": {
                "label": OFFER_REHEARSE, "path": f"{path}/rehearse",
                "note": "Runs it once now on the same model, changing nothing: what it would do is listed here.",
            },
            "rehearsal_id": str(view.get("rehearsal_id") or ""),
        },
    )


#: The intelligence plan, release 11: what a fixed-steps offer says it is.
STEPS_SAME = "It runs the same way each time, uses no model"
STEPS_OFFLINE = ", and works offline"


def steps_offer_title(often: str) -> str:
    """"You do this every Monday. Run it by itself?" ("" rhythm: the
    question alone)."""
    return f"You do this {often}. Run it by itself?" if often else "Run it by itself?"


def steps_offer_why(offline: bool, no_model: bool = True) -> str:
    """"It runs the same way each time, uses no model, and works offline."
    The last part only when every step works with no network
    (``scheduling/fixed_steps.folder_is_local``)."""
    if not no_model:
        return ""  # never said of steps that could ask a model
    return STEPS_SAME + (STEPS_OFFLINE if offline else "") + "."


def steps_offer_item(view: dict[str, Any]) -> dict[str, Any]:
    """Release 11: the offer to run a job done the same way each time as
    FIXED STEPS (``scheduling/offers`` kind ``steps``). Every line is read
    from the record: the times and tools from the evidence, the one thing
    that changed as one question ("Which file?"), the steps themselves.
    Rehearse runs 06-b's rehearsal of these very steps; Accept is ONE press,
    and only after a rehearsal that changed nothing and needs no answer
    (``blocked`` until then, in words). Decline is final."""
    from ..learning import repeats

    oid = str(view.get("id") or "")
    when = str(view.get("when") or "")
    evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    lines = [repeats.times_line(evidence), repeats.tools_line(evidence), str(view.get("question") or "")]
    if not view.get("rehearsal_id"):
        lines.append(OFFER_NOT_REHEARSED)
    if view.get("rehearsal_note"):
        # Review: 06-b stopped where a step reads what an earlier one writes;
        # said before the yes.
        lines.append(str(view["rehearsal_note"]))
    note = (f"Accepting saves these steps as a workflow and runs it by itself {when}, the same way each time, "
            "with no model. Anything a step would change is listed by the rehearsal first. Schedules can "
            "pause or remove it.")
    path = f"/schedules/offers/{_seg(oid)}"
    return item(
        KIND_SCHEDULE_OFFER, oid, title=steps_offer_title(str(view.get("often") or "")),
        about=str(view.get("skill_name") or ""), why=steps_offer_why(bool(view.get("offline")), view.get("no_model") is True),
        evidence=lines, created_at=view.get("created_at"),
        detail=detail_text(view.get("steps"), "What it does each time"),
        accept=action("Accept", f"{path}/accept", note=note, blocked=str(view.get("rehearsal_problem") or "")),
        decline=action("Decline", f"{path}/decline", note=OFFER_DECLINE_NOTE),
        extra={
            "rehearse": {
                "label": OFFER_REHEARSE, "path": f"{path}/rehearse",
                "note": "Runs these steps once now, changing nothing: what they would do is listed here.",
            },
            "rehearsal_id": str(view.get("rehearsal_id") or ""),
            # The page lets Accept be pressed once this rehearsal is ready.
            "after_rehearsal": True,
        },
    )


_TOOL_KIND_WORDS = {"tool": "A tool", "mcp": "An extension", "connection": "A connection"}


def tool_item(view: dict[str, Any]) -> dict[str, Any]:
    pid = str(view.get("id") or "")
    name = str(view.get("name") or "")
    what = _TOOL_KIND_WORDS.get(str(view.get("kind") or ""), "A tool")
    floor = str(view.get("blocked") or "")
    can = bool(view.get("can_apply", True)) and not floor
    why_not = (floor or str(view.get("kind_note") or "")) if not can else ""
    command = view.get("command")
    if isinstance(command, (list, tuple)):
        command = " ".join(str(c) for c in command)
    lines = []
    if view.get("scope"):
        lines.append(f"What it would be allowed to do: {view.get('scope')}")
    if view.get("task"):
        lines.append(f"Asked for while working on: {view.get('task')}")
    return item(
        KIND_TOOL, pid, title=f"{what}: {name}", about=name, why=str(view.get("rationale") or ""),
        evidence=lines, created_at=view.get("created_at"),
        detail=detail_text(command, "The command it would run"),
        accept=action("Approve & create", f"/capability/proposals/{_seg(pid)}/approve", confirm=True,
                      note="Approving creates it from the request as written. It still asks you each time it runs.",
                      blocked=("" if can else (why_not or "Iron Jarvis cannot add this one for you."))),
        decline=action("Reject", f"/capability/proposals/{_seg(pid)}/reject"), home="/tools",
    )


_MEMORY_KIND_WORDS = {
    "duplicate": "Two notes say the same thing",
    "stale": "A note looks out of date",
    "contradiction": "Two notes disagree",
    "merge": "Notes that could be one",
}


def memory_effect(view: dict[str, Any]) -> str:
    """What approving WILL do, read off the payload (the Python twin of the
    memory review card's ``effectOf``): never the model's own sentence."""
    removed = [_note_name(r) for r in view.get("remove_refs") or [] if r]
    bits: list[str] = []
    if view.get("rewrites"):
        survivor = _note_name(view.get("survivor_ref"))
        bits.append(f"replaces everything in “{survivor}”" if survivor else "replaces a note's contents")
    if removed:
        bits.append(f"deletes {_plural(len(removed), 'note')}: " + ", ".join(f"“{n}”" for n in removed))
    elif int(view.get("removes") or 0) > 0:
        bits.append(f"deletes {_plural(int(view.get('removes') or 0), 'note')}")
    return f"Approving {', and '.join(bits)}." if bits else ""


def memory_item(view: dict[str, Any]) -> dict[str, Any]:
    """A memory tidy-up, from the memory review route's own view."""
    pid = str(view.get("id") or "")
    base = str(view.get("base") or "")
    refs = [_note_name(r) for r in view.get("refs") or [] if r]
    payload = view.get("payload") if isinstance(view.get("payload"), dict) else {}
    says = str(view.get("suggested_action") or "")
    head = _MEMORY_KIND_WORDS.get(str(view.get("kind") or ""), "A memory tidy-up")
    can = bool(view.get("can_apply"))
    effect = memory_effect(view) or "Approving changes the notes named here."
    if view.get("undoable"):
        effect += " It can be undone from the Activity page."
    lines = [MEMORY_PARTIAL] if view.get("partial") else []
    if refs:
        lines.append(f"Notes: {', '.join(refs[:5])}{' and more' if len(refs) > 5 else ''}")
    if says:
        lines.append(f"The suggestion says: {says}")
    return item(
        KIND_MEMORY, pid, title=f"{head}{f' in {base}' if base else ''}", about=base,
        why=str(view.get("rationale") or ""), evidence=lines, created_at=view.get("created_at"),
        detail=detail_text(payload.get("text"), "The note as it would read",
                           cut=bool(payload.get("text_truncated"))),
        accept=action("Approve", f"/memory/review/{_seg(pid)}/approve", confirm=True, note=effect,
                      blocked=("" if can else (str(view.get("base_note") or "")
                                               or "This one cannot be applied from here."))),
        decline=action("Dismiss", f"/memory/review/{_seg(pid)}/dismiss"), home="/memory",
    )


_WHERE_WORDS = {
    "chat": "in a chat", "phone": "on your phone", "build": "in a coding session",
    "code": "in a coding session", "claude-code": "in Claude Code", "codex": "in Codex",
}


#: v1.501.0: evidence from a run is NOT the owner's words — what a run was
#: asked (a preference it guessed) or a task note (a condensed lesson).
_RUN_WHERE = "run"


#: v1.507.0 (north-star plan 7.1 / 7.3): what keeping a suggestion from what
#: went wrong in a chat, or from Reflect's low-scoring runs
#: (``learning.preferences.WALLED_SOURCES``), does: once kept, it is told only
#: where the client wall allows.
WALLED_NOTE = (
    "Keeping it tells later chats and agents to work this way. It is never told in another "
    "client's folders."
)


def preference_item(view: dict[str, Any]) -> dict[str, Any]:
    from ..learning.preferences import WALLED_SOURCES as _WALLED_SOURCES

    pid = str(view.get("id") or "")
    source = str(view.get("source") or "")
    condensed = source == "distilled"
    said = []
    for e in view.get("evidence") or []:
        if isinstance(e, dict) and e.get("quote"):
            if str(e.get("where") or "") == _RUN_WHERE:
                said.append(
                    f"From a note on an agent run: “{e.get('quote')}”" if condensed
                    else f"From an agent run that went badly, for the task: “{e.get('quote')}”"
                    if source == "reflected"
                    else f"Noticed during an agent run for the task: “{e.get('quote')}”"
                )
                continue
            where = _WHERE_WORDS.get(str(e.get("where") or ""), "in a chat")
            said.append(f"You said, {where}: “{e.get('quote')}”")
    note = WALLED_NOTE if source in _WALLED_SOURCES else "Keeping it tells every later chat and agent to work this way."
    if condensed:
        note += (" Once every lesson condensed with it is answered, the agent run notes it was "
                 "condensed from are removed.")
    return item(
        KIND_PREFERENCE, pid, title=str(view.get("text") or ""), evidence=said,
        created_at=view.get("created_at"),
        accept=action("Keep", f"/memory/preferences/{_seg(pid)}/keep", note=note),
        decline=action("Not this", f"/memory/preferences/{_seg(pid)}/decline"),
        home="/memory#prefs-suggested",
    )


#: v1.499.0: where a client's suggestion is answered in bulk.
CLIENTS_HOME = "/clients#waiting"


def _possessive(name: str) -> str:
    """The ONE possessive table (``workmap.clients.names.possessive``)."""
    from ..settings.records_clients import possessive

    return possessive(name) or name


def _segments(folder: Any) -> list[str]:
    """A folder's parts as spelled, without its drive, a share's server and
    share, or a ``Users\\<name>`` / ``home/<name>`` (text only)."""
    raw = str(folder or "").replace("\\", "/")
    unc = raw.startswith("//")
    parts = [p for p in raw.split("/") if p and p not in (".", "..")]
    if unc:
        parts = parts[2:]
    elif parts and len(parts[0]) == 2 and parts[0][1] == ":":
        parts = parts[1:]
    if len(parts) >= 2 and parts[0].lower() in ("users", "home"):
        parts = parts[2:]
    return parts


def folder_label(folder: Any) -> str:
    """A home folder by NAME, never a full path: its parent and its own
    name, "Clients › Hartleys" (or just its name)."""
    parts = _segments(folder)
    return " › ".join(parts[-2:]) if parts else ""


def _ago(at: Any, now: datetime) -> str:
    """ "today", "yesterday", "3 days ago", "2 weeks ago", "5 months ago"."""
    when: datetime | None = None
    if isinstance(at, datetime):
        when = at
    elif isinstance(at, str) and at.strip():
        try:
            when = datetime.fromisoformat(at.strip().replace("Z", "+00:00"))
        except ValueError:
            when = None
    if when is None:
        return ""
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    days = max(0, (now - when).days)
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


def client_view(row: Any) -> dict[str, Any]:
    """A waiting client row as the builder reads it (the record's own
    columns; nothing else)."""
    return {
        "id": str(getattr(row, "id", "") or ""),
        "name": str(getattr(row, "name", "") or ""),
        "evidence": _loads(getattr(row, "evidence_json", "{}"), {}),
        "created_at": getattr(row, "created_at", None),
    }


def client_item(view: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """A name Iron Jarvis noticed in the owner's folder names (v1.499.0):
    "Is Hartleys a client?". Its folders are named by NAME (parent › name),
    never by a full path. Both answers are ONE press (saving the answer is
    all either does)."""
    pid = str(view.get("id") or "")
    name = " ".join(str(view.get("name") or "").split())
    poss = _possessive(name)
    ev = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    homes = [h for h in (ev.get("homes") or []) if isinstance(h, dict)]
    work = int(ev.get("work") or sum(int(h.get("work") or 0) for h in homes) or 0)
    folders = int(ev.get("folders") or len(homes) or 0)
    moment = now or datetime.now(timezone.utc).replace(tzinfo=None)
    lines: list[str] = []
    for h in homes:
        label = folder_label(h.get("folder"))
        if not label:
            continue
        line = f"{label}: {_plural(int(h.get('work') or 0), 'piece of work', 'pieces of work')}"
        age = _ago(h.get("last_at"), moment)
        if age:
            line += f", last {age}"
        lines.append(line)
    return item(
        KIND_CLIENT, pid, title=f"Is {name} a client?",
        about=f"{_plural(folders, 'folder')}, {_plural(work, 'piece of work', 'pieces of work')}",
        why=(
            f"Iron Jarvis saw this name in your folder names. Saying yes gives {name} a page and lets you "
            f"keep preferences for {name} only; chats in other clients' folders are never told about it. "
            "Nothing was sent anywhere to notice it. You can answer many at once on the Clients page."
        ),
        evidence=lines, created_at=view.get("created_at"),
        accept=action("Yes, a client", f"/clients/{_seg(pid)}/confirm",
                      note=f"Gives {name} a page and keeps its folders, work and preferences together. "
                           f"Chats are told about {name} only in {poss} folders."),
        decline=action("Not a client", f"/clients/{_seg(pid)}/decline",
                       note=f"Iron Jarvis won't ask about {name} again."),
        home=CLIENTS_HOME,
    )


MEANING_HOME = "/settings?focus=meaning_search"
MEANING_OTHER = "Use another model"


def meaning_item(view: dict[str, Any]) -> dict[str, Any]:
    """16-a: the ONE offer of search by meaning, while it was never answered
    and a search model on this PC or the owner's network answered its probe
    (``memory/meaning.view``). Turn it on presses the setting's own route
    with THAT model; Not now is final; Use another model opens the setting,
    where every model found is listed with what it costs here."""
    best = view.get("best") or {}
    model = str(best.get("model") or "")
    where = str(best.get("where_words") or "")
    others = [str(c.get("model") or "") for c in view.get("candidates") or []
              if c.get("choice") != best.get("choice") and c.get("works") is not False]
    lines = [str(best.get("cost_words") or "")]
    if others:
        lines.append(f"Also found: {', '.join(others[:4])}{' and more' if len(others) > 4 else ''}.")
    it = item(
        KIND_MEANING, "offer", title=str(view.get("words") or ""),
        about=f"{model} {where}".strip(),
        why=(
            f"{model} is already {where}. With it, Iron Jarvis finds notes, files and memories by what they "
            "are about, not only by their words, and the text it searches stays on this PC or your own network."
        ),
        evidence=lines, created_at=view.get("looked_at") or None,
        accept=action("Turn it on", "/memory/meaning/choose", body={"choice": str(best.get("choice") or "")},
                      note="It takes effect at once, with no restart. Settings can turn it off again, with Undo."),
        decline=action("Not now", "/memory/meaning/decline", note="Iron Jarvis won't offer it again."),
        home=MEANING_HOME,
    )
    it["home"] = {"href": MEANING_HOME, "label": MEANING_OTHER}
    return it


RUN_RECAPS_HOME = "/settings?focus=work_recaps_runs"


def run_recaps_item(view: dict[str, Any]) -> dict[str, Any]:
    """14-b: the ONE offer of recaps for agent runs, while it was never
    answered (``workmap/recap.offer_view``). Turn it on / Not now press its
    own routes, which change the setting through the settings writer (one
    ledger row, with Undo)."""
    from ..workmap import recap as R

    runs = int(view.get("runs") or 0)
    return item(
        KIND_RUN_RECAPS, "offer", title=R.OFFER_TITLE, why=R.OFFER_WHY,
        evidence=[f"Agent runs in your folders so far: {runs}."],
        accept=action("Turn it on", "/work-record/run-recaps/on", note=R.OFFER_ON_NOTE),
        decline=action("Not now", "/work-record/run-recaps/decline",
                       note="Iron Jarvis won't offer it again."),
        home=RUN_RECAPS_HOME,
    )


_RISK_WORDS = {"low": "Low risk", "med": "Medium risk", "high": "High risk"}
_SOURCE_WORDS = {
    "sentinel": "A watcher noticed a change",
    "event": "Something that happened in the app",
    "deliberation": "Its own thinking about one of your goals",
}


def wants_item(row: Any, *, stopped: bool = False, self_dev_on: bool = True) -> dict[str, Any]:
    """Something Iron Jarvis wants to do. ``stopped`` = Emergency stop is on
    (the approve route refuses then); a task for the maintainer agent needs
    Self-development on."""
    pid = str(getattr(row, "id", "") or "")
    act = _loads(getattr(row, "action_json", "{}"), {})
    lines = [_RISK_WORDS.get(str(getattr(row, "risk", "") or ""), "")]
    lines.append(_SOURCE_WORDS.get(str(getattr(row, "source", "") or ""), ""))
    task = str(act.get("task") or "")
    blocked = ""
    if stopped:
        blocked = STOPPED_BLOCK
    elif str(act.get("agent_type") or "") == "maintainer" and not self_dev_on:
        blocked = SELF_DEV_BLOCK
    return item(
        KIND_WANTS, pid, title=str(getattr(row, "title", "") or "Something it wants to do"),
        why=str(getattr(row, "rationale", "") or ""), evidence=[ln for ln in lines if ln],
        created_at=getattr(row, "created_at", None),
        detail=detail_text(task, "The task it would start"),
        accept=action("Approve and run", f"/proposals/{_seg(pid)}/approve", confirm=True,
                      note="Approving starts this task now, as an agent run.", blocked=blocked),
        decline=action("Reject", f"/proposals/{_seg(pid)}/reject", confirm=True,
                       note="Rejecting is final."),
        home="/autonomy",
    )


#: Next leaps 03-a: what a suggestion noticed in the work says about itself.
NOTICED_ABOUT = {
    "open_item": "An open item that has waited",
    "stalled_work": "Work that did not finish",
    "new_files": "New files in your folders",
    "no_reply": "Mail waiting for a reply",
    "coming_up": "A meeting coming up",
}
NOTICED_YES = "Yes"
NOTICED_NO = "No"
NOTICED_STOP = "Stop suggesting this kind"
NOTICED_NO_NOTE = "Iron Jarvis won't suggest this again."
NOTICED_LOCAL_TITLE = "a suggestion about Local only work (its words are on the Improvements page)"
NOTICED_CHAT_NOTE = "Opens a new chat in {where}. Nothing starts until you send."
NOTICED_RUN_NOTE = "Starts an agent run in {where} now, with these facts as its record."
#: 03-c: a Yes to mail waiting for a reply.
NOTICED_ASK_NOTE = "Opens a new chat with a request for a follow-up in the box. Nothing is sent until you send it."


def noticed_item(row: Any, *, stopped: bool = False) -> dict[str, Any]:
    """A suggestion from the owner's own record (next leaps 03-a): its facts
    as evidence, Yes / No / Stop suggesting this kind, each the proposal's
    OWN route. A Yes that opens a chat starts nothing, so Emergency stop does
    not block it; a Yes that starts a run is blocked under Emergency stop and
    takes two presses."""
    from ..motivation import notices as N

    pid = str(getattr(row, "id", "") or "")
    kind = str(getattr(row, "kind", "") or "")
    act = _loads(getattr(row, "action_json", "{}"), {})
    how = str(act.get("how") or N.HOW_CHAT)
    facts = row.decoded_evidence() if hasattr(row, "decoded_evidence") else []
    folder = str(getattr(row, "folder", "") or "")
    where = folder_label(folder) or "that folder"
    if how == N.HOW_RUN:
        accept = action(NOTICED_YES, f"/proposals/{_seg(pid)}/approve", confirm=True,
                        note=NOTICED_RUN_NOTE.format(where=where),
                        blocked=STOPPED_BLOCK if stopped else "")
        door = ""
    elif how == N.HOW_ASK:
        accept = action(NOTICED_YES, f"/proposals/{_seg(pid)}/approve", note=NOTICED_ASK_NOTE)
        door = N.door_for(row)
    else:
        accept = action(NOTICED_YES, f"/proposals/{_seg(pid)}/approve",
                        note=NOTICED_CHAT_NOTE.format(where=where))
        door = N.door_for(row)
    # 03-a review 3: what a turn told the suggestion only neutrally (Local
    # only work, a folder its client wall keeps out) hears after a Yes: the
    # same sentence with no folder name (``inbox/tools.suggestion_answer``).
    chat_note = (NOTICED_ASK_NOTE if how == N.HOW_ASK else
                 (NOTICED_RUN_NOTE if how == N.HOW_RUN else NOTICED_CHAT_NOTE).format(where="that folder"))
    link = next((str(f.get("link") or "") for f in facts if str(f.get("link") or "").startswith("/")), "")
    return item(
        KIND_NOTICED, pid, title=str(getattr(row, "title", "") or "Something Iron Jarvis noticed"),
        about=NOTICED_ABOUT.get(kind, ""),
        why="" if kind == N.KIND_FILES and how == N.HOW_RUN else str(getattr(row, "rationale", "") or ""),
        evidence=[str(f.get("text") or "") for f in facts],
        created_at=getattr(row, "created_at", None),
        accept=accept,
        decline=action(NOTICED_NO, f"/proposals/{_seg(pid)}/reject", note=NOTICED_NO_NOTE),
        stop=action(NOTICED_STOP, f"/proposals/{_seg(pid)}/reject", body={"stop_kind": True},
                    note=f"Iron Jarvis stops suggesting {N.kind_words(kind)}. You can turn them back on "
                         "in Settings › Automation."),
        home=link,
        extra={"notice_kind": kind, "folder": folder, "how": how, "door": door,
               "local_only": getattr(row, "local_only", None) is not False, "chat_title": NOTICED_LOCAL_TITLE,
               "chat_note": chat_note},
    )


#: Next leaps 20-a: what a missing item says (the owner's words are shown
#: only here, D-20.1). 20-a review: what each KIND of ask's record shows,
#: one sentence each, never "found none" over a lookup that listed lines.
MISSING_FOUND = {
    "nothing": ("Iron Jarvis looked for a feature for it and found none", "it found none"),
    "not_offered": (
        "Iron Jarvis looked for a feature for it and found it among the things it does not offer",
        "it found it among the things it does not offer",
    ),
    "unknown": (
        "Iron Jarvis looked for a feature for it, and none of its features mentioned {words}",
        "no feature mentioned {words}",
    ),
}
MISSING_KEPT = (
    "Your words are kept on this PC only, with anything that looks like a password or key hidden, and removed "
    "after 90 days."
)
MISSING_KEEP ="Keep as a note for the next version"
MISSING_KEEP_NOTE = "Keeps it on this PC as a note for the next version of Iron Jarvis. Nothing is sent anywhere."
MISSING_DECLINE = "Not needed"
MISSING_DECLINE_NOTE = "Iron Jarvis won't list this again."
#: An ask whose words could not be kept safely (the mask could not run).
MISSING_NO_WORDS = "(your words were not kept)"
#: What chat is told in place of a request said only in Local only chats,
#: in a turn that does not stay on this network (``inbox/tools``).
MISSING_LOCAL_ONLY = "a request made in a Local only chat (its words are on the Improvements page)"


def missing_why(view: dict[str, Any]) -> str:
    """What the record of a missing item's asks shows, kind by kind
    (:data:`MISSING_FOUND`): "Each time, …" when every ask is of one kind
    and all of them are still kept; else how many times each was found."""
    asks = [a for a in (view.get("asks") or []) if isinstance(a, dict)]
    kinds = Counter(str(a.get("kind") or "") for a in asks if str(a.get("kind") or "") in MISSING_FOUND)
    said = [str(w) for w in (view.get("unknown_said") or []) if str(w or "").strip()]
    words = " or ".join(f"“{w}”" for w in said[:3]) or "the words you asked with"
    count = int(view.get("count") or 0)
    if not kinds:
        return MISSING_KEPT
    if len(kinds) == 1 and sum(kinds.values()) == count:
        lead = "Each time, " + MISSING_FOUND[next(iter(kinds))][0].format(words=words) + "."
    else:
        parts = [f"{_plural(n, 'time')} {MISSING_FOUND[k][1].format(words=words)}"
                 for k in MISSING_FOUND if (n := kinds.get(k, 0))]
        rest = count - sum(kinds.values())
        tail = f"; the record of the {_plural(rest, 'earlier time')} was removed after 90 days" if rest > 0 else ""
        lead = "Iron Jarvis looked for a feature for it: " + ", ".join(parts) + tail + "."
    return f"{lead} {MISSING_KEPT}"


def missing_item(view: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Something the owner asked for that Iron Jarvis has no feature for
    (``capability_search/misses.waiting``'s view): "Asked 3 times, no tool:
    send a fax", one line per ask with its date and the owner's own words
    (the newest :data:`EVIDENCE_LINES`, oldest first; past that, the last line
    says how many earlier asks there were). Both answers are ONE press: each
    saves the answer and nothing else."""
    from ..capability_search.misses import ASKS_SHOWN
    from ..improve.metrics import day_words

    gid = str(view.get("id") or "")
    count = int(view.get("count") or 0)
    title = " ".join(str(view.get("title") or "").split()) or "something Iron Jarvis has no feature for"
    asks = [a for a in (view.get("asks") or []) if isinstance(a, dict)]
    moment = now or datetime.now(timezone.utc).replace(tzinfo=None)
    # Every ask, when they fit; else the newest ones and a line for the rest
    # (asks removed after 90 days are still counted there).
    every = len(asks) == count and count <= ASKS_SHOWN
    shown = asks if every else asks[-(ASKS_SHOWN - 1):]
    lines = []
    for ask in shown:
        said = " ".join(str(ask.get("words") or "").split())
        lines.append(f"{day_words(ask.get('at'), moment)}: " + (f"“{said}”" if said else MISSING_NO_WORDS))
    earlier = count - len(shown)
    if earlier > 0:
        first = day_words(view.get("first_at"), moment)
        lines.append(f"And {_plural(earlier, 'earlier time')}" + (f", the first on {first}." if first else "."))
    dates = [day_words(a.get("at"), moment) for a in asks[-10:]]
    head = f"Asked {_plural(count, 'time')}, no tool: "
    extra: dict[str, Any] = {"count": count, "asked": [d for d in dates if d], "kinds": list(view.get("kinds") or [])}
    if view.get("local_only"):
        # Its words were said only in Local only chats: chat outside one is
        # told this line instead of the title (``inbox/tools``).
        extra.update(local_only=True, chat_title=head + MISSING_LOCAL_ONLY)
    # Next leaps 20-b: the Directory extensions that can do it (those the
    # Directory still offers, ``_missing``), each opening its own Connect step;
    # the item's home link opens the first. Adding one is the Directory's own
    # flow: nothing is added from here.
    exts = [
        {"id": str(e.get("id")), "name": str(e.get("name") or e.get("id")), "href": str(e.get("href"))}
        for e in (view.get("extensions") or [])
        if isinstance(e, dict) and e.get("id") and str(e.get("href") or "").startswith("/")
    ][:2]
    home, home_label = "", ""
    if exts:
        extra.update(extensions=exts, extensions_lead=missing_extensions_lead(len(exts)))
        home, home_label = exts[0]["href"], MISSING_OPEN_EXTENSION.format(name=exts[0]["name"])
    return item(
        KIND_MISSING, gid, title=head + title,
        why=missing_why(view), evidence=lines, created_at=view.get("last_at"),
        accept=action(MISSING_KEEP, f"/capability/misses/{_seg(gid)}/note", note=MISSING_KEEP_NOTE),
        decline=action(MISSING_DECLINE, f"/capability/misses/{_seg(gid)}/decline", note=MISSING_DECLINE_NOTE),
        extra=extra, home=home, home_label=home_label,
    )


#: Intent-first release 6: a request that went wrong.
WENT_WRONG_HEAD = "Went wrong {n}: "
WENT_WRONG_SOMETHING = "a request of yours"
WENT_WRONG_KEEP_NOTE = "Keeps it on this PC as a note for the next version of Iron Jarvis. Nothing is sent anywhere."
#: Intent-first release 6: a way you asked that did the job.
ASKED_WHY = (
    "Kept on this PC from a reply that did the job. When you ask for something like it, Iron Jarvis shows "
    "itself the closest few of these to work out what you need. Nothing from a Local only chat is kept."
)
ASKED_CHAT_TITLE = "a way the user asked, kept on {at}, that was done with: {what}"
ASKED_FORGET = "Forget this"
ASKED_FORGET_NOTE = "Iron Jarvis stops using this way of asking. Undo is in Activity › Your day."
ASKED_ALL_TITLE = "Forget every way of asking kept here ({n})"
ASKED_ALL = "Forget all"
ASKED_ALL_NOTE = "Iron Jarvis stops using every one of them. Undo is in Activity › Your day."
#: A tool with no plain title on Iron Jarvis's own list (never its inner name).
ASKED_SOME_TOOL = "a tool of Iron Jarvis"
#: The id of the one "Forget all" item.
ASKED_ALL_REF = "all"


def went_wrong_item(view: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """A kind of request that went wrong (``capability_search/learned.
    waiting``'s view): "Went wrong 3 times: Merge PDF files", one line per
    time with its date and the user's own words (the newest
    :data:`EVIDENCE_LINES`; past that, a line for the earlier ones), and what
    would fix it. Both answers are ONE press: each saves the answer and
    nothing else."""
    from ..improve.metrics import day_words

    gid = str(view.get("id") or "")
    count = int(view.get("count") or 0)
    title = " ".join(str(view.get("title") or "").split())
    asks = [a for a in (view.get("asks") or []) if isinstance(a, dict)]
    if not title:
        newest = " ".join(str((asks[-1] if asks else {}).get("words") or "").split())
        title = f"“{_one_line(newest, 80)}”" if newest else WENT_WRONG_SOMETHING
    moment = now or datetime.now(timezone.utc).replace(tzinfo=None)
    every = len(asks) == count and count <= EVIDENCE_LINES
    shown = asks if every else asks[-(EVIDENCE_LINES - 1):]
    lines = []
    for ask in shown:
        said = " ".join(str(ask.get("words") or "").split())
        lines.append(f"{day_words(ask.get('at'), moment)}: " + (f"“{said}”" if said else MISSING_NO_WORDS))
    earlier = count - len(shown)
    if earlier > 0:
        first = day_words(view.get("first_at"), moment)
        lines.append(f"And {_plural(earlier, 'earlier time')}" + (f", the first on {first}." if first else "."))
    return item(
        KIND_WENT_WRONG, gid, title=WENT_WRONG_HEAD.format(n=_plural(count, "time")) + title,
        why=str(view.get("fix") or ""), evidence=lines, created_at=view.get("last_at"),
        accept=action(MISSING_KEEP, f"/capability/went-wrong/{_seg(gid)}/note", note=WENT_WRONG_KEEP_NOTE),
        decline=action(MISSING_DECLINE, f"/capability/went-wrong/{_seg(gid)}/decline", note=MISSING_DECLINE_NOTE),
        extra={"count": count, "source": str(view.get("source") or "")},
    )


def asked_item(view: dict[str, Any], titles: dict[str, str] | None = None) -> dict[str, Any]:
    """One way the user asked that did the job: "“merge these into one PDF”
    was done with: Merge PDF files". ONE answer, Forget this (its own route;
    Activity's Undo puts it back). A tool with no plain title is
    :data:`ASKED_SOME_TOOL`, never its inner name."""
    eid = str(view.get("id") or "")
    said = _one_line(view.get("words"), 120)
    names = [str(t) for t in view.get("tools") or [] if t]
    plain = list(dict.fromkeys((titles or {}).get(t) or ASKED_SOME_TOOL for t in names))
    return item(
        KIND_ASKED, eid, title=f"“{said}” was done with: " + ", ".join(plain[:3]),
        why=ASKED_WHY, created_at=view.get("at"),
        decline=action(ASKED_FORGET, f"/capability/examples/{_seg(eid)}/forget", note=ASKED_FORGET_NOTE),
        # Chat is told the words only in a turn that stays on this network
        # (``inbox/tools.chat_title``); any other turn gets what did it and
        # when, so "forget how I asked for X" still finds it.
        extra={"tools": names, "local_only": True,
               "chat_title": ASKED_CHAT_TITLE.format(at=_iso(view.get("at"))[:10] or "an earlier day",
                                                     what=", ".join(plain[:3]))},
    )


def asked_all_item(total: int) -> dict[str, Any]:
    """The one "Forget all" item (two presses)."""
    return item(
        KIND_ASKED, ASKED_ALL_REF, title=ASKED_ALL_TITLE.format(n=total),
        decline=action(ASKED_ALL, "/capability/examples/forget-all", note=ASKED_ALL_NOTE, confirm=True),
        extra={"all": True},
    )


#: Next leaps 20-b: the line above the Directory extensions that can do a
#: missing request, and the item's home link (the first one's Connect step).
MISSING_OPEN_EXTENSION = "Open {name} in the Directory"


def missing_extensions_lead(n: int) -> str:
    """"Here are two extensions that can:" / "Here is an extension that can:"."""
    return "Here is an extension that can:" if n == 1 else f"Here are {'two' if n == 2 else n} extensions that can:"


def unasked_item(goal: Any, tool: str, *, args_hash: str = "", label: str = "", count: int = 0) -> dict[str, Any]:
    gid = str(getattr(goal, "id", "") or "")
    name = _one_line(getattr(goal, "name", "") or getattr(goal, "contract_text", "") or "a goal", 80)
    what = label or tool
    ref = f"{gid}:{tool}:{args_hash}" if args_hash else f"{gid}:{tool}"
    return item(
        KIND_UNASKED, ref,
        title=(f"Let the goal “{name}” run exactly this without asking: {what}" if args_hash
               else f"Let the goal “{name}” use {what} without asking"),
        about=name,
        evidence=[f"It asked {count} times and you approved every time."] if count else
                 ["It asked several times and you approved every time."],
        home="/autonomy",
        extra={"goal_id": gid, "tool": tool, "args_hash": args_hash},
    )


# --------------------------------------------------------------------------- #
# the sources (BLOCKING; each answers {kind: (items, how many wait in all)})
# --------------------------------------------------------------------------- #
class Read(dict):
    """``{kind: (items, count)}``; ``partial`` names kinds that could only be
    read in part (they are listed, and named as possibly incomplete)."""

    partial: tuple[str, ...] = ()
    #: Problem reports, Phase 1: ``{kind: n}`` suggestions waiting that are
    #: left out of the list on purpose (named in ``hidden``, never counted).
    hidden: dict[str, int] = {}
    #: 21-a: more of those, each with its own words: ``[(kind, n, words)]``.
    hidden_lines: tuple[tuple[str, int, str], ...] = ()


Source = Callable[[Any], Read]


def _pending(engine: Any, model: Any, *where: Any) -> tuple[list[Any], int]:
    """The newest :data:`PER_KIND` rows that match, and how many match in
    all. RAISES when the table cannot be read (the caller names the kind)."""
    from sqlalchemy import func, text
    from sqlmodel import select

    from ..core.db import session_scope

    with session_scope(engine) as db:
        total = db.exec(select(func.count()).select_from(model).where(*where)).one()
        rows = list(db.exec(
            select(model).where(*where)
            .order_by(model.created_at.desc(), text("rowid DESC")).limit(PER_KIND)
        ))
    return rows, int(total or 0)


def _built(rows: list[Any], build: Callable[[Any], dict[str, Any]], what: str) -> list[dict[str, Any]]:
    """One item per row; a row that cannot be shown is skipped (and logged),
    so one odd row never hides its kind. The kind's count still includes it."""
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            out.append(build(row))
        except Exception:  # noqa: BLE001
            log.warning("improvements inbox: one %s row could not be shown", what, exc_info=True)
    return out


def _preferences(d: Any) -> Read:
    from ..learning import preferences as prefs
    from ..learning.models import LessonRecord

    rows, total = _pending(d.platform.engine, LessonRecord, LessonRecord.status == prefs.STATUS_PROPOSED)
    return Read({KIND_PREFERENCE: (_built(rows, lambda r: preference_item(prefs.pref_view(r)), "preference"), total)})


def _clients(d: Any) -> Read:
    """v1.499.0: the names noticed in the owner's folders that wait for an
    answer (``workclient`` rows still proposed)."""
    from ..workmap.models import CLIENT_PROPOSED, WorkClient

    rows, total = _pending(d.platform.engine, WorkClient, WorkClient.status == CLIENT_PROPOSED)
    return Read({KIND_CLIENT: (_built(rows, lambda r: client_item(client_view(r)), "client"), total)})


def _meaning(d: Any) -> Read:
    """16-a: the search-by-meaning offer, from its state file (Iron Jarvis's
    own; no model, no network: the look ran on the meaning loop's pacing)."""
    from ..memory import meaning

    view = meaning.view(d)
    if not view.get("offer"):
        return Read({KIND_MEANING: ([], 0)})
    return Read({KIND_MEANING: ([meaning_item(view)], 1)})


def _run_recaps(d: Any) -> Read:
    """14-b: the offer of recaps for agent runs (a count of the record's own
    rows; no model, no network)."""
    from ..workmap import recap as R

    view = R.offer_view(d.platform)
    if not view.get("offer"):
        return Read({KIND_RUN_RECAPS: ([], 0)})
    return Read({KIND_RUN_RECAPS: ([run_recaps_item(view)], 1)})


def _skills(d: Any) -> Read:
    from ..daemon.routes.skill_learning import _proposal_view
    from ..skills.learning_models import SkillProposalRecord

    if getattr(d.platform, "skill_learning", None) is None:
        return Read()
    rows, total = _pending(d.platform.engine, SkillProposalRecord, SkillProposalRecord.status == "pending")
    names = client_names(d.platform.engine) if any('"client"' in str(r.evidence_json or "") for r in rows) else {}
    return Read({KIND_SKILL: (_built(rows, lambda r: skill_item({**_proposal_view(r), "client_names": names}), "skill"),
                              total)})


def client_names(engine: Any) -> dict[str, str]:
    """19-c: confirmed clients' names by id, for a draft made for one client
    ({} when the map cannot be read: the card then says "one client")."""
    try:
        from ..workmap.clients import store

        cmap = store.load_wall_map(engine)
        return {str(cid): str(v[0]) for cid, v in dict(getattr(cmap, "names", {}) or {}).items() if v}
    except Exception:  # noqa: BLE001 — wording only
        log.debug("inbox: the clients' names could not be read", exc_info=True)
        return {}


def _own_models(d: Any) -> Read:
    """Release C: added skills whose own-model tries went 3 of 3, unanswered."""
    from ..skills import own_model as OM
    from ..skills.learning_models import SkillProposalRecord as P

    if getattr(d.platform, "skill_learning", None) is None:
        return Read()
    from sqlmodel import select

    from ..core.db import session_scope

    with session_scope(d.platform.engine) as db:
        every = list(db.exec(select(P).where(P.status == "approved", P.tryout_json.like('%"own"%'))
                             .order_by(P.created_at.desc())))  # type: ignore[attr-defined]
        for r in every:
            db.expunge(r)
    waiting = [r for r in every if OM.offered(r) is not None]
    rows, total = waiting[:PER_KIND], len(waiting)

    def build(r: Any) -> dict[str, Any]:
        own = OM.offered(r) or {}
        return own_model_item(r, str(own.get("place") or ""))

    return Read({KIND_OWN_MODEL: (_built(rows, build, "own model offer"), total)})


def _schedule_offers(d: Any) -> Read:
    """19-b: the offers to run a repeated task by itself that wait."""
    from ..scheduling import offers as O

    rows, total = _pending(d.platform.engine, O.ScheduleOfferRecord, O.ScheduleOfferRecord.status == O.WAITING)
    build = lambda r: offer_item(O.offer_view(d.platform, r))  # noqa: E731
    return Read({KIND_SCHEDULE_OFFER: (_built(rows, build, "schedule offer"), total)})


def _coach(d: Any) -> Read:
    from ..coach.engine import proposal_view
    from ..coach.models import PENDING, CoachProposalRecord as R

    if getattr(d.platform, "coach", None) is None:
        return Read()
    on = bool(getattr(getattr(d.platform, "config", None), "team_notes", True))
    engine = d.platform.engine
    edits, n_edits = _pending(engine, R, R.status == PENDING, R.kind != "team_note")
    habits, n_habits = _pending(engine, R, R.status == PENDING, R.kind == "team_note")
    build = lambda r: coach_item(proposal_view(r), team_notes_on=on)  # noqa: E731
    return Read({
        KIND_COACH: (_built(edits, build, "coach"), n_edits),
        KIND_HABIT: (_built(habits, build, "habit"), n_habits),
    })


def _library(d: Any) -> Read:
    from ..harness import library as lib
    from ..harness.library_models import PROPOSED, HarnessLibraryRecord as R

    engine = d.platform.engine
    lessons, n_lessons = _pending(engine, R, R.status == PROPOSED, R.kind != "layer_edit")
    edits, n_edits = _pending(engine, R, R.status == PROPOSED, R.kind == "layer_edit")
    build = lambda r: library_item(lib.row_view(r), lib._folder_name(r.folder))  # noqa: E731
    return Read({
        KIND_LESSON: (_built(lessons, build, "lesson"), n_lessons),
        KIND_SESSION_EDIT: (_built(edits, build, "session edit"), n_edits),
    })


def _memory(d: Any) -> Read:
    from ..daemon.routes.memory_review import suggestion_view
    from ..memory.proposals import MemoryProposalRecord as R, MemoryProposalStore

    store = getattr(d, "memory_proposals", None)
    if store is None:
        store = MemoryProposalStore(
            d.platform.engine, ltm=getattr(d.platform, "ltm", None),
            home=getattr(getattr(d.platform, "config", None), "home", None),
        )
    rows, total = _pending(d.platform.engine, R, R.status == "pending")
    return Read({KIND_MEMORY: (_built(rows, lambda r: memory_item(suggestion_view(store, r)), "memory"), total)})


def _tools(d: Any) -> Read:
    from ..capability.models import PENDING, CapabilityProposalRecord as R
    from ..capability.store import CapabilityProposalStore, proposal_view

    store = getattr(d, "capability_proposals", None) or getattr(d.platform, "capabilities", None)
    if store is None:
        store = CapabilityProposalStore(d.platform.engine, platform=d.platform)
    rows, total = _pending(d.platform.engine, R, R.status == PENDING)
    return Read({KIND_TOOL: (_built(rows, lambda r: tool_item(proposal_view(r, store)), "tool"), total)})


def _wants(d: Any) -> Read:
    from ..motivation.models import ProposalRecord as R

    if getattr(d.platform, "intent", None) is None:
        return Read()
    config = getattr(d.platform, "config", None)
    stopped = bool(getattr(config, "autonomy_kill_switch", False))
    self_dev = bool(getattr(config, "self_dev_enabled", False))
    # 03-a: a suggestion from the record is its own kind (``_noticed``).
    where = [R.status == "pending", R.source != "notice"]
    # Next leaps 21-a (ON PURPOSE, build-out plan R3.32: "the wants item no
    # longer shows tool-failure tasks"): a tool-failure task the scan wrote
    # before 21-a (its Approve started a run at once) is left out of the list
    # whether Self-development is on or off, never declined, counted and
    # named in its own line; the same failures now make a fix to Iron Jarvis
    # itself (``improve/self_fix``).
    from sqlalchemy import and_

    old_fix = and_(R.source == "event", R.action_json.like(MAINTAINER_ACTION),  # type: ignore[union-attr]
                   R.title.like(TOOL_FAILURE_TITLE))  # type: ignore[attr-defined]
    _old, old_fixes = _pending(d.platform.engine, R, *where, old_fix)
    where.append(~old_fix)
    hidden = 0
    if not self_dev_available(config):
        # Problem reports, Phase 1: a "fix Iron Jarvis's own code" task can
        # never run here (Self-development off, or no checkout: every
        # installed app). It is not declined for the owner: it is left out
        # of the list, counted, and named in one line (``hidden``); turning
        # Self-development on shows it again.
        maintainer = R.action_json.like(MAINTAINER_ACTION)  # type: ignore[union-attr]
        _rows, hidden = _pending(d.platform.engine, R, *where, maintainer)
        where.append(~maintainer)
    rows, total = _pending(d.platform.engine, R, *where)
    build = lambda r: wants_item(r, stopped=stopped, self_dev_on=self_dev)  # noqa: E731
    read = Read({KIND_WANTS: (_built(rows, build, "wants"), total)})
    if hidden:
        read.hidden = {KIND_WANTS: int(hidden)}
    if old_fixes:
        read.hidden_lines = ((KIND_WANTS, int(old_fixes), tool_failure_hidden_words(int(old_fixes))),)
    return read


def notice_offer_item(view: dict[str, Any]) -> dict[str, Any]:
    """03-c: the ONE offer of a mail or calendar switch (D-03.4), while it was
    never answered and its connection exists (``notices.offer_views``). Turn
    it on / Not now press its own routes, which change the setting through
    the settings writer (one ledger row, with Undo)."""
    which = str(view.get("which") or "")
    return item(
        KIND_NOTICE_OFFER, which, title=str(view.get("title") or ""), why=str(view.get("why") or ""),
        evidence=[str(e) for e in view.get("evidence") or []],
        accept=action("Turn it on", f"/notices/{_seg(which)}/on", note=str(view.get("on_note") or "")),
        decline=action("Not now", f"/notices/{_seg(which)}/decline", note=str(view.get("no_note") or "")),
        home=f"/settings?focus={_seg(view.get('setting') or '')}",
        # 03-c review: a Yes from chat is a settings change, through the
        # settings tool that asks every time (``inbox/tools`` refuses the
        # route's press and names the setting).
        extra={"setting": str(view.get("setting") or "")},
    )


def _notice_offers(d: Any) -> Read:
    """03-c: the offers of the mail's and the calendar's switch (a look at
    the destinations and the vault; no network, no model)."""
    from ..motivation import notices as N

    views = N.offer_views(d.platform)
    return Read({KIND_NOTICE_OFFER: ([notice_offer_item(v) for v in views], len(views))})


def _noticed(d: Any) -> Read:
    """03-a: the suggestions Iron Jarvis made from its own record that wait."""
    from ..motivation.models import ProposalRecord as R

    if getattr(d.platform, "intent", None) is None:
        return Read()
    from ..motivation import notices as N

    stopped = bool(getattr(getattr(d.platform, "config", None), "autonomy_kill_switch", False))
    # 03-a review: a kind switched off is never listed, even before the
    # settings writer (or the 4-hourly pass) has taken its rows off the list.
    on = [k for k in N.KINDS if N.kind_on(d.platform, k)]
    if not on:
        return Read({KIND_NOTICED: ([], 0)})
    rows, total = _pending(d.platform.engine, R, R.status == "pending", R.source == "notice",
                           R.kind.in_(on))  # type: ignore[attr-defined]
    if len({r.kind for r in rows}) > 1:
        # 03-d: the kinds the owner says Yes to come first (newest first
        # inside a kind, as before). Chat's suggestion_list reads this list.
        from ..motivation.notice_learning import by_rank, rank

        rows = by_rank(rows, rank(d.platform.engine), lambda r: r.kind)
    return Read({KIND_NOTICED: (_built(rows, lambda r: noticed_item(r, stopped=stopped), "noticed"), total)})


def stopped_kinds(d: Any) -> list[dict[str, Any]]:
    """03-d: "Kinds you stopped" under the suggestions noticed in the work:
    each kind whose own switch is off (``notice_learning.stopped_kinds``),
    with "Suggest again", its OWN route (``/notices/kinds/{kind}/on``, the
    one settings writer, with Undo). They wait for nothing, so no count
    holds them. Never raises (a list that cannot be read is not shown)."""
    from ..motivation import notice_learning as L

    try:
        kinds = L.stopped_kinds(d.platform)
    except Exception:  # noqa: BLE001 — a line, never a lost page
        log.warning("improvements inbox: the kinds you stopped could not be read", exc_info=True)
        return []
    out = []
    for k in kinds:
        note = L.AGAIN_NOTE.format(words=k["words"])
        if k.get("reads"):
            note = f"{note} {k['reads']}"
        out.append({
            "kind": k["kind"], "about": NOTICED_ABOUT.get(k["kind"], k["words"]), "setting": k["setting"],
            "again": action(L.SUGGEST_AGAIN, f"/notices/kinds/{_seg(k['kind'])}/on", note=note),
        })
    return out


class _GrantsOnce:
    """The grants store, read once per goal (the offer rules ask three times)."""

    def __init__(self, grants: Any) -> None:
        self._grants = grants
        self._seen: dict[tuple[Any, ...], Any] = {}

    def list(self, *key: Any) -> Any:
        if key not in self._seen:
            self._seen[key] = self._grants.list(*key)
        return self._seen[key]


def _goals_with_asks(engine: Any) -> tuple[list[Any], bool]:
    """The goals that have ever asked for an approval (only those can have an
    offer), at most :data:`GOALS_MAX`, and whether there were more. RAISES
    when it cannot be read."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.events import EventType
    from ..core.models import EventRecord
    from ..core.models import Session as SessionRow
    from ..goals.engine import _goal_origin
    from ..goals.models import GoalContractRecord as G

    prefix = _goal_origin("")
    asked = select(EventRecord.session_id).where(EventRecord.type == EventType.APPROVAL_REQUESTED)
    with session_scope(engine) as db:
        origins = list(db.exec(
            select(SessionRow.origin).where(SessionRow.origin.like(f"{prefix}%"))  # type: ignore[union-attr]
            .where(SessionRow.id.in_(asked)).distinct().limit(GOALS_MAX + 1)  # type: ignore[attr-defined]
        ))
        ids = [str(o)[len(prefix):] for o in origins if o][:GOALS_MAX]
        goals = list(db.exec(
            select(G).where(G.id.in_(ids)).order_by(G.created_at.desc(), G.id)  # type: ignore[attr-defined]
        )) if ids else []
    return goals, len(origins) > GOALS_MAX


REPORT_SEND = "Send to the Iron Jarvis team"
REPORT_SEND_NOTE = (
    "Opens a ready-made report on GitHub in your browser. You read it and press Submit there, with "
    "your own GitHub account; nothing is sent until you do. No account? Copy report gives you the same "
    "text to pass on."
)
REPORT_DISMISS = "Not now"
REPORT_DISMISS_NOTE = "Iron Jarvis won't show this again unless it keeps happening."
#: The card's title by kind (the tool by its own name).
REPORT_TITLES = {
    "harness": "Something is broken inside {name}",
    "missing": "{Name} was asked for something it does not support yet",
    "model": "Models keep calling {name} the wrong way",
}


def report_item(row: Any) -> dict[str, Any]:
    """Problem reports 2c: ONE problem Iron Jarvis could send to its team
    (``improve/problem_cards``). ``extra.preview`` is the report word for word
    (everything that would be sent) and ``extra.copy`` the same text with the
    link, for someone with no GitHub account. Send opens the GitHub page for
    the user to submit; Not now hides it until it keeps happening."""
    from ..improve import problem_cards as C
    from ..improve import problem_report as PR
    from ..improvement.engine import _tool_name

    report = C.report_of(row)
    name = _tool_name(report.tool)
    title = REPORT_TITLES[report.kind].format(name=f"“{name}”", Name=f"“{name}”")
    fixed_in = str(getattr(row, "fixed_in", "") or "")
    since = (f"It still happens after the fix in v{fixed_in}: seen {_plural(report.count, 'time')} since then. "
             if fixed_in else f"Seen {_plural(report.count, 'time')} in the last {_plural(report.days, 'day')}. ")
    why = (
        since + "You can send it to the "
        "Iron Jarvis team so it gets fixed for everyone. The report below is everything that would be sent: "
        "no text, file names or paths from this PC."
    )
    fp = report.fingerprint
    return item(
        KIND_REPORT, fp, title=title, why=why, created_at=getattr(row, "created_at", None),
        accept=action(REPORT_SEND, f"/problem-reports/{_seg(fp)}/send", note=REPORT_SEND_NOTE),
        decline=action(REPORT_DISMISS, f"/problem-reports/{_seg(fp)}/dismiss", note=REPORT_DISMISS_NOTE),
        extra={"preview": report.text(), "copy": PR.copy_text(report), "fingerprint": fp,
               "page_only_accept": True},
    )


def fixed_words(news: dict[str, Any], *, now: datetime | None = None) -> str:
    """Phase 3: "The problem you sent on 29 November (“read document”) is
    fixed in v1.620.0." Read from the record only."""
    from ..improve.metrics import day_words
    from ..improvement.engine import _tool_name

    day = day_words(news.get("sent_at"), now)
    on = f" on {day}" if day else ""
    return f"The problem you sent{on} (“{_tool_name(str(news.get('tool') or ''))}”) is fixed in v{news.get('fixed_in')}."


def fixed_lines(d: Any) -> list[dict[str, str]]:
    """Phase 3: ``[{fingerprint, words}]`` for the problems this user sent that
    this version fixes, not yet told. Reading changes nothing: the page marks
    them told through ``POST /problem-reports/fixed/seen``. Never raises (a
    line that cannot be read is simply not shown; nothing waits on it)."""
    from ..improve import problem_cards as C

    try:
        return [{"fingerprint": n["fingerprint"], "words": fixed_words(n)} for n in C.fixed_news(d.platform.engine)]
    except Exception:  # noqa: BLE001
        log.warning("improvements inbox: fixed problems could not be read", exc_info=True)
        return []


def _reports(d: Any) -> Read:
    """Problem reports 2c: the problems waiting to be sent or set aside
    (``problem_cards.waiting``, which RAISES when its table cannot be read)."""
    from ..improve import problem_cards as C

    rows, total = C.waiting(d.platform.engine)
    return Read({KIND_REPORT: (_built(rows, report_item, "report"), total)})


def self_fix_item(view: dict[str, Any], gate: Any) -> dict[str, Any]:
    """Next leaps 21-a and 21-b: ONE fix to Iron Jarvis's own code, with its
    evidence (``improve/self_fix.view``) and the gate read once for the list
    (``self_fix.gate``). Each press is the fix's OWN route:

    * waiting (or failed before any session was made): Fix it tonight,
      ``blocked`` with the gate's ONE sentence before the press, else two
      presses with what it does, spends and sends (:data:`~iron_jarvis.
      improve.self_fix.FIX_SAYS`); Not now; "Copy the report"
      (``extra.report_path``). The
      home link is the page that changes the gate, by name.
    * queued / running: no answer (it waits for nothing: ``extra.
      waits_for_nothing``, never counted), its words, and Tonight's list or
      its coding session.
    * ready / failed with its session: Review the change (the session, its
      Changes pane), Keep the branch, Throw it away (two presses); the words
      read from its record, and that the fix reaches the app only after a
      new version is built from the folder and installed."""
    from ..improve import self_fix as SF

    fid = str(view.get("id") or "")
    status = str(view.get("status") or "waiting")
    thread = str(view.get("thread_id") or "")
    words = str(view.get("state_words") or "")
    versions = SF.versions_words(getattr(gate, "folder", None))
    base_extra = {"report_path": f"/self-fixes/{_seg(fid)}/report", "copy_label": SF.COPY_LABEL,
                  "source": str(view.get("source") or ""), "gate": str(getattr(gate, "code", "") or ""),
                  "status": status}
    common = {"title": str(view.get("title") or "A fix to Iron Jarvis itself"),
              "evidence": list(view.get("evidence") or []), "created_at": view.get("created_at")}
    if status in ("queued", "running"):
        home, label = (("/chat?view=code&session=" + _seg(thread), SF.OPEN_SESSION_LABEL) if thread
                       else ("/chat?view=code", SF.OPEN_TONIGHT_LABEL))
        return item(KIND_SELF_FIX, fid, why=words, home=home, home_label=label,
                    extra={**base_extra, "waits_for_nothing": True}, **common)
    if status in ("ready", "failed") and thread:
        # 21-b review (the plan's Risk): the branch's age and both versions
        # stay on the item while it waits for Keep or Throw it away.
        age = SF.branch_words(view.get("facts") if isinstance(view.get("facts"), dict) else {})
        return item(
            KIND_SELF_FIX, fid, why=" ".join(w for w in (words, age, versions, SF.REACHES_YOUR_APP) if w),
            accept=action(SF.KEEP_LABEL, f"/self-fixes/{_seg(fid)}/keep", note=SF.KEEP_NOTE)
            if str(view.get("commit_sha") or "") else None,
            decline=action(SF.THROW_LABEL, f"/self-fixes/{_seg(fid)}/throw-away", note=SF.THROW_NOTE,
                           confirm=True),
            home="/chat?view=code&session=" + _seg(thread), home_label=SF.REVIEW_LABEL,
            extra={**base_extra, "review": True, "branch": str(view.get("branch") or "")}, **common,
        )
    door = getattr(gate, "door", None)
    blocked = str(getattr(gate, "words", "") or "")
    if getattr(gate, "code", "") != SF.OPEN and not blocked:
        blocked = SF.GATE_FAULT  # never an open press on a gate that said nothing
    return item(
        KIND_SELF_FIX, fid, why=" ".join(w for w in (
            words, SF.WHY_MISSING if str(view.get("source") or "") == SF.SOURCE_MISSING else SF.WHY, versions) if w),
        accept=action(SF.FIX_LABEL, f"/self-fixes/{_seg(fid)}/queue", note=SF.FIX_SAYS, confirm=True,
                      blocked=blocked),
        decline=action(SF.NOT_NOW_LABEL, f"/self-fixes/{_seg(fid)}/decline", note=SF.NOT_NOW_NOTE),
        home=door[0] if door else "", home_label=door[1] if door else "",
        extra=base_extra, **common,
    )


def _self_fixes(d: Any) -> Read:
    """21-a: the fixes to Iron Jarvis itself that wait (``self_fix.waiting``,
    which RAISES when its table cannot be read; 21-b: the list holds those
    queued, running, ready or failed too, and the count only those that wait
    for an answer). The gate is read once, and only when one is listed (a
    named folder's check runs git)."""
    from ..improve import self_fix as SF

    rows, total = SF.waiting(d.platform.engine)
    if not rows:
        return Read({KIND_SELF_FIX: ([], total)})
    gate = SF.gate(getattr(d.platform, "config", None), d.platform.engine)
    return Read({KIND_SELF_FIX: (_built(rows, lambda r: self_fix_item(SF.view(r), gate), "self fix"), total)})


def _missing(d: Any) -> Read:
    """20-a: the things the owner asked for that Iron Jarvis has no feature
    for, asked twice or more in 30 days (``misses.waiting``, which RAISES
    when its tables cannot be read: the kind is then named)."""
    from ..capability_search import misses as M

    views, total = M.waiting(d.platform.engine)
    if any(v.get("extensions") for v in views):
        # Next leaps 20-b: only the extensions the Directory still offers (one
        # connected since is no longer "an extension that can"), with the
        # address of each one's own Connect step. Read from the built-in list.
        from ..capability_search.extensions import still_offered

        for view in views:
            if view.get("extensions"):
                view["extensions"] = still_offered(d.platform, view["extensions"])
    return Read({KIND_MISSING: (_built(views, missing_item, "missing"), total)})


#: Next leaps 20-c: a kept note for the next version.
NOTED_COPY_LABEL = "Copy for the makers"
NOTED_WHY = (
    "Kept as a note for the next version on {day}. Show the note to read exactly what Copy for the makers "
    "copies: the request, how many times you asked and the words Iron Jarvis looked it up with, not your "
    "messages. You send it yourself: Iron Jarvis sends nothing."
)
NOTED_BUILD_STATE = "Its build is under Fixes to Iron Jarvis itself: {words}"
NOTED_BUILD_KEPT = "Its build was kept: the branch {branch} stays in your source folder."
NOTED_BUILD_KEPT_NO_BRANCH = "Its build was kept on a branch of its own in your source folder."
#: H-31: a kept note's title that names a client (or may name someone) is
#: walled as the note's ways are: the card and chat's list say this instead.
NOTED_WALLED_TITLE = "a request that may name someone (its words are left out, as in the note)"


def noted_item(view: dict[str, Any], gate: Any = None, fix: Any = None, *, buildable: str = "",
               now: datetime | None = None) -> dict[str, Any]:
    """20-c: ONE kept note ("Asked 3 times: send a fax") at the foot of
    Improvements. It waits for nothing (:data:`QUIET_KINDS`). "Copy for the
    makers" reads ``extra.note_path`` (``misses.note_text``: the request, its
    count and the lookup's own words, not the owner's messages). ``gate`` (read only
    when a source folder is named, ``self_fix.build_gate``) None: no Build it
    tonight at all. Else Build it tonight, two presses with what it does,
    spends and sends, ``blocked`` with the gate's sentence (or ``buildable``,
    the sentence for a note with nothing a coding model may be sent), unless
    its newest build ``fix`` is on the list or kept, whose state it says."""
    from ..improve import self_fix as SF
    from ..improve.metrics import day_words

    gid = str(view.get("id") or "")
    count = int(view.get("count") or 0)
    title = " ".join(str(view.get("title") or "").split()) or "something Iron Jarvis has no feature for"
    moment = now or datetime.now(timezone.utc).replace(tzinfo=None)
    day = day_words(view.get("decided_at"), moment) or "an earlier day"
    head = f"Asked {_plural(count, 'time')}: "
    why = [NOTED_WHY.format(day=day)]
    extra: dict[str, Any] = {"count": count, "note_path": f"/capability/misses/{_seg(gid)}/note-text",
                             "copy_label": NOTED_COPY_LABEL}
    if view.get("local_only"):
        extra.update(local_only=True, chat_title=head + MISSING_LOCAL_ONLY)
    accept = None
    status = str(getattr(fix, "status", "") or "") if fix is not None else ""
    if fix is not None and not SF.note_builds_again(fix):
        extra["fix_id"] = str(getattr(fix, "id", "") or "")
        if status == "kept":
            branch = str(getattr(fix, "branch", "") or "")
            said = NOTED_BUILD_KEPT.format(branch=branch) if branch else NOTED_BUILD_KEPT_NO_BRANCH
        else:
            state = SF.view(fix).get("state_words") or "it waits for your answer there."
            said = NOTED_BUILD_STATE.format(words=state)
        why.append(said)
        extra["build_words"] = said
    elif gate is not None:
        blocked = "" if getattr(gate, "code", "") == SF.OPEN else (str(getattr(gate, "words", "") or "")
                                                                   or SF.build_words(gate))
        accept = action(SF.BUILD_LABEL, f"/capability/misses/{_seg(gid)}/build", note=SF.BUILD_SAYS,
                        confirm=True, blocked=blocked or buildable)
    else:
        extra["no_build"] = SF.BUILD_NO_FOLDER
    return item(KIND_NOTED, gid, title=head + title, why=" ".join(why), created_at=view.get("decided_at"),
                accept=accept, extra=extra)


def _noted(d: Any) -> Read:
    """20-c: the kept notes (``misses.noted``, which RAISES when its table
    cannot be read: the kind is then named), each with its newest build. The
    gate is read once, and only when a note is listed AND a source folder is
    named (a named folder's check runs git)."""
    from ..capability_search import misses as M
    from ..improve import self_fix as SF

    engine = d.platform.engine
    views, total = M.noted(engine)
    if not views:
        return Read({KIND_NOTED: ([], 0)})
    fixes = SF.note_fixes(engine, [str(v.get("id") or "") for v in views])
    config = getattr(d.platform, "config", None)
    gate = None
    if str(getattr(config, "self_dev_root", "") or "").strip():
        gate = SF.build_gate(config, engine)
    tables: Any = None
    try:
        # H-31: read once for every note: each title is walled as its ways are.
        tables = M._client_tables(engine)
    except Exception:  # noqa: BLE001 — not checked: no build offered unchecked, no title shown
        log.warning("improvements inbox: the client list could not be read for the notes", exc_info=True)
        tables = False

    def walled(view: dict[str, Any]) -> bool:
        if tables is False:
            return True  # unsure: the title stays out (fail closed)
        try:
            return M.walled_title(view.get("title"), tables)
        except Exception:  # noqa: BLE001 — unsure: the title stays out
            return True

    def build(view: dict[str, Any]) -> dict[str, Any]:
        gid = str(view.get("id") or "")
        fix = fixes.get(gid)
        if walled(view):
            view = {**view, "title": NOTED_WALLED_TITLE}
        buildable = ""
        if gate is not None and gate.code == SF.OPEN and SF.note_builds_again(fix):
            if tables is False:
                buildable = SF.BUILD_NOT_CHECKED
            else:
                try:
                    M.note_text(engine, gid, local_only_ok=False, tables=tables)
                except M.NothingToCopy:
                    buildable = SF.BUILD_NOTHING
                except Exception:  # noqa: BLE001 — never an open press over an unchecked note
                    buildable = SF.BUILD_NOT_CHECKED
        return noted_item(view, gate, fix, buildable=buildable)

    return Read({KIND_NOTED: (_built(views, build, "note"), total)})


def _went_wrong(d: Any) -> Read:
    """Release 6: the kinds of request that went wrong, listed with 2 or more
    in 30 days (``learned.waiting``, which RAISES when its tables cannot be
    read: the kind is then named)."""
    from ..capability_search import learned as L

    views, total = L.waiting(d.platform.engine)
    return Read({KIND_WENT_WRONG: (_built(views, went_wrong_item, "went wrong"), total)})


def _tool_titles(d: Any) -> dict[str, str]:
    """``{tool name: its plain words}`` from Iron Jarvis's own list (a read of
    the list it already keeps; {} when it cannot be read)."""
    try:
        from ..capability_search.route import catalog

        _text, by_id = catalog(d.platform)
        return {str(getattr(e, "tool", "") or i): " ".join(str(getattr(e, "title", "") or "").split())[:80]
                for i, e in by_id.items() if getattr(e, "kind", "") == "tool"}
    except Exception:  # noqa: BLE001 — the tool's own name stands in
        return {}


def _asked(d: Any) -> Read:
    """Release 6: the ways the user asked that did the job, newest first, and
    one Forget all (``learned.examples``, which RAISES when its table cannot
    be read). Listed, never waiting (:data:`QUIET_KINDS`)."""
    from ..capability_search import learned as L

    views, total = L.examples(d.platform.engine)
    if not views:
        return Read({KIND_ASKED: ([], 0)})
    titles = _tool_titles(d)
    rows = [asked_all_item(total)] + _built(views, lambda v: asked_item(v, titles), "asked")
    # The count is the ways kept; the Forget all line is not one of them.
    return Read({KIND_ASKED: (rows, total)})


def _unasked(d: Any) -> Read:
    from ..daemon.routes import goals as G

    if getattr(d.platform, "goal_engine", None) is None:
        return Read()
    engine = d.platform.engine
    store = getattr(d.platform, "grants", None)
    goals, more = _goals_with_asks(engine)
    out: list[dict[str, Any]] = []
    for goal in goals:
        rows = G.ask_rows_strict(engine, goal.id)
        if not rows:
            continue
        grants = _GrantsOnce(store) if store is not None else None
        stats = G._stats_from_rows(rows)
        hash_stats = G._hash_stats_from_rows(rows)
        for offer in G.exact_offers(goal, hash_stats, grants):
            out.append(unasked_item(goal, str(offer.get("tool") or ""), args_hash=str(offer.get("args_hash") or ""),
                                    label=str(offer.get("label") or ""), count=int(offer.get("count") or 0)))
        for tool in G.grant_offers(goal, stats, hash_stats, grants):
            out.append(unasked_item(goal, str(tool), count=int((stats.get(tool) or {}).get("asked", 0))))
    got = Read({KIND_UNASKED: (out[:PER_KIND], len(out))})
    if more:
        got.partial = (KIND_UNASKED,)
    return got


#: ``(the kinds a source answers for, the source)``.
SOURCES: tuple[tuple[tuple[str, ...], Source], ...] = (
    ((KIND_PREFERENCE,), _preferences),
    ((KIND_CLIENT,), _clients),
    ((KIND_MEANING,), _meaning),
    ((KIND_RUN_RECAPS,), _run_recaps),
    ((KIND_SKILL,), _skills),
    ((KIND_SCHEDULE_OFFER,), _schedule_offers),
    ((KIND_OWN_MODEL,), _own_models),
    ((KIND_COACH, KIND_HABIT), _coach),
    ((KIND_LESSON, KIND_SESSION_EDIT), _library),
    ((KIND_MEMORY,), _memory),
    ((KIND_TOOL,), _tools),
    ((KIND_MISSING,), _missing),
    ((KIND_WENT_WRONG,), _went_wrong),
    ((KIND_ASKED,), _asked),
    ((KIND_REPORT,), _reports),
    ((KIND_SELF_FIX,), _self_fixes),
    ((KIND_NOTICE_OFFER,), _notice_offers),
    ((KIND_NOTICED,), _noticed),
    ((KIND_WANTS,), _wants),
    ((KIND_UNASKED,), _unasked),
    # 20-c: last, as on the page (a store it cannot read is named last too).
    ((KIND_NOTED,), _noted),
)


def night_reasons(d: Any, items: list[dict[str, Any]]) -> None:
    """17-a: a suggestion the NIGHT REVIEW made says why it was made, on its
    own item: ``extra.night = {night, why}``, read from the night's record
    (``improve/night_review.reasons``). A read only: the inbox still decides
    nothing, and a record that cannot be read leaves the items as they are."""
    try:
        from ..improve.night_review import reasons

        index = reasons(d.platform.engine)
    except Exception:  # noqa: BLE001 — the reasons are a nicety, never a lost list
        log.debug("improvements inbox: the night review's reasons could not be read", exc_info=True)
        return
    for it in items:
        got = index.get((str(it.get("kind") or ""), str(it.get("ref") or "")))
        if got:
            it["extra"] = {**(it.get("extra") or {}), "night": dict(got)}


def collect(d: Any) -> dict[str, Any]:
    """Everything that is waiting, in one answer. BLOCKING; never raises.

    ``{items, groups: [{kind, label, count, shown}], total, unreadable:
    [{kind, label}], results: [...]}``. ``count`` is how many are really
    waiting for that kind; ``shown`` how many of them are in ``items``.
    ``unreadable`` names every kind that could not be read, or only in part.
    ``hidden`` (problem reports, Phase 1): ``[{kind, count, words}]``, the
    suggestions waiting that are left out on purpose and not counted (a "fix
    Iron Jarvis's own code" task where Self-development cannot run).
    ``results`` (18-a, :func:`change_results`): the results of changes the
    owner already accepted; they wait for nothing, so no count holds them.
    ``stopped_kinds`` (03-d, :func:`stopped_kinds`): the kinds of suggestion
    the owner stopped, each with Suggest again; never counted either."""
    got: dict[str, tuple[list[dict[str, Any]], int]] = {}
    unreadable: list[dict[str, str]] = []
    hidden: list[dict[str, Any]] = []
    for kinds, source in SOURCES:
        try:
            read = source(d)
            got.update(read)
            for k, n in (getattr(read, "hidden", None) or {}).items():
                hidden.append({"kind": k, "count": int(n), "words": self_dev_hidden_words(int(n))})
            for k, n, words in getattr(read, "hidden_lines", None) or ():
                hidden.append({"kind": k, "count": int(n), "words": str(words)})
            unreadable += [{"kind": k, "label": LABELS[k]} for k in getattr(read, "partial", ())]
        except Exception:  # noqa: BLE001 — one store never hides the others
            log.warning("improvements inbox: %s could not be read", "/".join(kinds), exc_info=True)
            unreadable += [{"kind": k, "label": LABELS[k]} for k in kinds]
    items: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    for kind, label in KINDS:
        rows, count = got.get(kind, ([], 0))
        if not count and not rows:
            # 21-b: a group whose items wait for nothing (a fix queued for
            # tonight) is still shown, with a count of 0.
            continue
        items += rows
        group = {"kind": kind, "label": label, "count": int(count), "shown": len(rows)}
        if kind in QUIET_KINDS:
            group["quiet"] = True  # release 6: listed, waits for nothing
        groups.append(group)
    night_reasons(d, items)
    return {
        "items": items,
        "groups": groups,
        "total": sum(g["count"] for g in groups if not g.get("quiet")),
        "unreadable": unreadable,
        "hidden": hidden,
        "fixed": fixed_lines(d),
        "results": change_results(d, unreadable),
        # 03-d: kinds of suggestion you stopped, each with Suggest again.
        "stopped_kinds": stopped_kinds(d),
    }


#: 18-a: the kind under which the results of accepted changes are named
#: when they cannot be read (never "no results").
RESULTS_KIND = "results"


def change_results(d: Any, unreadable: list[dict[str, str]]) -> list[dict[str, Any]]:
    """18-a: the results of the changes the owner accepted (``improve/
    results.page``: newest first, at most 30, each with its words built from
    its numbers). A READ of that module's own table: the inbox still
    decides nothing. When the table cannot be read it is named in
    ``unreadable`` and the list is empty; a record the LAST count could not
    read (an agent's work, a skill's uses, a working habit's record) is
    named there too, by its kind (``results.unreadable_labels``), so a
    result held back by it is never passed off as merely "not measured
    yet"."""
    from ..improve import results as R

    engine = d.platform.engine
    try:
        rows = R.page(engine)
    except Exception:  # noqa: BLE001 — named, never shown as "no results"
        log.warning("improvements inbox: the results of accepted changes could not be read", exc_info=True)
        unreadable.append({"kind": RESULTS_KIND, "label": R.LABEL})
        return []
    try:
        labels = R.unreadable_labels(R.last_check(engine))
    except Exception:  # noqa: BLE001 — the last count's own record: named the same way
        log.warning("improvements inbox: the last count of the results could not be read", exc_info=True)
        labels = [R.LABEL]
    for label in labels:
        unreadable.append({"kind": RESULTS_KIND, "label": label})
    return rows


__all__ = [
    "DETAIL_CHARS", "GOALS_MAX", "KINDS", "LABELS", "OPEN_LABEL", "PER_KIND", "RESULTS_KIND", "SOURCES", "Read",
    "action", "change_results",
    "client_item", "client_view", "coach_item", "collect", "detail_diff", "detail_text", "folder_label", "item",
    "library_item", "memory_effect", "missing_item", "missing_why", "night_reasons", "noticed_item", "offer_item",
    "stopped_kinds",
    "memory_item", "preference_item", "self_fix_item", "skill_item", "tool_item", "unasked_item", "wants_item",
    "asked_all_item", "asked_item", "went_wrong_item", "QUIET_KINDS", "KIND_NOTED", "noted_item",
]
