import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Request } from "@playwright/test";

/**
 * Next leaps 11-a ("Pair your phone and open the real app"), in a real
 * browser at 375 × 812 standing in for the phone:
 *
 *  1. The PC turns phone access on and shows a code (the daemon's own
 *     routes, with the install token, from this PC's side).
 *  2. The phone opens the door's own /pair page (no sideways pan), types the
 *     code and a name into the REAL form and presses Pair: the browser sends
 *     its own Origin, and it lands on /chat holding the cookie.
 *  3. The real chat page, through the door: no sideways pan, the composer is
 *     there, every request goes to the door (`<page origin>/api`), none to the
 *     daemon's own port and none carries a token; a message typed on the
 *     phone is answered by the demo model, streamed through the door.
 *  4. The PC switches the phone off: the phone's next request is refused,
 *     and the door's page says why.
 *
 * The phone's door runs in a daemon of its OWN (e2e/phone-door-daemon.py:
 * its own root and ports, its own token, no provider keys), where loopback
 * stands in for Tailscale and the door listens on 127.0.0.1 only. Its pages
 * come from the e2e dashboard (IJ_E2E_WEB_PORT). The browser reaches the
 * door by a Tailscale-shaped name mapped to 127.0.0.1, so the page's host is
 * not loopback and the dashboard knows it is on a phone (lib/phoneDoor.ts).
 */

const WEB = Number(process.env.IJ_E2E_WEB_PORT) || 8808;
const DAEMON = Number(process.env.IJ_E2E_PHONE_DAEMON_PORT) || 8817;
const DOOR = Number(process.env.IJ_E2E_PHONE_PORT) || 8819;
const NAME = "my-pc.tail-e2e.ts.net";
const PHONE = `http://${NAME}:${DOOR}`;
const PC = `http://127.0.0.1:${DAEMON}`;
/** A made-up install word for this run only (shaped like no real key). */
const INSTALL = "phone-e2e-install-word";
const HOME = join(__dirname, ".home-phone");

const SWITCHED_OFF = "This phone was switched off on your PC.";

let daemon: ChildProcess | null = null;

async function pc<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${PC}${path}`, {
    method,
    headers: { Authorization: `Bearer ${INSTALL}`, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${text}`);
  return JSON.parse(text) as T;
}

async function waitFor(what: string, check: () => Promise<boolean>, ms = 120_000): Promise<void> {
  const end = Date.now() + ms;
  for (;;) {
    try {
      if (await check()) return;
    } catch {
      /* not yet */
    }
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 500));
  }
}

async function noPan(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  test.setTimeout(240_000);
  rmSync(HOME, { recursive: true, force: true });
  mkdirSync(join(HOME, "no-opencode-config"), { recursive: true });
  const env: Record<string, string> = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (v === undefined) continue;
    // No provider or media key ever reaches a scratch daemon, and it never
    // shares the developer's own home.
    if (/(_API_KEY|_TOKEN|_SECRET)$/i.test(k) || k === "IRONJARVIS_HOME") continue;
    env[k] = v;
  }
  Object.assign(env, {
    IRONJARVIS_TOKEN: INSTALL,
    IJ_DASHBOARD_PORT: String(WEB),
    IRONJARVIS_PORT: String(DAEMON),
    DOCKER_HOST: "tcp://127.0.0.1:1",
    OLLAMA_HOST: "http://127.0.0.1:1",
    IRONJARVIS_OPENCODE_CONFIG_DIR: join(HOME, "no-opencode-config"),
    IRON_PROXY_DATA_DIR: join(HOME, "no-iron-proxy"),
  });
  daemon = spawn("uv", ["run", "--no-sync", "python", "e2e/phone-door-daemon.py", HOME, String(DAEMON)], {
    env: env as NodeJS.ProcessEnv,
    stdio: "ignore",
    shell: process.platform === "win32",
  });
  await waitFor("the phone's daemon", async () => (await fetch(`${PC}/health`)).ok, 180_000);
  // The dashboard's /chat is compiled once from the desk, so the door's
  // first proxied page is not a cold compile.
  await waitFor("the chat page", async () => (await fetch(`http://127.0.0.1:${WEB}/chat`)).ok, 240_000);
});

