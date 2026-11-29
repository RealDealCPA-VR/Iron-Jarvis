"""Problem reports, Phase 2c: the "Send this to the Iron Jarvis team" card.

* a real problem of a built-in tool, in a run that is not Local only, past
  its threshold, makes ONE card; a refusal, an extension's tool, a Local only
  run, a plain chat call, a command that ran and said no, and a model's
  mistake it put right make none;
* the card's preview is the report word for word, and holds nothing of the
  error's text, a path or a name;
* Send looks for an existing issue (the only network call, on that press)
  and answers the page to open; Not now hides it until it keeps happening;
* chat cannot send one (it would open a page chat cannot open): it says so.

The GitHub search is stubbed at ``httpx.get``; nothing here reaches GitHub.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.ids import new_id, utcnow
from iron_jarvis.core.models import EventRecord, PermissionMode, Session, ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.improve import problem_cards as C
from iron_jarvis.improve import problem_report as PR
from iron_jarvis.improve.report_models import ProblemReportRecord

collect = importlib.import_module("iron_jarvis.inbox.collect")

NOW = utcnow()
FAULT = (
    "Traceback (most recent call last):\n"
    '  File "C:/Users/pat.smith/Clients/Acme/iron_jarvis/documents/readers.py", line 88, in _read\n'
    "ValueError: could not read Acme-2025-statement.pdf for pat.smith"
)
#: Words from the error and its paths (never the OS field, which is meant to be
#: sent: CI's own reads "Windows 2025Server").
PRIVATE = ("pat.smith", "smith", "acme", "clients", "statement", "acme-2025", "users/", "notes.md")


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    calls: list[dict] = []

    def no_network(*a, **kw):  # every test: GitHub is never reached
        calls.append({"args": a, "kwargs": kw})
        raise AssertionError("the network was called")

    monkeypatch.setattr("httpx.get", no_network)
    app = create_app(str(tmp_path / "home"))
    return SimpleNamespace(app=app, engine=app.state.platform.engine, platform=app.state.platform, calls=calls)


def _run(desk, *, local_only: bool | None = False, sid: str = "session_run1") -> str:
    opts = {} if local_only is None else {"local_only": local_only}
    with session_scope(desk.engine) as db:
        db.add(Session(id=sid, task="t", options_json=json.dumps(opts)))
        db.commit()
    return sid


def _fail(desk, sid: str, tool: str, output: str, n: int, *, args: dict | None = None,
          verdict=PermissionMode.ALLOW, denied: bool = False, start: int = 0) -> None:
    with session_scope(desk.engine) as db:
        for i in range(n):
            row = ToolInvocation(session_id=sid, agent_run_id="r", tool=tool, ok=False, output=output,
                                 args_json=json.dumps(args or {}), verdict=verdict,
                                 created_at=NOW - timedelta(minutes=start + i))
            db.add(row)
            if denied:
                db.add(EventRecord(id=new_id("evt"), type=EventType.TOOL_DENIED, session_id=sid,
                                   payload_json=json.dumps({"invocation_id": row.id}), created_at=row.created_at))
        db.commit()


def _cards(desk) -> list[ProblemReportRecord]:
    rows, _n = C.waiting(desk.engine)
    return rows


# ---- what makes a card -----------------------------------------------------
def test_a_fault_seen_three_times_in_a_run_makes_one_card(desk):
    sid = _run(desk)
    _fail(desk, sid, "read_document", FAULT, 3)
    assert len(C.refresh(desk.engine, now=NOW)) == 1
    (card,) = _cards(desk)
    assert (card.tool, card.kind, card.problem, card.count) == (
        "read_document", "harness", "harness.ValueError@documents.readers", 3)
    assert C.refresh(desk.engine, now=NOW) == []  # the same problem: one card, not two
    assert len(_cards(desk)) == 1


@pytest.mark.parametrize("case", ["local_only", "unreadable_flag", "extension", "denied", "deny_verdict",
                                  "plain_chat", "command", "below_threshold"])
def test_these_never_make_a_card(desk, case):
    if case == "local_only":
        _fail(desk, _run(desk, local_only=True), "read_document", FAULT, 5)
    elif case == "unreadable_flag":
        sid = _run(desk)
        with session_scope(desk.engine) as db:
            db.get(Session, sid).options_json = "{not json"
            db.commit()
        _fail(desk, sid, "read_document", FAULT, 5)
    elif case == "extension":
        _fail(desk, _run(desk), "mcp__files__read", FAULT, 5)
    elif case == "denied":
        _fail(desk, _run(desk), "read_document", FAULT, 5, denied=True)
    elif case == "deny_verdict":
        _fail(desk, _run(desk), "read_document", FAULT, 5, verdict=PermissionMode.DENY)
    elif case == "plain_chat":
        _fail(desk, "chat", "read_document", FAULT, 5)  # no run row: Local only cannot be read
    elif case == "command":
        _fail(desk, _run(desk), "shell", "exit 1\n[output]\n" + FAULT, 5, args={"command": "pytest"})
    elif case == "below_threshold":
        _fail(desk, _run(desk), "read_document", FAULT, 2)
    assert C.refresh(desk.engine, now=NOW) == []
    assert _cards(desk) == []


def test_a_models_mistakes_need_many_more_and_one_it_put_right_is_not_counted(desk):
    sid = _run(desk)
    missing = "no such file: C:/Users/pat.smith/Clients/Acme/notes.md"
    _fail(desk, sid, "read_file", missing, 19, args={"path": "a.md"})
    assert C.refresh(desk.engine, now=NOW) == []
    _fail(desk, sid, "read_file", missing, 1, args={"path": "a.md"}, start=30)
    (fp,) = C.refresh(desk.engine, now=NOW)
    assert C.get(desk.engine, fp).problem == "model.no_such_file"
    # Put right: a later call on the same file worked, so none of them count.
    sid2 = _run(desk, sid="session_run2")
    _fail(desk, sid2, "read_file", missing, 25, args={"path": "b.md"}, start=100)
    with session_scope(desk.engine) as db:
        db.add(ToolInvocation(session_id=sid2, agent_run_id="r", tool="read_file", ok=True, output="ok",
                              args_json=json.dumps({"path": "b.md"}), created_at=NOW))
        db.commit()
    assert [c.count for c in _cards(desk)] == [20]


def test_the_daily_scan_makes_the_cards(desk):
    _fail(desk, _run(desk), "read_document", FAULT, 3)
    desk.platform.improvement.scan_tool_failures(now=NOW)
    assert len(_cards(desk)) == 1


# ---- the card ---------------------------------------------------------------
def test_the_card_previews_exactly_what_would_be_sent_and_nothing_private(desk):
    _fail(desk, _run(desk), "read_document", FAULT, 3)
    C.refresh(desk.engine, now=NOW)
    got = collect.collect(SimpleNamespace(platform=desk.platform))
    (it,) = [i for i in got["items"] if i["kind"] == collect.KIND_REPORT]
    report = C.report_of(_cards(desk)[0])
    assert it["extra"]["preview"] == report.text()
    assert it["extra"]["copy"] == PR.copy_text(report)
    assert it["accept"]["path"] == f"/problem-reports/{report.fingerprint}/send"
    assert it["decline"]["path"] == f"/problem-reports/{report.fingerprint}/dismiss"
    everything = json.dumps(it).lower()
    for word in PRIVATE:
        assert word not in everything, word
    assert desk.calls == []  # listing a card reaches no network


def test_chat_cannot_send_one_and_says_so(desk):
    from iron_jarvis.inbox.tools import SuggestionAnswerTool

    _fail(desk, _run(desk), "read_document", FAULT, 3)
    C.refresh(desk.engine, now=NOW)
    got = collect.collect(SimpleNamespace(platform=desk.platform))
    (it,) = [i for i in got["items"] if i["kind"] == collect.KIND_REPORT]
    tool = SuggestionAnswerTool(desk.platform)
    res = asyncio.run(tool.execute({"id": it["id"], "answer": "accept"}, None))
    assert res.ok is False and "Improvements page" in res.error and "Nothing was sent" in res.error
    assert _cards(desk)[0].status == C.WAITING and desk.calls == []


# ---- the answers ------------------------------------------------------------
def _waiting_fp(desk) -> str:
    _fail(desk, _run(desk), "read_document", FAULT, 3)
    (fp,) = C.refresh(desk.engine, now=NOW)
    return fp


def test_send_opens_the_new_issue_page_when_nobody_sent_it_yet(desk, monkeypatch):
    fp = _waiting_fp(desk)
    monkeypatch.setattr(C, "search_existing", lambda report: "")
    client = TestClient(desk.app)
    got = client.post(f"/problem-reports/{fp}/send")
    assert got.status_code == 200, got.text
    body = got.json()
    report = C.report_of(C.get(desk.engine, fp))
    assert body["open_url"] == PR.github_new_issue_url(report) and body["existing"] is False
    assert "nothing is sent until you do" in body["note"]
    row = C.get(desk.engine, fp)
    assert row.status == C.OPENED and row.issue_url == body["open_url"] and row.answered_count == 3
    assert client.post(f"/problem-reports/{fp}/send").status_code == 409


def test_send_opens_the_existing_issue_when_someone_sent_it(desk, monkeypatch):
    fp = _waiting_fp(desk)
    issue = f"https://github.com/{PR.REPO}/issues/123"
    monkeypatch.setattr(C, "search_existing", lambda report: issue)
    body = TestClient(desk.app).post(f"/problem-reports/{fp}/send").json()
    assert body["open_url"] == issue and body["existing"] is True and "thumbs-up" in body["note"]


def test_not_now_hides_it_until_it_keeps_happening(desk):
    fp = _waiting_fp(desk)
    client = TestClient(desk.app)
    got = client.post(f"/problem-reports/{fp}/dismiss")
    assert got.status_code == 200 and got.json()["status"] == C.DISMISSED
    assert client.post("/problem-reports/000000000000/dismiss").status_code == 404
    assert C.refresh(desk.engine, now=NOW) == [] and _cards(desk) == []
    _fail(desk, "session_run1", "read_document", FAULT, 3, start=10)  # 6 now: doubled
    assert C.refresh(desk.engine, now=NOW) == [fp] and _cards(desk)[0].status == C.WAITING


def test_a_newer_version_that_still_has_it_brings_it_back(desk, monkeypatch):
    fp = _waiting_fp(desk)
    C.answer(desk.engine, fp, C.DISMISSED)
    with session_scope(desk.engine) as db:
        row = db.get(ProblemReportRecord, fp)
        row.answered_version, row.decided_at = "1.0.0", NOW - timedelta(hours=1)
        db.commit()
    assert C.refresh(desk.engine, now=NOW) == [fp]


# ---- the one network call ---------------------------------------------------
class _Got:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def test_the_search_sends_only_the_search_words_and_trusts_only_this_repos_issues(monkeypatch):
    report = PR.make_report("read_document", "harness", "harness.ValueError@documents.readers", 3, 7,
                            version="1.614.0", os="Windows 11")
    seen = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params, headers=headers, timeout=timeout)
        return _Got(200, {"items": [{"html_url": f"https://github.com/{PR.REPO}/issues/7"}]})

    monkeypatch.setattr("httpx.get", fake_get)
    assert C.search_existing(report) == f"https://github.com/{PR.REPO}/issues/7"
    assert seen["url"] == "https://api.github.com/search/issues"
    assert seen["params"] == {"q": PR.github_search_query(report), "per_page": "1"}
    assert seen["headers"]["User-Agent"] == "Iron-Jarvis" and seen["timeout"] == C.SEARCH_TIMEOUT_S
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Got(200, {"items": [{"html_url": "https://evil.example/x"}]}))
    assert C.search_existing(report) == ""
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Got(403, {}))
    assert C.search_existing(report) == ""

    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr("httpx.get", boom)
    assert C.search_existing(report) == ""
