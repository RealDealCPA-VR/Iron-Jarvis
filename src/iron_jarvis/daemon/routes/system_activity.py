"""System activity & health-enrichment helpers for :mod:`daemon.routes.system`.

Kept separate from HTTP route registration so ``system.py`` stays concise while
preserving every helper re-export on ``daemon.routes.system``.
"""

from __future__ import annotations

import threading
import time
import weakref
from typing import Any

from sqlalchemy import event as _sa_event
from sqlalchemy.orm import Session as _SASession, object_session as _sa_object_session

from ...core.db import session_scope

#: DC-P1-3: cache ``PairingStore.paired()`` weakly per store instance, bumped
#: on any ORM mutation to ``BrowserPairing`` (at flush AND commit to close the
#: flush-before-commit window; safety TTL 15 s for out-of-band SQL writes).
#: Zero strong references to store/engine/platform.
_PAIRING_GEN_LOCK = threading.Lock()
_PAIRING_GEN = 0
_PAIRING_DIRTY_KEY = "ij_pairing_gen_dirty"
_PAIRING_LISTENER_ATTACHED = False
_PAIRED_CACHE: "weakref.WeakKeyDictionary[Any, tuple[int, float, bool]]" = weakref.WeakKeyDictionary()
_PAIRED_CACHE_MAX_AGE_S = 15.0


def _bump_pairing_gen(*_args: Any, **_kwargs: Any) -> None:
    global _PAIRING_GEN
    with _PAIRING_GEN_LOCK:
        _PAIRING_GEN += 1


def _on_pairing_write(_mapper: Any, _conn: Any, target: Any) -> None:
    _bump_pairing_gen()
    try:
        sess = _sa_object_session(target)
        if sess is not None:
            sess.info[_PAIRING_DIRTY_KEY] = True
    except Exception:  # noqa: BLE001
        pass


def _on_pairing_commit(session: Any) -> None:
    if session.info.pop(_PAIRING_DIRTY_KEY, False):
        _bump_pairing_gen()


def _ensure_pairing_listener() -> None:
    global _PAIRING_LISTENER_ATTACHED
    if _PAIRING_LISTENER_ATTACHED:
        return
    with _PAIRING_GEN_LOCK:
        if _PAIRING_LISTENER_ATTACHED:
            return
        try:
            from ...browser.models import BrowserPairing

            for ev_name in ("after_insert", "after_update", "after_delete"):
                _sa_event.listen(BrowserPairing, ev_name, _on_pairing_write)
            _sa_event.listen(_SASession, "after_commit", _on_pairing_commit)
            _PAIRING_LISTENER_ATTACHED = True
        except Exception:  # noqa: BLE001 — optional browser package
            pass


def _system_mod() -> Any:
    """Resolve the ``daemon.routes.system`` facade at call time so monkeypatches propagate."""
    from . import system as _sys

    return _sys


def _browser_health(d) -> dict[str, Any]:
    """The ``browser`` object on ``GET /health`` (v1.235.0, plan section 3.2).

    Five facts, and every one of them is a fact the user can act on:
    ``access`` (the ``browser_access`` setting they chose), ``connected`` (a live
    paired socket right now), ``paired`` (a credential exists, so the add-on has
    been approved at least once), ``host_permission`` (Chrome's all-sites grant,
    without which every page-touching tool answers PERMISSION_DENIED) and
    ``extension_installed``.

    Never raises: every enrichment sits inside the ``try``, because the dashboard
    maps a dead ``/health`` to "Daemon offline".
    """
    out: dict[str, Any] = {
        "connected": False,
        "access": "off",
        "paired": False,
        "host_permission": False,
        "extension_installed": False,
    }
    try:
        from ...browser.tools import browser_flag

        out["access"] = str(getattr(d.platform.config, "browser_access", "off") or "off")
        runtime = getattr(d.platform, "browser", None)
        if runtime is not None:
            out["connected"] = bool(browser_flag(runtime, "connected"))
            out["paired"] = bool(_system_mod()._paired_flag(runtime, browser_flag))
            out["host_permission"] = bool(browser_flag(runtime, "host_permission"))
            out["extension_installed"] = bool(out["paired"] or out["connected"])
    except Exception:  # noqa: BLE001 — health must never fail
        pass
    return out


