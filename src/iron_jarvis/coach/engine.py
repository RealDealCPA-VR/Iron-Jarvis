"""The reflection coach's engine (v1.297.0).

``report`` is pure: ledger signals for the agent's recent runs plus the
deterministic clusters. ``propose`` adds ONE router completion on top of that
report and mints a reviewable :class:`CoachProposalRecord` — or returns
``None`` with a plain ``reason`` (also kept on ``last_reason``) whenever the
honest answer is "not now": a builtin, fewer than three runs, no clusters, no
real model (the honest-mock rule — mock prose would be written into the
agent's own instructions and read back as authoritative on every later run),
or a signature that is already pending / was declined within 14 days.

The coach is a PLATFORM SERVICE. It never runs as the agent whose
instructions it reads, and it never coaches itself: there is no "self" here —
the target is always another record (``custom:<slug>``), nothing is written
until a person accepts, and ``accept`` goes through the ordinary registry
door so the revision is the same kind of edit the Agents page makes.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
from datetime import timedelta
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.events import EventType
from ..core.ids import utcnow
from .models import (
    ACCEPTED,
    DECLINE_SUPPRESS_DAYS,
    DECLINED,
    KIND_INSTRUCTIONS,
    KIND_TEAM_NOTE,
    PENDING,
    RATIONALE_CHARS,
    STALE,
    CoachProposalRecord,
)
from .signals import as_naive_utc, recent_runs, run_signals
from .taxonomy import CATEGORIES, Cluster, clusters

log = logging.getLogger("iron_jarvis.coach")

#: Fewer runs than this and there is no pattern to coach on.
MIN_RUNS = 3
#: The proposed text may grow by at most this fraction of ``before``.
MAX_GROWTH = 0.20
#: …or this many chars, whichever is larger — a 200-char instruction could
#: not take one added sentence under +20% alone.
MIN_GROWTH_CHARS = 160
#: Lines of the current instructions carrying one of these words are SAFETY
#: lines; a proposal that drops any of them is refused.
SAFETY_WORDS = ("never", "always")
#: Evidence quotes handed to the model per cluster.
QUOTES_PER_CLUSTER = 3
#: The model prompt's cap on the current instructions (chars).
PROMPT_INSTRUCTIONS_CHARS = 6000

REASON_BUILTIN = "the coach only coaches custom agents — a builtin's instructions are the app's"
REASON_UNKNOWN = "no such agent"
REASON_FEW_RUNS = "fewer than {n} runs to learn from"
REASON_NO_CLUSTERS = "nothing kept going wrong across the recent runs"
#: v1.357.0 (G76): the demo's one name (dashboard lib/demoWords DEMO_MODEL).
REASON_NO_MODEL = (
    "no real model is connected — the coach never writes instructions with the "
    "demo model"
)
REASON_PENDING = "already pending — a proposal for the same evidence is waiting for you"
REASON_DECLINED = "you declined a proposal for the same evidence recently — suppressed for {days} days"
REASON_ACCEPTED = "you already accepted a change for the same evidence — the coach waits {days} days for new runs"
REASON_NOTHING_SMALL = "the coach had nothing small enough to say"
REASON_MODEL_FAILED = "the model call failed"
#: 17-a: the account a pinned request names cannot be used now (Iron-Proxy
#: gave no reason of its own).
REASON_ACCOUNT = "its account cannot be used now"
#: v1.502.0 (north-star 2.3): the evidence quotes a Local only run and the
#: model that would read it runs off this network.
REASON_LOCAL_ONLY = (
    "some of these runs were Local only, and {name} runs off this network, so "
    "nothing was sent — choose a model on this network to coach from them"
)
STALE_SENTENCE = "the instructions changed since this was written — ask the coach again"

#: Actionable, evidence-grounded lesson templates for built-in agents whose
#: prompts are shipped with the app (emitted as folder-scoped library lessons
#: or pattern-scoped reflected preference suggestions in Improvements).
_BUILTIN_GUIDANCE: dict[str, str] = {
    "scope-creep": (
        "When {agent} runs hit the step budget repeatedly, narrow the task scope into smaller "
        "concrete steps and verify progress early."
    ),
    "retry-loop": (
        "When {agent} hits repeated tool errors ({detail}), inspect the failing inputs and "
        "environment before retrying the same tool call."
    ),
    "blind-reread": (
        "When {agent} re-reads the same files repeatedly ({detail}), summarize key findings "
        "once instead of re-opening unchanged files."
    ),
    "permission-wall": (
        "When {agent} runs stall on permission prompts, state the required actions upfront or "
        "use read-only checks before requesting changes."
    ),
    "silent-failure": (
        "When {agent} fails without using tools, verify the required inputs and target folder "
        "are available before starting."
    ),
    "negative-feedback": (
        "Recent {agent} runs received repeated thumbs-down feedback; double-check the output "
        "against the request before finishing."
    ),
    "low-score": (
        "Recent {agent} runs scored low repeatedly; break work into verifiable steps and check "
        "the result before reporting completion."
    ),
    "abandonment": (
        "Recent {agent} runs needed follow-up continuations repeatedly; complete and verify "
        "all requested deliverables before closing."
    ),
}


def is_builtin(roster: str) -> bool:
    """True when ``roster`` names one of the built-in ``AgentType`` agents."""
    from ..core.models import AgentType

    name = str(roster or "").strip()
    return bool(name) and name in {t.value for t in AgentType}


def _common_folder(platform: Any, session_ids: list[str]) -> str:
    """Return the shared non-scratch workspace folder if at least 2 of
    ``session_ids`` ran in the same folder; otherwise ``""``."""
    from collections import Counter

    from ..core.models import Session
    from ..workmap import keys

    ids = list(dict.fromkeys(str(s) for s in session_ids if str(s or "").strip()))
    if len(ids) < 2:
        return ""
    home = getattr(getattr(platform, "config", None), "home", None)
    scratch_base = keys.folder_key(str(home) + "/workspaces") if home else ""
    counts: Counter[str] = Counter()
    shown: dict[str, str] = {}
    with session_scope(platform.engine) as db:
        for sid in ids[:25]:
            sess = db.get(Session, sid)
            ws = str(getattr(sess, "workspace_path", "") or "").strip() if sess is not None else ""
            if not ws:
                continue
            home_f = keys.home_folder(ws)
            fk = keys.folder_key(home_f)
            if not fk:
                continue
            if scratch_base and keys.inside(fk, scratch_base):
                continue
            counts[fk] += 1
            shown.setdefault(fk, home_f)
    if not counts:
        return ""
    top_key, top_n = counts.most_common(1)[0]
    return shown[top_key] if top_n >= 2 else ""


def _builtin_lesson_text(roster: str, found: list[Cluster]) -> str:
    """Build a concise, masked, promptguard-safe lesson sentence from the top
    shortfall cluster of a built-in agent."""
    from ..core.promptguard import scan_context
    from ..detections.redact import mask

    top = found[0]
    detail = ""
    if top.evidence:
        q = " ".join(str(top.evidence[0].get("quote") or "").split())
        detail = str(mask(q))[:80]
    tpl = _BUILTIN_GUIDANCE.get(top.category)
    if tpl:
        text = tpl.format(agent=roster, detail=detail or top.category)
    else:
        desc = CATEGORIES.get(top.category, top.category)
        text = f"For {roster} runs: watch for {desc.lower()}."
    text = " ".join(str(mask(text)).split())[:240]
    if not text or scan_context(text, source="builtin coach lesson", cap=None).blocked:
        return ""
    return text


class StaleProposal(Exception):
    """Raised by ``accept`` when the agent's instructions moved since mint; the
    row is already marked ``stale`` when this surfaces."""


def _safety_lines(text: str) -> list[str]:
    out = []
    for line in str(text or "").splitlines():
        low = line.lower()
        if any(w in low for w in SAFETY_WORDS) and line.strip():
            out.append(line.strip())
    return out


def validate_revision(before: str, after: str) -> str | None:
    """Why ``after`` is NOT an acceptable small edit of ``before`` (``None`` =
    acceptable): empty, grew past +20%, dropped a never/always line, or did
    not change anything."""
    before = str(before or "")
    after = str(after or "")
    if not after.strip():
        return "the proposed text is empty"
    if after.strip() == before.strip():
        return "the proposed text is identical to the current instructions"
    limit = max(int(len(before) * (1.0 + MAX_GROWTH)), len(before) + MIN_GROWTH_CHARS)
    if len(after) > limit:
        return (
            f"the proposed text grows past +{int(MAX_GROWTH * 100)}% "
            f"(or +{MIN_GROWTH_CHARS} chars) ({len(after)} > {limit} chars)"
        )
    kept = {line.strip() for line in after.splitlines()}
    for line in _safety_lines(before):
        if line not in kept:
            return f"the proposed text drops a safety line: {line[:80]!r}"
    return None


def extract_fenced(text: str) -> str:
    """The body of the first ``` fence in ``text``; the whole text when there
    is no fence (a model that forgot the fence still gets validated)."""
    text = str(text or "")
    start = text.find("```")
    if start == -1:
        return text.strip()
    nl = text.find("\n", start)
    if nl == -1:
        return ""
    end = text.find("```", nl + 1)
    body = text[nl + 1 : end] if end != -1 else text[nl + 1 :]
    return body.strip("\n").rstrip()