test.afterAll(async () => {
  if (daemon && daemon.pid) {
    // Waited for (spawnSync): a taskkill left running when the run ends can
    // leave the daemon's python behind, holding the next run's home.
    if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(daemon.pid), "/T", "/F"], { stdio: "ignore" });
    else daemon.kill("SIGTERM");
  }
  daemon = null;
});

test.use({
  viewport: { width: 375, height: 812 },
  launchOptions: { args: [`--host-resolver-rules=MAP ${NAME} 127.0.0.1`] },
});

test("a phone pairs through the real form, uses the real chat, and is switched off from the PC", async ({ page }) => {
  test.setTimeout(300_000);
  // 1. The PC turns phone access on and shows a code.
  await pc("PUT", "/settings/values", { values: { phone_access: true, phone_port: DOOR } });
  await waitFor("the phone's door", async () => (await pc<{ running: boolean }>("GET", "/phone")).running, 30_000);
  const shown = await pc<{ code: { shown: string } | null }>("POST", "/phone/code");
  const code = (shown.code?.shown || "").replace(/\s/g, "");
  expect(code).toMatch(/^\d{6}$/);

  const requests: Request[] = [];
  page.on("request", (r) => requests.push(r));

  // 2. The door's own page and the real form.
  await page.goto(`${PHONE}/pair`);
  await expect(page.getByRole("heading", { name: "Pair this phone with Iron Jarvis" })).toBeVisible();
  expect(await noPan(page)).toBeLessThanOrEqual(0);
  await page.locator("#code").fill(code);
  await page.locator("#name").fill("Pocket");
  await Promise.all([
    page.waitForURL(`${PHONE}/chat`, { timeout: 30_000 }),
    page.getByRole("button", { name: "Pair" }).click(),
  ]);
  const jar = (await page.context().cookies()).find((c) => c.name === "ij_phone");
  expect(jar?.httpOnly).toBe(true);
  expect(jar?.sameSite).toBe("Strict");

  // 3. The real chat page through the door.
  const box = page.getByRole("textbox", { name: "Message" });
  await expect(box).toBeVisible({ timeout: 120_000 });
  await page.waitForTimeout(800);
  expect(await noPan(page)).toBeLessThanOrEqual(0);
  await box.fill("Hello from the phone");
  await box.press("Enter");
  await expect(page.getByText("Hello from the phone").first()).toBeVisible();
  await expect(page.getByText(/This is the demo model/).first()).toBeVisible({ timeout: 120_000 });
  const apiCalls = requests.filter((r) => r.url().startsWith(`${PHONE}/api/`));
  expect(apiCalls.length).toBeGreaterThan(0);
  expect(requests.filter((r) => r.url().includes(`:${DAEMON}`)).map((r) => r.url())).toEqual([]);
  for (const r of requests) {
    expect(r.url()).not.toContain("token=");
    expect(r.url()).not.toContain(INSTALL);
    expect(Object.keys(r.headers()).map((k) => k.toLowerCase())).not.toContain("authorization");
  }

  // 4. Switched off on the PC: refused at the next request, and told why.
  const phones = await pc<{ phones: { id: string; name: string }[] }>("GET", "/phone");
  const mine = phones.phones.find((p) => p.name === "Pocket");
  expect(mine).toBeTruthy();
  await pc("POST", `/phone/devices/${mine!.id}/off`);
  const status = await page.evaluate(() => fetch("/api/health").then((r) => r.status));
  expect(status).toBe(401);
  await page.goto(`${PHONE}/`);
  await expect(page).toHaveURL(`${PHONE}/pair?why=off`);
  await expect(page.getByText(SWITCHED_OFF)).toBeVisible();
  expect(await noPan(page)).toBeLessThanOrEqual(0);
});

/**
 * Next leaps 11-b ("Watch and steer coding work from the phone"), in the
 * same real browser: a phone paired through the door opens Chat › Code on
 * last night (`/chat?view=code&night=…`, the address a notice links to) at
 * 375 px, 390 px and at desktop width. The night summary and the session's
 * git status are answered in the browser from the dashboard's own contract
 * fixture (this scratch daemon ran no night), so nothing reaches a
 * pull request (no GitHub here); the press itself through the door to the
 * daemon is tests/test_leap11b_phone_git_presses.py. The row's session is a
 * REAL coding session of this scratch daemon (a scratch repository, one
 * commit, made from the PC's side), so its Changes opens the real session
 * view. At each width: nothing runs past the screen sideways (the page, the
 * night's rows, the session view, its Changes pane), the night's row shows
 * its changed files and the press named on the phone, every button of the
 * row is inside the window, and Open a pull request posts to the door's own
 * `/api` with no token.
 */
