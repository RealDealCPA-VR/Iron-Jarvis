import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 07-a ("the Jarvis browser exists, and you sign in to it
 * yourself"), LOOKED AT in a real browser at 390 × 844 and 1280 × 800: the
 * Jarvis browser's card on Settings › Connections › Your browser.
 *
 *  1. As someone who does nothing differently sees it: Off, no sites.
 *  2. Set to "Read and act (each action asks)" from the card's own choice
 *     (the one settings writer), with two sites kept by the daemon's own
 *     route (PATCH /browser/jarvis/sites/{host}), one of them a long name.
 *  3. Forget's first press on the long one: its longer words ("Forget? This
 *     can't be undone"). The second press is never made: Forget clears the
 *     site's cookies in the Jarvis browser, which this check has no reason
 *     to start.
 *
 * Nothing here starts Edge: the card's live view reads GET
 * /browser/jarvis/view, which never starts it.
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth),
 * every part of the card sits inside the window, and no visible element of
 * the card is past the right edge. `IJ_JB_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case. The cases run in order (1 at both
 * sizes, then 2 and 3): the daemon's state carries from one to the next.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_JB_FIT_OUT || "";
const PAGE = "/settings?section=connections-browser";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const SHORT = "portal.example.com";
const LONG = "accounts.northwind-document-delivery-and-fax-line.example.com";

type Fit = {
  scrollWidth: number;
  clientWidth: number;
  past: number;
  pastSample: string[];
  boxes: { sel: string; left: number; right: number; width: number }[];
};

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const cw = de.clientWidth;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        return { sel, left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) };
      }),
    );
    let past = 0;
    const pastSample: string[] = [];
    const card = document.querySelector('[data-testid="jarvis-browser"]');
    for (const el of card ? card.querySelectorAll("*") : []) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none") continue;
      if (r.right > cw + 0.5 || r.left < -0.5) {
        past += 1;
        if (pastSample.length < 8) {
          const id = el.getAttribute("data-testid") || "";
          pastSample.push(`${el.tagName.toLowerCase()}${id ? `[${id}]` : ""} ${Math.round(r.left)}..${Math.round(r.right)}`);
        }
      }
    }
    return { scrollWidth: de.scrollWidth, clientWidth: cw, past, pastSample, boxes };
  }, selectors);
}

function inside(f: Fit, what: string): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  expect(f.boxes.length, `${what}: measured something`).toBeGreaterThan(0);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} left`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} right`).toBeLessThanOrEqual(f.clientWidth);
  }
  expect(f.past, `${what}: card elements past an edge ${f.pastSample.join(", ")}`).toBe(0);
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

const errors: string[] = [];

async function openCard(page: Page, size: { width: number; height: number }) {
  page.on("pageerror", (e) => errors.push(`${size.width}: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`${size.width} console: ${m.text()}`);
  });
  await page.setViewportSize(size);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(PAGE);
  const card = page.getByTestId("jarvis-browser");
  await expect(card).toBeVisible({ timeout: 180_000 });
  await card.scrollIntoViewIfNeeded();
  return card;
}

const PARTS = [
  '[data-testid="jarvis-browser"]',
  '[data-testid="jarvis-browser-open"]',
  '[data-testid="jarvis-browser-access"]',
  '[data-testid="jarvis-browser-sites"]',
  '[data-testid="jarvis-browser-view"]',
  '[data-testid="jarvis-browser-calm-note"]',
];

test.describe.serial("the Jarvis browser's card fits the window", () => {
  for (const size of SIZES) {
    test(`as someone who does nothing sees it, ${size.width} × ${size.height}`, async ({ page }) => {
      const card = await openCard(page, size);
      await expect(page.getByTestId("jarvis-browser-access")).toHaveValue("off");
      await expect(card).toContainText("No sites yet.");
      await expect(page.getByTestId("jarvis-browser-open")).toBeInViewport();
      const f = await fit(page, PARTS);
      await save(page, `off-${size.width}`, f);
      inside(f, `Off, ${size.width}`);
    });
  }

  test("set to Read and act, with two sites", async ({ request }) => {
    for (const host of [SHORT, LONG]) {
      const r = await request.patch(`${DAEMON}/browser/jarvis/sites/${encodeURIComponent(host)}`, {
        data: { access: "act" },
      });
      expect(r.ok(), `${host}: ${await r.text()}`).toBe(true);
    }
  });

  for (const size of SIZES) {
    test(`with two sites, then Forget's first press, ${size.width} × ${size.height}`, async ({ page }) => {
      await openCard(page, size);
      const choice = page.getByTestId("jarvis-browser-access");
      if ((await choice.inputValue()) !== "interactive") {
        await choice.selectOption("interactive");
        await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
      }
      await expect(choice).toHaveValue("interactive");
      await expect(page.getByTestId(`jarvis-browser-site-${LONG}`)).toBeVisible();
      await expect(page.getByTestId(`jarvis-browser-site-${SHORT}`)).toBeVisible();
      const parts = [
        ...PARTS,
        `[data-testid="jarvis-browser-site-${SHORT}"]`,
        `[data-testid="jarvis-browser-site-${LONG}"]`,
        `[data-testid="jarvis-browser-site-${LONG}"] input`,
        `[data-testid="jarvis-browser-forget-${LONG}"]`,
      ];
      const f = await fit(page, parts);
      await save(page, `sites-${size.width}`, f);
      inside(f, `Two sites, ${size.width}`);

      const forget = page.getByTestId(`jarvis-browser-forget-${LONG}`);
      await forget.click();
      await expect(forget).toContainText("Forget? This can't be undone");
      const g = await fit(page, parts);
      await save(page, `forget-armed-${size.width}`, g);
      inside(g, `Forget armed, ${size.width}`);
    });
  }

  test("no page error or console error in any case", async () => {
    if (OUT) {
      mkdirSync(OUT, { recursive: true });
      writeFileSync(join(OUT, "errors.json"), JSON.stringify(errors, null, 2));
    }
    expect(errors).toEqual([]);
  });
});
