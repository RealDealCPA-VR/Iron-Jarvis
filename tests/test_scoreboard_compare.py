"""Next leaps 28-b (R4.32): this folder's record by kind of work, with the
usual time and cost of a kept piece, and the one comparison sentence.

Pinned:
* the sentence: 7 of 9 against 6 of 9 says nothing; under 8 decided pieces
  on either side says nothing however wide the gap; a clear gap says the
  sentence with BOTH counts; the pair said is the one that clears the rule by
  most; two models of one tool are named with their models;
* the kind of work is ONE fixed rule over the changed files (named from the
  folder down) and the helpers' team roles; a test class's name
  (``FooTest.java``) is read case-sensitively, in the file's own spelling,
  through every seam, so ``Latest.java`` is never a test file;
* the cost of a piece keeps pay per use, your plan, free and "cost not
  known" apart: METERED MONEY AND A LIST-PRICE EQUIVALENT ARE NEVER ADDED,
  a plan is never said in money, a missing price is never $0, and money is
  "measured" only when every paid part was the vendor's own figure;
* the seams write the kind, time and usage (a Chat › Code reply line, an
  attempt, a Build › Code reply's events); a row written first by a check
  takes them later and never loses the first reading;
* the one-time pass gives the rows already on record their details and
  writes no new row and changes no verdict; a Build › Code turn whose start
  the log lost gets no kind and no time from either one-time pass;
* the panel's words: every figure carries its count, no percentage and no
  "best"; the nightly test's rows are never read; the route through the REAL
  app; chat's ``coding_record`` says the same, and holds Local only pieces
  back from the SAME read it tells (a piece written meanwhile is never told).
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from sqlmodel import create_engine, select

from iron_jarvis.core.db import init_db, session_scope
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness import scoreboard_panel as SP
from iron_jarvis.settings import records_scoreboard as RS
from tests.test_scoreboard_backfill import FIN, REPO, _chat_session, _old_world, _reply

FOLDER = "C:/code/shop"


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'ij.db').as_posix()}")
    init_db(eng)
    return eng


def piece(engine, n: int, *, verdict: str = "", tool: str = "codex", model: str = "gpt-x", provider: str = "",
          kind: str = "", seconds=None, usage=None, source: str = SB.SOURCE_WORK, folder: str = FOLDER) -> None:
    how = {SB.KEPT: SB.HOW_COMMITTED, SB.THROWN: SB.HOW_DISCARDED}.get(verdict, "")
    assert SB.note(engine, session_id=f"{tool}{model}{n}", ref=f"{tool}{model}{n}:t1", folder=folder,
                   surface=SB.SURFACE_TOOL if tool != SB.TOOL_JARVIS else SB.SURFACE_CODE, tool=tool,
                   provider=provider, model=model, verdict=verdict, how=how, source=source,
                   kind=kind, seconds=seconds, usage=usage)


def record(engine, tool: str, model: str, kept: int, of: int, **kw) -> None:
    for i in range(of):
        piece(engine, i, verdict=SB.KEPT if i < kept else SB.THROWN, tool=tool, model=model, **kw)


def row(engine, ref: str) -> SB.CodingOutcome:
    with session_scope(engine) as db:
        got = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == ref)).first()
        db.expunge(got)
    return got


# --------------------------------------------------------------------------- #
# the sentence
# --------------------------------------------------------------------------- #


def test_seven_of_nine_against_six_of_nine_says_nothing(engine):
    record(engine, "codex", "gpt-x", 7, 9)
    record(engine, "claude-code", "opus", 6, 9)
    assert SP.clears(7, 9, 6, 9) is False and SP.clears(6, 9, 7, 9) is False
    assert SP.panel(engine, FOLDER)["sentence"] == ""


def test_a_clear_gap_says_the_sentence_with_both_counts(engine):
    record(engine, "codex", "gpt-x", 9, 10)
    record(engine, "claude-code", "opus", 2, 10)
    said = SP.panel(engine, FOLDER)["sentence"]
    assert said == "Here, Codex's work was kept more often than Claude Code's (9 of 10 against 2 of 10)."


def test_under_eight_decided_on_either_side_says_nothing_however_wide_the_gap(engine):
    record(engine, "codex", "gpt-x", 7, 7)
    record(engine, "claude-code", "opus", 0, 12)
    assert SP.clears(7, 7, 0, 12) is False
    assert SP.panel(engine, FOLDER)["sentence"] == ""
    # The eighth decided piece is the first one that may be told.
    assert SP.clears(8, 8, 0, 12) is True


def test_work_not_decided_never_counts_toward_the_eight(engine):
    record(engine, "codex", "gpt-x", 7, 7)
    for i in range(20, 25):
        piece(engine, i, tool="codex", model="gpt-x")  # not decided
    record(engine, "claude-code", "opus", 0, 10)
    assert SP.panel(engine, FOLDER)["sentence"] == ""


def test_the_pair_said_is_the_one_that_clears_the_rule_by_most_and_one_tool_is_named_with_its_models():
    rows = [
        {"name": "Codex (gpt-a)", "kept": 9, "samples": 10},
        {"name": "Codex (gpt-b)", "kept": 6, "samples": 10},
        {"name": "Iron Jarvis", "kept": 1, "samples": 10},
    ]
    assert SP.comparison(rows) == \
        "Here, Codex (gpt-a)'s work was kept more often than Iron Jarvis's (9 of 10 against 1 of 10)."


def test_two_models_of_one_tool_are_told_apart_in_the_sentence(engine):
    record(engine, "codex", "gpt-a", 10, 10)
    record(engine, "codex", "gpt-b", 1, 10)
    assert SP.panel(engine, FOLDER)["sentence"] == \
        "Here, Codex (gpt-a)'s work was kept more often than Codex (gpt-b)'s (10 of 10 against 1 of 10)."


# --------------------------------------------------------------------------- #
# the kind of work
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("paths, roles, want", [
    (["app.py"], [], SB.KIND_FIX),
    (["app.py", "util.py"], [], SB.KIND_FIX),
    (["app.py", "util.py", "views.py"], [], SB.KIND_FEATURE),
    (["app.py", "util.py", "tests/test_app.py"], [], SB.KIND_FIX),
    (["tests/test_app.py", "src/__tests__/a.test.tsx", "b_test.go", "c.spec.ts", "conftest.py"], [], SB.KIND_TEST),
    (["FooTest.java"], [], SB.KIND_TEST),
    (["src/UserTests.cs", "ui/CartTest.swift"], [], SB.KIND_TEST),
    # A test class's name is case-sensitive: an ordinary word ending in
    # "test" is never a test file.
    (["Latest.java"], [], SB.KIND_FIX),
    (["Contest.kt"], [], SB.KIND_FIX),
    (["Protest.swift"], [], SB.KIND_FIX),
    (["FooTest.java", "Latest.java"], [], SB.KIND_FIX),
    ([], ["test"], SB.KIND_TEST),
    ([], ["test", "code"], ""),
    ([], ["review"], ""),
    ([], [], ""),
    (["app.py"], ["test"], SB.KIND_FIX),
])
def test_the_kind_of_work_is_one_fixed_rule(paths, roles, want):
    assert SB.kind_of(paths, roles) == want


def test_files_are_named_from_the_folder_down():
    root = "C:/work/tests/shop" if SB.os.name == "nt" else "/work/tests/shop"
    got = SB.names_under([f"{root}/app.py", f"{root}/tests/test_app.py", "rel.py",
                          ("D:/elsewhere/tests/x.py" if SB.os.name == "nt" else "/elsewhere/tests/x.py")], [root])
    assert got == ["app.py", "tests/test_app.py", "rel.py", "x.py"]
    # A folder that sits under a "tests" folder never makes its files tests.
    assert SB.kind_of(got[:1]) == SB.KIND_FIX


def test_a_test_class_is_read_in_its_own_spelling_through_every_seam(tmp_path):
    """Every caller of the rule hands it the file's OWN spelling (a folder
    that folds case must not turn ``FooTest.java`` into ``footest.java``):
    the folder-down names, a Chat › Code reply line, an attempt, a Build ›
    Code reply's events."""
    root = str(tmp_path / "Shop")
    assert SB.names_under([f"{root}/src/FooTest.java"], [root]) == ["src/FooTest.java"]
    line = {"documents": [f"{root}/src/FooTest.java"]}
    assert SB.chat_details(line, [root])[0] == SB.KIND_TEST
    assert SB.attempt_details({"files": ["src/FooTest.java"]})[0] == SB.KIND_TEST
    evs = [{"type": "tool", "kind": "write", "status": "done", "path": f"{root}/src/FooTest.java"},
           {"type": "tool", "kind": "edit", "status": "done", "path": "src/BarTests.kt"}]
    assert SB.hosted_details(evs, root)[0] == SB.KIND_TEST
    evs[0]["path"] = f"{root}/src/Latest.java"
    assert SB.hosted_details(evs, root)[0] == SB.KIND_FIX


