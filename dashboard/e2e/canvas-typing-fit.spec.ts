import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * Next leaps 34-b (R4.30), LOOKED AT in a real browser at 390 × 844 (touch,
 * as a phone) and 1280 × 800 (line 7 of "The check before each release
 * ships"): the canvas beside the chat, against the scratch daemon's REAL
 * document routes (a fresh home; a Word document made for the run in a
 * folder of its own under the system's temporary folder, removed after).
 *
 *  1. Typing into a paragraph (two taps on the phone, a double-click on the
 *     wide screen) and into a table cell, saved with Enter: the file itself
 *     changes and the canvas shows it.
 *  2. The Versions list: who made each version, its words (never a part's
 *     id), Compare and Restore this version.
 *  3. Compare: "Version 3 compared with version 2", +1 −1, then Back to the
 *     canvas.
 *
 * At each step: the page never pans sideways, and the canvas, the typing
 * element, every list row and its presses, and the compared lines sit inside
 * the window. Nothing else is stubbed and nothing starts a model, a coding
 * tool or Word. `IJ_34B_FIT_OUT=<folder>` writes the measurements and a
 * screenshot per step.
 */

const OUT = process.env.IJ_34B_FIT_OUT || "";
const REPO = join(__dirname, "..", "..");

const MAKE_REPORT = `
import sys, docx
d = docx.Document()
d.add_heading("Quarterly report", level=1)
p = d.add_paragraph()
p.add_run("Fees are ")
b = p.add_run("100")
b.bold = True
p.add_run(" a month for the shop, its website and the long list of small jobs that come with them.")
t = d.add_table(rows=2, cols=3)
for r, row in enumerate([["Item", "First quarter", "Second quarter"], ["Fees", "100", "200"]]):
    for c, v in enumerate(row):
        t.cell(r, c).text = v
d.add_paragraph("Closing words.")
d.save(sys.argv[1])
`;

let work = "";

test.beforeAll(() => {
  work = mkdtempSync(join(tmpdir(), "ij-34b-canvas-"));
});

test.afterAll(() => {
  if (work) rmSync(work, { recursive: true, force: true });
});

function report(name: string): string {
  const path = join(work, name);
  execFileSync("uv", ["run", "--no-sync", "python", "-c", MAKE_REPORT, path], { cwd: REPO, stdio: "pipe" });
  return path;
}

type Box = { sel: string; left: number; right: number; text: string };
type Fit = { scrollWidth: number; clientWidth: number; boxes: Box[] };

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)]
        .filter((el) => (el as HTMLElement).offsetParent !== null || el === document.body)
        .map((el) => {
          const r = el.getBoundingClientRect();
          return { sel, left: Math.round(r.left), right: Math.round(r.right), text: (el.textContent || "").slice(0, 80) };
        }),
    );
    return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, boxes };
  }, selectors);
}

