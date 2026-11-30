/**
 * Next leaps 36-b (R3.18): Quick Ask adds what you copied, your screen, or a
 * file. The desktop's MAIN process reads, uploads and keeps what the box's
 * presses added (desktop/main.js quickAttach; the box sees labels only), and
 * hands it over WITH the words through the one sender-checked take
 * (`quick-ask:take` → `{text, attachments}`). This drives the chat page's
 * half on the REAL page (transport mocked, as north-star-quick-window-v1506
 * does):
 *  - the files ride the turn's `attachments` (placed in the chat's folder,
 *    exactly as a file added in the chat is), with the user's words as the
 *    message: what was copied never becomes the words;
 *  - one turn, sent once; the chips are consumed by it;
 *  - an older shell's plain string still sends the words alone;
 *  - the reader keeps only well-formed files, at most four, and never
 *    files without words.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  return {
    FakeApiError,
    FakeStreamError,
    api: {
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      postResponses: {} as Record<string, unknown>,
    },
    stream: {
      bodies: [] as Record<string, unknown>[],
      release: null as null | ((r: Record<string, unknown>) => void),
    },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.api.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    return H.api.postResponses[path] ?? {};
  },
  put: async (path: string, body: Record<string, unknown>) => {
    H.api.puts.push({ path, body });
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    mcpAsks: [],
    run: (body: Record<string, unknown>) => {
      H.stream.bodies.push(body);
      return new Promise<Record<string, unknown>>((res) => {
        H.stream.release = res;
      });
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false, reason: null, engine: null, listening: false, processing: false,
    transcript: "", interim: "", error: null, start: () => {}, stop: () => {}, reset: () => {},
  }),
}));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: false, enabled: false, speaking: false, enable: () => {}, disable: () => {},
    toggle: () => {}, speak: () => {}, resetStream: () => {}, speakMore: () => {}, cancel: () => {},
  }),
}));
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import ChatPage from "@/app/chat/page";
import { QUICK_ASK_PARAM, takeQuickAskTurn } from "@/lib/chatAsk";

type Bridge = { isDesktop: boolean; quickAsk?: { take: () => Promise<unknown> } };
const W = window as unknown as { ironjarvis?: Bridge };

const UPLOADED = "C:\\home\\uploads\\Copied text.txt";
const IN_FOLDER = "C:\\Users\\me\\Iron Jarvis\\Chat files\\2026-11-30 Copied text\\Copied text.txt";
const PARAGRAPH_BYTES = 1213;

let take: ReturnType<typeof vi.fn<() => Promise<unknown>>>;

beforeEach(() => {
  H.api.posts.length = 0;
  H.api.puts.length = 0;
  H.stream.bodies.length = 0;
  H.stream.release = null;
  H.api.getResponses = {
    "/models": { models: [] },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  H.api.postResponses = {
    "/documents/workfolder": {
      path: "C:\\Users\\me\\Iron Jarvis\\Chat files\\2026-11-30 Copied text",
      created: true,
      files: [{ name: "Copied text.txt", path: IN_FOLDER, bytes: PARAGRAPH_BYTES, source: UPLOADED }],
    },
  };
  take = vi.fn(async () => ({
    text: "plain English?",
    attachments: [{ name: "Copied text.txt", path: UPLOADED, bytes: PARAGRAPH_BYTES }],
  }));
  W.ironjarvis = { isDesktop: true, quickAsk: { take } };
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  delete W.ironjarvis;
  window.history.replaceState({}, "", "/chat");
});

const box = () => screen.getByTestId("chat-composer").querySelector("textarea") as HTMLTextAreaElement;

describe("what the box added goes with the question (36-b)", () => {
  it("sends ONE turn whose attachment is the copied text, with the user's words as the message", async () => {
    window.history.replaceState({}, "", `/chat?new=1&${QUICK_ASK_PARAM}=1`);
    render(<ChatPage />);
    // Wait for the turn itself (the thing asserted), not an earlier signal.
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(take).toHaveBeenCalledTimes(1);
    const body = H.stream.bodies[0];
    // The file rides the turn's attachments, placed in the chat's folder the
    // same way a file added in the chat is.
    expect(body.attachments).toEqual([IN_FOLDER]);
    const placed = H.api.posts.find((p) => p.path === "/documents/workfolder");
    expect(placed?.body.files).toEqual([UPLOADED]);
    // The message is the user's own words: what was copied is never in it.
    const history = body.messages as { role: string; content: string }[];
    expect(history.at(-1)).toEqual({ role: "user", content: "plain English?" });
    // The chips are consumed by the turn; the box is empty.
    expect(box().value).toBe("");
    expect(window.location.search).not.toContain(QUICK_ASK_PARAM);
    await act(async () => {
      H.stream.release!({ reply: "In plain English: you pay for damage." });
    });
    await screen.findByText("In plain English: you pay for damage.");
    expect(H.stream.bodies).toHaveLength(1);
    // The saved message names its file (the chat list keeps it).
    await waitFor(() => expect(H.api.puts.some((p) => /^\/chat\/threads\//.test(p.path))).toBe(true));
    const saved = H.api.puts.at(-1)!.body.messages as { role: string; attachmentPaths?: string[] }[];
    expect(saved.find((m) => m.role === "user")?.attachmentPaths).toEqual([IN_FOLDER]);
  });

  it("an older shell's plain words still send alone, with no attachment", async () => {
    take.mockImplementation(async () => "switch to dark mode");
    window.history.replaceState({}, "", `/chat?new=1&${QUICK_ASK_PARAM}=1`);
    render(<ChatPage />);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(H.stream.bodies[0].attachments).toBeUndefined();
    expect(H.api.posts.some((p) => p.path === "/documents/workfolder")).toBe(false);
  });
});

describe("takeQuickAskTurn (the bridge reader)", () => {
  it("keeps well-formed files only, at most four, and never files without words", async () => {
    const q = `?${QUICK_ASK_PARAM}=1`;
    expect(await takeQuickAskTurn("?new=1")).toEqual({ text: "", attachments: [] });
    expect(take).not.toHaveBeenCalled();
    const good = (n: number) => ({ name: `f${n}.txt`, path: `C:\\u\\f${n}.txt`, bytes: n });
    take.mockImplementation(async () => ({
      text: "  look at these  ",
      attachments: [good(1), { name: "x" }, { path: "", name: "y", bytes: 1 }, "C:\\evil", good(2), good(3), good(4), good(5)],
    }));
    expect(await takeQuickAskTurn(q)).toEqual({ text: "look at these", attachments: [good(1), good(2), good(3), good(4)] });
    take.mockImplementation(async () => ({ text: "", attachments: [good(1)] }));
    expect(await takeQuickAskTurn(q)).toEqual({ text: "", attachments: [] });
    take.mockImplementation(async () => ({ text: "words", attachments: "not a list" }));
    expect(await takeQuickAskTurn(q)).toEqual({ text: "words", attachments: [] });
    take.mockImplementation(async () => {
      throw new Error("refused");
    });
    expect(await takeQuickAskTurn(q)).toEqual({ text: "", attachments: [] });
  });
});
