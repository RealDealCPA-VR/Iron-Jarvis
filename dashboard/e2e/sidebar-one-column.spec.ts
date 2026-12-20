import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * The sidebar is ONE column (the owner, 2026-12-18, on a screenshot), in a
 * real browser against the scratch daemon:
 *
 *  - its line runs from the window's top edge to the bottom: the title bar's
 *    lead part is exactly as wide as the sidebar, carries the same right line
 *    and has no line under it;
 *  - the app's name is on screen once, as "Iron Jarvis / Chat", and the second
 *    word follows the place (Build on Build); the sidebar has no heading row;
 *  - the foot is one area: one line above the icons, none between the icons
 *    and the Ready / version / Help row, and the two rows share a left edge;
 *  - hiding the sidebar makes the lead an ordinary part of the bar again, and
 *    Show brings the column back;
 *  - on a 390 px phone the bar is a plain bar and nothing pans sideways;
 *  - (v1.768.0) there is air under the top bar and more under the last row
 *    (Plug-ins since v1.772.0; Everything before it, once Settings became the
 *    gear at the foot), and
 *    Chat › Code's "Archived (N)" is pinned at the foot of the list's room,
 *    just above the line over the icons, far below a short list's last row.
 *
 * `IJ_ONE_COLUMN_OUT=<folder>` writes a screenshot per state.
 */

const OUT = process.env.IJ_ONE_COLUMN_OUT || "";
const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;

async function shot(page: Page, name: string) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

async function box(l: Locator) {
  const b = await l.boundingBox();
  expect(b).not.toBeNull();
  return b!;
}

function lines(l: Locator) {
  return l.evaluate((el) => {
    const c = getComputedStyle(el);
    return {
      top: parseFloat(c.borderTopWidth),
      right: parseFloat(c.borderRightWidth),
      bottom: parseFloat(c.borderBottomWidth),
      rightColor: c.borderRightColor,
    };
  });
}

test.describe("1280 px", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("one column from the top edge to the bottom, the name once, one foot", async ({ page }) => {
    await page.goto("/chat");
    const side = page.getByTestId("app-sidebar");
    await expect(side.getByTestId("sidebar-new-chat")).toBeVisible({ timeout: 90_000 });
    const lead = page.getByTestId("titlebar-lead");
    await expect(side.getByTestId("sidebar-dock-projects")).toBeVisible({ timeout: 60_000 });

    // The column: the lead sits at the window's top-left corner, ends where
    // the sidebar ends, and the sidebar starts right under it.
    const lb = await box(lead);
    const sb = await box(side);
    expect(lb.x).toBe(0);
    expect(lb.y).toBe(0);
    expect(Math.abs(lb.x + lb.width - (sb.x + sb.width))).toBeLessThanOrEqual(0.5);
    expect(Math.abs(lb.y + lb.height - sb.y)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(sb.y + sb.height - 800)).toBeLessThanOrEqual(0.5);
    // One line down the right of both, and none between them.
    const ll = await lines(lead);
    const sl = await lines(side);
    expect(ll.right).toBe(1);
    expect(ll.bottom).toBe(0);
    expect(sl.right).toBe(1);
    expect(sl.top).toBe(0);
    expect(ll.rightColor).toBe(sl.rightColor);
    // The rest of the bar keeps its line.
    const rest = lead.locator("xpath=following-sibling::div[1]");
    expect((await lines(rest)).bottom).toBe(1);

    // The name once, with the place after it; none in the sidebar.
    await expect(page.locator("header").getByText("Iron Jarvis", { exact: true })).toHaveCount(1);
    await expect(lead.getByText("Iron Jarvis", { exact: true })).toBeVisible();
    await expect(side.getByText("Iron Jarvis", { exact: true })).toHaveCount(0);
    await expect(page.getByTestId("titlebar-crumb")).toHaveText(/Chat$/);
    // "Hide the sidebar" is at the column's top right, inside the lead.
    const hide = lead.getByRole("button", { name: "Hide the sidebar" });
    const hb = await box(hide);
    expect(hb.x + hb.width).toBeLessThanOrEqual(lb.x + lb.width);
    expect(hb.x).toBeGreaterThan(lb.x + lb.width - 60);

    // The foot: one line above it, no line inside it, two rows on one edge.
    const foot = side.getByTestId("sidebar-foot");
    expect((await lines(foot)).top).toBe(1);
    const inner = await foot.evaluate(
      (el) =>
        [...el.querySelectorAll<HTMLElement>("*")].filter((n) => {
          const c = getComputedStyle(n);
          const wide = n.getBoundingClientRect().width > 120;
          return wide && (parseFloat(c.borderTopWidth) > 0 || parseFloat(c.borderBottomWidth) > 0);
        }).length,
    );
    expect(inner).toBe(0);
    const icons = await box(foot.getByRole("toolbar"));
    const status = await box(foot.getByTestId("sidebar-status"));
    expect(icons.y + icons.height).toBeLessThanOrEqual(status.y + 0.5);
    // Nothing but a small gap between the icons and the status row.
    expect(status.y - (icons.y + icons.height)).toBeLessThan(8);
    const glyph = await box(foot.getByTestId("sidebar-dock-projects").locator("xpath=preceding-sibling::button[1] | self::button").first().locator("svg"));
    const dot = await box(foot.getByTestId("sidebar-status").locator("span").first());
    expect(Math.abs(glyph.x - dot.x)).toBeLessThanOrEqual(3);
    await shot(page, "1-chat");

    // The second word follows the place.
    await page.getByTestId("sidebar-nav-terminals").click();
    await page.waitForURL((u) => u.pathname === "/terminals", { timeout: 60_000 });
    await expect(page.getByTestId("titlebar-crumb")).toHaveText(/Build$/);
    await shot(page, "2-build");

    // Hidden: an ordinary bar (a line under the lead, none beside it); Show
    // brings the column back.
    await page.getByRole("button", { name: "Hide the sidebar" }).click();
    await expect(side).toBeHidden();
    const hl = await lines(lead);
    expect(hl.bottom).toBe(1);
    expect(hl.right).toBe(0);
    await expect(lead.getByText("Iron Jarvis", { exact: true })).toBeVisible();
    await shot(page, "3-hidden");
    await page.getByRole("button", { name: "Show the sidebar" }).click();
    await expect(side).toBeVisible();
    expect((await lines(lead)).bottom).toBe(0);
    const lb2 = await box(lead);
    const sb2 = await box(side);
    expect(Math.abs(lb2.width - sb2.width)).toBeLessThanOrEqual(0.5);
  });
});

