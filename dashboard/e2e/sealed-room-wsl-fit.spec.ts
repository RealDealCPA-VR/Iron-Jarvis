import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type APIRequestContext, type Page, type Route } from "@playwright/test";

/**
 * 29-d (R5.21): the sealed room on Windows with no Docker or Podman, LOOKED AT
 * in a real browser at 390 x 844 and 1280 x 800 (release check line 7).
 *
 * The daemon's reads are STUBBED in the browser with its own shape (no small
 * Linux is ever set up by this test):
 *
 *  - Settings › Agents & automation › More options › Night shift
 *    (`GET /build/night/room`, `night_room.view` + `room_wsl.setup_view`):
 *    "Set up the sealed room", its card (the download and where it comes
 *    from), a running setup's step, Windows' Linux layer off with Microsoft's
 *    page, and the ready line with its note;
 *  - a sealed Chat › Code session's Session tab in the small Linux: its
 *    headline, what it holds and that it has no page door.
 *
 * At each size the page never pans sideways and every line sits inside the
 * window (Settings) or the pane (the Session tab).
 * `IJ_29D_FIT_OUT=<folder>` keeps a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_29D_FIT_OUT || "";
const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

/** The daemon's own words (room_wsl.SETUP_WORDS, NOTE, NO_DOOR, STEPS). */
const CARD =
  "Set up the sealed room on this PC: Iron Jarvis downloads a small Linux (Alpine Linux 3.21, about 4 MB) and " +
  "the room's two programs, bubblewrap and git (about 10 MB), from Alpine Linux's own download site " +
  "(dl-cdn.alpinelinux.org), checks the small Linux against its published checksum, and keeps it in Windows' " +
  "own Linux layer under Iron Jarvis's own folder. It adds one small Linux to Windows' own list of Linux (its " +
  "name starts with IronJarvisRoom; Windows Terminal and File Explorer list it too). Iron Jarvis never removes " +
  "it: it stays until you remove it, also after Iron Jarvis is uninstalled, and the Handbook says how.";
const NOTE =
  "A small Linux of Iron Jarvis's own, in Windows' own Linux layer: each task's commands see only their own " +
  "copy of the folder and the small Linux's own programs (a shell and git), never your other files or " +
  "Windows programs, and have no network.";
const NO_DOOR =
  "It has no page door: in Iron Jarvis's own small Linux each command has a network of its own, so a page " +
  "served in it cannot be seen here.";
const PAGE = "https://learn.microsoft.com/windows/wsl/install";
const LONG = "a-folder-with-a-rather-long-name-for-the-shop-and-its-website-and-its-many-pages";

function roomView(setup: Record<string, unknown>, over: Record<string, unknown> = {}) {
  return {
    ready: false, engine: "", kind: "", note: "", on: true,
    reason: "The sealed room is not set up on this PC yet: press Set up the sealed room in Settings.",
    folders: [{ folder: `C:\\Users\\someone\\code\\${LONG}`, answer: "no", image: "", prepare: "", dep_paths: [], ports: [] }],
    setup: { offer: true, layer_off: false, page: PAGE, card: CARD, source: "x", state: "idle", step: "", words: "", ...setup },
    ...over,
  };
}

async function json(route: Route, body: unknown): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

async function shot(page: Page, name: string): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

async function pan(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

/** Every element under `root` that reaches past `box` (the window, or the
 *  pane), by its test id or tag. */
async function outside(page: Page, rootId: string, boxId: string | null): Promise<string[]> {
  return page.evaluate(
    ([r, b]) => {
      const root = document.querySelector(`[data-testid="${r}"]`);
      if (!root) return [`${r}: not on screen`];
      const box = b
        ? document.querySelector(`[data-testid="${b}"]`)!.getBoundingClientRect()
        : { left: 0, right: document.documentElement.clientWidth };
      const bad: string[] = [];
      for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) continue;
        if (rect.right > box.right + 1 || rect.left < box.left - 1) {
          const id = el.getAttribute("data-testid") || el.tagName.toLowerCase();
          bad.push(`${id}: ${Math.round(rect.left)}..${Math.round(rect.right)} outside ${Math.round(box.left)}..${Math.round(box.right)}`);
        }
      }
      return bad;
    },
    [rootId, boxId] as const,
  );
}

let work = "";

test.beforeAll(() => {
  work = mkdtempSync(join(tmpdir(), "ij-29d-fit-"));
});

