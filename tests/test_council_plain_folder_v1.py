"""Next leaps 23-d — THE COUNCIL IN A FOLDER THAT IS NOT A REPOSITORY
(``harness/folder_copies``; R5.14 of the build-out plan).

In a plain folder the start card first offers "Make this folder a
repository" (the existing press). Started anyway, every attempt works on a
PLAIN COPY (``<home>/workspaces/council/<id>/<n>/``, secret-looking files and
dependency folders left out, each file's hash kept); Keep copies the kept
attempt's changed, new and removed files into the folder — refused with
nothing written when any of them changed there since the copies were made —
after copying every file it replaces or removes to ``<home>/trash/<stamp>/
council/``; Undo Keep puts every file back byte for byte while each is still
exactly as Keep left it; Discard all moves the copies to the trash.

Driven through the REAL app factory and routes (Chat › Code's council and
attempts routes, Build › Code's council routes), the REAL attempts driver,
the real check runner and the scripted models of the v1.397.0 test. The
coding tools are STAND-INS (they write and remove files in their session's
folder) — no test here starts a real Claude Code or Codex.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import folder_copies as FC
from iron_jarvis.harness import sessions as S
from tests.test_build_accounts_v1368 import enable, make_fake
from tests.test_build_attempts_v1397 import BUGGY, FIXED, TESTS, WRONG, World, failing_script, new_session, wire_models
from tests.test_build_sessions_v1367 import asgi, messages_of
from tests.test_council_build_code_v1 import StandInHost, card_when_done, codex_session
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    StandInTools,
    _isolated,
    app,
    plan_card,
    post_stream,
    run_council,
    say_yes_to_the_check,
)

TASK = "fix the add function in calc.py so the tests pass"
SEATS = [{"tool": "claude-code"}, {"tool": "codex"}]
#: A stand-in tool's script: path -> new text, or None to remove the file.
SCRIPTS: dict[str, dict[str, "str | None"]] = {
    # Claude Code gets it wrong and adds a note.
    "claude-code": {"calc.py": WRONG, "claude_notes.txt": "claude was here\n"},
    # Codex fixes add(), adds a file in a new folder, removes the old notes,
    # and makes a secret-named file that must never reach the folder.
    "codex": {"calc.py": FIXED, "docs/codex_notes.txt": "codex was here\n", "notes.txt": None,
              ".env.local": "MODE=dev\n"},
}


class Deleting:
    """The stand-in tools' reply, able to remove a file too (None)."""

    async def _work(self, row: Any, turn: Any) -> None:
        if row.harness in self.hang:  # type: ignore[attr-defined]
            await turn.finished.wait()
            return
        await asyncio.sleep(0.05)
        for rel, content in self.scripts.get(row.harness, {}).items():  # type: ignore[attr-defined]
            path = Path(row.folder) / rel
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8", newline="\n")
            turn.events.append({"type": "tool", "kind": "edit", "status": "done", "path": str(path),
                                "turn": turn.id})
        turn.events.append({"type": "text_done", "text": f"{row.harness} did it.", "turn": turn.id})
        turn.events.append({"type": "usage", "input": 120, "output": 30, "turn": turn.id})
        turn.end("completed")


class Tools(Deleting, StandInTools):
    pass


class HostTools(Deleting, StandInHost):
    pass


@pytest.fixture
def fake(tmp_path):
    f = make_fake(tmp_path)
    yield f
    f.stop()


