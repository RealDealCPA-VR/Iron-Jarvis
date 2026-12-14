import { spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 35-c ("recorded desktop tasks that run while you are away"),
 * LOOKED AT in a real browser at 390 × 844 and 1440 × 900:
 *
 *  1. Schedules: the row of a schedule that runs the recorded task “Weekly
 *     note” in Notepad, before it is allowed: what it runs, its typing step
 *     with the text it types every time, its last run's long "Needs you"
 *     words with Picture, Allow and Check it; then Allow's first press
 *     ("Allow in Notepad?").
 *  2. Allow's second press, then the row once allowed ("May run with nobody
 *     there in Notepad").
 *  3. Settings › Permissions & ledger › Programs: the program's "May run with
 *     nobody there" with Turn off, then Turn off's first press ("Stop
 *     that?"). The second press is never made.
 *
 * Seeded through the daemon's own code (`e2e/desktop-task-seed.py`: the
 * program's answers, the saved task, one earlier run) and its own route (the
 * schedule). Check it is never pressed: it would list this PC's windows. No
 * real program is started, read or acted in.
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth),
 * every part sits inside the window, and no visible element of the row (or
 * the program's line) is past an edge. `IJ_DT_FIT_OUT=<folder>` writes the
 * measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_DT_FIT_OUT || "";
const HOME = join(__dirname, ".home", ".ironjarvis");
const SCHEDULE = "weekly-note";
const TASK = "Weekly note";
const FILE = "notepad.exe";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
] as const;

type Fit = {
  scrollWidth: number;
  clientWidth: number;
  past: number;
  pastSample: string[];
  boxes: { sel: string; left: number; right: number; width: number }[];
};

async function fit(page: Page, root: string, selectors: string[]): Promise<Fit> {
  return page.evaluate(
    ([rootSel, sels]) => {
      const de = document.documentElement;
      const cw = de.clientWidth;
      const boxes = (sels as string[]).flatMap((sel) =>
        [...document.querySelectorAll(sel)].map((el) => {
          const r = el.getBoundingClientRect();
          return { sel, left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) };
        }),
      );
      let past = 0;
      const pastSample: string[] = [];
      const box = document.querySelector(rootSel as string);
      for (const el of box ? [box, ...box.querySelectorAll("*")] : []) {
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
    },
    [root, selectors] as const,
  );
}

function inside(f: Fit, what: string): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  expect(f.boxes.length, `${what}: measured something`).toBeGreaterThan(0);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} left`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} right`).toBeLessThanOrEqual(f.clientWidth);
  }
  expect(f.past, `${what}: elements past an edge ${f.pastSample.join(", ")}`).toBe(0);
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

const errors: string[] = [];

