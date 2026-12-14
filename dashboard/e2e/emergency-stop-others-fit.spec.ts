import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * H-33, LOOKED AT in a real browser at 390 × 844 and 1280 × 800: with
 * Emergency stop on, the line for each of your other computers that holds
 * coding work this computer sent: under the banner on the Autonomy page, and
 * in the strip across every other page (here: Settings).
 *
 * GET /autonomy is the scratch daemon's own answer, passed through with
 * `kill_switch` on and `other_computers` set to four lines in the daemon's
 * own words (harness/peer_code.py `_stop_words`): stopped; partly stopped,
 * partly not asked and not answered, from a computer with a long name; could
 * not be reached; still asking. Nothing is turned on in the scratch daemon
 * and no other computer is asked.
 *
 * At each size: the page never pans sideways, and every line and the strip's
 * Turn off sit inside the window. `IJ_H33_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_H33_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const LONG = "The-workshop-computer-upstairs-by-the-window";
const OTHERS = [
  {
    computer: "Desk",
    state: "stopped",
    words: "Desk stopped the coding work this computer sent it, so it will not start there.",
  },
  {
    computer: LONG,
    state: "no_answer",
    unasked: 3,
    words:
      `${LONG} stopped 1 of the 5 coding tasks this computer sent it, so it will not start there. ` +
      `Iron Jarvis did not ask ${LONG} to stop 3 of the 5 coding tasks this computer sent it (it asks about ` +
      `the newest 50 only), so it may still be running there. ${LONG} did not answer, so Iron Jarvis cannot ` +
      `tell whether 1 of the 5 coding tasks this computer sent it stopped. It may still be running there. ` +
      `To stop it, open Iron Jarvis on ${LONG}: Coding sessions › Tonight, or turn on Emergency stop there.`,
  },
  {
    computer: "Laptop",
    state: "unreached",
    words:
      "Laptop could not be reached, so the coding work this computer sent it was not stopped. It may still be " +
      "running there, or start when Laptop is back. To stop it, open Iron Jarvis on Laptop: Coding sessions › " +
      "Tonight, or turn on Emergency stop there.",
  },
  {
    computer: "Studio",
    state: "asking",
    words: "Asking Studio to stop the coding work this computer sent it…",
  },
];

/** The daemon's own GET /autonomy, with Emergency stop on and the four lines. */
async function stopOn(route: Route): Promise<void> {
  if (route.request().method() !== "GET") {
    await route.fallback();
    return;
  }
  const resp = await route.fetch();
  const json = (await resp.json()) as Record<string, unknown>;
  json.kill_switch = true;
  json.other_computers = OTHERS;
  await route.fulfill({ response: resp, json });
}

type Fit = {
  scrollWidth: number;
  clientWidth: number;
  innerHeight: number;
  boxes: { sel: string; left: number; right: number; top: number; bottom: number; height: number }[];
};

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        return {
          sel,
          left: Math.round(r.left),
          right: Math.round(r.right),
          top: Math.round(r.top),
          bottom: Math.round(r.bottom),
          height: Math.round(r.height),
        };
      }),
    );
    return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, innerHeight: window.innerHeight, boxes };
  }, selectors);
}

function inside(f: Fit, what: string, want: string[]): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  for (const sel of want) expect(f.boxes.some((b) => b.sel === sel), `${what}: ${sel} is on the page`).toBe(true);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} ends inside the window`).toBeLessThanOrEqual(f.clientWidth);
  }
}

async function keep(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

for (const size of SIZES) {
  test(`the Autonomy page's lines for the other computers fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.route(`${DAEMON}/autonomy`, stopOn);
    await page.goto("/autonomy");
    const lines = page.getByTestId("kill-switch-other");
    await expect(lines).toHaveCount(OTHERS.length, { timeout: 90_000 });
    for (const [i, o] of OTHERS.entries()) await expect(lines.nth(i)).toHaveText(o.words);
    await expect(lines.nth(1)).toHaveAttribute("data-state", "no_answer");
    await page.getByTestId("kill-switch-others").scrollIntoViewIfNeeded();
    const want = ["[data-testid='kill-switch-others']", "[data-testid='kill-switch-other']",
      "[data-testid='kill-switch-scope']"];
    const f = await fit(page, want);
    await keep(page, `autonomy-${size.width}`, f);
    inside(f, `Autonomy ${size.width}`, want);
  });

  test(`the strip's lines for the other computers fit at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.route(`${DAEMON}/autonomy`, stopOn);
    await page.goto("/settings");
    const strip = page.getByTestId("emergency-stop-strip");
    await expect(strip).toBeVisible({ timeout: 90_000 });
    const lines = page.getByTestId("emergency-stop-other");
    await expect(lines).toHaveCount(OTHERS.length);
    for (const [i, o] of OTHERS.entries()) await expect(lines.nth(i)).toHaveText(o.words);
    await expect(page.getByTestId("emergency-stop-turn-off")).toBeVisible();
    const want = ["[data-testid='emergency-stop-strip']", "[data-testid='emergency-stop-other']",
      "[data-testid='emergency-stop-turn-off']"];
    const f = await fit(page, want);
    await keep(page, `strip-${size.width}`, f);
    inside(f, `strip ${size.width}`, want);
    // Turn off is in the window as the page opens, never below the fold.
    const off = f.boxes.find((b) => b.sel === "[data-testid='emergency-stop-turn-off']");
    expect(off?.bottom ?? Infinity, `strip ${size.width}: Turn off is in the window`).toBeLessThanOrEqual(f.innerHeight);
  });
}
