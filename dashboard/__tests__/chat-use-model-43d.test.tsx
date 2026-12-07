/**
 * Next leaps 43-d (R4.16): "Use this model" on a model try's card makes the
 * tried model that chat's model, through the chat page's own model pick (the
 * page owns the chat's setup and saves it):
 *
 *  - from another page (Model servers › Models), the card links to
 *    `/chat?thread=<id>&use_model=<provider::model>`: the chat opens, the
 *    model is picked, the chat's setup is saved with it, and the address
 *    loses the param (a reload does not pick it again);
 *  - in the chat, the card's press is an `ij:use-model` event: the open chat
 *    picks it and marks it TAKEN (the card's "Picked" waits for that); a
 *    malformed one (no "provider::model") picks nothing and is not taken.
 *
 * The real chat page; only the transport is mocked (the chat-account-extras
 * harness).
 */

import type { ReactNode } from "react";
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
      gets: [] as string[],
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      responses: {} as Record<string, unknown>,
    },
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
    H.api.gets.push(path);
    const r = H.api.responses[path];
    if (r instanceof Error) throw r;
    return r === undefined ? {} : r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    return {};
  },
  put: async (path: string, body: Record<string, unknown>) => {
    H.api.puts.push({ path, body });
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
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
    run: () => Promise.resolve({ reply: "Noted.", tools_used: [] }),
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
  useProviderHealth: () => ({
    byProvider: {}, signedOutByProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {},
  }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: { children: ReactNode; href: string } & Record<string, unknown>) => (
    <a href={href} {...(rest as Record<string, never>)}>
      {children}
    </a>
  ),
}));

import ChatPage from "@/app/chat/page";
import { announceModelPick, pickModelHref } from "@/lib/modelTry";

const AT = "2026-12-01T10:00:00Z";
const CHAT = {
  id: "ts",
  title: "Small questions",
  updated_at: AT,
  messages: [
    { role: "user", content: "What is 2 + 2?" },
    { role: "assistant", content: "It is four." },
  ],
  setup: { provider: "claude-cli", model: "claude-sonnet-4-6" },
};

/** The saves of the chat's setup, newest last. */
const setupSaves = () =>
  H.api.puts
    .filter((p) => p.path === "/chat/threads/ts" && p.body && typeof p.body.setup === "object")
    .map((p) => p.body.setup as Record<string, unknown>);

beforeEach(() => {
  H.api.gets.length = 0;
  H.api.posts.length = 0;
  H.api.puts.length = 0;
  H.api.responses = {
    "/models": {
      models: [
        { provider: "claude-cli", model: "claude-sonnet-4-6", label: "Sonnet 4.6", available: true, kind: "cli" },
        { provider: "ollama", model: "qwen3:8b", available: true, kind: "local", on_this_network: true, size_b: 8 },
      ],
    },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/chat/threads/ts": CHAT,
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = function scrollIntoView() {} as unknown as Element["scrollIntoView"];
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Use this model, from a try's card", () => {
  it("from another page: the chat opens with the tried model picked and saved, and the address forgets it", async () => {
    window.history.replaceState({}, "", pickModelHref("ts", "ollama::qwen3:8b"));
    render(<ChatPage />);
    await screen.findByText("It is four.");
    await waitFor(() => expect(setupSaves().at(-1)).toMatchObject({ provider: "ollama", model: "qwen3:8b" }));
    expect(new URL(window.location.href).searchParams.get("use_model")).toBeNull();
  });

  it("CONTROL: the same chat opened without the param keeps its model and saves nothing", async () => {
    window.history.replaceState({}, "", "/chat?thread=ts");
    render(<ChatPage />);
    await screen.findByText("It is four.");
    // The later signal: a pick made after the chat opened is saved. The
    // opening saved nothing before it (the saves go out in order).
    let taken = false;
    act(() => {
      taken = announceModelPick("ts", "ollama::qwen3:8b");
    });
    expect(taken).toBe(true);
    await waitFor(() => expect(setupSaves().length).toBeGreaterThan(0));
    expect(setupSaves()).toHaveLength(1);
    expect(setupSaves()[0]).toMatchObject({ provider: "ollama", model: "qwen3:8b" });
  });

  it("in the chat: the card's press picks the model for the open chat, saves it, and is taken", async () => {
    window.history.replaceState({}, "", "/chat?thread=ts");
    render(<ChatPage />);
    await screen.findByText("It is four.");
    let taken = true;
    act(() => {
      taken = announceModelPick("ts", "qwen3:8b"); // malformed: no provider
    });
    expect(taken).toBe(false);
    act(() => {
      taken = announceModelPick("ts", "ollama::qwen3:8b");
    });
    expect(taken).toBe(true);
    await waitFor(() => expect(setupSaves().length).toBeGreaterThan(0));
    // One save, the good pick's: the malformed one saved nothing.
    expect(setupSaves()).toHaveLength(1);
    expect(setupSaves()[0]).toMatchObject({ provider: "ollama", model: "qwen3:8b" });
  });
});
