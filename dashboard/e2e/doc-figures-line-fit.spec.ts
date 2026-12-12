import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Idea 30-c: the line under a Word page or a PDF that lists where a written
 * document's figures came from ("Where its figures came from:"), LOOKED AT in
 * a real browser (review of 30-c: a line with no height limit could squeeze
 * the page it sits under to nothing on a phone).
 *
 * Against the scratch daemon (fresh home, offline mock model), with the
 * document routes STUBBED in the browser (a fresh home has no document Iron
 * Jarvis wrote): a Word document whose file beside lists 400 linked figures
 * (the most kept), opened in the chat's file panel, then its Page view; and
 * a PDF with the same 400. At 390 x 844 and 1280 x 800:
 *
 *   - the line is at most 96 px tall and scrolls inside itself;
 *   - the page above it keeps the rest of the panel (at least 300 px tall);
 *   - the line and the page sit inside the window, with no sideways pan.
 *
 * Screenshots go to IJ_DOCFIG_OUT when it is set.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_DOCFIG_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const DOCX = "C:/work/report.docx";
const PDF = "C:/work/report.pdf";
const W = "src_aaaa1111aaaa1111";

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};
async function answer(route: Route, body: unknown): Promise<void> {
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

/** 400 distinct figures, as the daemon hands them over. */
const MANY = Array.from({ length: 400 }, (_, i) => ({
  shown: `${(48_210 + i * 7).toLocaleString("en-US")}.00`,
  key: String(48_210 + i * 7),
  where: { paragraph: 2 },
  ids: [W],
}));

const PAGE_HTML =
  "<html><body style='font-family:serif;padding:24px'><h1>Year in review</h1>" +
  Array.from({ length: 40 }, (_, i) => `<p>Line ${i + 1}: wages were 48,210.00 last year.</p>`).join("") +
  "</body></html>";

const TREE = {
  kind: "docx",
  path: DOCX,
  name: "report.docx",
  sha256: "a".repeat(64),
  truncated: false,
  blocks: [
    { id: "p:1", type: "paragraph", level: 1, text: "Year in review", runs: [{ t: "Year in review" }] },
    {
      id: "p:2",
      type: "paragraph",
      text: "Wages were 48,210.00 last year.",
      runs: [{ t: "Wages were 48,210.00 last year." }],
    },
  ],
  links: [{ ...MANY[0], block: "p:2" }],
};

/** A one-page PDF, built here (offsets counted), so the frame draws a page. */
function onePagePdf(): Buffer {
  const objs = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    "",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  const stream = "BT /F1 18 Tf 72 720 Td (Wages were 48,210.00 last year.) Tj ET";
  objs[3] = `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`;
  let out = "%PDF-1.4\n";
  const offsets: number[] = [];
  objs.forEach((body, i) => {
    offsets.push(out.length);
    out += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n`;
  for (const o of offsets) out += `${String(o).padStart(10, "0")} 00000 n \n`;
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}

async function stubDocuments(page: Page): Promise<void> {
  const pdf = onePagePdf();
  await page.route(`${DAEMON}/documents/**`, async (route) => {
    const url = new URL(route.request().url());
    const path = url.searchParams.get("path") || "";
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    if (url.pathname === "/documents/preview") {
      if (path.endsWith(".pdf")) return answer(route, { kind: "pdf", name: "report.pdf", path, suffix: ".pdf", links: MANY });
      return answer(route, { kind: "html", name: "report.docx", path, suffix: ".docx", html: PAGE_HTML, links: MANY });
    }
    if (url.pathname === "/documents/file") {
      return route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/pdf" }, body: pdf });
    }
    if (url.pathname === "/documents/blocks") return answer(route, TREE);
    if (url.pathname === "/documents/versions") return answer(route, { versions: [], current_sha256: "", current_n: 0 });
    if (url.pathname === "/documents/siblings") return answer(route, { files: [] });
    if (url.pathname === "/documents/places") return answer(route, { places: [] });
    return route.continue();
  });
}

async function shot(page: Page, name: string) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

async function noPan(page: Page, label: string) {
  const pan = await page.evaluate(() => {
    const el = document.scrollingElement || document.documentElement;
    return { sw: el.scrollWidth, vw: window.innerWidth };
  });
  expect.soft(pan.sw, `${label}: no sideways pan`).toBeLessThanOrEqual(pan.vw);
}

/** The line and the page frame above it: sizes and places. */
async function measure(page: Page, frameTitle: string) {
  return page.evaluate((title) => {
    const line = document.querySelector('[data-testid="doc-preview-figures"]') as HTMLElement | null;
    const frame = document.querySelector(`iframe[title="${title}"]`) as HTMLElement | null;
    const r = (e: HTMLElement | null) => {
      if (!e) return null;
      const b = e.getBoundingClientRect();
      return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, h: b.height };
    };
    return {
      vw: window.innerWidth,
      vh: window.innerHeight,
      line: r(line),
      frame: r(frame),
      scrolls: line ? line.scrollHeight > line.clientHeight : false,
      presses: line ? line.querySelectorAll('[data-testid="source-link"]').length : 0,
    };
  }, frameTitle);
}

async function checkFits(page: Page, frameTitle: string, label: string) {
  await expect(page.getByTestId("doc-preview-figures")).toBeVisible({ timeout: 60_000 });
  await expect(page.locator(`iframe[title="${frameTitle}"]`)).toBeVisible();
  const m = await measure(page, frameTitle);
  expect(m.line, `${label}: the line is drawn`).not.toBeNull();
  expect(m.frame, `${label}: the page is drawn`).not.toBeNull();
  const line = m.line!;
  const frame = m.frame!;
  expect.soft(m.presses, `${label}: each figure once, a press`).toBe(400);
  expect.soft(line.h, `${label}: the line is at most 96 px`).toBeLessThanOrEqual(96.5);
  expect.soft(m.scrolls, `${label}: the line scrolls inside itself`).toBe(true);
  expect.soft(frame.h, `${label}: the page keeps the panel`).toBeGreaterThanOrEqual(300);
  expect.soft(frame.bottom, `${label}: the page sits above the line`).toBeLessThanOrEqual(line.top + 0.5);
  for (const [name, box] of [["line", line], ["page", frame]] as const) {
    expect.soft(box.left, `${label}: ${name} left`).toBeGreaterThanOrEqual(-0.5);
    expect.soft(box.right, `${label}: ${name} right`).toBeLessThanOrEqual(m.vw + 0.5);
    expect.soft(box.bottom, `${label}: ${name} bottom`).toBeLessThanOrEqual(m.vh + 0.5);
  }
  await noPan(page, label);
}

async function openFile(page: Page, path: string) {
  // What a figure's press in a reply sends (lib/sourceLink OPEN_PLACE_EVENT);
  // the chat page answers it by opening the file in its panel.
  await page.evaluate((p) => {
    window.dispatchEvent(new CustomEvent("ij:open-place", { detail: { path: p }, cancelable: true }));
  }, path);
}

for (const size of SIZES) {
  const tag = `${size.width}x${size.height}`;
  test.describe(`at ${tag}`, () => {
    test.use({ viewport: { width: size.width, height: size.height } });

    test("the line of a written document's figures stays small and the page keeps the panel", async ({ page }) => {
      const errors: string[] = [];
      const consoleErrors: string[] = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => {
        if (m.type() === "error") consoleErrors.push(m.text());
      });
      await stubDocuments(page);
      await page.goto("/chat");
      await expect(page.getByRole("textbox").first()).toBeVisible({ timeout: 120_000 });

      // A Word document opens on the canvas; its Page view is the preview.
      await openFile(page, DOCX);
      const pageView = page.getByRole("button", { name: "Page view" });
      await expect(pageView).toBeVisible({ timeout: 60_000 });
      await pageView.click();
      await checkFits(page, "Preview of report.docx", `${tag} Word page`);
      await shot(page, `docfig-${tag}-1-word`);

      // A PDF opens in the preview.
      await openFile(page, PDF);
      await checkFits(page, "Preview of report.pdf", `${tag} PDF`);
      await shot(page, `docfig-${tag}-2-pdf`);

      expect.soft(errors, `${tag}: no page errors`).toEqual([]);
      // React's own complaints about this panel (a key, a nesting) fail it.
      expect.soft(consoleErrors.filter((t) => /Each child in a list|validateDOMNesting|cannot be a descendant/.test(t)),
        `${tag}: no React warning`).toEqual([]);
      if (OUT) writeFileSync(join(OUT, `console-${tag}.txt`), consoleErrors.join("\n---\n"), "utf-8");
    });
  });
}
