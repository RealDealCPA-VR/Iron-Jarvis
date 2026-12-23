"""Shared session adapter and execution helpers across Chat › Code and Build › Code routes.

Unifies duplicated execution pipelines across:
* ``build_git.py`` vs ``build_app_git.py``
* ``build_evidence.py`` vs ``build_app_evidence.py``
* ``build_attempts.py`` vs ``build_app_council.py``
* ``board_act.py`` vs ``merge_any.py``

All route URLs, per-surface wording deltas, folder-lock ownership sites, and
request-task attribute reads remain in their owning route modules.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Protocol, runtime_checkable

from fastapi.responses import JSONResponse, Response

from ...core.failures import plain_failure
from ...core.ids import utcnow
from ...harness import attempts as A
from ...harness import branches as B
from ...harness import evidence as E
from ...phone import presses as P

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Unified CodingSessionAdapter protocol + concrete adapters
# ---------------------------------------------------------------------------


@runtime_checkable
class CodingSessionAdapter(Protocol):
    """Minimal contract shared by Chat › Code and Build › Code git actions."""

    session_id: str
    kind: Literal["code", "tool"]
    where_label: str
    discard_subject: str

    def record_git(self, facts: dict[str, str], **changes: Any) -> None: ...

    def settle(self, verdict: str, how: str) -> None: ...

    def branch_for_press(self, done: dict[str, Any]) -> str: ...


@dataclass(slots=True)
class CodeSessionAdapter:
    """Adapter for a Chat › Code session (``routes/build_git.py``)."""

    session_id: str
    engine_of: Callable[[], Any]
    setup_of: Callable[[Any], dict[str, Any]]
    facts: dict[str, str] | None = None
    kind: Literal["code", "tool"] = "code"
    where_label: str = ""
    discard_subject: str = "The worktree"

    def record_git(self, facts: dict[str, str], **changes: Any) -> None:
        from ...harness import sessions as S

        engine = self.engine_of()
        row = S.get_row(engine, self.session_id)
        fresh = (B.facts_of(self.setup_of(row)) if row is not None else None) or facts
        merged = {**fresh, **{k: v for k, v in changes.items() if v is not None}}
        S.update(engine, self.session_id, setup={B.SETUP_KEY: merged})

    def settle(self, verdict: str, how: str) -> None:
        from ...harness import scoreboard as SB

        SB.settle_session(self.engine_of(), self.session_id, verdict, how)

    def branch_for_press(self, done: dict[str, Any]) -> str:
        return str((self.facts or {}).get("branch") or done.get("branch") or "")


@dataclass(slots=True)
class HostedSessionAdapter:
    """Adapter for a Build › Code session (``routes/build_app_git.py``)."""

    session_id: str
    engine: Any
    kind: Literal["code", "tool"] = "tool"
    where_label: str = "build_code"
    discard_subject: str = "Its copy of the folder"

    def record_git(self, facts: dict[str, str], **changes: Any) -> None:
        from ...hosted import store

        store.merge_git(self.engine, self.session_id, dict(changes))

    def settle(self, verdict: str, how: str) -> None:
        from ...harness import scoreboard as SB

        SB.settle_session(self.engine, self.session_id, verdict, how)

    def branch_for_press(self, done: dict[str, Any]) -> str:
        branch = str(done.get("branch") or "")
        if branch:
            return branch
        from ...hosted import session_git as SG
        from ...hosted import store

        try:
            return str(SG.record_of(store.get(self.engine, self.session_id)).get("branch") or "")
        except Exception:  # noqa: BLE001 — the row stands without it
            return ""


# ---------------------------------------------------------------------------
# 2. Shared git action helpers (build_git + build_app_git)
# ---------------------------------------------------------------------------


def git_refused_response(exc: B.GitRefused) -> JSONResponse:
    """Standard JSON refusal for ``B.GitRefused`` with optional technical details."""
    content: dict[str, Any] = {"detail": str(exc)}
    if exc.details:
        content["details"] = exc.details
    return JSONResponse(status_code=exc.status, content=content)


def branch_status_payload(
    facts: dict[str, str],
    events: list[dict[str, Any]],
    *,
    closes: str = "",
) -> dict[str, Any]:
    """Shared branch status payload with uncommitted files list and deterministic draft."""
    from ...hosted import session_git as SG

    st = B.status(facts, closes=closes) if closes else B.status(facts)
    files: list[dict[str, Any]] = []
    if st.get("exists"):
        files = [
            {"rel": f["rel"], "status": f["status"], "ticked": True}
            for f in SG.changed_files(facts["worktree"])[: SG.MAX_LISTED]
        ]
    return {
        **st,
        "kind": "branch",
        "files": files,
        "draft": SG.draft_message(events, [f["rel"] for f in files]),
    }


def format_discard_note(done: dict[str, Any], branch: str, *, subject: str) -> str:
    """Shared discard note for Chat › Code ('The worktree') and Build › Code ('Its copy of the folder')."""
    note = (
        f"{subject} is in Iron Jarvis's trash and the branch {branch} is kept."
        if done.get("moved")
        else f"{subject} was already gone; the branch {branch} is kept."
    )
    if done.get("leftover"):
        note += (
            f" Some of its files were in use and stayed at {done['leftover']}; the full copy "
            "is in the trash, so that folder can be deleted once nothing uses it."
        )
    return note


async def note_phone_press(
    platform: Any,
    action: str,
    sid: str,
    done: Any,
    *,
    where: str = "",
    branch: str = "",
    resolve_branch: Callable[[], str] | None = None,
    require_pressed_on: bool = False,
) -> Any:
    """Record a ``phone.pressed`` activity row when a phone press succeeded; returns ``done``."""
    if not isinstance(done, dict):
        return done
    if require_pressed_on and not P.pressed_on():
        return done
    resolved = branch or str(done.get("branch") or "")
    if not resolved and resolve_branch is not None:
        resolved = await asyncio.to_thread(resolve_branch)
    kwargs: dict[str, Any] = {
        "thread_id": sid,
        "branch": resolved,
        "url": str(done.get("url") or "") if action == "pull_request" else "",
    }
    if where:
        kwargs["where"] = where
    await P.note(platform, action, **kwargs)
    return done


def run_branch_commit(
    adapter: CodingSessionAdapter,
    facts: dict[str, str],
    message: str,
    *,
    include_status: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Commit worktree changes, settle coding record, and preserve caller return shape."""
    done = B.commit(facts, message)
    adapter.settle("kept", "committed")
    out = dict(done)
    if include_status:
        out["status"] = B.status(facts)
    if extra:
        out.update(extra)
    return out


