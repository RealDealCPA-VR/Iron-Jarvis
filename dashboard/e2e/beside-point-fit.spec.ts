import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 38-c (build-out plan R5.32, the check before each release, line
 * 7): Chat beside's **Point** LOOKED AT in a real browser (Edge) at 390 × 844
 * and 1440 × 900, on the Schedules page of the scratch stack
 * (playwright.config: its own fresh home and port, the offline demo model).
 *
 * The Schedules list is served to the page (two rows, one failed) so nothing
 * is written into the scratch daemon's schedules; the reply's stream is
 * answered in the browser with one `done` frame, and its request body is
 * read. The clicks are the browser's own (trusted) clicks:
 *
 *  1. Point, then a DOUBLE click on the KNOB of the Monday row's Pause
 *     switch (an aria-hidden part, where the browser's own click lands on
 *     the knob itself; the second click comes after the first has picked):
 *     the page sends nothing (no write to /schedules), the switch is not
 *     switched, the chip names the row; then Point again and a click on the ICON of the row's
 *     Rehearse (lucide draws it aria-hidden): no rehearsal starts (nothing
 *     sent to /rehearsals), the chip names the row again;
 *  2. on a phone the sheet steps aside while it waits, and its bar sits at
 *     the foot of the window; md and up the line sits in the panel;
 *  3. the message sent carries `pointed` (the row, `dashboard: true`) and
 *     the sent message's line names it;
 *  4. (md and up) a frame put in the page (an app's preview) takes a click,
 *     takes none while pointing, and takes clicks again once the pick ends.
 *
 * At each size the page never pans sideways and every measured part is
 * inside the window with no word overflowing it. `IJ_POINT_OUT=<folder>`
 * writes the measurements and a screenshot per stage.
 */

const OUT = process.env.IJ_POINT_OUT || "";
const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;

const SIZES = [
  { name: "phone", width: 390, height: 844 },
  { name: "wide", width: 1440, height: 900 },
] as const;

const SCHEDULES = {
  schedules: [
    {
      name: "Monday backup of the shared project folder",
      cron: "0 9 * * 1",
      kind: "task",
      enabled: true,
      next_run: null,
      last_run: "2026-12-07T09:00:00",
      last_status: "failed",
      last_detail: "The folder was not found",
      payload_json: JSON.stringify({ task: "Back up the shared project folder" }),
    },
    {
      name: "Friday prices",
      cron: "0 8 * * 5",
      kind: "task",
      enabled: true,
      next_run: null,
      last_run: "2026-12-11T08:00:00",
      last_status: "ok",
      payload_json: JSON.stringify({ task: "Read this week's prices" }),
    },
  ],
};

type Fit = {
  pan: number;
  vw: number;
  vh: number;
  boxes: { id: string; left: number; right: number; top: number; bottom: number; over: number }[];
};

async function fit(page: Page, selector: string): Promise<Fit> {
  return page.evaluate((sel) => {
    const els = Array.from(document.querySelectorAll<HTMLElement>(sel)).filter((el) => {
      const b = el.getBoundingClientRect();
      return b.width > 0 && b.height > 0;
    });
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

function inside(f: Fit, what: string, least = 1): void {
  expect(f.pan, `${what}: the page pans sideways`).toBeLessThanOrEqual(0);
  expect(f.boxes.length, `${what}: nothing to measure`).toBeGreaterThanOrEqual(least);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vw);
    expect(b.top, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.bottom, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vh);
    expect(b.over, `${what}: ${b.id}'s words overflow it`).toBeLessThanOrEqual(1);
  }
}

async function record(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
}

function json(route: Route, body: unknown) {
  return route.fulfill({
    status: 200,
    contentType: "application/json",
    headers: { "Access-Control-Allow-Origin": "*" },
    body: JSON.stringify(body),
  });
}

for (const size of SIZES) {
  test(`Point: a row picked by a real click rides the next message (${size.name})`, async ({ page }) => {
    const errors: string[] = [];
    const writes: string[] = [];
    const bodies: Record<string, unknown>[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("request", (r) => {
      if (r.method() !== "GET" && r.method() !== "OPTIONS" && /\/(schedules|rehearsals)/.test(r.url())) writes.push(`${r.method()} ${r.url()}`);
    });
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.addInitScript(() => window.localStorage.setItem("ij.beside.open", "1"));
    await page.route(new RegExp(`^${DAEMON}/schedules(\\?.*)?$`), (route) =>
      route.request().method() === "GET" ? json(route, SCHEDULES) : route.continue(),
    );
    // A rehearsal the page would start is answered here, never by the
    // scratch daemon (the request is still counted above).
    await page.route(new RegExp(`^${DAEMON}/rehearsals`), (route) =>
      route.request().method() === "POST"
        ? route.fulfill({ status: 409, contentType: "application/json", headers: { "Access-Control-Allow-Origin": "*" }, body: "{}" })
        : route.continue(),
    );
    await page.route("**/chat/stream", (route) => {
      if (route.request().method() !== "POST") return route.continue();
      bodies.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        headers: { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" },
        body: `event: done\ndata: ${JSON.stringify({ reply: "It could not find the shared project folder." })}\n\n`,
      });
    });
    await page.goto("/schedules");
    // The dev server's own indicator badge sits over the foot of a phone's
    // sheet (it is not in the packaged app); two specs hide it the same way.
    await page.addStyleTag({ content: "nextjs-portal { display: none !important; }" });
    const panel = page.getByTestId("chat-beside");
    await expect(panel).toBeVisible({ timeout: 90_000 });
    const monday = page.getByRole("row", { name: /Monday backup/ });
    await expect(monday).toBeVisible({ timeout: 60_000 });

    // 1. Point: the line (md and up) or the bar (a phone) says what to do.
    await page.getByTestId("chat-beside-point").click();
    if (size.width < 768) {
      await expect(panel).toBeHidden();
      const bar = page.getByTestId("chat-beside-point-bar");
      await expect(bar).toBeVisible();
      const f = await fit(page, "[data-testid='chat-beside-point-bar'], [data-testid='chat-beside-point-bar'] button");
      await record(page, `${size.name}-1-pointing`, f);
      inside(f, `${size.name} pointing`, 2);
      const box = await bar.boundingBox();
      expect(box!.y + box!.height, "the bar sits at the foot of the window").toBeGreaterThan(size.height - 40);
    } else {
      await expect(page.getByTestId("chat-beside-pointing")).toBeVisible();
      await expect(page.getByTestId("chat-beside-point-bar")).toBeHidden();
      // The row under the pointer is outlined.
      await monday.hover();
      const outline = page.getByTestId("beside-point-box");
      await expect(outline).toBeVisible();
      const [o, r] = [await outline.boundingBox(), await monday.boundingBox()];
      expect(Math.abs(o!.x + 3 - r!.x), "the outline is around the row").toBeLessThanOrEqual(2);
      // The table scrolls sideways inside its card: the outline stops at the
      // card's edge and never runs under the panel.
      const card = await page.locator("section.card-surface", { has: monday }).boundingBox();
      const side = await panel.boundingBox();
      expect(o!.x + o!.width, "the outline stops at the card").toBeLessThanOrEqual(card!.x + card!.width + 4);
      expect(o!.x + o!.width, "the outline stays off the panel").toBeLessThanOrEqual(side!.x);
      const f = await fit(page, "[data-testid='chat-beside'], [data-testid='chat-beside-pointing'], [data-testid='chat-beside-point']");
      await record(page, `${size.name}-1-pointing`, f);
      inside(f, `${size.name} pointing`, 3);
    }

    // A real DOUBLE click on the KNOB of the row's own Pause switch
    // (aria-hidden): the first click picks, and the second (counted 2, then
    // `dblclick`) comes after the pick has ended. The page writes nothing and
    // the switch is not switched.
    const pause = monday.getByRole("switch");
    const knob = pause.locator("[aria-hidden='true']").first();
    await expect(knob).toBeVisible();
    const checked = await pause.getAttribute("aria-checked");
    await knob.dblclick();
    const chip = page.getByTestId("chat-beside-pointed");
    await expect(chip).toBeVisible();
    await expect(chip).toHaveText("Pointing at “Monday backup of the shared project folder”");
    await expect(panel).toBeVisible();
    await expect(pause).toHaveAttribute("aria-checked", checked ?? "");
    expect(writes, "the double click on the knob reached the page").toEqual([]);

    // Point again, and a real click on the ICON of the row's Rehearse: no
    // rehearsal starts, and the chip names the row.
    await page.getByTestId("chat-beside-pointed-remove").click();
    await expect(chip).toBeHidden();
    await page.getByTestId("chat-beside-point").click();
    const icon = monday.locator("[data-testid^='schedule-rehearse-'] svg").first();
    await expect(icon).toHaveAttribute("aria-hidden", "true");
    await icon.click();
    await expect(chip).toHaveText("Pointing at “Monday backup of the shared project folder”");
    await expect(panel).toBeVisible();
    expect(writes, "the click on the icon reached the page").toEqual([]);
    const f2 = await fit(page, "[data-testid='chat-beside'], [data-testid='chat-beside-pointed'], [data-testid='chat-beside-box'], [data-testid='chat-beside-point'], [data-testid='chat-beside-send']");
    await record(page, `${size.name}-2-chip`, f2);
    inside(f2, `${size.name} chip`, 4);

    // 2. The message carries the row; the sent message names it.
    await page.getByTestId("chat-beside-box").fill("why did this one fail?");
    await page.getByTestId("chat-beside-box").press("Enter");
    await expect(page.getByText("It could not find the shared project folder.")).toBeVisible({ timeout: 30_000 });
    expect(bodies.length).toBe(1);
    const pointed = bodies[0].pointed as Record<string, unknown>;
    expect(pointed).toMatchObject({ role: "row", tag: "tr", url: "/schedules", dashboard: true });
    expect(pointed.name).toBe("Monday backup of the shared project folder");
    expect(String(pointed.text)).toContain("The folder was not found");
    await expect(chip).toBeHidden();
    const f3 = await fit(page, "[data-testid='chat-beside'], [data-testid='chat-beside-pointed-at']");
    await record(page, `${size.name}-3-sent`, f3);
    inside(f3, `${size.name} sent`, 2);

    // 4. A frame inside the page (an app's preview) takes no click while
    // pointing; once the pick is over it takes them again. Md and up, where
    // the panel sits beside the page and never covers the frame.
    if (size.width >= 768) {
      await page.evaluate(() => {
        const host = document.createElement("div");
        host.style.padding = "8px";
        const frame = document.createElement("iframe");
        frame.setAttribute("data-testid", "e2e-frame");
        frame.style.cssText = "width:240px;height:120px;border:1px solid";
        frame.srcdoc = "<p>In the frame</p>";
        host.appendChild(frame);
        document.getElementById("main-content")?.prepend(host);
      });
      const frame = page.getByTestId("e2e-frame");
      const inFrame = page.frameLocator("[data-testid='e2e-frame']").locator("p");
      await expect(inFrame).toBeVisible();
      // The frame counts every click that lands anywhere inside it.
      await inFrame.evaluate(() =>
        window.addEventListener(
          "click",
          () => {
            const w = window as unknown as { __clicks?: number };
            w.__clicks = (w.__clicks ?? 0) + 1;
          },
          true,
        ),
      );
      const clicksInFrame = () => inFrame.evaluate(() => (window as unknown as { __clicks?: number }).__clicks ?? 0);
      await frame.scrollIntoViewIfNeeded();
      const fb = (await frame.boundingBox())!;
      // The premise: with no pick (and the last pick's gesture over), a click
      // there acts inside the frame.
      await expect(page.locator("html")).not.toHaveAttribute("data-ij-point-settling");
      await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2);
      await expect.poll(clicksInFrame).toBe(1);
      await page.getByTestId("chat-beside-point").click();
      await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2);
      // What the click did instead: it pointed at the frame's place, or it was
      // kept and the pick goes on. Either way, nothing inside the frame ran.
      await expect(page.getByTestId("chat-beside-pointing").or(chip)).toBeVisible();
      expect(await clicksInFrame(), "a click on the frame while pointing acted inside it").toBe(1);
      if (await chip.isVisible()) await page.getByTestId("chat-beside-pointed-remove").click();
      else await page.keyboard.press("Escape");
      await expect(page.locator("html")).not.toHaveAttribute("data-ij-pointing");
      await expect(page.locator("html")).not.toHaveAttribute("data-ij-point-settling");
      await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2);
      await expect.poll(clicksInFrame).toBe(2);
    }
    expect(writes).toEqual([]);
    expect(errors, "page errors").toEqual([]);
  });
}
