"""Problem reports, Phase 3: "the problem you sent is fixed".

* a release that fixes a reported problem carries a row in
  ``problem_report.FIXED_IN``; a version that has it knows, with no network;
* the user who SENT it is told once on Improvements, then never again;
* a waiting or set-aside card for a fixed problem goes away; failures from
  before the fix never bring it back, enough after it do, and the card says
  it still happens after the fix;
* a fix recorded for a newer version than this one changes nothing.
"""

from __future__ import annotations

import importlib
import json
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis import __version__
from iron_jarvis.core.db import session_scope
from iron_jarvis.improve import problem_cards as C
from iron_jarvis.improve import problem_report as PR
from iron_jarvis.improve.report_models import ProblemReportRecord

from tests.test_problem_reports_p2c import FAULT, NOW, _cards, _fail, _run, desk  # noqa: F401 - the fixture

collect = importlib.import_module("iron_jarvis.inbox.collect")


def test_every_recorded_fix_is_a_fingerprint_and_a_version_already_released():
    for fp, version in PR.FIXED_IN.items():
        assert re.fullmatch(r"[0-9a-f]{12}", fp), fp
        assert PR.version_tuple(version), version
        assert PR.version_tuple(version) <= PR.version_tuple(__version__), (fp, version)


def test_a_fix_counts_only_in_a_version_that_has_it(monkeypatch):
    monkeypatch.setattr(PR, "FIXED_IN", {"aaaaaaaaaaaa": "1.0.0", "bbbbbbbbbbbb": "99.0.0"})
    assert PR.fixed_here("aaaaaaaaaaaa") == "1.0.0"
    assert PR.fixed_here("bbbbbbbbbbbb") == ""
    assert PR.fixed_here("cccccccccccc") == ""


def _waiting(desk) -> str:
    _fail(desk, _run(desk), "read_document", FAULT, 3, start=60)
    (fp,) = C.refresh(desk.engine, now=NOW)
    return fp


def _fixed_now(monkeypatch, fp: str) -> None:
    monkeypatch.setattr(PR, "FIXED_IN", {fp: __version__})


def _inbox(desk) -> dict:
    return collect.collect(SimpleNamespace(platform=desk.platform))


def test_a_problem_you_sent_is_told_once_when_this_version_fixes_it(desk, monkeypatch):
    fp = _waiting(desk)
    monkeypatch.setattr(C, "search_existing", lambda report: "")
    client = TestClient(desk.app)
    assert client.post(f"/problem-reports/{fp}/send").status_code == 200
    assert _inbox(desk)["fixed"] == []  # not fixed yet
    _fixed_now(monkeypatch, fp)
    C.refresh(desk.engine, now=NOW)
    (line,) = _inbox(desk)["fixed"]
    assert line["fingerprint"] == fp
    assert line["words"].startswith("The problem you sent on ")
    assert line["words"].endswith(f"(“read document”) is fixed in v{__version__}.")
    assert _inbox(desk)["fixed"] == [line]  # reading changes nothing
    got = client.post("/problem-reports/fixed/seen", json={"fingerprints": [fp]})
    assert got.status_code == 200 and got.json() == {"told": 1}
    assert _inbox(desk)["fixed"] == []
    assert client.post("/problem-reports/fixed/seen", json={"fingerprints": [fp]}).json() == {"told": 0}


def test_a_problem_you_never_sent_is_not_announced_and_its_card_goes_away(desk, monkeypatch):
    fp = _waiting(desk)
    _fixed_now(monkeypatch, fp)
    C.refresh(desk.engine, now=NOW)
    assert _cards(desk) == []
    assert C.get(desk.engine, fp).status == C.FIXED
    assert _inbox(desk)["fixed"] == []


def test_a_set_aside_card_for_a_fixed_problem_stays_away(desk, monkeypatch):
    fp = _waiting(desk)
    C.answer(desk.engine, fp, C.DISMISSED)
    _fixed_now(monkeypatch, fp)
    C.refresh(desk.engine, now=NOW)
    assert C.get(desk.engine, fp).status == C.FIXED and _inbox(desk)["fixed"] == []


def test_only_failures_after_the_fix_bring_it_back_and_the_card_says_so(desk, monkeypatch):
    fp = _waiting(desk)
    _fixed_now(monkeypatch, fp)
    noted = NOW - timedelta(minutes=30)
    C.refresh(desk.engine, now=noted)  # the fix is noted 30 minutes ago
    _fail(desk, "session_run1", "read_document", FAULT, 5, start=90)  # all from BEFORE the fix
    assert C.refresh(desk.engine, now=NOW) == [] and _cards(desk) == []
    _fail(desk, "session_run1", "read_document", FAULT, 3, start=0)  # 3 after it
    assert C.refresh(desk.engine, now=NOW) == [fp]
    (card,) = _cards(desk)
    assert card.count == 3 and card.fixed_in == __version__
    (it,) = [i for i in _inbox(desk)["items"] if i["kind"] == collect.KIND_REPORT]
    assert it["why"].startswith(f"It still happens after the fix in v{__version__}: seen 3 times since then.")


def test_a_problem_first_seen_on_the_version_that_fixes_it_is_no_card(desk, monkeypatch):
    fp = PR.fingerprint("read_document", "harness", "harness.ValueError@documents.readers")
    _fixed_now(monkeypatch, fp)
    _fail(desk, _run(desk), "read_document", FAULT, 3)
    assert C.refresh(desk.engine, now=NOW) == [] and _cards(desk) == []
    assert C.get(desk.engine, fp).status == C.FIXED


def test_a_fix_in_a_newer_version_changes_nothing_here(desk, monkeypatch):
    fp = _waiting(desk)
    monkeypatch.setattr(PR, "FIXED_IN", {fp: "99.0.0"})
    C.refresh(desk.engine, now=NOW)
    assert [c.id for c in _cards(desk)] == [fp]


@pytest.mark.parametrize("body", [{}, {"fingerprints": "abc"}, {"fingerprints": ["a"] * 201}])
def test_the_seen_route_wants_a_short_list(desk, body):
    assert TestClient(desk.app).post("/problem-reports/fixed/seen", json=body).status_code == 422


def test_marking_seen_touches_only_lines_that_were_shown(desk, monkeypatch):
    fp = _waiting(desk)  # waiting, never sent, not fixed
    assert C.mark_told(desk.engine, [fp, "000000000000"]) == 0
    with session_scope(desk.engine) as db:
        assert db.get(ProblemReportRecord, fp).told_at is None
