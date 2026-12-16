/**
 * v1.745.0 (the owner, on Chat › Code's list: "these projects should be
 * collapsible. Tonight and last night should just be icons side by side…
 * make it easy to manage previous sessions"):
 *  - each folder heading folds its sessions away, says what it holds while
 *    folded, and the fold is kept (lib/harnessFolderFolds);
 *  - an open folder shows its newest five and "Show N more" (a working one
 *    is always shown); a search shows them all and opens every fold;
 *  - Tonight and Last night are two icons on New session's row;
 *  - a row's ⋯ menu renames it; "Choose" picks sessions and archives them
 *    together (archive moves; no bulk delete is offered).
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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

import { HarnessSidebar } from "@/components/harness/HarnessSidebar";
import { decodeFolders } from "@/lib/buildSessions";
import { HARNESS_FOLDER_FOLDS_KEY, foldedFolderNote, sessionsShown } from "@/lib/harnessFolderFolds";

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
      sessions: [
        row("s1", "Add a cart", 15),
        row("s2", "Fix the footer", 14),
        row("s3", "Prices", 13),
        row("s4", "Login", 12),
        row("s5", "Search box", 11),
        row("s6", "Old logo", 10),
        row("s7", "Long job", 9, { running: true }),
      ],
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

function renderSidebar(extra: Partial<React.ComponentProps<typeof HarnessSidebar>> = {}) {
  return render(
    <HarnessSidebar
      folders={decodeFolders(LIST)}
      listError={null}
      selectedId={null}
      onSelect={() => {}}
      onStart={async () => null}
      onRename={async () => null}
      terminals={[]}
      onOpenTerminal={() => {}}
      {...extra}
    />,
  );
}

function group(name: string): HTMLElement {
  const g = screen
    .getAllByTestId("harness-folder-group")
    .find((el) => within(el).getByTestId("harness-folder-name").textContent === name);
  if (!g) throw new Error(`no group ${name}`);
  return g;
}

beforeEach(() => window.localStorage.clear());
afterEach(cleanup);

describe("the folder fold", () => {
  it("folds a folder's sessions away, says what it holds, and keeps the choice", async () => {
    renderSidebar();
    const shop = group("Shop site");
    const fold = within(shop).getByTestId("harness-folder-fold");
    expect(fold).toHaveAttribute("aria-expanded", "true");
    expect(within(shop).getByTestId("harness-session-row-s1")).toBeInTheDocument();
    fireEvent.click(fold);
    expect(fold).toHaveAttribute("aria-expanded", "false");
    expect(within(shop).queryByTestId("harness-session-row-s1")).toBeNull();
    // A working session inside: the folded heading says so.
    expect(within(shop).getByTestId("harness-folder-note")).toHaveTextContent("1 working");
    // The other folder is untouched.
    expect(within(group("tools")).getByTestId("harness-session-row-t1")).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(HARNESS_FOLDER_FOLDS_KEY) || "[]")).toEqual(["C:\\work\\shop"]);

    // A new render (another visit) starts with the kept fold.
    cleanup();
    renderSidebar();
    await waitFor(() =>
      expect(within(group("Shop site")).getByTestId("harness-folder-fold")).toHaveAttribute("aria-expanded", "false"),
    );
  });

  it("a search opens every fold and shows every match", async () => {
    window.localStorage.setItem(HARNESS_FOLDER_FOLDS_KEY, JSON.stringify(["C:\\work\\shop"]));
    renderSidebar();
    await waitFor(() => expect(within(group("Shop site")).queryByTestId("harness-session-row-s1")).toBeNull());
    fireEvent.change(screen.getByTestId("harness-session-search"), { target: { value: "logo" } });
    expect(within(group("Shop site")).getByTestId("harness-session-row-s6")).toBeInTheDocument();
  });
});

describe("show more", () => {
  it("shows the newest five plus a working one, then the rest on Show more", () => {
    renderSidebar();
    const shop = group("Shop site");
    for (const id of ["s1", "s2", "s3", "s4", "s5", "s7"]) {
      expect(within(shop).getByTestId(`harness-session-row-${id}`)).toBeInTheDocument();
    }
    expect(within(shop).queryByTestId("harness-session-row-s6")).toBeNull();
    fireEvent.click(within(shop).getByTestId("harness-folder-more"));
    expect(within(shop).getByTestId("harness-session-row-s6")).toBeInTheDocument();
    expect(within(shop).getByTestId("harness-folder-fewer")).toBeInTheDocument();
  });

  it("pure helpers", () => {
    const s = (id: string, running = false, waiting = false) => ({ id, running, waiting });
    expect(sessionsShown([s("a"), s("b"), s("c")], 1, (id) => id === "c")).toEqual({
      shown: [s("a"), s("c")],
      hidden: 1,
    });
    expect(foldedFolderNote([s("a", true), s("b", false, true)])).toBe("1 needs you");
    expect(foldedFolderNote([s("a"), s("b")])).toBe("2");
  });
});

describe("Tonight and Last night", () => {
  it("are two icons on New session's row, named for a screen reader", () => {
    const onTonight = vi.fn();
    renderSidebar({ onTonight, onLastNight: () => {}, tonightOpen: true });
    const tonight = screen.getByRole("button", { name: "Tonight" });
    const lastNight = screen.getByRole("button", { name: "Last night" });
    expect(tonight.textContent).toBe("");
    expect(lastNight.textContent).toBe("");
    expect(tonight.parentElement).toBe(screen.getByTestId("harness-new-session").parentElement);
    expect(lastNight.parentElement).toBe(tonight.parentElement);
    expect(tonight).toHaveAttribute("aria-current", "page");
    fireEvent.click(tonight);
    expect(onTonight).toHaveBeenCalled();
  });
});

describe("managing sessions", () => {
  it("renames a session from its row", async () => {
    const onRenameSession = vi.fn(async () => null);
    renderSidebar({ onRenameSession, onArchive: async () => null });
    fireEvent.click(screen.getByTestId("harness-row-menu-s2"));
    fireEvent.click(screen.getByTestId("harness-row-rename-s2"));
    const input = screen.getByTestId("harness-row-rename-input-s2");
    fireEvent.change(input, { target: { value: "Footer links" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onRenameSession).toHaveBeenCalledWith("s2", "Footer links"));
  });

  it("chooses sessions and archives them together, stopping a working one first", async () => {
    const onArchive = vi.fn(async () => null);
    const onSelect = vi.fn();
    renderSidebar({ onArchive, onSelect, onDelete: async () => null });
    fireEvent.click(screen.getByTestId("harness-choose"));
    fireEvent.click(screen.getByTestId("harness-session-row-s2"));
    fireEvent.click(screen.getByTestId("harness-session-row-s7"));
    expect(onSelect).not.toHaveBeenCalled();
    const bar = screen.getByTestId("harness-choose-bar");
    expect(bar).toHaveTextContent("2 chosen");
    // No bulk delete: a bulk action moves, it does not delete.
    expect(within(bar).queryByText(/delete/i)).toBeNull();
    expect(screen.getByTestId("harness-choose-archive")).toHaveTextContent("Stop and archive");
    fireEvent.click(screen.getByTestId("harness-choose-archive"));
    await waitFor(() => expect(screen.queryByTestId("harness-choose-bar")).toBeNull());
    expect(onArchive.mock.calls).toEqual([
      ["s2", false],
      ["s7", true],
    ]);
  });

  it("chooses a whole folder at once, and names the ones that were refused", async () => {
    const onArchive = vi.fn(async (id: string) => (id === "t1" ? "It is busy." : null));
    renderSidebar({ onArchive });
    fireEvent.click(screen.getByTestId("harness-choose"));
    fireEvent.click(within(group("tools")).getByTestId("harness-folder-choose-all"));
    expect(screen.getByTestId("harness-choose-bar")).toHaveTextContent("1 chosen");
    fireEvent.click(screen.getByTestId("harness-choose-archive"));
    expect(await screen.findByText(/Archived 0 of 1\. Not archived: Script: It is busy\./)).toBeInTheDocument();
  });
});
