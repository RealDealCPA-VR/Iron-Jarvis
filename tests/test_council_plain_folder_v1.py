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


async def test_try_on_several_models_by_words_is_still_refused_in_a_plain_folder(app, fake, tmp_path, monkeypatch):
    from tests.test_build_sessions_v1367 import open_turn

    await enable(app)
    wire_models(app, monkeypatch, World({}))
    folder = make_plain(tmp_path / "plain")
    view = await new_session(app, folder)
    status, raw = await open_turn(app, view["id"], {"text": "Try this with Claude and Codex: fix calc.py",
                                                    "turn_id": "pf-7"}, timeout=60.0)
    assert status == 409 and json.loads(raw)["detail"] == A.NEEDS_GIT, raw
    assert not (home_of(app) / "workspaces" / "council").exists()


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
    assert str(got.value) == A.NEEDS_GIT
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
