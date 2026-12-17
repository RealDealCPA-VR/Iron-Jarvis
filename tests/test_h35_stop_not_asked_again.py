"""H-35, part G: Emergency stop asks a computer that could not be asked
about its first row once, never again about its other rows.

``harness/peer_code.ask_to_stop`` asks each computer about the work this
computer sent it, one row at a time. After an answer that says the computer
could not be asked at all (``_STOP_SAME_FOR_ALL``: unpaired, no token, no
answer, not reached, too old), its other rows get that same answer without a
second ask. The H-33 validator cut that skip and the H-33 tests stayed green
(31 passed): this file pins it. Nothing reaches another computer: the one
ask (``_stop_answer``) and the row's mark are stood in for here.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.harness import peer_code as PC


def _rows(*peers: str) -> list[dict]:
    return [{"id": f"row{i}", "peer_id": p, "computer": p, "state": PC.SENT} for i, p in enumerate(peers, 1)]


def _stand_ins(monkeypatch, answers: dict[str, str]) -> tuple[list[str], dict[str, dict]]:
    asked: list[str] = []
    marks: dict[str, dict] = {}

    async def stop_answer(_platform, row):
        asked.append(row["id"])
        kind = answers[row["peer_id"]]
        return kind, f"Nothing was stopped: {row['computer']} said {kind}.", ""

    def mark(_engine, row_id, mark, *, only_sweep=""):
        marks[row_id] = dict(mark or {})

    monkeypatch.setattr(PC, "_stop_answer", stop_answer)
    monkeypatch.setattr(PC, "_mark_stop", mark)
    return asked, marks


@pytest.mark.parametrize("kind", PC._STOP_SAME_FOR_ALL)
async def test_a_computer_that_could_not_be_asked_is_not_asked_again(monkeypatch, kind):
    asked, marks = _stand_ins(monkeypatch, {"desk": kind})
    rows = _rows("desk", "desk", "desk")
    await PC.ask_to_stop(SimpleNamespace(engine=None, event_bus=None), "sweep1", rows)
    # Asked once, about its first row; every row has that same answer.
    assert asked == ["row1"]
    assert sorted(marks) == ["row1", "row2", "row3"]
    assert {m["kind"] for m in marks.values()} == {kind}
    assert len({m["why"] for m in marks.values()}) == 1


async def test_a_computer_that_answered_is_asked_about_each_row(monkeypatch):
    """The control: an answer about ONE row (stopped) is no answer for the
    others, so each row is asked."""
    asked, marks = _stand_ins(monkeypatch, {"desk": "stopped"})
    await PC.ask_to_stop(SimpleNamespace(engine=None, event_bus=None), "sweep1", _rows("desk", "desk", "desk"))
    assert asked == ["row1", "row2", "row3"]
    assert {m["kind"] for m in marks.values()} == {"stopped"}


async def test_one_computer_that_could_not_be_asked_never_spares_another(monkeypatch):
    asked, marks = _stand_ins(monkeypatch, {"desk": "unreached", "attic": "stopped"})
    await PC.ask_to_stop(SimpleNamespace(engine=None, event_bus=None), "sweep1",
                         _rows("desk", "attic", "desk", "attic"))
    assert sorted(asked) == ["row1", "row2", "row4"]
    assert marks["row3"]["kind"] == "unreached" and marks["row4"]["kind"] == "stopped"
