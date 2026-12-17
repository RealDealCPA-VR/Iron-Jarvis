/**
 * Next leaps 34-b: type into a document on the canvas yourself, and step
 * through its versions (components/canvas/DocCanvas, CanvasVersions,
 * lib/canvasSelection).
 *
 * - A double-click on a paragraph, a table cell or a markdown block puts the
 *   caret there; leaving it (or Enter) saves it through POST
 *   /documents/blocks/edit with the sha256 the canvas showed when typing
 *   began; Escape puts it back; nothing typed, nothing sent.
 * - A refused save says why, keeps what was typed to copy, and shows the file
 *   as it is now.
 * - No typing into a locked part, an earlier version, or a Word document Word
 *   has open (which says "Open in Word: change it there.").
 * - The quiet "Versions" list says who made each version, with Compare (the
 *   lines it changed) and "Restore this version"; never "Step back".
 * - 34-b review: Compare reads both sides WHOLE from the daemon (GET
 *   /documents/versions/{id}/lines, /documents/lines), never the block tree,
 *   and a document too long even for that never reads "No words changed".
 *   Word closing the document is noticed on the next double-click and on
 *   coming back to the window. Round 4: the same words over different
 *   `unread` marks say something Compare does not read changed.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  events: [] as { id: string; type: string; session_id: null; ts: string; payload: Record<string, unknown> }[],
}));

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<object>()), get: H.get, post: H.post }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: H.events, connected: true }) }));
vi.mock("@/components/chat/DocPreview", () => ({ DocPreview: () => <div data-testid="page-view-stub" /> }));

import { ApiError } from "@/lib/api";
import { DocCanvas, typedText } from "@/components/canvas/DocCanvas";
import {
  NO_WORDS_CHANGED,
  OTHER_CHANGED,
  SAME_IN_PART,
  compactDiff,
  compareTitle,
  cutWords,
} from "@/components/canvas/CanvasVersions";
import { canType, resetCanvasSelectionForTests } from "@/lib/canvasSelection";
import { diffLines } from "@/lib/diff";

const PATH = "C:\\work\\report.docx";
const SHA = "a".repeat(64);
const TREE = {
  kind: "docx",
  path: PATH,
  name: "report.docx",
  sha256: SHA,
  truncated: false,
  blocks: [
    { id: "p:1", type: "paragraph", level: 1, text: "Quarterly report", runs: [{ t: "Quarterly report" }] },
    {
      id: "p:2", type: "paragraph", text: "Fees are 100 a month.",
      runs: [{ t: "Fees are " }, { t: "100", b: true }, { t: " a month.", i: true }],
    },
    { id: "t:1", type: "table", rows: [["Item", "Q1"], ["Fees", "100"]], text: "Item\tQ1\nFees\t100" },
    { id: "p:3", type: "paragraph", text: "See the site", runs: [{ t: "See the site" }], locked: "It holds a link." },
  ],
};
const V = (id: string, n: number, made_by: "jarvis" | "you", words: string) => ({ id, n, made_by, words, created_at: "" });
const LISTING = {
  versions: [
    V("v1", 1, "you", "as it was before the first change here"),
    V("v2", 2, "you", 'typed into a paragraph ("Fees are 100 a month.")'),
    V("v3", 3, "jarvis", "replaced a table with 1 table"),
  ],
  current_sha256: SHA,
  current_n: 3,
};
const AT = (blocks: unknown[]) => ({ ...TREE, blocks });
const V1 = AT([TREE.blocks[0], { ...TREE.blocks[1], text: "Fees are 90 a month." }, TREE.blocks[2]]);
const V2 = AT([TREE.blocks[0], TREE.blocks[1], { ...TREE.blocks[2], rows: [["Item", "Q1"], ["Fees", "90"]] }]);
const V3 = AT([TREE.blocks[0], TREE.blocks[1], TREE.blocks[2]]);
/** The same versions as the daemon reads them whole for Compare (one line per
 *  paragraph line, a table row as its cells joined by " | "). */
