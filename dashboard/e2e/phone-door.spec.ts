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
