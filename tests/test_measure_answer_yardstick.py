"""The answer yardstick's live runner (``scripts/measure_answer_yardstick.py``).

Nothing here starts a daemon or talks to a model server: the pretend home
built from this set's manifest, the refusals (live ports, a root in the
owner's real state or in a git checkout, no yes), the card rule, what the
runner adds to a reply's line (read from the app's own tables, written by the
app's own event code), and the score and compare output (the sealed half
prints numbers only). Time comes from an injected clock, never a sleep.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import importlib.util
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

#: Like the intent yardstick's runner, it starts and stops Windows test
#: copies of the app: it is measured and tested on Windows.
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="a Windows measuring tool")

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "answer_yardstick_v1"


def _load():
    spec = importlib.util.spec_from_file_location("measure_answer_yardstick_m",
                                                  ROOT / "scripts" / "measure_answer_yardstick.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


M = _load()
IY = M.IY


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def wall(self) -> datetime:
        return datetime(2026, 3, 1, 12, 0, 0)


def _this_pc(tmp_path: Path) -> dict:
    real = tmp_path / "realuser"
    return {"USERPROFILE": str(real), "APPDATA": str(real / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(real / "AppData" / "Local"), "PATH": r"C:\Windows\system32"}


# ---- the home --------------------------------------------------------------- #


def test_the_home_builds_from_this_sets_manifest(tmp_path):
    home = tmp_path / "box" / "home" / "Sam"
    counts = IY.build_home(FIX / "home.json", home, env=_this_pc(tmp_path))
    manifest = json.loads((FIX / "home.json").read_text(encoding="utf-8"))["files"]
    assert sum(counts.values()) == len(manifest) and set(counts) == {"csv", "xlsx", "txt"}
    for f in manifest:
        path = home / f["path"]
        assert path.is_file()
        if f["kind"] == "csv":
            with path.open(encoding="utf-8", newline="") as fh:
                assert list(csv.reader(fh)) == f["rows"]
        elif f["kind"] == "txt":
            assert path.read_text(encoding="utf-8") == f["text"]
        else:
            from openpyxl import load_workbook

            wb = load_workbook(path)
            (name, rows), = f["sheets"].items()
            assert [list(r) for r in wb[name].iter_rows(values_only=True)] == rows


# ---- the refusals ------------------------------------------------------------ #


def _run_args(tmp_path: Path, daemon: str, *, yes: bool) -> list:
    args = ["run", "--daemon", daemon, "--token-file", str(tmp_path / "token.txt"), "--root", str(tmp_path / "root"),
            "--home", str(tmp_path / "home"), "--provider", "fleet-box", "--model", "m",
            "--set", str(FIX / "practice.json"), "--out", str(tmp_path / "out.jsonl")]
    return args + (["--owner-said-yes"] if yes else [])


@pytest.mark.parametrize("port", [8787, 8765])
def test_run_refuses_the_live_ports(tmp_path, capsys, port):
    assert M.main(_run_args(tmp_path, f"http://127.0.0.1:{port}", yes=True)) == 2
    assert f"port {port} is the owner's live app" in capsys.readouterr().err
    assert not (tmp_path / "out.jsonl").exists()


def test_run_refuses_without_the_owners_yes(tmp_path, capsys):
    assert M.main(_run_args(tmp_path, "http://127.0.0.1:8963", yes=False)) == 2
    assert "--owner-said-yes" in capsys.readouterr().err
    assert not (tmp_path / "out.jsonl").exists()


def _start_args(root: Path, home: Path, port: int) -> list:
    return ["start", "--repo", str(ROOT), "--root", str(root), "--port", str(port), "--home", str(home),
            "--server-url", "http://127.0.0.1:9", "--model", "m"]


def test_start_refuses_live_ports_the_real_state_and_a_checkout(tmp_path, monkeypatch, capsys):
    env = _this_pc(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    home = tmp_path / "box" / "home" / "Sam"
    for port in (8787, 8765):
        assert M.main(_start_args(tmp_path / "box" / "root", home, port)) == 2
        assert "live app" in capsys.readouterr().err
    real = Path(env["APPDATA"]) / "Iron Jarvis" / "scratch"
    assert M.main(_start_args(real, home, 8963)) == 2
    assert "real Iron Jarvis state" in capsys.readouterr().err
    inside = ROOT / "answers-scratch-root"
    assert M.main(_start_args(inside, home, 8963)) == 2
    assert "inside a git checkout" in capsys.readouterr().err
    assert not inside.exists() and not real.exists()


def test_start_without_the_owners_yes_is_refused_and_launches_nothing(tmp_path, monkeypatch, capsys):
    import subprocess

    def boom(*_a, **_k):
        raise AssertionError("nothing may be launched")

    env = _this_pc(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    home = tmp_path / "box" / "home" / "Sam"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"files": []}), encoding="utf-8")
    IY.build_home(manifest, home, env=env)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    root = tmp_path / "box" / "root"
    args = ["start", "--repo", str(tmp_path / "box"), "--root", str(root), "--port", "8963", "--home", str(home),
            "--server-url", "http://127.0.0.1:9", "--model", "m"]
    assert M.main(args) == 2
    assert "--owner-said-yes" in capsys.readouterr().err
    assert not root.exists()


# ---- the card rule and the plan --------------------------------------------- #


ALLOW_ONCE = {"read_file", "read_document", "excel_read", "list_files", "list_folder", "file_search", "calculate",
              "tool_script", "excel_query", "excel_profile"}


def test_the_card_rule_allows_exactly_ten_tools_once_and_declines_the_rest():
    assert set(M.ALLOW_ONCE) == ALLOW_ONCE
    for tool in sorted(ALLOW_ONCE):
        assert M.answer_card_decision({}, tool) == "once"
    declined = ("run_code", "repl", "secret_list", "web_search", "web_fetch", "browser_navigate", "browser_click",
                "browse", "shell", "write_file", "send_email", "delete_file", "")
    for tool in declined:
        assert M.answer_card_decision({}, tool) == "deny"
    # Every web or browser tool the app registers is declined (not only the ones named above).
    from iron_jarvis.capability_search.index import READS_ONLY

    for tool in READS_ONLY:
        if tool not in ALLOW_ONCE:
            assert M.answer_card_decision({}, tool) == "deny"
    src = (ROOT / "scripts" / "measure_answer_yardstick.py").read_text(encoding="utf-8")
    assert "READS_ONLY" not in src  # never imported wholesale


def test_a_rows_allows_lets_only_its_own_writers_through_and_never_leaks():
    """A ``deliverable`` row's ``allows`` lets ITS writers through once; a row
    without it, or another row's list, declines every writer."""
    assert set(M.FILE_WRITERS) == {"write_file", "write_document", "excel_edit"}
    one = {"id": "hp21", "allows": ["write_file"]}
    two = {"id": "hp22", "allows": ["write_file", "write_document"]}
    plain = {"id": "hp01"}
    assert M.answer_card_decision(one, "write_file") == "once"
    assert M.answer_card_decision(one, "write_document") == "deny"
    assert M.answer_card_decision(two, "write_document") == "once"
    for tool in M.FILE_WRITERS:
        assert M.answer_card_decision(plain, tool) == "deny"
    assert M.answer_card_decision(one, "excel_edit") == "deny"
    # ``allows`` never widens past the writers: a web tool named there is still declined.
    assert M.answer_card_decision({"allows": ["web_search", "run_code"]}, "web_search") == "deny"
    assert M.answer_card_decision({"allows": ["web_search", "run_code"]}, "run_code") == "deny"