# --------------------------------------------------------------------------- #
# cost: never added
# --------------------------------------------------------------------------- #


def test_metered_money_and_a_list_price_equivalent_are_never_added():
    line = {"calls": [
        {"provider": "claude-cli", "model": "sonnet",
         "usage": {"input_tokens": 9000, "output_tokens": 1000, "cost_usd": 0.5, "list_price_equivalent": True}},
        {"provider": "anthropic", "model": "claude-x", "usage": {"input_tokens": 100, "output_tokens": 50,
                                                                 "cost_usd": 0.02}},
    ]}
    _kind, _s, used = SB.chat_details(line)
    assert used == {SB.PLAN_TOKENS: 10000, SB.PAY_USD: 0.02, SB.PAY_MEASURED: False}
    said = SP.cost_lines([used])
    assert said == ["Pay per use: usually $0.02 a kept piece, estimated (1 piece)",
                    "Your plan: usually 10,000 tokens a kept piece (1 piece)"]
    assert not any("0.52" in s for s in said)
    # A plan's work alone is never said in money.
    only_plan = SP.cost_lines([{SB.PLAN_TOKENS: 4000}, {SB.PLAN_TOKENS: 6000}])
    assert only_plan == ["Your plan: usually 5,000 tokens a kept piece (2 pieces)"] and "$" not in only_plan[0]


