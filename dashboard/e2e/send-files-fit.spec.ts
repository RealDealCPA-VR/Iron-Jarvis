import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * 10-c (build-out plan R4.35, the check before each release, line 7): "Send
 * its files to my phone" LOOKED AT in a real browser at 390 × 844 and
 * 1440 × 900, against the scratch daemon this runner starts (its own fresh
 * home and port; no Telegram, Slack or email is set up, nothing is sent).
 *
 *  1. Schedules: the add form (a task schedule, its "More" options open) with
 *     the box ticked, then "Send the result to" set to Don't notify (the box
 *     cleared, greyed, and why).
 *  2. Schedules: the row and Edit of a task schedule that sends its files
 *     (made through the daemon's own route), and Edit of one set to Don't
 *     notify.
 *  3. Rules: the row of a rule that runs an agent and sends its files (made
 *     through the daemon's own route), the add form, and its Edit.
 *
 * At each size: the page never pans sideways, the box, its words and the row
 * line sit inside the window, and no word overflows its box.
 * `IJ_SEND_FILES_FIT_OUT=<folder>` writes the measurements and a screenshot
 * per case.
 */

const PORT = String(process.env.IJ_E2E_DAEMON_PORT || 8807);
const DAEMON = `http://127.0.0.1:${PORT}`;
const WEB = `http://127.0.0.1:${process.env.IJ_E2E_WEB_PORT || 8808}`;
const OUT = process.env.IJ_SEND_FILES_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
] as const;

const LABEL = "Send its files to my phone";
const SILENT = "A schedule set to “Don't notify” sends no files to your phone.";
const SENDS = "Its files go to your phone.";
const SENDS_NAME = "Every Monday, make the weekly sheet from the shop's orders";
const QUIET_NAME = "Every night, tidy the notes folder without telling anyone";
const RULE_NAME = "When a message says sheet, make the weekly sheet and send it";

/** The box's label (the checkbox and its words) and why it is off, inside `scope`. */
const BOX = (scope: string) =>
  `${scope} label:has(input[aria-label='${LABEL}']), ${scope} [data-testid='schedule-send-files-off']`;

type Fit = {
  pan: number;
  vw: number;
  boxes: { id: string; text: string; left: number; right: number; over: number }[];
};

async function fit(page: Page, selector: string): Promise<Fit> {
  return page.evaluate((sel) => {
    const els = Array.from(document.querySelectorAll<HTMLElement>(sel));
    return {
      pan: document.documentElement.scrollWidth - window.innerWidth,
      vw: window.innerWidth,
      boxes: els.map((el) => {
        const b = el.getBoundingClientRect();
        return {
          id: el.dataset.testid || el.tagName.toLowerCase(),
          text: (el.textContent || "").trim().slice(0, 80),
          left: b.left,
          right: b.right,
          over: el.scrollWidth - el.clientWidth,
        };
      }),
    };
  }, selector);
}

function inside(f: Fit, what: string): void {
  expect(f.pan, `${what}: the page pans sideways`).toBeLessThanOrEqual(0);
  expect(f.boxes.length, `${what}: nothing to measure`).toBeGreaterThan(0);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.id} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.id} ends inside the window`).toBeLessThanOrEqual(f.vw);
    expect(b.over, `${what}: ${b.id}'s words overflow it`).toBeLessThanOrEqual(1);
  }
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

async function boxIn(scope: Locator): Promise<Locator> {
  const box = scope.getByLabel(LABEL);
  await box.scrollIntoViewIfNeeded();
  await expect(box).toBeInViewport();
  return box;
}

/** The page's own errors, kept beside the measurements (a view that broke
 *  says why). */
const pageErrors = new WeakMap<Page, string[]>();

test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}\n${e.stack ?? ""}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  pageErrors.set(page, errors);
});

test.afterEach(async ({ page }, info) => {
  const errors = pageErrors.get(page) ?? [];
  if (OUT) {
    mkdirSync(OUT, { recursive: true });
    const name = `${info.title.slice(0, 40).replace(/[^A-Za-z0-9]+/g, "-")}-${page.viewportSize()?.width ?? ""}`;
    writeFileSync(join(OUT, `errors-${name}.txt`), errors.join("\n"));
  }
  expect(errors.filter((e) => e.startsWith("pageerror:")), "the page threw").toEqual([]);
});

