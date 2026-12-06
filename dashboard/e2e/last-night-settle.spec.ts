import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * 25-b (R4.11) — Last night › SETTLE IT in a real browser, at 390 px and at
 * desktop width (line 7 of "The check before each release ships").
 *
 * The scratch daemon (a FRESH home) has run no night, so the night's summary,
 * its merge preview and the settle routes are answered here, in the daemon's
 * own shapes (the same as `__tests__/last-night-settle.test.tsx`); nothing
 * reaches a repository. Three states of the clashing row:
 *
 *  1. idle: the clash line and a quiet "Settle it" under it;
 *  2. running: the press sends the preview's settle id; the row says what it
 *     is settling and offers no second press;
 *  3. put back: the row says why (a long trash folder in the words wraps),
 *     and offers Settle it again.
 *
 * Each state: nothing pans sideways, the row, its press and its words are
 * inside the window. `IJ_SETTLE_OUT=<folder>` writes a screenshot per state.
 */

test.describe.configure({ mode: "serial" });

const NIGHT = "2026-11-21";
const SID = "st_0123456789abcdef0123";
const OUT = process.env.IJ_SETTLE_OUT || "";

function row(id: string, title: string) {
  return {
    id, thread_id: `bs_${id}`, title, folder: "D:\\code\\shop", folder_name: "shop", branch: `ij/${id}`, state: "done",
    tests: "passed", files: 1, session: { exists: true, has_branch: true, merged: false, merged_into: "" },
  };
}

const ROWS = [row("night_a", "Add CSV export"), row("night_b", "Rename the cart and every place that names it")];

function summaries() {
  return {
    nights: [
      {
        night: NIGHT,
        label: "Saturday, November 21",
        rows: ROWS,
        counts: { failed: 0, needs_you: 0, running: 0, done: 2, stopped: 0 },
        words: { title: "Last night: 2 done", body: "" },
        land: {
          folders: [
            {
              folder: "D:\\code\\shop", folder_key: "d:\\code\\shop", folder_name: "shop", green: 2, total: 2,
              words: "2 of 2 passed their tests.", button: "Merge all 2",
            },
          ],
          green: 2,
          total: 2,
          merges: [],
        },
      },
    ],
    keep: 14,
  };
}

const FILES = ["src/cart.ts", "src/checkout/summary.ts"];

function step(taskId: string, title: string, clash: boolean) {
  return {
    task_id: taskId, thread_id: `bs_${taskId}`, title, branch: `ij/${taskId}`, ready: !clash,
    commits: [{ sha: "1a2b3c4", subject: title }], commit_count: 1,
    files: FILES.map((path) => ({ path, status: "modified", added: 5, removed: 5 })),
    file_count: 2, added: 10, removed: 10,
    clash: clash ? FILES : [],
    clash_words: clash ? `Merging would clash in ${FILES.join(" and ")}.` : "",
    settle_id: clash ? SID : "",
  };
}

const RUNNING = {
  id: "settle_1", night: NIGHT, task_id: "night_b", thread_id: "bs_night_b", title: ROWS[1].title,
  base: "main", branch: "ij/night_b", state: "running", files: FILES,
  words: `Settling the clash with main: 2 files (${FILES.join(", ")}).`,
};

const PUT_BACK = {
  ...RUNNING,
  state: "put_back",
  words:
    "Not settled: 2 tests failed after settling it. Its branch is back as it was. The files changed in its copy are " +
    "kept in the trash: C:\\Users\\someone\\AppData\\Roaming\\Iron Jarvis\\.ironjarvis\\trash\\20261121-071512\\settle-night_b",
};

type Kind = "clash" | "running" | "put_back";

