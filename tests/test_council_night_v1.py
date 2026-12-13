"""Next leaps 23-e (R5.15) — THE COUNCIL AT NIGHT (``harness/council_night``).

Tonight's "Try it on several models" is "Ask the council" (D-23.1): a night
task asked of the council is done by the user's coding tools and models,
each in its own copy of the folder, judged by the same check; the morning's
row carries the council's card and its suggestion. At night (D-23.3):

* a tool starts only when it is read on a plan or locally, in the mode that changes files in
  its own copy WITHOUT asking and asks before anything else; a tool billed
  per use, one that signs in by itself, or one with no such mode never
  starts (refused when queued, and a "Did not start" row if it changed
  since);
* a tool's card waits the night's card wait, then is DECLINED, and its
  attempt ends "Needs you" (never "Finished", never suggested);
* a check the user has not said yes to is not run at night;
* Emergency stop stops every seat.

Driven through the REAL night loop (``routes/night.night_pass``), the real
night start (``council_night.prepare_night`` → ``build_attempts.
maybe_start``), the real attempts driver, the real check runner and REAL git
in ``tmp_path``. The coding tools are STAND-INS (``StandInTools`` of the 23-a
suite, the Build › Code service's own calls) — no test starts a real coding
tool — and the night clock and the card-wait clock are injected.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.agents import model_team as MT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_night as CN
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.hosted import proof as PROOF
from iron_jarvis.hosted import service as hosted_service
from iron_jarvis.hosted import store
from iron_jarvis.hosted.claude import PER_USE_KEY_WORDS
from iron_jarvis.hosted.driver import Ask
from iron_jarvis.providers import cli_auth
from iron_jarvis.providers.adapters.claude_native.transport import BACKEND_SWITCHES
from iron_jarvis.providers.adapters.codex_native.adapter import _AUTH_ENV as CODEX_AUTH_ENV
from tests.test_build_accounts_v1368 import isolate
from tests.test_build_attempts_v1397 import CODEX, FIXED, LOCAL, TEST_CMD, WRONG, World, make_calc_repo, wire_models
from tests.test_build_git_v1375 import no_real_gh
from tests.test_build_sessions_v1367 import asgi, messages_of, until
from tests.test_council_tools_v1 import GIT, StandInTools, say_yes_to_the_check
from tests.test_night_shift_review_v1398 import _ended

pytestmark = [pytest.mark.usefixtures("no_network"),
              pytest.mark.skipif(GIT is None, reason="git is not installed")]

#: Codex's modes where it has "Auto edits" (off Windows), and where it does not.
CODEX_WITH_EDITS = {"ask": ("untrusted", "workspace-write"), "edits": ("on-request", "workspace-write"),
                    "plan": ("untrusted", "workspace-write"), "full": ("never", "danger-full-access")}
CODEX_WITHOUT_EDITS = {"ask": ("untrusted", "danger-full-access"), "plan": ("untrusted", "danger-full-access"),
                       "full": ("never", "danger-full-access")}
TASK = "fix the add function in calc.py so the tests pass"
SCRIPTS = {
    "claude-code": {"calc.py": WRONG, "claude_notes.txt": "claude was here\n"},
    "codex": {"calc.py": FIXED, "codex_notes.txt": "codex was here\n"},
}


#: The sign-in reads the night started meanwhile (``codex login status``), by
#: program: never a real one in a test.
READS: list[str] = []
#: What the stand-in ``codex login status`` says when the night's START reads
#: it now (``cli_auth.CliAuthProbe.read_in``), by the ``CODEX_HOME`` it runs
#: with (``None`` = this PC's own login; ``"*"`` = any home); a value that is
#: an exception is raised. And every such read: ``(program, CODEX_HOME)``.
CODEX_SAYS: dict[Any, Any] = {}
START_READS: list[tuple[str, Any]] = []
STAND_IN_PROGRAM = "stand-in-codex"


def _codex_sign_in(monkeypatch, detail: "str | None", *, age_s: float = 0.0) -> None:
    """Codex's own ``codex login status`` as last read (None = not read yet),
    ``age_s`` seconds ago."""
    probe = cli_auth.DEFAULT_PROBE
    if detail is None:
        monkeypatch.delitem(probe._cache, "codex", raising=False)  # noqa: SLF001
        return
    monkeypatch.setitem(probe._cache, "codex",  # noqa: SLF001
                        cli_auth.CliAuthStatus("codex", True, True, detail, probe._clock() - age_s))  # noqa: SLF001


def _home_of(env: dict[str, str]) -> Any:
    return next((v for k, v in env.items() if k.upper() == "CODEX_HOME"), None)


def _stand_in_status(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
    """The stand-in for ``codex login status`` run by the night's start: never
    a real program (the program found is :data:`STAND_IN_PROGRAM`)."""
    assert argv[0] == STAND_IN_PROGRAM and argv[1:] == ["login", "status"], argv
    home = _home_of(env)
    START_READS.append((argv[0], home))
    said = CODEX_SAYS.get(home, CODEX_SAYS.get("*", "Logged in using ChatGPT"))
    if isinstance(said, BaseException):
        raise said
    return (0, said, "") if "Logged in" in said else (1, said, "")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    no_real_gh(monkeypatch)
    READS.clear()
    START_READS.clear()
    CODEX_SAYS.clear()
    probe = cli_auth.DEFAULT_PROBE
    monkeypatch.setattr(probe, "_start", READS.append)
    # No real coding tool is ever asked how it signs in.
    monkeypatch.setattr(probe, "_which", lambda binary: STAND_IN_PROGRAM if binary == "codex" else None)
    monkeypatch.setattr(probe, "_runner", lambda argv: _stand_in_status(argv, {}))
    monkeypatch.setattr(probe, "_env_runner", _stand_in_status, raising=False)
    _codex_sign_in(monkeypatch, "Logged in using ChatGPT")
    # None of the names that move a tool off its plan comes in from the
    # shell that runs the tests (a run started inside a coding tool has its
    # address set): each test sets the one it means.
    for _want, name, _value, _words in ENV_CASES:
        monkeypatch.delenv(name, raising=False)
    yield from isolate(tmp_path, monkeypatch)


# --------------------------------------------------------------------------- #
# the stand-ins
# --------------------------------------------------------------------------- #


class _Live:
    def __init__(self) -> None:
        self.asks: dict[str, Ask] = {}
        self.driver: Any = None


class NightTools(StandInTools):
    """The 23-a stand-in tools, plus Antigravity (signs in by itself) and a
    card: a tool in ``asks`` raises ONE card (``Bash``) before it works and
    waits for its answer (a deny lets it carry on, as a real tool does)."""

    def __init__(self, app, scripts, *, asks: tuple[str, ...] = (), per_use: "dict[str, str] | None" = None,
                 **kw) -> None:
        super().__init__(app, scripts, **kw)
        self.asks = asks
        #: A tool that says it runs on an API key, and how: "driver" (its
        #: start frame, kept on the live driver), "notice" (its words in the
        #: reply) or "usage" (a cost marked per use) — then works 3 s.
        self.per_use = per_use or {}
        self.answers: list[tuple[str, str, str, str, str]] = []
        self._answered: dict[str, asyncio.Event] = {}
        #: Sessions whose coding tool was closed (``close_tool``), in order.
        self.closed: list[str] = []

    def harnesses(self) -> list[dict[str, Any]]:
        return [*super().harnesses(),
                {"id": "antigravity", "label": "Antigravity", "installed": True, "signed_in": None,
                 "own_sign_in": True}]

    async def _work(self, row: Any, turn: Any) -> None:
        how = self.per_use.get(row.harness)
        if how == "driver":
            from types import SimpleNamespace

            self.live.setdefault(row.id, _Live()).driver = SimpleNamespace(_per_use_key="apiKeyHelper")
        elif how == "notice":
            turn.events.append({"type": "notice", "text": PER_USE_KEY_WORDS["ANTHROPIC_API_KEY"], "turn": turn.id})
        elif how == "usage":
            turn.events.append({"type": "usage", "input": 10, "output": 5, "cost_usd": 0.01, "per_use": True,
                                "turn": turn.id})
        if how in ("driver", "notice"):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(turn.finished.wait(), timeout=3.0)
            if turn.finished.is_set():
                return
        if row.harness in self.asks:
            live = self.live.setdefault(row.id, _Live())
            ask = Ask(id=f"ask_{row.harness}", kind="approval", tool="Bash")
            live.asks[ask.id] = ask
            ev = self._answered.setdefault(ask.id, asyncio.Event())
            await ev.wait()
        await super()._work(row, turn)

    async def answer(self, sid: str, request_id: str, decision: str, message: str = "", answers: Any = None,
                     *, actor: str = "app") -> dict[str, Any]:
        live = self.live.get(sid)
        if live is None or request_id not in live.asks:
            from iron_jarvis.hosted.service import Refused

            raise Refused("No such question is waiting (it was answered, or the session stopped).", 404)
        live.asks.pop(request_id)
        self.answers.append((sid, request_id, decision, message, actor))
        self._answered.setdefault(request_id, asyncio.Event()).set()
        return {"ok": True, "request_id": request_id, "decision": decision}

    async def close_tool(self, sid: str) -> dict[str, Any]:
        """The service's "Close it now" (its tree kill is pinned by
        ``test_build_app_programs_v14220.py::test_the_beat_and_close_routes``):
        refused while the session's reply still runs, as the real one is."""
        from iron_jarvis.hosted import words as W
        from iron_jarvis.hosted.service import Refused

        if any(t.sid == sid and t.running for t in self.turns.values()):
            raise Refused(W.RUNNING)
        self.closed.append(sid)
        return {"ok": True, "closed": True, "stopped": []}


def _night_clock(monkeypatch) -> None:
    monkeypatch.setattr(N, "CLOCK", lambda: datetime(2026, 10, 26, 23, 30).astimezone())


def _costs(monkeypatch, **by_provider: str) -> None:
    """The tools' vendors' cost (a subscription CLI is "your plan" unless said);
    every other provider as the real table says."""
    real = MT.cost_type
    table = {"claude-cli": "plan", "codex-cli": "plan", "grok-cli": "plan", **by_provider}

    def cost(platform, provider, model=""):  # noqa: ANN001
        return table[provider] if provider in table else real(platform, provider, model)

    monkeypatch.setattr(MT, "cost_type", cost)


def _app(tmp_path, monkeypatch, *, codex_edits: bool = True):
    _night_clock(monkeypatch)
    monkeypatch.setattr(hosted_service, "CODEX_MODES", CODEX_WITH_EDITS if codex_edits else CODEX_WITHOUT_EDITS)
    app = create_app(str(tmp_path / "home"))
    cfg = app.state.platform.config
    cfg.default_provider, cfg.default_model = LOCAL
    return app


def _tools(app, scripts=None, **kw) -> NightTools:
    svc = NightTools(app, scripts if scripts is not None else SCRIPTS, **kw)
    app.state.platform.hosted = svc
    return svc


async def _queue(app, repo: Path, picks: list[dict[str, str]], words: str = TASK) -> tuple[int, dict]:
    return await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": words, "try_on": picks})


def _card(app, task: dict) -> dict:
    line = N.last_reply_line(messages_of(app, task["thread_id"]))
    assert line is not None and isinstance(line.get(A.LINE_KEY), dict), line
    return line[A.LINE_KEY]


def _row(app, task_id: str) -> dict:
    nights = M.list_summaries(app.state.platform.engine)
    return next(r for n in nights for r in n["rows"] if r["id"] == task_id)


TOOLS2 = [{"tool": "claude-code"}, {"tool": "codex"}]


# --------------------------------------------------------------------------- #
# DONE WHEN: a night council of two stand-in tools is on the morning row
# with its suggestion
# --------------------------------------------------------------------------- #