const NIGHT_FIXTURE = JSON.parse(
  readFileSync(join(__dirname, "..", "__tests__", "fixtures", "last-night-v1399.json"), "utf-8").replace(/\r\n/g, "\n"),
);

/**
 * What is DRAWN past the screen or past its own box sideways, in and around
 * `selector`. Measured from what is shown: elements and lines of text, each
 * cut where a box that hides its overflow (a `truncate` line) or scrolls
 * cuts it, so a line cut to the screen on purpose and a faded tip (opacity
 * 0, shown on hover only) do not count. Then every box that holds
 * `selector` and could scroll sideways (a pane: the page's own width alone
 * misses it). jsdom has no layout; this is the real browser's.
 */
async function sidewaysOverflow(page: Page, selector: string): Promise<string[]> {
  return page.evaluate((sel) => {
    const root = document.querySelector(sel);
    if (!root) return [`${sel} is not on the page`];
    const out: string[] = [];
    const shown = (el: Element | null): boolean => {
      for (let e = el; e; e = e.parentElement) {
        const cs = getComputedStyle(e);
        if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) === 0) return false;
      }
      return true;
    };
    const cuts = (e: Element) => getComputedStyle(e).overflowX !== "visible";
    // The right edge of `right` once every box between `from` and the page
    // that cuts its overflow has cut it.
    const cutRight = (from: Element | null, right: number): number => {
      let r = right;
      for (let e = from; e; e = e.parentElement) if (cuts(e)) r = Math.min(r, e.getBoundingClientRect().right);
      return r;
    };
    const name = (el: Element, text: string) =>
      `${el.tagName.toLowerCase()}${el.getAttribute("data-testid") ? `[${el.getAttribute("data-testid")}]` : ""}: ${text.trim().slice(0, 60)}`;
    const width = window.innerWidth;
    // Lines of text.
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      if (!el || !(n.textContent || "").trim() || !shown(el)) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const r of Array.from(range.getClientRects())) {
        if (r.width === 0) continue;
        const right = cutRight(el, r.right);
        if (right > width + 1) out.push(`text past the screen (${Math.round(right)} > ${width}) in ${name(el, n.textContent || "")}`);
      }
    }
    // Elements (buttons, chips, rows).
    for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
      if (!shown(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const right = cutRight(el.parentElement, r.right);
      if (right > width + 1) out.push(`box past the screen (${Math.round(right)} > ${width}) ${name(el, el.textContent || "")}`);
      const ox = getComputedStyle(el).overflowX;
      if ((ox === "auto" || ox === "scroll") && el.scrollWidth > el.clientWidth + 1)
        out.push(`scrolls sideways ${el.scrollWidth} > ${el.clientWidth}: ${name(el, el.textContent || "")}`);
    }
    // Every box that holds it and could scroll sideways.
    for (let el: Element | null = root.parentElement; el; el = el.parentElement) {
      const ox = getComputedStyle(el).overflowX;
      const scrolls = ox === "auto" || ox === "scroll" || el === document.documentElement;
      if (scrolls && el.scrollWidth > el.clientWidth + 1) out.push(`scrolls sideways ${el.scrollWidth} > ${el.clientWidth}: ${name(el, "")}`);
    }
    return out;
  }, selector);
}

