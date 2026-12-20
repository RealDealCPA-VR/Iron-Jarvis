import { expect, test, type Page } from "@playwright/test";
import { SIDEBAR_HREFS, SURFACES, type Surface } from "../lib/surfaces";
import { RELOCATED } from "../lib/relocated";
import { CODE_VIEW_HREF } from "../lib/chatSurface";

/**
 * The brief's browser acceptance tests (calm UI redesign S12):
 *
 *  T1 Home minimalism — on `/`: at most 4 sidebar items, no dashboard, stat
 *     tiles or module grid, and the composer has focus on load.
 *  T2 Reachability — every surface in the manifest (lib/surfaces.ts) is
 *     reached through the command palette AND within 2 clicks from home.
 *  T3 Fresh profile — an empty home opens to chat with no blocking modal and
 *     a message gets an answer from the mocked model.
 *  390 px — home, Settings and Everything never pan sideways.
 *
 * Evidence screenshots (home, Settings, palette at 1440 and 390 px) are
 * written when IJ_E2E_SHOTS names a folder.
 */

const composer = (page: Page) => page.getByRole("textbox", { name: "Message" });
const paletteBox = (page: Page) => page.getByRole("combobox", { name: "Search pages, skills, chats and projects" });

/** Where a surface lands: relocated routes redirect to their new home. */
function landing(href: string): string {
  return RELOCATED[href]?.base ?? href;
}

async function expectLanded(page: Page, s: Surface) {
  // v1.406.0 (part 1): a surface may be a VIEW of a page (`/chat?view=code`):
  // the path and that query must both be there.
  const [path, query] = landing(s.href).split("?");
  await page.waitForURL((u) => u.pathname === path && (!query || u.search.includes(query)), { timeout: 60_000 });
  await expect(page.getByText("This page could not be found")).toHaveCount(0);
  if (s.href === CODE_VIEW_HREF) await expect(page.getByTestId("ij-harness-view")).toBeVisible({ timeout: 60_000 });
}

/** The palette is loaded after hydration (components/Overlays.tsx); on a
 *  cold dev route the first press can land before it listens — press the
 *  title bar's Search until the box is there. */
async function openPalette(page: Page) {
  const box = paletteBox(page);
  for (let i = 0; i < 15; i++) {
    await page.getByRole("button", { name: /Search Iron Jarvis/ }).click();
    if (await box.isVisible().catch(() => false)) return box;
    await page.waitForTimeout(1000);
    if (await box.isVisible().catch(() => false)) return box;
  }
  await expect(box).toBeVisible();
  return box;
}

async function openHome(page: Page) {
  await page.goto("/");
  await expect(composer(page)).toBeVisible({ timeout: 90_000 });
}

test.describe.configure({ mode: "serial" });

test("T3 — a fresh profile opens to chat with no blocking modal, and the mock model answers", async ({ page }) => {
  await openHome(page);
  // No blocking first-run screen (the wizard is retired, AUDIT Q7).
  await expect(page.locator('[role="dialog"][aria-modal="true"]')).toHaveCount(0);
  await composer(page).fill("Hello — are you there?");
  await composer(page).press("Enter");
  await expect(page.getByText("Hello — are you there?").first()).toBeVisible();
  // The offline mock's scripted answer: a real round trip through the daemon.
  // v1.373.0: since v1.359.0 every demo reply opens with `mock.DEMO_OPENING`
  // ("This is the demo model: …"); the old "Done." opening is gone.
  await expect(page.getByText(/This is the demo model/).first()).toBeVisible({ timeout: 90_000 });
});

// v1.406.0 (part 1 + 5, moved on purpose): Chat joined (its Chat | Code
// switch holds the coding sessions). 2026-12-18 (moved on purpose): four
// items; Projects is the icon in the dock at the sidebar's foot.
// 2026-12-19 (moved on purpose): three; Settings is the gear beside it.
// 2026-12-19 (moved on purpose, plug-in plan P1a): four; Plug-ins is the
// fourth row, under Everything.
test("T1 — home is a chat: ≤ 4 sidebar items, no dashboard or grid, the composer focused", async ({ page }) => {
  await page.goto("/?new=1");
  const box = composer(page);
  await expect(box).toBeVisible({ timeout: 90_000 });
  await expect(box).toBeFocused();
  const items = page.getByTestId("sidebar-nav").locator('a[data-testid^="sidebar-nav-"]:not([data-pinned])');
  expect(await items.count()).toBeLessThanOrEqual(4);
  await expect(items).toHaveText(["Chat", "Build", "Everything", "Plug-ins"]);
  // Projects: the dock's icon, then "All projects" (two clicks from home).
  await page.getByTestId("sidebar-dock-projects").click();
  await expect(page.getByTestId("sidebar-projects-all")).toHaveAttribute("href", "/projects");
  await page.keyboard.press("Escape");
  // Settings: the gear right after it, in the same row (one click from home).
  const side = page.getByTestId("app-sidebar");
  const gear = side.getByTestId("sidebar-dock-settings");
  await expect(gear).toBeVisible();
  await expect(gear).toHaveAttribute("href", "/settings");
  const pb = (await side.getByTestId("sidebar-dock-projects").boundingBox())!;
  const gb = (await gear.boundingBox())!;
  expect(Math.abs(gb.y - pb.y)).toBeLessThanOrEqual(1);
  expect(gb.x).toBeGreaterThanOrEqual(pb.x + pb.width);
  expect(gb.x - (pb.x + pb.width)).toBeLessThanOrEqual(8);
  await expect(page.getByTestId("app-desk")).toHaveCount(0);
  await expect(page.locator('[data-testid^="group-"]')).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Overview" })).toHaveCount(0);
  await expect(page.getByText("Problems today")).toHaveCount(0);
});

