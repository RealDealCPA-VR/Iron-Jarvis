/**
 * Next leaps 34-c: a workbook on the canvas, as cells
 * (components/canvas/SheetCanvas, lib/canvasSelection).
 *
 * - A workbook opens on the canvas, read through GET /documents/sheet.
 * - Press a cell and drag (or Shift and press) to select a range: the chat
 *   sends `{path, sheet, range, sha256}`, and the line under the sheet says
 *   what is selected. An earlier version is never what is sent.
 * - A double-click types into a cell; Enter or leaving it saves through POST
 *   /documents/sheet/edit with the sha256 shown when the typing began; Escape
 *   puts it back; nothing typed, nothing sent. A refused save says why and
 *   keeps what was typed to copy.
 * - A workbook Excel has open, or one holding what the canvas cannot keep,
 *   says so and takes no typing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  events: [] as { id: string; type: string; payload?: Record<string, unknown> }[],
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<object>()), get: H.get, post: H.post }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: H.events, connected: true }) }));

import { ApiError } from "@/lib/api";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { OPEN_IN_EXCEL_LINE, UNREADABLE, cellText, shownValue, type SheetView } from "@/components/canvas/SheetCanvas";
import {
  canvasForSend,
  cellName,
  columnLetters,
  isCanvasFile,
  rangeOf,
  resetCanvasSelectionForTests,
} from "@/lib/canvasSelection";

const PATH = "C:\\work\\book.xlsx";
const SHA = "d".repeat(64);
const VIEW: SheetView = {
  kind: "sheet",
  path: PATH,
  name: "book.xlsx",
  sha256: SHA,
  sheets: ["Data", "Notes"],
  sheet: "Data",
  rows: [
    ["Item", "Q1", "Q2"],
    ["Fees", 100, 200],
    ["Costs", 50, 60],
    ["Total", 150, 260],
  ],
  first_row: 1,
  first_col: 1,
  columns: ["A", "B", "C"],
  formulas: { B4: "=SUM(B2:B3)", C4: "=SUM(C2:C3)" },
  max_row: 4,
  max_col: 3,
  truncated: false,
  locked: "",
  open_in_excel: false,
};
const LISTING = {
  versions: [
    { id: "v1", n: 1, made_by: "you", words: "as it was before the first change here", created_at: "" },
    { id: "v2", n: 2, made_by: "jarvis", words: "changed cells B2:C3 on Data (1 edit(s))", created_at: "" },
  ],
  current_sha256: SHA,
  current_n: 2,
};
let view: SheetView = VIEW;

beforeEach(() => {
  view = VIEW;
  H.events = [];
  H.get.mockReset();
  H.get.mockImplementation((url: string) => {
    if (url.startsWith("/documents/sheet?")) return Promise.resolve(view);
    if (url.startsWith("/documents/versions?")) return Promise.resolve(LISTING);
    if (url.startsWith("/documents/versions/v1/sheet")) {
      return Promise.resolve({ ...VIEW, version: 1, rows: [["Item", "Q1", "Q2"], ["Fees", 90, 200]], max_row: 2 });
    }
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  H.post.mockReset();
  H.post.mockResolvedValue({ changed: true, sha256: "e".repeat(64), version: { n: 3 } });
  resetCanvasSelectionForTests();
});
afterEach(() => cleanup());

const cell = (name: string) => document.querySelector(`[data-cell="${name}"]`) as HTMLElement;
const edits = () => H.post.mock.calls.filter(([u]) => u === "/documents/sheet/edit");

async function open() {
  render(<DocCanvas path={PATH} onClose={() => {}} />);
  await screen.findByText("Fees");
}

describe("cell names", () => {
  it("names columns and ranges as Excel does", () => {
    expect([1, 26, 27, 52, 703].map(columnLetters)).toEqual(["A", "Z", "AA", "AZ", "AAA"]);
    expect(cellName(3, 2)).toBe("B3");
    expect(rangeOf({ row: 5, col: 4 }, { row: 2, col: 2 })).toBe("B2:D5");
    expect(rangeOf({ row: 2, col: 2 }, { row: 2, col: 2 })).toBe("B2");
    expect(isCanvasFile(PATH)).toBe(true);
    expect(isCanvasFile("C:\\work\\book.xlsm")).toBe(true);
    expect(isCanvasFile("C:\\work\\book.csv")).toBe(false);
  });

  it("shows a cell's value, and types its formula", () => {
    expect(shownValue(1234.5)).toBe("1,234.5");
    expect(shownValue(true)).toBe("TRUE");
    expect(shownValue(null)).toBe("");
    expect(cellText(VIEW, { row: 4, col: 2 })).toBe("=SUM(B2:B3)");
    expect(cellText(VIEW, { row: 2, col: 2 })).toBe("100");
  });
});

describe("an answer the grid cannot draw", () => {
  it("says the file could not be read, never a broken page", async () => {
    H.get.mockImplementation((url: string) =>
      Promise.resolve(url.startsWith("/documents/sheet?") ? { ok: true } : { versions: "none" }),
    );
    render(<DocCanvas path={PATH} onClose={() => {}} />);
    await screen.findByText(UNREADABLE);
    expect(document.querySelector("[data-testid='sheet-grid']")).toBeNull();
  });
});

describe("selecting cells", () => {
  it("opens a workbook as cells, read through the sheet route", async () => {
    await open();
    expect(H.get.mock.calls.some(([u]) => String(u).startsWith(`/documents/sheet?path=${encodeURIComponent(PATH)}`))).toBe(true);
    expect(H.get.mock.calls.some(([u]) => String(u).startsWith("/documents/blocks"))).toBe(false);
    expect(cell("B4").textContent).toBe("150");
    expect(cell("B4").getAttribute("title")).toBe("=SUM(B2:B3)");
  });

  it("press and drag selects a range, and the chat sends that range", async () => {
    await open();
    fireEvent.pointerDown(cell("B2"), { pointerType: "mouse" });
    fireEvent.pointerEnter(cell("C3"));
    fireEvent.pointerUp(window);
    await screen.findByText(/Selected: 4 cells \(B2:C3\)/);
    expect(canvasForSend()).toEqual({ path: PATH, block_ids: [], text: "", sha256: SHA, sheet: "Data", range: "B2:C3" });
    expect(cell("B2").getAttribute("aria-selected")).toBe("true");
    expect(cell("A1").getAttribute("aria-selected")).toBeNull();
    // A move after the press is let go selects nothing more.
    fireEvent.pointerEnter(cell("C4"));
    expect(canvasForSend()?.range).toBe("B2:C3");
  });

  it("Shift and press stretches the range from the first cell", async () => {
    await open();
    fireEvent.pointerDown(cell("C4"), { pointerType: "mouse" });
    fireEvent.pointerUp(window);
    fireEvent.pointerDown(cell("A2"), { pointerType: "mouse", shiftKey: true });
    await waitFor(() => expect(canvasForSend()?.range).toBe("A2:C4"));
  });

  it("an earlier version is shown but never sent", async () => {
    await open();
    fireEvent.pointerDown(cell("B2"), { pointerType: "mouse" });
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Earlier version" }));
    await screen.findByText("90");
    expect(canvasForSend()).toBeNull();
    fireEvent.pointerDown(cell("B2"), { pointerType: "mouse" });
    expect(canvasForSend()).toBeNull();
    fireEvent.doubleClick(cell("B2"));
    expect(document.querySelector("input[aria-label='Type here']")).toBeNull();
  });
});

describe("typing into a cell", () => {
  const input = () => document.querySelector("input[aria-label='Type here']") as HTMLInputElement | null;

  it("a double-click types into the cell; Enter saves with the sha256 shown when typing began", async () => {
    await open();
    fireEvent.doubleClick(cell("B3"));
    await waitFor(() => expect(input()).not.toBeNull());
    expect(input()!.value).toBe("50");
    fireEvent.change(input()!, { target: { value: "55" } });
    fireEvent.keyDown(input()!, { key: "Enter" });
    await waitFor(() => expect(edits()).toHaveLength(1));
    expect(edits()[0][1]).toEqual({ path: PATH, sheet: "Data", cell: "B3", text: "55", base_sha256: SHA });
  });

  it("a formula is typed as its words", async () => {
    await open();
    fireEvent.doubleClick(cell("C4"));
    await waitFor(() => expect(input()!.value).toBe("=SUM(C2:C3)"));
  });

  it("Escape puts it back and nothing typed sends nothing", async () => {
    await open();
    fireEvent.doubleClick(cell("B3"));
    await waitFor(() => expect(input()).not.toBeNull());
    fireEvent.change(input()!, { target: { value: "999" } });
    fireEvent.keyDown(input()!, { key: "Escape" });
    await waitFor(() => expect(input()).toBeNull());
    fireEvent.doubleClick(cell("B2"));
    await waitFor(() => expect(input()).not.toBeNull());
    fireEvent.blur(input()!);
    await waitFor(() => expect(input()).toBeNull());
    expect(edits()).toHaveLength(0);
  });

  it("a refused save says why and keeps what was typed to copy", async () => {
    await open();
    H.post.mockRejectedValue(new ApiError("This workbook changed after you started typing, so nothing was saved.", 409));
    fireEvent.doubleClick(cell("B3"));
    await waitFor(() => expect(input()).not.toBeNull());
    fireEvent.change(input()!, { target: { value: "55" } });
    fireEvent.blur(input()!);
    const note = await screen.findByTestId("sheet-type-error");
    expect(note.textContent).toContain("changed after you started typing");
    expect(screen.getByRole("button", { name: "Copy what you typed" })).toBeTruthy();
  });

  it("a workbook Excel has open says so and takes no typing", async () => {
    view = { ...VIEW, open_in_excel: true };
    await open();
    expect(screen.getByTestId("sheet-open-in-excel").textContent).toBe(OPEN_IN_EXCEL_LINE);
    fireEvent.doubleClick(cell("B3"));
    expect(input()).toBeNull();
    // It can still be selected and asked about.
    fireEvent.pointerDown(cell("B3"), { pointerType: "mouse" });
    await waitFor(() => expect(canvasForSend()?.range).toBe("B3"));
  });

  it("a workbook holding what the canvas cannot keep says so and takes no typing", async () => {
    view = { ...VIEW, locked: "This workbook holds a chart, which this canvas cannot keep, so it can't be changed here: change it in Excel." };
    await open();
    expect(screen.getByTestId("sheet-locked").textContent).toContain("holds a chart");
    fireEvent.doubleClick(cell("B3"));
    expect(input()).toBeNull();
  });

  it("a workbook too big to change here is shown as it is, says so in one line, and takes no typing", async () => {
    view = {
      ...VIEW,
      too_big: true,
      locked: "This workbook is too big to change on the canvas, so it is shown here as it is. Ask in the chat about it, or change it in Excel.",
    };
    await open();
    expect(screen.getByTestId("sheet-locked").textContent).toContain("too big to change on the canvas");
    fireEvent.doubleClick(cell("B3"));
    expect(input()).toBeNull();
  });

  it("after an Undo it reads only the version list, and the sheet again only when the file changed", async () => {
    const sheetReads = () => H.get.mock.calls.filter(([u]) => String(u).startsWith("/documents/sheet?")).length;
    const listReads = () => H.get.mock.calls.filter(([u]) => String(u).startsWith("/documents/versions?")).length;
    const { rerender } = render(<DocCanvas path={PATH} onClose={() => {}} />);
    await screen.findByText("Fees");
    expect(sheetReads()).toBe(1);
    const lists = listReads();
    H.events = [{ id: "u1", type: "action.reverted", payload: {} }];
    rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await waitFor(() => expect(listReads()).toBe(lists + 1));
    expect(sheetReads()).toBe(1);
    // The file changed: now the sheet is read again.
    H.get.mockImplementation((url: string) => {
      if (url.startsWith("/documents/sheet?")) return Promise.resolve(view);
      if (url.startsWith("/documents/versions?")) return Promise.resolve({ ...LISTING, current_sha256: "f".repeat(64) });
      return Promise.reject(new Error(`unexpected ${url}`));
    });
    H.events = [{ id: "u2", type: "action.reverted", payload: {} }];
    rerender(<DocCanvas path={PATH} onClose={() => {}} />);
    await waitFor(() => expect(sheetReads()).toBe(2));
  });

  it("another sheet of the workbook is picked from the Sheet list", async () => {
    await open();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Notes" } });
    await waitFor(() =>
      expect(H.get.mock.calls.some(([u]) => String(u).endsWith("&sheet=Notes"))).toBe(true),
    );
  });
});
