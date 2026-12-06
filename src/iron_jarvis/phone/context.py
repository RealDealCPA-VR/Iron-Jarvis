"""Which paired phone the work being done came from (next leaps 11-a).

The phone's door (``phone/door.py``) sets :data:`FROM_PHONE` to the phone's id
around the one in-process call it makes into the daemon's app, and puts the
same id on the request's ASGI scope (``scope["ij_phone"]``). A context
variable is copied into every task and worker thread started inside that
call, so a chat turn typed on the phone, and the tools that turn runs, still
know where they came from after the request has answered. No request from the
daemon's own port can set it: only the door's code does.

The few places that refuse something to the phone read :func:`from_phone`
(the settings writer, the card answers, Emergency stop, a chat's Local only,
the tool registry), so each refusal holds whichever door the change arrives
through.

FOURTH REVIEW: work saved on a phone and run later (a schedule, a rule, a
goal, a parked run) loses :data:`FROM_PHONE` when it is saved. So the tools
held for the PC ask the opposite question as well: did a person at this PC
start this work? :data:`PC_STARTED` is set by the daemon's token check
(``daemon/auth.TokenAuthMiddleware``) for a request from this PC's own app,
never for the phone's door, and is copied into the work that request starts.
Work that runs on its own never has it: a scheduler thread, a loop started at
boot. The places where work that is nobody's runs inside a request's context
clear it (:func:`as_nobodys_work`): the start hub (every rule and every
waiter), a loop re-armed from a settings change (``daemon/app._live_rearm``),
and a parked run, which starts with the marks it was parked with
(``agents/orchestrator``).

FIFTH REVIEW: a socket the paired browser add-on holds is a person at this
PC too (its sidebar turn, ``browser/panel``), and work that arrived through
a door of its own (a destination's message, another computer, an app or a
service) carries :data:`STARTED_FROM`, so a held tool is refused there in
words that say where the work came from, not "work that runs on its own".
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Any, Callable, Iterator, TypeVar

T = TypeVar("T")

#: The paired phone's id, "" when the work did not come from a phone.
FROM_PHONE: ContextVar[str] = ContextVar("ij_from_phone", default="")
#: True for work a request from this PC's own app started (fourth review).
PC_STARTED: ContextVar[bool] = ContextVar("ij_pc_started", default=False)
#: Where work no person at this PC started came from (fifth review):
#: :data:`FROM_DESTINATION` (a message from a destination) or
#: :data:`FROM_DOOR` (another computer, app or service, through a door that
#: checks its own key); "" for work that runs on its own.
STARTED_FROM: ContextVar[str] = ContextVar("ij_started_from", default="")
FROM_DESTINATION = "destination"
FROM_DOOR = "door"


def pc_started() -> bool:
    """Did a person at this PC start the work being done? Never raises."""
    try:
        return bool(PC_STARTED.get())
    except Exception:  # noqa: BLE001
        return False


def started_from() -> str:
    """Where work no person at this PC started came from ("" when it runs
    on its own). Never raises."""
    try:
        return str(STARTED_FROM.get() or "")
    except Exception:  # noqa: BLE001
        return ""


def marks() -> tuple[str, bool, str]:
    """Where the work being done came from: ``(phone id, started at the
    PC, door it came through)``, to start later work with
    (:func:`run_with_marks`, :func:`set_marks`)."""
    return FROM_PHONE.get(), pc_started(), started_from()


def set_marks(saved: tuple) -> None:
    """Set the marks of the current context to ``saved`` (a tuple from
    :func:`marks`; a two-item tuple from before the fifth review has no
    door)."""
    FROM_PHONE.set(str(saved[0] or ""))
    PC_STARTED.set(bool(saved[1]))
    STARTED_FROM.set(str(saved[2] or "") if len(saved) > 2 else "")


def run_with_marks(saved: tuple, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Call ``fn`` in a copy of the current context whose marks are
    ``saved`` (a task it starts keeps them)."""

    def inner() -> T:
        set_marks(saved)
        return fn(*args, **kwargs)

    return copy_context().run(inner)


def as_nobodys_work(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Call ``fn`` as work no person started: no mark. A task it starts runs
    on its own (the tools held for the PC wait for the PC)."""
    return run_with_marks(("", False, ""), fn, *args, **kwargs)


#: H-6: what :func:`from_phone` answers when where the work came from
#: cannot be read: a phone (every refusal that asks holds; fails closed).
UNREADABLE = "unreadable"


def from_phone(scope: object = None) -> str:
    """The id of the paired phone this work came from, or "". Reads the
    request's scope first when one is given (``scope["ij_phone"]``), then
    the context. Never raises; a scope that cannot be read falls back to the
    context, and a context that cannot be read answers :data:`UNREADABLE`
    (H-6: every refusal that asks then refuses, fail closed)."""
    try:
        if isinstance(scope, dict):
            got = scope.get("ij_phone")
            if isinstance(got, str) and got:
                return got
        elif scope is not None:
            inner = getattr(scope, "scope", None)
            if isinstance(inner, dict):
                got = inner.get("ij_phone")
                if isinstance(got, str) and got:
                    return got
    except Exception:  # noqa: BLE001 — the scope cannot be read: the context decides
        pass
    try:
        return str(FROM_PHONE.get() or "")
    except Exception:  # noqa: BLE001 — cannot tell: a phone (fails closed)
        return UNREADABLE


@contextmanager
def nobodys_work() -> Iterator[None]:
    """Inside this block (sync, or across awaits in one task) the work being
    done has neither mark, like :func:`as_nobodys_work`."""
    phone = FROM_PHONE.set("")
    pc = PC_STARTED.set(False)
    door = STARTED_FROM.set("")
    try:
        yield
    finally:
        STARTED_FROM.reset(door)
        PC_STARTED.reset(pc)
        FROM_PHONE.reset(phone)
