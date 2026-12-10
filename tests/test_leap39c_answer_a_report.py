"""Idea 39, phase 39-c: answering a report.

"change it to Mondays" typed under a schedule's report changes THAT schedule,
on its card, with Undo. Through the real app factory and both chat lanes; the
model is a stand-in that plays a scripted move.

* the STREAM lane arms the reported record's ONE change tool (a schedule's
  ``schedule_update``, a watcher's ``sentinel_update``, a goal's
  ``goal_update``), and only that record's, and tells the model the record's
  name so "it" resolves; the same words with no report above them arm none;
* the newest line before the person's must be the report (a reply in
  between: nothing), and it must be one in the saved chat (a report the page
  did not save: nothing);
* the POST lane (the phone, other computers) arms none and says changing it
  needs the chat page;
* the label the daemon reads is the page's own (``lib/reports.ts``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.agents import report_shape as RS
from iron_jarvis.core.approvals import flush_interrupt_notes
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from tests._fakes.sent import with_beside

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

CLAUDE = ("anthropic", "claude-sonnet-4-5")
MONDAYS = "change it to Mondays"
REPORT = "From your schedule \u201cFriday prices\u201d. Prices today: paper 10, ink 20."
CHANGE_TOOLS = {"schedule_update", "sentinel_update", "goal_update"}


def _frames(chunk: str) -> list[tuple[str, dict]]:
    out = []
    for block in chunk.split("\n\n"):
        event, data = "", []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if event:
            out.append((event, json.loads("".join(data)) if data else {}))
    return out


class Model:
    def __init__(self, moves: list | None = None) -> None:
        self.moves = list(moves or [])
        self.calls: list[dict] = []

    async def stream(self, *, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        self.calls.append({"tools": [t["name"] for t in tools or []], "system": with_beside(system, messages)})
        move = self.moves.pop(0) if self.moves else "Done."
        if isinstance(move, str):
            yield {"type": "text", "text": move}
            resp = LLMResponse(text=move, usage={"input_tokens": 3, "output_tokens": 1})
        else:
            resp = LLMResponse(text="", tool_calls=list(move), usage={"input_tokens": 3, "output_tokens": 1})
        yield {"type": "final", "response": resp, "provider": CLAUDE[0], "model": CLAUDE[1]}

    async def complete(self, *, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        self.calls.append({"tools": [t["name"] for t in tools or []], "system": with_beside(system, messages)})
        return RouteResult(LLMResponse(text="Done.", usage={}), *CLAUDE)


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.scheduler.add_task("Friday prices", "0 9 * * 5", kind="task",
                                payload={"task": "check this supplier's prices"})
    platform.scheduler.add_task("Monday backup", "0 9 * * 1", kind="task", payload={"task": "back up"})
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)

    def wire(moves=None) -> Model:
        m = Model(moves)
        monkeypatch.setattr(platform.router, "stream", m.stream)
        monkeypatch.setattr(platform.router, "complete", m.complete)
        return m

    yield SimpleNamespace(app=app, platform=platform, wire=wire)
    try:
        platform.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _report_line(kind: str, rid: str, name: str, words: str = REPORT) -> dict:
    return {"role": "assistant", "content": words, "sessionId": "session_000000000001",
            "reportFrom": {"kind": kind, "name": name, "id": rid, "href": "/schedules", "outcome": "Done"},
            "reportKey": f"report:{kind}:{rid}:1"}


def _chat(p, lines: list[dict]) -> str:
    rec = ChatThreadRecord(title="Supplier prices", messages_json=json.dumps(
        [{"role": "user", "content": "Check this supplier's prices every Friday"}, *lines]))
    with session_scope(p.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _sent(line: dict) -> str:
    """What the page sends for a saved line (``lib/reports.reportRequestLabel``)."""
    src = line.get("reportFrom")
    return f"{RS.report_request_label(src)}\n{line['content']}" if src else line["content"]


def _body(tid: str, lines: list[dict], text: str = MONDAYS) -> ChatBody:
    msgs = [ChatMessageBody(role="user", content="Check this supplier's prices every Friday")]
    msgs += [ChatMessageBody(role=m["role"], content=_sent(m)) for m in lines]
    msgs.append(ChatMessageBody(role="user", content=text))
    return ChatBody(messages=msgs, thread_id=tid, provider=CLAUDE[0], model=CLAUDE[1], auto_tools=True)


async def _stream(platform, body, *, answer: str = "deny") -> dict:
    approvals = chat_routes._approvals(SimpleNamespace(platform=platform))
    gen = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    frames = []
    async for chunk in gen:
        for event, data in _frames(chunk):
            frames.append((event, data))
            if event == "approval":
                assert approvals.resolve(str(data["id"]), answer)
    await flush_interrupt_notes()
    done = [d for e, d in frames if e == "done"]
    assert done, frames[-4:]
    return {"done": done[0], "cards": [d for e, d in frames if e == "approval"]}


def _schedule(env):
    rec = env.platform.scheduler.get("Friday prices")
    return [_report_line("schedule", rec.id, "Friday prices")]


# --------------------------------------------------------------------------- #
# The stream lane.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_change_it_to_mondays_under_a_report_changes_that_schedule(env):
    lines = _schedule(env)
    tid = _chat(env.platform, lines)
    call = ToolCall(id="c1", name="schedule_update", arguments={"name": "Friday prices", "cron": "0 9 * * 1"})
    m = env.wire([[call]])
    out = await _stream(env.platform, _body(tid, lines), answer="once")
    first = m.calls[0]
    assert "schedule_update" in first["tools"], first["tools"]
    assert not ({"sentinel_update", "goal_update"} & set(first["tools"]))
    assert "# The report being answered" in first["system"]
    assert "\u201cFriday prices\u201d" in first["system"] and "schedule_update" in first["system"]
    assert [c["tool"] for c in out["cards"]] == ["schedule_update"], "one card, with its Undo"
    assert env.platform.scheduler.get("Friday prices").cron == "0 9 * * 1"
    assert env.platform.scheduler.get("Monday backup").cron == "0 9 * * 1"
    assert out["done"].get("config_cards"), "the change card (Undo) is shown"


@pytest.mark.asyncio
async def test_the_same_words_with_no_report_above_arm_nothing(env):
    tid = _chat(env.platform, [{"role": "assistant", "content": "Sure, I can help with that."}])
    m = env.wire()
    await _stream(env.platform, _body(tid, [{"role": "assistant", "content": "Sure, I can help with that."}]))
    assert not (CHANGE_TOOLS & set(m.calls[0]["tools"])), m.calls[0]["tools"]
    assert "# The report being answered" not in m.calls[0]["system"]


@pytest.mark.asyncio
async def test_a_watchers_report_arms_only_the_watchers_tool(env):
    from iron_jarvis.sentinels.models import SentinelRecord

    with session_scope(env.platform.engine) as db:
        w = SentinelRecord(name="Inbox", kind="file", config_json=json.dumps({"path": "x"}), enabled=True)
        db.add(w)
        db.commit()
        db.refresh(w)
        wid = w.id
    lines = [_report_line("watcher", wid, "Inbox", "From your watcher \u201cInbox\u201d. Two new files.")]
    tid = _chat(env.platform, lines)
    m = env.wire()
    await _stream(env.platform, _body(tid, lines, "make it look in the other folder too"))
    tools = set(m.calls[0]["tools"])
    assert "sentinel_update" in tools and not ({"schedule_update", "goal_update"} & tools), tools
    assert "sentinel_update with name = \u201cInbox\u201d" in m.calls[0]["system"]


@pytest.mark.asyncio
async def test_a_reply_in_between_means_the_person_talks_to_jarvis_now(env):
    lines = [*_schedule(env), {"role": "assistant", "content": "Anything else?"}]
    tid = _chat(env.platform, lines)
    m = env.wire()
    await _stream(env.platform, _body(tid, lines))
    assert not (CHANGE_TOOLS & set(m.calls[0]["tools"])), m.calls[0]["tools"]


@pytest.mark.asyncio
async def test_a_report_the_chat_never_saved_arms_nothing(env):
    lines = _schedule(env)
    # The saved chat's newest line is a reply after an older report; the page
    # claims the report is the newest.
    tid = _chat(env.platform, [*lines, {"role": "assistant", "content": "Hello."}])
    m = env.wire()
    await _stream(env.platform, _body(tid, lines))
    assert not (CHANGE_TOOLS & set(m.calls[0]["tools"])), m.calls[0]["tools"]


@pytest.mark.asyncio
async def test_the_report_sent_must_be_the_one_saved(env):
    lines = _schedule(env)
    tid = _chat(env.platform, lines)
    other = [_report_line("watcher", "sentinel_x", "Inbox")]
    m = env.wire()
    await _stream(env.platform, _body(tid, other))  # a label of another record
    assert not (CHANGE_TOOLS & set(m.calls[0]["tools"])), m.calls[0]["tools"]


@pytest.mark.asyncio
async def test_a_report_of_a_record_that_is_gone_arms_nothing(env):
    lines = [_report_line("schedule", "sched_gone", "Old prices")]
    tid = _chat(env.platform, lines)
    m = env.wire()
    await _stream(env.platform, _body(tid, lines))
    assert not (CHANGE_TOOLS & set(m.calls[0]["tools"])), m.calls[0]["tools"]


# --------------------------------------------------------------------------- #
# The POST lane.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_the_post_lane_names_the_record_and_says_it_needs_the_chat_page(env):
    from tests.test_chat_turn_stop_v1241 import _asgi_post

    lines = _schedule(env)
    tid = _chat(env.platform, lines)
    m = env.wire()
    body = _body(tid, lines).model_dump()
    status, out = await _asgi_post(env.app, "/chat", body)
    assert status == 200, out
    first = m.calls[0]
    assert not (CHANGE_TOOLS & set(first["tools"])), first["tools"]
    assert "\u201cFriday prices\u201d" in first["system"]
    assert "made in the chat page" in first["system"]
    assert env.platform.scheduler.get("Friday prices").cron == "0 9 * * 5"


# --------------------------------------------------------------------------- #
# Pure pieces.
# --------------------------------------------------------------------------- #


def test_the_label_is_the_pages_own():
    src = Path(__file__).resolve().parents[1] / "dashboard" / "lib" / "reports.ts"
    ts = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert 'replace(/[\\s"\\]]+/g, " ").trim().slice(0, 80)' in ts
    assert "`[Report from your ${word}${named}, written when it ran. Not your words.]`" in ts
    assert RS.report_request_label({"kind": "schedule", "name": 'Friday "prices"]'}) == (
        '[Report from your schedule "Friday prices", written when it ran. Not your words.]'
    )
    assert re.match(r"^\[Report from your watcher,", RS.report_request_label({"kind": "watcher"}))


def test_settings_ask_tools_adds_only_a_change_tool(env):
    from iron_jarvis.daemon import chat_turn as CT

    d = SimpleNamespace(platform=env.platform)
    got = CT.settings_ask_tools(d, "hello there", [], [], answering="schedule_update")
    assert "schedule_update" in got
    junk = CT.settings_ask_tools(d, "hello there", [], [], answering="shell_run")
    assert "shell_run" not in junk


# --------------------------------------------------------------------------- #
# H-1 (review 1): a record Local only work made is never named to a chat that
# is not Local only, in either lane, for any kind of record.
# --------------------------------------------------------------------------- #

KEPT = "Quiet ledger sweep"


def _kept_record(env, kind: str) -> str:
    """A record of ``kind`` made by Local only work (H-1's marks), named KEPT."""
    from iron_jarvis.goals.models import GoalContractRecord
    from iron_jarvis.reflex.models import ReflexRule
    from iron_jarvis.sentinels.models import SentinelRecord

    if kind == "schedule":
        env.platform.scheduler.add_task(KEPT, "0 9 * * 5", kind="task",
                                        payload={"task": "look at the folder", "local_only": True})
        return env.platform.scheduler.get(KEPT).id
    row = {
        "watcher": lambda: SentinelRecord(name=KEPT, kind="file", config_json=json.dumps({"path": "x"}),
                                          enabled=True, local_only=True),
        "goal": lambda: GoalContractRecord(name=KEPT, contract_text="Every file looked at.", local_only=True),
        "rule": lambda: ReflexRule(name=KEPT, local_only=True),
    }[kind]()
    with session_scope(env.platform.engine) as db:
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id


def _kept_line(kind: str, rid: str, *, named: bool = False) -> dict:
    """The line its report left in an ordinary chat: no name (H-1's writers),
    or (``named``) an older line that still names it."""
    line = _report_line(kind, rid, KEPT if named else "", f"From your {kind}. It ran Local only.")
    return line


KINDS = ("schedule", "watcher", "goal", "rule")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("named", [False, True])
async def test_the_stream_lane_never_names_a_record_local_only_work_made(env, kind, named):
    rid = _kept_record(env, kind)
    lines = [_kept_line(kind, rid, named=named)]
    tid = _chat(env.platform, lines)
    m = env.wire()
    await _stream(env.platform, _body(tid, lines))
    first = m.calls[0]
    # The label the page sends names it only when the old line did; what the
    # app ADDS never does.
    added = first["system"].split("# The report being answered", 1)
    assert KEPT not in (added[1] if len(added) > 1 else ""), first["system"]
    if not named:
        assert KEPT not in first["system"], first["system"]
    assert not (CHANGE_TOOLS & set(first["tools"])), first["tools"]
    if kind != "rule":
        assert "# The report being answered" in first["system"]
        assert "cannot be changed from this chat" in first["system"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_the_post_lane_never_names_a_record_local_only_work_made(env, kind):
    from tests.test_chat_turn_stop_v1241 import _asgi_post

    rid = _kept_record(env, kind)
    lines = [_kept_line(kind, rid)]
    tid = _chat(env.platform, lines)
    m = env.wire()
    status, out = await _asgi_post(env.app, "/chat", _body(tid, lines).model_dump())
    assert status == 200, out
    first = m.calls[0]
    assert KEPT not in first["system"], first["system"]
    assert not (CHANGE_TOOLS & set(first["tools"])), first["tools"]
    if kind != "rule":
        assert "cannot be changed from this chat" in first["system"]


def _local_only_chat(p, lines: list[dict]) -> str:
    tid = _chat(p, lines)
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()
    return tid


@pytest.mark.parametrize("kind", ("schedule", "watcher", "goal"))
def test_a_local_only_chat_may_name_it_and_a_read_that_fails_may_not(env, kind, monkeypatch):
    from iron_jarvis.providers import egress

    rid = _kept_record(env, kind)
    lines = [_kept_line(kind, rid)]
    tid = _local_only_chat(env.platform, lines)
    msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": _sent(lines[0])},
            {"role": "user", "content": MONDAYS}]
    got = RS.answered_report(env.platform.engine, tid, msgs)
    assert got and got["name"] == KEPT and got["tool"] == RS.ANSWER_TOOLS[kind], got
    monkeypatch.setattr(egress, "thread_local_only_read", lambda *a, **k: None)
    got = RS.answered_report(env.platform.engine, tid, msgs)
    assert got and got["name"] == "" and got["tool"] == "" and got.get("home"), got
    text = RS.answer_lines(got, can_ask=True)
    assert KEPT not in text and "cannot be changed from this chat" in text
    page = {"schedule": "Schedules", "watcher": "Watchers", "goal": "Autonomy"}[kind]
    assert f"on the {page} page" in text, text


def test_a_report_written_without_the_records_name_keeps_it_home(env):
    """A writer that left the name out (whatever its reason) is followed."""
    rec = env.platform.scheduler.get("Friday prices")
    lines = [_report_line("schedule", rec.id, "")]
    tid = _chat(env.platform, lines)
    msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": _sent(lines[0])},
            {"role": "user", "content": MONDAYS}]
    got = RS.answered_report(env.platform.engine, tid, msgs)
    assert got and got["name"] == "" and got.get("home"), got
