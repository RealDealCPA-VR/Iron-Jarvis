"""The night review from chat (17-b, build-out plan R3.22, idea 17).

``night_review_run``: "run the night review now". The review of the night
that last opened (``improve/night_review.review_pass`` with ``asked``: by
day, last night's; during the night window, tonight's) runs NOW when it has
not run yet (the PC slept through the window, the review is off, or the PC
was busy all night), outside the night window and whatever the setting
says, through the same suggestion makers and the same budget
(``improve/budget.may_spend``: a plan, this PC or the owner's network, never
pay per use, never an account at 70% of a window, the night's cap of
requests). It waits while OTHER work runs (the reply or run that asks is not
counted) and under Emergency stop. It never reviews a day that has not
ended: today's work is tonight's review's.

* A card EVERY time it would run (:meth:`NightReviewRunTool.spend_check`:
  ask, once only, attended only, its cost in words), so the POST lane (no
  card) and an unattended door refuse it in words, and "Don't ask" does not
  skip it. When that night's review already ran (or was skipped) nothing
  would run or spend, so there is no card: the answer lists what it found.
  A call that was cleared without a card never runs a pass (a new night
  that began between the check and the call is refused in words).
* Kept away from a low-trust run (``core/trust.LOW_TRUST_DENY``), and so
  from a task another computer sent (its run is low trust, and the tool is
  not on ``REMOTE_RUN_KEEP``).
* The answer says what it made and why, from the night's own record (a
  suggestion's reason can hold an agent's or a skill's name and a task's
  words: fenced as outside text). A night it finishes is marked told: the
  owner read the answer where they asked, so no bell row, no chat line and no
  phone message follow. One it STOPPED carries on when it is asked again
  (outside the window the loop neither ends nor rings it; inside it the loop
  carries it on by itself).

"What did you find last night?" is ``suggestion_list`` with
``from_last_night`` (``inbox/tools``).
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

RUN = "night_review_run"
#: Where every suggestion is answered.
HREF = "/improvements"

NO_WINDOW = "Iron Jarvis can only run the night review while its window is running."
ALREADY = "Last night's review already ran"
SKIPPED_ALREADY = "Last night's review was skipped"
NOT_RUN = "The night review did not run now"
#: A call cleared without a card (that night had run) found a NEW night to
#: run when it came: it runs nothing without the card.
NEW_NIGHT = "A new night began while you asked, so the night review did not run. Ask again to run it."
#: How many cleared-without-a-card calls are remembered (one per message).
_FREE_KEEP = 32


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def card_words(platform: Any) -> str:
    """The card's sentence: what it does and what it may spend."""
    from .budget import cap_of

    cap = cap_of(getattr(platform, "config", None))
    return (
        f"Run the night review now: up to {cap} request{'' if cap == 1 else 's'} on your plan, this PC or "
        "your network (never pay per use). Its suggestions wait on Improvements."
    )