const L = (lines: string[], cut = false, unread: string | undefined = "same-unread") => ({ lines, cut, unread });
const LINES: Record<string, ReturnType<typeof L>> = {
  v1: L(["Quarterly report", "Fees are 90 a month.", "Item | Q1", "Fees | 100"]),
  v2: L(["Quarterly report", "Fees are 100 a month.", "Item | Q1", "Fees | 90"]),
  v3: L(["Quarterly report", "Fees are 100 a month.", "Item | Q1", "Fees | 100"]),
};
const NOW_LINES = L(["Quarterly report", "Fees are 100 a month.", "Item | Q1", "Fees | 100", "See the site"]);

function answer(url: string) {
  if (url.startsWith("/documents/blocks?")) return Promise.resolve(TREE);
  if (url.startsWith("/documents/versions?")) return Promise.resolve(LISTING);
  if (url === "/documents/versions/v1/blocks") return Promise.resolve(V1);
  if (url === "/documents/versions/v2/blocks") return Promise.resolve(V2);
  if (url === "/documents/versions/v3/blocks") return Promise.resolve(V3);
  const m = /^\/documents\/versions\/(v\d)\/lines$/.exec(url);
  if (m && LINES[m[1]]) return Promise.resolve(LINES[m[1]]);
  if (url.startsWith("/documents/lines?")) return Promise.resolve(NOW_LINES);
  return Promise.reject(new Error(`unexpected ${url}`));
}

beforeEach(() => {
  H.get.mockReset();
  H.get.mockImplementation(answer);
  H.post.mockReset();
  H.post.mockResolvedValue({ changed: true, sha256: "b".repeat(64), version: { n: 4 } });
  H.events = [];
  resetCanvasSelectionForTests();
});
afterEach(() => cleanup());

async function open(path = PATH) {
  const view = render(<DocCanvas path={path} onClose={() => {}} />);
  await screen.findByText("Quarterly report");
  return view;
}

const block = (id: string) => document.querySelector(`[data-block="${id}"]`) as HTMLElement;
const typingEl = () => document.querySelector("[data-typing]") as HTMLElement | null;
const reads = (p: string) => H.get.mock.calls.filter(([u]) => String(u).startsWith(p)).length;
const edits = () => H.post.mock.calls.filter(([u]) => u === "/documents/blocks/edit");

/** Double-click a part (or a cell of it) and wait until the typing element
 *  holds `words`: the element appears empty and is filled after it mounts, so
 *  a wait for the element alone races the fill. */
async function startTyping(id: string, words: string, target?: HTMLElement) {
  fireEvent.doubleClick(target ?? block(id));
  await waitFor(() => expect(typingEl()?.textContent).toBe(words));
  return typingEl()!;
}