test.afterAll(() => {
  try {
    if (work) rmSync(work, { recursive: true, force: true });
  } catch {
    /* the OS clears temp */
  }
});

async function newSession(request: APIRequestContext): Promise<string> {
  const a = await request.post(`${DAEMON}/build/sessions`, { data: { folder: work, branch: false } });
  expect(a.ok(), await a.text()).toBe(true);
  return ((await a.json()) as { id: string }).id;
}

async function fits(page: Page, name: string): Promise<void> {
  await page.getByTestId("sealed-room-line").scrollIntoViewIfNeeded();
  expect(await outside(page, "sealed-room-line", null)).toEqual([]);
  expect(await pan(page)).toBeLessThanOrEqual(0);
  await shot(page, name);
}

for (const size of SIZES) {
  test(`Settings › Night shift: the setup's card, its step and the layer-off line fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    let view: unknown = roomView({});
    await page.route(`${DAEMON}/build/night/room`, (route) => json(route, view));
    await page.goto("/settings?focus=night_sealed");
    await expect(page.getByTestId("sealed-room-setup")).toHaveText("Set up the sealed room", { timeout: 90_000 });
    await page.getByTestId("sealed-room-setup").click();
    await expect(page.getByTestId("sealed-room-setup-card")).toContainText("dl-cdn.alpinelinux.org");
    await expect(page.getByTestId("sealed-room-setup-yes")).toHaveText("Download and set up");
    await fits(page, `settings-setup-card-${size.width}`);

    view = roomView({ state: "running", step: "Putting it in Windows' own Linux layer" });
    await page.reload();
    await expect(page.getByTestId("sealed-room-setup-step")).toHaveText(
      "Setting up the sealed room: Putting it in Windows' own Linux layer…", { timeout: 90_000 },
    );
    await fits(page, `settings-setup-step-${size.width}`);

    view = roomView({ offer: false, layer_off: true }, { reason: "Windows' own Linux layer is off on this PC." });
    await page.reload();
    await expect(page.getByTestId("sealed-room-page")).toHaveAttribute("href", PAGE, { timeout: 90_000 });
    await expect(page.getByTestId("sealed-room-setup")).toHaveCount(0);
    await fits(page, `settings-layer-off-${size.width}`);

    view = roomView({ offer: false, state: "done", words: "The sealed room is ready: every check passed." },
                    { ready: true, engine: "Iron Jarvis's own small Linux", kind: "wsl", note: NOTE, reason: "" });
    await page.reload();
    await expect(page.getByTestId("sealed-room-status")).toHaveText(
      "Sealed room: ready (Iron Jarvis's own small Linux)", { timeout: 90_000 },
    );
    await expect(page.getByTestId("sealed-room-note")).toHaveText(NOTE);
    await expect(page.getByTestId("sealed-room-forget")).toHaveText("Use the sealed room");
    await fits(page, `settings-ready-${size.width}`);
  });

  test(`the Session tab: a sealed session in the small Linux fits at ${size.width} px`, async ({ page, request }) => {
    await page.setViewportSize(size);
    const id = await newSession(request);
    await page.route(`${DAEMON}/build/sessions/${id}/programs`, (route) =>
      json(route, {
        programs: [],
        others: 0,
        room: { on: true, state: "ready", why: "", kind: "wsl", image: "", copy: join(work, LONG), running: false,
                packages: [], door: [], ports: [] },
      }),
    );
    await page.goto(`/terminals?session=${id}`);
    await expect(page.getByTestId("harness-session")).toBeVisible({ timeout: 90_000 });
    const tab = page.getByTestId("harness-pane-tab-session");
    await tab.scrollIntoViewIfNeeded();
    await tab.click();
    const room = page.getByTestId("session-rail-room");
    await expect(room).toBeVisible({ timeout: 30_000 });
    await expect(room.locator("p").first()).toHaveText("Sealed room: ready (Iron Jarvis's own small Linux)");
    await expect(room).toContainText("no Windows programs");
    await expect(page.getByTestId("session-rail-room-no-door")).toHaveText(NO_DOOR);
    await room.scrollIntoViewIfNeeded();
    expect(await outside(page, "session-rail-room", "pane-session")).toEqual([]);
    expect(await pan(page)).toBeLessThanOrEqual(0);
    await shot(page, `session-tab-room-${size.width}`);
  });
}
