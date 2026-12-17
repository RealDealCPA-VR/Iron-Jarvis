import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 44-c (R5.36), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800 (line 7 of "The check before each release ships"): the Memory
 * page's "Your work, by folder", one folder opened, holding a task Claude
 * desktop handed Jarvis and the Claude desktop chat it came from, each
 * pointing at the other with a LONG title:
 *
 *  - the task's row: "From Claude desktop, in the chat “…”" (a link to the
 *    chat's row);
 *  - the chat's row: "Handed to Jarvis: “…”" (a link to the task's run).
 *
 * GET /work-record/folders and GET /work-record/entries are STUBBED in the
 * browser with the shapes the real daemon answers (`index.public` with
 * `app_links.links_for`'s `linked`): nothing connects a real app and nothing
 * runs. Everything else is the scratch daemon's own (a fresh home, the demo
 * model). At each size the page never pans sideways and both lines sit
 * inside the window. `IJ_44C_FIT_OUT=<folder>` writes the measurements and a
 * screenshot per size.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_44C_FIT_OUT || "";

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

const FOLDER = "C:\\Users\\someone\\Documents\\Projects\\Hartleys follow-up for the garden club's spring fair";
const CHAT_TITLE = "Hartley's follow-up about the spring fair's printing, the second supplier and the new date";
const TASK_TITLE = "ask what we decided for Hartley's and draft the follow-up to the volunteers and the printers";
const CHAT_ID = "outside:claude-chat:r:rchat_e2e";
const now = new Date().toISOString();

const FOLDERS = {
  folders: [{ folder: FOLDER, name: "Hartleys follow-up for the garden club's spring fair", count: 2, last_at: now,
              kinds: { run: 1, outside: 1 } }],
  folders_total: 1,
  total: 2,
  building: false,
  forgotten: [],
};
const ENTRIES = {
  folder: FOLDER,
  name: "Hartleys follow-up for the garden club's spring fair",
  total: 2,
  entries: [
    {
      id: "run:session_e2e", kind: "run", ref: "session_e2e", title: TASK_TITLE, tool: "",
      origin: "app:claude-desktop", outcome: "completed", local_only: false, archived: false,
      files: [{ name: "follow-up.md", path: FOLDER + "\\follow-up.md", how: "made" }], files_total: 1,
      note: "Wrote the follow-up draft.", updated_at: now, started_at: now, link: "/sessions/session_e2e",
      recap: null,
      linked: [{ how: "asked_in", app: "claude-desktop", title: CHAT_TITLE,
                 href: "/memory?work=" + encodeURIComponent(CHAT_ID) }],
    },
    {
      id: CHAT_ID, kind: "outside", ref: "claude-chat:r:rchat_e2e", title: CHAT_TITLE, tool: "Claude Chat",
      origin: "", outcome: "", local_only: false, archived: false, files: [], files_total: 0,
      note: "Jarvis drafted the follow-up.", updated_at: now, started_at: now, link: "", recap: null,
      linked: [{ how: "handed", app: "claude-desktop", title: TASK_TITLE, href: "/sessions/session_e2e" }],
    },
  ],
};

async function pan(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
}

type Box = { name: string; left: number; right: number; top: number; bottom: number };

async function boxes(page: Page, selectors: Record<string, string>): Promise<Box[]> {
  return page.evaluate((sel) => {
    return Object.entries(sel).map(([name, css]) => {
      const el = document.querySelector<HTMLElement>(css);
      if (!el) return { name, left: -1, right: -1, top: -1, bottom: -1 };
      const r = el.getBoundingClientRect();
      return { name, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    });
  }, selectors);
}

for (const { width, height } of SIZES) {
  test(`an app's task and its chat, linked both ways, fit at ${width}×${height}`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(`page: ${e.message}`));
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(`console: ${m.text()}`);
    });
    await page.setViewportSize({ width, height });
    await page.route(`${DAEMON}/work-record/folders**`, (route) => json(route, FOLDERS));
    await page.route(`${DAEMON}/work-record/entries**`, (route) => json(route, ENTRIES));
    await page.goto("/memory");

    const folder = page.getByRole("button", { name: /Hartleys follow-up for the garden club/ });
    await folder.scrollIntoViewIfNeeded({ timeout: 120_000 });
    await folder.click();
    const asked = page.getByTestId("work-asked-in");
    const handed = page.getByTestId("work-handed");
    await expect(asked).toHaveText(`From Claude desktop, in the chat “${CHAT_TITLE}”`);
    await expect(handed).toHaveText(`Handed to Jarvis: “${TASK_TITLE}”`);
    await expect(asked.getByRole("link")).toHaveAttribute("href", "/memory?work=" + encodeURIComponent(CHAT_ID));
    await expect(handed.getByRole("link")).toHaveAttribute("href", "/sessions/session_e2e");
    await handed.scrollIntoViewIfNeeded();
    expect(await pan(page), "the Memory page pans sideways").toBeLessThanOrEqual(0);
    const found = await boxes(page, {
      "From Claude desktop, in the chat": "[data-testid='work-asked-in']",
      "the chat's link": "[data-testid='work-asked-in'] a",
      "Handed to Jarvis": "[data-testid='work-handed']",
      "the task's link": "[data-testid='work-handed'] a",
    });
    for (const b of found) {
      expect(b.left, `${b.name} is on the page`).toBeGreaterThanOrEqual(0);
      expect(b.right, `${b.name} inside the window`).toBeLessThanOrEqual(width + 1);
    }
    if (OUT) {
      mkdirSync(OUT, { recursive: true });
      await page.screenshot({ path: join(OUT, `app-links-${width}.png`) });
      writeFileSync(join(OUT, `app-links-${width}.json`), JSON.stringify({ found, errors }, null, 1));
    }
    expect(errors.filter((e) => e.startsWith("page:")), "no page error").toEqual([]);
  });
}