test("11-b: last night's coding work opens on the phone at 375 and 390 px and at desktop width", async ({ page }) => {
  test.setTimeout(300_000);
  // The first test switched its phone off: pair this browser again.
  const shown = await pc<{ code: { shown: string } | null }>("POST", "/phone/code");
  const code = (shown.code?.shown || "").replace(/\s/g, "");
  await page.goto(`${PHONE}/pair`);
  await page.locator("#code").fill(code);
  await page.locator("#name").fill("Pocket");
  await Promise.all([
    page.waitForURL(`${PHONE}/chat`, { timeout: 30_000 }),
    page.getByRole("button", { name: "Pair" }).click(),
  ]);

  // A real coding session: a scratch repository with one commit on its branch.
  const repo = join(HOME, "proj");
  mkdirSync(repo, { recursive: true });
  const g = (...args: string[]) => {
    const r = spawnSync("git", args, { cwd: repo, encoding: "utf-8" });
    if (r.status !== 0) throw new Error(`git ${args.join(" ")}: ${r.stderr}`);
  };
  g("init", "-q", "-b", "main");
  g("config", "user.email", "dev@example.com");
  g("config", "user.name", "Dev");
  writeFileSync(join(repo, "notes.md"), "# Notes\n");
  g("add", "-A");
  g("commit", "-q", "-m", "first");
  const made = await pc<{ id: string; git: { worktree: string; branch: string } }>("POST", "/build/sessions", {
    folder: repo,
    provider: "anthropic",
    model: "claude-sonnet-4-5",
  });
  const sid = made.id;
  writeFileSync(
    join(made.git.worktree, "notes.md"),
    "# Notes\n\nA very long line of release notes that keeps going without a break so a phone has to wrap it: " +
      "x".repeat(160) + "\n",
  );
  await pc("POST", `/build/sessions/${sid}/git/commit`, { message: "Write the release notes" });

  const nights = JSON.parse(JSON.stringify(NIGHT_FIXTURE));
  const row = nights.nights[0].rows.find((r: { id: string }) => r.id === "night_needs");
  row.session.pressed = ["Pushed, pressed on Pocket."];
  row.thread_id = sid;
  row.branch = made.git.branch;
  const posts: Request[] = [];
  await page.route("**/build/night/summaries", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(nights) }),
  );
  await page.route(`**/build/sessions/${sid}/git/pr`, (route) => {
    posts.push(route.request());
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ url: "https://github.com/acme/calc/pull/8", number: 8 }),
    });
  });

  for (const [width, height] of [[375, 812], [390, 844], [1280, 800]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto(`${PHONE}/chat?view=code&night=2026-10-26`);
    await expect(page.getByTestId("last-night")).toBeVisible({ timeout: 120_000 });
    const task = page.getByTestId("last-night-task-night_needs");
    await expect(task).toBeVisible();
    await page.waitForTimeout(500);
    const pan = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(pan, `sideways pan at ${width} px`).toBeLessThanOrEqual(0);
    expect(await sidewaysOverflow(page, '[data-testid="last-night"]'), `at ${width} px`).toEqual([]);
    await expect(page.getByTestId("last-night-facts-night_needs")).toContainText("2 files changed");
    await expect(page.getByTestId("last-night-pressed-night_needs")).toHaveText("Pushed, pressed on Pocket.");
    const box = await task.boundingBox();
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(width);
    const buttons = task.getByRole("button");
    for (let j = 0; j < (await buttons.count()); j++) {
      const b = await buttons.nth(j).boundingBox();
      expect(b?.x ?? -1).toBeGreaterThanOrEqual(0);
      expect((b?.x ?? 0) + (b?.width ?? 0)).toBeLessThanOrEqual(width);
    }
    const before = posts.length;
    await page.getByTestId("last-night-pr-night_needs").click();
    await expect(page.getByTestId("last-night-said-night_needs")).toHaveText(
      "Opened a pull request: https://github.com/acme/calc/pull/8",
    );
    expect(posts.length).toBe(before + 1);
    const sent = posts[posts.length - 1];
    expect(sent.method()).toBe("POST");
    expect(sent.url()).toBe(`${PHONE}/api/build/sessions/${sid}/git/pr`);
    expect(Object.keys(sent.headers()).map((k) => k.toLowerCase())).not.toContain("authorization");
    expect(JSON.parse(sent.postData() || "{}").title).toBe("Write the release notes");
    // Changes opens the task's real session on its Changes pane.
    await page.getByTestId("last-night-changes-night_needs").click();
    await expect(page.getByTestId("harness-session")).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("pane-changes").first()).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText("notes.md").first()).toBeVisible({ timeout: 60_000 });
    await page.waitForTimeout(500);
    const pan2 = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(pan2, `sideways pan on the session at ${width} px`).toBeLessThanOrEqual(0);
    expect(await sidewaysOverflow(page, '[data-testid="harness-session"]'), `session at ${width} px`).toEqual([]);
    expect(await sidewaysOverflow(page, '[data-testid="pane-changes"]'), `Changes at ${width} px`).toEqual([]);
  }
});

