import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 46-b (review 5), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800: the look ahead's one sentence where the start is seen.
 *
 *  1. Chat › Code › Tonight: a task HELD for its account (its sentence, what
 *     happens with no answer, Start anyway and Wait for the reset) and a task
 *     that started on another account of its group.
 *  2. An agent's inbox (Agents › the builder): a queued task held for its
 *     account, with the same two presses.
 *  3. A Chat › Code session: the first message's line saying which account it
 *     starts on.
 *
 * The daemon's answers for those three are STUBBED in the browser
 * (`page.route`) with stand-in accounts (Account A, Account B); everything
 * else is the scratch daemon's own (a fresh home, the demo model). No real
 * account, usage or group is read.
 *
 * At each size: the page never pans sideways, and the sentence and each
 * press sit inside the window. `IJ_46B_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_46B_FIT_OUT || "";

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

const HELD_WORDS =
  "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). " +
  "Account A has 25% left (measured at 2:57 PM), so it will likely run out about halfway. It resets at 3:40 PM.";
const MOVED_WORDS =
  "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). " +
  "Account A has 25% left (measured at 2:57 PM). Starting on Account B.";
const RESET = "2030-01-01T20:40:00Z";
const HELD = { words: HELD_WORDS, held: true, moved: false, account: "acct-a", account_name: "Account A", resets_at: RESET };
const MOVED = { words: MOVED_WORDS, held: false, moved: true, account: "acct-a", account_name: "Account A", to: "acct-b", to_name: "Account B" };
const FOLDER = "C:\\stand-in\\a-folder-with-a-rather-long-name-for-the-website-and-its-documentation";

function nightTask(id: string, words: string, over: Record<string, unknown> = {}) {
  return {
    id, folder: FOLDER, words, provider: "", model: "", team: false, try_on: [], position: 1, state: "queued",
    thread_id: "", turn_id: "", branch: "", notes: [], created_at: "2030-01-01T15:00:00Z",
    updated_at: "2030-01-01T15:00:00Z", started_at: null, ended_at: null, ...over,
  };
}

const NIGHT = {
  tasks: [
    nightTask("n-held", "Update the README and the getting-started page so they match the new install steps", { forecast: HELD }),
    nightTask("n-moved", "Tidy the website's style sheets", { state: "running", started_at: "2030-01-01T15:01:00Z", forecast: MOVED }),
  ],
  window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
  limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
  emergency_stop: false,
};

const NO_ANSWER = "It starts by itself when a read shows room, or after Account A's reset at 3:40 PM unless a read then still finds it short.";

function assignment(id: string, over: Record<string, unknown> = {}) {
  return {
    id, project_id: null, assignee: "builder", task: "Write the summary of this week's changes for the team",
    title: "Write the summary of this week's changes for the team", priority: 0, status: "queued", source: "user",
    reason: "", payload: {}, idempotency_key: null, coalesced_count: 0, attempts: 0, failure_count: 0,
    blocked_reason: null, held_reason: `${HELD_WORDS} ${NO_ANSWER}`, depth: 0, session_id: null, last_error: null,
    created_at: "2030-01-01T15:00:00Z", claimed_at: null, started_at: null, finished_at: null,
    updated_at: "2030-01-01T15:00:00Z", forecast: HELD, ...over,
  };
}

const INBOX = {
  assignee: "builder",
  inbox: { queued: [assignment("a-held")], claimed: [], running: [], blocked: [], recent: [] },
  health: null,
};

const SESSION_WORDS =
  "This task needs about 40% of a 5-hour window (estimated from the last 3 replies in this folder). " +
  "Account A has 25% left (measured at 2:57 PM). Starting on Account B.";

const SESSIONS = {
  folders: [{ path: FOLDER, name: "a-folder-with-a-rather-long-name", is_project: false, project_id: null,
    sessions: [{ id: "s46b", title: "Write the report", updated_at: "2030-01-01T15:00:00", running: false, waiting: false, archived: false }] }],
  work_root: "",
};

const SESSION = {
  id: "s46b", title: "Write the report", updated_at: "2030-01-01T15:00:00", running: false, waiting: false,
  archived: false, folder: FOLDER, folder_name: "a-folder-with-a-rather-long-name", is_project: false, project_id: null,
  mode: "act", plan: null, setup: { provider: "claude-cli", account: "acct-b", account_name: "Account B" },
  messages: [
    { role: "user", content: "Write the report", turnId: "t1",
      forecast: { words: SESSION_WORDS, from: "acct-a", fromName: "Account A", to: "acct-b", toName: "Account B", group: "Work" } },
    { role: "assistant", content: "Finished the report.", turnId: "t1" },
  ],
  session_id: "build:s46b", queued: [], turn_id: "", account: null, account_vendor: "claude",
  account_limit: null, account_wait: null,
};

const ACCOUNTS = { claude: [], codex: [], iron_proxy: { enabled: true, running: true, needs_update: false, note: "" } };

type Fit = { scrollWidth: number; clientWidth: number; boxes: { sel: string; left: number; right: number; text: string }[] };

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        return { sel, left: Math.round(r.left), right: Math.round(r.right), text: (el.textContent || "").slice(0, 60) };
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

async function openCode(page: Page): Promise<void> {
  await page.goto("/chat");
  const tab = page.getByTestId("chat-view-code");
  await expect(tab).toBeVisible({ timeout: 90_000 });
  await tab.click();
  await expect(page.getByTestId("ij-harness-view")).toBeVisible({ timeout: 60_000 });
}

for (const size of SIZES) {
  test(`Tonight: a held task and a moved one fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.route(`${DAEMON}/build/night`, (route) => stub(route, NIGHT));
    await openCode(page);
    await page.getByTestId("harness-tonight").click();
    const line = page.getByTestId("tonight-forecast-n-held");
    await expect(line).toContainText("Account A has 25% left");
    await expect(page.getByTestId("tonight-forecast-n-moved")).toContainText("Starting on Account B.");
    await expect(page.getByTestId("tonight-start-anyway-n-held")).toBeVisible();
    await page.getByTestId("tonight-task-n-held").scrollIntoViewIfNeeded();
    const want = ["[data-testid='tonight-forecast-n-held']", "[data-testid='tonight-forecast-n-moved']",
      "[data-testid='tonight-start-anyway-n-held']", "[data-testid='tonight-wait-reset-n-held']"];
    const f = await fit(page, want);
    await keep(page, `tonight-${size.width}`, f);
    inside(f, `Tonight ${size.width}`, want);
  });

  test(`an agent's inbox: a held task fits at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.route(`${DAEMON}/agents/builder/inbox`, (route) => stub(route, INBOX));
    await page.goto("/agents?view=team&agent=builder");
    const held = page.getByTestId("inbox-held-a-held");
    await expect(held).toContainText("Account A has 25% left", { timeout: 90_000 });
    await held.scrollIntoViewIfNeeded();
    const want = ["[data-testid='inbox-held-a-held']", "[data-testid='inbox-start-anyway-a-held']",
      "[data-testid='inbox-wait-reset-a-held']"];
    await expect(page.getByTestId("inbox-wait-reset-a-held")).toBeVisible();
    const f = await fit(page, want);
    await keep(page, `inbox-${size.width}`, f);
    inside(f, `inbox ${size.width}`, want);
    // The presses wrap; they never squeeze the task's title to a few letters.
    const title = await page.locator("[data-testid='inbox-queued-a-held'] span[title]").first().boundingBox();
    expect(title?.width ?? 0, `inbox ${size.width}: the task's title stays readable`).toBeGreaterThanOrEqual(140);
  });

  test(`a coding session's first line fits at ${size.width} px`, async ({ page }) => {
    // Opened from the session list at a laptop's width, then looked at in
    // the size under test (at a phone's width the list is a sheet).
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.route(`${DAEMON}/build/sessions`, (route) => stub(route, SESSIONS));
    await page.route(`${DAEMON}/build/sessions/s46b`, (route) => stub(route, SESSION));
    await page.route(`${DAEMON}/build/accounts`, (route) => stub(route, ACCOUNTS));
    await openCode(page);
    await page.getByTestId("harness-session-row-s46b").click();
    await page.setViewportSize(size);
    const line = page.getByTestId("harness-forecast-line");
    await expect(line).toHaveText(SESSION_WORDS, { timeout: 30_000 });
    await line.scrollIntoViewIfNeeded();
    const want = ["[data-testid='harness-forecast-line']"];
    const f = await fit(page, want);
    await keep(page, `session-${size.width}`, f);
    inside(f, `session ${size.width}`, want);
  });
}
