import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 27-c (R5.18), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800 (line 7 of "The check before each release ships"):
 *
 *  1. Build › Code: a reply's before and after pictures of the folder's page
 *     (side by side on a wide screen, one above the other on a phone), and
 *     Show me under the NEWEST reply only; pressed, its after picture and
 *     the one-time offer ("Turn on" · "Not now") come in under it.
 *  2. Last night: a night task's picture of its folder's page (at most
 *     320 px wide on a wide screen, the row's width on a phone), opened full
 *     screen; and a sealed task's row that says why there is none.
 *
 * The Code view's routes (`/build/app/…`), the night's summary (the
 * dashboard's own contract fixture, `__tests__/fixtures/last-night-v1399.json`)
 * and the kept pictures are STUBBED in the browser with the shapes the real
 * daemon answers: nothing starts a coding tool, a page or a browser of
 * Iron Jarvis's own, and "Turn on" is never pressed. Everything else is the
 * scratch daemon's own (a fresh home, the demo model).
 *
 * At each size: the page never pans sideways, and every picture, caption,
 * press and note sits inside the window. `IJ_27C_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_27C_FIT_OUT || "";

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

/** A stand-in for a kept picture: a 1280 × 800 page, as the browser takes it. */
function picture(label: string, fill: string): string {
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800" viewBox="0 0 1280 800">` +
    `<rect width="1280" height="800" fill="${fill}"/>` +
    `<text x="80" y="430" font-family="sans-serif" font-size="120" fill="#ffffff">${label}</text></svg>`
  );
}

async function svg(route: Route, label: string, fill: string): Promise<void> {
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "image/svg+xml" }, body: picture(label, fill) });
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
const TOOLS = { harnesses: [tool("claude-code", "Claude Code"), tool("codex", "Codex")] };

const FOLDER = "C:\\stand-in\\a-folder-with-a-rather-long-name-for-the-shop-and-its-website";
const SID = "app_pics";
const SESSION = {
  id: SID,
  harness: "claude-code",
  folder: FOLDER,
  title: "Move the checkout button and make it blue",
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

// A long address, so the caption's cut is seen at 390 px.
const WHERE = "localhost:5173/checkout/summary-with-a-rather-long-path-for-the-cart";
const BEFORE = { id: "before", label: "Before", where: WHERE, at: "2030-01-01T09:00:01+00:00", sha: "aaaaaaaaaaaaaaaa" };
const AFTER = { id: "after", label: "After", where: WHERE, at: "2030-01-01T09:00:09+00:00", sha: "bbbbbbbbbbbbbbbb" };
const AFTER_2 = { ...AFTER, at: "2030-01-01T09:05:30+00:00", sha: "cccccccccccccccc" };
const NOT_ASKED =
  'No before picture: one is taken only when your message asks for it ("show me it works") or when pictures by themselves are on.';
const BOTH = { kind: "pictures", screen: true, items: [BEFORE, AFTER], note: "" };
const MARK = { kind: "pictures", screen: true, items: [], note: "", beforeNote: NOT_ASKED };

function turn(id: string, minute: number, text: string, said: string): Record<string, unknown>[] {
  const at = (s: number) => `2030-01-01T09:0${minute}:0${s}Z`;
  return [
    { type: "user", text, turn: id, at: at(0), files: [] },
    { type: "text_done", item: `m-${id}`, text: said, turn: id, at: at(3) },
    { type: "done", stop: "completed", turn: id, at: at(4) },
  ];
}

const EVENTS = [
  ...turn("t1", 0, "make the checkout button blue and show me it works", "Made the button blue."),
  { type: "pictures", for_turn: "t1", evidence: BOTH, at: "2030-01-01T09:00:09Z" },
  ...turn("t2", 5, "move it under the total", "Moved it under the total."),
  { type: "pictures", for_turn: "t2", evidence: MARK, at: "2030-01-01T09:05:05Z" },
];

async function stubCode(page: Page, presses: string[]): Promise<void> {
  await page.route(`${DAEMON}/build/app/harnesses`, (r) => json(r, TOOLS));
  await page.route(
    (url) => url.href.startsWith(`${DAEMON}/build/app/sessions`),
    (r) => {
      const req = r.request();
      const path = new URL(req.url()).pathname;
      if (path === "/build/app/sessions") return json(r, { sessions: [SESSION] });
      if (path.startsWith(`/build/app/sessions/${SID}/evidence/`)) {
        return svg(r, path.endsWith("/before") ? "Before" : "After", path.endsWith("/before") ? "#3a3f4b" : "#1f4fbf");
      }
      if (path === `/build/app/sessions/${SID}/evidence`) {
        if (req.method() === "POST") presses.push(req.postData() ?? "");
        return json(r, { evidence: { kind: "pictures", screen: true, items: [AFTER_2], note: NOT_ASKED }, offer: true });
      }
      if (path.endsWith("/commands")) return json(r, { commands: [] });
      if (path.endsWith("/changes")) return json(r, { source: "none", words: "", changes: [], files: 0 });
      if (path.endsWith("/usage")) return json(r, { harness: "claude-code", account: null, seen: null, totals: null, context: null });
      if (path.endsWith("/overview")) return json(r, { folder: FOLDER, folder_exists: true, on_share: false });
      return json(r, { session: SESSION, events: EVENTS, running: null, turn_id: null, pending: [] });
    },
  );
}

type Box = { sel: string; left: number; right: number; top: number; width: number; text: string; loaded: boolean | null };
type Fit = { scrollWidth: number; clientWidth: number; boxes: Box[] };

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        const img = el.querySelector("img");
        return {
          sel,
          left: Math.round(r.left),
          right: Math.round(r.right),
          top: Math.round(r.top),
          width: Math.round(r.width),
          text: (el.textContent || "").slice(0, 80),
          loaded: img ? img.complete && img.naturalWidth > 0 : null,
        };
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
    if (b.loaded !== null) expect(b.loaded, `${what}: ${b.sel}'s picture is shown`).toBe(true);
  }
}

