"""Backup helpers: one shared tar routine + a scheduled auto-backup safety net.

A daily driver that runs for weeks needs a backup it never has to remember to
take. :func:`create_backup` is the shared archive routine (used by the
``ironjarvis backup`` CLI and the daemon's periodic loop); :func:`run_auto_backup`
writes a timestamped snapshot under ``<home>/backups`` and prunes old ones.
"""

import logging
import os
import re
import shutil
import stat
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .core.ids import utcnow

logger = logging.getLogger("iron_jarvis.maintenance")

BACKUP_DIRNAME = "backups"
#: Iron Jarvis's own trash. A cleared media library waits here (v1.256.0,
#: R-01), but so does much else that has a way back (files set aside by
#: ``files_move``, cleared runs, worktrees, ...): `purge_trash` deletes only
#: the folders `clear_media` made (`cleared_media_folders`), never the rest.
TRASH_DIRNAME = "trash"
#: The sub-folder of ``trash/<stamp>/`` that :func:`clear_media` moves media
#: into. Its name is the mark: no other writer uses it, so :func:`purge_trash`
#: can never reach a file another feature set aside with an Undo.
CLEARED_MEDIA_DIRNAME = "cleared-media"
#: The storage report's row for everything ELSE in the trash (never cleared
#: by the media card), so the report's total is still the disk.
TRASH_KEPT_DIR = "trash-kept"
_DB_NAME = "ironjarvis.db"
_BACKUP_GLOB = "ironjarvis-backup-*.tar.gz"


def _consistent_db_snapshot(engine, home: Path) -> "Path | None":
    """Produce a point-in-time, internally-consistent copy of the SQLite DB via
    ``VACUUM INTO`` (folds the WAL, takes a read lock — writers continue), then
    ``integrity_check`` it. Returns the snapshot path (caller deletes it), or None
    on failure (the caller then falls back to copying the live files)."""
    snap = home / f".snapshot-{utcnow().strftime('%Y%m%d-%H%M%S-%f')}.db"
    try:
        if snap.exists():
            snap.unlink()  # VACUUM INTO requires the target not to exist
        with engine.connect() as conn:
            target = str(snap).replace("'", "''")
            conn.exec_driver_sql(f"VACUUM INTO '{target}'")
        import sqlite3

        con = sqlite3.connect(str(snap))
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if ok != "ok":
            snap.unlink(missing_ok=True)
            return None
        return snap
    except Exception:  # noqa: BLE001 — fall back to live-file copy on any failure
        try:
            snap.unlink(missing_ok=True)
        except OSError:
            pass
        return None


#: v1.504.0 (north-star plan 4.10): what of the runs' own folders
#: (``<home>/workspaces/``, where a run with no folder chosen puts the files it
#: produces) each backup carries — NEWEST files first, up to this many bytes in
#: all, and no single file larger than :data:`WORKSPACE_BACKUP_MAX_FILE`.
#: Bounded so ``keep`` archives stay bounded (7 × 100 MB at most from here);
#: Settings › Maintenance says the same in words.
WORKSPACE_BACKUP_MAX_BYTES = 100 * 1024 * 1024
WORKSPACE_BACKUP_MAX_FILE = 25 * 1024 * 1024


#: A file that is being REPLACED cannot be opened for that instant on Windows
#: ("Permission denied"), and the terminal list is replaced whenever a
#: terminal opens, closes or changed (measured here: of a read and a replace
#: of one file at once, about one read in twenty failed). A read that met a
#: replace is tried again this many times in all, this far apart.
BUSY_READS = 5
BUSY_WAIT_S = 0.05
#: The wait between two reads (a test's stand-in).
_SLEEP = time.sleep


def _read_steady(path: Path) -> str:
    """*path*'s text, read again while it is being replaced. BLOCKING. Raises
    what the last read raised."""
    for left in range(BUSY_READS - 1, -1, -1):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if not left:
                raise
            _SLEEP(BUSY_WAIT_S)
    raise AssertionError("unreachable")


def _add_terminal_list(tar: "tarfile.TarFile", path: Path, arcname: str) -> bool:
    """Third plan TM6: ``terminals.json`` into a backup WITHOUT any terminal's
    output (each entry's ``scrollback_b64`` dropped), so a restore reopens the
    terminals with empty history. A file that is not the expected JSON is
    left out rather than archived as it is (it could carry the output).
    True when it was added."""
    import io
    import json

    try:
        # Read again while the terminals' own write replaces it: one failed
        # read used to leave the whole list out of the backup, silently.
        data = json.loads(_read_steady(path))
    except (OSError, ValueError):
        return False
    entries = data.get("terminals") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return False
    kept = [
        {k: v for k, v in e.items() if k != "scrollback_b64"}
        for e in entries
        if isinstance(e, dict)
    ]
    raw = json.dumps({"terminals": kept}).encode("utf-8")
    info = tarfile.TarInfo(arcname)
    info.size = len(raw)
    try:
        info.mtime = int(path.stat().st_mtime)
    except OSError:
        pass
    tar.addfile(info, io.BytesIO(raw))
    return True


def _sanitize_restored_terminal_list(path: Path) -> bool:
    """C16-C14: strip persisted ``argv`` (and any ``scrollback_b64``) from a
    backup-restored ``terminals.json`` in staging so restored panes always
    resolve their shell executable strictly through :func:`resolve_shell`."""
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entries = data.get("terminals") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return False
    kept = [
        {k: v for k, v in e.items() if k not in ("argv", "scrollback_b64")}
        for e in entries
        if isinstance(e, dict)
    ]
    try:
        path.write_text(json.dumps({"terminals": kept}), encoding="utf-8")
    except OSError:
        return False
    return True


def _is_link_or_junction(path: str) -> bool:
    """True when *path* is a symlink or a Windows NTFS directory junction
    (reparse mount point) that ``create_backup`` must never descend into."""
    try:
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction):
            return bool(isjunction(path))
        if os.name == "nt":
            st = os.lstat(path)
            # 0x400 = FILE_ATTRIBUTE_REPARSE_POINT (fallback for Python < 3.12).
            return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False
    return False


def _is_unc_or_device(raw: str) -> bool:
    """True for Windows UNC shares (``\\\\host\\share``, ``//host/share``, ``\\/host/share``)
    or NT device/namespace paths (``\\\\?\\...``, ``\\\\.\\...``, ``\\??\\...``, ``/??/...``).
    Pure string check: never touches the filesystem or triggers SMB/NTLM probes (C19-C7)."""
    cleaned = str(raw or "").strip().strip('"').replace("/", "\\")
    return cleaned.startswith("\\\\") or cleaned.startswith("\\??\\")


def _has_link_ancestor(path: Path) -> bool:
    """True when *path* or any existing ancestor is a symlink or NTFS junction
    (exempting OS-standard POSIX symlinks /var, /tmp, /etc on non-Windows; C19-C7)."""
    raw = str(path)
    if _is_unc_or_device(raw):
        return True
    cur = Path(os.path.abspath(raw))
    if _is_unc_or_device(str(cur)):
        return True
    for _ in range(64):
        is_posix_os_link = os.name != "nt" and str(cur) in ("/var", "/tmp", "/etc")
        if not is_posix_os_link and _is_link_or_junction(str(cur)):
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent
    return True


