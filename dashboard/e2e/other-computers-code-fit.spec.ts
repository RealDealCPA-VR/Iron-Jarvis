import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 12-c ("Start coding work here"), LOOKED AT in a real browser at
 * 390 × 844 and 1280 × 800: Settings › Connections › Your other computers,
 * one paired computer ("desk") opened to its switches, "Start coding work
 * here" on, with two folders, one of them a long Windows path with spaces.
 *
 * The pairing is the only thing stubbed (`GET /peers` and the card's own
 * `POST /peers/check`, in the browser): the page's switch table comes from
 * the scratch daemon's real answer, and one paired computer is added to it
 * in the daemon's own shape. Nothing is
 * pressed that would write (Add and Remove are looked at, not pressed).
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth),
 * every part of the folder list sits inside the window, and no visible
 * element of the computer's row is past an edge, and the page threw nothing
 * (as send-files-fit: a console error is written beside the measurements,
 * not failed on; `next dev` logs a hydration note for the Settings header's
 * tooltip id that is not this card's). `IJ_PEER_CODE_FIT_OUT=<folder>`
 * writes the measurements, a screenshot per size and the console errors.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_PEER_CODE_FIT_OUT || "";
const PAGE = "/settings?section=connections-computers";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const LONG =
  "C:\\Users\\someone\\Documents\\Team Projects Archive\\northwind-document-delivery-and-fax-line\\website-redesign-2026";
const SHORT = "D:\\code\\shop";

function desk(): Record<string, unknown> {
  const now = new Date().toISOString();
  return {
    name: "desk",
    their_name: "desk",
    address: "http://192.168.1.20:8787",
    paired_at: now,
    last_ok_at: now,
    last_heard_at: now,
    last_error: "",
    last_error_at: null,
    heard_from: "",
    allows: { may_send_tasks: false, may_code: true, code_folders: [LONG, SHORT] },
    may_line: "It may start coding work here.",
    they_allow: { known: true, allows: [], older: false },
    they_line: "",
    kept_note: "",
    send_queued: false,
  };
}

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
    const row = document.querySelector('[data-testid="peer-desk"]');
    for (const el of row ? row.querySelectorAll("*") : []) {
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
  }, selectors);
}

const PARTS = [
  '[data-testid="peer-desk"]',
  '[data-testid="peer-code-folders-desk"]',
  '[data-testid="peer-code-folders-desk"] li',
  '[data-testid="peer-code-folders-desk"] li button',
  '[data-testid="peer-code-folder-input-desk"]',
  '[data-testid="peer-code-folders-desk"] form button',
];

const errors: string[] = [];

test.describe.serial("the coding-work folder list fits the window", () => {
  for (const size of SIZES) {
    test(`two folders, one long, ${size.width} × ${size.height}`, async ({ page }) => {
      page.on("pageerror", (e) => errors.push(`pageerror: ${size.width}: ${e.message}`));
      page.on("console", (m) => {
        if (m.type() === "error") errors.push(`${size.width} console: ${m.text()}`);
      });
      // The list (GET /peers) and the check the card makes once it has a
      // paired computer (POST /peers/check, which answers the same view).
      for (const [path, method] of [["/peers", "GET"], ["/peers/check", "POST"]] as const) {
        await page.route(`${DAEMON}${path}`, async (route) => {
          if (route.request().method() !== method) return route.continue();
          const res = await route.fetch();
          const body = (await res.json()) as Record<string, unknown>;
          await route.fulfill({ response: res, json: { ...body, peers: [desk()] } });
        });
      }
      await page.setViewportSize(size);
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.goto(PAGE);
      const row = page.getByTestId("peer-desk");
      await expect(row).toBeVisible({ timeout: 180_000 });
      await page.getByTestId("peer-may-desk").click();
      const list = page.getByTestId("peer-code-folders-desk");
      await expect(list).toBeVisible();
      await expect(list).toContainText("website-redesign-2026");
      await expect(list).toContainText(SHORT);
      await list.scrollIntoViewIfNeeded();
      await expect(page.getByTestId("peer-code-folder-input-desk")).toBeInViewport();
      const f = await fit(page, PARTS);
      if (OUT) {
        mkdirSync(OUT, { recursive: true });
        writeFileSync(join(OUT, `folders-${size.width}.json`), JSON.stringify(f, null, 2));
        await page.screenshot({ path: join(OUT, `folders-${size.width}.png`), fullPage: false });
      }
      expect(f.scrollWidth, `${size.width}: no sideways pan`).toBe(f.clientWidth);
      expect(f.boxes.length, `${size.width}: measured something`).toBeGreaterThan(5);
      for (const b of f.boxes) {
        expect(b.left, `${size.width}: ${b.sel} left`).toBeGreaterThanOrEqual(0);
        expect(b.right, `${size.width}: ${b.sel} right`).toBeLessThanOrEqual(f.clientWidth);
      }
      expect(f.past, `${size.width}: row elements past an edge ${f.pastSample.join(", ")}`).toBe(0);
    });
  }

  test("the page threw nothing", () => {
    if (OUT) {
      mkdirSync(OUT, { recursive: true });
      writeFileSync(join(OUT, "console-errors.txt"), errors.join("\n\n"));
    }
    expect(errors.filter((e) => e.startsWith("pageerror:")), "the page threw").toEqual([]);
  });
});