async def test_a_night_council_of_two_tools_is_on_the_morning_row_with_its_card_and_suggestion(
    tmp_path, monkeypatch,
):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    say_yes_to_the_check(app, repo)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    assert task["try_on"] == TOOLS2, task["try_on"]

    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]], out
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    assert card["council"] is True and card["check"], card
    items = {i["id"]: i for i in card["items"]}
    claude, codex = items["try1"], items["try2"]
    assert (claude["kind"], claude["tool"], codex["tool"]) == ("tool", "claude-code", "codex")
    # Each tool worked in its OWN copy, in the night's mode: changes files
    # without asking, asks before anything else — never looser.
    assert [b["mode"] for b in svc.created] == ["edits", "edits"], svc.created
    assert len({b["folder"] for b in svc.created}) == 2
    for b in svc.created:
        assert Path(b["folder"]) != repo
    for it in (claude, codex):
        assert store.get(app.state.platform.engine, it["session"]).council_of.startswith(ended["thread_id"] + ":")
    # The SAME check judged both: Codex passed, Claude Code failed.
    assert codex["proof"]["tests"] == "passed" and claude["proof"]["tests"] == "failed", (codex, claude)
    # The suggestion, from the card's own record.
    assert card["suggestion"]["pick"] == "try2", card["suggestion"]
    assert card["suggestion"]["words"].startswith("Suggested: Codex."), card["suggestion"]
    # Never "done": the user picks one in the morning.
    assert ended["state"] == N.NEEDS_YOU, (ended["state"], ended["notes"])
    said = [n["text"] for n in ended["notes"] if n["kind"] == "attempts"]
    assert said and said[-1].startswith("The council made 2 attempts and all 2 finished."), said
    assert "Suggested: Codex." in said[-1], said

    # THE MORNING: the task's row has the council's words and suggestion.
    await night_routes.morning_pass(app.state.d, [task["id"]])
    row = _row(app, task["id"])
    assert row["state"] == N.NEEDS_YOU and row["try_on"] == 2, row
    assert any("Suggested: Codex." in n for n in row["needs"]), row["needs"]
    assert M.TRY_ON_NOTE in row["commit_note"], row["commit_note"]
    # The user's own folder is untouched until they keep one.
    assert (repo / "calc.py").read_bytes().startswith(b"def add(a, b):\n    return a - b")


# --------------------------------------------------------------------------- #
# a tool's card at night: declined after the night's wait, "needs you"
# --------------------------------------------------------------------------- #


async def test_a_tools_card_is_declined_after_the_nights_wait_and_its_attempt_needs_you(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app, asks=("claude-code",))
    say_yes_to_the_check(app, repo)
    # The card-wait clock: every look is an hour later (the night's wait is
    # 15 minutes by default) — measured, never slept.
    ticks = itertools.count(0, 3600)
    monkeypatch.setattr(CN, "NIGHT_CLOCK", lambda: float(next(ticks)))
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    N.flush_notes()
    card = _card(app, ended)
    claude = next(i for i in card["items"] if i.get("tool") == "claude-code")
    codex = next(i for i in card["items"] if i.get("tool") == "codex")

    # Declined through the service's own answer, as a timeout, with the
    # night's words to the tool — never allowed.
    assert len(svc.answers) == 1, svc.answers
    sid, rid, decision, message, actor = svc.answers[0]
    assert (sid, rid, decision, actor) == (claude["session"], "ask_claude-code", "deny", CN.ACTOR)
    assert "left for the user" in message and "Claude Code asked to use Bash" in message, message
    # Its attempt needs the user: never "Finished", never suggested.
    assert claude["why"] == CN.NEEDS_YOU_WHY and claude["state"] == "stopped", claude
    assert claude["words"].startswith("Needs you: Claude Code asked to use Bash at night"), claude["words"]
    assert card["suggestion"]["pick"] == "try2", card["suggestion"]
    assert codex["why"] == "finished"
    # The task: "needs you", with what was declined kept for the morning.
    task_now = N.get_task(app.state.platform.engine, task["id"])
    assert task_now["state"] == N.NEEDS_YOU, task_now
    declined = [n["text"] for n in task_now["notes"] if n["kind"] == "declined"]
    assert declined and declined[0].startswith("Needs your OK: Claude Code asked to use Bash"), task_now["notes"]
    words = next(n["text"] for n in task_now["notes"] if n["kind"] == "attempts")
    assert "1 finished and 1 needs you" in words, words


async def test_a_card_is_never_declined_before_the_nights_wait(monkeypatch):
    """The wait is the night's ``night_card_wait_minutes``: a card younger
    than that is left for the bell and the phone."""
    now = [1000.0]
    monkeypatch.setattr(CN, "NIGHT_CLOCK", lambda: now[0])

    class Svc:
        answered: list[str] = []

        async def answer(self, sid, rid, decision, message="", answers=None, *, actor="app"):  # noqa: ANN001
            self.answered.append(rid)
            return {"ok": True}

    live = _Live()
    live.asks["a1"] = Ask(id="a1", kind="approval", tool="Bash")
    turn = N.NightTurn(task_id="t", card_wait_s=900.0)
    cards = CN.NightCards(turn, "Codex")
    q: asyncio.Queue = asyncio.Queue()
    svc = Svc()
    assert await cards.look(svc, "s1", live, "try1", q) == 0
    now[0] += 899.0
    assert await cards.look(svc, "s1", live, "try1", q) == 0 and svc.answered == []
    now[0] += 1.0
    assert await cards.look(svc, "s1", live, "try1", q) == 1 and svc.answered == ["a1"]
    kind, aid, event, _data = q.get_nowait()
    assert (kind, aid, event) == ("frame", "try1", C.EV_DECLINED)


def test_a_question_card_is_said_as_a_question_and_a_tool_card_by_its_tool_name_only():
    assert CN.ask_words("Codex", Ask(id="1", kind="question", tool="ask_user")) == "Codex asked you a question"
    ask = Ask(id="2", kind="approval", tool="Bash", data={"input": {"command": "rm -rf /"}})
    assert CN.ask_words("Codex", ask) == "Codex asked to use Bash"


# --------------------------------------------------------------------------- #
# nothing pay-per-use starts; no tool works looser than the night's mode
# --------------------------------------------------------------------------- #


async def test_a_pay_per_use_tool_or_one_that_signs_in_by_itself_is_refused_when_queued(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch, **{"codex-cli": "pay"})
    app.state.platform.config.team_paid_cap_usd = 50.0  # even with room under the limit
    svc = _tools(app)
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409, out
    assert out["detail"].startswith("Codex is pay per use, and at night the council works only on your plans"), out
    assert out["detail"].endswith("so the task was not queued."), out
    status, out = await _queue(app, repo, [{"tool": "claude-code"}, {"tool": "antigravity"}])
    assert status == 409 and out["detail"].startswith("Antigravity signs in by itself"), out
    assert N.list_tasks(app.state.platform.engine) == [] and svc.created == []


