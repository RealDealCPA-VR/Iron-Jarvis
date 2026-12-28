"""THE COUNCIL IN A FOLDER THAT IS NOT A REPOSITORY (next leaps 23-d, R5.14 of
``docs/BUILD-OUT-PLAN-2026-11-20.md``; idea 23 of
``docs/next-leaps/06-coding-proof-council-board-landing.md``).

In a git folder each attempt gets its own branch and worktree
(``attempts.make_worktrees``). A plain folder has neither, so the council
used to refuse it (``council.NO_COPIES``). Now the start card first offers
"Make this folder a repository" (the existing press), and when the user
presses Start anyway every attempt works on a PLAIN COPY:

* :func:`make` — a bounded copy of the folder (``init_repo``'s own limits:
  :data:`MAX_FILES` files and :data:`MAX_BYTES` bytes, ``branches.py``) into
  ``<home>/workspaces/council/<id>/<n>/``. Dependency and cache folders
  (``night_commit``'s own list), a repository's ``.git``, links, files over
  ``night_commit.MAX_COMMIT_FILE_BYTES`` and secret-looking files (a
  secret's own NAME, or text holding a secret-shaped value — the night
  commit's screen) are LEFT OUT and named. Each copied file's hash at the
  start is kept in a MANIFEST beside the copy (never inside it, so the
  attempt cannot edit it); the manifest's own hash rides the card, so a
  manifest changed by anything else is refused.
* :func:`changes` — at the end, the attempt's changed, new and removed files
  by hash, read through the SAME screen (:func:`skipped`, :func:`screened`):
  a file the copy left out, a dependency folder, a new secret is never one
  Keep writes.
* :func:`keep` — refused, with NOTHING written, when any of those files in
  the user's folder changed since the copy was made (a new file: the folder
  has that name now). Otherwise each replaced or removed file is copied to
  ``<home>/trash/<stamp>/council/`` FIRST, then the attempt's bytes are
  written (each one replaced in one step). The record of what Keep did
  (each file's hash before and after) is kept beside those copies.
* :func:`undo` — puts every file back from those copies, only while each is
  still exactly as Keep left it (else refused, nothing changed); a file Keep
  added moves to the trash (never deleted).
* :func:`trash_copy` — Discard all (and Keep, for every copy) moves a copy
  and its manifest to the trash.

Everything here is BLOCKING (file reads and writes): callers hop off the
loop. The words a person sees are in this module; ``attempts`` and
``council`` call it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Callable

log = logging.getLogger(__name__)

#: ``branches.init_repo``'s own limits (a plain copy is bounded the same way).
MAX_FILES = 10_000
MAX_BYTES = 1024 * 1024 * 1024
#: Where the copies live under the app's home.
ROOT = ("workspaces", "council")
#: Where Keep's copies of your replaced files go (``<home>/trash/<stamp>/council/``).
TRASH_KIND = "council"
UNDO_TRASH_KIND = "council-undo"
#: The card names at most this many files in a refusal.
NAMES_SHOWN = 5
#: The reviewer reads at most this much of one attempt's change.
MAX_CHANGE_CHARS = 12_000
MAX_NEW_FILE_CHARS = 4_000
#: A text file larger than this is not diffed line by line (it is named).
MAX_DIFF_BYTES = 2_000_000

#: Folders never copied (a repository's own history, another tool's copies).
_NEVER_DIRS = frozenset({".git", ".hg", ".svn"})
_NEVER_DIR_SUFFIXES = (".ij-worktrees",)

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

#: The start card's line in a plain folder (23-d's own words).
PLAIN_WORDS = (
    "Each attempt works on a plain copy. Keep copies its changed files into your folder, and your "
    "replaced files go to the trash first."
)
#: What the start card offers first in a plain folder (the existing press).
MAKE_REPO = "Make this folder a repository"
#: The lead of the start card's plain-folder offer.
NOT_A_REPO = "This folder is not a repository."
#: Review 2 of 23-d: the lead on a PC without Git. Git cannot read the folder
#: here, so the card never claims it is not a repository, and offers no
#: press that could only fail.
NO_GIT_LEAD = "Git is not installed on this PC."

TOO_BIG = (
    "This folder holds too much to copy for each attempt ({what}). Pick the project's own folder, or make "
    "it a repository first. Nothing started."
)
TOP_FOLDER = (
    "That is the top of a drive or your home folder, so the council does not copy it. Pick the project's "
    "own folder inside it. Nothing started."
)
NETWORK = "That folder is on a network location, so the council does not copy it. Pick a folder on this PC. Nothing started."
NOT_MADE = "A copy of the folder could not be made for each attempt ({why}). Nothing started."
GONE = "That attempt's copy is gone, so there is nothing to keep."
TAMPERED = (
    "The record of that attempt's copy does not match what Iron Jarvis wrote, so nothing was kept. "
    "Nothing was changed."
)
NOTHING = "Nothing to keep: the attempt on {label} made no changes."
CHANGED_SINCE = (
    "Your folder changed since the attempts' copies were made, so keeping one now would lose your newer "
    "work: {names}. Nothing was changed. Undo those changes, or ask the council again."
)
#: Keep refused: the attempt made a file whose name your folder holds, but
#: the copy had left that file out (too large, or it looks like a secret).
LEFT_OUT_THERE = (
    "Your folder has {names}, which the attempts' copies left out, so the attempt's own file of that name "
    "was not written over it. Nothing was changed."
)
FOLDER_GONE = "Your folder is not there any more, so nothing was kept."
WRITE_FAILED = "The kept attempt's files could not all be written ({why}). {back}"
TRASH_FIRST_FAILED = "Your files could not be copied to the trash first ({why}). Nothing was changed."
NOTHING_CHANGED = "Nothing was changed."
PUT_BACK = "Every file it had written was put back as it was."
NOT_PUT_BACK = "Some files could not be put back: {names}. Their earlier copies are in {trash}."
OUTSIDE = "A file of that attempt would land outside your folder ({name}), so nothing was kept. Nothing was changed."
#: H-21 (23-d): Keep refused: a folder on the way to a file of the attempt
#: is a file in your folder now (never "outside your folder": it is not).
NOT_A_FOLDER = (
    "{where} in your folder is not a folder any more, so the attempt's {name} could not be written there. "
    "Nothing was kept. Nothing was changed."
)
#: H-21 (23-d): Keep refused: the attempt renamed a file by the case of its
#: letters only ("calc.py" to "Calc.py"), on a disk that treats both names
#: as one file (Windows, and a Mac as it comes): your folder cannot take
#: that as a change, so nothing is written (never "your folder changed": it
#: did not). Keep does not rename it.
CASE_ONLY = (
    "The attempt renamed {names}, a change in the case of the letters only, and this folder treats both "
    "names as the same file, so it cannot take that rename. Nothing was written. Nothing was changed."
)
UNDO_NONE = "There is nothing to undo: Keep did not copy files into this folder."
UNDO_DONE_ALREADY = "Keep was already undone."
UNDO_CHANGED = (
    "These files changed since Keep wrote them, so Undo would lose that work: {names}. Nothing was "
    "changed."
)
UNDO_LOST = "The copies Keep made of your files are not in the trash any more ({names}), so nothing was changed."
UNDO_FAILED = "Undo could not put every file back ({why}). {back}"
# Review 2 of 23-d: Undo's OWN refusals. Keep's say "nothing was kept", which
# is false once Keep has run; none of these says it.
#: Keep's record (``trash/<stamp>/council/keep.json``) is not there any more.
UNDO_RECORD_GONE = (
    "Keep's record of the files it wrote is not in the trash any more, so Undo cannot tell what to put "
    "back. Nothing was changed."
)
#: Keep's record is there but is not what Iron Jarvis wrote.
UNDO_TAMPERED = (
    "Keep's record of the files it wrote does not match what Iron Jarvis wrote, so Undo cannot trust it. "
    "Nothing was changed."
)
UNDO_FOLDER_GONE = "Your folder is not there any more, so Undo cannot put its files back. Nothing was changed."
UNDO_OUTSIDE = (
    "A file Keep wrote would now land outside your folder ({name}), so Undo did not touch it. Nothing was "
    "changed."
)
#: H-21 (23-d): Undo refused: a folder Keep wrote into is a file now, so the
#: file Keep wrote is not where Keep wrote it (said, never "outside your
#: folder": a link on the way still says that).
UNDO_NOT_A_FOLDER = (
    "{where} in your folder is not a folder any more, so {name} is not where Keep wrote it and Undo did "
    "not touch it. Nothing was changed."
)


class CopyRefused(Exception):
    """A plain copy, Keep or Undo refused, in words; ``status`` is the HTTP code."""

    def __init__(self, detail: str, status: int = 409) -> None:
        super().__init__(detail)
        self.status = status


class NotAFolder(CopyRefused):
    """H-21: :func:`_target` refused because a folder on the way (``where``,
    posix, inside the folder) is a file now: inside the folder, so never
    said as "outside" it."""

    def __init__(self, rel: str, where: str) -> None:
        super().__init__(NOT_A_FOLDER.format(where=where, name=rel))
        self.where = where


# --------------------------------------------------------------------------- #
# the one screen (copy time and Keep time alike)
# --------------------------------------------------------------------------- #


def _is_link(p: Path) -> bool:
    try:
        if p.is_symlink():
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(str(p)))
    except OSError:
        return True


def skipped_dir(rel_dir: str, root: Path) -> str:
    """Why a folder is never copied (its why in words), "" when it is.
    ``rel_dir`` is posix-relative to ``root``."""
    from .night_commit import _heavy, why_words, DEPENDENCY

    name = PurePosixPath(rel_dir).name
    low = name.lower()
    if low in _NEVER_DIRS or low.endswith(_NEVER_DIR_SUFFIXES):
        return "a repository's own records"
    if _heavy(rel_dir + "/x", root):
        return why_words(DEPENDENCY)
    return ""


def skipped(rel: str) -> bool:
    """Is a FILE's path one no copy holds and Keep never writes (inside a
    folder :func:`skipped_dir` names, or a cache file)? Pure on the path
    (a folder is a virtual environment only when it says so: that reading
    is :func:`skipped_dir`'s at walk time)."""
    from .night_commit import _HEAVY_DIRS, _HEAVY_SUFFIXES

    parts = PurePosixPath(rel).parts
    if not parts or rel.lower().endswith(_HEAVY_SUFFIXES):
        return True
    for part in parts[:-1]:
        low = part.lower()
        if low in _NEVER_DIRS or low.endswith(_NEVER_DIR_SUFFIXES) or low in _HEAVY_DIRS:
            return True
    return False


def screened(rel: str, data: "bytes | None", size: int, *, before: "bytes | None" = None) -> str:
    """Why a file must not be copied or written (its why in words), "" when it
    may: a secret's own name, larger than the night commit's limit, or text
    holding a secret-shaped value (for a changed file, only a value its
    ``before`` did not hold). ``data`` None = not read (too large)."""
    from .night_commit import LARGE, MAX_COMMIT_FILE_BYTES, SECRET, _text, secret_name, secrets_in, why_words

    if secret_name(rel):
        return why_words(SECRET)
    if size > MAX_COMMIT_FILE_BYTES or data is None:
        return why_words(LARGE)
    text = _text(data)
    if text is None:
        return ""
    found = secrets_in(text)
    if found and before is not None:
        old = _text(before)
        if old is not None:
            found -= secrets_in(old)
    return why_words(SECRET) if found else ""


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _walk(root: Path) -> "tuple[list[str], list[dict[str, str]]]":
    """Every file under ``root`` the screen lets through by its PATH (posix
    relative paths, sorted), and what it left out by folder or link
    (``[{path, why}]``, one entry per folder). Bounded: more than
    :data:`MAX_FILES` raises :class:`CopyRefused`."""
    files: list[str] = []
    left: list[dict[str, str]] = []
    for here, dirs, names in os.walk(root, followlinks=False):
        base = Path(here)
        rel_here = base.relative_to(root).as_posix()
        rel_here = "" if rel_here == "." else rel_here
        keep_dirs = []
        for d in sorted(dirs):
            rel = f"{rel_here}/{d}" if rel_here else d
            if _is_link(base / d):
                left.append({"path": rel + "/", "why": "a link to somewhere else"})
                continue
            why = skipped_dir(rel, root)
            if why:
                left.append({"path": rel + "/", "why": why})
                continue
            keep_dirs.append(d)
        dirs[:] = keep_dirs
        for n in sorted(names):
            rel = f"{rel_here}/{n}" if rel_here else n
            p = base / n
            if _is_link(p):
                left.append({"path": rel, "why": "a link to somewhere else"})
                continue
            if skipped(rel):
                continue
            files.append(rel)
            if len(files) > MAX_FILES:
                raise CopyRefused(TOO_BIG.format(what=f"more than {MAX_FILES:,} files"))
    return sorted(files), left


# --------------------------------------------------------------------------- #
# making the copies
# --------------------------------------------------------------------------- #


def _strip_local_win_prefix(text: str) -> str:
    if len(text) >= 6 and text[:4] in ("\\\\?\\", "\\??\\") and text[4].isalpha() and text[5] == ":":
        return text[4:]
    return text


def _link_hop_network(where: Path | str, *, _hops: int = 16) -> bool:
    """Walk components top-down and follow up to 16 symlink/junction hops
    without calling ``resolve()``; return True if any component or target
    spells a network/device location (C14-A12)."""
    from ..tools.base import _network_spelling

    raw = str(where or "").strip()
    if not raw:
        return False
    if _network_spelling(raw):
        return True
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    p = Path(raw)
    if not p.is_absolute():
        try:
            p = Path(os.path.abspath(raw)) if ".." not in p.parts else (Path(os.getcwd()) / p)
        except OSError:
            return True
    parts = p.parts
    if not parts:
        return False
    cur = Path(parts[0])
    if _network_spelling(str(cur)):
        return True
    for idx in range(1, len(parts)):
        part = parts[idx]
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if _network_spelling(str(cur)):
            return True
        try:
            is_link = cur.is_symlink() or bool(is_junction(cur))
        except OSError:
            return True
        if is_link:
            if _hops <= 0:
                return True
            try:
                raw_target = os.readlink(cur)
            except OSError:
                return True
            if _network_spelling(raw_target):
                return True
            clean = _strip_local_win_prefix(raw_target)
            nxt = Path(clean)
            if not nxt.is_absolute():
                nxt = cur.parent / nxt
            rest = parts[idx + 1 :]
            next_full = nxt.joinpath(*rest) if rest else nxt
            return _link_hop_network(next_full, _hops=_hops - 1)
    return False


def can_copy(folder: str, *, engine: Any = None) -> str:
    """Why ``folder`` cannot get plain copies ("" = it can). Its spelling
    first (a network place, a drive's top or the home folder), then symlinks
    and junctions, real target policy (``fs_policy`` and Client Wall), and
    directory existence. BLOCKING."""
    from ..core.fs_policy import fs_read_ok, is_protected_path
    from ..tools.base import _network_spelling as _base_network_spelling
    from .branches import _top_folder
    from .sessions import _network_spelling

    text = str(folder or "").strip()
    if not text:
        return NOT_MADE.format(why="no folder")
    if _network_spelling(text) or _base_network_spelling(text):
        return NETWORK
    where = Path(text)
    if not where.is_absolute() or _top_folder(where):
        return TOP_FOLDER
    if _link_hop_network(where):
        return NETWORK
    if not where.is_dir():
        return NOT_MADE.format(why="the folder is not there")
    try:
        real = where.resolve(strict=True)
    except OSError:
        return NOT_MADE.format(why="the folder could not be opened")
    if _network_spelling(str(real)) or _base_network_spelling(str(real)):
        return NETWORK
    if _top_folder(real):
        return TOP_FOLDER
    try:
        if is_protected_path(str(where)) or is_protected_path(str(real)):
            return NOT_MADE.format(why="that folder is protected")
        ok_real, why_real = fs_read_ok(str(real))
        if not ok_real:
            return NOT_MADE.format(why=why_real or "Iron Jarvis may not read that folder")
        if str(where) != str(real):
            ok_where, why_where = fs_read_ok(str(where))
            if not ok_where:
                return NOT_MADE.format(why=why_where or "Iron Jarvis may not read that folder")
    except Exception:  # noqa: BLE001 — fail closed on policy error
        return NOT_MADE.format(why="that folder's permissions could not be checked")
    # Client Wall enforcement (C14-A12): refuse spanning/foreign client folders
    # or unreadable wall state before copying files into <home>/workspaces/council/.
    try:
        from ..workmap.clients import store as client_store, wall

        if not wall.on_owner_screen():
            cur = wall.current()
            if not getattr(cur, "ok", True):
                return NOT_MADE.format(why="the Client Wall could not be verified")
            if engine is not None:
                turn, cmap = wall.turn_and_map(engine, str(real), "")
                if not getattr(turn, "ok", False) or cmap is None:
                    return NOT_MADE.format(why="the Client Wall could not be verified")
                if getattr(turn, "spans", False):
                    return NOT_MADE.format(why="that folder holds more than one client's work")
                if not wall.may_tell(cur, cmap, folder=str(real), title=real.name):
                    return NOT_MADE.format(why="that folder belongs to another client")
            else:
                empty = client_store.EMPTY_MAP
                if empty.spans(str(real)):
                    return NOT_MADE.format(why="that folder holds more than one client's work")
                if (
                    getattr(cur, "outside", False)
                    or getattr(cur, "owner", None) is not None
                    or getattr(cur, "spans", False)
                ):
                    if not wall.may_tell(cur, empty, folder=str(real), title=real.name):
                        return NOT_MADE.format(why="that folder belongs to another client")
    except Exception:  # noqa: BLE001 — fail closed on Client Wall error
        return NOT_MADE.format(why="the Client Wall could not be verified")
    return ""


def fits(folder: str) -> str:
    """Why ``folder`` is too big for plain copies ("" = it fits): more than
    :data:`MAX_FILES` files the screen lets through, or more than
    :data:`MAX_BYTES` bytes of the files a copy would hold (by size; files
    larger than the night commit's limit are left out of a copy, so not
    counted). The start card reads it, so the limits are said BEFORE Start.
    Bounded: it stops at the first limit passed. BLOCKING (a walk and a stat
    per file)."""
    from .night_commit import secret_name

    root = Path(str(folder or ""))
    try:
        names, _left = _walk(root)
    except CopyRefused as exc:
        return str(exc)
    except OSError:
        return ""
    total = 0
    limit = _max_read()
    for rel in names:
        try:
            size = (root / rel).lstat().st_size
        except OSError:
            continue
        if size > limit or secret_name(rel):
            continue
        total += size
        if total > MAX_BYTES:
            return TOO_BIG.format(what="more than 1 GB of files")
    return ""


def plain_problem(folder: str) -> str:
    """Why ``folder`` cannot get plain copies ("" = it can): how it is
    written (:func:`can_copy`), then its size (:func:`fits`). BLOCKING."""
    return can_copy(folder) or fits(folder)


def home_of(platform: Any) -> Path:
    home = getattr(getattr(platform, "config", None), "home", None)
    if not home:
        raise CopyRefused(NOT_MADE.format(why="Iron Jarvis's own folder is not known"))
    return Path(home)


def _safe(part: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part or ""))[:60] or "x"


