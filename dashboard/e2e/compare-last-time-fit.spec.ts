import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 04-d: "Last time you did this" and Compare on a new chat's card,
 * and "By month and by year" on a client's page, LOOKED AT in a real browser
 * at 390 × 844 and 1280 × 900, and Compare pressed for real.
 *
 * The card's read and the client's page are STUBBED in the browser (their
 * wire shapes: workmap/pickup.py and workmap/rollups.py); everything else is
 * the scratch daemon (fresh home, offline demo model). Long names on purpose.
 * At both sizes nothing pans sideways and every line sits inside the window.
 * Then Compare: the chat's one message is "Compare this with the last time
 * we did it." and its body names the earlier piece (`compare_with`).
 *
 * IJ_CMP_FOLDER names a real folder for the chat (the daemon checks it);
 * IJ_CMP_OUT writes a screenshot per case and the measurements.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_CMP_OUT || "";
const FOLDER = process.env.IJ_CMP_FOLDER || "C:\\Clients\\Hartley and Daughters Garden Design Studio\\2026 spring";
const CID = "client_ab12cd34ef56";
const SENTENCE = "Compare this with the last time we did it.";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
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
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const now = () => new Date().toISOString();

function earlier(id: string, at: string, over: Record<string, unknown> = {}) {
  return {
    id, kind: "chat", title: "Plan the spring catalogue for the garden studio, with the long list of plants",
    at, link: `/chat?thread=${id.split(":")[1]}`, folder_name: "", same_folder: true, files: 4, decisions: 2, ...over,
  };
}

function card() {
  return {
    folder: FOLDER, name: "2026 spring", client: null,
    last: { id: "chat:t1", kind: "chat", title: "Plan the spring catalogue", tool: "", at: now(), link: "/chat?thread=t1", outcome: "" },
    done: ["Drafted the cover"], decided: [], open: [], closed_lately: [], pieces: 1,
    recap_pending: false, full: true, in_project: false, words: "",
    last_time: earlier("chat:t0", "2026-03-14T10:00:00+00:00", {
      same_folder: false, folder_name: "Hartley and Daughters Garden Design Studio 2025 archive",
    }),
    a_year_ago: earlier("chat:ty", "2025-12-02T10:00:00+00:00", { files: 1, decisions: 1 }),
  };
}

function line(period: string, key: string, over: Record<string, unknown> = {}) {
  return {
    period, key, pieces: 12, files: 148, decisions: 23, opened: 9, closed: 7,
    decided: [
      { text: "Print the spring catalogue on the heavier recycled paper the nursery recommended last autumn", entry_id: "chat:t0" },
      { text: "Use the blue cover", entry_id: "chat:t0" },
    ],
    ...over,
  };
}

function clientPage() {
  const recent = now();
  return {
    client: {
      id: CID, name: "Hartley and Daughters Garden Design Studio", status: "confirmed", how: "added", aliases: [],
      created_at: recent, confirmed_at: recent, why: ["You added it."],
    },
    folders: [
      { folder: "C:\\Clients\\Hartley and Daughters Garden Design Studio", name: "Hartley and Daughters Garden Design Studio", how: "added", count: 5, last_at: recent, forgotten: false },
    ],
    entries: [], entries_total: 0, files: [], files_total: 0, decisions: [], people: [], preferences: [],
    named_elsewhere: [], projects: [], told: "", told_for: "",
    where_things_stand: { folders: [], more: 0, open_count: 0, unreadable: false, words: "No earlier work on record in these folders yet." },
    rollups: {
      months: [line("month", "2026-09"), line("month", "2026-08", { decided: [] }), line("month", "2025-12")],
      years: [line("year", "2026"), line("year", "2025")],
      unreadable: false, words: "",
    },
  };
}

