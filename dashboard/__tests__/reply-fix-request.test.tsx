/**
 * v1.656.0 — "Copy as a fix request" under a chat reply
 * (components/chat/ReplyFixRequest; the daemon's
 * GET /chat/threads/{id}/fix-request?turn=…).
 *
 * Pinned: a press reads the route for THIS reply and copies the report's TEXT
 * through the app's own copy path (the desktop bridge's `clipboardWriteText`,
 * then the browser's), and the status line mounted with the button says so;
 * a Local only chat copies NOTHING and shows the daemon's own line in the
 * quiet tone; a clipboard that cannot be reached is never reported as a copy
 * (the report is shown to select by hand); FastAPI's own 404 ("Not Found", an
 * older Iron Jarvis) hides the button while the route's own 404 is said in
 * its words; and the chat page mounts it in the reply's action row for a
 * saved chat's reply only, never on a read-only earlier message.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return { ApiError, gets: {} as Record<string, unknown>, calls: [] as string[] };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(p);
    if (!(p in api.gets)) return Promise.reject(new api.ApiError("Not Found", 404));
    const v = api.gets[p];
    return v instanceof api.ApiError ? Promise.reject(v) : Promise.resolve(v);
  },
  post: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

import {
  REPLY_FIX_COPIED,
  REPLY_FIX_LABEL,
  REPLY_FIX_PARTLY,
  REPLY_FIX_TITLE,
  REPLY_FIX_UNAVAILABLE,
  ReplyFixRequest,
  replyFixRequestPath,
} from "@/components/chat/ReplyFixRequest";

const THREAD = "chat_5e1f2a3b4c5d";
const TURN = "turn_7d1c0ffee001";
const PATH = `/chat/threads/${THREAD}/fix-request?turn=${TURN}`;
const REPORT =
  "# Fix request: an Iron Jarvis chat reply\n\n## What was asked\n\n> Merge two PDFs into one\n\n## What I expected instead:\n";
const LOCAL_LINE = "This chat is Local only, so nothing from it goes into a fix request.";

let written: string[] = [];

function bridge(on: boolean, fail = false) {
  const w = window as unknown as { ironjarvis?: unknown };
  if (!on) {
    delete w.ironjarvis;
    return;
  }
  w.ironjarvis = {
    clipboardWriteText: (text: string) => {
      if (fail) return Promise.reject(new Error("no clipboard"));
      written.push(text);
      return Promise.resolve();
    },
  };
}

beforeEach(() => {
  api.gets = {};
  api.calls = [];
  written = [];
  bridge(true);
  // jsdom has no clipboard: with the bridge gone, nothing can take the text.
  Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
});

afterEach(() => {
  cleanup();
  bridge(false);
});

/** The button sits in a flex row, as it does under a reply. */
function mount() {
  return render(
    <div data-testid="reply-actions" className="flex flex-wrap items-center">
      <button type="button" title="Copy message">copy</button>
      <ReplyFixRequest threadId={THREAD} turnId={TURN} />
    </div>,
  );
}

async function press() {
  const btn = screen.getByTestId("reply-fix-request");
  fireEvent.click(btn);
  await waitFor(() => expect(api.calls).toContain(PATH));
  await waitFor(() => expect(screen.getByTestId("reply-fix-request")).not.toBeDisabled());
}

function status(): HTMLElement {
  return screen.getByTestId("reply-fix-request-status");
}