describe("typing into a part", () => {
  it("a double-click puts the part's words, in their look, where they can be typed into", async () => {
    await open();
    const el = await startTyping("p:2", "Fees are 100 a month.");
    expect(el.getAttribute("contenteditable")).toBe("plaintext-only");
    expect(el.closest("[data-block]")?.getAttribute("data-block")).toBe("p:2");
    expect(el.textContent).toBe("Fees are 100 a month.");
    expect([...el.querySelectorAll("span")].map((s) => [s.textContent, s.className])).toEqual([
      ["Fees are ", ""], ["100", "font-semibold"], [" a month.", "italic"],
    ]);
  });

  it("leaving it saves it, with the version of the file the typing began on", async () => {
    await open();
    const el = await startTyping("p:2", "Fees are 100 a month.");
    el.textContent = "Fees are 120 a month, paid in advance.";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toEqual({
      path: PATH, block: "p:2", text: "Fees are 120 a month, paid in advance.", base_sha256: SHA,
    });
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
    await waitFor(() => expect(typingEl()).toBeNull());
  });

  it("Enter saves too; nothing typed sends nothing; Escape puts it back", async () => {
    await open();
    let el = await startTyping("p:1", "Quarterly report");
    fireEvent.keyDown(el, { key: "Enter" });
    await waitFor(() => expect(typingEl()).toBeNull());
    expect(edits()).toHaveLength(0);
    el = await startTyping("p:1", "Quarterly report");
    el.textContent = "Quarterly report, kept back";
    fireEvent.keyDown(el, { key: "Escape" });
    fireEvent.blur(el);
    await waitFor(() => expect(typingEl()).toBeNull());
    expect(edits()).toHaveLength(0);
    expect(block("p:1").textContent).toBe("Quarterly report");
    el = await startTyping("p:1", "Quarterly report");
    el.textContent = "Quarterly report, final";
    fireEvent.keyDown(el, { key: "Enter" });
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toMatchObject({ block: "p:1", text: "Quarterly report, final" });
  });

  it("a table takes typing one cell at a time, and the save names the cell", async () => {
    await open();
    const cell = block("t:1").querySelectorAll("td")[3];
    const el = await startTyping("t:1", "100", cell);
    expect(el.tagName).toBe("TD");
    expect(el.textContent).toBe("100");
    el.textContent = "120";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toEqual({ path: PATH, block: "t:1", text: "120", base_sha256: SHA, row: 2, column: 2 });
  });

  it("what the browser typed is read back as it was typed", () => {
    const el = document.createElement("p");
    el.textContent = "one\r\ntwo\n";
    expect(typedText(el, "one")).toBe("one\ntwo");
    expect(typedText(el, "one\n")).toBe("one\ntwo\n");
  });

  it("the typing stays while the page redraws around it", async () => {
    const view = await open();
    const el = await startTyping("p:2", "Fees are 100 a month.");
    el.textContent = "Fees are 120";
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await act(async () => {});
    expect(typingEl()).toBe(el);
    expect(el.textContent).toBe("Fees are 120");
  });

  it("a change to this file while typing waits until the typing ends", async () => {
    const view = await open();
    const el = await startTyping("p:2", "Fees are 100 a month.");
    el.textContent = "Fees are 120";
    H.events = [{ id: "e1", type: "document.version", session_id: null, ts: "", payload: { path: PATH, n: 4 } }];
    view.rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await act(async () => {});
    expect(reads("/documents/blocks?")).toBe(1);
    expect(el.textContent).toBe("Fees are 120");
    fireEvent.keyDown(el, { key: "Escape" });
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
  });

  it("a refused save says why, keeps what was typed to copy, and shows the file as it is now", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const words = "This file changed after the canvas showed it, so what you typed was not saved. The canvas shows the file as it is now.";
    H.post.mockRejectedValue(new ApiError(words, 409));
    await open();
    const el = await startTyping("p:2", "Fees are 100 a month.");
    el.textContent = "Mine, typed with care.";
    fireEvent.blur(el);
    const note = await screen.findByTestId("canvas-type-error");
    expect(within(note).getByRole("alert").textContent).toContain(words);
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
    fireEvent.click(within(note).getByRole("button", { name: "Copy what you typed" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("Mine, typed with care."));
    await within(note).findByRole("button", { name: "Copied" });
    fireEvent.click(within(note).getByRole("button", { name: "Clear" }));
    expect(screen.queryByTestId("canvas-type-error")).toBeNull();
  });

  it("a part the canvas can't type into takes no typing", async () => {
    await open();
    fireEvent.doubleClick(block("p:3"));
    await act(async () => {});
    expect(typingEl()).toBeNull();
    expect(canType(TREE.blocks[3] as never, "docx")).toBe(false);
    expect(canType({ id: "x:1", type: "other" } as never, "docx")).toBe(false);
    expect(canType({ id: "l:1-2", type: "table" } as never, "md")).toBe(true);
  });

  it("an earlier version takes no typing", async () => {
    await open();
    await screen.findByText("Version 3 of 3");
    fireEvent.click(screen.getByRole("button", { name: "Earlier version" }));
    await screen.findByText("Version 2 of 3");
    fireEvent.doubleClick(block("p:2"));
    await act(async () => {});
    expect(typingEl()).toBeNull();
  });

  it("a document open in Word says to change it there, and takes no typing", async () => {
    H.get.mockImplementation((url: string) =>
      url.startsWith("/documents/blocks?") ? Promise.resolve({ ...TREE, open_in_word: true }) : answer(url),
    );
    await open();
    expect((await screen.findByTestId("canvas-open-in-word")).textContent).toBe("Open in Word: change it there.");
    fireEvent.click(block("p:2"));
    const line = await screen.findByTestId("canvas-selection");
    expect(line.textContent).not.toContain("Double-click");
    fireEvent.doubleClick(block("p:2"));
    // It asks the daemon again (Word may have closed it), and Word still has it.
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
    await act(async () => {});
    expect(typingEl()).toBeNull();
    expect(screen.getByTestId("canvas-open-in-word").textContent).toBe("Open in Word: change it there.");
  });

  it("once Word lets the document go, a double-click types into it", async () => {
    // 34-b review: the line was read when the canvas opened; the user closes
    // Word and double-clicks. The canvas asks again, the line goes, and the
    // typing starts on the part, saved with the file's sha.
    let n = 0;
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/blocks?")) {
        n += 1;
        return Promise.resolve({ ...TREE, open_in_word: n === 1 });
      }
      return answer(url);
    });
    await open();
    await screen.findByTestId("canvas-open-in-word");
    fireEvent.doubleClick(block("p:2"));
    // Waits for the thing asserted (the part's words in the typing element),
    // never an earlier signal (the element existing).
    await waitFor(() => expect(typingEl()?.textContent).toBe("Fees are 100 a month."));
    expect(screen.queryByTestId("canvas-open-in-word")).toBeNull();
    expect(reads("/documents/blocks?")).toBe(2);
    const el = typingEl()!;
    el.textContent = "Fees are 120 a month.";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toMatchObject({ block: "p:2", text: "Fees are 120 a month.", base_sha256: SHA });
  });

  it("a table cell takes typing too once Word lets the document go", async () => {
    let n = 0;
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/blocks?")) {
        n += 1;
        return Promise.resolve({ ...TREE, open_in_word: n === 1 });
      }
      return answer(url);
    });
    await open();
    await screen.findByTestId("canvas-open-in-word");
    const cell = block("t:1").querySelector('td[data-row="2"][data-column="2"]') as HTMLElement;
    fireEvent.doubleClick(cell);
    await waitFor(() => expect(typingEl()?.textContent).toBe("100"));
    const el = typingEl()!;
    el.textContent = "120";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toMatchObject({ block: "t:1", row: 2, column: 2, text: "120", base_sha256: SHA });
  });

  it("a file Word changed before letting it go is drawn again, and nothing types into the old words", async () => {
    let n = 0;
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/blocks?")) {
        n += 1;
        return Promise.resolve(n === 1 ? { ...TREE, open_in_word: true } : { ...TREE, sha256: "c".repeat(64) });
      }
      return answer(url);
    });
    await open();
    await screen.findByTestId("canvas-open-in-word");
    fireEvent.doubleClick(block("p:2"));
    // Read again in full (the file and its versions), and drawn without the line.
    await waitFor(() => expect(screen.queryByTestId("canvas-open-in-word")).toBeNull());
    await waitFor(() => expect(reads("/documents/versions?")).toBe(2));
    expect(typingEl()).toBeNull();
    // The next double-click types, with the new file's sha.
    const el = await startTyping("p:2", "Fees are 100 a month.");
    el.textContent = "Fees are 120 a month.";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toMatchObject({ base_sha256: "c".repeat(64) });
  });

  it("coming back to the window asks Word again, and the line goes when it is no longer true", async () => {
    let n = 0;
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/blocks?")) {
        n += 1;
        return Promise.resolve({ ...TREE, open_in_word: n <= 2 });
      }
      return answer(url);
    });
    await open();
    await screen.findByTestId("canvas-open-in-word");
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
    expect(screen.getByTestId("canvas-open-in-word")).not.toBeNull();
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(screen.queryByTestId("canvas-open-in-word")).toBeNull());
    expect(reads("/documents/blocks?")).toBe(3);
    // Once the line is gone, coming back reads nothing.
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await act(async () => {});
    expect(reads("/documents/blocks?")).toBe(3);
  });

  it("the selection says how to type, once", async () => {
    await open();
    expect(screen.queryByTestId("canvas-open-in-word")).toBeNull();
    fireEvent.click(block("p:2"));
    await screen.findByText(/Selected: 1 paragraph\. Ask in the chat to change only this part\. Double-click to type into it\./);
    fireEvent.click(block("t:1"));
    await screen.findByText(/Selected: 1 table\. Ask in the chat to change only this part\. Double-click a cell to type into it\./);
    fireEvent.click(block("p:1"), { ctrlKey: true });
    await screen.findByText(/Selected: 1 table and 1 paragraph\./);
    expect(screen.getByTestId("canvas-selection").textContent).not.toContain("Double-click");
  });

  it("a markdown block is typed into as the file holds it", async () => {
    const md = {
      kind: "md", path: "C:\\work\\plan.md", name: "plan.md", sha256: SHA, truncated: false,
      blocks: [
        { id: "l:1-1", type: "heading", level: 1, text: "# Quarterly report" },
        { id: "l:3-4", type: "paragraph", text: "Keep **this**.\nAnd this." },
      ],
    };
    H.get.mockImplementation((url: string) =>
      url.startsWith("/documents/blocks?") ? Promise.resolve(md) : Promise.resolve({ versions: [], current_sha256: SHA, current_n: 0 }),
    );
    await open("C:\\work\\plan.md");
    const el = await startTyping("l:3-4", "Keep **this**.\nAnd this.");
    expect(el.textContent).toBe("Keep **this**.\nAnd this.");
    el.textContent = "Keep **this**, kindly.\nAnd this.";
    fireEvent.blur(el);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toEqual({
      path: "C:\\work\\plan.md", block: "l:3-4", text: "Keep **this**, kindly.\nAnd this.", base_sha256: SHA,
    });
  });
});

