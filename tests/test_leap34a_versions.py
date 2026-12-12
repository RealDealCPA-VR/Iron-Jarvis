"""Next leaps 34-a (D-34.1): every change on the canvas keeps a version.

The first change keeps the file as it was (yours) and as it became (Jarvis's);
"Restore this version" writes a kept copy back as a NEW version, so a restore
can itself be undone; a file changed somewhere else is kept before the next
change; the last 50 or 30 days are kept, on this PC only, never in a backup.
"""

from __future__ import annotations

import asyncio
import tarfile
from datetime import timedelta
from pathlib import Path

import docx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import versions as V
from iron_jarvis.documents.blocks import blocks_of
from iron_jarvis.tools.base import ToolContext

SPLIT = "| Item | Q1 |\n|---|---|\n| Fees | 100 |\n\n| Item | Q2 |\n|---|---|\n| Fees | 200 |"


def report(path: Path) -> Path:
    d = docx.Document()
    d.add_heading("Quarterly report", level=1)
    t = d.add_table(rows=2, cols=3)
    for r, row in enumerate([["Item", "Q1", "Q2"], ["Fees", "100", "200"]]):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    d.add_paragraph("Closing words.")
    d.save(str(path))
    return path


@pytest.fixture()
def app(tmp_path):
    a = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    platform = a.state.platform
    ctx = ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=platform.config,
        event_bus=platform.event_bus, engine=platform.engine, turn_id="turn-34a",
    )
    return a, platform, ctx, report(ws / "report.docx")


def change(platform, ctx, p: Path, md: str = SPLIT, block: str = "t:1"):
    return asyncio.run(platform.registry.invoke(
        "docx_edit",
        {"path": str(p), "scope_blocks": [block], "operations": [{"op": "replace_block", "block": block, "markdown": md}]},
        ctx, platform.permissions, session_allow=["docx_edit"],
    ))


def test_the_first_change_keeps_the_file_as_it_was_and_as_it_became(app):
    _a, platform, ctx, p = app
    original = p.read_bytes()
    res = change(platform, ctx, p)
    assert res.ok, res.error
    assert "Kept as version 2." in res.output and res.data["version"] == 2
    rows = V.versions_of(platform.engine, p)
    assert [(v.n, v.made_by) for v in rows] == [(1, "you"), (2, "jarvis")]
    assert Path(rows[0].copy_path).read_bytes() == original
    assert Path(rows[1].copy_path).read_bytes() == p.read_bytes()
    assert rows[1].turn_id == "turn-34a" and "replaced a table (t:1)" in rows[1].words
    assert Path(rows[0].copy_path).is_relative_to(Path(platform.config.home) / "versions")


def test_restore_writes_the_exact_bytes_back_as_a_new_version_that_can_itself_be_restored(app):
    a, platform, ctx, p = app
    original = p.read_bytes()
    assert change(platform, ctx, p).ok
    changed = p.read_bytes()
    client = TestClient(a)
    listing = client.get("/documents/versions", params={"path": str(p)}).json()
    assert [v["n"] for v in listing["versions"]] == [1, 2] and listing["current_n"] == 2
    first = listing["versions"][0]["id"]
    shown = client.get(f"/documents/versions/{first}/blocks").json()
    assert shown["version"] == 1 and shown["blocks"][1]["rows"][0] == ["Item", "Q1", "Q2"]
    out = client.post(f"/documents/versions/{first}/restore")
    assert out.status_code == 200, out.text
    assert out.json()["restored"] == 1 and out.json()["version"]["n"] == 3
    assert p.read_bytes() == original
    listing = client.get("/documents/versions", params={"path": str(p)}).json()
    assert [(v["n"], v["made_by"]) for v in listing["versions"]] == [(1, "you"), (2, "jarvis"), (3, "you")]
    assert listing["current_n"] == 3
    # Stepping back is itself stepped back from.
    second = listing["versions"][1]["id"]
    assert client.post(f"/documents/versions/{second}/restore").status_code == 200
    assert p.read_bytes() == changed
    assert client.post("/documents/versions/ver_nope/restore").status_code == 404


