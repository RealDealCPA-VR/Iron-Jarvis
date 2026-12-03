/**
 * THE PALETTE LIBRARY: ready-made starting points for a theme of your own.
 *
 * The theme maker (components/ThemeMaker.tsx) asks for a main colour, an
 * optional second colour and a background feel. Picking those from a blank
 * form is the hard part, so this is a shelf of named picks to browse by
 * colour family and search by name. A palette here is ONLY the maker's picks:
 * choosing one fills the maker's form, and the maker's own generator
 * (lib/themePalette.ts `generatePalette`) still builds both versions and keeps
 * every word readable. There is no second generator and nothing new is stored:
 * what is saved is an ordinary theme of the user's own.
 *
 * Every palette is this app's own: the names and the colour pairs were chosen
 * for it, none is copied from someone else's palette card.
 *
 * The colour family is WORKED OUT from the colours (`familyOf`), never typed
 * beside them, so a palette cannot sit under the wrong chip.
 */

import { parseHex, toOklch } from "./color";
import { SURFACES, generatePalette, type Scheme, type Surface, type ThemeVars } from "./themePalette";

export interface LibraryPalette {
  /** A stable key for lists and tests. Never a theme id. */
  id: string;
  name: string;
  /** The main colour. */
  accent: string;
  /** The second colour (background glows only), or none. */
  second: string | null;
  surface: Surface;
}

export type Family =
  | "red"
  | "orange"
  | "yellow"
  | "green"
  | "teal"
  | "blue"
  | "purple"
  | "pink"
  | "neutral"
  | "multi";

/** The chips, in the order they are shown. `dot` is the chip's own colour. */
export const FAMILIES: { id: Family; label: string; dot: string }[] = [
  { id: "red", label: "Red", dot: "#d23b33" },
  { id: "orange", label: "Orange", dot: "#e8792b" },
  { id: "yellow", label: "Yellow", dot: "#e8c33b" },
  { id: "green", label: "Green", dot: "#5f9a4c" },
  { id: "teal", label: "Teal", dot: "#24a39a" },
  { id: "blue", label: "Blue", dot: "#3b74d6" },
  { id: "purple", label: "Purple", dot: "#7a4ad6" },
  { id: "pink", label: "Pink", dot: "#e0609a" },
  { id: "neutral", label: "Grey", dot: "#9a9890" },
  {
    id: "multi",
    label: "Two colours",
    dot: "conic-gradient(#d23b33,#e8c33b,#5f9a4c,#3b74d6,#7a4ad6,#d23b33)",
  },
];

const P = (id: string, name: string, accent: string, second: string | null, surface: Surface): LibraryPalette => ({
  id,
  name,
  accent,
  second,
  surface,
});