def run_branch_push(
    adapter: CodingSessionAdapter,
    facts: dict[str, str],
    *,
    include_status: bool = False,
) -> dict[str, Any]:
    """Push session branch, record push facts + phone provenance, and preserve return shape."""
    done = B.push(facts)
    adapter.record_git(
        facts,
        remote=done["remote"],
        pushed_at=utcnow().isoformat(),
        **P.facts_for("push"),
    )
    if include_status:
        return {**done, "status": B.status(facts)}
    return done


def run_branch_pr(
    adapter: CodingSessionAdapter,
    facts: dict[str, str],
    title: str,
    body: str,
) -> dict[str, Any]:
    """Open pull request on branch, record PR metadata, and settle coding record."""
    done = B.create_pr(facts, title, body)
    adapter.record_git(
        facts,
        pr_url=done["url"],
        pr_number=str(done["number"]),
        pushed_at=utcnow().isoformat() if done.get("pushed") else None,
        **P.facts_for("pull_request"),
    )
    adapter.settle("kept", "pull_request")
    return done


def run_branch_merge(
    adapter: CodingSessionAdapter,
    facts: dict[str, str],
) -> dict[str, Any]:
    """Merge branch into base, record merge metadata, settle record, and offer cleanup."""
    done = B.merge(facts)
    adapter.record_git(
        facts,
        merged_at=utcnow().isoformat(),
        merged_into=done["into"],
        merge_commit=done["commit"],
        **P.facts_for("merge"),
    )
    adapter.settle("kept", "merged")
    return {**done, "offer_remove": True}


# ---------------------------------------------------------------------------
# 3. Shared Show-me / evidence helpers (build_evidence + build_app_evidence)
# ---------------------------------------------------------------------------