/**
 * Next leaps 11-c ("On the home screen, with alerts that open the right
 * page"), LOOKED AT in the same real browser at 390 × 844 and 1280 × 800:
 *
 *  1. On the paired phone, through the door: an approval alert's link
 *     (`/chat?card=<id>`) opens the bell by itself with THAT card marked
 *     (`data-linked`) and in view, the address drops `card`, and nothing
 *     runs past the screen sideways; a card no longer waiting says so.
 *     The waiting cards are answered in the browser (`page.route` on the
 *     door's own `/api/chat/approvals/pending`), the rest is the real door
 *     and the real chat page.
 *  2. On the PC, Settings › Connections › Your phone in each secure-address
 *     state (GET /phone and GET /phone/secure answered in the browser; no
 *     Tailscale here): the offer, the ask, the address in use and Stop's
 *     "Stop it?", and an address left at the door's old port with its Stop.
 *     A long name wraps; nothing runs past the screen sideways, every press
 *     is inside the window, and nothing is posted.
 * `IJ_11C_OUT=<folder>` writes a screenshot per case.
 */
const DESK_API = Number(process.env.IJ_E2E_DAEMON_PORT) || 8807;
const OUT_11C = process.env.IJ_11C_OUT || "";
const LONG = "a-rather-long-computer-name-for-the-phone.tail-abcdef123456.ts.net";

async function shot(page: Page, name: string): Promise<void> {
  if (!OUT_11C) return;
  mkdirSync(OUT_11C, { recursive: true });
  await page.screenshot({ path: join(OUT_11C, `${name}.png`), fullPage: false });
}

async function insideWindow(page: Page, selector: string, what: string): Promise<void> {
  const boxes = await page.evaluate((sel) => {
    return Array.from(document.querySelectorAll(sel)).map((el) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width };
    });
  }, selector);
  expect(boxes.length, `${what}: ${selector} is on the page`).toBeGreaterThan(0);
  const width = await page.evaluate(() => document.documentElement.clientWidth);
  for (const b of boxes) {
    expect(b.left, `${what}: ${selector} left`).toBeGreaterThanOrEqual(-0.5);
    expect(b.right, `${what}: ${selector} right`).toBeLessThanOrEqual(width + 0.5);
  }
}

async function noSidewaysPan(page: Page, what: string): Promise<void> {
  const pan = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(pan, `${what}: sideways pan`).toBeLessThanOrEqual(0);
}

