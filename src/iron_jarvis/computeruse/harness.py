"""The Computer-Use harness — decomposed, gated, programmatically-verified runs.

``ComputerUseHarness.run(task, checkpoints)`` executes a plan with every
safety-critical best practice wired in as *real code*:

* **Opt-in gate** — raises :class:`ComputerUseDisabled` unless ``policy.enabled``.
* **Step budget** — at most ``policy.max_steps`` actions; else
  :class:`BudgetExceeded`.
* **Allowlist gate** — domain/action off the allowlist ⇒ :class:`PolicyDenied`.
* **Approval gate** — sensitive/destructive actions create an
  :class:`ApprovalRequest`; the run proceeds only if an injected
  ``approval_resolver`` approves, otherwise it BLOCKS (``awaiting_approval`` /
  ``blocked``).
* **Injection stop** — every extracted/read page text is scanned; a hit stops the
  run with status ``blocked`` (untrusted content is never followed).
* **Retry + recovery** — failed actions retry up to ``policy.max_retries`` with a
  simple recovery (re-read the page, escalate to the fallback selector).
* **Programmatic verification** — after each checkpoint, its ``verify`` predicate
  is evaluated against the LIVE page. The model is never asked "are you done?".
* **Trace** — actions, results, screenshots, errors are recorded and persisted as
  JSON on the run.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable

from sqlalchemy import Engine

from ..core.db import session_scope
from ..core.events import EventBus
from ..core.ids import utcnow
from .approvals import ApprovalQueue
from .base import (
    Action,
    ActionResult,
    BudgetExceeded,
    Browser,
    Checkpoint,
    ComputerUseDisabled,
    InjectionDetected,
    Page,
    PolicyDenied,
    UnknownSelector,
)
from .models import ApprovalRequest, ComputerUseRun
from .policy import UNMATCHED_TYPE_REASON, ComputerUsePolicy
from .safety import detect_injection
from .trace import TraceRecorder

#: An approval resolver decides a single :class:`ApprovalRequest`:
#: ``True`` = approve & proceed, ``False`` = deny & block.
ApprovalResolver = Callable[[ApprovalRequest], bool]


class ComputerUseHarness:
    """Runs a checkpointed Computer-Use task with full safety enforcement."""

    def __init__(
        self,
        browser: Browser,
        policy: ComputerUsePolicy,
        trace: TraceRecorder,
        approvals: ApprovalQueue,
        *,
        approval_resolver: ApprovalResolver | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.browser = browser
        self.policy = policy
        self.trace = trace
        self.approvals = approvals
        self.approval_resolver = approval_resolver
        self.event_bus = event_bus
        self._engine: Engine | None = getattr(approvals, "engine", None)
        self._page: Page | None = None
        self._steps = 0

    # ------------------------------------------------------------------ #
    # Run
    # ------------------------------------------------------------------ #
    async def run(self, task: str, checkpoints: list[Checkpoint]) -> ComputerUseRun:
        # Opt-in gate (default OFF). Prefer APIs/UI only when explicitly enabled.
        if not self.policy.enabled:
            raise ComputerUseDisabled(
                "Computer Use is disabled (opt-in). Enable it explicitly before use."
            )

        run = ComputerUseRun(task=task, status="running", steps=0, trace_json="[]")
        run = self._persist(run)
        self.trace.start(run.id)
        self._page = None
        self._steps = 0

        try:
            for cp in checkpoints:
                blocked = await self._run_checkpoint(run, cp)
                if blocked is not None:
                    # A terminal, non-exception stop (awaiting_approval / blocked).
                    return self._finish(run, blocked)
                # Programmatic verification against the LIVE page (never a model).
                ok, detail = await self._verify(cp)
                self.trace.record_note(
                    "verify", checkpoint=cp.name, ok=ok, detail=detail
                )
                if not ok:
                    self.trace.record_error(
                        f"checkpoint {cp.name!r} failed verification: {detail}",
                        where="verify",
                    )
                    return self._finish(run, "failed")
            return self._finish(run, "completed")
        except InjectionDetected as exc:
            # Untrusted content tried to steer us — stop, do not comply.
            self.trace.record_error(str(exc), where="injection")
            return self._finish(run, "blocked")

    # ------------------------------------------------------------------ #
    # Checkpoint
    # ------------------------------------------------------------------ #
    async def _run_checkpoint(self, run: ComputerUseRun, cp: Checkpoint) -> str | None:
        """Run a checkpoint's actions. Returns a terminal status to stop, else None."""
        for action in cp.actions:
            # --- step budget ---------------------------------------------
            if self._steps >= self.policy.max_steps:
                self.trace.record_error(
                    f"step budget exceeded ({self.policy.max_steps})", where="budget"
                )
                run.steps = self._steps
                self._persist(run)
                raise BudgetExceeded(
                    f"exceeded max_steps={self.policy.max_steps} at checkpoint {cp.name!r}"
                )
            self._steps += 1
            run.steps = self._steps
            self.trace.record_action(action, checkpoint=cp.name)

            # --- policy gate (allowlist + sensitivity) -------------------
            decision = self.policy.check(action, self._page)
            if not decision.allowed:
                self.trace.record_error(
                    f"policy denied: {decision.reason}", where="policy"
                )
                self._persist(run)
                raise PolicyDenied(decision.reason)

            allow_sensitive = False
            approved_reason: str | None = None
            approved_url = ""
            approved_field: dict[str, Any] | None = None
            if decision.requires_approval:
                stop = await self._handle_approval(run, action, decision.reason)
                if stop is not None:
                    return stop  # awaiting_approval / blocked
                approved_reason = decision.reason
                approved_url = self._page.url if self._page is not None else ""
                approved_field = self.policy._field_for(action, self._page)
                # C14-C11: grant live-DOM sensitive typing ONLY when human
                # approval explicitly covered a credential/payment/PII/unmatched
                # typing decision — never for unrelated approvals.
                if action.kind == "type" and str(decision.reason or "").strip().lower() in (
                    "typing into a password field",
                    "typing payment/credit-card data",
                    "typing personal/pii data",
                    UNMATCHED_TYPE_REASON.lower(),
                ):
                    allow_sensitive = True

            # --- execute with retry + recovery ---------------------------
            try:
                result = await self._execute_with_retry(
                    action,
                    allow_sensitive=allow_sensitive,
                    approved_reason=approved_reason,
                    pre_url=approved_url,
                    pre_field=approved_field,
                )
            except PolicyDenied:
                self._persist(run)
                raise
            self.trace.record_result(result)
            if not result.ok:
                self.trace.record_error(
                    result.error or "action failed", where=action.kind
                )
                # A hard action failure means the checkpoint cannot be trusted.
                self._persist(run)
                return "failed"
        return None

    # ------------------------------------------------------------------ #
    # Approval gate
    # ------------------------------------------------------------------ #
    async def _reverify_after_approval(
        self,
        run: ComputerUseRun,
        action: Action,
        pre_url: str,
        approved_reason: str = "",
        *,
        pre_field: dict[str, Any] | None = None,
    ) -> None:
        """Re-verify the live page after human approval before executing (C12-C7, C17-C5)."""
        if action.kind == "navigate":
            if not self.policy.domain_allowed(action.value):
                reason = f"domain not on allowlist: {self.policy._host(action.value)!r}"
                self.trace.record_error(f"policy denied: {reason}", where="policy")
                self._persist(run)
                raise PolicyDenied(reason)
            return
        try:
            live_page = await self.browser.read()
        except Exception as exc:  # noqa: BLE001
            reason = f"could not re-verify page after approval: {exc}"
            self.trace.record_error(f"policy denied: {reason}", where="policy")
            self._persist(run)
            raise PolicyDenied(reason) from None
        self._page = live_page
        if not self.policy.domain_allowed(live_page.url):
            reason = (
                f"page navigated off allowlist during approval: "
                f"{self.policy._host(live_page.url)!r}"
            )
            self.trace.record_error(f"policy denied: {reason}", where="policy")
            self._persist(run)
            raise PolicyDenied(reason)
        if pre_url and (live_page.url or "") != pre_url:
            reason = (
                f"page changed during approval ({pre_url!r} -> {live_page.url!r})"
            )
            self.trace.record_error(f"policy denied: {reason}", where="policy")
            self._persist(run)
            raise PolicyDenied(reason)
        self._scan(live_page.text, where="post_approval")
        recheck = self.policy.check(action, live_page)
        if not recheck.allowed:
            self.trace.record_error(f"policy denied: {recheck.reason}", where="policy")
            self._persist(run)
            raise PolicyDenied(recheck.reason)
        # C17-C5: refuse if the post-approval policy reason escalated or changed,
        # or if the matched target element's label/role/type/autocomplete mutated
        # between approval and execution (matching C16-C3 WebActionTool).
        exp_reason = str(approved_reason or "").strip().lower()
        got_reason = str(recheck.reason or "").strip().lower()
        if recheck.requires_approval and (not exp_reason or got_reason != exp_reason):
            reason = (
                f"target changed during approval ({approved_reason!r} -> {recheck.reason!r})"
            )
            self.trace.record_error(f"policy denied: {reason}", where="policy")
            self._persist(run)
            raise PolicyDenied(reason)
        if pre_field is not None:
            live_field = self.policy._field_for(action, live_page)
            if live_field is None:
                reason = "target element disappeared during approval"
                self.trace.record_error(f"policy denied: {reason}", where="policy")
                self._persist(run)
                raise PolicyDenied(reason)
            for attr in ("name", "role", "type", "autocomplete"):
                old_v = str(pre_field.get(attr, "") or "").strip().lower()
                new_v = str(live_field.get(attr, "") or "").strip().lower()
                if old_v != new_v:
                    reason = (
                        f"target element changed during approval ({attr}: {old_v!r} -> {new_v!r})"
                    )
                    self.trace.record_error(f"policy denied: {reason}", where="policy")
                    self._persist(run)
                    raise PolicyDenied(reason)

    async def _handle_approval(
        self, run: ComputerUseRun, action: Action, reason: str
    ) -> str | None:
        pre_url = self._page.url if self._page is not None else ""
        pre_field = self.policy._field_for(action, self._page)
        # Consume-on-use: a standing dashboard approval of this EXACT action (this
        # run) unblocks the retry without minting a fresh pending gate. This is the
        # path that makes a human approval actually take effect when no synchronous
        # resolver is injected (the resolver-less production wiring).
        prior = self.approvals.approved_unconsumed(
            run.id, action, page_url=pre_url, reason=reason
        )
        if prior is not None:
            self.approvals.consume(prior.id)
            self.trace.record_approval(prior.id, "consumed", reason)
            run.status = "running"
            self._persist(run)
            await self._reverify_after_approval(
                run,
                action,
                pre_url,
                approved_reason=str(prior.reason or reason or ""),
                pre_field=pre_field,
            )
            return None  # proceed to execute

        req = self.approvals.create_request(run.id, action, reason, page_url=pre_url)
        run.status = "awaiting_approval"
        self._persist(run)
        self.trace.record_approval(req.id, "pending", reason)

        resolver = self.approval_resolver
        if resolver is None:
            # No human present: BLOCK and wait. The request stays pending.
            self.trace.record_note("blocked_awaiting_approval", request_id=req.id)
            return "awaiting_approval"

        granted = bool(resolver(req))
        if granted:
            self.approvals.approve(req.id)
            self.approvals.consume(req.id)
            self.trace.record_approval(req.id, "approved", reason)
            run.status = "running"
            self._persist(run)
            await self._reverify_after_approval(
                run,
                action,
                pre_url,
                approved_reason=reason,
                pre_field=pre_field,
            )
            return None  # proceed to execute

        self.approvals.deny(req.id)
        self.trace.record_approval(req.id, "denied", reason)
        return "blocked"

    # ------------------------------------------------------------------ #
    # Execution + recovery
    # ------------------------------------------------------------------ #
    async def _execute_with_retry(
        self,
        action: Action,
        *,
        allow_sensitive: bool = False,
        approved_reason: str | None = None,
        pre_url: str = "",
        pre_field: dict[str, Any] | None = None,
    ) -> ActionResult:
        attempts = 0
        last_error = ""
        use_fallback = action.fallback
        while True:
            try:
                return await self._execute(
                    action,
                    fallback=use_fallback,
                    retries=attempts,
                    allow_sensitive=allow_sensitive,
                )
            except InjectionDetected:
                raise  # never retry an injection — propagate to stop the run
            except (UnknownSelector, Exception) as exc:  # noqa: BLE001
                if isinstance(exc, (PolicyDenied, BudgetExceeded)):
                    raise
                last_error = str(exc)
                attempts += 1
                if attempts > self.policy.max_retries:
                    return ActionResult(
                        action=action,
                        ok=False,
                        error=f"{last_error} (after {attempts - 1} retries)",
                        retries=attempts - 1,
                    )
                # Simple recovery: re-read the page; escalate to fallback selector.
                self.trace.record_note(
                    "recovery", attempt=attempts, error=last_error, action=action.kind
                )
                try:
                    self._page = await self.browser.read()
                except Exception as read_exc:  # noqa: BLE001 — fail closed when recovery cannot verify page
                    reason = f"could not re-verify page during recovery: {read_exc}"
                    self.trace.record_error(f"policy denied: {reason}", where="policy")
                    raise PolicyDenied(reason) from None
                self._check_page_allowed(self._page, where="recovery")
                self._scan(self._page.text, where="recovery")
                # C17-C5: re-evaluate policy against the freshly read page
                # before retrying so a newly appeared or swapped element cannot
                # execute without fresh approval.
                recheck = self.policy.check(action, self._page)
                if not recheck.allowed:
                    self.trace.record_error(
                        f"policy denied: {recheck.reason}", where="policy"
                    )
                    raise PolicyDenied(recheck.reason)
                if recheck.requires_approval:
                    exp = str(approved_reason or "").strip().lower()
                    got = str(recheck.reason or "").strip().lower()
                    if approved_reason is None or not exp or got != exp:
                        reason = (
                            f"action requires approval after recovery: {recheck.reason}"
                        )
                        self.trace.record_error(
                            f"policy denied: {reason}", where="policy"
                        )
                        raise PolicyDenied(reason)
                if approved_reason is not None:
                    if pre_url and (self._page.url or "") != pre_url:
                        reason = (
                            f"page changed during recovery ({pre_url!r} -> {self._page.url!r})"
                        )
                        self.trace.record_error(
                            f"policy denied: {reason}", where="policy"
                        )
                        raise PolicyDenied(reason)
                    if pre_field is not None:
                        live_field = self.policy._field_for(action, self._page)
                        if live_field is None:
                            reason = "target element disappeared during recovery"
                            self.trace.record_error(
                                f"policy denied: {reason}", where="policy"
                            )
                            raise PolicyDenied(reason)
                        for attr in ("name", "role", "type", "autocomplete"):
                            old_v = str(pre_field.get(attr, "") or "").strip().lower()
                            new_v = str(live_field.get(attr, "") or "").strip().lower()
                            if old_v != new_v:
                                reason = (
                                    f"target element changed during recovery "
                                    f"({attr}: {old_v!r} -> {new_v!r})"
                                )
                                self.trace.record_error(
                                    f"policy denied: {reason}", where="policy"
                                )
                                raise PolicyDenied(reason)
                if action.kind in ("click", "screenshot_click"):
                    use_fallback = True

    def _check_page_allowed(self, page: Page | None, *, where: str) -> None:
        """Enforce domain allowlist on the live resulting page (C12-C7)."""
        if page is None:
            return
        if not self.policy.domain_allowed(page.url):
            reason = f"domain not on allowlist after {where}: {self.policy._host(page.url)!r}"
            self.trace.record_error(f"policy denied: {reason}", where="policy")
            raise PolicyDenied(reason)

    async def _execute(
        self,
        action: Action,
        *,
        fallback: bool,
        retries: int,
        allow_sensitive: bool = False,
    ) -> ActionResult:
        kind = action.kind

        if kind == "navigate":
            page = await self.browser.navigate(action.value or "")
            self._page = page
            self._check_page_allowed(page, where="navigate")
            self._scan(page.text, where="navigate")
            return ActionResult(action, ok=True, output=page.url, page=page, retries=retries)

        if kind == "read":
            page = await self.browser.read()
            self._page = page
            self._check_page_allowed(page, where="read")
            self._scan(page.text, where="read")
            return ActionResult(action, ok=True, output=page.url, page=page, retries=retries)

        if kind == "extract":
            if action.selector is None:
                return ActionResult(action, ok=False, error="extract requires a selector")
            # C17-C5: verify the live page domain before extracting content.
            live = await self.browser.read()
            self._page = live
            self._check_page_allowed(live, where="extract")
            text = await self.browser.extract(action.selector)
            self._scan(text, where="extract")
            return ActionResult(action, ok=True, output=text, page=self._page, retries=retries)

        if kind == "click":
            if action.selector is None:
                return ActionResult(action, ok=False, error="click requires a selector")
            # C21-C7: verify the live page domain BEFORE delivering the click.
            live = await self.browser.read()
            self._page = live
            self._check_page_allowed(live, where="click")
            page = await self.browser.click(action.selector, fallback=fallback)
            self._page = page
            self._check_page_allowed(page, where="click")
            self._scan(page.text, where="click")
            return ActionResult(
                action, ok=True, output=page.url, page=page, retries=retries,
                fallback_used=fallback,
            )

        if kind == "type":
            if action.selector is None:
                return ActionResult(action, ok=False, error="type requires a selector")
            # C21-C7: verify the live page domain BEFORE typing text onto the page.
            live = await self.browser.read()
            self._page = live
            self._check_page_allowed(live, where="type")
            type_fn = self.browser.type
            try:
                accepts_allow = "allow_sensitive" in inspect.signature(type_fn).parameters
            except (TypeError, ValueError):
                accepts_allow = False
            if accepts_allow:
                page = await type_fn(
                    action.selector, action.value or "", allow_sensitive=allow_sensitive
                )
            else:
                page = await type_fn(action.selector, action.value or "")
            self._page = page
            self._check_page_allowed(page, where="type")
            self._scan(page.text, where="type")
            return ActionResult(action, ok=True, output="typed", page=page, retries=retries)

        if kind == "screenshot":
            # C17-C5: verify the live page domain before capturing a screenshot.
            live = await self.browser.read()
            self._page = live
            self._check_page_allowed(live, where="screenshot")
            data = await self.browser.screenshot()
            self.trace.record_screenshot(data, label="screenshot")
            return ActionResult(action, ok=True, output=f"{len(data)} bytes", retries=retries)

        if kind == "screenshot_click":
            # Screenshot-based clicking is a LABELLED FALLBACK ONLY.
            if not action.fallback:
                return ActionResult(
                    action,
                    ok=False,
                    error=(
                        "screenshot-based clicking is a fallback; set fallback=True "
                        "to use it (prefer DOM/a11y selectors)"
                    ),
                )
            if action.selector is None:
                return ActionResult(action, ok=False, error="screenshot_click requires a selector")
            live = await self.browser.read()
            self._page = live
            self._check_page_allowed(live, where="screenshot_click")
            data = await self.browser.screenshot()
            self.trace.record_screenshot(data, label="screenshot_click")
            page = await self.browser.click(action.selector, fallback=True)
            self._page = page
            self._check_page_allowed(page, where="screenshot_click")
            self._scan(page.text, where="screenshot_click")
            return ActionResult(
                action, ok=True, output=page.url, page=page, retries=retries,
                fallback_used=True,
            )

        if kind == "wait":
            return ActionResult(action, ok=True, output="waited", retries=retries)

        return ActionResult(action, ok=False, error=f"unknown action kind: {kind!r}")

    def _scan(self, text: str | None, *, where: str) -> None:
        verdict = detect_injection(text)
        if verdict["flagged"]:
            self.trace.record_note(
                "injection_detected", where=where, reason=verdict["reason"]
            )
            raise InjectionDetected(verdict["reason"])

    # ------------------------------------------------------------------ #
    # Programmatic verification
    # ------------------------------------------------------------------ #
    async def _verify(self, cp: Checkpoint) -> tuple[bool, str]:
        if not cp.verify:
            return True, "no predicate"
        # Always evaluate against a freshly read, live page.
        try:
            page = await self.browser.read()
            self._page = page
        except Exception:  # noqa: BLE001
            page = self._page
        if page is None:
            return False, "no page to verify"

        kind = cp.verify.get("kind")
        arg = cp.verify.get("arg")

        # 07-b: the three checks are ONE set of pure functions
        # (``browser/endstate.py``), shared with a recorded task's proof.
        from ..browser import endstate as _endstate

        if kind == "url_contains":
            ok = bool(arg) and _endstate.address_contains(page.url, arg)
            return ok, f"url={page.url!r} contains {arg!r}: {ok}"

        if kind == "text_present":
            ok = bool(arg) and _endstate.text_present(page.text, arg)
            return ok, f"text_present {arg!r}: {ok}"

        if kind == "dom_has":
            ok = self._dom_has(page, arg)
            return ok, f"dom_has {arg!r}: {ok}"

        return False, f"unknown verify kind: {kind!r}"

    @staticmethod
    def _dom_has(page: Page, arg: Any) -> bool:
        from ..browser.endstate import element_present

        return element_present(page.a11y_tree, arg)

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def _persist(self, run: ComputerUseRun) -> ComputerUseRun:
        run.trace_json = self.trace.to_json()
        if self._engine is None:
            return run
        with session_scope(self._engine) as db:
            merged = db.merge(run)
            db.commit()
            db.refresh(merged)
        return merged

    def _finish(self, run: ComputerUseRun, status: str) -> ComputerUseRun:
        run.status = status
        run.steps = self._steps
        run.finished_at = utcnow()
        run.trace_json = self.trace.to_json()
        merged = self._persist(run)
        if self.event_bus is not None:
            # Fire-and-forget observability hook (best-effort; never blocks).
            try:
                import asyncio

                asyncio.ensure_future(
                    self.event_bus.publish(
                        "computeruse.run_finished",
                        {"run_id": merged.id, "status": status, "steps": merged.steps},
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        return merged
