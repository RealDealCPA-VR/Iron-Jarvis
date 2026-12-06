"""H-5: two small seams for pinning that Emergency stop holds every step of
the pull-request watch (``daemon/routes/ci_watch``, ``hosted/ci_fix_app``).

* :class:`GitRuns` counts every git the watch runs (``branches.run_git``,
  the one door every git call of a coding session goes through).
* :func:`stop_after` presses Emergency stop THE REAL WAY (the config's
  ``autonomy_kill_switch``, the flag every refusing layer reads) right after
  the ``nth`` call of a step returns: the stop lands while that step ran, as
  a press in the middle of a pass does. The step itself runs for real (git,
  the fake gh); nothing that refuses is stubbed.
"""

from __future__ import annotations

from typing import Any

from iron_jarvis.harness import branches as B


class GitRuns:
    """Every git call from here on (``args`` lists), and the count at the
    moment Emergency stop was pressed (:func:`stop_after` marks it)."""

    def __init__(self, monkeypatch: Any) -> None:
        self.calls: list[list[str]] = []
        self.at_stop: "int | None" = None
        real = B.run_git

        def counting(args, *a, **k):
            self.calls.append([str(x) for x in args])
            return real(args, *a, **k)

        monkeypatch.setattr(B, "run_git", counting)

    def __len__(self) -> int:
        return len(self.calls)

    def since_stop(self) -> list[list[str]]:
        assert self.at_stop is not None, "Emergency stop was never pressed"
        return self.calls[self.at_stop:]


def stop_after(monkeypatch: Any, owner: Any, name: str, config: Any, *, nth: int = 1,
               gits: "GitRuns | None" = None) -> list[int]:
    """Wrap ``owner.name``: its ``nth`` call runs, then Emergency stop is on.
    Returns the list of calls made (its length is the count)."""
    real = getattr(owner, name)
    made: list[int] = []

    def wrapped(*a, **k):
        try:
            return real(*a, **k)
        finally:
            made.append(1)
            if len(made) == nth:
                config.autonomy_kill_switch = True
                if gits is not None:
                    gits.at_stop = len(gits)

    monkeypatch.setattr(owner, name, wrapped)
    return made