class _Proxy:
    """A providers manager whose model proxy's routing table sends every
    model to ``place`` (``"cloud"``, ``"local"``, or None: no table)."""

    def __init__(self, place):
        self.place = place

    def upstream_place(self, name, model):
        return self.place

    def get(self, name):
        return None


def test_a_missing_price_is_never_zero_dollars_and_your_own_models_are_free():
    mine = _Proxy(None)  # no proxy table describes it: the name decides
    used = SB.usage_of_parts([SB.usage_part("ollama", "qwen3", {"input_tokens": 70, "output_tokens": 30}, manager=mine),
                              SB.usage_part("someone", "unknown-model", {"input_tokens": 5, "output_tokens": 5},
                                            manager=mine)])
    assert used == {SB.FREE_TOKENS: 100, SB.UNPRICED_TOKENS: 10}
    said = SP.cost_lines([used])
    assert said == ["Free: usually 100 tokens a kept piece, on your own models (1 piece)", "Cost not known: 1 piece"]
    assert not any("$" in s for s in said)


PROXIED = ("fleet-gw", "custom", "ollama")
PAID = {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.3}
BARE = {"input_tokens": 100, "output_tokens": 50}


@pytest.mark.parametrize("name", PROXIED)
def test_a_proxy_that_sends_the_call_to_a_cloud_service_is_never_said_free(name):
    """A model proxy the user runs that sends this model on to a cloud
    service was billed: its money is pay per use, else "cost not known",
    NEVER free, sorted the same way as 46-a's What it cost (v1.514.0 F9).
    With no manager to ask, a name such a proxy could have is never free."""
    from iron_jarvis.eval.usage_view import usage_row_is_local

    cloud, local = _Proxy("cloud"), _Proxy("local")
    assert SB.usage_part(name, "gpt-x", PAID, manager=cloud) == {SB.PAY_USD: 0.3, SB.PAY_MEASURED: False}
    assert SB.usage_part(name, "gpt-x", BARE, manager=cloud) == {SB.UNPRICED_TOKENS: 150}
    assert SB.usage_part(name, "gpt-x", BARE, manager=local) == {SB.FREE_TOKENS: 150}
    # The same answer What it cost gives for the same call.
    assert usage_row_is_local(name, "gpt-x", cloud) is False and usage_row_is_local(name, "gpt-x", local) is True
    # No manager: not known is safer than free; its known money is kept.
    assert SB.usage_part(name, "gpt-x", PAID) == {SB.PAY_USD: 0.3, SB.PAY_MEASURED: False}
    assert SB.usage_part(name, "gpt-x", BARE) == {SB.UNPRICED_TOKENS: 150}


def test_every_part_of_a_reply_and_an_attempt_asks_the_proxy(engine):
    """Each call, the older line's own route, each helper and an attempt are
    sorted with the manager; the panel then never says Free for them."""
    cloud, local = _Proxy("cloud"), _Proxy("local")
    calls = {"calls": [{"provider": "fleet-gw", "model": "gpt-x", "usage": PAID}]}
    route = {"route": {"provider": "fleet-gw", "model": "gpt-x"}, "usage": BARE}
    helper = {"helpers": [{"role": "test", "provider": "fleet-gw", "model": "gpt-x", "usage": BARE}]}
    item = {"provider": "fleet-gw", "model": "gpt-x", "files": ["x.py"], "usage": BARE}
    for line, billed in ((calls, {SB.PAY_USD: 0.3, SB.PAY_MEASURED: False}),
                         (route, {SB.UNPRICED_TOKENS: 150}), (helper, {SB.UNPRICED_TOKENS: 150})):
        assert SB.chat_details(line, manager=cloud)[2] == billed
        assert SB.chat_details(line, manager=local)[2] == {SB.FREE_TOKENS: 150}
        assert not any(s.startswith("Free") for s in SP.cost_lines([SB.chat_details(line, manager=cloud)[2]]))
    assert SB.attempt_details(item, manager=cloud)[2] == {SB.UNPRICED_TOKENS: 150}
    assert SB.attempt_details(item, manager=local)[2] == {SB.FREE_TOKENS: 150}


def test_the_names_a_proxy_could_have_are_the_fleet_registrys_own():
    from iron_jarvis.fleet.registry import FleetRegistry

    for name in ("fleet-gw", "FLEET-Box", "custom", "ollama", "anthropic", "openai", "claude-cli", "lmstudio",
                 "opencode-cli", "pi/local-models", ""):
        assert SB.may_be_a_proxy(name) is bool(FleetRegistry._node_id_for(name)), name