def _paired_flag(runtime, browser_flag) -> bool:
    """Whether a pairing credential exists at all — a live socket, or the store."""
    if browser_flag(runtime, "paired"):
        return True
    store = getattr(runtime, "pairing", None)
    if store is None:
        return False
    # DC-P1-3: cache real PairingStore.paired() reads across 5 s /health polls,
    # invalidated automatically via ORM listeners on BrowserPairing. Stub test
    # doubles (or patched store.paired) bypass the cache transparently.
    use_cache = (
        type(store).__name__ == "PairingStore"
        and "paired" not in getattr(store, "__dict__", {})
    )
    gen = 0
    if use_cache:
        _ensure_pairing_listener()
        now = time.monotonic()
        with _PAIRING_GEN_LOCK:
            gen = _PAIRING_GEN
            cached = _PAIRED_CACHE.get(store)
        if (
            cached is not None
            and cached[0] == gen
            and now - cached[1] < _PAIRED_CACHE_MAX_AGE_S
        ):
            return cached[2]
    try:
        val = bool(store.paired())
    except Exception:  # noqa: BLE001 — a health row that throws is worse
        return False
    if use_cache:
        try:
            with _PAIRING_GEN_LOCK:
                # Store the PRE-query generation so a concurrent commit during
                # store.paired() forces the next reader to refresh instead of
                # poisoning the cache with a stale value under the new gen.
                _PAIRED_CACHE[store] = (gen, time.monotonic(), val)
        except TypeError:  # non-weakrefable double
            pass
    return val


def _replies_running(d) -> dict[str, int]:
    """``{"chat": n, "build": n}`` — the replies the durable turn registry is
    writing now (``durable_turns.reply_counts``). Never raises."""
    try:
        from ..durable_turns import reply_counts

        out = dict(reply_counts(getattr(d.platform, "turn_logs", None)))
    except Exception:  # noqa: BLE001 — /health must never fail
        out = {"chat": 0, "build": 0}
    sys_mod = _system_mod()
    code = sys_mod._code_counts(d)
    out["build_app"] = code["running"]
    out["waiting"] = sys_mod._replies_waiting(d) + max(
        0, int(code.get("running") or 0) - int(code.get("working") or 0)
    )
    return out


def _background_running(d) -> dict[str, int]:
    """``{"workflows": n, "media": n}`` (v1.455.0, Wave F item 11). Never raises."""
    try:
        from ..background_counts import background_running

        return background_running(d)
    except Exception:  # noqa: BLE001 — /health must never fail
        return {"workflows": 0, "media": 0}


