/**
 * Browse palettes: the shelf of ready-made starting points in the theme maker
 * (Settings → Appearance → Your themes).
 *
 * What is pinned: the shelf's data is sound (unique, real colours, every chip
 * has palettes); a palette's chip is worked out from its colours; every
 * palette gives two readable versions (measured HERE with this file's own
 * WCAG helpers, not the module's); search and the chips narrow the list; and a
 * pick fills the maker's form, which then saves an ordinary theme.
 */
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { parseHex } from "@/lib/color";
import {
  FAMILIES,
  PALETTE_LIBRARY,
  familyCounts,
  familyOf,
  searchLibrary,
  swatchesOf,
  type LibraryPalette,
} from "@/lib/paletteLibrary";
import {
  MAX_NAME,
  MAX_PALETTES,
  generatePalette,
  loadPalettes,
  makePalette,
  upsertPalette,
  type ThemeVars,
} from "@/lib/themePalette";
import { ThemeMaker } from "@/components/ThemeMaker";

type RGB = [number, number, number];
function lum([r, g, b]: RGB): number {
  const f = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function ratio(a: RGB, b: RGB): number {
  const x = lum(a);
  const y = lum(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
const rgb = (vars: ThemeVars, k: string): RGB => vars[k].split(" ").map(Number) as RGB;

const byId = (id: string): LibraryPalette => {
  const p = PALETTE_LIBRARY.find((x) => x.id === id);
  if (!p) throw new Error(`no palette ${id}`);
  return p;
};

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  const html = document.documentElement;
  delete html.dataset.theme;
  delete html.dataset.scheme;
  html.removeAttribute("style");
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("A. the shelf's data", () => {
  it("every palette has its own id and name, real colours, and a name the maker can keep", () => {
    expect(PALETTE_LIBRARY.length).toBeGreaterThanOrEqual(40);
    expect(new Set(PALETTE_LIBRARY.map((p) => p.id)).size).toBe(PALETTE_LIBRARY.length);
    expect(new Set(PALETTE_LIBRARY.map((p) => p.name.toLowerCase())).size).toBe(PALETTE_LIBRARY.length);
    for (const p of PALETTE_LIBRARY) {
      expect(parseHex(p.accent), `${p.name} main colour`).not.toBeNull();
      if (p.second !== null) expect(parseHex(p.second), `${p.name} second colour`).not.toBeNull();
      expect(p.accent, p.name).toBe(p.accent.toLowerCase());
      expect(p.name.length, p.name).toBeLessThanOrEqual(MAX_NAME);
      expect(p.name, p.name).toBe(p.name.trim());
    }
  });

  it("every chip has palettes under it, and the chips' numbers add up to the shelf", () => {
    const counts = familyCounts();
    for (const f of FAMILIES) expect(counts[f.id], f.label).toBeGreaterThanOrEqual(3);
    expect(Object.values(counts).reduce((a, b) => a + b, 0)).toBe(PALETTE_LIBRARY.length);
  });
});

describe("B. a palette's chip is worked out from its colours", () => {
  it("one colour family by the main colour's hue", () => {
    expect(familyOf({ accent: "#ef4444", second: null })).toBe("red");
    expect(familyOf({ accent: "#f97316", second: null })).toBe("orange");
    expect(familyOf({ accent: "#facc15", second: null })).toBe("yellow");
    expect(familyOf({ accent: "#22c55e", second: null })).toBe("green");
    expect(familyOf({ accent: "#14b8a6", second: null })).toBe("teal");
    expect(familyOf({ accent: "#3b82f6", second: null })).toBe("blue");
    expect(familyOf({ accent: "#8b5cf6", second: null })).toBe("purple");
    expect(familyOf({ accent: "#ec4899", second: null })).toBe("pink");
  });

  it("a main colour with almost no colour is grey, whatever the second colour is", () => {
    expect(familyOf({ accent: "#9ca3af", second: null })).toBe("neutral");
    expect(familyOf({ accent: "#e7e5e4", second: "#dc2626" })).toBe("neutral");
  });

  it("a second colour far round the wheel makes it two colours; a near one or a grey one does not", () => {
    expect(familyOf({ accent: "#f97316", second: "#7c3aed" })).toBe("multi");
    expect(familyOf({ accent: "#2563eb", second: "#7c3aed" })).toBe("blue");
    expect(familyOf({ accent: "#3b82f6", second: "#5b6576" })).toBe("blue");
  });

  it("the shelf's own palettes sit where their names say", () => {
    expect(familyOf(byId("ember"))).toBe("red");
    expect(familyOf(byId("pine"))).toBe("green");
    expect(familyOf(byId("graphite"))).toBe("neutral");
    expect(familyOf(byId("sunset-strip"))).toBe("multi");
  });
});

describe("C. every palette gives two readable versions", () => {
  it("main colour, link colour, helper and hint text reach 4.5:1 on page, panel and card", () => {
    const bad: string[] = [];
    for (const p of PALETTE_LIBRARY) {
      const { vars } = generatePalette({ accent: p.accent, second: p.second, surface: p.surface });
      for (const scheme of ["dark", "light"] as const) {
        const v = vars[scheme];
        for (const s of ["ink-950", "ink-900", "ink-850"])
          for (const k of ["accent-rgb", "accent-soft-rgb", "zinc-500", "zinc-600"]) {
            const r = ratio(rgb(v, k), rgb(v, s));
            if (r < 4.5) bad.push(`${p.name} ${scheme}: ${k} on ${s} = ${r.toFixed(2)}`);
          }
        const label = ratio(rgb(v, "ink-950"), rgb(v, "accent-rgb"));
        if (label < 4.5) bad.push(`${p.name} ${scheme}: button label = ${label.toFixed(2)}`);
      }
    }
    expect(bad).toEqual([]);
  });

  it("a card's strip is the maker's own output, not the typed colours", () => {
    const p = byId("lemon-peel");
    const { vars } = generatePalette({ accent: p.accent, second: p.second, surface: p.surface });
    const strip = swatchesOf(p);
    expect(strip).toHaveLength(6);
    expect(strip[0].colour).toBe(`rgb(${vars.dark["ink-950"]})`);
    expect(strip[2].colour).toBe(`rgb(${vars.dark["accent-rgb"]})`);
    expect(strip[4].colour).toBe(`rgb(${vars.light["accent-rgb"]})`);
    expect(strip[5].colour).toBe(`rgb(${vars.light["ink-950"]})`);
    // A pale yellow cannot be a link on white: the light version's is deeper,
    // and the strip shows that deeper one.
    expect(strip[4].colour).not.toBe(strip[2].colour);
  });
});

describe("D. search and the chips", () => {
  it("finds by name, by colour family, by background feel and by hex code", () => {
    expect(searchLibrary("pine").map((p) => p.id)).toEqual(["pine"]);
    expect(searchLibrary("  SUNSET  ").map((p) => p.id)).toEqual(["sunset-strip"]);
    expect(searchLibrary("#2f855a").map((p) => p.id)).toEqual(["pine"]);
    const teal = searchLibrary("teal");
    expect(teal.length).toBeGreaterThanOrEqual(3);
    expect(teal.every((p) => familyOf(p) === "teal")).toBe(true);
    const warm = searchLibrary("warm");
    expect(warm.length).toBeGreaterThan(0);
    expect(warm.every((p) => p.surface === "warm")).toBe(true);
  });

  it("every word must match, and a chip narrows what a search found", () => {
    expect(searchLibrary("green tinted").every((p) => familyOf(p) === "green" && p.surface === "tinted")).toBe(true);
    expect(searchLibrary("green tinted").length).toBeGreaterThan(0);
    expect(searchLibrary("pine", "blue")).toEqual([]);
    expect(searchLibrary("", "blue").length).toBe(familyCounts().blue);
    expect(searchLibrary("no such palette anywhere")).toEqual([]);
  });
});

describe("E. Settings → Appearance: browse palettes", () => {
  it("Browse palettes opens the shelf; picking one fills the form and saving makes a theme", async () => {
    render(<ThemeMaker />);
    fireEvent.click(screen.getByTestId("theme-maker-browse"));
    const shelf = screen.getByTestId("palette-library");
    expect(within(shelf).getAllByRole("button", { name: /^Start from / })).toHaveLength(PALETTE_LIBRARY.length);

    fireEvent.click(within(shelf).getByRole("button", { name: "Start from Pine" }));
    // The shelf closes and the form holds the palette's picks.
    expect(screen.queryByTestId("palette-library")).toBeNull();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Pine");
    expect((screen.getByLabelText("Main colour — hex code") as HTMLInputElement).value).toBe("#2f855a");
    expect((screen.getByLabelText("Second colour — hex code") as HTMLInputElement).value).toBe("#1e3a2f");
    expect(
      within(screen.getByTestId("theme-maker-surface")).getByRole("radio", { name: "Tinted" }).getAttribute("aria-checked"),
    ).toBe("true");
    expect(screen.getByTestId("theme-maker-readability").textContent).toMatch(/Easy to read in both versions/);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save and use/ }));
    });
    const [saved] = loadPalettes();
    expect(saved).toMatchObject({ name: "Pine", accent: "#2f855a", second: "#1e3a2f", surface: "tinted" });
    expect(document.documentElement.dataset.theme).toBe(saved.id);
    expect(within(screen.getByTestId(`theme-row-${saved.id}`)).getByText("In use")).toBeTruthy();
  });

  it("a palette with no second colour clears one picked before it", () => {
    render(<ThemeMaker />);
    fireEvent.click(screen.getByTestId("theme-maker-browse"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Pine" }));
    expect(screen.getByTestId("theme-maker-second")).toBeTruthy();
    fireEvent.click(screen.getByTestId("theme-maker-browse-inline"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Graphite" }));
    expect(screen.queryByTestId("theme-maker-second")).toBeNull();
    expect((screen.getByLabelText("Main colour — hex code") as HTMLInputElement).value).toBe("#9ca3af");
  });

  it("a name the shelf gave follows the next pick; a name you typed stays yours", () => {
    render(<ThemeMaker />);
    fireEvent.click(screen.getByTestId("theme-maker-browse"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Pine" }));
    fireEvent.click(screen.getByTestId("theme-maker-browse-inline"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Harbour" }));
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Harbour");

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Office blue" } });
    fireEvent.click(screen.getByTestId("theme-maker-browse-inline"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Ember" }));
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Office blue");
    expect((screen.getByLabelText("Main colour — hex code") as HTMLInputElement).value).toBe("#ef4444");
  });

  it("a chip shows only its family, with its number; search narrows; no match offers the way back", () => {
    render(<ThemeMaker />);
    fireEvent.click(screen.getByTestId("theme-maker-browse"));
    const shelf = screen.getByTestId("palette-library");
    const counts = familyCounts();
    const chips = within(shelf).getByRole("group", { name: "Show palettes by colour" });

    const green = within(chips).getByRole("button", { name: `Green ${counts.green}` });
    fireEvent.click(green);
    expect(green.getAttribute("aria-pressed")).toBe("true");
    expect(within(shelf).getAllByRole("button", { name: /^Start from / })).toHaveLength(counts.green);
    expect(within(shelf).queryByRole("button", { name: "Start from Harbour" })).toBeNull();

    fireEvent.change(within(shelf).getByLabelText("Search palettes"), { target: { value: "pine" } });
    expect(within(shelf).getAllByRole("button", { name: /^Start from / })).toHaveLength(1);

    fireEvent.change(within(shelf).getByLabelText("Search palettes"), { target: { value: "harbour" } });
    expect(within(shelf).queryAllByRole("button", { name: /^Start from / })).toHaveLength(0);
    expect(screen.getByTestId("palette-library-empty").textContent).toMatch(/No palettes match/);
    fireEvent.click(within(shelf).getByRole("button", { name: "Show all palettes" }));
    expect(within(shelf).getAllByRole("button", { name: /^Start from / })).toHaveLength(PALETTE_LIBRARY.length);
    expect(within(chips).getByRole("button", { name: `All ${PALETTE_LIBRARY.length}` }).getAttribute("aria-pressed")).toBe(
      "true",
    );
  });

  it("Make your own starts with the shelf closed; Browse palettes inside the form opens and closes it", () => {
    render(<ThemeMaker />);
    fireEvent.click(screen.getByTestId("theme-maker-new"));
    expect(screen.queryByTestId("palette-library")).toBeNull();
    const toggle = screen.getByTestId("theme-maker-browse-inline");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByTestId("palette-library")).toBeTruthy();
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Close palettes" }));
    expect(screen.queryByTestId("palette-library")).toBeNull();
    // Closing the shelf changed nothing in the form.
    expect((screen.getByLabelText("Main colour — hex code") as HTMLInputElement).value).toBe("#22d3ee");
  });

  it("editing a saved theme from the shelf keeps it the same theme (no second copy)", async () => {
    const mine = makePalette({ name: "Mine", accent: "#6366f1", second: null, surface: "cool", mode: "dark" });
    upsertPalette(mine);
    render(<ThemeMaker />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Mine" }));
    expect(screen.queryByTestId("palette-library")).toBeNull();
    fireEvent.click(screen.getByTestId("theme-maker-browse-inline"));
    fireEvent.click(screen.getByRole("button", { name: "Start from Ember" }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save and use/ }));
    });
    const list = loadPalettes();
    expect(list).toHaveLength(1);
    expect(list[0]).toMatchObject({ id: mine.id, name: "Mine", accent: "#ef4444", second: "#f97316", mode: "dark" });
  });

  it(`with ${MAX_PALETTES} themes kept, Browse palettes waits like Make your own`, async () => {
    for (let i = 0; i < MAX_PALETTES; i++)
      upsertPalette(makePalette({ name: `T${i}`, accent: "#22d3ee", second: null, surface: "cool", mode: "dark" }));
    render(<ThemeMaker />);
    await screen.findByTestId("theme-maker-list");
    expect((screen.getByTestId("theme-maker-browse") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("theme-maker-new") as HTMLButtonElement).disabled).toBe(true);
  });
});