def _proxied_world(engine) -> None:
    _chat_session(engine, "px", git={}, messages=[
        {"role": "user", "content": "go"},
        _reply("p1", route={"provider": "fleet-gw", "model": "gpt-x"},
               calls=[{"provider": "fleet-gw", "model": "gpt-x", "usage": BARE}]),
    ])


def _usage_of(engine, ref: str) -> dict:
    return SB.usage_of(row(engine, ref))


def test_the_one_time_passes_sort_with_the_manager(engine, tmp_path):
    """The first start's backfill and the details pass both sort a piece's
    usage with the providers manager (``backfill_at_start`` hands over
    ``platform.providers``)."""
    from types import SimpleNamespace

    home = tmp_path / "home"
    _proxied_world(engine)
    plat = SimpleNamespace(engine=engine, config=SimpleNamespace(home=home), providers=_Proxy("local"))
    asyncio.run(SB.backfill_at_start(plat))
    assert _usage_of(engine, "px:p1") == {SB.FREE_TOKENS: 150}


def test_the_details_pass_at_start_sorts_with_the_manager(engine, tmp_path):
    """A database whose backfill had run (an older app) gets its details at
    the next start, sorted with ``platform.providers``; and the pass on its
    own sorts with the manager it is given."""
    from types import SimpleNamespace
    from sqlalchemy import text

    home = tmp_path / "home"
    _proxied_world(engine)
    assert SB.backfill(engine, home) == 1
    assert _usage_of(engine, "px:p1") == {SB.UNPRICED_TOKENS: 150}, "no manager: never free"
    with engine.begin() as conn:
        conn.execute(text("UPDATE codingoutcome SET usage_json=NULL"))
    plat = SimpleNamespace(engine=engine, config=SimpleNamespace(home=home), providers=_Proxy("local"))
    asyncio.run(SB.backfill_at_start(plat))
    assert _usage_of(engine, "px:p1") == {SB.FREE_TOKENS: 150}


def test_the_details_pass_on_its_own_sorts_with_the_manager_it_is_given(engine, tmp_path):
    from sqlalchemy import text

    home = tmp_path / "home"
    _proxied_world(engine)
    assert SB.backfill(engine, home, manager=_Proxy("cloud")) == 1
    assert _usage_of(engine, "px:p1") == {SB.UNPRICED_TOKENS: 150}
    with engine.begin() as conn:
        conn.execute(text("UPDATE codingoutcome SET usage_json=NULL"))
    assert SB.fill_details(engine, home, manager=_Proxy("local")) == 0
    assert _usage_of(engine, "px:p1") == {SB.FREE_TOKENS: 150}


def test_money_is_measured_only_when_every_paid_part_was_the_vendors_own_figure():
    evs = [{"type": "usage", "input": 10, "output": 5, "cost_usd": 0.3, "list_price": False,
            "cost_reported_by": "Claude Code", "per_use": True}]
    assert SB.hosted_usage(evs) == {SB.PAY_USD: 0.3, SB.PAY_MEASURED: True}
    legacy = [{k: v for k, v in evs[0].items() if k != "per_use"}]  # stored before the mark
    assert SB.hosted_usage(legacy) == {SB.PAY_USD: 0.3, SB.PAY_MEASURED: True}
    mixed = evs + [{"type": "usage", "input": 1, "output": 1, "cost_usd": 0.1, "list_price": False}]
    assert SB.hosted_usage(mixed) == {SB.PAY_USD: 0.3, SB.PAY_MEASURED: True, SB.UNPRICED_TOKENS: 2},         "a figure with no per-use mark is never money"
    sub = [{"type": "usage", "input": 900, "output": 100, "cost_usd": 4.0, "list_price": True}]
    assert SB.hosted_usage(sub) == {SB.PLAN_TOKENS: 1000}
    assert SP.cost_lines([{SB.PAY_USD: 0.3, SB.PAY_MEASURED: True}]) == \
        ["Pay per use: usually $0.30 a kept piece, measured (1 piece)"]
    assert SP.cost_lines([{SB.PAY_USD: 0.3, SB.PAY_MEASURED: True}, {SB.PAY_USD: 0.1, SB.PAY_MEASURED: False}]) == \
        ["Pay per use: usually $0.20 a kept piece, estimated (2 pieces)"]


