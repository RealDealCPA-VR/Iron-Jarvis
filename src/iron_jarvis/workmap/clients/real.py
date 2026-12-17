"""Where a path REALLY is, for the wall another app meets (H-37).

The client wall (``wall.py``, ``store.ClientMap``) compares folders by TEXT:
that is right for the owner's own screens and for paths of another computer,
which must never be looked up just to compare them. It is not enough at the
door to ANOTHER APP on this PC (``mcpserver/app_work``: a task, a workflow
run, a draft, the project block of an app's run; ``workmap/reported``: a
chat an app records): the app chooses how it spells a folder, and one folder
has many spellings. ``C:\\CLIENT~1\\HARTLE~1`` (its 8.3 short name), a
junction or a symbolic link into it, ``/c/Clients/Hartleys`` (how Git Bash
writes it), ``%USERPROFILE%\\Clients\\Hartleys``, ``~/Clients/Hartleys`` and a
relative path resolved in the run's folder are all the client's folder, and
none of them reads as the client's by text.

THE RULE. Every place that door decides "is this a client's?" from a path
asks :func:`forms` for EVERY spelling the path may mean (as written, and
where it really is: junctions and links followed, 8.3 names made long, case
and separators left to the wall's own key) and asks the wall about each one,
against a client list whose own folders are ALSO where they really are
(:func:`real_map`); the place is the client's when any spelling is. A path
that cannot be resolved (another computer's: a ``\\\\server\\share`` path or a
network drive, never looked up; a relative path with no folder to read it
in; an error) gives None, and the caller keeps the result in Iron Jarvis
(fail closed). Monotone: a real spelling only ever ADDS owners, so nothing
the text wall held is ever told because of this module.

BLOCKING (it asks the disk). Every caller is off the event loop.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from .. import keys

log = logging.getLogger(__name__)

#: ``\\?\C:\...`` and ``\\.\C:\...``: this PC's own drive, written the long way.
_DEVICE_DRIVE = re.compile(r"^[\\/]{2}[?.][\\/]([A-Za-z]:(?:[\\/].*)?)$", re.S)
#: How Git Bash, Cygwin and WSL write a Windows drive: ``/c/…``,
#: ``/cygdrive/c/…``, ``/mnt/c/…``.
_POSIX_DRIVE = re.compile(r"^/(?:cygdrive/|mnt/)?([A-Za-z])(?:/(.*))?$", re.S)
#: A path on another computer: ``\\computer\share…`` (either slash).
_UNC = re.compile(r"^[\\/]{2}[^\\/]+[\\/][^\\/]+")
_DRIVE_REMOTE = 4  # GetDriveTypeW: a network drive

_MAP_ATTR = "_ironjarvis_real_map"


def _windows() -> bool:
    return os.name == "nt"


def _remote_drive(path: str) -> bool:
    """Is ``path`` on a NETWORK drive (``Z:`` mapped to a share)? Asking
    Windows which kind of drive a letter is does not reach the share."""
    if not _windows():
        return False
    drive = os.path.splitdrive(path)[0]
    if len(drive) != 2 or drive[1] != ":":
        return False
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")) == _DRIVE_REMOTE  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — cannot tell: not resolved
        return True


def _another_computer(path: str) -> bool:
    """A path that names another computer: never looked up."""
    if _windows():
        return path.startswith(("\\\\", "//")) or _remote_drive(path)
    return False


def _resolve(path: str) -> str | None:
    """``path`` (absolute) where it really is, or None."""
    if _another_computer(path):
        return None
    try:
        out = os.path.realpath(path)
    except (OSError, ValueError):
        return None
    m = _DEVICE_DRIVE.match(out) if _windows() else None
    if m:
        out = m.group(1)
    if _windows() and out.startswith(("\\\\", "//")):
        # A link on this PC that leads to another computer: where it leads
        # is not looked into further, so it is not this PC's folder either.
        return None
    return out


def real_path(path: object, *, base: object = "") -> str | None:
    """Where ``path`` really is (absolute; junctions and links followed, 8.3
    names made long), or None when it cannot be resolved: another
    computer's, a relative path with no ``base`` (the run's folder) to read
    it in, an error. "" for no path at all."""
    got = forms(path, base=base)
    if got is None:
        return None
    return got[-1] if got else ""


def forms(path: object, *, base: object = "") -> list[str] | None:
    """EVERY spelling ``path`` may mean, each absolute, for the wall to be
    asked about (each must be told): as written (a relative one joined to
    ``base``), the same with ``~`` and environment variables filled in, a
    Git Bash drive (``/c/…``) as that drive, and where each REALLY is
    (:func:`_resolve`), the real one LAST. ``[]`` for no path; None when
    any of them cannot be resolved (the caller holds the result)."""
    text = str(path or "").strip().strip("\"'")
    if not text:
        return []
    if "\x00" in text:
        return None
    m = _DEVICE_DRIVE.match(text) if _windows() else None
    if m:
        text = m.group(1)
    if _windows() and text.startswith(("\\\\", "//")) and not _UNC.match(text):
        # Two slashes with no computer AND share after them ("\\n" in a
        # piece of code) name no folder anywhere: compared as text, as before.
        return [text]
    spellings = [text]
    expanded = os.path.expandvars(os.path.expanduser(text))
    if expanded != text:
        spellings.append(expanded)
    if _windows():
        for s in list(spellings):
            d = _POSIX_DRIVE.match(s.replace("\\", "/"))
            if d:
                spellings.append(f"{d.group(1).upper()}:\\" + (d.group(2) or "").replace("/", "\\"))
    where = str(base or "").strip().strip("\"'")
    absolute: list[str] = []
    for s in spellings:
        if os.path.isabs(s) and (not _windows() or os.path.splitdrive(s)[0] or s.startswith(("\\\\", "//"))):
            absolute.append(s)
        elif _windows() and s.startswith(("\\", "/")) and not s.startswith(("\\\\", "//")):
            # Rooted without a drive: on the drive of the folder it is read
            # in, and on Iron Jarvis's own drive (either may be meant).
            drive = os.path.splitdrive(where)[0] if where else ""
            if drive:
                absolute.append(drive + s)
            try:
                absolute.append(os.path.abspath(s))
            except (OSError, ValueError):
                return None
        elif where:
            absolute.append(os.path.join(where, s))
        elif s == text and expanded != text:
            continue  # "~/x" or "%VAR%\x" with no folder to read it in: the filled-in spelling
        else:
            return None
    out: dict[str, str] = {}
    reals: dict[str, str] = {}
    for a in absolute:
        out.setdefault(keys.folder_key(a), a)
        r = _resolve(a)
        if r is None:
            return None
        reals.setdefault(keys.folder_key(r), r)
    for k, r in reals.items():
        out.pop(k, None)
        out[k] = r
    return list(out.values())


def kept_spelling(path: object, cmap: Any = None) -> str | None:
    """The ONE spelling of ``path`` (a folder or file another app wrote) the
    record keeps (H-37 review): where it really is (the last of
    :func:`forms`), UNLESS a spelling as written has an owner on the client
    list AS RECORDED (``cmap``, text: what the owner's own walls compare)
    that the real one lacks. Then that spelling is kept, so the owner's own
    walls still see the client's work (a client folder the owner added by a
    junction or an 8.3 name, written the same way by the app). The walls of
    another app resolve whatever is kept (:func:`told_forms`). ``""`` for no
    path; None when it cannot be resolved. BLOCKING; never raises."""
    got = forms(path)
    if not got:
        return got
    where = got[-1]
    if cmap is None or len(got) < 2:
        return where
    try:
        from . import wall

        real_owners = wall.owners_of(cmap, folder=where)
        if real_owners is None:
            return where
        for spelled in got[:-1]:
            owners = wall.owners_of(cmap, folder=spelled)
            if owners is None or owners - real_owners:
                return spelled
    except Exception:  # noqa: BLE001 — unsure: where it really is
        log.debug("clients: the spelling to keep could not be chosen", exc_info=True)
    return where


def told_forms(path: object, *, base: object = "") -> list[str] | None:
    """For the wall ANOTHER APP meets, every spelling of a path already in
    the record (a row's folder or file: :func:`forms`, a relative file read
    in ``base``, the row's folder). A path that names no place on THIS
    system (``C:\\…`` read on Linux, a bare file name with no folder) is
    compared as text, as before: ``[path]``. None when it names a place that
    cannot be resolved (another computer's, an error): the row is held back
    (fail closed). ``[]`` for no path. BLOCKING; never raises."""
    text = str(path or "").strip()
    if not text:
        return []
    try:
        where = str(base or "").strip()
        placed = (
            os.path.isabs(text) or text.startswith("~")
            or (_windows() and text.startswith(("\\\\", "//")))
            or bool(where and os.path.isabs(where))
        )
        if not placed:
            return [text]
        got = forms(text, base=where if where and os.path.isabs(where) else "")
    except Exception:  # noqa: BLE001 — unsure: held back
        return None
    if got is None:
        return None
    return list(dict.fromkeys([text, *got]))


#: The most entries :func:`links_in` reads in one folder; past it, unsure.
LINKS_SCAN_MAX = 20_000


def links_in(folder: object) -> list[str] | None:
    """Where each junction or link DIRECTLY inside ``folder`` really leads
    (a folder that holds a link into a client's folder holds the client's
    work: ``cd link`` then a bare file name names no path). ``[]`` for a
    folder that is gone or holds none; None when it cannot be read, is
    another computer's, or holds more than :data:`LINKS_SCAN_MAX` entries.
    One level only (the OPEN note in docs/rules/connections.md)."""
    got = forms(folder)
    if got is None:
        return None
    if not got:
        return []
    where = got[-1]
    out: list[str] = []
    try:
        with os.scandir(where) as it:
            for n, entry in enumerate(it):
                if n >= LINKS_SCAN_MAX:
                    return None
                try:
                    linked = entry.is_symlink() or entry.is_junction()
                except OSError:
                    return None
                if linked:
                    r = _resolve(entry.path)
                    if r is None:
                        return None
                    out.append(r)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return None
    return out


def real_map(cmap: Any) -> Any:
    """``cmap`` with every confirmed folder and waiting home ALSO where it
    really is (a client folder the owner added by a short name, through a
    link or a junction is found by its real path too). The folders as
    recorded stay; a folder that cannot be resolved keeps its recorded
    spelling only. Kept on the map (a map is re-read at most every 30 s).
    Never raises (on an error the map as recorded)."""
    from . import ClientRoot, Waiting
    from .store import ClientMap

    if not isinstance(cmap, ClientMap):
        return cmap
    done = getattr(cmap, _MAP_ATTR, None)
    if isinstance(done, ClientMap):
        return done
    try:
        roots = list(cmap.confirmed)
        have = {r.key for r in roots}
        added = False
        for r in cmap.confirmed:
            rp = real_path(r.folder or r.key)
            k = keys.folder_key(keys.home_folder(rp)) if rp else ""
            if k and k not in have:
                have.add(k)
                added = True
                roots.append(ClientRoot(client_id=r.client_id, name=r.name, key=k, folder=str(rp)))
        waiting = []
        for w in cmap.waiting:
            homes = list(w.homes)
            for h in w.homes:
                rp = real_path(h)
                k = keys.folder_key(keys.home_folder(rp)) if rp else ""
                if k and k not in homes:
                    homes.append(k)
                    added = True
            waiting.append(Waiting(client_id=w.client_id, name=w.name, homes=tuple(homes)))
        if not added:
            # Every folder is already where it really is: the map itself.
            object.__setattr__(cmap, _MAP_ATTR, cmap)
            return cmap
        out = ClientMap(version=cmap.version, confirmed=tuple(roots), waiting=tuple(waiting),
                        names=cmap.names, waiting_names=cmap.waiting_names)
        object.__setattr__(out, _MAP_ATTR, out)
        object.__setattr__(cmap, _MAP_ATTR, out)
        return out
    except Exception:  # noqa: BLE001 — the map as recorded (text only, as before)
        log.warning("clients: the real folders of the client list could not be read", exc_info=True)
        return cmap


def outside_and_map(engine: Any) -> tuple[Any, Any]:
    """``wall.outside_and_map``, which itself reads the client list where it
    really is (:func:`real_map`; H-37 review: EVERY door to another app asks
    it, ``work_search`` and ``running_block`` included): the turn another
    app's asker meets."""
    from . import wall

    return wall.outside_and_map(engine)


__all__ = ["LINKS_SCAN_MAX", "forms", "kept_spelling", "links_in", "outside_and_map", "real_map", "real_path",
           "told_forms"]
