import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 28-c (R5.19) — the nightly test on "This folder's record", in a
 * real browser at desktop width and on a 390 × 844 phone.
 *
 * The scratch daemon's OWN record is seeded straight into its fresh database
 * through the record's and the nightly test's own code (`scoreboard.note`
 * for the real work, `replay.claim` + `replay.finish` for the nightly rows),
 * on a local model with one usable kept change (the folder is a real git
 * folder; the replay tests' own helpers make it), so the switch is offered,
 * so every line on the panel is the daemon's own words through its real
 * routes (`GET /build/scoreboard/panel`, `POST /build/scoreboard/nightly`,
 * `POST /undo/{id}`). Only the model list (`/models`) is stubbed, so the
 * menu's rows are the ones on record. No model is asked anything and no
 * nightly test runs (the scratch daemon's night window is never open here).
 *
 * At each size: the model's "Nightly test" line is inside its row, the panel
 * and the window; the switch, its note and (after a press) Undo are inside
 * the panel and the window; nothing pans sideways. The press turns the
 * switch on through the daemon, Undo puts it back. `IJ_NIGHTLY_SHOTS=<folder>`
 * also saves a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const HERE = __dirname;
const DB = join(HERE, ".home", ".ironjarvis", "ironjarvis.db");
const SHOTS = process.env.IJ_NIGHTLY_SHOTS || "";
const NIGHTLY = "Nightly test: passed 4 of 6";
const LABEL = "Test models on this folder's past changes at night";

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

async function json(route: Route, body: unknown): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const SEED_PY = `
import sys
from pathlib import Path
from sqlmodel import create_engine
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness_bench import replay as R
from tests.test_scoreboard_replay_task import CALC, CALC_MUL, RUNNER, TEST_CALC, TEST_MUL, commit, git, kept_piece
db, folder = sys.argv[1], sys.argv[2]
eng = create_engine("sqlite:///" + db.replace("\\\\", "/"))
SB.CodingOutcome.__table__.create(bind=eng, checkfirst=True)
repo = Path(folder)
git(repo, "init", "-q")
commit(repo, "2026-12-01T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_mul.py": TEST_MUL})
kept_piece(eng, repo, sid="seedtask")
for i in range(6):
    sid = "cch" + str(i)
    SB.note(eng, session_id=sid, ref=sid + ":t1", folder=folder, surface="code", tool="jarvis",
            provider="ollama", model="qwen3", checked="passed", verdict="kept", how="committed")
for i, ok in enumerate([True, True, False, True, False, True]):
    task = R.ReplayTask(ref="cch%d:t1" % i, folder=folder, key=SB.folder_key(folder), top=folder, offset="",
                        commit="c%d" % i, parent="p%d" % i, tests=("tests/test_x.py",), added=(), request="r",
                        command="c", local_only=False)
    ref, why = R.claim(eng, task, "ollama", "qwen3", version="1.0.0", night="n%d" % i)
    assert ref, why
    R.finish(eng, ref, passed=ok, why="")
print("seeded")
`;

const MODELS = {
  models: [
    { provider: "ollama", model: "qwen3", kind: "local", available: true, inherited_from: null },
    { provider: "anthropic", model: "claude-haiku-4-5", kind: "api", available: true, inherited_from: null },
  ],
};

let chatFolder = "";
let chatSession = "";

test.beforeAll(async ({ request }) => {
  // A long folder name, as a phone shows it.
  chatFolder = mkdtempSync(join(tmpdir(), "ij-nightly-a-folder-with-a-rather-long-name-"));
  const made = await request.post(`${DAEMON}/build/sessions`, {
    data: { folder: chatFolder, branch: false, provider: "anthropic", model: "claude-haiku-4-5" },
  });
  expect(made.status()).toBe(201);
  chatSession = ((await made.json()) as { id: string }).id;
  // The switch is offered only for a model that may be tested at night: an
  // Ollama on this PC. The scratch daemon's Ollama address is a closed
  // loopback port (the same one the config's OLLAMA_HOST names), so it is
  // free and nothing is ever asked.
  const set = await request.put(`${DAEMON}/settings`, { data: { values: { ollama_base_url: "http://127.0.0.1:1" } } });
  expect(set.status()).toBe(200);
  execFileSync("uv", ["run", "--no-sync", "python", "-c", SEED_PY, DB, chatFolder], {
    cwd: resolve(HERE, "..", ".."),
    stdio: "pipe",
  });
  // The daemon's own route answers the seeded line and the switch, off.
  const got = await request.get(`${DAEMON}/build/scoreboard/panel?folder=${encodeURIComponent(chatFolder)}`);
  const body = (await got.json()) as {
    rows: { nightly: string }[];
    nightly: { on: boolean; label: string; offered: boolean; note: string };
  };
  expect(body.rows.map((r) => r.nightly)).toEqual([NIGHTLY]);
  expect(body.nightly.on).toBe(false);
  expect(body.nightly.label).toBe(LABEL);
  expect(body.nightly.offered).toBe(true);
  expect(body.nightly.note).toContain("ollama/qwen3");
});

/** How far anything laid out reaches past the window's right edge. */
async function widest(page: Page): Promise<number> {
  return page.evaluate(() => {
    let worst = 0;
    const w = window.innerWidth;
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("body *"))) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (getComputedStyle(el).position === "fixed") continue;
      worst = Math.max(worst, r.right - w);
    }
    return Math.max(worst, document.documentElement.scrollWidth - w);
  });
}