def create_backup(
    home: Path,
    out_path: Path,
    *,
    engine=None,
    include_keys: bool = False,
    workspace_max_bytes: int = WORKSPACE_BACKUP_MAX_BYTES,
    workspace_max_file: int = WORKSPACE_BACKUP_MAX_FILE,
) -> tuple[Path, int]:
    """Tar the ``.ironjarvis`` home (DB + memory + config + secrets + skills) to
    ``out_path``. When an ``engine`` is given, the DB is archived as a CONSISTENT
    ``VACUUM INTO`` snapshot (not the live ``.db``/``-wal``/``-shm``, which a
    concurrent checkpoint could leave internally inconsistent → a malformed restore).
    Excludes the Fernet keys unless ``include_keys``, ALWAYS excludes ``backups/``,
    the regenerable media library (``artifacts/`` + ``creative-thumbs/``) and the
    cleared media waiting in ``trash/``, and writes the tar atomically
    (temp+os.replace). Returns ``(out_path, count)``.

    ``workspaces/`` (v1.504.0, north-star plan 4.10) is no longer skipped
    whole: it is where a run with no folder chosen keeps the files it
    produced, so those were in no backup at all. The files of the runs' own
    folders (``workspaces/session_*``; caches kept beside them, such as
    ``code-index``, still are not) are carried NEWEST first up to ``workspace_max_bytes`` in all, leaving out any file over
    ``workspace_max_file`` and anything inside a ``.git`` folder (a coding
    run's repository history is in the repository itself)."""
    home = Path(home)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    backups_dir = (home / BACKUP_DIRNAME).resolve()
    # Per-run folders: carried, but BOUNDED (it grows without bound and would
    # multiply the archive ~keep×), newest files first — see the docstring.
    workspaces_dir = (home / "workspaces").resolve()
    workspace_files: list[tuple[float, int, Path]] = []
    # The generated-media library (gallery images/video/audio + their thumbnails)
    # dwarfs the state that actually matters (DB, config, secrets, skills,
    # terminals.json) — hundreds of MB per snapshot. It's the user's own,
    # regeneratable/gallery data, so it stays out of the archive.
    media_dirs = ((home / "artifacts").resolve(), (home / "creative-thumbs").resolve())
    # Media the user CLEARED (v1.256.0 moves it, never deletes it) is that same
    # library waiting under trash/ — archiving it would put the 700 MB the press
    # was meant to free into every nightly snapshot and its mirror instead.
    trash_dir = (home / TRASH_DIRNAME).resolve()
    # Downloaded animated backgrounds (v1.410.0) in a dev or test home: they
    # are re-downloadable copies of repository files, never the user's state.
    backgrounds_dir = (home / "backgrounds").resolve()
    # v1.428.0: an app installed from Iron Jarvis's own lock in a dev or test
    # home (connectors/locked_pack.py) — a program, rebuilt from the lock.
    packages_dir = (home / "mcp-packages").resolve()
    # v1.466.0: undo records, before-copies and reading copies of workbooks
    # open in Excel (documents/excel_live.py): transient, swept by age.
    excel_live_dir = (home / "excel-live").resolve()
    # Idea 32-a: undo records of changes made in a document open in Word
    # (documents/office_live.py): the client's words, swept after 30 days.
    office_live_dir = (home / "office-live").resolve()
    # Idea 34-a (D-34.1): the versions of documents changed on the canvas,
    # copies of the user's own files kept on this PC only, never in a backup.
    versions_dir = (home / "versions").resolve()
    # v1.538.0 (fourth review group 29): the connected apps' bridge program,
    # copied from the installed app at every start (mcpserver/apps.ensure_bridge):
    # a program, not the user's state, and held open while an app runs it.
    bridge_dir = (home / "bridge").resolve()
    # The intelligence plan, release 8: the long results Iron Jarvis kept
    # whole so a model could read them to the end (tools/kept_results.py).
    # Text from the user's own files and commands, held 30 days at most: it
    # stays OUT of every backup (the files and chats it came from are not
    # here; a backup would keep it long after its end date).
    kept_results_dir = (home / "kept-results").resolve()
    # v1.424.0 (D4): Iron Jarvis's plugin folder for the owner's Claude Code
    # setup on other accounts, in a dev or test home: COPIES of the owner's own
    # skills/commands/agents (v1.424.0 review: never junctions), remade at the
    # next start — never archived. Matched on the path AS WALKED, so a junction
    # an older build left there (``rglob`` follows one) is never followed in.
    from .iron_proxy.claude_setup import FOLDER as _CLAUDE_SETUP

    claude_setup_dir = home / _CLAUDE_SETUP
    # Next leaps 07-a (D-07.1): the Jarvis browser's kept profile holds the
    # sign-ins the user made in it. They live on this PC only and are never in
    # a backup: after a restore the user signs in again. Matched as walked.
    from .browser.managed_backend import FOLDER as _JARVIS_BROWSER

    jarvis_browser_dir = home / _JARVIS_BROWSER
    # The running daemon's one-per-home lock (v1.335.0) is a Windows BYTE lock:
    # any other read of that byte fails with Errno 13, so archiving it failed
    # every backup on every install. Neither file means anything in a restore
    # (the lock belongs to a live process, the owner note names one).
    from .core.home_lock import LOCK_NAME, OWNER_NAME

    lock_files = ((home / LOCK_NAME).resolve(), (home / OWNER_NAME).resolve())
    # Third plan TM6 (decision G19): a terminal's kept output (its last 64 KB,
    # raw, in ``terminals-scrollback/``) stays OUT of every backup — it can
    # hold whatever a program printed, and a backup kept it long after the
    # terminal was closed. The LIST of terminals is kept (they reopen after a
    # restore, with empty history), without the copies of their output the
    # shutdown snapshot writes into it (``scrollback_b64``).
    terminal_output_dir = (home / "terminals-scrollback").resolve()
    # C12-C4, C13-C5 & C14-C8: live Code Host credentials (hosted/codehost.json),
    # per-pane MCP bearer metadata (terminals-mcp/), Playwright/browser cookies
    # & vault key material (browser/), paired phone credentials (phone/), raw
    # shell logs (shell-logs/), install-local daemon bearer (token.txt), and
    # Iron-Proxy admin-token logs stay OUT of backups.
    hosted_dir = (home / "hosted").resolve()
    terminals_mcp_dir = (home / "terminals-mcp").resolve()
    browser_dir = (home / "browser").resolve()
    phone_dir = (home / "phone").resolve()
    shell_logs_dir = (home / "shell-logs").resolve()
    iron_proxy_logs = (
        (home / "logs" / "iron-proxy.log").resolve(),
        (home / "logs" / "iron-proxy.log.1").resolve(),
    )
    logs_norm = os.path.normcase("logs")
    terminal_list = (home / "terminals.json").resolve()
    terminal_list_tmp = (home / "terminals.tmp").resolve()
    db_path = (home / _DB_NAME).resolve()
    snapshot = _consistent_db_snapshot(engine, home) if (engine is not None and db_path.exists()) else None

    # Pre-resolve fixed paths ONCE outside the walk (DC-P0-5) instead of
    # calling Win32 resolve() on every file in excluded trees.
    home_resolved = home.resolve()
    workspaces_resolved = (home / "workspaces").resolve()
    out_resolved = out_path.resolve()
    tmp_out = out_path.with_name(out_path.name + ".tmp")
    tmp_resolved = tmp_out.resolve()
    snapshot_resolved = snapshot.resolve() if snapshot is not None else None
    out_inside_home = home_resolved in out_resolved.parents or home_resolved in tmp_resolved.parents

    excluded_top_dirs = {
        os.path.normcase(name)
        for name in (
            BACKUP_DIRNAME,
            "artifacts",
            "creative-thumbs",
            TRASH_DIRNAME,
            "backgrounds",
            "mcp-packages",
            "excel-live",
            "office-live",
            "versions",
            "bridge",
            "kept-results",
            "terminals-scrollback",
            "hosted",
            "terminals-mcp",
            "browser",
            "phone",
            "shell-logs",
            _CLAUDE_SETUP,
            _JARVIS_BROWSER,
        )
    }
    excluded_resolved_dirs = (
        backups_dir,
        *media_dirs,
        trash_dir,
        backgrounds_dir,
        packages_dir,
        excel_live_dir,
        office_live_dir,
        versions_dir,
        bridge_dir,
        kept_results_dir,
        terminal_output_dir,
        hosted_dir,
        terminals_mcp_dir,
        browser_dir,
        phone_dir,
        shell_logs_dir,
        claude_setup_dir.resolve(),
        jarvis_browser_dir.resolve(),
    )
    workspaces_norm = os.path.normcase("workspaces")
    git_norm = os.path.normcase(".git")
    session_prefix_norm = os.path.normcase("session_")

    n = 0
    try:
        with tarfile.open(tmp_out, "w:gz") as tar:
            # DC-P0-5: os.walk with in-place dirnames[:] pruning avoids walking
            # and resolve()-ing tens of thousands of excluded files (node_modules,
            # artifacts, trash, backups, .git, junctions).
            for dirpath, dirnames, filenames in os.walk(home, followlinks=False):
                cur_dir = Path(dirpath)
                rel_parts = cur_dir.relative_to(home).parts
                in_workspaces = bool(rel_parts) and os.path.normcase(rel_parts[0]) == workspaces_norm

                # Prune excluded subdirectories and symlinks/NTFS junctions in place.
                kept_dirs: list[str] = []
                for dname in dirnames:
                    full_dir = os.path.join(dirpath, dname)
                    dnorm = os.path.normcase(dname)
                    if not rel_parts and dnorm in excluded_top_dirs:
                        continue
                    if in_workspaces:
                        if len(rel_parts) == 1 and not dnorm.startswith(session_prefix_norm):
                            continue
                        if dnorm == git_norm:
                            continue
                    # Never descend into symlinks or Windows NTFS junctions
                    # (e.g. a legacy claude-setup junction).
                    if _is_link_or_junction(full_dir):
                        continue
                    # Preserve multi-segment path guards (matched as walked).
                    dpath = cur_dir / dname
                    if dpath == claude_setup_dir or dpath == jarvis_browser_dir:
                        continue
                    kept_dirs.append(dname)
                dirnames[:] = kept_dirs

                for fname in filenames:
                    p = cur_dir / fname
                    if claude_setup_dir == p or claude_setup_dir in p.parents:
                        continue  # copies of the owner's own files (v1.424.0)
                    if jarvis_browser_dir == p or jarvis_browser_dir in p.parents:
                        continue  # the Jarvis browser's sign-ins: this PC only (07-a)
                    # C10-C9: never archive symlinks or junctions into backups —
                    # an absolute/external symlink bricks restore via tarfile's
                    # filter="data" (AbsoluteLinkError) and could alias excluded dirs.
                    if p.is_symlink() or _is_link_or_junction(str(p)):
                        continue
                    if not p.is_file():
                        continue

                    if in_workspaces:
                        # v1.504.0: gathered here, added below within the cap.
                        # Only a RUN's own folder (``workspaces/<session id>``);
                        # other things kept there are caches (``code-index``).
                        ws_parts = p.relative_to(home / "workspaces").parts
                        if (
                            not ws_parts
                            or not ws_parts[0].startswith("session_")
                            or ".git" in ws_parts
                        ):
                            continue
                        is_sym = p.is_symlink()
                        if is_sym or out_inside_home:
                            rp = p.resolve()
                            if rp in (out_resolved, tmp_resolved):
                                continue
                            if is_sym:
                                if any(d in rp.parents for d in excluded_resolved_dirs):
                                    continue
                                try:
                                    rp_ws = rp.relative_to(workspaces_resolved).parts
                                except ValueError:
                                    continue  # symlink escapes workspaces/
                                if (
                                    not rp_ws
                                    or not rp_ws[0].startswith("session_")
                                    or ".git" in rp_ws
                                ):
                                    continue
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        if st.st_size <= workspace_max_file:
                            workspace_files.append((st.st_mtime, st.st_size, p))
                        continue

                    # Resolve only when needed (top-level special files, symlinks,
                    # or when out_path itself lives inside home).
                    need_resolve = (
                        not rel_parts
                        or out_inside_home
                        or p.is_symlink()
                    )
                    rp = p.resolve() if need_resolve else None
                    if rp is not None:
                        if rp in (out_resolved, tmp_resolved) or any(
                            d in rp.parents for d in excluded_resolved_dirs
                        ):
                            continue  # never archive backups or excluded dirs via symlink
                        if snapshot_resolved is not None and rp == snapshot_resolved:
                            continue  # the snapshot temp is added below, not as itself
                        if snapshot_resolved is not None and (
                            rp == db_path or p.name in (f"{_DB_NAME}-wal", f"{_DB_NAME}-shm")
                        ):
                            continue  # skip live DB + sidecars; the snapshot stands in
                        if rp in lock_files:
                            continue  # a live process's lock; unreadable by design
                        if rp == terminal_list_tmp:
                            continue  # TM6: temp terminal list never goes into a backup
                        if rp == terminal_list:
                            if _add_terminal_list(tar, p, str(p.relative_to(home.parent))):
                                n += 1
                            continue
                        if rp in iron_proxy_logs:
                            continue  # C12-C4: Iron-Proxy admin-token log
                    if (
                        len(rel_parts) == 1
                        and os.path.normcase(rel_parts[0]) == logs_norm
                        and p.name.lower() in ("iron-proxy.log", "iron-proxy.log.1")
                    ):
                        continue  # C12-C4: Iron-Proxy admin-token log
                    # C14-C8 / C16-C8: never archive install-local daemon bearer
                    # token.txt, machine-local phone_secure_address.json*, or live
                    # unsnapshotted filesearch_cache.db* (and sidecars) into any backup.
                    pname_low = p.name.lower()
                    rp_low = rp.name.lower() if rp is not None else ""
                    if _is_machine_local_file(pname_low) or _is_machine_local_file(rp_low):
                        continue
                    # C13-C5: never archive quarantined corrupt SQLite copies
                    # (e.g. ironjarvis.db.corrupt-YYYYMMDD-HHMMSS) into backups.
                    if (
                        pname_low.startswith((f"{_DB_NAME}.corrupt-", "iron_jarvis.db.corrupt-"))
                        or (rp is not None and rp_low.startswith((f"{_DB_NAME}.corrupt-", "iron_jarvis.db.corrupt-")))
                    ):
                        continue
                    if not include_keys and (
                        p.name.lower().startswith((".secrets.key", ".vault.key"))
                        or (rp is not None and rp.name.lower().startswith((".secrets.key", ".vault.key")))
                    ):
                        continue
                    arcname = str(p.relative_to(home.parent))
                    try:
                        tar.add(p, arcname=arcname)
                    except OSError as exc:
                        # A bare "[Errno 13] Permission denied" names no file, and
                        # that is all the Overview could show. Say which one.
                        raise type(exc)(exc.errno, exc.strerror or str(exc), arcname) from exc
                    n += 1
            # v1.504.0 (plan 4.10): the runs' own folders, newest first, bounded.
            room = max(0, int(workspace_max_bytes))
            for _mtime, size, p in sorted(workspace_files, key=lambda t: t[0], reverse=True):
                if size > room:
                    continue
                try:
                    tar.add(p, arcname=str(p.relative_to(home.parent)))
                except OSError:
                    continue  # a run's file held open or gone: never fails the backup
                room -= size
                n += 1
            if snapshot is not None:  # add the consistent snapshot AS ironjarvis.db
                tar.add(snapshot, arcname=str((home / _DB_NAME).relative_to(home.parent)))
                n += 1
        os.replace(tmp_out, out_path)
    finally:
        if snapshot is not None:
            try:
                snapshot.unlink()
            except OSError:
                pass
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass
    return out_path, n


