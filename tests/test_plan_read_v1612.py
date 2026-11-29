"""v1.612.0: the reviewer reads the plan as the work starts (``harness/plan_read``).

Driven through the REAL lanes (stream and POST), the real finish check, the
real team router and the real provider router; only the models are scripted
(the fixtures of ``test_team_review_finish_v1401``). The session's model is
``PLANNER``; the reviewer ``rev`` is a member of the model team on another
model (``LOCAL``) holding the Review role.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.harness import finish as F
from iron_jarvis.harness import change_read as CR
from iron_jarvis.harness import plan_read as PR
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall

from tests import test_team_review_finish_v1401 as T
from tests.test_team_review_finish_v1401 import CLOUD, LOCAL, PLANNER, REQUEST, body, post, reviewer, stream

pytestmark = pytest.mark.asyncio

NOTES = "app.py: the request says X is 2; the plan sets it to 3.\ntests: nothing checks X."
WRITE = [ToolCall(id="w1", name="write_file", arguments={"path": "app.py", "content": "X = 2\n"})]


class Scripted(LLMAdapter):
    """``T.Scripted`` with a third voice: a call whose system prompt is the
    plan read's own rules plays ``world.plan`` (default: KEEP)."""

    def __init__(self, provider: str, model: "str | None", world: SimpleNamespace) -> None:
        self.provider = provider
        self.model = model or {PLANNER[0]: PLANNER[1], LOCAL[0]: LOCAL[1], CLOUD[0]: CLOUD[1]}[provider]
        self.world = world

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        final = None
        async for frame in self.stream(system=system, messages=messages, tools=tools, **kw):
            if frame["type"] == "final":
                final = frame["response"]
        return final

    async def stream(self, *, system, messages, tools, **kw):
        w = self.world
        main = "# IJ harness" in (system or "")
        plan = (system or "") == PR.PLAN_READ_RULES
        change = (system or "") == CR.CHANGE_READ_RULES  # v1.618.0: the one-call review
        rec = {"provider": self.provider, "model": self.model, "main": main, "plan": plan, "change": change,
               "tools": [t["name"] for t in tools or []], "system": system or "",
               "messages": list(messages or []), "task": T._first_user(messages)}
        w.calls.append(rec)
        if plan:
            move: Any = w.plan.pop(0) if w.plan else PR.KEEP
        elif change:
            move = w.change.pop(0) if w.change else "No problems found.\nVERDICT: approved"
        elif main:
            move = w.main.pop(0) if (w.main and tools) else "Done."
        else:
            move = w.reviewer.pop(0) if w.reviewer else "Looks fine.\nVERDICT: approved"
        if callable(move):
            move = move(rec)
            if inspect.isawaitable(move):
                move = await move
        if isinstance(move, BaseException):
            raise move
        usage = {"input_tokens": 700, "output_tokens": 40}
        resp = (LLMResponse(text=move, usage=usage) if isinstance(move, str)
                else LLMResponse(text="", tool_calls=list(move), finish_reason="tool_use", usage=usage))
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp}


@pytest.fixture
def world(tmp_path, monkeypatch):
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_bytes(b"X = 1\n")
    w = T.wire(p, monkeypatch, ws)
    w.plan = []
    w.change = []
    for name in T.PROVIDERS:
        p.providers.register(name, lambda model=None, n=name: Scripted(n, model, w))
    return w


def plan_calls(w: Any) -> list[dict]:
    return [c for c in w.calls if c["plan"]]


def main_calls(w: Any) -> list[dict]:
    return [c for c in w.calls if c["main"]]


def last_user(rec: dict) -> str:
    return next((str(m.content) for m in reversed(rec["messages"]) if getattr(m, "role", "") == "user"), "")


def work(w: Any, first: Any = None) -> None:
    """The session's model: its first move, then it ends, then answers the
    finish note."""
    w.main = [first or WRITE, "I set X to 2 in app.py.", "1. met: X is 2."]