test.describe("T2 — every surface: the palette, and ≤ 2 clicks from home", () => {
  for (const s of SURFACES) {
    test(`${s.label} (${s.href})`, async ({ page }) => {
      // Through the command palette.
      await openHome(page);
      const box = await openPalette(page);
      await box.fill(s.label);
      const row = page.locator(`[role="option"][data-href="${s.href}"]`).first();
      await expect(row).toBeVisible();
      await row.click();
      await expectLanded(page, s);
      // v1.406.0: the window remembers Code (sessionStorage), so home would
      // open on it next; go back to Chat so the count starts from the chat.
      if (s.href === CODE_VIEW_HREF) await page.getByTestId("chat-view-chat").click();

      // Within two clicks from home.
      await openHome(page);
      let clicks = 0;
      if (s.href === "/" || s.href === "/chat") {
        // The home IS the chat surface: zero clicks.
      } else if (s.href === CODE_VIEW_HREF) {
        // v1.406.0: the sidebar's Chat, then the page's Code switch.
        await page.getByTestId("sidebar-nav-chat").click();
        await page.waitForURL((u) => u.pathname === "/chat", { timeout: 60_000 });
        await page.getByTestId("chat-view-code").click();
        clicks = 2;
      } else if (s.href === "/settings") {
        // 2026-12-19: the gear at the sidebar's foot (no Settings row).
        // `next dev` draws its own badge over that corner, and after a visit
        // to Settings it reads "1 Issue" (the hydration note in README), wide
        // enough to lie over the gear. The app has no such badge.
        await page.addStyleTag({ content: "nextjs-portal { display: none !important; }" });
        await page.getByTestId("app-sidebar").getByTestId("sidebar-dock-settings").click();
        clicks = 1;
      } else if ((SIDEBAR_HREFS as readonly string[]).includes(s.href)) {
        await page.getByTestId(`sidebar-nav-${s.href.slice(1)}`).click();
        clicks = 1;
      } else {
        await page.getByTestId("sidebar-nav-everything").click();
        await page.getByTestId(`everything-link-${s.href.slice(1)}`).click();
        clicks = 2;
      }
      expect(clicks).toBeLessThanOrEqual(2);
      if (clicks > 0) await expectLanded(page, s);
    });
  }
});

test.describe("390 px — nothing pans sideways", () => {
  test.use({ viewport: { width: 390, height: 844 } });
  for (const path of ["/", "/settings", "/everything"]) {
    test(`${path} fits the width`, async ({ page }) => {
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(800);
      const pan = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(pan).toBeLessThanOrEqual(0);
    });
  }
});

test("evidence screenshots (when IJ_E2E_SHOTS names a folder)", async ({ page }) => {
  const dir = process.env.IJ_E2E_SHOTS;
  test.skip(!dir, "set IJ_E2E_SHOTS to write the screenshots");
  for (const [w, h, tag] of [
    [1440, 900, "desktop"],
    [390, 844, "phone"],
  ] as const) {
    await page.setViewportSize({ width: w, height: h });
    await page.goto("/?new=1");
    await expect(composer(page)).toBeVisible({ timeout: 90_000 });
    await page.waitForTimeout(1200);
    await page.screenshot({ path: `${dir}/home-${tag}.png` });
    await page.goto("/settings");
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(1200);
    await page.screenshot({ path: `${dir}/settings-${tag}.png` });
    await page.goto("/?new=1");
    await expect(composer(page)).toBeVisible({ timeout: 90_000 });
    await (await openPalette(page)).fill("notifications");
    await page.waitForTimeout(800);
    await page.screenshot({ path: `${dir}/palette-${tag}.png` });
  }
});
