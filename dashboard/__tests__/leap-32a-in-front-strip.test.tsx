/**
 * Idea 32, phase 32-a: the "In front" line above the chat's message box names
 * the document open in Word too (components/chat/InFrontStrip, lib/officeNow).
 *
 * - Nothing is asked, and nothing is drawn, while /health says neither Excel
 *   nor Word runs.
 * - While Word runs, ONE read (/office/live/now) answers for Excel and Word;
 *   while only Excel runs, Excel's own read is asked exactly as before.
 * - Names only: the document's name and how many words are selected. Nothing
 *   is sent with a message until the user presses "Use it in this chat" (the
 *   one switch for both); Stop takes it back.
 * - Read again when the window gains focus, never on a timer.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  health: { excel_open: false, word_open: true } as { excel_open?: boolean; word_open?: boolean } | null,
}));

vi.mock("@/lib/api", () => ({ get: H.get }));
vi.mock("@/lib/daemon", () => ({ useDaemon: () => ({ health: H.health }) }));

import { InFrontStrip } from "@/components/chat/InFrontStrip";
import { EXCEL_NOW_MIN_GAP_MS, EXCEL_USE_KEY, excelNowForSend, resetExcelNowForTests } from "@/lib/excelNow";
import { decodeWordNow, officeNowForSend, resetOfficeNowForTests, wordNowWords } from "@/lib/officeNow";

const WORD = { open: true, document: "Letter.docx", words: 6, unsaved: true, others: 0 };
const EXCEL = { open: true, workbook: "Budget.xlsx", sheet: "Sales", selection: "B4:B9", cell: "B4", unsaved: false, others: 0 };
const BOTH = { excel: EXCEL, word: WORD, powerpoint: { open: false } };

function answer(url: string) {
  if (url === "/office/live/now") return Promise.resolve(BOTH);
  if (url === "/excel/live/now") return Promise.resolve(EXCEL);
  return Promise.reject(new Error(`unexpected ${url}`));
}

beforeEach(() => {
  H.get.mockReset();
  H.get.mockImplementation(answer);
  H.health = { excel_open: false, word_open: true };
  window.sessionStorage.clear();
  resetExcelNowForTests();
  resetOfficeNowForTests();
});
afterEach(() => {
  cleanup();
});

describe("reading the daemon's Word answer", () => {
  it("keeps the name and a word count only, and reads anything else as not open", () => {
    expect(decodeWordNow({ ...WORD, text: "the secret words" })).toEqual({
      open: true, document: "Letter.docx", words: 6, unsaved: true, others: 0, busy: "",
    });
    expect(decodeWordNow({ open: true, document: "" }).open).toBe(false);
    expect(decodeWordNow({ open: false, busy: "Word is busy." })).toMatchObject({ open: false, busy: "Word is busy." });
    expect(decodeWordNow("nope").open).toBe(false);
    expect(wordNowWords(decodeWordNow(WORD))).toBe("6 words selected in Letter.docx");
    expect(wordNowWords(decodeWordNow({ ...WORD, words: 1 }))).toBe("1 word selected in Letter.docx");
    expect(wordNowWords(decodeWordNow({ ...WORD, words: 0 }))).toBe("Letter.docx");
  });
});

describe("the In front line", () => {
  it("asks nothing and draws nothing while neither Excel nor Word runs", async () => {
    H.health = { excel_open: false, word_open: false };
    render(<InFrontStrip />);
    await act(async () => {});
    expect(H.get).not.toHaveBeenCalled();
    expect(screen.queryByTestId("in-front-strip")).toBeNull();
    cleanup();
    H.health = {}; // an older daemon says nothing about Word
    render(<InFrontStrip />);
    await act(async () => {});
    expect(H.get).not.toHaveBeenCalled();
  });

  it("names the Word document, and sends nothing until the user switches it on", async () => {
    H.get.mockResolvedValue({ excel: { open: false }, word: WORD, powerpoint: { open: false } });
    render(<InFrontStrip />);
    const strip = await screen.findByTestId("in-front-strip");
    expect(H.get).toHaveBeenCalledWith("/office/live/now");
    expect(H.get).not.toHaveBeenCalledWith("/excel/live/now");
    expect(strip).toHaveAttribute("data-on", "false");
    expect(strip).toHaveTextContent("Word is open: Letter.docx");
    expect(strip).not.toHaveTextContent("words selected");
    expect(screen.queryByTestId("in-front-excel")).toBeNull();
    expect(screen.queryByTestId("excel-now-beside")).toBeNull();
    expect(officeNowForSend()).toBeNull();

    fireEvent.click(screen.getByTestId("excel-now-use"));
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-on", "true"));
    expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Word: 6 words selected in Letter.docx");
    expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" } });
    expect(window.sessionStorage.getItem(EXCEL_USE_KEY)).toBe("1");

    fireEvent.click(screen.getByTestId("excel-now-stop"));
    expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-on", "false");
    expect(officeNowForSend()).toBeNull();
  });

  it("answers Excel and Word from one read while both run, under one switch", async () => {
    H.health = { excel_open: true, word_open: true };
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Word: 6 words selected in Letter.docx"));
    expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Excel: Sales!B4:B9 in Budget.xlsx");
    expect(H.get).toHaveBeenCalledTimes(1);
    expect(H.get).toHaveBeenCalledWith("/office/live/now");
    expect(excelNowForSend()).toEqual({ workbook: "Budget.xlsx", sheet: "Sales", selection: "B4:B9" });
    expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" } });
  });

  it("asks Excel's own read while only Excel runs, and never sends a Word name", async () => {
    H.health = { excel_open: true, word_open: false };
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Excel: Sales!B4:B9 in Budget.xlsx"));
    expect(H.get).toHaveBeenCalledWith("/excel/live/now");
    expect(H.get).not.toHaveBeenCalledWith("/office/live/now");
    expect(screen.queryByTestId("in-front-word")).toBeNull();
    expect(officeNowForSend()).toBeNull();
  });

  it("stops sending the Word name when Word closes", async () => {
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    H.get.mockResolvedValue({ excel: { open: false }, word: WORD, powerpoint: { open: false } });
    const view = render(<InFrontStrip />);
    await waitFor(() => expect(officeNowForSend()).not.toBeNull());
    H.health = { excel_open: false, word_open: false };
    view.rerender(<InFrontStrip />);
    await waitFor(() => expect(screen.queryByTestId("in-front-strip")).toBeNull());
    expect(officeNowForSend()).toBeNull();
  });

  it("reads again when the window gains focus, never on a timer", async () => {
    const t0 = 1_800_000_000_000;
    const clock = vi.spyOn(Date, "now").mockReturnValue(t0);
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    H.get.mockResolvedValue({ excel: { open: false }, word: WORD, powerpoint: { open: false } });
    render(<InFrontStrip />);
    await screen.findByTestId("in-front-strip");
    expect(H.get).toHaveBeenCalledTimes(1);
    fireEvent.focus(window); // straight away: too soon to ask again
    await act(async () => {});
    expect(H.get).toHaveBeenCalledTimes(1);
    clock.mockReturnValue(t0 + 60 * 60 * 1000); // an hour passes with no focus: still one read
    await act(async () => {});
    expect(H.get).toHaveBeenCalledTimes(1);
    H.get.mockResolvedValue({ excel: { open: false }, word: { ...WORD, words: 2 }, powerpoint: { open: false } });
    clock.mockReturnValue(t0 + 60 * 60 * 1000 + EXCEL_NOW_MIN_GAP_MS + 1);
    fireEvent.focus(window);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("2 words selected in Letter.docx"));
    clock.mockRestore();
  });

  it("in the window beside Excel, Word's name waits for the user's own press", async () => {
    // That window turns the switch on by itself, for Excel: the user never
    // pressed anything about Word, so its document must not reach a model.
    H.health = { excel_open: true, word_open: true };
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      excel: { openBeside: vi.fn(), beside: () => true, onBeside: () => () => {} },
    };
    try {
      render(<InFrontStrip />);
      await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Excel: Sales!B4:B9 in Budget.xlsx"));
      const strip = screen.getByTestId("in-front-strip");
      expect(strip).toHaveAttribute("data-on", "true");
      expect(strip).toHaveAttribute("data-word-on", "false");
      expect(strip).toHaveTextContent("Word is open: Letter.docx");
      expect(strip).not.toHaveTextContent("words selected");
      expect(excelNowForSend()).toEqual({ workbook: "Budget.xlsx", sheet: "Sales", selection: "B4:B9" });
      expect(officeNowForSend()).toBeNull();

      // Drawn anew (the user left the chat and came back): still not sent.
      cleanup();
      resetExcelNowForTests();
      render(<InFrontStrip />);
      await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Word is open: Letter.docx"));
      expect(officeNowForSend()).toBeNull();

      fireEvent.click(screen.getByTestId("excel-now-use"));
      await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-word-on", "true"));
      expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Word: 6 words selected in Letter.docx");
      expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" } });
      expect(screen.queryByTestId("excel-now-use")).toBeNull();
    } finally {
      (window as unknown as { ironjarvis?: unknown }).ironjarvis = undefined;
    }
  });

  it("reads a failed or busy answer as not open, and sends nothing", async () => {
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    H.get.mockRejectedValue(new Error("boom"));
    render(<InFrontStrip />);
    await waitFor(() => expect(H.get).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("in-front-strip")).toBeNull();
    expect(officeNowForSend()).toBeNull();
    cleanup();
    H.get.mockReset();
    H.get.mockResolvedValue({ excel: { open: false }, word: { open: false, busy: "Word is busy." }, powerpoint: { open: false } });
    render(<InFrontStrip />);
    await waitFor(() => expect(H.get).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("in-front-strip")).toBeNull();
  });
});

describe("the page and the narrow screen", () => {
  const DASH = join(__dirname, "..");
  it("the chat sends the Word name beside Excel's, read from the store at send time", () => {
    const page = readFileSync(join(DASH, "app/chat/page.tsx"), "utf-8");
    expect(page).toContain("const officeNow = officeNowForSend();");
    expect(page).toContain("if (officeNow) body.office_now = officeNow;");
    expect(page).toContain("<InFrontStrip />");
  });
  it("wraps at 390 px: every part may shrink and the line wraps", () => {
    const src = readFileSync(join(DASH, "components/chat/InFrontStrip.tsx"), "utf-8");
    expect(src).toContain('className="flex w-full min-w-0 flex-wrap');
    // Two per program (off and on): Excel, Word and, since 32-c, PowerPoint.
    expect(src.match(/min-w-0 truncate/g)?.length).toBe(6);
    expect(src).not.toMatch(/\bw-\[\d+px\]/);
  });
});