# --------------------------------------------------------------------------- #
# the read, end to end
# --------------------------------------------------------------------------- #


async def test_the_first_change_sends_the_plan_to_the_reviewer_in_one_short_call(world):
    reviewer(world.p)
    work(world)
    world.plan = [NOTES]
    out = await stream(world.p, body(world.ws))
    done = out["done"]

    # ONE call, on the reviewer's own model, with no tools and the read's own
    # short rules: none of the session's instructions, tools or history.
    (call,) = plan_calls(world)
    assert (call["provider"], call["model"]) == LOCAL
    assert call["tools"] == [] and call["system"] == PR.PLAN_READ_RULES
    assert len(call["messages"]) == 1
    sent = call["task"]
    assert REQUEST in sent and "`write_file` app.py" in sent and "X = 2" in sent
    assert "# IJ harness" not in sent

    # The notes reach the working model before its next step, marked as advice.
    after = main_calls(world)[1]
    note = last_user(after)
    assert note.startswith(PR.NOTE_HEADER.format(who="rev, qwen3:8b"))
    assert "the plan sets it to 3" in note and "nothing checks X" in note and note.endswith(PR.NOTE_TAIL)
    # ...and the tool result of the change is still there, before the note.
    roles = [getattr(m, "role", "") for m in after["messages"]]
    assert roles[-2:] == ["tool", "user"]

    # What the user sees, and the record.
    assert "rev (qwen3:8b) read the plan as the work started and sent 2 lines of notes." in done["reply"]
    assert done["finish"]["plan_read"] == {"state": "notes", "member": "rev", "model": "qwen3:8b",
                                           "notes": 2, "why": "", "tokens_in": 700, "tokens_out": 40}
    assert F.saved_record(done["finish"])["plan_read"] == {
        "state": "notes", "member": "rev", "model": "qwen3:8b", "notes": 2, "tokens_in": 700, "tokens_out": 40}
    # Its one call is on the reply's own receipt, once: every call of the
    # reply (three of the session's model, one read) at 700 in and 40 out.
    # (The review of the finished change is a helper with a row of its own.)
    assert len(main_calls(world)) == 3
    assert (done["usage"]["input_tokens"], done["usage"]["output_tokens"]) == (4 * 700, 4 * 40)


async def test_a_kept_plan_adds_no_note_and_says_so_under_the_reply(world):
    reviewer(world.p)
    work(world)
    out = await stream(world.p, body(world.ws))
    assert len(plan_calls(world)) == 1
    for c in main_calls(world):
        assert not any(str(getattr(m, "content", "") or "").startswith("[Before you go on") for m in c["messages"])
    assert "rev (qwen3:8b) read the plan as the work started and had nothing to add." in out["done"]["reply"]
    assert out["done"]["finish"]["plan_read"]["state"] == "kept"


async def test_a_written_plan_is_read_before_any_change_and_only_once(world):
    reviewer(world.p)
    plan = [ToolCall(id="p1", name="plan_update", arguments={"plan": [
        {"step": "Set X to 3 in app.py", "status": "in_progress"},
        {"step": "Run the tests", "status": "pending"},
    ]})]
    world.main = [plan, WRITE, "I set X to 2 in app.py.", "1. met: X is 2."]
    world.plan = [NOTES]
    await stream(world.p, body(world.ws))
    (call,) = plan_calls(world)  # the later change asks for no second read
    assert "1. Set X to 3 in app.py" in call["task"] and "2. Run the tests" in call["task"]
    assert "# Its first change" not in call["task"]
    # The model read the notes BEFORE it changed the file.
    second = main_calls(world)[1]
    assert last_user(second).startswith("[Before you go on")
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 2\n"