def _tool_usage_events(tool: str) -> list[dict]:
    """The usage event each Build › Code tool's OWN driver emits for a reply
    that cost $0.41 by its own figure (the real driver, not a hand-made shape)."""
    got: list = []

    async def write(obj):
        return None

    common = {"write": write, "emit": got.append, "ask": lambda a: None, "on_session_id": lambda s: None}
    if tool == "pi":
        from iron_jarvis.hosted import pi as P

        d = P.PiDriver(mode="own", **common)
        d.turn_open = True
        d.on_message({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "stop", "content": [],
            "usage": {"input": 9000, "output": 1000, "cost": {"total": 0.41}}}})
        d.on_message({"type": "agent_settled", "aborted": False})
    elif tool in ("grok", "opencode", "antigravity"):
        from iron_jarvis.hosted.antigravity import AntigravityDriver
        from iron_jarvis.hosted.grok import GrokDriver
        from iron_jarvis.hosted.opencode import OpenCodeDriver

        cls = {"grok": GrokDriver, "opencode": OpenCodeDriver, "antigravity": AntigravityDriver}[tool]
        d = cls(mode="ask", **common)
        d.turn_open = True
        d._usage.update(input=9000, output=1000)
        d.turn_cost = lambda: 0.41
        d._end("completed")
    else:
        from iron_jarvis.hosted import claude as C
        from tests.test_second_review_account_secrets_v1515 import _init

        d = C.ClaudeDriver(mode="ask", cwd="", **common)
        d.on_message(_init("ANTHROPIC_API_KEY" if tool == "claude-key" else "none"))
        d.on_message({"type": "result", "subtype": "success", "result": "ok", "total_cost_usd": 0.41,
                      "usage": {"input_tokens": 9000, "output_tokens": 1000}})
    return [e for e in got if e.get("type") == "usage"]


@pytest.mark.parametrize("tool", ["pi", "grok", "opencode", "antigravity"])
def test_a_tools_own_price_table_figure_is_never_pay_per_use(tool):
    """Pi and the ACP tools price every call from their own tables and cannot
    tell a sign-in plan from a key: their figure is never money in the record."""
    evs = _tool_usage_events(tool)
    assert evs and evs[0]["cost_usd"] == 0.41 and "per_use" not in evs[0], evs
    got = SB.hosted_usage(evs)
    assert got == {SB.UNPRICED_TOKENS: 10000}, got
    assert SP.cost_lines([got]) == ["Cost not known: 1 piece"]