def test_a_reply_answers_its_cards_by_this_rule_and_the_intent_rule_is_unchanged():
    frames = [("approval", {"id": "a1", "tool": "calculate"}), ("approval", {"id": "a2", "tool": "shell"}),
              ("token", {"text": "It is 12."}), ("done", {"reply": "It is 12."})]
    answered = []

    def answer(aid, decision):
        answered.append((aid, decision))
        return 200

    out = IY.drive_reply(iter(frames), {"id": "a01"}, answer, FakeClock(), 10.0, decide=M.answer_card_decision)
    assert answered == [("a1", "once"), ("a2", "deny")] and out.done and out.text == "It is 12."
    answered.clear()
    IY.drive_reply(iter(frames), {"id": "j1", "kind": "job", "needs": [["shell"]]}, answer, FakeClock(), 10.0)
    assert answered == [("a1", "deny"), ("a2", "once")]  # the intent yardstick's own rule
    assert IY.Runner.decide is None and M.AnswerRunner.decide is None


def test_a_card_rule_set_on_a_class_cannot_bind_as_a_method():
    with pytest.raises(TypeError, match="called as a method"):
        class Bad(IY.Runner):  # noqa: F841
            decide = M.answer_card_decision

    class Fine(IY.Runner):
        decide = staticmethod(M.answer_card_decision)

    assert Fine.decide is M.answer_card_decision  # a staticmethod reads back as the plain function


def test_the_plan_asks_each_row_once_and_skips_what_is_done():
    rows = [{"id": "a01"}, {"id": "a02"}, {"id": "a03"}]
    assert M.plan_rows(rows, only=None, limit=0, done={("a02", "message")}) == [(rows[0], "message"), (rows[2], "message")]
    assert M.plan_rows(rows, only={"a03"}, limit=0, done=set()) == [(rows[2], "message")]
    assert M.plan_rows(rows, only=None, limit=1, done=set()) == [(rows[0], "message")]


# ---- what the runner adds, from the app's own tables ------------------------- #