export const PALETTE_LIBRARY: LibraryPalette[] = [
  // Red
  P("ember", "Ember", "#ef4444", "#f97316", "warm"),
  P("cherry-cola", "Cherry Cola", "#e11d48", "#7f1d1d", "neutral"),
  P("signal-red", "Signal Red", "#f04438", null, "neutral"),
  P("garnet", "Garnet", "#d1344b", "#5c0f1f", "tinted"),
  P("brick-lane", "Brick Lane", "#c8553d", "#7a2e22", "warm"),
  // Orange
  P("marmalade", "Marmalade", "#f97316", "#fbbf24", "warm"),
  P("campfire", "Campfire", "#ea580c", "#7c2d12", "warm"),
  P("apricot", "Apricot", "#fb923c", null, "neutral"),
  P("copper-kettle", "Copper Kettle", "#c2703d", "#8a4b2a", "tinted"),
  P("clay-pot", "Clay Pot", "#d98a5f", null, "warm"),
  // Yellow
  P("honeycomb", "Honeycomb", "#f5b731", "#b45309", "warm"),
  P("lemon-peel", "Lemon Peel", "#facc15", null, "neutral"),
  P("old-brass", "Old Brass", "#c9a227", "#6b5b1e", "tinted"),
  P("wheat-field", "Wheat Field", "#e3c770", "#a3824a", "warm"),
  // Green
  P("fern", "Fern", "#22c55e", "#166534", "neutral"),
  P("moss", "Moss", "#7da35a", "#3f5a36", "tinted"),
  P("lime-soda", "Lime Soda", "#a3e635", "#16a34a", "cool"),
  P("sage", "Sage", "#8fae8b", null, "warm"),
  P("emerald", "Emerald", "#10b981", "#065f46", "tinted"),
  P("pine", "Pine", "#2f855a", "#1e3a2f", "tinted"),
  // Teal
  P("tide-pool", "Tide Pool", "#14b8a6", "#0e7490", "cool"),
  P("lagoon", "Lagoon", "#2dd4bf", "#0ea5e9", "cool"),
  P("sea-glass", "Sea Glass", "#7fcdbb", null, "neutral"),
  P("glacier", "Glacier", "#67e8f9", "#155e75", "cool"),
  P("deep-reef", "Deep Reef", "#0d9488", "#134e4a", "tinted"),
  // Blue
  P("harbour", "Harbour", "#3b82f6", "#1e3a8a", "cool"),
  P("cornflower", "Cornflower", "#6ea8fe", null, "neutral"),
  P("midnight-ink", "Midnight Ink", "#6366f1", "#312e81", "tinted"),
  P("clear-sky", "Clear Sky", "#38bdf8", "#2563eb", "cool"),
  P("denim", "Denim", "#4f73b8", "#2b3f6b", "tinted"),
  P("cobalt", "Cobalt", "#2563eb", "#7c3aed", "cool"),
  P("steel", "Steel", "#7b9cc4", null, "cool"),
  // Purple
  P("lavender-field", "Lavender Field", "#a78bfa", "#6d28d9", "cool"),
  P("plum", "Plum", "#9d4edd", "#5a189a", "tinted"),
  P("orchid", "Orchid", "#c084fc", "#db2777", "neutral"),
  P("grape-soda", "Grape Soda", "#8b5cf6", null, "neutral"),
  P("wisteria", "Wisteria", "#b39ddb", "#7e57c2", "tinted"),
  // Pink
  P("peony", "Peony", "#ec4899", "#9d174d", "warm"),
  P("bubblegum", "Bubblegum", "#f472b6", "#a855f7", "neutral"),
  P("rosewater", "Rosewater", "#f4a6c0", null, "warm"),
  P("flamingo", "Flamingo", "#ff5fa2", "#ff8fab", "neutral"),
  P("mulberry", "Mulberry", "#c2185b", "#6a1b4d", "tinted"),
  // Grey
  P("graphite", "Graphite", "#9ca3af", null, "neutral"),
  P("pewter", "Pewter", "#a8b0b8", "#5b6576", "cool"),
  P("sandstone", "Sandstone", "#c8bca8", null, "warm"),
  P("chalk", "Chalk", "#e7e5e4", null, "warm"),
  // Two colours
  P("sunset-strip", "Sunset Strip", "#f97316", "#7c3aed", "warm"),
  P("northern-lights", "Northern Lights", "#34d399", "#8b5cf6", "cool"),
  P("neon-arcade", "Neon Arcade", "#ec4899", "#22d3ee", "neutral"),
  P("peacock", "Peacock", "#14b8a6", "#7e22ce", "cool"),
  P("citrus-grove", "Citrus Grove", "#f59e0b", "#15803d", "warm"),
  P("coral-reef", "Coral Reef", "#fb7185", "#0ea5e9", "cool"),
  P("tropical-punch", "Tropical Punch", "#f43f5e", "#eab308", "warm"),
  P("ocean-sunrise", "Ocean Sunrise", "#38bdf8", "#fb923c", "neutral"),
  P("berry-mint", "Berry Mint", "#d946ef", "#10b981", "neutral"),
  P("gold-and-navy", "Gold and Navy", "#f5b731", "#1e3a8a", "cool"),
];

/* ------------------------------------------------------------- families */

/** Below this much colour a pick reads as grey. */
const GREY_CHROMA = 0.05;
/** A second colour this far round the wheel makes it a two-colour palette. */
const TWO_COLOUR_DEGREES = 60;