def proposal_signature(agent: str, categories: list[str], session_ids: list[str]) -> str:
    raw = "|".join(
        [str(agent or ""), ",".join(sorted(set(categories))), ",".join(sorted(set(session_ids)))]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def proposal_view(p: CoachProposalRecord) -> dict[str, Any]:
    try:
        evidence = json.loads(p.evidence_json or "[]")
    except (TypeError, ValueError):
        evidence = []
    return {
        "id": p.id,
        "agent": p.agent,
        "kind": p.kind,
        "target": p.target,
        "before": p.before,
        "after": p.after,
        "rationale": p.rationale,
        "evidence": evidence,
        # v1.423.0: a working habit's evidence is the FINDINGS it cites (no
        # cluster categories); an instructions proposal's view is unchanged.
        "categories": (
            [] if p.kind == KIND_TEAM_NOTE
            else [c.get("category") for c in evidence if isinstance(c, dict)]
        ),
        "signature": p.signature,
        "status": p.status,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "decided_at": p.decided_at.isoformat() if p.decided_at else None,
    }


class CoachEngine:
    """See the module docstring. One per platform (``platform.coach``)."""

    def __init__(self, platform) -> None:
        self.p = platform
        self.last_reason: str = ""
        #: Per-agent copy of ``last_reason`` (review item 9): two agents' reasons
        #: must not read as each other's on ``GET /agents/{name}/coach``.
        self.last_reasons: dict[str, str] = {}

    # -- the target --------------------------------------------------------

    @staticmethod
    def roster_name(raw: str) -> str:
        """``scout`` → ``custom:scout``; a roster name or a builtin type
        (``builder``) passes through unchanged."""
        from ..core.models import AgentType

        name = (raw or "").strip()
        if name.startswith("custom:") or name.startswith("remote:"):
            return name
        if name in {t.value for t in AgentType}:
            return name
        return f"custom:{name}" if name else ""

    def _slug(self, roster: str) -> str | None:
        """The registry slug for a ``custom:<slug>`` roster name whose record
        exists; ``None`` for a builtin, a remote, or an unknown name."""
        if not roster.startswith("custom:"):
            return None
        slug = roster[len("custom:"):]
        registry = getattr(self.p, "agents_registry", None)
        if not slug or registry is None:
            return None
        try:
            return slug if registry.get(slug) is not None else None
        except Exception:  # noqa: BLE001 — a broken registry refuses, never guesses
            return None

    def _current_instructions(self, slug: str) -> str | None:
        rec = self.p.agents_registry.get(slug)
        return None if rec is None else str(rec.system_prompt or "")

    # -- the pure report -----------------------------------------------------

    def report(self, roster_name: str) -> dict[str, Any]:
        """Ledger signals for the agent's recent runs + their clusters. No
        model, no side effects. Works for any roster name that has runs."""
        roster = self.roster_name(roster_name)
        runs = recent_runs(self.p, roster)
        signals = [run_signals(self.p, s) for s in runs]
        found = clusters(signals)
        return {
            "agent": roster,
            "runs": signals,
            "clusters": [c.to_dict() for c in found],
            "categories": dict(CATEGORIES),
        }

    # -- the honest-mock guard ----------------------------------------------

    def _real_provider_available(self) -> bool:
        """True only when a REAL adapter can answer — the default provider
        when it is not the offline mock, else any available failover
        candidate (the same walk ``app._skill_distill_complete`` makes). Mock
        is never a real provider here."""
        from ..providers.adapters.mock import MockLLMAdapter

        providers = getattr(self.p, "providers", None)
        if providers is None:
            return False
        cfg = self.p.config
        try:
            adapter = providers.get(cfg.default_provider, cfg.default_model)
        except Exception:  # noqa: BLE001 — fall through to the failover walk
            adapter = None
        if adapter is not None and not isinstance(adapter, MockLLMAdapter):
            return True
        try:
            from ..providers.router import _FAILOVER_ORDER
        except Exception:  # noqa: BLE001
            return False
        for name in _FAILOVER_ORDER:
            if name == "mock":
                continue
            try:
                if not providers.available(name):
                    continue
                candidate = providers.get(name)
            except Exception:  # noqa: BLE001 — try the next one
                continue
            if candidate is not None and not isinstance(candidate, MockLLMAdapter):
                return True
        return False

    # -- dedupe --------------------------------------------------------------

    def _suppressed(self, signature: str) -> str | None:
        with session_scope(self.p.engine) as db:
            rows = list(
                db.exec(
                    select(CoachProposalRecord).where(
                        CoachProposalRecord.signature == signature
                    )
                )
            )
        cutoff = as_naive_utc(utcnow() - timedelta(days=DECLINE_SUPPRESS_DAYS))
        for row in rows:
            if row.status == PENDING:
                return REASON_PENDING
        for row in rows:
            decided = as_naive_utc(row.decided_at)
            if row.status == DECLINED and decided and decided >= cutoff:
                return REASON_DECLINED.format(days=DECLINE_SUPPRESS_DAYS)
            # An ACCEPTED one too (review item 10): the same evidence would
            # otherwise be re-proposed the moment it was acted on, before a
            # single new run could show whether the change helped.
            if row.status == ACCEPTED and decided and decided >= cutoff:
                return REASON_ACCEPTED.format(days=DECLINE_SUPPRESS_DAYS)
        return None

    # -- the one model call ---------------------------------------------------

    def _prompt(self, instructions: str, found: list[Cluster]) -> tuple[str, str]:
        system = (
            "You are the reflection coach for one custom agent inside Iron Jarvis. "
            "You are given the agent's CURRENT instructions and the patterns its "
            "recent runs showed (fixed categories, with quotes from the ledger). "
            "Propose the SMALLEST edit to the instructions that addresses the "
            "heaviest pattern: add or adjust at most 3 sentences. Never remove or "
            "weaken the agent's identity, role or any line that says never/always. "
            "Do not rewrite the voice. Output ONLY the full new instructions text "
            "inside one ``` fence — no commentary before or after it."
        )
        lines = ["CURRENT INSTRUCTIONS:", "```", instructions[:PROMPT_INSTRUCTIONS_CHARS], "```", "", "PATTERNS (heaviest first):"]
        for c in found:
            lines.append(f"- {c.category} ×{c.count}: {CATEGORIES.get(c.category, '')}")
            for ev in c.evidence[:QUOTES_PER_CLUSTER]:
                lines.append(f"    {ev.get('session_id')}: {ev.get('quote')}")
        lines.append("")
        lines.append("Reply with ONLY the full new instructions inside a ``` fence.")
        return system, "\n".join(lines)

    async def _complete(self, system: str, prompt: str, *, local_only: bool = False,
                        pin: "tuple[str, ...] | None" = None, held: Any = None) -> str | None:
        """ONE router completion, the way ``ImprovementEngine._router_reflect``
        makes it. ``None`` on any failure — never an exception to the caller,
        except a Local only refusal (``egress.LocalOnlyRefused``), which the
        caller turns into its own reason.

        LOCAL ONLY (v1.502.0, north-star 2.3): ``local_only`` — the evidence
        quotes a Local only run — makes the call inside
        ``local_only_scope(True)``, so the router's gate refuses a model that
        leaves this network (nothing is sent).

        PINNED (17-a, the night review): ``pin = (provider, model[, account])``
        sends the call to exactly that provider and model, ``pin=True`` (no
        failover: the model that did the agent's work), on that account when
        one is named (``iron_proxy.choice.pin_for``: that account or nothing,
        never another login; ``held`` is that account's pin when the caller
        already holds it). Without a pin the call goes through the router's
        default route, as the Agents page's press always did."""
        from ..providers import egress as _egress
        from ..providers.adapters.base import LLMMessage

        router = getattr(self.p, "router", None)
        if router is None:
            return None
        kwargs: dict[str, Any] = {}
        token = None
        if pin:
            provider = str(pin[0] or "")
            model = str(pin[1] or "") if len(pin) > 1 else ""
            account = str(pin[2] or "").strip() if len(pin) > 2 else ""
            kwargs = {"provider": provider, "model": model or None, "session_id": None, "pin": True}
            if account:
                from ..iron_proxy import choice as _choice
                from ..iron_proxy.pin import set_pin

                if held is None:
                    held, _why = await asyncio.to_thread(
                        _choice.pin_for, self.p, _choice.clean(account), provider, model, who="agent",
                    )
                if held is None:
                    return None
                token = set_pin(held)
        try:
            with _egress.local_only_scope(bool(local_only)):
                route = await router.complete(
                    system=system,
                    messages=[LLMMessage(role="user", content=prompt)],
                    tools=[],
                    **kwargs,
                )
        except Exception as exc:  # noqa: BLE001 — a model error is a reason, not a crash
            if _egress.refusal_of(exc) is not None:
                raise
            log.exception("coach model call failed")
            return None
        finally:
            if token is not None:
                from ..iron_proxy.pin import reset_pin

                reset_pin(token)
        response = getattr(route, "response", route)
        return str(getattr(response, "text", "") or "")

    @staticmethod
    def _rationale(found: list[Cluster], run_count: int) -> str:
        parts = []
        for c in found:
            ids = ", ".join(dict.fromkeys(e.get("session_id", "") for e in c.evidence))
            parts.append(f"{c.category} ×{c.count} ({ids})")
        text = f"Across {run_count} recent runs: " + "; ".join(parts) + "."
        return text[:RATIONALE_CHARS]

    def last_reason_for(self, roster_name: str) -> str:
        """The reason the last ``propose`` for THIS agent minted nothing ("" when
        it minted, or never ran)."""
        return self.last_reasons.get(self.roster_name(roster_name), "")

    async def propose_builtin_lesson(
        self,
        roster_name: str,
        *,
        announce: bool = True,
    ) -> dict[str, Any] | None:
        """Emit a concrete reviewable proposal when a BUILT-IN agent
        (``builder``, ``researcher``, etc.) hits a real repeated shortfall
        cluster, instead of silently dropping the lesson:

        * **Folder-scoped cluster** (≥2 runs in the same non-scratch folder):
          mints a pending ``HarnessLibraryRecord(kind=KIND_LESSON)`` for that
          folder so the owner can Accept/Decline it in Improvements.
        * **Pattern-scoped cluster** (cross-folder or no folder): mints a
          pending ``LessonRecord(source=SOURCE_REFLECTED)`` via
          ``learning.preferences.mint_noticed`` with the runs as evidence
          (Client-Wall-scoped by those runs).

        Returns ``{"kind", "id", "text", "folder", "agent", "categories"}`` or
        ``None`` with ``last_reason`` set. Never edits built-in prompts."""
        roster = self.roster_name(roster_name)
        try:
            return await self._propose_builtin_lesson(roster, announce=announce)
        finally:
            self.last_reasons[roster] = self.last_reason

    async def _propose_builtin_lesson(
        self, roster: str, *, announce: bool = True,
    ) -> dict[str, Any] | None:
        if not is_builtin(roster):
            self.last_reason = REASON_UNKNOWN
            return None
        report = await asyncio.to_thread(self.report, roster)
        runs = report["runs"]
        if len(runs) < MIN_RUNS:
            self.last_reason = REASON_FEW_RUNS.format(n=MIN_RUNS)
            return None
        found = clusters(runs)
        if not found:
            self.last_reason = REASON_NO_CLUSTERS
            return None
        lesson_text = _builtin_lesson_text(roster, found)
        if not lesson_text:
            self.last_reason = REASON_NOTHING_SMALL
            return None
        session_ids = list(dict.fromkeys(e["session_id"] for c in found for e in c.evidence if e.get("session_id")))
        categories = [c.category for c in found]
        common = await asyncio.to_thread(_common_folder, self.p, session_ids)
        if common:
            from ..harness import library as _lib
            from ..harness.library_models import KIND_LESSON, HarnessLibraryRecord

            fkey = _lib.folder_key(common)
            sig = _lib.signature(fkey, KIND_LESSON, "", lesson_text)

            def _mint_lib() -> HarnessLibraryRecord | None:
                if _lib._open_count(self.p.engine, fkey) >= _lib.OPEN_LIMIT:
                    self.last_reason = _lib.REASON_FULL
                    return None
                if _lib._suppressed(self.p.engine, sig):
                    self.last_reason = REASON_PENDING
                    return None
                quotes = [
                    str(e.get("quote") or "")[:160]
                    for c in found for e in c.evidence[:QUOTES_PER_CLUSTER]
                    if str(e.get("quote") or "").strip()
                ][:4]
                rec = HarnessLibraryRecord(
                    folder_key=fkey,
                    folder=common,
                    kind=KIND_LESSON,
                    text=lesson_text,
                    evidence_json=json.dumps({
                        "agent": roster,
                        "categories": categories,
                        "sessions": session_ids[:10],
                        "quotes": quotes,
                    }),
                    signature=sig,
                    thread_id="",
                    turn_id="",
                    provider="",
                    model="",
                )
                return _lib._mint(self.p.engine, rec)

            row = await asyncio.to_thread(_mint_lib)
            if row is None:
                return None
            self.last_reason = ""
            if announce:
                await _lib._publish(self.p, row)
            return {
                "kind": "lesson",
                "id": row.id,
                "text": row.text,
                "folder": common,
                "agent": roster,
                "categories": categories,
            }

        from ..learning import preferences as _prefs

        evidence = [
            {
                "quote": f"{roster}: {str(e.get('quote') or top_cat)[:120]}",
                "at": utcnow().isoformat(),
                "where": _prefs.WHERE_RUN,
                "link": f"{_prefs.RUN_LINK}{e['session_id']}",
            }
            for c in found
            for top_cat in (c.category,)
            for e in c.evidence[:QUOTES_PER_CLUSTER]
            if e.get("session_id")
        ][: _prefs.MAX_EVIDENCE]
        row, outcome = await asyncio.to_thread(
            _prefs.mint_noticed,
            self.p.engine,
            lesson_text,
            evidence=evidence,
            source=_prefs.SOURCE_REFLECTED,
            weight=4,
        )
        if row is None:
            self.last_reason = {
                _prefs.NOTICED_WAITING: REASON_PENDING,
                _prefs.NOTICED_DECLINED: REASON_DECLINED.format(days=DECLINE_SUPPRESS_DAYS),
                _prefs.NOTICED_KEPT: REASON_ACCEPTED.format(days=DECLINE_SUPPRESS_DAYS),
            }.get(outcome, REASON_NOTHING_SMALL)
            return None
        self.last_reason = ""
        if announce:
            await _prefs.publish_suggested_noticed(getattr(self.p, "event_bus", None), row)
        return {
            "kind": "preference",
            "id": row.id,
            "text": row.text,
            "folder": "",
            "agent": roster,
            "categories": categories,
        }

    async def propose(
        self,
        roster_name: str,
        *,
        pin: "tuple[str, ...] | None" = None,
        before_call: "Any | None" = None,
        local_only: bool = False,
        announce: bool = True,
    ) -> CoachProposalRecord | None:
        """Mint ONE pending proposal for a custom agent, or ``None`` with the
        reason on ``last_reason`` / ``last_reason_for(name)``. The ledger reads
        run off-loop.

        17-a (the night review): ``pin = (provider, model[, account])`` sends
        the one request to that model, pinned (:meth:`_complete`);
        ``before_call(local_only=...)`` is awaited right before the request is
        sent, with the evidence's Local only reading, and answers "" (send
        it) or the reason it must not be sent (the night budget);
        ``local_only`` adds the caller's own Local only reading to the
        evidence's; ``announce=False`` publishes no ``coach.proposal``
        (the night review's ONE bell row a night says it, D-17.3). With none
        of them the press on the Agents page is unchanged."""
        roster = self.roster_name(roster_name)
        try:
            return await self._propose(roster, pin=pin, before_call=before_call, local_only=local_only,
                                       announce=announce)
        finally:
            self.last_reasons[roster] = self.last_reason

    async def _propose(self, roster: str, *, pin: "tuple[str, ...] | None" = None,
                       before_call: "Any | None" = None, local_only: bool = False,
                       announce: bool = True) -> CoachProposalRecord | None:
        slug = self._slug(roster)
        if slug is None:
            self.last_reason = REASON_BUILTIN if not roster.startswith("custom:") else REASON_UNKNOWN
            return None
        report = await asyncio.to_thread(self.report, roster)
        runs = report["runs"]
        if len(runs) < MIN_RUNS:
            self.last_reason = REASON_FEW_RUNS.format(n=MIN_RUNS)
            return None
        found = clusters(runs)
        if not found:
            self.last_reason = REASON_NO_CLUSTERS
            return None
        if pin:
            # The pinned model is the one asked (never the default route): the
            # demo model writes no instructions, pinned or not.
            if str(pin[0] or "").strip().lower().startswith("mock") or not str(pin[0] or "").strip():
                self.last_reason = REASON_NO_MODEL
                return None
        elif not self._real_provider_available():
            self.last_reason = REASON_NO_MODEL
            return None
        session_ids = [e["session_id"] for c in found for e in c.evidence]
        signature = proposal_signature(roster, [c.category for c in found], session_ids)
        suppressed = await asyncio.to_thread(self._suppressed, signature)
        if suppressed:
            self.last_reason = suppressed
            return None
        before = self._current_instructions(slug)
        if before is None:
            self.last_reason = REASON_UNKNOWN
            return None
        system, prompt = self._prompt(before, found)
        # LOCAL ONLY (v1.502.0, north-star 2.3): a run quoted in the evidence
        # was Local only — the call is made on this network or not at all.
        quoted = set(session_ids)
        local_only = bool(local_only) or any(r.get("local_only") for r in runs if r.get("session_id") in quoted)
        from ..providers import egress as _egress

        # The pinned account is held BEFORE ``before_call``: an account that
        # cannot be used now says its own reason, and the night budget never
        # counts a request that is not sent.
        held = None
        account = str(pin[2] or "").strip() if pin and len(pin) > 2 else ""
        if account:
            from ..iron_proxy import choice as _choice

            held, why = await asyncio.to_thread(
                _choice.pin_for, self.p, _choice.clean(account), str(pin[0] or ""), str(pin[1] or ""),
                who="agent",
            )
            if held is None:
                self.last_reason = str(why or REASON_ACCOUNT)
                return None
        if before_call is not None:
            # The evidence's own Local only reading (a run from before the
            # caller's window included): the budget hears it before it
            # counts a request the router's gate would then refuse.
            refused = await before_call(local_only=local_only)
            if refused:
                self.last_reason = str(refused)
                return None
        try:
            raw = await self._complete(system, prompt, local_only=local_only, pin=pin, held=held)
        except Exception as exc:  # noqa: BLE001 — only a Local only refusal reaches here
            refused = _egress.refusal_of(exc)
            if refused is None:
                raise
            name = _egress.friendly_name(refused.provider, getattr(self.p, "providers", None))
            self.last_reason = REASON_LOCAL_ONLY.format(name=name)
            return None
        if raw is None:
            self.last_reason = REASON_MODEL_FAILED
            return None
        after = extract_fenced(raw)
        problem = validate_revision(before, after)
        if problem:
            log.info("coach refused its own draft for %s: %s", roster, problem)
            self.last_reason = f"{REASON_NOTHING_SMALL} ({problem})"
            return None
        record = CoachProposalRecord(
            agent=roster,
            kind=KIND_INSTRUCTIONS,
            target=slug,
            before=before,
            after=after,
            rationale=self._rationale(found, len(runs)),
            evidence_json=json.dumps([c.to_dict() for c in found]),
            signature=signature,
            status=PENDING,
        )
        with session_scope(self.p.engine) as db:
            db.add(record)
            db.commit()
            db.refresh(record)
            db.expunge(record)
        self.last_reason = ""
        if announce:
            await self._publish(record, [c.category for c in found])
        return record

    async def _publish(self, record: CoachProposalRecord, categories: list[str]) -> None:
        bus = getattr(self.p, "event_bus", None)
        if bus is None:
            return
        try:
            await bus.publish(
                EventType.COACH_PROPOSAL,
                {
                    "id": record.id,
                    "agent": record.agent,
                    "categories": categories,
                    "rationale": record.rationale,
                },
            )
        except Exception:  # noqa: BLE001 — a bus hiccup never loses the row
            log.debug("coach.proposal publish failed", exc_info=True)

    # -- decisions -------------------------------------------------------------

    def get(self, proposal_id: str) -> CoachProposalRecord | None:
        with session_scope(self.p.engine) as db:
            row = db.get(CoachProposalRecord, proposal_id)
            if row is not None:
                db.expunge(row)
            return row

    def list(
        self, agent: str | None = None, status: str | None = None
    ) -> list[CoachProposalRecord]:
        stmt = select(CoachProposalRecord)
        if agent:
            stmt = stmt.where(CoachProposalRecord.agent == self.roster_name(agent))
        if status:
            stmt = stmt.where(CoachProposalRecord.status == status)
        stmt = stmt.order_by(CoachProposalRecord.created_at.desc())  # type: ignore[attr-defined]
        with session_scope(self.p.engine) as db:
            rows = list(db.exec(stmt))
            for row in rows:
                db.expunge(row)
            return rows

    def _decide(self, proposal_id: str, status: str) -> CoachProposalRecord:
        with session_scope(self.p.engine) as db:
            row = db.get(CoachProposalRecord, proposal_id)
            if row is None:
                raise KeyError(f"no such proposal {proposal_id!r}")
            if row.status != PENDING:
                raise ValueError(f"this proposal was already {row.status}")
            row.status = status
            row.decided_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
            return row

    def decline(self, proposal_id: str) -> CoachProposalRecord:
        return self._decide(proposal_id, DECLINED)

    def accept_with_note(self, proposal_id: str) -> tuple[CoachProposalRecord, str, list]:
        """``(row, note, library_rows)`` — :meth:`accept`, by KIND (v1.423.0):
        a ``team_note`` (a model team member's working habit) is kept by
        ``agents/team_notes.accept`` (a ``TeamNote`` + the member's
        TEAM-NOTES.md) and ``note`` says what became of the file (a hand edit
        kept, the setting off); ``library_rows`` are role-brief edits it
        proposed (the route publishes them). An ``instructions`` proposal is
        exactly :meth:`accept` — ``("", [])`` beside it."""
        row = self.get(proposal_id)
        if row is not None and row.kind == KIND_TEAM_NOTE:
            from ..agents import team_notes

            done = team_notes.accept(self.p, proposal_id)
            return done.row, done.note, list(done.library_rows)
        return self.accept(proposal_id), "", []

    def accept(self, proposal_id: str) -> CoachProposalRecord:
        """Write ``after`` as the agent's instructions through the registry
        door (``prompt_reason="coach"`` when the registry takes it). A record
        whose instructions moved since mint is marked ``stale`` and
        :class:`StaleProposal` carries the 409 sentence.

        v1.423.0: a ``team_note`` proposal never touches the instructions —
        it is accepted by ``agents/team_notes.accept`` (:meth:`accept_with_note`)."""
        row = self.get(proposal_id)
        if row is None:
            raise KeyError(f"no such proposal {proposal_id!r}")
        if row.kind == KIND_TEAM_NOTE:
            return self.accept_with_note(proposal_id)[0]
        if row.status != PENDING:
            raise ValueError(f"this proposal was already {row.status}")
        registry = self.p.agents_registry
        rec = registry.get(row.target)
        if rec is None or str(rec.system_prompt or "") != row.before:
            self._decide(proposal_id, STALE)
            raise StaleProposal(
                STALE_SENTENCE if rec is not None else "the agent no longer exists — nothing to write"
            )
        try:
            tools = json.loads(rec.tools_json or "[]")
        except (TypeError, ValueError):
            tools = []
        kwargs: dict[str, Any] = {
            "base_type": rec.base_type,
            "description": rec.description,
            "provider": rec.provider,
            "model": rec.model,
        }
        try:
            if "prompt_reason" in inspect.signature(registry.register).parameters:
                kwargs["prompt_reason"] = "coach"
        except (TypeError, ValueError):
            pass
        registry.register(row.target, row.after, list(tools), **kwargs)
        return self._decide(proposal_id, ACCEPTED)