test("11-c: an alert's card link opens the bell on that card on the phone, at 390 px and at desktop width", async ({ page }) => {
  test.setTimeout(300_000);
  await pc("PUT", "/settings/values", { values: { phone_access: true, phone_port: DOOR } });
  await waitFor("the phone's door", async () => (await pc<{ running: boolean }>("GET", "/phone")).running, 30_000);
  const shown = await pc<{ code: { shown: string } | null }>("POST", "/phone/code");
  const code = (shown.code?.shown || "").replace(/\s/g, "");
  await page.goto(`${PHONE}/pair`);
  await page.locator("#code").fill(code);
  await page.locator("#name").fill("Pocket");
  await Promise.all([
    page.waitForURL(`${PHONE}/chat`, { timeout: 30_000 }),
    page.getByRole("button", { name: "Pair" }).click(),
  ]);

  const now = new Date().toISOString();
  const row = (id: string, task: string) => ({
    id,
    tool: "write_file",
    session_id: `run_${id}`,
    requested_at: now,
    timeout_s: 600,
    task,
    reversible: true,
  });
  const asks = [
    row("apr_e2e_1", "Write the weekly summary into notes/summary.md"),
    row("apr_e2e_2", "Save the cleaned list of addresses as a new file in the project folder, next to the old one"),
  ];
  await page.route("**/api/chat/approvals/pending*", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ approvals: asks }) }),
  );

  for (const [width, height] of [[390, 844], [1280, 800]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto(`${PHONE}/chat?card=apr_e2e_2`);
    const linked = page.locator('[data-testid="bell-agent-approval"][data-ask-id="apr_e2e_2"]');
    await expect(linked).toBeVisible({ timeout: 120_000 });
    await expect(linked).toHaveAttribute("data-linked", "true");
    await expect(page.locator('[data-testid="bell-agent-approval"][data-ask-id="apr_e2e_1"]')).not.toHaveAttribute(
      "data-linked",
      "true",
    );
    // The address dropped `card` (a reload does not open it again).
    await expect.poll(() => new URL(page.url()).search, { timeout: 10_000 }).not.toContain("card=");
    expect(new URL(page.url()).pathname).toBe("/chat");
    await page.waitForTimeout(500);
    // In view: the marked row is inside the window, top to bottom.
    const box = await linked.boundingBox();
    expect(box, `the linked row at ${width} px`).toBeTruthy();
    expect(box!.y, `linked row top at ${width} px`).toBeGreaterThanOrEqual(0);
    expect(box!.y + box!.height, `linked row bottom at ${width} px`).toBeLessThanOrEqual(height);
    await noSidewaysPan(page, `the bell at ${width} px`);
    await insideWindow(page, '[data-testid="bell-dropdown"]', `the bell at ${width} px`);
    expect(await sidewaysOverflow(page, '[data-testid="bell-dropdown"]'), `the bell at ${width} px`).toEqual([]);
    // The panel is solid (the chat page does not show through it) and on top:
    // what is drawn at the middle of each of its parts is the panel's own.
    const bg = await page.getByTestId("bell-panel").evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(bg, `the bell's panel colour at ${width} px`).toMatch(/^rgb\(\d+, \d+, \d+\)$/);
    const onTop = await page.evaluate(() => {
      const panel = document.querySelector('[data-testid="bell-panel"]');
      const parts = Array.from(document.querySelectorAll('[data-testid="bell-panel"] header, [data-ask-id] button'));
      const box = panel ? panel.getBoundingClientRect() : null;
      return parts
        .map((el) => {
          const r = el.getBoundingClientRect();
          const x = r.left + r.width / 2;
          const y = r.top + r.height / 2;
          const hit = document.elementFromPoint(x, y);
          // Only a part whose middle is inside the panel and the window (a
          // row scrolled out of the list is the list's business).
          const shown = !!box && x > box.left && x < box.right && y > box.top && y < box.bottom && y > 0 && y < window.innerHeight;
          return { part: (el.textContent || "").trim().slice(0, 30), ours: !!hit && !!panel && panel.contains(hit), shown };
        })
        .filter((x) => x.shown);
    });
    expect(onTop.length, `parts of the bell measured at ${width} px`).toBeGreaterThan(2);
    expect(onTop.filter((x) => !x.ours), `parts of the bell drawn under something at ${width} px`).toEqual([]);
    // Its answers are inside the window too.
    const buttons = linked.getByRole("button");
    expect(await buttons.count()).toBeGreaterThan(0);
    for (let j = 0; j < (await buttons.count()); j++) {
      const b = await buttons.nth(j).boundingBox();
      expect(b?.x ?? -1, `an answer on the card at ${width} px`).toBeGreaterThanOrEqual(0);
      expect((b?.x ?? 0) + (b?.width ?? 0), `an answer on the card at ${width} px`).toBeLessThanOrEqual(width);
    }
    await shot(page, `card-link-${width}`);

    // A card no longer waiting says so, in words, inside the window.
    await page.goto(`${PHONE}/chat?card=apr_gone_1`);
    const gone = page.getByTestId("bell-card-gone");
    await expect(gone).toBeVisible({ timeout: 120_000 });
    await expect(gone).toHaveText(
      "That card is no longer waiting: it was answered here or elsewhere, or its time ran out.",
    );
    await page.waitForTimeout(300);
    await noSidewaysPan(page, `the gone line at ${width} px`);
    expect(await sidewaysOverflow(page, '[data-testid="bell-dropdown"]'), `the gone line at ${width} px`).toEqual([]);
    await shot(page, `card-gone-${width}`);
  }
});

