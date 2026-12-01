"""The skill tryouts plan, release D1: TEACH THIS TO IRON JARVIS
(``docs/TEACH-FROM-OTHER-TOOLS-PLAN-2026-12-01.md``).

Through the same real app as releases A-C (``tests/test_skill_tryouts_a``):
the real teach routes, night review, skill learner, orchestrator, runtime,
registry and Improvements. A Claude Code chat is a real session file in a
``CLAUDE_CONFIG_DIR`` of the test's own; the model is scripted. Pinned, each
with the way it would fail:

* DONE WHEN: one press on a Claude Code chat that read a CSV and wrote a
  summary keeps it; that night a skill is written from that one chat (no
  three-days rule), tried 3 times on a copy, and its card says "Taught from
  your Claude Code chat “…”." and "… 3 of 3"; Claude Code's own files are
  only read (nothing under its folder changes);
* T1: with the owner's own model connected, the tries run THERE (Local only,
  free), the card says "with qwen3:8b on this PC", no second set of tries is
  made, and Release C's offer follows once the skill is added;
* T2: the skill is written and the tries judged on the matching subscription
  (Claude Code -> claude-cli);
* refused in words: a chat that read web pages, a chat not on this PC;
  pressing twice keeps one; taking it back writes nothing;
* a chat that ran commands is taught but not tried (no line; D2);
* a taught skill always waits for the owner (never approved unasked);
* an Iron Jarvis chat can be taught the same way;
* the night review off: kept, and the answer says how to turn it on.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.skills import teach as TT
from iron_jarvis.skills import tryout as T
from iron_jarvis.skills.learning_models import SkillCandidateRecord, SkillProposalRecord
from tests.test_intel_10_checked_drafts import IN_WINDOW
from tests.test_next_leaps_19a_repeats import WORDS, _monday, seed_chat
from tests.test_skill_tryouts_a import (  # noqa: F401 - the fixture
    MATCH,
    _proposal,
    _skill_lines,
    _tryout_sessions,
    desk,
)
from tests.test_skill_tryouts_c import OWN, _items, _with, own  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("no_network")

SID = "5e1f0c2a-1111-4222-8333-444455556666"


@pytest.fixture
def claude(desk, tmp_path, monkeypatch):
    home = tmp_path / "claude-home"
    (home / "projects" / "work").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    # The readers reuse a listing for 5 seconds: never another test's chat.
    from iron_jarvis.history import index

    monkeypatch.setattr(index, "_listing", {})
    return home


def _session(claude, desk, *, extra_tools=(), sid=SID) -> "os.PathLike":
    """A Claude Code chat in the work folder: read the export, wrote the
    summary, said it was done."""
    folder = str(desk.work)
    stamp = "2026-11-20T10:00:00.000Z"

    def rec(kind, content, n, **more):
        return {"type": kind, "sessionId": sid, "cwd": folder, "timestamp": f"2026-11-20T10:00:{n:02d}.000Z",
                "message": {"role": kind, "content": content, **more}}

    lines = [
        {"type": "user", "sessionId": sid, "cwd": folder, "timestamp": stamp,
         "message": {"role": "user", "content": WORDS}},
        rec("assistant", [{"type": "tool_use", "id": "t1", "name": "Read",
                           "input": {"file_path": str(desk.work / "bank-export.csv")}}], 1,
            model="claude-opus-4-1"),
        rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "category,amount ..."}], 2),
    ]
    n = 3
    for name, args in extra_tools:
        lines.append(rec("assistant", [{"type": "tool_use", "id": f"x{n}", "name": name, "input": args}], n))
        lines.append(rec("user", [{"type": "tool_result", "tool_use_id": f"x{n}", "content": "ok"}], n + 1))
        n += 2
    lines += [
        rec("assistant", [{"type": "tool_use", "id": "t2", "name": "Write",
                           "input": {"file_path": str(desk.work / "summary.md"), "content": "# Summary"}}], n),
        rec("user", [{"type": "tool_result", "tool_use_id": "t2", "content": "written"}], n + 1),
        rec("assistant", [{"type": "text", "text": "Done: summary.md has the totals per category."}], n + 2),
    ]
    path = claude / "projects" / "work" / f"{sid}.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def _tree(root) -> dict:
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            st = os.stat(p)
            out[p] = (st.st_size, st.st_mtime_ns)
    return out


def _teach(desk, tool="claude-code", chat_id=SID):
    return desk.client.post("/skills/teach", json={"tool": tool, "id": chat_id})


def _pass(desk, days=0):
    from datetime import timedelta

    from iron_jarvis.improve import night_review as NR

    return asyncio.run(NR.review_pass(desk.d, now=IN_WINDOW + timedelta(days=days)))


# --------------------------------------------------------------------------- #
# DONE WHEN
# --------------------------------------------------------------------------- #
def test_one_press_teaches_a_skill_from_one_claude_code_chat(desk, claude):
    _with(desk, [MATCH] * 3)
    _session(claude, desk)
    before = _tree(claude)
    res = _teach(desk)
    assert res.status_code == 200, res.text
    assert res.json()["state"] == "waiting"
    assert "tonight" in res.json()["note"]
    assert desk.client.get("/skills/teach", params={"tool": "claude-code", "id": SID}).json()["state"] == "waiting"
    _pass(desk)
    prop = _proposal(desk)
    assert prop.source == TT.SOURCE_TAUGHT and prop.status == "pending"
    lines = _skill_lines(desk)
    assert lines[0] == f"Taught from your Claude Code chat “{WORDS[:1].upper() + WORDS[1:]}”." \
        or lines[0].startswith("Taught from your Claude Code chat “")
    assert "Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3." in lines
    # T2: written and judged on the matching subscription; tried there too
    # when the owner has no model of their own.
    drafts = [c for c in desk.router.calls if c["kind"] == "draft"]
    assert drafts and all(c["provider"] == "claude-cli" for c in drafts)
    assert all(c["provider"] == "claude-cli" for c in desk.router.calls if c["kind"] == "judge")
    assert len(_tryout_sessions(desk)) == 3
    # Claude Code's files were only read.
    assert _tree(claude) == before
    assert desk.client.get("/skills/teach", params={"tool": "claude-code", "id": SID}).json()["state"] == "taught"
    # The record keeps the model the chat used; the card never shows the id.
    ev = json.loads(prop.evidence_json)
    assert ev["taught"]["model"] == "claude-opus-4-1"
    assert SID not in json.dumps(desk.client.get("/improvements").json())


def test_with_your_own_model_the_tries_run_there_and_the_offer_follows(desk, claude, own):
    router = _with(desk, [MATCH] * 3)
    _session(claude, desk)
    assert _teach(desk).status_code == 200
    _pass(desk)
    prop = _proposal(desk)
    sessions = _tryout_sessions(desk)
    assert [(s.provider, s.model) for s in sessions] == [OWN] * 3
    assert all(json.loads(s.options_json).get("local_only") is True for s in sessions)
    assert all(c["provider"] == "claude-cli" for c in router.calls if c["kind"] == "judge")
    lines = _skill_lines(desk)
    assert ("Tried 3 times on a copy of your files with qwen3:8b on this PC. "
            "It did the job the way you did, 3 of 3.") in lines
    assert not any("Your own model" in ln for ln in lines)
    # Its steps are free and local: only the draft and the judging count.
    from iron_jarvis.improve import budget as B
    from iron_jarvis.improve import night_review as NR

    own_steps = [c for c in router.calls if c["kind"] == "step" and c["provider"] == OWN[0]]
    assert own_steps
    night = NR.night_of(desk.platform.config, IN_WINDOW)
    assert B.requests_tonight(desk.home, night) == len(router.calls) - len(own_steps)
    # Release C's offer, once the skill is added; no second set of tries.
    assert desk.client.post(f"/skills/proposals/{prop.id}/approve", json={}).status_code == 200
    (offer,) = _items(desk, "own_model")
    assert "qwen3:8b on this PC" in offer["why"]


# --------------------------------------------------------------------------- #
# refused, kept once, taken back
# --------------------------------------------------------------------------- #
def test_a_chat_that_read_web_pages_is_not_taught(desk, claude):
    _session(claude, desk, extra_tools=[("WebFetch", {"url": "https://example.com/rates"})])
    res = _teach(desk)
    assert res.status_code == 409 and "web pages" in res.text
    with session_scope(desk.engine) as db:
        assert list(db.exec(select(SkillCandidateRecord))) == []


def test_a_chat_not_on_this_pc_is_refused_in_words(desk, claude):
    res = _teach(desk, chat_id="00000000-0000-4000-8000-000000000000")
    assert res.status_code == 404 and "not on this PC" in res.text
    assert _teach(desk, tool="vscode").status_code == 400


def test_pressing_twice_keeps_one_and_taking_it_back_writes_nothing(desk, claude):
    _with(desk, [MATCH] * 3)
    _session(claude, desk)
    assert _teach(desk).json()["state"] == "waiting"
    again = _teach(desk)
    assert again.status_code == 200 and again.json()["note"].startswith("Already kept.")
    with session_scope(desk.engine) as db:
        assert len(list(db.exec(select(SkillCandidateRecord)))) == 1
    back = desk.client.post("/skills/teach/withdraw", json={"tool": "claude-code", "id": SID})
    assert back.status_code == 200 and back.json()["state"] == "none"
    _pass(desk)
    with session_scope(desk.engine) as db:
        assert list(db.exec(select(SkillProposalRecord))) == []


# --------------------------------------------------------------------------- #
# commands, D4, the night review off, an Iron Jarvis chat
# --------------------------------------------------------------------------- #
def test_a_chat_that_ran_commands_is_taught_but_not_tried(desk, claude, monkeypatch):
    # No sealed room on this PC (release D2 tries it in one when there is).
    from iron_jarvis.sandbox import room as R

    monkeypatch.setattr(R, "status", lambda **kw: R.Status(ready=False, reason="none"))
    _with(desk, [MATCH] * 3)
    _session(claude, desk, extra_tools=[("Bash", {"command": "python make_report.py"})])
    assert _teach(desk).status_code == 200
    _pass(desk)
    prop = _proposal(desk)
    tryout = T.load(prop.tryout_json)
    assert tryout["state"] == T.NOT_TRIED and tryout["why"] == "no_room"
    assert _tryout_sessions(desk) == []
    assert not any(ln.startswith("Tried") for ln in _skill_lines(desk))


def test_a_taught_skill_always_waits_for_the_owner(desk, claude):
    desk.platform.config.skill_learning_auto_approve = True
    _with(desk, [MATCH] * 3)
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    prop = _proposal(desk)
    assert T.passed_every_time(prop.tryout_json) and prop.status == "pending"


def test_with_the_night_review_off_it_is_kept_and_says_how_to_turn_it_on(desk, claude):
    desk.platform.config.night_review = None
    _session(claude, desk)
    res = _teach(desk)
    assert res.status_code == 200 and res.json()["night_review"] is False
    assert "Night review" in res.json()["note"]


def test_an_iron_jarvis_chat_can_be_taught_too(desk):
    _with(desk, [MATCH] * 3)
    files = (str(desk.work / "bank-export.csv"), str(desk.work / "summary.md"))
    tid = seed_chat(desk.engine, _monday(0), words=WORDS, tools=("read_file", "write_file"), files=files,
                    setup={"workspace_dir": str(desk.work)})
    res = _teach(desk, tool="chat", chat_id=tid)
    assert res.status_code == 200, res.text
    _pass(desk)
    prop = _proposal(desk)
    assert prop.source == TT.SOURCE_TAUGHT
    lines = _skill_lines(desk)
    assert lines[0].startswith("Taught from your Iron Jarvis chat")
    assert "Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3." in lines


# --------------------------------------------------------------------------- #
# the independent review's findings
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("extra", [
    ("mcp__claude-in-chrome__get_page_text", {"tabId": 1}),
    ("mcp__gmail__get_thread", {"id": "t1"}),
    ("Bash", {"command": "curl -s https://example.com/rates.csv -o rates.csv"}),
], ids=["a-browser-add-on", "a-mailbox-add-on", "a-command-that-fetches"])
def test_outside_text_through_an_add_on_or_a_command_is_not_taught(desk, claude, extra):
    _session(claude, desk, extra_tools=[extra])
    res = _teach(desk)
    assert res.status_code == 409 and "outside text" in res.text


def test_codex_s_own_web_search_is_outside_text(desk, tmp_path, monkeypatch):
    from iron_jarvis.history import index

    home = tmp_path / "codex-home"
    day = home / "sessions" / "2026" / "11" / "20"
    day.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(index, "_listing", {})
    sid = "c0dec0de-1111-4222-8333-444455556666"
    stamp = "2026-11-20T09:00:00.000Z"
    lines = [
        {"timestamp": stamp, "type": "session_meta", "payload": {"id": sid, "cwd": str(desk.work), "timestamp": stamp}},
        {"timestamp": stamp, "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": WORDS}]}},
        {"timestamp": stamp, "type": "response_item",
         "payload": {"type": "web_search_call", "status": "completed",
                     "action": {"type": "search", "query": "bank export categories"}}},
    ]
    (day / f"rollout-2026-11-20T09-00-00-{sid}.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    res = _teach(desk, tool="codex", chat_id=sid)
    assert res.status_code == 409 and "outside text" in res.text


def test_a_chat_read_only_in_part_is_not_taught(desk, claude, monkeypatch):
    from iron_jarvis.history import index

    _session(claude, desk)
    monkeypatch.setattr(index, "MAX_READ_BYTES", 600)
    res = _teach(desk)
    assert res.status_code == 409 and "too long" in res.text


def test_an_own_model_that_does_not_answer_hands_the_tries_back_to_the_chat_s_model(desk, claude, own):
    from iron_jarvis.providers.adapters.base import ProviderError

    router = _with(desk, [MATCH] * 3)
    real = router.complete

    async def down(**kw):
        if kw.get("tools") and kw.get("provider") == OWN[0]:
            raise ProviderError("the model server is not connected")
        return await real(**kw)

    router.complete = down
    _session(claude, desk)
    _teach(desk)
    got = _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["on_failed"]["provider"] == OWN[0] and tryout.get("attempts") == []
    entry = [e for e in json.loads(json.dumps(got)).get("ran", []) if isinstance(e, dict)
             and e.get("proposer") == "tryout"]
    assert not entry or "your own model did not answer" in entry[0].get("why", "")
    # The next night: tried on the chat's own subscription, never the dead model again.
    _pass(desk, days=1)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["state"] == T.TRIED and T.counts(tryout) == (3, 3)
    later = [s for s in _tryout_sessions(desk) if s.provider == "claude-cli"]
    assert len(later) == 3
    assert "with qwen3:8b" not in " ".join(_skill_lines(desk))
