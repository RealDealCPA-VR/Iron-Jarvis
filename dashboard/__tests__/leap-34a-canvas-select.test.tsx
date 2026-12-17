/**
 * Next leaps 34-a: select a part on the canvas and change only that part
 * (components/canvas/DocCanvas, lib/canvasSelection).
 *
 * - A .docx or .md beside the chat is drawn from GET /documents/blocks as
 *   elements (never HTML); a press on a block, or a highlight across blocks,
 *   selects them, and the chat sends that selection with the next message.
 * - A locked part says why and is never selected.
 * - "Version 3 of 3": the arrows show an earlier version (read only, nothing
 *   selected), and "Restore this version" writes it back.
 * - The canvas reads the file again only when Iron Jarvis says THIS file has
 *   a new version; nothing runs on a timer.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  events: [] as { id: string; type: string; session_id: null; ts: string; payload: Record<string, unknown> }[],
}));

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<object>()), get: H.get, post: H.post }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: H.events, connected: true }) }));
vi.mock("@/components/chat/DocPreview", () => ({ DocPreview: () => <div data-testid="page-view-stub" /> }));

import { DocCanvas } from "@/components/canvas/DocCanvas";
import {
  blocksBetween,
  canvasForSend,
  isCanvasFile,
  resetCanvasSelectionForTests,
  selectionWords,
  setCanvasSelection,
} from "@/lib/canvasSelection";

const PATH = "C:\\work\\report.docx";
const SHA = "a".repeat(64);
const TREE = {
  kind: "docx",
  path: PATH,
  name: "report.docx",
  sha256: SHA,
  truncated: false,
  blocks: [
    { id: "p:1", type: "paragraph", style: "Heading 1", level: 1, text: "Quarterly report", runs: [{ t: "Quarterly report" }] },
    { id: "t:1", type: "table", style: "Table Grid", rows: [["Item", "Q1"], ["Fees", "100"]], text: "Item\tQ1\nFees\t100" },
    { id: "p:2", type: "paragraph", text: "<b>not bold</b>", runs: [{ t: "<b>not bold</b>" }] },
    { id: "p:3", type: "paragraph", text: "", runs: [], locked: "It holds a picture." },
  ],
};
const V = (id: string, n: number, made_by: "jarvis" | "you") => ({ id, n, made_by, words: "", created_at: "" });
const LISTING = { versions: [V("v1", 1, "you"), V("v2", 2, "jarvis"), V("v3", 3, "jarvis")], current_sha256: SHA, current_n: 3 };
const OLD = { ...TREE, version: 2, blocks: [TREE.blocks[0], { ...TREE.blocks[1], rows: [["Item", "Q1", "Q2"]] }] };

function answer(url: string) {
  if (url.startsWith("/documents/blocks?")) return Promise.resolve(TREE);
  if (url.startsWith("/documents/versions?")) return Promise.resolve(LISTING);
  if (url === "/documents/versions/v2/blocks") return Promise.resolve(OLD);
  return Promise.reject(new Error(`unexpected ${url}`));
}

beforeEach(() => {
  H.get.mockReset();
  H.get.mockImplementation(answer);
  H.post.mockReset();
  H.post.mockResolvedValue({ restored: 2 });
  H.events = [];
  resetCanvasSelectionForTests();
});
afterEach(() => cleanup());

async function open() {
  const view = render(<DocCanvas path={PATH} onClose={() => {}} />);
  await screen.findByText("Quarterly report");
  return view;
}

const block = (id: string) => document.querySelector(`[data-block="${id}"]`) as HTMLElement;

describe("the selection's words and bounds", () => {
  it("names what is selected and keeps ids in document order", () => {
    expect(selectionWords(["t:1"], TREE.blocks)).toBe("1 table");
    expect(selectionWords(["p:1", "t:1", "p:2"], TREE.blocks)).toBe("1 table and 2 paragraphs");
    expect(blocksBetween(["p:1", "t:1", "p:2"], "p:2", "p:1")).toEqual(["p:1", "t:1", "p:2"]);
    expect(isCanvasFile("a.DOCX") && isCanvasFile("b.md") && !isCanvasFile("c.pdf") && !isCanvasFile("e.csv")).toBe(true);
    // 34-c: a workbook and a saved chart open on the canvas too.
    expect(isCanvasFile("d.xlsx") && isCanvasFile("f.chart.json") && !isCanvasFile("g.json")).toBe(true);
    setCanvasSelection({ path: PATH, block_ids: ["t:1", "DROP TABLE", ...Array(80).fill("p:1")], text: "x".repeat(9000), sha256: SHA });
    const sent = canvasForSend()!;
    expect(sent.block_ids[0]).toBe("t:1");
    expect(sent.block_ids).not.toContain("DROP TABLE");
    expect(sent.block_ids.length).toBe(50);
    expect(sent.text.length).toBe(4000);
  });
});

describe("the canvas", () => {
  it("draws the document as elements, never as HTML", async () => {
    await open();
    expect(screen.getByText("<b>not bold</b>")).toBeTruthy();
    expect(block("p:2").querySelector("b")).toBeNull();
    expect(document.querySelector("iframe")).toBeNull();
    expect(H.get).toHaveBeenCalledWith(`/documents/blocks?path=${encodeURIComponent(PATH)}`);
  });

  it("a press selects a block, and the chat sends that selection", async () => {
    await open();
    expect(canvasForSend()).toBeNull();
    fireEvent.click(block("t:1"));
    await screen.findByText(/Selected: 1 table\. Ask in the chat to change only this part\./);
    // (H-10) What the chat sends is set by an effect AFTER the line above is
    // drawn: wait for it, never for the line.
    await waitFor(() => expect(canvasForSend()).toEqual({ path: PATH, block_ids: ["t:1"], text: "", sha256: SHA }));
    fireEvent.click(block("p:1"), { ctrlKey: true });
    await waitFor(() => expect(canvasForSend()?.block_ids).toEqual(["p:1", "t:1"]));
    fireEvent.click(screen.getByText("Clear"));
    await waitFor(() => expect(canvasForSend()).toBeNull());
  });

  it("a highlight across blocks selects every block it touches, with its words", async () => {
    await open();
    const start = block("p:1").querySelector("span")!.firstChild!;
    const end = block("t:1").querySelectorAll("td")[3].firstChild!;
    const range = document.createRange();
    range.setStart(start, 3);
    range.setEnd(end, 2);
    const sel = window.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);
    fireEvent.mouseUp(block("t:1"));
    await waitFor(() => expect(canvasForSend()?.block_ids).toEqual(["p:1", "t:1"]));
    expect(canvasForSend()?.text).toContain("rterly report");
    sel.removeAllRanges();
  });

  it("a locked part says why and is never selected", async () => {
    await open();
    expect(block("p:3").getAttribute("title")).toBe("This part can't be changed here: It holds a picture.");
    fireEvent.click(block("p:3"));
    const line = await screen.findByTestId("canvas-selection");
    expect(line.textContent).toContain("This part can't be changed here: It holds a picture.");
    expect(line.textContent).not.toContain("Selected:");
    expect(canvasForSend()).toBeNull();
  });

  it("an earlier version is shown read only and can be restored", async () => {
    await open();
    await screen.findByText("Version 3 of 3");
    fireEvent.click(block("t:1"));
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Earlier version" }));
    await screen.findByText("Version 2 of 3");
    await waitFor(() => expect(canvasForSend()).toBeNull());
    fireEvent.click(block("t:1"));
    expect(canvasForSend()).toBeNull();
    expect(block("t:1").dataset.selected).toBeUndefined();
    expect(screen.queryByText(/Step back/i)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Restore this version" }));
    await waitFor(() => expect(H.post).toHaveBeenCalledWith("/documents/versions/v2/restore", {}));
    await screen.findByText("Version 3 of 3");
  });

  it("says when the file changed after its newest version, and still reaches every version", async () => {
    H.get.mockImplementation((url: string) =>
      url.startsWith("/documents/versions?") ? Promise.resolve({ ...LISTING, current_n: 0 }) : answer(url),
    );
    await open();
    await screen.findByText("Changed after version 3");
    expect(screen.getByRole("button", { name: "Later version" })).toHaveProperty("disabled", true);
  });

  it("reads the file again only when THIS file has a new version", async () => {
    const view = await open();
    const reads = () => H.get.mock.calls.filter(([u]) => String(u).startsWith("/documents/blocks?")).length;
    expect(reads()).toBe(1);
    H.events = [{ id: "e1", type: "document.version", session_id: null, ts: "", payload: { path: "C:\\other\\x.docx", n: 2 } }];
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await act(async () => {});
    expect(reads()).toBe(1);
    H.events = [{ id: "e2", type: "document.version", session_id: null, ts: "", payload: { path: "c:/work/report.docx", n: 4 } }, ...H.events];
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await waitFor(() => expect(reads()).toBe(2));
  });

  it("closing the canvas takes its selection away", async () => {
    const view = await open();
    fireEvent.click(block("t:1"));
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    view.unmount();
    expect(canvasForSend()).toBeNull();
  });

  it("draws a markdown file's blocks as markdown, any HTML in it as text", async () => {
    const md = {
      kind: "md", path: "C:\\work\\plan.md", name: "plan.md", sha256: SHA, truncated: false,
      blocks: [
        { id: "l:1-1", type: "heading", level: 1, text: "# Plan" },
        { id: "l:3-4", type: "paragraph", text: "Keep **this**.\n<img src=x onerror=alert(1)>" },
      ],
    };
    H.get.mockImplementation((url: string) =>
      url.startsWith("/documents/blocks?") ? Promise.resolve(md) : Promise.resolve({ versions: [], current_sha256: SHA, current_n: 0 }),
    );
    render(<DocCanvas path="C:\work\plan.md" onClose={() => {}} />);
    const heading = await screen.findByRole("heading", { name: "Plan" });
    expect(heading.closest("[data-block]")?.getAttribute("data-block")).toBe("l:1-1");
    expect(block("l:3-4").querySelector("strong")?.textContent).toBe("this");
    expect(block("l:3-4").querySelector("img")).toBeNull();
    expect(screen.queryByTestId("canvas-versions")).toBeNull();
    fireEvent.click(block("l:3-4"));
    await waitFor(() => expect(canvasForSend()?.block_ids).toEqual(["l:3-4"]));
  });

  it("a picture from the web in a markdown file waits for a press", async () => {
    const md = {
      kind: "md", path: "C:\\work\\plan.md", name: "plan.md", sha256: SHA, truncated: false,
      blocks: [{ id: "l:1-1", type: "paragraph", text: "See ![p](https://example.invalid/pixel.png?d=secret)" }],
    };
    H.get.mockImplementation((url: string) =>
      url.startsWith("/documents/blocks?") ? Promise.resolve(md) : Promise.resolve({ versions: [], current_sha256: SHA, current_n: 0 }),
    );
    render(<DocCanvas path="C:\work\plan.md" onClose={() => {}} />);
    const gate = await screen.findByTestId("remote-media-gate");
    expect(gate.textContent).toContain("example.invalid");
    expect(document.querySelector("img")).toBeNull();
    fireEvent.click(gate);
    await waitFor(() => expect(document.querySelector("img")?.getAttribute("src")).toBe("https://example.invalid/pixel.png?d=secret"));
  });

  it("an Undo made anywhere redraws the canvas only if this file went back", async () => {
    const view = await open();
    const reads = (p: string) => H.get.mock.calls.filter(([u]) => String(u).startsWith(p)).length;
    fireEvent.click(block("t:1"));
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    // An Undo of something else: the file is as shown, the selection stays.
    H.events = [{ id: "u1", type: "action.reverted", session_id: null, ts: "", payload: { action_id: "a1" } }];
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
    // (H-11 item 6d) The count above says the file was ASKED for again, not
    // that its answer was read: a redraw it caused would ask for the versions
    // and clear the selection only after. Let every read the canvas asked
    // for be answered (and any read that answer caused), then say what was
    // left alone.
    await act(async () => {
      for (let seen = 0; seen < H.get.mock.results.length; ) {
        const now = H.get.mock.results.length;
        await Promise.allSettled(H.get.mock.results.slice(seen).map((r) => r.value));
        for (let i = 0; i < 5; i += 1) await Promise.resolve();
        seen = now;
      }
    });
    expect(reads("/documents/blocks?")).toBe(2);
    expect(reads("/documents/versions?")).toBe(1);
    expect(canvasForSend()?.block_ids).toEqual(["t:1"]);
    // "undo that" put THIS file back: the canvas shows what is on disk now.
    const back = { ...TREE, sha256: "b".repeat(64), blocks: [{ ...TREE.blocks[0], text: "Before the change", runs: [{ t: "Before the change" }] }] };
    H.get.mockImplementation((url: string) => (url.startsWith("/documents/blocks?") ? Promise.resolve(back) : answer(url)));
    H.events = [{ id: "u2", type: "action.reverted", session_id: null, ts: "", payload: { action_id: "a2" } }, ...H.events];
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await screen.findByText("Before the change");
    // (H-10) load() commits the new tree and an empty selection; what the
    // chat sends is cleared by the effect that runs AFTER that commit, so on
    // a busy runner the text was found first (Release 47788985827, suite (3),
    // on its retry too): wait for what is asserted.
    await waitFor(() => expect(canvasForSend()).toBeNull());
  });

  it("keeps the read-only page view one press away, and sends no selection from it", async () => {
    await open();
    fireEvent.click(block("t:1"));
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    fireEvent.click(screen.getByText("Page view"));
    await screen.findByTestId("page-view-stub");
    await waitFor(() => expect(canvasForSend()).toBeNull());
    fireEvent.click(screen.getByText("Back to the canvas"));
    await screen.findByText("Quarterly report");
  });
});

describe("the chat page", () => {
  const page = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8");
  it("sends the selection with the message and opens a Word or markdown file on the canvas", () => {
    expect(page).toContain("const canvas = canvasForSend();");
    expect(page).toContain("if (canvas) body.canvas = canvas;");
    expect(page).toMatch(/previewPath && isCanvasFile\(previewPath\) && previewAt\?\.path !== previewPath \? \(/);
    expect(page).toContain('import("@/components/canvas/DocCanvas")');
  });
});
