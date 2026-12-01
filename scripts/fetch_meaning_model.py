"""Fetch the search model that comes with Iron Jarvis into a folder, checking
every file's SHA-256 (next leaps 16-b, build-out plan R3.21).

    python scripts/fetch_meaning_model.py [FOLDER] [--check]

FOLDER defaults to ``desktop/resources/meaning-model``: electron-builder
bundles it as the app's ``meaning-model`` folder (``desktop/package.json``
extraResources, the ``vosk-model`` pattern), and the desktop app points the
service at it (``IRONJARVIS_MEANING_MODEL``). The installer builds
(``desktop/build-installer.ps1``, ``.github/workflows/linux-release.yml``)
and the test runs that read the real model call this.

WHAT IT TAKES, AND FROM WHERE: only the files ``iron_jarvis/meaning_model.py``
names in ``SOURCE``, each from the publisher's official release at one pinned
revision, each checked against its recorded size and SHA-256 BEFORE it is put
in place (a file that does not match is never kept). The licence text is
copied from ``packaging/meaning-model/LICENSE`` (checked too), and
``SOURCE.txt`` says where every file came from. A folder whose files already
match is left as it is (nothing is downloaded). ``--check`` downloads
nothing: it says whether the folder is complete and exact (exit 0) or not
(exit 1).

Standard library only, so it runs on any Python 3 without an install.
"""

from __future__ import annotations

import hashlib
import os
import runpy
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_MODULE = ROOT / "src" / "iron_jarvis" / "meaning_model.py"
LICENSE_SRC = ROOT / "packaging" / "meaning-model" / "LICENSE"
DEFAULT_DEST = ROOT / "desktop" / "resources" / "meaning-model"
TIMEOUT_S = 120
TRIES = 3


def _source() -> dict:
    return runpy.run_path(str(MODEL_MODULE))


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _matches(path: Path, want: dict) -> bool:
    return path.is_file() and path.stat().st_size == want["size"] and _sha(path) == want["sha256"]


def _download(url: str, dest: Path, want: dict) -> None:
    """Download *url* to a file beside *dest*, check it, then put it in place."""
    tmp = dest.with_name(dest.name + ".part")
    last = ""
    for attempt in range(1, TRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "iron-jarvis-build"})
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp, open(tmp, "wb") as out:  # noqa: S310
                shutil.copyfileobj(resp, out, 1 << 20)
            if _matches(tmp, want):
                os.replace(tmp, dest)
                return
            last = f"{dest.name}: the download is not the published file (size or SHA-256 differs)"
        except Exception as exc:  # noqa: BLE001
            last = f"{dest.name}: {type(exc).__name__}: {exc}"
        finally:
            if tmp.exists():
                tmp.unlink()
        if attempt < TRIES:
            time.sleep(2 * attempt)
    raise SystemExit(f"fetch_meaning_model: {last}")


def _source_text(src: dict) -> str:
    lines = [
        "The search model that comes with Iron Jarvis",
        "",
        f"Model: {src['MODEL_NAME']}",
        f"Publisher: {src['PUBLISHER']}",
        f"Repository: {src['REPOSITORY']}",
        f"Revision: {src['REVISION']}",
        f"Licence: {src['LICENSE_NAME']} (see LICENSE; the publisher's model card is README.md)",
        "",
    ]
    for name, want in src["SOURCE"].items():
        lines.append(f"{name}: {want['url']}")
        lines.append(f"  sha256 {want['sha256']}, {want['size']} bytes")
    return "\n".join(lines) + "\n"


def check(dest: Path, src: dict) -> list[str]:
    """What is missing or wrong in *dest* (empty: complete and exact)."""
    bad = [name for name, want in src["SOURCE"].items() if not _matches(dest / name, want)]
    lic = dest / src["LICENSE_FILE"]
    if not lic.is_file() or _sha(lic) != src["LICENSE_SHA256"]:
        bad.append(src["LICENSE_FILE"])
    return bad


def fetch(dest: Path) -> int:
    src = _source()
    repo = src["REPOSITORY"].rstrip("/") + "/"
    dest.mkdir(parents=True, exist_ok=True)
    for name, want in src["SOURCE"].items():
        if not str(want["url"]).startswith(repo):
            raise SystemExit(f"fetch_meaning_model: {name} is not from the publisher's release")
        if _matches(dest / name, want):
            print(f"  {name}: already here, checked")
            continue
        print(f"  {name}: downloading {want['size']} bytes from {want['url']}")
        _download(want["url"], dest / name, want)
    if _sha(LICENSE_SRC) != src["LICENSE_SHA256"]:
        raise SystemExit("fetch_meaning_model: packaging/meaning-model/LICENSE is not the recorded licence text")
    shutil.copyfile(LICENSE_SRC, dest / src["LICENSE_FILE"])
    (dest / src["SOURCE_FILE"]).write_text(_source_text(src), encoding="utf-8", newline="\n")
    bad = check(dest, src)
    if bad:
        raise SystemExit(f"fetch_meaning_model: still not right: {', '.join(bad)}")
    print(f"the search model that comes with Iron Jarvis is ready at {dest}")
    return 0


def main(argv: list[str]) -> int:
    args = [a for a in argv if a != "--check"]
    dest = Path(args[0]).resolve() if args else DEFAULT_DEST
    if "--check" in argv:
        bad = check(dest, _source())
        if bad:
            print(f"not complete at {dest}: {', '.join(bad)}")
            return 1
        print(f"complete and exact at {dest}")
        return 0
    return fetch(dest)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
