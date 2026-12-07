import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 23-c (review 5), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800: the council in a Build › Code session.
 *
 *  1. The council's card in the session's conversation (a council that
 *     ended: its attempts, Keep and Discard all).
 *  2. "Ask the council…" from the session's ⋯ menu: the box, the Council…
 *     chip with two coding tools picked, then the start card.
 *
 * The Code view's own routes (`/build/app/…`, the council's plan and card
 * included) are STUBBED in the browser with the shapes the real daemon
 * answers; nothing starts a coding tool, and Start is never pressed.
 * Everything else is the scratch daemon's own (a fresh home, the demo model).
 *
 * At each size: the page never pans sideways, and the card, each seat and
 * each press sit inside the window. `IJ_23C_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_23C_FIT_OUT || "";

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

const tool = (id: string, label: string) => ({
  id,
  label,
  installed: true,
  signed_in: true,
  modes: [{ id: "auto", label: "Auto", dangerous: false, about: "Edits files and runs commands in its folder." }],
  hidden_modes: [],
  models: [{ id: "", label: `${label}'s default` }],
  efforts: [],
  accounts: [],
});
const TOOLS = { harnesses: [tool("codex", "Codex"), tool("claude-code", "Claude Code")] };

const FOLDER = "C:\\stand-in\\a-folder-with-a-rather-long-name-for-the-shop-and-its-website";
const SESSION = {
  id: "app_council",
  harness: "codex",
  folder: FOLDER,
  title: "Add a rate limit to the login route of the shop",
  account: "",
  model: "",
  effort: "",
  mode: "auto",
  harness_session_id: "h1",
  created_at: "2030-01-01T09:00:00Z",
  updated_at: "2030-01-01T09:00:00Z",
  archived_at: null,
  last_error: "",
  running: false,
  process: true,
  waiting: false,
  background: 0,
  background_helpers: 0,
  self_reply: false,
};

const TASK = "add a rate limit to the login route of the shop, with a test for the limit";
const EVENTS = [
  { type: "user", text: TASK, turn: "t1", at: "2030-01-01T09:00:00Z" },
  { type: "text_done", item: "m1:0", text: "Added the limiter and its test.", turn: "t1", at: "2030-01-01T09:00:05Z" },
  { type: "done", stop: "completed", turn: "t1", at: "2030-01-01T09:00:06Z" },
  { type: "council", thread: "chat_host1", turn: "bt_1", task: TASK, at: "2030-01-01T09:05:00Z" },
];

const PLAN = {
  plan_id: "plan_fit",
  title: "The council",
  task: TASK,
  lead:
    "The council will do this task 2 times: Codex on your plan (12% of this window used) and Claude Code on your " +
    "plan (40% of this window used).",
  seats: [
    { key: "tool:codex", label: "Codex", kind: "tool", where: "cloud", where_words: "cloud", cost: "plan",
      cost_words: "your plan", percent: 12 },
    { key: "tool:claude-code", label: "Claude Code", kind: "tool", where: "cloud", where_words: "cloud", cost: "plan",
      cost_words: "your plan", percent: 40 },
  ],
  usage_line: "About twice the usage of one reply.",
  check: {
    state: "run",
    command: "pytest -q tests/test_login_rate_limit.py",
    words: "Every attempt is checked the same way: Iron Jarvis runs `pytest -q tests/test_login_rate_limit.py` in its copy.",
  },
  handoff_words: "Codex and Claude Code are given a summary of this session so far.",
};

const GIT = (name: string) => ({
  repo: FOLDER, main: FOLDER, checkout: FOLDER, worktree: `${FOLDER}.ij-worktrees\\${name}`, branch: `ij/${name}`,
  base: "main", base_commit: "abc123", name,
});
const CARD = {
  task: TASK, base: "main", base_commit: "abc123", adopt: false, council: true, in_folder: true,
  check: "pytest -q tests/test_login_rate_limit.py",
  items: [
    { id: "try1", kind: "tool", tool: "codex", session: "app_9", label: "Codex", provider: "codex-cli", model: "",
      cost: "plan", state: "done", why: "finished", words: "Finished", files: ["shop/login.py", "tests/test_login_rate_limit.py"],
      ms: 40_000, usage: { input_tokens: 120, output_tokens: 30 }, git: GIT("try-codex"),
      proof: { tests: "passed", ran: 6, passed: 6, command: "pytest -q tests/test_login_rate_limit.py" } },
    { id: "try2", kind: "tool", tool: "claude-code", session: "app_10", label: "Claude Code", provider: "claude-cli",
      model: "", cost: "plan", state: "done", why: "finished", words: "Finished", files: ["shop/login.py"], ms: 52_000,
      usage: { input_tokens: 90, output_tokens: 20 }, git: GIT("try-claude"),
      proof: { tests: "failed", ran: 6, passed: 4, command: "pytest -q tests/test_login_rate_limit.py" } },
  ],
};

