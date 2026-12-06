"""WORK THAT ASKS NO MODEL (idea 09, phase 09-c).

A workflow's "Wait until" may look at something every 15 minutes for up to
30 days, by itself (master plan R4.21: "checks at most every 15 minutes, each
counted against the run's limits, and stop near account limits"). Its check
calls ONE tool that only reads. Most such tools ask no model, but a tool may
say it only reads and still ask one (``consult`` does), and every such call
spends an account the user may need for their own work.

So a check is made inside :func:`scope`, and the router refuses EVERY model
request made inside it, ``complete`` and ``stream`` alike (MIRROR NOTE,
lock-step), before it resolves a provider, probes, spends or publishes
anything. A helper agent a tool starts inside the scope inherits it
(``asyncio.create_task`` and ``asyncio.to_thread`` copy a ContextVar), so it
asks no model either. The scope remembers what was refused, so the wait says
so and stops instead of looking again.

A ContextVar, set and reset around ONE call in the task that makes it. Unset
everywhere else: no other model call changes.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

from .adapters.base import ProviderError


@dataclass
class NoModelScope:
    """One scope's state: ``why`` reads in the refusal; ``refused`` is the
    refusal's words once a model was asked inside ("" = none was)."""

    why: str
    refused: str = ""


_SCOPE: ContextVar["NoModelScope | None"] = ContextVar("ij_no_model", default=None)

#: The words a model request inside a check is refused with.
REFUSAL_WORDS = "{why} asks no model, so this request was not sent"
#: What a "Wait until"'s check is called in the refusal.
WAIT_CHECK = "A Wait until's check"


class NoModelHere(ProviderError):
    """A model was asked inside :func:`scope`. Never failed over, never
    retried: no model may answer here."""

    no_failover = True

    def __init__(self, words: str) -> None:
        super().__init__(words, transient=False)


@contextlib.contextmanager
def scope(why: str = WAIT_CHECK) -> Iterator[NoModelScope]:
    """Refuse every model request made inside. Yields the scope, whose
    ``refused`` says whether one was asked. Never raises on the way out."""
    held = NoModelScope(why=str(why or WAIT_CHECK))
    token = _SCOPE.set(held)
    try:
        yield held
    finally:
        with contextlib.suppress(Exception):
            _SCOPE.reset(token)


def refuse_here() -> None:
    """The router's gate: raise :class:`NoModelHere` inside a scope, and note
    it on the scope; nothing outside one."""
    held = _SCOPE.get()
    if held is None:
        return
    words = REFUSAL_WORDS.format(why=held.why)
    held.refused = words
    raise NoModelHere(words)


__all__ = ["NoModelHere", "NoModelScope", "REFUSAL_WORDS", "WAIT_CHECK", "refuse_here", "scope"]