async def test_at_night_a_tool_that_became_pay_per_use_and_a_pay_model_never_start_and_the_others_run(
    tmp_path, monkeypatch,
):
    """A task queued while its tools were on a plan: by night Codex bills per
    use. Its row says "Did not start" and why; so does a model billed per
    use at the $0 limit; Claude Code still runs."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    world = wire_models(app, monkeypatch, World({}))
    _costs(monkeypatch, **{"codex-cli": "pay"})
    svc = _tools(app)
    engine = app.state.platform.engine
    task = N.add_task(engine, folder=str(repo), words=TASK,
                      try_on=[{"tool": "claude-code"}, {"tool": "codex"},
                              {"provider": CODEX[0], "model": CODEX[1]}])
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    items = {i["id"]: i for i in card["items"]}
    assert [b["harness"] for b in svc.created] == ["claude-code"], svc.created
    assert not [c for c in world.calls if c["provider"] == CODEX[0]], "a pay-per-use model ran at night"
    assert items["try2"]["words"].startswith("Did not start: Codex is pay per use"), items["try2"]
    assert items["try3"]["words"].startswith(A.NOT_STARTED), items["try3"]
    assert items["try1"]["why"] == "finished", items["try1"]
    assert ended["state"] == N.NEEDS_YOU, ended


async def test_a_tool_with_no_mode_that_edits_without_asking_does_not_run_at_night(tmp_path, monkeypatch):
    """Codex where it has no "Auto edits" (Windows), Grok and Pi: at night
    every change they asked for would wait for nobody (or Pi would ask
    nothing at all) — refused when queued, in words."""
    for want in ("codex", "grok", "pi"):
        with pytest.raises(C.CouncilRefused) as got:
            monkeypatch.setattr(hosted_service, "CODEX_MODES", CODEX_WITHOUT_EDITS)
            CN.night_mode(want)
        assert "has no mode that changes files in its own copy without asking" in str(got.value), want
    monkeypatch.setattr(hosted_service, "CODEX_MODES", CODEX_WITH_EDITS)
    assert {w: CN.night_mode(w) for w in ("claude-code", "codex", "opencode", "antigravity")} == {
        "claude-code": "edits", "codex": "edits", "opencode": "edits", "antigravity": "edits"}

    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch, codex_edits=False)
    _costs(monkeypatch)
    _tools(app)
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409 and out["detail"].startswith("Codex has no mode that changes files"), out


async def test_queue_refusals_say_what_is_wrong_in_words(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    status, out = await _queue(app, repo, [{"tool": "claude-code"}])
    assert status == 400 and out["detail"] == night_routes.COUNCIL_COUNT.format(n=1), out
    status, out = await _queue(app, repo, [{"tool": "claude-code"}, {"tool": "claude-code"}])
    assert status == 400 and out["detail"].startswith("Claude Code is picked twice"), out
    status, out = await _queue(app, repo, [{"tool": "claude-code"}, {"tool": "vim"}])
    assert status == 409 and "“vim” is not one of your coding tools" in out["detail"], out
    status, out = await _queue(app, repo, [{"tool": "claude-code", "provider": "ollama"}, {"tool": "codex"}])
    assert status == 400 and out["detail"] == night_routes.PICK_EMPTY, out
    status, out = await _queue(app, repo, [{"tool": "claude-code"}, {}])
    assert status == 400 and out["detail"] == night_routes.PICK_EMPTY, out
    # A tool not signed in is said now, not in the morning.
    app.state.platform.hosted.signed_out = ("codex",)
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409 and out["detail"].startswith("Codex is not signed in"), out
    assert N.list_tasks(app.state.platform.engine) == []


async def test_a_local_only_task_never_asks_a_coding_tool(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    from iron_jarvis.daemon.routes.night import NightTaskBody, TryOnBody, add_night_task

    body = NightTaskBody(folder=str(repo), words=TASK, try_on=[TryOnBody(tool="claude-code"), TryOnBody(tool="codex")])
    with pytest.raises(N.NightRefused) as got:
        await add_night_task(app.state.d, body, local_only=True)
    assert "Local only" in str(got.value) and "Claude Code works in the cloud" in str(got.value)
    # Queued before, and Local only by night: its rows say so; nothing starts.
    task = N.add_task(app.state.platform.engine, folder=str(repo), words=TASK, try_on=TOOLS2, local_only=True)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    assert svc.created == [] and ended["state"] == N.FAILED, ended
    err = next(n["text"] for n in ended["notes"] if n["kind"] == "error")
    assert err.startswith(CN.NONE_STARTED.split(":")[0]) and "Local only" in err, err


# --------------------------------------------------------------------------- #
# the check at night: only one the user said yes to runs
# --------------------------------------------------------------------------- #


async def test_a_check_not_said_yes_to_is_not_run_at_night_and_the_suggestion_says_why(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    ran: list[str] = []
    real = PROOF.run_checks

    def run_checks(folder, command, *a, **kw):  # noqa: ANN001
        ran.append(command)
        return real(folder, command, *a, **kw)

    monkeypatch.setattr(PROOF, "run_checks", run_checks)
    # The folder proposes a check the user never said yes to (22-a's "ask").
    monkeypatch.setattr(C, "the_check", lambda engine, row: {"state": "ask", "command": TEST_CMD})
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    assert ran == [], "a check nobody said yes to ran at night"
    assert all(i["proof"]["tests"] == "ask" and i["proof"]["command"] == TEST_CMD for i in card["items"]), \
        [i.get("proof") for i in card["items"]]
    assert card["suggestion"]["pick"] == "" and card["suggestion"]["words"] == C.NO_CONFIRMED_PICK, card
    assert "review" not in card, "a reviewer was seated with no check to pass"


# --------------------------------------------------------------------------- #
# Emergency stop stops every seat
# --------------------------------------------------------------------------- #


async def test_emergency_stop_stops_every_seat_of_a_night_council(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app, hang=("claude-code", "codex"))
    app.state.platform.config.night_max_at_once = 2
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    assert await until(lambda: len(svc.created) == 2 and len(svc.turns) == 2, 60), svc.created
    started = N.get_task(app.state.platform.engine, task["id"])
    app.state.platform.config.autonomy_kill_switch = True
    stopped = await asyncio.to_thread(app.state.platform.orchestrator.stop_unattended)
    assert f"turn:{started['turn_id']}" in stopped, stopped
    ended = await _ended(app, task["id"], 60)
    assert ended["state"] == N.STOPPED, ended
    sessions = {r.id for r in store.list_rows(app.state.platform.engine) if getattr(r, "council_of", "")}
    assert len(sessions) == 2 and sessions <= set(svc.interrupted), (sessions, svc.interrupted)
    assert all(not t.running for t in svc.turns.values())
    card = _card(app, ended)
    assert [i["state"] for i in card["items"]] == ["stopped", "stopped"], card["items"]


# --------------------------------------------------------------------------- #
# askable in chat: "ask the council tonight" queues tool picks
# --------------------------------------------------------------------------- #


async def test_chat_queues_a_night_council_of_coding_tools_and_a_local_only_chat_never_does(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from iron_jarvis.providers import egress
    from iron_jarvis.settings import records_build as RB

    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    p = app.state.platform
    tool = p.registry.get("night_task_add")
    ctx = SimpleNamespace(project_id=None, session_id="chat", workspace=None)
    args = {"words": TASK, "folder": str(repo), "try_on": TOOLS2}
    with egress.local_only_scope(True):
        out = await tool.execute(args, ctx)
    assert not out.ok and out.error == RB.LOCAL_ONLY_NIGHT_TOOL, out
    assert N.list_tasks(p.engine) == []
    out = await tool.execute(args, ctx)
    assert out.ok, out.error
    assert [t["try_on"] for t in N.list_tasks(p.engine)] == [TOOLS2]
    # The queue's own rules hold in chat too: a pay-per-use tool is refused.
    _costs(monkeypatch, **{"codex-cli": "pay"})
    out = await tool.execute({**args, "words": "another task"}, ctx)
    assert not out.ok and "Codex is pay per use" in (out.error or ""), out


# --------------------------------------------------------------------------- #
# review: a tool seat never starts at night on an account at its limit or at
# or past the 95% floor (D-23.3 "inside the night's limits", G7)
# --------------------------------------------------------------------------- #


def _accounts(monkeypatch, app, tmp_path: Path, *, claude_used: float = 96.0, claude_parked: bool = False) -> None:
    """A stand-in for the account manager's cached list, turned on (H-22: as
    the app reads it, so the account a session would start on and the
    account the night judges come from ONE list): one Claude Code account
    ("Main", ``claude_used``% of its 7-day window, or parked at its limit)
    and one Codex account at 20%, each with its home. No real account
    manager runs."""
    from datetime import timedelta, timezone

    later = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    homes = {pid: tmp_path / "homes" / pid for pid in ("c-main", "x-main")}
    for home in homes.values():
        home.mkdir(parents=True, exist_ok=True)
    profiles = [{"id": "c-main", "provider": "anthropic", "title": "Main", "order": 0,
                 "cli": {"home": str(homes["c-main"])}},
                {"id": "x-main", "provider": "openai", "title": "Plus", "order": 0,
                 "cli": {"home": str(homes["x-main"])}}]
    states: dict[str, Any] = {
        "c-main": {"windows": [{"kind": "7d", "usedPercent": claude_used, "windowMins": 10080, "resetsAt": later}]},
        "x-main": {"windows": [{"kind": "5h", "usedPercent": 20, "windowMins": 300, "resetsAt": later}]},
    }
    if claude_parked:
        states["c-main"] = {"status": "parked", "parkedUntil": later, "parkedReason": {"kind": "quota-exhausted"}}
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager(profiles, states))


def test_a_tool_seats_account_at_its_limit_or_the_floor_is_refused_in_words(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    p = app.state.platform
    _accounts(monkeypatch, app, tmp_path, claude_used=96.0)
    got = CN.window_refusal(p, "claude-code", "")
    assert got.startswith("Claude Code would run on Claude Code (Main), which is at 96% of its 7-day window"), got
    assert "nothing new starts on an account at 95% or more." in got and got.endswith("Nothing started."), got
    # The account named on the seat is the one read.
    assert CN.window_refusal(p, "claude-code", "c-main") == got
    assert CN.window_refusal(p, "codex", "x-main") == "" and CN.window_refusal(p, "codex", "") == ""
    # Under the floor: it starts.
    _accounts(monkeypatch, app, tmp_path, claude_used=94.0)
    assert CN.window_refusal(p, "claude-code", "") == ""
    # At its usage limit (parked).
    _accounts(monkeypatch, app, tmp_path, claude_parked=True)
    got = CN.window_refusal(p, "claude-code", "")
    assert got.startswith("Claude Code would run on Claude Code (Main), which is at its usage limit until"), got
    # Not known (no account manager): the account's own limit decides.
    from iron_jarvis.harness import build_accounts as BA

    monkeypatch.setattr(BA, "snapshot", lambda svc: None)
    assert CN.window_refusal(p, "claude-code", "") == ""


async def test_at_night_a_tool_on_an_account_at_96_percent_never_starts_and_the_others_run(tmp_path, monkeypatch):
    """Queued while its account had room: by night Claude Code's account is at
    96% of its 7-day window. Nobody sees a start card at night, so it does
    not start — its row says why; Codex still runs."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    _accounts(monkeypatch, app, tmp_path, claude_used=96.0)
    task = N.add_task(app.state.platform.engine, folder=str(repo), words=TASK, try_on=TOOLS2)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["id"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["codex"], svc.created
    assert items["try1"]["words"].startswith("Did not start: Claude Code would run on Claude Code (Main), which is at 96%"), \
        items["try1"]
    assert items["try2"]["why"] == "finished", items["try2"]


# --------------------------------------------------------------------------- #
# review: Tonight lists only the tools the night lets work, and says why
# --------------------------------------------------------------------------- #


async def test_tonights_council_list_says_which_tools_may_work_at_night_and_why_not(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, codex_edits=False)
    _costs(monkeypatch)
    svc = _tools(app)
    svc.signed_out = ("grok",)
    status, out = await asgi(app, "GET", "/build/night/council-tools")
    assert status == 200, out
    tools = {t["id"]: t for t in out["tools"]}
    # Installed and not signed out only (Grok is signed out here).
    assert list(tools) == ["claude-code", "codex", "pi", "antigravity"], out
    assert tools["claude-code"] == {"id": "claude-code", "label": "Claude Code", "night": True, "why": ""}
    assert tools["codex"]["night"] is False and tools["codex"]["why"].startswith(
        "Codex has no mode that changes files in its own copy without asking"), tools["codex"]
    assert tools["pi"]["night"] is False and tools["pi"]["why"].startswith("Pi has no mode"), tools["pi"]
    assert tools["antigravity"]["night"] is False and tools["antigravity"]["why"].startswith(
        "Antigravity signs in by itself"), tools["antigravity"]
    for t in tools.values():
        assert not t["why"].endswith("Nothing started."), t
    # Each tool the list refuses, the queue refuses with the same words.
    repo = make_calc_repo(tmp_path / "proj")
    for want in ("codex", "pi", "antigravity"):
        status, got = await _queue(app, repo, [{"tool": "claude-code"}, {"tool": want}])
        assert status == 409 and got["detail"].startswith(tools[want]["why"].rstrip(".")), (want, got)
    # Where Codex has its "Auto edits" mode, it is offered.
    monkeypatch.setattr(hosted_service, "CODEX_MODES", CODEX_WITH_EDITS)
    status, out = await asgi(app, "GET", "/build/night/council-tools")
    assert {t["id"]: t["night"] for t in out["tools"]}["codex"] is True, out
    # An unreadable list is said, never guessed.
    svc.harnesses = lambda: (_ for _ in ()).throw(RuntimeError("x"))  # type: ignore[method-assign]
    status, out = await asgi(app, "GET", "/build/night/council-tools")
    assert status == 503 and out["detail"] == CN.NO_TOOLS_READ_LIST, out


# --------------------------------------------------------------------------- #
# review: chat's card names the council and says the tools start only if
# Iron Jarvis can tell they are on your plan
# --------------------------------------------------------------------------- #


async def test_chats_night_card_names_the_council_and_its_tools(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from iron_jarvis.settings import records_build as RB

    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    tool = app.state.platform.registry.get("night_task_add")
    ctx = SimpleNamespace(project_id=None, session_id="chat", workspace=None)
    check = await tool.spend_check({"words": TASK, "folder": str(repo), "try_on": TOOLS2}, ctx)
    assert check is not None and check.ask, check
    assert " Ask the council: Claude Code, Codex." in check.words, check.words
    assert check.words.endswith(RB.COUNCIL_CARD_TOOLS), check.words
    # Models alone: named, and no word about coding tools.
    check = await tool.spend_check({"words": TASK, "folder": str(repo),
                                    "try_on": [{"provider": "ollama", "model": "qwen3"},
                                               {"provider": "custom", "model": "glm"}]}, ctx)
    # Review note: a model is named by its provider's name, never its id.
    assert " Ask the council: Ollama · qwen3, your own model server · glm." in check.words, check.words
    assert RB.COUNCIL_CARD_TOOLS not in check.words, check.words
    # A CLI provider on its own default: the provider's name alone, never "claude-cli · default".
    check = await tool.spend_check({"words": TASK, "folder": str(repo),
                                    "try_on": [{"provider": "claude-cli", "model": "default"},
                                               {"provider": "ollama", "model": "qwen3"}]}, ctx)
    assert " Ask the council: Claude, Ollama · qwen3." in check.words, check.words
    assert "claude-cli" not in check.words and "ollama ·" not in check.words, check.words
    # No council: no council words.
    check = await tool.spend_check({"words": TASK, "folder": str(repo)}, ctx)
    assert "council" not in check.words, check.words


# --------------------------------------------------------------------------- #
# second review: a tool on its plan that is still billed per use never works
# at night (D-23.3) — its environment's key, Codex's own sign-in, and what
# the tool itself says when it starts
# --------------------------------------------------------------------------- #

#: Not shaped like any real credential: only its NAME may ever be said.
PLACEHOLDER = "placeholder-value-for-a-test"


async def test_a_tool_that_would_be_billed_per_use_by_its_sign_in_is_refused_queued_and_greyed(
    tmp_path, monkeypatch,
):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)

    async def listed(want: str) -> dict:
        status, out = await asgi(app, "GET", "/build/night/council-tools")
        assert status == 200, out
        return {t["id"]: t for t in out["tools"]}[want]

    # Claude Code with a key in this PC's environment: each name it reads.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.setenv(name, PLACEHOLDER)
        status, out = await _queue(app, repo, TOOLS2)
        assert status == 409, (name, out)
        assert out["detail"].startswith(
            f"Claude Code can use the API key in this PC's environment ({name}) instead of your plan, which is "
            "billed per use, and at night the council works only on your plans"), out
        assert out["detail"].endswith("so the task was not queued.") and PLACEHOLDER not in out["detail"], out
        row = await listed("claude-code")
        assert row["night"] is False and row["why"].startswith("Claude Code can use the API key"), row
        assert PLACEHOLDER not in row["why"], row
        monkeypatch.delenv(name)
    # Codex signed in with an API key (its own words, masked by Codex).
    _codex_sign_in(monkeypatch, "Logged in using an API key - (masked)")
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409 and out["detail"].startswith(
        "Codex is signed in with an API key, which is billed per use, and at night"), out
    assert (await listed("codex"))["why"].startswith("Codex is signed in with an API key"), out
    # Not read yet: cannot tell, so it is not queued — and a read starts.
    _codex_sign_in(monkeypatch, None)
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409 and out["detail"].startswith(
        "Iron Jarvis cannot tell yet whether Codex is signed in with your plan or with an API key"), out
    assert "codex" in READS, READS
    # Words it does not know: cannot tell either.
    _codex_sign_in(monkeypatch, "Logged in some new way")
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409 and out["detail"].startswith("Iron Jarvis cannot tell yet whether Codex"), out
    assert N.list_tasks(app.state.platform.engine) == [] and svc.created == []
    # On ChatGPT and no key in the environment: queued.
    _codex_sign_in(monkeypatch, "Logged in using ChatGPT")
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 201, out
    assert (await listed("claude-code"))["night"] is True and (await listed("codex"))["night"] is True


async def test_at_night_a_tool_whose_sign_in_became_per_use_never_starts_and_the_others_run(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    # Set by night. (A stand-in name: with the real one set, the rest of the
    # night would see an Anthropic key too; the names are pinned above.)
    monkeypatch.setattr(CN, "CLAUDE_KEY_ENV", ("IJ_TEST_CLAUDE_KEY", *CN.CLAUDE_KEY_ENV))
    monkeypatch.setenv("IJ_TEST_CLAUDE_KEY", PLACEHOLDER)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["codex"], svc.created
    assert items["claude-code"]["words"].startswith(
        "Did not start: Claude Code can use the API key in this PC's environment (IJ_TEST_CLAUDE_KEY)"), items
    assert PLACEHOLDER not in items["claude-code"]["words"]
    assert items["codex"]["why"] == "finished", items["codex"]


# --------------------------------------------------------------------------- #
# third review: THE KIND — every name in this PC's environment that moves a
# tool off its plan, read from the repository's own lists (a name added
# there is a case here): Claude Code's keys, its address and the switches to
# another cloud; Codex's own key and token, which come ahead of ChatGPT
# --------------------------------------------------------------------------- #

#: A switch's "on" value; an address on this machine that nothing answers.
SWITCH_ON = "1"
LOCAL_ADDRESS = "http://127.0.0.1:9"


def _env_cases() -> list[tuple[str, str, str, str]]:
    """``(tool, name, value, the words' start)`` for EVERY name: Claude
    Code's key names (pinned by name), its address, the backend switches of
    ``claude_native.transport`` and Codex's ``codex_native.adapter._AUTH_ENV``
    — read from those modules, never from ``council_night``."""
    out = [("claude-code", n, PLACEHOLDER,
            f"Claude Code can use the API key in this PC's environment ({n}) instead of your plan, which is "
            "billed per use, and at night the council works only on your plans")
           for n in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")]
    out.append(("claude-code", "ANTHROPIC_BASE_URL", LOCAL_ADDRESS,
                "Claude Code would send its work to the address in this PC's environment (ANTHROPIC_BASE_URL), "
                "so Iron Jarvis cannot tell whether it is on your plan or pay per use"))
    out += [("claude-code", n, SWITCH_ON,
             f"Claude Code would run on another cloud ({n} is set in this PC's environment), which is billed "
             "per use, and at night the council works only on your plans")
            for n in BACKEND_SWITCHES]
    for n in CODEX_AUTH_ENV:
        out.append(("codex", n, PLACEHOLDER,
                    f"Codex can use the API key in this PC's environment ({n}) instead of your plan, which is "
                    "billed per use" if "API_KEY" in n else
                    f"Codex would sign in with the token in this PC's environment ({n}) ahead of your plan's "
                    "sign-in, so Iron Jarvis cannot tell whether it is on your plan or pay per use"))
    return out


ENV_CASES = _env_cases()


def test_the_repositorys_own_lists_are_read_and_none_is_empty():
    # The lists the cases come from hold what the repository says they do,
    # so the cases below are never silently none.
    assert set(BACKEND_SWITCHES) >= {"CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"}
    assert set(CODEX_AUTH_ENV) >= {"CODEX_API_KEY", "CODEX_ACCESS_TOKEN"}
    assert {(t, n) for t, n, _v, _w in ENV_CASES} == {(t, n) for t in ("claude-code", "codex")
                                                      for n, _w, _s in CN.env_names(t)}
    # Every other tool that can pass the night's other rules has none.
    assert CN.env_names("grok") == [] and CN.env_names("pi") == []


@pytest.mark.parametrize(("want", "name", "value", "words"), ENV_CASES, ids=[c[1] for c in ENV_CASES])
def test_every_name_in_the_environment_that_moves_a_tool_off_its_plan_refuses_it_by_name(want, name, value, words):
    said = CN.sign_in_refusal(want, {name: value})
    assert said.startswith(words) and said.endswith("Nothing started."), said
    assert value not in said or value == SWITCH_ON, said
    # Blank is not set; the OTHER tool does not read it.
    assert CN.sign_in_refusal(want, {name: "  "}) == ""
    other = "codex" if want == "claude-code" else "claude-code"
    assert CN.sign_in_refusal(other, {name: value}) == ""


def test_the_vendors_own_address_is_not_a_gateway():
    for own in ("https://api.anthropic.com", "https://api.anthropic.com/", "HTTPS://API.ANTHROPIC.COM"):
        assert CN.sign_in_refusal("claude-code", {"ANTHROPIC_BASE_URL": own}) == "", own
    assert CN.sign_in_refusal("claude-code", {"ANTHROPIC_BASE_URL": "https://gateway.example/anthropic"}) \
        .startswith("Claude Code would send its work to the address in this PC's environment")


@pytest.mark.parametrize("name", list(BACKEND_SWITCHES))
def test_a_switch_set_off_is_off_by_the_transports_own_rule(name):
    for off in ("0", "false", "no", "off", "FALSE"):
        assert CN.sign_in_refusal("claude-code", {name: off}) == "", (name, off)
    for on in ("1", "true", "yes"):
        assert CN.sign_in_refusal("claude-code", {name: on}).startswith("Claude Code would run on another cloud")


@pytest.mark.parametrize(("want", "name", "value", "words"), ENV_CASES, ids=[c[1] for c in ENV_CASES])
async def test_each_such_name_greys_the_tool_out_and_refuses_the_queue(tmp_path, monkeypatch, want, name, value,
                                                                       words):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    monkeypatch.setenv(name, value)
    status, out = await _queue(app, repo, TOOLS2)
    assert status == 409, out
    assert out["detail"].startswith(words) and out["detail"].endswith("so the task was not queued."), out
    assert PLACEHOLDER not in out["detail"], out
    status, listed = await asgi(app, "GET", "/build/night/council-tools")
    assert status == 200, listed
    rows = {t["id"]: t for t in listed["tools"]}
    assert rows[want]["night"] is False and rows[want]["why"].startswith(words), rows[want]
    other = "codex" if want == "claude-code" else "claude-code"
    assert rows[other]["night"] is True, rows[other]
    assert N.list_tasks(app.state.platform.engine) == [] and svc.created == []


#: At the night's start: every name but Claude Code's two keys (pinned with a
#: stand-in name above: with the real one set, a test night reached for the
#: vendor's address).
START_CASES = [c for c in ENV_CASES if c[1] not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")]


@pytest.mark.parametrize(("want", "name", "value", "words"), START_CASES, ids=[c[1] for c in START_CASES])
async def test_at_night_each_such_name_set_since_the_queue_keeps_that_tool_from_starting(tmp_path, monkeypatch,
                                                                                       want, name, value, words):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    monkeypatch.setenv(name, value)  # set by night
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    other = "codex" if want == "claude-code" else "claude-code"
    assert [b["harness"] for b in svc.created] == [other], svc.created
    assert items[want]["words"].startswith(f"Did not start: {words}"), items[want]
    assert PLACEHOLDER not in items[want]["words"], items[want]
    assert items[other]["state"] == "done", items[other]


def test_what_a_running_tool_says_about_being_billed_per_use_is_read_from_each_signal():
    from types import SimpleNamespace

    assert CN.per_use_said("Claude Code", SimpleNamespace(driver=SimpleNamespace(_per_use_key="/login managed key")),
                           []) == PER_USE_KEY_WORDS["/login managed key"]
    assert CN.per_use_said("Claude Code", None, [{"type": "notice", "text": PER_USE_KEY_WORDS["apiKeyHelper"]}]) \
        == PER_USE_KEY_WORDS["apiKeyHelper"]
    assert CN.per_use_said("Claude Code", None, [{"type": "usage", "per_use": True}]) == \
        "Claude Code reported a cost billed per use."
    # A subscription (``apiKeySource`` "none"), another notice, a list-price cost: nothing.
    assert CN.per_use_said("Claude Code", SimpleNamespace(driver=SimpleNamespace(_per_use_key="")),
                           [{"type": "notice", "text": "Starting Claude Code…"},
                            {"type": "usage", "cost_usd": 0.2, "list_price": True}]) == ""


@pytest.mark.parametrize("how", ["driver", "notice"])
async def test_at_night_a_tool_that_says_it_runs_on_an_api_key_is_stopped_at_once_and_never_suggested(
    tmp_path, monkeypatch, how,
):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app, {"claude-code": {"calc.py": FIXED}, "codex": SCRIPTS["codex"]}, per_use={"claude-code": how})
    say_yes_to_the_check(app, repo)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    items = {i["tool"]: i for i in card["items"]}
    claude = items["claude-code"]
    said = PER_USE_KEY_WORDS["apiKeyHelper" if how == "driver" else "ANTHROPIC_API_KEY"]
    assert claude["words"] == f"Stopped: {said} At night the council works only on your plans, so it was stopped " \
        "at once.", claude
    assert claude["session"] in svc.interrupted, (claude, svc.interrupted)
    # It changed nothing in its copy (it was stopped before it worked).
    assert card["suggestion"]["pick"] == items["codex"]["id"], card["suggestion"]
    assert claude["id"] not in [r.get("id") if isinstance(r, dict) else r for r in card["suggestion"]["ranked"]]


async def test_at_night_a_tool_whose_reply_ended_billed_per_use_is_never_suggested(tmp_path, monkeypatch):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    # Claude Code's change PASSES the check and is the smaller one: only the
    # per-use reading keeps it from being suggested.
    svc = _tools(app, {"claude-code": {"calc.py": FIXED}, "codex": SCRIPTS["codex"]},
                 per_use={"claude-code": "usage"})
    say_yes_to_the_check(app, repo)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    items = {i["tool"]: i for i in card["items"]}
    assert items["claude-code"]["words"] == ("Stopped: Claude Code reported a cost billed per use. At night the "
                                             "council works only on your plans, so its work is not suggested."), items
    assert card["suggestion"]["pick"] == items["codex"]["id"], card["suggestion"]
    assert len(svc.created) == 2


async def test_in_the_day_a_tool_that_says_it_runs_on_an_api_key_is_not_stopped(tmp_path, monkeypatch):
    """The per-use stop is the NIGHT's (D-23.3): in the day the start card
    showed each seat's cost and the user pressed Start, so a Claude Code
    that says it runs on its key helper works to the end."""
    from tests.test_build_accounts_v1368 import enable, make_fake
    from tests.test_build_attempts_v1397 import new_session
    from tests.test_council_tools_v1 import plan_card, run_council

    fake = make_fake(tmp_path)
    try:
        app = create_app(str(tmp_path / "home"))
        await enable(app)
        wire_models(app, monkeypatch, World({}))
        svc = _tools(app, {"claude-code": {"calc.py": FIXED}, "codex": SCRIPTS["codex"]},
                     per_use={"claude-code": "driver"})
        repo = make_calc_repo(tmp_path / "proj")
        view = await new_session(app, repo)
        status, card = await plan_card(app, view["id"], seats=TOOLS2)
        assert status == 200, card
        frames = await run_council(app, view["id"], card["plan_id"], "cn-day")
        items = {i["tool"]: i for i in dict(frames)["done"][A.LINE_KEY]["items"]}
        claude = items["claude-code"]
        assert claude["state"] == "done" and claude["why"] == "finished", claude
        assert claude["session"] not in svc.interrupted, svc.interrupted
        assert "Stopped" not in str(claude.get("words") or ""), claude
        # H-22: by day the tools stay open (you may carry a session on).
        assert svc.closed == [], svc.closed
    finally:
        fake.stop()


# --------------------------------------------------------------------------- #
# fifth review: THE KIND "the night decides plan or per use from something
# that may be stale, or that it does not read". At the START Codex's own
# ``codex login status`` is read NOW, with the environment and home its
# session will run with; every tool but Claude Code and Codex never starts.
# --------------------------------------------------------------------------- #

API_KEY_SAYS = "Logged in using an API key - (masked)"
#: Older than the cache's own trust (``cli_auth.VERDICT_TTL_S``), and well inside it.
AGES = {"older_than_the_ttl": cli_auth.VERDICT_TTL_S + 60.0, "a_minute_old": 60.0}


@pytest.mark.parametrize("age", list(AGES), ids=list(AGES))
async def test_at_night_codex_is_asked_how_it_signs_in_when_the_night_starts_it(tmp_path, monkeypatch, age):
    """Queued on ChatGPT. Since then Codex was switched to an API key (``codex
    login --with-api-key``); the reading Iron Jarvis keeps still says
    ChatGPT, read 16 minutes ago or one. The night's start asks Codex again:
    it does not start, its row says why, and Claude Code runs."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    _codex_sign_in(monkeypatch, "Logged in using ChatGPT", age_s=AGES[age])
    CODEX_SAYS["*"] = API_KEY_SAYS
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["claude-code"], svc.created
    assert items["codex"]["words"].startswith(
        "Did not start: Codex is signed in with an API key, which is billed per use, and at night"), items["codex"]
    assert items["claude-code"]["state"] == "done", items["claude-code"]
    # Asked once, on this PC's own login (no home of an account), and the
    # reading kept is the new one (Tonight's list goes by it now).
    assert START_READS == [(STAND_IN_PROGRAM, None)], START_READS
    kept = cli_auth.DEFAULT_PROBE.status("codex")
    assert kept is not None and kept.detail == API_KEY_SAYS, kept


async def test_at_night_codex_that_cannot_be_asked_how_it_signs_in_does_not_start(tmp_path, monkeypatch):
    import subprocess

    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    _codex_sign_in(monkeypatch, "Logged in using ChatGPT", age_s=AGES["older_than_the_ttl"])
    CODEX_SAYS["*"] = subprocess.TimeoutExpired(STAND_IN_PROGRAM, cli_auth.PROBE_TIMEOUT_S)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["claude-code"], svc.created
    assert items["codex"]["words"].startswith(
        "Did not start: Iron Jarvis could not read how Codex is signed in when the night started it"), items
    assert START_READS == [(STAND_IN_PROGRAM, None)], START_READS


@pytest.mark.parametrize("kept", ["older_than_the_ttl", "none_since_a_restart"])
async def test_at_night_codex_still_on_chatgpt_when_asked_runs(tmp_path, monkeypatch, kept):
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    # The kept reading is old, or there is none (Iron Jarvis restarted since
    # the queue): the start asks Codex itself, so it is never "try again".
    if kept == "none_since_a_restart":
        _codex_sign_in(monkeypatch, None)
    else:
        _codex_sign_in(monkeypatch, "Logged in using ChatGPT", age_s=AGES["older_than_the_ttl"])
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert sorted(b["harness"] for b in svc.created) == ["claude-code", "codex"], svc.created
    assert items["codex"]["state"] == "done", items["codex"]
    assert START_READS == [(STAND_IN_PROGRAM, None)], START_READS
    # Nothing pinned while there is no account manager: the session's own choice.
    assert next(b for b in svc.created if b["harness"] == "codex")["account"] == "", svc.created


class _AccountManager:
    """A stand-in for the account manager's cached list (no real one runs):
    ``(profiles, states)``, turned on."""

    enabled = True

    def __init__(self, profiles: list[dict[str, Any]], states: "dict[str, Any] | None" = None) -> None:
        self.profiles, self.states = profiles, states or {}

    def cached_accounts(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.profiles, self.states

    def running(self) -> bool:
        return True

    def has_feature(self, _name: str) -> bool:
        return True


def _codex_account(tmp_path: Path, pid: str = "x-plus", title: str = "Codex Plus", order: int = 0) -> dict[str, Any]:
    home = tmp_path / "homes" / pid
    home.mkdir(parents=True, exist_ok=True)
    return {"id": pid, "provider": "openai", "title": title, "order": order, "cli": {"home": str(home)}}


def _night_codex_seat(app) -> C.Seat:
    svc = app.state.platform.hosted
    return CN.night_tool_seat(app.state.platform, svc, "codex", rows=svc.harnesses(), local_only=False,
                              caller_pin=None)


def test_at_night_codex_on_one_of_your_accounts_is_asked_in_that_accounts_home_and_starts_there(
    tmp_path, monkeypatch,
):
    """Several accounts on: a new Codex session starts on the first free
    Codex account, in that account's own home. The night asks Codex THERE
    (this PC's own login may say ChatGPT while the account is on a key), and
    the seat is kept on the account it asked about."""
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    plus = _codex_account(tmp_path)
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager([plus]))
    home = plus["cli"]["home"]
    CODEX_SAYS[None] = "Logged in using ChatGPT"
    CODEX_SAYS[home] = API_KEY_SAYS
    with pytest.raises(C.CouncilRefused) as got:
        _night_codex_seat(app)
    assert str(got.value).startswith("Codex is signed in with an API key, which is billed per use"), got.value
    assert START_READS == [(STAND_IN_PROGRAM, home)], START_READS
    # The account's reading is not this PC's own: the kept one is unchanged.
    assert cli_auth.DEFAULT_PROBE.status("codex").detail == "Logged in using ChatGPT"
    # On ChatGPT there: it starts, kept on that account (the session is made
    # with it, so it cannot start on another one meanwhile).
    CODEX_SAYS[home] = "Logged in using ChatGPT"
    seat = _night_codex_seat(app)
    assert (seat.account, seat.account_name) == ("x-plus", "Codex Plus"), seat
    assert START_READS[-1] == (STAND_IN_PROGRAM, home), START_READS


async def test_at_night_codex_asked_on_one_of_your_accounts_is_started_on_that_account(tmp_path, monkeypatch):
    """Through the real night start: the session Codex works in is made on
    the account whose home it was asked in (never chosen again)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    plus = _codex_account(tmp_path)
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager([plus]))
    CODEX_SAYS[None] = API_KEY_SAYS  # this PC's own login: never the one asked
    CODEX_SAYS[plus["cli"]["home"]] = "Logged in using ChatGPT"
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    made = {b["harness"]: b for b in svc.created}
    assert sorted(made) == ["claude-code", "codex"], svc.created
    assert made["codex"]["account"] == "x-plus", made["codex"]
    assert items["codex"]["state"] == "done", items["codex"]
    assert START_READS == [(STAND_IN_PROGRAM, plus["cli"]["home"])], START_READS


def test_at_night_codex_on_a_named_account_is_asked_in_its_home_and_one_not_listed_does_not_start(
    tmp_path, monkeypatch,
):
    app = _app(tmp_path, monkeypatch)
    plus, team = _codex_account(tmp_path), _codex_account(tmp_path, "x-team", "Codex Team", 1)
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager([plus, team]))
    CODEX_SAYS[team["cli"]["home"]] = API_KEY_SAYS
    seat = C.Seat(label="Codex", kind=C.KIND_TOOL, tool="codex", provider="codex-cli", cost="plan",
                  account="x-team", account_name="Codex Team", mode="edits")
    with pytest.raises(C.CouncilRefused) as got:
        CN.start_sign_in(app.state.platform, seat)
    assert str(got.value).startswith("Codex is signed in with an API key"), got.value
    assert START_READS == [(STAND_IN_PROGRAM, team["cli"]["home"])], START_READS
    CODEX_SAYS[team["cli"]["home"]] = "Logged in using ChatGPT"
    assert CN.start_sign_in(app.state.platform, seat) == seat
    # An account the account manager does not list with a home: Iron Jarvis
    # cannot tell where it would sign in, so it does not start (nothing run).
    START_READS.clear()
    gone = C.Seat(label="Codex", kind=C.KIND_TOOL, tool="codex", provider="codex-cli", cost="plan",
                  account="x-gone", mode="edits")
    with pytest.raises(C.CouncilRefused) as got:
        CN.start_sign_in(app.state.platform, gone)
    assert str(got.value).startswith("Iron Jarvis could not read how Codex is signed in"), got.value
    assert START_READS == [], START_READS


def test_at_night_codex_whose_account_must_sign_in_again_is_asked_on_this_pcs_login_and_kept_there(
    tmp_path, monkeypatch,
):
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    plus = _codex_account(tmp_path)
    monkeypatch.setattr(app.state.platform, "iron_proxy",
                        _AccountManager([plus], {"x-plus": {"status": "unauthenticated"}}))
    CODEX_SAYS[None] = "Logged in using ChatGPT"
    CODEX_SAYS[plus["cli"]["home"]] = API_KEY_SAYS
    seat = _night_codex_seat(app)
    # Asked on this PC's own login (where a new session starts when no
    # account can take it) and kept there: "default" is that login, never an
    # account that can take work a moment later.
    assert START_READS == [(STAND_IN_PROGRAM, None)], START_READS
    assert seat.account == "default", seat


def test_the_status_read_runs_with_the_environment_it_is_given_and_keeps_only_this_pcs_own(monkeypatch):
    """``CliAuthProbe.read_in`` through the REAL runner (``cli_auth._run_probe``):
    ``core.procs.run`` is the stand-in, so nothing is started. The program
    gets the environment it was handed (an account's home, never the
    daemon's), a parent coding tool's markers removed, the probe's time
    limit; a reading is kept only when asked."""
    from iron_jarvis.core import procs

    seen: dict[str, Any] = {}

    def run(argv, **kw):  # noqa: ANN001
        seen.update(kw, argv=argv)
        return procs.Result(0, b"Logged in using ChatGPT\n", b"", args=argv)

    monkeypatch.setattr(procs, "run", run)
    monkeypatch.setenv("CODEX_HOME", "daemon-home")
    probe = cli_auth.CliAuthProbe(which=lambda binary: STAND_IN_PROGRAM)
    got = probe.read_in("codex", {"CODEX_HOME": "account-home", "CLAUDECODE": "1", "PATH": "p"})
    assert got.signed_in is True and got.detail == "Logged in using ChatGPT", got
    assert seen["argv"] == [STAND_IN_PROGRAM, "login", "status"], seen
    assert seen["env"]["CODEX_HOME"] == "account-home" and "CLAUDECODE" not in seen["env"], seen["env"]
    assert seen["timeout"] == cli_auth.PROBE_TIMEOUT_S, seen
    assert probe.status("codex") is None
    probe.read_in("codex", {"PATH": "p"}, keep=True)
    assert probe.status("codex") is not None and probe.status("codex").signed_in is True


def test_every_coding_tool_but_claude_code_and_codex_never_starts_at_night(tmp_path, monkeypatch):
    """The tools the night may start are Claude Code and Codex (each read
    above). Every other one is refused by the night's rules — so by the list,
    the queue and the start — even on a plan and with its mode: a tool that
    one day passes them fails here until what bills it is read."""
    from iron_jarvis.hosted import words as W

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch, **{p: "plan" for p in W.PROVIDERS.values()})
    others = [w for w in W.LABELS if w not in ("claude-code", "codex")]
    assert set(others) >= {"pi", "grok", "opencode", "antigravity"}, others
    rows = [{"id": w, "label": W.LABELS[w], "installed": True, "signed_in": True} for w in W.LABELS]
    for want in others:
        with pytest.raises(C.CouncilRefused):
            CN._night_rules(app.state.platform, want, rows, local_only=False)  # noqa: SLF001
    for want in ("claude-code", "codex"):
        assert CN._night_rules(app.state.platform, want, rows, local_only=False) == "edits"  # noqa: SLF001


# --------------------------------------------------------------------------- #
# second review (note): "ask the council tonight" in chat reaches the night's
# queue, not only the council that starts now
# --------------------------------------------------------------------------- #


def test_a_council_asked_for_in_chat_brings_tonights_queue_and_each_says_which_is_which(tmp_path):
    from iron_jarvis.capability_search import index as CI
    from iron_jarvis.capability_search import join as J
    from iron_jarvis.settings import records_build as RB

    # The lookup ranks the council's own words first for a night council ...
    platform = create_app(str(tmp_path / "home")).state.platform
    idx = CI.build(platform)
    for asked in ("ask the council tonight to fix the login bug in my shop folder",
                  "tonight, have Claude Code and Codex both try to fix the failing test"):
        assert "council_start" in [e.id for _s, e in idx.search(asked, 3)], asked
    # ... so the council brings tonight's queue along, right after it.
    assert J._wanted([{"kind": "tool", "tool": "council_start", "id": "council_start"}]) == [  # noqa: SLF001
        "council_start", "night_task_add"]
    # And each one's words say which is which (read by the model, and in the
    # 700 characters the lookup reads).
    start = platform.registry.get("council_start").description
    night = platform.registry.get("night_task_add").description
    assert "It starts now; for the night shift use night_task_add with `try_on` instead." in start[:700], start
    assert '"ask the council tonight"' in night[:700] and "`try_on`" in night[:700], night
    assert RB.NightTaskAddTool.description == night


# --------------------------------------------------------------------------- #
# H-22 (a fix of 23-e): THE KIND "a night rule is judged on one account and
# the tool then runs on another". Every night rule that depends on the
# account is judged on THE ACCOUNT THE TOOL WILL RUN ON, after every step that
# can change it, and the account chosen for a night seat is never one the
# rules refuse: the first one that passes, or a refusal in words naming the
# tool. The account manager is a stand-in of its cached list (no real one
# runs); Codex's ``codex login status`` is the stand-in above.
# --------------------------------------------------------------------------- #

#: The account manager's provider for each coding tool the night may start,
#: and how the account list names that tool's accounts ("Codex (B)").
PROXY_OF = {"claude-code": "anthropic", "codex": "openai"}
VENDOR_WORDS = {"claude-code": "Claude Code", "codex": "Codex"}
#: What each account rule says about the account it refused.
RULE_WORDS = {"limit": "which is at its usage limit", "floor": "which is at 97% of its 5-hour window",
              "sign_in": "which must sign in again"}


def _later(hours: float = 3.0) -> str:
    from datetime import timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _state(kind: str, used: float = 20.0) -> dict[str, Any]:
    """An account's cached state: ``room`` (``used``% of its 5-hour window),
    at its usage ``limit``, past the ``floor`` (97%), one that must
    ``sign_in`` again, or one the account manager has turned ``off`` (its
    state; the profile itself still says it is on)."""
    if kind == "off":
        return {"status": "disabled"}
    if kind == "limit":
        return {"status": "parked", "parkedUntil": _later(), "parkedReason": {"kind": "quota-exhausted"}}
    if kind == "sign_in":
        return {"status": "unauthenticated"}
    pct = 97.0 if kind == "floor" else used
    return {"windows": [{"kind": "5h", "usedPercent": pct, "windowMins": 300, "resetsAt": _later()}]}


def _tool_accounts(monkeypatch, app, tmp_path: Path, want: str, kinds: list[str], *,
                   used: float = 20.0) -> list[dict[str, Any]]:
    """``want``'s accounts in the account manager's order ("A" first: the
    Default), each in the state named; the account manager is ON."""
    profiles: list[dict[str, Any]] = []
    states: dict[str, Any] = {}
    for n, kind in enumerate(kinds):
        title = "ABCD"[n]
        pid = f"{want}-{title}"
        home = tmp_path / "homes" / pid
        home.mkdir(parents=True, exist_ok=True)
        profiles.append({"id": pid, "provider": PROXY_OF[want], "title": title, "order": n,
                         "cli": {"home": str(home)}})
        states[pid] = _state(kind, used)
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager(profiles, states))
    return profiles