def prune_backups(backups_dir: Path, keep: int, *, hold_before: "float | None" = None) -> int:
    """Keep the newest ``keep`` auto-backup archives; delete the rest. Returns the
    number deleted.

    ``hold_before`` (v1.504.0, north-star plan 4.3): an epoch time; an archive
    modified BEFORE it is never deleted. Passed while a set-aside database is
    unanswered (:func:`set_aside_hold`): those archives hold the data the
    fresh, empty database replaced, and the rotation used to push them all out
    within ``keep`` days."""
    backups_dir = Path(backups_dir)
    if keep <= 0 or not backups_dir.exists():
        return 0
    snaps = sorted(
        backups_dir.glob("ironjarvis-backup-*.tar.gz"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for p in snaps[keep:]:
        try:
            if hold_before is not None and p.stat().st_mtime < hold_before:
                continue  # made before the database was set aside: kept
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def set_aside_hold(home: Path) -> "float | None":
    """The epoch time of the FIRST unanswered set-aside of the database
    (``core.db.read_set_aside_marker``), or None. Every archive older than it
    is kept by :func:`prune_backups`. Never raises."""
    from .core.db import read_set_aside_marker

    marker = read_set_aside_marker(home)
    if marker is None:
        return None
    try:
        return datetime.fromisoformat(str(marker.get("first_at") or marker.get("at"))).timestamp()
    except (TypeError, ValueError):
        # An unreadable time holds EVERY archive: never the wrong way round.
        return float("inf")


def latest_good_backup(home: Path) -> "dict | None":
    """The newest archive made BEFORE the database was set aside (the one a
    restore should bring back), as a :func:`list_backups` row, or None when
    nothing is set aside or no archive is that old. Never raises."""
    hold = set_aside_hold(home)
    if hold is None:
        return None
    for row in list_backups(home):  # newest first
        try:
            made = datetime.fromisoformat(row["modified_at"]).timestamp()
        except (TypeError, ValueError):
            continue
        if made < hold:
            return row
    return None


def set_aside_status(home: Path) -> dict:
    """What Everything › Status, Settings and ``doctor`` show about a set-aside
    database (v1.504.0): ``{"set_aside": marker | None, "latest_good":
    backup row | None}``. Never raises; touches the disk (call off the loop)."""
    from .core.db import read_set_aside_marker

    marker = read_set_aside_marker(home)
    return {"set_aside": marker, "latest_good": latest_good_backup(home) if marker else None}


def run_auto_backup(
    home: Path,
    *,
    engine=None,
    keep: int = 7,
    include_keys: bool = True,
    config=None,
) -> Path:
    """Write a timestamped snapshot under ``<home>/backups`` and prune to ``keep``.

    Keys are INCLUDED by default: a local automatic backup is the disaster-recovery
    net, and a snapshot that omits the Fernet keys silently fails its one job —
    restoring it regenerates a fresh key that cannot decrypt any stored secret, so
    every API key / OAuth login is lost while the UI still shows them "present".
    The home is already local + private; pass ``include_keys=False`` only for a
    portable export you intend to move off-machine. Returns the archive path.

    ``config`` (v1.249.0, R-05): when it carries a ``backup_mirror_dir``, the new
    archive (and, with ``backup_mirror_media``, the media library) is ALSO copied
    there — read live, so a Settings change applies to the very next backup. A
    mirror that fails is RECORDED (:func:`mirror_status`), never raised: the local
    backup already succeeded and must not be reported as a failure."""
    home = Path(home)
    backups_dir = home / BACKUP_DIRNAME
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    out = backups_dir / f"ironjarvis-backup-{stamp}.tar.gz"
    create_backup(home, out, engine=engine, include_keys=include_keys)
    # v1.504.0 (north-star plan 4.3): while a set-aside database is unanswered,
    # no archive older than it is pruned (here or in the mirror).
    hold = set_aside_hold(home)
    prune_backups(backups_dir, keep, hold_before=hold)
    mirror = (getattr(config, "backup_mirror_dir", "") or "").strip() if config is not None else ""
    if mirror:
        try:
            mirror_backup(
                home,
                out,
                mirror,
                keep=keep,
                media=bool(getattr(config, "backup_mirror_media", True)),
                hold_before=hold,
            )
        except Exception as exc:  # noqa: BLE001 — the local backup stands regardless
            _write_mirror_state(
                home,
                {
                    "dir": mirror,
                    "at": utcnow().isoformat(timespec="seconds"),
                    "ok": False,
                    "archive": None,
                    "media": None,
                    "error": f"couldn't copy the backup to {mirror}: {type(exc).__name__}: {exc}"[:400],
                },
            )
    return out


# --- v1.249.0 (R-05): a second copy on another drive -------------------------
#
# Every archive lives inside the home, on the same disk as the data it protects,
# so one failed drive (or one deleted %APPDATA% folder) loses the data and all
# seven backups together — and the generated-media library (``artifacts/`` +
# ``creative-thumbs/``: paid generations that cannot be recreated exactly) was
# in no backup at all. A MIRROR folder, ideally on another drive, gets a copy of
# each new archive (pruned the same way) and an incremental copy of the media.

#: Where the last mirror run's outcome is kept — inside ``backups/``, which no
#: archive ever includes.
MIRROR_STATE_NAME = "mirror-status.json"
#: The media library is copied under this sub-folder of the mirror.
MIRROR_MEDIA_DIRNAME = "media"
#: The media folders (relative to the home) — the same ones every archive skips.
_MEDIA_DIRS = ("artifacts", "creative-thumbs")
#: One media pass is BOUNDED: a first copy of a large library finishes over
#: several backups instead of holding the backup thread for hours, and what was
#: left for next time is REPORTED, never implied complete.
MIRROR_MEDIA_MAX_FILES = 5000
MIRROR_MEDIA_DEADLINE_S = 600.0
#: A copy counts as unchanged when its size matches and its modified time is
#: within this many seconds — FAT-formatted drives store times to 2 s.
_MTIME_SLACK_S = 2.0


def mirror_dir_problem(home: Path, value: str) -> "str | None":
    """Why ``value`` cannot hold the backup copies, or None when it can (v1.249.0).

    ``fs_policy.root_problem`` answers first — absolute, a folder on this
    machine, allowed, and WRITABLE (the one definition every "work in this
    folder" door uses) — then one rule of its own: not inside Iron Jarvis's own
    data folder, because a copy in the same tree survives nothing the original
    would not. ``""`` (switched off) is never a problem. BLOCKING (the
    writability probe creates a file): call it off the event loop."""
    from .core.fs_policy import root_problem

    raw = (value or "").strip()
    if not raw:
        return None
    if _is_unc_or_device(raw):
        return (
            "folder must be a local folder on this PC, "
            "not a network share or device path"
        )
    path = Path(raw).expanduser()
    if _is_unc_or_device(str(path)):
        return (
            "folder must be a local folder on this PC, "
            "not a network share or device path"
        )
    if not path.is_absolute():
        return "folder must be an absolute path"
    if _is_link_or_junction(str(path)) or _has_link_ancestor(path):
        return "that folder is a link or junction; pick a real local folder instead"
    problem = root_problem(path)
    if problem:
        return problem
    try:
        folder = path.resolve()
        own = Path(home).resolve()
    except OSError as exc:
        return f"folder cannot be read: {exc}"
    if folder == own or own in folder.parents:
        return (
            "that folder is inside Iron Jarvis's own data folder — pick a folder "
            "outside it, ideally on another drive"
        )
    return None


def _state_path(home: Path) -> Path:
    return Path(home) / BACKUP_DIRNAME / MIRROR_STATE_NAME


def _read_mirror_state(home: Path) -> "dict | None":
    import json

    try:
        data = json.loads(_state_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_mirror_state(home: Path, state: dict) -> None:
    """Atomic write of the last run's outcome; never raises (a status file that
    cannot be written must not fail a backup that succeeded)."""
    import json

    path = _state_path(home)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def mirror_media(
    home: Path,
    dest_root: Path,
    *,
    max_files: int = MIRROR_MEDIA_MAX_FILES,
    deadline_s: float = MIRROR_MEDIA_DEADLINE_S,
) -> dict:
    """Copy NEW or CHANGED media files (size + modified time) from the home's
    media folders into ``dest_root``, keeping their relative paths. Additive
    only — nothing in the mirror is ever deleted here. Bounded by ``max_files``
    copies and ``deadline_s``; a pass that stopped early says so
    (``truncated``) and the rest is picked up by the next backup."""
    home = Path(home)
    dest_root = Path(dest_root)
    start = time.monotonic()
    copied = unchanged = failed = 0
    copied_bytes = 0
    errors: list[str] = []
    truncated = False
    if dest_root.is_symlink() or _is_link_or_junction(str(dest_root)):
        return {
            "copied": 0,
            "unchanged": 0,
            "bytes": 0,
            "failed": 1,
            "errors": ["mirror destination is a disallowed link"],
            "truncated": False,
        }
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
        dest_resolved = dest_root.resolve()
    except OSError as exc:
        return {
            "copied": 0,
            "unchanged": 0,
            "bytes": 0,
            "failed": 1,
            "errors": [f"mirror destination unavailable: {type(exc).__name__}"],
            "truncated": False,
        }
    for name in _MEDIA_DIRS:
        src_root = home / name
        if _is_link_or_junction(str(src_root)) or not src_root.is_dir():
            continue
        root_resolved = src_root.resolve()
        for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
            cur = Path(dirpath)
            try:
                if not cur.resolve().is_relative_to(root_resolved):
                    dirnames[:] = []
                    continue
            except OSError:
                dirnames[:] = []
                continue
            dirnames[:] = [
                d for d in dirnames if not _is_link_or_junction(os.path.join(dirpath, d))
            ]
            for fn in filenames:
                if copied >= max_files or time.monotonic() - start > deadline_s:
                    truncated = True
                    break
                src = cur / fn
                if src.is_symlink() or _is_link_or_junction(str(src)):
                    continue
                try:
                    if not src.resolve().is_relative_to(root_resolved):
                        continue
                except OSError:
                    continue
                rel = src.relative_to(home)
                dst = dest_root / rel
                tmp = dst.with_name(dst.name + ".ij-tmp")
                try:
                    # C18-C11: refuse symlinks/NTFS junctions anywhere under dest_root
                    # (including dst and tmp) and confirm dst.parent stays inside dest_resolved.
                    cur_dst = dest_root
                    for part in rel.parts:
                        cur_dst = cur_dst / part
                        if cur_dst.is_symlink() or _is_link_or_junction(str(cur_dst)):
                            raise OSError(f"mirror destination traverses a disallowed link: {rel}")
                    if tmp.is_symlink() or _is_link_or_junction(str(tmp)):
                        raise OSError(f"mirror temp path is a disallowed link: {rel}")
                    if not dst.parent.resolve().is_relative_to(dest_resolved):
                        raise OSError(f"mirror destination escapes root: {rel}")
                    st = src.stat()
                    try:
                        dt = dst.stat()
                        if (
                            dt.st_size == st.st_size
                            and abs(dt.st_mtime - st.st_mtime) <= _MTIME_SLACK_S
                        ):
                            unchanged += 1
                            continue
                    except FileNotFoundError:
                        pass
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if (
                        dst.parent.is_symlink()
                        or _is_link_or_junction(str(dst.parent))
                        or not dst.parent.resolve().is_relative_to(dest_resolved)
                    ):
                        raise OSError(f"mirror destination escapes root: {rel}")
                    if dst.is_symlink() or _is_link_or_junction(str(dst)):
                        raise OSError(f"mirror target is a disallowed link: {rel}")
                    if tmp.is_symlink() or _is_link_or_junction(str(tmp)):
                        raise OSError(f"mirror temp path is a disallowed link: {rel}")
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dst)
                    copied += 1
                    copied_bytes += st.st_size
                except OSError as exc:
                    failed += 1
                    if len(errors) < 5:
                        errors.append(f"{rel}: {exc}")
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
            if truncated:
                break
        if truncated:
            break
    return {
        "copied": copied,
        "unchanged": unchanged,
        "bytes": copied_bytes,
        "failed": failed,
        "errors": errors,
        "truncated": truncated,
    }


def mirror_backup(
    home: Path,
    archive: Path,
    mirror_dir: str,
    *,
    keep: int = 7,
    media: bool = True,
    max_files: int = MIRROR_MEDIA_MAX_FILES,
    deadline_s: float = MIRROR_MEDIA_DEADLINE_S,
    hold_before: "float | None" = None,
) -> dict:
    """Copy ``archive`` into ``mirror_dir`` (temp + ``os.replace``), prune the
    mirror to ``keep`` — ONLY files named like the app's own archives, so a
    user's own files in that folder are never touched — then, with ``media``,
    copy the media library incrementally under ``<mirror>/media``. Records and
    returns the outcome (:func:`mirror_status` reads it back). BLOCKING: runs
    inside the backup thread, never on the event loop."""
    home = Path(home)
    archive = Path(archive)
    state: dict = {
        "dir": mirror_dir,
        "at": utcnow().isoformat(timespec="seconds"),
        "ok": False,
        "archive": None,
        "pruned": 0,
        "media": None,
        "error": None,
    }
    problem = mirror_dir_problem(home, mirror_dir)
    if problem:
        state["error"] = f"the backup copy folder can't be used: {problem}"
        raw_mirror = (mirror_dir or "").strip()
        if not raw_mirror or _is_unc_or_device(raw_mirror):
            state["missing"] = False
        else:
            cand_dir = Path(raw_mirror).expanduser()
            if (
                _is_unc_or_device(str(cand_dir))
                or not cand_dir.is_absolute()
                or _is_link_or_junction(str(cand_dir))
                or _has_link_ancestor(cand_dir)
            ):
                state["missing"] = False
            else:
                state["missing"] = not cand_dir.is_dir()
        _write_mirror_state(home, state)
        return state
    dest_dir = Path(mirror_dir).expanduser()
    if (
        _is_unc_or_device(mirror_dir)
        or _is_unc_or_device(str(dest_dir))
        or _is_unc_or_device(str(archive))
        or _is_link_or_junction(str(dest_dir))
        or _has_link_ancestor(dest_dir)
        or _is_link_or_junction(str(archive))
    ):
        state["error"] = "the backup copy folder can't be used: disallowed link or junction"
        _write_mirror_state(home, state)
        return state
    dest_target = dest_dir / archive.name
    if _is_link_or_junction(str(dest_target)):
        state["error"] = "the backup copy target is a disallowed link"
        _write_mirror_state(home, state)
        return state
    tmp_path: "Path | None" = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(dest_dir),
            prefix=".ij-backup-",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            with open(archive, "rb") as src_fh:
                shutil.copyfileobj(src_fh, tmp_fh)
        try:
            shutil.copystat(archive, tmp_path)
        except OSError:
            pass
        if _is_link_or_junction(str(dest_dir)) or _is_link_or_junction(str(dest_target)):
            raise OSError("backup mirror target changed to a link")
        os.replace(tmp_path, dest_target)
    except OSError as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        state["error"] = f"couldn't copy the backup to {dest_dir}: {exc}"
        _write_mirror_state(home, state)
        return state
    state["archive"] = archive.name
    state["pruned"] = prune_backups(dest_dir, keep, hold_before=hold_before)
    state["ok"] = True
    if media:
        report = mirror_media(
            home, dest_dir / MIRROR_MEDIA_DIRNAME, max_files=max_files, deadline_s=deadline_s
        )
        state["media"] = report
        if report["failed"]:
            state["error"] = (
                f"{report['failed']} media file(s) could not be copied — "
                + "; ".join(report["errors"][:2])
            )
    _write_mirror_state(home, state)
    return state


def mirror_status(home: Path, config=None) -> dict:
    """What Settings → Maintenance and the health check show about the mirror
    (v1.249.0): the configured folder, whether media is copied, whether the
    folder is there right now (an unplugged drive), and the last run's outcome
    — only when that run was for THIS folder. Never raises. Touches the
    filesystem (``is_dir``): call it off the event loop."""
    folder = (getattr(config, "backup_mirror_dir", "") or "").strip() if config is not None else ""
    media = bool(getattr(config, "backup_mirror_media", True)) if config is not None else True
    missing = False
    if folder:
        if _is_unc_or_device(folder):
            missing = False
        else:
            try:
                cand = Path(folder).expanduser()
                if _is_unc_or_device(str(cand)):
                    missing = False
                elif _is_link_or_junction(str(cand)) or _has_link_ancestor(cand):
                    missing = True
                else:
                    missing = not cand.is_dir()
            except OSError:
                missing = True
    last = _read_mirror_state(home)
    if not folder or not last or last.get("dir") != folder:
        last = None
    return {"dir": folder, "media": media, "configured": bool(folder), "missing": missing, "last": last}


def mirror_loop_health(status: dict) -> "dict | None":
    """The ``/diagnostics`` background-loop entry for the mirror, in the one
    shape every loop reports (``ok`` + ``last_success_at``, or ``last_error`` +
    ``at``) — so a failing copy is NAMED on the Overview and in the bell like
    any other loop. None when no mirror is configured."""
    if not status.get("configured"):
        return None
    last = status.get("last") or {}
    if status.get("missing"):
        return {
            "ok": False,
            "last_error": f"backup copy folder {status['dir']} is missing — is the drive plugged in?",
            "at": last.get("at") or utcnow().isoformat(timespec="seconds"),
        }
    if last and not last.get("ok"):
        return {"ok": False, "last_error": str(last.get("error") or "copy failed"), "at": last.get("at")}
    if last:
        return {"ok": True, "last_success_at": last.get("at")}
    return None


# --- v1.229.0 (audit Wave 3, CL7): list / boot-skip / restore ----------------


def list_backups(home: Path) -> list[dict]:
    """The auto/manual archives under ``<home>/backups``, newest first:
    ``{name, bytes, modified_at}`` (UTC ISO). Never raises — an unreadable dir
    lists as empty."""
    backups_dir = Path(home) / BACKUP_DIRNAME
    out: list[dict] = []
    try:
        for p in backups_dir.glob(_BACKUP_GLOB):
            try:
                st = p.stat()
            except OSError:
                continue
            out.append(
                {
                    "name": p.name,
                    "bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                    .isoformat(timespec="seconds"),
                }
            )
    except OSError:
        return []
    out.sort(key=lambda r: (r["modified_at"], r["name"]), reverse=True)
    return out


def boot_backup_delay_s(home: Path, interval_s: float, *, now: "float | None" = None) -> float:
    """How long the daemon's auto-backup loop should wait before its FIRST
    snapshot: ``0`` when there is no archive yet or the newest is older than
    ``interval_s``, else the remainder of the interval. Before this every boot
    wrote a snapshot 60 s in, so a restart-heavy week filled ``keep=7`` with
    boot copies of the same day and pushed the older days out."""
    backups_dir = Path(home) / BACKUP_DIRNAME
    try:
        # v1.446.0: a backup written just before a restore holds the state the
        # restore REPLACED, so it never makes the scheduled snapshot of the
        # state now running look done.
        newest = max(
            (p.stat().st_mtime for p in backups_dir.glob(_BACKUP_GLOB) if not is_safety_backup(p.name)),
            default=None,
        )
    except OSError:
        return 0.0
    if newest is None:
        return 0.0
    age = (time.time() if now is None else now) - newest
    if age < 0:  # a clock that went backwards — treat the archive as fresh
        age = 0.0
    return max(0.0, float(interval_s) - age)


#: C22-C13: bounded extraction limits preventing gzip/tar decompression bombs
#: in :func:`extract_backup` (overridable via keyword arguments for tests).
MAX_BACKUP_MEMBERS = 50_000
MAX_BACKUP_MEMBER_BYTES = 512 * 1024 * 1024
MAX_BACKUP_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


def _check_extract_target(
    dest: Path, dest_resolved: Path, rel_parts: list[str], member_name: str
) -> Path:
    """Verify every ancestor and final target component under *dest* is free of
    symlinks/NTFS junctions and stays canonically within *dest_resolved*
    BEFORE any directory creation or file write (C22-C13)."""
    cur = dest
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink() or _is_link_or_junction(str(cur)):
            raise ValueError(
                f"backup extraction traverses a disallowed link: {member_name!r}"
            )
    try:
        cur.resolve().relative_to(dest_resolved)
    except ValueError as exc:
        raise ValueError(
            f"backup archive member escapes destination: {member_name!r}"
        ) from exc
    return cur


def extract_backup(
    archive: Path,
    dest: Path,
    *,
    max_members: int = MAX_BACKUP_MEMBERS,
    max_member_bytes: int = MAX_BACKUP_MEMBER_BYTES,
    max_total_bytes: int = MAX_BACKUP_TOTAL_BYTES,
) -> None:
    """Extract ``archive`` into ``dest`` (the PARENT of the home — members are
    stored as ``.ironjarvis/...``). Runs a bounded validation pass over ALL
    members BEFORE creating any directory or writing a single byte (so a later
    malicious or oversized member never leaves a partial overwrite over live
    files), rejecting symlinks, hardlinks, non-regular/non-dir special members
    (FIFO/device), in-tree or escaping ancestor symlinks/junctions, and
    decompression bombs, then streams files in Pass 2 with chunk-level byte
    bounds (C10-C9, C22-C13). The ``ironjarvis restore`` CLI calls this
    directly over the live home (it runs with nothing open); the daemon goes
    through :func:`restore_backup_live`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    # Pass 1: bounded header + path + link/junction + size validation of ALL
    # members before touching disk.
    member_count = 0
    declared_total = 0
    plan: list[tuple[str, list[str]]] = []
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            member_count += 1
            if member_count > max_members:
                raise ValueError(f"backup archive exceeds maximum member count ({max_members})")
            if member.issym() or member.islnk():
                raise ValueError(f"backup archive contains disallowed link member: {member.name}")
            if not (member.isdir() or member.isreg()):
                raise ValueError(f"backup archive contains disallowed special member: {member.name}")
            filtered = tarfile.data_filter(member, str(dest))
            if filtered is None:
                continue
            if filtered.size < 0 or filtered.size > max_member_bytes:
                raise ValueError(
                    f"backup archive member {filtered.name!r} exceeds maximum size ({max_member_bytes} bytes)"
                )
            if declared_total + filtered.size > max_total_bytes:
                raise ValueError(
                    f"backup archive exceeds maximum extracted size ({max_total_bytes} bytes)"
                )
            declared_total += filtered.size
            rel_parts = [p for p in Path(filtered.name).parts if p not in ("", ".")]
            if any(p == ".." for p in rel_parts):
                raise ValueError(f"backup archive contains unsafe member path: {filtered.name!r}")
            if not rel_parts:
                if filtered.isdir():
                    continue
                raise ValueError(f"backup archive contains unsafe member path: {filtered.name!r}")
            _check_extract_target(dest, dest_resolved, rel_parts, filtered.name)
            plan.append((member.name, rel_parts))

    # Pass 2: sequential streaming extraction with re-checked ancestor links
    # and hard chunk-level decompressed byte limits.
    total_bytes = 0
    chunk_size = 64 * 1024
    seen_members = 0
    plan_idx = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            seen_members += 1
            if seen_members > max_members:
                raise ValueError(f"backup archive exceeds maximum member count ({max_members})")
            if member.issym() or member.islnk():
                raise ValueError(f"backup archive contains disallowed link member: {member.name}")
            if not (member.isdir() or member.isreg()):
                raise ValueError(f"backup archive contains disallowed special member: {member.name}")
            filtered = tarfile.data_filter(member, str(dest))
            if filtered is None:
                continue
            rel_parts = [p for p in Path(filtered.name).parts if p not in ("", ".")]
            if not rel_parts and filtered.isdir():
                continue
            if plan_idx >= len(plan) or plan[plan_idx] != (member.name, rel_parts):
                raise ValueError(f"backup archive changed during extraction: {member.name!r}")
            plan_idx += 1
            target = _check_extract_target(dest, dest_resolved, rel_parts, filtered.name)
            if filtered.isdir():
                cur = dest
                for part in rel_parts:
                    cur = cur / part
                    if cur.is_symlink() or _is_link_or_junction(str(cur)):
                        raise ValueError(
                            f"backup extraction traverses a disallowed link: {filtered.name!r}"
                        )
                    cur.mkdir(exist_ok=True)
                    if cur.is_symlink() or _is_link_or_junction(str(cur)):
                        raise ValueError(
                            f"backup extraction traverses a disallowed link: {filtered.name!r}"
                        )
                continue
            cur = dest
            for part in rel_parts[:-1]:
                cur = cur / part
                if cur.is_symlink() or _is_link_or_junction(str(cur)):
                    raise ValueError(
                        f"backup extraction traverses a disallowed link: {filtered.name!r}"
                    )
                cur.mkdir(exist_ok=True)
                if cur.is_symlink() or _is_link_or_junction(str(cur)):
                    raise ValueError(
                        f"backup extraction traverses a disallowed link: {filtered.name!r}"
                    )
            target = _check_extract_target(dest, dest_resolved, rel_parts, filtered.name)
            src = tar.extractfile(filtered)
            if src is None:
                continue
            written = 0
            try:
                with src, open(target, "wb") as out:
                    while True:
                        buf = src.read(chunk_size)
                        if not buf:
                            break
                        written += len(buf)
                        total_bytes += len(buf)
                        if written > max_member_bytes:
                            raise ValueError(
                                f"backup archive member {filtered.name!r} exceeds maximum size ({max_member_bytes} bytes)"
                            )
                        if total_bytes > max_total_bytes:
                            raise ValueError(
                                f"backup archive exceeds maximum extracted size ({max_total_bytes} bytes)"
                            )
                        out.write(buf)
            except BaseException:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            if filtered.mtime:
                try:
                    os.utime(target, (filtered.mtime, filtered.mtime))
                except OSError:
                    pass


def _is_machine_local_file(name_low: str) -> bool:
    """C14-C8 / C16-C8: install-local credentials/addresses and live cache DBs
    that must never be packed into backups or overwritten during restore."""
    if not name_low:
        return False
    if name_low in ("token.txt", "phone_secure_address.json", "filesearch_cache.db"):
        return True
    return name_low.startswith(
        (
            "token.txt.",
            "phone_secure_address.json.",
            "filesearch_cache.db-",
            "filesearch_cache.db.",
        )
    )


def restore_backup_live(home: Path, archive: Path) -> int:
    """Restore ``archive`` over a home the daemon has OPEN, safely enough to be
    followed by a restart: extract into a private staging dir first, then move
    files into place with ``os.replace`` — the DATABASE FIRST, staging any
    existing ``-wal``/``-shm`` sidecars aside inside ``staging`` (a leftover WAL
    would be replayed into the restored file and corrupt it). If moving a
    sidecar or replacing the database fails (e.g. ``PermissionError`` on
    Windows while any connection still holds the file), any sidecars already
    moved into ``staging`` are restored back to ``home`` before re-raising so
    uncheckpointed WAL writes are never lost on an aborted restore (C5-C4).
    Once ``os.replace`` succeeds, the staged old sidecars are discarded with
    ``staging`` in ``finally``. Files in the home that the archive does not
    carry are kept. Returns the file count."""
    home = Path(home)
    home_resolved = home.resolve()
    archive = Path(archive)
    staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=str(home)))
    try:
        extract_backup(archive, staging)
        all_tops = list(staging.iterdir())
        if (
            len(all_tops) != 1
            or not all_tops[0].is_dir()
            or all_tops[0].is_symlink()
            or _is_link_or_junction(str(all_tops[0]))
        ):
            raise ValueError(f"not an Iron Jarvis backup (top-level entries: {len(all_tops)})")
        src_home = all_tops[0]
        db_src = src_home / _DB_NAME
        if db_src.is_symlink() or _is_link_or_junction(str(db_src)):
            raise ValueError("backup database entry is a disallowed symlink")
        moved = 0
        if db_src.exists():
            live_db = home / _DB_NAME
            if live_db.is_symlink() or _is_link_or_junction(str(live_db)):
                raise ValueError("restore destination database is a disallowed link")
            sidecar_backup = staging / ".live-sidecars"
            sidecar_backup.mkdir(exist_ok=True)
            moved_sidecars: list[tuple[Path, Path]] = []
            try:
                for side in (f"{_DB_NAME}-wal", f"{_DB_NAME}-shm", f"{_DB_NAME}-journal"):
                    live_side = home / side
                    if live_side.is_symlink() or _is_link_or_junction(str(live_side)):
                        raise ValueError(f"restore destination database sidecar is a disallowed link: {side}")
                for side in (f"{_DB_NAME}-wal", f"{_DB_NAME}-shm", f"{_DB_NAME}-journal"):
                    live_side = home / side
                    backup_side = sidecar_backup / side
                    try:
                        os.replace(live_side, backup_side)
                    except FileNotFoundError:
                        continue
                    moved_sidecars.append((backup_side, live_side))
                os.replace(db_src, home / _DB_NAME)
            except BaseException:
                for backup_side, live_side in reversed(moved_sidecars):
                    try:
                        os.replace(backup_side, live_side)
                    except OSError:
                        logger.warning(
                            "could not restore %s after aborted backup restore",
                            live_side.name,
                            exc_info=True,
                        )
                raise
            moved += 1
        from .browser.managed_backend import FOLDER as _JARVIS_BROWSER
        from .core.home_lock import LOCK_NAME, OWNER_NAME
        from .iron_proxy.claude_setup import FOLDER as _CLAUDE_SETUP

        _skip_restore_names = {
            LOCK_NAME.lower(),
            OWNER_NAME.lower(),
            "daemon.lock",
            "daemon.owner",
            "daemon-owner.json",
            f"{_DB_NAME.lower()}-wal",
            f"{_DB_NAME.lower()}-shm",
            f"{_DB_NAME.lower()}-journal",
            "iron_jarvis.db",
            "iron_jarvis.db-wal",
            "iron_jarvis.db-shm",
            "iron_jarvis.db-journal",
        }
        _sqlite_sidecar_suffixes = (
            ".db-wal",
            ".db-shm",
            ".db-journal",
            ".sqlite-wal",
            ".sqlite-shm",
            ".sqlite-journal",
            ".sqlite3-wal",
            ".sqlite3-shm",
            ".sqlite3-journal",
        )
        # C19-C6: never overwrite machine-local executable, auth, paired-device,
        # browser-profile, or excluded log/trash directories from an archive
        # (matches create_backup's exclusions while preserving secrets/ restore).
        _machine_local_restore_skip_dirs = frozenset(
            name.lower()
            for name in (
                "bridge",
                "mcp-packages",
                "phone",
                "hosted",
                "terminals-mcp",
                "browser",
                _JARVIS_BROWSER,
                BACKUP_DIRNAME,
                TRASH_DIRNAME,
                "shell-logs",
                "terminals-scrollback",
                "kept-results",
                "logs",
                _CLAUDE_SETUP,
            )
        )
        def _norm_restore_seg(seg: str) -> str:
            low = seg.lower()
            if os.name == "nt" and ":" in low:
                low = low.split(":", 1)[0]
            return low.rstrip(". ")

        def _is_skipped_restore_rel(rel_path: Path) -> bool:
            parts = rel_path.parts
            if not parts:
                return False
            if _norm_restore_seg(parts[0]) in _machine_local_restore_skip_dirs:
                return True
            fname = _norm_restore_seg(parts[-1])
            if fname in _skip_restore_names or _is_machine_local_file(fname):
                return True
            # C22-C13: never replay untrusted SQLite journal/WAL/SHM sidecars
            # or sibling DB copies (`ironjarvis.db.*`, `iron_jarvis.db*`, or
            # any `*.db-wal`/`-shm`/`-journal` at any depth under home).
            db_low = _DB_NAME.lower()
            if fname.startswith((f"{db_low}-", f"{db_low}.", "iron_jarvis.db")):
                return True
            if fname.endswith(_sqlite_sidecar_suffixes):
                return True
            return False

        for p in sorted(src_home.rglob("*")):
            if p.is_symlink() or _is_link_or_junction(str(p)):
                raise ValueError(f"backup contains disallowed symlink: {p.name}")
            if not p.is_file():
                continue
            rel = p.relative_to(src_home)
            if ".." in rel.parts:
                raise ValueError(f"backup contains unsafe relative path: {rel}")
            # C16-C8 / C19-C6: never overwrite live machine-local dirs, bearer
            # tokens, process locks, phone secure address state, or live
            # filesearch cache DBs (including trailing-dot/space & 8.3 aliases).
            if _is_skipped_restore_rel(rel):
                continue
            cur = home
            for part in rel.parts:
                cur = cur / part
                if cur.is_symlink() or _is_link_or_junction(str(cur)):
                    raise ValueError(f"restore destination traverses a symlink: {rel}")
            target = home / rel
            # Verify destination containment AND canonical target exclusions
            # BEFORE creating any directories so a pre-existing symlink,
            # Windows NTFS junction, or 8.3 short-name alias inside home can
            # never escape home or write into excluded machine-local dirs
            # (C10-C9, C19-C6).
            try:
                target.parent.resolve().relative_to(home_resolved)
                resolved_target = target.resolve()
                resolved_rel = resolved_target.relative_to(home_resolved)
            except ValueError as exc:
                raise ValueError(f"restore destination escapes home: {rel}") from exc
            if _is_skipped_restore_rel(resolved_rel):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                target.parent.resolve().relative_to(home_resolved)
                resolved_target = target.resolve()
                resolved_rel = resolved_target.relative_to(home_resolved)
            except ValueError as exc:
                raise ValueError(f"restore destination escapes home: {rel}") from exc
            if _is_skipped_restore_rel(resolved_rel):
                continue
            if (
                len(resolved_rel.parts) == 1
                and _norm_restore_seg(resolved_rel.parts[0]) == "terminals.json"
            ):
                if not _sanitize_restored_terminal_list(p):
                    continue
            os.replace(p, target)
            moved += 1
        return moved
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# --- v1.446.0 (ease-of-use review, item 7): a restore can be undone ----------
#
# "Restore and restart" replaced the database and settings without keeping the
# state it replaced, so restoring the wrong archive lost everything since. The
# restore route now writes ONE ordinary backup of the current state first —
# same folder, same name pattern (so it lists under Restore from backup, is
# copied/pruned by the same rules and can itself be restored) — and refuses the
# restore when that backup cannot be written.

#: The word a backup written just before a restore carries in its name.
SAFETY_TAG = "before-restore"


def is_safety_backup(name: str) -> bool:
    """True for an archive :func:`write_safety_backup` wrote."""
    return f"-{SAFETY_TAG}" in str(name or "")


def write_safety_backup(home: Path, *, engine=None) -> Path:
    """Back up the CURRENT state of ``home`` before a restore replaces it:
    ``<home>/backups/ironjarvis-backup-<stamp>-before-restore.tar.gz`` (a
    ``-2``, ``-3`` … suffix when that name is taken, so an earlier one is never
    overwritten). Uses :func:`create_backup` exactly as the automatic backup
    does — a consistent ``VACUUM INTO`` copy of the database, the keys
    INCLUDED (a copy without them could not read the saved logins back), and
    the same exclusions (``daemon.lock`` / the owner note, backups,
    workspaces, media). It does NOT prune: pruning here could delete the very
    archive about to be restored; the next scheduled backup prunes as always.
    Raises (an ``OSError`` such as a full disk) when the archive cannot be
    written — the caller then changes nothing."""
    home = Path(home)
    backups_dir = home / BACKUP_DIRNAME
    if (
        home.is_symlink()
        or _is_link_or_junction(str(home))
        or backups_dir.is_symlink()
        or _is_link_or_junction(str(backups_dir))
    ):
        raise ValueError("backups directory is a disallowed link")
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    base = f"ironjarvis-backup-{stamp}-{SAFETY_TAG}"
    out = backups_dir / f"{base}.tar.gz"
    n = 2
    while os.path.lexists(out):
        out = backups_dir / f"{base}-{n}.tar.gz"
        n += 1
    create_backup(home, out, engine=engine, include_keys=True)
    return out


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def restore_busy_words(counts: dict) -> str:
    """The plain sentence a restore answers while work is running, from the
    counts the route reads (``GET /system/activity``'s parts). ``""`` when
    nothing is counted. Keys (all optional, ints): ``chat_replies``,
    ``coding_sessions`` (Chat › Code replies), ``code_replies`` (Build › Code
    replies), ``code_serving`` (Build › Code sessions running a program they
    started), ``terminals`` (Build terminals working), ``night_tasks``,
    ``background_tasks`` (agent runs), ``workflow_runs``. Pure."""

    def n(key: str) -> int:
        try:
            return max(0, int(counts.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    parts: list[str] = []
    total = 0
    for key, one, many in (
        ("chat_replies", "chat reply", "chat replies"),
        ("coding_sessions", "coding session", "coding sessions"),
        ("code_replies", "coding session in Build › Code", "coding sessions in Build › Code"),
        ("terminals", "Build terminal", "Build terminals"),
        ("night_tasks", "night task", "night tasks"),
        ("background_tasks", "background task", "background tasks"),
        ("workflow_runs", "workflow run", "workflow runs"),
    ):
        c = n(key)
        if c:
            parts.append(_counted(c, one, many))
            total += c
    serving = n("code_serving")
    if not parts and not serving:
        return ""

    def cap(text: str) -> str:
        return text[:1].upper() + text[1:]

    sentences: list[str] = []
    if parts:
        listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        sentences.append(f"{cap(listed)} {'is' if total == 1 else 'are'} still running.")
    if serving:
        sentences.append(
            cap(_counted(serving, "coding session in Build › Code", "coding sessions in Build › Code"))
            + (" is running a program it started." if serving == 1 else " are running programs they started.")
        )
    it = "it" if total + serving == 1 else "them"
    sentences.append(f"Wait for {it} to finish, or stop {it}, then restore.")
    return " ".join(sentences)


# --------------------------------------------------------------------------- #
# What the app is keeping on disk, and clearing it (v1.256.0, R-01)
# --------------------------------------------------------------------------- #
#: The state folders the report accounts for, as (label, dirname) pairs. The
#: labels are what the user reads on Settings -> Maintenance, so each says what
#: the folder IS rather than what it happens to be called on disk. Only the two
#: ``_MEDIA_DIRS`` entries are ever clearable; the rest are here so the growth
#: is SEEN (session workspaces, uploads and the remote inbox are the ones that
#: pile up unbounded, and the card used to read 0 bytes with gigabytes in them).
_REPORT_DIRS = (
    ("Generated media", "artifacts"),
    ("Creative thumbnails", "creative-thumbs"),
    ("Backups", BACKUP_DIRNAME),
    ("Undo history", "undo"),
    ("Scan text cache", "ocr"),
    ("Code workspaces", "codelab"),
    ("Session workspaces", "workspaces"),
    ("Your uploaded documents", "uploads"),
    ("Files from remote agents", "remote-inbox"),
    ("Living documents", "livedocs"),
    ("Documents Jarvis wrote", "documents"),
    ("Browser profile", "browser"),
    # v1.303.2: Build-pane handoffs (Continue on the next account), pruned
    # after 30 days when a new one is written.
    ("Conversation handoffs", "handoffs"),
    ("Cleared, awaiting deletion", TRASH_DIRNAME),
)
#: The ``dir`` of the catch-all row: the home itself, minus every listed folder
#: and the database. It is what makes ``total_bytes`` equal the disk.
_REPORT_REST_DIR = "."


def _walk_dir(root: Path) -> "tuple[int, int, float]":
    """``(files, bytes, newest mtime)`` under ``root``; zeros when it is absent.

    The same ``os.walk`` accounting :func:`mirror_media` uses, refusing symlinks
    and Windows NTFS junctions so a link planted under home never pulls outside
    files or UNC shares into the storage report (C20-C13). A file that vanishes
    mid-walk is skipped rather than raising: this runs while the app is still
    writing.
    """
    files = 0
    total = 0
    newest = 0.0
    if _is_unc_or_device(str(root)) or _is_link_or_junction(str(root)):
        return (0, 0, 0.0)
    try:
        if not root.is_dir():
            return (0, 0, 0.0)
    except OSError:
        return (0, 0, 0.0)
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        dirnames[:] = [dn for dn in dirnames if not _is_link_or_junction(str(base / dn))]
        for fn in filenames:
            fp = base / fn
            if _is_link_or_junction(str(fp)):
                continue
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            files += 1
            total += st.st_size
            if st.st_mtime > newest:
                newest = st.st_mtime
    return (files, total, newest)


def _walk_rest(home: Path, skip: "set[str]") -> "tuple[int, int, float]":
    """:func:`_walk_dir` over ``home`` with the listed top-level folders and the
    database files left out — the 'Everything else' row. Whatever a future
    feature stores under a folder nobody added to ``_REPORT_DIRS`` still lands
    here, so the total keeps matching the disk instead of quietly understating."""
    files = 0
    total = 0
    newest = 0.0
    if _is_unc_or_device(str(home)) or _is_link_or_junction(str(home)):
        return (0, 0, 0.0)
    try:
        if not home.is_dir():
            return (0, 0, 0.0)
    except OSError:
        return (0, 0, 0.0)
    db_names = {_DB_NAME, _DB_NAME + "-wal", _DB_NAME + "-shm"}
    for dirpath, dirnames, filenames in os.walk(home):
        base = Path(dirpath)
        at_top = base == home
        if at_top:
            dirnames[:] = [
                dn
                for dn in dirnames
                if dn not in skip and not _is_link_or_junction(str(base / dn))
            ]
        else:
            dirnames[:] = [dn for dn in dirnames if not _is_link_or_junction(str(base / dn))]
        for fn in filenames:
            if at_top and fn in db_names:
                continue  # the Database row already has these
            fp = base / fn
            if _is_link_or_junction(str(fp)):
                continue
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            files += 1
            total += st.st_size
            if st.st_mtime > newest:
                newest = st.st_mtime
    return (files, total, newest)


def storage_report(home: Path) -> dict:
    """What Iron Jarvis is keeping under ``home``, by category (R-01).

    THE SILENT GROWTH THIS SURFACES. Measured on the live install before this
    shipped: 814 MB of state, of which ``artifacts/`` was 783 MB — 186 files, 57
    of them videos totalling 676 MB, the largest 71.6 MB, none newer than
    August. Nothing pruned it and no screen reported it, so the only way to find
    it was to go looking with a file manager.

    Read-only and never raises. ``clearable`` marks the categories
    :func:`clear_media` will move — generated media and thumbnails only, never
    backups, never undo history, never a code workspace. ``total_bytes`` is the
    whole home: every listed folder, the database, and an 'Everything else'
    row for whatever is not listed, so the total is what the disk would say.
    """
    home = Path(home)
    rows: list[dict] = []
    for label, dirname in _REPORT_DIRS:
        files, total, newest = _walk_dir(home / dirname)
        if dirname == TRASH_DIRNAME:
            # The trash row is what the media card's "Delete for good" deletes
            # (the same selection as purge_trash); the rest of the trash is a
            # row of its own, never offered for deletion.
            m_files, m_total, m_newest = _walk_cleared_media(home)
            rows.append(
                {
                    "label": "Set aside in Iron Jarvis's trash",
                    "dir": TRASH_KEPT_DIR,
                    "path": str(home / dirname),
                    "files": max(0, files - m_files),
                    "bytes": max(0, total - m_total),
                    "newest": None,
                    "clearable": False,
                }
            )
            files, total, newest = m_files, m_total, m_newest
        rows.append(
            {
                "label": label,
                "dir": dirname,
                "path": str(home / dirname),
                "files": files,
                "bytes": total,
                "newest": (
                    datetime.fromtimestamp(newest, timezone.utc).isoformat()
                    if newest
                    else None
                ),
                "clearable": dirname in _MEDIA_DIRS,
            }
        )
    db_bytes = 0
    for side in (_DB_NAME, _DB_NAME + "-wal", _DB_NAME + "-shm"):
        try:
            db_bytes += (home / side).stat().st_size
        except OSError:
            pass
    rows.append(
        {
            "label": "Database",
            "dir": _DB_NAME,
            "path": str(home / _DB_NAME),
            "files": 1 if db_bytes else 0,
            "bytes": db_bytes,
            "newest": None,
            "clearable": False,
        }
    )
    # v1.424.0: Iron Jarvis's Claude setup folder holds copies of the owner's
    # own files, remade when needed (``os.walk`` would also follow a junction an
    # older build left there): never counted.
    from .iron_proxy.claude_setup import FOLDER as _CLAUDE_SETUP

    rest_files, rest_total, rest_newest = _walk_rest(home, {d for _l, d in _REPORT_DIRS} | {_CLAUDE_SETUP})
    rows.append(
        {
            "label": "Everything else",
            "dir": _REPORT_REST_DIR,
            "path": str(home),
            "files": rest_files,
            "bytes": rest_total,
            "newest": (
                datetime.fromtimestamp(rest_newest, timezone.utc).isoformat()
                if rest_newest
                else None
            ),
            "clearable": False,
        }
    )
    return {
        "home": str(home),
        "total_bytes": sum(r["bytes"] for r in rows),
        "categories": rows,
    }


def media_candidates(home: Path, older_than_days: int) -> dict:
    """What :func:`clear_media` WOULD move, without moving anything (R-01).

    The confirm card is built from this, so the count and the size the user
    agrees to are the numbers the move then reports — a dry run that shares the
    real thing's rules rather than estimating them separately.
    """
    home = Path(home)
    cutoff = time.time() - max(0, int(older_than_days)) * 86400.0
    files: list[dict] = []
    total = 0
    for dirname in _MEDIA_DIRS:
        root = home / dirname
        if _is_link_or_junction(str(root)) or not root.is_dir():
            continue
        root_resolved = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            cur = Path(dirpath)
            try:
                if not cur.resolve().is_relative_to(root_resolved):
                    dirnames[:] = []
                    continue
            except OSError:
                dirnames[:] = []
                continue
            dirnames[:] = [
                d for d in dirnames if not _is_link_or_junction(os.path.join(dirpath, d))
            ]
            for fn in filenames:
                src = cur / fn
                if src.is_symlink() or _is_link_or_junction(str(src)):
                    continue
                try:
                    if not src.resolve().is_relative_to(root_resolved):
                        continue
                    st = src.stat()
                except OSError:
                    continue
                if st.st_mtime > cutoff:
                    continue
                total += st.st_size
                files.append(
                    {
                        "rel": src.relative_to(home).as_posix(),
                        "bytes": st.st_size,
                    }
                )
    files.sort(key=lambda f: -f["bytes"])
    return {"files": len(files), "bytes": total, "largest": files[:10]}


def clear_media(home: Path, older_than_days: int) -> dict:
    """MOVE generated media older than ``older_than_days`` into the trash (R-01).

    IT MOVES, IT DOES NOT DELETE, and that is the whole design. The undo journal
    has exactly two file kinds — ``file_restore`` (needs the prior bytes) and
    ``file_delete`` (created new -> unlink on undo). Neither can reverse "remove
    700 MB of video that already existed": the first would demand a pre-image of
    the very bytes being freed, and the second inverts to UNLINKING, which would
    destroy rather than restore. So the files move to
    ``<home>/trash/<stamp>/cleared-media/`` keeping their relative paths and the
    manifest names them. Getting them back is a move; freeing the disk for real
    is a second, deliberate press (:func:`purge_trash`), which deletes only
    these ``cleared-media`` folders.

    Only the two media directories every archive already skips are touched —
    never backups, never undo history, never a code workspace, never a project
    folder.
    """
    home = Path(home)
    home_resolved = home.resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    trash_root = home / TRASH_DIRNAME
    dest_root = trash_root / stamp / CLEARED_MEDIA_DIRNAME
    cutoff = time.time() - max(0, int(older_than_days)) * 86400.0
    moved = 0
    moved_bytes = 0
    failed = 0
    errors: list[str] = []
    names: list[str] = []
    # C19-C7: refuse to write into a symlinked/junctioned trash folder or escape home.
    if _is_link_or_junction(str(trash_root)):
        return {
            "moved": 0,
            "bytes": 0,
            "failed": 1,
            "errors": ["trash folder is a disallowed link"],
            "trash": "",
            "names": [],
        }
    try:
        if trash_root.exists() and not trash_root.resolve().is_relative_to(home_resolved):
            return {
                "moved": 0,
                "bytes": 0,
                "failed": 1,
                "errors": ["trash folder resolves outside home"],
                "trash": "",
                "names": [],
            }
    except OSError:
        return {
            "moved": 0,
            "bytes": 0,
            "failed": 1,
            "errors": ["trash folder could not be verified"],
            "trash": "",
            "names": [],
        }
    for dirname in _MEDIA_DIRS:
        root = home / dirname
        if _is_link_or_junction(str(root)) or not root.is_dir():
            continue
        root_resolved = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            cur = Path(dirpath)
            try:
                if not cur.resolve().is_relative_to(root_resolved):
                    dirnames[:] = []
                    continue
            except OSError:
                dirnames[:] = []
                continue
            dirnames[:] = [
                d for d in dirnames if not _is_link_or_junction(os.path.join(dirpath, d))
            ]
            for fn in filenames:
                src = cur / fn
                if src.is_symlink() or _is_link_or_junction(str(src)):
                    continue
                try:
                    if not src.resolve().is_relative_to(root_resolved):
                        continue
                    st = src.stat()
                    if st.st_mtime > cutoff:
                        continue
                    rel = src.relative_to(home)
                    dst = dest_root / rel
                    # C19-C7: verify no symlink/junction along destination path before mkdir/replace.
                    walk_cur = home
                    for part in dst.relative_to(home).parts:
                        walk_cur = walk_cur / part
                        if _is_link_or_junction(str(walk_cur)):
                            raise OSError("trash destination traverses a disallowed link")
                    if dst.parent.exists() and not dst.parent.resolve().is_relative_to(home_resolved):
                        raise OSError("trash destination escapes home")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if not dst.parent.resolve().is_relative_to(home_resolved) or _is_link_or_junction(str(dst)):
                        raise OSError("trash destination escapes home")
                    os.replace(src, dst)
                except OSError as exc:
                    failed += 1
                    if len(errors) < 5:
                        errors.append(str(fn) + ": " + str(exc))
                    continue
                moved += 1
                moved_bytes += st.st_size
                if len(names) < 200:
                    names.append(rel.as_posix())
    return {
        "moved": moved,
        "bytes": moved_bytes,
        "failed": failed,
        "errors": errors,
        "trash": str(dest_root) if moved else "",
        "names": names,
    }


# --- v1.504.0 (north-star plan 4.2, D7): a cleared run goes to the trash -----
#
# "Clear completed" (``POST /sessions/clear``) and a run's own Delete used to
# delete the run's rows for good and ``rmtree`` the folder holding the files it
# wrote. Now the folder MOVES to ``<home>/trash/<stamp>/cleared-runs/<id>/files``
# and the run's record (its row, its steps, its tool calls and events) is
# written beside it as ``record.json`` BEFORE a row is deleted. The record is
# kept 30 days (:func:`sweep_cleared_records`); the files stay in the trash
# (the media card's :func:`purge_trash` deletes only cleared media, never them).

#: The trash sub-folder a cleared run's record and files are moved under.
CLEARED_RUNS_DIRNAME = "cleared-runs"
#: The file a cleared run's record is written to, beside its ``files`` folder.
CLEARED_RECORD_NAME = "record.json"
#: How long a cleared run's record waits in the trash before it is removed.
CLEARED_RECORD_DAYS = 30


def trash_stamp() -> str:
    """The ``<home>/trash/<stamp>`` folder name for a move made now (UTC)."""
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def cleared_run_dir(home: Path, stamp: str, session_id: str) -> Path:
    """Where one cleared run's record and files are moved:
    ``<home>/trash/<stamp>/cleared-runs/<session_id>``."""
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_") or "run"
    return Path(home) / TRASH_DIRNAME / stamp / CLEARED_RUNS_DIRNAME / safe


def sweep_cleared_records(
    home: Path, *, days: int = CLEARED_RECORD_DAYS, now: "float | None" = None
) -> int:
    """Remove the ``record.json`` of every cleared run moved to the trash more
    than ``days`` ago (D7: records are kept 30 days in the trash). The files a
    run wrote are NOT removed here; they stay in the trash. Age
    is the record's modified time; ``now`` is injectable for tests. Returns the
    number removed. Never raises."""
    root = Path(home) / TRASH_DIRNAME
    if _is_link(root):
        return 0
    try:
        if not root.is_dir():
            return 0
        root_real = root.resolve()
        stamps = list(root.iterdir())
    except OSError:
        return 0
    cutoff = (time.time() if now is None else now) - max(0, int(days)) * 86400.0
    removed = 0
    for stamp in stamps:
        if _is_link(stamp):
            continue
        try:
            if not stamp.is_dir():
                continue
        except OSError:
            continue
        cleared = stamp / CLEARED_RUNS_DIRNAME
        if _is_link(cleared):
            continue
        try:
            if not cleared.is_dir():
                continue
            run_dirs = list(cleared.iterdir())
        except OSError:
            continue
        for run_dir in run_dirs:
            if _is_link(run_dir):
                continue
            try:
                if not run_dir.is_dir():
                    continue
                if not run_dir.resolve().is_relative_to(root_real):
                    continue
            except OSError:
                continue
            rec = run_dir / CLEARED_RECORD_NAME
            if _is_link(rec):
                continue
            try:
                st = rec.lstat()
                if not stat.S_ISREG(st.st_mode):
                    continue
                if not rec.resolve().is_relative_to(root_real):
                    continue
                if st.st_mtime > cutoff:
                    continue
                rec.unlink()
                removed += 1
            except OSError:
                continue
            try:  # a run that left no files leaves no empty folder behind
                if not _is_link(run_dir):
                    run_dir.rmdir()
            except OSError:
                pass
    return removed


def _is_link(p: Path) -> bool:
    """A symlink or (Windows) junction: never walked into, never deleted through."""
    try:
        return p.is_symlink() or p.is_junction()
    except OSError:
        return True


#: The stamp folder name ``clear_media`` used before ``cleared-media`` existed
#: (v1.256.0 .. v1.772.0: ``%Y%m%d-%H%M%S``, nothing after it). Writers that
#: add microseconds (``codex-carry``, ``claude-carry``), a random tail
#: (``files_move``) or a name (``agents-<slug>-<stamp>``) never match it.
_LEGACY_MEDIA_STAMP = re.compile(r"\d{8}-\d{6}")


def _legacy_media_folders(stamp: Path) -> "list[Path]":
    """Media an OLDER version cleared, by its exact layout only:
    ``trash/<YYYYMMDD-HHMMSS>/`` whose every entry is a real folder named for
    a media folder (``artifacts``, ``creative-thumbs``: ``_MEDIA_DIRS`` has
    held exactly these since ``clear_media`` first shipped), and nothing else.
    No other writer into the trash makes a folder of either name directly
    under a stamp (they use ``moved``, ``cleared-runs``, ``work-folders``,
    ``accounts``, ``reply-evidence``, ``night-page``, ``page-screenshots``,
    ``worktree-*``, ``room-*``, ``council*``, ``settle-*``, ``hosted*``,
    ``code-rewind``, ``code-revert``, ``profile-share``, ``starter-skills``,
    ``replaced-by-*``, ``downloads``, ``undo``); a stamp that holds anything
    besides the media folders (another feature's move in the same second)
    is left alone whole."""
    if not _LEGACY_MEDIA_STAMP.fullmatch(stamp.name):
        return []
    try:
        kids = sorted(stamp.iterdir())
    except OSError:
        return []
    if not kids:
        return []
    for kid in kids:
        if kid.name not in _MEDIA_DIRS or _is_link(kid) or not kid.is_dir():
            return []
    return kids


def cleared_media_folders(home: Path) -> "list[Path]":
    """The folders :func:`clear_media` moved media into: the ONLY part of the
    trash the media card counts and deletes. ``trash/<stamp>/cleared-media``
    (this version on), plus the exact older layout
    (:func:`_legacy_media_folders`).

    Everything else in the trash has another owner and often a pending Undo
    (``files_move`` sets the user's own files aside in ``trash/<stamp>/moved``;
    cleared runs, worktrees, agent and work folders, evidence and account
    folders go there too) and is never selected."""
    home_path = Path(home)
    root = home_path / TRASH_DIRNAME
    if _is_link(root):
        return []
    try:
        home_real = home_path.resolve()
        if not root.is_dir() or not root.resolve().is_relative_to(home_real):
            return []
        stamps = sorted(root.iterdir())
    except OSError:
        return []
    out: list[Path] = []
    for stamp in stamps:
        folder = stamp / CLEARED_MEDIA_DIRNAME
        if _is_link(stamp):
            continue
        try:
            if not stamp.is_dir() or not stamp.resolve().is_relative_to(home_real):
                continue
            if not _is_link(folder) and folder.is_dir():
                if folder.resolve().is_relative_to(home_real):
                    out.append(folder)
            else:
                for leg in _legacy_media_folders(stamp):
                    if leg.resolve().is_relative_to(home_real):
                        out.append(leg)
        except OSError:
            continue
    return out


def _cleared_media_files(home: Path) -> "list[tuple[Path, os.stat_result]]":
    """Every regular file in :func:`cleared_media_folders`, with its ``lstat``:
    the one selection both the count (:func:`storage_report`) and the delete
    (:func:`purge_trash`) use, so the number on the card is the number
    deleted. Symlinks/junctions are skipped without following (C13-C13) and a
    file that vanishes mid-walk is skipped."""
    found: list[tuple[Path, os.stat_result]] = []
    for folder in cleared_media_folders(home):
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = [dn for dn in dirnames if not _is_link(Path(dirpath) / dn)]
            for fn in filenames:
                p = Path(dirpath) / fn
                if _is_link(p):
                    continue
                try:
                    st = p.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode):
                    continue
                found.append((p, st))
    return found


def _walk_cleared_media(home: Path) -> "tuple[int, int, float]":
    """``(files, bytes, newest mtime)`` of what :func:`purge_trash` would delete."""
    files = _cleared_media_files(home)
    newest = max((st.st_mtime for _p, st in files), default=0.0)
    return (len(files), sum(st.st_size for _p, st in files), newest)


def purge_trash(home: Path) -> dict:
    """Delete the media :func:`clear_media` moved to the trash, for good (R-01).

    The second press. Until this runs, a cleared library is recoverable by
    moving it back, which is what lets :func:`clear_media` be one confident
    click rather than a warning nobody reads.

    ONLY the folders :func:`cleared_media_folders` selects are touched (the
    ``cleared-media`` ones, and media an older version cleared, by its exact
    layout): the rest of the trash holds files other
    features set aside with a way back, and deleting them would break that
    Undo. Files are removed one by one and COUNTED as they go, so ``deleted``
    and ``bytes`` are what actually left the disk; a file that could not be
    removed is counted in ``failed`` and named in ``errors``, never reported
    as freed.
    """
    home = Path(home)
    deleted = 0
    freed = 0
    failed = 0
    errors: list[str] = []
    for path, st in _cleared_media_files(home):
        if _is_link(path):
            continue  # C13-C13: never unlink or chmod a symlink
        try:
            try:
                os.unlink(path)
            except PermissionError:
                # C13-C13: NEVER chmod a symlink (os.chmod follows symlinks and
                # would make an arbitrary external host file world-writable).
                if _is_link(path):
                    raise
                # A read-only file (Windows): clear the flag, then try once more.
                os.chmod(path, 0o666)
                os.unlink(path)
        except FileNotFoundError:
            continue  # gone already: nothing to free, nothing failed
        except OSError as exc:
            failed += 1
            if len(errors) < 5:
                errors.append(f"{path.name}: {exc.strerror or exc}")
            continue
        deleted += 1
        freed += st.st_size
    # Empty folders left behind go too (never a folder with something in it).
    for folder in cleared_media_folders(home):
        dirs: list[str] = []
        for dirpath, dirnames, _filenames in os.walk(folder):
            dirnames[:] = [dn for dn in dirnames if not _is_link(Path(dirpath) / dn)]
            dirs.append(dirpath)
        for dirpath in reversed(dirs):  # deepest first
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
        try:  # the stamp folder, when the media was all it held
            os.rmdir(folder.parent)
        except OSError:
            pass
    return {"deleted": deleted, "bytes": freed, "failed": failed, "errors": errors}
