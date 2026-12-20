"""Review fix: "Delete for good" on the media card deletes ONLY cleared media.

THE BUG. ``purge_trash`` used to ``rmtree`` the whole of ``<home>/trash``. That
folder is not only media cleared from Settings › Maintenance: ``files_move``
sets the user's own files aside there as the Undo-able half of "a destructive
bulk action moves, it does not delete" (``trash/<stamp>/moved``), and cleared
runs, agent folders, work folders, worktrees, night-page evidence and Claude
account folders go there too. The media card counted the whole trash as
"cleared files" and one press deleted it all, after which the Undo of a sort
found nothing to put back.

NOW. :func:`clear_media` moves into its own sub-folder,
``trash/<stamp>/cleared-media/``; the card's count and the delete use the same
selection (:func:`cleared_media_folders`), so the number the user agrees to is
the number deleted, and everything else in the trash is left where it is.
Media an older version cleared (``trash/<YYYYMMDD-HHMMSS>/artifacts``) is
still deleted, but only by that exact layout: a stamp holding anything else
is left alone whole. The delete removes file by file and
reports what it could not remove instead of claiming it freed it.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from iron_jarvis import maintenance as M
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import files_move as FM
from iron_jarvis.maintenance import (
    TRASH_DIRNAME,
    clear_media,
    cleared_run_dir,
    purge_trash,
    storage_report,
    trash_stamp,
)

DAY = 86400.0


def _aged(path: Path, days: float, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    when = time.time() - days * DAY
    os.utime(path, (when, when))
    return path


def _disk(root: Path) -> "tuple[int, int]":
    """An independent count (plain rglob, no shared helper)."""
    files = [f for f in root.rglob("*") if f.is_file()] if root.is_dir() else []
    return len(files), sum(f.stat().st_size for f in files)


def _set_aside_a_copy(home: Path, ws: Path) -> "dict":
    """A real ``files_move`` call that sets a duplicate aside in the trash,
    and the Undo record it writes."""
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "bill.txt").write_bytes(b"client bill " * 50)
    (ws / "bill copy.txt").write_bytes(b"client bill " * 50)
    ctx = SimpleNamespace(workspace=str(ws), config=SimpleNamespace(home=home))
    stamp = FM.new_stamp()
    plan = FM.plan_moves(
        {"moves": [{"from": "bill copy.txt", "trash": True, "same_as": "bill.txt"}]}, ctx, stamp
    )
    done = FM.run_moves(plan, ws)
    assert not done.error, done.error
    assert not (ws / "bill copy.txt").exists()
    meta = json.loads(FM.envelope(plan, ws, stamp=stamp)["pre_inline"])
    assert (home / TRASH_DIRNAME) in Path(meta["moves"][0]["to"]).parents
    return meta


def _rows(home: Path) -> dict:
    return {c["dir"]: c for c in storage_report(home)["categories"]}


def test_delete_for_good_removes_only_cleared_media_and_the_undo_still_works(tmp_path):
    home = tmp_path / "home"
    ws = tmp_path / "Downloads"

    # 1. Media cleared from the card (the only thing the card may delete).
    _aged(home / "artifacts" / "renders" / "demo.mp4", 40, b"v" * 3000)
    _aged(home / "creative-thumbs" / "t.png", 40, b"p" * 200)
    cleared = clear_media(home, 30)
    assert cleared["moved"] == 2

    # 2. A user's file set aside by files_move, with its Undo record.
    meta = _set_aside_a_copy(home, ws)

    # 3. A cleared run's record and files.
    run = cleared_run_dir(home, trash_stamp(), "sess_1")
    (run / "files").mkdir(parents=True)
    (run / M.CLEARED_RECORD_NAME).write_text("{}", encoding="utf-8")
    (run / "files" / "out.txt").write_bytes(b"r" * 77)

    # 4. An older stamp that mixes media with another feature's folder: left alone.
    legacy = _aged(home / TRASH_DIRNAME / "20250101-000000" / "artifacts" / "old.mp4", 400, b"o" * 50)
    (home / TRASH_DIRNAME / "20250101-000000" / "work-folders").mkdir()

    trash = home / TRASH_DIRNAME
    all_files, all_bytes = _disk(trash)

    # The card's count is exactly what will be deleted, and the trash's other
    # contents are their own row, so the total is still the disk.
    rows = _rows(home)
    assert (rows["trash"]["files"], rows["trash"]["bytes"]) == (2, 3200)
    kept = rows[M.TRASH_KEPT_DIR]
    assert (kept["files"], kept["bytes"]) == (all_files - 2, all_bytes - 3200)
    assert kept["clearable"] is False
    report = storage_report(home)
    assert report["total_bytes"] == _disk(home)[1]

    gone = purge_trash(home)

    assert (gone["deleted"], gone["bytes"], gone["failed"]) == (2, 3200, 0)
    assert not list(trash.rglob("demo.mp4")) and not list(trash.rglob("t.png"))
    # Everything else is still there, byte for byte.
    assert legacy.read_bytes() == b"o" * 50
    assert (run / "files" / "out.txt").read_bytes() == b"r" * 77
    assert (run / M.CLEARED_RECORD_NAME).exists()
    assert _disk(trash) == (all_files - 2, all_bytes - 3200)
    # The card has nothing left to offer.
    after = _rows(home)
    assert (after["trash"]["files"], after["trash"]["bytes"]) == (0, 0)

    # THE UNDO: the copy set aside comes back from the trash.
    res = FM.put_back(meta, ws, home)
    assert res.trash_back == 1, res.left
    assert (ws / "bill copy.txt").read_bytes() == b"client bill " * 50


def test_a_second_press_with_nothing_cleared_deletes_nothing(tmp_path):
    home = tmp_path / "home"
    meta = _set_aside_a_copy(home, tmp_path / "ws")
    assert _rows(home)["trash"]["files"] == 0, "nothing the card may delete"
    gone = purge_trash(home)
    assert (gone["deleted"], gone["bytes"], gone["failed"]) == (0, 0, 0)
    assert Path(meta["moves"][0]["to"]).is_file()


def test_a_file_that_cannot_be_deleted_is_reported_not_claimed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _aged(home / "artifacts" / "a.mp4", 40, b"a" * 1000)
    stuck = _aged(home / "artifacts" / "b.mp4", 40, b"b" * 500)
    clear_media(home, 30)
    in_trash = next((home / TRASH_DIRNAME).rglob(stuck.name))

    real_unlink = os.unlink

    def refuse(path, *a, **kw):
        if Path(path).name == stuck.name:
            raise PermissionError(13, "in use by another program", str(path))
        return real_unlink(path, *a, **kw)

    monkeypatch.setattr(M.os, "unlink", refuse)
    gone = purge_trash(home)
    monkeypatch.undo()

    assert (gone["deleted"], gone["bytes"], gone["failed"]) == (1, 1000, 1)
    assert gone["errors"] and stuck.name in gone["errors"][0]
    assert in_trash.read_bytes() == b"b" * 500, "still on disk, and said so"
    assert (_rows(home)["trash"]["files"], _rows(home)["trash"]["bytes"]) == (1, 500)


def test_through_the_real_routes_the_users_files_survive_the_press(tmp_path):
    app = create_app(str(tmp_path))
    home = Path(app.state.platform.config.home)
    _aged(home / "artifacts" / "old.mp4", 40, b"v" * 7000)
    meta = _set_aside_a_copy(home, tmp_path / "ws")

    with TestClient(app) as c:
        done = c.post("/diagnostics/repair", json={"action": "clear_media", "older_than_days": 30})
        assert done.status_code == 200, done.text
        rep = c.get("/maintenance/storage").json()
        row = {r["dir"]: r for r in rep["categories"]}["trash"]
        assert (row["files"], row["bytes"]) == (1, 7000)

        purged = c.post("/diagnostics/repair", json={"action": "purge_trash"})
        assert purged.status_code == 200, purged.text
        body = purged.json()
        assert (body["deleted"], body["bytes"], body["failed"], body["ok"]) == (1, 7000, 0, True)

    assert Path(meta["moves"][0]["to"]).is_file(), "the set-aside copy is still in the trash"
    assert FM.put_back(meta, tmp_path / "ws", home).trash_back == 1


def test_media_cleared_by_an_older_version_is_counted_and_deleted(tmp_path):
    """v1.256.0..v1.772.0 moved media to trash/<stamp>/artifacts and
    trash/<stamp>/creative-thumbs. That exact layout is still the card's."""
    home = tmp_path / "home"
    stamp = home / TRASH_DIRNAME / "20250101-000000"
    _aged(stamp / "artifacts" / "renders" / "old.mp4", 400, b"o" * 600)
    _aged(stamp / "creative-thumbs" / "t.png", 400, b"t" * 40)
    meta = _set_aside_a_copy(home, tmp_path / "ws")

    row = _rows(home)["trash"]
    assert (row["files"], row["bytes"]) == (2, 640)

    gone = purge_trash(home)
    assert (gone["deleted"], gone["bytes"], gone["failed"]) == (2, 640, 0)
    assert not stamp.exists(), "the emptied stamp folder goes too"
    assert Path(meta["moves"][0]["to"]).is_file()
    assert FM.put_back(meta, tmp_path / "ws", home).trash_back == 1