def _said(want: str, title: str, rule: str) -> str:
    return f"{VENDOR_WORDS[want]} would run on {VENDOR_WORDS[want]} ({title}), {RULE_WORDS[rule]}"


def _seat(app, want: str, parent: Any = None) -> C.Seat:
    svc = app.state.platform.hosted
    return CN.night_tool_seat(app.state.platform, svc, want, rows=svc.harnesses(), local_only=False,
                              caller_pin=None, parent=parent)


H22_RULES = ("limit", "floor", "sign_in")
H22_COLUMNS = ("default", "second", "switched")


@pytest.mark.parametrize("want", ["claude-code", "codex"])
@pytest.mark.parametrize("rule", H22_RULES)
@pytest.mark.parametrize("column", H22_COLUMNS)
def test_each_account_rule_is_judged_on_the_account_the_tool_will_run_on(tmp_path, monkeypatch, want, rule,
                                                                         column):
    """THE TABLE's account rules (its usage limit, the 95% floor, signed in)
    for each tool the night may start, on the account a new session would
    start on (the Default, "A"), on a second account the seat is named on (the
    session's own: "B"), and on an account the night switched to because the
    Default was refused by ANOTHER rule ("B" after "A"). Broken there: the
    tool never starts on it (refused in words naming the tool and that
    account, or, for an account that must sign in again, this PC's own login
    as a new session would). Then the next account that passes is the one the
    seat is kept on, and Codex is asked how it signs in THERE only."""
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    other = "floor" if rule == "sign_in" else "sign_in"  # what moves the seat off the Default
    kinds = {"default": [rule], "second": ["room", rule], "switched": [other, rule]}[column]
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, kinds)
    parent = (SimpleNamespace(harness=want, account=profiles[1]["id"], account_name="B")
              if column == "second" else None)
    if (rule, column) == ("sign_in", "default"):
        seat = _seat(app, want, parent)
        assert (seat.account, seat.account_name) == ("default", "this PC's login"), seat
        assert START_READS == ([(STAND_IN_PROGRAM, None)] if want == "codex" else []), START_READS
    else:
        with pytest.raises(C.CouncilRefused) as refused:
            _seat(app, want, parent)
        said = str(refused.value)
        if (rule, column) == ("sign_in", "switched"):
            # No account can take it; the one the night would have run it on
            # is the Default, past the floor (the account that must sign in
            # again is never used).
            assert said.startswith(_said(want, "A", "floor")), said
        else:
            assert said.startswith(_said(want, "A" if column == "default" else "B", rule)), said
        assert said.endswith("Nothing started."), said
        assert START_READS == [], "a tool was asked how it signs in on an account the night refused"
    if column == "second":
        return  # the seat's own account is never swapped for another
    START_READS.clear()
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, [*kinds, "room"])
    seat = _seat(app, want, parent)
    last = profiles[-1]
    assert (seat.account, seat.account_name) == (last["id"], last["title"]), seat
    assert (seat.window or {}).get("percent") == 20, seat
    assert START_READS == ([(STAND_IN_PROGRAM, last["cli"]["home"])] if want == "codex" else []), START_READS


