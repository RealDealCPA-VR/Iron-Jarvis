/**
 * v1.760.0 — easy archiving in Build › Code's session list (the owner,
 * 2026-12-17: "the archiving of a session is dead simple and understood by
 * the user ... a simple archive button that glows when you hover over it",
 * and a drag; "do the same for Build › Code and the chat list").
 *
 *  - every row has an Archive button beside its ⋯ (class archive-glow);
 *    a working row's is disabled and says why (Build › Code refuses while a
 *    reply runs);
 *  - a folder heading's button archives its quiet sessions; working ones
 *    stay and are never posted;
 *  - dragging a row or a folder shows "Drop here to archive" at the foot of
 *    the list; a drop (there or on "Archived sessions") archives; a working
 *    row's drop posts nothing;
 *  - after any archive (the list's, or the session's own Archive) a note says
 *    where it went, with Show (opens Archived sessions) and Bring back, and
 *    "Archived sessions" glows once.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  getLog: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  postReply: {} as Record<string, unknown>,
  postFail: {} as Record<string, { status: number; message: string }>,
  copies: [] as string[],
}));

vi.mock("@/lib/api", () => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: FakeApiError,
    get: (path: string) => {
      H.getLog.push(path);
      const r = H.gets[path];
      if (r === undefined) return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
      return Promise.resolve(r);
    },
    post: (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      const fail = H.postFail[path];
      if (fail) return Promise.reject(new FakeApiError(fail.message, fail.status));
      return Promise.resolve(H.postReply[path] ?? {});
    },
    patch: () => Promise.resolve({}),
    del: () => Promise.resolve({ ok: true }),
  };
});
vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* () {},
  useLiveText: (s: { text?: string }) => s?.text ?? "",
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <span /> }));
vi.mock("@/components/settings/MaintenanceTools", () => ({
  copyPlain: (text: string) => {
    H.copies.push(text);
    return Promise.resolve("copied");
  },
}));

import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { ARCHIVE_RUNNING_TITLE } from "@/lib/buildArchive";

const TOOLS = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      version: "2.1.311",
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      hidden_modes: [],
      models: [],
      efforts: [],
      accounts: [],
      commands: [],
    },
  ],
};

const sess = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  harness: "claude-code",
  folder: "C:\\work\\shop",
  title: `Session ${id}`,
  account: "",
  model: "",
  effort: "",
  mode: "ask",
  harness_session_id: "",
  created_at: "2026-11-01T09:00:00Z",
  updated_at: "2026-11-01T09:00:00Z",
  archived_at: null,
  last_error: "",
  ...over,
});

const SESSIONS = "/build/app/sessions";
const SUMMARY_TEXT = "# Fix the cart\n\n## Before\n- Last commit before the session started: `abc1234`\n\n## After\n- Left uncommitted: 1 file\n";
const FACTS = { path: "C:\\home\\hosted\\z1\\summary.md", at: "2026-11-08T10:00:00Z" };

beforeEach(() => {
  H.getLog = [];
  H.posts = [];
  H.postReply = {};
  H.postFail = {};
  H.copies = [];
  H.gets = {
    "/build/app/harnesses": TOOLS,
    [SESSIONS]: { sessions: [sess("a1", { title: "Fix the cart" }), sess("a2", { title: "Login page" })] },
    "/editor/options": { editors: [], preferred: "" },
  };
});

afterEach(() => cleanup());

function renderView(initial: string | null = null) {
  return render(<BuildCodeView initialSession={initial} onOpenedTerminal={() => {}} />);
}


const posted = () => H.posts.map((p) => p.path);

function drag(el: Element, type: "dragStart" | "dragEnter" | "dragOver" | "drop" | "dragEnd") {
  const dataTransfer = { setData: () => {}, getData: () => "", types: [], dropEffect: "", effectAllowed: "" };
  fireEvent[type](el, { dataTransfer });
}

describe("the row's Archive button", () => {
  it("glows (archive-glow), archives in one press, and the note says where it went", async () => {
    renderView();
    const btn = await screen.findByTestId("code-row-archive-button-a1");
    expect(btn.className).toContain("archive-glow");
    expect(btn.getAttribute("aria-label")).toBe("Archive Fix the cart");
    fireEvent.click(btn);
    await waitFor(() => expect(posted()).toEqual([`${SESSIONS}/a1/archive`]));
    await waitFor(() => expect(screen.queryByTestId("code-row-a1")).toBeNull());
    const note = await screen.findByTestId("code-archived-note");
    expect(note.getAttribute("role")).toBe("status");
    expect(note.textContent).toContain("Archived “Fix the cart”.");
    expect(note.textContent).toContain("It is in Archived sessions, at the foot of this list.");
    expect(screen.getByTestId("code-archived-glow").className).toBe("archive-ring");
  });

  it("a working row's button is disabled and says why; nothing is posted", async () => {
    H.gets[SESSIONS] = { sessions: [sess("a1", { title: "Fix the cart", running: true }), sess("a2", { title: "Login page" })] };
    renderView();
    const btn = await screen.findByTestId("code-row-archive-button-a1");
    expect(btn).toBeDisabled();
    expect(btn.getAttribute("title")).toBe(ARCHIVE_RUNNING_TITLE);
    fireEvent.click(btn);
    expect(posted()).toEqual([]);
  });

  it("the ⋯ menu's Archive gives the same note", async () => {
    renderView();
    fireEvent.click(await screen.findByTestId("code-row-more-a2"));
    fireEvent.click(screen.getByTestId("code-row-archive-a2"));
    expect((await screen.findByTestId("code-archived-note")).textContent).toContain("Archived “Login page”.");
  });

  it("CONTROL: no archive, no note and no glow", async () => {
    renderView();
    await screen.findByTestId("code-row-a1");
    expect(screen.queryByTestId("code-archived-note")).toBeNull();
    expect(screen.queryByTestId("code-archived-glow")).toBeNull();
  });
});

describe("the note's Show and Bring back", () => {
  it("Show opens Archived sessions", async () => {
    H.gets[`${SESSIONS}?archived=1`] = { sessions: [sess("a1", { title: "Fix the cart", archived_at: "2026-11-08T10:00:00Z" })] };
    renderView();
    fireEvent.click(await screen.findByTestId("code-row-archive-button-a1"));
    fireEvent.click(await screen.findByTestId("code-archived-note-show"));
    await waitFor(() => expect(screen.getByTestId("code-archived-toggle").getAttribute("aria-pressed")).toBe("true"));
    expect(await screen.findByTestId("code-row-a1")).toHaveAttribute("data-archived", "true");
    expect(screen.queryByTestId("code-archived-note")).toBeNull();
  });

  it("Bring back puts it back", async () => {
    H.postReply[`${SESSIONS}/a1/unarchive`] = sess("a1", { title: "Fix the cart" });
    renderView();
    fireEvent.click(await screen.findByTestId("code-row-archive-button-a1"));
    fireEvent.click(await screen.findByTestId("code-archived-note-bring-back"));
    await waitFor(() => expect(posted()).toContain(`${SESSIONS}/a1/unarchive`));
    expect(await screen.findByTestId("code-row-a1")).toBeInTheDocument();
  });
});

const FOLDER = "c:/work/shop";
const THREE = () => ({
  sessions: [
    sess("a1", { title: "Fix the cart" }),
    sess("a2", { title: "Login page" }),
    sess("a3", { title: "Still going", running: true }),
  ],
});

describe("a folder's Archive button", () => {
  it("archives every quiet session in the folder; a working one stays and is not posted", async () => {
    H.gets[SESSIONS] = THREE();
    renderView();
    const btn = await screen.findByTestId(`code-folder-archive-${FOLDER}`);
    expect(btn.className).toContain("archive-glow");
    expect(btn.getAttribute("title")).toContain("Archive 2 sessions in shop (1 working stays)");
    fireEvent.click(btn);
    await waitFor(() => expect(posted()).toEqual([`${SESSIONS}/a1/archive`, `${SESSIONS}/a2/archive`]));
    expect((await screen.findByTestId("code-archived-note")).textContent).toContain("Archived 2 sessions.");
    expect(screen.getByTestId("code-row-a3")).toBeInTheDocument();
  });

  it("one refusal is named with its own words; the others are archived", async () => {
    H.postFail[`${SESSIONS}/a2/archive`] = { status: 409, message: "Background work is still running." };
    renderView();
    fireEvent.click(await screen.findByTestId(`code-folder-archive-${FOLDER}`));
    const said = await screen.findByTestId("code-row-note");
    expect(said.textContent).toBe("Archived 1 of 2. Not archived: Login page: Background work is still running.");
    expect(screen.getByTestId("code-row-a2")).toBeInTheDocument();
    expect((await screen.findByTestId("code-archived-note")).textContent).toContain("Archived “Fix the cart”.");
  });
});

describe("drag to archive", () => {
  it("dragging a row shows the drop target; a drop there archives it", async () => {
    renderView();
    const row = await screen.findByTestId("code-row-a1");
    expect(row.getAttribute("draggable")).toBe("true");
    expect(screen.queryByTestId("code-archive-drop")).toBeNull();
    drag(row, "dragStart");
    const zone = await screen.findByTestId("code-archive-drop");
    expect(zone.textContent).toContain("Drop here to archive");
    expect(zone.getAttribute("data-over")).toBe("false");
    drag(zone, "dragEnter");
    await waitFor(() => expect(zone.getAttribute("data-over")).toBe("true"));
    drag(zone, "drop");
    await waitFor(() => expect(posted()).toEqual([`${SESSIONS}/a1/archive`]));
    expect(await screen.findByTestId("code-archived-note")).toBeInTheDocument();
    expect(screen.queryByTestId("code-archive-drop")).toBeNull();
  });

  it("a working row's drag says it is working, and its drop posts nothing", async () => {
    H.gets[SESSIONS] = THREE();
    renderView();
    drag(await screen.findByTestId("code-row-a3"), "dragStart");
    const zone = await screen.findByTestId("code-archive-drop");
    expect(zone.textContent).toContain("It is working: let it finish or stop it first");
    drag(zone, "drop");
    await new Promise((r) => setTimeout(r, 0));
    expect(posted()).toEqual([]);
  });

  it("a folder heading drags too: its quiet sessions are archived", async () => {
    H.gets[SESSIONS] = THREE();
    renderView();
    drag(await screen.findByTestId(`code-folder-head-${FOLDER}`), "dragStart");
    const zone = await screen.findByTestId("code-archive-drop");
    expect(zone.textContent).toContain("Drop here to archive 2 sessions (1 working stays)");
    drag(zone, "drop");
    await waitFor(() => expect(posted()).toEqual([`${SESSIONS}/a1/archive`, `${SESSIONS}/a2/archive`]));
  });

  it("'Archived sessions' takes the drop too", async () => {
    renderView();
    drag(await screen.findByTestId("code-row-a2"), "dragStart");
    const toggle = screen.getByTestId("code-archived-toggle");
    await waitFor(() => expect(toggle.className).toContain("archive-drop"));
    drag(toggle, "drop");
    await waitFor(() => expect(posted()).toEqual([`${SESSIONS}/a2/archive`]));
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
  });

  it("a drag that ends elsewhere takes the target away and archives nothing", async () => {
    renderView();
    drag(await screen.findByTestId("code-row-a1"), "dragStart");
    await screen.findByTestId("code-archive-drop");
    fireEvent(document, new Event("dragend"));
    await waitFor(() => expect(screen.queryByTestId("code-archive-drop")).toBeNull());
    expect(posted()).toEqual([]);
  });

  it("CONTROL: an archived row is not draggable and has no Archive button", async () => {
    H.gets[`${SESSIONS}?archived=1`] = { sessions: [sess("z1", { title: "Old", archived_at: "2026-11-08T10:00:00Z" })] };
    renderView();
    fireEvent.click(await screen.findByTestId("code-archived-toggle"));
    const row = await screen.findByTestId("code-row-z1");
    expect(row.getAttribute("draggable")).toBeNull();
    expect(screen.queryByTestId("code-row-archive-button-z1")).toBeNull();
  });
});

describe("the session's own Archive", () => {
  it("gives the same note and glow", async () => {
    H.gets[`${SESSIONS}/a1`] = { session: sess("a1", { title: "Fix the cart" }), events: [], running: null, pending: [] };
    renderView("a1");
    fireEvent.click(await screen.findByTestId("code-session-more"));
    fireEvent.click(await screen.findByTestId("code-archive"));
    expect((await screen.findByTestId("code-archived-note")).textContent).toContain("Archived “Fix the cart”.");
    expect(screen.getByTestId("code-archived-glow")).toBeInTheDocument();
  });
});
