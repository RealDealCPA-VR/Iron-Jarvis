/**
 * Calm UI redesign S6 — the surface manifest, the Everything page and the
 * palette's coverage (T2, the unit half; the browser half is e2e/t2).
 *
 * T2: every surface is reachable within two clicks from home, and from the
 * palette. Two clicks = the sidebar's Everything item, then the entry; the
 * sidebar half is pinned by the sidebar tests (S7). Here: every route the
 * dashboard serves is in the manifest, every surface outside the sidebar is
 * an entry on Everything, every surface and every setting is a palette row.
 */

import { readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => "/everything",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("@/lib/api", () => ({
  // Realistic shapes for the Status view's reads (the old Overview).
  get: async (path: string) => {
    if (path.startsWith("/sessions")) return { sessions: [] };
    if (path === "/vault") return { providers: [] };
    if (path === "/templates") return { templates: [] };
    if (path.startsWith("/reflex")) return { rules: [] };
    return {};
  },
  post: async () => ({}),
}));

import EverythingPage from "@/app/everything/page";
import {
  MAX_PINS,
  PIN_KEY,
  SIDEBAR_HREFS,
  SURFACES,
  readPins,
  surfaceFor,
  togglePin,
  ungrouped,
} from "@/lib/surfaces";
import { settingRows } from "@/components/CommandPalette";

/** Routes the app serves: every app/<dir>/page.tsx (static segments only). */
function routes(): string[] {
  const root = join(__dirname, "..", "app");
  const out: string[] = [];
  const walk = (dir: string, prefix: string) => {
    for (const name of readdirSync(dir)) {
      const p = join(dir, name);
      if (!statSync(p).isDirectory()) continue;
      if (name.startsWith("[") || name.startsWith("_") || name.startsWith("(")) continue;
      const route = `${prefix}/${name}`;
      try {
        if (statSync(join(p, "page.tsx")).isFile()) out.push(route);
      } catch {
        /* no page here */
      }
      walk(p, route);
    }
  };
  walk(root, "");
  return out;
}

/** Old addresses that are only doors into a manifest surface. */
const REDIRECT_ONLY = new Set(["/integrations", "/ltm", "/lessons"]);

beforeEach(() => {
  window.localStorage.clear();
});
afterEach(() => cleanup());

describe("the surface manifest", () => {
  it("knows every route the dashboard serves (an unlisted page is unfindable)", () => {
    const missing = routes().filter((r) => !REDIRECT_ONLY.has(r) && !surfaceFor(r));
    expect(missing).toEqual([]);
    expect(ungrouped()).toEqual([]);
  });

  // v1.406.0 (part 1 + 5, moved on purpose): the cap is FIVE — Chat joined
  // (its Chat | Code switch holds the coding sessions), and the automation
  // and admin rooms are pinned OUT (sidebar-rooms-v1406 has the rest).
  // 2026-12-18 (moved on purpose, the owner): FOUR again. Projects left the
  // rows (the icon in the sidebar's dock is its way in) and is on Everything.
  // 2026-12-19 (moved on purpose, the owner): THREE. Settings left the rows
  // too (the gear beside the Projects icon is its way in) and is on
  // Everything, under Setup.
  // 2026-12-19 (moved on purpose, the owner, plug-in plan P1a): FOUR. Plug-ins
  // is the fourth row, directly under Everything, with the plug icon. The cap
  // is four: never a fifth.
  it("the sidebar has at most four items: Chat, Build, Everything, Plug-ins", () => {
    expect(SIDEBAR_HREFS.length).toBeLessThanOrEqual(4);
    expect([...SIDEBAR_HREFS]).toEqual(["/chat", "/terminals", "/everything", "/plugins"]);
    expect(surfaceFor("/plugins")?.group).toBe("primary");
    for (const h of SIDEBAR_HREFS) expect(surfaceFor(h)).toBeTruthy();
    expect(surfaceFor("/projects")?.group).toBe("work");
    expect(surfaceFor("/settings")?.group).toBe("setup");
  });
});

describe("Everything", () => {
  it("lists every surface that is not in the sidebar or home — each one click from this page", () => {
    render(<EverythingPage />);
    const grid = screen.getByTestId("everything-grid");
    const hrefs = within(grid)
      .getAllByRole("link")
      .map((a) => a.getAttribute("href"));
    const expected = SURFACES.filter((s) => s.group !== "primary").map((s) => s.href);
    expect(new Set(hrefs)).toEqual(new Set(expected));
    expect(expected).toContain("/marketplace");
    expect(expected.length).toBeGreaterThan(25);
  });

  it("the filter narrows by name, alias or line", () => {
    render(<EverythingPage />);
    fireEvent.change(screen.getByTestId("everything-filter"), { target: { value: "cron" } });
    const hrefs = screen.getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(hrefs).toContain("/schedules");
    expect(hrefs).not.toContain("/usage");
  });

  it("pins up to three entries, refuses a fourth and says so", () => {
    render(<EverythingPage />);
    // v1.353.0 (G66): Local fleet is a developer page, listed under System's
    // "More"; its row (and so its pin door) shows once that is opened.
    fireEvent.click(screen.getByRole("button", { name: "More System pages" }));
    for (const label of ["Usage", "Model servers", "Connections"]) {
      fireEvent.click(screen.getByLabelText(`Pin ${label} to the sidebar`));
    }
    expect(readPins()).toEqual(["/usage", "/fleet", "/connections"]);
    fireEvent.click(screen.getByLabelText("Pin Skills to the sidebar"));
    expect(readPins()).toHaveLength(MAX_PINS);
    expect(screen.getByRole("status").textContent).toContain("You can pin 3");
    fireEvent.click(screen.getByLabelText("Unpin Usage from the sidebar"));
    expect(readPins()).toEqual(["/fleet", "/connections"]);
  });

  it("a stored pin that is not a surface is ignored", () => {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/nope", "/usage", 7]));
    expect(readPins()).toEqual(["/usage"]);
    expect(togglePin("/usage")).toBe(true);
    expect(readPins()).toEqual([]);
  });
});

describe("the palette covers every surface and every setting", () => {
  it("every surface is a palette row (rendered and searched by its name)", async () => {
    const { CommandPalette } = await import("@/components/CommandPalette");
    render(<CommandPalette />);
    await act(async () => {
      window.dispatchEvent(new Event("ij:open-palette"));
    });
    const box = screen.getByRole("combobox");
    for (const s of SURFACES) {
      await act(async () => {
        fireEvent.change(box, { target: { value: s.label } });
      });
      const rows = screen.queryAllByRole("option");
      const found = rows.some((r) => r.getAttribute("data-href") === s.href);
      expect(found, `palette has no row for ${s.label} (${s.href})`).toBe(true);
    }
  });

  it("each setting is a row that opens it, plus a do-it-in-chat row that only types", () => {
    const rows = settingRows([
      { key: "default_model", label: "Default model", help: "Which model answers", aliases: ["model"] },
      { key: "permissions.{tool}", label: "Tool permission", pattern: true },
    ]);
    expect(rows.map((r) => r.id)).toEqual(["setting:default_model", "setting-chat:default_model"]);
    expect(rows[0]).toMatchObject({ kind: "setting", href: "/settings?focus=default_model" });
    expect(rows[1].href).toBe(`/chat?ask=${encodeURIComponent("Change my default model setting to ")}`);
    expect(rows[0].aliases).toContain("default model");
  });
});

describe("Everything › Status (redesign S8: where the Overview's content lives)", () => {
  it("#status opens the Status tab; the system map renders there without its own title", async () => {
    window.history.replaceState({}, "", "/everything#status");
    try {
      render(<EverythingPage />);
      const statusTab = screen.getByRole("tab", { name: "Status" });
      expect(statusTab.getAttribute("aria-selected")).toBe("true");
      const panel = await screen.findByTestId("everything-status");
      expect(panel.id).toBe("everything-panel-status");
      expect(statusTab.getAttribute("aria-controls")).toBe(panel.id);
      expect(screen.queryByTestId("everything-grid")).toBeNull();
      // The Status view's own content has loaded (v1.334.0: the map, not a
      // second copy of the Directory's doors)…
      expect(await within(panel).findByTestId("status-map-card", undefined, { timeout: 4000 })).toBeTruthy();
      expect(within(panel).queryByTestId("app-desk")).toBeNull();
      // …and the page still has ONE title: Everything's.
      expect(document.querySelectorAll("h1")).toHaveLength(1);
      expect(document.querySelector("h1")?.textContent).toMatch(/Everything/);
    } finally {
      window.history.replaceState({}, "", "/everything");
    }
  });

  it("the tabs switch, and the sidebar's status dot reaches the tab on the same page", async () => {
    render(<EverythingPage />);
    expect(screen.getByTestId("everything-grid")).toBeTruthy();
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij:everything-tab", { detail: "status" }));
    });
    expect(await screen.findByTestId("everything-status")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Directory" }));
    expect(screen.getByTestId("everything-grid")).toBeTruthy();
  });
});
