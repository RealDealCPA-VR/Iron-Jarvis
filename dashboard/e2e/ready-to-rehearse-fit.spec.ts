import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Leap 06-c (build-out plan R4.19, guardrail G11): "Ready to rehearse" fits a
 * phone and a desktop, LOOKED AT in a real browser at 390 × 844 and
 * 1440 × 900.
 *
 *  1. The card under a reply that made a rule in chat: its When / Do lines,
 *     "Ready to rehearse" with what it waits for, Rehearse (the main button),
 *     Keep it without rehearsing and Undo (text buttons). GET
 *     /chat/threads/t6 is stubbed to a saved chat whose reply carries the
 *     daemon's card.
 *  2. The row line on Rules, Schedules and Autonomy: a rule, a task schedule
 *     and a goal made through the scratch daemon's own routes (so they are
 *     live: a page's record), whose list read is passed through with only the
 *     row's `rehearse` set to what a record Jarvis made in chat reads.
 *
 * At each size: the page never pans sideways, the section and every press in
 * it sit inside the window, and no word overflows its box.
 * `IJ_REHEARSE_FIT_OUT=<folder>` writes the measurements and a screenshot per
 * case.
 */

const PORT = String(process.env.IJ_E2E_DAEMON_PORT || 8807);
const DAEMON = `http://127.0.0.1:${PORT}`;
const WEB = `http://127.0.0.1:${process.env.IJ_E2E_WEB_PORT || 8808}`;
const OUT = process.env.IJ_REHEARSE_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
] as const;

const WAITS = "I will rehearse on the next real one and show you before it goes live.";
const WAITS_GOAL = "Its first try waits for you: rehearse it, or keep it without rehearsing.";
const NAME = "Write the release notes whenever a release is finished";

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

const THREAD = JSON.stringify({
  id: "t6",
  title: "Release notes",
  updated_at: "2026-12-04T10:00:00+00:00",
  persona: null,
  project_id: null,
  messages: [
    { role: "user", content: "When a release is done, write the notes" },
    {
      role: "assistant",
      content: "I made the rule. It rehearses first.",
      configCards: [
        {
          kind: "change",
          title: "Rule made",
          key: "reflex.reflex_e2e",
          label: `Rule “${NAME}”`,
          old: null,
          new: "When release-done-for-the-whole-product-line arrives",
          change_id: "rec_e2e",
          rule: {
            when: "When the webhook release-done-for-the-whole-product-line is called",
            does: "Start a task: write the release notes from what arrived, in the notes folder",
            where: "In C:/Users/someone/Documents/a-rather-long-folder-name/release-notes",
            limits: "At most 5 starts an hour",
          },
          rehearse: {
            kind: "rule",
            id: "reflex_e2e",
            name: NAME,
            mode: "rehearse_next",
            title: "Ready to rehearse",
            words: WAITS,
          },
        },
      ],
    },
  ],
  setup: {},
  derived_documents: [],
});

async function stubThread(route: Route): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  if (route.request().method() !== "GET") {
    await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: "{}" });
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: THREAD });
}

/** Pass the daemon's list through, with each row's `rehearse` set. */
async function waiting(route: Route, key: string, view: Record<string, unknown>): Promise<void> {
  if (route.request().method() !== "GET") {
    await route.fallback();
    return;
  }
  const resp = await route.fetch();
  const json = (await resp.json()) as Record<string, unknown>;
  const rows = json[key];
  if (Array.isArray(rows)) {
    json[key] = rows.map((r) => ({ ...(r as Record<string, unknown>), rehearse: view }));
  }
  await route.fulfill({ response: resp, json });
}

type Fit = {
  pan: number;
  vw: number;
  boxes: { id: string; left: number; right: number; over: number }[];
  presses: { text: string; left: number; right: number }[];
};

async function fit(page: Page, selector: string): Promise<Fit> {
  return page.evaluate((sel) => {
    const els = Array.from(document.querySelectorAll<HTMLElement>(sel));
    return {
      pan: document.documentElement.scrollWidth - window.innerWidth,
      vw: window.innerWidth,
      boxes: els.map((el) => {
        const b = el.getBoundingClientRect();
        return { id: el.dataset.testid || sel, left: b.left, right: b.right, over: el.scrollWidth - el.clientWidth };
      }),
      presses: els.flatMap((el) =>
        Array.from(el.querySelectorAll<HTMLElement>("button, a")).map((p) => {
          const e = p.getBoundingClientRect();
          return { text: (p.textContent || "").trim(), left: e.left, right: e.right };
        }),
      ),
    };
  }, selector);
}

