import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 45-b (R5.37), LOOKED AT in a real browser at 390 × 844 and
 * 1280 × 800 (line 7 of "The check before each release ships"): the
 * Directory's own search reaching the public list of extensions.
 *
 *  1. Words typed in the Directory's search box: the line "Not here? Search
 *     all public extensions" and the sentence of what it sends, under the
 *     box. Typing sends nothing (no request is seen until Enter).
 *  2. Enter: the results, one hosted with a long name and a long address,
 *     one on this PC whose description was left out and that needs a key.
 *  3. Add on the hosted one: the paste door's own rows for it, "Add
 *     selected", then the outcome with "Sign in with <company>".
 *
 * GET /mcp/public-search, POST /mcp/import/preview and POST /mcp/import/apply
 * are STUBBED in the browser with the shapes the real daemon answers
 * (tests/test_next_leaps_45b_public_list.py pins the daemon's side): nothing
 * reaches the real public list, nothing is added, no sign-in page opens.
 * Everything else is the scratch daemon's own (a fresh home, the demo model).
 *
 * At each size the page never pans sideways and every part sits inside the
 * window. `IJ_45B_FIT_OUT=<folder>` writes the measurements and a screenshot
 * per step.
 */

const OUT = process.env.IJ_45B_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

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

const LONG_HOST = "mcp.example-cooperative-notes-and-shared-documents.test";
const HOSTED_TEXT = JSON.stringify(
  { mcpServers: { "cooperative-notes": { type: "http", url: `https://${LONG_HOST}/mcp` } } },
  null,
  2,
);
const LOCAL_TEXT = JSON.stringify(
  {
    mcpServers: {
      "notes-folder": {
        command: "npx",
        args: ["-y", "@someone-with-a-long-name/notes-folder-mcp-server@0.1.4"],
        env: { NOTES_DIR: "${NOTES_DIR}", NOTES_SERVICE_KEY: "${NOTES_SERVICE_KEY}" },
      },
    },
  },
  null,
  2,
);

const ANSWER = {
  words: "notes",
  results: [
    {
      id: "test.example-cooperative-notes/cooperative-notes-and-shared-documents",
      name: "Cooperative Notes and Shared Documents for Community Groups",
      about:
        "Search, read and write the notes and shared documents of a community group, with pages, tags and comments kept in one place for every member.",
      about_left_out: false,
      version: "2.14.0",
      runs: "hosted",
      host: LONG_HOST,
      company: "Example Cooperative",
      program: "",
      needs: [],
      secret_needs: [],
      add_name: "cooperative-notes",
      add_text: HOSTED_TEXT,
    },
    {
      id: "io.github.someone-with-a-long-name/notes-folder",
      name: "Notes folder",
      about: "",
      about_left_out: true,
      version: "0.1.4",
      runs: "this_pc",
      host: "",
      company: "",
      program: "@someone-with-a-long-name/notes-folder-mcp-server",
      needs: ["NOTES_DIR", "NOTES_SERVICE_KEY"],
      secret_needs: ["NOTES_SERVICE_KEY"],
      add_name: "notes-folder",
      add_text: LOCAL_TEXT,
    },
  ],
  next: "test.example/next:1.0.0",
  left_out: 3,
  sent_to: "registry.modelcontextprotocol.io",
};

const PREVIEW = {
  servers: [
    {
      name: "cooperative-notes",
      transport: "http",
      command: null,
      args: [],
      url: `https://${LONG_HOST}/mcp`,
      header_names: [],
      env_keys: [],
      secret_keys: [],
      exists: false,
      runtime_ready: true,
      launcher_note: null,
      source: "paste",
      origin: "paste",
    },
  ],
  unrecognised: false,
};

const APPLY = {
  added: [
    {
      name: "cooperative-notes",
      tools_loaded: 0,
      note: "saved — it needs you to sign in with Example Cooperative: press Sign in with Example Cooperative",
      state: "failed",
      sign_in: { needed: true, company: "Example Cooperative" },
    },
  ],
  skipped: [],
};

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

test.describe.configure({ mode: "serial" });

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("the Directory's search reaches the public list, and Add offers the sign-in", async ({ page }) => {
      const errors: string[] = [];
      const consoleErrors: string[] = [];
      page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
      page.on("console", (m) => {
        if (m.type() === "error") consoleErrors.push(m.text());
      });
      const searches: string[] = [];
      const posts: { path: string; body: unknown }[] = [];
      await page.route("**/mcp/public-search**", async (route) => {
        if (route.request().method() !== "OPTIONS") searches.push(new URL(route.request().url()).search);
        await json(route, ANSWER);
      });
      await page.route("**/mcp/import/preview", async (route) => {
        if (route.request().method() === "POST") posts.push({ path: "preview", body: route.request().postDataJSON() });
        await json(route, PREVIEW);
      });
      await page.route("**/mcp/import/apply", async (route) => {
        if (route.request().method() === "POST") posts.push({ path: "apply", body: route.request().postDataJSON() });
        await json(route, APPLY);
      });

      await page.goto("/settings?section=connections-apps");
      const box = page.getByRole("searchbox", { name: "Search connections" });
      await expect(box).toBeVisible({ timeout: 120_000 });
      await box.click();
      await box.pressSequentially("notes", { delay: 30 });
      const line = page.getByTestId("public-search-line");
      await expect(line).toBeVisible();
      await expect(page.getByTestId("public-search-press")).toHaveText("Not here? Search all public extensions");
      await expect(page.getByTestId("public-search-sends")).toContainText("sends only the words you typed");
      // Typing sent nothing.
      expect(searches).toEqual([]);
      await line.scrollIntoViewIfNeeded();
      const f1 = await fit(page, [
        '[data-testid="public-search-line"]',
        '[data-testid="public-search-press"]',
        '[data-testid="public-search-sends"]',
      ]);
      await save(page, `line-${size.width}`, f1);
      inside(f1, "the line under the box");

      await box.press("Enter");
      const list = page.getByTestId("public-result-list");
      await expect(list).toBeVisible({ timeout: 30_000 });
      expect(searches).toEqual(["?q=notes"]);
      await expect(page.getByTestId("public-runs-cooperative-notes")).toHaveText(`Hosted at ${LONG_HOST}`);
      await expect(page.getByTestId("public-about-left-out-notes-folder")).toBeVisible();
      await expect(page.getByTestId("public-access-notes-folder")).toHaveText(
        "Needs a key: NOTES_SERVICE_KEY. Asks for: NOTES_DIR.",
      );
      await page.getByTestId("public-results").scrollIntoViewIfNeeded();
      const f2 = await fit(page, [
        '[data-testid="public-results"]',
        '[data-testid^="public-result-"]',
        '[data-testid^="public-add-"]',
        '[data-testid="public-more"]',
        '[data-testid="public-results-hide"]',
      ]);
      await save(page, `results-${size.width}`, f2);
      inside(f2, "the results");

      const row = page.getByTestId("public-result-cooperative-notes");
      await row.getByTestId("public-add-cooperative-notes").click();
      await expect(row.getByTestId("import-row-cooperative-notes")).toBeVisible({ timeout: 30_000 });
      const apply = row.getByTestId("add-pack-apply");
      await apply.scrollIntoViewIfNeeded();
      const f3 = await fit(page, [
        '[data-testid="public-result-cooperative-notes"]',
        '[data-testid="import-row-cooperative-notes"]',
        '[data-testid="add-pack-apply"]',
      ]);
      await save(page, `add-rows-${size.width}`, f3);
      inside(f3, "the add rows");

      await apply.click();
      const outcome = row.getByTestId("import-result-cooperative-notes");
      await expect(outcome).toBeVisible({ timeout: 30_000 });
      const press = outcome.getByTestId("sign-in-cooperative-notes");
      await expect(press).toContainText("Sign in with Example Cooperative");
      await press.scrollIntoViewIfNeeded();
      const f4 = await fit(page, [
        '[data-testid="import-result-cooperative-notes"]',
        '[data-testid="sign-in-cooperative-notes"]',
      ]);
      await save(page, `sign-in-${size.width}`, f4);
      inside(f4, "the outcome with the sign-in press");

      expect(posts.map((p) => p.path)).toEqual(["preview", "apply"]);
      expect((posts[0].body as { text: string }).text).toBe(HOSTED_TEXT);
      expect(errors).toEqual([]);
      if (OUT) writeFileSync(join(OUT, `console-errors-${size.width}.txt`), consoleErrors.join("\n"));
    });
  });
}
