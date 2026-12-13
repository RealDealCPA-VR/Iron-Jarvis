import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 32-c (build-out plan R5.26, guardrail G11): the In front line
 * that names the deck open in PowerPoint, and its "Open beside" press, fit a
 * phone and a desktop.
 *
 * In a real browser against the scratch daemon. No PowerPoint runs here and
 * none is asked for: the scratch daemon's own /health is passed through with
 * `powerpoint_open` (and, in one case, `word_open`) set to true in the
 * browser, and GET /office/live/now is answered in the browser with a deck
 * whose name is 87 characters long, so the Office helper never starts. The
 * desktop app's bridge (`window.ironjarvis.excel`) is stood in for by a
 * recorder in the cases that show the press. At 390 × 844 and 1440 × 900:
 * the page never pans sideways, the line and every press sit inside the
 * window, the deck's name truncates inside the line instead of widening it,
 * "Use it in this chat" turns it to "Working with PowerPoint: slide 3 of …",
 * Stop turns it back, and the press reads "Open beside PowerPoint" (just
 * "Open beside" while the line names Word too) and asks the desktop app for
 * the program it names. `IJ_DECK_FIT_LOG=1` prints each case's measurements.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const WEB = `http://127.0.0.1:${process.env.IJ_E2E_WEB_PORT || 8808}`;

const SIZES = [
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

// 87 characters, with the extension: long enough to need truncating on a phone.
const DECK = "Quarterly review for the whole team with every chart and every appendix - final v7.pptx";
const DOC = "Letter.docx";

async function stubNow(route: Route, word: boolean): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  const body = {
    excel: null,
    word: word ? { open: true, document: DOC, words: 6 } : null,
    powerpoint: { open: true, presentation: DECK, slide: 3, unsaved: false, others: 0 },
  };
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

async function programsRun(page: Page, word: boolean): Promise<void> {
  await page.route(`${DAEMON}/health`, async (route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    const json = (await response.json()) as Record<string, unknown>;
    await route.fulfill({ response, json: { ...json, powerpoint_open: true, word_open: word, excel_open: false } });
  });
  await page.route(`${DAEMON}/office/live/now**`, (route) => stubNow(route, word));
}

/** The desktop app's bridge, as preload.js gives it: a recorder. */
async function desktopBridge(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const asked: string[] = [];
    (window as unknown as { __besideAsked: string[] }).__besideAsked = asked;
    (window as unknown as { ironjarvis: unknown }).ironjarvis = {
      excel: {
        openBeside: async (app?: string) => {
          asked.push(app === undefined ? "(none)" : app);
          return { ok: true };
        },
        beside: () => false,
        besideApp: () => "",
        onBeside: () => () => undefined,
      },
    };
  });
}

type Measure = {
  pan: number;
  vw: number;
  line: { left: number; right: number; over: number; width: number };
  deck: { shown: number; full: number };
  presses: { text: string; left: number; right: number; top: number; bottom: number }[];
  vh: number;
};

async function fits(page: Page, label: string): Promise<Measure> {
  const m = await page.evaluate(() => {
    const line = document.querySelector<HTMLElement>("[data-testid='in-front-strip']")!;
    const b = line.getBoundingClientRect();
    const name = document.querySelector<HTMLElement>("[data-testid='in-front-powerpoint'] > span")!;
    const presses = Array.from(line.querySelectorAll<HTMLElement>("button")).map((el) => {
      const e = el.getBoundingClientRect();
      return { text: (el.textContent || el.getAttribute("aria-label") || "").trim(), left: e.left, right: e.right, top: e.top, bottom: e.bottom };
    });
    return {
      pan: document.documentElement.scrollWidth - window.innerWidth,
      vw: window.innerWidth,
      vh: window.innerHeight,
      line: { left: b.left, right: b.right, over: line.scrollWidth - line.clientWidth, width: b.width },
      deck: { shown: name.clientWidth, full: name.scrollWidth },
      presses,
    };
  });
  if (process.env.IJ_DECK_FIT_LOG) console.log(`${label}: ${JSON.stringify(m)}`);
  expect(m.pan, "the page pans sideways").toBeLessThanOrEqual(0);
  expect(m.line.left, "the line starts inside the window").toBeGreaterThanOrEqual(0);
  expect(m.line.right, "the line ends inside the window").toBeLessThanOrEqual(m.vw);
  expect(m.line.over, "the line's words overflow it").toBeLessThanOrEqual(1);
  expect(m.deck.shown, "the deck's name is wider than the line").toBeLessThanOrEqual(m.line.width);
  for (const p of m.presses) {
    expect(p.left, `${p.text} inside the window`).toBeGreaterThanOrEqual(0);
    expect(p.right, `${p.text} inside the window`).toBeLessThanOrEqual(m.vw);
    expect(p.bottom, `${p.text} inside the window`).toBeLessThanOrEqual(m.vh);
  }
  return m;
}