def make_plain(path: Path) -> Path:
    """A folder that is NOT a repository: the code, its test, a note, a
    secret-named file and a dependency folder."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "calc.py").write_bytes(BUGGY)
    (path / "test_calc.py").write_bytes(TESTS)
    (path / "notes.txt").write_bytes(b"old notes\n")
    (path / ".env").write_bytes(b"MODE=prod\n")
    (path / "node_modules" / "left").mkdir(parents=True)
    (path / "node_modules" / "left" / "index.js").write_bytes(b"module.exports = 1;\n")
    return path


def snapshot(folder: Path) -> dict[str, str]:
    """Every file under ``folder`` (all of them, nothing skipped) -> its hash."""
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(folder).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def tools(app, cls=Tools, **kw):
    svc = cls(app, SCRIPTS, **kw)
    app.state.platform.hosted = svc
    return svc


def home_of(app) -> Path:
    return Path(app.state.platform.config.home)


def keep_records(app) -> list[Path]:
    return sorted((home_of(app) / "trash").rglob("keep.json"))


async def council_in(app, folder: Path, turn: str) -> tuple[str, dict, dict]:
    """A Chat › Code session in ``folder``, its start card, and the council
    run to its end: ``(session id, start card, result card)``."""
    view = await new_session(app, folder)
    sid = view["id"]
    status, card = await plan_card(app, sid, seats=SEATS, task=TASK)
    assert status == 200, card
    frames = await run_council(app, sid, card["plan_id"], turn)
    return sid, card, dict(frames)["done"][A.LINE_KEY]


# --------------------------------------------------------------------------- #
# THE PROOF: raced, kept and undone, and the folder's bytes match the start
# --------------------------------------------------------------------------- #


async def test_a_plain_folder_is_raced_kept_and_undone_and_its_bytes_match_the_start(
    app, fake, tmp_path, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    say_yes_to_the_check(app, folder)
    start = snapshot(folder)
    view = await new_session(app, folder)
    sid = view["id"]

    # THE START CARD first offers the existing press, then says how plain
    # copies work if the user starts anyway — nothing made yet.
    status, card = await plan_card(app, sid, seats=SEATS, task=TASK)
    assert status == 200, card
    assert card["plain"] == {"lead": FC.NOT_A_REPO, "offer": FC.MAKE_REPO, "words": FC.PLAIN_WORDS,
                             "folder": str(folder)}
    assert FC.PLAIN_WORDS == ("Each attempt works on a plain copy. Keep copies its changed files into your "
                              "folder, and your replaced files go to the trash first.")
    assert not (home_of(app) / "workspaces" / "council").exists() and svc.created == []
    # The same card in words, for chat's approval card.
    assert FC.PLAIN_WORDS in H.card_words(card)

    frames = await run_council(app, sid, card["plan_id"], "pf-1")
    result = dict(frames)["done"][A.LINE_KEY]
    assert result["council"] is True and result["plain"] is True
    items = {i["tool"]: i for i in result["items"]}
    claude, codex = items["claude-code"], items["codex"]
    copies = [Path(i["copy"]["copy"]) for i in result["items"]]
    council_root = (home_of(app) / "workspaces" / "council").resolve()
    for c in copies:
        assert c.resolve().parent.parent == council_root, c
        # A secret-named file and a dependency folder are never copied.
        assert not (c / ".env").exists() and not (c / "node_modules").exists()
        assert "git" not in next(i for i in result["items"] if Path(i["copy"]["copy"]) == c)
    # The card names what the copies left out.
    left = {x["path"]: x["why"] for x in result["left_out"]}
    assert left[".env"] == "looks like a secret" and "node_modules/" in left
    # Each tool worked in ITS copy, and the same check judged every copy.
    for it in (claude, codex):
        row = __import__("iron_jarvis.hosted.store", fromlist=["get"]).get(app.state.platform.engine, it["session"])
        assert Path(row.folder) == Path(it["copy"]["copy"])
    assert codex["proof"]["tests"] == "passed" and claude["proof"]["tests"] == "failed"
    # The files each changed, by hash (the secret-named one is not one Keep writes).
    assert codex["files"] == ["calc.py", "docs/codex_notes.txt", "notes.txt"]
    assert claude["files"] == ["calc.py", "claude_notes.txt"]
    # The reply line says how Keep works here (no branches).
    assert A.PLAIN_KEEP_LINE in dict(frames)["done"]["reply"]
    # The user's folder is untouched while the attempts work.
    assert snapshot(folder) == start

    # KEEP the second: EXACTLY its changed, new and removed files.
    status, kept = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-1", "attempt": "try2"})
    assert status == 200, kept
    now = snapshot(folder)
    assert (folder / "calc.py").read_text(encoding="utf-8") == FIXED
    assert (folder / "docs" / "codex_notes.txt").read_text(encoding="utf-8") == "codex was here\n"
    assert not (folder / "notes.txt").exists()
    assert not (folder / ".env.local").exists()  # the screen kept it out, and says so
    assert ".env.local (looks like a secret)" in kept["note"]
    changed = {k for k in set(start) | set(now) if start.get(k) != now.get(k)}
    assert changed == {"calc.py", "docs/codex_notes.txt", "notes.txt"}
    assert sorted(kept["written"]) == ["calc.py", "docs/codex_notes.txt"] and kept["removed"] == ["notes.txt"]
    # Every replaced or removed file was copied to the trash FIRST.
    (record,) = keep_records(app)
    trash = record.parent
    assert trash.parent.parent.name == "trash" and trash.name == "council"
    assert (trash / "files" / "calc.py").read_bytes() == BUGGY
    assert (trash / "files" / "notes.txt").read_bytes() == b"old notes\n"
    # Every copy went to the trash; the tool sessions in them were archived.
    assert all(not c.exists() for c in copies)
    assert set(svc.archived) == {claude["session"], codex["session"]}
    line = next(m for m in messages_of(app, sid) if m.get("turnId") == "pf-1" and m.get("role") == "assistant")
    assert line[A.LINE_KEY]["kept"] == "try2" and line[A.LINE_KEY]["plain_keep"]["record"] == str(record)
    assert "Undo Keep puts them back" in line["content"]

    # UNDO KEEP: byte for byte, the folder is as it was at the start.
    status, undone = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-1"})
    assert status == 200, undone
    assert snapshot(folder) == start
    # The folder Keep made for the file it added went too (it is empty).
    assert not (folder / "docs").exists()
    # What Keep had written is in the trash, never deleted.
    put_aside = sorted(p for p in (home_of(app) / "trash").rglob("*")
                       if p.is_file() and "council-undo" in p.parts)
    assert {p.name for p in put_aside} == {"calc.py", "codex_notes.txt"}
    # Undo once only.
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-1"})
    assert status == 409 and body["detail"] == FC.UNDO_DONE_ALREADY
    assert snapshot(folder) == start


async def test_a_file_you_changed_meanwhile_stops_keep_with_nothing_written(app, fake, tmp_path, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    tools(app)
    folder = make_plain(tmp_path / "plain")
    sid, _card, result = await council_in(app, folder, "pf-2")
    # The user edits calc.py after the copies were made.
    (folder / "calc.py").write_bytes(b"def add(a, b):\n    return b + a  # mine\n")
    before = snapshot(folder)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-2", "attempt": "try2"})
    assert status == 409, body
    assert body["detail"] == FC.CHANGED_SINCE.format(names="calc.py")
    # Nothing written, nothing put in the trash, every copy still there.
    assert snapshot(folder) == before and keep_records(app) == []
    assert all(Path(i["copy"]["copy"]).is_dir() for i in result["items"])
    # A file the attempt ADDS that the folder has now is a change too.
    (folder / "calc.py").write_bytes(BUGGY)
    (folder / "docs").mkdir()
    (folder / "docs" / "codex_notes.txt").write_bytes(b"my own notes\n")
    before = snapshot(folder)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-2", "attempt": "try2"})
    assert status == 409 and body["detail"] == FC.CHANGED_SINCE.format(names="docs/codex_notes.txt"), body
    assert snapshot(folder) == before and keep_records(app) == []
    # So is a file it REMOVES that the user changed.
    (folder / "docs" / "codex_notes.txt").unlink()
    (folder / "notes.txt").write_bytes(b"newer notes\n")
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-2", "attempt": "try2"})
    assert status == 409 and body["detail"] == FC.CHANGED_SINCE.format(names="notes.txt"), body
    assert (folder / "notes.txt").read_bytes() == b"newer notes\n" and keep_records(app) == []


async def test_undo_is_refused_with_nothing_changed_once_a_kept_file_changed(app, fake, tmp_path, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    tools(app)
    folder = make_plain(tmp_path / "plain")
    sid, _card, _result = await council_in(app, folder, "pf-3")
    status, kept = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-3", "attempt": "try2"})
    assert status == 200, kept
    (folder / "calc.py").write_bytes(b"def add(a, b):\n    return a + b  # and then mine\n")
    before = snapshot(folder)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-3"})
    assert status == 409 and body["detail"] == FC.UNDO_CHANGED.format(names="calc.py"), body
    assert snapshot(folder) == before
    # A file Keep REMOVED that is back: refused too.
    (folder / "calc.py").write_text(FIXED, encoding="utf-8", newline="\n")
    (folder / "notes.txt").write_bytes(b"made again\n")
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-3"})
    assert status == 409 and body["detail"] == FC.UNDO_CHANGED.format(names="notes.txt"), body
    assert (folder / "notes.txt").read_bytes() == b"made again\n"


async def test_discard_all_moves_every_copy_to_the_trash_and_nothing_of_the_folder_changes(
    app, fake, tmp_path, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    start = snapshot(folder)
    sid, _card, result = await council_in(app, folder, "pf-4")
    copies = [Path(i["copy"]["copy"]) for i in result["items"]]
    status, out = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/discard", {"turn_id": "pf-4"})
    assert status == 200, out
    assert out["words"] == "Discarded the attempts on Claude Code and Codex: their copies are in the trash."
    assert all(not c.exists() for c in copies)
    moved = [Path(i["trash"]) for i in out["attempts"]["items"]]
    assert all(m.is_dir() and m.parent.parent.name == "trash" for m in moved)
    assert (moved[1] / "calc.py").read_text(encoding="utf-8") == FIXED
    assert snapshot(folder) == start
    assert sorted(svc.archived) == sorted(i["session"] for i in result["items"])
    # Nothing is left to keep.
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-4", "attempt": "try2"})
    assert status == 409 and body["detail"] == A.KEEP_GONE


async def test_a_model_seat_works_on_its_plain_copy_too(app, fake, tmp_path, monkeypatch):
    """A Jarvis model seat on a plain copy: its turn runs IN the copy (no git
    facts), its changed files are read by hash, and the same check judges
    it."""
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    tools(app)
    folder = make_plain(tmp_path / "plain")
    say_yes_to_the_check(app, folder)
    view = await new_session(app, folder)
    status, card = await plan_card(app, view["id"], seats=[{"tool": "codex"},
                                                           {"provider": "ollama", "model": "glm-local"}])
    assert status == 200, card
    frames = await run_council(app, view["id"], card["plan_id"], "pf-5")
    items = {i["id"]: i for i in dict(frames)["done"][A.LINE_KEY]["items"]}
    local = items["try2"]
    assert local["provider"] == "ollama" and "git" not in local and local["copy"]["folder"] == str(folder)
    assert local["proof"]["command"] and local["proof"]["tests"] in ("failed", "passed")
    assert (folder / "calc.py").read_bytes() == BUGGY


async def test_a_folder_made_a_repository_after_the_card_is_a_change_and_nothing_starts(
    app, fake, tmp_path, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    status, card = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200 and card["plain"]["folder"] == str(folder)
    # The card's own press: the folder becomes a repository.
    status, made = await asgi(app, "POST", "/build/git/init", {"path": str(folder)})
    assert status == 200 and made["made"] is True, made
    status, raw = await post_stream(app, f"/build/sessions/{view['id']}/council/start",
                                    {"plan_id": card["plan_id"], "turn_id": "pf-6"})
    assert status == 409, raw
    assert json.loads(raw)["detail"] == C.PLAN_CHANGED.format(what=C.COPIES_CHANGED)
    assert svc.created == [] and not (home_of(app) / "workspaces" / "council").exists()
    # The card read again: copies on branches now, no plain line.
    status, card = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200 and "plain" not in card


async def test_typed_try_on_words_in_a_plain_folder_point_to_the_council_and_nothing_starts(
    app, fake, tmp_path, monkeypatch,
):
    """Typed "Try this with …" starts no copies (it is not the council's
    start card), and its refusal is TRUE for this folder: the council's
    chip works here on plain copies, so the sentence points there instead
    of saying only "needs a git folder"."""
    from tests.test_build_sessions_v1367 import open_turn

    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    status, raw = await open_turn(app, view["id"], {"text": "Try this with Claude and Codex: fix calc.py",
                                                    "turn_id": "pf-7"}, timeout=60.0)
    assert status == 409 and json.loads(raw)["detail"] == A.NEEDS_GIT_PLAIN, raw
    assert A.NEEDS_GIT_PLAIN == (
        "Trying on several models by typed words needs a git folder, and this folder is not a git repository. "
        "Pick them with Council… instead: there each attempt works on a plain copy of the folder. "
        "Nothing started.")
    assert not (home_of(app) / "workspaces" / "council").exists()
    # And what it points to is true: the council's start card in this SAME
    # session offers plain copies.
    status, card = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200 and card["plain"]["words"] == FC.PLAIN_WORDS, card
    # Picks a screen sent (not typed) get the git-folder sentence: they came
    # from the chip itself, so "pick them with Council…" would not fit.
    status, raw = await open_turn(app, view["id"], {
        "text": "fix calc.py", "turn_id": "pf-7b",
        "try_on": [{"provider": "codex-cli", "model": "gpt-5.5"}, {"provider": "claude-cli",
                                                                  "model": "claude-sonnet-4-5"}]}, timeout=60.0)
    assert status == 409 and json.loads(raw)["detail"] == A.NEEDS_GIT, raw
    assert not (home_of(app) / "workspaces" / "council").exists() and svc.created == []


async def test_on_a_pc_without_git_nothing_claims_the_folder_is_not_a_repository(
    app, fake, tmp_path, monkeypatch,
):
    """Review 2: without Git the folder may BE a repository Git cannot read
    here. The start card says Git is not installed and offers no press that
    could only fail; typed words and picks say the same."""
    from iron_jarvis.harness import branches as B
    from tests.test_build_sessions_v1367 import open_turn

    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    monkeypatch.setattr(B, "git_path", lambda: None)
    status, card = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200, card
    assert card["plain"] == {"lead": FC.NO_GIT_LEAD, "offer": "", "words": FC.PLAIN_WORDS,
                             "folder": str(folder)}
    status, raw = await open_turn(app, view["id"], {"text": "Try this with Claude and Codex: fix calc.py",
                                                    "turn_id": "pf-ng"}, timeout=60.0)
    assert status == 409 and json.loads(raw)["detail"] == A.NEEDS_GIT_NO_GIT, raw
    status, raw = await open_turn(app, view["id"], {
        "text": "fix calc.py", "turn_id": "pf-ng2",
        "try_on": [{"provider": "codex-cli", "model": "gpt-5.5"}, {"provider": "claude-cli",
                                                                  "model": "claude-sonnet-4-5"}]}, timeout=60.0)
    assert status == 409 and json.loads(raw)["detail"] == A.NO_GIT_HERE, raw
    for said in (FC.NO_GIT_LEAD, A.NEEDS_GIT_NO_GIT, A.NO_GIT_HERE):
        assert "not a" not in said and "repository" not in said, said
    assert not (home_of(app) / "workspaces" / "council").exists() and svc.created == []


# --------------------------------------------------------------------------- #
# Build › Code: the same copies, Keep and Undo through the session's routes
# --------------------------------------------------------------------------- #


async def test_a_council_from_a_build_code_session_in_a_plain_folder_keeps_and_undoes_there(
    app, fake, tmp_path, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, HostTools)
    folder = make_plain(tmp_path / "plain")
    start = snapshot(folder)
    row = codex_session(app, svc, folder)
    sid = row.id
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": SEATS})
    assert status == 200, card
    assert card["plain"]["words"] == FC.PLAIN_WORDS
    status, started = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/start", {"plan_id": card["plan_id"]})
    assert status == 200, started
    host, turn = started["thread"], started["turn"]
    got = await card_when_done(app, sid, host, turn)
    result = got["card"]
    assert result["plain"] is True and result["in_folder"] is True
    # Keep and Undo from the hidden host's own Chat › Code doors: refused.
    status, body = await asgi(app, "POST", f"/build/sessions/{host}/attempts/keep",
                              {"turn_id": turn, "attempt": "try2"})
    assert status == 409 and body["detail"] == H.KEEP_FROM_ITS_SESSION
    assert snapshot(folder) == start
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/keep",
                              {"thread": host, "turn_id": turn, "attempt": "try2"})
    assert status == 200, body
    assert (folder / "calc.py").read_text(encoding="utf-8") == FIXED and not (folder / "notes.txt").exists()
    status, body = await asgi(app, "POST", f"/build/sessions/{host}/attempts/undo-keep", {"turn_id": turn})
    assert status == 409 and body["detail"] == A.UNDO_FROM_ITS_SESSION
    assert (folder / "calc.py").read_text(encoding="utf-8") == FIXED
    # Review 2: Undo Keep refused while the session's tool starts a reply says
    # Undo's own words, never Keep's.
    svc.live[sid].starting = True
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/undo-keep",
                              {"thread": host, "turn_id": turn})
    svc.live[sid].starting = False
    assert status == 409 and body["detail"] == H.UNDO_WHILE_RUNNING.format(tool=H.tool_label(row)), body
    # ... and while the council's own message runs on the host.
    from iron_jarvis.daemon.routes import chat as CHAT

    class _Running:
        thread_id, turn_id = host, turn

    class _Logs:
        def running(self):
            return [_Running()]

    with monkeypatch.context() as m:
        m.setattr(CHAT, "_turn_logs", lambda _d: _Logs())
        status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/undo-keep",
                                  {"thread": host, "turn_id": turn})
    assert status == 409 and body["detail"] == A.UNDO_RUNNING, body
    assert (folder / "calc.py").read_text(encoding="utf-8") == FIXED
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/undo-keep",
                              {"thread": host, "turn_id": turn})
    assert status == 200, body
    assert snapshot(folder) == start
    assert svc.live[sid].claim == ""


# --------------------------------------------------------------------------- #
# the copy itself: the screen, the bounds, the records
# --------------------------------------------------------------------------- #


def test_a_copy_leaves_out_secrets_dependencies_links_and_repositories(tmp_path):
    folder = make_plain(tmp_path / "plain")
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    (folder / "keys").mkdir()
    (folder / "keys" / "server.pem").write_bytes(b"not really\n")
    (folder / "app.pyc").write_bytes(b"\0\0")
    got = FC.make(tmp_path / "home", str(folder), "c1", 1)
    copy = Path(got["copy"])
    assert sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()) == \
        ["calc.py", "notes.txt", "test_calc.py"]
    left = {x["path"]: x["why"] for x in got["left_out"]}
    assert left[".env"] == "looks like a secret" and left["keys/server.pem"] == "looks like a secret"
    assert ".git/" in left and "node_modules/" in left
    # The manifest lives BESIDE the copy, never inside it.
    assert Path(got["manifest"]).parent == copy.parent and not (copy / "1.json").exists()


def test_a_folder_too_big_to_copy_is_refused_and_nothing_is_left(tmp_path, monkeypatch):
    folder = make_plain(tmp_path / "plain")
    monkeypatch.setattr(FC, "MAX_FILES", 2)
    with pytest.raises(FC.CopyRefused) as got:
        FC.make_all(tmp_path / "home", str(folder), "c2", 2)
    assert str(got.value) == FC.TOO_BIG.format(what="more than 2 files")
    assert not any((tmp_path / "home").rglob("*.py"))


def _left_under(home: Path, copy_id: str) -> list[str]:
    top = home.joinpath(*FC.ROOT, copy_id)
    return sorted(p.relative_to(top).as_posix() for p in top.rglob("*")) if top.exists() else []


def test_a_copy_that_passes_the_size_limit_partway_leaves_nothing(tmp_path, monkeypatch):
    """Review 2: the 1 GB limit passed AFTER a file was copied: the half-made
    copy and its manifest are taken back (nothing of the user's is left in
    the council's folder, where no card would ever move it to the trash)."""
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"a" * 10)
    (folder / "b.txt").write_bytes(b"b" * 10)
    monkeypatch.setattr(FC, "MAX_BYTES", 15)
    written: list[str] = []
    real = Path.write_bytes

    def counting(self, data):
        written.append(self.name)
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", counting)
    with pytest.raises(FC.CopyRefused) as got:
        FC.make(tmp_path / "home", str(folder), "c9", 1)
    assert str(got.value) == FC.TOO_BIG.format(what="more than 1 GB of files")
    assert written == ["a.txt"]  # partway: one file was copied first
    assert _left_under(tmp_path / "home", "c9") == []