async def test_the_validators_probe_codex_never_starts_on_the_97_percent_account_the_night_moves_it_to(
    tmp_path, monkeypatch,
):
    """The validator's probe, through the real night start: the Default Codex
    account must sign in again, the second is at 97% of its 5-hour window. A
    new session would start on the second; the night does not start Codex
    there (it was never asked how it signs in), its row says why, and Claude
    Code runs. Queued meanwhile: the queue does not read the floor (a window
    may reset by night)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    _tool_accounts(monkeypatch, app, tmp_path, "codex", ["sign_in", "floor"])
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["claude-code"], svc.created
    assert items["codex"]["words"].startswith("Did not start: " + _said("codex", "B", "floor")), items["codex"]
    assert items["claude-code"]["state"] == "done", items["claude-code"]
    assert START_READS == [], START_READS


async def test_claude_code_has_the_same_shape_and_never_starts_on_the_97_percent_account(tmp_path, monkeypatch):
    """Checked, not assumed: Claude Code's session also starts on the first
    account that can take work, so the floor read on its Default missed the
    second account at 97%. Through the real night start it does not start
    there; Codex runs."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["sign_in", "floor"])
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["codex"], svc.created
    assert items["claude-code"]["words"].startswith("Did not start: " + _said("claude-code", "B", "floor")), \
        items["claude-code"]
    assert items["codex"]["state"] == "done", items["codex"]


