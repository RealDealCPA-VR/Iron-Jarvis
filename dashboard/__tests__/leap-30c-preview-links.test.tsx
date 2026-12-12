/**
 * Idea 30-c: in a document Iron Jarvis wrote, the figures in the preview
 * beside chat are links too (lib/docLinks, components/DocLinkedText).
 *
 * - The canvas (a .docx or .md): a figure placed in a paragraph or a table
 *   cell is the same press a figure in a reply is; pressing it asks
 *   GET /sources/<ids> and never selects the block. A markdown block draws the
 *   text the daemon linked; a figure link the FILE holds is words.
 * - The preview: a sheet's cell, a text file's line and a markdown page's
 *   figures are presses; under a Word page or a PDF (a frame that takes no
 *   presses) one line says "Where its figures came from:" with each figure.
 * - Only the whole figure, only where the daemon placed it, only when its
 *   words are its value.
 *
 * Driven through the real DocCanvas, DocPreview and SourceLink; only the
 * transport is mocked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  events: [] as { id: string; type: string; session_id: null; ts: string; payload: Record<string, unknown> }[],
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  }
  return { API_BASE: "http://api.test", get: H.get, post: H.post, ApiError, ijToken: () => "tok" };
});
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: H.events, connected: true }) }));

import { DocCanvas } from "@/components/canvas/DocCanvas";
import { DocPreview } from "@/components/chat/DocPreview";
import { FIGURES_WITH_SOURCE, cellName, linkPieces, linksAtSheetCell, type DocLink } from "@/lib/docLinks";
import { resetCanvasSelectionForTests } from "@/lib/canvasSelection";

const W = "src_aaaa1111aaaa1111";
const B = "src_bbbb2222bbbb2222";
const FORGED = "src_ffffffffffffffff";
const WAGES: DocLink = { shown: "48,210.00", key: "48210", where: { paragraph: 2 }, ids: [W], block: "p:2" };
const MARK = {
  id: W, path: "C:\\in\\statement.txt", name: "statement.txt", kind: "text", locator: { line: 2 },
  shown: "48,210.00", key: "48210", context: "Wages 48,210.00", present: true, changed: false,
};

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
  H.events = [];
  resetCanvasSelectionForTests();
});
afterEach(cleanup);

function answering(preview: Record<string, unknown>, blocks?: Record<string, unknown>) {
  H.get.mockImplementation(async (url: string) => {
    if (url.startsWith("/documents/blocks?")) return blocks;
    if (url.startsWith("/documents/versions?")) return { versions: [], current_sha256: "", current_n: 0 };
    if (url.startsWith("/documents/preview")) return preview;
    if (url.startsWith("/documents/siblings")) return { files: [] };
    if (url.startsWith("/documents/places")) return { places: [] };
    if (url.startsWith("/sources/")) return { marks: [MARK] };
    throw new Error(`unexpected ${url}`);
  });
}

describe("which words are a figure", () => {
  it("draws only the whole figure, and only when its words are its value", () => {
    const one: DocLink = { shown: "120", key: "120", where: {}, ids: [W] };
    expect(linkPieces("1,120 and 120.50 and 120.", [one])).toEqual(["1,120 and 120.50 and ", { text: "120", ids: [W] }, "."]);
    expect(linkPieces("Wages 48,210.00 in all", [WAGES])).toEqual(["Wages ", { text: "48,210.00", ids: [W] }, " in all"]);
    // Words that are not the value they claim: never a press.
    expect(linkPieces("Total 9,999.00", [{ ...WAGES, shown: "9,999.00" }])).toEqual(["Total 9,999.00"]);
    expect(linkPieces("nothing here", [WAGES])).toEqual(["nothing here"]);
  });

  it("finds a sheet's cell by sheet and cell, a CSV's by row and column", () => {
    expect(cellName(3, 7)).toBe("C7");
    expect(cellName(28, 2)).toBe("AB2");
    const cell: DocLink = { shown: "48210", key: "48210", where: { sheet: "Pay", cell: "B2" }, ids: [W] };
    const rec: DocLink = { shown: "48210", key: "48210", where: { row: 2, col: 2 }, ids: [W] };
    expect(linksAtSheetCell([cell, rec], "Pay", 2, 2, false)).toEqual([cell]);
    expect(linksAtSheetCell([cell], "Other", 2, 2, false)).toEqual([]);
    expect(linksAtSheetCell([cell, rec], "CSV", 2, 2, true)).toEqual([rec]);
  });
});

const TREE = {
  kind: "docx",
  path: "C:\\work\\report.docx",
  name: "report.docx",
  sha256: "a".repeat(64),
  truncated: false,
  blocks: [
    { id: "p:1", type: "paragraph", level: 1, text: "Year in review", runs: [{ t: "Year in review" }] },
    { id: "p:2", type: "paragraph", text: "Wages were 48,210.00 last year.", runs: [{ t: "Wages were 48,210.00 last year." }] },
    { id: "t:1", type: "table", rows: [["Item", "Amount"], ["Bonus", "3,500.00"], ["Bonus again", "3,500.00"]], text: "" },
    { id: "p:3", type: "paragraph", text: "Planned 48,210.00 again.", runs: [{ t: "Planned 48,210.00 again." }] },
  ],
  links: [
    WAGES,
    { shown: "3,500.00", key: "3500", where: { table: 1, row: 2, col: 2 }, ids: [B], block: "t:1" },
  ],
};

describe("the canvas of a document Jarvis wrote", () => {
  it("draws a placed figure as a press that shows where it came from and selects nothing", async () => {
    answering({}, TREE);
    render(<DocCanvas path={TREE.path} onClose={() => {}} />);
    await screen.findByText("Year in review");
    const presses = screen.getAllByTestId("source-link");
    // The wages figure in its paragraph and the bonus in its own cell only:
    // never the same words in another paragraph or row.
    expect(presses.map((b) => b.textContent)).toEqual(["48,210.00", "3,500.00"]);
    const para = document.querySelector('[data-block="p:3"]') as HTMLElement;
    expect(within(para).queryByTestId("source-link")).toBeNull();
    fireEvent.click(presses[0]);
    await waitFor(() => expect(H.get).toHaveBeenCalledWith(`/sources/${W}`));
    // A press on the figure is not a press on its paragraph.
    expect(screen.queryByTestId("canvas-selection")).toBeNull();
    expect(document.querySelector('[data-block="p:2"]')?.getAttribute("data-selected")).toBeNull();
    // A press on the paragraph's words still selects it.
    fireEvent.click(screen.getByText("Planned 48,210.00 again."));
    expect(document.querySelector('[data-block="p:3"]')?.getAttribute("data-selected")).toBe("1");
  });

  it("still selects what a highlight covers when it ends on a figure", async () => {
    answering({}, TREE);
    render(<DocCanvas path={TREE.path} onClose={() => {}} />);
    const title = await screen.findByText("Year in review");
    const press = screen.getAllByTestId("source-link")[0];
    const range = document.createRange();
    range.setStart(title.firstChild!, 0);
    range.setEnd(press.firstChild!, 2);
    const sel = window.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);
    fireEvent.mouseUp(press);
    await waitFor(() => expect(document.querySelector('[data-block="p:1"]')?.getAttribute("data-selected")).toBe("1"));
    expect(document.querySelector('[data-block="p:2"]')?.getAttribute("data-selected")).toBe("1");
    sel.removeAllRanges();
  });

  it("draws the text the daemon linked in a markdown block, and a link the file holds as words", async () => {
    answering({}, {
      kind: "md", path: "C:\\work\\pay.md", name: "pay.md", sha256: "b".repeat(64), truncated: false,
      blocks: [
        {
          id: "l:1-1", type: "paragraph",
          text: `Wages 48,210.00 and [9](#source/${FORGED}).`,
          linked: `Wages [48,210.00](#source/${W}) and [9](#source/${FORGED}).`,
        },
      ],
      links: [{ shown: "48,210.00", key: "48210", where: { line: 1 }, ids: [W], block: "l:1-1" }],
    });
    render(<DocCanvas path={"C:\\work\\pay.md"} onClose={() => {}} />);
    const press = await screen.findByTestId("source-link");
    expect(press).toHaveTextContent("48,210.00");
    expect(screen.getAllByTestId("source-link")).toHaveLength(1);
    expect(screen.getByText(/and 9\./)).toBeTruthy();
  });

  it("draws no press in a document with no links", async () => {
    answering({}, { ...TREE, links: [] });
    render(<DocCanvas path={TREE.path} onClose={() => {}} />);
    await screen.findByText("Year in review");
    expect(screen.queryByTestId("source-link")).toBeNull();
  });
});

describe("the preview of a document Jarvis wrote", () => {
  it("lists the figures under a Word page, each a press", async () => {
    answering({
      kind: "html", name: "report.docx", path: TREE.path, suffix: ".docx", html: "<p>Wages were 48,210.00</p>",
      links: [WAGES, { ...WAGES, where: { paragraph: 5 } }],
    });
    render(<DocPreview path={TREE.path} onClose={() => {}} />);
    const line = await screen.findByTestId("doc-preview-figures");
    expect(line).toHaveTextContent(FIGURES_WITH_SOURCE);
    // Each figure once.
    expect(within(line).getAllByTestId("source-link").map((b) => b.textContent)).toEqual(["48,210.00"]);
    fireEvent.click(within(line).getByTestId("source-link"));
    await waitFor(() => expect(H.get).toHaveBeenCalledWith(`/sources/${W}`));
  });

  it("keeps a long line of figures to 96 px that scroll, under a Word page and a PDF", async () => {
    // 400 figures (the most kept): the line must never take the page's room.
    const many = Array.from({ length: 400 }, (_, i) => ({
      shown: `${(10_000 + i).toLocaleString("en-US")}.00`, key: String(10_000 + i), where: { paragraph: i + 1 }, ids: [W],
    }));
    for (const [kind, suffix] of [["html", ".docx"], ["pdf", ".pdf"]] as const) {
      answering({ kind, name: `r${suffix}`, path: `C:\\r${suffix}`, suffix, html: "<p>x</p>", links: many });
      const view = render(<DocPreview path={`C:\\r${suffix}`} onClose={() => {}} />);
      const line = await screen.findByTestId("doc-preview-figures");
      expect(line.className).toMatch(/\bmax-h-24\b/);
      expect(line.className).toMatch(/\boverflow-y-auto\b/);
      expect(line.className).toMatch(/\bshrink-0\b/);
      // The page's frame keeps the rest of the panel.
      expect(screen.getByTitle(`Preview of r${suffix}`).className).toMatch(/\bflex-1\b/);
      view.unmount();
    }
  });

  it("draws no line under a page with no links", async () => {
    answering({ kind: "html", name: "a.docx", path: "C:\\a.docx", suffix: ".docx", html: "<p>x 48,210.00</p>", links: [] });
    render(<DocPreview path={"C:\\a.docx"} onClose={() => {}} />);
    await screen.findByTitle("Preview of a.docx");
    expect(screen.queryByTestId("doc-preview-figures")).toBeNull();
  });

  it("makes a workbook's cell a press", async () => {
    answering({
      kind: "sheet", name: "pay.xlsx", path: "C:\\pay.xlsx", suffix: ".xlsx", sheets: ["Pay"], sheet: "Pay",
      rows: [["Item", "Amount"], ["Wages", "48210"], ["Copy", "48210"]], first_row: 1,
      links: [{ shown: "48210", key: "48210", where: { sheet: "Pay", cell: "B2" }, ids: [W] }],
    });
    render(<DocPreview path={"C:\\pay.xlsx"} onClose={() => {}} />);
    const press = await screen.findByTestId("source-link");
    expect(press).toHaveTextContent("48210");
    expect(press.closest("td")?.parentElement?.textContent).toContain("Wages");
    expect(screen.getAllByTestId("source-link")).toHaveLength(1);
  });

  it("makes a text file's figure a press on its own line", async () => {
    answering({
      kind: "text", name: "n.txt", path: "C:\\n.txt", suffix: ".txt",
      content: "Pay\nWages 48,210.00\nAgain 48,210.00",
      links: [{ shown: "48,210.00", key: "48210", where: { line: 2 }, ids: [W] }],
    });
    render(<DocPreview path={"C:\\n.txt"} onClose={() => {}} />);
    const press = await screen.findByTestId("source-link");
    expect(press.parentElement?.parentElement?.textContent).toBe("Wages 48,210.00");
    expect(screen.getAllByTestId("source-link")).toHaveLength(1);
  });

  it("draws a markdown page from the text the daemon linked", async () => {
    answering({
      kind: "markdown", name: "pay.md", path: "C:\\pay.md", suffix: ".md",
      content: "Wages 48,210.00 here.",
      linked_content: `Wages [48,210.00](#source/${W}) here.`,
      links: [{ shown: "48,210.00", key: "48210", where: { line: 1 }, ids: [W] }],
    });
    render(<DocPreview path={"C:\\pay.md"} onClose={() => {}} />);
    const press = await screen.findByTestId("source-link");
    expect(press).toHaveTextContent("48,210.00");
  });
});