def test_a_later_attempts_copy_that_fails_takes_back_the_copies_made(tmp_path):
    """Review 2: make_all is all or nothing: copy 2 fails after copy 1 was
    made, and copy 1 with its manifest is taken back."""
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    # Something already holds copy 2's name (not Iron Jarvis's copy: kept).
    home.joinpath(*FC.ROOT, "c10", "2").mkdir(parents=True)
    with pytest.raises(FC.CopyRefused) as got:
        FC.make_all(home, str(folder), "c10", 3)
    assert str(got.value) == FC.NOT_MADE.format(why="a copy with that name is there already")
    assert _left_under(home, "c10") == ["2"]


def test_a_changed_manifest_is_refused_and_keep_writes_nothing(tmp_path):
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    got = FC.make(home, str(folder), "c3", 1)
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    (Path(got["copy"]) / "calc.py").write_text(FIXED, encoding="utf-8")
    # Something else rewrites the manifest to say calc.py was something else.
    man = json.loads(Path(got["manifest"]).read_text(encoding="utf-8"))
    man["files"]["calc.py"] = "0" * 64
    Path(got["manifest"]).write_text(json.dumps(man), encoding="utf-8")
    before = snapshot(folder)
    with pytest.raises(FC.CopyRefused) as refused:
        FC.keep(home, facts, "Codex")
    assert str(refused.value) == FC.TAMPERED
    assert snapshot(folder) == before


