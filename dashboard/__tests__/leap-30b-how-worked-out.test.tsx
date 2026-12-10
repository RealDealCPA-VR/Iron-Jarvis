/**
 * Idea 30-b: a worked-out figure shows how it was built (v1.710.0).
 *
 * - A figure whose record is a calculation asks the chat page to open "How
 *   this was worked out" (OPEN_WORKING_EVENT); where nothing answers (Quick
 *   Ask), the calculation is said in words beside the figure.
 * - HowWorkedOut shows the calculation and, for each input, where it came
 *   from: a file's cell opens the file there (OPEN_PLACE_EVENT), a cell of a
 *   workbook open in Excel is shown in Excel (POST /excel/live/goto), an
 *   input worked out itself opens its own calculation (Back returns), an
 *   input found in nothing read says there is no record.
 * - A record that is a cell of a workbook open in Excel shows that cell.
 * - Copy message keeps the words of a cell's link too.
 *
 * Driven through the real Markdown renderer and the real component; only the
 * transport is mocked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));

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

import { Markdown } from "@/components/Markdown";
import { HowWorkedOut } from "@/components/chat/HowWorkedOut";
import {
  HOW_WORKED_OUT,
  INPUT_NO_RECORD,
  MADE_FROM,
  OPEN_PLACE_EVENT,
  OPEN_WORKING_EVENT,
  WORKED_OUT_TOO,
  withoutPlaceLinks,
  type SourceMark,
} from "@/lib/sourceLink";

const TRAVEL: SourceMark = {
  id: "src_aaaa1111aaaa1111",
  path: "C:\\Work\\expenses.xlsx",
  name: "expenses.xlsx",
  kind: "sheet",
  locator: { sheet: "Expenses", cell: "B2" },
  shown: "1655.8",
  key: "1655.8",
  context: "Expenses!B2 · Travel: 1655.8",
  present: true,
  changed: false,
};
const TAX_LIVE: SourceMark = {
  id: "src_bbbb2222bbbb2222",
  path: "",
  name: "Budget.xlsx",
  kind: "excel",
  locator: { workbook: "Budget.xlsx", sheet: "Data", cell: "B3" },
  shown: "120.05",
  key: "120.05",
  context: "Data!B3 · Tax: 120.05",
  present: true,
  changed: null,
};
const SUBTOTAL: SourceMark = {
  id: "src_dddd4444dddd4444",
  path: "",
  name: "",
  kind: "calc",
  locator: { expression: "=1655.80+120.05", label: "subtotal", inputs: [] },
  shown: "1,775.85",
  key: "1775.85",
  context: "subtotal: =1655.80+120.05 = 1,775.85",
  present: true,
  changed: null,
};
const TOTAL: SourceMark = {
  id: "src_cccc3333cccc3333",
  path: "",
  name: "",
  kind: "calc",
  locator: { expression: "=subtotal+1655.80+120.05+9.99", label: "total", inputs: [], more: 2 },
  shown: "3,561.69",
  key: "3561.69",
  context: "total: =subtotal+1655.80+120.05+9.99 = 3,561.69",
  present: true,
  changed: null,
  inputs: [
    { name: "subtotal", shown: "1,775.85", marks: [SUBTOTAL] },
    { name: "", shown: "1655.80", marks: [TRAVEL] },
    { name: "", shown: "120.05", marks: [TAX_LIVE] },
    { name: "", shown: "9.99", marks: [] },
  ],
};

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
});
afterEach(cleanup);

function listen(name: string) {
  const seen: unknown[] = [];
  const answer = (e: Event) => {
    seen.push((e as CustomEvent).detail);
    e.preventDefault();
  };
  window.addEventListener(name, answer);
  return { seen, stop: () => window.removeEventListener(name, answer) };
}

describe("a worked-out figure in a reply", () => {
  it("asks the chat page to show how it was worked out", async () => {
    H.get.mockResolvedValue({ marks: [TOTAL] });
    const page = listen(OPEN_WORKING_EVENT);
    try {
      render(<Markdown content={"It comes to [3,561.69](#source/src_cccc3333cccc3333)."} />);
      fireEvent.click(screen.getByTestId("source-link"));
      await waitFor(() => expect(page.seen).toHaveLength(1));
      expect(H.get).toHaveBeenCalledWith("/sources/src_cccc3333cccc3333");
      expect((page.seen[0] as { mark: SourceMark }).mark.id).toBe(TOTAL.id);
      expect(screen.getByTestId("source-link-note").textContent).toBe("");
    } finally {
      page.stop();
    }
  });

  it("says the calculation in words where no panel opens", async () => {
    H.get.mockResolvedValue({ marks: [TOTAL] });
    render(<Markdown content={"[3,561.69](#source/src_cccc3333cccc3333)"} />);
    fireEvent.click(screen.getByTestId("source-link"));
    await waitFor(() =>
      expect(screen.getByTestId("source-link-note")).toHaveTextContent(
        `${HOW_WORKED_OUT}: total: =subtotal+1655.80+120.05+9.99 = 3,561.69`,
      ),
    );
  });

  it("shows a cell of a workbook open in Excel when its record is one", async () => {
    H.get.mockResolvedValue({ marks: [TAX_LIVE] });
    H.post.mockResolvedValue({ ok: true });
    render(<Markdown content={"Tax [120.05](#source/src_bbbb2222bbbb2222)."} />);
    fireEvent.click(screen.getByTestId("source-link"));
    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith("/excel/live/goto", { workbook: "Budget.xlsx", sheet: "Data", cell: "B3" }),
    );
  });

  it("offers the calculation and the cell when both hold the figure", async () => {
    const cell = { ...TRAVEL, id: "src_eeee5555eeee5555", shown: "3561.69", key: "3561.69", locator: { sheet: "Expenses", cell: "B9" } };
    H.get.mockResolvedValue({ marks: [TOTAL, cell] });
    render(<Markdown content={"[3,561.69](#source/src_cccc3333cccc3333,src_eeee5555eeee5555)"} />);
    fireEvent.click(screen.getByTestId("source-link"));
    const choices = await screen.findByTestId("source-link-choices");
    expect(choices).toHaveTextContent(HOW_WORKED_OUT);
    expect(choices).toHaveTextContent("expenses.xlsx, cell B9 on Expenses");
  });

  it("draws the record's own cell link as the press that shows the cell", async () => {
    H.post.mockResolvedValue({ ok: true });
    render(<Markdown content={"Travel [1,655.80](#excel/Budget.xlsx/Data/B2)."} />);
    fireEvent.click(screen.getByTestId("excel-cell-link"));
    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith("/excel/live/goto", { workbook: "Budget.xlsx", sheet: "Data", cell: "B2" }),
    );
  });

  it("copies a cell link's words", () => {
    expect(withoutPlaceLinks("In [Data!B2](#excel/Budget.xlsx/Data/B2): [1,655.80](#excel/Budget.xlsx/Data/B2).")).toBe(
      "In Data!B2: 1,655.80.",
    );
  });
});

describe("How this was worked out", () => {
  it("shows the calculation and where each input came from", () => {
    render(<HowWorkedOut mark={TOTAL} onClose={() => {}} />);
    expect(screen.getByTestId("how-worked-out")).toHaveTextContent(HOW_WORKED_OUT);
    expect(screen.getByTestId("how-worked-out-sum")).toHaveTextContent("=subtotal+1655.80+120.05+9.99 = 3,561.69");
    expect(screen.getByText(MADE_FROM)).toBeInTheDocument();
    const items = screen.getByTestId("how-worked-out-inputs").querySelectorAll("li");
    expect(Array.from(items, (li) => li.textContent)).toEqual([
      `subtotal = 1,775.85${WORKED_OUT_TOO}`,
      "1655.80cell B2 on Expenses of expenses.xlsx",
      "120.05cell B3 on Data of Budget.xlsx",
      `9.99${INPUT_NO_RECORD}`,
    ]);
    expect(screen.getByTestId("how-worked-out")).toHaveTextContent("and 2 more");
  });

  it("opens a file input at its cell beside the chat", () => {
    const page = listen(OPEN_PLACE_EVENT);
    try {
      render(<HowWorkedOut mark={TOTAL} onClose={() => {}} />);
      fireEvent.click(screen.getByRole("button", { name: "cell B2 on Expenses of expenses.xlsx" }));
      expect(page.seen).toEqual([
        { path: TRAVEL.path, at: expect.objectContaining({ sheet: "Expenses", cell: "B2", id: TRAVEL.id }) },
      ]);
    } finally {
      page.stop();
    }
  });

  it("shows an input that is a cell open in Excel there, and says Excel's refusal", async () => {
    H.post.mockRejectedValueOnce(new Error("No open workbook is called 'Budget.xlsx'."));
    render(<HowWorkedOut mark={TOTAL} onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "cell B3 on Data of Budget.xlsx" }));
    await waitFor(() =>
      expect(screen.getByTestId("how-worked-out-note")).toHaveTextContent("No open workbook is called 'Budget.xlsx'."),
    );
    expect(H.post).toHaveBeenCalledWith("/excel/live/goto", { workbook: "Budget.xlsx", sheet: "Data", cell: "B3" });
  });

  it("opens an input worked out itself, and Back returns", async () => {
    const inner = { ...SUBTOTAL, inputs: [{ name: "", shown: "1655.80", marks: [TRAVEL] }] };
    H.get.mockResolvedValue({ marks: [inner] });
    render(<HowWorkedOut mark={TOTAL} onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: WORKED_OUT_TOO }));
    await waitFor(() => expect(screen.getByTestId("how-worked-out-sum")).toHaveTextContent("=1655.80+120.05 = 1,775.85"));
    expect(H.get).toHaveBeenCalledWith("/sources/src_dddd4444dddd4444");
    fireEvent.click(screen.getByTestId("how-worked-out-back"));
    expect(screen.getByTestId("how-worked-out-sum")).toHaveTextContent("3,561.69");
  });

  it("shows the figure's own cell when it is one", async () => {
    H.post.mockResolvedValue({ ok: true });
    const traced = { ...TOTAL, locator: { ...TOTAL.locator, workbook: "Budget.xlsx", sheet: "Data", cell: "B4" } };
    render(<HowWorkedOut mark={traced} onClose={() => {}} />);
    fireEvent.click(screen.getByTestId("how-worked-out-cell"));
    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith("/excel/live/goto", { workbook: "Budget.xlsx", sheet: "Data", cell: "B4" }),
    );
  });

  it("closes", () => {
    const onClose = vi.fn();
    render(<HowWorkedOut mark={TOTAL} onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: "Close how this was worked out" }));
    expect(onClose).toHaveBeenCalled();
  });
});