function watch(page: Page, width: number): void {
  page.on("pageerror", (e) => errors.push(`${width}: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`${width} console: ${m.text()}`);
  });
}

const ROW = `[data-testid="desktop-task-${SCHEDULE}"]`;
const ROW_PARTS = [
  ROW,
  `[data-testid="desktop-task-typing-${SCHEDULE}"]`,
  `[data-testid="desktop-task-proof-${SCHEDULE}"]`,
  `[data-testid="desktop-task-picture-${SCHEDULE}"]`,
  `[data-testid="desktop-task-check-${SCHEDULE}"]`,
];

async function openRow(page: Page, size: { width: number; height: number }) {
  watch(page, size.width);
  await page.setViewportSize(size);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/schedules");
  const row = page.locator(ROW);
  await expect(row).toBeVisible({ timeout: 180_000 });
  await row.scrollIntoViewIfNeeded();
  return row;
}

test.describe.serial("a recorded desktop task's row and its program's line fit the window", () => {
  test("seeded through the daemon's own code and routes", async ({ request }) => {
    const seeded = spawnSync("uv", ["run", "--no-sync", "python", "e2e/desktop-task-seed.py", HOME], {
      encoding: "utf-8",
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    });
    expect(seeded.status, `seed: ${seeded.stderr}`).toBe(0);
    const added = await request.post(`${DAEMON}/schedules`, {
      data: {
        name: SCHEDULE,
        cron: "0 7 * * 1",
        kind: "task",
        payload: { task: `Run “${TASK}”`, desktop: TASK },
      },
    });
    expect(added.ok(), await added.text()).toBe(true);
    const state = await request.get(`${DAEMON}/desktop/replays/${SCHEDULE}`);
    expect(state.ok(), await state.text()).toBe(true);
    const body = await state.json();
    expect(body.allowed).toBe(false);
    expect(body.programs.map((p: { name: string }) => p.name)).toEqual(["Notepad"]);
  });

  for (const size of SIZES) {
    test(`the row before Allow, then Allow's first press, ${size.width} × ${size.height}`, async ({ page }) => {
      const row = await openRow(page, size);
      await expect(row).toContainText(`Runs the recorded task “${TASK}” in Notepad.`);
      await expect(page.getByTestId(`desktop-task-typing-${SCHEDULE}`)).toContainText(
        "Step 1: type “Weekly note for the team, with the dates of the week ahead and who is away”",
      );
      await expect(page.getByTestId(`desktop-task-proof-${SCHEDULE}`)).toContainText("Needs you: step 1");
      await expect(page.getByTestId(`desktop-task-picture-${SCHEDULE}`)).toBeVisible();
      const allow = page.getByTestId(`desktop-task-allow-${SCHEDULE}`);
      await expect(allow).toBeVisible();
      const parts = [...ROW_PARTS, `[data-testid="desktop-task-allow-${SCHEDULE}"]`];
      const f = await fit(page, ROW, parts);
      await save(page, `row-${size.width}`, f);
      inside(f, `The row, ${size.width}`);

      await allow.click();
      await expect(allow).toContainText("Allow in Notepad?");
      const g = await fit(page, ROW, parts);
      await save(page, `row-allow-armed-${size.width}`, g);
      inside(g, `Allow armed, ${size.width}`);
    });
  }

  test("Allow's second press", async ({ page }) => {
    await openRow(page, SIZES[1]);
    const allow = page.getByTestId(`desktop-task-allow-${SCHEDULE}`);
    await allow.click();
    await expect(allow).toContainText("Allow in Notepad?");
    await allow.click();
    await expect(page.getByTestId(`desktop-task-allowed-${SCHEDULE}`)).toContainText(
      "May run with nobody there in Notepad",
    );
  });

  for (const size of SIZES) {
    test(`the row once allowed, then the program's line and Turn off's first press, ${size.width} × ${size.height}`, async ({ page }) => {
      await openRow(page, size);
      await expect(page.getByTestId(`desktop-task-allowed-${SCHEDULE}`)).toBeVisible();
      await expect(page.getByTestId(`desktop-task-typing-${SCHEDULE}`)).toHaveCount(0);
      const parts = [...ROW_PARTS.filter((p) => !p.includes("typing")), `[data-testid="desktop-task-allowed-${SCHEDULE}"]`];
      const f = await fit(page, ROW, parts);
      await save(page, `row-allowed-${size.width}`, f);
      inside(f, `The row once allowed, ${size.width}`);

      await page.goto("/settings?section=permissions-programs");
      const line = page.getByTestId(`desktop-program-nobody-${FILE}`);
      await expect(line).toBeVisible({ timeout: 180_000 });
      await line.scrollIntoViewIfNeeded();
      await expect(line).toContainText("May run with nobody there");
      const PROGRAM = `[data-testid="desktop-program-${FILE}"]`;
      const lineParts = [PROGRAM, `[data-testid="desktop-program-nobody-${FILE}"]`,
        `[data-testid="desktop-program-nobody-off-${FILE}"]`];
      const h = await fit(page, PROGRAM, lineParts);
      await save(page, `program-${size.width}`, h);
      inside(h, `The program's line, ${size.width}`);

      const off = page.getByTestId(`desktop-program-nobody-off-${FILE}`);
      await off.click();
      await expect(off).toContainText("Stop that?");
      const k = await fit(page, PROGRAM, lineParts);
      await save(page, `program-off-armed-${size.width}`, k);
      inside(k, `Turn off armed, ${size.width}`);
    });
  }

  test("no page error or console error in any case", async () => {
    if (OUT) {
      mkdirSync(OUT, { recursive: true });
      writeFileSync(join(OUT, "errors.json"), JSON.stringify(errors, null, 2));
    }
    // `next dev` logs a hydration note for the Settings header's tooltip id
    // on a cold /settings (as other-computers-code-fit says): not this row's
    // or this line's, so it is written beside the measurements, not failed on.
    const settingsHeader = (e: string) =>
      e.includes("hydrated but some attributes") && e.includes('data-testid="page-subtitle"');
    expect(errors.filter((e) => !settingsHeader(e))).toEqual([]);
  });
});
