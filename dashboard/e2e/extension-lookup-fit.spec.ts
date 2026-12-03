import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 20-b ("the lookup knows your extensions, and the Directory's"),
 * LOOKED AT in a real browser at 390 × 844 and 1280 × 800: the four things a
 * user sees of it.
 *
 *  1. Improvements: a missing request names the Directory extensions that can
 *     do it, each a link to its own Connect step. The scratch daemon's OWN
 *     read (`GET /improvements`), from misses kept straight into its fresh
 *     database by the real `capability_search.misses.keep` (two asks of one
 *     request, kept with two catalog rows of the built-in Directory). The
 *     first link is pressed: the Directory opens at that card.
 *  2. The Directory opened at one card's Connect step (`?connect=<id>`, a
 *     catalog row whose form takes a key): the card is in view, its form is
 *     open, and any key is typed in that form.
 *  3. The chat's approval card that asks to use an extension in this chat
 *     ("Use … for this chat?"). The card is the scratch daemon's own (its
 *     demo model's `write_file` on a chat set to Ask first); only the frame's
 *     `use_extension` field is added in the browser, because a card the
 *     lookup raises needs a model that calls the lookup and a connected
 *     extension (the daemon's frame is pinned by
 *     tests/test_next_leaps_20b_extensions.py).
 *  4. "Allow for this chat" on that card when all six of the chat's
 *     connections are on: the note under the composer.
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth), and
 * every part of each surface sits inside the window. Every visible element
 * past the right edge is counted and reported (`IJ_EXT_FIT_OUT=<folder>`
 * writes the measurements and a screenshot per case).
 *
 * `IJ_E2E_DB` names the scratch daemon's database when it is not this
 * config's fresh home (a daemon started by hand on its own root).
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const HERE = __dirname;
const DB = process.env.IJ_E2E_DB || join(HERE, ".home", ".ironjarvis", "ironjarvis.db");
const OUT = process.env.IJ_EXT_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

/** Two rows of the built-in Directory, by their catalog names (the longest
 *  name it has, on purpose). */
const KEPT = [
  { id: "microsoft_365", name: "Microsoft 365 (Outlook, Calendar, OneDrive)" },
  { id: "onedrive", name: "OneDrive" },
];
/** A catalog row whose Connect step is a form with a key field. */
const KEY_ROW = "brave_search";
/** The extension the card asks to use (a saved extension's name). */
const EXT = { id: "northwind-docs", name: "Northwind Document Delivery and Fax Line" };
/** Six switches on: the chat's cap. Unknown ids are skipped by a turn. */
const FULL = ["notes-one", "notes-two", "team-board", "ticket-desk", "shared-drive", "wiki-pages"];