def test_an_older_stamp_holding_anything_else_is_left_alone_whole(tmp_path):
    home = tmp_path / "home"
    trash = home / TRASH_DIRNAME
    keep = [
        # media and a cleared run moved in the same second
        _aged(trash / "20250101-000000" / "artifacts" / "a.mp4", 400, b"a" * 10),
        _aged(trash / "20250101-000000" / "cleared-runs" / "s1" / "files" / "x.txt", 400, b"x" * 10),
        # media and a stray file
        _aged(trash / "20250102-000000" / "artifacts" / "b.mp4", 400, b"b" * 10),
        _aged(trash / "20250102-000000" / "notes.txt", 400, b"n" * 10),
        # not a clear_media stamp: an agent's folder, a files_move stamp, a carry stamp
        _aged(trash / "agents-foo-20250103-000000" / "artifacts" / "c.mp4", 400, b"c" * 10),
        _aged(trash / "20250104-000000-ab12cd" / "artifacts" / "d.mp4", 400, b"d" * 10),
        _aged(trash / "20250105-000000-123456" / "creative-thumbs" / "e.png", 400, b"e" * 10),
        # a file (not a folder) named like a media folder
        _aged(trash / "20250106-000000" / "artifacts", 400, b"f" * 10),
    ]

    row = _rows(home)["trash"]
    assert (row["files"], row["bytes"]) == (0, 0)
    gone = purge_trash(home)
    assert (gone["deleted"], gone["bytes"], gone["failed"]) == (0, 0, 0)
    for p in keep:
        assert p.is_file(), p