async def test_the_description_the_request_points_to_is_sent_as_it_was(world):
    reviewer(world.p)
    (world.ws / "SPEC.md").write_text("# Spec\nX must be 2 and Y must stay 5.\n", encoding="utf-8")
    work(world)
    await stream(world.p, body(world.ws, "set X in app.py exactly as described in SPEC.md"))
    (call,) = plan_calls(world)
    assert "The written description the request points to: `SPEC.md`" in call["task"]
    assert "X must be 2 and Y must stay 5." in call["task"]


async def test_a_reply_that_planned_and_changed_nothing_still_says_who_read_the_plan(world):
    """The finish check does not run on a reply that changed no file, but a
    read that happened is said under it all the same (both lanes)."""
    plan = [ToolCall(id="p1", name="plan_update", arguments={"plan": [
        {"step": "Read app.py", "status": "in_progress"}, {"step": "Say what X is", "status": "pending"}]})]
    reviewer(world.p)
    for lane in (stream, post):
        world.calls.clear()
        world.main = [list(plan), "X is 1."]
        out = await lane(world.p, body(world.ws, "what is X?"))
        done = out["done"] if lane is stream else out
        assert len(plan_calls(world)) == 1
        assert "finish" not in done
        assert "rev (qwen3:8b) read the plan as the work started and had nothing to add." in done["reply"]


async def test_the_post_lane_reads_the_plan_too(world):
    reviewer(world.p)
    work(world)
    world.plan = [NOTES]
    out = await post(world.p, body(world.ws))
    (call,) = plan_calls(world)
    assert call["tools"] == [] and call["system"] == PR.PLAN_READ_RULES
    assert last_user(main_calls(world)[1]).startswith("[Before you go on")
    assert out["finish"]["plan_read"]["state"] == "notes"
    assert "read the plan as the work started and sent 2 lines of notes." in out["reply"]
    # The read is on this lane's receipt too (three calls of the session's model, one read).
    assert out["usage"]["input_tokens"] == 4 * 700


# --------------------------------------------------------------------------- #
# when nothing is read
# --------------------------------------------------------------------------- #


async def test_with_the_setting_off_nothing_is_read_and_nothing_is_said(world):
    reviewer(world.p)
    world.p.config.team_first = False
    work(world)
    out = await stream(world.p, body(world.ws))
    assert not plan_calls(world)
    assert "plan_read" not in out["done"]["finish"] and "read the plan" not in out["done"]["reply"]


async def test_no_member_with_the_review_role_is_no_read(world):
    reviewer(world.p, "coder", roles=("code",))
    work(world)
    out = await stream(world.p, body(world.ws))
    assert not plan_calls(world) and "plan_read" not in out["done"]["finish"]


async def test_a_reviewer_on_the_sessions_own_model_does_not_read_its_plan(world):
    reviewer(world.p, who=PLANNER)
    work(world)
    out = await stream(world.p, body(world.ws))
    assert not plan_calls(world) and "plan_read" not in out["done"]["finish"]


async def test_a_folder_that_turned_reviews_off_gets_no_read(world):
    reviewer(world.p)
    hd = world.ws / ".ironjarvis" / "harness"
    hd.mkdir(parents=True)
    (hd / "finish.toml").write_text("review = false\n", encoding="utf-8")
    work(world)
    out = await stream(world.p, body(world.ws))
    assert not plan_calls(world) and "plan_read" not in out["done"]["finish"]


async def test_a_reply_that_changes_nothing_and_plans_nothing_is_not_read(world):
    reviewer(world.p)
    world.main = [[ToolCall(id="r1", name="read_file", arguments={"path": "app.py"})], "X is 1."]
    out = await stream(world.p, body(world.ws, "what is X?"))
    assert not plan_calls(world) and "read the plan" not in out["done"]["reply"]


async def test_low_trust_hands_no_plan_out_and_says_why(world):
    reviewer(world.p)
    work(world)
    out = await stream(world.p, body(world.ws), trust="low", trust_reason="a test")
    assert not plan_calls(world)
    assert out["done"]["finish"]["plan_read"] == {
        "state": "not run", "member": "", "model": "", "notes": 0,
        "why": "this reply is in low trust, so its plan was not handed to a reviewer",
    }
    assert "read the plan" not in out["done"]["reply"]


