/**
 * v1.759.0 (the owner, 2026-12-17: archiving a session "must improve … a drag
 * and drop option and a simple archive button that glows when you hover over
 * it, and when any file is archived the user is made aware of how to reach
 * the project with a small glow/animation … not so cumbersome that it takes
 * resources to display it"). In Chat › Code's list:
 *  - every row and every folder heading has an Archive button that glows on
 *    hover (a CSS transition, no loop);
 *  - dragging a row or a folder heading shows one drop target under the
 *    list; a folder's working sessions stay;
 *  - after an archive, a note says what moved and where it is, with Show
 *    (opens Archived, which glows once) and Bring back;
 *  - every animation is finite and still under reduced motion.
 */
import React from "react";
import fs from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  API_BASE: "http://d",
  ijToken: () => "",
  get: () => Promise.reject(new Error("unmocked")),
  post: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

import { ARCHIVED_ROOM, HarnessSidebar } from "@/components/harness/HarnessSidebar";
import { decodeFolders } from "@/lib/buildSessions";
import { ARCHIVED_NOTE_MS, archivePlan, archivedNoteWords, dropWords, folderArchiveWords } from "@/lib/harnessArchive";

function row(id: string, title: string, day: number, extra: Record<string, unknown> = {}) {
  return {
    id,
    title,
    updated_at: `2026-12-${String(day).padStart(2, "0")}T10:00:00`,
    running: false,
    waiting: false,
    archived: false,
    ...extra,
  };
}

const LIST = {
  folders: [
    {
      path: "C:\\work\\shop",
      name: "Shop site",
      is_project: false,
      project_id: null,
      sessions: [row("s1", "Add a cart", 15), row("s2", "Fix the footer", 14), row("s7", "Long job", 9, { running: true })],
    },
    {
      path: "C:\\work\\tools",
      name: "tools",
      is_project: false,
      project_id: null,
      sessions: [row("t1", "Script", 15)],
    },
  ],
};
const ARCHIVED_ONE = {
  folders: [{ path: "C:\\work\\old", name: "old", is_project: false, project_id: null, sessions: [row("z9", "Old work", 1, { archived: true })] }],
};
const ARCHIVED_TWO = {
  folders: [
    {
      path: "C:\\work\\old",
      name: "old",
      is_project: false,
      project_id: null,
      sessions: [row("z9", "Old work", 1, { archived: true }), row("z8", "Older work", 1, { archived: true })],
    },
  ],
};

type Props = React.ComponentProps<typeof HarnessSidebar>;
function props(extra: Partial<Props> = {}): Props {
  return {
    folders: decodeFolders(LIST),
    listError: null,
    selectedId: null,
    onSelect: vi.fn(),
    onStart: async () => null,
    onRename: async () => null,
    terminals: [],
    onOpenTerminal: () => {},
    archived: decodeFolders(ARCHIVED_ONE),
    onArchive: vi.fn(async () => null),
    onBringBack: vi.fn(async () => null),
    ...extra,
  };
}

