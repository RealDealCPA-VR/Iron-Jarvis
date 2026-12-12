/**
 * R5.18 (phase 27-c): "show me it works" typed in Build › Code's OWN box.
 *
 * Typed ALONE under a reply whose pictures row offers Show me, the words
 * press that row's Show me (`POST /build/app/sessions/{id}/evidence` with the
 * reply's id) and are NEVER sent to the coding tool. Typed with a task ("make
 * it blue and show me it works") they are an ordinary message. In a session
 * on its own branch (22-b: it works in its own copy of the folder, and the
 * folder's page shows the folder itself) no Show me is offered, so the words
 * are an ordinary message there too.
 *
 * The view, its conversation, ReplyPictures and lib/buildApp are real; only
 * the network (lib/api), the stream reader and the folder tree stand in.
 * This reaches `send` itself, so cutting its typed check turns it red.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  streams: [] as { path: string; body: unknown }[],
  ownCopy: false,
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
    API_BASE: "http://d",
    ijToken: () => "tok",
    get: (path: string) => {
      if (path === "/build/app/harnesses") return Promise.resolve(TOOLS);
      if (path === "/build/app/sessions") return Promise.resolve({ sessions: [sess()] });
      if (path === "/editor/options") return Promise.resolve({ editors: [], preferred: "" });
      if (path === "/build/app/sessions/a1") return Promise.resolve(view());
      return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
    },
    post: (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      if (path === SHOW_ME) return Promise.resolve({ evidence: AFTER, offer: false });
      return Promise.resolve({ ok: true });
    },
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
    del: () => Promise.resolve({}),
  };
});

vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* (path: string, body: unknown) {
    H.streams.push({ path, body });
    await Promise.resolve();
  },
  useLiveText: (s: { text?: string }) => s?.text ?? "",
}));

vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { typedShowMeTurn, worksInOwnCopy } from "@/components/buildCode/CodeConversation";
import type { ConvItem } from "@/lib/buildApp";

const SHOW_ME = "/build/app/sessions/a1/evidence";

const TOOLS = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      version: "2.1.316",
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      hidden_modes: [],
      models: [{ id: "", label: "Claude Code's default" }],
      efforts: [],
      accounts: [],
      commands: [],
    },
  ],
};

/** A reply that changed a screen file and was only MARKED (not asked). */
const MARK = { kind: "pictures", screen: true, items: [], note: "", beforeNote: "No before picture: not asked." };
const AFTER = {
  kind: "pictures",
  screen: true,
  items: [{ id: "after", label: "After", where: "localhost:5173", at: "2026-12-12T10:00:00", sha: "abc123" }],
  note: "",
};

function sess() {
  return {
    id: "a1",
    harness: "claude-code",
    folder: H.ownCopy ? "C:\\Users\\dev\\.ironjarvis\\worktrees\\site-ij-blue" : "C:\\work\\site",
    ...(H.ownCopy ? { checkout: "C:\\work\\site" } : {}),
    title: "Session a1",
    account: "",
    model: "",
    effort: "",
    mode: "ask",
    harness_session_id: "h1",
    created_at: "2026-12-12T09:00:00Z",
    updated_at: "2026-12-12T09:00:00Z",
    archived_at: null,
    last_error: "",
    process: true,
  };
}

function view() {
  return {
    session: { ...sess(), running: false },
    events: [
      { type: "user", text: "make the button blue", turn: "t1", at: "2026-12-12T09:59:00Z" },
      { type: "text_done", item: "m1:0", text: "Made it blue.", turn: "t1", at: "2026-12-12T09:59:10Z" },
      { type: "done", stop: "completed", turn: "t1", at: "2026-12-12T09:59:20Z" },
      { type: "pictures", for_turn: "t1", evidence: MARK, at: "2026-12-12T09:59:21Z" },
    ],
    running: null,
    pending: [],
  };
}

beforeEach(() => {
  H.posts = [];
  H.streams = [];
  H.ownCopy = false;
});

afterEach(() => {
  cleanup();
});

async function open() {
  render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
  await waitFor(() => expect(screen.getByTestId("code-conversation").textContent).toContain("Made it blue."));
}

