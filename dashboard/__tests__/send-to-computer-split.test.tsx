/**
 * Next leaps 41-c, the plan's risk: "A chat that runs on in two places can
 * split: the laptop chat stays open while the desk works. The laptop's chat
 * shows 'Working on desk' and its box asks before a new message is sent
 * there."
 *
 * Driven through the REAL chat page (only the transport is mocked):
 *  - a chat whose "Sent to" line says working asks before a message starts a
 *    reply here; Cancel keeps the words in the box and sends nothing; Send
 *    here sends it, and that hand-over asks no more;
 *  - a line that is back, or says no result came, asks nothing;
 *  - every OTHER press that starts a reply here goes through the same
 *    question (each door is read below by name).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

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
    getResponses: {} as Record<string, unknown>,
    stream: { bodies: [] as Record<string, unknown>[], replies: [] as string[] },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async () => ({}),
  put: async (path: string) => {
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
    run: async (body: Record<string, unknown>, onDelta: (d: string, f: string) => void) => {
      H.stream.bodies.push(body);
      await new Promise<void>((r) => setTimeout(r, 0));
      const reply = H.stream.replies.shift() ?? "done";
      onDelta(reply, reply);
      return { reply };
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
import { SEND_HERE, splitAskWords, workingHandOver } from "@/lib/handOver";

const AT = "2026-12-05T15:12:00+00:00";
const ASK = "This chat is working on desk. Send this here anyway? The result from desk still comes back here.";

function thread(state: "working" | "back" | "failed") {
  return {
    id: "t1",
    title: "Garden club newsletter",
    messages: [
      { role: "user", content: "Plan the garden club newsletter", at: AT },
      { role: "assistant", content: "Here is a plan for the newsletter.", at: AT },
      {
        role: "assistant",
        content: "Sent this chat to desk.",
        handedTo: { peer: "desk", id: "ho_1", state, at: AT, ...(state === "back" ? { backAt: AT } : {}) },
      },
    ],
  };
}

function open(state: "working" | "back" | "failed") {
  H.getResponses["/chat/threads/t1"] = thread(state);
  window.history.replaceState({}, "", "/chat?thread=t1");
  render(<ChatPage />);
}

async function type(text: string): Promise<HTMLTextAreaElement> {
  const el = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
  fireEvent.change(el, { target: { value: text } });
  fireEvent.keyDown(el, { key: "Enter" });
  return el;
}

beforeEach(() => {
  H.stream.bodies.length = 0;
  H.stream.replies.length = 0;
  H.getResponses = {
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
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("a chat working on another computer asks before a reply starts here", () => {
  it("asks; Cancel keeps the words and sends nothing; Send here sends, and asks no more", async () => {
    open("working");
    await screen.findByTestId("handed-to");
    const el = await type("Add a line about the spring fair");
    const ask = await screen.findByTestId("chat-split-ask");
    expect(ask.textContent).toContain(ASK);
    expect(screen.getByTestId("chat-split-ask-yes").textContent).toBe("Send here");
    expect(screen.getByTestId("chat-split-ask-no").textContent).toBe("Cancel");
    expect(H.stream.bodies).toHaveLength(0);
    expect(el.value).toBe("Add a line about the spring fair");

    fireEvent.click(screen.getByTestId("chat-split-ask-no"));
    await waitFor(() => expect(screen.queryByTestId("chat-split-ask")).toBeNull());
    expect(el.value).toBe("Add a line about the spring fair");
    expect(H.stream.bodies).toHaveLength(0);

    // Asked again: Cancel answered nothing for good.
    fireEvent.keyDown(el, { key: "Enter" });
    await screen.findByTestId("chat-split-ask");
    H.stream.replies.push("Added the spring fair.");
    fireEvent.click(screen.getByTestId("chat-split-ask-yes"));
    await screen.findByText("Added the spring fair.");
    expect(H.stream.bodies).toHaveLength(1);
    const sent = (H.stream.bodies[0].messages as { content: string }[]).map((m) => m.content);
    expect(sent.at(-1)).toBe("Add a line about the spring fair");

    // That hand-over asks no more: the next message goes at once.
    H.stream.replies.push("Moved it up.");
    await type("Move it to the top");
    await screen.findByText("Moved it up.");
    expect(screen.queryByTestId("chat-split-ask")).toBeNull();
    expect(H.stream.bodies).toHaveLength(2);
  });

  for (const state of ["back", "failed"] as const) {
    it(`a line that says ${state} asks nothing`, async () => {
      open(state);
      await screen.findByTestId("handed-to");
      H.stream.replies.push("Here it is.");
      await type("Add a line about the spring fair");
      await screen.findByText("Here it is.");
      expect(screen.queryByTestId("chat-split-ask")).toBeNull();
      expect(H.stream.bodies).toHaveLength(1);
    });
  }
});

describe("the words and the lookup", () => {
  it("names the computer, and finds only a working line not yet answered", () => {
    expect(splitAskWords("desk")).toBe(ASK);
    expect(SEND_HERE).toBe("Send here");
    const lines = thread("working").messages;
    expect(workingHandOver(lines)?.id).toBe("ho_1");
    expect(workingHandOver(lines, new Set(["ho_1"]))).toBeNull();
    expect(workingHandOver(thread("back").messages)).toBeNull();
    expect(workingHandOver(thread("failed").messages)).toBeNull();
    // A user line carrying the field is not the chat's own line.
    expect(workingHandOver([{ role: "user", handedTo: { peer: "desk", id: "ho_2", state: "working" } }])).toBeNull();
  });
});

describe("every press that starts a reply here asks the same question", () => {
  const page = readSrc("app/chat/page.tsx");
  const body = (start: string, end: RegExp = /\n {2}(?:async )?function |\n {4}[a-zA-Z]+: \(/) => {
    const i = page.indexOf(start);
    expect(i, start).toBeGreaterThan(-1);
    const rest = page.slice(i + start.length);
    const m = end.exec(rest);
    return rest.slice(0, m ? m.index : rest.length);
  };
  for (const door of [
    "function send(text: string",
    "function regenerate(",
    "function continueReply(",
    "function retryTurn(",
    "function sendRefusedOnce(",
    "async function handOffPanelReply(",
    "function startHandOffAgain(",
    "keepGoing: (session) =>",
  ]) {
    it(door, () => {
      expect(body(door)).toMatch(/\baskBeforeSplit\(/);
    });
  }
  it("a queued message goes back to the box, where Enter asks", () => {
    expect(body("function sendQueued(")).toMatch(/splitAskDue\(\) !== null/);
  });
});