/** One part against the dialog and the window; whether its words are cut. */
async function inside(page: Page, sel: string) {
  return page.evaluate((s) => {
    const el = document.querySelector(s) as HTMLElement | null;
    const box = document.querySelector('[role="dialog"]') as HTMLElement | null;
    if (!el || !box) return null;
    const r = el.getBoundingClientRect();
    const p = box.getBoundingClientRect();
    return {
      inWindow: r.left >= -0.5 && r.right <= window.innerWidth + 0.5,
      inPanel: r.left >= p.left - 0.5 && r.right <= p.right + 0.5,
      clipped: el.scrollWidth > el.clientWidth + 1,
    };
  }, sel);
}

function said(page: Page): string[] {
  const out: string[] = [];
  page.on("pageerror", (e) => out.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") out.push(`console: ${m.text().slice(0, 300)}`);
  });
  return out;
}

async function shot(page: Page, name: string): Promise<void> {
  if (SHOTS) await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

async function expectInside(page: Page, sel: string, what: string): Promise<void> {
  const got = await inside(page, sel);
  expect(got, what).not.toBeNull();
  expect.soft(got!.inWindow, `${what}: inside the window`).toBe(true);
  expect.soft(got!.inPanel, `${what}: inside the panel`).toBe(true);
  expect.soft(got!.clipped, `${what}: wraps, never cut off`).toBe(false);
}

for (const size of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test(`${size.width} px — the nightly line and its switch on This folder's record, inside the window`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    const problems = said(page);
    await page.route(`${DAEMON}/models`, (r) => json(r, MODELS));
    await page.goto(`/chat?view=code&session=${chatSession}`);
    await expect(page.getByTestId("harness-session")).toBeVisible({ timeout: 90_000 });
    const chip = page.getByTestId("harness-composer-toolbar").getByTitle("Switch model");
    await expect(chip).toBeVisible({ timeout: 90_000 });
    await chip.scrollIntoViewIfNeeded();
    const menu = page.getByTestId("model-menu");
    for (let i = 0; i < 5 && (await menu.count()) === 0; i++) {
      await chip.click();
      await menu.waitFor({ state: "visible", timeout: 4_000 }).catch(() => {});
    }
    await expect(menu).toBeVisible();
    const door = menu.getByTestId("model-record-open");
    await expect(door).toBeVisible({ timeout: 30_000 });
    await door.click();
    const dialog = page.getByRole("dialog", { name: "This folder's record" });
    await expect(dialog).toBeVisible();
    // The line under the model, the daemon's own words.
    await expect(dialog.getByTestId("record-panel-nightly")).toHaveText(NIGHTLY, { timeout: 30_000 });
    const toggle = dialog.getByTestId("record-panel-nightly-toggle");
    await expect(toggle).not.toBeChecked();
    await expect(dialog.getByTestId("record-panel-nightly-switch")).toContainText(LABEL);
    await page.waitForTimeout(300);
    await expectInside(page, '[data-testid="record-panel-nightly"]', "the nightly line");
    await expectInside(page, '[data-testid="record-panel-nightly-switch"]', "the switch");
    expect(await widest(page)).toBeLessThanOrEqual(1);
    await shot(page, `nightly-panel-${size.width}`);

    // The press turns it on through the daemon; Undo appears and fits.
    await dialog.getByTestId("record-panel-nightly-switch").locator("label").click();
    const undo = dialog.getByTestId("record-panel-nightly-undo");
    await expect(undo).toBeVisible();
    await expect(toggle).toBeChecked();
    await expect(dialog.getByTestId("record-panel-nightly-failed")).toHaveCount(0);
    await expectInside(page, '[data-testid="record-panel-nightly-undo"]', "Undo");
    expect(await widest(page)).toBeLessThanOrEqual(1);
    await shot(page, `nightly-panel-on-${size.width}`);
    const on = await page.request.get(`${DAEMON}/build/scoreboard/panel?folder=${encodeURIComponent(chatFolder)}`);
    expect(((await on.json()) as { nightly: { on: boolean } }).nightly.on).toBe(true);

    // Undo puts it back, through the daemon's own journal.
    await undo.click();
    await expect(undo).toHaveCount(0);
    await expect(toggle).not.toBeChecked();
    const off = await page.request.get(`${DAEMON}/build/scoreboard/panel?folder=${encodeURIComponent(chatFolder)}`);
    expect(((await off.json()) as { nightly: { on: boolean } }).nightly.on).toBe(false);
    expect.soft(problems.filter((p) => /record|scoreboard|nightly|undo/i.test(p))).toEqual([]);
    if (problems.length) console.log(`nightly-panel-${size.width} page problems: ${problems.join(" | ")}`);
  });
}