async function stubCode(page: Page): Promise<void> {
  await page.route(`${DAEMON}/build/app/harnesses`, (r) => json(r, TOOLS));
  await page.route(
    (url) => url.href.startsWith(`${DAEMON}/build/app/sessions`),
    (r) => {
      const path = new URL(r.request().url()).pathname;
      if (path === "/build/app/sessions") return json(r, { sessions: [SESSION] });
      if (path.endsWith("/commands")) return json(r, { commands: [] });
      if (path.endsWith("/changes")) return json(r, { source: "none", words: "", changes: [], files: 0 });
      if (path.endsWith("/usage")) return json(r, { harness: "codex", account: null, seen: null, totals: null, context: null });
      if (path.endsWith("/overview")) return json(r, { folder: FOLDER, folder_exists: true, on_share: false });
      if (path.endsWith("/council/plan")) return json(r, PLAN);
      if (path.endsWith("/council")) {
        return json(r, { thread: "chat_host1", turn: "bt_1", running: false, card: CARD, archived: false, attempts: [], reviewing: null });
      }
      return json(r, { session: SESSION, events: EVENTS, running: null, turn_id: null, pending: [] });
    },
  );
}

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

async function open(page: Page): Promise<void> {
  await stubCode(page);
  await page.goto(`/terminals?view=code&code=${SESSION.id}`);
  await expect(page.getByTestId("code-box")).toBeVisible({ timeout: 90_000 });
}

for (const size of SIZES) {
  test(`the council's card in a Build › Code conversation fits at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await open(page);
    const council = page.getByTestId("code-council");
    await expect(council.getByTestId("attempts-card")).toBeVisible({ timeout: 30_000 });
    await expect(council.getByTestId("attempt-keep").first()).toBeVisible();
    await council.scrollIntoViewIfNeeded();
    const want = ["[data-testid='code-council']", "[data-testid='attempts-card']", "[data-testid='attempt-column']",
      "[data-testid='attempt-keep']"];
    const f = await fit(page, want);
    await keep(page, `council-card-${size.width}`, f);
    inside(f, `council card ${size.width}`, want);
  });

  test(`Ask the council… and its start card fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await open(page);
    await page.getByTestId("code-session-more").click();
    await page.getByTestId("code-ask-council").click();
    const box = page.getByTestId("code-council-ask");
    await expect(box).toBeVisible();
    await box.scrollIntoViewIfNeeded();
    const asked = ["[data-testid='code-council-ask']", "[data-testid='code-council-task']",
      "[data-testid='code-council-show']"];
    const f1 = await fit(page, asked);
    await keep(page, `ask-box-${size.width}`, f1);
    inside(f1, `ask box ${size.width}`, asked);

    // The Council… chip: two coding tools.
    await box.getByTestId("harness-try-on").click();
    for (const id of ["codex", "claude-code"]) {
      await page.locator(`[data-testid='council-tool'][data-tool='${id}'] input`).check();
    }
    await page.getByTestId("harness-try-on-done").click();
    await box.getByTestId("code-council-show").click();
    const card = page.getByTestId("council-start-card");
    await expect(card).toBeVisible({ timeout: 30_000 });
    await expect(card.getByTestId("council-seat")).toHaveCount(2);
    await card.scrollIntoViewIfNeeded();
    const want = ["[data-testid='council-start-card']", "[data-testid='council-seat']", "[data-testid='council-check']",
      "[data-testid='council-start']"];
    const f2 = await fit(page, want);
    await keep(page, `start-card-${size.width}`, f2);
    inside(f2, `start card ${size.width}`, want);
  });
}
