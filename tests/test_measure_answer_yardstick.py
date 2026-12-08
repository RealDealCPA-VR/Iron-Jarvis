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
import os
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


# ---- the card rule and the plan --------------------------------------------- #


def test_the_card_rule_allows_computing_and_reading_once_and_declines_the_rest():
    for tool in M.COMPUTE_TOOLS + ("read_file", "read_document", "excel_read", "file_search"):
        assert M.answer_card_decision({}, tool) == "once"
    for tool in ("shell", "write_file", "send_email", "delete_file", ""):
        assert M.answer_card_decision({}, tool) == "deny"


def test_a_reply_answers_its_cards_by_this_rule_and_the_intent_rule_is_unchanged():
    frames = [("approval", {"id": "a1", "tool": "run_code"}), ("approval", {"id": "a2", "tool": "shell"}),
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


def test_the_checked_again_counts_come_from_the_events_of_this_turn(tmp_path):
    db = _state_db(tmp_path / "root", datetime(2026, 3, 1, 12, 0, 0))
    conn = IY.open_read_only(str(db))
    try:
        assert M.read_checked_again(conn, "turn-1") == {"sent_back": 2, "sent_back_side": 1, "gave_up_nudges": 1,
                                                        "sent_back_unattributed": 0}
        assert M.read_checked_again(conn, "turn-9")["sent_back"] == 0  # read, and none: a real 0
        # A loose event inside the turn: not recorded, never 0.
        assert M.read_checked_again(conn, "turn-3")["sent_back"] is None
        assert M.read_checked_again(conn, "")["sent_back"] is None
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
    assert line["sent_back"] == 2 and line["sent_back_side"] == 1 and line["check_again_end"] == "limit"
    # Calls that could not be read, and no database: not recorded.
    line = {"turn_id": "turn-1"}
    _runner(tmp_path / "elsewhere")._more(line, TRAP_ROW, IY.StreamOutcome(), IY.Records(), "802.87")
    assert line["compute_ran"] is None and line["tool_calls"] is None and line["sent_back"] is None
    assert line["grade"]["verdict"] == "trap" and line["check_again_end"] == ""


def test_a_sealed_run_prints_no_row(tmp_path, capsys):
    runner = _runner(tmp_path, "sealed")
    runner._write({"row": "a21", "seconds": 3.0, "grade": {"verdict": "right"}, "set": "sealed"})
    out = capsys.readouterr().out
    assert "a21" not in out and "right" not in out and "3.0s" in out
    runner = _runner(tmp_path, "practice")
    runner._write({"row": "a21", "seconds": 3.0, "grade": {"verdict": "right"}, "set": "practice"})
    assert "a21" in capsys.readouterr().out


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
            "tool_calls": 1, "compute_ran": [], "sent_back": 0, "transport_error": False}
    base.update(kw)
    return base


def _files(tmp_path: Path, label: str, lines: "list[dict]", name: str = "r.jsonl") -> "tuple[Path, Path]":
    s = tmp_path / f"{label}.json"
    s.write_text(json.dumps({"rows": ROWS}), encoding="utf-8")
    r = tmp_path / name
    r.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return s, r


def test_score_prints_each_family_and_not_recorded_is_never_zero(tmp_path, capsys):
    lines = [
        _line("a21", "It is 802.87, minus the subtotal: 519.92.", "practice", compute_ran=["calculate"], sent_back=1),
        _line("a51", "Good morning!", "practice", model_calls=None, tool_calls=0, seconds=2.0, sent_back=None),
        _line("a47", "15 orders; Wren Pennick; 24 April 2026.", "practice", compute_ran=None, tool_calls=None),
    ]
    s, r = _files(tmp_path, "practice", lines)
    assert M.main(["score", "--results", str(r), "--set", str(s)]) == 0
    out = {ln.split()[0]: ln for ln in capsys.readouterr().out.splitlines() if ln.split()}
    assert "0 of 1" in out["trap"] and out["trap"].count("1 of 1") >= 3  # both, computing ran, sent back
    assert "0 of 0" in out["quick"] and "(n/r 1)" in out["quick"]  # nothing to score; calls not recorded
    assert "3 of 3" in out["multi_part"] and "(n/r 1)" in out["multi_part"]
    assert out["all"].split()[1] == "3"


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


def test_a_transport_failure_is_not_scored_as_wrong():
    j = M.judge({"transport_error": True, "text": "", "seconds": 1.0}, TRAP_ROW)
    s = M.summarize([j])
    assert s["right"] == (0, 0) and s["failed"] == 1