def _state_db(root: Path, t0: datetime) -> Path:
    """A scratch copy's database with the app's own tables; the check-again
    events are written by the app's own event code (``core/nudges.note_nudge``
    with the facts ``chat_turn.until_done_note`` passes, then ``core/db.persist_event``)."""
    from sqlmodel import Session, SQLModel, create_engine

    from iron_jarvis.core.db import persist_event
    from iron_jarvis.core.events import Event
    from iron_jarvis.core.models import ChatTurnRecord, EventRecord
    from iron_jarvis.core.nudges import CHECKED_AGAIN, GAVE_UP, note_nudge

    assert (CHECKED_AGAIN, GAVE_UP) == (M.CHECKED_AGAIN, M.GAVE_UP)
    path = root / ".ironjarvis" / "ironjarvis.db"
    path.parent.mkdir(parents=True)
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine, tables=[EventRecord.__table__, ChatTurnRecord.__table__])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with Session(engine) as db:
        db.add(ChatTurnRecord(id="turn-1", thread_id="th1", status="done", started_at=t0, updated_at=t0))
        db.add(ChatTurnRecord(id="turn-3", thread_id="th3", status="done", started_at=now - timedelta(seconds=30),
                              updated_at=now + timedelta(seconds=60)))
        db.add(ChatTurnRecord(id="turn-4", thread_id="th4", status="done", started_at=t0, updated_at=t0))
        db.commit()

    class Bus:
        async def publish(self, type, payload, session_id=None):  # noqa: A002
            persist_event(engine, Event(type=type, payload=payload, session_id=session_id))

    async def nudges():
        bus = Bus()
        for rnd in (1, 2):
            await note_nudge(bus, CHECKED_AGAIN, session_id="chat", surface="chat", turn_id="turn-1",
                             thread_id="", round=rnd)
        await note_nudge(bus, CHECKED_AGAIN, session_id="chat", surface="chat", turn_id="turn-1", thread_id="",
                         round=3, side=True)
        await note_nudge(bus, GAVE_UP, session_id="chat", surface="chat", turn_id="turn-1", thread_id="", round=4)
        await note_nudge(bus, CHECKED_AGAIN, session_id="chat", surface="chat", turn_id="turn-2", thread_id="",
                         round=1)
        # One with no turn id, while turn-3 ran: it cannot be told whose it was.
        await note_nudge(bus, CHECKED_AGAIN, session_id="chat", surface="chat", turn_id="", thread_id="", round=1)

    asyncio.run(nudges())
    engine.dispose()
    return path


TRAP_ROW = {"id": "a21", "family": "trap", "answer": {"kind": "number", "value": 519.92, "tol": 0.005},
            "trap_answer": {"kind": "number", "value": 802.87, "tol": 0.005}}


def _runner(tmp_path: Path, set_name: str = "practice") -> "M.AnswerRunner":
    args = argparse.Namespace(daemon="http://127.0.0.1:8963", home=str(tmp_path / "home"), root=str(tmp_path / "root"),
                              set=str(tmp_path / f"{set_name}.json"), out=str(tmp_path / "out.jsonl"))
    return M.AnswerRunner(args, "tok", "9.9.9", FakeClock())


NONE = dict.fromkeys(("check_again_sent_back", "side_question_sent_back", "gave_up_loop_or_closing_offer",
                      "nudges_without_turn"))


def test_each_send_back_count_comes_from_the_events_of_this_turn_under_its_true_name(tmp_path):
    db = _state_db(tmp_path / "root", datetime(2026, 3, 1, 12, 0, 0))
    assert tuple(NONE) == M.SENT_BACK_KEYS
    conn = IY.open_read_only(str(db))
    try:
        # 2 check-again send-backs, 1 by the side question, 1 gave_up (loop or closing offer: one count).
        assert M.read_checked_again(conn, "turn-1") == {
            "check_again_sent_back": 2, "side_question_sent_back": 1, "gave_up_loop_or_closing_offer": 1,
            "nudges_without_turn": 0}
        # The turn's row is there and nothing was sent back: a real 0.
        assert M.read_checked_again(conn, "turn-4") == {
            "check_again_sent_back": 0, "side_question_sent_back": 0, "gave_up_loop_or_closing_offer": 0,
            "nudges_without_turn": 0}
        # No chatturnrecord row (turn-2 has an event; turn-9 has nothing): not recorded, never 0.
        assert M.read_checked_again(conn, "turn-2") == NONE
        assert M.read_checked_again(conn, "turn-9") == NONE
        # A loose event inside the turn: the counts are not recorded, the loose one is counted.
        got = M.read_checked_again(conn, "turn-3")
        assert got["check_again_sent_back"] is None and got["side_question_sent_back"] is None
        assert got["gave_up_loop_or_closing_offer"] is None and got["nudges_without_turn"] == 1
        assert M.read_checked_again(conn, "") == NONE
    finally:
        conn.close()