def test_keep_never_writes_outside_the_folder(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    for bad in ("../outside.txt", "/abs.txt", "C:/x.txt"):
        with pytest.raises(FC.CopyRefused) as got:
            FC._target(folder, bad)  # noqa: SLF001
        assert str(got.value) == FC.OUTSIDE.format(name=bad)


def test_a_branched_session_copy_of_a_plain_card_can_never_keep_or_undo():
    card = {"items": [{"id": "try1", "label": "Codex", "state": "done",
                       "copy": {"copy": "C:/h/workspaces/council/c/1", "manifest": "C:/h/workspaces/council/c/1.json",
                                "manifest_sha": "a" * 64, "folder": "C:/p"}}],
            "plain": True, "kept": "try1",
            "plain_keep": {"record": "C:/h/trash/s/council/keep.json", "record_sha": "b" * 64,
                           "trash": "C:/h/trash/s/council"}}
    saved = A.saved_card(card)
    assert saved["items"][0]["copy"]["folder"] == "C:/p" and saved["plain_keep"]["trash"]
    (line,) = A.copied_lines([{"role": "assistant", "turnId": "t", A.LINE_KEY: card}], "origin")
    copy = line[A.LINE_KEY]
    assert copy["from_session"] == "origin" and "copy" not in copy["items"][0] and "plain_keep" not in copy


def test_a_rewind_over_a_plain_council_with_live_copies_is_refused(tmp_path):
    folder = make_plain(tmp_path / "plain")
    got = FC.make(tmp_path / "home", str(folder), "c4", 1)
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    card = {"items": [{"id": "try1", "label": "Codex", "state": "done", "copy": facts}], "plain": True}
    msgs = [{"role": "assistant", "turnId": "t1", A.LINE_KEY: card}]
    row = type("Row", (), {"setup_json": "{}", "messages_json": "[]", "id": "x"})()
    problems, _note = A.rewind_facts(msgs, ["t1"], row)
    assert problems and "the attempts on Codex are still in their folders" in problems[0]["reason"]
    # Moved to the trash: nothing holds the rewind.
    FC.trash_copy(tmp_path / "home", facts)
    assert A.rewind_facts(msgs, ["t1"], row)[0] == []


def test_a_plain_start_point_is_offered_to_the_council_only(tmp_path):
    folder = make_plain(tmp_path / "plain")
    row = S.new_row(str(folder)) if hasattr(S, "new_row") else None
    if row is None:
        from iron_jarvis.core.models import BUILD_SURFACE, ChatThreadRecord

        row = ChatThreadRecord(title="", surface=BUILD_SURFACE, messages_json="[]",
                               setup_json=json.dumps({"workspace_dir": str(folder)}))
    with pytest.raises(A.AttemptsRefused) as got:
        A.start_point(row)
    assert str(got.value) == A.NEEDS_GIT_PLAIN
    start = A.start_point(row, plain_ok=True)
    assert start.plain is True and start.folder == str(folder) and start.adopt is False and start.copy_id


# --------------------------------------------------------------------------- #
# the folder's lock: Keep and Undo Keep of plain copies write under it
# --------------------------------------------------------------------------- #


async def test_chat_codes_keep_and_undo_of_plain_copies_wait_for_the_folders_lock(app, tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import build_git as BG
    from tests.test_h12_folder_lock_writers import Held

    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    wrote: list[str] = []

    def keep(platform, thread_id, turn_id, attempt, **kw):
        return kw["folder_lock"](str(folder), lambda: wrote.append("keep") or {"kept": attempt})

    def undo(platform, thread_id, turn_id, **kw):
        return kw["folder_lock"](str(folder), lambda: wrote.append("undo") or {"undone": "try1"})

    monkeypatch.setattr(A, "keep", keep)
    monkeypatch.setattr(A, "undo_keep", undo)
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    for path, body in ((f"/build/sessions/{view['id']}/attempts/keep", {"turn_id": "t", "attempt": "try1"}),
                       (f"/build/sessions/{view['id']}/attempts/undo-keep", {"turn_id": "t"})):
        with Held(str(folder)):
            status, said = await asgi(app, "POST", path, body)
        assert status == 409 and wrote == [], (path, said)
        # The control: the folder free, it writes.
        status, said = await asgi(app, "POST", path, body)
        assert status == 200 and len(wrote) == 1, said
        wrote.clear()


async def test_build_codes_undo_keep_waits_for_the_folders_lock(app, tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import build_git as BG
    from tests.test_h12_folder_lock_writers import Held

    svc = tools(app, HostTools)
    folder = make_plain(tmp_path / "plain")
    row = codex_session(app, svc, folder)
    host = H.host_for(app.state.platform.engine, row)
    undone: list[tuple] = []
    monkeypatch.setattr(A, "undo_keep", lambda *a, **k: undone.append(a) or {"undone": "try1"})
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.3)
    body = {"thread": host.id, "turn_id": "bt_pf"}
    with Held(str(folder)):
        status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/undo-keep", body)
    assert status == 409 and undone == [], said
    assert svc.live[row.id].claim == ""
    status, said = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/undo-keep", body)
    assert status == 200 and len(undone) == 1, said


# --------------------------------------------------------------------------- #
# review 1: Keep that fails partway, Undo with its copies gone, a session
# that moved, a file the copy left out, the size on the start card, chat
# --------------------------------------------------------------------------- #


def _kept_copy(tmp_path: Path, copy_id: str) -> "tuple[Path, Path, dict[str, str]]":
    """A plain folder, one copy of it, and in the copy: calc.py fixed, a new
    file in a NEW folder, notes.txt removed. ``(home, folder, facts)``."""
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    got = FC.make(home, str(folder), copy_id, 1)
    copy = Path(got["copy"])
    (copy / "calc.py").write_text(FIXED, encoding="utf-8", newline="\n")
    (copy / "docs").mkdir()
    (copy / "docs" / "new.txt").write_bytes(b"new\n")
    (copy / "notes.txt").unlink()
    return home, folder, {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}


def _failing_write(monkeypatch, fail_on: "set[int]", exc: BaseException) -> list[str]:
    """``folder_copies._write`` fails on the calls numbered in ``fail_on``
    (1-based) AFTER it made the file's folder, as a full disk would."""
    real = FC._write  # noqa: SLF001
    calls: list[str] = []

    def write(dest, data, mode_from=None):
        calls.append(Path(dest).name)
        if len(calls) in fail_on:
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            raise exc
        return real(dest, data, mode_from=mode_from)

    monkeypatch.setattr(FC, "_write", write)
    return calls


def test_a_keep_that_fails_partway_puts_every_file_back_and_keeps_no_record(tmp_path, monkeypatch):
    home, folder, facts = _kept_copy(tmp_path, "c5")
    before = snapshot(folder)
    # Keep writes calc.py, then docs/new.txt (that write fails), then would
    # remove notes.txt; the roll-back writes calc.py back (call 3).
    calls = _failing_write(monkeypatch, {2}, OSError(28, "Disk full"))
    with pytest.raises(FC.CopyRefused) as got:
        FC.keep(home, facts, "Codex")
    assert calls == ["calc.py", "new.txt", "calc.py"]
    assert str(got.value) == FC.WRITE_FAILED.format(why="disk full", back=FC.PUT_BACK)
    # The folder is byte for byte as before Keep: calc.py put back, notes.txt
    # never removed, and the folder Keep made for new.txt taken away.
    assert snapshot(folder) == before and not (folder / "docs").exists()
    assert not list((home / "trash").rglob("keep.json"))
    # The copy is still there to keep later.
    assert Path(facts["copy"]).is_dir()


def test_a_keep_that_fails_for_any_reason_puts_every_file_back(tmp_path, monkeypatch):
    """Not only a file's failure: anything raised while writing rolls back."""
    home, folder, facts = _kept_copy(tmp_path, "c6")
    before = snapshot(folder)
    _failing_write(monkeypatch, {2}, RuntimeError("boom"))
    with pytest.raises(FC.CopyRefused) as got:
        FC.keep(home, facts, "Codex")
    assert str(got.value) == FC.WRITE_FAILED.format(why="something went wrong while writing", back=FC.PUT_BACK)
    assert snapshot(folder) == before and not (folder / "docs").exists()


def test_a_keep_whose_roll_back_fails_names_the_file_and_where_its_copy_is(tmp_path, monkeypatch):
    home, folder, facts = _kept_copy(tmp_path, "c7")
    _failing_write(monkeypatch, {2, 3}, OSError(28, "Disk full"))
    with pytest.raises(FC.CopyRefused) as got:
        FC.keep(home, facts, "Codex")
    (trash,) = [p for p in (home / "trash").rglob("council") if p.is_dir()]
    assert str(got.value) == FC.WRITE_FAILED.format(
        why="disk full", back=FC.NOT_PUT_BACK.format(names="calc.py", trash=str(trash)))
    # Its earlier bytes are where the sentence says.
    assert (trash / "files" / "calc.py").read_bytes() == BUGGY


def test_keep_refuses_a_new_file_the_copy_left_out_with_its_own_reason(tmp_path, monkeypatch):
    """A file the copy LEFT OUT (here: too large) is in the folder; the
    attempt makes a small file of that name. Nothing in the folder changed
    since, so the refusal says the copy left it out, not that it changed."""
    from iron_jarvis.harness import night_commit as NC

    monkeypatch.setattr(NC, "MAX_COMMIT_FILE_BYTES", 1000)
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    (folder / "big.bin").write_bytes(b"x" * 2000)
    got = FC.make(home, str(folder), "c8", 1)
    assert any(x["path"] == "big.bin" for x in got["left_out"]), got["left_out"]
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    (Path(got["copy"]) / "big.bin").write_bytes(b"y" * 10)
    before = snapshot(folder)
    with pytest.raises(FC.CopyRefused) as refused:
        FC.keep(home, facts, "Codex")
    assert str(refused.value) == FC.LEFT_OUT_THERE.format(names="big.bin")
    assert snapshot(folder) == before and not list((home / "trash").rglob("keep.json"))
    # A real change in the folder still says CHANGED_SINCE (it comes first).
    (Path(got["copy"]) / "calc.py").write_text(FIXED, encoding="utf-8", newline="\n")
    (folder / "calc.py").write_bytes(b"mine\n")
    with pytest.raises(FC.CopyRefused) as refused:
        FC.keep(home, facts, "Codex")
    assert str(refused.value) == FC.CHANGED_SINCE.format(names="calc.py")


def _kept(tmp_path: Path, copy_id: str) -> "tuple[Path, Path, dict[str, str], dict[str, str]]":
    """A Keep that ran: ``(home, folder, kept facts, folder after Keep)``."""
    home, folder, facts = _kept_copy(tmp_path, copy_id)
    got = FC.keep(home, facts, "Codex")
    kept = FC.clean_keep(got)
    assert kept is not None and (folder / "docs" / "new.txt").exists()
    return home, folder, kept, snapshot(folder)


def _undo_refused(home: Path, kept: dict[str, str], folder: Path) -> str:
    with pytest.raises(FC.CopyRefused) as got:
        FC.undo(home, kept, str(folder))
    said = str(got.value)
    # Keep HAS run: no Undo refusal may say nothing was kept.
    assert "nothing was kept" not in said.lower(), said
    return said


def test_undo_with_keeps_whole_trash_folder_gone_says_its_record_is_gone(tmp_path):
    import shutil

    home, folder, kept, after = _kept(tmp_path, "c11")
    shutil.rmtree(kept["trash"])
    assert _undo_refused(home, kept, folder) == FC.UNDO_RECORD_GONE
    assert snapshot(folder) == after


def test_undo_with_keeps_record_changed_says_it_cannot_trust_it(tmp_path):
    home, folder, kept, after = _kept(tmp_path, "c12")
    rec = Path(kept["record"])
    rec.write_bytes(rec.read_bytes() + b" ")
    assert _undo_refused(home, kept, folder) == FC.UNDO_TAMPERED
    # A record that points outside the trash: the same words.
    assert _undo_refused(home, {**kept, "record": str(tmp_path / "keep.json")}, folder) == FC.UNDO_TAMPERED
    assert snapshot(folder) == after


def test_undo_with_the_folder_gone_says_undo_cannot_put_files_back(tmp_path):
    home, folder, kept, after = _kept(tmp_path, "c13")
    moved = folder.rename(tmp_path / "moved")
    assert _undo_refused(home, kept, folder) == FC.UNDO_FOLDER_GONE
    assert snapshot(moved) == after


def _link_at(monkeypatch, where: Path) -> None:
    """``where`` reads as a link or junction to ``folder_copies`` (as a
    folder replaced by a link reads on Windows and on Linux alike), while it
    stays a real folder on the disk: no link is made, so the test runs the
    same on every system and nothing can be written through one."""
    real = FC._is_link  # noqa: SLF001
    monkeypatch.setattr(FC, "_is_link", lambda p: Path(p) == where or real(p))


def test_undo_never_writes_outside_the_folder_and_says_so_in_its_own_words(tmp_path, monkeypatch):
    # Review 5 of H-21 (finding 3): the folder Keep wrote docs/new.txt into
    # became a LINK after Keep: Undo refuses in its OWN words (never Keep's
    # "nothing was kept", which is untrue once Keep has run), touches
    # nothing, and the folder stays byte for byte. Before, no test reached
    # this mapping (``raise`` alone in its place left 37 tests green).
    home, folder, kept, after = _kept(tmp_path, "c15")
    _link_at(monkeypatch, folder / "docs")
    said = _undo_refused(home, kept, folder)
    assert said == FC.UNDO_OUTSIDE.format(name="docs/new.txt"), said
    assert said != FC.OUTSIDE.format(name="docs/new.txt")
    assert snapshot(folder) == after
    assert not list((home / "trash").glob("*/council-undo*"))


def test_keep_where_a_folder_on_the_way_is_a_link_says_outside_and_writes_nothing(tmp_path, monkeypatch):
    # H-21 split ``_target``'s check in two (a folder that became a FILE is
    # NOT_A_FOLDER): a LINK on the way is still OUTSIDE, for Keep as before.
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    (folder / "docs").mkdir()
    (folder / "docs" / "guide.txt").write_bytes(b"guide\n")
    got = FC.make(home, str(folder), "c24", 1)
    (Path(got["copy"]) / "docs" / "guide.txt").write_bytes(b"better guide\n")
    before = snapshot(folder)
    _link_at(monkeypatch, folder / "docs")
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    with pytest.raises(FC.CopyRefused) as refused:
        FC.keep(home, facts, "Codex")
    assert str(refused.value) == FC.OUTSIDE.format(name="docs/guide.txt"), str(refused.value)
    assert snapshot(folder) == before and keep_records_in(home) == []


def test_undo_where_a_folder_keep_wrote_into_became_a_file_says_so(tmp_path):
    import shutil

    home, folder, kept, _after = _kept(tmp_path, "c14")
    # The folder Keep made for docs/new.txt is now a file: the file is not
    # where Keep wrote it. H-21: said so, never "outside your folder" (the
    # file named docs is IN the folder).
    shutil.rmtree(folder / "docs")
    (folder / "docs").write_bytes(b"a file now\n")
    before = snapshot(folder)
    said = _undo_refused(home, kept, folder)
    assert said == FC.UNDO_NOT_A_FOLDER.format(where="docs", name="docs/new.txt")
    assert "outside" not in said.lower()
    assert snapshot(folder) == before


async def test_undo_with_keeps_copies_gone_from_the_trash_is_refused_and_nothing_changes(
    app, fake, tmp_path, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    tools(app)
    folder = make_plain(tmp_path / "plain")
    sid, _card, _result = await council_in(app, folder, "pf-8")
    status, kept = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-8", "attempt": "try2"})
    assert status == 200, kept
    after_keep = snapshot(folder)
    (record,) = keep_records(app)
    files = record.parent / "files"
    # One copy CHANGED in the trash: refused, nothing changed.
    (files / "notes.txt").write_bytes(b"not what it was\n")
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-8"})
    assert status == 409 and body["detail"] == FC.UNDO_LOST.format(names="notes.txt"), body
    assert snapshot(folder) == after_keep
    # One copy GONE from the trash: refused, nothing changed.
    (files / "notes.txt").write_bytes(b"old notes\n")
    (files / "calc.py").unlink()
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-8"})
    assert status == 409 and body["detail"] == FC.UNDO_LOST.format(names="calc.py"), body
    assert snapshot(folder) == after_keep
    # Put back, Undo works (the refusals used nothing up).
    (files / "calc.py").write_bytes(BUGGY)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/undo-keep", {"turn_id": "pf-8"})
    assert status == 200, body
    assert (folder / "calc.py").read_bytes() == BUGGY and (folder / "notes.txt").read_bytes() == b"old notes\n"


def _set_folder(app, sid: str, folder: Path) -> None:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(app.state.platform.engine) as db:
        row = db.get(ChatThreadRecord, sid)
        setup = json.loads(row.setup_json or "{}")
        setup["workspace_dir"] = str(folder)
        row.setup_json = json.dumps(setup)
        db.add(row)
        db.commit()


async def test_keep_is_refused_once_the_session_works_in_another_folder(app, fake, tmp_path, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    tools(app)
    folder = make_plain(tmp_path / "plain")
    other = make_plain(tmp_path / "other")
    sid, _card, result = await council_in(app, folder, "pf-9")
    before, before_other = snapshot(folder), snapshot(other)
    _set_folder(app, sid, other)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-9", "attempt": "try2"})
    assert status == 409 and body["detail"] == A.KEEP_PLAIN_MOVED, body
    assert snapshot(folder) == before and snapshot(other) == before_other and keep_records(app) == []
    assert all(Path(i["copy"]["copy"]).is_dir() for i in result["items"])
    # Back in its folder, Keep works.
    _set_folder(app, sid, folder)
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/attempts/keep",
                              {"turn_id": "pf-9", "attempt": "try2"})
    assert status == 200, body
    assert (folder / "calc.py").read_text(encoding="utf-8") == FIXED


async def test_a_plain_folder_too_big_to_copy_is_said_on_the_start_card(app, fake, tmp_path, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    monkeypatch.setattr(FC, "MAX_FILES", 2)
    status, body = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 409 and body["detail"] == FC.TOO_BIG.format(what="more than 2 files"), body
    assert svc.created == [] and not (home_of(app) / "workspaces" / "council").exists()
    # The bytes too (files a copy would hold, by size).
    monkeypatch.setattr(FC, "MAX_FILES", 10_000)
    monkeypatch.setattr(FC, "MAX_BYTES", 10)
    status, body = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 409 and body["detail"] == FC.TOO_BIG.format(what="more than 1 GB of files"), body
    # Within the limits: the card offers plain copies.
    monkeypatch.setattr(FC, "MAX_BYTES", 1024 * 1024 * 1024)
    status, body = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200 and body["plain"]["words"] == FC.PLAIN_WORDS, body


async def test_chat_starts_the_council_in_a_plain_folder_on_plain_copies(app, fake, tmp_path, monkeypatch):
    """The chat door (``council_start``): the approval card is the start
    card with the plain-copy line, and Allow once runs the council in a new
    Chat › Code session in that folder, every attempt on a plain copy."""
    from tests.test_council_chat_v1 import card_of_turn, chat_code_sessions, chat_model, run_stream

    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app)
    folder = make_plain(tmp_path / "plain")
    start = snapshot(folder)
    before = {r.id for r in chat_code_sessions(app)}
    chat_model(app, monkeypatch, [{"folder": str(folder), "task": TASK, "seats": ["Claude Code", "Codex"]}])
    frames, order = await run_stream(app, "ask the council to fix calc.py in my plain folder", "approve_for_me",
                                     decision="once")
    approvals = [d for k, d in order if k == "approval"]
    assert len(approvals) == 1 and approvals[0]["tool"] == "council_start", order
    assert FC.PLAIN_WORDS in approvals[0]["cost_note"]
    made = [r for r in chat_code_sessions(app) if r.id not in before]
    assert len(made) == 1 and S.folder_of(made[0]) == str(folder)
    sid = made[0].id
    row = S.get_row(app.state.platform.engine, sid)
    (turn,) = [m.get("turnId") for m in S._messages(row) if m.get("role") == "user"]  # noqa: SLF001
    card = await card_of_turn(app, sid, turn)
    assert card["council"] is True and card["plain"] is True
    council_root = (home_of(app) / "workspaces" / "council").resolve()
    for item in card["items"]:
        assert "git" not in item or not item["git"]
        assert Path(item["copy"]["copy"]).resolve().parent.parent == council_root
        assert item["copy"]["folder"] == str(folder)
    assert len(svc.created) == 2
    # The folder is untouched until Keep.
    assert snapshot(folder) == start


# --------------------------------------------------------------------------- #
# H-21 (fix release for 23-d): a rename by case only, a look-alike sibling,
# a folder that became a file, Chat › Code's Undo Keep busy words
# --------------------------------------------------------------------------- #
def _ignores_case(folder: Path) -> bool:
    """Does the disk under ``folder`` take two names that differ by case
    only as one file? (Windows and a Mac as it comes: yes; Linux: no.)"""
    probe = folder / "case-probe.txt"
    probe.write_bytes(b"x")
    try:
        return (folder / "CASE-PROBE.TXT").exists()
    finally:
        probe.unlink()


def test_a_rename_by_case_only_is_refused_in_true_words_where_the_disk_ignores_case(tmp_path):
    # H-21 (23-d): the attempt renamed calc.py to Calc.py and changed nothing
    # else. On a disk that ignores case (Windows, where this PC and CI's
    # Windows runners are) Keep is refused in TRUE words, nothing written:
    # never "Your folder changed since" (it did not). On a disk that tells
    # case apart (the Linux release gate, linux-release.yml: tests.yml runs
    # this file on Windows only) the rename is two plain changes and Keep
    # makes it: Calc.py written, calc.py removed, the bytes kept.
    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    got = FC.make(home, str(folder), "c21", 1)
    copy = Path(got["copy"])
    (copy / "calc.py").rename(copy / "Calc.py")
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    before = snapshot(folder)
    if _ignores_case(folder):
        with pytest.raises(FC.CopyRefused) as refused:
            FC.keep(home, facts, "Codex")
        said = str(refused.value)
        assert said == FC.CASE_ONLY.format(names="calc.py to Calc.py"), said
        assert not said.startswith("Your folder changed since")
        assert snapshot(folder) == before and keep_records_in(home) == []
        assert sorted(p.name for p in folder.iterdir() if p.name.lower() == "calc.py") == ["calc.py"]
    else:
        kept = FC.keep(home, facts, "Codex")
        assert kept["written"] == ["Calc.py"] and kept["removed"] == ["calc.py"]
        assert (folder / "Calc.py").read_bytes() == BUGGY and not (folder / "calc.py").exists()


def keep_records_in(home: Path) -> list[Path]:
    return sorted((home / "trash").rglob("keep.json")) if (home / "trash").exists() else []


def test_a_look_alike_sibling_is_never_taken_for_the_folder_itself(tmp_path):
    # H-21 (23-d): the validator's probe. "proj2" is not inside "proj", and a
    # copy beside the council's folder ("council-evil") is never moved to the
    # trash or read as a manifest Iron Jarvis wrote.
    home = tmp_path / "home"
    assert not FC._under(tmp_path / "proj2" / "a.txt", tmp_path / "proj")  # noqa: SLF001
    assert not FC._under(tmp_path / "proj-old", tmp_path / "proj")  # noqa: SLF001
    assert FC._under(tmp_path / "proj" / "a.txt", tmp_path / "proj")  # noqa: SLF001
    assert FC._under(tmp_path / "proj", tmp_path / "proj")  # noqa: SLF001
    evil = home / "workspaces" / "council-evil" / "1"
    evil.mkdir(parents=True)
    (evil / "keep.txt").write_bytes(b"x")
    facts = {"copy": str(evil), "manifest": str(evil) + ".json", "manifest_sha": "a" * 64,
             "folder": str(tmp_path / "proj")}
    with pytest.raises(FC.CopyRefused):
        FC.trash_copy(home, facts)
    assert (evil / "keep.txt").exists()
    assert FC._manifest(facts, home) is None  # noqa: SLF001


def test_keep_where_a_folder_on_the_way_became_a_file_says_so_and_writes_nothing(tmp_path):
    # H-21 (23-d): the attempt writes docs/guide.txt into the folder's docs/,
    # and docs/ is a FILE in the folder now: refused in true words (never
    # "outside your folder"), nothing written.
    import shutil

    home = tmp_path / "home"
    folder = make_plain(tmp_path / "plain")
    (folder / "docs").mkdir()
    (folder / "docs" / "guide.txt").write_bytes(b"guide\n")
    got = FC.make(home, str(folder), "c23", 1)
    (Path(got["copy"]) / "docs" / "guide.txt").write_bytes(b"better guide\n")
    shutil.rmtree(folder / "docs")
    (folder / "docs").write_bytes(b"a file now\n")
    before = snapshot(folder)
    facts = {k: got[k] for k in ("copy", "manifest", "manifest_sha", "folder")}
    with pytest.raises(FC.CopyRefused) as refused:
        FC.keep(home, facts, "Codex")
    said = str(refused.value)
    assert said == FC.NOT_A_FOLDER.format(where="docs", name="docs/guide.txt"), said
    assert "outside" not in said.lower()
    assert snapshot(folder) == before


async def test_chat_codes_undo_keep_while_busy_names_no_branch(app, tmp_path, monkeypatch):
    # H-21 (23-d, review note 1): Chat › Code's Undo Keep, pressed while the
    # session answers or another change of it is under way, says so in words
    # true for a plain folder: no branch, no git action.
    from iron_jarvis.daemon.routes import build as B
    from iron_jarvis.daemon.routes import build_git as BG
    from iron_jarvis.daemon.routes import chat as CH

    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    sid = view["id"]
    undone: list[str] = []
    monkeypatch.setattr(A, "undo_keep", lambda *a, **k: undone.append("undo") or {"undone": "try1"})
    path = f"/build/sessions/{sid}/attempts/undo-keep"
    body = {"turn_id": "pf-busy"}

    BG._GIT_ACTING.add(sid)
    try:
        status, said = await asgi(app, "POST", path, body)
    finally:
        BG._GIT_ACTING.discard(sid)
    assert status == 409 and said["detail"] == A.UNDO_BUSY, said
    B._STARTING.add(sid)
    try:
        status, said2 = await asgi(app, "POST", path, body)
    finally:
        B._STARTING.discard(sid)
    assert status == 409 and said2["detail"] == A.UNDO_ANSWERING, said2

    class Log:
        thread_id, turn_id = sid, "pf-busy"

    class Logs:
        def running(self):
            return [Log()]

    real_logs = CH._turn_logs
    monkeypatch.setattr(CH, "_turn_logs", lambda d: Logs())
    A._note_live(sid, "pf-busy", True)  # noqa: SLF001 — the council's own message runs
    try:
        status, said3 = await asgi(app, "POST", path, body)
    finally:
        A._note_live(sid, "pf-busy", False)  # noqa: SLF001
    assert status == 409 and said3["detail"] == A.UNDO_RUNNING, said3
    # Another message of the session runs (not the council's): answering.
    status, said4 = await asgi(app, "POST", path, body)
    assert status == 409 and said4["detail"] == A.UNDO_ANSWERING, said4
    for words in (said["detail"], said2["detail"], said3["detail"], said4["detail"]):
        assert "branch" not in words.lower() and "git" not in words.lower(), words
    assert undone == []
    # The control: nothing busy, Undo Keep runs.
    monkeypatch.setattr(CH, "_turn_logs", real_logs)
    status, said5 = await asgi(app, "POST", path, body)
    assert status == 200 and undone == ["undo"], said5


async def test_chat_codes_undo_keep_waiting_on_the_sessions_lock_names_no_branch(app, tmp_path, monkeypatch):
    # H-21 review 2 (note): the session's lock held by another holder that is
    # not a git action of this route (a delete, the CI watch): the lock wait
    # ends in the git lock's own refusal, which spoke of "branch" and "git
    # action" in a plain folder. It is said as UNDO_BUSY; nothing is undone.
    # The wait is the module's own number set to 0 (no sleep): the lock is
    # held here, so the route's wait ends at once.
    import threading

    from iron_jarvis.daemon.routes import build_git as BG

    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    sid = view["id"]
    undone: list[str] = []
    monkeypatch.setattr(A, "undo_keep", lambda *a, **k: undone.append("undo") or {"undone": "try1"})
    monkeypatch.setattr(BG, "GIT_LOCK_WAIT_S", 0.0)
    path = f"/build/sessions/{sid}/attempts/undo-keep"
    with BG._GIT_LOCKS_GUARD:
        lock = BG._GIT_LOCKS.setdefault(sid, threading.Lock())
    assert lock.acquire(blocking=False)
    try:
        status, said = await asgi(app, "POST", path, {"turn_id": "pf-lock"})
    finally:
        lock.release()
    assert status == 409 and said["detail"] == A.UNDO_BUSY, said
    assert "branch" not in said["detail"].lower() and "git" not in said["detail"].lower(), said
    assert undone == []
    # The control: the lock free, Undo Keep runs.
    status, said2 = await asgi(app, "POST", path, {"turn_id": "pf-lock"})
    assert status == 200 and undone == ["undo"], said2