def test_claude_code_on_a_pay_per_use_key_is_measured_money_and_its_plan_is_tokens(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-token-value")
    key = _tool_usage_events("claude-key")
    assert key[0]["per_use"] is True, "the driver itself says the cost was billed per use"
    assert SB.hosted_usage(key) == {SB.PAY_USD: 0.41, SB.PAY_MEASURED: True}
    plan = _tool_usage_events("claude-plan")
    assert "per_use" not in plan[0]
    assert SB.hosted_usage(plan) == {SB.PLAN_TOKENS: 10000}


# --------------------------------------------------------------------------- #
# the seams' details
# --------------------------------------------------------------------------- #


def test_a_chat_code_reply_line_gives_its_kind_time_and_usage(engine):
    tid = "s1"
    line = _reply("r1", documents=[f"{REPO}.ij-worktrees/{tid}/a.py", f"{REPO}.ij-worktrees/{tid}/b.py",
                                   f"{REPO}.ij-worktrees/{tid}/c.py"],
                  timing={"startedAt": 1_000, "endedAt": 91_000, "ms": 90_500},
                  calls=[{"provider": "anthropic", "model": "claude-x",
                          "usage": {"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.04}}],
                  helpers=[{"role": "test", "provider": "anthropic", "model": "claude-x",
                            "usage": {"input_tokens": 3, "output_tokens": 2, "cost_usd": 0.01}}])
    _chat_session(engine, tid, git={}, messages=[{"role": "user", "content": "go"}, line])
    assert SB.note_chat_reply(engine, tid, "r1", line) is True
    got = row(engine, f"{tid}:r1")
    assert (got.kind, got.seconds) == (SB.KIND_FEATURE, 90.5)
    assert json.loads(got.usage_json) == {SB.PAY_USD: 0.05, SB.PAY_MEASURED: False}


def test_an_attempt_gives_its_kind_time_and_usage(engine):
    card = {"items": [
        {"id": "try1", "provider": "openai", "model": "model-a", "files": ["tests/test_x.py"], "ms": 4000,
         "usage": {"input_tokens": 10, "output_tokens": 10, "cost_usd": 0.2}, "finish": FIN, "tests": "passed"},
        {"id": "try2", "provider": "openai", "model": "model-b", "files": ["x.py"], "ms": 9000,
         "usage": {"input_tokens": 1, "output_tokens": 1, "list_price_equivalent": True}},
    ], "kept": "try1"}
    _chat_session(engine, "t", git={}, messages=[])
    assert SB.note_attempts(engine, "t", "a1", card, kept_id="try1") == 2
    one, two = row(engine, "t:a1:try1"), row(engine, "t:a1:try2")
    assert (one.kind, one.seconds, SB.usage_of(one)) == (SB.KIND_TEST, 4.0, {SB.PAY_USD: 0.2, SB.PAY_MEASURED: False})
    assert (two.kind, two.seconds, SB.usage_of(two)) == (SB.KIND_FIX, 9.0, {SB.PLAN_TOKENS: 2})


def test_a_build_code_reply_gives_its_kind_time_and_usage_from_its_own_events(tmp_path):
    folder = str(tmp_path / "proj")
    evs = [
        {"type": "user", "turn": "u1", "at": "2026-12-01T10:00:00Z"},
        {"type": "tool", "turn": "u1", "kind": "write", "status": "done", "path": f"{folder}/tests/test_a.py"},
        {"type": "tool", "turn": "u1", "kind": "edit", "status": "done", "path": str(tmp_path / "outside.md")},
        {"type": "usage", "turn": "u1", "input": 400, "output": 100, "cost_usd": 0.9, "list_price": True},
        {"type": "done", "turn": "u1", "stop": "completed", "at": "2026-12-01T10:02:30Z"},
    ]
    kind, secs, used = SB.hosted_details(evs, folder)
    assert (kind, secs, used) == (SB.KIND_TEST, 150.0, {SB.PLAN_TOKENS: 500})
    # The turn's own start wins over its first event.
    _k, secs2, _u = SB.hosted_details(evs, folder, "2026-12-01T09:59:00+00:00")
    assert secs2 == 210.0


def test_a_row_a_check_wrote_first_takes_the_details_later_and_never_loses_the_first_reading(engine):
    assert SB.note(engine, session_id="s", ref="s:t", folder=FOLDER, surface=SB.SURFACE_TOOL, tool="codex",
                   checked="passed")
    assert row(engine, "s:t").kind in (None, "") and row(engine, "s:t").seconds is None
    SB.note(engine, session_id="s", ref="s:t", folder=FOLDER, surface=SB.SURFACE_TOOL, tool="codex",
            kind=SB.KIND_FIX, seconds=12, usage={SB.PLAN_TOKENS: 5})
    got = row(engine, "s:t")
    assert (got.kind, got.seconds, SB.usage_of(got), got.checked) == (SB.KIND_FIX, 12.0, {SB.PLAN_TOKENS: 5}, "passed")
    SB.note(engine, session_id="s", ref="s:t", folder=FOLDER, surface=SB.SURFACE_TOOL, tool="codex",
            kind=SB.KIND_FEATURE, seconds=99, usage={SB.PLAN_TOKENS: 9}, verdict=SB.KEPT)
    got = row(engine, "s:t")
    assert (got.kind, got.seconds, SB.usage_of(got), got.verdict) == (SB.KIND_FIX, 12.0, {SB.PLAN_TOKENS: 5}, "")


def test_the_one_time_pass_gives_old_rows_their_details_and_writes_no_new_row(engine, tmp_path):
    home = tmp_path / "home"
    _old_world(engine, home)
    assert SB.backfill(engine, home) == 7
    # An older app's rows: no details yet (the columns were added empty).
    with engine.begin() as conn:
        from sqlalchemy import text

        conn.execute(text("UPDATE codingoutcome SET kind=NULL, seconds=NULL, usage_json=NULL"))
    before = {r.ref: (r.verdict, r.how, r.checked) for r in _all(engine)}
    # A reply line the first backfill never saw (in an older session): the
    # pass must not make it a piece.
    _chat_session(engine, "late", git={"merged_at": "2026-11-05T10:00:00"}, messages=[_reply("l1")])
    assert SB.fill_details(engine, home) == 0
    after = {r.ref: r for r in _all(engine)}
    assert {k: (r.verdict, r.how, r.checked) for k, r in after.items()} == before
    assert "late:l1" not in after
    # Each piece now has what its own facts say.
    assert after["tries:a1:try1"].kind == SB.KIND_FIX
    assert after["app_1:u1"].kind == SB.KIND_FIX
    assert SB.fill_details(engine, home) == -1, "once per database"


def _cut_log(engine, home, sid: str = "cut_1") -> None:
    """A Build › Code session whose log lost its oldest lines: turn ``u1``
    has no ``user`` event left (its start and its first steps are gone),
    ``u2`` is whole and starts 30 minutes before it ends."""
    from pathlib import Path

    from iron_jarvis.hosted.events import session_dir
    from iron_jarvis.hosted.models import HostedSessionRecord

    with session_scope(engine) as db:
        db.add(HostedSessionRecord(id=sid, harness="codex", folder=REPO, model="gpt-x"))
        db.commit()
    log = Path(session_dir(home, sid))
    log.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "tool", "turn": "u1", "kind": "edit", "status": "done", "path": f"{REPO}/a.py",
         "at": "2026-12-01T09:29:00Z"},
        {"type": "usage", "turn": "u1", "input": 300, "output": 100, "list_price": True,
         "at": "2026-12-01T09:29:50Z"},
        {"type": "done", "turn": "u1", "stop": "completed", "at": "2026-12-01T09:30:00Z"},
        {"type": "user", "turn": "u2", "text": "and this", "at": "2026-12-01T10:00:00Z"},
        {"type": "tool", "turn": "u2", "kind": "write", "status": "done", "path": f"{REPO}/b.py",
         "at": "2026-12-01T10:29:00Z"},
        {"type": "usage", "turn": "u2", "input": 40, "output": 10, "list_price": True,
         "at": "2026-12-01T10:29:50Z"},
        {"type": "done", "turn": "u2", "stop": "completed", "at": "2026-12-01T10:30:00Z"},
    ]
    (log / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


@pytest.mark.parametrize("pass_", ["backfill", "fill_details"])
def test_a_turn_whose_start_the_log_lost_gets_no_kind_and_no_time_from_either_one_time_pass(engine, tmp_path, pass_):
    """The one-time passes read a session's log from its tail, and the log
    drops its oldest lines: a turn whose ``user`` event is gone never gets a
    kind or a time (the first reading stands, so a wrong one would stay for
    good); its usage, sent at its end, stands. A whole turn is timed from its
    own start."""
    from sqlalchemy import text

    home = tmp_path / "home"
    _cut_log(engine, home)
    assert SB.backfill(engine, home) == 2
    if pass_ == "fill_details":
        with engine.begin() as conn:
            conn.execute(text("UPDATE codingoutcome SET kind=NULL, seconds=NULL, usage_json=NULL"))
        assert SB.fill_details(engine, home) == 0
    cut, whole = row(engine, "cut_1:u1"), row(engine, "cut_1:u2")
    assert (cut.kind or "", cut.seconds) == ("", None), "a half-read turn is never given a kind or a time"
    assert SB.usage_of(cut) == {SB.PLAN_TOKENS: 400}
    assert (whole.kind, whole.seconds, SB.usage_of(whole)) == (SB.KIND_FIX, 1800.0, {SB.PLAN_TOKENS: 50})


def test_a_turn_whose_start_the_log_lost_is_not_counted_in_a_session_that_switched_tools(engine, tmp_path):
    """The cut-off ``user`` event also named the tool the turn was sent to: in
    a session that switched tools, the turn is never credited to a guess."""
    from pathlib import Path

    from iron_jarvis.hosted import tool_switch as TS
    from iron_jarvis.hosted.events import session_dir

    home = tmp_path / "home"
    _cut_log(engine, home)
    (Path(session_dir(home, "cut_1")) / TS.FILE).write_text(json.dumps({"parked": {
        "claude-code": {"hid": "h-1", "model": "claude-opus-5-5"},
    }}), encoding="utf-8")
    assert SB.backfill(engine, home) == 1
    assert {r.ref for r in _all(engine)} == {"cut_1:u2"}


def _all(engine) -> list[SB.CodingOutcome]:
    with session_scope(engine) as db:
        got = list(db.exec(select(SB.CodingOutcome)).all())
        for r in got:
            db.expunge(r)
    return got


# --------------------------------------------------------------------------- #
# the panel's words
# --------------------------------------------------------------------------- #


def test_every_figure_on_the_panel_carries_its_count_and_none_is_a_percentage_or_best(engine):
    for i in range(6):
        piece(engine, i, verdict=SB.KEPT if i < 4 else SB.THROWN, kind=SB.KIND_FIX if i % 2 else SB.KIND_FEATURE,
              seconds=60 * (i + 1), usage={SB.PAY_USD: 0.1 * (i + 1), SB.PAY_MEASURED: False})
    piece(engine, 9, kind=SB.KIND_TEST)  # not decided
    got = SP.panel(engine, FOLDER)
    (r,) = got["rows"]
    texts = [r["words"], r["time"], *r["cost"], *[k["words"] for k in r["kinds"]]]
    assert [k["words"] for k in r["kinds"]] == [
        "Small fix: kept 2 of 3 (too few to judge)",
        "Feature: kept 2 of 3 (too few to judge)",
        "Test work: 1 not decided yet",
    ]
    # Only the KEPT pieces: 1, 2, 3 and 4 minutes, usually 2.5 -> "2 min"
    # (round half to even) and money 0.1..0.4 -> $0.25.
    assert r["time"] == "Usual time for a kept piece: 2 min (4 pieces)"
    assert r["cost"] == ["Pay per use: usually $0.25 a kept piece, estimated (4 pieces)"]
    for t in texts + [got["sentence"]]:
        assert "%" not in t and "best" not in t.lower()
    for t in texts:
        assert re.search(r"\d", t), t


def test_a_piece_whose_kind_is_not_known_is_in_the_totals_only_and_time_and_cost_are_kept_pieces_only(engine):
    piece(engine, 1, verdict=SB.KEPT, kind=SB.KIND_FIX, seconds=10, usage={SB.PLAN_TOKENS: 100})
    piece(engine, 2, verdict=SB.KEPT, kind="", seconds=30, usage={SB.PLAN_TOKENS: 300})
    piece(engine, 3, verdict=SB.THROWN, kind=SB.KIND_FIX, seconds=9000, usage={SB.PAY_USD: 9.0})
    (r,) = SP.panel(engine, FOLDER)["rows"]
    assert r["words"] == "In this folder: kept 2 of 3 (too few to judge)"
    assert [k["words"] for k in r["kinds"]] == ["Small fix: kept 1 of 2 (too few to judge)"]
    assert r["time"] == "Usual time for a kept piece: 20 s (2 pieces)"
    assert r["cost"] == ["Your plan: usually 200 tokens a kept piece (2 pieces)"]


def test_the_panel_never_reads_the_nightly_tests_rows(engine):
    record(engine, "codex", "gpt-x", 9, 10)
    record(engine, "claude-code", "opus", 9, 10, source=SB.SOURCE_REPLAY)
    got = SP.panel(engine, FOLDER)
    assert [r["tool"] for r in got["rows"]] == ["codex"] and got["sentence"] == ""


def test_the_panel_through_the_real_app_with_the_team_beside_it(tmp_path):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import asgi

    app = create_app(str(tmp_path / "home"))
    engine = app.state.platform.engine
    record(engine, "codex", "gpt-x", 9, 10, kind=SB.KIND_FIX, seconds=30)
    record(engine, "claude-code", "opus", 2, 10)

    async def go():
        return await asgi(app, "GET", f"/build/scoreboard/panel?folder={FOLDER}")

    status, got = asyncio.run(go())
    assert status == 200, got
    assert got["title"] == "This folder's record" and got["compare_min"] == 8
    assert got["sentence"] == "Here, Codex's work was kept more often than Claude Code's (9 of 10 against 2 of 10)."
    codex = next(r for r in got["rows"] if r["tool"] == "codex")
    assert codex["kinds"][0]["words"] == "Small fix: kept 9 of 10"
    assert codex["time"] == "Usual time for a kept piece: 30 s (9 pieces)"
    assert isinstance(got["team"], list) and got["note"] == SP.CHOOSE_NOTE


def test_the_team_beside_it_is_read_through_records_for_unchanged(monkeypatch):
    from types import SimpleNamespace

    from iron_jarvis.agents import model_team as T
    from iron_jarvis.agents import team_record as TR

    member = SimpleNamespace(name="quick", provider="ollama", roles="code,test")
    monkeypatch.setattr(T, "team_members", lambda platform: [member])
    monkeypatch.setattr(T, "pinned_model", lambda platform, r: "qwen3")
    monkeypatch.setattr(T, "roles_of", lambda r: ["code", "test"])
    asked = {}

    def records_for(engine, members, role="", models=None):
        asked.update(members=list(members), role=role, models=models)
        return {"quick": {"code": TR.RoleRecord(runs=5, passed=4, streak=0)}}

    monkeypatch.setattr(TR, "records_for", records_for)
    got = SP.team(SimpleNamespace(engine=None))
    assert asked == {"members": ["quick"], "role": "", "models": {"quick": ("ollama", "qwen3")}}
    assert got == [{"name": "quick", "model": "ollama/qwen3", "roles": [
        {"role": "code", "label": "Writing code", "words": "good (4 of 5 passed)"},
        {"role": "test", "label": "Running and fixing tests", "words": "no record yet"},
    ]}]


# --------------------------------------------------------------------------- #
# chat
# --------------------------------------------------------------------------- #


def test_chat_says_the_kinds_the_time_the_cost_and_the_sentence(engine):
    from types import SimpleNamespace

    record(engine, "codex", "gpt-x", 9, 10, kind=SB.KIND_FEATURE, seconds=120,
           usage={SB.PLAN_TOKENS: 2000})
    record(engine, "claude-code", "opus", 2, 10)
    out = RS.report(SimpleNamespace(engine=engine), None, FOLDER, "", phone=False, withhold=False, settle=False)
    text = out.output
    assert "  - Feature: kept 9 of 10" in text
    assert "  - Usual time for a kept piece: 2 min (9 pieces)" in text
    assert "  - Your plan: usually 2,000 tokens a kept piece (9 pieces)" in text
    assert "Here, Codex's work was kept more often than Claude Code's (9 of 10 against 2 of 10)." in text
    assert out.data["sentences"] == ["Here, Codex's work was kept more often than Claude Code's (9 of 10 against 2 of 10)."]


def test_a_local_only_piece_written_while_the_answer_reads_is_never_told_to_a_cloud_turn(engine, monkeypatch):
    """The Local only pieces held back and the pieces told come from ONE
    read: a Local only piece written just before the record is read (after
    any earlier count) is held back, never told."""
    from types import SimpleNamespace

    record(engine, "codex", "gpt-x", 1, 1)
    real = SP.rows_of

    def written_meanwhile(eng, key, **kw):
        if not any(r.local_only for r in real(eng, key)):
            assert SB.note(eng, session_id="lo1", ref="lo1:t1", folder=FOLDER, surface=SB.SURFACE_TOOL,
                           tool="pi", model="own-model", verdict=SB.KEPT, how=SB.HOW_COMMITTED, local_only=True)
        return real(eng, key, **kw)

    monkeypatch.setattr(SP, "rows_of", written_meanwhile)
    out = RS.report(SimpleNamespace(engine=engine), None, FOLDER, "", phone=False, withhold=True, settle=False)
    assert "own-model" not in out.output
    assert [r["tool"] for r in out.data["rows"]] == ["codex"]
    assert RS.LOCAL_HELD in out.output


def test_this_folders_record_arms_the_chat_tool():
    assert RS.scoreboard_tools_for("show me this folder's record") == [RS.NAME]
    assert RS.scoreboard_tools_for("what does this folder's record say?") == [RS.NAME]
    assert RS.scoreboard_tools_for("what's in this folder") == []
