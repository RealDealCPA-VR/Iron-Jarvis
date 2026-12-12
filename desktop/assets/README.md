# Iron Jarvis Desktop — assets

The application icon (v1.380.0): the "iU" tile the user chose.

- `icon-source.png` — the artwork exactly as the user gave it (a dark rounded
  tile on a dark background). Keep it: every other file is made from it.
- `icon.png` — the tile cropped to its rounded square, corners made
  transparent, 256×256 RGBA.
- `icon.ico` — the same at 16, 20, 24, 32, 40, 48, 64, 96, 128 and 256 px, so
  Windows draws each place (tray, taskbar, desktop shortcut, installer) from
  a size made for it.

They are referenced by:

- `package.json` → `build.win.icon` (`icon.ico`): the app's exe, its desktop
  and Start-menu shortcuts, and the NSIS installer/uninstaller.
- `main.js` → `windowIcon()` (the `.ico` on Windows, else the `.png`) for the
  main window and pop-out windows — the taskbar button.
- `main.js` → `createTray()` (the `.ico`, else the `.png`) for the tray.
- `extensions/chrome/src/icons/icon-{16,32,48,128}.png` (v1.400.6) — the
  browser add-on's icon, `icon.png` resized exactly as the `.ico`'s frames
  were. Remake with `uv run python scripts/make_addon_icons.py`;
  `tests/test_browser_addon_icon_v14006.py` fails while they are stale.

The signs Quick Ask and the talk key put on the app (each 32×32 RGBA):

- `listening-badge.png` (37-b) — the microphone: the tray's picture and the
  main window's taskbar overlay while the talk key's microphone is open.
- `ready-dot.png` (36-c) — a cyan dot (the accent, 34 211 238) with a dark
  ring on a transparent square: the main window's taskbar overlay while a
  Quick Ask answer that finished out of sight waits unseen.
- `tray-ready.png` (36-c) — `icon.png` at 32×32 with the same dot, smaller,
  in its bottom-right corner: the tray's picture meanwhile. Remake both with
  Pillow: draw each circle at 8× size (the ring, then the accent 2–2.5 px
  inside it; the overlay's circle spans 4–28 px, the tray's 17–32 px) and
  scale down with LANCZOS; the tray's is `alpha_composite` over the icon.
  `tests/test_leap36c_quick_finishes_unseen.py` checks their size and kind.

To change the icon: replace `icon-source.png` and remake `icon.png` and
`icon.ico` from it (crop to the tile, round the corners with a transparent
outside, then save the sizes above), then run `scripts/make_addon_icons.py`.
`tests/test_app_icon_v1380.py` checks the sizes, the transparent corners and
every reference.

Windows keeps its own icon cache: after an update installs, a desktop
shortcut can show the old icon until Windows refreshes it (signing out and in
does it).
