"""Next leaps 28-c (R5.19): the nightly test's HELD-OUT rules 2 to 4, and its
two-nights done line.

Pinned:
* rule 2: EVERY reader of the coding record's table is listed here with the
  way it leaves the nightly test's rows out; a new reader fails this file
  until it is listed (and so looked at). The real-work figures — the menu's
  lines, the panel's rows, chat's answer, the folder list, the Board's
  outcomes, the user's own commits keeping work — are BYTE FOR BYTE the same
  with nightly rows on record;
* rule 3: one run per task, tool, model and app version (the claim's unique
  ref); each night draws tasks not drawn before — two nights on a scratch
  folder give two different task sets;
* rule 4: a model's nightly line is its newest app version's runs alone;
* the replay's tools are read-only or journaled, so the record's reading of
  a model's commit never counts a nightly run;
* a nightly run's turn teaches nothing: both chat lanes' end-of-reply seams
  (``keep_lookup_miss``, ``learn_from_reply``) keep no miss and no example
  inside a run (``replay.in_run``).
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness import scoreboard_panel as SP
from iron_jarvis.harness_bench import replay as R
from tests.test_scoreboard_replay_task import (  # noqa: F401 — the fixtures
    CALC, COMMAND, RUNNER, TEST_CALC, commit, engine, fresh_reads, git, kept_piece, replay_schema_db,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"

#: Every file that reads the coding record's table, and how it leaves the
#: nightly test's rows out. A new reader is added here only after it is
#: checked to do the same.
READERS = {
    "harness/scoreboard.py": "every count goes through _real; the rest read rows by refs of real work, "
                             "source == work, or a session's own replies",
    "harness/scoreboard_panel.py": "rows_of goes through scoreboard._real; the nightly line through replay.nightly",
    "harness/board.py": "_outcomes filters source != replay",
    "daemon/routes/night_land.py": "unsettle_kept reads a session's merged rows (a nightly row has no session "
                                   "and is never kept)",
    "core/db.py": "the table's registration only",
    "harness_bench/replay.py": "THE VIEW: the nightly test's own reads and writes",
}


def _readers() -> set[str]:
    out = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "CodingOutcome" in text or re.search(r"\bcodingoutcome\b", text, re.IGNORECASE):
            out.add(path.relative_to(SRC).as_posix())
    return out


def test_every_reader_of_the_coding_record_is_listed():
    assert _readers() == set(READERS), sorted(_readers() ^ set(READERS))


def test_each_listed_reader_leaves_the_nightly_rows_out_by_its_own_words():
    board = (SRC / "harness/board.py").read_text(encoding="utf-8")
    assert "C.source != SOURCE_REPLAY" in board.replace("\r\n", "\n")
    panel = (SRC / "harness/scoreboard_panel.py").read_text(encoding="utf-8")
    assert "SB._real(select(SB.CodingOutcome)" in panel
    land = (SRC / "daemon/routes/night_land.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "table.session_id == str(thread_id), table.verdict == SB.KEPT" in land
    sb = (SRC / "harness/scoreboard.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    # Every aggregate of the record goes through _real.
    for fn in ("def summary(", "def folders(", "def spellings("):
        body = sb.split(fn, 1)[1].split("\ndef ", 1)[0]
        assert "_real(" in body, fn


def _real_world(engine, folder: str) -> None:
    for i in range(6):
        SB.note(engine, session_id=f"c{i}", ref=f"c{i}:t", folder=folder, surface=SB.SURFACE_TOOL, tool="codex",
                model="gpt-x", verdict=SB.KEPT if i < 5 else SB.THROWN,
                how=SB.HOW_COMMITTED if i < 5 else SB.HOW_DISCARDED, checked=SB.CHECK_PASSED, kind=SB.KIND_FIX,
                seconds=40.0 + i, usage={"pay": {"usd": 0.1}})
    for i in range(3):
        SB.note(engine, session_id=f"j{i}", ref=f"j{i}:t", folder=folder, surface=SB.SURFACE_CODE,
                tool=SB.TOOL_JARVIS, provider="ollama", model="qwen3", verdict=SB.KEPT, how=SB.HOW_MERGED,
                checked=SB.CHECK_FAILED if i == 0 else SB.CHECK_PASSED)


def _nightly_world(engine, folder: str) -> None:
    for i, ok in enumerate([True, True, False, True, False, True, True]):
        task = R.ReplayTask(ref=f"j0:t{i}", folder=folder, key=SB.folder_key(folder), top=folder, offset="",
                            commit=f"c{i}", parent=f"p{i}", tests=("tests/test_x.py",), added=(), request="r",
                            command="c", local_only=False)
        for provider, model in (("ollama", "qwen3"), ("openai", "gpt-x")):
            ref, why = R.claim(engine, task, provider, model, version="1.0.0", night=f"n{i}")
            assert ref, why
            R.finish(engine, ref, passed=ok, why="")
    # And one row still running, one not run.
    task = R.ReplayTask(ref="j0:run", folder=folder, key=SB.folder_key(folder), top=folder, offset="", commit="x",
                        parent="y", tests=("t",), added=(), request="r", command="c", local_only=False)
    ref, _ = R.claim(engine, task, "ollama", "qwen3", version="1.0.0", night="nx")
    ref2, _ = R.claim(engine, task, "codex", "gpt-x", version="1.0.0", night="nx")
    R.finish(engine, ref2, passed=None, why="stopped")


def _snapshot(engine, folder: str) -> dict:
    from iron_jarvis.harness import board as BD
    from iron_jarvis.settings import records_scoreboard as RS

    key = SB.folder_key(folder)
    panel = SP.panel(engine, folder)
    for r in panel["rows"]:
        r.pop("nightly", None)  # the nightly line is its own, apart from the real work
    platform = SimpleNamespace(engine=engine)
    told = RS.report(platform, None, folder, "", phone=False, withhold=False)
    data = json.loads(json.dumps(told.data, default=str))
    for r in data["rows"]:
        r.pop("nightly", None)
    lines = [ln for ln in told.output.splitlines() if not ln.strip().startswith(f"- {R.LINE}")]
    outcomes = BD._outcomes(engine, [f"c{i}" for i in range(6)] + [f"j{i}" for i in range(3)])  # noqa: SLF001
    return json.loads(json.dumps({
        "summary": SB.summary(engine, folder), "panel": panel, "folders": SB.folders(engine, 50),
        "spellings": sorted(SB.spellings(engine, key) or []), "chat": lines, "chat_rows": data,
        "board": {k: v for k, v in sorted(outcomes.items())} if isinstance(outcomes, dict) else outcomes,
        "kept_by_commits": SB.keep_own_commits(engine, folder),
    }, sort_keys=True, default=str))


def test_the_real_work_figures_are_byte_for_byte_the_same_with_nightly_rows(engine):
    folder = "C:/code/shop"
    _real_world(engine, folder)
    before = _snapshot(engine, folder)
    _nightly_world(engine, folder)
    after = _snapshot(engine, folder)
    assert json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True)
    # ... while the nightly line is there, apart.
    rows = SP.panel(engine, folder)["rows"]
    jarvis = next(r for r in rows if r["tool"] == SB.TOOL_JARVIS)
    assert jarvis["nightly"] == "Nightly test: passed 5 of 7"
    assert next(r for r in rows if r["tool"] == "codex")["nightly"] == ""
    # Chat's coding_record says the same line, on its own line.
    from iron_jarvis.settings import records_scoreboard as RS

    told = RS.report(SimpleNamespace(engine=engine), None, folder, "", phone=False, withhold=False)
    assert "Nightly test: passed 5 of 7" in [ln.strip().lstrip("- ").strip() for ln in told.output.splitlines()]
    assert [r["nightly"] for r in told.data["rows"] if r["tool"] == SB.TOOL_JARVIS] == ["Nightly test: passed 5 of 7"]


def test_one_run_per_task_tool_model_and_version(engine):
    folder = "C:/code/shop"
    task = R.ReplayTask(ref="s:t", folder=folder, key=SB.folder_key(folder), top=folder, offset="", commit="b",
                        parent="a", tests=("t",), added=(), request="r", command="c", local_only=False)
    ref, why = R.claim(engine, task, "ollama", "qwen3", version="1.0.0", night="n1")
    assert ref and not why
    again, why = R.claim(engine, task, "ollama", "qwen3", version="1.0.0", night="n2")
    assert again == "" and why == "this change was already tested on this model and version"
    assert R.claim(engine, task, "ollama", "llama4", version="1.0.0", night="n2")[0]
    assert R.claim(engine, task, "ollama", "qwen3", version="1.0.1", night="n2")[0]
    assert R.drawn(engine, SB.folder_key(folder), "ollama", "qwen3", "1.0.0") == {"s:t"}


def test_a_nightly_line_never_mixes_app_versions(engine):
    folder = "C:/code/shop"
    key = SB.folder_key(folder)
    for i, ok in enumerate([True, True, True]):
        task = R.ReplayTask(ref=f"s:a{i}", folder=folder, key=key, top=folder, offset="", commit="b", parent="a",
                            tests=("t",), added=(), request="r", command="c", local_only=False)
        R.finish(engine, R.claim(engine, task, "ollama", "qwen3", version="1.0.0", night="n1")[0], passed=ok, why="")
    with session_scope(engine) as db:  # the older version's runs are older
        for row in db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.source == SB.SOURCE_REPLAY)).all():
            row.created_at = datetime(2026, 12, 1)
            db.add(row)
        db.commit()
    task = R.ReplayTask(ref="s:b", folder=folder, key=key, top=folder, offset="", commit="b", parent="a",
                        tests=("t",), added=(), request="r", command="c", local_only=False)
    R.finish(engine, R.claim(engine, task, "ollama", "qwen3", version="1.1.0", night="n2")[0], passed=False, why="")
    got = R.nightly(engine, key)[(SB.SURFACE_CODE, SB.TOOL_JARVIS, "ollama", "qwen3")]
    assert (got["passed"], got["failed"], got["version"]) == (0, 1, "1.1.0")
    assert got["words"] == "Nightly test: passed 0 of 1 (too few to judge)"


def test_the_words_carry_their_count_and_no_percentage():
    assert R.words(4, 6) == "Nightly test: passed 4 of 6"
    assert R.words(2, 3) == "Nightly test: passed 2 of 3 (too few to judge)"
    assert R.words(0, 0) == ""


def test_the_replay_tools_are_read_only_or_journaled(tmp_path):
    from iron_jarvis.platform import build_platform
    from iron_jarvis.tools.base import Reversibility

    platform = build_platform(str(tmp_path / "root"))
    names = set(platform.registry.names())
    assert R.REPLAY_TOOLS <= names, R.REPLAY_TOOLS - names
    for name in R.REPLAY_TOOLS:
        tool = platform.registry.get(name)
        assert tool.reversibility in (Reversibility.READONLY, Reversibility.REVERSIBLE), name
    # No command, web, extension, helper, memory or skill tool.
    assert not R.REPLAY_TOOLS & {"shell", "process_start", "web_fetch", "web_search", "mcp_read_resource",
                                 "delegate", "spawn_agent", "skill_load", "skill_search", "page_open"}


# --------------------------------------------------------------------------- #
# two nights, two different task sets (the done line)
# --------------------------------------------------------------------------- #


def _many_kept(tmp_path, engine) -> Path:
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T08:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    code = CALC
    for i in range(4):
        code += f"\n\ndef f{i}(x):\n    return x + {i + 1}\n"
        test = (f"from calc import f{i}\n\n\ndef test_f{i}_adds_its_own_number_to_what_it_is_given():\n"
                f"    assert f{i}(10) == {11 + i}, \"the function number {i} should add {i + 1} to ten\"\n")
        commit(repo, f"2026-12-0{i + 2}T11:00:00Z", {"calc.py": code, f"tests/test_f{i}.py": test})
        kept_piece(engine, repo, sid=f"s{i}", files=("calc.py", f"tests/test_f{i}.py"),
                   ended=f"2026-12-0{i + 2}T10:30:00", request=f"Add f{i} to calc.py.")
    return repo


def test_two_nights_draw_two_different_task_sets(tmp_path, monkeypatch, engine):
    from iron_jarvis.core.config import Config
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _many_kept(tmp_path, engine)
    config = Config(home=tmp_path / "home", project_root=tmp_path)
    config.nightly_test_folders = [str(repo)]
    d = SimpleNamespace(platform=SimpleNamespace(engine=engine, config=config))
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list[tuple[str, str]] = []

    async def fake_run(d, task, provider, model, ref, *, stop):
        runs.append((task.ref, ref))
        R.finish(engine, ref, passed=True, why="")
        return True, "the check passed"

    monkeypatch.setattr(R, "run_task", fake_run)
    monkeypatch.setattr(R, "_SWEPT", True)  # the shared temporary folder is not this test's
    R._TASKS.clear()  # noqa: SLF001
    R._VALID.clear()  # noqa: SLF001
    nights = {}
    for night, at in (("first", datetime(2026, 12, 10, 23, 30)), ("second", datetime(2026, 12, 11, 23, 30))):
        before = len(runs)
        for _ in range(5):  # the loop looks every 5 minutes
            asyncio.run(R.night_pass(d, now=at, cap=2))
        nights[night] = {t for t, _ref in runs[before:]}
    assert len(nights["first"]) == 2 and len(nights["second"]) == 2, nights
    assert not nights["first"] & nights["second"], nights
    # The oldest kept changes first, then the next ones.
    assert nights["first"] == {"s0:t1", "s1:t1"} and nights["second"] == {"s2:t1", "s3:t1"}


def test_a_nightly_runs_turn_keeps_no_miss_and_no_example(monkeypatch):
    """Both chat lanes end a reply with ``keep_lookup_miss`` and
    ``learn_from_reply``: outside a run each keeps what the reply taught;
    inside a nightly test's run each returns before it keeps anything (the
    lookup's routing and Improvements never hear of a replayed request)."""
    from iron_jarvis.capability_search import extensions, learned, misses
    from iron_jarvis.capability_search import join as cj
    from iron_jarvis.capability_search import task_step
    from iron_jarvis.daemon import chat_turn as CT
    from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody

    kept: list = []
    monkeypatch.setattr(cj.FOUND, "last_answer", lambda key: {"query": "bake bread"})
    monkeypatch.setattr(misses, "miss_of", lambda answer, words="": ("unknown", "", ["bread"]))
    monkeypatch.setattr(misses, "done_another_way", lambda *a, **k: False)
    monkeypatch.setattr(misses, "reply_counts", lambda *a, **k: True)
    monkeypatch.setattr(misses, "keep", lambda engine, **k: kept.append("miss") or "group-1")
    monkeypatch.setattr(learned, "keep_example", lambda engine, **k: kept.append("example") or "example-1")
    monkeypatch.setattr(extensions, "directory_for", lambda *a, **k: [])
    monkeypatch.setattr(task_step, "leaves_network", lambda *a, **k: False)
    body = ChatBody(messages=[ChatMessageBody(role="user", content="Please bake some bread for the shop.")],
                    thread_id="th1", turn_id="tu1")
    ctx = SimpleNamespace(session_id="build:bench-replay-x", turn_id="tu1")
    d = SimpleNamespace(platform=SimpleNamespace(engine=object(), registry=None, providers=None, config=None))

    async def reply_end():
        miss = await CT.keep_lookup_miss(d, body, ctx, tools_used=[], trust_state={},
                                         reply="I can't bake bread.")
        await CT.learn_from_reply(d, body, ctx, understood=None, tools_used=["read_file", "write_file"],
                                  trust_state={}, provider="ollama", model="qwen3")
        return miss

    assert asyncio.run(reply_end()) == "group-1" and kept == ["miss", "example"]
    kept.clear()
    token = R._GUARD.set(R._Guard(frozenset()))  # noqa: SLF001 — inside a nightly run
    try:
        assert R.in_run() is True
        assert asyncio.run(reply_end()) is None
    finally:
        R._GUARD.reset(token)  # noqa: SLF001
    assert kept == [] and R.in_run() is False