test.describe.serial("Send its files to my phone fits the window", () => {
  test("a schedule and a rule that send their files, and a schedule set to Don't notify", async ({ request }) => {
    const sends = await request.post(`${DAEMON}/schedules`, {
      data: { name: SENDS_NAME, cron: "0 7 * * 1", kind: "task",
              payload: { task: "Make the weekly sheet from the shop's orders", send_files: true } },
    });
    expect(sends.ok(), await sends.text()).toBe(true);
    const quiet = await request.post(`${DAEMON}/schedules`, {
      data: { name: QUIET_NAME, cron: "0 2 * * *", kind: "task",
              payload: { task: "Tidy the notes folder", notify: false } },
    });
    expect(quiet.ok(), await quiet.text()).toBe(true);
    const rule = await request.post(`${DAEMON}/reflex/rules`, {
      data: { name: RULE_NAME, source: "webhook", match: "sheet-e2e", action: "session",
              task_template: "Make the weekly sheet", send_files: true },
    });
    expect(rule.ok(), await rule.text()).toBe(true);
    expect((await rule.json()).send_files).toBe(true);
  });

  for (const { width, height } of SIZES) {
    test(`Schedules: the add form, then Don't notify, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`${WEB}/schedules`);
      const more = page.getByTestId("schedule-knobs");
      await expect(more).toBeVisible({ timeout: 90_000 });
      await more.locator("summary").click();
      const box = await boxIn(more);
      await box.check();
      await expect(box).toBeChecked();
      let f = await fit(page, BOX("[data-testid='schedule-knobs']"));
      await save(page, `schedules-add-${width}`, f);
      inside(f, `the add form, ${width}`);

      await page.getByLabel("Send the result to").selectOption("none");
      await expect(more.getByLabel(LABEL)).toBeDisabled();
      await expect(more.getByLabel(LABEL)).not.toBeChecked();
      await expect(more.getByTestId("schedule-send-files-off")).toHaveText(SILENT);
      await boxIn(more);
      f = await fit(page, BOX("[data-testid='schedule-knobs']"));
      expect(f.boxes.length, "the box and why it is off").toBe(2);
      await save(page, `schedules-add-dont-notify-${width}`, f);
      inside(f, `the add form set to Don't notify, ${width}`);
    });

    test(`Schedules: the row, Edit, and Edit of one set to Don't notify, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`${WEB}/schedules`);
      const row = page.getByTestId(`schedule-sends-files-${SENDS_NAME}`);
      await expect(row).toHaveText(SENDS, { timeout: 90_000 });
      await expect(page.getByTestId(`schedule-sends-files-${QUIET_NAME}`)).toHaveCount(0);
      await row.scrollIntoViewIfNeeded();
      let f = await fit(page, "[data-testid^='schedule-sends-files-']");
      await save(page, `schedules-row-${width}`, f);
      inside(f, `the row, ${width}`);

      await page.getByTestId(`schedule-edit-${SENDS_NAME}`).click();
      let editor = page.getByTestId("schedule-editor");
      await expect(editor).toBeVisible();
      await expect(await boxIn(editor)).toBeChecked();
      f = await fit(page, BOX("[data-testid='schedule-editor']"));
      await save(page, `schedules-edit-${width}`, f);
      inside(f, `Edit, ${width}`);
      await editor.getByRole("button", { name: "Cancel" }).click();
      await expect(editor).toBeHidden();

      await page.getByTestId(`schedule-edit-${QUIET_NAME}`).click();
      editor = page.getByTestId("schedule-editor");
      await expect(editor).toBeVisible();
      const off = await boxIn(editor);
      await expect(off).toBeDisabled();
      await expect(off).not.toBeChecked();
      await expect(editor.getByTestId("schedule-send-files-off")).toHaveText(SILENT);
      f = await fit(page, BOX("[data-testid='schedule-editor']"));
      expect(f.boxes.length, "the box and why it is off").toBe(2);
      await save(page, `schedules-edit-dont-notify-${width}`, f);
      inside(f, `Edit of a schedule set to Don't notify, ${width}`);
    });

    test(`Rules: the row, the add form and Edit of a rule that runs an agent, ${width} × ${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`${WEB}/reflex`);
      const row = page.locator("[data-testid^='reflex-row-']").filter({ hasText: SENDS });
      await expect(row).toHaveCount(1, { timeout: 90_000 });
      let f = await fit(page, "[data-testid^='reflex-row-']");
      await save(page, `rules-row-${width}`, f);
      inside(f, `the rule's row, ${width}`);

      await page.getByRole("button", { name: "Add rule" }).first().click();
      const form = "form:has(input[aria-label='Send its files to my phone'])";
      const box = await boxIn(page.locator(form));
      await expect(box).not.toBeChecked();
      await box.check();
      f = await fit(page, BOX(form));
      await save(page, `rules-add-${width}`, f);
      inside(f, `the rule's add form, ${width}`);

      await page.locator("[data-testid^='reflex-edit-']").first().click();
      await expect(page.getByText("Edit rule", { exact: true })).toBeVisible();
      const edited = await boxIn(page.locator(form));
      await expect(edited).toBeChecked();
      f = await fit(page, BOX(form));
      await save(page, `rules-edit-${width}`, f);
      inside(f, `Edit of a rule that runs an agent, ${width}`);
    });
  }
});