def _night_now(platform: Any) -> tuple[str, str, str]:
    """``(night, state, skipped_why)`` of the night an asked pass would run
    now (:func:`night_review.night_of`, the night that last opened). BLOCKING;
    raises when the record cannot be read."""
    from ..core.db import session_scope
    from . import night_review as NR
    from .models import NightReviewRecord

    night = NR.night_of(platform.config, NR.now_local())
    with session_scope(platform.engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is None:
            return night, "", ""
        return night, str(row.state), str(row.skipped_why or "")


def _ran(state: str) -> bool:
    from .models import DONE, SKIPPED

    return state in (DONE, SKIPPED)


def _made_of(engine: Any, night: str) -> list[dict[str, Any]]:
    """The night's suggestions, with why each was made. BLOCKING."""
    from ..core.db import session_scope
    from .models import NightReviewRecord

    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        text = row.made_json if row is not None else "[]"
    try:
        got = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [g for g in got if isinstance(g, dict)] if isinstance(got, list) else []


def _whys(made: list[dict[str, Any]]) -> list[str]:
    return [f"- {str(m.get('why') or '').strip()}" for m in made if str(m.get("why") or "").strip()]


def _filter_made(
    engine: Any,
    made: list[dict[str, Any]],
    *,
    ltm: Any = None,
) -> tuple[list[dict[str, Any]], int]:
    """C10-A10 (P1): Filter ``NightReviewRecord.made_json`` entries through the
    active Client Wall and Local-only egress rules so cross-client or Local-only
    task summaries never leak via ``night_review_run``.

    Returns ``(allowed_items, withheld_count)``. BLOCKING; fails closed when
    ``not turn.ok`` or the client map / source records cannot be checked.
    """
    items = list(made or [])
    if not items:
        return [], 0
    try:
        from ..providers import egress as _egress
        from ..workmap.clients import store as _cstore
        from ..workmap.clients import wall as _wall

        if _wall.on_owner_screen():
            return items, 0
        turn = _wall.current()
        if not getattr(turn, "ok", True):
            return [], len(items)
        if getattr(turn, "outside", False):
            turn, cmap = _wall.outside_and_map(engine)
        else:
            cmap = _wall.map_for(turn, _cstore.load_wall_map(engine))
        if not getattr(turn, "ok", True) or not isinstance(cmap, _cstore.ClientMap):
            return [], len(items)
        try:
            enforce_lo = bool(getattr(turn, "outside", False)) or (
                not bool(_egress.may_recall_local_only_chats())
            )
        except Exception:  # noqa: BLE001 — fail closed
            enforce_lo = True
        kept_home: "frozenset[str] | None" = None
        if enforce_lo and engine is not None:
            try:
                kept_home = _egress.local_only_thread_ids(engine)
            except Exception:  # noqa: BLE001 — fail closed
                kept_home = None
    except Exception:  # noqa: BLE001 — fail closed on unreadable wall
        return [], len(items)

    strict_wall = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
    )
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )

    def _text_ok(text: str) -> bool:
        full = str(text or "")
        if not full.strip():
            return True
        if not _wall.may_tell(turn, cmap, folder="", title="", snippet=full[:3500]):
            return False
        if len(full) > 3500:
            pos = 3300
            while pos < len(full):
                if not _wall.may_tell(
                    turn, cmap, folder="", title="", snippet=full[pos : pos + 3500]
                ):
                    return False
                pos += 3300
        return True

    def _owner_ok(raw_owner: Any) -> bool:
        val = str(raw_owner or "").strip()
        if not val:
            return True
        if val == "?":
            return not (strict_wall or has_clients)
        if val.startswith("client:"):
            cids = [c.strip() for c in val[len("client:") :].split(",") if c.strip()]
            if not cids:
                return not (strict_wall or has_clients)
            if getattr(turn, "outside", False):
                return False
            turn_owner = getattr(turn, "owner", None)
            if turn_owner is None:
                return False
            return all(cid == str(turn_owner) for cid in cids)
        return _text_ok(val)

    def _check_thread_ids(raw_tids: list[str]) -> bool:
        tids = list(dict.fromkeys(str(t).strip() for t in raw_tids if str(t).strip()))
        if not tids:
            return True
        if enforce_lo and (kept_home is None or any(t in kept_home for t in tids)):
            return False
        if engine is None:
            return not (enforce_lo or strict_wall)
        verdicts = _wall.tell_passages(
            engine, turn, [(_wall.PASSAGE_CHAT, t, "", "") for t in tids]
        )
        if verdicts is None or len(verdicts) != len(tids) or not all(verdicts):
            return False
        return True

    def _check_session_ids(raw_sids: list[str]) -> bool:
        sids = list(dict.fromkeys(str(s).strip() for s in raw_sids if str(s).strip()))
        if not sids:
            return True
        if engine is None:
            return not (enforce_lo or strict_wall)
        verdicts = _wall.tell_passages(
            engine, turn, [(_wall.PASSAGE_RUN, s, "", "") for s in sids]
        )
        if verdicts is None or len(verdicts) != len(sids) or not all(verdicts):
            return False
        from ..agents.orchestrator import session_local_only
        from ..core.db import session_scope
        from ..core.models import Session as _Session
        from ..goals.goal_list import shown_task_of

        with session_scope(engine) as db:
            for sid in sids:
                sess = db.get(_Session, sid)
                if sess is None:
                    if enforce_lo or strict_wall:
                        return False
                    continue
                if enforce_lo and session_local_only(sess):
                    return False
                ws = str(getattr(sess, "workspace_path", "") or "").strip()
                if ws and not _wall.may_tell(turn, cmap, folder=ws):
                    return False
                stask = shown_task_of(sess)
                if stask and not _text_ok(stask):
                    return False
        return True

    def _check_evidence(ev: Any) -> bool:
        if ev is None:
            return True
        if isinstance(ev, str):
            return _text_ok(ev)
        if isinstance(ev, (list, tuple)):
            for el in ev:
                if not _check_evidence(el):
                    return False
            return True
        if not isinstance(ev, dict):
            return True
        if enforce_lo and bool(ev.get("local_only")):
            return False
        if not _owner_ok(ev.get("owner")):
            return False
        client_tag = str(ev.get("client") or "").strip()
        if client_tag:
            if getattr(turn, "outside", False):
                return False
            turn_owner = getattr(turn, "owner", None)
            if turn_owner is None or str(turn_owner) != client_tag:
                return False
        for fkey in ("folder", "workspace", "workspace_path", "cwd", "dir"):
            fval = str(ev.get(fkey) or "").strip()
            if fval and not _wall.may_tell(turn, cmap, folder=fval):
                return False
        for fval in ev.get("folders") or []:
            fs = str(fval or "").strip()
            if fs and not _wall.may_tell(turn, cmap, folder=fs):
                return False
        for tkey in ("quote", "words", "title", "rationale", "category", "reason", "agent", "skill_name", "outside"):
            tval = str(ev.get(tkey) or "").strip()
            if tval and not _text_ok(tval):
                return False

        tids: list[str] = []
        for tk in ("thread_id", "thread"):
            tv = str(ev.get(tk) or "").strip()
            if tv:
                tids.append(tv)
        for tk in ("thread_ids", "threads"):
            seq = ev.get(tk)
            if isinstance(seq, (list, tuple)):
                tids.extend(str(x).strip() for x in seq if str(x).strip())

        sids: list[str] = []
        for sk in ("session_id", "run", "run_id"):
            sv = str(ev.get(sk) or "").strip()
            if sv:
                sids.append(sv)
        for sk in ("session_ids", "sessions"):
            seq = ev.get(sk)
            if isinstance(seq, (list, tuple)):
                sids.extend(str(x).strip() for x in seq if str(x).strip())

        # Handle unit-style {"source": "chat"|"run"|"session", "ref": "<id>"}.
        u_ref = str(ev.get("ref") or "").strip()
        if u_ref:
            u_src = str(ev.get("source") or "").strip().lower()
            if u_src in ("chat", "thread"):
                tids.append(u_ref)
            elif u_src in ("run", "session"):
                sids.append(u_ref)

        if tids and not _check_thread_ids(tids):
            return False
        if sids and not _check_session_ids(sids):
            return False

        # CoachProposalRecord clusters: {"category", "count", "evidence": [...], "weight"}
        # where each item in "evidence" may be a dict {"session_id", "quote"} OR a
        # tuple/list [session_id, ...].
        cluster_ev = ev.get("evidence")
        if isinstance(cluster_ev, (list, tuple)):
            for citem in cluster_ev:
                if isinstance(citem, dict):
                    if not _check_evidence(citem):
                        return False
                elif isinstance(citem, (list, tuple)):
                    if citem:
                        first_id = str(citem[0] or "").strip()
                        if first_id and not _check_session_ids([first_id]):
                            return False
                    for part in citem:
                        if isinstance(part, str) and part.strip() and not _text_ok(part):
                            return False
                        elif isinstance(part, (dict, list, tuple)):
                            if not _check_evidence(part):
                                return False
                elif isinstance(citem, str) and citem.strip():
                    if not _text_ok(citem):
                        return False

        for nested_key in ("units", "taught"):
            nested = ev.get(nested_key)
            if nested is not None and not _check_evidence(nested):
                return False
        return True

    def _parse_and_check_ev(raw: str) -> bool:
        if not raw or not raw.strip():
            return True
        try:
            ev = json.loads(raw)
        except (TypeError, ValueError):
            return False
        return _check_evidence(ev)

    def _item_ok(item: dict[str, Any]) -> bool:
        try:
            why = str(item.get("why") or "").strip()
            if why and not _text_ok(why):
                return False
            kind = str(item.get("kind") or "").strip().lower()
            ref = str(item.get("ref") or "").strip()
            if engine is None or not ref:
                return True
            from ..core.db import session_scope

            if kind in ("skill", "skill_refine", "repeat", "taught"):
                from ..goals.goal_list import shown_task
                from ..skills.learning_models import SkillCandidateRecord, SkillProposalRecord

                with session_scope(engine) as db:
                    prop = db.get(SkillProposalRecord, ref)
                    cand = db.get(SkillCandidateRecord, ref)
                    prop_data = (
                        (
                            str(getattr(prop, "skill_name", "") or ""),
                            str(getattr(prop, "description", "") or ""),
                            str(getattr(prop, "body_md", "") or ""),
                            str(getattr(prop, "source", "") or "").strip().lower(),
                            str(getattr(prop, "source_session_ids", "") or ""),
                            str(getattr(prop, "evidence_json", "") or ""),
                        )
                        if prop is not None
                        else None
                    )
                    cand_data = (
                        (
                            shown_task(cand.task or "", ""),
                            str(getattr(cand, "skill_name", "") or ""),
                            str(getattr(cand, "source", "") or "").strip().lower(),
                            str(getattr(cand, "session_id", "") or "").strip(),
                            str(getattr(cand, "evidence_json", "") or ""),
                        )
                        if cand is not None
                        else None
                    )
                if prop_data is None and cand_data is None:
                    return not (enforce_lo or strict_wall)
                if prop_data is not None:
                    p_skill, p_desc, p_body, p_src, p_sids_raw, p_ev_raw = prop_data
                    for txt in (p_skill, p_desc, p_body):
                        if txt and not _text_ok(txt):
                            return False
                    if p_sids_raw and p_sids_raw.strip():
                        try:
                            raw_ids = json.loads(p_sids_raw)
                        except (TypeError, ValueError):
                            return False
                        if isinstance(raw_ids, list):
                            ids_list = [str(x).strip() for x in raw_ids if str(x).strip()]
                            if ids_list:
                                if p_src == "chat":
                                    if not _check_thread_ids(ids_list):
                                        return False
                                elif not _check_session_ids(ids_list):
                                    return False
                    if not _parse_and_check_ev(p_ev_raw):
                        return False
                if cand_data is not None:
                    c_task, c_skill, c_src, c_sid, c_ev_raw = cand_data
                    if c_task and not _text_ok(c_task):
                        return False
                    if c_skill and not _text_ok(c_skill):
                        return False
                    if c_sid:
                        if c_src == "chat":
                            if not _check_thread_ids([c_sid]):
                                return False
                        elif not _check_session_ids([c_sid]):
                            return False
                    if not _parse_and_check_ev(c_ev_raw):
                        return False
            elif kind == "coach":
                from ..coach.models import CoachProposalRecord

                with session_scope(engine) as db:
                    rec = db.get(CoachProposalRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    rat = str(getattr(rec, "rationale", "") or "")
                    ag = str(getattr(rec, "agent", "") or "")
                    tgt = str(getattr(rec, "target", "") or "")
                    after = str(getattr(rec, "after", "") or "")
                    ev_raw = str(getattr(rec, "evidence_json", "") or "")
                for txt in (rat, ag, tgt, after):
                    if txt and not _text_ok(txt):
                        return False
                if not _parse_and_check_ev(ev_raw):
                    return False
            elif kind == "memory":
                from ..memory.proposals import MemoryProposalRecord

                with session_scope(engine) as db:
                    rec = db.get(MemoryProposalRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    base_name = str(getattr(rec, "base", "") or "").strip()
                    rat = str(getattr(rec, "rationale", "") or "")
                    act = str(getattr(rec, "suggested_action", "") or "")
                    refs_raw = str(getattr(rec, "refs_json", "") or "")
                    pay_raw = str(getattr(rec, "payload_json", "") or "")
                for txt in (base_name, rat, act, refs_raw, pay_raw):
                    if txt and not _text_ok(txt):
                        return False
                if base_name and ltm is not None:
                    try:
                        conn = ltm.get(base_name)
                    except Exception:  # noqa: BLE001 — fail closed on unreadable base
                        return False
                    if conn is None and strict_wall:
                        return False
                    base_dir = str(getattr(conn, "dir", "") or "").strip() if conn is not None else ""
                    if base_dir and not _wall.may_tell(turn, cmap, folder=base_dir):
                        return False
            elif kind in ("lesson", "session_edit"):
                from ..harness.library import HarnessLibraryRecord

                with session_scope(engine) as db:
                    rec = db.get(HarnessLibraryRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    l_folder = str(getattr(rec, "folder", "") or "").strip()
                    l_text = str(getattr(rec, "text", "") or "")
                    l_tid = str(getattr(rec, "thread_id", "") or "").strip()
                    l_ev = str(getattr(rec, "evidence_json", "") or "")
                if l_folder and not _wall.may_tell(turn, cmap, folder=l_folder):
                    return False
                if l_text and not _text_ok(l_text):
                    return False
                if l_tid and not _check_thread_ids([l_tid]):
                    return False
                if not _parse_and_check_ev(l_ev):
                    return False
            elif kind == "self_fix":
                from .models import SelfFixRecord

                with session_scope(engine) as db:
                    rec = db.get(SelfFixRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    sf_title = str(getattr(rec, "title", "") or "")
                    sf_report = str(getattr(rec, "report_md", "") or "")
                    sf_tid = str(getattr(rec, "thread_id", "") or "").strip()
                    sf_ev = str(getattr(rec, "evidence_json", "") or "")
                if sf_title and not _text_ok(sf_title):
                    return False
                if sf_report and not _text_ok(sf_report):
                    return False
                if sf_tid and not _check_thread_ids([sf_tid]):
                    return False
                if sf_ev and sf_ev.strip():
                    if not _parse_and_check_ev(sf_ev):
                        return False
            elif kind == "preference":
                from ..learning.models import LessonRecord
                from ..learning.preferences import told_lessons

                with session_scope(engine) as db:
                    rec = db.get(LessonRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    db.expunge(rec)
                with _wall.turn_scope(turn):
                    allowed = told_lessons(
                        engine,
                        [rec],
                        enforce_local_only=enforce_lo,
                        ignore_owner_screen=True,
                    )
                if not allowed:
                    return False
            elif kind == "schedule_offer":
                from ..scheduling.offers import ScheduleOfferRecord

                with session_scope(engine) as db:
                    rec = db.get(ScheduleOfferRecord, ref)
                    if rec is None:
                        return not (enforce_lo or strict_wall)
                    o_title = str(getattr(rec, "title", "") or "")
                    o_tid = str(getattr(rec, "chat_thread_id", "") or "").strip()
                    o_lo = bool(getattr(rec, "local_only", False))
                if enforce_lo and o_lo:
                    return False
                if o_title and not _text_ok(o_title):
                    return False
                if o_tid and not _check_thread_ids([o_tid]):
                    return False
            return True
        except Exception:  # noqa: BLE001 — fail closed on error
            return False

    shown: list[dict[str, Any]] = []
    withheld = 0
    for item in items:
        if _item_ok(item):
            shown.append(item)
        else:
            withheld += 1
    return shown, withheld


def _withheld_line(withheld: int) -> str:
    return (
        f"({withheld} other suggestion{'' if withheld == 1 else 's'} stay in Iron Jarvis "
        "for other folders or Local only work.)"
    )


def _again_words(platform: Any) -> str:
    """What happens to a night an asked pass stopped, said truly: inside the
    window, with the review on, the loop carries it on by itself; otherwise
    asking again carries it on, until the next night begins (the loop then
    ends it with what it ran)."""
    from ..harness import night as N
    from . import night_review as NR

    config = platform.config
    start = N.window_of(config)[0]
    again = f"Ask again when nothing else is running, before the next night begins at {start}, and it carries on."
    try:
        if NR.enabled(config) and N.window_open(config, NR.now_local()):
            return f"It carries on by itself tonight once nothing else is running. {again}"
    except Exception:  # noqa: BLE001 — the plain words hold either way
        pass
    return again


class NightReviewRunTool(Tool):
    name = RUN
    description = (
        "Run the night review now, when last night's review has not run (the PC slept through the night, "
        "it was busy, or the review is off). The night review normally runs by itself at night while the "
        "PC is idle: Iron Jarvis looks at what went wrong during the day before (agents that ran out of "
        "steps, tools that kept failing, skill drafts waiting) and leaves suggestions on the Improvements "
        "page for the user to accept or decline. Run now, it reviews that same day, only while nothing "
        "else is working, under the night review's own limit of model requests on the user's plan, this "
        "PC or their network (never pay per use); the user approves on a card every time it runs. It "
        "never reviews today's work early: that is tonight's review. When last night's review already ran "
        "it runs nothing, asks nothing, and says what that review found. To list what a review found, use "
        "suggestion_list with from_last_night true."
    )
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    # A suggestion's reason can hold a task's own words (a skill draft's).
    returns_untrusted_content = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform
        #: ``ToolContext.own_id`` (one per message) -> the night a call was
        #: cleared WITHOUT a card for (it had already run).
        self._free: "OrderedDict[str, str]" = OrderedDict()

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A card EVERY time it would run (it spends plan usage): Allow once
        only, never lifted by "Don't ask", and refused in words where nobody
        can be asked (an unattended door, the POST lane). When the night it
        would run already ran (or was skipped), nothing would run or spend:
        no card, and the call only says what that review found. A record
        that cannot be read asks (the card)."""
        card = SpendCheck(ask=True, once_only=True, attended_only=True, reason="night_review",
                          words=card_words(self.platform), cost_note="plan usage, up to the night's limit")
        try:
            night, state, _why = await asyncio.to_thread(_night_now, self.platform)
        except Exception:  # noqa: BLE001 — cannot tell: ask
            return card
        if not _ran(state):
            return card
        own = str(getattr(ctx, "own_id", "") or "")
        if own:
            self._free[own] = night
            self._free.move_to_end(own)
            while len(self._free) > _FREE_KEEP:
                self._free.popitem(last=False)
        return SpendCheck(ask=False, words=f"{ALREADY}: list what it found", cost_note="nothing (it already ran)")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import night_review as NR

        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NO_WINDOW)
        own = str(getattr(ctx, "own_id", "") or "")
        cleared_free = self._free.pop(own, None) if own else None
        try:
            night, state, why = await asyncio.to_thread(_night_now, self.platform)
        except Exception:  # noqa: BLE001 — the record could not be read
            return ToolResult(ok=False, error=NR_UNREADABLE, data={"door": HREF})
        if _ran(state):
            return await self._already(night, state, why)
        if cleared_free is not None:
            # Cleared without a card for a night that had run; a NEW night
            # began since. Never a pass (and a spend) without its card.
            return ToolResult(ok=False, error=NEW_NIGHT, data={"door": HREF})
        sid = str(getattr(ctx, "session_id", "") or "")
        # A chat reply runs as "chat" (or a coding session's "build:<id>"),
        # never a Session row; an agent run asks from its own session.
        reply = sid in ("", "chat") or sid.startswith("build:")
        asked = NR.Asked(session_id="" if reply else sid, reply=reply)
        try:
            out = await NR.review_pass(d, asked=asked)
        except Exception:  # noqa: BLE001 — the record could not be read
            return ToolResult(ok=False, error=f"{NR_UNREADABLE}", data={"door": HREF})
        out = out or {}
        night = str(out.get("night") or night)
        if out.get("skipped") == NR.SKIP_DONE:
            # It ran in the meantime (the loop finished it).
            _n, state, why = await asyncio.to_thread(_night_now, self.platform)
            return await self._already(night, state, why)
        if out.get("skipped"):
            return ToolResult(ok=False, error=f"{NOT_RUN}: {out['skipped']}.", data={"door": HREF})
        raw_made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
        made, withheld = await asyncio.to_thread(
            _filter_made,
            self.platform.engine,
            raw_made,
            ltm=getattr(self.platform, "ltm", None),
        )
        requests = int(out.get("requests") or 0)
        if out.get("stopped"):
            lines = [f"The night review ({night}) started and stopped before it finished: {out['stopped']}. "
                     f"So far: {_count(len(made))}, {requests} model request{'' if requests == 1 else 's'}. "
                     f"{_again_words(self.platform)}"]
        else:
            lines = [f"The night review ({night}) ran now: {_count(len(made))}, "
                     f"{requests} model request{'' if requests == 1 else 's'}."]
        lines += _whys(made)
        if withheld:
            lines.append(_withheld_line(withheld))
        if made or withheld:
            lines.append("They wait on the Improvements page for you to accept or decline.")
        data: dict[str, Any] = {
            "night": night, "made": len(made), "requests": requests, "ran": True,
            "stopped": str(out.get("stopped") or ""), "door": HREF,
        }
        if withheld:
            data["withheld"] = withheld
        return ToolResult(ok=True, output="\n".join(lines), data=data)

    async def _already(self, night: str, state: str, why: str) -> ToolResult:
        """That night's review already ran (or was skipped): what it found,
        and nothing run."""
        from . import night_review as NR
        from .models import SKIPPED

        raw_made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
        made, withheld = await asyncio.to_thread(
            _filter_made,
            self.platform.engine,
            raw_made,
            ltm=getattr(self.platform, "ltm", None),
        )
        if state == SKIPPED and why:
            head = f"{SKIPPED_ALREADY} ({night}): {why}."
        else:
            head = f"{ALREADY} ({night}): {_count(len(made))}." if night else f"{ALREADY}."
        lines = [head, *_whys(made)]
        if withheld:
            lines.append(_withheld_line(withheld))
        if made or withheld:
            lines.append("Those still waiting are on the Improvements page.")
        try:
            from ..harness import night as N

            config = self.platform.config
            if NR.enabled(config) and not N.window_open(config, NR.now_local()):
                lines.append("Today's work is reviewed tonight.")
        except Exception:  # noqa: BLE001 — a line that only adds
            pass
        data: dict[str, Any] = {"night": night, "made": len(made), "ran": False, "door": HREF}
        if withheld:
            data["withheld"] = withheld
        return ToolResult(ok=True, output="\n".join(lines), data=data)


NR_UNREADABLE = "The night review's record could not be read just now, so it did not run."


def _count(n: int) -> str:
    return f"{n} suggestion{'' if n == 1 else 's'}" if n else "no suggestions"


def night_review_tools(platform: Any) -> list[Tool]:
    return [NightReviewRunTool(platform)]


__all__ = ["NightReviewRunTool", "RUN", "card_words", "night_review_tools"]