const SEED_PY = `
import json, sys
from iron_jarvis.core.db import make_engine
from iron_jarvis.capability_search import misses as M
db, exts = sys.argv[1], json.loads(sys.argv[2])
eng = make_engine(db)
query = "open a file in OneDrive / onedrive file / cloud drive file"
gid = ""
for n, words in enumerate(["open the spring plan in my OneDrive", "find last week's notes in my OneDrive"]):
    gid = M.keep(eng, words=words, query=query, kind="unknown", unknown=["onedrive"],
                 thread_id="ext-fit-" + str(n), surface="chat", extensions=exts)
print(gid)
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

/** The daemon's stream, as the page reads it, with `use_extension` added to
 *  each approval frame (the one field a lookup-raised card carries). */
async function addUseExtension(page: Page): Promise<void> {
  await page.addInitScript((ext) => {
    const real = window.fetch.bind(window);
    const w = window as unknown as { __useExt: number };
    w.__useExt = 0;
    const fix = (frame: string) =>
      /^event: approval\r?$/m.test(frame)
        ? frame.replace(/^data: (.*)$/m, (whole, json: string) => {
            try {
              const d = JSON.parse(json) as Record<string, unknown>;
              d.use_extension = ext;
              w.__useExt += 1;
              return `data: ${JSON.stringify(d)}`;
            } catch {
              return whole;
            }
          })
        : frame;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const res = await real(input, init);
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (!/\/chat\/(stream|turns\/[^/?]+\/stream)/.test(url) || !res.body) return res;
      if (!(res.headers.get("content-type") || "").includes("text/event-stream")) return res;
      const dec = new TextDecoder();
      const enc = new TextEncoder();
      let buf = "";
      const body = res.body.pipeThrough(
        new TransformStream<Uint8Array, Uint8Array>({
          transform(chunk, ctl) {
            buf += dec.decode(chunk, { stream: true });
            let i = buf.indexOf("\n\n");
            while (i >= 0) {
              ctl.enqueue(enc.encode(fix(buf.slice(0, i + 2))));
              buf = buf.slice(i + 2);
              i = buf.indexOf("\n\n");
            }
          },
          flush(ctl) {
            if (buf) ctl.enqueue(enc.encode(fix(buf)));
          },
        }),
      );
      return new Response(body, { status: res.status, statusText: res.statusText, headers: res.headers });
    };
  }, EXT);
}

test.describe.configure({ mode: "serial" });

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
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  const name = `${info.title.slice(0, 40).replace(/[^A-Za-z0-9]+/g, "-")}-${page.viewportSize()?.width ?? ""}`;
  writeFileSync(join(OUT, `errors-${name}.txt`), (pageErrors.get(page) ?? []).join("\n"));
});

test.beforeAll(() => {
  execFileSync("uv", ["run", "--no-sync", "python", "-c", SEED_PY, DB, JSON.stringify(KEPT)], {
    cwd: resolve(HERE, "..", ".."),
    stdio: "pipe",
  });
});

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("Improvements: a missing request's Directory extensions fit, and the first opens its Connect step", async ({ page }) => {
      await page.goto("/improvements");
      const links = page.getByTestId("improvement-extensions");
      await expect(links).toBeVisible({ timeout: 120_000 });
      await expect(links).toContainText("Here are two extensions that can:");
      for (const e of KEPT) await expect(page.getByTestId(`improvement-extension-${e.id}`)).toHaveText(e.name);
      const card = page.locator("li", { has: links });
      await card.scrollIntoViewIfNeeded();
      const f = await fit(page, [
        '[data-testid="improvement-extensions"]',
        '[data-testid^="improvement-extension-"]',
        '[data-testid="improvement-home"]',
      ]);
      await save(page, `improvements-${size.width}`, f);
      inside(f, "Improvements");
      await expect(page.getByTestId("improvement-home")).toHaveText(`Open ${KEPT[0].name} in the Directory`);

      await page.getByTestId(`improvement-extension-${KEPT[0].id}`).click();
      await expect(page).toHaveURL(new RegExp(`connect=${KEPT[0].id}`), { timeout: 60_000 });
      const dir = page.getByTestId(`connector-card-${KEPT[0].id}`);
      await expect(dir).toBeVisible({ timeout: 120_000 });
      await expect(dir).toBeInViewport({ timeout: 10_000 });
      const g = await fit(page, [`[data-testid="connector-card-${KEPT[0].id}"]`]);
      await save(page, `directory-from-improvements-${size.width}`, g);
      inside(g, "Directory from Improvements");
    });

    test("the Directory opened at a card's Connect step: the card is in view with its form open", async ({ page }) => {
      await page.goto(`/settings?section=connections-apps&connect=${KEY_ROW}`);
      const dir = page.getByTestId(`connector-card-${KEY_ROW}`);
      await expect(dir).toBeVisible({ timeout: 120_000 });
      await expect(dir.locator("form input").first()).toBeVisible({ timeout: 20_000 });
      await expect(dir).toBeInViewport({ timeout: 10_000 });
      const f = await fit(page, [
        `[data-testid="connector-card-${KEY_ROW}"]`,
        `[data-testid="connector-card-${KEY_ROW}"] form input`,
        `[data-testid="connector-card-${KEY_ROW}"] form button`,
      ]);
      await save(page, `directory-connect-${size.width}`, f);
      inside(f, "Directory at its Connect step");
    });

    test("the card that asks to use an extension, then the note when every switch is on", async ({ page, request }) => {
      const t = await request.put(`${DAEMON}/chat/threads/new`, {
        data: {
          title: `Extension card fit ${size.width}`,
          messages: [],
          setup: { connectors: FULL, approval_mode: "always_ask" },
        },
      });
      expect(t.ok()).toBe(true);
      const id = ((await t.json()) as { id: string }).id;
      await addUseExtension(page);
      await page.goto(`/chat?thread=${encodeURIComponent(id)}`);
      const box = page.getByRole("textbox", { name: "Message" });
      await expect(box).toBeVisible({ timeout: 120_000 });
      await expect(page.locator("#chat-approval-mode")).toHaveAttribute("data-mode", "always_ask");
      await box.fill("Write RESULT.md with a short hello note");
      await box.press("Enter");

      const ask = page.getByTestId("dock-ask");
      const line = page.getByTestId("approval-use-extension");
      await expect(line).toBeVisible({ timeout: 90_000 });
      await expect(line).toHaveText(`Use ${EXT.name} for this chat?`);
      const f = await fit(page, [
        '[data-testid="dock-ask"]',
        '[data-testid="approval-use-extension"]',
        '[data-testid="dock-ask"] button',
      ]);
      await save(page, `use-card-${size.width}`, f);
      inside(f, "the use card");
      // Every answer on the card is reached (the line makes the card taller).
      const answers = ask.locator("button");
      for (let i = 0; i < (await answers.count()); i++) {
        await answers.nth(i).scrollIntoViewIfNeeded();
        await expect(answers.nth(i)).toBeInViewport();
      }

      const allow = ask.getByTestId("approval-scope");
      await expect(allow).toBeEnabled({ timeout: 10_000 });
      await allow.click();
      const note = page.getByTestId("extension-cap-note");
      await expect(note).toBeVisible({ timeout: 30_000 });
      await expect(note).toContainText(`${EXT.name} could not be turned on for this chat: all 6 of its connections are on.`);
      const g = await fit(page, ['[data-testid="extension-cap-note"]', '[data-testid="extension-cap-note"] button']);
      await save(page, `cap-note-${size.width}`, g);
      inside(g, "the cap note");
    });
  });
}