def test_a_file_changed_elsewhere_is_kept_before_the_next_change(app):
    _a, platform, ctx, p = app
    assert change(platform, ctx, p).ok
    d = docx.Document(str(p))
    d.add_paragraph("Typed in Word.")
    d.save(str(p))
    typed = p.read_bytes()
    assert V.listing(platform.engine, p)["current_n"] == 0, "the canvas can say the file changed since"
    tree = blocks_of(p)
    last = [b["id"] for b in tree["blocks"] if b["type"] == "paragraph"][-1]
    assert change(platform, ctx, p, md="Typed in Word, kindly.", block=last).ok
    rows = V.versions_of(platform.engine, p)
    assert [(v.n, v.made_by) for v in rows] == [(1, "you"), (2, "jarvis"), (3, "you"), (4, "jarvis")]
    assert Path(rows[2].copy_path).read_bytes() == typed


def test_a_restore_keeps_the_file_as_it_was_changed_elsewhere_first(app):
    a, platform, ctx, p = app
    original = p.read_bytes()
    assert change(platform, ctx, p).ok
    d = docx.Document(str(p))
    d.add_paragraph("Typed in Word.")
    d.save(str(p))
    typed = p.read_bytes()
    first = V.versions_of(platform.engine, p)[0]
    assert TestClient(a).post(f"/documents/versions/{first.id}/restore").status_code == 200
    assert p.read_bytes() == original
    rows = V.versions_of(platform.engine, p)
    assert [(v.n, v.made_by) for v in rows] == [(1, "you"), (2, "jarvis"), (3, "you"), (4, "you")]
    assert Path(rows[2].copy_path).read_bytes() == typed, "what was typed is never lost by a restore"


def test_a_restore_that_could_not_keep_the_file_first_changes_nothing(app, monkeypatch):
    # 34-a review: the file as it is now could not be kept (a disk fault, or
    # too large). A restore over it would leave it kept nowhere, so it refuses.
    a, platform, ctx, p = app
    assert change(platform, ctx, p).ok
    d = docx.Document(str(p))
    d.add_paragraph("Typed in Word.")
    d.save(str(p))
    typed = p.read_bytes()
    first = V.versions_of(platform.engine, p)[0]
    monkeypatch.setattr(V, "keep_current", lambda *_a, **_k: None)
    res = TestClient(a).post(f"/documents/versions/{first.id}/restore")
    assert res.status_code == 409, res.text
    assert "could not be kept first" in res.json()["detail"], res.json()
    assert p.read_bytes() == typed and len(V.versions_of(platform.engine, p)) == 2
    # A file an earlier version already holds is never lost, so that restore goes on.
    second = V.versions_of(platform.engine, p)[1]
    p.write_bytes(Path(second.copy_path).read_bytes())
    assert TestClient(a).post(f"/documents/versions/{first.id}/restore").status_code == 200
    assert p.read_bytes() == Path(first.copy_path).read_bytes()


def test_a_refused_change_keeps_no_version_of_its_own(app):
    _a, platform, ctx, p = app
    res = asyncio.run(platform.registry.invoke(
        "docx_edit",
        {"path": str(p), "scope_blocks": ["t:1"], "operations": [{"op": "replace", "find": "Closing", "replace": "x"}]},
        ctx, platform.permissions, session_allow=["docx_edit"],
    ))
    assert not res.ok
    assert [v.made_by for v in V.versions_of(platform.engine, p)] == ["you"], "only the file as it was"


def test_the_canvas_hears_of_a_new_version(app):
    _a, platform, ctx, p = app
    seen = []
    platform.event_bus.add_handler(lambda e: seen.append((e.type, dict(e.payload))) if e.type == "document.version" else None)
    assert change(platform, ctx, p).ok
    assert seen and seen[-1][1]["path"] == str(p.resolve()) and seen[-1][1]["n"] == 2


def test_the_last_50_or_30_days_are_kept_and_the_newest_always(tmp_path, platform):
    home = Path(platform.config.home)
    f = tmp_path / "a.md"
    for n in range(55):
        f.write_bytes(f"v{n}\n".encode())
        assert V.record(platform.engine, home, f, f.read_bytes(), made_by="jarvis") is not None
    rows = V.versions_of(platform.engine, f)
    assert len(rows) == V.KEEP_VERSIONS and rows[0].n == 6 and rows[-1].n == 55
    assert len(list((home / "versions" / V.path_key(f)).iterdir())) == V.KEEP_VERSIONS
    # Age every version past 30 days: all but the newest go.
    with session_scope(platform.engine) as s:
        for r in s.exec(select(V.DocVersion)).all():
            r.created_at = utcnow() - timedelta(days=V.KEEP_DAYS + 1)
            s.add(r)
        s.commit()
    assert V.sweep(platform.engine, home) == V.KEEP_VERSIONS - 1
    rows = V.versions_of(platform.engine, f)
    assert [r.n for r in rows] == [55] and Path(rows[0].copy_path).read_bytes() == b"v54\n"