describe("Copy as a fix request under a chat reply", () => {
  it("is one icon button named for what it does, with its status line mounted before any press", () => {
    mount();
    const btn = screen.getByTestId("reply-fix-request");
    expect(btn.getAttribute("aria-label")).toBe(REPLY_FIX_LABEL);
    expect(REPLY_FIX_LABEL).toBe("Copy as a fix request");
    expect(btn.getAttribute("title")).toBe(REPLY_FIX_TITLE);
    expect(REPLY_FIX_TITLE.startsWith("Copy as a fix request")).toBe(true);
    expect(REPLY_FIX_TITLE).toContain("Check it before you paste it anywhere");
    expect(btn.textContent).toBe("");
    // The status line is there (and empty, taking no room) before the press.
    const s = status();
    expect(s.getAttribute("role")).toBe("status");
    expect(s.textContent).toBe("");
    expect(s.className).toBe("");
    // Nothing is read until the press.
    expect(api.calls).toEqual([]);
    expect(replyFixRequestPath(THREAD, TURN)).toBe(PATH);
  });

  it("copies the report through the app's copy path and says so", async () => {
    api.gets[PATH] = { text: REPORT, complete: true, local_only_left_out: 0, calls: 2 };
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(REPLY_FIX_COPIED));
    expect(written).toEqual([REPORT]);
    expect(status().className).toContain("text-zinc-500");
    expect(screen.queryByTestId("reply-fix-request-text")).toBeNull();
  });

  it("says when some of the reply was not recorded, and still copies the report", async () => {
    api.gets[PATH] = { text: REPORT, complete: false, local_only_left_out: 0, calls: 0 };
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(`${REPLY_FIX_COPIED} ${REPLY_FIX_PARTLY}`));
    expect(written).toEqual([REPORT]);
  });

  it("a Local only chat copies NOTHING and shows Iron Jarvis's own line, quietly", async () => {
    api.gets[PATH] = { text: LOCAL_LINE, complete: true, local_only_left_out: 1, calls: 0 };
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(LOCAL_LINE));
    expect(written).toEqual([]);
    expect(status().className).toContain("text-zinc-500");
    expect(status().className).not.toContain("text-tone-warn");
    expect(screen.queryByTestId("reply-fix-request-text")).toBeNull();
  });

  it("when Iron Jarvis could not tell whether the chat is Local only, it copies nothing and warns", async () => {
    const unknown =
      "Whether this chat is Local only could not be read, so the fix request could not be made: nothing from it goes into one.";
    api.gets[PATH] = { text: unknown, complete: false, local_only_left_out: 1, calls: 0 };
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(unknown));
    expect(written).toEqual([]);
    expect(status().className).toContain("text-tone-warn");
  });

  it("a clipboard that cannot be reached is never reported as a copy: the report is shown to copy by hand", async () => {
    bridge(true, true); // the bridge refuses, and jsdom has no browser clipboard
    api.gets[PATH] = { text: REPORT, complete: true, local_only_left_out: 0, calls: 2 };
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(REPLY_FIX_UNAVAILABLE));
    expect(written).toEqual([]);
    expect(status().textContent).not.toContain("Copied");
    const box = screen.getByTestId("reply-fix-request-text") as HTMLTextAreaElement;
    expect(box.value).toBe(REPORT);
    expect(box.readOnly).toBe(true);
  });

  it("an older Iron Jarvis (FastAPI's own 404) hides the button", async () => {
    mount(); // no route answer: the mock rejects with "Not Found", 404
    fireEvent.click(screen.getByTestId("reply-fix-request"));
    await waitFor(() => expect(screen.queryByTestId("reply-fix-request")).toBeNull());
    expect(api.calls).toEqual([PATH]);
    expect(screen.queryByTestId("reply-fix-request-status")).toBeNull();
    expect(written).toEqual([]);
  });

  it("the route's own 404 is said in its words, and the button stays", async () => {
    const gone = "That reply was not found in this chat. It may have been replaced or deleted.";
    api.gets[PATH] = new api.ApiError(gone, 404);
    mount();
    await press();
    await waitFor(() => expect(status().textContent).toBe(`The fix request could not be made: ${gone}`));
    expect(screen.getByTestId("reply-fix-request")).toBeTruthy();
    expect(status().className).toContain("text-tone-warn");
    expect(written).toEqual([]);
  });

  it("the chat page mounts it in the reply's action row, for a saved chat's reply only, never read-only", () => {
    const src = readFileSync(join(process.cwd(), "app", "chat", "page.tsx"), "utf8").replace(/\r\n/g, "\n");
    const row = src.indexOf('data-testid="reply-actions"');
    const end = src.indexOf("</div>\n      {/* WHAT IRON JARVIS CHECKED", row);
    expect(row).toBeGreaterThan(0);
    expect(end).toBeGreaterThan(row);
    const mounted = src.slice(row, end);
    expect(mounted).toContain(
      "{m.turnId && threadId && !readOnly && !(isLast && busy) && (\n          <ReplyFixRequest threadId={threadId} turnId={m.turnId} />",
    );
    // ONE mount, and only in that row.
    expect(src.split("<ReplyFixRequest ").length - 1).toBe(1);
  });
});
