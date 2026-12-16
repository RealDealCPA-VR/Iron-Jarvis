import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 46-c (review), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800: tonight's plan where the user sees it.
 *
 *  1. Chat › Code › Tonight: the plan's one line under the header (with the
 *     "Planned from…" line), and three queued rows that say the plan's own
 *     sentence: one moved to another account, one on a local model (marked
 *     Any model), one waiting for its account's reset.
 *  2. The edit form of the row marked Any model: Runs on shows "Any model"
 *     and its line under the choice.
 *
 * `GET /build/night` is STUBBED in the browser (`page.route`) with stand-in
 * accounts (Account A, Account B) and a stand-in local model; everything else
 * is the scratch daemon's own (a fresh home, the demo model). No real
 * account, usage, group or model is read, and nothing is started.
 *
 * At each size: the page never pans sideways, every line and press sits
 * inside the window, and the plan's line wraps (more than one line at 390 px)
 * instead of running off the side. `IJ_46C_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_46C_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};
async function stub(route: Route, body: unknown): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  if (route.request().method() !== "GET") {
    await route.continue();
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const PLAN_WORDS =
  "3 tasks on Account A, 2 on Account B, 1 on the local model qwen3-coder:30b on this PC, " +
  "1 waits for Account A's reset at 3:40 PM.";
const HEAD =
  "This task needs about 16% of a 5-hour window (estimated from the last 3 night tasks in this folder). " +
  "Account A has 50% left (measured at 12:57 PM), and tonight's tasks before it need about 48% of it";
const MOVED_WORDS = `${HEAD}. Starting on Account B.`;
const LOCAL_WORDS = `${HEAD}. Starting on the local model qwen3-coder:30b on this PC, as this task may run on any model.`;
const WAIT_WORDS = `${HEAD}, so there is not enough left for it. It resets at 3:40 PM.`;
const FOLDER = "stand-in/a-folder-with-a-rather-long-name-for-the-website-and-its-documentation";

function nightTask(id: string, words: string, over: Record<string, unknown> = {}) {
  return {
    id, folder: FOLDER, words, provider: "", model: "", team: false, try_on: [], position: 1, state: "queued",
    thread_id: "", turn_id: "", branch: "", notes: [], created_at: "2030-01-01T15:00:00Z",
    updated_at: "2030-01-01T15:00:00Z", started_at: null, ended_at: null, forecast: null, any_model: false, ...over,
  };
}

const NIGHT = {
  tasks: [
    nightTask("q-moved", "Tidy the website's style sheets so every page uses the same spacing", { position: 4 }),
    nightTask("q-local", "Update the README and the getting-started page so they match the new install steps",
      { position: 6, any_model: true }),
    nightTask("q-wait", "Write the summary of this week's changes for the team", { position: 7 }),
  ],
  window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
  limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
  emergency_stop: false,
  plan: {
    words: PLAN_WORDS,
    tasks: {
      "q-moved": { place: "account", where: "Account B", words: MOVED_WORDS },
      "q-local": { place: "local", where: "the local model qwen3-coder:30b on this PC", words: LOCAL_WORDS },
      "q-wait": { place: "wait", where: "Account A", words: WAIT_WORDS },
    },
  },
};

type Box = { sel: string; left: number; right: number; height: number; lineHeight: number; text: string };
type Fit = { scrollWidth: number; clientWidth: number; boxes: Box[] };

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        const lh = parseFloat(getComputedStyle(el).lineHeight) || 0;
        return {
          sel, left: Math.round(r.left), right: Math.round(r.right), height: Math.round(r.height),
          lineHeight: Math.round(lh), text: (el.textContent || "").slice(0, 60),
        };
      }),
    );
    return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, boxes };
  }, selectors);
}

function inside(f: Fit, what: string, want: string[]): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  for (const sel of want) expect(f.boxes.some((b) => b.sel === sel), `${what}: ${sel} is on the page`).toBe(true);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} ends inside the window`).toBeLessThanOrEqual(f.clientWidth);
  }
}

async function keep(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

async function openTonight(page: Page): Promise<void> {
  await page.route(`${DAEMON}/build/night`, (route) => stub(route, NIGHT));
  await page.goto("/chat");
  const tab = page.getByTestId("chat-view-code");
  await expect(tab).toBeVisible({ timeout: 90_000 });
  await tab.click();
  await expect(page.getByTestId("ij-harness-view")).toBeVisible({ timeout: 60_000 });
  await page.getByTestId("harness-tonight").click();
}

const PLAN_LINE = "[data-testid='tonight-plan'] p:first-child";

for (const size of SIZES) {
  test(`Tonight: the plan's line and three planned rows fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await openTonight(page);
    const plan = page.getByTestId("tonight-plan");
    await expect(plan).toContainText(`Tonight's plan: ${PLAN_WORDS}`);
    await expect(plan).toContainText("Planned from each account's last reads (measured)");
    await expect(page.getByTestId("tonight-plan-q-moved")).toHaveText(MOVED_WORDS);
    await expect(page.getByTestId("tonight-plan-q-local")).toHaveText(LOCAL_WORDS);
    await expect(page.getByTestId("tonight-plan-q-wait")).toHaveText(WAIT_WORDS);

    const head = [PLAN_LINE, "[data-testid='tonight-plan'] p:last-child"];
    const top = await fit(page, head);
    await keep(page, `plan-${size.width}`, top);
    inside(top, `the plan's line ${size.width}`, head);
    const line = top.boxes.find((b) => b.sel === PLAN_LINE)!;
    if (size.width === 390) {
      expect(line.height, `the plan's line wraps at 390 px (${line.height} px tall, line ${line.lineHeight} px)`)
        .toBeGreaterThan(line.lineHeight * 1.5);
    }

    const rows = ["[data-testid='tonight-plan-q-moved']", "[data-testid='tonight-plan-q-local']",
      "[data-testid='tonight-plan-q-wait']", "[data-testid='tonight-edit-q-local']"];
    await page.getByTestId("tonight-task-q-wait").scrollIntoViewIfNeeded();
    const f = await fit(page, rows);
    await keep(page, `rows-${size.width}`, f);
    inside(f, `the planned rows ${size.width}`, rows);
  });

  test(`Tonight: the edit form with Any model fits at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await openTonight(page);
    await page.getByTestId("tonight-edit-q-local").click();
    const how = page.getByTestId("tonight-how");
    await expect(how).toHaveValue("any");
    const anyLine = page.getByTestId("tonight-any-model");
    await expect(anyLine).toHaveText(
      "Tonight's plan may start it on another account of its group, or on one of your own local models when none has room.");
    await anyLine.scrollIntoViewIfNeeded();
    const want = ["[data-testid='tonight-form']", "[data-testid='tonight-how']", "[data-testid='tonight-any-model']",
      "[data-testid='tonight-submit']"];
    const f = await fit(page, want);
    await keep(page, `form-${size.width}`, f);
    inside(f, `the edit form ${size.width}`, want);
  });
}