def _write_json(p: Path, body: dict[str, Any]) -> str:
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, p)
    return _hash(raw)


def _read_json(p: Path, want: str) -> "dict[str, Any] | None":
    """A record Iron Jarvis wrote, only when its bytes hash to ``want``."""
    try:
        raw = p.read_bytes()
    except OSError:
        return None
    if not want or _hash(raw) != want:
        return None
    try:
        got = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return got if isinstance(got, dict) else None


def make(home: Path, folder: str, copy_id: str, n: int, *, engine: Any = None) -> dict[str, Any]:
    """ONE plain copy of ``folder`` for attempt ``n`` of the council
    ``copy_id``: the files the screen lets through, each one's hash in a
    manifest beside the copy. Answers the attempt's copy facts ``{copy,
    manifest, manifest_sha, folder, left_out}``. Raises :class:`CopyRefused`
    (the half-made copy is removed: it holds nothing of the user's that is
    not still in their folder). BLOCKING."""
    problem = can_copy(folder, engine=engine)
    if problem:
        raise CopyRefused(problem)
    src = Path(folder)
    top = Path(home).joinpath(*ROOT, _safe(copy_id))
    dest = top / str(int(n))
    manifest = top / f"{int(n)}.json"
    if dest.exists() or manifest.exists():
        raise CopyRefused(NOT_MADE.format(why="a copy with that name is there already"))
    try:
        names, left = _walk(src)
        hashes: dict[str, str] = {}
        total = 0
        dest.mkdir(parents=True)
        for rel in names:
            p = src / rel
            try:
                size = p.lstat().st_size
            except OSError:
                continue  # gone since the walk
            data = None
            if size <= _max_read():
                try:
                    data = p.read_bytes()
                except OSError:
                    continue
            why = screened(rel, data, size)
            if why:
                left.append({"path": rel, "why": why})
                continue
            assert data is not None
            total += len(data)
            if total > MAX_BYTES:
                raise CopyRefused(TOO_BIG.format(what="more than 1 GB of files"))
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            _copy_mode(p, out)
            hashes[rel] = _hash(data)
        # The names the copy left out ride the manifest too: Keep tells a
        # file the copy never held from a file changed since (review 1).
        sha = _write_json(manifest, {"folder": str(src), "copy": str(dest), "files": hashes,
                                     "left_out": [str(x["path"]) for x in left]})
    except CopyRefused:
        _remove_quietly(dest, manifest)
        raise
    except OSError as exc:
        _remove_quietly(dest, manifest)
        raise CopyRefused(NOT_MADE.format(why=_os_words(exc))) from None
    return {"copy": str(dest), "manifest": str(manifest), "manifest_sha": sha, "folder": str(src),
            "left_out": left}