async def test_at_night_a_tool_whose_default_is_past_the_floor_starts_on_the_next_account_and_is_kept_there(
    tmp_path, monkeypatch,
):
    """Through the real night start: Claude Code's Default is at 97%, its
    second account has room. It starts on the second, and its session is
    MADE on that account (never chosen again when the session is made)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["floor", "room"])
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    made = {b["harness"]: b for b in svc.created}
    assert sorted(made) == ["claude-code", "codex"], svc.created
    assert made["claude-code"]["account"] == "claude-code-B", made["claude-code"]
    assert items["claude-code"]["state"] == "done", items["claude-code"]


@pytest.mark.parametrize("want", ["claude-code", "codex"])
def test_an_account_the_seat_is_named_on_that_is_off_or_not_listed_is_refused_in_words(tmp_path, monkeypatch,
                                                                                         want):
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, ["room", "room"])
    profiles[1]["enabled"] = False
    for pid, words in ((profiles[1]["id"], f"{VENDOR_WORDS[want]} would run on {VENDOR_WORDS[want]} (B), which is "
                                           "turned off in your accounts (Settings › Connections)."),
                       (f"{want}-gone", f"{VENDOR_WORDS[want]} would run on an account that is not one of your "
                                        f"{VENDOR_WORDS[want]} accounts (Settings › Connections).")):
        with pytest.raises(C.CouncilRefused) as refused:
            _seat(app, want, SimpleNamespace(harness=want, account=pid, account_name=""))
        assert str(refused.value).startswith(words) and str(refused.value).endswith("Nothing started."), refused.value
    assert START_READS == []


@pytest.mark.parametrize("want", ["claude-code", "codex"])
@pytest.mark.parametrize("column", ["default", "switched"])
def test_the_walk_never_takes_an_account_the_account_manager_turned_off(tmp_path, monkeypatch, want, column):
    """THE TABLE's "Turned off" cells for the walk: an account the account
    manager has turned off (its state says so; the profile is still listed
    as on, so the walk reaches it), first in the order or reached after the
    night moved the seat off a Default past the floor, is skipped as a new
    session skips it: the seat is kept on the next account that passes, and
    Codex is asked how it signs in only in THAT account's home."""
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    kinds = {"default": ["off", "room"], "switched": ["floor", "off", "room"]}[column]
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, kinds)
    seat = _seat(app, want)
    last = profiles[-1]
    assert (seat.account, seat.account_name) == (last["id"], last["title"]), seat
    assert START_READS == ([(STAND_IN_PROGRAM, last["cli"]["home"])] if want == "codex" else []), START_READS


