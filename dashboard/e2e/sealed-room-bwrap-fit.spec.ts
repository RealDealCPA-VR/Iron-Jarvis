import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type APIRequestContext, type Page, type Route } from "@playwright/test";

/**
 * 29-c (R5.20): the sealed room bubblewrap makes, LOOKED AT in a real browser
 * at 390 × 844 and 1280 × 800 (review of 29-c, release check line 7).
 *
 * Two screens change with it, and both are read from the daemon, so each read
 * is STUBBED in the browser with the daemon's own shape (this PC has no
 * bubblewrap):
 *
 *  - Settings › Agents & automation › More options › Night shift
 *    (`GET /build/night/room`, `routes/night_room` + `night_room.view`):
 *    "Sealed room: ready (bubblewrap)", the note under it
 *    (`room_bwrap.WEAKER`), a folder that said no with its press "Use the
 *    sealed room", and a folder that said yes, long names on purpose;
 *  - a sealed Chat › Code session's Session tab (`GET
 *    /build/sessions/{id}/programs`'s `room`, `sealed_session.room_view`):
 *    "Sealed room: ready (bubblewrap)", what it holds and that it has no page
 *    door (`sealed_session.NO_DOOR_BWRAP`).
 *
 * Everything else is the scratch daemon's own (a fresh home, a real session
 * in a temp folder). At each size the page never pans sideways and every line
 * sits inside the window (Settings) or the pane (the Session tab).
 * `IJ_29C_FIT_OUT=<folder>` keeps a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_29C_FIT_OUT || "";
const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

/** The daemon's own words (room_bwrap.WEAKER, sealed_session.NO_DOOR_BWRAP). */
const NOTE =
  "Nothing to download or set up: it holds each task's copy of the folder and shows this PC's own programs " +
  "and your main folder's packages, read-only. It has no network, but it shares this PC's system core with " +
  "your other programs, so it is weaker than a sealed room made by Docker or Podman.";
const NO_DOOR =
  "It has no page door: in a room bubblewrap makes, each command has a network of its own, so a page " +
  "served in it cannot be seen here.";
const LONG = "a-folder-with-a-rather-long-name-for-the-shop-and-its-website-and-its-many-pages";

const ROOM_VIEW = {
  ready: true,
  engine: "bubblewrap",
  kind: "bwrap",
  note: NOTE,
  reason: "",
  on: true,
  folders: [
    { folder: `/home/someone/code/${LONG}`, answer: "no", image: "", prepare: "", dep_paths: [], ports: [] },
    { folder: "/home/someone/code/site", answer: "yes", image: "node:20-slim", prepare: "npm ci", dep_paths: [], ports: [] },
  ],
};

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
  work = mkdtempSync(join(tmpdir(), "ij-29c-fit-"));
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

for (const size of SIZES) {
  test(`Settings › Night shift: bubblewrap's room, its note and the folders fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.route(`${DAEMON}/build/night/room`, (route) => json(route, ROOM_VIEW));
    await page.goto("/settings?focus=night_sealed");
    const line = page.getByTestId("sealed-room-line");
    await expect(page.getByTestId("sealed-room-status")).toHaveText("Sealed room: ready (bubblewrap)", { timeout: 90_000 });
    await expect(page.getByTestId("sealed-room-note")).toHaveText(NOTE);
    const rows = page.getByTestId("sealed-room-folder");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("night tasks here run without the sealed room");
    await expect(rows.nth(0).getByTestId("sealed-room-forget")).toHaveText("Use the sealed room");
    await expect(rows.nth(1)).toHaveText("site: uses the sealed room");
    await expect(line.getByText("Ask again")).toHaveCount(0);
    await line.scrollIntoViewIfNeeded();
    expect(await outside(page, "sealed-room-line", null)).toEqual([]);
    expect(await pan(page)).toBeLessThanOrEqual(0);
    await shot(page, `settings-night-shift-${size.width}`);
  });

  test(`the Session tab: a sealed session in bubblewrap's room fits at ${size.width} px`, async ({ page, request }) => {
    await page.setViewportSize(size);
    const id = await newSession(request);
    await page.route(`${DAEMON}/build/sessions/${id}/programs`, (route) =>
      json(route, {
        programs: [],
        others: 0,
        room: {
          on: true, state: "ready", why: "", kind: "bwrap", image: "", copy: join(work, LONG), running: false,
          packages: [".venv", "node_modules"], door: [], ports: [],
        },
      }),
    );
    await page.goto(`/terminals?session=${id}`);
    await expect(page.getByTestId("harness-session")).toBeVisible({ timeout: 90_000 });
    const tab = page.getByTestId("harness-pane-tab-session");
    await tab.scrollIntoViewIfNeeded();
    await tab.click();
    const room = page.getByTestId("session-rail-room");
    await expect(room).toBeVisible({ timeout: 30_000 });
    await expect(room.locator("p").first()).toHaveText("Sealed room: ready (bubblewrap)");
    await expect(room).toContainText(
      "It holds this session's copy of the folder, and shows this PC's system folders and programs, your main " +
        "folder's .venv and node_modules, read-only. No network.",
    );
    await expect(page.getByTestId("session-rail-room-no-door")).toHaveText(NO_DOOR);
    await room.scrollIntoViewIfNeeded();
    expect(await outside(page, "session-rail-room", "pane-session")).toEqual([]);
    expect(await pan(page)).toBeLessThanOrEqual(0);
    await shot(page, `session-tab-room-${size.width}`);
  });
}
