import { spawn, type ChildProcess } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";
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
    if (process.platform === "win32") spawn("taskkill", ["/pid", String(daemon.pid), "/T", "/F"], { stdio: "ignore" });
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