test.describe("1280 px: air, and Archived pinned", () => {
  test.use({ viewport: { width: 1280, height: 800 } });
  let work = "";
  test.afterAll(() => {
    try {
      if (work) rmSync(work, { recursive: true, force: true });
    } catch {
      /* left for the OS */
    }
  });

  test("air under the bar and under the last row; Archived sits just above the foot's line", async ({ page, request }) => {
    work = mkdtempSync(join(tmpdir(), "ij-one-column-e2e-"));
    const start = async () => {
      const res = await request.post(`${DAEMON}/build/sessions`, { data: { folder: work } });
      expect(res.ok()).toBe(true);
      const id = ((await res.json()) as { id?: string }).id ?? "";
      expect(id).not.toBe("");
      return id;
    };
    const kept = await start();
    const gone = await start();
    expect((await request.post(`${DAEMON}/build/sessions/${gone}/archive`, { data: {} })).ok()).toBe(true);

    await page.goto("/chat");
    const side = page.getByTestId("app-sidebar");
    const newChat = side.getByTestId("sidebar-new-chat");
    await expect(newChat).toBeVisible({ timeout: 90_000 });

    // Air under the top bar's lead part (it was 8 px).
    const lb = await box(page.getByTestId("titlebar-lead"));
    const nb = await box(newChat);
    const top = nb.y - (lb.y + lb.height);
    expect(top).toBeGreaterThanOrEqual(12);
    expect(top).toBeLessThanOrEqual(20);
    // And more under the last row (Plug-ins since v1.772.0), before the list's
    // heading words (it was 12 px).
    const heading = side.getByTestId("sidebar-list-heading");
    const hb = await box(heading);
    const sb = await box(side.getByTestId("sidebar-nav-plugins"));
    const padTop = await heading.evaluate((el) => parseFloat(getComputedStyle(el).paddingTop));
    const under = hb.y + padTop - (sb.y + sb.height);
    expect(under).toBeGreaterThanOrEqual(18);
    expect(under).toBeLessThanOrEqual(28);

    // Chat › Code: one session in the list, one archived.
    await page.getByTestId("chat-view-code").click();
    const row = side.getByTestId(`harness-session-row-${kept}`);
    await expect(row).toBeVisible({ timeout: 60_000 });
    const toggle = side.getByTestId("harness-archived-toggle");
    await expect(toggle).toHaveText(/Archived \(1\)/);
    const tb = await box(toggle);
    const fb = await box(side.getByTestId("sidebar-foot"));
    const rb = await box(row);
    // Just above the foot's line...
    const gap = fb.y - (tb.y + tb.height);
    expect(gap).toBeGreaterThanOrEqual(0);
    expect(gap).toBeLessThanOrEqual(16);
    // ...and nowhere near the short list's last row (it sat right under it).
    expect(tb.y - (rb.y + rb.height)).toBeGreaterThan(150);
    await shot(page, "5-code-archived-pinned");

    // Open, its rows are still inside the sidebar, above the foot.
    await toggle.click();
    const archivedRow = side.getByTestId(`harness-archived-row-${gone}`);
    await expect(archivedRow).toBeVisible();
    const ab = await box(archivedRow);
    expect(ab.y + ab.height).toBeLessThanOrEqual(fb.y + 0.5);
    const tb2 = await box(toggle);
    expect(tb2.y).toBeLessThan(ab.y);
    await shot(page, "6-code-archived-open");

    // A row in the pinned fold still works: Bring back puts the session in
    // the list again, and with nothing archived the fold is gone.
    await side.getByTestId(`harness-bring-back-${gone}`).click();
    await expect(side.getByTestId(`harness-session-row-${gone}`)).toBeVisible({ timeout: 30_000 });
    await expect(side.getByTestId("harness-archived")).toHaveCount(0);
  });
});

test.describe("390 px", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("a plain bar on a phone; nothing pans sideways", async ({ page }) => {
    await page.goto("/everything");
    const lead = page.getByTestId("titlebar-lead");
    await expect(lead).toBeVisible({ timeout: 90_000 });
    const l = await lines(lead);
    expect(l.bottom).toBe(1);
    expect(l.right).toBe(0);
    await expect(page.getByRole("button", { name: "Hide the sidebar" })).toBeHidden();
    const pans = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(pans).toBe(false);
    await shot(page, "4-phone");
  });
});