@pytest.mark.parametrize("want", ["claude-code", "codex"])
async def test_at_night_a_tool_whose_account_cannot_be_read_does_not_start(tmp_path, monkeypatch, want):
    """"Cannot tell" never starts: which account the tool would run on cannot
    be read when the night starts it (here a stand-in: the login of its one
    account cannot be made). Through the real night start it does not start,
    in words naming it, no session of it is made, Codex is never asked how it
    signs in, and the other tool runs."""
    from iron_jarvis.iron_proxy import accounts as acc
    from iron_jarvis.terminals import pane_accounts as PA

    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    _tool_accounts(monkeypatch, app, tmp_path, want, ["room"])
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    real, spec = acc.make_lease, PA.SPECS[PROXY_OF[want]]

    def unreadable(s: Any, *args: Any, **kw: Any) -> Any:
        if s is spec:
            raise RuntimeError("stand-in: this account's login cannot be made")
        return real(s, *args, **kw)

    monkeypatch.setattr(acc, "make_lease", unreadable)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    other = "codex" if want == "claude-code" else "claude-code"
    assert [b["harness"] for b in svc.created] == [other], svc.created
    assert items[want]["words"].startswith(
        f"Did not start: Iron Jarvis could not read which account {VENDOR_WORDS[want]} would run on when the "
        "night started it."), items[want]
    assert items[other]["state"] == "done", items[other]
    assert START_READS == ([] if want == "codex" else [(STAND_IN_PROGRAM, None)]), START_READS


@pytest.mark.parametrize("want", ["claude-code", "codex"])
@pytest.mark.parametrize("column", H22_COLUMNS)
def test_the_rules_read_per_tool_or_from_this_pcs_environment_refuse_on_every_account(tmp_path, monkeypatch, want,
                                                                                     column):
    """Plan or pay per use is read per tool (``cost_type(provider, "")``: the
    same for every account of it), and this PC's environment is where every
    login's environment starts (an account only REMOVES names, never adds
    one): each refuses the tool whatever account it would run on."""
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _tools(app)
    kinds = {"default": ["room"], "second": ["room", "room"], "switched": ["sign_in", "room"]}[column]
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, kinds)
    parent = (SimpleNamespace(harness=want, account=profiles[1]["id"], account_name="B")
              if column == "second" else None)
    _costs(monkeypatch, **{W_PROVIDER[want]: "pay"})
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, want, parent)
    assert str(refused.value).startswith(f"{VENDOR_WORDS[want]} is pay per use"), refused.value
    _costs(monkeypatch)
    name, value = ("ANTHROPIC_BASE_URL", LOCAL_ADDRESS) if want == "claude-code" else ("CODEX_API_KEY", PLACEHOLDER)
    monkeypatch.setenv(name, value)
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, want, parent)
    assert f"({name})" in str(refused.value) and PLACEHOLDER not in str(refused.value), refused.value
    assert START_READS == []


#: Each tool's provider (the cost table's key).
W_PROVIDER = {"claude-code": "claude-cli", "codex": "codex-cli"}


@pytest.mark.parametrize("column", H22_COLUMNS)
def test_at_night_codex_is_asked_how_it_signs_in_on_the_account_it_will_run_on_and_nowhere_else(
    tmp_path, monkeypatch, column,
):
    """The sign-in method (Codex's own ``codex login status``) is read in the
    home of the account the account rules chose, after the seat is kept on
    it: an API key there refuses it; the other accounts' homes and this PC's
    own login are never what decides."""
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    kinds = {"default": ["room", "room"], "second": ["room", "room"], "switched": ["floor", "room"]}[column]
    profiles = _tool_accounts(monkeypatch, app, tmp_path, "codex", kinds)
    runs_on = profiles[0] if column == "default" else profiles[1]
    parent = (SimpleNamespace(harness="codex", account=profiles[1]["id"], account_name="B")
              if column == "second" else None)
    for p in profiles:
        CODEX_SAYS[p["cli"]["home"]] = "Logged in using ChatGPT"
    CODEX_SAYS[None] = "Logged in using ChatGPT"
    CODEX_SAYS[runs_on["cli"]["home"]] = API_KEY_SAYS
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, "codex", parent)
    assert str(refused.value).startswith("Codex is signed in with an API key"), refused.value
    assert START_READS == [(STAND_IN_PROGRAM, runs_on["cli"]["home"])], START_READS


@pytest.mark.parametrize("want", ["claude-code", "codex"])
def test_the_account_group_is_judged_on_the_account_it_picks_and_never_one_outside_it(tmp_path, monkeypatch, want):
    """A session on an account in a group: a tool seat runs only on an
    account of that group (``handoff.helper_account``), the first that can
    take work; the night's rules judge THAT account. One outside the group is
    never used, even with room; a group whose accounts are all past the floor
    is refused."""
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, ["room", "floor", "room"])
    other = "codex" if want == "claude-code" else "claude-code"
    parent = SimpleNamespace(harness=other, account="own-session-account", account_name="Own")
    # The group: the session's own account and this tool's B and C (never A).
    app.state.platform.config.account_groups = {"Work": ["own-session-account", profiles[1]["id"], profiles[2]["id"]]}
    seat = _seat(app, want, parent)
    assert seat.account == profiles[2]["id"], seat  # B is past the floor, A is outside the group
    app.state.platform.config.account_groups = {"Work": ["own-session-account", profiles[1]["id"]]}
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, want, parent)
    assert "“Work” account group" in str(refused.value) and str(refused.value).endswith("Nothing started."), \
        refused.value


async def test_the_list_and_the_queue_judge_the_sign_in_where_the_tool_would_sign_in(tmp_path, monkeypatch):
    """Tonight's list and the queue judge "signed in" on the login a new
    session would sign in on: signed out on this PC but one of your accounts
    can run it is offered and queued (as Build › Code offers it), and the
    night's start keeps it on that account; with no account that can, this
    PC's own sign-in decides. Codex's kept reading of this PC's login judges
    only a Codex that would run on this PC's login (on one of your accounts
    the start asks it there)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)

    async def listed() -> dict:
        status, out = await asgi(app, "GET", "/build/night/council-tools")
        assert status == 200, out
        return {t["id"]: t for t in out["tools"]}

    for want in ("claude-code", "codex"):
        svc.signed_out = (want,)
        profiles = _tool_accounts(monkeypatch, app, tmp_path, want, ["sign_in", "room"])
        assert (await listed())[want]["night"] is True, want
        seat = _seat(app, want)
        assert seat.account == profiles[1]["id"], seat
        status, out = await _queue(app, repo, TOOLS2, words=f"task for {want}")
        assert status == 201, out
        # Every account must sign in again and this PC is signed out: nowhere to sign in.
        _tool_accounts(monkeypatch, app, tmp_path, want, ["sign_in"])
        assert want not in await listed(), want
        status, out = await _queue(app, repo, TOOLS2, words=f"another task for {want}")
        assert status == 409 and out["detail"].startswith(f"{VENDOR_WORDS[want]} is not signed in"), out
        with pytest.raises(C.CouncilRefused) as refused:
            _seat(app, want)
        assert str(refused.value).startswith(f"{VENDOR_WORDS[want]} is not signed in"), refused.value
    svc.signed_out = ()
    # This PC's own Codex says it is on an API key; Codex would run on your account.
    _codex_sign_in(monkeypatch, API_KEY_SAYS)
    _tool_accounts(monkeypatch, app, tmp_path, "codex", ["room"])
    assert (await listed())["codex"]["night"] is True
    status, out = await _queue(app, repo, TOOLS2, words="a third task")
    assert status == 201, out
    # On this PC's own login (no Codex account), this PC's reading decides.
    monkeypatch.setattr(app.state.platform, "iron_proxy", _AccountManager([]))
    row = (await listed())["codex"]
    assert row["night"] is False and row["why"].startswith("Codex is signed in with an API key"), row


def test_codex_named_on_one_of_your_accounts_with_no_home_to_ask_in_does_not_start(tmp_path, monkeypatch):
    """The account is listed and passes every account rule, but the account
    manager's list gives no home to run Codex from: Codex cannot be asked how
    it signs in THERE, and this PC's own login is never asked in its place."""
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, "codex", ["room", "room"])
    del profiles[1]["cli"]
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, "codex", SimpleNamespace(harness="codex", account=profiles[1]["id"], account_name="B"))
    assert str(refused.value).startswith("Iron Jarvis could not read how Codex is signed in"), refused.value
    assert START_READS == []
    # A new session's own choice skips an account with no home (as
    # ``pane_accounts._first_free_from_cache`` does): the next one; none has
    # one: this PC's own login, asked there.
    del profiles[0]["cli"]
    assert _seat(app, "codex").account == "default"
    assert START_READS == [(STAND_IN_PROGRAM, None)], START_READS
    START_READS.clear()
    profiles.append(_codex_account(tmp_path, "codex-C", "C", 2))
    assert _seat(app, "codex").account == "codex-C"
    assert START_READS == [(STAND_IN_PROGRAM, profiles[2]["cli"]["home"])], START_READS


@pytest.mark.parametrize("want", ["claude-code", "codex"])
def test_a_step_that_moves_the_seat_after_the_choice_is_read_again(tmp_path, monkeypatch, want):
    """The account is read again on the seat AS IT WILL RUN, after the last
    step that can change it: a step that moved the seat to an account past
    the floor (here a stand-in for Codex's sign-in ask, and for the seat
    kept on its login) never starts there."""
    from dataclasses import replace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, want, ["room", "floor"])
    moved = profiles[1]["id"]
    if want == "codex":
        monkeypatch.setattr(CN, "start_sign_in", lambda platform, seat, login=None: replace(seat, account=moved))
    else:
        monkeypatch.setattr(CN, "_kept_on", lambda platform, seat, login: replace(seat, account=moved))
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, want)
    assert str(refused.value).startswith(_said(want, "B", "floor")), refused.value


async def test_queued_while_this_pc_is_signed_out_on_an_account_near_its_limit_the_night_still_refuses(
    tmp_path, monkeypatch,
):
    """The queue does not read the limits (a window may reset by night), so a
    tool signed out on this PC whose only account is at 97% is queued (it
    would sign in on that account); by night that account is still at 97%:
    the tool does not start, in words naming it and that account."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    svc.signed_out = ("claude-code",)
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["floor"])
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["codex"], svc.created
    assert items["claude-code"]["words"].startswith("Did not start: " + _said("claude-code", "A", "floor")), \
        items["claude-code"]


# --------------------------------------------------------------------------- #
# H-22: four promises no test reached (each break below was run and seen red)
# --------------------------------------------------------------------------- #


def test_the_floor_is_95_percent_of_a_window_94_9_starts_and_95_does_not(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    p = app.state.platform
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["room"], used=94.9)
    assert CN.window_refusal(p, "claude-code", "claude-code-A") == ""
    assert _seat(app, "claude-code").account == "claude-code-A"
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["room"], used=95.0)
    got = CN.window_refusal(p, "claude-code", "claude-code-A")
    assert got.startswith("Claude Code would run on Claude Code (A), which is at 95% of its 5-hour window"), got
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, "claude-code")
    assert str(refused.value) == got


async def test_at_night_codex_whose_sign_in_check_breaks_does_not_start(tmp_path, monkeypatch):
    """"Cannot tell" never starts: the night's own ask of Codex breaking (not
    a timeout the probe answers, an error in the ask itself) refuses it."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task

    def broken(*_a, **_kw):  # noqa: ANN002, ANN003
        raise RuntimeError("the status read broke")

    monkeypatch.setattr(cli_auth.DEFAULT_PROBE, "read_in", broken)
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["claude-code"], svc.created
    assert items["codex"]["words"].startswith(
        "Did not start: Iron Jarvis could not read how Codex is signed in when the night started it"), items["codex"]


