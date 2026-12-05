/**
 * Next leaps 41-c, review: A QUESTION BELONGS TO THE CHAT IT WAS ASKED IN.
 *
 * Every question, card or held send the chat page can leave open is
 * withdrawn when you leave that chat (New chat, or opening another one), and
 * none of its presses can run in the next chat:
 *  - the question before a reply that would split a chat working on another
 *    computer (Send here / Cancel): gone, 0 replies started, the next chat's
 *    box empty (Cancel must not carry the words over; they stay in the old
 *    chat's draft);
 *  - the "local only" ask-first card (Send once / Keep it local);
 *  - the Undo question of a file change (Undo it / Keep);
 *  - a key held back from sending (Send anyway / Save it securely);
 *  - review 6: the "Send to desk" card (it read the chat being left; Send
 *    would post the next chat's id under that preview): gone, 0 sends;
 *  - the Share card (its preview is the chat being left): gone, the next
 *    chat's share never read;
 *  - the in-app folder tree, and an answer of Windows' folder picker still
 *    on its way: gone, the next chat's folder not set.
 *
 * Driven through the REAL chat page; only the transport is mocked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    posts: [] as string[],
    /** A send to the other computer held until the test answers it. */
    hold: null as Promise<unknown> | null,
    stream: { bodies: [] as Record<string, unknown>[] },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  onNetworkError: () => () => {},
  get: async (path: string) => {
    const r = H.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string) => {
    H.posts.push(path);
    if (path.startsWith("/peers/") && H.hold) return H.hold;
    return {};
  },
  put: async (path: string) => {
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t9", title: "t" };
  },
  patch: async () => ({}),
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
      onDelta("done", "done");
      return { reply: "done" };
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
import { NEW_CHAT_EVENT } from "@/lib/sidebarSlot";
import { readDraft } from "@/lib/chatDrafts";

const AT = "2026-12-05T15:12:00+00:00";
const LOCAL = { provider: "ollama", model: "qwen3:14b", kind: "local", available: true };
const CLOUD = { provider: "claude-cli", model: "claude-opus-4-8", label: "Opus 4.8", kind: "cli", available: true };
// The same obviously made-up value chat-config-cards-v1321 uses.
const NOT_A_KEY = "sk-proj-NEVERINTHECHAT0123456789";

const WORKING = {
  id: "t1",
  title: "Garden club newsletter",
  messages: [
    { role: "user", content: "Plan the garden club newsletter", at: AT },
    { role: "assistant", content: "Here is a plan for the newsletter.", at: AT },
    {
      role: "assistant",
      content: "Sent this chat to desk.",
      handedTo: { peer: "desk", id: "ho_1", state: "working", at: AT },
    },
  ],
};
const OTHER = {
  id: "t2",
  title: "Bake sale plan",
  messages: [
    { role: "user", content: "Count the cakes", at: AT },
    { role: "assistant", content: "Twelve cakes.", at: AT },
  ],
};
const WROTE = {
  id: "t3",
  title: "Club memo",
  messages: [
    { role: "user", content: "Write the club memo", at: AT },
    {
      role: "assistant",
      content: "Wrote the memo.",
      at: AT,
      route: { requested: "", provider: "ollama", model: "qwen3:14b", reason: "default" },
      documents: ["C:/club/memo.txt"],
    },
  ],
};

function HAND_OVER(title: string, messages: number) {
  return {
    peer: "desk", title, messages, sent_messages: messages, left_out: 0, files: [], total_bytes: 0,
    outside: 0, folder_name: "", local_only: false, refusal: "", plain_http: "",
  };
}

type Door = "New chat" | "another chat";

/** Leave the open chat through one of the two doors. */
async function leave(door: Door): Promise<void> {
  if (door === "New chat") {
    await act(async () => {
      window.dispatchEvent(new Event(NEW_CHAT_EVENT));
    });
    return;
  }
  fireEvent.click(await screen.findByText("Bake sale plan"));
  await screen.findByText("Twelve cakes.");
}