async function measure(page: Page, sel: string) {
  return page.evaluate((selector) => {
    const vw = window.innerWidth;
    const boxes = [...document.querySelectorAll(selector)].map((el) => {
      const r = el.getBoundingClientRect();
      return { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) };
    });
    return { vw, pan: document.documentElement.scrollWidth - vw, boxes };
  }, sel);
}

function save(name: string, data: unknown) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(data, null, 2));
}

const door = (f: string) => `/chat?new=1&folder=${encodeURIComponent(f)}`;

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("a client's page: By month and by year fits, a line opens to its decisions", async ({ page }) => {
      await page.route(`${DAEMON}/clients/${CID}`, (route) => stub(route, clientPage()));
      await page.goto(`/clients/${CID}`);
      const section = page.getByTestId("client-rollups");
      await expect(section).toBeVisible({ timeout: 120_000 });
      await expect(section.getByTestId("client-rollup-2026-09")).toContainText("September 2026 · 12 pieces of work");
      await section.getByTestId("client-rollup-2026-09").locator("summary").click();
      await expect(section.getByTestId("client-rollup-2026-09-decided")).toContainText("Use the blue cover");
      const rows = await measure(page, '[data-testid^="client-rollup-"], [data-testid="client-rollups"]');
      save(`client-${size.width}`, rows);
      if (OUT) await page.screenshot({ path: join(OUT, `client-${size.width}.png`), fullPage: true });
      expect(rows.pan).toBeLessThanOrEqual(0);
      for (const b of rows.boxes) {
        expect(b.left).toBeGreaterThanOrEqual(0);
        expect(b.right).toBeLessThanOrEqual(rows.vw);
      }
    });

    test("a new chat's card: Last time you did this and Compare fit", async ({ page }) => {
      await page.route(`${DAEMON}/work-record/pick-up**`, (route) => stub(route, card()));
      await page.goto(door(FOLDER));
      const line = page.getByTestId("pick-up-last-time");
      await expect(line).toBeVisible({ timeout: 120_000 });
      await expect(line).toContainText("Last time you did this (March 2026, in Hartley and Daughters Garden Design Studio 2025 archive): 4 files, 2 decisions.");
      await expect(page.getByTestId("pick-up-a-year-ago")).toHaveText("A year ago (December 2025): 1 file, 1 decision.");
      const rows = await measure(page, '[data-testid="pick-up-card"], [data-testid="pick-up-last-time"], [data-testid="pick-up-a-year-ago"], [data-testid="pick-up-compare"], [data-testid="pick-up-continue"]');
      save(`card-${size.width}`, rows);
      if (OUT) await page.screenshot({ path: join(OUT, `card-${size.width}.png`), fullPage: true });
      expect(rows.pan).toBeLessThanOrEqual(0);
      for (const b of rows.boxes) {
        expect(b.left).toBeGreaterThanOrEqual(0);
        expect(b.right).toBeLessThanOrEqual(rows.vw);
      }
    });
  });
}

test("Compare sends the fixed sentence with the earlier piece's id", async ({ page }) => {
  await page.route(`${DAEMON}/work-record/pick-up**`, (route) => stub(route, card()));
  const sent: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && /\/chat(\/stream)?$/.test(new URL(req.url()).pathname)) sent.push(req.postData() || "");
  });
  await page.goto(door(FOLDER));
  const press = page.getByTestId("pick-up-compare");
  await expect(press).toBeVisible({ timeout: 120_000 });
  await press.click();
  await expect.poll(() => sent.length, { timeout: 120_000 }).toBeGreaterThan(0);
  const body = JSON.parse(sent[0]) as { messages: { role: string; content: string }[]; workspace_dir?: string; compare_with?: string };
  const users = body.messages.filter((m) => m.role === "user").map((m) => m.content);
  save("compare", { users, workspace_dir: body.workspace_dir, compare_with: body.compare_with });
  expect(users).toEqual([SENTENCE]);
  expect(body.compare_with).toBe("chat:t0");
  expect(body.workspace_dir).toBe(FOLDER);
  expect(sent).toHaveLength(1);
});