function group(name: string): HTMLElement {
  const g = screen
    .getAllByTestId("harness-folder-group")
    .find((el) => within(el).getByTestId("harness-folder-name").textContent === name);
  if (!g) throw new Error(`no group ${name}`);
  return g;
}

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("the Archive button on a row", () => {
  it("is there, glows on hover, archives a quiet session, and says where it went", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    const btn = screen.getByTestId("harness-row-archive-button-s1");
    expect(btn).toHaveAccessibleName("Archive Add a cart");
    expect(btn.className).toContain("archive-glow");
    expect(btn.getAttribute("title")).toMatch(/foot of the list/);
    fireEvent.click(btn);
    await waitFor(() => expect(p.onArchive).toHaveBeenCalledWith("s1", false));
    expect(p.onSelect).not.toHaveBeenCalled();
    const note = await screen.findByTestId("harness-archived-note");
    expect(note).toHaveAttribute("role", "status");
    expect(note).toHaveTextContent("Archived “Add a cart”.");
    expect(note).toHaveTextContent("It is in Archived, at the foot of this list.");
  });

  it("stops a working session first, and says so before the press", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    const btn = screen.getByTestId("harness-row-archive-button-s7");
    expect(btn).toHaveAccessibleName("Stop and archive Long job");
    fireEvent.click(btn);
    await waitFor(() => expect(p.onArchive).toHaveBeenCalledWith("s7", true));
  });

  it("says a refusal in the daemon's words and shows no note", async () => {
    const p = props({ onArchive: vi.fn(async () => "It is busy.") });
    render(<HarnessSidebar {...p} />);
    fireEvent.click(screen.getByTestId("harness-row-archive-button-s1"));
    expect(await screen.findByRole("alert")).toHaveTextContent("It is busy.");
    expect(screen.queryByTestId("harness-archived-note")).toBeNull();
  });

  it("is not offered while choosing, nor when the view gives no archive", () => {
    const { unmount } = render(<HarnessSidebar {...props()} />);
    fireEvent.click(screen.getByTestId("harness-choose"));
    expect(screen.queryByTestId("harness-row-archive-button-s1")).toBeNull();
    unmount();
    render(<HarnessSidebar {...props({ onArchive: undefined })} />);
    expect(screen.queryByTestId("harness-row-archive-button-s1")).toBeNull();
    expect(screen.queryByTestId("harness-folder-archive")).toBeNull();
  });
});

describe("the note after an archive", () => {
  it("Show opens Archived, and its heading glows once", async () => {
    render(<HarnessSidebar {...props()} />);
    expect(screen.queryByTestId("harness-archived-list")).toBeNull();
    expect(screen.queryByTestId("harness-archived-glow")).toBeNull();
    fireEvent.click(screen.getByTestId("harness-row-archive-button-s1"));
    fireEvent.click(await screen.findByTestId("harness-archived-note-show"));
    expect(screen.getByTestId("harness-archived-list")).toBeInTheDocument();
    expect(screen.getByTestId("harness-archived-toggle")).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("harness-archived-glow").className).toContain("archive-ring");
    expect(screen.queryByTestId("harness-archived-note")).toBeNull();
  });

  it("Bring back puts back what it archived", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    fireEvent.click(within(group("Shop site")).getByTestId("harness-folder-archive"));
    const note = await screen.findByTestId("harness-archived-note");
    expect(note).toHaveTextContent("Archived 2 sessions.");
    fireEvent.click(within(note).getByTestId("harness-archived-note-bring-back"));
    await waitFor(() => expect(p.onBringBack).toHaveBeenCalledTimes(2));
    expect(p.onBringBack).toHaveBeenCalledWith("s1");
    expect(p.onBringBack).toHaveBeenCalledWith("s2");
    expect(screen.queryByTestId("harness-archived-note")).toBeNull();
  });

  it("goes by itself after a few seconds", async () => {
    vi.useFakeTimers();
    render(<HarnessSidebar {...props()} />);
    fireEvent.click(screen.getByTestId("harness-row-archive-button-s1"));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByTestId("harness-archived-note")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(ARCHIVED_NOTE_MS - 1);
    });
    expect(screen.getByTestId("harness-archived-note")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.queryByTestId("harness-archived-note")).toBeNull();
  });

  it("the Archived heading glows when a session lands there from anywhere, never on first sight", () => {
    const p = props();
    const { rerender } = render(<HarnessSidebar {...p} />);
    expect(screen.queryByTestId("harness-archived-glow")).toBeNull();
    // Archived from the session's own menu: only the list read changes.
    rerender(<HarnessSidebar {...p} archived={decodeFolders(ARCHIVED_TWO)} />);
    expect(screen.getByTestId("harness-archived-glow")).toBeInTheDocument();
  });

  it("v1.760.0: a search that hides archived sessions, then clears, plays no glow", () => {
    const p = props();
    render(<HarnessSidebar {...p} archived={decodeFolders(ARCHIVED_TWO)} />);
    expect(screen.queryByTestId("harness-archived-glow")).toBeNull();
    const box = screen.getByTestId("harness-session-search");
    fireEvent.change(box, { target: { value: "Older" } });
    fireEvent.change(box, { target: { value: "" } });
    expect(screen.queryByTestId("harness-archived-glow")).toBeNull();
  });
});