async def run_show_me(
    home: Any,
    config: Any,
    sid: str,
    turn_id: str,
    address: str,
    lock: asyncio.Lock,
    *,
    get_current: Callable[[], Awaitable[Any]],
    still: Callable[[], Awaitable[str]],
    save_record: Callable[[dict[str, Any]], Awaitable[bool]],
    scope_ctx: Callable[[], Any] = nullcontext,
    pre_capture_check: Callable[[], Awaitable[JSONResponse | None]] | None = None,
    post_capture_check: Callable[[], Awaitable[JSONResponse | None]] | None = None,
    log_label: str = "session",
) -> Any:
    """Shared Show-me capture, error mapping, persistence, and one-time offer pipeline."""
    async with lock:
        with scope_ctx():
            try:
                current = await get_current()
                if pre_capture_check is not None:
                    blocked = await pre_capture_check()
                    if blocked is not None:
                        return blocked
                rec = await E.take_after_now(home, sid, turn_id, address, current, still=still)
            except E.Refused as exc:
                return JSONResponse(status_code=409, content={"detail": str(exc)})
            except E.PictureProblem as exc:
                return JSONResponse(status_code=409, content={"detail": f"No picture: {E._plain(str(exc))}"})  # noqa: SLF001
            except Exception:  # noqa: BLE001 — said, never a made-up picture
                E.log.warning("Show me failed for %s %s", log_label, sid, exc_info=True)
                return JSONResponse(
                    status_code=409,
                    content={"detail": "No picture: it could not be taken. Try again in a moment."},
                )
        if post_capture_check is not None:
            raced = await post_capture_check()
            if raced is not None:
                return raced
        saved = await save_record(rec)
        if not saved:
            return JSONResponse(
                status_code=409,
                content={"detail": "The picture was taken but could not be kept on the reply. Try again."},
            )
    offer = E.offer_due(config)
    if offer:
        await asyncio.to_thread(E.mark_offered, home)
    return {"evidence": rec, "offer": offer}


async def serve_evidence_picture(
    home: Any,
    sid: str,
    turn_id: str,
    item: str,
    *,
    allow_jpeg: bool,
    not_kept_detail: str,
) -> Any:
    """Read a kept evidence picture off the loop and return an image Response or 404."""
    path = await asyncio.to_thread(E.picture_file, home, sid, turn_id, item)
    if path is None:
        return JSONResponse(status_code=404, content={"detail": not_kept_detail})
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        return JSONResponse(status_code=404, content={"detail": not_kept_detail})
    media = "image/jpeg" if (allow_jpeg and path.suffix == ".jpg") else "image/png"
    return Response(content=data, media_type=media)


# ---------------------------------------------------------------------------
# 4. Shared council / attempts helpers (build_attempts + build_app_council)
# ---------------------------------------------------------------------------


async def prepare_and_keep_plan(
    d: Any,
    host_id: str,
    question: str,
    seats: list[dict[str, str]],
    *,
    mutate_prep: Callable[[Any], None] | None = None,
) -> Any:
    """Prepare a council start card, apply optional surface mutation, and cache it."""
    from ...harness import council as _C

    try:
        prep = await _C.prepare(d, host_id, question, seats)
    except _C.CouncilRefused as exc:
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
    if mutate_prep is not None:
        mutate_prep(prep)
    _C.keep_plan(prep)
    return prep.card()


async def verify_and_take_plan(
    d: Any,
    host_id: str,
    shown: Any,
    question: str,
) -> tuple[Any | None, JSONResponse | None]:
    """Re-prepare ``shown`` against live state and verify nothing changed since the card."""
    from ...harness import council as _C

    try:
        now = await _C.prepare(d, host_id, question, shown.seats_in)
    except _C.CouncilRefused as exc:
        return None, JSONResponse(status_code=exc.status, content={"detail": str(exc)})
    what = _C.changed(shown, now)
    if what:
        return None, JSONResponse(status_code=409, content={"detail": _C.PLAN_CHANGED.format(what=what)})
    return now, None


def attempt_error_response(
    exc: Exception,
    *,
    git_busy_match: str = "",
    git_busy_override: str = "",
    include_details: bool = False,
) -> JSONResponse:
    """Map ``AttemptsRefused`` or status-bearing lock refusals to JSONResponse; re-raise others."""
    if isinstance(exc, A.AttemptsRefused):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        if git_busy_override and git_busy_match and str(exc) == git_busy_match:
            return JSONResponse(status_code=409, content={"detail": git_busy_override})
        content: dict[str, Any] = {
            "detail": plain_failure("That could not be done right now. Try again in a moment.", exc)
        }
        if include_details and getattr(exc, "details", ""):
            content["details"] = exc.details  # type: ignore[attr-defined]
        return JSONResponse(status_code=status, content=content)
    raise exc


