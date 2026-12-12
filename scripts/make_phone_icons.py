"""Make the phone's home-screen icons from the app icon (next leaps 11-c).

"Add to Home Screen" on a phone draws the icon the dashboard's manifest names
(``dashboard/app/manifest.ts``: 192 and 512 px PNGs; Android) or its
``apple-touch-icon`` (``dashboard/app/layout.tsx``; iOS, which does not use
the SVG). They wear the SAME picture as the desktop app and the browser
add-on: the user's "iU" tile, ``desktop/assets/icon.png``.

* ``icon-192.png`` and ``icon-512.png``: the tile, transparent corners kept,
  resized with LANCZOS (the add-on's way, ``scripts/make_addon_icons.py``).
* ``apple-touch-icon.png``: 180 px and OPAQUE, the tile on the app's own
  background colour (iOS rounds the corners itself and fills a transparent
  one with black).

The files are committed under ``dashboard/public/`` (Next serves that folder
at ``/``; the installer and the Linux build copy it beside the pages). The
door for your phone serves exactly these paths without the cookie
(``phone/allowed.HOME_SCREEN_FILES``). ``tests/test_leap11c_home_screen.py``
fails when a committed icon no longer matches what this script would make.

Usage (from the repo root):
    uv run python scripts/make_phone_icons.py           # write the icons
    uv run python scripts/make_phone_icons.py --check   # exit 1 when stale
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
APP_ICON = ROOT / "desktop" / "assets" / "icon.png"
OUT_DIR = ROOT / "dashboard" / "public"
#: The manifest's two PNG sizes (Android's launcher and its splash screen).
SIZES = (192, 512)
#: iOS's own size for a home-screen icon.
APPLE = "apple-touch-icon.png"
APPLE_SIZE = 180
#: The app's background (``manifest.ts`` background_color, theme_color).
BACKGROUND = (0x07, 0x08, 0x09, 255)


def icon_name(size: int) -> str:
    return f"icon-{size}.png"


def make(size: int) -> Image.Image:
    """The manifest's icon at *size* px, made from the app icon."""
    with Image.open(APP_ICON) as base:
        return base.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def make_apple() -> Image.Image:
    """iOS's icon: the tile at 180 px on the app's background, no
    transparent pixel."""
    tile = make(APPLE_SIZE)
    out = Image.new("RGBA", tile.size, BACKGROUND)
    out.alpha_composite(tile)
    return out.convert("RGB")


def wanted() -> dict[str, Image.Image]:
    files = {icon_name(size): make(size) for size in SIZES}
    files[APPLE] = make_apple()
    return files


def stale() -> list[str]:
    """The icons that are missing or differ from what this script makes."""
    out: list[str] = []
    for name, want in wanted().items():
        path = OUT_DIR / name
        if not path.is_file():
            out.append(f"{name} is missing")
            continue
        with Image.open(path) as have:
            got = have.convert(want.mode)
        if got.size != want.size or ImageChops.difference(got, want).getbbox() is not None:
            out.append(f"{name} differs from the app icon")
    return out


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = stale()
        for line in problems:
            print(line)
        return 1 if problems else 0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = wanted()
    for name, image in files.items():
        image.save(OUT_DIR / name, optimize=True)
    print(f"wrote {len(files)} icons into {OUT_DIR.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