// 2026-12-18 (the owner, on a screenshot of Chat › Code's list: "Pin archived
// above the line where the icons are located"). Archived floated right under
// the last row of a short list; it is pinned under the scrolling list now.
describe("Archived is pinned under the list", () => {
  const after = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

  it("sits outside the scrolling list, after it, and never gives up its row", () => {
    render(<HarnessSidebar {...props()} />);
    const fold = screen.getByTestId("harness-archived");
    const list = screen.getByTestId("harness-session-groups");
    expect(list.contains(fold)).toBe(false);
    expect(fold.parentElement).toBe(list.parentElement);
    expect(after(list, fold)).toBe(true);
    expect(fold.className.split(/\s+/)).toEqual(expect.arrayContaining(["shrink-0", "min-h-0", "flex-col", ARCHIVED_ROOM]));
    expect(screen.getByTestId("harness-archived-toggle").className.split(/\s+/)).toContain("shrink-0");
  });

  it("open, its rows scroll inside the fold (never sideways), and the list keeps its own scroll", () => {
    render(<HarnessSidebar {...props()} />);
    fireEvent.click(screen.getByTestId("harness-archived-toggle"));
    const rows = screen.getByTestId("harness-archived-list");
    expect(screen.getByTestId("harness-archived").contains(rows)).toBe(true);
    expect(rows.className.split(/\s+/)).toEqual(expect.arrayContaining(["min-h-0", "overflow-y-auto", "overflow-x-hidden"]));
    expect(screen.getByTestId("harness-session-groups").contains(rows)).toBe(false);
  });

  it("the note and the drop box stand above it, so it is the last thing in the list's room", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    fireEvent.click(screen.getByTestId("harness-row-archive-button-s1"));
    const note = await screen.findByTestId("harness-archived-note");
    expect(after(note, screen.getByTestId("harness-archived"))).toBe(true);
    expect(after(screen.getByTestId("harness-session-groups"), note)).toBe(true);
  });
});