function inside(f: Fit, what: string, want: string[]): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  for (const sel of want) expect(f.boxes.some((b) => b.sel === sel), `${what}: ${sel} is on the page`).toBe(true);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} "${b.text}" starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} "${b.text}" ends inside the window`).toBeLessThanOrEqual(f.clientWidth);
  }
}

async function keep(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

/** Two taps on one spot of the screen, as a thumb does (the second lands
 *  where the first did, whatever the page drew in between). */
async function twoTaps(page: Page, target: Locator): Promise<void> {
  await target.scrollIntoViewIfNeeded();
  const b = await target.boundingBox();
  expect(b, "the part is on the screen").toBeTruthy();
  const x = b!.x + Math.min(24, b!.width / 2);
  const y = b!.y + b!.height / 2;
  await page.touchscreen.tap(x, y);
  await page.touchscreen.tap(x, y);
}

const SIZES = [
  { width: 390, height: 844, touch: true },
  { width: 1280, height: 800, touch: false },
] as const;

for (const size of SIZES) {
  test.describe(`at ${size.width} px`, () => {
    test.use({ viewport: { width: size.width, height: size.height }, hasTouch: size.touch });

    test(`typing, the Versions list and Compare fit at ${size.width} px`, async ({ page }) => {
      const path = report(`report-${size.width}.docx`);
      const thrown: string[] = [];
      const said: string[] = [];
      page.on("pageerror", (e) => thrown.push(String(e)));
      page.on("console", (m) => {
        if (m.type() === "error") said.push(m.text());
      });
      await page.goto("/chat");
      await expect(page.locator("textarea").first()).toBeVisible({ timeout: 120_000 });
      // The chat page opens a Word document on the canvas when asked to
      // (lib/sourceLink's open request, with no place in it).
      await page.evaluate((p) => {
        window.dispatchEvent(new CustomEvent("ij:open-place", { detail: { path: p }, cancelable: true }));
      }, path);
      const canvas = page.getByTestId("doc-canvas");
      await expect(canvas).toBeVisible({ timeout: 60_000 });
      await expect(canvas.locator('[data-block="p:1"]')).toHaveText("Quarterly report");
      const opened = ["[data-testid='doc-canvas']", "[data-block]"];
      const f0 = await fit(page, opened);
      await keep(page, `canvas-${size.width}`, f0);
      inside(f0, `canvas ${size.width}`, opened);

      // 1. A paragraph: two taps on the phone, a double-click on the wide screen.
      const para = canvas.locator('[data-block="p:2"]');
      if (size.touch) await twoTaps(page, para);
      else await para.dblclick();
      const typing = canvas.locator("[data-typing]");
      await expect(typing).toBeVisible();
      await expect(typing).toBeFocused();
      const typed = ["[data-testid='doc-canvas']", "[data-typing]"];
      const f1 = await fit(page, typed);
      await keep(page, `typing-${size.width}`, f1);
      inside(f1, `typing ${size.width}`, typed);
      await page.keyboard.press("Control+End");
      await page.keyboard.type(" Paid in advance.");
      await page.keyboard.press("Enter");
      await expect(canvas.locator("[data-typing]")).toHaveCount(0);
      await expect(para).toContainText("Paid in advance.", { timeout: 30_000 });
      await expect(canvas).toContainText("Version 2 of 2", { timeout: 30_000 });

      // A table cell.
      const cell = canvas.locator('[data-block="t:1"] td').nth(4);
      await expect(cell).toHaveText("100");
      if (size.touch) await twoTaps(page, cell);
      else await cell.dblclick();
      await expect(canvas.locator("td[data-typing]")).toBeVisible();
      await page.keyboard.press("Control+A");
      await page.keyboard.type("120");
      await page.keyboard.press("Enter");
      await expect(canvas.locator("[data-typing]")).toHaveCount(0);
      await expect(canvas.locator('[data-block="t:1"] td').nth(4)).toHaveText("120", { timeout: 30_000 });
      await expect(canvas).toContainText("Version 3 of 3", { timeout: 30_000 });

      // 2. The Versions list.
      await canvas.getByRole("button", { name: "Versions" }).click();
      const list = page.getByTestId("canvas-version-list");
      await expect(list).toBeVisible();
      const rows = list.getByRole("listitem");
      await expect(rows).toHaveCount(3);
      await expect(rows.nth(0)).toContainText("yours");
      await expect(rows.nth(0)).toContainText("typed into the table, row 2, column 2");
      await expect(rows.nth(1)).toContainText('typed into a paragraph ("Fees are 100 a month for the shop, its…")');
      await expect(rows.nth(2)).toContainText("as it was before the first change here");
      expect(await list.textContent()).not.toMatch(/\b[ptxl]:\d/);
      const listed = [
        "[data-testid='canvas-version-list']",
        "[data-testid='canvas-version-list'] [role='listitem']",
        "[data-testid='canvas-version-list'] button",
      ];
      const f2 = await fit(page, listed);
      await keep(page, `versions-${size.width}`, f2);
      inside(f2, `versions ${size.width}`, listed);

      // 3. Compare the newest with the one before it.
      await rows.nth(0).getByRole("button", { name: "Compare" }).click();
      const compare = page.getByTestId("canvas-compare");
      await expect(compare).toBeVisible();
      await expect(compare).toContainText("Version 3 compared with version 2");
      await expect(compare.locator('[data-kind="removed"]')).toHaveCount(1);
      await expect(compare.locator('[data-kind="added"]')).toHaveCount(1);
      await expect(compare.locator('[data-kind="added"]')).toContainText("Fees | 120 | 200");
      const compared = ["[data-testid='canvas-compare']", "[data-testid='canvas-compare'] [data-kind]", "[data-testid='canvas-compare'] button"];
      const f3 = await fit(page, compared);
      await keep(page, `compare-${size.width}`, f3);
      inside(f3, `compare ${size.width}`, compared);
      await compare.getByRole("button", { name: "Back to the canvas" }).click();
      await expect(compare).toHaveCount(0);

      // Restore the first version: the file as it was, as version 4.
      await rows.nth(2).getByRole("button", { name: "Restore this version" }).click();
      await expect(canvas).toContainText("Version 4 of 4", { timeout: 30_000 });
      await expect(para).not.toContainText("Paid in advance.");
      await expect(canvas.locator('[data-block="t:1"] td').nth(4)).toHaveText("100");
      const f4 = await fit(page, listed);
      await keep(page, `restored-${size.width}`, f4);
      inside(f4, `restored ${size.width}`, listed);
      if (OUT) writeFileSync(join(OUT, `console-${size.width}.json`), JSON.stringify({ thrown, said }, null, 2));
      expect(thrown, "no error thrown on the page").toEqual([]);
    });
  });
}
