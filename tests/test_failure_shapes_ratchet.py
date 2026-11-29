"""Problem reports, Phase 2a: the classifier ratchet.

Phase 1 took the owner's 30 days from 523 unclassified failed calls of 814 to
22. This holds it there: every shape in ``tests/fixtures/failure_shapes.json``
must get its kind, and none may be ``unclassified``. A shape found anywhere
becomes a new row in the same change that teaches ``harness/failure_kind``
it. The rows are written by hand (the repository is public): wording only,
every path and name made up.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from iron_jarvis.harness import failure_kind as FK

ROWS = json.loads(
    (Path(__file__).parent / "fixtures" / "failure_shapes.json").read_text(encoding="utf-8")
)["rows"]


def test_the_fixture_is_well_formed_and_covers_every_kind_but_unclassified():
    assert len(ROWS) >= 30
    kinds = {r["kind"] for r in ROWS}
    assert kinds == set(FK.KINDS) - {FK.UNKNOWN}, kinds
    for r in ROWS:
        assert set(r) == {"tool", "args", "error", "kind"}, r


@pytest.mark.parametrize("row", ROWS, ids=[f"{r['tool']}-{r['kind']}-{i}" for i, r in enumerate(ROWS)])
def test_every_known_shape_keeps_its_kind(row):
    assert FK.classify(row["tool"], row["args"], row["error"]) == row["kind"]


def test_no_row_holds_a_real_users_folder_or_project():
    """The fixture ships in a public repository: no user folder but the
    made-up `someone`, no project names from the owner's PC."""
    text = json.dumps(ROWS).lower()
    for word in ("users\\\\vr", "users/vr", "bookkeeper", "open source qb", "tax"):
        assert word not in text, word