def _with_grok_sign_in(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """v1.420.0 (C6.8): enrich the Grok CLI row with ``installed`` / ``signed_in`` / ``sign_in_fix``."""
    try:
        for row in rows:
            if row.get("provider") == "grok-cli" and "signed_in" not in row:
                from ...providers.cli_detect import grok_login_status

                row.update(grok_login_status())
    except Exception:  # noqa: BLE001 — /health must never fail
        pass
    return rows


def _replies_waiting(d) -> int:
    """Daemon-owned replies (chat and Chat › Code) parked on the user. Never raises (0)."""
    try:
        from ...core.turns import TURNS
        from ..durable_turns import running_replies

        approvals = getattr(d.platform, "approvals", None)
        pending = approvals.pending_ids() if approvals is not None else []
        rows = running_replies(
            getattr(d.platform, "turn_logs", None), TURNS.thread_states(), pending
        )
        return sum(1 for r in rows if r.get("waiting"))
    except Exception:  # noqa: BLE001 — /health must never fail
        return 0


def _code_counts(d) -> dict[str, Any]:
    """``hosted/news.counts``: Build › Code replies running / working / the tools' names. Never raises."""
    try:
        from ...hosted.news import counts

        return counts(d.platform)
    except Exception:  # noqa: BLE001
        return {"running": 0, "working": 0, "tools": []}


def _code_serving(d) -> dict[str, Any]:
    """``hosted/programs.serving_counts``: Build › Code sessions running a started program. Never raises."""
    try:
        from ...hosted.programs import serving_counts

        return serving_counts(d.platform)
    except Exception:  # noqa: BLE001
        return {"serving": 0, "tools": []}


def activity_snapshot(d, *, own_session: str = "", own_reply: bool = False) -> dict[str, Any]:
    """What the daemon is busy with RIGHT NOW (v1.226.0, contract C6).

    17-b: ``own_session`` / ``own_reply`` leave the CALLER out of ``working``
    only (the run whose session that is, or one chat reply being written).
    """
    from sqlmodel import select

    from ...core.models import Session, SessionStatus
    from ...workflows.models import LIVE_RUN_STATUSES, PARKED_RUN_STATUSES, WorkflowRunRecord, real_runs

    with session_scope(d.platform.engine) as db:
        live_sessions = list(
            db.exec(
                select(Session.id, Session.origin).where(
                    Session.status.in_([SessionStatus.ACTIVE, SessionStatus.QUEUED])  # type: ignore[attr-defined]
                )
            )
        )
        sessions = len(live_sessions)
        run_states = list(
            db.exec(
                select(WorkflowRunRecord.status).where(
                    WorkflowRunRecord.status.in_(  # type: ignore[attr-defined]
                        list(LIVE_RUN_STATUSES)
                    ),
                    real_runs(),  # leap 06-b review: a rehearsal is no workflow's run
                )
            )
        )
    writing = sum(1 for st in run_states if st not in PARKED_RUN_STATUSES)
    from ...core.turns import CHAT_INFLIGHT

    chat_replies = CHAT_INFLIGHT.count()
    busy_panes = 0
    working_panes = 0
    busy_pane_clis: list[str] = []
    try:
        for info in d.platform.terminals.list():
            if info.get("alive") is False:
                continue
            if info.get("state") in ("working", "blocked"):
                busy_panes += 1
                if info.get("state") == "working":
                    working_panes += 1
                cli = info.get("agent_cli")
                if cli:
                    busy_pane_clis.append(str(cli))
    except Exception:  # noqa: BLE001 — an unreadable pane list is "none known", never a 500
        pass
    sys_mod = _system_mod()
    code = sys_mod._code_counts(d)
    serving = sys_mod._code_serving(d)
    return {
        "active_sessions": sessions,
        "running_workflow_runs": len(run_states),
        "writing_workflow_runs": writing,
        "chat_replies": chat_replies,
        "busy_panes": busy_panes,
        "busy_pane_clis": busy_pane_clis,
        "code_replies": code["running"],
        "code_tools": code["tools"],
        "code_serving": serving["serving"],
        "code_serving_tools": serving["tools"],
        "busy": bool(
            sessions or run_states or chat_replies or busy_panes or code["running"] or serving["serving"]
        ),
        "keep_awake": bool(getattr(d.platform.config, "keep_awake", True)),
        "working": sys_mod._working(
            d,
            [s for s in live_sessions if not own_session or str(s[0]) != own_session],
            writing,
            chat_replies,
            working_panes,
            own_reply=own_reply,
        )
        or code["working"] > 0,
        "night_shift": sys_mod._night_shift_awake(d),
    }


def _night_shift_awake(d) -> bool:
    """``harness/night.awake_needed`` for this daemon, or a self-fix waiting for its night check. Never raises."""
    try:
        from ...harness.night import awake_needed

        if awake_needed(d.platform.engine, d.platform.config):
            return True
        from ...improve.self_fix import proof_waiting

        return bool(proof_waiting(d.platform.engine, d.platform.config))
    except Exception:  # noqa: BLE001
        return False


def _working(
    d,
    live_sessions: list[Any],
    writing: int,
    chat_replies: int,
    working_panes: int,
    *,
    own_reply: bool = False,
) -> bool:
    """WORK THAT RUNS BY ITSELF (v1.391.0 review). Never raises."""
    try:
        from ...core.turns import TURNS
        from ..durable_turns import running_replies

        approvals = getattr(d.platform, "approvals", None)
        pending = approvals.pending_ids() if approvals is not None else []
        rows = running_replies(getattr(d.platform, "turn_logs", None), TURNS.thread_states(), pending)
        replies_working = sum(1 for r in rows if not r.get("waiting"))
        replies_working += max(0, int(chat_replies) - len(rows))
    except Exception:  # noqa: BLE001
        replies_working = int(chat_replies)
    if own_reply:
        replies_working = max(0, replies_working - 1)
    try:
        from ...agents.runtime import _ask_timeout_for

        approvals = getattr(d.platform, "approvals", None)
        sessions_working = 0
        for sid, origin in live_sessions:
            parked = (
                approvals is not None
                and _ask_timeout_for(str(origin or "")) is None
                and bool(approvals.pending_for(str(sid)))
            )
            if not parked:
                sessions_working += 1
    except Exception:  # noqa: BLE001
        sessions_working = len(live_sessions)
    return bool(replies_working or sessions_working or writing or working_panes)