describe("the versions list and Compare", () => {
  it("lists who made each version, newest first, and never says Step back", async () => {
    await open();
    const toggle = await screen.findByRole("button", { name: "Versions" });
    expect(screen.queryByTestId("canvas-version-list")).toBeNull();
    fireEvent.click(toggle);
    const list = await screen.findByTestId("canvas-version-list");
    const rows = within(list).getAllByRole("listitem");
    expect(rows.map((r) => r.getAttribute("data-version"))).toEqual(["3", "2", "1"]);
    expect(rows[0].textContent).toContain("made by Jarvis");
    expect(rows[0].textContent).toContain("(the file now)");
    expect(rows[1].textContent).toContain("yours");
    expect(rows[1].textContent).toContain('typed into a paragraph ("Fees are 100 a month.")');
    expect(within(rows[0]).queryByRole("button", { name: "Restore this version" })).toBeNull();
    expect(within(rows[2]).queryByRole("button", { name: "Compare" })).toBeNull();
    expect(screen.queryByText(/Step back/i)).toBeNull();
  });

  it("Compare shows the lines a version changed, against the one before it", async () => {
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    const row3 = within(list).getAllByRole("listitem")[0];
    fireEvent.click(within(row3).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(view.textContent).toContain("Version 3 compared with version 2");
    // Read whole from the daemon, never from the block tree (which stops at
    // 3000 parts and a table's first 400 rows).
    expect(H.get).toHaveBeenCalledWith("/documents/versions/v2/lines");
    expect(H.get).toHaveBeenCalledWith("/documents/versions/v3/lines");
    expect(H.get).not.toHaveBeenCalledWith("/documents/versions/v2/blocks");
    expect(H.get).not.toHaveBeenCalledWith("/documents/versions/v3/blocks");
    const changed = [...view.querySelectorAll("[data-kind]")]
      .filter((r) => r.getAttribute("data-kind") !== "same")
      .map((r) => [r.getAttribute("data-kind"), r.textContent]);
    expect(changed).toEqual([["removed", "−Taken out: Fees | 90"], ["added", "+Added: Fees | 100"]]);
    expect(view.textContent).toContain("+1");
    expect(view.textContent).toContain("−1");
    fireEvent.click(within(view).getByRole("button", { name: "Back to the canvas" }));
    await waitFor(() => expect(screen.queryByTestId("canvas-compare")).toBeNull());
    expect(block("p:2")).not.toBeNull();
  });

  it("Restore this version from the list writes that version back", async () => {
    H.post.mockResolvedValue({ restored: 1 });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    const row1 = within(list).getAllByRole("listitem")[2];
    fireEvent.click(within(row1).getByRole("button", { name: "Restore this version" }));
    await waitFor(() => expect(H.post).toHaveBeenCalledWith("/documents/versions/v1/restore", {}));
    await waitFor(() => expect(reads("/documents/blocks?")).toBe(2));
  });

  it("a file changed after its newest version compares the file now with it", async () => {
    const now = AT([TREE.blocks[0], { ...TREE.blocks[1], text: "Fees are 100 a month.\nTyped in Word." }, TREE.blocks[2]]);
    const nowLines = L(["Quarterly report", "Fees are 100 a month.", "Typed in Word.", "Item | Q1", "Fees | 100"]);
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/versions?")) return Promise.resolve({ ...LISTING, current_n: 0 });
      if (url.startsWith("/documents/blocks?")) return Promise.resolve(now);
      if (url.startsWith("/documents/lines?")) return Promise.resolve(nowLines);
      return answer(url);
    });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    const top = within(list).getAllByRole("listitem")[0];
    expect(top.textContent).toContain("The file now");
    fireEvent.click(within(top).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(view.textContent).toContain("The file now compared with version 3");
    expect(H.get).toHaveBeenCalledWith(`/documents/lines?path=${encodeURIComponent(PATH)}`);
    expect([...view.querySelectorAll('[data-kind="added"]')].map((r) => r.textContent)).toEqual(["+Added: Typed in Word."]);
  });

  it("a comparison with no changed words says so", async () => {
    H.get.mockImplementation((url: string) =>
      url === "/documents/versions/v2/lines" ? Promise.resolve(LINES.v3) : answer(url),
    );
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    fireEvent.click(within(within(list).getAllByRole("listitem")[0]).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(view.textContent).toContain("No words changed. Only the look or the settings may differ.");
    expect(screen.queryByTestId("canvas-compare-cut")).toBeNull();
  });

  it.each([
    ["something Compare does not read changed", "unread-of-v3"],
    ["a mark is missing", undefined],
  ])("the same words never read No words changed when %s", async (_why, unread) => {
    // 34-b review (round 4): a picture swapped, a link's address changed or
    // a part that cannot be read changed leave the lines as they were; the
    // daemon's `unread` marks then differ (or one is missing), and the canvas
    // says so instead of "No words changed".
    H.get.mockImplementation((url: string) => {
      if (url === "/documents/versions/v2/lines") return Promise.resolve(L(LINES.v3.lines));
      if (url === "/documents/versions/v3/lines") {
        return Promise.resolve(unread ? L(LINES.v3.lines, false, unread) : { lines: LINES.v3.lines, cut: false });
      }
      return answer(url);
    });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    fireEvent.click(within(within(list).getAllByRole("listitem")[0]).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(within(view).getByTestId("canvas-compare-same").textContent).toBe(OTHER_CHANGED);
    expect(view.textContent).not.toContain("No words changed");
    expect(OTHER_CHANGED).toBe(
      "The words Compare reads are the same, but something else in the file changed that Compare does not read, such as a picture, a link or embedded content.",
    );
  });

  it("a document too long to read whole is compared in its first part, and never reads No words changed", async () => {
    // 34-b review: the daemon reads a version whole up to 50,000 lines; past
    // that `cut` says only the first lines were read, and the rest may hold
    // the change.
    const first = Array.from({ length: 60 }, (_, i) => `Line ${i + 1} of the report.`);
    H.get.mockImplementation((url: string) => {
      if (url === "/documents/versions/v2/lines") return Promise.resolve(L(first, true));
      if (url === "/documents/versions/v3/lines") return Promise.resolve(L(first, true));
      return answer(url);
    });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    fireEvent.click(within(within(list).getAllByRole("listitem")[0]).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(within(view).getByTestId("canvas-compare-cut").textContent).toBe(
      "This document is long, so only its first 60 lines were compared; the rest was not read.",
    );
    expect(view.textContent).toContain(SAME_IN_PART);
    expect(view.textContent).not.toContain("No words changed");
    expect(cutWords(50000)).toBe("This document is long, so only its first 50,000 lines were compared; the rest was not read.");
    expect(NO_WORDS_CHANGED).toBe("No words changed. Only the look or the settings may differ.");
  });

  it("a long document cut short still shows the changes it read, and says the rest was not read", async () => {
    const first = Array.from({ length: 60 }, (_, i) => `Line ${i + 1} of the report.`);
    const typed = first.map((l, i) => (i === 30 ? "Line 31, typed." : l));
    H.get.mockImplementation((url: string) => {
      if (url === "/documents/versions/v2/lines") return Promise.resolve(L(first, true));
      if (url === "/documents/versions/v3/lines") return Promise.resolve(L(typed, false));
      return answer(url);
    });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    fireEvent.click(within(within(list).getAllByRole("listitem")[0]).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    expect(within(view).getByTestId("canvas-compare-cut").textContent).toContain("only its first 60 lines were compared");
    expect([...view.querySelectorAll('[data-kind="added"]')].map((r) => r.textContent)).toEqual(["+Added: Line 31, typed."]);
  });

  it("a long document compares exactly: one word typed into one paragraph reads +1 −1", async () => {
    // 34-b review: past 1500 lines lib/diff used to give up and read every
    // line as taken out and put in. The canvas compares whole versions.
    const long = (changed: string) =>
      L(Array.from({ length: 2000 }, (_, i) => (i === 1200 ? changed : `Line ${i + 1} of the report.`)));
    H.get.mockImplementation((url: string) => {
      if (url === "/documents/versions/v2/lines") return Promise.resolve(long("Fees are 100 a month."));
      if (url === "/documents/versions/v3/lines") return Promise.resolve(long("Fees are 120 a month."));
      return answer(url);
    });
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Versions" }));
    const list = await screen.findByTestId("canvas-version-list");
    fireEvent.click(within(within(list).getAllByRole("listitem")[0]).getByRole("button", { name: "Compare" }));
    const view = await screen.findByTestId("canvas-compare");
    const changed = [...view.querySelectorAll("[data-kind]")]
      .filter((r) => r.getAttribute("data-kind") !== "same")
      .map((r) => [r.getAttribute("data-kind"), r.textContent]);
    expect(changed).toEqual([["removed", "−Taken out: Fees are 100 a month."], ["added", "+Added: Fees are 120 a month."]]);
    const counts = [...view.querySelectorAll(".text-tone-success, .text-tone-danger")]
      .filter((el) => el.tagName === "SPAN" && /^[+−]\d+$/.test(el.textContent ?? ""))
      .map((el) => el.textContent);
    expect(counts).toEqual(["+1", "−1"]);
    expect(view.textContent).toContain("1198 lines the same");
    expect(view.textContent).toContain("797 lines the same");
  });
});

describe("the words Compare reads", () => {
  it("keeps a few lines around each change and counts the rest", () => {
    const lines = diffLines(["a", "b", "c", "d", "e", "f", "g", "h"], ["a", "b", "c", "d", "E", "f", "g", "h"]);
    expect(compactDiff(lines).map((r) => (r.kind === "gap" ? `gap ${r.count}` : `${r.kind} ${r.text}`))).toEqual([
      "gap 2", "same c", "same d", "removed e", "added E", "same f", "same g", "gap 1",
    ]);
    expect(compareTitle(3, 2)).toBe("Version 3 compared with version 2");
    expect(compareTitle("now", 3)).toBe("The file now compared with version 3");
  });

  it("sets the lines both sides share at the start and the end aside, at any length (every caller of lib/diff)", () => {
    const doc = Array.from({ length: 2000 }, (_, i) => `line ${i}`);
    const typed = doc.map((l, i) => (i === 1500 ? "line 1500, changed" : l));
    const one = diffLines(doc, typed);
    expect(one.filter((l) => l.kind !== "same")).toEqual([
      { kind: "removed", text: "line 1500" }, { kind: "added", text: "line 1500, changed" },
    ]);
    expect(one.filter((l) => l.kind === "same")).toHaveLength(1999);
    expect(one.map((l) => l.text).slice(1499, 1503)).toEqual(["line 1499", "line 1500", "line 1500, changed", "line 1501"]);
    // A line put in and a line taken out, far apart, in a long text.
    const moved = [...doc.slice(0, 10), "new near the top", ...doc.slice(10, 1990), ...doc.slice(1991)];
    const two = diffLines(doc, moved);
    expect(two.filter((l) => l.kind !== "same")).toEqual([
      { kind: "added", text: "new near the top" }, { kind: "removed", text: "line 1990" },
    ]);
    // A middle past the guard with no line once on each side is still coarse there,
    // and the shared start and end stay the same.
    const middle = [...doc.slice(0, 3), ...Array.from({ length: 1600 }, (_, i) => `other ${i}`), ...doc.slice(-3)];
    const three = diffLines(doc, middle);
    expect(three.slice(0, 3).every((l) => l.kind === "same")).toBe(true);
    expect(three.slice(-3).every((l) => l.kind === "same")).toBe(true);
    expect(three.filter((l) => l.kind === "removed")).toHaveLength(1994);
    expect(three.filter((l) => l.kind === "added")).toHaveLength(1600);
    // A line moved far in a long text: every line of both sides once, in order.
    const movedFar = [...doc.slice(1, 1800), doc[0], ...doc.slice(1800)];
    const four = diffLines(doc, movedFar);
    expect(four.filter((l) => l.kind !== "removed").map((l) => l.text)).toEqual(movedFar);
    expect(four.filter((l) => l.kind !== "added").map((l) => l.text)).toEqual(doc);
    expect(four.filter((l) => l.kind !== "same")).toEqual([
      { kind: "removed", text: "line 0" }, { kind: "added", text: "line 0" },
    ]);
    // Lines that repeat (empty paragraphs) cut nothing: the shared start and
    // end still make one change exact.
    const blank = Array.from({ length: 2000 }, () => "");
    const typedOnce = blank.map((l, i) => (i === 1000 ? "typed" : l));
    expect(diffLines(blank, typedOnce).filter((l) => l.kind !== "same")).toEqual([
      { kind: "removed", text: "" }, { kind: "added", text: "typed" },
    ]);
  });
});

describe("at 390 px", () => {
  const src = readFileSync(join(__dirname, "..", "components", "canvas", "CanvasVersions.tsx"), "utf-8").replace(/\r\n/g, "\n");
  it("a double tap on a phone types instead of zooming", async () => {
    await open();
    expect(block("p:2").className.split(" ")).toContain("touch-manipulation");
  });

  /** One touch lifted off `el` at `x, y`, at `ms` on the page's clock. */
  const tap = (el: HTMLElement, x: number, y: number, ms: number, pointerType = "touch") => {
    const ev = createEvent.pointerUp(el, { pointerType, clientX: x, clientY: y, bubbles: true });
    Object.defineProperty(ev, "timeStamp", { value: ms });
    fireEvent(el, ev);
  };

  it("two taps on a phone type, whether or not its browser sends a double-click", async () => {
    await open();
    tap(block("p:2"), 40, 60, 1000);
    await act(async () => {});
    expect(typingEl()).toBeNull();
    tap(block("p:2"), 46, 64, 1300);
    await waitFor(() => expect(typingEl()?.closest("[data-block]")?.getAttribute("data-block")).toBe("p:2"));
    await waitFor(() => expect(typingEl()?.textContent).toBe("Fees are 100 a month."));
    // A browser that also sends the double-click starts nothing more.
    fireEvent.doubleClick(typingEl()!);
    await act(async () => {});
    expect(document.querySelectorAll("[data-typing]")).toHaveLength(1);
  });

  it("a table cell takes two taps too, and the save names the cell", async () => {
    await open();
    const cell = block("t:1").querySelectorAll("td")[3] as HTMLElement;
    tap(cell, 80, 120, 2000);
    tap(cell, 82, 121, 2200);
    await waitFor(() => expect(typingEl()?.tagName).toBe("TD"));
    await waitFor(() => expect(typingEl()?.textContent).toBe("100"));
    typingEl()!.textContent = "120";
    fireEvent.blur(typingEl()!);
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toMatchObject({ block: "t:1", text: "120", row: 2, column: 2 });
  });

  it("a mouse, two parts, taps too slow or too far apart: no typing", async () => {
    await open();
    tap(block("p:2"), 40, 60, 1000, "mouse");
    tap(block("p:2"), 40, 60, 1100, "mouse");
    tap(block("p:1"), 40, 20, 2000);
    tap(block("p:2"), 40, 24, 2100);
    tap(block("p:2"), 40, 60, 3000);
    tap(block("p:2"), 40, 60, 3401);
    tap(block("p:2"), 40, 60, 5000);
    tap(block("p:2"), 90, 60, 5100);
    await act(async () => {});
    expect(typingEl()).toBeNull();
  });

  it("the list's rows and the compared lines wrap instead of panning", () => {
    expect(src.match(/role="listitem"[^>]*className="flex flex-wrap/g)?.length).toBe(1);
    expect(src).toContain('className={`flex flex-wrap items-center gap-x-2 gap-y-1 px-1 py-1.5');
    expect(src).toContain("whitespace-pre-wrap break-words");
    expect(src).not.toMatch(/\bw-\[\d{3,}px\]|min-w-\[\d{3,}px\]/);
  });
});