async function type(words: string) {
  const box = screen.getByTestId("code-box");
  await act(async () => {
    fireEvent.change(box, { target: { value: words } });
  });
  await act(async () => {
    fireEvent.keyDown(box, { key: "Enter" });
  });
}

describe("Build › Code: show me it works, typed", () => {
  it("typed alone, presses the newest reply's Show me and is never sent to the tool", async () => {
    await open();
    expect(screen.getByTestId("reply-pictures-show-me")).toBeInTheDocument();
    await type("show me it works");
    // The press: the reply's id only (the page is the folder's own).
    await waitFor(() => expect(H.posts.filter((p) => p.path === SHOW_ME)).toHaveLength(1));
    expect(H.posts.find((p) => p.path === SHOW_ME)?.body).toEqual({ turn_id: "t1" });
    // The after it answers is drawn under the reply, and the box is empty.
    await screen.findByTestId("reply-picture-after");
    expect((screen.getByTestId("code-box") as HTMLTextAreaElement).value).toBe("");
    // Nothing went to the coding tool.
    expect(H.streams).toEqual([]);
  });

  it("typed with a task, it is an ordinary message (no press)", async () => {
    await open();
    await type("make it red and show me it works");
    await waitFor(() => expect(H.streams).toHaveLength(1));
    expect(JSON.stringify(H.streams[0].body)).toContain("make it red and show me it works");
    expect(H.posts.filter((p) => p.path === SHOW_ME)).toEqual([]);
  });

  it("in a session on its own copy of the folder, no Show me is offered and the words are a message", async () => {
    H.ownCopy = true;
    await open();
    // The row is drawn, its Show me is not (the folder's page shows the folder).
    expect(screen.getByTestId("reply-pictures")).toBeInTheDocument();
    expect(screen.queryByTestId("reply-pictures-show-me")).toBeNull();
    await type("show me it works");
    await waitFor(() => expect(H.streams).toHaveLength(1));
    expect(H.posts.filter((p) => p.path === SHOW_ME)).toEqual([]);
  });
});

describe("the typed decision, by itself", () => {
  const items = [
    { kind: "user", key: "u1", text: "make the button blue" },
    { kind: "done", key: "d1" },
    { kind: "pictures", key: "p1", forTurn: "t1", evidence: MARK },
  ] as unknown as ConvItem[];
  const alone = { handed: false, files: 0, comments: 0, ownCopy: false };

  it("names the newest reply's pictures row for the words alone, and nothing else", () => {
    expect(typedShowMeTurn("show me it works", alone, items)).toBe("t1");
    expect(typedShowMeTurn("Please show me the before and after.", alone, items)).toBe("t1");
    expect(typedShowMeTurn("make it red and show me it works", alone, items)).toBeNull();
    expect(typedShowMeTurn("show me it works", { ...alone, handed: true }, items)).toBeNull();
    expect(typedShowMeTurn("show me it works", { ...alone, files: 1 }, items)).toBeNull();
    expect(typedShowMeTurn("show me it works", { ...alone, comments: 2 }, items)).toBeNull();
    expect(typedShowMeTurn("show me it works", { ...alone, ownCopy: true }, items)).toBeNull();
    // A newer message with no reply yet: the row is not the newest reply's.
    expect(typedShowMeTurn("show me it works", alone, [...items, { kind: "user", key: "u2", text: "x" } as unknown as ConvItem])).toBeNull();
  });

  it("a session works in its own copy only when the folder it was picked for is another", () => {
    expect(worksInOwnCopy({ folder: "C:\\work\\site" })).toBe(false);
    expect(worksInOwnCopy({ folder: "C:\\work\\site", checkout: "C:\\work\\site\\" })).toBe(false);
    expect(worksInOwnCopy({ folder: "/home/dev/site", checkout: "/home/dev/site" })).toBe(false);
    expect(worksInOwnCopy({ folder: "C:\\wt\\site-ij-blue", checkout: "C:\\work\\site" })).toBe(true);
    expect(worksInOwnCopy({ folder: "/home/dev/wt/site-ij-blue", git: { checkout: "/home/dev/site" } })).toBe(true);
  });
});
