"use client";

import { useEffect, useState } from "react";
import { THEMES, DEFAULT_THEME as DEFAULT, allThemes, currentScheme, isCustomTheme, type Mark } from "@/lib/theme";
import { chooseTheme } from "@/lib/deviceSettings";
import { PALETTES_EVENT, PALETTES_KEY } from "@/lib/themePalette";

/** How many of the user's own palettes the title bar shows beside the Marks
 *  (the drawer and Settings show them all; the active one always shows). */
const BAR_CUSTOM = 3;

/**
 * Every theme this device offers — the Marks, then the user's own palettes
 * (v1.317.0) — kept live: the theme maker announces a save or a delete on
 * `PALETTES_EVENT`, another window's on `storage`.
 */
export function useThemeList(): Mark[] {
  const [list, setList] = useState<Mark[]>(THEMES);
  useEffect(() => {
    const sync = () => setList(allThemes());
    sync();
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === PALETTES_KEY) sync();
    };
    window.addEventListener(PALETTES_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(PALETTES_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  return list;
}

/**
 * Arc-reactor theme switcher. Four "Mark" reactors in the top bar re-skin the
 * whole app by flipping `data-theme` on <html> (the palette lives in CSS
 * variables — see globals.css + tailwind.config). Engaging one pops a brief
 * arc-reactor "suit up" HUD and morphs the colors. The choice persists to
 * localStorage; a tiny inline script in the layout applies it before paint.
 *
 * v1.313.0 — legible and reachable everywhere:
 *  - On the LIGHT Marks (Daylight, Liquid Glass) each reactor is drawn in a
 *    deeper `onLight` shade of its colour at full opacity. The pale accents
 *    (Arc Cyan, Gold, Silver at 55% opacity) were smudges on a white bar —
 *    Silver measured 1.23:1. Every dot now clears 3:1 on both light bars.
 *  - Every instance watches `data-theme` on <html>, so the bar's row and the
 *    nav drawer's row (the phone's way in — the bar hides its row below sm)
 *    never disagree about which Mark is on.
 *  - The suit-up reveal is portalled to <body>: inside the drawer it would
 *    otherwise be trapped in the drawer's transformed box.
 */

// v1.314.0: the Mark list, the storage key and the setter moved to
// lib/theme.ts — the Settings Appearance row and the palette's "Theme:"
// commands drive the SAME store, so the list exists once.

/** A compact static arc reactor (switcher buttons), drawn in `currentColor`. */
function Reactor({ size = 18, glow = false }: { size?: number; glow?: boolean }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      aria-hidden="true"
      className={glow ? "drop-shadow-[0_0_12px_currentColor]" : undefined}
    >
      <circle cx="12" cy="12" r="9.4" strokeWidth="1.1" opacity="0.32" />
      <circle cx="12" cy="12" r="6.3" strokeWidth="1" opacity="0.5" />
      {Array.from({ length: 8 }).map((_, i) => {
        const a = (i * Math.PI) / 4;
        return (
          <line
            key={i}
            x1={12 + Math.cos(a) * 4.1}
            y1={12 + Math.sin(a) * 4.1}
            x2={12 + Math.cos(a) * 6.1}
            y2={12 + Math.sin(a) * 6.1}
            strokeWidth="1"
            strokeLinecap="round"
            opacity="0.7"
          />
        );
      })}
      <circle cx="12" cy="12" r="3.1" fill="currentColor" fillOpacity="0.22" strokeWidth="1.1" />
      <circle cx="12" cy="12" r="1.3" fill="currentColor" stroke="none" />
    </svg>
  );
}

/**
 * `variant="drawer"` (v1.313.0) is the same row inside the nav drawer, with
 * a visible "Theme · <name>" line: on a phone the drawer is the only place
 * the row is reachable, and there is no hover there to read a tooltip.
 */
export function ThemeSwitcher({ variant = "bar" }: { variant?: "bar" | "drawer" } = {}) {
  const [active, setActive] = useState<string>(DEFAULT);
  const [announced, setAnnounced] = useState<string>("");
  // The bar is light when the DOCUMENT is (v1.317.0: a light palette of the
  // user's own counts), not when the active id is on a list.
  const [light, setLight] = useState(false);
  const themes = useThemeList();

  // Follow <html data-theme> — whoever changed it (this row, the drawer's
  // row, the pre-paint restore script). A second switcher that only read the
  // attribute on mount kept highlighting the old Mark after the first was
  // pressed; observing the attribute keeps every instance in step.
  useEffect(() => {
    const html = document.documentElement;
    const sync = () => {
      setActive(html.dataset.theme || DEFAULT);
      setLight(currentScheme() === "light");
    };
    sync();
    const mo = new MutationObserver(sync);
    mo.observe(html, { attributes: true, attributeFilter: ["data-theme", "data-scheme"] });
    return () => mo.disconnect();
  }, []);

  function apply(m: Mark) {
    // v1.433.0: chooseTheme = the one setter (lib/theme applyTheme) + this
    // device's "Theme" row, so chat's settings tools report the screen.
    // Instant live switch: re-skins the viewport immediately without blocking
    // the screen behind a full-viewport reveal overlay.
    chooseTheme(m.id); // every row follows
    setActive(m.id);
    setLight(currentScheme() === "light"); // now, not on the observer's tick
    setAnnounced(`Theme changed to ${m.mark}, ${m.name}`);
  }

  const activeMark = themes.find((t) => t.id === active);
  const drawer = variant === "drawer";
  // The bar keeps its width: the Marks, a few of the user's own, and the
  // active one even when it is further down the list.
  const shown = drawer
    ? themes
    : themes.filter((t, i) => {
        if (!isCustomTheme(t.id) || t.id === active) return true;
        return i - THEMES.length < BAR_CUSTOM;
      });

  const row = (
    <div
      className={`flex items-center gap-0.5 rounded-lg border border-white/10 bg-white/[0.03] ${
        drawer ? (shown.length > THEMES.length ? "flex-wrap p-1" : "justify-between p-1") : "h-8 px-0.5"
      }`}
      role="group"
      aria-label="App theme (arc reactor)"
    >
      {shown.map((m) => {
        const on = active === m.id;
        return (
          <button
            key={m.id}
            type="button"
            onClick={() => apply(m)}
            title={`${m.mark} — ${m.name}: ${m.flavor}`}
            aria-label={`${m.mark} — ${m.name}`}
            aria-pressed={on}
            style={{ color: light ? m.onLight : m.accent }}
            // On a light Mark nothing is dimmed: a 55% dot on white is a
            // smudge. The pressed one still stands out by its fill and ring.
            className={`grid place-items-center rounded-md transition-all ${
              drawer ? "h-9 w-9" : "h-7 w-7"
            } ${
              on
                ? "bg-white/[0.08] ring-1 ring-white/15"
                : light
                  ? "hover:bg-white/[0.05]"
                  : "opacity-55 hover:opacity-100 hover:bg-white/[0.05]"
            }`}
          >
            <Reactor size={drawer ? 20 : 18} glow={on} />
          </button>
        );
      })}
    </div>
  );

  return (
    <>
      {drawer ? (
        <div className="space-y-1.5">
          <div className="flex items-baseline justify-between px-1 text-[11px]">
            <span className="font-medium uppercase tracking-wider text-zinc-500">Theme</span>
            {activeMark && <span className="text-zinc-400">{activeMark.name}</span>}
          </div>
          {row}
        </div>
      ) : (
        row
      )}

      <span role="status" aria-live="polite" className="sr-only">
        {announced}
      </span>
    </>
  );
}
