import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 20-c ("a note for the next version"), LOOKED AT in a real
 * browser at 390 × 844 and 1280 × 900: the foot of Improvements, "Asked for,
 * not in Iron Jarvis yet".
 *
 * Three notes are kept straight into the scratch daemon's fresh database by
 * the real `capability_search.misses.keep` and `answer` (status noted): "send
 * a fax"; one with a long title; and one whose every way names someone
 * ("Maria"), so Copy for the makers is refused in the daemon's own sentence.
 *
 *  1. No source folder named (what someone who does nothing sees): the
 *     daemon's OWN `GET /improvements`. Each note has Show the note only (H-28:
 *     the note is shown before it can be copied). Show the note on "send a
 *     fax" shows the daemon's own note on the card (compared with
 *     `note-text`), measured; Copy for the makers then puts exactly the text
 *     shown on the clipboard (read back); Show the note on the Maria note
 *     shows the refusal paragraph (`improvement-makers-said`) and no Copy.
 *  2. A source folder named: the page's read of `/improvements` is the
 *     daemon's own with each note's Build it tonight added in its wire shape
 *     (`collect.noted_item`: open with what it does, spends and sends; blocked
 *     with `BUILD_NOTHING` on the Maria note), because the gate needs a copy
 *     of the source and two weeks of night reviews this fresh stack cannot
 *     have (the shape is pinned by tests/test_next_leaps_20c_note.py). Build it
 *     tonight is pressed twice: the scratch daemon, which has no folder named,
 *     refuses in its own sentence (`improvement-refused`). Nothing is queued.
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth), and
 * every part of each card sits inside the window. `IJ_NOTE_FIT_OUT=<folder>`
 * writes the measurements and a screenshot per case. `IJ_E2E_DB` names the
 * scratch daemon's database when it is not this config's fresh home.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const HERE = __dirname;
const DB = process.env.IJ_E2E_DB || join(HERE, ".home", ".ironjarvis", "ironjarvis.db");
const OUT = process.env.IJ_NOTE_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
] as const;

/** `self_fix.BUILD_SAYS` and `self_fix.BUILD_NOTHING`, as the daemon sends them. */
const BUILD_SAYS =
  "Queues one night task in your source folder that tries to build it on a branch of its own; Iron Jarvis " +
  "commits it there and nothing is merged or pushed. It spends the plan usage of the model the night shift " +
  "uses for that folder (a pay-per-use model only within your monthly limit), and the note for the makers, " +
  "Local only ways left out, is sent to that model.";
const BUILD_NOTHING =
  "Every way this request was put was said only in Local only chats, names someone, may hold a password " +
  "or your own words, or reads as an order, so there is nothing a coding model may be sent.";
const BUILD_NO_FOLDER =
  "Build it tonight needs the source folder: name the folder that holds Iron Jarvis's source code, or copy " +
  "the note for the makers.";
const NOTHING_TO_COPY =
  "Every way this request was put names someone, may hold a password or your own words, or reads as an " +
  "order, so there is nothing to copy.";

