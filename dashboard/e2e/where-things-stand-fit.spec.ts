import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 04-c: "Where things stand" on a client's page and "Still open in
 * this folder" on a project's Activity, LOOKED AT in a real browser at
 * 390 × 844 and 1280 × 900, and Continue pressed for real.
 *
 * The client's page and the project's two reads are STUBBED in the browser
 * (their wire shapes: workmap/standing.py); everything else is the scratch
 * daemon (fresh home, offline demo model). Long folder names and long item
 * lines on purpose. At both sizes:
 *
 *   - nothing pans sideways, and every folder row, its Continue and its
 *     items sit inside the window;
 *   - a project's Activity shows the items above its recent activity, with
 *     no Continue.
 *
 * Then Continue on the client's page: the soft navigation lands on 03-a's
 * new-chat door for that folder, and the chat's own card (its read stubbed)
 * starts the chat at once with "Continue where we left off in this
 * folder." and nothing else, as the chat's one message.
 *
 * IJ_STAND_FOLDER names a real folder for the chat (it is checked by the
 * daemon); IJ_STAND_OUT writes a screenshot per case and the measurements.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_STAND_OUT || "";
const FOLDER = process.env.IJ_STAND_FOLDER || "C:\\Clients\\Hartley and Daughters Garden Design Studio\\2026 spring";
const OTHER = "D:\\Scans\\Hartley and Daughters Garden Design Studio\\Letters waiting for a signature";
const CID = "client_ab12cd34ef56";
const PID = "p_where_fit";
const SENTENCE = "Continue where we left off in this folder.";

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
const door = (f: string) => `/chat?new=1&folder=${encodeURIComponent(f).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`)}`;

function item(n: number, text: string) {
  return {
    id: `open_00000000000${n}`, text, entry_id: `chat:t${n}`, title: "Plan the spring catalogue for the garden studio",
    link: `/chat?thread=t${n}`, at: now(), maybe_done: false,
  };
}

function folderRow(folder: string, label: string, open: ReturnType<typeof item>[]) {
  return {
    folder, name: label.split(" › ").pop(), label, door: door(folder),
    last: { id: "chat:t1", kind: "chat", title: "Plan the spring catalogue for the garden studio, with the long list of plants", at: now(), link: "/chat?thread=t1", outcome: "" },
    open, open_count: open.length, unreadable: false, words: "",
  };
}

function stand() {
  return {
    folders: [
      folderRow(FOLDER, "Hartley and Daughters Garden Design Studio › 2026 spring", [
        item(1, "Ask Ann whether the print run for the spring catalogue can move to the second week of the month"),
        item(2, "Choose the paper"),
        item(3, "Send the plant list to the nursery once the colours are settled with the owner"),
        item(4, "Book the photographer"),
      ]),
      folderRow(OTHER, "Hartley and Daughters Garden Design Studio › Letters waiting for a signature", [
        item(5, "Send the signed letter back to Tom"),
      ]),
      {
        folder: "E:\\Old\\Hartleys", name: "Hartleys", label: "Old › Hartleys", door: door("E:\\Old\\Hartleys"),
        last: null, open: [], open_count: 0, unreadable: true, words: "This folder's earlier work could not be read just now.",
      },
    ],
    more: 2, open_count: 5, unreadable: false, words: "",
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
    where_things_stand: stand(),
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

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("a client's page: Where things stand fits, nothing pans sideways", async ({ page }) => {
      await page.route(`${DAEMON}/clients/${CID}`, (route) => stub(route, clientPage()));
      await page.goto(`/clients/${CID}`);
      const section = page.getByTestId("client-where-things-stand");
      await expect(section).toBeVisible({ timeout: 120_000 });
      await expect(section.getByTestId("stand-folder")).toHaveCount(3);
      await expect(section.getByTestId("stand-continue")).toHaveCount(2);
      await expect(section.getByTestId("stand-more")).toHaveText("and 2 more folders with earlier work");
      const rows = await measure(page, '[data-testid="stand-folder"], [data-testid="stand-continue"], [data-testid="stand-open"] li');
      save(`client-${size.width}`, rows);
      if (OUT) await page.screenshot({ path: join(OUT, `client-${size.width}.png`), fullPage: true });
      expect(rows.pan).toBeLessThanOrEqual(0);
      for (const b of rows.boxes) {
        expect(b.left).toBeGreaterThanOrEqual(0);
        expect(b.right).toBeLessThanOrEqual(rows.vw);
      }
    });

    test("a project's Activity: Still open in this folder fits, above its recent activity", async ({ page }) => {
      await page.route(`${DAEMON}/projects/${PID}`, (route) =>
        stub(route, {
          project: { id: PID, name: "Spring catalogue", root: FOLDER, status: "active", root_exists: false, active: false },
          sessions: [], coding_sessions: [],
        }),
      );
      await page.route(`${DAEMON}/projects/${PID}/open-items`, (route) =>
        stub(route, { folder: FOLDER, where_things_stand: { ...stand(), folders: stand().folders.slice(0, 1), more: 0 } }),
      );
      await page.goto(`/projects/${PID}?tab=activity`);
      const box = page.getByTestId("project-open-items");
      await expect(box).toBeVisible({ timeout: 120_000 });
      await expect(box.getByTestId("stand-continue")).toHaveCount(0);
      const rows = await measure(page, '[data-testid="project-open-items"], [data-testid="stand-open"] li');
      save(`project-${size.width}`, rows);
      if (OUT) await page.screenshot({ path: join(OUT, `project-${size.width}.png`), fullPage: true });
      expect(rows.pan).toBeLessThanOrEqual(0);
      for (const b of rows.boxes) expect(b.right).toBeLessThanOrEqual(rows.vw);
    });
  });
}

test("Continue on a client's page starts the new chat in that folder with the fixed sentence", async ({ page }) => {
  await page.route(`${DAEMON}/clients/${CID}`, (route) => stub(route, clientPage()));
  // The chat's card shows the same work the page's row showed (the same last
  // piece and every open item): only then does the new chat send.
  const card = {
    folder: FOLDER, name: "2026 spring", client: null,
    last: { id: "chat:t1", kind: "chat", title: "Plan the spring catalogue", tool: "", at: now(), link: "/chat?thread=t1", outcome: "" },
    done: [], decided: [], open: stand().folders[0].open, closed_lately: [], pieces: 1,
    recap_pending: false, full: true, in_project: false, words: "",
  };
  const reads: string[] = [];
  await page.route(`${DAEMON}/work-record/pick-up**`, (route) => {
    reads.push(route.request().url());
    return stub(route, card);
  });
  const sent: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && /\/chat(\/stream)?$/.test(new URL(req.url()).pathname)) sent.push(req.postData() || "");
  });
  await page.goto(`/clients/${CID}`);
  const first = page.getByTestId("client-where-things-stand").getByTestId("stand-continue").first();
  await expect(first).toBeVisible({ timeout: 120_000 });
  await first.click();
  await expect.poll(() => new URL(page.url()).pathname, { timeout: 120_000 }).toBe("/chat");
  await expect.poll(() => sent.length, { timeout: 120_000 }).toBeGreaterThan(0);
  const body = JSON.parse(sent[0]) as { messages: { role: string; content: string }[]; workspace_dir?: string };
  const users = body.messages.filter((m) => m.role === "user").map((m) => m.content);
  save("continue", { reads, users, workspace_dir: body.workspace_dir });
  expect(users).toEqual([SENTENCE]);
  expect(body.workspace_dir).toBe(FOLDER);
  expect(reads.length).toBeGreaterThan(0);
  expect(sent).toHaveLength(1);
});