/** Hue ranges on the OKLCH wheel: `[family, from, to)` in degrees. */
const HUE_RANGES: [Family, number, number][] = [
  ["pink", 0, 10],
  ["red", 10, 40],
  ["orange", 40, 65],
  ["yellow", 65, 110],
  ["green", 110, 165],
  ["teal", 165, 220],
  ["blue", 220, 285],
  ["purple", 285, 325],
  ["pink", 325, 360.001],
];

function hueFamily(hue: number): Family {
  for (const [family, from, to] of HUE_RANGES) if (hue >= from && hue < to) return family;
  return "pink";
}

/** The chip a palette belongs under, worked out from its colours. */
export function familyOf(p: Pick<LibraryPalette, "accent" | "second">): Family {
  const main = parseHex(p.accent);
  if (!main) return "neutral";
  const a = toOklch(main);
  if (a.c < GREY_CHROMA) return "neutral";
  const second = p.second ? parseHex(p.second) : null;
  if (second) {
    const b = toOklch(second);
    const apart = Math.abs(a.h - b.h);
    if (b.c >= GREY_CHROMA && Math.min(apart, 360 - apart) > TWO_COLOUR_DEGREES) return "multi";
  }
  return hueFamily(a.h);
}

export function familyLabel(id: Family): string {
  return FAMILIES.find((f) => f.id === id)?.label ?? id;
}

export function surfaceLabel(id: Surface): string {
  return SURFACES.find((s) => s.id === id)?.label ?? id;
}

/** How many palettes sit under each chip. */
export function familyCounts(list: LibraryPalette[] = PALETTE_LIBRARY): Record<Family, number> {
  const out = Object.fromEntries(FAMILIES.map((f) => [f.id, 0])) as Record<Family, number>;
  for (const p of list) out[familyOf(p)] += 1;
  return out;
}

/**
 * The palettes that match: under `family` (any when empty) and with every
 * word of `query` found in the name, the family, the background feel or a
 * colour's hex code.
 */
export function searchLibrary(
  query: string,
  family: Family | "" = "",
  list: LibraryPalette[] = PALETTE_LIBRARY,
): LibraryPalette[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return list.filter((p) => {
    const fam = familyOf(p);
    if (family && fam !== family) return false;
    if (words.length === 0) return true;
    const text = [p.name, familyLabel(fam), fam, surfaceLabel(p.surface), p.accent, p.second ?? ""]
      .join(" ")
      .toLowerCase();
    return words.every((w) => text.includes(w));
  });
}

/* -------------------------------------------------------------- swatches */

const made = new Map<string, Record<Scheme, ThemeVars>>();

/** Both versions of a palette as the maker will build them (kept once made). */
export function libraryVars(p: LibraryPalette): Record<Scheme, ThemeVars> {
  let vars = made.get(p.id);
  if (!vars) {
    vars = generatePalette({ accent: p.accent, second: p.second, surface: p.surface }).vars;
    made.set(p.id, vars);
  }
  return vars;
}

export interface Swatch {
  /** `rgb(r g b)` — the colour as the theme will really paint it. */
  colour: string;
  /** What that colour is, in words. */
  what: string;
}

/**
 * The strip on a palette's card: the colours the finished theme paints with,
 * dark version first, then light. Read from the maker's own output, so the
 * strip shows what you get, not what was typed.
 */
export function swatchesOf(p: LibraryPalette): Swatch[] {
  const { dark, light } = libraryVars(p);
  const c = (vars: ThemeVars, key: string) => `rgb(${vars[key]})`;
  return [
    { colour: c(dark, "ink-950"), what: "Page, dark version" },
    { colour: c(dark, "ink-750"), what: "Panels, dark version" },
    { colour: c(dark, "accent-rgb"), what: "Main colour, dark version" },
    { colour: c(dark, "accent-deep-rgb"), what: "Background glow" },
    { colour: c(light, "accent-rgb"), what: "Main colour, light version" },
    { colour: c(light, "ink-950"), what: "Page, light version" },
  ];
}