const SEED_PY = `
import json, sys
from datetime import timedelta
from iron_jarvis.core.db import make_engine
from iron_jarvis.core.ids import utcnow
from iron_jarvis.capability_search import misses as M
eng = make_engine(sys.argv[1])
def kept(asks, queries, unknown):
    gid = ""
    for n, (words, query) in enumerate(zip(asks, queries)):
        # seen: what the model was handed (here the ask itself), so the ask is
        # checked; an ask kept with no seen is unchecked and gives no way.
        gid = M.keep(eng, seen=[words], words=words, query=query, kind="unknown", unknown=[unknown],
                     thread_id="note-fit-" + unknown + str(n), surface="chat",
                     now=utcnow() - timedelta(days=len(asks) - n))
    M.answer(eng, gid, M.NOTED)
    return gid
out = {
  "fax": kept(["can you fax this form for me", "I need the signed letter sent by fax", "please fax the lease"],
              ["send a fax / fax a document / fax machine",
               "fax a form to someone / send a fax / fax a long contract to a company that does not take email at all",
               "send document by fax / fax a file / fax sending"], "fax"),
  "long": kept(["turn this recording into notes", "make notes from the recording"],
               ["transcribe a long audio recording from a meeting into written notes with speaker names and times"
                " / audio transcription / meeting recording notes"] * 2, "transcribe"),
  "maria": kept(["print it", "print it now"],
                ["print the labels for Maria / label printing for Maria / labels made for Maria"] * 2, "labels"),
}
print(json.dumps(out))
`;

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
    for (const el of document.body.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none") continue;
      if (r.right > cw + 0.5) {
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
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

const CARD = (ref: string) => `[data-testid="improvement-missing_note:${ref}"]`;
const PARTS = (ref: string) => [
  CARD(ref),
  `${CARD(ref)} p`,
  `${CARD(ref)} button`,
];

let ids: { fax: string; long: string; maria: string } = { fax: "", long: "", maria: "" };

test.describe.configure({ mode: "serial" });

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
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  const name = `${info.title.slice(0, 40).replace(/[^A-Za-z0-9]+/g, "-")}-${page.viewportSize()?.width ?? ""}`;
  writeFileSync(join(OUT, `errors-${name}.txt`), (pageErrors.get(page) ?? []).join("\n"));
});

test.beforeAll(() => {
  const out = execFileSync("uv", ["run", "--no-sync", "python", "-c", SEED_PY, DB], {
    cwd: resolve(HERE, "..", ".."),
    stdio: ["ignore", "pipe", "pipe"],
  });
  ids = JSON.parse(String(out).trim().split("\n").pop() || "{}");
});

/** Each kept note's Build it tonight in its wire shape (`collect.noted_item`
 *  with a source folder named and the gate open). */