function inside(f: Fit, what: string): void {
  expect(f.pan, `${what}: the page pans sideways`).toBeLessThanOrEqual(0);
  expect(f.boxes.length, `${what}: nothing to measure`).toBeGreaterThan(0);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vw);
    expect(b.over, `${what}: ${b.id}'s words overflow it`).toBeLessThanOrEqual(1);
  }
  for (const p of f.presses) {
    expect(p.left, `${what}: ${p.text} inside the window`).toBeGreaterThanOrEqual(0);
    expect(p.right, `${what}: ${p.text} inside the window`).toBeLessThanOrEqual(f.vw);
  }
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

test.describe.serial("Ready to rehearse fits the window", () => {
  test("a rule, a task schedule and a goal made through the daemon's own routes", async ({ request }) => {
    const rule = await request.post(`${DAEMON}/reflex/rules`, {
      data: { name: NAME, source: "webhook", match: "release-done-e2e", action: "session", task_template: "Write the notes" },
    });
    expect(rule.ok(), await rule.text()).toBe(true);
    const sched = await request.post(`${DAEMON}/schedules`, {
      data: { name: "Every morning, list the open orders in the shop", cron: "0 8 * * *", kind: "task",
              payload: { task: "List the open orders", notify: false } },
    });
    expect(sched.ok(), await sched.text()).toBe(true);
    const goal = await request.post(`${DAEMON}/goals`, {
      data: { name: "Keep the shared notes folder tidy and every file named by its date",
              contract_text: "Every file in the notes folder is named by its date", budget: { unlimited: true } },
    });
    expect(goal.ok(), await goal.text()).toBe(true);
  });

  for (const { width, height } of SIZES) {
    test(`the card under a reply, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.route(`${DAEMON}/chat/threads/t6**`, stubThread);
      await page.goto(`${WEB}/chat?thread=t6`);
      const section = page.getByTestId("ready-to-rehearse");
      await expect(section).toBeVisible({ timeout: 90_000 });
      await expect(section).toContainText(WAITS);
      await expect(section.getByRole("button", { name: "Rehearse" })).toBeInViewport();
      await expect(section.getByRole("button", { name: "Keep it without rehearsing" })).toBeInViewport();
      const f = await fit(page, "[data-testid='config-card-change'], [data-testid='ready-to-rehearse']");
      await save(page, `card-${width}`, f);
      inside(f, `the card, ${width}`);
    });

    test(`the row on Rules, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.route((u) => u.port === PORT && u.pathname === "/reflex/rules", (r) =>
        waiting(r, "rules", { mode: "rehearse_next", words: WAITS, changed: false }));
      await page.goto(`${WEB}/reflex`);
      const line = page.locator("[data-testid^='rehearse-first-rule-']").first();
      await expect(line).toBeVisible({ timeout: 90_000 });
      await expect(line).toContainText(WAITS);
      const f = await fit(page, "[data-testid^='rehearse-first-rule-']");
      await save(page, `rules-${width}`, f);
      inside(f, `Rules, ${width}`);
    });

    test(`the row on Schedules, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.route((u) => u.port === PORT && u.pathname === "/schedules", (r) =>
        waiting(r, "schedules", { mode: "rehearse_next", words: WAITS, changed: false }));
      await page.goto(`${WEB}/schedules`);
      const line = page.locator("[data-testid^='rehearse-first-schedule-']").first();
      await expect(line).toBeVisible({ timeout: 90_000 });
      await expect(line).toContainText(WAITS);
      const f = await fit(page, "[data-testid^='rehearse-first-schedule-']");
      await save(page, `schedules-${width}`, f);
      inside(f, `Schedules, ${width}`);
    });

    test(`the row on Autonomy, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.route((u) => u.port === PORT && u.pathname === "/goals", (r) =>
        waiting(r, "goals", { mode: "rehearse_first", words: WAITS_GOAL, changed: false }));
      await page.goto(`${WEB}/autonomy`);
      const line = page.locator("[data-testid^='rehearse-first-goal-']").first();
      await expect(line).toBeVisible({ timeout: 90_000 });
      await expect(line).toContainText(WAITS_GOAL);
      const f = await fit(page, "[data-testid^='rehearse-first-goal-']");
      await save(page, `autonomy-${width}`, f);
      inside(f, `Autonomy, ${width}`);
    });
  }
});