def make_all(home: Path, folder: str, copy_id: str, count: int, *, engine: Any = None) -> list[dict[str, Any]]:
    """:func:`make` for each attempt; all or nothing (a failure removes the
    copies made). BLOCKING."""
    made: list[dict[str, Any]] = []
    try:
        for n in range(1, int(count) + 1):
            made.append(make(home, folder, copy_id, n, engine=engine))
    except CopyRefused:
        for got in made:
            _remove_quietly(Path(got["copy"]), Path(got["manifest"]))
        raise
    return made


def _max_read() -> int:
    from .night_commit import MAX_COMMIT_FILE_BYTES

    return MAX_COMMIT_FILE_BYTES


def _copy_mode(src: Path, dest: Path) -> None:
    try:
        shutil.copymode(src, dest)
    except OSError:
        pass


def _remove_quietly(dest: Path, manifest: Path) -> None:
    """Take back a half-made copy (it was made a moment ago from files still
    in the user's folder, so nothing of theirs is lost)."""
    try:
        if dest.exists():
            shutil.rmtree(dest, onerror=_force)
        if manifest.exists():
            manifest.unlink()
    except OSError:
        log.debug("a half-made council copy could not be removed", exc_info=True)


def _force(fn: Callable[..., Any], path: str, _exc: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    except OSError:
        pass


def _os_words(exc: OSError) -> str:
    return (exc.strerror or "a file could not be read or written").rstrip(".").lower()


# --------------------------------------------------------------------------- #
# the facts a card keeps
# --------------------------------------------------------------------------- #

_FACT_KEYS = ("copy", "manifest", "manifest_sha", "folder")


def clean(raw: Any) -> "dict[str, str] | None":
    """A card item's ``copy`` facts — four plain strings — or None."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for k in _FACT_KEYS:
        v = raw.get(k)
        if not isinstance(v, str) or not v.strip() or len(v) > 4096:
            return None
        out[k] = v
    if not re.fullmatch(r"[0-9a-f]{64}", out["manifest_sha"]):
        return None
    return out


def _under(child: Path, parent: Path) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(child))
        p = os.path.normcase(os.path.realpath(parent))
    except (OSError, ValueError):
        return False
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def _manifest(facts: dict[str, str], home: "Path | None" = None) -> "dict[str, Any] | None":
    """The copy's manifest, only when it is the one Iron Jarvis wrote and
    names that copy and that folder (and, given ``home``, lives under its
    council folder)."""
    p = Path(facts["manifest"])
    if home is not None and not _under(p, Path(home).joinpath(*ROOT)):
        return None
    got = _read_json(p, facts["manifest_sha"])
    if got is None or not isinstance(got.get("files"), dict):
        return None
    if str(got.get("copy") or "") != facts["copy"] or str(got.get("folder") or "") != facts["folder"]:
        return None
    return got


def is_live(facts: "dict[str, str] | None") -> bool:
    """Is the copy still beside the user's work (not in the trash)?"""
    return bool(facts) and Path(facts["copy"]).is_dir()  # type: ignore[index]


# --------------------------------------------------------------------------- #
# what an attempt changed
# --------------------------------------------------------------------------- #


def changes(facts: "dict[str, str] | None", home: "Path | None" = None) -> "dict[str, Any] | None":
    """The attempt's changes against its manifest: ``{changed, new, removed}``
    (sorted posix paths Keep would write or remove) and ``left_out`` (files
    it changed or made that the screen keeps out of your folder, ``[{path,
    why}]``), plus ``hashes`` (each written file's new hash). None when the
    copy or its manifest cannot be read. BLOCKING."""
    if not facts:
        return None
    man = _manifest(facts, home)
    copy = Path(facts["copy"])
    if man is None or not copy.is_dir():
        return None
    start: dict[str, str] = {str(k): str(v) for k, v in man["files"].items()}
    try:
        names, _left = _walk(copy)
    except CopyRefused:
        return None
    folder = Path(facts["folder"])
    out: dict[str, Any] = {"changed": [], "new": [], "removed": [], "left_out": [], "hashes": {}}
    seen = set()
    for rel in names:
        seen.add(rel)
        p = copy / rel
        try:
            size = p.lstat().st_size
            data = p.read_bytes() if size <= _max_read() else None
        except OSError:
            continue
        sha = _hash(data) if data is not None else ""
        was = start.get(rel)
        if was is not None and sha == was:
            continue
        before = None
        if was is not None:
            before = _folder_bytes(folder / rel, was)
            if before is None:
                # The start cannot be read back: any secret shape counts.
                before = b""
        why = screened(rel, data, size, before=before)
        if why:
            out["left_out"].append({"path": rel, "why": why})
            continue
        out["hashes"][rel] = sha
        out["changed" if was is not None else "new"].append(rel)
    for rel in sorted(start):
        if rel not in seen:
            out["removed"].append(rel)
    return out


def changed_names(facts: "dict[str, str] | None") -> list[str]:
    """Every file the attempt changed, made or removed (the card's files)."""
    got = changes(facts)
    if got is None:
        return []
    return sorted({*got["changed"], *got["new"], *got["removed"]})


def _folder_bytes(p: Path, want: str) -> "bytes | None":
    """The user's file as it was when the copy was made — its bytes, only
    while they still hash to ``want``."""
    try:
        if not p.is_file() or _is_link(p) or p.stat().st_size > _max_read():
            return None
        data = p.read_bytes()
    except OSError:
        return None
    return data if _hash(data) == want else None


def _lines(data: bytes) -> "list[str] | None":
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace").splitlines(keepends=True)


def changed_lines(facts: "dict[str, str] | None") -> "int | None":
    """Lines the attempt changed (added + removed), against your folder's
    files as they were at the start (read back only while they still match).
    A file that is not text counts 0. None when it cannot be told. BLOCKING."""
    import difflib

    got = changes(facts)
    if got is None:
        return None
    man = _manifest(facts) or {"files": {}}  # type: ignore[arg-type]
    folder, copy = Path(facts["folder"]), Path(facts["copy"])  # type: ignore[index]
    total = 0
    for rel in [*got["changed"], *got["new"], *got["removed"]]:
        was = man["files"].get(rel)
        old: "bytes | None" = b""
        if was is not None:
            old = _folder_bytes(folder / rel, str(was))
            if old is None:
                return None
        try:
            new = (copy / rel).read_bytes() if rel not in got["removed"] else b""
        except OSError:
            return None
        if len(old) > MAX_DIFF_BYTES or len(new) > MAX_DIFF_BYTES:
            continue
        a, b = _lines(old), _lines(new)
        if a is None or b is None:
            continue
        for line in difflib.unified_diff(a, b, n=0):
            if line.startswith(("+++", "---", "@@")):
                continue
            if line.startswith(("+", "-")):
                total += 1
    return total


def change_text(facts: "dict[str, str] | None") -> str:
    """One attempt's change for the council's reviewer: a unified diff of
    each changed file against your folder's file as it was, each new file,
    each removed file named — masked BEFORE any cut, bounded. "" when it
    cannot be read or nothing changed. BLOCKING."""
    import difflib

    from ..detections.redact import mask

    got = changes(facts)
    if got is None:
        return ""
    man = _manifest(facts) or {"files": {}}  # type: ignore[arg-type]
    folder, copy = Path(facts["folder"]), Path(facts["copy"])  # type: ignore[index]
    blocks: list[str] = []
    used = 0
    for rel in got["changed"]:
        old = _folder_bytes(folder / rel, str(man["files"].get(rel) or ""))
        try:
            new = (copy / rel).read_bytes()
        except OSError:
            continue
        a = _lines(old) if old is not None and len(old) <= MAX_DIFF_BYTES else None
        b = _lines(new) if len(new) <= MAX_DIFF_BYTES else None
        if a is None or b is None:
            blocks.append(f"Changed file `{rel}` (not shown)")
            continue
        diff = "".join(difflib.unified_diff(a, b, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
        text = str(mask(diff))
        used += len(text)
        blocks.append(text)
    for rel in got["new"]:
        try:
            data = (copy / rel).read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            blocks.append(f"New file `{rel}` (binary, not shown)")
            continue
        body = str(mask(data.decode("utf-8", "replace")))
        room = max(0, min(MAX_NEW_FILE_CHARS, MAX_CHANGE_CHARS - used))
        if room < 200:
            blocks.append(f"New file `{rel}` (not shown, to keep this short)")
            continue
        if len(body) > room:
            body = body[:room].rstrip() + "\n[… the rest is left out]"
        used += len(body)
        blocks.append(f"New file `{rel}`:\n{body}")
    for rel in got["removed"]:
        blocks.append(f"Removed file `{rel}`")
    text = "\n\n".join(blocks)
    if len(text) > MAX_CHANGE_CHARS:
        text = text[:MAX_CHANGE_CHARS].rstrip() + "\n[the rest of this attempt's change is left out]"
    return text


# --------------------------------------------------------------------------- #
# Keep, Undo, the trash
# --------------------------------------------------------------------------- #


def _names(paths: list[str]) -> str:
    shown = paths[:NAMES_SHOWN]
    more = len(paths) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _stamp_dir(home: Path, kind: str) -> Path:
    from .branches import _stamp

    base = Path(home) / "trash" / _stamp()
    target = base / kind
    n = 1
    while target.exists():
        n += 1
        target = base / f"{kind}-{n}"
    return target


def _target(folder: Path, rel: str) -> Path:
    """Where ``rel`` lands in ``folder`` — refused when it would land outside
    it (a ``..``, an absolute name, or a link on the way)."""
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts or ":" in pure.parts[0]:
        raise CopyRefused(OUTSIDE.format(name=rel))
    out = folder.joinpath(*pure.parts)
    cur = folder
    for i, part in enumerate(pure.parts[:-1]):
        cur = cur / part
        if cur.exists() and _is_link(cur):
            raise CopyRefused(OUTSIDE.format(name=rel))
        if cur.exists() and not cur.is_dir():
            # H-21: a folder that became a file is IN the folder: said so.
            raise NotAFolder(rel, "/".join(pure.parts[: i + 1]))
    if out.exists() and _is_link(out):
        raise CopyRefused(OUTSIDE.format(name=rel))
    if not _under(out.parent if out.parent.exists() else folder, folder):
        raise CopyRefused(OUTSIDE.format(name=rel))
    return out


def _write(dest: Path, data: bytes, mode_from: "Path | None" = None) -> None:
    """``data`` into ``dest`` in one step (a temporary file beside it, then a
    replace)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.ij-{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_bytes(data)
        if mode_from is not None:
            _copy_mode(mode_from, tmp)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _now_hash(p: Path) -> "str | None":
    """The file's hash now; None when there is no file there."""
    try:
        if not os.path.lexists(p):
            return None
        if _is_link(p) or not p.is_file():
            return "not-a-file"
        return _hash_file(p)
    except OSError:
        return "unreadable"


def keep(home: Path, facts: "dict[str, str] | None", label: str) -> dict[str, Any]:
    """KEEP a plain-copy attempt into the user's folder (a person's press;
    the caller holds the folder's lock). Refused with NOTHING written when a
    file it would write or remove changed in the folder since the copy was
    made. Each replaced or removed file is copied to the trash FIRST, then
    written. Answers ``{written, removed, trash, record, record_sha,
    left_out}``. Raises :class:`CopyRefused`. BLOCKING."""
    if not facts or not Path(facts["copy"]).is_dir():
        raise CopyRefused(GONE)
    man = _manifest(facts, home)
    if man is None:
        raise CopyRefused(TAMPERED)
    folder = Path(facts["folder"])
    if not folder.is_dir():
        raise CopyRefused(FOLDER_GONE)
    got = changes(facts, home)
    if got is None:
        raise CopyRefused(GONE)
    start: dict[str, str] = {str(k): str(v) for k, v in man["files"].items()}
    todo = [*got["changed"], *got["new"], *got["removed"]]
    if not todo:
        raise CopyRefused(NOTHING.format(label=label))
    targets = {rel: _target(folder, rel) for rel in todo}
    # H-21: a rename by the case of its letters only, on a disk that treats
    # both names as one file: said so (the new name "is there" because it is
    # the old file, never "your folder changed"), nothing written.
    by_case = _case_only(got, targets)
    if by_case:
        raise CopyRefused(CASE_ONLY.format(names=_names(by_case)))
    moved_on = [rel for rel in todo if _now_hash(targets[rel]) != start.get(rel)]
    if moved_on:
        # A NEW file whose name the copy left out (too large, or it looks
        # like a secret) did not change since: the copy never held it.
        left_names = _left_out_names(man)
        never_held = [rel for rel in moved_on if rel not in start and _was_left_out(rel, left_names)]
        changed_since = [rel for rel in moved_on if rel not in never_held]
        if changed_since:
            raise CopyRefused(CHANGED_SINCE.format(names=_names(sorted(changed_since))))
        raise CopyRefused(LEFT_OUT_THERE.format(names=_names(sorted(never_held))))
    trash = _stamp_dir(home, TRASH_KIND)
    files_dir = trash / "files"
    rows: list[dict[str, Any]] = []
    try:
        for rel in sorted({*got["changed"], *got["removed"]}):
            data = targets[rel].read_bytes()
            if _hash(data) != start[rel]:
                raise CopyRefused(CHANGED_SINCE.format(names=rel))
            keep_at = files_dir.joinpath(*PurePosixPath(rel).parts)
            keep_at.parent.mkdir(parents=True, exist_ok=True)
            keep_at.write_bytes(data)
            if _hash_file(keep_at) != start[rel]:
                raise OSError("a copy in the trash did not match")
    except OSError as exc:
        raise CopyRefused(TRASH_FIRST_FAILED.format(why=_os_words(exc))) from None
    done: list[dict[str, Any]] = []
    #: The folders Keep made for the files it added (posix, parents first):
    #: a failed Keep and Undo Keep take them away again while they are empty.
    made_dirs: list[str] = []
    try:
        for rel in sorted(todo):
            dest = targets[rel]
            if _now_hash(dest) != start.get(rel):
                raise CopyRefused(CHANGED_SINCE.format(names=rel))
            if rel in got["removed"]:
                dest.unlink()
                row = {"path": rel, "kind": "removed", "before": start[rel], "after": None}
            else:
                src = Path(facts["copy"]).joinpath(*PurePosixPath(rel).parts)
                data = src.read_bytes()
                if _hash(data) != got["hashes"][rel]:
                    raise CopyRefused(CHANGED_SINCE.format(names=rel))
                made_dirs.extend(_missing_dirs(folder, rel))
                _write(dest, data, mode_from=src)
                row = {"path": rel, "kind": "changed" if rel in start else "new",
                       "before": start.get(rel), "after": got["hashes"][rel]}
            done.append(row)
            rows.append(row)
    except Exception as exc:  # noqa: BLE001 — ANY failure puts back what was written
        if not done:
            _remove_empty_dirs(folder, made_dirs)
            if isinstance(exc, CopyRefused):
                raise
            raise CopyRefused(WRITE_FAILED.format(why=_fail_words(exc), back=NOTHING_CHANGED)) from None
        left = _roll_back(folder, files_dir, done)
        _remove_empty_dirs(folder, made_dirs)
        back = PUT_BACK if not left else NOT_PUT_BACK.format(names=_names(left), trash=str(trash))
        why = str(exc) if isinstance(exc, CopyRefused) else _fail_words(exc)
        raise CopyRefused(WRITE_FAILED.format(why=why.rstrip("."), back=back)) from None
    record = {"folder": str(folder), "files": rows, "trash": str(trash), "dirs": made_dirs}
    sha = _write_json(trash / "keep.json", record)
    return {"written": [r["path"] for r in rows if r["kind"] != "removed"],
            "removed": [r["path"] for r in rows if r["kind"] == "removed"],
            "trash": str(trash), "record": str(trash / "keep.json"), "record_sha": sha,
            "left_out": list(got["left_out"])}


def _case_only(got: dict[str, Any], targets: dict[str, Path]) -> list[str]:
    """H-21: "old to New" for each file the attempt renamed by the case of
    its letters only (a NEW name and a REMOVED name equal but for case)
    where your folder's disk takes both names as ONE file (Windows, a Mac
    as it comes). [] on a disk that tells case apart (Linux): there the
    rename is two plain changes and Keep makes it."""
    removed: dict[str, list[str]] = {}
    for rel in got["removed"]:
        removed.setdefault(rel.lower(), []).append(rel)
    out: list[str] = []
    for rel in got["new"]:
        for old in removed.get(rel.lower(), ()):
            if old == rel:
                continue
            a, b = targets.get(rel), targets.get(old)
            try:
                if a is not None and b is not None and os.path.lexists(a) and os.path.lexists(b) \
                        and os.path.samefile(a, b):
                    out.append(f"{old} to {rel}")
            except OSError:
                continue
    return sorted(out)


def _left_out_names(man: dict[str, Any]) -> list[str]:
    """The names the copy left out (its manifest's own list; [] for a copy
    made before the list was kept)."""
    raw = man.get("left_out")
    return [str(x) for x in raw if isinstance(x, str)] if isinstance(raw, list) else []


def _was_left_out(rel: str, names: list[str]) -> bool:
    """Was ``rel`` left out of the copy (named itself, or under a folder the
    copy left out)? Case is ignored where the PC ignores it."""
    # Lower case where the PC ignores case (``os.path.normcase`` would turn
    # "/" into "\\" on Windows and lose a folder's trailing "/").
    fold = str.lower if os.name == "nt" else str
    want = fold(rel)
    for n in names:
        n = fold(n)
        if want == n or (n.endswith("/") and want.startswith(n)):
            return True
    return False


def _missing_dirs(folder: Path, rel: str) -> list[str]:
    """The folders on the way to ``rel`` that are not in ``folder`` yet
    (posix, parents first)."""
    out: list[str] = []
    parts = PurePosixPath(rel).parts[:-1]
    for i in range(1, len(parts) + 1):
        sub = "/".join(parts[:i])
        if not os.path.lexists(folder.joinpath(*parts[:i])):
            out.append(sub)
    return out


def _remove_empty_dirs(folder: Path, dirs: list[str]) -> list[str]:
    """Take away the folders Keep made (deepest first), each only while it
    is EMPTY, a real folder and inside ``folder``: answers the ones that
    stay (something else is in them now)."""
    stayed: list[str] = []
    for rel in sorted({d for d in dirs if isinstance(d, str) and d}, key=lambda d: (-d.count("/"), d)):
        try:
            p = _target(folder, rel + "/x").parent
        except CopyRefused:
            continue
        try:
            if not os.path.lexists(p):
                continue
            if _is_link(p) or not p.is_dir():
                stayed.append(rel)
                continue
            p.rmdir()
        except OSError:
            stayed.append(rel)
    return stayed


def _fail_words(exc: BaseException) -> str:
    """Why a write failed, in words (any failure, not only a file's)."""
    if isinstance(exc, OSError):
        return _os_words(exc)
    return "something went wrong while writing"


def _roll_back(folder: Path, files_dir: Path, done: list[dict[str, Any]]) -> list[str]:
    """Put back what a failed Keep had written (its earlier copies are in the
    trash): returns the paths that could not be."""
    left: list[str] = []
    for row in reversed(done):
        rel = row["path"]
        dest = folder.joinpath(*PurePosixPath(rel).parts)
        try:
            if row["kind"] == "new":
                if dest.exists():
                    dest.unlink()
            else:
                _write(dest, files_dir.joinpath(*PurePosixPath(rel).parts).read_bytes())
        except OSError:
            left.append(rel)
    return left


def clean_keep(raw: Any) -> "dict[str, str] | None":
    """A card's ``plain_keep`` facts ``{record, record_sha, trash}``."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for k in ("record", "record_sha", "trash"):
        v = raw.get(k)
        if not isinstance(v, str) or not v.strip() or len(v) > 4096:
            return None
        out[k] = v
    if not re.fullmatch(r"[0-9a-f]{64}", out["record_sha"]):
        return None
    return out


def undo(home: Path, kept: "dict[str, str] | None", folder: str) -> dict[str, Any]:
    """UNDO KEEP (a person's press; the caller holds the folder's lock): every
    file Keep wrote or removed goes back to how it was, from the copies Keep
    put in the trash — only while each is still EXACTLY as Keep left it
    (else refused, nothing changed). A file Keep added moves to the trash,
    and a folder Keep made for it goes while it is empty.
    Answers ``{restored, trash}``. Raises :class:`CopyRefused`. BLOCKING."""
    if not kept:
        raise CopyRefused(UNDO_NONE)
    trash = Path(kept["trash"])
    rec_path = Path(kept["record"])
    trash_root = Path(home) / "trash"
    if not _under(rec_path, trash_root) or not _under(trash, trash_root) or rec_path.parent != trash:
        raise CopyRefused(UNDO_TAMPERED)
    if not os.path.lexists(rec_path):
        raise CopyRefused(UNDO_RECORD_GONE)
    rec = _read_json(rec_path, kept["record_sha"])
    if rec is None or not isinstance(rec.get("files"), list) or str(rec.get("folder") or "") != str(folder):
        raise CopyRefused(UNDO_TAMPERED)
    where = Path(folder)
    if not where.is_dir():
        raise CopyRefused(UNDO_FOLDER_GONE)
    files_dir = trash / "files"
    rows = [r for r in rec["files"] if isinstance(r, dict) and isinstance(r.get("path"), str)]
    targets: dict[str, Path] = {}
    for r in rows:
        try:
            targets[r["path"]] = _target(where, r["path"])
        except NotAFolder as exc:
            raise CopyRefused(UNDO_NOT_A_FOLDER.format(where=exc.where, name=r["path"])) from None
        except CopyRefused:
            raise CopyRefused(UNDO_OUTSIDE.format(name=r["path"])) from None
    moved_on = [r["path"] for r in rows if _now_hash(targets[r["path"]]) != r.get("after")]
    if moved_on:
        raise CopyRefused(UNDO_CHANGED.format(names=_names(sorted(moved_on))))
    backups: dict[str, bytes] = {}
    lost: list[str] = []
    for r in rows:
        if r.get("before"):
            try:
                data = files_dir.joinpath(*PurePosixPath(r["path"]).parts).read_bytes()
            except OSError:
                lost.append(r["path"])
                continue
            if _hash(data) != r["before"]:
                lost.append(r["path"])
                continue
            backups[r["path"]] = data
    if lost:
        raise CopyRefused(UNDO_LOST.format(names=_names(sorted(lost))))
    out_trash = _stamp_dir(home, UNDO_TRASH_KIND)
    done: list[tuple[dict[str, Any], "bytes | None"]] = []
    try:
        for r in rows:
            rel = r["path"]
            dest = targets[rel]
            if _now_hash(dest) != r.get("after"):
                raise CopyRefused(UNDO_CHANGED.format(names=rel))
            now = dest.read_bytes() if r.get("after") else None
            if now is not None:
                # What Keep wrote moves to the trash before it is replaced.
                aside = out_trash.joinpath(*PurePosixPath(rel).parts)
                aside.parent.mkdir(parents=True, exist_ok=True)
                aside.write_bytes(now)
            if r.get("before"):
                _write(dest, backups[rel])
            else:
                dest.unlink()
            done.append((r, now))
    except Exception as exc:  # noqa: BLE001 — ANY failure puts back what was undone
        left: list[str] = []
        for r, now in reversed(done):
            dest = targets[r["path"]]
            try:
                if now is None:
                    if dest.exists():
                        dest.unlink()
                else:
                    _write(dest, now)
            except OSError:
                left.append(r["path"])
        if not done:
            if isinstance(exc, CopyRefused):
                raise
            raise CopyRefused(UNDO_FAILED.format(why=_fail_words(exc), back=NOTHING_CHANGED)) from None
        back = PUT_BACK if not left else NOT_PUT_BACK.format(names=_names(left), trash=str(out_trash))
        why = str(exc) if isinstance(exc, CopyRefused) else _fail_words(exc)
        raise CopyRefused(UNDO_FAILED.format(why=why.rstrip("."), back=back)) from None
    # The folders Keep made for the files it added go too, while empty.
    dirs = rec.get("dirs")
    _remove_empty_dirs(where, [d for d in dirs if isinstance(d, str)] if isinstance(dirs, list) else [])
    return {"restored": [r["path"] for r in rows], "trash": str(out_trash) if out_trash.exists() else ""}


def trash_copy(home: Path, facts: "dict[str, str] | None") -> str:
    """Move an attempt's copy (and its manifest) to ``<home>/trash/<stamp>/``
    — never deleted. Answers where it went ("" when it was gone already).
    Refused (:class:`CopyRefused`) for a copy that is not under the council's
    folder, or one that could not move. BLOCKING."""
    if not facts:
        return ""
    copy = Path(facts["copy"])
    if not copy.exists():
        return ""
    if not _under(copy, Path(home).joinpath(*ROOT)) or _is_link(copy):
        raise CopyRefused("That copy is not one Iron Jarvis made, so it was left alone.")
    target = _stamp_dir(home, f"council-{_safe(copy.parent.name)}-{_safe(copy.name)}")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(copy), str(target))
    except OSError as exc:
        raise CopyRefused(f"it could not be moved to the trash ({_os_words(exc)})") from None
    man = Path(facts["manifest"])
    if man.exists() and _under(man, Path(home).joinpath(*ROOT)):
        try:
            shutil.move(str(man), str(target.parent / f"{target.name}.json"))
        except OSError:
            log.debug("a council copy's manifest stayed", exc_info=True)
    try:
        parent = copy.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass
    return str(target)


__all__ = [
    "CHANGED_SINCE", "CopyRefused", "GONE", "MAKE_REPO", "MAX_BYTES", "MAX_FILES", "NO_GIT_LEAD", "NOT_A_REPO", "PLAIN_WORDS",
    "TAMPERED", "TOO_BIG", "UNDO_CHANGED", "UNDO_FOLDER_GONE", "UNDO_LOST", "UNDO_NONE", "UNDO_OUTSIDE",
    "CASE_ONLY", "NOT_A_FOLDER", "NotAFolder", "UNDO_NOT_A_FOLDER", "UNDO_RECORD_GONE", "UNDO_TAMPERED", "can_copy", "change_text", "changed_lines",
    "changed_names", "changes", "clean", "clean_keep", "fits", "is_live", "keep", "make", "make_all",
    "plain_problem", "screened",
    "skipped", "skipped_dir", "trash_copy", "undo",
]