async def test_a_local_only_night_councils_reviewer_is_never_a_cloud_model(tmp_path, monkeypatch):
    """A Local only task's council at night: the user's model team reviewer
    runs on Claude Code (the cloud), so the night seats NO reviewer (the
    attempts are never shown to it, and no review is on the card)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    from tests.test_build_attempts_v1397 import write

    world = wire_models(app, monkeypatch, World({"ollama": [write("w1", "calc.py", FIXED), "Fixed add().",
                                                            "1. met: add() adds."]}))
    p = app.state.platform
    p.agents_registry.register("rex", "You review.", [], provider="claude-cli", model="", roles=["review"])
    jobs: list[Any] = []

    async def reviewer(platform, job):  # noqa: ANN001
        jobs.append(job)
        raise AssertionError("a Local only task's attempts reached a reviewer")

    monkeypatch.setattr(C, "REVIEWER", reviewer)
    say_yes_to_the_check(app, repo)
    task = N.add_task(p.engine, folder=str(repo), words=TASK, local_only=True,
                      try_on=[{"provider": LOCAL[0], "model": LOCAL[1]}, {"tool": "claude-code"}])
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    card = _card(app, ended)
    items = {i["id"]: i for i in card["items"]}
    assert items["try1"]["proof"]["tests"] == "passed", items["try1"]
    assert items["try2"]["words"].startswith("Did not start:") and "Local only" in items["try2"]["words"], items
    assert "review" not in card, card.get("review")
    assert jobs == [] and not [c for c in world.calls if c["provider"] == "claude-cli"], world.calls


async def test_at_night_each_coding_tool_is_closed_when_its_attempt_ends(tmp_path, monkeypatch):
    """A night tool attempt that ended leaves nothing running: its coding
    tool and everything it started are closed (``close_tool``: the tree kill
    through ``core/procs``, pinned with real stand-in processes by
    ``test_build_app_programs_v14220.py``, Windows only), the one that
    finished and the one stopped at its time limit alike, each once its reply
    has ended. The tool is closed when its ATTEMPT ends, not when the window
    does (the next test)."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app, hang=("claude-code",))
    monkeypatch.setattr(C, "_time_limit", lambda plan: 0.0)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 60)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert items["codex"]["state"] == "done" and items["claude-code"]["state"] == "stopped", items
    assert sorted(svc.closed) == sorted(items[t]["session"] for t in ("claude-code", "codex")), svc.closed


async def test_a_night_tool_attempts_time_limit_is_the_tasks_minutes_even_past_the_windows_close(
    tmp_path, monkeypatch,
):
    """The window's end stops no running attempt (as for every night task):
    a night tool attempt's time limit is what is left of the TASK's minutes
    when the council is prepared (``night.posture_setup`` caps the reply,
    ``council._time_limit`` reads it), never the minutes to the window's
    close: started at 6:55 AM with 40 minutes, each tool may work until
    7:35 AM, and its tool is closed when its attempt ends."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    monkeypatch.setattr(N, "CLOCK", lambda: datetime(2026, 10, 27, 6, 55).astimezone())
    app.state.platform.config.night_task_minutes = 40
    _costs(monkeypatch)
    svc = _tools(app)
    real = C._time_limit  # noqa: SLF001
    limits: list[float] = []

    def limit(plan):  # noqa: ANN001
        limits.append(real(plan))
        return limits[-1]

    monkeypatch.setattr(C, "_time_limit", limit)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]], out
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert limits == [40 * 60.0, 40 * 60.0], limits
    assert sorted(svc.closed) == sorted(items[t]["session"] for t in ("claude-code", "codex")), svc.closed


async def test_at_night_a_coding_tool_that_runs_past_its_time_limit_is_stopped(tmp_path, monkeypatch):
    """Each tool attempt has a time limit (the task's minutes at night): one
    still working when it is reached is told to stop and ends "time limit".
    The limit is injected (none left), never waited out."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app, hang=("claude-code",))
    monkeypatch.setattr(C, "_time_limit", lambda plan: 0.0)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    assert await until(lambda: any(t.status == "interrupted" for t in svc.turns.values()), 30), \
        "a coding tool past its time limit was never stopped"
    ended = await _ended(app, task["id"], 60)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    claude = items["claude-code"]
    assert claude["session"] in svc.interrupted, (claude, svc.interrupted)
    assert claude["state"] == "stopped" and claude["words"].startswith("Stopped at the session's time limit"), claude


# --------------------------------------------------------------------------- #
# H-29 (a fix for H-22, v1.729.1; the validator's probe P1 of 2026-12-13): the
# 95% line was read ONCE, when the night chose the seat. The account then
# read 97% before the session was made, and the session was still made there.
# It is read again right before the session is made, on the account the seat
# ENDED on, and the row says why by the account's name.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kinds,ends_on", [(["room"], "A"), (["sign_in", "room"], "B")],
                         ids=["the default account", "the account the night moved the seat to"])
async def test_an_account_that_reaches_the_floor_after_its_seat_is_chosen_never_starts_the_tool(
    tmp_path, monkeypatch, kinds, ends_on,
):
    """The account has room (20%) when the seat is chosen; the reading says
    97% before the session is made (the validator's probe, the reading moved
    by hand where the night chose the seat). No session is made on it; its
    row says "Did not start" naming that account; the other tool runs."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, "claude-code", kinds)
    moved = profiles[-1]["id"]
    real = CN.night_tool_seat

    def seat_then_usage_moves(*args, **kw):
        seat = real(*args, **kw)
        if args[2] == "claude-code":
            assert seat.account == moved, seat
            app.state.platform.iron_proxy.states[moved] = _state("floor")
        return seat

    monkeypatch.setattr(CN, "night_tool_seat", seat_then_usage_moves)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    assert [b["harness"] for b in svc.created] == ["codex"], svc.created
    claude = items["claude-code"]
    assert claude["state"] == "failed", claude
    assert claude["words"].startswith("Did not start: " + _said("claude-code", ends_on, "floor")), claude
    assert items["codex"]["state"] == "done", items["codex"]


@pytest.mark.parametrize("order", ["nearest first", "nearest last"])
def test_the_floor_is_read_on_the_window_nearest_its_limit(tmp_path, monkeypatch, order):
    """An account with a 5-hour window at 97% and a weekly window at 20% is
    past the floor (the HIGHEST window is read, never the lowest), whichever
    window the account manager lists first."""
    from datetime import timedelta, timezone

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    profiles = _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["room"])
    week = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    windows = [{"kind": "5h", "usedPercent": 97.0, "windowMins": 300, "resetsAt": _later()},
               {"kind": "7d", "usedPercent": 20.0, "windowMins": 10080, "resetsAt": week}]
    if order == "nearest last":
        windows.reverse()
    app.state.platform.iron_proxy.states[profiles[0]["id"]] = {"windows": windows}
    with pytest.raises(C.CouncilRefused) as refused:
        _seat(app, "claude-code")
    assert str(refused.value).startswith(_said("claude-code", "A", "floor")), refused.value


@pytest.mark.parametrize("how", ["refused right before", "its session could not be made"])
async def test_a_tool_attempt_whose_session_was_never_made_runs_no_check_in_its_copy(tmp_path, monkeypatch, how):
    """H-29 review: an attempt refused by the second read (or one whose
    session could not be made) left its copy untouched, so the folder's
    check, one the user said yes to, is never run in that copy and its row
    carries no check record; the other tool's attempt is checked as before."""
    repo = make_calc_repo(tmp_path / "proj")
    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    svc = _tools(app)
    say_yes_to_the_check(app, repo)
    ran: list[str] = []
    real_checks = PROOF.run_checks

    def run_checks(folder, command, *a, **kw):  # noqa: ANN001
        ran.append(str(folder))
        return real_checks(folder, command, *a, **kw)

    monkeypatch.setattr(PROOF, "run_checks", run_checks)
    if how == "refused right before":
        profiles = _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["room"])
        real = CN.night_tool_seat

        def seat_then_usage_moves(*args, **kw):
            seat = real(*args, **kw)
            if args[2] == "claude-code":
                app.state.platform.iron_proxy.states[profiles[0]["id"]] = _state("floor")
            return seat

        monkeypatch.setattr(CN, "night_tool_seat", seat_then_usage_moves)
    else:
        made = svc.create

        async def create(body):  # noqa: ANN001
            if body["harness"] == "claude-code":
                raise RuntimeError("the stand-in made no session")
            return await made(body)

        monkeypatch.setattr(svc, "create", create)
    status, task = await _queue(app, repo, TOOLS2)
    assert status == 201, task
    await night_routes.night_pass(app.state.d)
    ended = await _ended(app, task["id"], 120)
    items = {i["tool"]: i for i in _card(app, ended)["items"]}
    claude, codex = items["claude-code"], items["codex"]
    assert claude["state"] == "failed" and not claude.get("session"), claude
    if how == "refused right before":
        assert claude["words"].startswith("Did not start: "), claude
    assert "proof" not in claude, claude
    assert codex["proof"]["tests"] == "passed", codex
    assert len(ran) == 1, ran


# --------------------------------------------------------------------------- #
# H-29 (the H-22 reviewer's note): the DAY council's start card named an
# account its tool seat does not run on. A seat with no account of its own
# (the session's own login, an account in no group) is made with none, so the
# session takes the account manager's first free account WHEN IT STARTS; the
# card named the first ready one read for the card (``usage_for`` with no
# account) and showed that account's window. It names only the account the
# seat runs on, or none.
# --------------------------------------------------------------------------- #


def test_the_days_start_card_names_only_the_account_the_tool_seat_runs_on(tmp_path, monkeypatch):
    from types import SimpleNamespace

    app = _app(tmp_path, monkeypatch)
    _costs(monkeypatch)
    _tools(app)
    _tool_accounts(monkeypatch, app, tmp_path, "claude-code", ["room", "room"], used=42.0)
    svc = app.state.platform.hosted
    seat = C.tool_seat(app.state.platform, svc, "claude-code", rows=svc.harnesses(), local_only=False,
                       approval_mode="ask", caller_pin=None)
    assert seat.account == "", seat  # made with none: the session's own pick when it starts
    view = seat.view()
    assert (seat.account_name, seat.window) == ("", None), seat
    assert "account_name" not in view and "percent" not in view, view
    assert view["line"] == "Claude Code on your plan", view
    # A seat on an account of its own: the card names THAT account, with its window.
    parent = SimpleNamespace(harness="claude-code", account="claude-code-B", account_name="B")
    seat = C.tool_seat(app.state.platform, svc, "claude-code", rows=svc.harnesses(), local_only=False,
                       approval_mode="ask", caller_pin=None, parent=parent)
    assert (seat.account, seat.account_name, (seat.window or {}).get("percent")) == ("claude-code-B", "B", 42), seat
    assert seat.view()["account_name"] == "B" and seat.view()["percent"] == 42
