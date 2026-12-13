/**
 * Idea 32, phase 32-c: the "In front" line names the deck open in PowerPoint
 * (components/chat/InFrontStrip, lib/officeNow), and the chat window opens
 * beside Word or PowerPoint as it does beside Excel (lib/excelNow).
 *
 * - While PowerPoint runs, the one read (/office/live/now) answers for it too;
 *   names only: the deck's name and the slide shown.
 * - Nothing about the deck is sent until "Use it in this chat" is on for it:
 *   by the user's own press, or by itself in the window opened beside
 *   PowerPoint. The window beside one program never sends another's names.
 * - "Open beside" names the one program the line shows; with several shown it
 *   switches none on by itself.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  health: { powerpoint_open: true } as Record<string, boolean> | null,
}));

vi.mock("@/lib/api", () => ({ get: H.get }));
vi.mock("@/lib/daemon", () => ({ useDaemon: () => ({ health: H.health }) }));

import { InFrontStrip } from "@/components/chat/InFrontStrip";
import { EXCEL_USE_BESIDE_KEY, EXCEL_USE_KEY, excelNowForSend, resetExcelNowForTests } from "@/lib/excelNow";
import { decodeSlidesNow, officeNowForSend, resetOfficeNowForTests, slidesNowWords } from "@/lib/officeNow";

const DECK = { open: true, presentation: "Deck.pptx", slide: 3, unsaved: false, others: 0 };
const WORD = { open: true, document: "Letter.docx", words: 6, unsaved: false, others: 0 };
const EXCEL = { open: true, workbook: "Budget.xlsx", sheet: "Sales", selection: "B4:B9", cell: "B4", unsaved: false, others: 0 };
const ALL = { excel: EXCEL, word: WORD, powerpoint: DECK };
const DECK_ONLY = { excel: { open: false }, word: { open: false }, powerpoint: DECK };
const DECK_SENT = { powerpoint: { document: "Deck.pptx", selection: "slide 3" } };

type Bridge = {
  openBeside: ReturnType<typeof vi.fn>;
  beside: () => boolean;
  besideApp?: () => string;
  onBeside: (cb: (b: boolean, app?: string) => void) => () => void;
};
let told: ((b: boolean, app?: string) => void) | null = null;

function shell(beside: boolean, app?: string): Bridge {
  const b: Bridge = {
    openBeside: vi.fn().mockResolvedValue({ ok: true }),
    beside: () => beside,
    onBeside: (cb) => {
      told = cb;
      return () => {};
    },
  };
  if (app !== undefined) b.besideApp = () => app;
  (window as unknown as { ironjarvis?: unknown }).ironjarvis = { excel: b };
  return b;
}

beforeEach(() => {
  H.get.mockReset();
  H.get.mockResolvedValue(DECK_ONLY);
  H.health = { excel_open: false, word_open: false, powerpoint_open: true };
  window.sessionStorage.clear();
  resetExcelNowForTests();
  resetOfficeNowForTests();
  told = null;
});
afterEach(() => {
  cleanup();
  (window as unknown as { ironjarvis?: unknown }).ironjarvis = undefined;
});

describe("reading the daemon's PowerPoint answer", () => {
  it("keeps the name and the slide number only, and reads anything else as not open", () => {
    expect(decodeSlidesNow({ ...DECK, text: "the words on the slide" })).toEqual({ ...DECK, busy: "" });
    expect(decodeSlidesNow({ open: true, presentation: "" }).open).toBe(false);
    expect(decodeSlidesNow({ open: false, busy: "PowerPoint is busy." })).toMatchObject({ open: false, busy: "PowerPoint is busy." });
    expect(decodeSlidesNow(null).open).toBe(false);
    expect(slidesNowWords(decodeSlidesNow(DECK))).toBe("slide 3 of Deck.pptx");
    expect(slidesNowWords(decodeSlidesNow({ ...DECK, slide: 0 }))).toBe("Deck.pptx");
  });
});

describe("the deck on the In front line", () => {
  it("names the deck, and sends nothing until the user switches it on", async () => {
    render(<InFrontStrip />);
    const strip = await screen.findByTestId("in-front-strip");
    expect(H.get).toHaveBeenCalledWith("/office/live/now");
    expect(H.get).not.toHaveBeenCalledWith("/excel/live/now");
    expect(strip).toHaveAttribute("data-slides-on", "false");
    await waitFor(() => expect(screen.getByTestId("in-front-powerpoint")).toHaveTextContent("PowerPoint is open: Deck.pptx"));
    expect(strip).not.toHaveTextContent("slide 3");
    expect(officeNowForSend()).toBeNull();

    fireEvent.click(screen.getByTestId("excel-now-use"));
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-slides-on", "true"));
    expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with PowerPoint: slide 3 of Deck.pptx");
    expect(officeNowForSend()).toEqual(DECK_SENT);

    fireEvent.click(screen.getByTestId("excel-now-stop"));
    expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-slides-on", "false");
    expect(officeNowForSend()).toBeNull();
  });

  it("asks nothing while PowerPoint does not run, and forgets the deck when it closes", async () => {
    H.health = { excel_open: false, word_open: false, powerpoint_open: false };
    render(<InFrontStrip />);
    await act(async () => {});
    expect(H.get).not.toHaveBeenCalled();
    cleanup();
    resetExcelNowForTests();
    H.health = { powerpoint_open: true };
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    const view = render(<InFrontStrip />);
    await waitFor(() => expect(officeNowForSend()).toEqual(DECK_SENT));
    H.health = { powerpoint_open: false };
    view.rerender(<InFrontStrip />);
    await waitFor(() => expect(screen.queryByTestId("in-front-strip")).toBeNull());
    expect(officeNowForSend()).toBeNull();
  });

  it("answers all three programs from one read, under one switch", async () => {
    H.health = { excel_open: true, word_open: true, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with PowerPoint: slide 3 of Deck.pptx"));
    expect(H.get).toHaveBeenCalledTimes(1);
    expect(excelNowForSend()).toEqual({ workbook: "Budget.xlsx", sheet: "Sales", selection: "B4:B9" });
    expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" }, ...DECK_SENT });
  });

  it("reads a busy PowerPoint as not open, and sends nothing", async () => {
    window.sessionStorage.setItem(EXCEL_USE_KEY, "1");
    H.get.mockResolvedValue({ excel: { open: false }, word: { open: false }, powerpoint: { open: false, busy: "PowerPoint is busy." } });
    render(<InFrontStrip />);
    await waitFor(() => expect(H.get).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("in-front-strip")).toBeNull();
    expect(officeNowForSend()).toBeNull();
  });
});

describe("the window beside Word or PowerPoint", () => {
  it("beside PowerPoint: on for the deck alone; the workbook and the document wait for the user's own press", async () => {
    H.health = { excel_open: true, word_open: true, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    shell(true, "powerpoint");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with PowerPoint: slide 3 of Deck.pptx"));
    const strip = screen.getByTestId("in-front-strip");
    expect(strip).toHaveAttribute("data-on", "true");
    expect(strip).toHaveAttribute("data-word-on", "false");
    expect(strip).toHaveTextContent("Excel is open: Budget.xlsx");
    expect(strip).toHaveTextContent("Word is open: Letter.docx");
    expect(window.sessionStorage.getItem(EXCEL_USE_BESIDE_KEY)).toBe("powerpoint");
    expect(officeNowForSend()).toEqual(DECK_SENT);
    expect(excelNowForSend()).toBeNull();

    // Drawn anew (the user came back to the chat): still the deck alone.
    cleanup();
    resetExcelNowForTests();
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Word is open: Letter.docx"));
    expect(officeNowForSend()).toEqual(DECK_SENT);
    expect(excelNowForSend()).toBeNull();

    fireEvent.click(screen.getByTestId("excel-now-use"));
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-word-on", "true"));
    expect(excelNowForSend()).not.toBeNull();
    expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" }, ...DECK_SENT });
  });

  it("beside Word: on for the document alone", async () => {
    H.health = { excel_open: false, word_open: true, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    shell(true, "word");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Word: 6 words selected in Letter.docx"));
    expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-slides-on", "false");
    expect(officeNowForSend()).toEqual({ word: { document: "Letter.docx", selection: "6 words selected" } });
  });

  it("an older desktop app that cannot say which is beside Excel, as before", async () => {
    H.health = { excel_open: true, word_open: false, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    shell(true);
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-strip")).toHaveTextContent("Working with Excel: Sales!B4:B9 in Budget.xlsx"));
    expect(screen.getByTestId("in-front-strip")).toHaveTextContent("PowerPoint is open: Deck.pptx");
    expect(officeNowForSend()).toBeNull();
  });

  it("moved beside another program, it follows; a Stop the user pressed holds", async () => {
    H.health = { excel_open: true, word_open: false, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    shell(true, "excel");
    render(<InFrontStrip />);
    await waitFor(() => expect(excelNowForSend()).not.toBeNull());
    expect(officeNowForSend()).toBeNull();
    act(() => told?.(true, "powerpoint"));
    await waitFor(() => expect(officeNowForSend()).toEqual(DECK_SENT));
    expect(excelNowForSend()).toBeNull();

    fireEvent.click(screen.getByTestId("excel-now-stop"));
    expect(officeNowForSend()).toBeNull();
    act(() => told?.(true, "excel"));
    await act(async () => {});
    expect(excelNowForSend()).toBeNull();
    expect(officeNowForSend()).toBeNull();
    expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-on", "false");
  });

  it("beside several programs: on for none of them by itself", async () => {
    H.health = { excel_open: true, word_open: true, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    shell(true, "");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-powerpoint")).toHaveTextContent("PowerPoint is open: Deck.pptx"));
    expect(screen.getByTestId("in-front-strip")).toHaveAttribute("data-on", "false");
    expect(excelNowForSend()).toBeNull();
    expect(officeNowForSend()).toBeNull();
  });
});

describe("the Open beside press", () => {
  it("names the one program the line shows", async () => {
    const b = shell(false, "");
    render(<InFrontStrip />);
    const press = await screen.findByTestId("excel-now-beside");
    expect(press).toHaveTextContent("Open beside PowerPoint");
    fireEvent.click(press);
    expect(b.openBeside).toHaveBeenCalledWith("powerpoint");
  });

  it("with several shown, opens beside them all and switches none on by itself", async () => {
    H.health = { excel_open: true, word_open: true, powerpoint_open: true };
    H.get.mockResolvedValue(ALL);
    const b = shell(false, "");
    render(<InFrontStrip />);
    await waitFor(() => expect(screen.getByTestId("in-front-powerpoint")).toBeInTheDocument());
    const press = screen.getByTestId("excel-now-beside");
    expect(press.textContent).toBe("Open beside");
    fireEvent.click(press);
    expect(b.openBeside).toHaveBeenCalledWith("");
  });

  it("Excel alone: the same press as before", async () => {
    H.health = { excel_open: true, word_open: false, powerpoint_open: false };
    H.get.mockResolvedValue(EXCEL);
    const b = shell(false, "");
    render(<InFrontStrip />);
    const press = await screen.findByTestId("excel-now-beside");
    expect(press).toHaveTextContent("Open beside Excel");
    fireEvent.click(press);
    expect(b.openBeside).toHaveBeenCalledWith("excel");
  });
});
