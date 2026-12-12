import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 44-b (R5.35), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800 (line 7 of "The check before each release ships"):
 *
 *  1. The bell's card when Claude desktop asks to run one of your saved
 *     workflows: "Claude desktop is asking permission", the one sentence with
 *     the saved name (a long one), how long the app waits, Allow once, Deny,
 *     "Stop requests from Claude desktop" and "Open Workflows".
 *  2. The Workflows page's run history: a run Claude desktop started reads
 *     "From Claude desktop" under its (long) name; a person's run says
 *     nothing there.
 *
 * GET /chat/approvals/pending and GET /workflows/runs are STUBBED in the
 * browser with the shapes the real daemon answers (`server.ask_once` files
 * the card under `mcp:app:claude-desktop`; the record's `started_by` is
 * `app:claude-desktop`): nothing connects a real app, no workflow runs, and
 * no press is made. Everything else is the scratch daemon's own (a fresh
 * home, the demo model).
 *
 * At each size the page never pans sideways and every press and line of the
 * card, and the run's "From Claude desktop", sit inside the window.
 * `IJ_44B_FIT_OUT=<folder>` writes the measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_44B_FIT_OUT || "";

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

const LONG_NAME = "Monday report for the garden club newsletter and the volunteers' rota";
const SENTENCE = `Claude desktop asks to run your workflow “${LONG_NAME}”.`;

/** The row the daemon lists for the app's card (no Session row: no task, no origin). */
const ASK = {
  id: "apr_e2e_44b",
  tool: "jarvis_workflow_start",
  session_id: "mcp:app:claude-desktop",
  requested_at: new Date().toISOString(),
  timeout_s: 45,
  once_only: true,
  why: SENTENCE,
  task: null,
  origin: null,
  mission_id: null,
  project_id: null,
};

const steps = JSON.stringify([
  { name: "Gather", kind: "tool", tool: "list_folder" },
  { name: "Write it up", kind: "agent", agent: "builder" },
]);
const RUNS = {
  runs: [
    {
      id: "r_app",
      workflow_name: LONG_NAME,
      status: "completed",
      started_by: "app:claude-desktop",
      started_at: "2026-12-12T09:00:00Z",
      finished_at: "2026-12-12T09:02:00Z",
      steps_json: steps,
      outputs_json: "{}",
      session_ids_json: "[]",
    },
    {
      id: "r_person",
      workflow_name: "Weekly tidy",
      status: "completed",
      started_by: "person",
      started_at: "2026-12-11T09:00:00Z",
      finished_at: "2026-12-11T09:01:00Z",
      steps_json: steps,
      outputs_json: "{}",
      session_ids_json: "[]",
    },
  ],
};

async function pan(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
}

type Box = { name: string; left: number; right: number; top: number; bottom: number };

async function boxes(page: Page, selectors: Record<string, string>): Promise<Box[]> {
  return page.evaluate((sel) => {
    return Object.entries(sel).map(([name, css]) => {
      const el = document.querySelector<HTMLElement>(css);
      if (!el) return { name, left: -1, right: -1, top: -1, bottom: -1 };
      const r = el.getBoundingClientRect();
      return { name, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    });
  }, selectors);
}

function inside(found: Box[], width: number): void {
  for (const b of found) {
    expect(b.left, `${b.name} is on the page`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${b.name} inside the window`).toBeLessThanOrEqual(width + 1);
  }
}

async function shot(page: Page, name: string, found: Box[]): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(found, null, 1));
}

for (const { width, height } of SIZES) {
  test(`the bell's card for Claude desktop's workflow, and its run on Workflows, fit at ${width}×${height}`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(`page: ${e.message}`));
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(`console: ${m.text()}`);
    });
    await page.setViewportSize({ width, height });
    await page.route(`${DAEMON}/chat/approvals/pending**`, (route) => json(route, { approvals: [ASK] }));
    await page.route(`${DAEMON}/workflows/runs**`, (route) => json(route, RUNS));
    await page.goto("/workflows");

    // The run history: "From Claude desktop" under the app's run only.
    const from = page.getByTestId("run-from-app");
    await expect(from).toHaveText("From Claude desktop", { timeout: 120_000 });
    await expect(from).toHaveCount(1);
    await from.scrollIntoViewIfNeeded();
    expect(await pan(page), "Workflows pans sideways").toBeLessThanOrEqual(0);
    const row = await boxes(page, { "From Claude desktop": "[data-testid='run-from-app']" });
    inside(row, width);
    await shot(page, `workflows-run-${width}`, row);

    // The bell's card.
    await page.getByRole("button", { name: /notifications/i }).first().click();
    const card = page.locator("[data-testid='bell-agent-approval']");
    await expect(card).toBeVisible();
    await expect(card).toContainText("Claude desktop is asking permission");
    await expect(card.getByTestId("bell-door-line")).toHaveText(SENTENCE);
    await expect(card.getByTestId("bell-approval-line")).toContainText("Claude desktop waits 45 seconds for your answer");
    await expect(card.getByRole("button", { name: "Allow once" })).toBeVisible();
    await expect(card.getByRole("button", { name: "Deny" })).toBeVisible();
    await expect(card.getByTestId("bell-approval-stop-app")).toHaveText("Stop requests from Claude desktop");
    await expect(card.getByTestId("bell-door-open")).toHaveText(/^Open Workflows/);
    await expect(card.getByTestId("bell-door-open")).toHaveAttribute("href", "/workflows");
    expect(await pan(page), "the page pans sideways with the bell open").toBeLessThanOrEqual(0);
    const parts = await boxes(page, {
      card: "[data-testid='bell-agent-approval']",
      sentence: "[data-testid='bell-door-line']",
      waits: "[data-testid='bell-approval-line']",
      "Stop requests from Claude desktop": "[data-testid='bell-approval-stop-app']",
      "Open Workflows": "[data-testid='bell-door-open']",
    });
    const presses = await card.getByRole("button", { name: /^(Allow once|Deny)$/ }).evaluateAll((els) =>
      els.map((el) => {
        const r = el.getBoundingClientRect();
        return { name: el.textContent || "", left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      }),
    );
    expect(presses.map((p) => p.name.trim()).sort()).toEqual(["Allow once", "Deny"]);
    inside([...parts, ...presses], width);
    await shot(page, `bell-card-${width}`, [...parts, ...presses]);
    if (OUT) writeFileSync(join(OUT, `errors-${width}.json`), JSON.stringify(errors, null, 1));
    expect(errors.filter((e) => e.startsWith("page:")), "no page error").toEqual([]);
  });
}
