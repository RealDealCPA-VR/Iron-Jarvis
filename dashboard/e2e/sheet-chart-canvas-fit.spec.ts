import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * Next leaps 34-c (R5.28), LOOKED AT in a real browser at 390 × 844 (touch,
 * as a phone) and 1280 × 800 (line 7 of "The check before each release
 * ships"): the sheet canvas and the chart canvas beside the chat, against
 * the scratch daemon's REAL routes (a fresh home; the workbooks and the chart
 * made for the run in a folder of their own under the system's temporary
 * folder, removed after).
 *
 *  1. A workbook as cells: select a range (press and drag with the mouse,
 *     at both sizes), and the line
 *     under the sheet says what is selected.
 *  2. Type into a cell (two taps on the phone, a double-click on the wide
 *     screen), saved with Enter: the file itself changes and the canvas
 *     shows it as a new version.
 *  3. A refused save: the workbook changes on disk while a cell is being
 *     typed into; the save is refused in words and what was typed can be
 *     copied.
 *  4. A workbook holding a chart (locked: "change it in Excel") and one too
 *     big to change on the canvas: one line each, no typing.
 *  5. A chart file: the chart, then "Select this chart".
 *
 * At each step: the page never pans sideways, and the canvas, its lines and
 * presses sit inside the window (the grid scrolls inside its own box).
 * Nothing else is stubbed and nothing starts a model, a coding tool or Excel.
 * `IJ_34C_FIT_OUT=<folder>` writes the measurements and a screenshot per step.
 */

const OUT = process.env.IJ_34C_FIT_OUT || "";
const REPO = join(__dirname, "..", "..");

const MAKE = `
import json, sys
from pathlib import Path
import openpyxl
kind, path = sys.argv[1], Path(sys.argv[2])
if kind == "chart":
    path.write_text(json.dumps({"type": "bar", "title": "Sales by quarter", "unit": "",
        "labels": ["Q1", "Q2", "Q3", "Q4"],
        "series": [{"name": "Shop", "values": [10, 12, 9, 14]}, {"name": "Website", "values": [4, 6, 8, 7]}]}),
        encoding="utf-8")
    raise SystemExit
if kind == "big":
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Data")
    for r in range(1, 5001):
        ws.append([r if c % 3 else f"item {r} {c}" for c in range(20)])
    wb.save(path)
    raise SystemExit
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Data"
rows = [("Item", "First quarter", "Second quarter", "Third quarter"),
        ("Fees for the shop and its website", 100, 200, 300), ("Costs", 50, 60, 70), ("Other", 7, 8, 9)]
for row in rows:
    ws.append(row)
ws["A5"], ws["B5"], ws["C5"], ws["D5"] = "Total", "=SUM(B2:B4)", "=SUM(C2:C4)", "=SUM(D2:D4)"
for c in "EFGHIJKL":
    ws[f"{c}1"] = f"Column {c}"
wb.create_sheet("Notes")["A1"] = "Keep this"
if kind == "chart-in-book":
    from openpyxl.chart import BarChart, Reference
    ch = BarChart()
    ch.add_data(Reference(ws, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    ws.add_chart(ch, "F7")
if kind == "changed":
    wb = openpyxl.load_workbook(path)
    wb["Data"]["A3"] = "Costs (changed elsewhere)"
wb.save(path)
`;

let work = "";

test.beforeAll(() => {
  work = mkdtempSync(join(tmpdir(), "ij-34c-canvas-"));
});

test.afterAll(() => {
  if (work) rmSync(work, { recursive: true, force: true });
});

function make(kind: string, name: string): string {
  const path = join(work, name);
  execFileSync("uv", ["run", "--no-sync", "python", "-c", MAKE, kind, path], { cwd: REPO, stdio: "pipe" });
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

async function twoTaps(page: Page, target: Locator): Promise<void> {
  await target.scrollIntoViewIfNeeded();
  const b = await target.boundingBox();
  expect(b, "the cell is on the screen").toBeTruthy();
  const x = b!.x + Math.min(24, b!.width / 2);
  const y = b!.y + b!.height / 2;
  await page.touchscreen.tap(x, y);
  await page.touchscreen.tap(x, y);
}

async function openOnCanvas(page: Page, path: string): Promise<void> {
  await page.evaluate((p) => {
    window.dispatchEvent(new CustomEvent("ij:open-place", { detail: { path: p }, cancelable: true }));
  }, path);
}

/** Press one cell and drag to another with the mouse. */
async function drag(page: Page, from: Locator, to: Locator): Promise<void> {
  const a = (await from.boundingBox())!;
  const b = (await to.boundingBox())!;
  await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
  await page.mouse.down();
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 4 });
  await page.mouse.up();
}

const SHEET = [
  "[data-testid='sheet-canvas']",
  "[data-testid='sheet-grid']",
  "[data-testid='sheet-canvas'] button",
];

const SIZES = [
  { width: 390, height: 844, touch: true },
  { width: 1280, height: 800, touch: false },
] as const;

