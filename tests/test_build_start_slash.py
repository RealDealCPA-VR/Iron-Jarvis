"""The "/" menu of Chat › Code's NEW-SESSION box, before any session exists.

THE USER: "The native harness does not allow for / skill invocation and it
should be there at the beginning and at any point in development." A
session's box lists its folder's skills and Claude Code's commands through
``/build/sessions/{id}/skills`` and ``/commands``; the new-session box has no
session yet, so ``GET /build/start/slash?folder=`` lists the SAME rows for
the folder chosen there. Pinned here:

* the folder's own skills and its ``.claude/commands`` are listed, with the
  personal commands, and never a command's text;
* no folder, or one a session could not be started in, lists only what needs
  no folder (the personal commands), and nothing is made on disk;
* the rows are the session routes' rows for a session in that folder.

Every test points Claude Code's folder at a scratch ``CLAUDE_CONFIG_DIR``:
the user's real ``~/.claude`` is never read.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from tests.test_build_sessions_v1367 import new_session


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture()
def cc(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "claude-config"
    root.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.delenv("CLAUDE_CODE_PLUGIN_CACHE_DIR", raising=False)
    return root


@pytest.fixture()
def app(tmp_path, cc):
    a = create_app(str(tmp_path / "home"))
    a.state.platform.config.chat_files_root = str(tmp_path / "chat-files")
    return a


@pytest.fixture()
def work(tmp_path, cc) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "app.py").write_text("x = 1\n", encoding="utf-8")
    write(cc / "commands" / "review.md",
          "---\ndescription: Review a file\nargument-hint: [file]\n---\nSECRET-BODY-TEXT $ARGUMENTS\n")
    write(folder / ".claude" / "commands" / "ship.md", "Ship it now.\nANOTHER-SECRET-BODY line two")
    write(folder / ".claude" / "skills" / "tidy-up" / "SKILL.md",
          "---\nname: tidy-up\ndescription: Tidy the folder\n---\nTIDY-SECRET-STEPS")
    return folder


def test_a_chosen_folder_lists_its_skills_and_commands_with_yours(app, work):
    r = TestClient(app).get("/build/start/slash", params={"folder": str(work)})
    assert r.status_code == 200
    body = r.json()
    assert [(c["name"], c["source"], c["argument_hint"]) for c in body["commands"]] == [
        ("review", "personal", "file"), ("ship", "project", ""),
    ]
    assert [(s["name"], s.get("kind")) for s in body["skills"]] == [("tidy-up", "project")]
    assert body["note"] == "" and isinstance(body["commands_note"], str)
    for secret in ("SECRET-BODY-TEXT", "ANOTHER-SECRET-BODY", "TIDY-SECRET-STEPS"):
        assert secret not in r.text


def test_no_folder_or_an_unusable_one_lists_only_what_needs_no_folder(app, work, tmp_path):
    client = TestClient(app)
    for folder in ("", str(tmp_path / "not-there"), "relative/path"):
        body = client.get("/build/start/slash", params={"folder": folder}).json()
        assert [c["name"] for c in body["commands"]] == ["review"], folder
        assert body["skills"] == [], folder
    assert not (tmp_path / "not-there").exists()
    assert not (tmp_path / "chat-files").exists()


def test_the_rows_are_the_session_routes_rows_for_that_folder(app, work):
    client = TestClient(app)
    start = client.get("/build/start/slash", params={"folder": str(work)}).json()
    sid = new_session(app, work)["id"]
    assert client.get(f"/build/sessions/{sid}/commands").json() == {
        "commands": start["commands"], "note": start["commands_note"],
    }
    assert client.get(f"/build/sessions/{sid}/skills").json() == {"skills": start["skills"], "note": start["note"]}