function errorsOf(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  return errors;
}

for (const { width, height } of SIZES) {
  test(`the deck on the In front line fits, on and off, at ${width}×${height}`, async ({ page }) => {
    const errors = errorsOf(page);
    await page.setViewportSize({ width, height });
    await programsRun(page, false);
    await page.goto(`${WEB}/chat`);
    const deck = page.getByTestId("in-front-powerpoint");
    await expect(deck).toBeVisible({ timeout: 90_000 });
    await expect(deck).toContainText(`PowerPoint is open: ${DECK}`);
    // In a browser there is no desktop app: no press to open a window beside.
    await expect(page.getByTestId("excel-now-beside")).toHaveCount(0);
    const off = await fits(page, `off ${width}`);
    if (width === 390) expect(off.deck.shown, "a long name truncates on a phone").toBeLessThan(off.deck.full);

    await page.getByTestId("excel-now-use").click();
    await expect(deck).toContainText(`Working with PowerPoint: slide 3 of ${DECK}`);
    await expect(page.getByTestId("in-front-strip")).toHaveAttribute("data-slides-on", "true");
    await fits(page, `on ${width}`);

    await page.getByTestId("excel-now-stop").click();
    await expect(deck).toContainText(`PowerPoint is open: ${DECK}`);
    await expect(page.getByTestId("in-front-strip")).toHaveAttribute("data-slides-on", "false");
    expect(errors, "page errors").toEqual([]);
  });

  test(`Open beside PowerPoint fits and names the program at ${width}×${height}`, async ({ page }) => {
    const errors = errorsOf(page);
    await page.setViewportSize({ width, height });
    await desktopBridge(page);
    await programsRun(page, false);
    await page.goto(`${WEB}/chat`);
    const press = page.getByTestId("excel-now-beside");
    await expect(press).toBeVisible({ timeout: 90_000 });
    await expect(press).toHaveText("Open beside PowerPoint");
    await fits(page, `beside ${width}`);
    await press.click();
    await expect.poll(() => page.evaluate(() => (window as unknown as { __besideAsked: string[] }).__besideAsked)).toEqual(["powerpoint"]);
    expect(errors, "page errors").toEqual([]);
  });

  test(`with Word open too the press reads Open beside and still fits at ${width}×${height}`, async ({ page }) => {
    const errors = errorsOf(page);
    await page.setViewportSize({ width, height });
    await desktopBridge(page);
    await programsRun(page, true);
    await page.goto(`${WEB}/chat`);
    await expect(page.getByTestId("in-front-word")).toContainText(`Word is open: ${DOC}`, { timeout: 90_000 });
    await expect(page.getByTestId("in-front-powerpoint")).toContainText(`PowerPoint is open: ${DECK}`);
    const press = page.getByTestId("excel-now-beside");
    await expect(press).toHaveText("Open beside");
    await fits(page, `both ${width}`);
    await press.click();
    await expect.poll(() => page.evaluate(() => (window as unknown as { __besideAsked: string[] }).__besideAsked)).toEqual([""]);
    expect(errors, "page errors").toEqual([]);
  });
}
