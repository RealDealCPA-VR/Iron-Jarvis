import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * 24-c (R5.16): terminals on the Board, LOOKED AT in a real browser at
 * 390 × 844 and 1280 × 800.
 *
 * `GET /board/coding` is STUBBED in the browser with the daemon's own card
 * shape (harness/board._terminal_card): a terminal waiting on its tool's
 * question (Needs you), one Iron Jarvis cannot read (Working, "Can't tell
 * what it is doing."), and one whose folder changed with "Check this folder"
 * on it (Ready to review), long names on purpose. "Check this folder" is
 * pressed: its `POST /terminals/{id}/check` is stubbed too and answers with
 * the check's question (a long command), so the Run / Not now row is looked
 * at as well. Everything else is the scratch daemon's own (a fresh home).
 *
 * At each size: the page never pans sideways, and every card, its check
 * block and each press sit inside the window. `IJ_24C_FIT_OUT=<folder>`
 * writes the measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_24C_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

async function json(route: Route, body: unknown): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const FOLDER = "C:\\stand-in\\a-folder-with-a-rather-long-name-for-the-shop-and-its-website";
const card = (over: Record<string, unknown>) => ({
  kind: "terminal", tool: "claude", tool_name: "Claude Code", folder: FOLDER,
  folder_name: "a-folder-with-a-rather-long-name-for-the-shop-and-its-website", branch: "", pr: null, check: "",
  at: "2026-12-12T10:00:00Z", term_check: null, tonight: false, merge: false, stop: "", ...over,
});
const BOARD = {
  cards: [
    card({
      id: "terminal:term_a", terminal_id: "term_a", lane: "needs_you", why: "Waiting for your answer.",
      title: "Claude Code · the shop's checkout page and its very long list of payment choices",
    }),
    card({
      id: "terminal:term_b", terminal_id: "term_b", lane: "working", tool: "codex", tool_name: "Codex",
      title: "Codex · the website's search box", why: "Can't tell what it is doing.",
    }),
    card({
      id: "terminal:term_c", terminal_id: "term_c", lane: "ready", why: "Its folder changed. No tests ran for it.",
      title: "Claude Code · the gallery of pictures on the front page", term_check: { offer: true },
    }),
  ],
  parents: {},
  counts: { queued: 0, working: 1, needs_you: 1, ready: 1, merged: 0 },
  truncated: false,
};
const ASK = {
  check: {
    state: "ask",
    command: "npm run test:unit -- --reporter=verbose --run src/components/gallery/front-page-gallery.test.tsx",
    line: "Run `npm run test:unit -- --reporter=verbose --run src/components/gallery/front-page-gallery.test.tsx` in this folder?",
    detail: "Iron Jarvis runs it once, itself, and writes what happened here.",
  },
};

async function measure(page: Page, sel: string) {
  return page.evaluate((selector) => {
    const vw = window.innerWidth;
    const boxes = [...document.querySelectorAll(selector)]
      .filter((el) => (el as HTMLElement).offsetParent !== null)
      .map((el) => {
        const r = el.getBoundingClientRect();
        return { id: (el as HTMLElement).dataset.testid || el.tagName, left: Math.round(r.left), right: Math.round(r.right) };
      });
    return { vw, pan: document.documentElement.scrollWidth - vw, boxes };
  }, sel);
}

function save(name: string, data: unknown) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(data, null, 2));
}

function inside(rows: Awaited<ReturnType<typeof measure>>) {
  expect(rows.pan).toBeLessThanOrEqual(0);
  expect(rows.boxes.length).toBeGreaterThan(0);
  for (const b of rows.boxes) {
    expect(b.left, b.id).toBeGreaterThanOrEqual(0);
    expect(b.right, b.id).toBeLessThanOrEqual(rows.vw);
  }
}

const PARTS =
  '[data-testid^="coding-card-terminal"], [data-testid^="coding-terminal-check-"], ' +
  '[data-testid^="coding-main-"], [data-testid^="pane-check-"]';

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("terminal cards: Needs you with Answer, Can't tell, and Check this folder with its Run row fit", async ({ page }) => {
      const errors: string[] = [];
      const logged: string[] = [];
      page.on("pageerror", (e) => errors.push(String(e)));
      page.on("console", (m) => {
        if (m.type() === "error") logged.push(m.text());
      });
      await page.route(`${DAEMON}/board/coding**`, (route) => json(route, BOARD));
      await page.route(`${DAEMON}/terminals/term_c/check`, (route) => json(route, ASK));
      await page.goto("/sessions?view=board&work=coding");
      const lane = page.getByTestId("coding-lane-needs_you");
      await expect(lane.getByText("Terminal (Claude Code)")).toBeVisible({ timeout: 120_000 });
      await expect(page.getByTestId("coding-main-terminal:term_a")).toHaveText("Answer");
      const first = await measure(page, PARTS);
      save(`needs-you-${size.width}`, first);
      if (OUT) await page.screenshot({ path: join(OUT, `needs-you-${size.width}.png`), fullPage: true });
      inside(first);

      // Below md one lane shows at a time: pick each, then look again.
      if (size.width < 768) await page.getByTestId("coding-lane-pick-working").click();
      await expect(page.getByTestId("coding-card-terminal:term_b")).toContainText("Can't tell what it is doing.");
      if (size.width < 768) await page.getByTestId("coding-lane-pick-ready").click();
      const press = page.getByTestId("pane-check-press-term_c");
      await expect(press).toBeVisible();
      await press.click();
      await expect(page.getByTestId("pane-check-run-term_c")).toBeVisible();
      const second = await measure(page, PARTS);
      save(`check-${size.width}`, second);
      if (OUT) await page.screenshot({ path: join(OUT, `check-${size.width}.png`), fullPage: true });
      inside(second);
      save(`console-${size.width}`, logged);
      expect(errors).toEqual([]);
    });
  });
}