describe("drag and drop", () => {
  it("dragging a row shows one drop target; dropping archives it", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    expect(screen.queryByTestId("harness-archive-drop")).toBeNull();
    const rowEl = screen.getByTestId("harness-session-row-s2");
    expect(rowEl).toHaveAttribute("draggable", "true");
    fireEvent.dragStart(rowEl, { dataTransfer: { setData: () => {}, effectAllowed: "" } });
    const target = screen.getByTestId("harness-archive-drop");
    expect(target).toHaveTextContent("Drop here to archive");
    expect(target).toHaveAttribute("data-over", "false");
    fireEvent.dragOver(target, { dataTransfer: { dropEffect: "" } });
    expect(target).toHaveAttribute("data-over", "true");
    fireEvent.drop(target, { dataTransfer: {} });
    await waitFor(() => expect(p.onArchive).toHaveBeenCalledWith("s2", false));
    expect(screen.queryByTestId("harness-archive-drop")).toBeNull();
    expect(await screen.findByTestId("harness-archived-note")).toHaveTextContent("Archived “Fix the footer”.");
  });

  it("a dragged working row says it will be stopped", () => {
    render(<HarnessSidebar {...props()} />);
    fireEvent.dragStart(screen.getByTestId("harness-session-row-s7"), { dataTransfer: { setData: () => {} } });
    expect(screen.getByTestId("harness-archive-drop")).toHaveTextContent("Drop here to stop it and archive it");
  });

  it("a dragged folder archives its quiet sessions; the working one stays", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    const head = within(group("Shop site")).getByTestId("harness-folder-head");
    expect(head).toHaveAttribute("draggable", "true");
    fireEvent.dragStart(head, { dataTransfer: { setData: () => {} } });
    const target = screen.getByTestId("harness-archive-drop");
    expect(target).toHaveTextContent("Drop here to archive 2 sessions (1 working stays)");
    fireEvent.drop(target, { dataTransfer: {} });
    await waitFor(() => expect(p.onArchive).toHaveBeenCalledTimes(2));
    expect(p.onArchive).toHaveBeenCalledWith("s1", false);
    expect(p.onArchive).toHaveBeenCalledWith("s2", false);
    expect(p.onArchive).not.toHaveBeenCalledWith("s7", expect.anything());
  });

  it("the Archived heading takes a drop too", async () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    fireEvent.dragStart(screen.getByTestId("harness-session-row-t1"), { dataTransfer: { setData: () => {} } });
    fireEvent.drop(screen.getByTestId("harness-archived-toggle"), { dataTransfer: {} });
    await waitFor(() => expect(p.onArchive).toHaveBeenCalledWith("t1", false));
  });

  it("the drag ending anywhere else takes the target away and archives nothing", () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    const rowEl = screen.getByTestId("harness-session-row-s1");
    fireEvent.dragStart(rowEl, { dataTransfer: { setData: () => {} } });
    expect(screen.getByTestId("harness-archive-drop")).toBeInTheDocument();
    fireEvent.dragEnd(rowEl);
    expect(screen.queryByTestId("harness-archive-drop")).toBeNull();
    expect(p.onArchive).not.toHaveBeenCalled();
  });

  it("a drop with nothing of the list's dragged (a file) is not taken", () => {
    const p = props();
    render(<HarnessSidebar {...p} />);
    fireEvent.drop(screen.getByTestId("harness-archived-toggle"), { dataTransfer: {} });
    expect(p.onArchive).not.toHaveBeenCalled();
  });
});

describe("the words", () => {
  it("say what a drop and a folder press will do", () => {
    const rows = [
      { id: "a", title: "A", running: false },
      { id: "b", title: "B", running: true },
    ];
    expect(dropWords({ kind: "folder", name: "x", rows: [rows[1]] })).toBe("Every session here is working, so none is archived");
    expect(archivePlan({ kind: "folder", name: "x", rows }).rows.map((r) => r.id)).toEqual(["a"]);
    expect(archivePlan({ kind: "session", row: rows[1] }).stopWorking).toBe(true);
    expect(folderArchiveWords("x", rows).title).toMatch(/^Archive 1 session in x \(1 working stays\)/);
    expect(archivedNoteWords(["A", "B"]).said).toBe("Archived 2 sessions.");
  });
});

describe("the cost of the motion", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "app", "globals.css"), "utf8").replace(/\r\n/g, "\n");
  const block = css.slice(css.indexOf(".archive-glow {"), css.indexOf("/* light-tone-overrides:start */"));

  it("is a transition and finite animations, never a loop", () => {
    expect(block).toContain(".archive-glow:hover");
    expect(block).toMatch(/\.archive-ring \{[^}]*animation: archive-ring \d+ms [a-z-]+ 1 both/);
    expect(block).not.toMatch(/infinite/);
  });

  it("stands still under reduced motion and forced colours", () => {
    const still = block.slice(block.indexOf("@media (prefers-reduced-motion: reduce), (forced-colors: active)"));
    expect(still.length).toBeGreaterThan(0);
    for (const cls of [".archive-glow", ".archive-drop", ".archive-in", ".archive-bounce", ".archive-ring"]) {
      expect(still).toContain(cls);
    }
  });
});