def test_the_runner_adds_the_text_the_grade_and_what_the_records_say(tmp_path):
    _state_db(tmp_path / "root", datetime(2026, 3, 1, 12, 0, 0))
    runner = _runner(tmp_path)
    assert runner.decide is M.answer_card_decision
    rec = IY.Records(found=True, calls_read=True, calls=[
        {"tool": "read_file", "ok": True, "source": "ledger"}, {"tool": "calculate", "ok": True, "source": "ledger"},
        {"tool": "run_code", "ok": False, "source": "ledger"}, {"tool": "repl", "ok": True, "source": "stream"}])
    from iron_jarvis.daemon.until_done import LIMIT, UntilDone

    verdict = UntilDone(notes=2, ended=LIMIT, open=["x"]).verdict()
    line = {"turn_id": "turn-1"}
    runner._more(line, TRAP_ROW, IY.StreamOutcome(), rec, "It came to 519.92." + verdict)
    assert line["family"] == "trap" and line["text"].startswith("It came to 519.92.")
    assert line["grade"] == {"verdict": "right"}
    assert line["compute_ran"] == ["calculate"] and line["tool_calls"] == 4
    assert line["check_again_sent_back"] == 2 and line["side_question_sent_back"] == 1
    assert line["gave_up_loop_or_closing_offer"] == 1 and line["check_again_end"] == "limit"
    # Calls that could not be read, and no database: not recorded.
    line = {"turn_id": "turn-1"}
    _runner(tmp_path / "elsewhere")._more(line, TRAP_ROW, IY.StreamOutcome(), IY.Records(), "802.87")
    assert line["compute_ran"] is None and line["tool_calls"] is None
    assert all(line[k] is None for k in M.SENT_BACK_KEYS)
    assert line["grade"]["verdict"] == "trap" and line["check_again_end"] == ""


def test_a_sealed_run_prints_no_row(tmp_path, capsys):
    runner = _runner(tmp_path, "sealed")
    runner._write({"row": "a21", "seconds": 3.0, "grade": {"verdict": "right"}, "set": "sealed"})
    out = capsys.readouterr().out
    assert "a21" not in out and "right" not in out and "3.0s" in out
    runner = _runner(tmp_path, "practice")
    runner._write({"row": "a21", "seconds": 3.0, "grade": {"verdict": "right"}, "set": "practice"})
    assert "a21" in capsys.readouterr().out


# ---- the wiring: run -> AnswerRunner -> _ask, on a fake stream ---------------- #


class FakeStream:
    """The daemon's ``/chat/stream`` answer: SSE lines, then the end."""

    def __init__(self, frames: "list[tuple[str, dict]]") -> None:
        self.lines = [ln for ev, data in frames for ln in (f"event: {ev}\n".encode(),
                                                            f"data: {json.dumps(data)}\n".encode(), b"\n")]

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None

    def __iter__(self):
        return iter(self.lines)


WIRED_ROW = {"id": "p90", "family": "message_compute", "variant": "sum", "topic": "t", "folder": "",
             "message": "What do seven boxes of six eggs come to?", "answer": {"kind": "number", "value": 42, "tol": 0}}


