/**
 * Idea 31-b: a messy folder is sorted the same way — the plan card.
 *
 * - The card rides the reply's `config_cards` (kind "folder_sort") and is
 *   whitelisted: a bad plan id, a row with no file or junk is dropped.
 * - The user gives a file a new folder or name, leaves a file where it is,
 *   or keeps a copy; Confirm (the one main button) posts ONLY the rows the
 *   user changed to /documents/stack/<id>/move. The card then says what
 *   moved, and one Undo posts /documents/stack/<id>/undo and says what the
 *   daemon put back.
 * - A multi-page PDF inside the folder is offered ("Sort it into
 *   documents"); only the press posts /pile, and the scan's own card (31-a)
 *   appears under the folder's.
 * - The words are in VOCABULARY.md; at 390 px every row wraps.
 *
 * Driven through the real ConfigCards and FolderSortCard; only the transport
 * is mocked.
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

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { FolderSortCard } from "@/components/chat/FolderSortCard";
import { cardId, decodeConfigCards, type ConfigCard } from "@/lib/configCards";
import {
  decodeFolderSortCard,
  folderSummary,
  folderUndoNote,
  leaveHere,
  moveBody,
  placeAt,
  type FolderSortCard as Card,
} from "@/lib/folderSort";

const PLAN = "stk_0123456789abcdef";

function raw(extra: Record<string, unknown> = {}) {
  return {
    kind: "folder_sort",
    plan_id: PLAN,
    root: "C:\\Users\\me\\Downloads",
    root_name: "Downloads",
    rows: [
      { from: "statement_03.txt", to: "Bank statements/2026-03 Bank statement.txt", trash: false, same_as: "", reason: "A bank statement for March", read: true },
      { from: "bill_01.txt", to: "Bills/bill_01.txt", trash: false, same_as: "", reason: "An electricity bill", read: true },
      { from: "bill_01 (1).txt", to: "", trash: true, same_as: "bill_01.txt", reason: "The same as bill_01.txt, so it is set aside.", read: true },
      { from: "todo.txt", to: "todo.txt", trash: false, same_as: "", reason: "Not sure where it goes, so it stays where it is.", read: true },
      { from: "photo.jpg", to: "Photos/photo.jpg", trash: false, same_as: "", reason: "A picture", read: false },
    ],
    not_read: 1,
    skipped: 2,
    skipped_some: [{ rel: "project", reason: "a code project, left as it is" }, { rel: "big.crdownload", reason: "still being downloaded or written" }],
    offers: [{ path: "C:\\Users\\me\\Downloads\\scan.pdf", rel: "scan.pdf", pages: 60 }],
    applied: false,
    trash_dir: "",
    ...extra,
  };
}

function card(extra: Record<string, unknown> = {}): Card {
  const c = decodeFolderSortCard(raw(extra));
  if (!c) throw new Error("fixture did not decode");
  return c;
}

function scanRaw() {
  return {
    kind: "stack",
    plan_id: "stk_fedcba9876543210",
    source: "C:\\Users\\me\\Downloads\\scan.pdf",
    source_name: "scan.pdf",
    root: "C:\\Users\\me\\Downloads",
    page_count: 4,
    documents: [{ pages: [1, 2, 3, 4], name: "2026-03 Bank statement.pdf", folder: "Bank statements", blank: [], unsure: false }],
    unread: [],
    read_here: 4,
    read_by_model: 0,
    read_by: "",
    snippets: {},
    offer: null,
    applied: false,
  };
}

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
});
afterEach(cleanup);

describe("the card's wire shape is whitelisted", () => {
  it("rides config_cards and keeps only a well-formed plan", () => {
    const cards = decodeConfigCards([raw(), { ...raw(), plan_id: "../etc" }, { ...raw(), rows: [] }, { kind: "nope" }]);
    expect(cards).toHaveLength(1);
    expect(cards[0].kind).toBe("folder_sort");
    expect(cardId(cards[0] as ConfigCard)).toBe(`folder_sort:${PLAN}`);
  });
  it("drops a row with no file, an offer of one page and a pile the plan did not offer", () => {
    const c = decodeFolderSortCard(raw({
      rows: [{ from: "", to: "x" }, { from: "a.txt", to: 5 }, "junk"],
      offers: [{ path: "C:\\x\\one.pdf", rel: "one.pdf", pages: 1 }],
      piles: { "C:\\x\\other.pdf": scanRaw() },
    }))!;
    expect(c.rows).toEqual([{ from: "a.txt", to: "a.txt", trash: false, same_as: "", reason: "", read: true }]);
    expect(c.offers).toEqual([]);
    expect(c.piles).toBeUndefined();
    expect(c.total).toBe(1);
    expect(c.stays).toBe(1);
  });
});

describe("the edits", () => {
  it("count, place, leave and send only what changed", () => {
    const c = card();
    expect(folderSummary(c.rows)).toBe("5 files · 3 to move · 1 copy set aside · 1 stays");
    let rows = placeAt(c.rows, "bill_01.txt", "Money\\", " February.txt ");
    rows = leaveHere(rows, "bill_01 (1).txt");
    rows = leaveHere(rows, "photo.jpg");
    expect(rows[1].to).toBe("Money/February.txt");
    expect(rows[2]).toMatchObject({ trash: false, to: "bill_01 (1).txt" });
    expect(placeAt(c.rows, "todo.txt", "Notes", "")[3].to).toBe("Notes/todo.txt");
    expect(moveBody(rows, c.rows)).toEqual({
      rows: [
        { from: "bill_01.txt", to: "Money/February.txt", trash: false },
        { from: "bill_01 (1).txt", to: "bill_01 (1).txt", trash: false },
        { from: "photo.jpg", to: "photo.jpg", trash: false },
      ],
    });
    expect(moveBody(c.rows, c.rows)).toEqual({});
  });
});

describe("the card", () => {
  it("shows the plan, takes an edit, and Confirm posts only the change", async () => {
    const settled: Card[] = [];
    H.post.mockResolvedValue({ output: "Moved", card: raw({ applied: true, trash_dir: "C:\\home\\trash\\x" }) });
    render(<FolderSortCard card={card()} onSettle={(n) => settled.push(n)} />);
    expect(screen.getByText("Sort Downloads")).toBeTruthy();
    expect(screen.getByTestId("folder-summary").textContent).toBe("5 files · 3 to move · 1 copy set aside · 1 stays");
    expect(screen.getByText("Set aside, the same as bill_01.txt")).toBeTruthy();
    expect(screen.getByText("Stays here")).toBeTruthy();
    expect(screen.getByTestId("folder-not-read").textContent).toContain("1 file could not be read on this PC, so it keeps its name");
    expect(screen.getByTestId("folder-skipped").textContent).toContain("project (a code project, left as it is)");
    expect(screen.getByText(/Nothing moves until you confirm/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("folder-change-bill_01.txt"));
    fireEvent.change(screen.getByDisplayValue("Bills"), { target: { value: "Money" } });
    fireEvent.change(screen.getByDisplayValue("bill_01.txt"), { target: { value: "February.txt" } });
    fireEvent.click(screen.getByText("Done"));
    expect(screen.getByText("Money/February.txt")).toBeTruthy();
    fireEvent.click(screen.getByTestId("folder-confirm"));
    await waitFor(() => expect(settled).toHaveLength(1));
    const [path, body] = H.post.mock.calls[0];
    expect(path).toBe(`/documents/stack/${PLAN}/move`);
    expect(body).toEqual({ rows: [{ from: "bill_01.txt", to: "Money/February.txt", trash: false }] });
    expect(settled[0].applied).toBe(true);
  });

  it("Keep on a copy sends it back as staying", async () => {
    H.post.mockResolvedValue({ card: raw({ applied: true }) });
    render(<FolderSortCard card={card()} onSettle={() => {}} />);
    fireEvent.click(screen.getByTestId("folder-keep-bill_01 (1).txt"));
    expect(screen.getByTestId("folder-summary").textContent).toBe("5 files · 3 to move · 2 stay");
    fireEvent.click(screen.getByTestId("folder-confirm"));
    await waitFor(() => expect(H.post).toHaveBeenCalled());
    expect(H.post.mock.calls[0][1]).toEqual({ rows: [{ from: "bill_01 (1).txt", to: "bill_01 (1).txt", trash: false }] });
  });

  it("a refused Confirm says the daemon's words and nothing moved", async () => {
    const err = Object.assign(new Error("Two files would be called Bills/a.txt. Nothing was moved."), { status: 409 });
    H.post.mockRejectedValue(err);
    H.get.mockResolvedValue({ card: raw() });
    render(<FolderSortCard card={card()} onSettle={() => {}} />);
    fireEvent.click(screen.getByTestId("folder-confirm"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Two files would be called Bills/a.txt"));
  });

  it("a Confirm whose answer was lost reads the plan again and shows what really moved", async () => {
    const settled: Card[] = [];
    H.post.mockRejectedValue(new Error("timed out"));
    H.get.mockResolvedValue({ card: raw({ applied: true }) });
    render(<FolderSortCard card={card()} onSettle={(n) => settled.push(n)} />);
    fireEvent.click(screen.getByTestId("folder-confirm"));
    await waitFor(() => expect(settled).toHaveLength(1));
    expect(H.get.mock.calls[0][0]).toBe(`/documents/stack/${PLAN}`);
    expect(settled[0].applied).toBe(true);
  });

  it("a moved plan lists the moves and one Undo puts them back, in the daemon's words", async () => {
    const settled: Card[] = [];
    const said = "Put back 3 files where they were in Downloads. 1 copy came back from Iron Jarvis's trash.";
    H.post.mockResolvedValue({ output: said, card: raw() });
    render(<FolderSortCard card={card({ applied: true })} onSettle={(n) => settled.push(n)} />);
    expect(screen.getByTestId("folder-card-moved").textContent).toContain("Moved 3 files and set aside 1 copy in Downloads");
    expect(screen.getByText("Bank statements/2026-03 Bank statement.txt")).toBeTruthy();
    expect(screen.queryByText("todo.txt")).toBeNull();
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(settled).toHaveLength(1));
    expect(H.post.mock.calls[0][0]).toBe(`/documents/stack/${PLAN}/undo`);
    expect(settled[0]).toMatchObject({ undone: true, applied: false, undo_note: said });
    cleanup();
    render(<FolderSortCard card={settled[0]} onSettle={() => {}} />);
    expect(screen.getByTestId("folder-card-undone").textContent).toContain(said);
    expect(folderUndoNote("undo: something")).toBe("");
  });

  it("a long list shows its first rows, then Show all", () => {
    const rows = Array.from({ length: 40 }, (_, i) => ({ from: `f${i}.txt`, to: `Notes/f${i}.txt`, trash: false, same_as: "", reason: "", read: true }));
    render(<FolderSortCard card={card({ rows })} onSettle={() => {}} />);
    expect(screen.queryByText("Notes/f20.txt")).toBeNull();
    fireEvent.click(screen.getByTestId("folder-show-all"));
    expect(screen.getByText("Notes/f39.txt")).toBeTruthy();
  });

  it("a PDF the folder holds is offered, and only the press asks for its plan", async () => {
    const settled: Card[] = [];
    H.post.mockResolvedValue({ card: scanRaw() });
    render(
      <FolderSortCard
        card={card()}
        onSettle={(n) => settled.push(n)}
        scope={() => ({ threadId: "t1", localOnly: true })}
      />,
    );
    expect(screen.getByTestId("folder-offer").textContent).toContain("scan.pdf has 60 pages and may hold several documents.");
    expect(H.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Sort it into documents"));
    await waitFor(() => expect(settled).toHaveLength(1));
    const [path, body] = H.post.mock.calls[0];
    expect(path).toBe(`/documents/stack/${PLAN}/pile`);
    expect(body).toEqual({ path: "C:\\Users\\me\\Downloads\\scan.pdf", thread_id: "t1", local_only: true });
    cleanup();
    render(<FolderSortCard card={settled[0]} onSettle={() => {}} />);
    expect(screen.queryByTestId("folder-offer")).toBeNull();
    expect(screen.getByTestId("stack-card")).toBeTruthy();
  });

  it("ConfigCards draws the folder card for a kind \"folder_sort\"", () => {
    render(<ConfigCards cards={decodeConfigCards([raw()])} onSettle={() => {}} />);
    expect(screen.getByTestId("folder-card")).toBeTruthy();
  });
});

describe("calm and plain", () => {
  const DASH = join(__dirname, "..");
  it("the new words are in VOCABULARY.md", () => {
    const vocab = readFileSync(join(DASH, "..", "VOCABULARY.md"), "utf-8");
    for (const w of ["Sort Downloads", "Set aside, the same as", "Stays here", "Leave it here", "Sort it into documents", "Iron Jarvis's trash"]) {
      expect(vocab).toContain(w);
    }
  });
  it("one main button, and nothing wider than a phone", () => {
    const src = readFileSync(join(DASH, "components", "chat", "FolderSortCard.tsx"), "utf-8");
    expect(src.match(/variant="primary"/g)).toHaveLength(1);
    expect(src).not.toMatch(/\bw-\[\d{3,}px\]|\bmin-w-\[(?:[4-9]\d\d|\d{4,})px\]/);
    expect(src).toContain("flex-wrap");
  });
  it("a long file name with no spaces wraps instead of widening the card", () => {
    const long = "Scanned_Documents_From_The_Office_Scanner_Monday_Morning_Batch.txt";
    render(<FolderSortCard card={card({ rows: [{ from: long, to: `Notes/${long}`, trash: false, same_as: "", reason: "", read: true }] })} onSettle={() => {}} />);
    expect(screen.getByText(long).className).toContain("[overflow-wrap:anywhere]");
    expect(screen.getByText(`Notes/${long}`).className).toContain("[overflow-wrap:anywhere]");
  });
});