function one(f: Fit, sel: string): Box {
  const b = f.boxes.find((x) => x.sel === sel);
  expect(b, sel).toBeTruthy();
  return b as Box;
}

async function keep(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

// ---- Last night: the dashboard's own contract fixture, with a sealed row ----

const NIGHT = "2026-10-26";
const SEALED_NO_ROOM = "No picture: the page was not started outside the sealed room.";
const FIXTURE = (() => {
  const raw = JSON.parse(
    readFileSync(join(__dirname, "..", "__tests__", "fixtures", "last-night-v1399.json"), "utf-8").replace(/\r\n/g, "\n"),
  );
  // The needs-you row is a sealed task here: its row says why it has no picture.
  for (const night of raw.nights) {
    for (const row of night.rows) if (row.id === "night_needs") row.picture_note = SEALED_NO_ROOM;
  }
  return raw;
})();

async function stubNight(page: Page): Promise<void> {
  await page.route(`${DAEMON}/build/night/summaries`, (r) => json(r, FIXTURE));
  await page.route(
    (url) => url.href.startsWith(`${DAEMON}/build/sessions/bs_done/evidence/`),
    (r) => svg(r, "After", "#1f7a4f"),
  );
}

for (const size of SIZES) {
  test(`Build › Code: a reply's pictures and Show me fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    const presses: string[] = [];
    await stubCode(page, presses);
    await page.goto(`/terminals?view=code&code=${SID}`);
    await expect(page.getByTestId("code-box")).toBeVisible({ timeout: 90_000 });
    const rows = page.getByTestId("reply-pictures");
    await expect(rows).toHaveCount(2, { timeout: 30_000 });
    // Show me only under the newest reply.
    await expect(page.getByTestId("reply-pictures-show-me")).toHaveCount(1);
    await expect(rows.nth(0).getByTestId("reply-pictures-show-me")).toHaveCount(0);
    const strip = rows.nth(0).getByTestId("reply-pictures-strip");
    await strip.scrollIntoViewIfNeeded();
    await expect(strip.locator("img")).toHaveCount(2);
    for (const img of await strip.locator("img").all()) {
      await expect.poll(() => img.evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    }
    const want = [
      "[data-testid='reply-pictures-strip']",
      "[data-testid='reply-picture-before']",
      "[data-testid='reply-picture-after']",
      "[data-testid='reply-picture-caption-before']",
      "[data-testid='reply-picture-caption-after']",
    ];
    const f1 = await fit(page, want);
    await keep(page, `code-pictures-${size.width}`, f1);
    inside(f1, `Build › Code pictures ${size.width}`, want);
    const before = one(f1, "[data-testid='reply-picture-before']");
    const after = one(f1, "[data-testid='reply-picture-after']");
    if (size.width < 640) expect(after.top, "one above the other on a phone").toBeGreaterThan(before.top);
    else expect(after.top, "side by side on a wide screen").toBe(before.top);

    // Show me under the newest reply: its after picture and the one-time offer.
    const press = page.getByTestId("reply-pictures-show-me");
    await press.scrollIntoViewIfNeeded();
    const f2 = await fit(page, ["[data-testid='reply-pictures-show-me']"]);
    await keep(page, `code-show-me-${size.width}`, f2);
    inside(f2, `Show me ${size.width}`, ["[data-testid='reply-pictures-show-me']"]);
    await press.click();
    await expect(page.getByTestId("reply-pictures-offer")).toBeVisible({ timeout: 30_000 });
    expect(presses).toEqual([JSON.stringify({ turn_id: "t2" })]);
    await expect(page.getByTestId("reply-pictures-show-me")).toHaveCount(0);
    const newest = rows.nth(1);
    await expect(newest.getByTestId("reply-picture-after")).toBeVisible();
    await expect(newest.getByTestId("reply-pictures-note")).toHaveText(NOT_ASKED);
    await page.getByTestId("reply-pictures-offer").scrollIntoViewIfNeeded();
    const pressed = [
      "[data-testid='reply-pictures-offer']",
      "[data-testid='reply-pictures-offer-yes']",
      "[data-testid='reply-pictures-offer-no']",
      "[data-testid='reply-pictures-note']",
    ];
    const f3 = await fit(page, pressed);
    await keep(page, `code-show-me-pressed-${size.width}`, f3);
    inside(f3, `Show me pressed ${size.width}`, pressed);
  });

  test(`Last night: a night task's picture and a sealed task's note fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await stubNight(page);
    await page.goto(`/terminals?night=${NIGHT}`);
    await expect(page.getByTestId("last-night")).toBeVisible({ timeout: 90_000 });
    const shot = page.getByTestId("last-night-picture-night_done");
    await expect(shot).toBeVisible({ timeout: 60_000 });
    await shot.scrollIntoViewIfNeeded();
    await expect.poll(() => shot.locator("img").evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    await expect(page.getByTestId("last-night-picture-note-night_needs")).toHaveText(SEALED_NO_ROOM);
    const want = [
      "[data-testid='last-night-picture-night_done']",
      "[data-testid='last-night-picture-open-night_done']",
      "[data-testid='last-night-task-night_done']",
    ];
    const f1 = await fit(page, want);
    await keep(page, `night-picture-${size.width}`, f1);
    inside(f1, `night picture ${size.width}`, want);
    const pic = one(f1, "[data-testid='last-night-picture-night_done']");
    const row = one(f1, "[data-testid='last-night-task-night_done']");
    if (size.width < 640) expect(pic.width, "the row's width on a phone").toBeGreaterThan(row.width / 2);
    else expect(pic.width, "at most 320 px on a wide screen").toBeLessThanOrEqual(320);

    const note = page.getByTestId("last-night-picture-note-night_needs");
    await note.scrollIntoViewIfNeeded();
    const noted = ["[data-testid='last-night-picture-note-night_needs']", "[data-testid='last-night-task-night_needs']"];
    const f2 = await fit(page, noted);
    await keep(page, `night-sealed-note-${size.width}`, f2);
    inside(f2, `sealed note ${size.width}`, noted);

    // Opened full screen, inside the window; Escape closes it.
    await shot.scrollIntoViewIfNeeded();
    await page.getByTestId("last-night-picture-open-night_done").click();
    const box = page.getByTestId("media-lightbox");
    await expect(box).toBeVisible();
    await expect.poll(() => box.locator("img").first().evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    const opened = ["[data-testid='media-lightbox']"];
    const f3 = await fit(page, opened);
    await keep(page, `night-picture-open-${size.width}`, f3);
    inside(f3, `night picture opened ${size.width}`, opened);
    const where = page.url();
    await page.keyboard.press("Escape");
    await expect(box).toHaveCount(0);
    // Escape closes the picture only: Last night stays where it was.
    await expect(page.getByTestId("last-night-picture-night_done")).toBeVisible();
    expect(page.url()).toBe(where);
  });
}