function preview(kind: Kind) {
  const clash = kind !== "running";
  const steps = [step("night_a", "Add CSV export", false)];
  if (clash) steps.push(step("night_b", ROWS[1].title, true));
  const settles: Record<string, unknown> = {};
  if (kind === "running") settles.night_b = RUNNING;
  if (kind === "put_back") settles.night_b = PUT_BACK;
  return {
    night: NIGHT,
    emergency_stop: false,
    merges: [],
    landings: [
      {
        id: "lp_0123456789abcdef0123", folder: "D:\\code\\shop", folder_key: "d:\\code\\shop", folder_name: "shop",
        base: "main", into: "main in D:\\code\\shop", command: "npm test",
        command_words: "Tests run after each: `npm test`",
        ready: 1, green: 2, total: 2, blocked: "",
        words: "2 of 2 passed their tests.", button: "Merge it",
        steps,
        left: kind === "running"
          ? [{ task_id: "night_b", title: ROWS[1].title, why: "Iron Jarvis is settling its clash with main." }]
          : [],
        merged: [],
        settles,
      },
    ],
  };
}

/** The stand-in daemon: the preview follows ``state.kind``; the press moves it
 *  to running; the record answers running until ``state.end`` is set. */
async function answer(page: Page, state: { kind: Kind; end: boolean; posts: string[] }) {
  const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/build/night/summaries", (route) => route.fulfill(json(summaries())));
  await page.route(`**/build/night/summaries/${NIGHT}/land`, (route) => route.fulfill(json(preview(state.kind))));
  await page.route(`**/build/night/summaries/${NIGHT}/settle`, async (route) => {
    state.posts.push(route.request().postData() ?? "");
    state.kind = "running";
    await route.fulfill(json({ settle: RUNNING }, 202));
  });
  await page.route("**/build/night/settle/settle_1", async (route) => {
    if (state.end) state.kind = "put_back";
    await route.fulfill(json(state.end ? PUT_BACK : RUNNING));
  });
}

async function shot(page: Page, name: string) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: true });
}

async function inside(page: Page, width: number, testIds: string[]) {
  const pan = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(pan).toBeLessThanOrEqual(0);
  for (const id of testIds) {
    const box = await page.getByTestId(id).boundingBox();
    expect(box, id).not.toBeNull();
    expect(box?.x ?? -1, id).toBeGreaterThanOrEqual(0);
    expect((box?.x ?? 0) + (box?.width ?? 0), id).toBeLessThanOrEqual(width);
  }
}

for (const [label, width, height] of [["390", 390, 844], ["desktop", 1280, 900]] as const) {
  test(`${label}: Settle it idle, running and put back, all inside the window`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const state = { kind: "clash" as Kind, end: false, posts: [] as string[] };
    await answer(page, state);
    await page.goto(`/terminals?night=${NIGHT}`);
    await expect(page.getByTestId("last-night")).toBeVisible({ timeout: 90_000 });

    // 1. idle: the clash line, and Settle it under it.
    const press = page.getByTestId("settle-it-night_b");
    await expect(press).toBeVisible({ timeout: 60_000 });
    await press.scrollIntoViewIfNeeded();
    await inside(page, width, ["last-night-task-night_b", "settle-night_b", "settle-it-night_b"]);
    await shot(page, `${label}-1-idle`);

    // 2. running: the press sends the preview's id; the row says what it settles.
    await press.click();
    await expect(page.getByTestId("last-night-task-night_b")).toContainText("Settling the clash with main: 2 files");
    expect(state.posts).toEqual([JSON.stringify({ task_id: "night_b", settle_id: SID })]);
    await expect(page.getByTestId("settle-it-night_b")).toHaveCount(0);
    await inside(page, width, ["last-night-task-night_b", "settle-running-night_b"]);
    await shot(page, `${label}-2-running`);

    // 3. put back: why, the long trash folder wrapped, and Settle it again.
    state.end = true;
    await expect(page.getByTestId("settle-result-night_b")).toContainText("2 tests failed after settling it", {
      timeout: 60_000,
    });
    await expect(page.getByTestId("settle-it-night_b")).toBeVisible();
    await page.getByTestId("settle-result-night_b").scrollIntoViewIfNeeded();
    await inside(page, width, ["last-night-task-night_b", "settle-night_b", "settle-it-night_b", "settle-result-night_b"]);
    await shot(page, `${label}-3-put-back`);
  });
}