async function box(): Promise<HTMLTextAreaElement> {
  return (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
}

async function type(text: string): Promise<HTMLTextAreaElement> {
  const el = await box();
  fireEvent.change(el, { target: { value: text } });
  fireEvent.keyDown(el, { key: "Enter" });
  return el;
}

/** Let every answer still on its way land (the questions resolve in a microtask). */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 30));
  });
}

function openAt(id: string | null): void {
  window.history.replaceState({}, "", id ? `/chat?thread=${id}` : "/chat");
  render(<ChatPage />);
}

beforeEach(() => {
  H.stream.bodies.length = 0;
  H.posts.length = 0;
  H.hold = null;
  H.getResponses = {
    "/models": { models: [LOCAL, CLOUD] },
    "/chat/personas": { personas: [] },
    "/chat/threads": {
      threads: [
        { id: "t1", title: "Garden club newsletter", updated_at: "2026-12-05T15:00:00", messages: [] },
        { id: "t2", title: "Bake sale plan", updated_at: "2026-12-05T14:00:00", messages: [] },
        { id: "t3", title: "Club memo", updated_at: "2026-12-05T13:00:00", messages: [] },
      ],
    },
    "/chat/threads/t1": WORKING,
    "/chat/threads/t2": OTHER,
    "/chat/threads/t3": WROTE,
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": {
      actions: [{ action_id: "tool_u1", kind: "file_restore", undoable: true, path: "memo.txt", workspace: "C:/club" }],
    },
    "/chat/approvals/pending": { approvals: [] },
    "/peers": {
      peers: [{ name: "desk", they_allow: { known: true, allows: ["may_hand_over"], older: false } }],
    },
    "/peers/desk/hand-over?thread_id=t1": HAND_OVER("Garden club newsletter", 3),
    "/peers/desk/hand-over?thread_id=t2": HAND_OVER("Bake sale plan", 2),
  };
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

for (const door of ["New chat", "another chat"] as const) {
  describe(`leaving a chat (${door}) withdraws what it asked`, () => {
    it("the question before a split: gone, no reply starts, the next chat's box stays empty", async () => {
      openAt("t1");
      await screen.findByTestId("handed-to");
      await type("words for the desk chat");
      await screen.findByTestId("chat-split-ask");
      await leave(door);
      await settle();
      expect(screen.queryByTestId("chat-split-ask")).toBeNull();
      expect(H.stream.bodies).toHaveLength(0);
      expect((await box()).value).toBe("");
      // The words were not lost: they wait in the old chat's draft.
      expect(readDraft("t1")).toBe("words for the desk chat");
    });

    it("the local-only ask-first card: gone, nothing sent, the next chat's box empty", async () => {
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTestId("local-only-chip"));
      fireEvent.click(await screen.findByTitle("Switch model"));
      const filter = (await screen.findByTestId("model-filter")) as HTMLInputElement;
      fireEvent.change(filter, { target: { value: "opus" } });
      fireEvent.keyDown(filter, { key: "Enter" });
      await waitFor(() => expect(screen.queryByTestId("model-filter")).toBeNull());
      // The split question first (this chat works on desk), then the card.
      await type("a note for the cloud");
      fireEvent.click(await screen.findByTestId("chat-split-ask-yes"));
      await screen.findByTestId("cloud-ask-card");
      await leave(door);
      await settle();
      expect(screen.queryByTestId("cloud-ask-card")).toBeNull();
      expect(H.stream.bodies).toHaveLength(0);
      expect((await box()).value).toBe("");
    });

    it("the Undo question of a file change: gone, nothing undone", async () => {
      openAt("t3");
      await screen.findByText("Wrote the memo.");
      fireEvent.click(await screen.findByTestId("turn-receipt"));
      fireEvent.click(await screen.findByLabelText("Undo the write to memo.txt"));
      await screen.findByTestId("chat-undo-confirm");
      await leave(door);
      await settle();
      expect(screen.queryByTestId("chat-undo-confirm")).toBeNull();
      expect(H.posts.filter((p) => p.startsWith("/undo/"))).toEqual([]);
    });

    it("a key held back from sending: the notice goes, nothing sent, the next chat's box empty", async () => {
      openAt("t2");
      await screen.findByText("Twelve cakes.");
      await type(`use ${NOT_A_KEY} for the shop`);
      await screen.findByTestId("secret-held");
      if (door === "another chat") {
        // Leave from the bake sale chat to the garden club one.
        fireEvent.click(await screen.findByText("Garden club newsletter"));
        await screen.findByTestId("handed-to");
      } else {
        await leave(door);
      }
      await settle();
      expect(screen.queryByTestId("secret-held")).toBeNull();
      expect(H.stream.bodies).toHaveLength(0);
      expect((await box()).value).toBe("");
    });

    it("the Send to desk card: gone, nothing sent to the other computer", async () => {
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTestId("chat-more-trigger"));
      fireEvent.click(await screen.findByTestId("chat-more-send-to-desk"));
      await waitFor(() => expect(screen.getByTestId("send-to-messages").textContent).toBe("3 messages"));
      await leave(door);
      await settle();
      expect(screen.queryByTestId("send-to-computer")).toBeNull();
      expect(H.posts.filter((p) => p.startsWith("/peers/"))).toEqual([]);
    });

    it("a send that lands after the chat was left says nothing in the next chat", async () => {
      let land: (v: unknown) => void = () => {};
      H.hold = new Promise((r) => (land = r));
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTestId("chat-more-trigger"));
      fireEvent.click(await screen.findByTestId("chat-more-send-to-desk"));
      fireEvent.click(await screen.findByTestId("send-to-send"));
      await waitFor(() => expect(H.posts.filter((p) => p.startsWith("/peers/"))).toEqual(["/peers/desk/hand-over"]));
      await leave(door);
      await act(async () => {
        land({ words: "Sent this chat to desk." });
      });
      await settle();
      expect(screen.queryByTestId("send-to-sent")).toBeNull();
      expect(H.posts.filter((p) => p.startsWith("/peers/"))).toEqual(["/peers/desk/hand-over"]);
    });

    it("the Share card: gone, the next chat's share never read", async () => {
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTitle("Share this chat: the full transcript or a compacted digest"));
      await screen.findByTestId("share-chat");
      await waitFor(() => expect(H.posts).toContain("/chat/threads/t1/share"));
      await leave(door);
      await settle();
      expect(screen.queryByTestId("share-chat")).toBeNull();
      expect(H.posts.filter((p) => p.endsWith("/share") && p !== "/chat/threads/t1/share")).toEqual([]);
    });

    it("the folder tree: gone", async () => {
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTestId("chat-folder-chip"));
      await screen.findByTestId("chat-folder-tree");
      await leave(door);
      await settle();
      expect(screen.queryByTestId("chat-folder-tree")).toBeNull();
    });

    it("Windows' folder picker answering after the chat was left picks nothing in the next chat", async () => {
      let answer: (v: unknown) => void = () => {};
      const pickFolder = vi.fn(() => new Promise((r) => (answer = r)));
      (window as unknown as { ironjarvis?: unknown }).ironjarvis = { dialog: { pickFolder } };
      openAt("t1");
      await screen.findByTestId("handed-to");
      fireEvent.click(await screen.findByTestId("chat-folder-chip"));
      await waitFor(() => expect(pickFolder).toHaveBeenCalledTimes(1));
      await leave(door);
      await act(async () => {
        answer({ path: "C:/Elsewhere" });
      });
      await settle();
      const chip = screen.queryByTestId("chat-folder-chip") ?? screen.queryByTestId("chat-hero-folder");
      expect(chip?.getAttribute("data-folder") ?? "").not.toBe("C:/Elsewhere");
      // The folder is never checked for the next chat either.
      expect(H.posts.filter((p) => p.includes("folder"))).toEqual([]);
      expect(screen.queryByTestId("chat-folder-tree")).toBeNull();
    });
  });
}