async function withSourceFolder(page: Page): Promise<void> {
  // The daemon's read only, never the page's own address (/improvements too).
  await page.route((url) => url.origin === DAEMON && url.pathname === "/improvements", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const res = await route.fetch();
    const body = (await res.json()) as { items: { kind: string; ref: string; accept: unknown }[] };
    for (const it of body.items) {
      if (it.kind !== "missing_note") continue;
      it.accept = {
        label: "Build it tonight", method: "POST", path: `/capability/misses/${it.ref}/build`, body: {},
        note: BUILD_SAYS, confirm: true, blocked: it.ref === ids.maria ? BUILD_NOTHING : "",
      };
    }
    await route.fulfill({ response: res, json: body });
  });
}

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("no source folder named: the notes at the foot, the note shown before Copy for the makers copies it, refused in words", async ({ page, context, request }) => {
      await context.grantPermissions(["clipboard-read", "clipboard-write"]);
      await page.goto("/improvements");
      const group = page.getByTestId("improvements-group-missing_note");
      await expect(group).toBeVisible({ timeout: 120_000 });
      await expect(group).toContainText("Asked for, not in Iron Jarvis yet");
      await expect(page.locator(CARD(ids.fax))).toContainText("Asked 3 times: send a fax");
      for (const ref of [ids.fax, ids.long, ids.maria]) {
        await expect(page.locator(`${CARD(ref)} [data-testid="improvement-accept"]`)).toHaveCount(0);
        await expect(page.locator(`${CARD(ref)} [data-testid="improvement-makers-show"]`)).toHaveText("Show the note");
        await expect(page.locator(`${CARD(ref)} [data-testid="improvement-makers-copy"]`)).toHaveCount(0);
      }
      await group.scrollIntoViewIfNeeded();
      const f = await fit(page, [...PARTS(ids.fax), ...PARTS(ids.long), ...PARTS(ids.maria)]);
      await save(page, `no-folder-${size.width}`, f);
      inside(f, "no source folder");

      await page.locator(`${CARD(ids.fax)} [data-testid="improvement-makers-show"]`).click();
      const preview = page.locator(`${CARD(ids.fax)} [data-testid="improvement-makers-preview"]`);
      const want = ((await (await request.get(`${DAEMON}/capability/misses/${ids.fax}/note-text`)).json()) as { text: string }).text;
      await expect(preview).toHaveText(want, { useInnerText: true });
      await expect(page.locator(`${CARD(ids.fax)} [data-testid="improvement-makers-show"]`)).toHaveText("Hide the note");
      await page.locator(CARD(ids.fax)).scrollIntoViewIfNeeded();
      const s = await fit(page, [...PARTS(ids.fax), `${CARD(ids.fax)} [data-testid="improvement-makers-preview"]`]);
      await save(page, `note-shown-${size.width}`, s);
      inside(s, "note shown");
      await page.locator(`${CARD(ids.fax)} [data-testid="improvement-makers-copy"]`).click();
      await expect(page.locator(`${CARD(ids.fax)} [data-testid="improvement-makers-copy"]`)).toHaveText("Copied");
      // Windows' clipboard hands lines back with CRLF: line ends normalized at the reader.
      const copied = await page.evaluate(() => navigator.clipboard.readText());
      const shown = await preview.evaluate((el) => el.textContent ?? "");
      expect(copied.replace(/\r\n/g, "\n")).toBe(shown);
      expect(shown).toBe(want);
      expect(want.split("\n")[0]).toBe("A request for the next version of Iron Jarvis: send a fax");

      await page.locator(`${CARD(ids.maria)} [data-testid="improvement-makers-show"]`).click();
      const said = page.locator(`${CARD(ids.maria)} [data-testid="improvement-makers-said"]`);
      await expect(said).toHaveText(NOTHING_TO_COPY);
      await expect(page.locator(`${CARD(ids.maria)} [data-testid="improvement-makers-show"]`)).toHaveText("Could not show the note");
      await expect(page.locator(`${CARD(ids.maria)} [data-testid="improvement-makers-copy"]`)).toHaveCount(0);
      await page.locator(CARD(ids.maria)).scrollIntoViewIfNeeded();
      const g = await fit(page, [...PARTS(ids.maria), `${CARD(ids.maria)} [data-testid="improvement-makers-said"]`]);
      await save(page, `copy-refused-${size.width}`, g);
      inside(g, "Copy refused");
    });

    test("a source folder named: Build it tonight says what it does, is blocked in words, and asks twice", async ({ page }) => {
      await withSourceFolder(page);
      await page.goto("/improvements");
      const accept = page.locator(`${CARD(ids.fax)} [data-testid="improvement-accept"]`);
      await expect(accept).toHaveText("Build it tonight", { timeout: 120_000 });
      await expect(page.locator(`${CARD(ids.fax)} [data-testid="improvement-does"]`)).toHaveText(BUILD_SAYS);
      await expect(page.locator(`${CARD(ids.maria)} [data-testid="improvement-blocked"]`)).toHaveText(BUILD_NOTHING);
      await expect(page.locator(`${CARD(ids.maria)} [data-testid="improvement-accept"]`)).toBeDisabled();
      await page.getByTestId("improvements-group-missing_note").scrollIntoViewIfNeeded();
      const f = await fit(page, [...PARTS(ids.fax), ...PARTS(ids.long), ...PARTS(ids.maria)]);
      await save(page, `folder-named-${size.width}`, f);
      inside(f, "source folder named");

      await accept.click();
      await expect(accept).toHaveText("Press again to confirm");
      await page.waitForTimeout(600); // the page ignores a second press sooner than 400 ms
      await accept.click();
      const refused = page.locator(`${CARD(ids.fax)} [data-testid="improvement-refused"]`);
      await expect(refused).toContainText(BUILD_NO_FOLDER, { timeout: 30_000 });
      await page.locator(CARD(ids.fax)).scrollIntoViewIfNeeded();
      const g = await fit(page, [...PARTS(ids.fax), `${CARD(ids.fax)} [data-testid="improvement-refused"]`]);
      await save(page, `build-refused-${size.width}`, g);
      inside(g, "Build refused");
    });
  });
}
