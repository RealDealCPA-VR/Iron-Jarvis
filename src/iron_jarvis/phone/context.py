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
"""

from __future__ import annotations

from contextvars import ContextVar

#: The paired phone's id, "" when the work did not come from a phone.
FROM_PHONE: ContextVar[str] = ContextVar("ij_from_phone", default="")


def from_phone(scope: object = None) -> str:
    """The id of the paired phone this work came from, or "". Reads the
    request's scope first when one is given (``scope["ij_phone"]``), then
    the context. Never raises."""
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
        return FROM_PHONE.get()
    except Exception:  # noqa: BLE001 — never raises
        return ""