def test_versions_stay_out_of_backups(tmp_path):
    from iron_jarvis.maintenance import create_backup

    home = tmp_path / "home"
    (home / "versions" / "k").mkdir(parents=True)
    (home / "versions" / "k" / "1.docx").write_bytes(b"client words")
    (home / "config.toml").write_text("x = 1\n")
    out, _n = create_backup(home, tmp_path / "b.tar.gz")
    with tarfile.open(out) as tar:
        names = tar.getnames()
    assert any(n.endswith("config.toml") for n in names)
    assert not any("versions" in n for n in names), names


def test_a_kept_copy_changed_on_disk_is_never_restored(app):
    a, platform, ctx, p = app
    assert change(platform, ctx, p).ok
    rows = V.versions_of(platform.engine, p)
    Path(rows[0].copy_path).write_bytes(b"tampered")
    now = p.read_bytes()
    res = TestClient(a).post(f"/documents/versions/{rows[0].id}/restore")
    assert res.status_code == 409 and p.read_bytes() == now


# ------------------------------------------------- versions from chat ---
# The review of 34-a: a version is listed and put back from the chat too
# ("what versions of the report are there?", "put back version 1"), through
# the real registry, and the chat's Undo puts the file back after a restore.


def call(platform, ctx, tool: str, args: dict):
    return asyncio.run(platform.registry.invoke(
        tool, args, ctx, platform.permissions, session_allow=[tool],
    ))


def test_the_chat_lists_a_documents_versions_and_which_one_it_holds(app):
    _a, platform, ctx, p = app
    res = call(platform, ctx, "document_versions", {"path": str(p)})
    assert res.ok and "no versions are kept of report.docx" in res.output
    assert change(platform, ctx, p).ok
    res = call(platform, ctx, "document_versions", {"path": str(p)})
    assert res.ok, res.error
    assert res.output.splitlines()[0] == "2 versions of report.docx:"
    assert "- version 1 (yours" in res.output and "- version 2 (made by Jarvis" in res.output
    # 34-b review: in words, never a block id (versions.plain_words).
    assert "replaced a table with" in res.output and "(t:1)" not in res.output
    assert res.output.splitlines()[-1] == "The file holds version 2 now." and res.data["current_n"] == 2


def test_the_chat_puts_a_version_back_and_its_undo_puts_the_file_back(app):
    from types import SimpleNamespace

    from iron_jarvis.core.models import ToolInvocation
    from iron_jarvis.daemon.routes import undo as undo_routes

    _a, platform, ctx, p = app
    original = p.read_bytes()
    assert change(platform, ctx, p).ok
    changed = p.read_bytes()
    seen = []
    platform.event_bus.add_handler(lambda e: seen.append(dict(e.payload)) if e.type == "document.version" else None)
    res = call(platform, ctx, "restore_document_version", {"path": str(p), "version": 1})
    assert res.ok, res.error
    assert seen and seen[-1] == {"path": str(p.resolve()), "n": 3}, "the canvas hears of it"
    assert p.read_bytes() == original
    assert "put version 1 of report.docx back; it is now version 3" in res.output
    assert f"Saved to: {p.resolve()}" in res.output
    assert [(v.n, v.made_by) for v in V.versions_of(platform.engine, p)][-1] == (3, "you")
    with session_scope(platform.engine) as s:
        inv = s.exec(select(ToolInvocation).where(ToolInvocation.tool == "restore_document_version")).one()
    asyncio.run(undo_routes.perform_undo(SimpleNamespace(platform=platform), inv.id))
    assert p.read_bytes() == changed


def test_the_chat_says_which_versions_there_are_when_one_is_not_kept(app):
    _a, platform, ctx, p = app
    assert change(platform, ctx, p).ok
    before = p.read_bytes()
    res = call(platform, ctx, "restore_document_version", {"path": str(p), "version": 7})
    assert not res.ok and "report.docx has no version 7 (kept: 1, 2), so nothing was changed" in res.error
    assert p.read_bytes() == before


def test_a_version_outside_the_chats_folder_is_never_put_back_from_chat(app, tmp_path):
    _a, platform, ctx, _p = app
    elsewhere = report(tmp_path / "elsewhere.docx")
    before = elsewhere.read_bytes()
    res = call(platform, ctx, "restore_document_version", {"path": str(elsewhere), "version": 1})
    assert not res.ok and "this conversation's folder" in res.error and "Restore it on the canvas" in res.error
    assert elsewhere.read_bytes() == before
