/**
 * Next leaps 42-a (D-42.1), the plain chat's half: a message to a model on a
 * paired computer waits while that computer's own work runs, and the reply's
 * bubble SAYS SO in the daemon's words, until the model starts.
 *
 * The daemon's stream lane forwards the relay's wait as its `provider_wait`
 * frame (`harness/patience.FRAME`, the shape a coding reply's wait already
 * uses): `{state: "waiting", words, attempt, of}`, then `{state: "trying"}`.
 * `useChatStream` is NOT mocked: the page drives the real hook over a fake
 * response body fed frame by frame (the harness of
 * chat-recovery-phase-v1312.test.tsx, verbatim).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  api: {
    posts: [] as { path: string; body: unknown }[],
    getResponses: {} as Record<string, unknown>,
  },
}));

vi.mock("@/lib/api", async (orig) => {
  const real = await orig<typeof import("@/lib/api")>();
  return {
    ...real,
    API_BASE: "http://localhost",
    ijToken: () => "",
    get: async (path: string) => {
      const r = H.api.getResponses[path];
      if (r === undefined) throw new real.ApiError(`unmocked GET ${path}`, 404);
      return r;
    },
    post: async (path: string, body?: unknown) => {
      H.api.posts.push({ path, body });
      return {};
    },
    put: async (path: string) => {
      const m = /^\/chat\/threads\/(.+)$/.exec(path);
      return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
    },
    del: async () => ({}),
  };
});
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
  useProviderHealth: () => ({
    byProvider: {}, cooldownByProvider: {}, signedOutByProvider: {}, defaultProvider: "",
    loading: false, stale: false, refresh: () => {},
  }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import ChatPage from "@/app/chat/page";

// ------------------------------------------------------------------ transport

/** A response body the test writes SSE frames into, one at a time. */
class Wire {
  private chunks: Uint8Array[] = [];
  private waiting: ((r: { value?: Uint8Array; done: boolean }) => void) | null = null;
  private ended = false;
  private enc = new TextEncoder();

  frame(event: string, data: unknown): void {
    this.deliver(this.enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  }

  end(): void {
    this.ended = true;
    if (this.waiting) {
      const w = this.waiting;
      this.waiting = null;
      w({ done: true });
    }
  }

  private deliver(c: Uint8Array): void {
    if (this.waiting) {
      const w = this.waiting;
      this.waiting = null;
      w({ value: c, done: false });
    } else this.chunks.push(c);
  }

  response(): Response {
    return {
      ok: true,
      status: 200,
      statusText: "OK",
      body: {
        getReader: () => ({
          read: () =>
            new Promise<{ value?: Uint8Array; done: boolean }>((res) => {
              const c = this.chunks.shift();
              if (c) res({ value: c, done: false });
              else if (this.ended) res({ done: true });
              else this.waiting = res;
            }),
          cancel: async () => {
            this.end();
          },
        }),
      },
    } as unknown as Response;
  }
}

let wire: Wire;
let streamCalls: string[] = [];

async function pump(): Promise<void> {
  for (let i = 0; i < 4; i++) await new Promise((r) => setTimeout(r, 0));
}

/** Deliver ONE frame in its own act(), then let the hook consume it. */
async function send(event: string, data: unknown): Promise<void> {
  await act(async () => {
    wire.frame(event, data);
    await pump();
  });
}

beforeEach(() => {
  wire = new Wire();
  streamCalls = [];
  H.api.posts.length = 0;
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
  // The daemon opens the response at once (W4-1); only /chat/stream is served.
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (String(url).endsWith("/chat/stream")) {
        streamCalls.push(String(url));
        return wire.response();
      }
      return new Response("{}", { status: 404 });
    }),
  );
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  wire.end();
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function startTurn(text: string) {
  const box = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(streamCalls).toHaveLength(1));
  await act(async () => {
    await pump();
  });
}

const WAIT = "desk is busy with its own work. This message waits for a free slot there.";

describe("42-a — a message that waits on a paired computer says so", () => {
  it("the bubble shows the wait's words, and the model starting ends them", async () => {
    render(<ChatPage />);
    await startTurn("say hi from the desk");
    expect(await screen.findByText("Thinking…")).toBeInTheDocument();

    await send("provider_wait", { state: "waiting", words: WAIT, attempt: 1, of: 1, wait_s: 300, why: "busy" });
    expect(await screen.findByText(WAIT)).toBeInTheDocument();

    // The desk is free: it asks its model, and the words go.
    await send("provider_wait", { state: "trying", attempt: 1, of: 1 });
    await waitFor(() => expect(screen.queryByText(WAIT)).toBeNull());
    expect(screen.getByText("Thinking…")).toBeInTheDocument();

    await send("done", { reply: "Hi from the desk." });
    await act(async () => {
      wire.end();
      await pump();
    });
    expect(await screen.findByText("Hi from the desk.")).toBeInTheDocument();
  });

  it("the model's own first frame ends the wait's words too (a lost trying frame)", async () => {
    render(<ChatPage />);
    await startTurn("say hi");
    await send("provider_wait", { state: "waiting", words: WAIT, attempt: 1, of: 1 });
    expect(await screen.findByText(WAIT)).toBeInTheDocument();
    // Its thinking keeps the waiting row on screen (no words yet): the row
    // goes back to its own word, never the stale wait.
    await send("thinking", { text: "Considering the greeting." });
    await waitFor(() => expect(screen.queryByText(WAIT)).toBeNull());
    expect(screen.getAllByText("Thinking…").length).toBeGreaterThan(0);
    await send("token", { text: "Hi" });
    await send("done", { reply: "Hi" });
    await act(async () => {
      wire.end();
      await pump();
    });
  });

  it("control: a wait with no words is no frame at all, the bubble keeps its own word", async () => {
    render(<ChatPage />);
    await startTurn("hello");
    await send("provider_wait", { state: "waiting" });
    expect(await screen.findByText("Thinking…")).toBeInTheDocument();
    await send("done", { reply: "Hello." });
    await act(async () => {
      wire.end();
      await pump();
    });
    expect(await screen.findByText("Hello.")).toBeInTheDocument();
  });
});
