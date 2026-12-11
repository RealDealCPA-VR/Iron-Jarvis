import { mkdirSync } from "node:fs";
import { createServer, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 38-b (build-out plan R4.41, the check before each release, line
 * 7): Ctrl K › Do it here LOOKED AT in a real browser (Edge) at 390 × 844 and
 * 1440 × 900, on the Schedules page of the scratch stack (playwright.config:
 * its own fresh home and port, the offline demo model, no provider keys).
 *
 * The real daemon answers whether the words read as a change and keeps the
 * day's From search chat. The press's stream alone is served by a loopback
 * server (as e2e/chat-one-live-line does): a question card first, held open,
 * then the reply with its change card. Nothing is answered or undone, so no
 * change is made anywhere.
 *
 *  1. the question card in the box: inside the box and the window; a click
 *     outside and an early Esc leave it on screen (review 1);
 *  2. the change card with Undo in the box, inside the box and the window.
 *
 * At each size the page never pans sideways and no word overflows its box.
 * `IJ_PALETTE_DO_OUT=<folder>` writes the measurements and a screenshot per
 * stage.
 */

const OUT = process.env.IJ_PALETTE_DO_OUT || "";

const SIZES = [
  { name: "phone", width: 390, height: 844 },
  { name: "wide", width: 1440, height: 900 },
] as const;

type Frame = [event: string, data: Record<string, unknown>];

const STAGES: Record<string, Frame[]> = {
  ask: [
    [
      "approval",
      {
        id: "ap_fit",
        call_id: "c1",
        tool: "schedule_update",
        args: { name: "Monday backup of the shared project folder", enabled: false },
        timeout_s: 180,
      },
    ],
  ],
  done: [
    ["approval_resolved", { id: "ap_fit", call_id: "c1", tool: "schedule_update", decision: "approve" }],
    [
      "done",
      {
        reply: "The Monday backup schedule is paused.",
        tools_used: ["schedule_update"],
        config_cards: [
          {
            kind: "change",
            title: "Schedule paused",
            key: "schedule.monday-backup",
            label: "Monday backup of the shared project folder",
            old: "On",
            new: "Paused",
            change_id: "rec_fit_1",
          },
        ],
      },
    ],
  ],
};

/** A loopback server that answers ONE stream and sends a stage when told. */
async function heldReply(): Promise<{ url: string; stage: (name: keyof typeof STAGES) => void; close: () => Promise<void> }> {
  let res: ServerResponse | null = null;
  const waiting: string[] = [];
  const write = (name: string) => {
    if (!res) return;
    for (const [event, data] of STAGES[name]) res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    if (name === "done") res.end();
  };
  const server: Server = createServer((req, r) => {
    if (req.method === "OPTIONS") {
      r.writeHead(204, {
        "Access-Control-Allow-Origin": req.headers.origin || "*",
        "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
      });
      r.end();
      return;
    }
    r.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-store",
      "Access-Control-Allow-Origin": req.headers.origin || "*",
    });
    r.write(": open\n\n");
    res = r;
    for (const name of waiting.splice(0)) write(name);
  });
  await new Promise<void>((ok) => server.listen(0, "127.0.0.1", ok));
  const port = (server.address() as AddressInfo).port;
  return {
    url: `http://127.0.0.1:${port}/chat/stream`,
    stage: (name) => (res ? write(name) : void waiting.push(name)),
    close: () =>
      new Promise<void>((ok) => {
        server.closeAllConnections();
        server.close(() => ok());
      }),
  };
}

type Fit = {
  pan: number;
  vw: number;
  vh: number;
  boxes: { id: string; left: number; right: number; top: number; bottom: number; over: number }[];
};

async function fit(page: Page, selector: string): Promise<Fit> {
  return page.evaluate((sel) => {
    const els = Array.from(document.querySelectorAll<HTMLElement>(sel));
    return {
      pan: document.documentElement.scrollWidth - window.innerWidth,
      vw: window.innerWidth,
      vh: window.innerHeight,
      boxes: els.map((el) => {
        const b = el.getBoundingClientRect();
        return {
          id: el.dataset.testid || el.getAttribute("role") || el.tagName.toLowerCase(),
          left: b.left,
          right: b.right,
          top: b.top,
          bottom: b.bottom,
          over: el.scrollWidth - el.clientWidth,
        };
      }),
    };
  }, selector);
}

function inside(f: Fit, what: string): void {
  expect(f.pan, `${what}: the page pans sideways`).toBeLessThanOrEqual(0);
  expect(f.boxes.length, `${what}: nothing to measure`).toBeGreaterThan(1);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vw);
    expect(b.top, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.bottom, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vh);
    expect(b.over, `${what}: ${b.id}'s words overflow it`).toBeLessThanOrEqual(1);
  }
}

async function record(page: Page, name: string, f: Fit) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
  const { writeFileSync } = await import("node:fs");
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
}

for (const size of SIZES) {
  test(`Do it here: its question card and change card fit the box (${size.name})`, async ({ page }) => {
    const reply = await heldReply();
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    try {
      await page.setViewportSize({ width: size.width, height: size.height });
      await page.route("**/chat/stream", (route) =>
        route.request().method() === "POST" ? route.continue({ url: reply.url }) : route.continue(),
      );
      await page.goto("/schedules");
      const dialog = page.getByRole("dialog", { name: "Search Iron Jarvis" });
      // The title bar's Search button (the palette may still be loading:
      // press again until the box is up).
      await expect(async () => {
        await page.getByRole("button", { name: /Search Iron Jarvis/ }).click();
        await expect(dialog).toBeVisible({ timeout: 3_000 });
      }).toPass({ timeout: 90_000 });
      await dialog.getByRole("combobox").fill("pause the backup schedule");
      const row = dialog.getByText("Do it here", { exact: true });
      await expect(row).toBeVisible({ timeout: 30_000 });
      reply.stage("ask");
      await row.click();

      // 1. The question card, in the box.
      const ask = dialog.getByTestId("pane-ask");
      await expect(ask).toBeVisible({ timeout: 30_000 });
      const sel = "[role='dialog'][aria-label='Search Iron Jarvis'], [data-testid='palette-do'], [data-testid='pane-ask'], [data-testid='pane-ask'] button";
      const f1 = await fit(page, sel);
      await record(page, `${size.name}-1-question`, f1);
      inside(f1, `${size.name} question card`);
      // A click outside and an early Esc leave it on screen.
      await page.mouse.click(2, size.height - 2);
      await expect(ask).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(ask).toBeVisible();

      // 2. The reply's change card with Undo, in the box.
      reply.stage("done");
      const cards = dialog.getByTestId("config-cards");
      await expect(cards).toBeVisible({ timeout: 30_000 });
      await expect(dialog.getByRole("button", { name: "Undo" })).toBeVisible();
      const f2 = await fit(
        page,
        "[role='dialog'][aria-label='Search Iron Jarvis'], [data-testid='palette-do'], [data-testid='config-cards'], [data-testid='config-cards'] button",
      );
      await record(page, `${size.name}-2-change`, f2);
      inside(f2, `${size.name} change card`);
      expect(errors, "no page error").toEqual([]);
    } finally {
      await reply.close();
    }
  });
}