for (const size of SIZES) {
  test.describe(`at ${size.width} px`, () => {
    test.use({ viewport: { width: size.width, height: size.height }, hasTouch: size.touch });

    test(`the sheet and chart canvases fit at ${size.width} px`, async ({ page }) => {
      const book = make("book", `book-${size.width}.xlsx`);
      const thrown: string[] = [];
      const said: string[] = [];
      page.on("pageerror", (e) => thrown.push(String(e)));
      page.on("console", (m) => {
        if (m.type() === "error") said.push(m.text());
      });
      await page.goto("/chat");
      await expect(page.locator("textarea").first()).toBeVisible({ timeout: 120_000 });
      // The dev server's own badge is not the app: it would sit over a press.
      await page.addStyleTag({ content: "nextjs-portal { display: none !important; }" });
      await openOnCanvas(page, book);
      const canvas = page.getByTestId("sheet-canvas");
      await expect(canvas).toBeVisible({ timeout: 60_000 });
      const cell = (name: string) => canvas.locator(`[data-cell="${name}"]`);
      await expect(cell("B5")).toHaveText("157");
      const f0 = await fit(page, SHEET);
      await keep(page, `sheet-${size.width}`, f0);
      inside(f0, `sheet ${size.width}`, SHEET);

      // 1. Select a range (down column A: the narrow panel shows it whole).
      await drag(page, cell("A2"), cell("A4"));
      const selected = page.getByTestId("sheet-selection");
      await expect(selected).toContainText("Selected: 3 cells (A2:A4)");
      const picked = [...SHEET, "[data-testid='sheet-selection']"];
      const f1 = await fit(page, picked);
      await keep(page, `selected-${size.width}`, f1);
      inside(f1, `selected ${size.width}`, picked);

      // 2. Type into a cell.
      if (size.touch) await twoTaps(page, cell("B3"));
      else await cell("B3").dblclick();
      const input = canvas.locator("input[aria-label='Type here']");
      await expect(input).toBeVisible();
      await expect(input).toBeFocused();
      const typing = [...SHEET, "input[aria-label='Type here']"];
      const f2 = await fit(page, typing);
      await keep(page, `typing-${size.width}`, f2);
      inside(f2, `typing ${size.width}`, typing);
      await input.fill("75");
      await page.keyboard.press("Enter");
      await expect(input).toHaveCount(0);
      await expect(cell("B3")).toHaveText("75", { timeout: 30_000 });
      await expect(cell("B5")).toHaveText("182", { timeout: 30_000 });
      await expect(canvas).toContainText("Version 2 of 2", { timeout: 30_000 });

      const versioned = [...SHEET, "[data-testid='canvas-versions']"];
      const fv = await fit(page, versioned);
      await keep(page, `typed-${size.width}`, fv);
      inside(fv, `typed ${size.width}`, versioned);

      // 3. A refused save: the workbook changed on disk while typing.
      if (size.touch) await twoTaps(page, cell("C3"));
      else await cell("C3").dblclick();
      await expect(input).toBeVisible();
      make("changed", `book-${size.width}.xlsx`);
      await input.fill("99");
      await page.keyboard.press("Enter");
      const refused = page.getByTestId("sheet-type-error");
      await expect(refused).toContainText("changed after the canvas showed it", { timeout: 30_000 });
      await expect(refused.getByRole("button", { name: "Copy what you typed" })).toBeVisible();
      await expect(cell("A3")).toHaveText("Costs (changed elsewhere)", { timeout: 30_000 });
      const refusedSel = [...SHEET, "[data-testid='sheet-type-error']", "[data-testid='sheet-type-error'] button"];
      const f3 = await fit(page, refusedSel);
      await keep(page, `refused-${size.width}`, f3);
      inside(f3, `refused ${size.width}`, refusedSel);

      // 4. A workbook holding a chart, and one too big to change here.
      const locked = make("chart-in-book", `locked-${size.width}.xlsx`);
      await openOnCanvas(page, locked);
      await expect(page.getByTestId("sheet-locked")).toContainText("holds a chart", { timeout: 60_000 });
      const lockedSel = [...SHEET, "[data-testid='sheet-locked']"];
      const f4 = await fit(page, lockedSel);
      await keep(page, `locked-${size.width}`, f4);
      inside(f4, `locked ${size.width}`, lockedSel);
      if (size.touch) await twoTaps(page, cell("B3"));
      else await cell("B3").dblclick();
      await expect(input).toHaveCount(0);

      const big = make("big", `big-${size.width}.xlsx`);
      await openOnCanvas(page, big);
      await expect(page.getByTestId("sheet-locked")).toContainText("too big to change on the canvas", { timeout: 60_000 });
      await expect(page.getByTestId("sheet-truncated")).toBeVisible();
      const bigSel = [...lockedSel, "[data-testid='sheet-truncated']"];
      const f5 = await fit(page, bigSel);
      await keep(page, `too-big-${size.width}`, f5);
      inside(f5, `too big ${size.width}`, bigSel);
      if (size.touch) await twoTaps(page, cell("B3"));
      else await cell("B3").dblclick();
      await expect(input).toHaveCount(0);

      // 5. A chart file.
      const chart = make("chart", `sales-${size.width}.chart.json`);
      await openOnCanvas(page, chart);
      const chartCanvas = page.getByTestId("chart-canvas");
      await expect(chartCanvas).toBeVisible({ timeout: 60_000 });
      await expect(page.getByTestId("chart-canvas-chart")).toContainText("Sales by quarter");
      await chartCanvas.getByRole("button", { name: "Select this chart" }).click();
      await expect(page.getByTestId("chart-selected")).toBeVisible();
      const chartSel = [
        "[data-testid='chart-canvas']",
        "[data-testid='chart-canvas-chart']",
        "[data-testid='chart-selected']",
        "[data-testid='chart-canvas'] button",
      ];
      const f6 = await fit(page, chartSel);
      await keep(page, `chart-${size.width}`, f6);
      inside(f6, `chart ${size.width}`, chartSel);

      if (OUT) writeFileSync(join(OUT, `console-${size.width}.json`), JSON.stringify({ thrown, said }, null, 2));
      expect(thrown, "no error thrown on the page").toEqual([]);
    });
  });
}