test("11-c: Your phone's secure address, in each state, at 390 px and at desktop width", async ({ page }) => {
  test.setTimeout(300_000);
  const desk = `http://127.0.0.1:${WEB}`;
  const PCIP = "100.100.1.1";
  const ask =
    `Use a secure address? Tailscale gives the door for your phone the address https://${LONG}, which works on ` +
    `your Tailscale network only. Your PC's name (${LONG}) then appears in public certificate records, where ` +
    "anyone can read it. Alerts then link to the new address, so add each phone again there.";
  const base = {
    on: true,
    running: true,
    port: 8789,
    error: "",
    addresses: [PCIP],
    pair_urls: [`http://${PCIP}:8789/pair`],
    secure_address: "",
    code: null,
    phones: [],
    tailscale: true,
    words: "",
  };
  const inUse = { ...base, secure_address: `https://${LONG}`, addresses: [LONG], pair_urls: [`https://${LONG}/pair`] };
  const offer = { program: true, running: true, name: LONG, https: true, serving: false, taken: false, address: "", words: "", ask, stale: false };
  const states: { name: string; phone: unknown; secure: unknown }[] = [
    { name: "offer", phone: base, secure: offer },
    { name: "in-use", phone: inUse, secure: { ...offer, address: `https://${LONG}`, serving: true } },
    {
      name: "old-port",
      phone: base,
      secure: {
        ...offer,
        stale: true,
        words:
          "The secure address still leads to the door for your phone at its old port, so phones cannot use it. " +
          "Press Stop using the secure address, then Use a secure address again.",
      },
    },
  ];
  const posts: string[] = [];
  let current = states[0];
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.route(
    (url) => url.port === String(DESK_API) && (url.pathname === "/phone" || url.pathname === "/phone/secure"),
    (route) => {
      if (route.request().method() !== "GET") {
        posts.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
        return route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "no" }) });
      }
      const path = new URL(route.request().url()).pathname;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(path === "/phone" ? current.phone : current.secure),
      });
    },
  );

  for (const [width, height] of [[390, 844], [1280, 800]] as const) {
    await page.setViewportSize({ width, height });
    for (const state of states) {
      current = state;
      await page.goto(`${desk}/settings?section=connections-phone`);
      const card = page.getByTestId("your-phone");
      await expect(card).toBeVisible({ timeout: 180_000 });
      const what = `${state.name} at ${width} px`;
      if (state.name === "offer") {
        const use = page.getByTestId("phone-secure-use");
        await expect(use).toBeVisible({ timeout: 60_000 });
        await use.scrollIntoViewIfNeeded();
        await page.waitForTimeout(300);
        await noSidewaysPan(page, what);
        await insideWindow(page, '[data-testid="phone-secure-offer"]', what);
        expect(await sidewaysOverflow(page, '[data-testid="your-phone"]'), what).toEqual([]);
        await shot(page, `secure-offer-${width}`);
        // The ask: shown first, nothing posted.
        await use.click();
        const asking = page.getByTestId("phone-secure-ask");
        await expect(asking).toBeVisible();
        await expect(asking).toContainText(`https://${LONG}`);
        await asking.scrollIntoViewIfNeeded();
        await page.waitForTimeout(300);
        await noSidewaysPan(page, `the ask at ${width} px`);
        await insideWindow(page, '[data-testid="phone-secure-ask"]', `the ask at ${width} px`);
        await insideWindow(page, '[data-testid="phone-secure-yes"]', `the ask at ${width} px`);
        await insideWindow(page, '[data-testid="phone-secure-no"]', `the ask at ${width} px`);
        expect(await sidewaysOverflow(page, '[data-testid="your-phone"]'), `the ask at ${width} px`).toEqual([]);
        await shot(page, `secure-ask-${width}`);
      } else {
        const rowId = state.name === "in-use" ? "phone-secure" : "phone-secure-stale";
        const stopId = state.name === "in-use" ? "phone-secure-stop" : "phone-secure-stale-stop";
        const row = page.getByTestId(rowId);
        await expect(row).toBeVisible({ timeout: 60_000 });
        await row.scrollIntoViewIfNeeded();
        await page.waitForTimeout(300);
        await noSidewaysPan(page, what);
        await insideWindow(page, `[data-testid="${rowId}"]`, what);
        await insideWindow(page, `[data-testid="${stopId}"]`, what);
        expect(await sidewaysOverflow(page, '[data-testid="your-phone"]'), what).toEqual([]);
        await expect(page.getByTestId("phone-secure-use")).toHaveCount(0);
        await shot(page, `secure-${state.name}-${width}`);
        // Stop asks once: its "Stop it?" is inside the window, nothing posted.
        await page.getByTestId(stopId).click();
        await expect(page.getByTestId(stopId)).toContainText("Stop it?");
        await page.waitForTimeout(300);
        await noSidewaysPan(page, `Stop it? (${what})`);
        await insideWindow(page, `[data-testid="${stopId}"]`, `Stop it? (${what})`);
        expect(await sidewaysOverflow(page, '[data-testid="your-phone"]'), `Stop it? (${what})`).toEqual([]);
        await shot(page, `secure-${state.name}-stop-${width}`);
      }
    }
  }
  expect(posts).toEqual([]);
  expect(errors).toEqual([]);
});