# ---------------------------------------------------------------------------
# 5. Shared coding card resolution & landing start (board_act + merge_any)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ResolvedSessionCard:
    """Resolved coding session backing either a ``code:<id>`` or ``tool:<id>`` card."""

    kind: Literal["code", "tool"]
    cid: str
    row: Any
    facts: dict[str, str]
    key: str
    folder: str


def resolve_session_card(
    engine: Any,
    kind: str,
    cid: str,
    *,
    reject_hidden: bool = False,
    reject_council_attempt: bool = False,
) -> tuple[ResolvedSessionCard | None, str]:
    """Load row, branch facts, landing key, and folder for a ``code`` or ``tool`` card.

    Returns ``(card, "")`` on success or ``(None, reason_code)`` where ``reason_code``
    is one of ``"missing"``, ``"hidden"``, ``"council_attempt"``, ``"archived"``,
    or ``"no_branch"``.
    """
    from ...harness import sessions as S
    from . import night_land as NL

    if kind == "code":
        row = S.get_row(engine, cid)
        if row is None:
            return None, "missing"
        if reject_hidden:
            from ...harness.council_hosts import is_hidden

            if is_hidden(row):
                return None, "hidden"
        facts = B.facts_of(S._setup(row))  # noqa: SLF001
        key, folder = cid, S.checkout_of(row)
        card_kind: Literal["code", "tool"] = "code"
    else:
        from ...hosted import session_git as SG
        from ...hosted import store as HSTORE

        row = HSTORE.get(engine, cid)
        if row is None:
            return None, "missing"
        if reject_council_attempt and str(getattr(row, "council_of", "") or ""):
            return None, "council_attempt"
        facts = SG.facts_of(row)
        key, folder = NL.HOSTED_PREFIX + cid, SG.checkout_of(row)
        card_kind = "tool"
    if getattr(row, "archived_at", None) is not None:
        return None, "archived"
    if not facts:
        return None, "no_branch"
    return ResolvedSessionCard(kind=card_kind, cid=cid, row=row, facts=facts, key=key, folder=folder), ""


async def start_verified_landing(
    d: Any,
    key: str,
    target: dict[str, Any] | None,
    preview_id: str,
    fresh_payload: dict[str, Any],
    tool_sids: list[str],
    *,
    fallback_base: str = "",
) -> Any:
    """Verify ``preview_id``, hold any Build › Code sessions, and start landing with guaranteed release."""
    from ...harness import landing as L
    from . import board_act as BA
    from . import night_land as NL

    if target is None or not target.get("id") or target["id"] != preview_id:
        base = str((target or {}).get("base") or fallback_base or "") or "your branch"
        return JSONResponse(
            status_code=409,
            content={"detail": L.CHANGED_SINCE.format(base=base), "preview": fresh_payload},
        )
    if target.get("blocked"):
        return JSONResponse(
            status_code=409,
            content={"detail": target["blocked"], "preview": fresh_payload},
        )
    held: list[Callable[[], None]] = []
    own: dict[str, str] = {}

    def release_all() -> None:
        while held:
            r = held.pop()
            try:
                r()
            except Exception:  # noqa: BLE001 — every hold is given back
                log.warning("a merge's hold could not be given back", exc_info=True)

    try:
        for sid in dict.fromkeys(tool_sids):
            release, why = await BA._hold_tool(d, sid)  # noqa: SLF001
            if release is None:
                release_all()
                return JSONResponse(status_code=409, content={"detail": why})
            held.append(release)
            own[sid] = BA.CLAIM_MERGE
        resp = await NL.start_landing(
            d,
            key,
            target,
            preview_id,
            on_end=release_all if held else None,
            own_holds=own or None,
        )
    except BaseException:
        release_all()
        raise
    if held and getattr(resp, "status_code", 0) != 202:
        release_all()
    return resp


__all__ = [
    "CodeSessionAdapter",
    "CodingSessionAdapter",
    "HostedSessionAdapter",
    "ResolvedSessionCard",
    "attempt_error_response",
    "branch_status_payload",
    "format_discard_note",
    "git_refused_response",
    "note_phone_press",
    "prepare_and_keep_plan",
    "resolve_session_card",
    "run_branch_commit",
    "run_branch_merge",
    "run_branch_pr",
    "run_branch_push",
    "run_show_me",
    "serve_evidence_picture",
    "start_verified_landing",
    "verify_and_take_plan",
]
