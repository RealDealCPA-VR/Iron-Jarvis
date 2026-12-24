"""Tests for Build › Code contextual Swarm / Hive visualizer backend (v1.799.0).

Covers :mod:`iron_jarvis.hosted.swarm_view`,
:mod:`iron_jarvis.daemon.routes.build_app_swarm`, ``has_swarm`` on
``GET /build/app/sessions/{sid}`` (and NOT on ``list_sessions``), secret
redaction, path-traversal guards, partial/corrupt JSONL resilience, bounded
tailing, deterministic ``live`` computation, and ``HOME_ENV`` isolation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import antigravity as AG
from iron_jarvis.hosted import store
from iron_jarvis.hosted import swarm_view as SW
from iron_jarvis.hosted import tool_switch as TS
from tests._build_app_helpers_v1409 import client


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")


def _write_jsonl(path: Path, lines: list[str | dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = [
        item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        for item in lines
    ]
    path.write_text("\n".join(rendered) + "\n", encoding="utf-8", newline="\n")


def _seed_antigravity_swarm(
    agy_home: Path,
    tool_session_id: str,
    *,
    title: str = "Build Next Milestone 2",
    members: dict | None = None,
    plan: dict | None = None,
    messages: list[str | dict] | None = None,
    mtime: float | None = None,
) -> Path:
    swarm_dir = agy_home / "brain" / tool_session_id / ".system_generated" / "swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        swarm_dir / "swarm.json",
        {"version": 1, "backend": "native", "swarm_id": tool_session_id, "created_at": "2026-12-24T10:00:00Z"},
    )
    if plan is not None:
        _write_json(swarm_dir / "plan.json", plan)
    if members is not None:
        _write_json(swarm_dir / "members.json", {"title": title, "members": members})
    if messages is not None:
        _write_jsonl(swarm_dir / "board.jsonl", messages)
    if mtime is not None:
        for f in swarm_dir.iterdir():
            if f.is_file():
                os.utime(f, (mtime, mtime))
    return swarm_dir


def _seed_team_swarm(
    home: Path,
    sid: str,
    *,
    title: str = "Multi-Harness Squad",
    members: dict | list | None = None,
    plan: dict | None = None,
    messages: list[str | dict] | None = None,
    mtime: float | None = None,
) -> Path:
    swarm_dir = home / "hosted" / sid / "swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    _write_json(swarm_dir / "swarm.json", {"version": 1, "title": title})
    if plan is not None:
        _write_json(swarm_dir / "plan.json", plan)
    if members is not None:
        _write_json(swarm_dir / "members.json", {"title": title, "members": members})
    if messages is not None:
        _write_jsonl(swarm_dir / "board.jsonl", messages)
    if mtime is not None:
        for f in swarm_dir.iterdir():
            if f.is_file():
                os.utime(f, (mtime, mtime))
    return swarm_dir


# --------------------------------------------------------------------------- #
# 1. Antigravity .system_generated/swarm parsing + mentions + states
# --------------------------------------------------------------------------- #
def test_antigravity_swarm_parsing_and_member_states(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))

    cid = "a27ea1a3-d52e-46a9-8607-e5723144745c"
    now = 1_735_000_100.0
    _seed_antigravity_swarm(
        agy_home,
        cid,
        title="Swarm Hive M2",
        plan={
            "goal": {"title": "Ship Hive Visualizer", "line": "Contextual Swarm pane for Build > Code"},
            "tasks": {
                "m2-swarm-be": "Implement read-only swarm_view backend",
                "m2-swarm-fe": "Build SwarmPane Hive SVG visualizer",
                "be-reviewer": "Review backend changes",
                "old-worker": "Finished milestone 1",
            },
            "threads": [
                {
                    "id": "backend",
                    "title": "Backend API",
                    "goal": "Serve /swarm safely",
                    "tasks": ["m2-swarm-be", "be-reviewer"],
                },
                {
                    "id": "frontend",
                    "title": "Hive UI",
                    "goal": "Render honeycomb",
                    "tasks": ["m2-swarm-fe"],
                },
            ],
        },
        members={
            "coordinator": {
                "conversation_id": "conv-coord",
                "role": "coordinator",
                "phase": "RUNNING",
                "desired_state": "RUNNING",
                "wake_mode": "mentions",
                "killed": False,
                "applied_model": "gemini-4-neon-xhigh",
                "last_read_seq": 3,
            },
            "m2-swarm-be": {
                "conversation_id": "conv-be",
                "role": "worker",
                "phase": "RUNNING",
                "desired_state": "RUNNING",
                "wake_mode": "working",
                "killed": False,
                "model": "gemini-4-neon-xhigh",
                "last_read_seq": 3,
            },
            "m2-swarm-fe": {
                "conversation_id": "conv-fe",
                "role": "worker",
                "phase": "RUNNING",
                "desired_state": "RUNNING",
                "wake_mode": "mentions",
                "killed": False,
                "model": "gemini-4-neon-xhigh",
                "last_read_seq": 3,
            },
            "be-reviewer": {
                "conversation_id": "conv-rev",
                "role": "worker",
                "phase": "STOPPED",
                "desired_state": "STOPPED",
                "wake_mode": "mentions",
                "killed": False,
                "model": "gemini-4-neon-xhigh",
                "last_read_seq": 1,
            },
            "old-worker": {
                # Killed member whose wake_mode was still "working" (real Antigravity shape).
                "conversation_id": "conv-old",
                "role": "worker",
                "phase": "KILLED",
                "desired_state": "KILLED",
                "wake_mode": "working",
                "killed": True,
                "model": "gemini-4-neon-xhigh",
                "last_read_seq": 1,
            },
        },
        messages=[
            {
                "seq": 1,
                "agent": "coordinator",
                "text": "Kickoff **@m2-swarm-be** and (@m2-swarm-fe) — ignore email dev@example.com and dupe @M2-SWARM-BE",
                "time": "2026-12-24 14:21:21",
                "kind": "brief",
            },
            {
                "seq": 2,
                "agent": "m2-swarm-fe",
                "text": "@coordinator [done] SwarmPane ready for review.",
                "time": "2026-12-24 14:25:00",
            },
            {
                "seq": 3,
                "agent": "m2-swarm-be",
                "text": "Working on swarm_view.py; will ping @be-reviewer next.",
                "time": "2026-12-24 14:26:10",
            },
        ],
        mtime=now - 30.0,
    )

    row = SimpleNamespace(id="app_test1", harness="antigravity", harness_session_id=cid)
    snap = SW.read_swarm(home, row, clock=lambda: now)

    assert snap["active"] is True
    assert snap["source"] == "antigravity"
    assert snap["title"] == "Swarm Hive M2"
    assert snap["live"] is True
    assert snap["goal"] == {"title": "Ship Hive Visualizer", "line": "Contextual Swarm pane for Build > Code"}
    assert snap["threads"] == [
        {"id": "backend", "title": "Backend API", "goal": "Serve /swarm safely", "tasks": ["m2-swarm-be", "be-reviewer"]},
        {"id": "frontend", "title": "Hive UI", "goal": "Render honeycomb", "tasks": ["m2-swarm-fe"]},
    ]
    assert snap["head"] == 3
    assert snap["truncated"] is False
    assert snap["updated_at"] == pytest.approx(now - 30.0, abs=2.0)

    # Messages: mentions extracted case-insensitively, deduplicated, preserving order; emails ignored.
    assert [m["seq"] for m in snap["messages"]] == [1, 2, 3]
    assert snap["messages"][0]["mentions"] == ["m2-swarm-be", "m2-swarm-fe"]
    assert snap["messages"][0]["done"] is False
    assert snap["messages"][1]["mentions"] == ["coordinator"]
    assert snap["messages"][1]["done"] is True
    assert snap["messages"][2]["mentions"] == ["be-reviewer"]

    # Members: coordinator first, exact states, never exposing conversation_id.
    assert snap["members"][0]["name"] == "coordinator"
    by_name = {m["name"]: m for m in snap["members"]}
    assert "conversation_id" not in by_name["coordinator"]
    assert by_name["coordinator"]["role"] == "coordinator"
    assert by_name["coordinator"]["harness"] == "antigravity"
    assert by_name["coordinator"]["state"] == "waiting"
    assert by_name["coordinator"]["last_post_seq"] == 1
    assert by_name["coordinator"]["last_post_time"] == "2026-12-24 14:21:21"

    assert by_name["m2-swarm-be"]["state"] == "working"
    assert by_name["m2-swarm-be"]["task"] == "Implement read-only swarm_view backend"
    assert by_name["m2-swarm-be"]["last_post_seq"] == 3

    assert by_name["m2-swarm-fe"]["state"] == "done"
    assert by_name["m2-swarm-fe"]["killed"] is False
    assert by_name["m2-swarm-fe"]["last_post_seq"] == 2

    assert by_name["be-reviewer"]["state"] == "stopped"
    assert by_name["old-worker"]["state"] == "killed"
    assert by_name["old-worker"]["killed"] is True


def test_parked_antigravity_entry_in_tool_sessions_resolves_swarm(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))

    sid = "app_switched"
    cid = "parked-agy-session-1234"
    _seed_antigravity_swarm(
        agy_home,
        cid,
        title="Parked Antigravity Swarm",
        members={"coordinator": {"role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions", "killed": False}},
        messages=[{"seq": 1, "agent": "coordinator", "text": "Hello from parked swarm", "time": "2026-12-24 12:00:00"}],
    )
    # Write tool_sessions.json under the real tool_switch lock.
    with TS._LOCK:
        TS._write(
            home,
            sid,
            {
                "n": 1,
                "parked": {
                    "antigravity": {
                        "hid": cid,
                        "account": "",
                        "account_json": "",
                        "model": "",
                        "effort": "",
                        "mode": "own",
                        "at": "2026-12-24T12:05:00Z",
                    }
                },
                "pending": None,
                "last": None,
                "anchor": "",
                "unproven": "",
            },
        )

    # Row is now on claude-code, not antigravity — parked entry still resolves!
    row = SimpleNamespace(id=sid, harness="claude-code", harness_session_id="claude-other-9999")
    assert SW.has_swarm(home, row) is True
    snap = SW.read_swarm(home, row)
    assert snap["active"] is True
    assert snap["source"] == "antigravity"
    assert snap["title"] == "Parked Antigravity Swarm"
    assert snap["head"] == 1


# --------------------------------------------------------------------------- #
# 2. Iron Jarvis hosted/<sid>/swarm team dir parsing & precedence
# --------------------------------------------------------------------------- #
def test_iron_jarvis_team_dir_parsing_and_priority_over_antigravity(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))

    sid = "app_team_01"
    cid = "agy-fallback-5678"
    now = 1_735_001_000.0

    # Seed BOTH team dir and Antigravity dir to verify team dir takes precedence.
    _seed_antigravity_swarm(
        agy_home,
        cid,
        title="Should Not Win",
        messages=[{"seq": 1, "agent": "coordinator", "text": "from agy", "time": "2026-12-24 10:00:00"}],
    )
    _seed_team_swarm(
        home,
        sid,
        title="M3 Multi-Harness Team",
        plan={
            "goal": {"title": "Cross-harness feature", "line": "Claude + Codex + Pi together"},
            "threads": [{"id": "core", "title": "Core", "goal": "Build", "tasks": ["claude-be", "codex-qa", "pi-local"]}],
        },
        members=[
            {
                "name": "coordinator",
                "role": "coordinator",
                "harness": "antigravity",
                "model": "gemini-4-neon",
                "state": "waiting",
                "killed": False,
                "task": "Orchestrate squad",
                "last_read_seq": 2,
            },
            {
                "name": "claude-be",
                "role": "worker",
                "harness": "claude-code",
                "model": "claude-sonnet-4-6",
                "state": "working",
                "killed": False,
                "task": "Write API routes",
                "last_read_seq": 2,
            },
            {
                "name": "codex-qa",
                "role": "worker",
                "harness": "codex",
                "model": "gpt-5.4",
                "state": "done",
                "killed": False,
                "task": "Verify edge cases",
                "last_read_seq": 2,
            },
            {
                "name": "pi-local",
                "role": "worker",
                "harness": "pi",
                "model": "qwen3-coder",
                "state": "waiting",
                "killed": False,
                "task": "Run local checks",
                "last_read_seq": 1,
            },
            {
                "name": "custom-tool",
                "role": "worker",
                "harness": "not-a-known-harness",
                "model": "x",
                "state": "stopped",
                "killed": False,
            },
        ],
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "@claude-be @codex-qa start", "time": "2026-12-24 15:00:00"},
            {"seq": 2, "agent": "codex-qa", "text": "@coordinator [DONE] suite green", "time": "2026-12-24 15:02:00"},
        ],
        mtime=now - 10.0,
    )

    row = SimpleNamespace(id=sid, harness="antigravity", harness_session_id=cid)
    snap = SW.read_swarm(home, row, clock=lambda: now)
    assert snap["active"] is True
    assert snap["source"] == "team"
    assert snap["title"] == "M3 Multi-Harness Team"
    assert snap["live"] is True
    by_name = {m["name"]: m for m in snap["members"]}
    assert by_name["claude-be"]["harness"] == "claude-code"
    assert by_name["claude-be"]["state"] == "working"
    assert by_name["codex-qa"]["harness"] == "codex"
    assert by_name["codex-qa"]["state"] == "done"
    assert by_name["pi-local"]["harness"] == "pi"
    assert by_name["custom-tool"]["harness"] == ""


# --------------------------------------------------------------------------- #
# 3. ?after= incremental tailing
# --------------------------------------------------------------------------- #
def test_after_incremental_tailing_preserves_full_metadata(tmp_path):
    home = tmp_path / "ij-home"
    sid = "app_inc"
    now = 1_735_002_000.0
    _seed_team_swarm(
        home,
        sid,
        title="Incremental Board",
        plan={
            "goal": {"title": "Goal A", "line": "Line A"},
            "threads": [{"id": "t1", "title": "Thread 1", "goal": "G1", "tasks": ["w1"]}],
        },
        members={
            "coordinator": {"role": "coordinator", "state": "waiting", "killed": False, "last_read_seq": 4},
            "w1": {"role": "worker", "harness": "codex", "state": "working", "killed": False, "last_read_seq": 4},
        },
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "@w1 step 1", "time": "2026-12-24 10:00:01"},
            {"seq": 2, "agent": "w1", "text": "progress 2", "time": "2026-12-24 10:00:02"},
            {"seq": 3, "agent": "w1", "text": "progress 3", "time": "2026-12-24 10:00:03"},
            {"seq": 4, "agent": "coordinator", "text": "@w1 ack 4", "time": "2026-12-24 10:00:04"},
        ],
        mtime=now - 5.0,
    )
    row = SimpleNamespace(id=sid, harness="codex", harness_session_id="")

    snap = SW.read_swarm(home, row, after=2, clock=lambda: now)
    assert [m["seq"] for m in snap["messages"]] == [3, 4]
    assert snap["head"] == 4
    assert snap["title"] == "Incremental Board"
    assert snap["goal"] == {"title": "Goal A", "line": "Line A"}
    assert len(snap["threads"]) == 1
    by_name = {m["name"]: m for m in snap["members"]}
    assert by_name["w1"]["last_post_seq"] == 3
    assert by_name["coordinator"]["last_post_seq"] == 4

    # At head -> messages is [], metadata still intact.
    at_head = SW.read_swarm(home, row, after=4, clock=lambda: now)
    assert at_head["messages"] == []
    assert at_head["head"] == 4
    assert at_head["active"] is True
    assert len(at_head["members"]) == 2


# --------------------------------------------------------------------------- #
# 4. Secret redaction across EVERY free-text field (no real-shaped literals!)
# --------------------------------------------------------------------------- #
def test_secret_redaction_masks_every_text_field(tmp_path):
    home = tmp_path / "ij-home"
    sid = "app_redact"
    # Synthetic non-credential-shaped values + runtime-concatenated prefix so no
    # literal in this tracked file looks like a real secret.
    bearer_secret = "demo-bearer-val-99887766"
    api_val = "synthetic-api-val-5544"
    url_pass = "synthetic-url-pass-3322"
    prefixed_secret = "sk" + "-ant-" + "synthetic0123456789"

    _seed_team_swarm(
        home,
        sid,
        title=f"Swarm Authorization: Bearer {bearer_secret}",
        plan={
            "goal": {
                "title": f"Goal api_key={api_val}",
                "line": f"Line https://alice:{url_pass}@example.com/repo",
            },
            "tasks": {
                "w1": f"Task with password={api_val}",
            },
            "threads": [
                {
                    "id": "sec",
                    "title": f"Thread token={api_val}",
                    "goal": f"Use {prefixed_secret} safely",
                    "tasks": ["w1"],
                }
            ],
        },
        members={
            "w1": {"role": "worker", "state": "waiting", "killed": False, "model": f"m password={api_val}"},
        },
        messages=[
            {
                "seq": 1,
                "agent": "w1",
                "text": (
                    f"Sent Authorization: Bearer {bearer_secret} and api_key={api_val} "
                    f"and https://alice:{url_pass}@example.com/db and {prefixed_secret}"
                ),
                "time": "2026-12-24 11:00:00",
            }
        ],
    )
    row = SimpleNamespace(id=sid, harness="claude-code", harness_session_id="")
    snap = SW.read_swarm(home, row)
    dumped = json.dumps(snap)

    for leaked in (bearer_secret, api_val, url_pass, prefixed_secret):
        assert leaked not in dumped, f"secret value leaked into swarm response: {leaked}"
    assert "***" in snap["title"]
    assert "***" in snap["goal"]["title"]
    assert "***" in snap["goal"]["line"]
    assert "***" in snap["threads"][0]["title"]
    assert "***" in snap["threads"][0]["goal"]
    assert "***" in snap["members"][0]["task"]
    assert "***" in snap["messages"][0]["text"]


# --------------------------------------------------------------------------- #
# 5. Path-traversal rejection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "abc",  # too short (< 4)
        "a" * 129,  # too long (> 128)
        "..",
        "../escape",
        "..\\escape",
        "nested/path",
        "nested\\path",
        "has space",
        "dot.in.name",
        "null\x00byte",
    ],
)
def test_path_traversal_and_invalid_tool_session_ids_rejected(tmp_path, monkeypatch, bad_id):
    assert SW.is_safe_tool_session_id(bad_id) is False

    home = tmp_path / "ij-home"
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))

    # Plant a decoy swarm directory at agy_home/escape/.system_generated/swarm
    # that "../escape" would reach if traversal were not blocked.
    decoy = agy_home / "escape" / ".system_generated" / "swarm"
    decoy.mkdir(parents=True, exist_ok=True)
    _write_json(decoy / "swarm.json", {"version": 1, "title": "DECOY"})

    row = SimpleNamespace(id="app_trav", harness="antigravity", harness_session_id=bad_id)
    assert SW.has_swarm(home, row) is False
    snap = SW.read_swarm(home, row)
    assert snap == SW.empty_snapshot()

    # Also reject poisoned parked entry in tool_sessions.json.
    with TS._LOCK:
        TS._write(
            home,
            "app_trav_parked",
            {"n": 1, "parked": {"antigravity": {"hid": bad_id}}, "pending": None, "last": None, "anchor": "", "unproven": ""},
        )
    row_parked = SimpleNamespace(id="app_trav_parked", harness="codex", harness_session_id="")
    assert SW.has_swarm(home, row_parked) is False
    assert SW.read_swarm(home, row_parked) == SW.empty_snapshot()


# --------------------------------------------------------------------------- #
# 6. Partial / corrupt JSONL & JSON resilience + bounded tail truncation
# --------------------------------------------------------------------------- #
def test_corrupt_and_partial_files_degrade_gracefully(tmp_path):
    home = tmp_path / "ij-home"
    sid = "app_corrupt"
    swarm_dir = home / "hosted" / sid / "swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)

    # Corrupt metadata files (e.g. mid-write) + mixed good/bad board.jsonl lines.
    (swarm_dir / "swarm.json").write_text("{not valid json", encoding="utf-8", newline="\n")
    (swarm_dir / "plan.json").write_text("[]", encoding="utf-8", newline="\n")
    (swarm_dir / "members.json").write_text('{"title": "Half', encoding="utf-8", newline="\n")
    _write_jsonl(
        swarm_dir / "board.jsonl",
        [
            "",
            '{"seq": 1, "agent": "coordinator", "text": "valid first", "time": "2026-12-24 10:00:00"}',
            '{"seq": true, "agent": "bad", "text": "bool seq ignored"}',
            '{"seq": -3, "agent": "bad", "text": "negative seq ignored"}',
            '["not", "a", "dict"]',
            '{"seq": 2, "agent": "worker-a", "text": "truncated mid-write',
            '{"seq": 3, "agent": "worker-a", "text": "@coordinator [done] recovered", "time": "2026-12-24 10:01:00"}',
        ],
    )

    row = SimpleNamespace(id=sid, harness="claude-code", harness_session_id="")
    snap = SW.read_swarm(home, row)
    assert snap["active"] is True
    assert snap["source"] == "team"
    assert snap["goal"] is None
    assert snap["threads"] == []
    assert [m["seq"] for m in snap["messages"]] == [1, 3]
    assert snap["head"] == 3
    # Members synthesized cleanly from valid board messages even though members.json was corrupt.
    by_name = {m["name"]: m for m in snap["members"]}
    assert set(by_name) == {"coordinator", "worker-a"}
    assert by_name["worker-a"]["state"] == "done"


def test_bounded_board_tail_truncates_by_bytes_and_message_count(tmp_path):
    home = tmp_path / "ij-home"
    sid_bytes = "app_cap_bytes"
    lines = [
        {"seq": i, "agent": "worker-a", "text": f"msg-{i} " + ("x" * 200), "time": "2026-12-24 10:00:00"}
        for i in range(1, 31)
    ]
    _seed_team_swarm(home, sid_bytes, messages=lines)
    row_b = SimpleNamespace(id=sid_bytes, harness="claude-code", harness_session_id="")

    snap_b = SW.read_swarm(home, row_b, max_bytes=1200, max_messages=500)
    assert snap_b["truncated"] is True
    assert snap_b["head"] == 30
    assert 0 < len(snap_b["messages"]) < 30
    assert snap_b["messages"][-1]["seq"] == 30

    # Message-count cap.
    sid_cnt = "app_cap_cnt"
    _seed_team_swarm(
        home,
        sid_cnt,
        messages=[{"seq": i, "agent": "worker-a", "text": f"m{i}", "time": "2026-12-24 10:00:00"} for i in range(1, 16)],
    )
    row_c = SimpleNamespace(id=sid_cnt, harness="claude-code", harness_session_id="")
    snap_c = SW.read_swarm(home, row_c, max_bytes=512 * 1024, max_messages=5)
    assert snap_c["truncated"] is True
    assert snap_c["head"] == 15
    assert [m["seq"] for m in snap_c["messages"]] == [11, 12, 13, 14, 15]


# --------------------------------------------------------------------------- #
# 7. Deterministic live computation with injected clock & mtime
# --------------------------------------------------------------------------- #
def test_live_computation_rules_with_injected_clock(tmp_path):
    home = tmp_path / "ij-home"
    now = 1_735_100_000.0

    # (a) Non-killed worker working -> live=True even when mtime is 1 hour old and coordinator posted [done].
    sid_a = "app_live_a"
    _seed_team_swarm(
        home,
        sid_a,
        members={"worker-a": {"role": "worker", "state": "working", "killed": False}},
        messages=[{"seq": 1, "agent": "coordinator", "text": "[done] old closeout", "time": "2026-12-24 09:00:00"}],
        mtime=now - 3600.0,
    )
    assert SW.read_swarm(home, SimpleNamespace(id=sid_a, harness="pi", harness_session_id=""), clock=lambda: now)["live"] is True

    # (b) Only monitor working + stale mtime -> live=False.
    sid_b = "app_live_b"
    _seed_team_swarm(
        home,
        sid_b,
        members={
            "monitor": {"role": "worker", "state": "working", "killed": False},
            "worker-a": {"role": "worker", "state": "waiting", "killed": False},
        },
        messages=[{"seq": 1, "agent": "coordinator", "text": "running", "time": "2026-12-24 09:00:00"}],
        mtime=now - SW.LIVE_RECENT_S - 5.0,
    )
    assert SW.read_swarm(home, SimpleNamespace(id=sid_b, harness="pi", harness_session_id=""), clock=lambda: now)["live"] is False

    # (c) No one working, no coordinator [done], recent mtime (< 10 min) -> live=True.
    sid_c = "app_live_c"
    _seed_team_swarm(
        home,
        sid_c,
        members={"coordinator": {"role": "coordinator", "state": "waiting", "killed": False}},
        messages=[{"seq": 1, "agent": "coordinator", "text": "assigned work", "time": "2026-12-24 10:00:00"}],
        mtime=now - 120.0,
    )
    assert SW.read_swarm(home, SimpleNamespace(id=sid_c, harness="pi", harness_session_id=""), clock=lambda: now)["live"] is True

    # (d) Coordinator posted [done] closeout, recent mtime (< 10 min), nobody working -> live=False.
    sid_d = "app_live_d"
    _seed_team_swarm(
        home,
        sid_d,
        members={
            "coordinator": {"role": "coordinator", "state": "waiting", "killed": False},
            "monitor": {"role": "worker", "state": "working", "killed": False},
        },
        messages=[{"seq": 1, "agent": "coordinator", "text": "[done] all milestones shipped", "time": "2026-12-24 10:00:00"}],
        mtime=now - 30.0,
    )
    assert SW.read_swarm(home, SimpleNamespace(id=sid_d, harness="pi", harness_session_id=""), clock=lambda: now)["live"] is False

    # (e) Coordinator posted [done] earlier, then reopened with a newer non-done post + recent mtime -> live=True.
    sid_e = "app_live_e"
    _seed_team_swarm(
        home,
        sid_e,
        members={"coordinator": {"role": "coordinator", "state": "waiting", "killed": False}},
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "[done] M1 complete", "time": "2026-12-24 09:00:00"},
            {"seq": 2, "agent": "coordinator", "text": "@w2 start M2", "time": "2026-12-24 10:00:00"},
        ],
        mtime=now - 20.0,
    )
    assert SW.read_swarm(home, SimpleNamespace(id=sid_e, harness="pi", harness_session_id=""), clock=lambda: now)["live"] is True


# --------------------------------------------------------------------------- #
# 8. HOME_ENV isolation
# --------------------------------------------------------------------------- #
def test_home_env_isolation_never_reads_real_gemini_and_falls_back_when_unset(tmp_path, monkeypatch):
    fake_user_home = tmp_path / "fake-user-home"
    override_home = tmp_path / "override-agy"
    home = tmp_path / "ij-home"
    cid = "iso-session-4242"

    # Put a swarm in <fake_user_home>/.gemini/antigravity (NOT in override_home).
    gemini_agy = fake_user_home / ".gemini" / "antigravity"
    _seed_antigravity_swarm(
        gemini_agy,
        cid,
        title="From Default Gemini",
        members={"coordinator": {"role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions", "killed": False}},
        messages=[{"seq": 1, "agent": "coordinator", "text": "hello", "time": "2026-12-24 10:00:00"}],
    )

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_user_home))
    row = SimpleNamespace(id="app_iso", harness="antigravity", harness_session_id=cid)

    # With HOME_ENV set to override_home: MUST NOT see fake_user_home/.gemini/antigravity.
    monkeypatch.setenv(AG.HOME_ENV, str(override_home))
    assert SW.antigravity_homes() == [override_home]
    assert SW.has_swarm(home, row) is False
    assert SW.read_swarm(home, row)["active"] is False

    # With HOME_ENV unset: checks antigravity-cli first, then antigravity.
    monkeypatch.delenv(AG.HOME_ENV, raising=False)
    assert SW.antigravity_homes() == [
        fake_user_home / ".gemini" / "antigravity-cli",
        fake_user_home / ".gemini" / "antigravity",
    ]
    assert SW.has_swarm(home, row) is True
    snap = SW.read_swarm(home, row)
    assert snap["active"] is True
    assert snap["title"] == "From Default Gemini"

    # When antigravity-cli also has a swarm for the same cid, antigravity-cli wins.
    _seed_antigravity_swarm(
        fake_user_home / ".gemini" / "antigravity-cli",
        cid,
        title="From CLI First",
        members={"coordinator": {"role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions", "killed": False}},
        messages=[{"seq": 1, "agent": "coordinator", "text": "cli", "time": "2026-12-24 10:00:00"}],
    )
    assert SW.read_swarm(home, row)["title"] == "From CLI First"


def test_empty_swarm_directory_without_recognized_files_is_inactive(tmp_path):
    home = tmp_path / "ij-home"
    sid = "app_empty_dir"
    (home / "hosted" / sid / "swarm").mkdir(parents=True, exist_ok=True)
    row = SimpleNamespace(id=sid, harness="claude-code", harness_session_id="")
    assert SW.has_swarm(home, row) is False
    assert SW.read_swarm(home, row) == SW.empty_snapshot()


# --------------------------------------------------------------------------- #
# 8b. Round-1 review hardening: multi-round [done] re-activation, Windows
#     PermissionError retry, npm/URL mentions, duplicate seq, and sid="." guard
# --------------------------------------------------------------------------- #
def test_multi_round_done_reactivation_transitions_back_to_waiting_then_done(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))
    cid = "multi-round-agy-1234"
    now = 1_735_200_000.0

    members = {
        "coordinator": {"role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
        "be-reviewer": {"role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
        "m2-swarm-be": {"role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
    }
    row = SimpleNamespace(id="app_multi", harness="antigravity", harness_session_id=cid)

    # Round 1: m2-swarm-be posts [done], then be-reviewer explicitly @mentions m2-swarm-be with fixes.
    _seed_antigravity_swarm(
        agy_home,
        cid,
        title="Multi-round Swarm",
        members=members,
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "@m2-swarm-be build M2", "time": "2026-12-24 14:00:00"},
            {"seq": 2, "agent": "m2-swarm-be", "text": "@be-reviewer [done] round 1 ready", "time": "2026-12-24 14:10:00"},
            {"seq": 3, "agent": "be-reviewer", "text": "@m2-swarm-be please fix 3 defects", "time": "2026-12-24 14:15:00"},
        ],
        mtime=now - 5.0,
    )
    snap1 = SW.read_swarm(home, row, clock=lambda: now)
    by1 = {m["name"]: m for m in snap1["members"]}
    assert by1["m2-swarm-be"]["state"] == "waiting", "re-mentioned worker must not stay stuck in done"

    # Round 2: m2-swarm-be posts a newer [done]; @all broadcast afterwards leaves them done.
    _seed_antigravity_swarm(
        agy_home,
        cid,
        title="Multi-round Swarm",
        members=members,
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "@m2-swarm-be build M2", "time": "2026-12-24 14:00:00"},
            {"seq": 2, "agent": "m2-swarm-be", "text": "@be-reviewer [done] round 1 ready", "time": "2026-12-24 14:10:00"},
            {"seq": 3, "agent": "be-reviewer", "text": "@m2-swarm-be please fix 3 defects", "time": "2026-12-24 14:15:00"},
            {"seq": 4, "agent": "m2-swarm-be", "text": "@be-reviewer [done] all 3 fixed", "time": "2026-12-24 14:20:00"},
            {"seq": 5, "agent": "coordinator", "text": "@all status update", "time": "2026-12-24 14:21:00"},
        ],
        mtime=now - 2.0,
    )
    snap2 = SW.read_swarm(home, row, clock=lambda: now)
    by2 = {m["name"]: m for m in snap2["members"]}
    assert by2["m2-swarm-be"]["state"] == "done"


def test_transient_permission_error_retries_json_and_board_reads(tmp_path, monkeypatch):
    import builtins

    swarm_dir = tmp_path / "swarm"
    swarm_dir.mkdir()
    members_file = swarm_dir / "members.json"
    board_file = swarm_dir / "board.jsonl"
    _write_json(members_file, {"title": "Live Swarm", "members": {"w1": {"role": "worker", "state": "working"}}})
    _write_jsonl(board_file, [{"seq": 1, "agent": "w1", "text": "hello", "time": "2026-12-24 14:00:00"}])

    # Avoid real sleep while exercising the exact retry path.
    pauses: list[float] = []
    monkeypatch.setattr(SW.time, "sleep", lambda s: pauses.append(s))

    real_open = builtins.open
    attempts: dict[str, int] = {}

    def flaky_open(file, *args, **kwargs):
        key = str(file)
        if key in (str(members_file), str(board_file)):
            attempts[key] = attempts.get(key, 0) + 1
            if attempts[key] == 1:
                raise PermissionError(13, "Access is denied during os.replace")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    snap = SW.read_swarm_dir(swarm_dir, source="team")
    assert snap["active"] is True
    assert snap["title"] == "Live Swarm"
    assert [m["seq"] for m in snap["messages"]] == [1]
    assert attempts[str(members_file)] == 2
    assert attempts[str(board_file)] == 2
    assert len(pauses) == 2


def test_mentions_ignore_scoped_npm_and_url_handles_and_dedupes_seq_and_rejects_dot_sid(tmp_path):
    # 3a: scoped npm package + URL handle + email ignored; real mentions kept.
    text = (
        "Install npm:@scope/pkg from https://example.com/@handle or email user@example.com "
        "then ping **@be-reviewer** and (@worker-a)."
    )
    assert SW.extract_mentions(text) == ["be-reviewer", "worker-a"]

    # 3b: duplicate seq entries deduplicated (latest wins) + sid="." / "\x00" rejected.
    home = tmp_path / "ij-home"
    sid = "app_dedupe"
    _seed_team_swarm(
        home,
        sid,
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "first version", "time": "2026-12-24 14:00:00"},
            {"seq": 2, "agent": "worker-a", "text": "step 2", "time": "2026-12-24 14:01:00"},
            {"seq": 1, "agent": "coordinator", "text": "updated version", "time": "2026-12-24 14:00:05"},
        ],
    )
    snap = SW.read_swarm(home, SimpleNamespace(id=sid, harness="codex", harness_session_id=""))
    assert [m["seq"] for m in snap["messages"]] == [1, 2]
    assert snap["messages"][0]["text"] == "updated version"

    # Plant a decoy swarm dir directly at <home>/hosted/swarm that sid="." would reach.
    decoy = home / "hosted" / "swarm"
    decoy.mkdir(parents=True, exist_ok=True)
    _write_json(decoy / "swarm.json", {"version": 1, "title": "DOT_DECOY"})
    for bad_sid in (".", "..", "a\x00b"):
        row_bad = SimpleNamespace(id=bad_sid, harness="codex", harness_session_id="")
        assert SW.has_swarm(home, row_bad) is False
        assert SW.read_swarm(home, row_bad) == SW.empty_snapshot()


# --------------------------------------------------------------------------- #
# 9. HTTP routes + has_swarm on session view + list_sessions never stats swarm
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_swarm_route_and_session_view_has_swarm(tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    agy_home = tmp_path / "agy-home"
    monkeypatch.setenv(AG.HOME_ENV, str(agy_home))

    app = create_app(str(home))
    engine = app.state.platform.engine

    plain_row = store.create(engine, harness="claude-code", folder=str(work), title="Plain")
    agy_cid = "route-agy-uuid-9999"
    agy_row = store.create(
        engine,
        harness="antigravity",
        folder=str(work),
        title="Agy Swarm",
        harness_session_id=agy_cid,
    )
    _seed_antigravity_swarm(
        agy_home,
        agy_cid,
        title="Route Test Swarm",
        plan={"goal": {"title": "Ship M2", "line": "Clean API"}, "threads": []},
        members={
            "coordinator": {"role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
            "worker-a": {"role": "worker", "phase": "RUNNING", "wake_mode": "working", "killed": False},
        },
        messages=[
            {"seq": 1, "agent": "coordinator", "text": "@worker-a go", "time": "2026-12-24 14:00:00"},
            {"seq": 2, "agent": "worker-a", "text": "working", "time": "2026-12-24 14:01:00"},
        ],
    )

    async with client(app) as c:
        # Unknown session -> 404.
        r404 = await c.get("/build/app/sessions/no-such-session/swarm")
        assert r404.status_code == 404

        # Plain session -> inactive snapshot + has_swarm=False on session view.
        r_plain = await c.get(f"/build/app/sessions/{plain_row.id}/swarm")
        assert r_plain.status_code == 200
        assert r_plain.json() == SW.empty_snapshot()

        v_plain = (await c.get(f"/build/app/sessions/{plain_row.id}")).json()
        assert v_plain["session"]["has_swarm"] is False
        assert v_plain["has_swarm"] is False

        # Antigravity session with swarm -> active snapshot + ?after= + has_swarm=True.
        r_sw = await c.get(f"/build/app/sessions/{agy_row.id}/swarm")
        assert r_sw.status_code == 200
        body = r_sw.json()
        assert body["active"] is True
        assert body["source"] == "antigravity"
        assert body["title"] == "Route Test Swarm"
        assert body["head"] == 2
        assert [m["seq"] for m in body["messages"]] == [1, 2]

        r_inc = await c.get(f"/build/app/sessions/{agy_row.id}/swarm?after=1")
        assert r_inc.status_code == 200
        inc_body = r_inc.json()
        assert [m["seq"] for m in inc_body["messages"]] == [2]
        assert inc_body["head"] == 2
        assert len(inc_body["members"]) == 2

        v_agy = (await c.get(f"/build/app/sessions/{agy_row.id}")).json()
        assert v_agy["session"]["has_swarm"] is True
        assert v_agy["has_swarm"] is True

        # list_sessions() MUST NOT call swarm_view.has_swarm (zero disk stats added to listing).
        calls: list[str] = []
        monkeypatch.setattr(SW, "has_swarm", lambda *a, **k: calls.append("called") or True)
        listed = await c.get("/build/app/sessions")
        assert listed.status_code == 200
        assert len(listed.json()["sessions"]) == 2
        assert calls == [], "list_sessions() must never stat swarm directories"

        # Swarm disk reads MUST run off the asyncio event loop (asyncio.to_thread).
        import threading

        loop_tid = threading.get_ident()
        seen_tids: list[int] = []
        real_read = SW.read_swarm

        def spy_read(*args, **kwargs):
            seen_tids.append(threading.get_ident())
            return real_read(*args, **kwargs)

        monkeypatch.setattr(SW, "read_swarm", spy_read)
        r_off = await c.get(f"/build/app/sessions/{agy_row.id}/swarm")
        assert r_off.status_code == 200
        assert seen_tids and all(tid != loop_tid for tid in seen_tids), (
            "read_swarm must run off the event loop via asyncio.to_thread"
        )
