import { mkdirSync } from "node:fs";
import { createServer, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * v1.700.0: a running chat reply is ONE line, in the real browser (Edge) on
 * the real chat page of the scratch stack (playwright.config.ts).
 *
 * A reply that reads a file, searches the web and then answers is over in a
 * moment on the demo model, so this file serves the reply's stream itself: a
 * small loopback server sends the daemon's own frames (`thinking`,
 * `tool_call`, `token`, `done`) one stage at a time, and the test moves it
 * on only after it has looked. Only the chat's stream request is sent there
 * (`page.route`); everything else is the real daemon.
 *
 *  1. nothing yet           the line reads "Thinking…", with nothing to open
 *  2. a file is being read  "Reading harbor.xlsx…", and no row is listed
 *  3. the web is searched   "Searching the web for pier 9 hours…"; a press
 *                           shows both rows and the thinking, a second folds
 *  4. the answer flows      "Working for N s · read 1 file, searched the web"
 *  5. the answer lands      the reply's own folded "Worked for …" line
 *
 * At 1280 and at 390 px nothing pans sideways with the rows open.
 * `IJ_LIVE_LINE_OUT=<folder>` writes a screenshot per stage.
 */

const OUT = process.env.IJ_LIVE_LINE_OUT || "";
const composer = (page: Page) => page.getByRole("textbox", { name: "Message" });

async function shot(page: Page, name: string) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

type Frame = [event: string, data: Record<string, unknown>];

const STAGES: Record<string, Frame[]> = {
  reading: [
    ["thinking", { text: "Both files first, then the opening hours." }],
    ["tool_call", { id: "c1", name: "read_file", status: "started", args: { path: "C:\\work\\harbor.xlsx" } }],
  ],
  searching: [
    ["tool_call", { id: "c1", name: "read_file", status: "finished", ok: true, output: "12 rows" }],
    ["tool_call", { id: "c2", name: "web_search", status: "started", args: { query: "pier 9 hours" } }],
  ],
  answering: [
    ["tool_call", { id: "c2", name: "web_search", status: "finished", ok: true, output: "Open 8 to 6" }],
    ["token", { text: "Pier 9 is open from 8 to 6, " }],
    ["token", { text: "and the sheet lists 12 berths." }],
  ],
  done: [["done", { reply: "Pier 9 is open from 8 to 6, and the sheet lists 12 berths.", tools_used: ["read_file", "web_search"] }]],
};

/** A loopback server that answers ONE stream and sends a stage when told. */
async function slowReply(): Promise<{ url: string; stage: (name: keyof typeof STAGES) => void; close: () => Promise<void> }> {
  let res: ServerResponse | null = null;
  const waiting: string[] = [];
  const write = (name: string) => {
    if (!res) return;
    for (const [event, data] of STAGES[name]) res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    if (name === "done") res.end();
  };
  const server: Server = createServer((req, r) => {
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

for (const size of [
  { name: "wide", width: 1280, height: 800 },
  { name: "phone", width: 390, height: 844 },
]) {
  test(`a running reply is one line that opens on a press (${size.name})`, async ({ page }) => {
    const reply = await slowReply();
    try {
      await page.setViewportSize({ width: size.width, height: size.height });
      await page.route("**/chat/stream", (route) =>
        route.request().method() === "POST" ? route.continue({ url: reply.url }) : route.continue(),
      );
      await page.goto("/chat?new=1");
      await expect(composer(page)).toBeVisible({ timeout: 120_000 });
      await composer(page).fill("When does pier 9 open, and how many berths are in harbor.xlsx?");
      await composer(page).press("Enter");

      const live = page.getByTestId("live-work");
      const words = live.getByTestId("live-activity-words");
      const toggle = live.getByTestId("live-activity-toggle");
      const rows = live.getByTestId("work-row");

      // 1. Nothing yet: one plain line, nothing to open.
      await expect(words).toHaveText("Thinking…");
      await expect(toggle).toHaveCount(0);
      await shot(page, `${size.name}-1-thinking`);

      // 2. A file is being read: the line says so; no row is listed.
      reply.stage("reading");
      await expect(words).toHaveText("Reading harbor.xlsx…");
      await expect(toggle).toHaveAttribute("aria-expanded", "false");
      await expect(rows).toHaveCount(0);
      await expect(live.getByTestId("thinking-disclosure")).toHaveCount(0);
      await expect(live.getByTestId("live-work-summary")).toHaveCount(0);
      await shot(page, `${size.name}-2-reading`);

      // 3. The next step: the line turns over; a press shows what is behind it.
      reply.stage("searching");
      await expect(words).toHaveText("Searching the web for pier 9 hours…");
      await expect(rows).toHaveCount(0);
      await shot(page, `${size.name}-3-searching`);
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-expanded", "true");
      await expect(rows).toHaveCount(2);
      await expect(rows.nth(0)).toContainText("harbor.xlsx");
      await expect(rows.nth(1)).toContainText("pier 9 hours");
      await expect(live.getByTestId("thinking-disclosure")).toHaveCount(1);
      await shot(page, `${size.name}-4-open`);
      const pan = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(pan).toBeLessThanOrEqual(0);
      await toggle.click();
      await expect(rows).toHaveCount(0);

      // 4. The answer is being written: the folded line's own count, live.
      reply.stage("answering");
      await expect(words).toHaveText(/^Working(?: for \d+ s)? · read 1 file, searched the web$/);
      await expect(page.getByText("the sheet lists 12 berths.")).toBeVisible();
      await shot(page, `${size.name}-5-answering`);

      // 5. The answer lands: the reply's own folded line takes its place.
      reply.stage("done");
      await expect(page.getByTestId("live-work")).toHaveCount(0, { timeout: 30_000 });
      await expect(page.getByTestId("work-summary").last()).toHaveText(/read 1 file, searched the web$/);
      await shot(page, `${size.name}-6-settled`);
    } finally {
      await reply.close();
    }
  });
}