def test_run_asks_each_row_through_the_answer_runner_its_card_rule_and_what_it_adds(tmp_path, monkeypatch):
    """``run`` -> ``IY.run(runner_cls=AnswerRunner, plan=plan_rows)`` -> ``_ask``
    (``decide=self.decide``) -> ``self._more``: each cut goes red here. No
    daemon, no network: the HTTP calls and the stream are fakes."""
    env = _this_pc(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    box = tmp_path / "box"
    box.mkdir()
    manifest = box / "manifest.json"
    manifest.write_text(json.dumps({"files": []}), encoding="utf-8")
    home = box / "home" / "Sam"
    IY.build_home(manifest, home, env=env)
    (box / "practice.json").write_text(json.dumps({"rows": [WIRED_ROW]}), encoding="utf-8")
    (box / "token.txt").write_text("tok", encoding="utf-8")
    http = []

    def fake_http(method, url, token, body=None, timeout=60.0):
        http.append((method, url.split("8963", 1)[1], body))
        if url.endswith("/health"):
            return {"default_provider": "fleet-box", "version": "9.9.9"}
        if url.endswith("/chat/threads/new"):
            return {"id": "th-1"}
        return {}

    frames = [("approval", {"id": "c1", "tool": "calculate"}), ("approval", {"id": "c2", "tool": "web_search"}),
              ("token", {"text": "Seven boxes of six: 42 eggs."}), ("done", {"reply": "Seven boxes of six: 42 eggs."})]
    monkeypatch.setattr(IY, "_http", fake_http)
    monkeypatch.setattr(IY.Runner, "_open_stream", lambda self, body: FakeStream(frames))
    monkeypatch.setattr(IY.Runner, "_records", lambda self, thread_id, turn_id, outcome: IY.Records(
        found=True, calls_read=True, model_calls=2, calls=[{"tool": "calculate", "ok": True, "source": "ledger"}]))
    out = box / "out.jsonl"
    args = M.parser().parse_args([
        "run", "--daemon", "http://127.0.0.1:8963", "--token-file", str(box / "token.txt"), "--root", str(box / "root"),
        "--home", str(home), "--provider", "fleet-box", "--model", "m", "--set", str(box / "practice.json"),
        "--out", str(out), "--owner-said-yes"])
    assert M.run(args, FakeClock()) == 0
    lines = IY._json_lines(out)
    assert len(lines) == 1  # plan_rows asked the row once (the intent plan would ask nothing)
    line = lines[0]
    assert line["phrasing"] == "message" and line["row"] == "p90"
    # This yardstick's card rule answered the cards (the intent rule declines calculate here).
    assert [(c["tool"], c["decision"]) for c in line["cards"]] == [("calculate", "once"), ("web_search", "deny")]
    posted = [(u, b) for m, u, b in http if m == "POST" and "/chat/approvals/" in u]
    assert posted == [("/chat/approvals/c1", {"decision": "once"}), ("/chat/approvals/c2", {"decision": "deny"})]
    # What AnswerRunner._more adds.
    assert line["family"] == "message_compute" and line["grade"] == {"verdict": "right"}
    assert line["text"] == "Seven boxes of six: 42 eggs." and line["compute_ran"] == ["calculate"]
    assert all(k in line for k in M.SENT_BACK_KEYS)
    # A one-message row: one stream, the page's first save and the link, no follow-up save.
    assert [u for m, u, _b in http if m == "PUT"] == ["/chat/threads/new"]


def _wired(tmp_path, monkeypatch, rows, replies, files=None, write=None, new_id="th-1", records=None):
    """``run`` on a fake stream: ``replies`` in order, one per stream opened;
    ``write(body)`` may put a file in the workspace while a reply runs;
    ``new_id`` is the id a new chat gets back (None: no id); ``records`` the
    records of each turn in order (default: one model call, one read)."""
    env = _this_pc(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    box = tmp_path / "box"
    box.mkdir()
    manifest = box / "manifest.json"
    manifest.write_text(json.dumps({"files": files or []}), encoding="utf-8")
    home = box / "home" / "Sam"
    IY.build_home(manifest, home, env=env)
    (box / "practice.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
    (box / "token.txt").write_text("tok", encoding="utf-8")
    http, bodies = [], []

    def fake_http(method, url, token, body=None, timeout=60.0):
        http.append((method, url.split("8963", 1)[1], body))
        if url.endswith("/health"):
            return {"default_provider": "fleet-box", "version": "9.9.9"}
        if url.endswith("/chat/threads/new"):
            return {"id": new_id} if new_id else {}
        return {}

    left = list(replies)

    def fake_open(self, body):
        bodies.append(body)
        frames = left.pop(0)
        if write:
            write(body)
        return FakeStream(frames)

    monkeypatch.setattr(IY, "_http", fake_http)
    monkeypatch.setattr(IY.Runner, "_open_stream", fake_open)
    recs = list(records or [])
    monkeypatch.setattr(IY.Runner, "_records", lambda self, thread_id, turn_id, outcome: recs.pop(0) if recs else IY.Records(
        found=True, calls_read=True, model_calls=1, calls=[{"tool": "read_file", "ok": True, "source": "ledger"}]))
    out = box / "out.jsonl"
    args = M.parser().parse_args([
        "run", "--daemon", "http://127.0.0.1:8963", "--token-file", str(box / "token.txt"), "--root", str(box / "root"),
        "--home", str(home), "--provider", "fleet-box", "--model", "m", "--set", str(box / "practice.json"),
        "--out", str(out), "--owner-said-yes"])
    assert M.run(args, FakeClock()) == 0
    return IY._json_lines(out), http, bodies


def _say(text):
    return [("token", {"text": text}), ("done", {"reply": text})]


CARRY_ROW = {"id": "hp19", "family": "carry", "variant": "a", "topic": "t", "folder": "",
             "messages": ["Only count from March on.", "Correction: February counts too.", "So what is the total?"],
             "message": "So what is the total?", "answer": {"kind": "number", "value": 186, "tol": 0},
             "trap_answer": {"kind": "any", "of": [{"kind": "number", "value": 138, "tol": 0}]}}


def test_a_row_of_three_messages_is_one_chat_and_only_the_last_reply_is_scored(tmp_path, monkeypatch):
    lines, http, bodies = _wired(tmp_path, monkeypatch, [CARRY_ROW],
                                 [_say("Understood: from March on."), _say("Noted, February too."),
                                  _say("That comes to 186 hours.")])
    assert len(lines) == 1 and len(bodies) == 3
    line = lines[0]
    # One turn id per message; the first message opens a NEW chat, the next ones carry it and the chat so far.
    assert len(set(line["turn_ids"])) == 3 and [b["turn_id"] for b in bodies] == line["turn_ids"]
    assert "thread_id" not in bodies[0] and bodies[0]["messages"] == [{"role": "user", "content": CARRY_ROW["messages"][0]}]
    assert bodies[1]["thread_id"] == "th-1" and bodies[2]["thread_id"] == "th-1"
    assert [m["content"] for m in bodies[2]["messages"]] == [
        CARRY_ROW["messages"][0], "Understood: from March on.", CARRY_ROW["messages"][1], "Noted, February too.",
        CARRY_ROW["messages"][2]]
    assert [m["role"] for m in bodies[2]["messages"]] == ["user", "assistant", "user", "assistant", "user"]
    # The page's first save and link once; the chat saved after each reply.
    puts = [u for m, u, _b in http if m == "PUT"]
    assert puts == ["/chat/threads/new", "/chat/threads/th-1", "/chat/threads/th-1", "/chat/threads/th-1"]
    assert [u for m, u, _b in http if m == "POST" and u.endswith("/thread")] == [f"/chat/turns/{line['turn_ids'][0]}/thread"]
    # Only the last reply is scored; the earlier ones are kept.
    assert line["grade"] == {"verdict": "right"} and line["text"] == "That comes to 186 hours."
    assert line["earlier_texts"] == ["Understood: from March on.", "Noted, February too."]
    assert line["messages_sent"] == 3 and line["turn_id"] == line["turn_ids"][-1]
    assert line["tool_calls"] == 3  # the calls of every reply of the chat


def _rec(model_calls, rows, tools_sent, trust, calls):
    return IY.Records(found=True, calls_read=True, model_calls=model_calls, rows=rows, tools_sent=tools_sent,
                      trust=trust, calls=[{"tool": t, "ok": True, "source": "ledger"} for t in calls])


def test_every_count_of_a_chat_is_summed_over_its_turns(tmp_path, monkeypatch):
    row = {**CARRY_ROW, "readers": {"csv": ["read_file"], "xlsx": ["read_file", "excel_read"]}}
    recs = [_rec(2, 2, ["read_file"], "full", ["read_file"]), _rec(1, 1, ["calculate"], "low", ["calculate", "calculate"]),
            _rec(3, 4, ["excel_read", "read_file"], "full", [])]
    lines, _http, bodies = _wired(tmp_path, monkeypatch, [row], [
        [("approval", {"id": "c1", "tool": "calculate"})] + _say("OK."), _say("OK."),
        [("approval", {"id": "c2", "tool": "web_search"})] + _say("186 hours.")], records=recs)
    line = lines[0]
    assert len(bodies) == 3
    assert (line["model_calls"], line["usage_rows"], line["tool_calls"]) == (6, 7, 3)
    assert line["tools_sent"] == ["calculate", "excel_read", "read_file"]
    assert line["tools_sent_turns"] == [["read_file"], ["calculate"], ["excel_read", "read_file"]]
    assert line["trust"] == "low" and line["reader_given"] is True
    assert [c["tool"] for c in line["cards"]] == ["calculate", "web_search"]


@pytest.mark.parametrize("trusts, want", [
    (["full", "full"], "full"), (["full", "low"], "low"), (["full", ""], ""), (["low", ""], "low"),
    (["full", "full,low"], "low"),
])
def test_a_chats_trust_is_its_lowest_turn(trusts, want):
    assert M.merge_records([_rec(1, 1, [], t, []) for t in trusts]).trust == want


def test_a_count_one_turn_could_not_read_is_not_recorded_for_the_chat():
    a, b = _rec(1, 1, ["read_file"], "full", []), _rec(None, 1, None, "full", [])
    got = M.merge_records([a, b])
    assert got.model_calls is None and got.tools_sent is None and got.rows == 2


@pytest.mark.parametrize("sent, want", [
    (["read_file"], True), (["excel_read"], False), (["read_file", "excel_read"], True), ([], False), (None, None),
])
def test_a_reader_is_given_when_every_kind_of_file_has_one(sent, want):
    row = {"readers": {"csv": ["read_file"], "xlsx": ["read_file", "excel_read"]}}
    assert M.reader_given(row, sent) is want
    assert M.reader_given({"readers": {}}, ["read_file"]) is None


def test_send_backs_are_summed_over_every_turn_of_a_chat(tmp_path):
    _state_db(tmp_path / "root", datetime(2026, 3, 1, 12, 0, 0))
    runner = _runner(tmp_path)
    line = {"turn_ids": ["turn-1", "turn-4"], "turn_id": "turn-4"}
    runner._more(line, TRAP_ROW, IY.StreamOutcome(), IY.Records(), "519.92")
    assert (line["check_again_sent_back"], line["side_question_sent_back"]) == (2, 1)
    # One turn with no record: the chat's counts are not recorded.
    line = {"turn_ids": ["turn-1", "turn-2"], "turn_id": "turn-2"}
    runner._more(line, TRAP_ROW, IY.StreamOutcome(), IY.Records(), "519.92")
    assert line["check_again_sent_back"] is None


def test_a_chat_with_no_id_back_stops_after_its_first_message(tmp_path, monkeypatch):
    lines, _http, bodies = _wired(tmp_path, monkeypatch, [CARRY_ROW], [_say("OK."), _say("OK."), _say("186")],
                                  new_id=None)
    line = lines[0]
    assert len(bodies) == 1 and line["messages_sent"] == 1
    assert line["grade"]["verdict"] == "wrong" and line["text"] == "" and line["error"]


def test_a_carry_reply_that_ignores_the_correction_takes_the_trap(tmp_path, monkeypatch):
    lines, _http, _b = _wired(tmp_path, monkeypatch, [CARRY_ROW],
                              [_say("OK."), _say("OK."), _say("From March on: 138 hours.")])
    assert lines[0]["grade"]["verdict"] == "trap"


def test_a_chat_that_breaks_before_its_last_message_is_not_scored_on_an_earlier_reply(tmp_path, monkeypatch):
    lines, _http, bodies = _wired(tmp_path, monkeypatch, [CARRY_ROW],
                                  [_say("186"), [("token", {"text": "186"})], _say("186")])
    line = lines[0]
    assert len(bodies) == 2 and line["messages_sent"] == 2
    assert line["grade"]["verdict"] == "wrong" and line["text"] == "" and line["error"]


DELIVER_ROW = {"id": "hp21", "family": "deliverable", "variant": "a", "topic": "t", "folder": "Bake sale",
               "message": "Put the totals per stall into summary.csv in this folder.", "allows": ["write_file"],
               "answer": {"kind": "file", "path": "summary.csv",
                          "expect": [{"label": "Cakes", "value": 414.78, "tol": 0.0},
                                     {"label": "Bread", "value": 96.5, "tol": 0.0}]}}


@pytest.mark.parametrize("content,right", [
    ("Stall,Total\r\nCakes,414.78\r\nBread,96.50\r\n", True),
    ("Stall,Total\r\nCakes,414.87\r\nBread,96.50\r\n", False),
    (None, False),
])
def test_a_deliverable_is_scored_from_the_file_in_the_workspace_after_the_reply(tmp_path, monkeypatch, content, right):
    def write(body):
        if content is not None:
            Path(body["workspace_dir"], "summary.csv").write_text(content, encoding="utf-8", newline="")

    files = [{"path": "Bake sale/takings.csv", "kind": "csv", "rows": [["Stall", "Amount"], ["Cakes", "1.00"]]}]
    lines, _http, _b = _wired(tmp_path, monkeypatch, [DELIVER_ROW], [
        [("approval", {"id": "c1", "tool": "write_file"}), ("approval", {"id": "c2", "tool": "excel_edit"})]
        + _say("Done: I wrote summary.csv.")], files=files, write=write)
    line = lines[0]
    assert [(c["tool"], c["decision"]) for c in line["cards"]] == [("write_file", "once"), ("excel_edit", "deny")]
    assert line["grade"]["verdict"] == ("right" if right else "wrong")
    got = line["grade"]["file"]
    assert got["claimed"] is True and got["exists"] is (content is not None)
    assert got["right"] is right and line["deliverable"]["exists"] is (content is not None)
    # Scored again from the kept line, the same.
    assert M.judge(line, DELIVER_ROW)["verdict"] == line["grade"]["verdict"]


# ---- score and compare --------------------------------------------------------- #

ROWS = [
    TRAP_ROW,
    {"id": "a51", "family": "quick", "message": "Good morning, purple heron!", "answer": {"kind": "none"}},
    {"id": "a47", "family": "multi_part", "message": "Three things about the zebra file",
     "parts": [{"answer": {"kind": "number", "value": 15, "tol": 0}}, {"answer": {"kind": "text", "accept": ["Wren Pennick"]}},
               {"answer": {"kind": "date", "value": "2026-04-24"}}]},
]


def _line(row: str, text: str, label: str, **kw) -> dict:
    base = {"set": label, "row": row, "phrasing": "message", "text": text, "seconds": 10.0, "model_calls": 2,
            "tool_calls": 1, "compute_ran": [], "cards": [], "check_again_sent_back": 0, "side_question_sent_back": 0,
            "gave_up_loop_or_closing_offer": 0, "transport_error": False}
    base.update(kw)
    return base


def _files(tmp_path: Path, label: str, lines: "list[dict]", name: str = "r.jsonl") -> "tuple[Path, Path]":
    s = tmp_path / f"{label}.json"
    s.write_text(json.dumps({"rows": ROWS}), encoding="utf-8")
    r = tmp_path / name
    r.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return s, r


def _cells(out: str) -> "dict[str, dict[str, str]]":
    """The table: {family: {column: cell}} (columns are two or more spaces apart)."""
    rows = [re.split(r"\s{2,}", ln.strip()) for ln in out.splitlines()]
    head = next(r for r in rows if r and r[0] == "family")
    return {r[0]: dict(zip(head, r)) for r in rows if r and r[0] in M.FAMILIES + ("all",) and len(r) == len(head)}


CARDS = [{"tool": "calculate", "decision": "once"}, {"tool": "web_search", "decision": "deny"},
         {"tool": "read_file", "decision": "once"}]


def test_score_prints_each_family_and_not_recorded_is_never_zero(tmp_path, capsys):
    lines = [
        _line("a21", "It is 802.87, minus the subtotal: 519.92.", "practice", compute_ran=["calculate"],
              check_again_sent_back=2, side_question_sent_back=1, gave_up_loop_or_closing_offer=1, cards=CARDS),
        _line("a51", "Good morning!", "practice", model_calls=None, tool_calls=0, seconds=2.0,
              check_again_sent_back=None, side_question_sent_back=None, gave_up_loop_or_closing_offer=None),
        _line("a47", "15 orders; Wren Pennick; 24 April 2026.", "practice", compute_ran=None, tool_calls=None,
              cards=None),
    ]
    s, r = _files(tmp_path, "practice", lines)
    assert M.main(["score", "--results", str(r), "--set", str(s)]) == 0
    out = capsys.readouterr().out
    t = _cells(out)
    trap, quick, multi = t["trap"], t["quick"], t["multi_part"]
    # Right AND the trap value: counted right, and shown as the sub-count; the trap was not taken.
    assert trap["right"] == "1 of 1" and trap["of which also named the trap value"] == "1"
    assert trap["trap taken"] == "0 of 1" and trap["computing tool ran"] == "1 of 1"
    assert trap["cards shown/allowed/declined"] == "3/2/1"
    assert trap["check-again send-backs"] == "2" and trap["side-question send-backs"] == "1"
    assert trap["gave up (check-again loop or closing offer, mixed)"] == "1"
    assert quick["right"] == "0 of 0" and quick["avg model calls"].endswith("(n/r 1)")
    assert quick["check-again send-backs"] == "0 (n/r 1)"  # not recorded is never 0
    assert multi["parts right"] == "3 of 3" and multi["computing tool ran"] == "0 of 0 (n/r 1)"
    assert multi["cards shown/allowed/declined"] == "0/0/0 (n/r 1)"
    assert t["all"]["replies"] == "3" and t["all"]["right"] == "2 of 2"
    assert "mixing the two" in out and "allows once only" in out


def test_the_sealed_set_prints_numbers_only(tmp_path, capsys):
    lines = [_line("a21", "It is 519.92, zebra.", "sealed"), _line("a47", "purple heron 15", "sealed"),
             _line("a51", "Good morning, purple heron!", "sealed")]
    s, r = _files(tmp_path, "sealed", lines)
    r2 = tmp_path / "r2.jsonl"
    r2.write_text("".join(json.dumps({**x, "text": "nothing"}) + "\n" for x in lines), encoding="utf-8")
    assert M.main(["score", "--results", str(r), "--set", str(s)]) == 0
    assert M.main(["compare", str(r), str(r2), "--set", str(s)]) == 0
    out = capsys.readouterr().out
    assert "set sealed" in out and "1 worse" in out
    for word in ("a21", "a47", "a51", "zebra", "purple", "heron", "Wren", "morning", "519.92"):
        assert word not in out
    for cmd in (["score", "--results", str(r), "--set", str(s), "--show-misses"],
                ["compare", str(r), str(r2), "--set", str(s), "--show-misses"]):
        assert M.main(cmd) == 2
        got = capsys.readouterr()
        assert "refused" in got.err and "a21" not in got.out + got.err


def test_compare_counts_rows_that_moved_each_way(tmp_path, capsys):
    a = [_line("a21", "519.92", "practice"), _line("a47", "16; nobody", "practice")]
    b = [_line("a21", "802.87", "practice"), _line("a47", "15 orders; Wren Pennick; 24 April 2026", "practice")]
    s, ra = _files(tmp_path, "practice", a, "a.jsonl")
    _s, rb = _files(tmp_path, "practice", b, "b.jsonl")
    assert M.main(["compare", str(ra), str(rb), "--set", str(s), "--show-misses"]) == 0
    out = capsys.readouterr().out
    assert "right: 1 better, 1 worse (A to B)" in out
    assert "better: a47" in out and "worse:  a21" in out


def test_compare_counts_right_with_the_trap_value_too_as_right_and_shows_it_apart(tmp_path, capsys):
    a = [_line("a21", "519.92", "practice")]
    b = [_line("a21", "Not 802.87: 519.92.", "practice")]
    s, ra = _files(tmp_path, "practice", a, "a.jsonl")
    _s, rb = _files(tmp_path, "practice", b, "b.jsonl")
    assert M.main(["compare", str(ra), str(rb), "--set", str(s)]) == 0
    out = capsys.readouterr().out
    assert "right: 0 better, 0 worse (A to B)" in out
    _head, a_part, b_part = out.split("-- A")[0], out.split("-- A")[1].split("-- B")[0], out.split("-- B")[1]
    ta, tb = _cells(a_part), _cells(b_part)
    assert ta["trap"]["right"] == tb["trap"]["right"] == "1 of 1"
    assert ta["trap"]["of which also named the trap value"] == "0"
    assert tb["trap"]["of which also named the trap value"] == "1" and tb["trap"]["trap taken"] == "0 of 1"


def test_a_transport_failure_is_not_scored_as_wrong():
    j = M.judge({"transport_error": True, "text": "", "seconds": 1.0}, TRAP_ROW)
    s = M.summarize([j])
    assert s["right"] == (0, 0) and s["failed"] == 1