async def test_local_only_never_sends_the_plan_to_a_cloud_reviewer(world):
    reviewer(world.p, "codex", who=CLOUD)
    work(world)
    out = await stream(world.p, body(world.ws, who=LOCAL, local_only=True))
    assert not plan_calls(world)
    assert {c["provider"] for c in world.calls} == {LOCAL[0]}
    read = out["done"]["finish"]["plan_read"]
    assert read["state"] == "not run" and "Local only" in read["why"]


async def test_a_reviewer_that_cannot_answer_is_said_by_name_and_the_work_goes_on(world):
    reviewer(world.p)
    work(world)
    world.plan = [RuntimeError("boom")]
    out = await stream(world.p, body(world.ws))
    done = out["done"]
    assert len(plan_calls(world)) >= 1
    assert not any(last_user(c).startswith("[Before you go on") for c in main_calls(world))
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 2\n"
    assert done["finish"]["plan_read"]["state"] == "failed" and done["finish"]["plan_read"]["why"]
    assert "rev (qwen3:8b) could not read the plan, so the work went on without that read" in done["reply"]
    # Nothing else answered for it: no call of the plan read on another model.
    assert {(c["provider"], c["model"]) for c in plan_calls(world)} == {LOCAL}


# --------------------------------------------------------------------------- #
# the small parts
# --------------------------------------------------------------------------- #


async def test_keep_is_one_word_and_a_sentence_about_keeping_is_not():
    for said in ("KEEP", "keep.", " **Keep** ", "`KEEP`"):
        assert PR.says_keep(said), said
    for said in ("", "Keep the plan but fix X.", "KEEP\n- one more thing"):
        assert not PR.says_keep(said), said


async def test_the_message_is_bounded_and_says_what_it_cut():
    big = "d" * (PR.MAX_DESCRIPTION_CHARS + 5000)
    msg = PR.read_message(request="r" * 9000, descriptions=[("`A.md`", big), ("`B.md`", "second")],
                          words="w" * 9000, steps=["one", "two"], change="`write_file` a.py\nX")
    assert len(msg) < PR.MAX_REQUEST_CHARS + PR.MAX_DESCRIPTION_CHARS + PR.MAX_WORDS_CHARS + 1500
    assert msg.count(PR.CLIPPED) == 3
    assert "(left out: the descriptions above filled the space)" in msg
    assert msg.rstrip().endswith("Answer KEEP, or list what the plan misses or gets wrong.")


async def test_the_saved_line_keeps_the_read_and_drops_anything_else():
    base = {"tests": "passed"}
    good = {"state": "notes", "member": "rev", "model": "m", "notes": 3, "why": "ignored", "extra": 1}
    assert F.saved_record({**base, "plan_read": good})["plan_read"] == {
        "state": "notes", "member": "rev", "model": "m", "notes": 3}
    failed = {"state": "failed", "member": "rev", "model": "m", "notes": 0, "why": "it timed out"}
    assert F.saved_record({**base, "plan_read": failed})["plan_read"]["why"] == "it timed out"
    for bad in (None, "x", {"state": "done"}, {"member": "rev"}):
        assert "plan_read" not in F.saved_record({**base, "plan_read": bad})


async def test_the_read_is_billed_once():
    read = PR.PlanRead(SimpleNamespace())
    read._receipt = ("ollama", "qwen3:8b", {"input_tokens": 700, "output_tokens": 40})
    seen = []
    tally = SimpleNamespace(add=lambda *a: seen.append(a))
    assert read.bill(tally) == (700, 40, 1) and read.bill(tally) == (0, 0, 0)
    assert seen == [("ollama", "qwen3:8b", {"input_tokens": 700, "output_tokens": 40})]
    assert PR.PlanRead(SimpleNamespace()).bill(tally) == (0, 0, 0)
